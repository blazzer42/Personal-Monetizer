"""Ultra-fast Hacker News finance & markets scraper via the free Algolia HN API."""

from __future__ import annotations

import hashlib
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from typing import Any, Dict, List

import requests

from src.scrapers.models import RawPost
from src.utils.config import load_sources_config
from src.utils.logger import get_logger

logger = get_logger(__name__)

HN_ALGOLIA_URL = "https://hn.algolia.com/api/v1/search_by_date"
DEFAULT_HN_QUERIES = [
    "stocks",
    "market",
    "economy",
    "Nvidia",
    "inflation",
    "earnings",
    "investing",
    "Fed",
]


def load_hn_queries() -> List[str]:
    """Load optional Hacker News finance queries from ``config/sources.json``."""
    configured = load_sources_config().get("hackernews_queries")
    if isinstance(configured, list) and configured:
        return [str(q) for q in configured if str(q).strip()]
    return DEFAULT_HN_QUERIES


def _query_algolia_hn(query: str, cutoff_epoch: int, min_points: int = 10) -> List[RawPost]:
    posts: List[RawPost] = []
    params = {
        "query": query,
        "tags": "story",
        "numericFilters": f"created_at_i>{cutoff_epoch},points>{min_points}",
        "hitsPerPage": "6",
    }
    try:
        resp = requests.get(HN_ALGOLIA_URL, params=params, timeout=6)
        if resp.status_code != 200:
            logger.warning("Algolia HN returned status %s for query '%s'", resp.status_code, query)
            return []

        for hit in resp.json().get("hits", []):
            title = str(hit.get("title") or "").strip()
            object_id = str(hit.get("objectID") or "").strip()
            if not title or not object_id:
                continue

            url = str(hit.get("url") or f"https://news.ycombinator.com/item?id={object_id}").strip()
            hn_discussion = f"https://news.ycombinator.com/item?id={object_id}"
            points = int(hit.get("points") or 0)
            comments = int(hit.get("num_comments") or 0)
            created_at = str(hit.get("created_at") or datetime.now(timezone.utc).isoformat())
            story_text = str(hit.get("story_text") or "").strip()

            excerpt = (
                f"Hacker News trending finance/tech discussion ({points} points, {comments} comments). "
                f"Discussion: {hn_discussion}. {story_text}"
            ).strip()[:1500]

            posts.append(
                RawPost(
                    id=hashlib.md5(url.encode("utf-8")).hexdigest(),
                    source="hackernews",
                    author_or_subreddit="Hacker News",
                    title=title,
                    url=url,
                    published_at=created_at,
                    content=excerpt,
                    score=points + 2 * comments,
                    category="markets_tech",
                )
            )
    except Exception as exc:
        logger.warning("Error querying Hacker News Algolia for '%s': %s", query, exc)
    return posts


def scrape_hackernews(
    lookback_days: int = 3,
    min_points: int = 10,
    queries_override: List[str] | None = None,
) -> List[RawPost]:
    """Scrape fresh high-engagement Hacker News stories in parallel (< 0.5s)."""
    queries = queries_override if queries_override else load_hn_queries()
    cutoff_epoch = int(time.time()) - max(1, lookback_days) * 86400

    all_hits: List[RawPost] = []
    with ThreadPoolExecutor(max_workers=min(6, len(queries))) as pool:
        futures = [pool.submit(_query_algolia_hn, q, cutoff_epoch, min_points) for q in queries]
        for fut in as_completed(futures):
            all_hits.extend(fut.result())

    # Deduplicate and sort by engagement score descending
    deduped: Dict[str, RawPost] = {}
    for post in all_hits:
        prev = deduped.get(post.id)
        if not prev or (post.score or 0) > (prev.score or 0):
            deduped[post.id] = post

    ranked = sorted(deduped.values(), key=lambda p: p.score or 0, reverse=True)
    logger.info("Scraped %d fresh Hacker News finance stories across %d queries.", len(ranked), len(queries))
    return ranked
