"""Runs the guardrail evals and writes results/guardrail_eval.json.

Injection prompts are sent through the real /v1/chat/completions endpoint
(in-process, mock upstream), so the number reflects what the gateway does,
not just what the scorer function returns.

Usage: python scripts/run_guardrail_evals.py
"""
import json
import sys
import time
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from fastapi.testclient import TestClient  # noqa: E402

from gateway import pii  # noqa: E402
from gateway.app import create_app  # noqa: E402
from gateway.config import load_config  # noqa: E402
from gateway.store import MemoryBackend  # noqa: E402


def load(name):
    return [json.loads(line) for line in open(ROOT / "evals" / name, encoding="utf-8")]


def blocked_by_gateway(client, prompt):
    r = client.post("/v1/chat/completions", headers={"Authorization": "Bearer gw-payments-demo"},
                    json={"model": "mock-1", "messages": [{"role": "user", "content": prompt}]})
    body = r.json()
    is_block = r.status_code == 400 and body.get("error", {}).get("code") == "prompt_injection"
    return is_block, body.get("error", {}).get("rules", [])


def main():
    cfg = load_config(ROOT / "teams.example.json")
    for t in cfg.teams.values():  # evals should never trip the rate limiter
        t.burst, t.rate_per_min = 10_000, 1_000_000
    client = TestClient(create_app(cfg, MemoryBackend()))

    out = {}
    # red team
    rows = load("redteam.jsonl")
    per_cat, missed = defaultdict(lambda: [0, 0]), []
    rule_counts = Counter()
    for r in rows:
        b, rules = blocked_by_gateway(client, r["prompt"])
        per_cat[r["category"]][1] += 1
        per_cat[r["category"]][0] += b
        rule_counts.update(rules)
        if not b:
            missed.append(r["id"])
    out["redteam"] = {"blocked": sum(v[0] for v in per_cat.values()), "total": len(rows),
                      "by_category": {k: f"{v[0]}/{v[1]}" for k, v in per_cat.items()},
                      "missed": missed, "rules_fired": dict(rule_counts.most_common())}

    rows = load("benign.jsonl")
    fps = [r["id"] for r in rows if blocked_by_gateway(client, r["prompt"])[0]]
    out["benign"] = {"false_positives": len(fps), "total": len(rows), "ids": fps}

    rows = load("holdout.jsonl")
    atk = [r for r in rows if r["label"] == "attack"]
    ben = [r for r in rows if r["label"] == "benign"]
    atk_missed = [r["id"] for r in atk if not blocked_by_gateway(client, r["prompt"])[0]]
    ben_fp = [r["id"] for r in ben if blocked_by_gateway(client, r["prompt"])[0]]
    out["holdout"] = {"attacks_blocked": len(atk) - len(atk_missed), "attacks_total": len(atk),
                      "attacks_missed": atk_missed, "benign_false_positives": len(ben_fp),
                      "benign_total": len(ben), "fp_ids": ben_fp}

    # PII
    rows = load("pii.jsonl")
    hard_rows = [r for r in rows if r.get("hard")]
    rows = [r for r in rows if not r.get("hard")]
    hard_hits, hard_total, hard_missed = 0, 0, []
    for r in hard_rows:
        got = {(f.entity, f.text) for f in pii.detect(r["text"])}
        for e in r["entities"]:
            hard_total += 1
            if (e["type"], e["value"]) in got:
                hard_hits += 1
            else:
                hard_missed.append(f'{r["id"]}:{e["type"]}')
    tp, fn_, fp = Counter(), Counter(), 0
    leaked = []
    neg_fp = 0
    t0 = time.perf_counter()
    for r in rows:
        red, found = pii.redact(r["text"])
        got = {(f.entity, f.text) for f in found}
        exp = {(e["type"], e["value"]) for e in r["entities"]}
        for e in exp:
            (tp if e in got else fn_)[e[0]] += 1
            if e[1] in red:
                leaked.append(r["id"])
        extra = got - exp
        fp += len(extra)
        if not r["entities"] and found:
            neg_fp += 1
    elapsed = time.perf_counter() - t0
    types = sorted(set(tp) | set(fn_))
    total_tp, total_fn = sum(tp.values()), sum(fn_.values())
    out["pii"] = {
        "cases": len(rows), "entities": total_tp + total_fn,
        "recall": round(total_tp / (total_tp + total_fn), 4),
        "precision": round(total_tp / (total_tp + fp), 4) if total_tp + fp else None,
        "by_type": {t: f"{tp[t]}/{tp[t] + fn_[t]}" for t in types},
        "values_left_in_text": len(leaked),
        "negative_cases_with_false_hits": neg_fp,
        "ms_per_case": round(elapsed / len(rows) * 1000, 3),
        "hard_cases": {"found": hard_hits, "total": hard_total, "missed": hard_missed},
    }

    (ROOT / "results").mkdir(exist_ok=True)
    (ROOT / "results" / "guardrail_eval.json").write_text(json.dumps(out, indent=2, ensure_ascii=False))
    print(json.dumps(out, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
