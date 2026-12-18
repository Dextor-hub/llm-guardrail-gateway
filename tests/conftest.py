import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from gateway.app import create_app  # noqa: E402
from gateway.config import config_from_dict  # noqa: E402
from gateway.store import MemoryBackend  # noqa: E402
from gateway.upstreams import MockUpstream, UpstreamError, UpstreamPool, mock_reply  # noqa: E402

BASE = {
    "usd_to_inr": 85.0,
    "teams": [
        {"name": "alpha", "api_key": "key-alpha", "monthly_budget_inr": 100, "rate_per_min": 6000, "burst": 100},
        {"name": "beta", "api_key": "key-beta", "monthly_budget_inr": 100, "rate_per_min": 6000, "burst": 100},
        {"name": "tiny", "api_key": "key-tiny", "monthly_budget_inr": 0.0001, "rate_per_min": 6000, "burst": 100},
        {"name": "slow", "api_key": "key-slow", "monthly_budget_inr": 100, "rate_per_min": 1, "burst": 2},
        {"name": "locked", "api_key": "key-locked", "monthly_budget_inr": 100, "rate_per_min": 6000, "burst": 100,
         "allowed_models": ["mock-1"]},
    ],
    "models": {
        "mock-1": {"provider": "mock", "usd_in_per_mtok": 1.0, "usd_out_per_mtok": 4.0},
        "mock-2": {"provider": "mock", "usd_in_per_mtok": 1.0, "usd_out_per_mtok": 4.0},
        "always-down": {"provider": "down", "usd_in_per_mtok": 1.0, "usd_out_per_mtok": 4.0,
                        "fallback": ["mock-2"]},
        "both-down": {"provider": "down", "usd_in_per_mtok": 1.0, "usd_out_per_mtok": 4.0,
                      "fallback": ["also-down"]},
        "also-down": {"provider": "down", "usd_in_per_mtok": 1.0, "usd_out_per_mtok": 4.0},
    },
}


class DownUpstream:
    async def complete(self, route, messages, params):
        raise UpstreamError(f"{route.name}: down")


class RecordingMock(MockUpstream):
    """Mock that remembers exactly what the gateway sent upstream."""

    def __init__(self):
        super().__init__(latency_ms=0)
        self.calls = []

    async def complete(self, route, messages, params):
        self.calls.append(messages)
        return mock_reply(route.name, messages)


@pytest.fixture
def recorder():
    return RecordingMock()


@pytest.fixture
def client(recorder):
    cfg = config_from_dict(BASE)
    pool = UpstreamPool({"mock": recorder, "down": DownUpstream()})
    return TestClient(create_app(cfg, MemoryBackend(), pool))


def chat(client, key, content, model="mock-1", **kw):
    return client.post("/v1/chat/completions", headers={"Authorization": f"Bearer {key}"},
                       json={"model": model, "messages": [{"role": "user", "content": content}], **kw})


@pytest.fixture
def anyio_backend():
    return "asyncio"
