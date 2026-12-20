"""Reddit RSS scraper module (resilient against Reddit JSON 403 blocking)."""

from __future__ import annotations

import hashlib
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List

import feedparser
import requests
from bs4 import BeautifulSoup

from src.scrapers.models import RawPost
from src.utils.config import load_sources_config
from src.utils.logger import get_logger

logger = get_logger(__name__)

DEFAULT_HEADERS = {
    "User-Agent": "PersonalMonetizer/1.0 (+https://github.com/blazzer42/Personal-Monetizer)",
    "Accept": "application/rss+xml, application/xml;q=0.9, */*;q=0.8",
}


def load_reddit_sources() -> List[Dict[str, Any]]:
    """Load Subreddit sources from ``config/sources.json``."""
    return load_sources_config().get("subreddits", [])


def scrape_reddit(lookback_days: int = 14) -> List[RawPost]:
    """Scrape configured Reddit subreddits via RSS feeds.

    Args:
        lookback_days: Number of days in the past to retain posts from.

    Returns:
        List of ``RawPost`` objects collected across all configured subreddits.
    """
    sources = load_reddit_sources()
    posts: List[RawPost] = []
    cutoff_time = datetime.now(timezone.utc) - timedelta(days=lookback_days)

    consecutive_blocks = 0
    for idx, source in enumerate(sources):
        sub_name = source.get("name")
        if not sub_name:
            continue

        if consecutive_blocks >= 2:
            logger.info("Reddit is blocking this IP (403/429); fast-skipping remaining subreddits.")
            break

        if idx > 0:
            time.sleep(0.6)

        url = source.get("url") or f"https://www.reddit.com/r/{sub_name}/top/.rss?t=week"
        limit = int(source.get("limit", 10))
        category = source.get("category", "finance")

        try:
            response = requests.get(url, headers=DEFAULT_HEADERS, timeout=6)
            if response.status_code in {404, 429}:
                fallback_url = f"https://old.reddit.com/r/{sub_name}/.rss"
                response = requests.get(fallback_url, headers=DEFAULT_HEADERS, timeout=6)
            if response.status_code != 200:
                if response.status_code in {403, 429}:
                    consecutive_blocks += 1
                logger.warning("Reddit RSS returned status %s for r/%s", response.status_code, sub_name)
                continue
            consecutive_blocks = 0

            feed = feedparser.parse(response.content)
            for entry in feed.entries[:limit]:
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

                post_title = entry.get("title", "No Title").strip()
                raw_summary = entry.get("summary", entry.get("description", ""))
                soup = BeautifulSoup(raw_summary, "html.parser")
                clean_content = soup.get_text(separator=" ", strip=True)[:1500]
                post_id = hashlib.md5(post_url.encode("utf-8")).hexdigest()

                posts.append(
                    RawPost(
                        id=post_id,
                        source="reddit",
                        author_or_subreddit=f"r/{sub_name}",
                        title=post_title,
                        url=post_url,
                        published_at=(
                            pub_date.isoformat() if pub_date else datetime.now(timezone.utc).isoformat()
                        ),
                        content=clean_content,
                        score=0,
                        category=category,
                    )
                )
        except Exception as exc:
            logger.error("Error scraping Reddit r/%s: %s", sub_name, exc)

    logger.info("Scraped %d Reddit posts across %d subreddits.", len(posts), len(sources))
    return posts
