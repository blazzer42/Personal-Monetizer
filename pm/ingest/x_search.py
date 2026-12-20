"""X recent search (pay-per-use, about $0.005 per post read). Capped by max_reads_per_day and the budget."""
from __future__ import annotations

from datetime import datetime

import httpx

from .. import spend
from ..config import env
from ..models import Signal, short_id

API = "https://api.x.com/2/tweets/search/recent"


def fetch(cfg: dict) -> list[Signal]:
    token = env("X_BEARER_TOKEN")
    if not token:
        raise RuntimeError("X_BEARER_TOKEN is not set")
    queries = list(cfg.get("queries", []))
    accounts = cfg.get("accounts") or []
    if accounts:
        queries.append("(" + " OR ".join(f"from:{a}" for a in accounts) + ") -is:retweet -is:reply")
    budget_reads = int(cfg.get("max_reads_per_day", 100))
    per_query = max(10, min(100, budget_reads // max(1, len(queries))))
    min_likes = cfg.get("min_likes", 0)
    out: list[Signal] = []
    with httpx.Client(timeout=30, headers={"Authorization": f"Bearer {token}"}) as client:
        for q in queries:
            if budget_reads <= 0:
                break
            n = min(per_query, budget_reads)
            spend.check("x_api", n * spend.X_PRICES["read"])
            resp = client.get(API, params={
                "query": q,
                "max_results": max(10, n),
                "sort_order": "relevancy",
                "tweet.fields": "created_at,public_metrics,author_id,entities",
                "expansions": "author_id",
                "user.fields": "username",
            })
            resp.raise_for_status()
            body = resp.json()
            tweets = body.get("data", [])
            spend.record("x_api", len(tweets) * spend.X_PRICES["read"])
            budget_reads -= len(tweets)
            users = {u["id"]: u["username"] for u in body.get("includes", {}).get("users", [])}
            for t in tweets:
                m = t.get("public_metrics", {})
                if m.get("like_count", 0) < min_likes:
                    continue
                handle = users.get(t.get("author_id"), "")
                cashtags = [c["tag"].upper() for c in (t.get("entities") or {}).get("cashtags", [])]
                out.append(Signal(
                    id=short_id("x", t["id"]),
                    source="x",
                    origin=f"@{handle}" if handle else "X",
                    title=t["text"][:200],
                    summary=t["text"],
                    url=f"https://x.com/{handle or 'i'}/status/{t['id']}",
                    author=f"@{handle}" if handle else "",
                    published_at=datetime.fromisoformat(t["created_at"].replace("Z", "+00:00")) if t.get("created_at") else None,
                    engagement={"likes": m.get("like_count", 0), "reposts": m.get("retweet_count", 0),
                                "replies": m.get("reply_count", 0)},
                    tickers=cashtags,
                ))
    return out
