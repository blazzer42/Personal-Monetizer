"""Pulls metrics for our own posts (owned reads, about $0.001 each) and ranks what worked."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import httpx

from . import spend, store
from .config import env


def refresh_metrics(days: int = 14) -> int:
    token = env("X_BEARER_TOKEN")
    if not token:
        print("[analytics] X_BEARER_TOKEN not set, skipping")
        return 0
    cutoff = datetime.now(timezone.utc) - timedelta(days=days)
    drafts = [d for d in store.list_drafts() if d.status == "published" and d.x_post_ids
              and d.published_at and d.published_at >= cutoff]
    by_id = {d.x_post_ids[0]: d for d in drafts}
    ids = list(by_id)
    updated = 0
    with httpx.Client(timeout=30, headers={"Authorization": f"Bearer {token}"}) as client:
        for i in range(0, len(ids), 100):
            batch = ids[i:i + 100]
            spend.check("x_api", len(batch) * spend.X_PRICES["owned_read"])
            body = client.get("https://api.x.com/2/tweets", params={
                "ids": ",".join(batch), "tweet.fields": "public_metrics",
            }).raise_for_status().json()
            spend.record("x_api", len(batch) * spend.X_PRICES["owned_read"])
            for t in body.get("data", []):
                d = by_id[t["id"]]
                d.metrics = {k: int(v) for k, v in t.get("public_metrics", {}).items()}
                store.save_draft(d)
                updated += 1
    return updated


def engagement_score(m: dict[str, int]) -> float:
    return m.get("like_count", 0) + 2 * m.get("retweet_count", 0) + 3 * m.get("reply_count", 0) \
        + 2 * m.get("bookmark_count", 0) + m.get("impression_count", 0) / 1000


def top_performers(n: int = 5) -> list[dict]:
    rows = [
        {"title": d.title, "kind": d.kind, "first_post": d.posts[0][:200] if d.posts else "",
         "score": round(engagement_score(d.metrics), 1), "metrics": d.metrics}
        for d in store.list_drafts() if d.status == "published" and d.metrics
    ]
    return sorted(rows, key=lambda r: -r["score"])[:n]
