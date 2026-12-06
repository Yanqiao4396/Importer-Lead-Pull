"""The target profile and run conditions, as plain lines: printed when a run starts, by `warekits conditions`,
and written into the run log. Values a profile or run flag changed are marked [profile] or [flag]."""
from __future__ import annotations

from .config import Config


def _place(path: str) -> str:
    """'united-states/georgia/norcross' -> 'Norcross, Georgia'; 'united-states/georgia' -> 'Georgia'."""
    segs = path.split("/")[1:]
    names = [s.replace("-", " ").title() for s in segs]
    return ", ".join(reversed(names)) if names else path


def _list(xs: list, n: int = 6) -> str:
    xs = [str(x) for x in xs]
    if not xs:
        return "(none)"
    more = f", +{len(xs) - n} more" if len(xs) > n else ""
    return ", ".join(xs[:n]) + more


def describe(cfg: Config, *, steps: range | None = None, offline: bool = False, dry_run: bool = False,
             write: bool = False, no_ai: bool = False, limit: int | None = None,
             run_id: str | None = None) -> list[str]:
    def tag(*paths: str) -> str:
        srcs = {cfg.set_by(p) for p in paths} - {""}
        return f"  [{'flag' if 'flag' in srcs else 'profile'}]" if srcs else ""

    ic = cfg.sources.importinfo_index
    sa = cfg.sources.search_api
    qp = cfg.query_plan
    sc = cfg.scoring
    prof = cfg.active_profile
    L: list[str] = []

    if prof:
        L.append(f"Target profile: {prof.name}  ({prof.file})")
        if prof.description:
            L.append(f"  {prof.description}")
    else:
        L.append("Target profile: none (settings from config.yaml only)")

    # --- where candidates come from ---
    L.append("Where")
    if ic.enabled:
        L.append(f"  Start cities:   {_list([_place(c) for c in ic.start_cities])}"
                 + tag("sources.importinfo_index.start_cities"))
        L.append(f"  Nearby cities:  {'yes, the cities ImportInfo lists near each start city' if ic.follow_nearby else 'no'}"
                 + tag("sources.importinfo_index.follow_nearby"))
        L.append(f"  States:         {_list([_place(s) for s in ic.states])}, then each state's top cities"
                 + tag("sources.importinfo_index.states"))
        L.append(f"  Pages:          up to {ic.max_index_pages} city/state pages; companies with at least "
                 f"{ic.min_records_90d} record(s) in the last 90 days"
                 + tag("sources.importinfo_index.max_index_pages", "sources.importinfo_index.min_records_90d"))
    else:
        L.append("  ImportInfo city pages: off" + tag("sources.importinfo_index.enabled"))
    if sa.enabled and sa.use_for_discovery:
        L.append(f"  Web search:     also searches ImportInfo nationwide ({sa.provider}); not limited to the places above"
                 + tag("sources.search_api.use_for_discovery"))
    else:
        L.append("  Web search:     not used to find companies" + tag("sources.search_api.use_for_discovery"))
    if cfg.sources.seed_file.enabled:
        L.append(f"  Seed file:      {cfg.sources.seed_file.path}")

    # --- what and who ---
    L.append("What")
    if sa.enabled and sa.use_for_discovery:
        L.append(f"  HS codes:       {_list(qp.hs_first)}" + tag("query_plan.hs_first"))
        L.append(f"  Products:       {_list(qp.product_terms)}; then {_list(qp.lower_priority_terms)}"
                 + tag("query_plan.product_terms", "query_plan.lower_priority_terms"))
        if qp.seed_cities:
            L.append(f"  Product+city:   {_list(qp.seed_cities)}" + tag("query_plan.seed_cities"))
    else:
        L.append("  HS codes and product terms: not used (they only steer web-search discovery, which is off)")
    gp = sc.goods_points
    L.append(f"  Goods points:   furniture (HS 9403) {gp.furniture_9403}, other bulky {gp.other_bulky}, "
             f"general wholesale {gp.general_wholesale}, unknown 0" + tag("scoring.goods_points"))
    L.append(f"  Skip names:     {len(ic.skip_name_words)} forwarder/carrier words ({_list(ic.skip_name_words, 5)})"
             + tag("sources.importinfo_index.skip_name_words") if ic.enabled else
             "  Skip names:     (city pages off)")
    L.append("  Always excluded: forwarders, 3PLs, customs brokers, national retailers, closed companies (AI step 7)")

    # --- scoring ---
    L.append("Scoring")
    L.append(f"  Priority:       A >= {sc.priority_a_min}, B >= {sc.priority_b_min}, else C"
             + tag("scoring.priority_a_min", "scoring.priority_b_min"))
    L.append(f"  Asia origins:   {_list(sc.asia_origins)}" + tag("scoring.asia_origins"))
    if sc.fcl_test is None:
        L.append("  FCL test:       not set, so every container profile is 'unknown' (pattern scores 0)"
                 + tag("scoring.fcl_test"))
    else:
        t = sc.fcl_test
        bits = [f"bill types {'/'.join(t.bill_types)}" if t.bill_types else "",
                f">= {t.min_weight_kg_per_40ft:g} kg per 40ft" if t.min_weight_kg_per_40ft else "",
                f"service {'/'.join(t.service_types)}" if t.service_types else ""]
        L.append(f"  FCL test:       {', '.join(b for b in bits if b) or 'every BOL passes'}; "
                 f"regular = {sc.min_bols_for_regular}+ BOLs" + tag("scoring.fcl_test", "scoring.min_bols_for_regular"))

    # --- this run ---
    L.append("This run")
    if run_id:
        L.append(f"  Run id:         {run_id}")
    if steps is not None:
        L.append(f"  Steps:          {steps.start}-{steps.stop - 1}" +
                 ("  (pauses before the AI steps)" if steps.stop - 1 < 5 else ""))
    if steps is None:
        L.append("  Mode:           set when you start it (run --dry-run, run --write, --limit N, --steps 1-4)")
    else:
        mode = "offline (saved pages, no network)" if offline else "online"
        sheet = "append to the Candidates tab" if write and not dry_run else "no Sheet write (dry run)"
        L.append(f"  Mode:           {mode}; {sheet}")
    cap = cfg.run.max_candidates_per_run
    L.append(f"  Companies:      at most {min(cap, limit) if limit else cap}"
             + (f" (--limit {limit})" if limit else "") + tag("run.max_candidates_per_run"))
    if no_ai or cfg.ai.provider == "none":
        L.append("  AI:             off (every AI step takes its cautious fallback; rows capped at C)")
    else:
        on = [k for k, v in cfg.ai.steps.model_dump().items() if v]
        L.append(f"  AI:             {cfg.ai.provider} {cfg.ai.model} (effort {cfg.ai.effort}); "
                 f"steps: {', '.join(on) or 'none'}; at most {cfg.ai.max_calls_per_run} calls")
    if offline:
        L.append("  Web search:     off (offline)")
    elif sa.enabled:
        L.append(f"  Web search:     {sa.provider}, at most {sa.max_searches_per_run} searches")
    else:
        L.append("  Web search:     off (no websites confirmed, so A/B rows are capped at C)")
    L.append(f"  ImportInfo:     {cfg.sources.importinfo.fetch_method}, {cfg.http.min_delay_seconds:g}s between "
             f"requests, at most {cfg.http.max_pages_per_host} pages")
    if cfg.set_by("sources") or cfg.set_by("scoring") or cfg.set_by("query_plan") or cfg.set_by("run"):
        L.append("[profile] = set by the target profile; [flag] = set by --cities/--states for this run only")
    return L


def print_block(lines: list[str], out) -> None:
    rule = "-" * 72
    print(rule, file=out)
    for ln in lines:
        print(ln, file=out)
    print(rule, file=out, flush=True)
