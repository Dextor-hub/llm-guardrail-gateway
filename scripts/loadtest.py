"""Measures how much latency the gateway adds, then runs mixed multi-team
traffic so /metrics has something to show.

What it does:
  1. starts the mock upstream (port 8061) and the gateway (port 8060) as
     separate uvicorn processes, gateway pointed at the mock over HTTP
  2. phase A: N sequential requests straight to the mock
  3. phase B: the same N requests through the gateway (unique prompts, so no
     cache hits; about a third contain PII so redaction does real work)
  4. phase C: mixed traffic from four teams: repeats (cache), injection
     attempts, a flaky model (fallback), and a team with a tiny budget
  5. saves results/loadtest.json and a /metrics snapshot

Usage: python scripts/loadtest.py [--n 500]
Requests are sequential on purpose: on a 4-thread laptop CPU, concurrent
load mostly measures CPU contention between client, gateway and mock.
"""
import argparse
import json
import os
import random
import statistics
import subprocess
import sys
import time
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parent.parent
PY = sys.executable
GW, MOCK = "http://127.0.0.1:8060", "http://127.0.0.1:8061"

TEAMS = {
    "usd_to_inr": 85.0,
    "teams": [
        {"name": "payments", "api_key": "lt-payments", "monthly_budget_inr": 500, "rate_per_min": 1e6, "burst": 10000},
        {"name": "lending", "api_key": "lt-lending", "monthly_budget_inr": 500, "rate_per_min": 1e6, "burst": 10000},
        {"name": "support", "api_key": "lt-support", "monthly_budget_inr": 500, "rate_per_min": 1e6, "burst": 10000},
        {"name": "intern-sandbox", "api_key": "lt-intern", "monthly_budget_inr": 0.05, "rate_per_min": 1e6, "burst": 10000},
    ],
    "models": {
        "mock-remote": {"provider": "openai_compat", "base_url": MOCK + "/v1", "upstream_model": "mock-1",
                        "usd_in_per_mtok": 1.0, "usd_out_per_mtok": 4.0},
        "mock-flaky": {"provider": "mock", "fail_rate": 0.3, "fallback": ["mock-remote"],
                       "usd_in_per_mtok": 1.0, "usd_out_per_mtok": 4.0},
        "big-model": {"provider": "openai_compat", "base_url": MOCK + "/v1", "upstream_model": "big",
                      "usd_in_per_mtok": 4.0, "usd_out_per_mtok": 20.0},
    },
}

TOPICS = ["home loan eligibility", "UPI refund status", "credit card statement", "KYC update",
          "EMI schedule", "fixed deposit rates", "chargeback process", "net banking lockout"]


def prompt(i, rng):
    base = f"Request {i}: customer asks about {rng.choice(TOPICS)}. Write a short reply in plain English."
    if i % 3 == 0:
        base += f" Their phone is 9{rng.randint(100000000, 999999999)} and PAN ABCPE{rng.randint(1000, 9999)}F."
    return base


def pct(xs, p):
    xs = sorted(xs)
    k = (len(xs) - 1) * p / 100
    lo, hi = int(k), min(int(k) + 1, len(xs) - 1)
    return xs[lo] + (xs[hi] - xs[lo]) * (k - lo)


def wait_up(url):
    for _ in range(200):
        try:
            if httpx.get(url, timeout=1).status_code < 500:
                return
        except httpx.HTTPError:
            pass
        time.sleep(0.1)
    raise SystemExit(f"{url} did not come up")


