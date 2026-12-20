"""Ingest: collect trending signals from every enabled source. A failing source never stops the run."""
from __future__ import annotations

import traceback
from collections.abc import Callable

from ..config import get_config
from ..models import Signal
from . import hackernews, last30days, market, rss, x_search

SOURCES: dict[str, Callable[[dict], list[Signal]]] = {
    "rss": rss.fetch,
    "hackernews": hackernews.fetch,
    "last30days": last30days.fetch,
    "x": x_search.fetch,
    "market": market.fetch_movers,
}


def run(only: list[str] | None = None) -> tuple[list[Signal], dict[str, str]]:
    cfg = get_config().sources
    signals: list[Signal] = []
    report: dict[str, str] = {}
    for name, fn in SOURCES.items():
        if only and name not in only:
            continue
        sub = cfg.get(name, {})
        if not sub.get("enabled", False):
            report[name] = "disabled"
            continue
        try:
            got = fn(sub)
            signals.extend(got)
            report[name] = f"ok ({len(got)})"
        except Exception as exc:
            traceback.print_exc()
            report[name] = f"error: {exc}"
    # de-duplicate by id, keep first
    seen: dict[str, Signal] = {}
    for s in signals:
        seen.setdefault(s.id, s)
    return list(seen.values()), report
