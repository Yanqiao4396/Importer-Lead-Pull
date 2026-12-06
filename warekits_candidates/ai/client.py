"""One AI wrapper for the three judgment steps: caching, one retry, schema validation, call cap, fallbacks.

Pluggable: the wrapper talks to a Provider. To add another provider, write a class with a
`complete(model, system, user, schema) -> (text, served_model)` method and register a factory in
PROVIDERS. To unplug AI entirely set `ai.provider: none` (or run with --no-ai); to unplug one step
set `ai.steps.<step>: false`. Every unplugged or failed call takes the step's conservative fallback.
"""
from __future__ import annotations

import hashlib
import json
import time
from importlib import resources
from typing import Any, Callable, Protocol

from pydantic import BaseModel, ValidationError

from ..config import Config
from ..models import AiResult
from ..store import Store
from ..util.logging import EventLog
from .schemas import JSON_SCHEMAS, MODELS


class ProviderError(Exception):
    pass


class ProviderDisabled(ProviderError):
    """The provider cannot work for the rest of the run (bad key, no access)."""


class Provider(Protocol):
    name: str

    def complete(self, *, model: str, system: str, user: str, schema: dict) -> tuple[str, str]: ...


class AnthropicProvider:
    """Claude through the official anthropic SDK, JSON-schema structured output.

    Claude Opus 5.5 rejects forced tool_choice, so the schema goes in output_config.format.
    Thinking is adaptive by default on this model; effort is set explicitly.
    With refusal_fallback on, a declined request is re-run server-side on a fallback model.
    """
    name = "anthropic"

    def __init__(self, api_key: str, effort: str, refusal_fallback: bool) -> None:
        import anthropic
        self._anthropic = anthropic
        self.client = anthropic.Anthropic(api_key=api_key)
        self.effort = effort
        self.refusal_fallback = refusal_fallback

    def complete(self, *, model: str, system: str, user: str, schema: dict) -> tuple[str, str]:
        a = self._anthropic
        kwargs: dict[str, Any] = dict(
            model=model, max_tokens=16000, system=system,
            messages=[{"role": "user", "content": user}],
            output_config={"effort": self.effort, "format": {"type": "json_schema", "schema": schema}},
        )
        try:
            if self.refusal_fallback:
                resp = self.client.beta.messages.create(
                    **kwargs, betas=["server-side-fallback-2026-07-01"], fallbacks="default")
            else:
                resp = self.client.messages.create(**kwargs)
        except a.AuthenticationError as e:
            raise ProviderDisabled(f"Anthropic API key rejected: {e.message}") from e
        except a.PermissionDeniedError as e:
            raise ProviderDisabled(f"Anthropic API key lacks access: {e.message}") from e
        except a.NotFoundError as e:
            raise ProviderDisabled(f"Model not found ({model}): {e.message}") from e
        except a.BadRequestError as e:
            raise ProviderError(f"Bad request: {e.message}") from e
        except a.RateLimitError as e:
            raise ProviderError("Rate limited after SDK retries") from e
        except a.APIStatusError as e:
            raise ProviderError(f"API error {e.status_code}: {e.message}") from e
        except a.APIConnectionError as e:
            raise ProviderError(f"Network error: {e}") from e
        if resp.stop_reason == "refusal":
            cat = getattr(getattr(resp, "stop_details", None), "category", None)
            raise ProviderError(f"Model declined (refusal, category={cat})")
        if resp.stop_reason == "max_tokens":
            raise ProviderError("Output cut off at max_tokens")
        text = next((b.text for b in resp.content if getattr(b, "type", "") == "text"), "")
        if not text:
            raise ProviderError("No text block in response")
        return text, resp.model


class FixtureProvider:
    """Recorded replies for --offline runs: tests/fixtures/ai/<step>/<company-slug>.json."""
    name = "fixture"

    def __init__(self, root) -> None:
        from pathlib import Path
        self.root = Path(root)

    def complete(self, *, model: str, system: str, user: str, schema: dict) -> tuple[str, str]:
        import re
        step = next((k for k, v in JSON_SCHEMAS.items() if v is schema), "")
        m = re.search(r"<company>(.*?)</company>", user, re.S)
        slug = re.sub(r"[^a-z0-9]+", "-", (m.group(1) if m else "").lower()).strip("-")
        f = self.root / step / f"{slug}.json"
        if not f.exists():
            raise ProviderError(f"no recorded AI reply {f}")
        return f.read_text(encoding="utf-8"), f"fixture:{model}"


PROVIDERS: dict[str, Callable[[Config, dict[str, str | None]], Provider | None]] = {
    "anthropic": lambda cfg, secrets: (AnthropicProvider(secrets["ANTHROPIC_API_KEY"], cfg.ai.effort,
                                                         cfg.ai.refusal_fallback)
                                       if secrets.get("ANTHROPIC_API_KEY") else None),
    "none": lambda cfg, secrets: None,
}


