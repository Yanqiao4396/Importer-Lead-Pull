"""Step 10: dedupe against the Sheet, unwritten batches and known leads; then (only with --write) append
to the Candidates tab in priority chunks, reading every chunk back before the next one goes."""
from __future__ import annotations

import json
import os
import re
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from ..context import RunContext
from ..models import MULTI_SEP, NUMERIC_COLUMNS, SHEET_COLUMNS, Candidate
from ..util.normalize import norm_domain, norm_name, norm_profile_url
from . import s09_score


class WriteStopped(Exception):
    pass


# ---------- keys ----------

def keys_for(website: str, names: list[str], city: str, profile_urls: list[str]) -> set[str]:
    out = set()
    d = norm_domain(website)
    if d:
        out.add(f"domain:{d}")
    cu = (city or "").strip().upper()
    for n in names:
        nn = norm_name(n)
        if nn and cu:
            out.add(f"namecity:{nn}|{cu}")
    for u in profile_urls:
        nu = norm_profile_url(u)
        if nu:
            out.add(f"url:{nu}")
    return out


def candidate_keys(c: Candidate) -> set[str]:
    return keys_for(c.website, [c.company, *c.aka_names], c.city,
                    [c.trade_profile_url, *c.profile_urls] if c.trade_profile_url else c.profile_urls)


def row_keys(row: dict[str, Any]) -> set[str]:
    names = [str(row.get("company", ""))] + [x for x in re.split(r"\s*;\s*", str(row.get("aka_names", ""))) if x]
    return keys_for(str(row.get("website", "")), names, str(row.get("city", "")),
                    [str(row.get("trade_profile_url", ""))])


def rows_as_dicts(values: list[list[Any]]) -> tuple[list[str], list[dict[str, Any]]]:
    if not values:
        return [], []
    hdr = [str(h).strip() for h in values[0]]
    out = []
    for r in values[1:]:
        r = list(r) + [""] * (len(hdr) - len(r))
        out.append(dict(zip(hdr, r)))
    return hdr, out


# ---------- dedupe ----------

def dedupe(ctx: RunContext, batch: list[Candidate]) -> tuple[list[Candidate], int]:
    base: dict[str, str] = {}
    values = ctx.sheet_rows()
    if values is None:
        ctx.review.append("Dedupe ran without the Sheet (no Sheet access): only unwritten batches and known leads were checked.")
    else:
        _, rows = rows_as_dicts(values)
        for r in rows:
            for k in row_keys(r):
                base.setdefault(k, "Candidates tab")
    for c in ctx.store.unwritten_from_other_runs(ctx.run_id):
        for k in candidate_keys(c):
            base.setdefault(k, f"unwritten batch {c.run_id}")

    name_only: dict[str, str] = {}
    for kl in ctx.cfg.dedupe.known_leads:
        label = f"known lead {kl.names[0]}"
        if kl.domain:
            base.setdefault(f"domain:{norm_domain(kl.domain)}", label)
        if kl.city:
            for n in kl.names:
                base.setdefault(f"namecity:{norm_name(n)}|{kl.city.strip().upper()}", label)
        if not kl.domain and not kl.city:
            for n in kl.names:
                if norm_name(n):
                    name_only[norm_name(n)] = kl.names[0]

    kept: list[Candidate] = []
    seen: dict[str, str] = {}
    dupes = 0
    for c in sorted(batch, key=s09_score.sort_key):
        ks = candidate_keys(c)
        hit = next((k for k in sorted(ks) if k in base), None) or next((k for k in sorted(ks) if k in seen), None)
        if hit:
            c.status, c.duplicate_key = "duplicate", f"{hit} ({base.get(hit) or 'same batch: ' + seen[hit]})"
            dupes += 1
            ctx.log.event("duplicate", company=c.company, key=c.duplicate_key)
            ctx.save(c)
            continue
        for k in ks:
            seen[k] = c.company
        names = {norm_name(c.company), *(norm_name(a) for a in c.aka_names)}
        lead = next((name_only[n] for n in names if n in name_only), None)
        if lead and f"possible known lead: {lead}" not in c.review_reasons:
            c.add_review(f"possible known lead: {lead}")
            total, prio, parts, caps, profile = s09_score.score(c, ctx.cfg.scoring)
            c.screen_score, c.priority, c.score_parts, c.caps_applied = total, prio, parts, caps
            c.notes = s09_score.build_notes(c, total, caps)
            ctx.save(c)
        kept.append(c)
    return kept, dupes


# ---------- write ----------

