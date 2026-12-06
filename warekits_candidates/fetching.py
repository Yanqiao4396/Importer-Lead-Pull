"""Polite fetching: honest User-Agent, robots.txt, one request at a time per host, cache, block detection.

Methods: plain_http (httpx, decodes gzip/brotli) and browser (Playwright Chromium, returns the
page's innerText). Never: proxies, rotating or browser-imitating User-Agents, CAPTCHA solving,
stealth plugins, borrowed cookies, retries after a block.
"""
from __future__ import annotations

import re
import time
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit
from urllib.robotparser import RobotFileParser

import httpx

from . import __version__
from .config import Config
from .models import PageRecord
from .store import Store
from .util.logging import EventLog, now_iso
from .util.text import html_to_text

BLOCK_STATUS = {401, 403, 429, 503}
BLOCK_PHRASES = ["this request has been blocked", "verify you are human", "just a moment",
                 "cf-challenge", "captcha"]
IMPORTINFO_MARKER = "Summary Information"
IMPORTINFO_SITE_MARKERS = ["ImportInfo.com", "Company Directory"]


class SourceBlocked(Exception):
    pass


class RobotsDisallowed(Exception):
    pass


class HostCapReached(Exception):
    pass


def user_agent(cfg: Config) -> str:
    return f"WarekitsCandidateBot/{__version__} (+{cfg.http.user_agent_contact.strip()})"


def host_of(url: str) -> str:
    h = urlsplit(url).netloc.lower()
    return h[4:] if h.startswith("www.") else h


def detect_block(status: int | None, text: str, expect_importinfo: bool) -> tuple[bool, bool, str]:
    """Returns (blocked, not_company, reason)."""
    if status in BLOCK_STATUS:
        return True, False, f"HTTP {status}"
    low = (text or "").lower()
    head = low[:5000]
    for p in BLOCK_PHRASES:
        # 'captcha' etc. checked on the opening part so a company named 'Captcha Inc' deep in a table can't trip it.
        if p in head:
            return True, False, f"block phrase: {p!r}"
    if expect_importinfo and IMPORTINFO_MARKER.lower() not in low:
        if any(m.lower() in low for m in IMPORTINFO_SITE_MARKERS):
            return False, True, "ImportInfo page without 'Summary Information' (not a company page)"
        return True, False, "200 response missing expected page markers"
    return False, False, ""


