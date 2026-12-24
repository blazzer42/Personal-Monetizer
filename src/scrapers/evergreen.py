"""Subjects that are good any day of the year, read from Wikipedia (free, no key, no quota)."""

from __future__ import annotations

import hashlib
import random
from datetime import datetime, timezone
from typing import Collection, Dict, List, Optional, Sequence
from urllib.parse import quote

import requests

from src.scrapers.models import RawPost
from src.utils.config import load_json_config
from src.utils.logger import get_logger

logger = get_logger(__name__)

SAVED_PAGES = ("evergreen/pages.json", "evergreen/stories.json")
WIKIPEDIA_API = "https://en.wikipedia.org/w/api.php"
HEADERS = {"User-Agent": "FinanceContentPipeline/1.0 (automated reader; low volume)"}


def page_id(title: str) -> str:
    """Stable id of a subject, stored in the history so that it is never used twice."""
    return "evergreen_" + hashlib.md5(title.strip().lower().encode("utf-8")).hexdigest()


def unused_titles(used_ids: Collection[str], count: int, pages: Optional[Sequence[str]] = None) -> List[str]:
    """Pick random subjects that were never used, from ``pages`` or else from ``config/evergreen.json``."""
    known = load_json_config("evergreen.json").get("wikipedia_pages", []) if pages is None else pages
    titles = [t for t in known if page_id(t) not in used_ids]
    return random.sample(titles, min(count, len(titles)))


def _read_live(title: str) -> Optional[Dict[str, str]]:
    params = {
        "action": "query", "prop": "extracts", "explaintext": 1, "redirects": 1,
        "format": "json", "formatversion": 2, "titles": title,
    }
    try:
        response = requests.get(WIKIPEDIA_API, params=params, headers=HEADERS, timeout=10)
        response.raise_for_status()
        page = response.json()["query"]["pages"][0]
    except (requests.RequestException, ValueError, KeyError, IndexError) as exc:
        logger.warning("Wikipedia page '%s' unavailable: %s", title, str(exc)[:60])
        return None
    return {"title": str(page.get("title") or title), "text": str(page.get("extract") or "")}


def _saved_copy(title: str) -> Optional[Dict[str, str]]:
    for name in SAVED_PAGES:
        page = load_json_config(name).get(title)
        if page:
            return page
    return None


def fetch_page(title: str, max_chars: int = 20_000) -> Optional[RawPost]:
    """Read the plain text of one Wikipedia page, or return ``None`` when it does not exist.

    Wikipedia refuses bursts from shared servers (HTTP 429), so our own subjects also have a copy in
    ``config/evergreen/``: a hunt never depends on Wikipedia answering.
    """
    page = _read_live(title) or _saved_copy(title)
    if not page:
        return None
    text = page["text"].split("\n== See also ==")[0].strip()
    if len(text) < 800:
        return None
    return RawPost(
        id=page_id(title),
        source="web",
        author_or_subreddit="Wikipedia",
        title=page["title"],
        url="https://en.wikipedia.org/wiki/" + quote(page["title"].replace(" ", "_")),
        published_at=datetime.now(timezone.utc).isoformat(),
        content=text[:max_chars],
        category="evergreen",
    )
