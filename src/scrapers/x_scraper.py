"""X (Twitter) inspiration scraper supporting RSS bridges and X API v2."""

from __future__ import annotations

import hashlib
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

import feedparser
import requests
from bs4 import BeautifulSoup

from src.scrapers.models import RawPost
from src.utils.config import load_sources_config
from src.utils.logger import get_logger

logger = get_logger(__name__)

DEFAULT_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
    )
}


def load_x_sources() -> List[Dict[str, Any]]:
    """Load configured X accounts from ``config/sources.json``."""
    return load_sources_config().get("x_accounts", [])


def _scrape_x_via_rss(
    handle: str,
    rss_url: str,
    category: str,
    cutoff_time: datetime,
) -> List[RawPost]:
    """Fetch recent posts for an X account via an RSS bridge (RSS.app / Nitter)."""
    posts: List[RawPost] = []
    try:
        response = requests.get(rss_url, headers=DEFAULT_HEADERS, timeout=12)
        if response.status_code != 200:
            logger.warning("X RSS bridge returned %s for @%s", response.status_code, handle)
            return posts

        feed = feedparser.parse(response.content)
        for entry in feed.entries[:10]:
            pub_date = None
            for field_name in ("published_parsed", "updated_parsed"):
                parsed = getattr(entry, field_name, None)
                if parsed:
                    try:
                        pub_date = datetime(*parsed[:6], tzinfo=timezone.utc)
                        break
                    except Exception:
                        continue

            if pub_date and pub_date < cutoff_time:
                continue

            post_url = entry.get("link", "").strip()
            if not post_url:
                continue

            raw_summary = entry.get("summary", entry.get("title", ""))
            clean_text = BeautifulSoup(raw_summary, "html.parser").get_text(separator=" ", strip=True)
            title = clean_text[:120] + ("..." if len(clean_text) > 120 else "")
            post_id = hashlib.md5(post_url.encode("utf-8")).hexdigest()

            posts.append(
                RawPost(
                    id=post_id,
                    source="x",
                    author_or_subreddit=f"@{handle}",
                    title=title or f"Post by @{handle}",
                    url=post_url,
                    published_at=(
                        pub_date.isoformat() if pub_date else datetime.now(timezone.utc).isoformat()
                    ),
                    content=clean_text[:1500],
                    score=0,
                    category=category,
                )
            )
    except Exception as exc:
        logger.error("Error scraping X RSS bridge for @%s: %s", handle, exc)

    return posts


def _scrape_x_via_api(
    handle: str,
    bearer_token: str,
    category: str,
    cutoff_time: datetime,
) -> List[RawPost]:
    """Fetch recent tweets for an X account using X API v2 Recent Search."""
    posts: List[RawPost] = []
    headers = {"Authorization": f"Bearer {bearer_token}"}
    params = {
        "query": f"from:{handle} -is:retweet -is:reply",
        "max_results": "10",
        "tweet.fields": "created_at,public_metrics",
    }

    try:
        response = requests.get(
            "https://api.x.com/2/tweets/search/recent",
            headers=headers,
            params=params,
            timeout=12,
        )
        if response.status_code != 200:
            logger.warning(
                "X API v2 returned status %s for @%s: %s",
                response.status_code,
                handle,
                response.text[:200],
            )
            return posts

        payload = response.json()
        for tweet in payload.get("data", []):
            tweet_id = tweet.get("id")
            text = tweet.get("text", "").strip()
            created_at = tweet.get("created_at", datetime.now(timezone.utc).isoformat())

            try:
                pub_date = datetime.fromisoformat(created_at.replace("Z", "+00:00"))
                if pub_date < cutoff_time:
                    continue
            except Exception:
                pass

            metrics = tweet.get("public_metrics", {})
            engagement_score = (
                int(metrics.get("like_count", 0))
                + 2 * int(metrics.get("retweet_count", 0))
                + 3 * int(metrics.get("bookmark_count", 0))
            )
            url = f"https://x.com/{handle}/status/{tweet_id}"
            title = text.splitlines()[0][:120]

            posts.append(
                RawPost(
                    id=hashlib.md5(url.encode("utf-8")).hexdigest(),
                    source="x",
                    author_or_subreddit=f"@{handle}",
                    title=title,
                    url=url,
                    published_at=created_at,
                    content=text[:1500],
                    score=engagement_score,
                    category=category,
                )
            )
    except Exception as exc:
        logger.error("Error querying X API v2 for @%s: %s", handle, exc)

    return posts


def scrape_x(bearer_token: Optional[str] = None, lookback_days: int = 14) -> List[RawPost]:
    """Scrape configured X finance accounts via RSS bridge or X API v2.

    Falls back gracefully (returning an empty list) when neither ``rss_url``
    nor ``X_BEARER_TOKEN`` is configured, so the rest of the pipeline keeps running.

    Args:
        bearer_token: Optional X API v2 Bearer Token.
        lookback_days: Number of days in the past to retain posts from.

    Returns:
        List of ``RawPost`` objects collected from X.
    """
    sources = load_x_sources()
    posts: List[RawPost] = []
    cutoff_time = datetime.now(timezone.utc) - timedelta(days=lookback_days)
    active_sources = 0

    for source in sources:
        handle = str(source.get("handle", "")).lstrip("@").strip()
        if not handle:
            continue

        rss_url = str(source.get("rss_url", "")).strip()
        category = source.get("category", "finance")

        if rss_url:
            active_sources += 1
            posts.extend(_scrape_x_via_rss(handle, rss_url, category, cutoff_time))
        elif bearer_token:
            active_sources += 1
            posts.extend(_scrape_x_via_api(handle, bearer_token, category, cutoff_time))

    if active_sources == 0:
        logger.info(
            "X scraper skipped (no X_BEARER_TOKEN or rss_url configured in config/sources.json)."
        )
    else:
        logger.info("Scraped %d X posts across %d active accounts.", len(posts), active_sources)

    return posts
