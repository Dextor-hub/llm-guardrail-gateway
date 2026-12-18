"""Turns the /metrics snapshot and load test timings into the README charts.

This stands in for the Grafana dashboard, which could not be run here
(no Docker on the build machine). Input: results/metrics_snapshot.prom and
results/loadtest.json from scripts/loadtest.py. Output: docs/images/*.png
and results/metrics_summary.json.
"""
import json
from collections import defaultdict
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
from prometheus_client.parser import text_string_to_metric_families  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
IMG = ROOT / "docs" / "images"
TEAMS = ["payments", "lending", "support", "intern-sandbox"]
COLORS = ["#257de0", "#f47230", "#00b894", "#f2a600"]  # fixed order, one per team
INK, INK2, GRID = "#191919", "#666666", "#e6e6e6"


def parse(text):
    agg = defaultdict(lambda: defaultdict(float))
    for fam in text_string_to_metric_families(text):
        for s in fam.samples:
            team = s.labels.get("team")
            if s.name == "gateway_cost_inr_total":
                agg["cost_inr"][team] += s.value
            elif s.name == "gateway_tokens_total":
                agg["tokens"][team] += s.value
            elif s.name == "gateway_cache_hits_total":
                agg["cache_hits"][team] += s.value
            elif s.name == "gateway_blocks_total":
                agg[f"blocks_{s.labels['reason']}"][team] += s.value
            elif s.name == "gateway_overhead_seconds_sum":
                agg["overhead_sum"][team] += s.value
            elif s.name == "gateway_overhead_seconds_count":
                agg["overhead_count"][team] += s.value
            elif s.name == "gateway_request_latency_seconds_sum":
                agg["latency_sum"][team] += s.value
            elif s.name == "gateway_request_latency_seconds_count":
                agg["latency_count"][team] += s.value
            elif s.name == "gateway_fallbacks_total":
                agg["fallbacks"][f"{s.labels['from_model']}->{s.labels['to_model']}"] += s.value
            elif s.name == "gateway_requests_total":
                agg["requests"][team] += s.value
            elif s.name == "gateway_pii_redactions_total":
                agg["redactions"][s.labels["entity"]] += s.value
    return agg


def style(ax, title):
    ax.set_title(title, loc="left", fontsize=11, color=INK, pad=10)
    for side in ("top", "right", "left"):
        ax.spines[side].set_visible(False)
    ax.spines["bottom"].set_color(GRID)
    ax.tick_params(colors=INK2, labelsize=9, length=0)
    ax.yaxis.grid(True, color=GRID, linewidth=0.8)
    ax.set_axisbelow(True)


def bars(ax, values, title, fmt):
    xs = range(len(TEAMS))
    vals = [values.get(t, 0) for t in TEAMS]
    ax.bar(xs, vals, color=COLORS, width=0.6, edgecolor="white", linewidth=2)
    top = max(vals) if max(vals) > 0 else 1
    for x, v in zip(xs, vals):
        ax.text(x, v + top * 0.02, fmt(v), ha="center", va="bottom", fontsize=9, color=INK)
    ax.set_xticks(list(xs), [t.replace("-", "-\n") for t in TEAMS])
    ax.set_ylim(0, top * 1.18)
    style(ax, title)


