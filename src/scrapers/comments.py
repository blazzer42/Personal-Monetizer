"""Fetches real community comments from source posts (Hacker News, Reddit, Substack).

Injected during Stage 2 (content generation) so Gemini weaves real reader objections,
nuances, and field anecdotes into X posts to drive higher replies and engagement.
"""

from __future__ import annotations

import re
from typing import Any, Dict, List
from urllib.parse import urlparse

import feedparser
import requests
from bs4 import BeautifulSoup

from src.scrapers.models import RawPost
from src.utils.logger import get_logger

logger = get_logger(__name__)

HN_ITEM_ID_RE = re.compile(r"news\.ycombinator\.com/item\?id=(\d+)")
DEFAULT_HEADERS = {
    "User-Agent": "PersonalMonetizer/1.0 (+https://github.com/blazzer42/Personal-Monetizer)",
}


def _clean_html(raw: str, max_chars: int = 380) -> str:
    if not raw:
        return ""
    text = BeautifulSoup(raw, "html.parser").get_text(separator=" ", strip=True)
    return " ".join(text.split())[:max_chars]


def _fetch_hn_comments(item_id: str, max_comments: int = 8) -> List[Dict[str, str]]:
    """Fetch top-level reader comments from the free Algolia Hacker News Item API."""
    url = f"https://hn.algolia.com/api/v1/items/{item_id}"
    comments: List[Dict[str, str]] = []
    try:
        resp = requests.get(url, headers=DEFAULT_HEADERS, timeout=6)
        if resp.status_code != 200:
            return []
        children = resp.json().get("children") or []
        for child in children:
            if len(comments) >= max_comments:
                break
            raw_text = child.get("text") or ""
            cleaned = _clean_html(raw_text, max_chars=380)
            if len(cleaned) < 40:
                continue
            comments.append(
                {
                    "platform": "Hacker News",
                    "author": str(child.get("author") or "hn_user"),
                    "text": cleaned,
                }
            )
    except Exception as exc:
        logger.debug("Could not fetch HN comments for item %s: %s", item_id, exc)
    return comments


def _fetch_reddit_comments(post_url: str, max_comments: int = 6) -> List[Dict[str, str]]:
    """Attempt to fetch top Reddit thread comments via RSS (fails silently if IP is blocked)."""
    rss_url = post_url.rstrip("/") + ".rss"
    comments: List[Dict[str, str]] = []
    try:
        resp = requests.get(rss_url, headers=DEFAULT_HEADERS, timeout=6)
        if resp.status_code != 200:
            return []
        feed = feedparser.parse(resp.content)
        # First entry is typically the OP; subsequent entries are comments
        for entry in feed.entries[1:]:
            if len(comments) >= max_comments:
                break
            cleaned = _clean_html(entry.get("summary", ""), max_chars=380)
            if len(cleaned) < 35:
                continue
            comments.append(
                {
                    "platform": "Reddit",
                    "author": str(entry.get("author") or "redditor"),
                    "text": cleaned,
                }
            )
    except Exception as exc:
        logger.debug("Could not fetch Reddit comments for %s: %s", post_url, exc)
    return comments


def _fetch_substack_comments(post_url: str, max_comments: int = 5) -> List[Dict[str, str]]:
    """Attempt to fetch public Substack post comments via the public comments endpoint."""
    comments: List[Dict[str, str]] = []
    try:
        parsed = urlparse(post_url)
        parts = [p for p in parsed.path.split("/") if p]
        if len(parts) >= 2 and parts[0] == "p":
            slug = parts[1]
            api_url = f"{parsed.scheme}://{parsed.netloc}/api/v1/post/{slug}/comments?sort=best_first"
            resp = requests.get(api_url, headers=DEFAULT_HEADERS, timeout=6)
            if resp.status_code != 200:
                return []
            payload = resp.json()
            raw_comments = payload.get("comments", []) if isinstance(payload, dict) else []
            for item in raw_comments:
                if len(comments) >= max_comments:
                    break
                body = _clean_html(str(item.get("body") or ""), max_chars=380)
                if len(body) < 35:
                    continue
                comments.append(
                    {
                        "platform": "Substack",
                        "author": str(item.get("name") or "reader"),
                        "text": body,
                    }
                )
    except Exception as exc:
        logger.debug("Could not fetch Substack comments for %s: %s", post_url, exc)
    return comments


def fetch_comments_for_posts(
    source_posts: List[RawPost],
    max_total: int = 10,
) -> List[Dict[str, str]]:
    """Collect real reader comments across all source posts attached to an idea.

    Args:
        source_posts: Source ``RawPost`` items backing a curated idea.
        max_total: Maximum total comments returned to keep Gemini prompts focused.

    Returns:
        List of ``{"platform", "author", "text"}`` dictionaries.
    """
    collected: List[Dict[str, str]] = []
    seen_hn_ids: set[str] = set()

    for post in source_posts:
        if len(collected) >= max_total:
            break

        # 1. Hacker News comments (either direct HN post or HN link inside content)
        hn_match = HN_ITEM_ID_RE.search(f"{post.url} {post.content}")
        if hn_match:
            item_id = hn_match.group(1)
            if item_id not in seen_hn_ids:
                seen_hn_ids.add(item_id)
                collected.extend(_fetch_hn_comments(item_id, max_comments=max_total - len(collected)))

        # 2. Reddit comments
        if len(collected) < max_total and "reddit.com/r/" in post.url and "/comments/" in post.url:
            collected.extend(_fetch_reddit_comments(post.url, max_comments=max_total - len(collected)))

        # 3. Substack public comments
        if len(collected) < max_total and post.source == "substack":
            collected.extend(_fetch_substack_comments(post.url, max_comments=max_total - len(collected)))

    if collected:
        logger.info("Fetched %d real community comment(s) from source discussions.", len(collected))
    return collected[:max_total]
