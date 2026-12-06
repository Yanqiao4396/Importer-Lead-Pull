"""Step 2: find company profile URLs. Adapters, in this order: importinfo_index (ImportInfo's own city and
state pages), search_api (Tavily, Anthropic web search or Brave), seed_file. importyeti is switchable but
not built. Ends with a cheap early dedupe by profile URL."""
from __future__ import annotations

import csv
import re
from urllib.parse import urlsplit

from ..context import RunContext
from ..fetching import HostCapReached, RobotsDisallowed, SourceBlocked
from ..models import Candidate, DiscoveredUrl, Query
from ..parsers.importinfo_index import parse_index_page
from ..search import SearchUnavailable
from ..util.countries import COUNTRY_SLUGS
from ..util.logging import now_iso
from ..util.normalize import norm_profile_url

IMPORTINFO_RESERVED = {
    "companies", "company", "cities", "city", "countries", "country", "contact", "pricing", "login", "register",
    "search", "manifest", "vessels", "vessel", "ports", "port", "shippers", "shipper", "importers", "importer",
    "privacy", "privacy-policy", "terms", "terms-of-use", "faq", "about", "blog", "sitemap", "states", "state",
    "products", "hs-codes", "hs", "foreign-ports", "us-ports", "consignees", "directory",
}


class NoDiscoverySource(Exception):
    pass


def is_company_profile(url: str) -> str | None:
    """Return 'importinfo' / 'importyeti' for a company's own page, else None."""
    p = urlsplit(url)
    host = p.netloc.lower().removeprefix("www.")
    segs = [s for s in p.path.split("/") if s]
    if host == "importinfo.com" and len(segs) == 1:
        slug = segs[0].lower()
        if re.fullmatch(r"[a-z0-9][a-z0-9\-]*", slug) and slug not in IMPORTINFO_RESERVED \
                and slug not in COUNTRY_SLUGS:
            return "importinfo"
    if host == "importyeti.com" and len(segs) == 2 and segs[0] == "company":
        return "importyeti"
    return None


def query_text(q: Query, site: str) -> str:
    if q.kind == "hs":
        return f'site:{site} "{q.value.replace(".", "")}"'
    if q.kind == "product_city":
        st = f" {q.seed_state}" if q.seed_state else ""
        return f'site:{site} "{q.value}" "{q.seed_city}"{st}'
    return f'site:{site} "{q.value}"'


def _walk_location_pages(ctx: RunContext, add, full) -> int:
    """Read ImportInfo city/state pages and add the companies in their "Top Companies in" tables.

    Order: start cities, then the cities listed near them (if follow_nearby), then each state's own page
    and its top cities. Stops when `full()` says the run has enough URLs, at max_index_pages, or when the
    site blocks or refuses a page. Returns the number of pages read.
    """
    ic = ctx.cfg.sources.importinfo_index
    base = "https://www.importinfo.com/"
    done: set[str] = set()
    read = 0
    # (path, may_expand_nearby, is_state)
    queue: list[tuple[str, bool, bool]] = [(c, ic.follow_nearby, False) for c in ic.start_cities]
    queue_states = [(st, False, True) for st in ic.states]
    nearby: list[tuple[str, bool, bool]] = []
    state_cities: list[tuple[str, bool, bool]] = []

    def next_item():
        for q in (queue, nearby, queue_states, state_cities):
            while q:
                item = q.pop(0)
                if item[0] not in done:
                    return item
        return None

    words = [re.escape(w.strip()) for w in ic.skip_name_words if w.strip()]
    skip_rx = re.compile(r"(?<![A-Z0-9])(?:" + "|".join(words) + r")(?![A-Z0-9])", re.I) if words else None
    skipped_names: list[str] = []

    while not full() and read < ic.max_index_pages:
        item = next_item()
        if item is None:
            break
        path, expand, is_state = item
        done.add(path)
        url = base + path
        try:
            rec = ctx.fetcher().fetch(url, "plain_http", expect_importinfo=True)
        except (SourceBlocked, RobotsDisallowed, HostCapReached) as e:
            ctx.log.say(f"ImportInfo location pages stopped at {url}: {e}")
            ctx.review.append(f"ImportInfo location pages stopped at {url}: {e}")
            break
        except Exception as e:   # one bad page shouldn't end discovery
            ctx.log.event("index_fetch_error", url=url, error=f"{type(e).__name__}: {e}"[:200])
            continue
        read += 1
        if rec.status != 200 or rec.block_detected:
            ctx.log.event("index_page_skipped", url=url, status=rec.status, reason=rec.block_reason)
            continue
        page = parse_index_page(rec.html or "", path)
        state = "/".join(path.split("/")[:2])
        same_state = [c for c in page.city_paths if c.startswith(state + "/")]
        if expand:
            nearby.extend((c, False, False) for c in same_state)
        if is_state:
            state_cities.extend((c, False, False) for c in same_state)
        kept = 0
        for co in page.companies:
            if co.records_90d is not None and co.records_90d < ic.min_records_90d:
                continue
            if skip_rx and skip_rx.search(co.name):
                skipped_names.append(co.name)
                continue
            add(co.url, "importinfo_index", f"top companies in {page.place or path}", co.name)
            kept += 1
        ctx.log.event("index_page", url=url, place=page.place, companies=len(page.companies), kept=kept,
                      cities=len(same_state))
        if not page.companies:
            ctx.review.append(f"No 'Top Companies' table found on {url}; the page layout may have changed.")
    if skipped_names:
        uniq = list(dict.fromkeys(skipped_names))
        ctx.log.event("index_skipped_names", n=len(uniq), names=uniq[:200])
        ctx.review.append(f"Location pages: skipped {len(uniq)} forwarder/carrier-looking names "
                          f"(sources.importinfo_index.skip_name_words), e.g. {', '.join(uniq[:5])}.")
    return read