@contextmanager
def write_lock(path: Path):
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    except FileExistsError as e:
        raise WriteStopped(f"Another write is running (lock file {path}). Delete it only if no write is running.") from e
    try:
        os.write(fd, str(os.getpid()).encode())
        yield
    finally:
        os.close(fd)
        path.unlink(missing_ok=True)


def row_values(c: Candidate, header: list[str]) -> list[Any]:
    r = c.to_row()
    return [r[h] for h in header]


def chunks(batch: list[Candidate], header: list[str], max_rows: int, max_bytes: int) -> list[list[Candidate]]:
    out: list[list[Candidate]] = []
    for prio in "ABCX":
        group = [c for c in batch if c.priority == prio]
        cur: list[Candidate] = []
        size = 0
        for c in group:
            b = len(json.dumps(row_values(c, header), default=str))
            if cur and (len(cur) >= max_rows or size + b > max_bytes):
                out.append(cur)
                cur, size = [], 0
            cur.append(c)
            size += b
        if cur:
            out.append(cur)
    return out


def _same(src: Any, got: Any, col: str) -> bool:
    if src == "" or src is None:
        return got in ("", None)
    if col in NUMERIC_COLUMNS:
        try:
            return float(got) == float(src)
        except (TypeError, ValueError):
            return False
    return str(got).strip() == str(src).strip()


def compare(expected: list[list[Any]], got: list[list[Any]], header: list[str]) -> list[str]:
    bad = []
    for i, exp in enumerate(expected):
        row = list(got[i]) if i < len(got) else []
        row += [""] * (len(header) - len(row))
        for j, col in enumerate(header):
            if not _same(exp[j], row[j], col):
                bad.append(f"row {i + 1} {col}: wrote {exp[j]!r}, read {row[j]!r}")
    return bad


def _range_rows(rng: str) -> tuple[int, int]:
    m = re.search(r"!A(\d+):[A-Z]+(\d+)$", rng)
    if not m:
        raise WriteStopped(f"Unexpected updatedRange from the API: {rng}")
    return int(m.group(1)), int(m.group(2))


def write(ctx: RunContext, batch: list[Candidate]) -> dict[str, Any]:
    tab = ctx.cfg.sheets.tab
    sh = ctx.sheets()
    if sh is None:
        raise WriteStopped("No Google Sheets access; nothing written.")
    props = sh.sheet_properties()
    match = [p for p in props if p.get("title") == tab]
    if not match:
        raise WriteStopped(f"Tab {tab!r} not found in the spreadsheet.")
    if ctx.cfg.sheets.sheet_id is not None and match[0].get("sheetId") != ctx.cfg.sheets.sheet_id:
        raise WriteStopped(f"Tab {tab!r} has sheetId {match[0].get('sheetId')}, config says {ctx.cfg.sheets.sheet_id}.")
    before = sh.read(f"{tab}!A:V")
    header, rows_before = rows_as_dicts(before)
    if sorted(header) != sorted(SHEET_COLUMNS) or len(header) != len(SHEET_COLUMNS):
        missing = set(SHEET_COLUMNS) - set(header)
        extra = set(header) - set(SHEET_COLUMNS)
        raise WriteStopped(f"Live header differs from the 22-column schema (missing {sorted(missing)}, "
                           f"extra {sorted(extra)}). Nothing written.")
    n_before = len(rows_before)
    pre_dupes = _duplicate_keys(rows_before)
    report: dict[str, Any] = {"rows_before": n_before, "chunks": [], "mismatches": [], "written": 0,
                              "pre_existing_duplicates": len(pre_dupes)}
    first_row = last_row = None
    batch = sorted(batch, key=s09_score.sort_key)
    for chunk in chunks(batch, header, ctx.cfg.sheets.max_rows_per_append, ctx.cfg.sheets.max_bytes_per_append):
        values = [row_values(c, header) for c in chunk]
        rng = _append_once_with_check(ctx, sh, tab, values, header)
        a, b = _range_rows(rng)
        got = sh.read(f"{tab}!A{a}:V{b}")
        bad = compare(values, got, header)
        ctx.log.event("sheet_append", range=rng, rows=len(values), mismatches=len(bad))
        report["chunks"].append({"range": rng, "rows": len(values), "mismatches": len(bad)})
        if bad:
            report["mismatches"] = bad
            raise WriteStopped(f"Read-back mismatch in {rng}: {len(bad)} cell(s). Write stopped.", report)
        for c in chunk:
            ctx.store.mark_written(c, rng)
        report["written"] += len(values)
        first_row = a if first_row is None else first_row
        last_row = b
    # Final full check.
    after = sh.read(f"{tab}!A:V")
    _, rows_after = rows_as_dicts(after)
    ok_count = len(rows_after) == n_before + report["written"]
    new_rows = rows_after[n_before:]
    new_dupes = _new_duplicates(rows_after[:n_before], new_rows)
    exp_prio: dict[str, int] = {}
    for c in batch:
        exp_prio[c.priority] = exp_prio.get(c.priority, 0) + 1
    got_prio: dict[str, int] = {}
    got_dates: dict[str, int] = {}
    for r in new_rows:
        got_prio[str(r.get("priority"))] = got_prio.get(str(r.get("priority")), 0) + 1
        got_dates[str(r.get("collected_date"))] = got_dates.get(str(r.get("collected_date")), 0) + 1
    report.update(
        rows_after=len(rows_after), count_ok=ok_count, priority_counts_ok=(got_prio == exp_prio),
        date_counts_ok=(got_dates == {ctx.run_date: report["written"]} if report["written"] else True),
        new_duplicates=new_dupes,
        sheet_rows=(f"rows {first_row}-{last_row}" if first_row else "none"))
    if not (ok_count and report["priority_counts_ok"] and report["date_counts_ok"] and not new_dupes):
        raise WriteStopped("Final verification failed; see run log.", report)
    return report


