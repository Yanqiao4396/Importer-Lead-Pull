"""Step 3: fetch each discovered page. A block stops that source for the rest of the run; no retries."""
from __future__ import annotations

import httpx

from ..context import RunContext
from ..fetching import HostCapReached, RobotsDisallowed, SourceBlocked, host_of
from ..steps.s02_discover import is_company_profile

VIA_LABEL = {"plain_http": "plain HTTP", "browser": "browser", "fixture": "fixture", "licensed_api": "licensed API"}


def run(ctx: RunContext) -> None:
    f = ctx.fetcher()
    counts = {"fetched": 0, "blocked": 0, "not_company": 0, "failed": 0, "skipped": 0}
    blocked_sources: dict[str, str] = {}
    for c in ctx.candidates({"discovered"}):
        url = c.trade_profile_url
        kind = is_company_profile(url)
        host = host_of(url)
        if kind == "importyeti":
            c.status, c.status_detail = "fetch_failed", "ImportYeti fetching not built (needs a licensed feed)"
            counts["skipped"] += 1
            ctx.save(c)
            continue
        if host in blocked_sources:
            c.status, c.status_detail = "source_blocked", f"{host} blocked earlier this run"
            counts["skipped"] += 1
            ctx.save(c)
            continue
        method = ctx.cfg.sources.importinfo.fetch_method
        try:
            page = f.fetch(url, method, expect_importinfo=True)
        except SourceBlocked as e:
            blocked_sources[host] = str(e)
            c.status, c.status_detail = "blocked", str(e)
            counts["blocked"] += 1
            ctx.review.append(f"Source blocked access: {e}. That source was stopped for this run.")
            ctx.log.say(f"  Blocked: {e}. Stopping {host} for this run.")
            ctx.save(c)
            continue
        except RobotsDisallowed:
            c.status, c.status_detail = "robots_disallowed", "robots.txt disallows this path"
            counts["skipped"] += 1
            ctx.save(c)
            continue
        except HostCapReached as e:
            blocked_sources[host] = str(e)
            c.status, c.status_detail = "discovered", f"not fetched: {e}"   # stays for a later run
            counts["skipped"] += 1
            ctx.save(c)
            continue
        except (httpx.HTTPError, FileNotFoundError, RuntimeError) as e:
            c.status, c.status_detail = "fetch_failed", f"{type(e).__name__}: {e}"[:300]
            counts["failed"] += 1
            ctx.save(c)
            continue
        except Exception as e:  # Playwright errors (timeouts etc.)
            c.status, c.status_detail = "fetch_failed", f"{type(e).__name__}: {e}"[:300]
            counts["failed"] += 1
            ctx.save(c)
            continue
        if page.not_company:
            c.status, c.status_detail = "not_company", page.block_reason
            counts["not_company"] += 1
        else:
            c.status = "fetched"
            c.page_fetched_at, c.page_fetch_via, c.page_freshness = page.fetched_at, page.via, page.freshness
            c.source = f"ImportInfo page ({VIA_LABEL.get(page.via, page.via)})"
            counts["fetched"] += 1
        ctx.save(c)
    ctx.store.update_stats(ctx.run_id, fetch=counts, blocked_sources=blocked_sources)
    ctx.log.say(f"Step 3: fetched {counts['fetched']}, blocked {counts['blocked']}, not company pages "
                f"{counts['not_company']}, failed {counts['failed']}, skipped {counts['skipped']}.")
