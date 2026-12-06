"""Everything a step needs: config, store, run id, flags, lazily built clients."""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .ai.client import AIClient
from .config import Config
from .fetching import Fetcher
from .models import SHEET_COLUMNS, Candidate
from .search import AnthropicWebSearch, BraveSearch, TavilySearch
from .sheets.client import FakeSheets, GoogleSheets, SheetsBackend, SheetsError
from .store import Store
from .util.logging import EventLog

FIXTURES = Path("tests/fixtures")


@dataclass
class RunContext:
    cfg: Config
    store: Store
    run_id: str
    run_date: str
    log: EventLog
    secrets: dict[str, str | None]
    ai: AIClient
    offline: bool = False
    dry_run: bool = False
    write: bool = False
    limit: int | None = None
    review: list[str] = field(default_factory=list)          # things the user must look at
    conditions: list[str] = field(default_factory=list)      # target profile and run conditions, for the log
    _fetcher: Fetcher | None = None
    _search: TavilySearch | AnthropicWebSearch | BraveSearch | None = None
    _search_tried: bool = False
    _sheets: SheetsBackend | None = None
    _sheets_tried: bool = False
    sheet_rows_cache: list[list[Any]] | None = None

    # ---- clients ----
    def fetcher(self) -> Fetcher:
        if self._fetcher is None:
            self._fetcher = Fetcher(self.cfg, self.store, self.log, offline=self.offline,
                                    fixtures_dir=FIXTURES / "pages")
        return self._fetcher

    def search(self) -> TavilySearch | AnthropicWebSearch | BraveSearch | None:
        if not self._search_tried:
            self._search_tried = True
            sa = self.cfg.sources.search_api
            if not self.offline and sa.enabled:
                if sa.provider == "tavily" and self.secrets.get("SEARCH_API_KEY"):
                    self._search = TavilySearch(self.secrets["SEARCH_API_KEY"], self.log,
                                                sa.max_searches_per_run, sa.min_delay_seconds)
                elif sa.provider == "anthropic" and self.secrets.get("ANTHROPIC_API_KEY"):
                    self._search = AnthropicWebSearch(self.secrets["ANTHROPIC_API_KEY"], self.log, sa.model,
                                                      sa.max_searches_per_run, sa.min_delay_seconds)
                elif sa.provider == "brave" and self.secrets.get("SEARCH_API_KEY"):
                    self._search = BraveSearch(self.secrets["SEARCH_API_KEY"], self.log,
                                               min_delay=max(sa.min_delay_seconds, 1.1))
        if self._search and self._search.disabled:
            return None
        return self._search

    def sheets(self) -> SheetsBackend | None:
        if not self._sheets_tried:
            self._sheets_tried = True
            if self.offline:
                self._sheets = FakeSheets(SHEET_COLUMNS, path=Path(self.cfg.run.state_db).parent / "offline_sheet.json")
            elif self.cfg.sheets.spreadsheet_id.startswith("YOUR_"):
                msg = "Google Sheets skipped: set sheets.spreadsheet_id in config.yaml (ask the project owner for it)."
                self.log.say(msg)
                self.review.append(msg)
            elif self.secrets.get("GOOGLE_CREDENTIALS_PATH") or self.secrets.get("GOOGLE_TOKEN_PATH"):
                try:
                    self._sheets = GoogleSheets(self.cfg.sheets.spreadsheet_id,
                                                self.secrets.get("GOOGLE_CREDENTIALS_PATH"),
                                                self.secrets.get("GOOGLE_TOKEN_PATH"))
                except (SheetsError, OSError, ValueError) as e:
                    self.log.say(f"Google Sheets not available: {e}")
                    self.review.append(f"Google Sheets not available: {e}")
        return self._sheets

    def sheet_rows(self) -> list[list[Any]] | None:
        """The whole Candidates tab (header first), read once per run for dedupe. None if no access."""
        if self.sheet_rows_cache is None:
            sh = self.sheets()
            if sh is None:
                return None
            try:
                self.sheet_rows_cache = sh.read(f"{self.cfg.sheets.tab}!A:V")
            except Exception as e:  # googleapiclient HttpError and friends
                self.log.say(f"Could not read the Candidates tab: {e}")
                self.review.append(f"Could not read the Candidates tab: {e}")
                return None
        return self.sheet_rows_cache

    # ---- candidates ----
    def candidates(self, statuses: set[str] | None = None) -> list[Candidate]:
        return self.store.candidates(self.run_id, statuses)

    def save(self, c: Candidate) -> None:
        self.store.save(c)

    def close(self) -> None:
        if self._fetcher:
            self._fetcher.close()
        if self._search:
            self._search.close()
