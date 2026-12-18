"""Prometheus metrics. Every series carries the team label so the Grafana
dashboard can split spend and latency per team."""
from prometheus_client import Counter, Histogram

_LAT_BUCKETS = (0.001, 0.0025, 0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10, 30)
_OVH_BUCKETS = (0.0001, 0.00025, 0.0005, 0.001, 0.0025, 0.005, 0.01, 0.025, 0.05, 0.1)

REQUESTS = Counter("gateway_requests_total", "Chat requests by outcome", ["team", "model", "status"])
TOKENS = Counter("gateway_tokens_total", "Tokens billed", ["team", "model", "kind"])
COST_INR = Counter("gateway_cost_inr_total", "Spend in rupees", ["team", "model"])
LATENCY = Histogram("gateway_request_latency_seconds", "End to end latency seen by the caller",
                    ["team"], buckets=_LAT_BUCKETS)
OVERHEAD = Histogram("gateway_overhead_seconds", "Time spent inside the gateway, excluding the upstream call",
                     ["team"], buckets=_OVH_BUCKETS)
BLOCKS = Counter("gateway_blocks_total", "Requests stopped by a guardrail", ["team", "reason"])
CACHE_HITS = Counter("gateway_cache_hits_total", "Responses served from cache", ["team"])
REDACTIONS = Counter("gateway_pii_redactions_total", "PII values replaced before leaving the gateway",
                     ["team", "entity"])
FALLBACKS = Counter("gateway_fallbacks_total", "Times a request moved to a fallback model", ["from_model", "to_model"])
UPSTREAM_ERRORS = Counter("gateway_upstream_errors_total", "Upstream call failures", ["model"])
