"""LLM gateway: one interface, several providers, with caching and token/cost accounting.

Every call asks for a JSON object back (``schema`` = JSON Schema of the expected object).
"""

from __future__ import annotations

import json
import logging
import re
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from app.config import Settings, get_settings
from app.llm.cache import Cache, DiskCache, MemoryCache, NullCache, RedisCache, cache_key
from app.llm.pricing import cost_usd

log = logging.getLogger(__name__)


class LLMError(Exception):
    def __init__(self, kind: str, message: str):
        super().__init__(message)
        self.kind = kind  # timeout | rate_limit | refusal | bad_output | auth | api | connection


@dataclass
class LLMResponse:
    data: dict
    text: str
    model: str
    input_tokens: int
    output_tokens: int
    cost_usd: float
    price_known: bool
    latency_ms: float
    cached: bool = False

    def usage(self) -> dict:
        return {
            "model": self.model,
            "input_tokens": self.input_tokens,
            "output_tokens": self.output_tokens,
            "cost_usd": self.cost_usd,
            "cached": self.cached,
            "latency_ms": round(self.latency_ms, 1),
        }


def parse_json_object(text: str) -> dict:
    """Parse a JSON object, tolerating code fences or prose around it."""
    text = text.strip()
    try:
        v = json.loads(text)
        if isinstance(v, dict):
            return v
    except json.JSONDecodeError:
        pass
    m = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", text, flags=re.S)
    candidates = [m.group(1)] if m else []
    start, end = text.find("{"), text.rfind("}")
    if start != -1 and end > start:
        candidates.append(text[start : end + 1])
    for c in candidates:
        try:
            v = json.loads(c)
            if isinstance(v, dict):
                return v
        except json.JSONDecodeError:
            continue
    raise LLMError("bad_output", f"model did not return a JSON object: {text[:200]!r}")


# ============================================================================ providers
class Provider:
    name = "base"

    def complete(self, system: str, user: str, schema: dict, max_tokens: int) -> tuple[str, int, int]:
        """Return (text, input_tokens, output_tokens)."""
        raise NotImplementedError


# Models that accept the server-side refusal fallback (beta) with fallbacks="default".
_FALLBACK_MODELS = ("claude-fable-5-2", "claude-fable-5-1", "claude-opus-5-5", "claude-opus-5", "claude-sonnet-5-5")


class AnthropicProvider(Provider):
    name = "anthropic"

    def __init__(self, model: str, effort: str, timeout_s: float):
        import anthropic

        self._anthropic = anthropic
        self.client = anthropic.Anthropic(timeout=timeout_s, max_retries=2)
        self.model = model
        self.effort = effort

    def complete(self, system, user, schema, max_tokens):
        a = self._anthropic
        kwargs = dict(
            model=self.model,
            max_tokens=max_tokens,
            system=system,
            messages=[{"role": "user", "content": user}],
            output_config={"effort": self.effort, "format": {"type": "json_schema", "schema": schema}},
        )
        try:
            if self.model in _FALLBACK_MODELS:
                resp = self.client.beta.messages.create(
                    **kwargs, betas=["server-side-fallback-2026-07-01"], fallbacks="default"
                )
            else:
                resp = self.client.messages.create(**kwargs)
        except a.AuthenticationError as e:
            raise LLMError("auth", "Anthropic authentication failed (set ANTHROPIC_API_KEY)") from e
        except a.RateLimitError as e:
            raise LLMError("rate_limit", "Anthropic rate limit reached") from e
        except a.APITimeoutError as e:
            raise LLMError("timeout", "Anthropic request timed out") from e
        except a.BadRequestError as e:
            raise LLMError("api", f"Anthropic rejected the request: {e.message}") from e
        except a.APIStatusError as e:
            raise LLMError("api", f"Anthropic API error {e.status_code}") from e
        except a.APIConnectionError as e:
            raise LLMError("connection", "could not reach the Anthropic API") from e
        if resp.stop_reason == "refusal":
            raise LLMError("refusal", "the model declined to answer this request")
        if resp.stop_reason == "max_tokens":
            raise LLMError("bad_output", "the model's answer was cut off (max_tokens)")
        text = "".join(b.text for b in resp.content if b.type == "text")
        return text, resp.usage.input_tokens, resp.usage.output_tokens


class OpenAIProvider(Provider):
    name = "openai"

    def __init__(self, model: str, timeout_s: float):
        from openai import OpenAI

        self.client = OpenAI(timeout=timeout_s, max_retries=2)
        self.model = model

    def complete(self, system, user, schema, max_tokens):
        import openai

        kwargs = dict(
            model=self.model,
            messages=[{"role": "system", "content": system}, {"role": "user", "content": user}],
            response_format={"type": "json_schema", "json_schema": {"name": "answer", "schema": schema, "strict": True}},
            max_completion_tokens=max_tokens,
        )
        if not self.model.startswith(("o", "gpt-5")):  # reasoning models reject temperature
            kwargs["temperature"] = 0
        try:
            resp = self.client.chat.completions.create(**kwargs)
        except openai.AuthenticationError as e:
            raise LLMError("auth", "OpenAI authentication failed (set OPENAI_API_KEY)") from e
        except openai.RateLimitError as e:
            raise LLMError("rate_limit", "OpenAI rate limit reached") from e
        except openai.APITimeoutError as e:
            raise LLMError("timeout", "OpenAI request timed out") from e
        except openai.APIStatusError as e:
            raise LLMError("api", f"OpenAI API error {e.status_code}") from e
        except openai.APIConnectionError as e:
            raise LLMError("connection", "could not reach the OpenAI API") from e
        choice = resp.choices[0]
        if getattr(choice.message, "refusal", None):
            raise LLMError("refusal", "the model declined to answer this request")
        u = resp.usage
        return choice.message.content or "", u.prompt_tokens if u else 0, u.completion_tokens if u else 0


