"""Google Sheets access for the Candidates tab only: read header, read range, append, read back.

The client refuses any range that does not start with 'Candidates!'. It never updates or clears
cells, never uploads files over the spreadsheet, and never touches the Leads or Scoring tabs.
"""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Protocol

SCOPES = ["https://www.googleapis.com/auth/spreadsheets"]
TAB = "Candidates"


class SheetsError(Exception):
    pass


def _check_range(rng: str) -> None:
    if not rng.startswith(f"{TAB}!") and not rng.startswith(f"'{TAB}'!"):
        raise SheetsError(f"Refusing range outside the Candidates tab: {rng}")


class SheetsBackend(Protocol):
    def sheet_properties(self) -> list[dict]: ...
    def read(self, rng: str) -> list[list[Any]]: ...
    def append(self, rng: str, rows: list[list[Any]]) -> str: ...


class GoogleSheets:
    def __init__(self, spreadsheet_id: str, credentials_path: str | None, token_path: str | None) -> None:
        from googleapiclient.discovery import build
        creds = None
        if credentials_path:
            info = json.loads(Path(credentials_path).read_text())
            if info.get("type") == "service_account":
                from google.oauth2 import service_account
                creds = service_account.Credentials.from_service_account_info(info, scopes=SCOPES)
        if creds is None and token_path:
            creds = _load_oauth_token(Path(token_path))
        if creds is None:
            raise SheetsError("No usable Google credentials (service account JSON or OAuth token).")
        self.sid = spreadsheet_id
        self.svc = build("sheets", "v4", credentials=creds, cache_discovery=False)

    def sheet_properties(self) -> list[dict]:
        r = self.svc.spreadsheets().get(spreadsheetId=self.sid, fields="sheets.properties").execute()
        return [s["properties"] for s in r.get("sheets", [])]

    def read(self, rng: str) -> list[list[Any]]:
        _check_range(rng)
        r = self.svc.spreadsheets().values().get(
            spreadsheetId=self.sid, range=rng, valueRenderOption="UNFORMATTED_VALUE").execute()
        return r.get("values", [])

    def append(self, rng: str, rows: list[list[Any]]) -> str:
        _check_range(rng)
        r = self.svc.spreadsheets().values().append(
            spreadsheetId=self.sid, range=rng, valueInputOption="RAW", insertDataOption="INSERT_ROWS",
            body={"values": rows}).execute()
        return r["updates"]["updatedRange"]


class FakeSheets:
    """In-memory Candidates tab for --offline runs and tests. Optionally backed by a JSON file."""

    def __init__(self, header: list[str], rows: list[list[Any]] | None = None, path: Path | None = None) -> None:
        self.path = path
        if path and path.exists():
            self.grid = json.loads(path.read_text())
        else:
            self.grid = [list(header)] + [list(r) for r in (rows or [])]

    def sheet_properties(self) -> list[dict]:
        return [{"title": TAB, "sheetId": 0}, {"title": "Leads", "sheetId": 1}]

    def read(self, rng: str) -> list[list[Any]]:
        _check_range(rng)
        m = re.search(r"!A(\d+)?:V(\d+)?$", rng)
        if not m or (m.group(1) is None and m.group(2) is None):
            return [list(r) for r in self.grid]
        a, b = int(m.group(1)), int(m.group(2))
        return [list(r) for r in self.grid[a - 1: b]]

    def append(self, rng: str, rows: list[list[Any]]) -> str:
        _check_range(rng)
        start = len(self.grid) + 1
        self.grid.extend([list(r) for r in rows])
        if self.path:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.path.write_text(json.dumps(self.grid))
        return f"{TAB}!A{start}:V{start + len(rows) - 1}"


SIGN_IN_HINT = "docker compose run --rm --service-ports warekits sheets-auth"


def _load_oauth_token(token_file: Path):
    """Load the saved sign-in, refresh it if needed and save the refreshed token back."""
    from google.auth.exceptions import RefreshError
    from google.auth.transport.requests import Request
    from google.oauth2.credentials import Credentials
    try:
        creds = Credentials.from_authorized_user_file(str(token_file), SCOPES)
    except (ValueError, json.JSONDecodeError) as e:
        raise SheetsError(f"Saved Google sign-in is unreadable ({e}). Sign in again: {SIGN_IN_HINT}") from e
    if not creds.valid:
        if not creds.refresh_token:
            raise SheetsError(f"Saved Google sign-in has no refresh token. Sign in again: {SIGN_IN_HINT}")
        try:
            creds.refresh(Request())
        except RefreshError as e:
            raise SheetsError("Google sign-in expired or was revoked (if the OAuth app is still in "
                              f"'Testing', Google ends sign-ins after 7 days). Sign in again: {SIGN_IN_HINT}") from e
        try:
            _save_token(creds, token_file)
        except OSError:
            pass  # read-only mount: the refresh token still works next run
    return creds


def _save_token(creds, token_file: Path) -> None:
    token_file.parent.mkdir(parents=True, exist_ok=True)
    tmp = token_file.with_suffix(".tmp")
    tmp.write_text(creds.to_json())
    tmp.chmod(0o600)
    tmp.replace(token_file)


def oauth_sign_in(client_secrets: Path, token_file: Path, port: int = 8765) -> None:
    """One-time Google sign-in (OAuth desktop client). Saves a refresh token so later runs need no login.

    In Docker, open the printed URL in your own browser; Google sends you back to localhost:8765,
    which docker compose forwards into the container (run with --service-ports).
    """
    from google_auth_oauthlib.flow import InstalledAppFlow
    flow = InstalledAppFlow.from_client_secrets_file(str(client_secrets), SCOPES)
    creds = flow.run_local_server(
        host="localhost", bind_addr="0.0.0.0", port=port, open_browser=False,
        access_type="offline", prompt="consent",  # always return a refresh token
        authorization_prompt_message="Open this link in your browser and sign in with Google:\n{url}",
        success_message="Signed in. You can close this tab and go back to the terminal.")
    if not creds.refresh_token:
        raise SheetsError("Google did not return a refresh token; run sheets-auth again.")
    _save_token(creds, token_file)
    print(f"Signed in. Saved the Google sign-in to {token_file}; later runs will not ask again.")
