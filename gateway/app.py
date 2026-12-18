"""The gateway: an OpenAI-compatible /v1/chat/completions that sits between
internal apps and model providers.

Order of checks for each request:
  1. API key -> team
  2. token bucket rate limit per key
  3. model allowed for the team
  4. prompt-injection check on user and tool messages
  5. PII redaction on every message
  6. cache lookup (only for temperature 0 or unset)
  7. monthly rupee budget check
  8. upstream call, walking the fallback chain on failure
  9. bill actual tokens, record metrics, store in cache
"""
from __future__ import annotations

import copy
import hashlib
import json
import os
import time
import uuid
from datetime import datetime, timezone

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, PlainTextResponse
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest

from . import injection, metrics as M, pii
from .config import Config, load_config
from .store import Backend, make_backend
from .upstreams import UpstreamError, UpstreamPool, content_text, estimate_tokens, messages_text

PASS_THROUGH_PARAMS = ("temperature", "max_tokens", "top_p", "stop", "presence_penalty", "frequency_penalty")


def _err(status: int, message: str, code: str, etype: str = "invalid_request_error", headers=None, **extra):
    body = {"error": {"message": message, "type": etype, "code": code, **extra}}
    return JSONResponse(body, status_code=status, headers=headers)


def _month() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m")


def _redact_messages(messages: list[dict]) -> tuple[list[dict], list[pii.Finding]]:
    out, found = [], []
    for m in messages:
        m = copy.deepcopy(m)
        c = m.get("content")
        if isinstance(c, str):
            m["content"], f = pii.redact(c)
            found += f
        elif isinstance(c, list):
            for part in c:
                if isinstance(part, dict) and part.get("type") == "text":
                    part["text"], f = pii.redact(part.get("text", ""))
                    found += f
        out.append(m)
    return out, found