class Fetcher:
    def __init__(self, cfg: Config, store: Store, log: EventLog, offline: bool = False,
                 fixtures_dir: Path | None = None) -> None:
        self.cfg, self.store, self.log, self.offline = cfg, store, log, offline
        self.fixtures_dir = fixtures_dir or Path("tests/fixtures/pages")
        self.ua = user_agent(cfg) if not offline else "offline"
        self.last_request: dict[str, float] = {}
        self.pages_per_host: dict[str, int] = {}
        self.blocked_hosts: dict[str, str] = {}
        self.robots: dict[str, RobotFileParser | None] = {}
        self._http: httpx.Client | None = None
        self._pw = None
        self._browser = None
        self._context = None

    # ---- lifecycle ----
    @property
    def http(self) -> httpx.Client:
        if self._http is None:
            self._http = httpx.Client(headers={"User-Agent": self.ua, "Accept-Language": "en-US,en;q=0.8"},
                                      follow_redirects=True, timeout=self.cfg.http.timeout_seconds)
        return self._http

    def close(self) -> None:
        if self._http:
            self._http.close()
        if self._context:
            self._context.close()
        if self._browser:
            self._browser.close()
        if self._pw:
            self._pw.stop()

    def _browser_context(self):
        if not self.cfg.http.allow_browser:
            raise RuntimeError("Browser fetching is off (http.allow_browser: false).")
        if self._context is None:
            from playwright.sync_api import sync_playwright  # optional heavy import
            self._pw = sync_playwright().start()
            self._browser = self._pw.chromium.launch(headless=True)
            self._context = self._browser.new_context(user_agent=self.ua, locale="en-US")
        return self._context

    # ---- politeness ----
    def _wait_turn(self, host: str, min_delay: float | None = None) -> None:
        delay = self.cfg.http.min_delay_seconds if min_delay is None else min_delay
        last = self.last_request.get(host)
        if last is not None:
            wait = delay - (time.monotonic() - last)
            if wait > 0:
                time.sleep(wait)
        self.last_request[host] = time.monotonic()

    def allowed_by_robots(self, url: str) -> bool:
        if self.offline:
            return True
        p = urlsplit(url)
        base = f"{p.scheme}://{p.netloc}"
        if base not in self.robots:
            rp = RobotFileParser()
            try:
                self._wait_turn(host_of(url))
                r = self.http.get(base + "/robots.txt")
                if r.status_code >= 400:
                    rp = None          # no robots.txt -> allowed
                else:
                    rp.parse(r.text.splitlines())
            except httpx.HTTPError:
                rp = None
            self.robots[base] = rp
        rp = self.robots[base]
        return True if rp is None else rp.can_fetch(self.ua, url)

    # ---- fetch ----
    def fetch(self, url: str, method: Literal["plain_http", "browser"], expect_importinfo: bool = False,
              use_cache: bool = True) -> PageRecord:
        host = host_of(url)
        if host in self.blocked_hosts:
            raise SourceBlocked(f"{host} blocked earlier in this run ({self.blocked_hosts[host]})")
        if use_cache:
            cached = self.store.get_page(url, self.cfg.http.cache_ttl_days)
            if cached and not cached.block_detected:
                self.log.event("fetch", url=url, via=cached.via, cache_hit=True, status=cached.status)
                return cached
        if self.offline:
            rec = self._fixture(url, expect_importinfo)
            self.store.put_page(rec)
            if rec.block_detected:
                self.blocked_hosts[host] = rec.block_reason
                raise SourceBlocked(f"{host}: {rec.block_reason}")
            return rec
        if not self.allowed_by_robots(url):
            self.log.event("robots_disallowed", url=url)
            raise RobotsDisallowed(url)
        n = self.pages_per_host.get(host, 0)
        if n >= self.cfg.http.max_pages_per_host:
            raise HostCapReached(f"{host}: {n} pages this run (http.max_pages_per_host)")
        self.pages_per_host[host] = n + 1
        self._wait_turn(host)
        rec = self._fetch_browser(url) if method == "browser" else self._fetch_http(url)
        blocked, not_company, reason = detect_block(rec.status, rec.text, expect_importinfo)
        rec.block_detected, rec.not_company, rec.block_reason = blocked, not_company, reason
        rec.freshness = "live" if not blocked else "unknown"
        self.log.event("fetch", url=url, via=rec.via, status=rec.status, bytes=len(rec.html or rec.text),
                       block=blocked, block_reason=reason, not_company=not_company)
        self.store.put_page(rec)
        if blocked:
            self.blocked_hosts[host] = reason
            raise SourceBlocked(f"{host}: {reason}")
        return rec

    def _fetch_http(self, url: str) -> PageRecord:
        r = self.http.get(url)
        html = r.text
        ctype = r.headers.get("content-type", "")
        text = html_to_text(html) if "html" in ctype or html.lstrip().startswith("<") else html
        return PageRecord(url=url, status=r.status_code,
                          headers={k: v for k, v in r.headers.items() if k.lower() in
                                   ("content-type", "content-encoding", "date", "last-modified", "server")},
                          text=text, html=html, fetched_at=now_iso(), via="plain_http")

    def _fetch_browser(self, url: str) -> PageRecord:
        ctx = self._browser_context()
        page = ctx.new_page()
        try:
            resp = page.goto(url, wait_until="domcontentloaded", timeout=self.cfg.http.timeout_seconds * 1000)
            try:
                page.wait_for_load_state("networkidle", timeout=10_000)
            except Exception:
                pass
            html = page.content()   # the DOM after scripts ran
            status = resp.status if resp else None
            headers = {k: v for k, v in (resp.headers.items() if resp else []) if k.lower() in
                       ("content-type", "content-encoding", "date", "last-modified", "server")}
        finally:
            page.close()
        # Same text conversion as plain HTTP. The browser's own innerText applies the site's CSS
        # (e.g. headings shown in capitals), which would give the parser different text per method.
        text = html_to_text(html)
        return PageRecord(url=url, status=status, headers=headers, text=text, html=html,
                          fetched_at=now_iso(), via="browser")

    def _fixture(self, url: str, expect_importinfo: bool) -> PageRecord:
        slug = re.sub(r"[^a-z0-9\-]+", "_", urlsplit(url).path.strip("/").lower()) or "index"
        for ext in (".txt", ".html"):
            f = self.fixtures_dir / f"{slug}{ext}"
            if f.exists():
                body = f.read_text(encoding="utf-8", errors="replace")
                text = body if ext == ".txt" else html_to_text(body)
                blocked, not_company, reason = detect_block(200, text, expect_importinfo)
                return PageRecord(url=url, status=200, text=text, html=body if ext == ".html" else "",
                                  fetched_at=now_iso(), via="fixture", block_detected=blocked,
                                  not_company=not_company, block_reason=reason,
                                  freshness="stale" if "stale" in slug else "live")
        raise FileNotFoundError(f"No fixture for {url} in {self.fixtures_dir}")