def main():
    IMG.mkdir(parents=True, exist_ok=True)
    agg = parse((ROOT / "results/metrics_snapshot.prom").read_text())
    lt = json.loads((ROOT / "results/loadtest.json").read_text())

    overhead_ms = {t: 1000 * agg["overhead_sum"][t] / agg["overhead_count"][t]
                   for t in TEAMS if agg["overhead_count"][t]}
    latency_ms = {t: 1000 * agg["latency_sum"][t] / agg["latency_count"][t]
                  for t in TEAMS if agg["latency_count"][t]}

    fig, axes = plt.subplots(2, 3, figsize=(13, 7.2))
    bars(axes[0][0], agg["cost_inr"], "Rs spent", lambda v: f"Rs {v:.3f}")
    bars(axes[0][1], agg["tokens"], "Tokens billed", lambda v: f"{v:,.0f}")
    bars(axes[0][2], latency_ms, "Mean latency seen by caller (ms)", lambda v: f"{v:.1f}")
    bars(axes[1][0], agg["cache_hits"], "Cache hits", lambda v: f"{v:.0f}")
    bars(axes[1][1], agg["blocks_prompt_injection"], "Blocked: prompt injection", lambda v: f"{v:.0f}")
    bars(axes[1][2], agg["blocks_budget"], "Blocked: monthly budget used up", lambda v: f"{v:.0f}")
    fig.suptitle("Gateway /metrics after the load test, per team", x=0.01, ha="left", fontsize=13, color=INK)
    fig.text(0.01, 0.005, "Source: scrape of /metrics after scripts/loadtest.py (mock upstream, "
             "mock prices). payments also includes the warm-up and timing requests.", fontsize=8, color=INK2)
    fig.tight_layout(rect=(0, 0.02, 1, 0.96))
    fig.savefig(IMG / "metrics_by_team.png", dpi=130, facecolor="white")
    plt.close(fig)

    # latency: direct to mock vs through the gateway (sorted, i.e. an ECDF)
    d, g = sorted(lt["raw_direct_ms"]), sorted(lt["raw_gateway_ms"])
    n = len(d)
    fig, ax = plt.subplots(figsize=(9, 4.8))
    ys = [100 * (i + 1) / n for i in range(n)]
    ax.plot(d, ys, color=COLORS[0], linewidth=2)
    ax.plot(g, ys, color=COLORS[1], linewidth=2)
    ax.text(lt["direct_ms"]["p50"] - 0.3, 52, f"direct to mock\np50 {lt['direct_ms']['p50']} ms",
            ha="right", va="bottom", fontsize=9, color=INK)
    ax.text(lt["gateway_ms"]["p50"] + 0.3, 45, f"through gateway\np50 {lt['gateway_ms']['p50']} ms",
            ha="left", va="top", fontsize=9, color=INK)
    xmax = min(max(g) * 1.02, lt["gateway_ms"]["p95"] * 2.5)
    ax.set_xlim(0, xmax)
    for p in (50, 95):
        ax.axhline(p, color=GRID, linewidth=1, zorder=0)
        ax.text(xmax * 0.99, p + 1, f"p{p}", ha="right", fontsize=8, color=INK2)
    ax.set_xlabel("latency per request (ms)", color=INK2, fontsize=9)
    ax.set_ylabel("% of requests at or below", color=INK2, fontsize=9)
    style(ax, f"Added latency: p50 +{lt['added_ms']['p50']} ms, p95 +{lt['added_ms']['p95']} ms "
              f"({lt['n']} sequential requests each)")
    ax.xaxis.grid(True, color=GRID, linewidth=0.8)
    fig.tight_layout()
    fig.savefig(IMG / "latency_overhead.png", dpi=130, facecolor="white")
    plt.close(fig)

    summary = {
        "cost_inr": {t: round(agg["cost_inr"][t], 4) for t in TEAMS},
        "tokens": {t: int(agg["tokens"][t]) for t in TEAMS},
        "requests": {t: int(agg["requests"][t]) for t in TEAMS},
        "cache_hits": {t: int(agg["cache_hits"][t]) for t in TEAMS},
        "injection_blocks": {t: int(agg["blocks_prompt_injection"][t]) for t in TEAMS},
        "budget_blocks": {t: int(agg["blocks_budget"][t]) for t in TEAMS},
        "mean_inside_gateway_ms": {t: round(v, 3) for t, v in overhead_ms.items()},
        "mean_latency_ms": {t: round(v, 2) for t, v in latency_ms.items()},
        "fallbacks": {k: int(v) for k, v in agg["fallbacks"].items()},
        "redactions": {k: int(v) for k, v in agg["redactions"].items()},
    }
    (ROOT / "results/metrics_summary.json").write_text(json.dumps(summary, indent=2))
    print(json.dumps(summary, indent=2))


if __name__ == "__main__":
    main()
