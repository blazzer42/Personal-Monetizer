"""Tracks paid API usage against monthly caps from config/pipeline.yaml."""
from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

from .config import CONTENT_DIR, get_config

# USD per million tokens (input, output), cache reads ~ input/20. Update if prices change.
ANTHROPIC_PRICES = {
    "claude-opus-5-5": (4.0, 20.0),
    "claude-sonnet-5-5": (2.0, 10.0),
    "claude-haiku-5-5": (0.10, 0.50),
    "claude-fable-5-2": (8.0, 40.0),
}
WEB_SEARCH_USD = 0.01
X_PRICES = {
    "post": 0.015,
    "post_with_link": 0.20,
    "read": 0.005,
    "owned_read": 0.001,
}


class BudgetExceeded(RuntimeError):
    pass


def _path(root: Path = CONTENT_DIR) -> Path:
    return root / "analytics" / "spend.json"


def _month() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m")


def _load(root: Path = CONTENT_DIR) -> dict:
    p = _path(root)
    return json.loads(p.read_text()) if p.exists() else {}


def month_totals(root: Path = CONTENT_DIR) -> dict[str, float]:
    data = _load(root).get(_month(), {})
    return {k: round(v, 4) for k, v in data.items()}


def record(category: str, usd: float, root: Path = CONTENT_DIR) -> None:
    data = _load(root)
    m = data.setdefault(_month(), {})
    m[category] = m.get(category, 0.0) + usd
    p = _path(root)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(data, indent=2) + "\n")


def check(category: str, upcoming_usd: float = 0.0, root: Path = CONTENT_DIR) -> None:
    """Raise BudgetExceeded if this call would push the month over a cap."""
    caps = get_config().pipeline.get("budget", {})
    totals = month_totals(root)
    total = sum(totals.values())
    if total + upcoming_usd > caps.get("monthly_usd_cap", float("inf")):
        raise BudgetExceeded(f"monthly cap reached ({total:.2f} USD)")
    cap_key = {"anthropic": "anthropic_usd_cap", "x_api": "x_api_usd_cap"}.get(category)
    if cap_key and totals.get(category, 0) + upcoming_usd > caps.get(cap_key, float("inf")):
        raise BudgetExceeded(f"{category} cap reached ({totals.get(category, 0):.2f} USD)")


def anthropic_cost(model: str, usage) -> float:
    pin, pout = ANTHROPIC_PRICES.get(model, (4.0, 20.0))
    inp = getattr(usage, "input_tokens", 0) or 0
    out = getattr(usage, "output_tokens", 0) or 0
    cached = getattr(usage, "cache_read_input_tokens", 0) or 0
    searches = 0
    stu = getattr(usage, "server_tool_use", None)
    if stu is not None:
        searches = getattr(stu, "web_search_requests", 0) or 0
    return (inp * pin + out * pout + cached * pin / 20) / 1e6 + searches * WEB_SEARCH_USD