def diagnose_fetch(cfg: Config, url: str, out_dir: Path, browser: bool = False) -> None:
    """Print status, headers, encoding and block detection; save raw bytes. One request, no retries."""
    out_dir.mkdir(parents=True, exist_ok=True)
    ua = user_agent(cfg)
    slug = re.sub(r"[^a-z0-9]+", "_", url.lower())[-80:]
    print(f"User-Agent: {ua}")
    with httpx.Client(headers={"User-Agent": ua}, follow_redirects=True, timeout=cfg.http.timeout_seconds) as c:
        rp = RobotFileParser()
        p = urlsplit(url)
        rr = c.get(f"{p.scheme}://{p.netloc}/robots.txt")
        if rr.status_code < 400:
            rp.parse(rr.text.splitlines())
            allowed = rp.can_fetch(ua, url)
        else:
            allowed = True
        print(f"robots.txt allows this URL: {allowed}")
        if not allowed:
            return
        time.sleep(cfg.http.min_delay_seconds)
        with c.stream("GET", url) as r:
            raw = b"".join(r.iter_raw())
            print(f"Status: {r.status_code}")
            for h in ("content-type", "content-encoding", "content-length", "server"):
                print(f"{h}: {r.headers.get(h, '')}")
            print(f"charset: {r.charset_encoding}")
        # Decode the saved raw bytes (gzip/brotli + charset) without reading the stream twice.
        decoded = httpx.Response(r.status_code, headers=r.headers, content=raw)
        text = html_to_text(decoded.text)
    raw_path = out_dir / f"{slug}.raw"
    raw_path.write_bytes(raw)
    (out_dir / f"{slug}.txt").write_text(text, encoding="utf-8")
    blocked, not_company, reason = detect_block(r.status_code, text, "importinfo.com" in url)
    print(f"Raw (undecoded) bytes: {len(raw)} saved to {raw_path}")
    print(f"Decoded text: {len(text)} chars saved to {out_dir / (slug + '.txt')}")
    print(f"Block detected: {blocked} {reason}")
    print(f"Not a company page: {not_company}")
    print(f"'Summary Information' present: {IMPORTINFO_MARKER in text}")
    if browser:
        import tempfile
        with tempfile.TemporaryDirectory() as td:
            f = Fetcher(cfg, Store(Path(td) / "diag.sqlite"), EventLog(None))
            try:
                time.sleep(cfg.http.min_delay_seconds)
                rec = f._fetch_browser(url)
            finally:
                f.close()
        (out_dir / f"{slug}.browser.txt").write_text(rec.text, encoding="utf-8")
        b, nc, why = detect_block(rec.status, rec.text, "importinfo.com" in url)
        print(f"Browser: status {rec.status}, {len(rec.text)} chars of text, block={b} {why}, not_company={nc}")
