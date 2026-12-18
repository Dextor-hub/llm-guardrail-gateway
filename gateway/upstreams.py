"""Upstream model providers.

mock          - in-process fake model. Deterministic output, optional failure
                rate so the fallback path can be shown without real outages.
openai_compat - any server speaking /v1/chat/completions (Ollama, vLLM,
                LM Studio, or our own mock_server.py).
anthropic     - Claude through the official anthropic SDK. Only registered
                when ANTHROPIC_API_KEY is set.
"""
from __future__ import annotations

import asyncio
import hashlib
import os
import random
from dataclasses import dataclass

import httpx

from .config import ModelRoute


class UpstreamError(Exception):
    pass


@dataclass
class UpstreamResult:
    text: str
    prompt_tokens: int
    completion_tokens: int
    finish_reason: str = "stop"


def estimate_tokens(text: str) -> int:
    # Rough rule of thumb (about 4 characters per token for English). Only
    # used for the mock and for the pre-call budget estimate; real upstreams
    # report their own counts and those are what we bill.
    return max(1, round(len(text) / 4))


def messages_text(messages: list[dict]) -> str:
    return "\n".join(content_text(m.get("content")) for m in messages)


def content_text(content) -> str:
    if content is None:
        return ""
    if isinstance(content, str):
        return content
    parts = []
    for p in content:
        if isinstance(p, dict) and p.get("type") == "text":
            parts.append(p.get("text", ""))
    return "\n".join(parts)


_REPLIES = [
    "Here is a short answer based on what you sent.",
    "Summary: the request looks routine and can be handled as asked.",
    "I would start by checking the inputs, then the edge cases.",
    "Noted. Three points stand out from the text above.",
]

_rng = random.Random(42)


def mock_reply(model: str, messages: list[dict]) -> UpstreamResult:
    """Same input gives the same output, every time."""
    last_user = next((content_text(m.get("content")) for m in reversed(messages) if m.get("role") == "user"), "")
    h = int(hashlib.sha256(last_user.encode()).hexdigest(), 16)
    words = last_user.split()
    preview = " ".join(words[:12]) + (" ..." if len(words) > 12 else "")
    text = f"[{model}] {_REPLIES[h % len(_REPLIES)]} You wrote {len(words)} words, starting: \"{preview}\""
    return UpstreamResult(text, estimate_tokens(messages_text(messages)), estimate_tokens(text))


class MockUpstream:
    def __init__(self, latency_ms: float | None = None):
        self.latency_ms = float(os.environ.get("MOCK_LATENCY_MS", "0")) if latency_ms is None else latency_ms

    async def complete(self, route: ModelRoute, messages, params) -> UpstreamResult:
        if self.latency_ms:
            await asyncio.sleep(self.latency_ms / 1000)
        if route.fail_rate and _rng.random() < route.fail_rate:
            raise UpstreamError(f"{route.name}: simulated upstream 503")
        return mock_reply(route.name, messages)


class OpenAICompatUpstream:
    def __init__(self, client: httpx.AsyncClient | None = None, timeout: float = 30.0):
        self.client = client or httpx.AsyncClient(timeout=timeout)

    async def complete(self, route: ModelRoute, messages, params) -> UpstreamResult:
        body = {"model": route.upstream_model or route.name, "messages": messages, **params}
        headers = {}
        if os.environ.get("OPENAI_COMPAT_API_KEY"):
            headers["Authorization"] = f"Bearer {os.environ['OPENAI_COMPAT_API_KEY']}"
        try:
            r = await self.client.post(route.base_url.rstrip("/") + "/chat/completions", json=body, headers=headers)
        except httpx.HTTPError as e:
            raise UpstreamError(f"{route.name}: {type(e).__name__}: {e}") from e
        if r.status_code >= 400:
            raise UpstreamError(f"{route.name}: HTTP {r.status_code}")
        data = r.json()
        choice = data["choices"][0]
        text = choice["message"].get("content") or ""
        usage = data.get("usage") or {}
        return UpstreamResult(
            text,
            usage.get("prompt_tokens") or estimate_tokens(messages_text(messages)),
            usage.get("completion_tokens") or estimate_tokens(text),
            choice.get("finish_reason") or "stop",
        )


class AnthropicUpstream:
    """Claude via the official SDK. Not exercised in CI: needs a real key."""

    def __init__(self):
        import anthropic
        self._anthropic = anthropic
        self.client = anthropic.AsyncAnthropic(max_retries=1)

    async def complete(self, route: ModelRoute, messages, params) -> UpstreamResult:
        system = "\n\n".join(content_text(m["content"]) for m in messages if m.get("role") == "system")
        convo = [
            {"role": m["role"], "content": content_text(m.get("content"))}
            for m in messages if m.get("role") in ("user", "assistant")
        ]
        kwargs = dict(model=route.upstream_model or route.name,
                      max_tokens=int(params.get("max_tokens") or 4096),
                      messages=convo)
        if system:
            kwargs["system"] = system
        try:
            resp = await self.client.messages.create(**kwargs)
        except self._anthropic.APIError as e:
            # Let the gateway's own fallback chain take over.
            raise UpstreamError(f"{route.name}: {type(e).__name__}") from e
        text = "".join(b.text for b in resp.content if b.type == "text")
        finish = "content_filter" if resp.stop_reason == "refusal" else (
            "length" if resp.stop_reason == "max_tokens" else "stop")
        return UpstreamResult(text, resp.usage.input_tokens, resp.usage.output_tokens, finish)


class UpstreamPool:
    def __init__(self, overrides: dict | None = None):
        self._providers = dict(overrides or {})

    def get(self, provider: str):
        if provider not in self._providers:
            if provider == "mock":
                self._providers[provider] = MockUpstream()
            elif provider == "openai_compat":
                self._providers[provider] = OpenAICompatUpstream()
            elif provider == "anthropic":
                self._providers[provider] = AnthropicUpstream()
            else:
                raise UpstreamError(f"unknown provider {provider}")
        return self._providers[provider]
