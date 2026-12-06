"""Runs the 11 steps in order over the run database; resume continues from the first unfinished step."""
from __future__ import annotations

import sys
import uuid
from datetime import date

from .ai.client import AIClient, FixtureProvider, make_provider
from .conditions import describe, print_block
from .config import Config, check_ready_for_network
from .context import FIXTURES, RunContext
from .secrets import collect_secrets
from .steps import (s01_query_plan, s02_discover, s03_fetch, s04_parse, s05_consignee, s06_merge, s07_classify,
                    s08_website, s09_score, s10_dedupe_write, s11_outputs)
from .store import Store
from .util.logging import EventLog

STEPS = {1: s01_query_plan.run, 2: s02_discover.run, 3: s03_fetch.run, 4: s04_parse.run,
         5: s05_consignee.run, 6: s06_merge.run, 7: s07_classify.run, 8: s08_website.run,
         9: s09_score.run, 10: s10_dedupe_write.run, 11: s11_outputs.run}


def make_context(cfg: Config, store: Store, run_id: str, run_date: str, *, offline: bool, dry_run: bool,
                 write: bool, no_ai: bool, limit: int | None, steps: range) -> RunContext:
    if not offline:
        check_ready_for_network(cfg)
    # Show what this run will look for before asking for any key, so a wrong profile can be stopped (Ctrl+C).
    conditions = describe(cfg, steps=steps, offline=offline, dry_run=dry_run, write=write, no_ai=no_ai,
                          limit=limit, run_id=run_id)
    print_block(conditions, sys.stderr)
    need_ai = not offline and not no_ai and cfg.ai.provider != "none" and any(s in steps for s in (5, 7, 8))
    sa = cfg.sources.search_api
    search_on = not offline and sa.enabled and ((2 in steps and sa.use_for_discovery) or 8 in steps)
    need_search = search_on and cfg.sources.search_api.provider in ("tavily", "brave")
    # Anthropic web search uses the Anthropic key, even with --no-ai.
    need_ai = need_ai or (search_on and cfg.sources.search_api.provider == "anthropic")
    need_sheets = not offline and any(s in steps for s in (2, 10))
    secrets = collect_secrets(cfg, need_ai=need_ai, need_search=need_search, need_sheets=need_sheets) \
        if (need_ai or need_search or need_sheets) else {}
    log = EventLog(cfg.run.output_dir / "logs" / f"run_{run_id}.jsonl")
    # Offline: no network at all; AI replies come from recorded fixtures.
    provider = None if no_ai else (FixtureProvider(FIXTURES / "ai") if offline else make_provider(cfg, secrets, no_ai))
    ai = AIClient(cfg, store, log, run_id, provider)
    return RunContext(cfg=cfg, store=store, run_id=run_id, run_date=run_date, log=log, secrets=secrets, ai=ai,
                      offline=offline, dry_run=dry_run, write=write and not dry_run, limit=limit,
                      conditions=conditions)


def new_run(cfg: Config, *, offline: bool, dry_run: bool, write: bool, no_ai: bool, limit: int | None,
            steps: range, overrides: dict | None = None) -> RunContext:
    store = Store(cfg.run.state_db)
    run_id = f"{date.today().isoformat()}-{uuid.uuid4().hex[:6]}"
    ctx = make_context(cfg, store, run_id, date.today().isoformat(), offline=offline, dry_run=dry_run,
                       write=write, no_ai=no_ai, limit=limit, steps=steps)
    prof = cfg.active_profile
    store.create_run(run_id, ctx.run_date, {"offline": offline, "dry_run": dry_run, "write": write,
                                             "no_ai": no_ai, "limit": limit,
                                             "profile": prof.name if prof else None,
                                             "overrides": overrides or {}})
    purged = store.purge_raw_cache(cfg.http.raw_cache_retention_days)
    if purged:
        ctx.log.event("raw_cache_purged", pages=purged)
    return ctx


def execute(ctx: RunContext, steps: range) -> None:
    run = ctx.store.get_run(ctx.run_id)
    done = run["step_done"] if run else 0
    ctx.log.say(f"Run {ctx.run_id}: steps {steps.start}-{steps.stop - 1}, last finished step {done}.")
    pending_write = False
    try:
        for n in steps:
            if n <= done and n != 11:
                continue
            ctx.log.event("step_start", step=n)
            try:
                result = STEPS[n](ctx)
            except s02_discover.NoDiscoverySource as e:
                ctx.review.append(str(e))
                ctx.log.say(str(e))
                ctx.store.set_run_status(ctx.run_id, "stopped: no discovery source")
                s11_outputs.run(ctx)
                return
            if n == 10 and result is False:
                pending_write = True   # not written: step 10 stays unfinished so `resume --write` can do it
                continue
            if not pending_write:
                ctx.store.set_step_done(ctx.run_id, n)
            if n == 2 and not ctx.candidates({"discovered"}):
                ctx.log.say("No new company URLs; writing the run log and stopping.")
                s11_outputs.run(ctx)
                ctx.store.set_run_status(ctx.run_id, "finished: nothing discovered")
                return
        last = steps.stop - 1
        if last < 11:
            # Partial run (e.g. --steps 1-4): keep it resumable and show what was gathered so far.
            s11_outputs.write_preview(ctx, last)
            ctx.store.set_run_status(ctx.run_id, f"paused after step {last}")
            ctx.log.say(f"Paused after step {last}. Continue later with: warekits resume {ctx.run_id}")
        else:
            ctx.store.set_run_status(ctx.run_id, "researched, not written" if pending_write else "finished")
    finally:
        ctx.close()
