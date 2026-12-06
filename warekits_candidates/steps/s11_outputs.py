"""Step 11: CSV mirror of this run's rows and a human run log."""
from __future__ import annotations

import csv
from pathlib import Path

from ..context import RunContext
from ..models import SHEET_COLUMNS
from . import s09_score


def output_paths(ctx: RunContext) -> tuple[Path, Path]:
    out = Path(ctx.cfg.run.output_dir)
    out.mkdir(parents=True, exist_ok=True)
    runs = ctx.store.runs_on_date(ctx.run_date)
    n = runs.index(ctx.run_id) + 1 if ctx.run_id in runs else 1
    suffix = "" if n == 1 else f"-batch{n}"
    return out / f"candidates_{ctx.run_date}{suffix}.csv", out / f"run_log_{ctx.run_date}{suffix}.md"


def run(ctx: RunContext) -> None:
    csv_path, log_path = output_paths(ctx)
    rows = sorted(ctx.candidates({"researched", "written"}), key=s09_score.sort_key)
    with csv_path.open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(SHEET_COLUMNS)
        for c in rows:
            r = c.to_row()
            w.writerow([r[k] for k in SHEET_COLUMNS])
    log_path.write_text(render_log(ctx, len(rows), csv_path), encoding="utf-8")
    ctx.log.say(f"Step 11: CSV {csv_path} ({len(rows)} rows); run log {log_path}.")


def write_preview(ctx: RunContext, last_step: int) -> None:
    """For a run stopped before step 11: every record so far with its status, plus the run log."""
    out = Path(ctx.cfg.run.output_dir)
    out.mkdir(parents=True, exist_ok=True)
    csv_path = out / f"preview_{ctx.run_id}_steps1-{last_step}.csv"
    log_path = out / f"run_log_{ctx.run_id}_steps1-{last_step}.md"
    rows = ctx.candidates()
    cols = ["status", "status_detail", *SHEET_COLUMNS]
    with csv_path.open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(cols)
        for c in rows:
            r = c.to_row()
            w.writerow([c.status, c.status_detail or "", *[r[k] for k in SHEET_COLUMNS]])
    log_path.write_text(render_log(ctx, len(rows), csv_path), encoding="utf-8")
    ctx.log.say(f"Preview: {csv_path} ({len(rows)} records); run log {log_path}.")


def render_log(ctx: RunContext, n_rows: int, csv_path: Path) -> str:
    st = ctx.store.get_stats(ctx.run_id)
    run = ctx.store.get_run(ctx.run_id)
    all_c = ctx.candidates()
    by_status: dict[str, int] = {}
    for c in all_c:
        by_status[c.status] = by_status.get(c.status, 0) + 1
    ai = ctx.store.ai_call_counts(ctx.run_id)
    pr = st.get("priorities", {})
    lines = [f"# Run log {ctx.run_date}", "",
             f"- Run id: `{ctx.run_id}`",
             f"- Started: {run['started_at'] if run else ''}",
             f"- Mode: {'offline ' if ctx.offline else ''}{'write' if ctx.write else 'no write (dry run)'}",
             f"- CSV: {csv_path} ({n_rows} rows)", "",
             "## Target and conditions", "```", *ctx.conditions, "```", "",
             "## Queries", f"{st.get('queries', 0)} web-search queries planned (HS 9403 first)"
             + ("" if ctx.cfg.sources.search_api.use_for_discovery else "; not used, web-search discovery is off")
             + ".", "",
             "## Sources and access",
             *[f"- {a}" for a in st.get("adapters", [])],
             f"- ImportInfo fetch method: {ctx.cfg.sources.importinfo.fetch_method}"]
    for host, why in (st.get("blocked_sources") or {}).items():
        lines.append(f"- BLOCKED: {host}: {why}")
    f = st.get("fetch", {})
    lines += ["", "## Counts",
              f"- Discovered: {st.get('discovered', 0)} (already known: {st.get('early_duplicates', 0)}, kept: {st.get('kept', 0)})",
              f"- Fetched: {f.get('fetched', 0)}; blocked: {f.get('blocked', 0)}; not company pages: {f.get('not_company', 0)}; "
              f"failed: {f.get('failed', 0)}; skipped: {f.get('skipped', 0)}",
              f"- Parsed: {st.get('parsed', 0)}; parse failed: {st.get('parse_failed', 0)}",
              f"- Merged: {st.get('merged', 0)} (+{st.get('merged_after_8', 0)} after website step)",
              f"- Excluded (X): {pr.get('X', 0)}",
              f"- Duplicates dropped at write: {st.get('duplicates', 0)}",
              f"- Priority: A={pr.get('A', 0)}, B={pr.get('B', 0)}, C={pr.get('C', 0)}, X={pr.get('X', 0)}",
              f"- Record status: " + ", ".join(f"{k}={v}" for k, v in sorted(by_status.items())),
              "", "## AI",
              f"- Provider: {ctx.cfg.ai.provider}; model: {ctx.cfg.ai.model or '(none)'}; effort: {ctx.cfg.ai.effort}",
              f"- Calls made: {ai['made']}; cache hits: {ai['cached']}; failed or invalid: {ai['invalid']}",
              f"- Fallbacks taken: " + (", ".join(f"{k} ({v})" for k, v in ctx.ai.fallbacks.items()) or "none"),
              "", "## Google Sheet"]
    rep = st.get("write_report")
    if st.get("write_error"):
        lines.append(f"- WRITE STOPPED: {st['write_error']}")
        if rep and rep.get("mismatches"):
            lines += [f"  - {m}" for m in rep["mismatches"][:50]]
    elif rep:
        lines += [f"- Written: {rep['written']} rows, {rep['sheet_rows']}",
                  f"- Rows before/after: {rep['rows_before']} / {rep.get('rows_after')}",
                  f"- Read-back mismatches: 0",
                  f"- Pre-existing duplicate keys in the tab: {rep.get('pre_existing_duplicates', 0)}"]
    else:
        lines.append("- Not written (run without --write). Use `warekits resume <run_id> --write` to write this batch.")
    lines += ["", "## For you to review"]
    review = list(dict.fromkeys(ctx.review))
    for c in all_c:
        if c.status in ("parse_failed", "fetch_failed"):
            review.append(f"{c.status}: {c.trade_profile_url} ({c.status_detail})")
        if c.status in ("researched", "written") and c.needs_review:
            review.append(f"needs review: {c.company} ({', '.join(c.review_reasons)})")
    lines += [f"- {r}" for r in review] or ["- Nothing."]
    return "\n".join(lines) + "\n"
