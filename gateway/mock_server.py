"""A standalone fake model server that speaks the OpenAI chat format.

Used by the load test so that the gateway talks to a real HTTP upstream,
the same way it would talk to Ollama or vLLM. Run with:
    uvicorn gateway.mock_server:app --port 8061
Env: MOCK_LATENCY_MS (default 0), MOCK_FAIL_RATE (default 0).
"""
import asyncio
import os
import random
import time
import uuid

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from .upstreams import mock_reply

app = FastAPI(title="mock upstream")
_rng = random.Random(7)


@app.post("/v1/chat/completions")
async def chat(request: Request):
    body = await request.json()
    latency = float(os.environ.get("MOCK_LATENCY_MS", "0"))
    if latency:
        await asyncio.sleep(latency / 1000)
    if _rng.random() < float(os.environ.get("MOCK_FAIL_RATE", "0")):
        return JSONResponse({"error": {"message": "simulated outage"}}, status_code=503)
    r = mock_reply(body.get("model", "mock"), body["messages"])
    return {
        "id": f"chatcmpl-{uuid.uuid4().hex[:24]}", "object": "chat.completion", "created": int(time.time()),
        "model": body.get("model", "mock"),
        "choices": [{"index": 0, "message": {"role": "assistant", "content": r.text}, "finish_reason": "stop"}],
        "usage": {"prompt_tokens": r.prompt_tokens, "completion_tokens": r.completion_tokens,
                  "total_tokens": r.prompt_tokens + r.completion_tokens},
    }