def _append_once_with_check(ctx: RunContext, sh, tab: str, values: list[list[Any]], header: list[str]) -> str:
    """Append; on an API error, read the tab tail before one retry so a landed write isn't doubled."""
    n_before = len(sh.read(f"{tab}!A:V"))
    try:
        return sh.append(f"{tab}!A:V", values)
    except Exception as e:  # googleapiclient.errors.HttpError, timeouts
        ctx.log.event("sheet_append_error", error=str(e)[:300])
        now = sh.read(f"{tab}!A:V")
        if len(now) == n_before + len(values) and not compare(values, now[n_before:], header):
            return f"{tab}!A{n_before + 1}:V{n_before + len(values)}"
        if len(now) != n_before:
            raise WriteStopped(f"Append failed and the tab changed size ({n_before} -> {len(now)}); not retrying.")
        return sh.append(f"{tab}!A:V", values)


def _duplicate_keys(rows: list[dict[str, Any]]) -> set[str]:
    seen: set[str] = set()
    dup: set[str] = set()
    for r in rows:
        for k in row_keys(r):
            (dup if k in seen else seen).add(k)
    return dup


def _new_duplicates(old: list[dict[str, Any]], new: list[dict[str, Any]]) -> list[str]:
    old_keys: set[str] = set()
    for r in old:
        old_keys |= row_keys(r)
    out, seen = [], set()
    for r in new:
        ks = row_keys(r)
        hit = (ks & old_keys) | (ks & seen)
        if hit:
            out.append(f"{r.get('company')}: {sorted(hit)[0]}")
        seen |= ks
    return out


def run(ctx: RunContext) -> bool:
    """Returns True when the step is complete (written, or nothing to write)."""
    batch = ctx.candidates({"researched"})
    kept, dupes = dedupe(ctx, batch)
    ctx.store.update_stats(ctx.run_id, duplicates=dupes, to_write=len(kept))
    ctx.log.say(f"Step 10: {dupes} duplicate(s) dropped, {len(kept)} row(s) ready.")
    if not ctx.write:
        ctx.log.say("  Not writing (no --write). Rows stay in the unwritten dedupe base.")
        return False
    if not kept:
        return True
    lock = Path(ctx.cfg.run.state_db).parent / "write.lock"
    try:
        with write_lock(lock):
            report = write(ctx, kept)
    except WriteStopped as e:
        rep = e.args[1] if len(e.args) > 1 else {}
        ctx.store.update_stats(ctx.run_id, write_error=str(e.args[0]), write_report=rep)
        ctx.review.append(f"Sheet write stopped: {e.args[0]}")
        ctx.log.say(f"  Sheet write stopped: {e.args[0]}")
        return False
    ctx.store.update_stats(ctx.run_id, write_report=report)
    ctx.log.say(f"  Wrote {report['written']} row(s): {report['sheet_rows']}; read-back mismatches 0.")
    if report["pre_existing_duplicates"]:
        ctx.review.append(f"{report['pre_existing_duplicates']} duplicate key(s) already existed in the tab before "
                          "this run (not caused by the pipeline); clean up by hand.")
    return True