def create_app(config: Config | None = None, backend: Backend | None = None,
               upstreams: UpstreamPool | None = None) -> FastAPI:
    cfg = config or load_config()
    store = backend or make_backend(os.environ.get("REDIS_URL"))
    pool = upstreams or UpstreamPool()
    app = FastAPI(title="LLM Gateway", version="0.1.0")
    app.state.config, app.state.store = cfg, store

    def team_for(request: Request):
        auth = request.headers.get("authorization", "")
        key = auth[7:].strip() if auth.lower().startswith("bearer ") else request.headers.get("x-api-key", "")
        return cfg.teams.get(key)

    @app.get("/healthz")
    async def healthz():
        return {"ok": True, "models": sorted(cfg.models)}

    @app.get("/metrics")
    async def metrics_endpoint():
        return PlainTextResponse(generate_latest(), media_type=CONTENT_TYPE_LATEST)

    @app.get("/v1/models")
    async def list_models(request: Request):
        team = team_for(request)
        if not team:
            return _err(401, "missing or unknown API key", "invalid_api_key", "authentication_error")
        names = [m for m in cfg.models if team.allowed_models is None or m in team.allowed_models]
        return {"object": "list", "data": [{"id": n, "object": "model", "owned_by": cfg.models[n].provider} for n in names]}

    @app.get("/v1/usage")
    async def usage(request: Request):
        team = team_for(request)
        if not team:
            return _err(401, "missing or unknown API key", "invalid_api_key", "authentication_error")
        spent = float(store.get(f"spend:{team.name}:{_month()}") or 0)
        return {"team": team.name, "month": _month(), "spent_inr": round(spent, 4),
                "budget_inr": team.monthly_budget_inr}

    @app.post("/v1/chat/completions")
    async def chat(request: Request):
        t0 = time.perf_counter()
        upstream_time = 0.0
        team = team_for(request)
        if not team:
            return _err(401, "missing or unknown API key", "invalid_api_key", "authentication_error")
        tname = team.name

        def done(resp, status_label, model="-"):
            total = time.perf_counter() - t0
            M.REQUESTS.labels(tname, model, status_label).inc()
            M.LATENCY.labels(tname).observe(total)
            M.OVERHEAD.labels(tname).observe(max(0.0, total - upstream_time))
            return resp

        ok, wait = store.take_token(f"rl:{team.api_key}", team.burst, team.rate_per_min / 60.0)
        if not ok:
            M.BLOCKS.labels(tname, "rate_limit").inc()
            return done(_err(429, "rate limit exceeded for this key", "rate_limited", "rate_limit_error",
                             headers={"Retry-After": str(max(1, round(wait)))}), "rate_limited")

        try:
            body = await request.json()
        except (json.JSONDecodeError, UnicodeDecodeError):
            return done(_err(400, "body must be JSON", "bad_json"), "bad_request")
        messages = body.get("messages")
        model = body.get("model")
        if not isinstance(messages, list) or not messages or not model:
            return done(_err(400, "model and a non-empty messages list are required", "bad_request"), "bad_request")
        if body.get("stream"):
            return done(_err(400, "streaming is not supported by this gateway yet", "stream_unsupported"), "bad_request")
        if model not in cfg.models:
            return done(_err(404, f"model '{model}' is not configured on this gateway", "model_not_found"), "bad_request")
        if team.allowed_models is not None and model not in team.allowed_models:
            return done(_err(403, f"team '{tname}' may not use '{model}'", "model_not_allowed",
                             "permission_error"), "forbidden", model)

        # Injection check. System prompts come from the calling app, so only
        # text that a user or a tool could have influenced is scored.
        for m in messages:
            if m.get("role") in ("user", "tool", "function"):
                v = injection.score(content_text(m.get("content")))
                if v.blocked:
                    M.BLOCKS.labels(tname, "prompt_injection").inc()
                    return done(_err(400, "request blocked: looks like a prompt-injection attempt",
                                     "prompt_injection", "guardrail_error", rules=v.hits, score=v.score),
                                "blocked", model)

        clean, found = _redact_messages(messages)
        for f in found:
            M.REDACTIONS.labels(tname, f.entity).inc()

        params = {k: body[k] for k in PASS_THROUGH_PARAMS if k in body}
        cacheable = params.get("temperature") in (None, 0, 0.0)
        cache_key = None
        if cacheable:
            digest = hashlib.sha256(json.dumps({"m": model, "msgs": clean, "p": params},
                                               sort_keys=True, ensure_ascii=False).encode()).hexdigest()
            # Cache is per team: one team's answers are never served to another.
            cache_key = f"cache:{tname}:{digest}"
            hit = store.get(cache_key)
            if hit:
                M.CACHE_HITS.labels(tname).inc()
                payload = json.loads(hit)
                payload["id"] = f"chatcmpl-{uuid.uuid4().hex[:24]}"
                return done(JSONResponse(payload, headers={"x-gateway-cache": "hit", "x-gateway-cost-inr": "0",
                                                           "x-gateway-redactions": str(len(found))}),
                            "cache_hit", model)

        spend_key = f"spend:{tname}:{_month()}"
        spent = float(store.get(spend_key) or 0)
        est = cfg.price_inr(model, estimate_tokens(messages_text(clean)), 0)
        if spent + est > team.monthly_budget_inr:
            M.BLOCKS.labels(tname, "budget").inc()
            return done(_err(402, f"monthly budget of Rs {team.monthly_budget_inr:g} used up "
                                  f"(spent Rs {spent:.4f})", "budget_exceeded", "budget_error"),
                        "budget_exceeded", model)

        chain = [model] + cfg.models[model].fallback
        result, served, errors = None, None, []
        for i, name in enumerate(chain):
            route = cfg.models[name]
            t_up = time.perf_counter()
            try:
                result = await pool.get(route.provider).complete(route, clean, params)
                served = name
            except UpstreamError as e:
                errors.append(str(e))
                M.UPSTREAM_ERRORS.labels(name).inc()
                if i + 1 < len(chain):
                    M.FALLBACKS.labels(name, chain[i + 1]).inc()
            finally:
                upstream_time += time.perf_counter() - t_up
            if result is not None:
                break
        if result is None:
            return done(_err(502, "all upstream models failed", "upstream_failed", "api_error", attempts=errors),
                        "upstream_failed", model)

        out_text, out_found = pii.redact(result.text)
        for f in out_found:
            M.REDACTIONS.labels(tname, f.entity).inc()

        cost = cfg.price_inr(served, result.prompt_tokens, result.completion_tokens)
        store.incr_float(spend_key, cost)
        M.TOKENS.labels(tname, served, "prompt").inc(result.prompt_tokens)
        M.TOKENS.labels(tname, served, "completion").inc(result.completion_tokens)
        M.COST_INR.labels(tname, served).inc(cost)

        payload = {
            "id": f"chatcmpl-{uuid.uuid4().hex[:24]}",
            "object": "chat.completion",
            "created": int(time.time()),
            "model": served,
            "choices": [{"index": 0, "message": {"role": "assistant", "content": out_text},
                         "finish_reason": result.finish_reason}],
            "usage": {"prompt_tokens": result.prompt_tokens, "completion_tokens": result.completion_tokens,
                      "total_tokens": result.prompt_tokens + result.completion_tokens},
        }
        if cache_key:
            store.set(cache_key, json.dumps(payload), ttl=cfg.cache_ttl_sec)
        headers = {"x-gateway-cache": "miss" if cache_key else "skip", "x-gateway-cost-inr": f"{cost:.6f}",
                   "x-gateway-served-model": served, "x-gateway-redactions": str(len(found) + len(out_found))}
        if served != model:
            headers["x-gateway-fallback-from"] = model
        return done(JSONResponse(payload, headers=headers), "ok", served)

    return app