def run(ctx: RunContext) -> None:
    cfg = ctx.cfg
    src = cfg.sources
    cap = min(cfg.run.max_candidates_per_run, ctx.limit or 10**9)
    found: dict[str, DiscoveredUrl] = {}
    adapters_used: list[str] = []

    def add(url: str, adapter: str, query: str = "", title: str = "") -> None:
        kind = is_company_profile(url)
        if kind is None:
            return
        if kind == "importyeti" and not src.importyeti.enabled:
            return
        if kind == "importinfo" and not src.importinfo.enabled:
            return
        u = norm_profile_url(url)
        if u not in found:
            found[u] = DiscoveredUrl(url=u, adapter=adapter, query=query, found_at=now_iso(), title=title)

    automatic = False
    if src.importinfo_index.enabled:   # first, so its (local) companies come first in the batch
        if not src.importinfo.enabled:
            ctx.review.append("sources.importinfo_index needs sources.importinfo enabled; skipped.")
        else:
            automatic = True
            pages = _walk_location_pages(ctx, add, lambda: len(found) >= cap)
            adapters_used.append(f"ImportInfo location pages: {pages} read")
    if ctx.offline:
        seeds = ctx.cfg.sources.seed_file.path if src.seed_file.enabled else None
        seeds = seeds if seeds and seeds.exists() else None
        path = seeds or (ctx.fetcher().fixtures_dir.parent / "seeds.csv")
        _read_seed_file(path, add, "seed file (offline)")
        adapters_used.append(f"seed file (offline): {path}")
    else:
        use_search = src.search_api.enabled and src.search_api.use_for_discovery
        search = ctx.search() if use_search and len(found) < cap else None
        if use_search and len(found) < cap and search is None:
            ctx.review.append("Search API is on in config but no key was given, so it was skipped.")
        if search is not None:
            automatic = True
            adapters_used.append(f"search API: {search.name}")
            queries = [Query.model_validate(q) for q in _queries(ctx)]
            sites = [s for s, on in (("importinfo.com", src.importinfo.enabled),
                                     ("importyeti.com", src.importyeti.enabled)) if on]
            try:
                for q in queries:
                    for site in sites:
                        if len(found) >= cap:
                            break
                        qt = query_text(q, site)
                        for r in search.search(qt, src.search_api.results_per_query, allowed_domains=[site]):
                            add(r["url"], f"search_api:{search.name}", qt, r.get("title", ""))
            except SearchUnavailable as e:
                ctx.log.say(f"Search API stopped: {e}")
                ctx.review.append(f"Search API stopped during discovery: {e}")
        if src.importyeti.enabled:
            ctx.review.append("sources.importyeti is on but no licensed feed or parser is built yet; "
                              "ImportYeti URLs are skipped at fetch.")
        if src.seed_file.enabled:
            if src.seed_file.path.exists():
                _read_seed_file(src.seed_file.path, add, "seed file")
                adapters_used.append(f"seed file: {src.seed_file.path}")
            else:
                ctx.review.append(f"Seed file not found: {src.seed_file.path}")
        if not automatic and not src.seed_file.enabled:
            raise NoDiscoverySource(
                "No discovery source enabled: set sources.importinfo_index, sources.search_api (needs a key), "
                "or enable sources.seed_file and supply a CSV of profile URLs.")

    # Early dedupe by profile URL: Sheet column H + researched/written records from other runs.
    known = ctx.store.known_profile_urls(ctx.run_id)
    rows = ctx.sheet_rows()
    if rows:
        hdr = [str(h).strip() for h in rows[0]]
        if "trade_profile_url" in hdr:
            k = hdr.index("trade_profile_url")
            known |= {norm_profile_url(str(r[k])) for r in rows[1:] if len(r) > k and r[k]}
    else:
        ctx.review.append("Early dedupe ran without the Sheet (no Sheet access); only unwritten batches were checked.")
    kept = [d for u, d in found.items() if u not in known][:cap]
    early_dupes = len(found) - len([u for u in found if u not in known])

    existing = {c.trade_profile_url for c in ctx.candidates()}
    for d in kept:
        ctx.store.add_discovered(ctx.run_id, d)
        if d.url in existing:
            continue
        ctx.save(Candidate(run_id=ctx.run_id, collected_date=ctx.run_date, trade_profile_url=d.url,
                           profile_urls=[d.url], discovered_via=f"{d.adapter} | {d.query}".strip(" |"),
                           status="discovered"))
    ctx.store.update_stats(ctx.run_id, discovered=len(found), early_duplicates=early_dupes, kept=len(kept),
                           adapters=adapters_used)
    ctx.log.event("discover", found=len(found), early_duplicates=early_dupes, kept=len(kept))
    ctx.log.say(f"Step 2: {len(found)} profile URLs found, {early_dupes} already known, {len(kept)} kept.")
    if not kept:
        ctx.review.append("Discovery found no new company URLs; the run ends here.")


def _queries(ctx: RunContext) -> list[dict]:
    import json
    r = ctx.store.get_run(ctx.run_id)
    return json.loads(r["queries"] or "[]") if r else []


def _read_seed_file(path, add, adapter: str) -> None:
    with open(path, newline="", encoding="utf-8") as f:
        for row in csv.DictReader(f):
            u = (row.get("url") or "").strip()
            if u:
                add(u, adapter, (row.get("note") or "").strip())
