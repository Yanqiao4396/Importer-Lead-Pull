"""One SQLite database for every run: runs, pages (raw cache), candidates, AI calls and cache, written rows."""
from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterable

from .models import Candidate, DiscoveredUrl, PageRecord

SCHEMA = """
CREATE TABLE IF NOT EXISTS runs (
  run_id TEXT PRIMARY KEY, started_at TEXT, run_date TEXT, step_done INTEGER DEFAULT 0,
  status TEXT, flags TEXT, queries TEXT, stats TEXT DEFAULT '{}'
);
CREATE TABLE IF NOT EXISTS discovered (
  run_id TEXT, url TEXT, adapter TEXT, query TEXT, found_at TEXT, title TEXT,
  PRIMARY KEY (run_id, url)
);
CREATE TABLE IF NOT EXISTS pages (
  url TEXT PRIMARY KEY, status INTEGER, headers TEXT, text TEXT, html TEXT, fetched_at TEXT,
  via TEXT, block_detected INTEGER, block_reason TEXT, not_company INTEGER, freshness TEXT
);
CREATE TABLE IF NOT EXISTS candidates (
  candidate_id TEXT PRIMARY KEY, run_id TEXT, status TEXT, data TEXT, updated_at TEXT
);
CREATE INDEX IF NOT EXISTS candidates_run ON candidates(run_id);
CREATE INDEX IF NOT EXISTS candidates_status ON candidates(status);
CREATE TABLE IF NOT EXISTS ai_cache (key TEXT PRIMARY KEY, step TEXT, model TEXT, response TEXT, created_at TEXT);
CREATE TABLE IF NOT EXISTS ai_calls (
  id INTEGER PRIMARY KEY AUTOINCREMENT, run_id TEXT, candidate_id TEXT, step TEXT, model TEXT,
  input_hash TEXT, cache_hit INTEGER, raw_output TEXT, valid INTEGER, error TEXT, latency_ms INTEGER, ts TEXT
);
CREATE TABLE IF NOT EXISTS written_rows (
  candidate_id TEXT PRIMARY KEY, run_id TEXT, sheet_range TEXT, written_at TEXT
);
"""


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class Store:
    def __init__(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(str(path))
        self.db.row_factory = sqlite3.Row
        self.db.executescript(SCHEMA)
        self.db.commit()

    # ---- runs ----
    def create_run(self, run_id: str, run_date: str, flags: dict) -> None:
        self.db.execute("INSERT INTO runs (run_id, started_at, run_date, status, flags) VALUES (?,?,?,?,?)",
                        (run_id, _now(), run_date, "running", json.dumps(flags)))
        self.db.commit()

    def get_run(self, run_id: str) -> sqlite3.Row | None:
        return self.db.execute("SELECT * FROM runs WHERE run_id=?", (run_id,)).fetchone()

    def runs_on_date(self, run_date: str) -> list[str]:
        return [r["run_id"] for r in self.db.execute(
            "SELECT run_id FROM runs WHERE run_date=? ORDER BY started_at", (run_date,))]

    def set_step_done(self, run_id: str, step: int) -> None:
        self.db.execute("UPDATE runs SET step_done=? WHERE run_id=?", (step, run_id))
        self.db.commit()

    def set_run_status(self, run_id: str, status: str) -> None:
        self.db.execute("UPDATE runs SET status=? WHERE run_id=?", (status, run_id))
        self.db.commit()

    def set_queries(self, run_id: str, queries: list[dict]) -> None:
        self.db.execute("UPDATE runs SET queries=? WHERE run_id=?", (json.dumps(queries), run_id))
        self.db.commit()

    def get_stats(self, run_id: str) -> dict[str, Any]:
        r = self.get_run(run_id)
        return json.loads(r["stats"] or "{}") if r else {}

    def update_stats(self, run_id: str, **kv: Any) -> None:
        s = self.get_stats(run_id)
        s.update(kv)
        self.db.execute("UPDATE runs SET stats=? WHERE run_id=?", (json.dumps(s, default=str), run_id))
        self.db.commit()

    # ---- discovered urls ----
    def add_discovered(self, run_id: str, d: DiscoveredUrl) -> bool:
        cur = self.db.execute(
            "INSERT OR IGNORE INTO discovered (run_id,url,adapter,query,found_at,title) VALUES (?,?,?,?,?,?)",
            (run_id, d.url, d.adapter, d.query, d.found_at, d.title))
        self.db.commit()
        return cur.rowcount > 0

    def discovered(self, run_id: str) -> list[DiscoveredUrl]:
        return [DiscoveredUrl(url=r["url"], adapter=r["adapter"], query=r["query"] or "",
                              found_at=r["found_at"] or "", title=r["title"] or "")
                for r in self.db.execute("SELECT * FROM discovered WHERE run_id=?", (run_id,))]

    # ---- pages ----
    def get_page(self, url: str, ttl_days: int) -> PageRecord | None:
        r = self.db.execute("SELECT * FROM pages WHERE url=?", (url,)).fetchone()
        if not r:
            return None
        fetched = datetime.fromisoformat(r["fetched_at"])
        if datetime.now(timezone.utc) - fetched > timedelta(days=ttl_days):
            return None
        return PageRecord(url=r["url"], status=r["status"], headers=json.loads(r["headers"] or "{}"),
                          text=r["text"] or "", html=r["html"] or "", fetched_at=r["fetched_at"],
                          via=r["via"], block_detected=bool(r["block_detected"]),
                          block_reason=r["block_reason"] or "", not_company=bool(r["not_company"]),
                          freshness=r["freshness"], from_cache=True)

    def put_page(self, p: PageRecord) -> None:
        self.db.execute(
            "INSERT OR REPLACE INTO pages VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (p.url, p.status, json.dumps(p.headers), p.text, p.html, p.fetched_at, p.via,
             int(p.block_detected), p.block_reason, int(p.not_company), p.freshness))
        self.db.commit()

    def purge_raw_cache(self, retention_days: int) -> int:
        cutoff = (datetime.now(timezone.utc) - timedelta(days=retention_days)).isoformat()
        cur = self.db.execute("DELETE FROM pages WHERE fetched_at < ?", (cutoff,))
        self.db.commit()
        return cur.rowcount

    # ---- candidates ----
    def save(self, c: Candidate) -> None:
        self.db.execute("INSERT OR REPLACE INTO candidates VALUES (?,?,?,?,?)",
                        (c.candidate_id, c.run_id, c.status, c.model_dump_json(), _now()))
        self.db.commit()

    def save_many(self, cs: Iterable[Candidate]) -> None:
        for c in cs:
            self.db.execute("INSERT OR REPLACE INTO candidates VALUES (?,?,?,?,?)",
                            (c.candidate_id, c.run_id, c.status, c.model_dump_json(), _now()))
        self.db.commit()

    def candidates(self, run_id: str, statuses: set[str] | None = None) -> list[Candidate]:
        rows = self.db.execute("SELECT data, status FROM candidates WHERE run_id=?", (run_id,)).fetchall()
        out = [Candidate.model_validate_json(r["data"]) for r in rows if statuses is None or r["status"] in statuses]
        return out

    def unwritten_from_other_runs(self, run_id: str) -> list[Candidate]:
        rows = self.db.execute("SELECT data FROM candidates WHERE run_id<>? AND status='researched'", (run_id,))
        return [Candidate.model_validate_json(r["data"]) for r in rows]

    def known_profile_urls(self, exclude_run: str) -> set[str]:
        """Profile URLs of researched-but-unwritten or written records from other runs."""
        out: set[str] = set()
        for r in self.db.execute(
                "SELECT data FROM candidates WHERE run_id<>? AND status IN ('researched','written')", (exclude_run,)):
            c = Candidate.model_validate_json(r["data"])
            out.update(c.profile_urls or ([c.trade_profile_url] if c.trade_profile_url else []))
        return out

    # ---- AI ----
    def ai_cache_get(self, key: str) -> Any | None:
        r = self.db.execute("SELECT response FROM ai_cache WHERE key=?", (key,)).fetchone()
        return json.loads(r["response"]) if r else None

    def ai_cache_put(self, key: str, step: str, model: str, response: Any) -> None:
        self.db.execute("INSERT OR REPLACE INTO ai_cache VALUES (?,?,?,?,?)",
                        (key, step, model, json.dumps(response), _now()))
        self.db.commit()

    def log_ai_call(self, **kv: Any) -> None:
        cols = ["run_id", "candidate_id", "step", "model", "input_hash", "cache_hit", "raw_output",
                "valid", "error", "latency_ms"]
        vals = [kv.get(k) for k in cols]
        self.db.execute(f"INSERT INTO ai_calls ({','.join(cols)},ts) VALUES ({','.join('?' * len(cols))},?)",
                        (*vals, _now()))
        self.db.commit()

    def ai_call_counts(self, run_id: str) -> dict[str, int]:
        r = self.db.execute(
            "SELECT SUM(CASE WHEN cache_hit=0 THEN 1 ELSE 0 END) made, SUM(cache_hit) cached, "
            "SUM(CASE WHEN valid=0 THEN 1 ELSE 0 END) invalid FROM ai_calls WHERE run_id=?", (run_id,)).fetchone()
        return {"made": r["made"] or 0, "cached": r["cached"] or 0, "invalid": r["invalid"] or 0}

    # ---- written ----
    def mark_written(self, c: Candidate, sheet_range: str) -> None:
        c.status = "written"
        self.db.execute("INSERT OR REPLACE INTO written_rows VALUES (?,?,?,?)",
                        (c.candidate_id, c.run_id, sheet_range, _now()))
        self.save(c)