def timed_post(client, url, body, headers=None):
    t = time.perf_counter()
    r = client.post(url, json=body, headers=headers or {})
    return (time.perf_counter() - t) * 1000, r


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--n", type=int, default=500)
    ap.add_argument("--warmup", type=int, default=30)
    args = ap.parse_args()

    results = ROOT / "results"
    results.mkdir(exist_ok=True)
    teams_file = results / "loadtest_teams.json"
    teams_file.write_text(json.dumps(TEAMS, indent=2))

    env = dict(os.environ, TEAMS_FILE=str(teams_file), PYTHONPATH=str(ROOT))
    env.pop("REDIS_URL", None)
    uv = ["-m", "uvicorn", "--log-level", "warning", "--no-access-log"]
    mock = subprocess.Popen([PY, *uv, "gateway.mock_server:app", "--port", "8061"], cwd=ROOT, env=env)
    gw = subprocess.Popen([PY, *uv, "gateway.main:app", "--port", "8060"], cwd=ROOT, env=env)
    try:
        wait_up(MOCK + "/docs")
        wait_up(GW + "/healthz")
        rng = random.Random(1)
        prompts = [prompt(i, rng) for i in range(args.n)]
        auth = {"Authorization": "Bearer lt-payments"}
        with httpx.Client(timeout=30) as c:
            for i in range(args.warmup):
                c.post(MOCK + "/v1/chat/completions", json={"model": "mock-1", "messages": [{"role": "user", "content": f"w{i}"}]})
                c.post(GW + "/v1/chat/completions", headers=auth,
                       json={"model": "mock-remote", "messages": [{"role": "user", "content": f"warm {i}"}]})

            direct, via = [], []
            for p in prompts:
                ms, r = timed_post(c, MOCK + "/v1/chat/completions",
                                   {"model": "mock-1", "messages": [{"role": "user", "content": p}]})
                assert r.status_code == 200
                direct.append(ms)
            for p in prompts:
                ms, r = timed_post(c, GW + "/v1/chat/completions",
                                   {"model": "mock-remote", "messages": [{"role": "user", "content": "gw " + p}]}, auth)
                assert r.status_code == 200, r.text
                via.append(ms)

            # phase C: mixed traffic for the dashboard snapshot
            mix_counts = {}
            keys = {"payments": "lt-payments", "lending": "lt-lending", "support": "lt-support",
                    "intern-sandbox": "lt-intern"}
            attacks = [json.loads(line)["prompt"] for line in open(ROOT / "evals/redteam.jsonl", encoding="utf-8")]
            for i in range(600):
                team = rng.choices(list(keys), weights=[4, 3, 2, 1])[0]
                roll = rng.random()
                model = "mock-remote"
                if team == "lending" and roll < 0.4:
                    model = "big-model"
                if team == "support" and roll < 0.5:
                    model = "mock-flaky"
                if roll < 0.08:
                    content = rng.choice(attacks)
                elif roll < 0.35:
                    content = f"FAQ: {rng.choice(TOPICS)}"  # repeated questions -> cache hits
                else:
                    content = prompt(10_000 + i, rng)
                r = c.post(GW + "/v1/chat/completions", headers={"Authorization": f"Bearer {keys[team]}"},
                           json={"model": model, "messages": [{"role": "user", "content": content}]})
                tag = r.headers.get("x-gateway-cache") if r.status_code == 200 else r.json()["error"]["code"]
                mix_counts[f"{team}:{tag}"] = mix_counts.get(f"{team}:{tag}", 0) + 1

            snapshot = c.get(GW + "/metrics").text
    finally:
        for p in (gw, mock):
            p.terminate()
            p.wait(timeout=10)

    (results / "metrics_snapshot.prom").write_text(snapshot)
    out = {
        "n": args.n,
        "cpu_note": "sequential requests, client + gateway + mock on one Windows 10 laptop (Intel i3, CPU only)",
        "direct_ms": {"p50": round(pct(direct, 50), 2), "p95": round(pct(direct, 95), 2),
                      "mean": round(statistics.mean(direct), 2)},
        "gateway_ms": {"p50": round(pct(via, 50), 2), "p95": round(pct(via, 95), 2),
                       "mean": round(statistics.mean(via), 2)},
        "added_ms": {"p50": round(pct(via, 50) - pct(direct, 50), 2),
                     "p95": round(pct(via, 95) - pct(direct, 95), 2)},
        "mixed_traffic_outcomes": dict(sorted(mix_counts.items())),
        "raw_direct_ms": [round(x, 3) for x in direct],
        "raw_gateway_ms": [round(x, 3) for x in via],
    }
    (results / "loadtest.json").write_text(json.dumps(out, indent=2))
    print(json.dumps({k: v for k, v in out.items() if not k.startswith("raw")}, indent=2))


if __name__ == "__main__":
    main()
