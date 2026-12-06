"""Step 8: find and confirm the company's own website (web search + page text + AI), then merge
again (a confirmed website can join two records) and re-classify records that gained website text."""
from __future__ import annotations

import hashlib
import re
from urllib.parse import urljoin, urlsplit

from ..ai.schemas import WebsiteOut
from ..context import RunContext
from ..fetching import HostCapReached, RobotsDisallowed, SourceBlocked
from ..models import Candidate
from ..search import SearchUnavailable
from ..util.normalize import norm_domain
from ..util.text import visible_text
from . import s06_merge, s07_classify

ABOUT_RX = re.compile(r'href=["\']([^"\']*(?:about|contact|company|who-we-are)[^"\']*)["\']', re.I)


def _queries(c: Candidate) -> list[str]:
    qs = [f'"{c.company}" {c.city} {c.state}'.strip()]
    if c.products:
        qs.append(f'"{c.company}" {c.products}')
    return qs


def _page_text(ctx: RunContext, url: str) -> tuple[str, str]:
    """(visible text, html) of one page; empty on any failure."""
    try:
        rec = ctx.fetcher().fetch(url, "plain_http")
    except (SourceBlocked, RobotsDisallowed, HostCapReached):
        return "", ""
    except Exception as e:  # network errors on small company sites are common
        ctx.log.event("website_fetch_error", url=url, error=f"{type(e).__name__}: {e}"[:200])
        return "", ""
    return visible_text(rec.html or rec.text), rec.html


def gather(ctx: RunContext, c: Candidate) -> tuple[list[dict], list[dict]]:
    search = ctx.search()
    deny = {d.lower() for d in ctx.cfg.dedupe.domain_denylist}
    sites: dict[str, dict] = {}
    directory: list[dict] = []
    for q in _queries(c):
        for r in search.search(q, 10):
            d = norm_domain(r["url"])
            if not d:
                continue
            if d in deny:
                if len(directory) < 5:
                    directory.append({"source": d, "title": r["title"], "snippet": r["description"], "url": r["url"]})
                continue
            if d not in sites and len(sites) < 3:
                sites[d] = {"domain": d, "search_title": r["title"], "search_snippet": r["description"],
                            "url": r["url"]}
    pages = []
    for d, info in sites.items():
        home_url = f"https://{urlsplit(info['url']).netloc or d}/"
        home_text, home_html = _page_text(ctx, home_url)
        about_text = ""
        m = ABOUT_RX.search(home_html or "")
        if m:
            about_url = urljoin(home_url, m.group(1))
            if norm_domain(about_url) == d:
                about_text, _ = _page_text(ctx, about_url)
        pages.append({**info, "home_page_text": home_text[:4000], "about_or_contact_text": about_text[:4000]})
    return pages, directory


def run(ctx: RunContext) -> None:
    confirmed = searched = 0
    search = ctx.search()
    if search is None:
        ctx.review.append("No search API: websites left blank and every identity is unconfirmed (A/B capped at C).")
    for c in ctx.candidates({"parsed"}):
        if c.exclusion_reason != "none":
            continue
        c.website, c.identity_confirmed, c.identity_source = "", False, "none"
        if search is None or ctx.search() is None:
            ctx.save(c)
            continue
        try:
            pages, directory = gather(ctx, c)
        except SearchUnavailable as e:
            ctx.review.append(f"Search API stopped during website step: {e}")
            ctx.save(c)
            continue
        searched += 1
        if not pages and not directory:
            ctx.save(c)
            continue
        ev = {"company": c.company, "aka_names": c.aka_names, "address": c.address, "city": c.city,
              "state": c.state, "products": c.products, "top_hs_codes": c.top_hs_codes,
              "candidate_sites": pages, "directory_records": directory}
        out, res = ctx.ai.ask("website", c.candidate_id, c.company, ev)
        c.ai_results["website"] = res
        if isinstance(out, WebsiteOut):
            loc = {"address", "city"} & set(out.matched_on)
            if (out.match == "same" and out.confidence in ("high", "medium") and loc
                    and "products" in out.matched_on and out.domain):
                d = norm_domain(out.domain)
                if d and d in {p["domain"] for p in pages}:
                    c.website, c.identity_confirmed, c.identity_source = d, True, "website"
            if not c.identity_confirmed and out.directory_confirms:
                c.identity_confirmed, c.identity_source = True, "directory"
            c.identity_evidence = out.evidence[:5]
        if c.identity_confirmed:
            confirmed += 1
        site_texts = [{"domain": p["domain"], "home": p["home_page_text"][:2500],
                       "about": p["about_or_contact_text"][:1500]}
                      for p in pages if c.website and p["domain"] == c.website]
        if site_texts:
            c.website_text_hash = hashlib.sha256(repr(site_texts).encode()).hexdigest()
            _reclassify(ctx, c, site_texts)
        ctx.save(c)
    n = s06_merge.merge(ctx, {"parsed"})
    ctx.store.update_stats(ctx.run_id, websites_searched=searched, identity_confirmed=confirmed, merged_after_8=n)
    ctx.log.say(f"Step 8: searched {searched}, identity confirmed {confirmed}, merged {n} more.")


def _reclassify(ctx: RunContext, c: Candidate, site_texts: list[dict]) -> None:
    """Classification runs again only when new website text arrived."""
    if c.website_text_hash == c.classified_with_website_hash or c.exclusion_reason != "none":
        return
    s07_classify.classify_one(ctx, c, site_texts)
    c.classified_with_website_hash = c.website_text_hash
