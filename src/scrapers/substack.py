"""Substack RSS scraper module."""

from __future__ import annotations

import hashlib
from concurrent.futures import ThreadPoolExecutor, as_completed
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
    "User-Agent": (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
    )
}


def load_substack_sources() -> List[Dict[str, Any]]:
    """Load Substack RSS sources from ``config/sources.json``."""
    return load_sources_config().get("substacks", [])


def _extract_entry_text(entry: Any, max_chars: int = 1800) -> str:
    """Extract clean plain text from an RSS entry, preferring full content."""
    raw_html = ""
    if hasattr(entry, "content") and entry.content:
        raw_html = entry.content[0].get("value", "")
    if not raw_html:
        raw_html = entry.get("summary", entry.get("description", ""))

    soup = BeautifulSoup(raw_html, "html.parser")
    clean_text = soup.get_text(separator=" ", strip=True)
    return clean_text[:max_chars]


def _fetch_single_feed(source: Dict[str, Any], cutoff_time: datetime) -> List[RawPost]:
    """Fetch and parse one RSS feed with a short timeout."""
    name = source.get("name", "Unknown Substack")
    url = source.get("url")
    category = source.get("category", "finance")
    if not url:
        return []

    feed_posts: List[RawPost] = []
    try:
        response = requests.get(url, headers=DEFAULT_HEADERS, timeout=7)
        if response.status_code != 200:
            logger.warning("Substack RSS returned status %s for %s", response.status_code, name)
            return []

        feed = feedparser.parse(response.content)
        if feed.bozo and not feed.entries:
            logger.warning("Failed to parse RSS for %s: %s", name, feed.bozo_exception)
            return []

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

            post_title = entry.get("title", "No Title").strip()
            clean_content = _extract_entry_text(entry)
            post_id = hashlib.md5(post_url.encode("utf-8")).hexdigest()

            feed_posts.append(
                RawPost(
                    id=post_id,
                    source="substack",
                    author_or_subreddit=name,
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
        logger.error("Error scraping Substack %s (%s): %s", name, url, exc)

    return feed_posts


def scrape_substack(
    lookback_days: int = 14,
    sources_override: List[Dict[str, Any]] | None = None,
) -> List[RawPost]:
    """Scrape configured Substack & RSS feeds concurrently for recent posts."""
    sources = sources_override if sources_override else load_substack_sources()
    if not sources:
        return []

    cutoff_time = datetime.now(timezone.utc) - timedelta(days=lookback_days)
    posts: List[RawPost] = []
    with ThreadPoolExecutor(max_workers=min(8, len(sources))) as pool:
        futures = [pool.submit(_fetch_single_feed, src, cutoff_time) for src in sources]
        for fut in as_completed(futures):
            posts.extend(fut.result())

    logger.info("Scraped %d Substack/RSS posts across %d sources.", len(posts), len(sources))
    return posts
