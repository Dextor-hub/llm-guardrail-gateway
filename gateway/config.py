"""Loads teams, keys, budgets and model routes from a JSON file.

Lookup order: $TEAMS_FILE, then ./teams.json, then ./teams.example.json.
teams.json is gitignored so real keys never land in the repo.
"""
from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


@dataclass
class Team:
    name: str
    api_key: str
    monthly_budget_inr: float
    rate_per_min: float
    burst: int
    allowed_models: list[str] | None = None  # None means any configured model


@dataclass
class ModelRoute:
    name: str
    provider: str                     # mock | anthropic | openai_compat
    usd_in_per_mtok: float
    usd_out_per_mtok: float
    fallback: list[str] = field(default_factory=list)
    fail_rate: float = 0.0            # mock only
    upstream_model: str | None = None # name sent to the real provider
    base_url: str | None = None       # openai_compat only
    requires_env: str | None = None   # route is skipped if this env var is unset


@dataclass
class Config:
    teams: dict[str, Team]            # keyed by api key
    models: dict[str, ModelRoute]
    usd_to_inr: float
    cache_ttl_sec: int = 3600

    def price_inr(self, model: str, prompt_tokens: int, completion_tokens: int) -> float:
        m = self.models[model]
        usd = (prompt_tokens * m.usd_in_per_mtok + completion_tokens * m.usd_out_per_mtok) / 1_000_000
        return usd * self.usd_to_inr


def _expand(value):
    if isinstance(value, str) and value.startswith("$"):
        return os.environ.get(value[1:])
    return value


def load_config(path: str | os.PathLike | None = None) -> Config:
    if path is None:
        path = os.environ.get("TEAMS_FILE")
    if path is None:
        path = ROOT / "teams.json"
        if not Path(path).exists():
            path = ROOT / "teams.example.json"
    raw = json.loads(Path(path).read_text(encoding="utf-8"))
    return config_from_dict(raw)


def config_from_dict(raw: dict) -> Config:
    teams = {}
    for t in raw["teams"]:
        team = Team(
            name=t["name"],
            api_key=_expand(t["api_key"]),
            monthly_budget_inr=float(t["monthly_budget_inr"]),
            rate_per_min=float(t.get("rate_per_min", 60)),
            burst=int(t.get("burst", 10)),
            allowed_models=t.get("allowed_models"),
        )
        if team.api_key:
            teams[team.api_key] = team
    models = {}
    for name, m in raw["models"].items():
        req = m.get("requires_env")
        if req and not os.environ.get(req):
            continue  # optional real upstream, not configured on this machine
        models[name] = ModelRoute(
            name=name,
            provider=m["provider"],
            usd_in_per_mtok=float(m["usd_in_per_mtok"]),
            usd_out_per_mtok=float(m["usd_out_per_mtok"]),
            fallback=list(m.get("fallback", [])),
            fail_rate=float(os.environ.get("MOCK_FAIL_RATE", m.get("fail_rate", 0.0))) if m.get("fail_rate") else 0.0,
            upstream_model=_expand(m.get("upstream_model")),
            base_url=_expand(m.get("base_url")),
            requires_env=req,
        )
    # drop fallbacks that point at routes we skipped
    for m in models.values():
        m.fallback = [f for f in m.fallback if f in models]
    return Config(
        teams=teams,
        models=models,
        usd_to_inr=float(raw.get("usd_to_inr", 85.0)),
        cache_ttl_sec=int(raw.get("cache_ttl_sec", 3600)),
    )
