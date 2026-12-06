"""Web search adapters: Tavily (default), Anthropic web search tool, or Brave Search API.

Results are indexed snapshots: used to find URLs and websites, never numbers.
"""
from __future__ import annotations

import re
import time

import httpx

from .util.logging import EventLog

BRAVE_URL = "https://api.search.brave.com/res/v1/web/search"
TAVILY_URL = "https://api.tavily.com/search"


class SearchUnavailable(Exception):
    pass


class TavilySearch:
    """Tavily Search API. search_depth "basic" costs 1 credit per search (the free plan has 1,000 a month).

    Site restriction uses include_domains, so a "site:" operator in the query is removed.
    `description` is Tavily's text snippet for the result.
    """
    name = "tavily"

    def __init__(self, api_key: str, log: EventLog, max_searches: int, min_delay: float = 0.0,
                 timeout: float = 30) -> None:
        self.log = log
        self.max_searches = max_searches
        self.min_delay = min_delay
        self._last = 0.0
        self.disabled = ""
        self.calls = 0
        self.client = httpx.Client(timeout=timeout, headers={
            "Authorization": f"Bearer {api_key}", "Content-Type": "application/json"})

    def search(self, q: str, count: int = 20, allowed_domains: list[str] | None = None) -> list[dict]:
        if self.disabled:
            raise SearchUnavailable(self.disabled)
        if self.calls >= self.max_searches:
            self.disabled = f"reached sources.search_api.max_searches_per_run ({self.max_searches})"
            raise SearchUnavailable(self.disabled)
        query = re.sub(r"\bsite:\S+\s*", "", q).strip() if allowed_domains else q
        body: dict = {"query": query, "search_depth": "basic", "max_results": max(1, min(count, 20)),
                      "topic": "general", "include_answer": False, "include_raw_content": False,
                      "auto_parameters": False}   # auto_parameters could switch to 2-credit searches
        if allowed_domains:
            body["include_domains"] = allowed_domains
        for attempt in (1, 2):
            wait = self.min_delay - (time.monotonic() - self._last)
            if wait > 0:
                time.sleep(wait)
            self._last = time.monotonic()
            try:
                r = self.client.post(TAVILY_URL, json=body)
            except httpx.HTTPError as e:
                self.log.event("search", provider="tavily", q=query, error=str(e)[:200])
                if attempt == 2:
                    self.disabled = f"Tavily network error: {e}"
                    raise SearchUnavailable(self.disabled) from e
                time.sleep(3.0)
                continue
            self.calls += 1
            st = r.status_code
            if st == 429 and attempt == 1:
                self.log.event("search", provider="tavily", q=query, status=429)
                time.sleep(min(float(r.headers.get("Retry-After") or 5), 60))
                continue
            if st >= 500 and attempt == 1:
                self.log.event("search", provider="tavily", q=query, status=st)
                time.sleep(3.0)
                continue
            if st in (400, 422):          # this query was rejected; the next one may be fine
                self.log.event("search", provider="tavily", q=query, status=st, error=_tavily_error(r))
                return []
            if st != 200:
                why = {401: "API key is wrong or missing", 432: "plan or key credit limit reached",
                       433: "pay-as-you-go limit reached", 429: "rate limited twice"}.get(st, _tavily_error(r))
                self.disabled = f"Tavily returned HTTP {st}: {why}"
                self.log.event("search", provider="tavily", q=query, status=st, disabled=True)
                raise SearchUnavailable(self.disabled)
            data = r.json()
            results = [{"url": x.get("url", ""), "title": x.get("title", ""),
                        "description": x.get("content", "")}
                       for x in data.get("results", []) if x.get("url")]
            self.log.event("search", provider="tavily", q=query, status=st, results=len(results),
                           credits=(data.get("usage") or {}).get("credits"))
            return results
        raise SearchUnavailable("Tavily search failed twice")

    def close(self) -> None:
        self.client.close()


def _tavily_error(r: httpx.Response) -> str:
    try:
        d = r.json().get("detail")
        return str(d.get("error") if isinstance(d, dict) else d)[:200]
    except Exception:
        return r.text[:200]


class BraveSearch:
    name = "brave"

    def __init__(self, api_key: str, log: EventLog, min_delay: float = 1.1, timeout: float = 30) -> None:
        self.log = log
        self.min_delay = min_delay
        self._last = 0.0
        self.disabled = ""
        self.calls = 0
        self.client = httpx.Client(timeout=timeout, headers={
            "Accept": "application/json", "X-Subscription-Token": api_key})

    def search(self, q: str, count: int = 20, allowed_domains: list[str] | None = None) -> list[dict]:
        """Returns [{url, title, description}] (allowed_domains is ignored: the query uses site:). Raises SearchUnavailable when the API stops working."""
        if self.disabled:
            raise SearchUnavailable(self.disabled)
        for attempt in (1, 2):
            wait = self.min_delay - (time.monotonic() - self._last)
            if wait > 0:
                time.sleep(wait)
            self._last = time.monotonic()
            try:
                r = self.client.get(BRAVE_URL, params={"q": q, "count": min(count, 20)})
            except httpx.HTTPError as e:
                self.log.event("search", provider="brave", q=q, error=str(e))
                if attempt == 2:
                    raise SearchUnavailable(f"network error: {e}") from e
                continue
            self.calls += 1
            if r.status_code == 429 and attempt == 1:
                self.log.event("search", provider="brave", q=q, status=429)
                time.sleep(2.0)
                continue
            if r.status_code in (401, 403, 422, 429) or r.status_code >= 500:
                self.disabled = f"Brave Search returned HTTP {r.status_code}"
                self.log.event("search", provider="brave", q=q, status=r.status_code, disabled=True)
                raise SearchUnavailable(self.disabled)
            r.raise_for_status()
            data = r.json()
            results = [{"url": x.get("url", ""), "title": x.get("title", ""),
                        "description": x.get("description", "")}
                       for x in (data.get("web") or {}).get("results", [])]
            self.log.event("search", provider="brave", q=q, status=r.status_code, results=len(results))
            return results
        raise SearchUnavailable("rate limited twice")

    def close(self) -> None:
        self.client.close()