class OllamaProvider(Provider):
    name = "ollama"

    def __init__(self, model: str, url: str, timeout_s: float):
        import httpx

        self.http = httpx.Client(base_url=url, timeout=timeout_s)
        self.model = model

    def complete(self, system, user, schema, max_tokens):
        import httpx

        try:
            r = self.http.post(
                "/api/chat",
                json={
                    "model": self.model,
                    "stream": False,
                    "format": schema,
                    "options": {"temperature": 0, "num_predict": max_tokens},
                    "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
                },
            )
            r.raise_for_status()
        except httpx.TimeoutException as e:
            raise LLMError("timeout", "Ollama request timed out") from e
        except httpx.HTTPError as e:
            raise LLMError("connection", f"Ollama error: {e}") from e
        body = r.json()
        return body["message"]["content"], body.get("prompt_eval_count", 0), body.get("eval_count", 0)


class FakeProvider(Provider):
    """Deterministic provider for tests and offline demos.

    ``responder(system, user) -> dict | str`` decides the reply. A scripted JSON file
    maps prompt substrings to the reply: ``match`` is one substring or a list that must
    all occur (first matching rule wins).
    """

    name = "fake"

    def __init__(self, responder: Callable[[str, str], dict | str] | None = None, script: Path | None = None):
        self.calls: list[tuple[str, str]] = []
        if responder is None and script is not None:
            rules = json.loads(Path(script).read_text())

            def responder(system, user):
                for rule in rules:
                    needles = rule["match"] if isinstance(rule["match"], list) else [rule["match"]]
                    if all(n in user for n in needles):
                        return rule["reply"]
                return {"reasoning": "no scripted reply", "sql": "SELECT 1"}

        self.responder = responder or (lambda s, u: {"reasoning": "", "sql": "SELECT 1"})

    def complete(self, system, user, schema, max_tokens):
        self.calls.append((system, user))
        reply = self.responder(system, user)
        text = reply if isinstance(reply, str) else json.dumps(reply)
        return text, len(system + user) // 4, len(text) // 4


# ============================================================================== gateway
class LLMGateway:
    def __init__(self, provider: Provider, model: str, cache: Cache | None = None, effort: str = ""):
        self.provider = provider
        self.model = model
        self.effort = effort
        self.cache = cache or NullCache()

    def complete_json(self, system: str, user: str, schema: dict, max_tokens: int = 4096,
                      use_cache: bool = True) -> LLMResponse:
        key = cache_key(self.provider.name, self.model, self.effort, system, user, schema)
        if use_cache:
            hit = self.cache.get(key)
            if hit:
                return LLMResponse(**{**hit, "cached": True, "latency_ms": 0.0})
        t0 = time.perf_counter()
        text, tin, tout = self.provider.complete(system, user, schema, max_tokens)
        latency = (time.perf_counter() - t0) * 1000
        data = parse_json_object(text)
        cost, known = cost_usd(self.provider.name, self.model, tin, tout)
        resp = LLMResponse(data, text, self.model, tin, tout, cost, known, latency)
        if use_cache:
            self.cache.set(key, {k: v for k, v in resp.__dict__.items() if k != "cached"})
        return resp


def make_cache(settings: Settings) -> Cache:
    mode = settings.llm_cache
    if mode == "off":
        return NullCache()
    if mode in ("redis", "auto") and settings.redis_url:
        import redis

        return RedisCache(redis.Redis.from_url(settings.redis_url, socket_timeout=1))
    if mode in ("disk", "auto"):
        return DiskCache(settings.llm_cache_path)
    return MemoryCache()


def make_gateway(settings: Settings | None = None, provider: str | None = None, model: str | None = None) -> LLMGateway:
    s = settings or get_settings()
    name = provider or s.llm_provider
    model = model or s.llm_model
    if name == "anthropic":
        p: Provider = AnthropicProvider(model, s.llm_effort, s.llm_timeout_s)
    elif name == "openai":
        p = OpenAIProvider(model, s.llm_timeout_s)
    elif name == "ollama":
        p = OllamaProvider(model, s.ollama_url, s.llm_timeout_s)
    elif name == "fake":
        p = FakeProvider(script=s.fake_llm_script)
    else:
        raise ValueError(f"unknown LLM provider {name}")
    # Scripted replies are free and change when the script is edited: never serve them from a cache.
    cache = NullCache() if name == "fake" else make_cache(s)
    return LLMGateway(p, model, cache, effort=s.llm_effort if name == "anthropic" else "")