def make_provider(cfg: Config, secrets: dict[str, str | None], no_ai: bool) -> Provider | None:
    if no_ai:
        return None
    factory = PROVIDERS.get(cfg.ai.provider)
    if factory is None:
        raise ValueError(f"Unknown ai.provider {cfg.ai.provider!r}. Known: {', '.join(PROVIDERS)}")
    return factory(cfg, secrets)


def load_prompt(step: str) -> str:
    return resources.files("warekits_candidates.ai").joinpath(f"prompts/{step}.md").read_text(encoding="utf-8")


class AIClient:
    def __init__(self, cfg: Config, store: Store, log: EventLog, run_id: str, provider: Provider | None) -> None:
        self.cfg, self.store, self.log, self.run_id = cfg, store, log, run_id
        self.provider = provider
        self.calls_made = 0
        self.fallbacks: dict[str, int] = {}
        self.disabled_reason = "" if provider else "AI off (no provider, no key, or --no-ai)"

    def step_enabled(self, step: str) -> bool:
        return self.provider is not None and getattr(self.cfg.ai.steps, step, False) and bool(self.cfg.ai.model_for(step))

    def _fallback(self, step: str, reason: str, model: str = "", h: str = "") -> tuple[None, AiResult]:
        self.fallbacks[reason] = self.fallbacks.get(reason, 0) + 1
        return None, AiResult(model=model, input_hash=h, valid=False, fallback=True, reason=reason)

    def ask(self, step: str, candidate_id: str, company: str, evidence: dict) -> tuple[BaseModel | None, AiResult]:
        model = self.cfg.ai.model_for(step)
        if not self.step_enabled(step):
            if self.provider is None:
                why = self.disabled_reason or "AI off"
            elif not model:
                why = "no model set (ai.model)"
            else:
                why = f"ai.steps.{step} is off"
            return self._fallback(step, why, model)
        system = load_prompt(step)
        ev_json = json.dumps(evidence, sort_keys=True, ensure_ascii=False, default=str)
        h = hashlib.sha256(ev_json.encode()).hexdigest()
        key = hashlib.sha256(f"{step}|{model}|{self.cfg.ai.effort}|{system}|{h}".encode()).hexdigest()
        schema_model = MODELS[step]

        cached = self.store.ai_cache_get(key)
        if cached is not None:
            try:
                out = schema_model.model_validate(cached)
                self.store.log_ai_call(run_id=self.run_id, candidate_id=candidate_id, step=step, model=model,
                                       input_hash=h, cache_hit=1, raw_output=json.dumps(cached), valid=1)
                self.log.event("ai_call", step=step, model=model, cache_hit=True, valid=True)
                return out, AiResult(model=model, input_hash=h, raw=cached, valid=True, fallback=False)
            except ValidationError:
                pass

        if self.calls_made >= self.cfg.ai.max_calls_per_run:
            return self._fallback(step, "ai.max_calls_per_run reached", model, h)

        user = (f"<company>{company}</company>\n<evidence>\n{ev_json}\n</evidence>\n"
                "Answer with the JSON object only.")
        last_err = ""
        for attempt in (1, 2):
            if self.calls_made >= self.cfg.ai.max_calls_per_run:
                return self._fallback(step, "ai.max_calls_per_run reached", model, h)
            msg = user if attempt == 1 else (
                f"{user}\n\nYour previous answer failed validation: {last_err}\nReturn a corrected JSON object.")
            t0 = time.monotonic()
            self.calls_made += 1
            raw_text, served = "", model
            try:
                raw_text, served = self.provider.complete(model=model, system=system, user=msg,
                                                          schema=JSON_SCHEMAS[step])
                data = json.loads(raw_text)
                out = schema_model.model_validate(data)
            except ProviderDisabled as e:
                self.provider = None
                self.disabled_reason = str(e)
                self.log.say(f"AI turned off for the rest of this run: {e}")
                self._log_call(candidate_id, step, model, h, raw_text, False, str(e), t0)
                return self._fallback(step, str(e), model, h)
            except ProviderError as e:
                self._log_call(candidate_id, step, model, h, raw_text, False, str(e), t0)
                return self._fallback(step, f"AI error: {e}", model, h)
            except (json.JSONDecodeError, ValidationError) as e:
                last_err = str(e)[:800]
                self._log_call(candidate_id, step, model, h, raw_text, False, last_err, t0)
                continue
            self._log_call(candidate_id, step, served, h, raw_text, True, "", t0)
            self.store.ai_cache_put(key, step, model, data)
            return out, AiResult(model=served, input_hash=h, raw=data, valid=True, fallback=False)
        return self._fallback(step, "AI output invalid twice", model, h)

    def _log_call(self, cid: str, step: str, model: str, h: str, raw: str, valid: bool, err: str, t0: float) -> None:
        ms = int((time.monotonic() - t0) * 1000)
        self.store.log_ai_call(run_id=self.run_id, candidate_id=cid, step=step, model=model, input_hash=h,
                               cache_hit=0, raw_output=raw, valid=int(valid), error=err, latency_ms=ms)
        self.log.event("ai_call", step=step, model=model, cache_hit=False, valid=valid, error=err, latency_ms=ms)
