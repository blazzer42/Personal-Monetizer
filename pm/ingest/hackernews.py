"""Hacker News via the official Algolia search API (free, no key)."""
from __future__ import annotations

import time
from datetime import datetime, timezone

import httpx

from ..models import Signal, short_id

API = "https://hn.algolia.com/api/v1/search_by_date"


def fetch(cfg: dict) -> list[Signal]:
    since = int(time.time()) - cfg.get("lookback_hours", 48) * 3600
    min_points = cfg.get("min_points", 40)
    out: dict[str, Signal] = {}
    with httpx.Client(timeout=20) as client:
        for q in cfg.get("queries", []):
            params = {
                "query": q,
                "tags": "story",
                "numericFilters": f"created_at_i>{since},points>{min_points}",
                "hitsPerPage": 20,
            }
            try:
                hits = client.get(API, params=params).raise_for_status().json().get("hits", [])
            except Exception as exc:
                print(f"[hn] {q}: {exc}")
                continue
            for h in hits:
                oid = h.get("objectID")
                if oid in out:
                    continue
                out[oid] = Signal(
                    id=short_id("hn", oid),
                    source="hackernews",
                    origin="Hacker News",
                    title=h.get("title") or "",
                    summary="",
                    url=h.get("url") or f"https://news.ycombinator.com/item?id={oid}",
                    author=h.get("author", ""),
                    published_at=datetime.fromtimestamp(h.get("created_at_i", 0), timezone.utc),
                    engagement={"points": h.get("points", 0), "comments": h.get("num_comments", 0)},
                )
    return list(out.values())
