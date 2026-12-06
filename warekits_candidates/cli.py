"""warekits run | resume | conditions | profiles | diagnose-fetch | report | sheets-auth"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

from .config import ConfigError, list_profiles, load_config


def _steps(s: str) -> range:
    a, _, b = s.partition("-")
    lo, hi = int(a), int(b or a)
    if not (1 <= lo <= hi <= 11):
        raise argparse.ArgumentTypeError("steps must be within 1-11, e.g. 1-9")
    return range(lo, hi + 1)


def _csv(s: str) -> list[str]:
    return [x.strip() for x in s.split(",") if x.strip()]


def _target_args(p: argparse.ArgumentParser) -> None:
    p.add_argument("--profile", help="target profile: profiles/<NAME>.yaml (default: run.profile in config.yaml)")
    p.add_argument("--cities", type=_csv, help='start cities for this run only, e.g. "georgia/norcross,georgia/dalton"')
    p.add_argument("--states", type=_csv, help='states for this run only, e.g. "georgia,south-carolina"')


def _overrides(a: argparse.Namespace) -> dict:
    ic: dict = {}
    if getattr(a, "cities", None) is not None:
        ic["start_cities"] = a.cities
    if getattr(a, "states", None) is not None:
        ic["states"] = a.states
    return {"sources": {"importinfo_index": ic}} if ic else {}


def _use_offline_state(cfg) -> None:
    """Offline runs read fictional fixtures, so they get their own database and output folder: their
    records never enter the real dedupe base, their recorded AI replies never enter the real AI cache,
    and their CSV and run log never take the day's file names."""
    cfg.run.state_db = cfg.run.state_db.with_name("offline.sqlite")
    cfg.run.output_dir = cfg.run.output_dir / "offline"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="warekits", description="Warekits importer candidate pipeline")
    ap.add_argument("--config", type=Path, default=Path("config.yaml"))
    sub = ap.add_subparsers(dest="cmd", required=True)

    r = sub.add_parser("run", help="start a new run")
    r.add_argument("--dry-run", action="store_true", help="everything except the Sheet append")
    r.add_argument("--write", action="store_true", help="append to the Candidates tab (step 10)")
    r.add_argument("--offline", action="store_true", help="no network: fixtures, recorded AI replies, fake sheet")
    r.add_argument("--no-ai", action="store_true", help="every AI step takes its fallback")
    r.add_argument("--limit", type=int, help="at most N companies this run")
    r.add_argument("--steps", type=_steps, default=range(1, 12), help="e.g. 1-9")
    _target_args(r)

    c = sub.add_parser("conditions", help="print the target profile and conditions a run would use; no network")
    _target_args(c)
    sub.add_parser("profiles", help="list the target profiles in profiles/")

    rs = sub.add_parser("resume", help="continue a run from its first unfinished step")
    rs.add_argument("run_id")
    rs.add_argument("--write", action="store_true")
    rs.add_argument("--no-ai", action="store_true")
    rs.add_argument("--offline", action="store_true", help="resume an offline (demo) run")

    d = sub.add_parser("diagnose-fetch", help="status, headers, encoding, block detection; saves raw bytes")
    d.add_argument("url")
    d.add_argument("--browser", action="store_true", help="also fetch with Playwright")
    d.add_argument("--out", type=Path, default=Path("output/diagnose"))

    rp = sub.add_parser("report", help="reprint a run's log")
    rp.add_argument("run_id")
    rp.add_argument("--offline", action="store_true", help="an offline (demo) run")

    sub.add_parser("sheets-auth", help="sign in to Google once; later runs reuse the saved sign-in")
    ru = sub.add_parser("runs", help="list runs")
    ru.add_argument("--offline", action="store_true", help="list offline (demo) runs")

    a = ap.parse_args(argv)
    try:
        cfg = load_config(a.config, getattr(a, "profile", None), _overrides(a))
    except ConfigError as e:
        print(e, file=sys.stderr)
        return 2

    if getattr(a, "offline", False):
        _use_offline_state(cfg)

    if a.cmd == "profiles":
        active = cfg.active_profile.name if cfg.active_profile else None
        profs = list_profiles(cfg)
        if not profs:
            print(f"No profiles in {cfg.run.profiles_dir}/. Add one as <name>.yaml.")
        for pr in profs:
            mark = "*" if pr.name == active else " "
            print(f"{mark} {pr.name:<24} {pr.description}")
        if profs:
            print("\n* = default (run.profile in config.yaml). Use one with: warekits run --profile NAME")
        return 0

    if a.cmd == "conditions":
        from .conditions import describe, print_block
        print_block(describe(cfg), sys.stdout)
        return 0

    if a.cmd == "diagnose-fetch":
        from .config import check_ready_for_network
        from .fetching import diagnose_fetch
        try:
            check_ready_for_network(cfg)
        except ConfigError as e:
            print(e, file=sys.stderr)
            return 2
        diagnose_fetch(cfg, a.url, a.out, browser=a.browser)
        return 0

    if a.cmd == "sheets-auth":
        from .sheets.client import oauth_sign_in
        if not cfg.sheets.oauth_client_secrets or not cfg.sheets.oauth_client_secrets.exists():
            print("Set sheets.oauth_client_secrets to your OAuth desktop client JSON first.", file=sys.stderr)
            return 2
        oauth_sign_in(cfg.sheets.oauth_client_secrets, cfg.sheets.oauth_token_file or Path("secrets/google-token.json"))
        return 0

    from .store import Store
    if a.cmd == "runs":
        st = Store(cfg.run.state_db)
        for row in st.db.execute("SELECT run_id, started_at, step_done, status FROM runs ORDER BY started_at"):
            print(f"{row['run_id']}  {row['started_at']}  step {row['step_done']}  {row['status']}")
        return 0

    if a.cmd == "report":
        st = Store(cfg.run.state_db)
        run = st.get_run(a.run_id)
        if not run:
            print(f"No run {a.run_id}", file=sys.stderr)
            return 1
        from .steps.s11_outputs import output_paths
        from .ai.client import AIClient
        from .context import RunContext
        from .util.logging import EventLog
        ctx = RunContext(cfg=cfg, store=st, run_id=a.run_id, run_date=run["run_date"], log=EventLog(None),
                         secrets={}, ai=AIClient(cfg, st, EventLog(None), a.run_id, None))
        _, log_path = output_paths(ctx)
        print(log_path.read_text() if log_path.exists() else f"No run log at {log_path}")
        return 0

    from . import runner
    try:
        if a.cmd == "run":
            if a.write and a.dry_run:
                print("--write and --dry-run together make no sense; pick one.", file=sys.stderr)
                return 2
            ctx = runner.new_run(cfg, offline=a.offline, dry_run=a.dry_run, write=a.write, no_ai=a.no_ai,
                                 limit=a.limit, steps=a.steps, overrides=_overrides(a))
            runner.execute(ctx, a.steps)
        else:
            st = Store(cfg.run.state_db)
            run = st.get_run(a.run_id)
            if not run:
                hint = "" if a.offline else " (for an offline run, add --offline)"
                print(f"No run {a.run_id}{hint}", file=sys.stderr)
                return 1
            import json
            flags = json.loads(run["flags"] or "{}")
            # Same target as when the run started (profile and --cities/--states), not today's default.
            # Runs from before profiles existed have no "profile" flag: they use the current default.
            prof = (flags["profile"] or "none") if "profile" in flags else None
            cfg = load_config(a.config, prof, flags.get("overrides") or None)
            if a.offline:
                _use_offline_state(cfg)
            steps = range(run["step_done"] + 1, 12)
            ctx = runner.make_context(cfg, st, a.run_id, run["run_date"], offline=a.offline or flags.get("offline", False),
                                      dry_run=False, write=a.write, no_ai=a.no_ai or flags.get("no_ai", False),
                                      limit=flags.get("limit"), steps=steps)
            runner.execute(ctx, steps)
    except ConfigError as e:
        print(e, file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        print("\nStopped. Resume with: warekits resume <run_id>", file=sys.stderr)
        return 130
    return 0


if __name__ == "__main__":
    sys.exit(main())
