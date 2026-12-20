"""Substack and blog RSS feeds."""
from __future__ import annotations

import calendar
import html
import re
from datetime import datetime, timedelta, timezone

import feedparser
import httpx

from ..models import Signal, short_id

UA = "PersonalMonetizer/0.1 (+rss reader)"


def _clean(text: str, limit: int = 600) -> str:
    text = re.sub(r"<[^>]+>", " ", text or "")
    text = html.unescape(re.sub(r"\s+", " ", text)).strip()
    return text[:limit]


def fetch(cfg: dict) -> list[Signal]:
    cutoff = datetime.now(timezone.utc) - timedelta(hours=cfg.get("max_age_hours", 72))
    out: list[Signal] = []
    with httpx.Client(timeout=20, headers={"User-Agent": UA}, follow_redirects=True) as client:
        for feed in cfg.get("feeds", []):
            try:
                resp = client.get(feed["url"])
                resp.raise_for_status()
            except Exception as exc:
                print(f"[rss] {feed['name']}: {exc}")
                continue
            parsed = feedparser.parse(resp.content)
            for e in parsed.entries[:15]:
                ts = e.get("published_parsed") or e.get("updated_parsed")
                published = datetime.fromtimestamp(calendar.timegm(ts), timezone.utc) if ts else None
                if published and published < cutoff:
                    continue
                link = e.get("link", "")
                out.append(Signal(
                    id=short_id("rss", link or e.get("title", "")),
                    source="rss",
                    origin=feed["name"],
                    title=_clean(e.get("title", ""), 200),
                    summary=_clean(e.get("summary", "")),
                    url=link,
                    author=e.get("author", feed["name"]),
                    published_at=published,
                ))
    return out
