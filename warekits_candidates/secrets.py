"""API keys: read from environment variables, otherwise asked for once at the start of a run.

Google uses a one-time sign-in instead (`warekits sheets-auth`), saved as a refresh token.

Typed keys are kept in memory for that run only. They are never written to disk, the config,
the run database or the logs.
"""
from __future__ import annotations

import getpass
import os
import sys

from .config import Config


def _ask(prompt: str, secret: bool = True) -> str | None:
    if not sys.stdin.isatty():
        return None
    try:
        v = getpass.getpass(prompt) if secret else input(prompt)
    except (EOFError, KeyboardInterrupt):
        print()
        return None
    return v.strip() or None


def collect_secrets(cfg: Config, *, need_ai: bool, need_search: bool, need_sheets: bool) -> dict[str, str | None]:
    out: dict[str, str | None] = {}
    asked = False

    def env(*names: str) -> str | None:
        for n in names:
            v = os.environ.get(n, "").strip()
            if v:
                return v
        return None

    if need_ai:
        out["ANTHROPIC_API_KEY"] = env("ANTHROPIC_API_KEY")
        if not out["ANTHROPIC_API_KEY"]:
            asked = True
            out["ANTHROPIC_API_KEY"] = _ask(
                "Anthropic API key for the AI steps (Enter to skip; AI steps then use their fallbacks): ")
    if need_search:
        provider = cfg.sources.search_api.provider
        names = ("TAVILY_API_KEY",) if provider == "tavily" else ("SEARCH_API_KEY", "BRAVE_SEARCH_API_KEY")
        label = "Tavily" if provider == "tavily" else "Brave Search"
        out["SEARCH_API_KEY"] = env(*names)
        if not out["SEARCH_API_KEY"]:
            asked = True
            out["SEARCH_API_KEY"] = _ask(
                f"{label} API key (Enter to skip; discovery then needs a seed file, websites stay unconfirmed): ")
    if need_sheets:
        path = env("GOOGLE_APPLICATION_CREDENTIALS") or (
            str(cfg.sheets.credentials_file) if cfg.sheets.credentials_file and cfg.sheets.credentials_file.exists()
            else None)
        token = cfg.sheets.oauth_token_file if cfg.sheets.oauth_token_file and cfg.sheets.oauth_token_file.exists() else None
        if not path and not token:
            print("Not signed in to Google, so this run cannot read or write the Sheet. Sign in once with:\n"
                  "  docker compose run --rm --service-ports warekits sheets-auth", file=sys.stderr)
        out["GOOGLE_CREDENTIALS_PATH"] = path
        out["GOOGLE_TOKEN_PATH"] = str(token) if token else None
    if asked:
        print("Keys typed here are used for this run only and are not saved.", file=sys.stderr)
    return out