ANTHROPIC_SEARCH_PROMPT = (
    "Use the web_search tool exactly once, with exactly this query and nothing added or removed:\n"
    "{q}\n"
    "Do not answer from memory and do not search again. After the search, reply with the single word: done"
)


class AnthropicWebSearch:
    """Web search through Claude's server-side web_search tool (billed per search plus tokens).

    One Messages request per query. Claude is told to run the query verbatim once (max_uses=1); the
    URLs and titles come from the tool's own result blocks, never from Claude's text, so they are
    real search results. The tool returns no snippet text, so `description` is always empty.
    """
    name = "anthropic"
    TOOL_TYPE = "web_search_20250305"   # basic version: results come back as plain result blocks

    def __init__(self, api_key: str, log: EventLog, model: str, max_searches: int,
                 min_delay: float = 0.0) -> None:
        import anthropic
        self._a = anthropic
        self.client = anthropic.Anthropic(api_key=api_key, max_retries=2)
        self.log = log
        self.model = model
        self.max_searches = max_searches
        self.min_delay = min_delay
        self._last = 0.0
        self.disabled = ""
        self.calls = 0

    def search(self, q: str, count: int = 20, allowed_domains: list[str] | None = None) -> list[dict]:
        if self.disabled:
            raise SearchUnavailable(self.disabled)
        if self.calls >= self.max_searches:
            self.disabled = f"reached sources.search_api.max_searches_per_run ({self.max_searches})"
            raise SearchUnavailable(self.disabled)
        a = self._a
        tool: dict = {"type": self.TOOL_TYPE, "name": "web_search", "max_uses": 1}
        if allowed_domains:
            tool["allowed_domains"] = allowed_domains
        for attempt in (1, 2):
            wait = self.min_delay - (time.monotonic() - self._last)
            if wait > 0:
                time.sleep(wait)
            self._last = time.monotonic()
            try:
                resp = self.client.messages.create(
                    model=self.model, max_tokens=1024, tools=[tool],
                    messages=[{"role": "user", "content": ANTHROPIC_SEARCH_PROMPT.format(q=q)}])
            except (a.AuthenticationError, a.PermissionDeniedError, a.NotFoundError, a.BadRequestError) as e:
                # Bad key, model not available, or web search not enabled for the organization
                # (an admin turns it on in the Claude Console). None of these fix themselves mid-run.
                self.disabled = f"Anthropic web search refused: {type(e).__name__}: {_short(e)}"
                self.log.event("search", provider="anthropic", q=q, error=self.disabled, disabled=True)
                raise SearchUnavailable(self.disabled) from e
            except (a.RateLimitError, a.APIConnectionError, a.InternalServerError) as e:
                self.log.event("search", provider="anthropic", q=q, error=f"{type(e).__name__}: {_short(e)}")
                if attempt == 1:
                    time.sleep(5.0)
                    continue
                self.disabled = f"Anthropic web search unavailable: {type(e).__name__}"
                raise SearchUnavailable(self.disabled) from e
            self.calls += 1
            results, used_q, err = _parse_search_response(resp)
            self.log.event("search", provider="anthropic", model=self.model, q=q, sent_q=used_q,
                           results=len(results), error=err,
                           in_tokens=resp.usage.input_tokens, out_tokens=resp.usage.output_tokens)
            if err in ("too_many_requests", "unavailable") and attempt == 1:
                time.sleep(5.0)
                continue
            if err in ("too_many_requests", "unavailable"):
                self.disabled = f"Anthropic web search error: {err}"
                raise SearchUnavailable(self.disabled)
            return results[:count]
        raise SearchUnavailable("web search failed twice")

    def close(self) -> None:
        self.client.close()


def _short(e: Exception) -> str:
    return str(e).replace("\n", " ")[:200]


def _parse_search_response(resp) -> tuple[list[dict], str, str]:
    """(results, query Claude actually sent, error code or '') from the tool's result blocks."""
    results: list[dict] = []
    used_q, err = "", ""
    seen: set[str] = set()
    for block in resp.content:
        if block.type == "server_tool_use" and block.name == "web_search":
            used_q = (block.input or {}).get("query", "") if isinstance(block.input, dict) else ""
        elif block.type == "web_search_tool_result":
            content = block.content
            if isinstance(content, list):
                for r in content:
                    if getattr(r, "type", "") == "web_search_result" and r.url not in seen:
                        seen.add(r.url)
                        results.append({"url": r.url, "title": r.title or "", "description": "",
                                        "page_age": r.page_age or ""})
            else:
                err = getattr(content, "error_code", "") or "error"
    return results, used_q, err
