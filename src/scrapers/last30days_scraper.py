"""Trend discovery scraper powered by the installed ``last30days`` skill engine."""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from src.scrapers.models import RawPost
from src.utils.config import PROJECT_ROOT, load_sources_config
from src.utils.logger import get_logger

logger = get_logger(__name__)

DEFAULT_LAST30DAYS_SCRIPT = PROJECT_ROOT / ".agents" / "skills" / "last30days" / "scripts" / "last30days.py"
EXCLUDED_RESULT_SOURCES = {"jobs"}


def resolve_last30days_script(custom_path: Optional[str | Path] = None) -> Optional[Path]:
    """Locate the installed ``last30days.py`` engine script."""
    candidates: List[Path] = []
    if custom_path:
        candidates.append(Path(custom_path))
    env_path = os.getenv("LAST30DAYS_SCRIPT_PATH")
    if env_path:
        candidates.append(Path(env_path))
    candidates.extend(
        [
            DEFAULT_LAST30DAYS_SCRIPT,
            Path.home() / ".agents" / "skills" / "last30days" / "scripts" / "last30days.py",
        ]
    )
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    return None


def load_last30days_queries() -> List[Dict[str, Any]]:
    """Load configured ``last30days`` trend queries from ``config/sources.json``."""
    return load_sources_config().get("last30days_queries", [])


def _parse_json_from_output(stdout_text: str) -> Dict[str, Any]:
    """Extract the trailing JSON object emitted by ``last30days.py --emit=json``."""
    start = stdout_text.find("{")
    end = stdout_text.rfind("}")
    if start == -1 or end == -1 or end <= start:
        raise ValueError("No JSON object found in last30days stdout.")
    return json.loads(stdout_text[start : end + 1])


def _compute_engagement_score(engagement: Any) -> int:
    """Collapse platform-specific engagement metrics into a single comparable integer."""
    if not isinstance(engagement, dict):
        return 0
    total = 0
    for key, weight in (
        ("score", 1),
        ("likes", 1),
        ("upvotes", 1),
        ("points", 1),
        ("num_comments", 2),
        ("comments", 2),
        ("retweets", 2),
        ("bookmarks", 3),
    ):
        val = engagement.get(key)
        if isinstance(val, (int, float)):
            total += int(val) * weight
    return total


def _normalize_published_at(raw_date: Optional[str]) -> str:
    """Normalize a ``YYYY-MM-DD`` or ISO string into an ISO 8601 UTC timestamp."""
    if not raw_date:
        return datetime.now(timezone.utc).isoformat()
    text = str(raw_date).strip()
    if len(text) == 10 and text[4] == "-" and text[7] == "-":
        return f"{text}T00:00:00+00:00"
    return text


def scrape_last30days(
    lookback_days: int = 14,
    max_queries: int = 2,
    timeout_seconds: int = 90,
    script_path: Optional[str | Path] = None,
    sources_override: Optional[str] = None,
    mock: bool = False,
    queries_override: Optional[List[str]] = None,
) -> List[RawPost]:
    """Run ``last30days.py`` across configured finance trend queries and return ``RawPost`` items.

    Rotates queries daily (based on day-of-year) when more queries are configured than
    ``max_queries`` so the pipeline covers broad US finance topics without exceeding run time.

    Args:
        lookback_days: Lookback window in days passed via ``--days``.
        max_queries: Maximum number of queries to execute in one pipeline run.
        timeout_seconds: Subprocess timeout per query.
        script_path: Optional explicit path to ``last30days.py``.
        mock: Pass ``--mock`` to ``last30days.py`` for offline testing.

    Returns:
        Deduplicated list of ``RawPost`` items discovered by ``last30days``.
    """
    engine_script = resolve_last30days_script(script_path)
    if not engine_script:
        logger.info("last30days script not installed; skipping last30days trend discovery.")
        return []

    queries = (
        [{"query": q, "category": "user_idea"} for q in queries_override if q and q.strip()]
        if queries_override
        else load_last30days_queries()
    )
    if not queries:
        logger.info("No last30days_queries configured in config/sources.json.")
        return []

    # Rotate starting query index daily so every query gets covered across the week
    day_offset = datetime.now(timezone.utc).timetuple().tm_yday % len(queries)
    rotated = queries[day_offset:] + queries[:day_offset]
    selected_queries = rotated[: max(1, max_queries)]

    posts: List[RawPost] = []
    seen_ids: set[str] = set()

    for q_cfg in selected_queries:
        query_text = str(q_cfg.get("query", "")).strip()
        if not query_text:
            continue
        category = str(q_cfg.get("category", "finance_trends"))
        sources_arg = (
            sources_override.strip()
            if sources_override is not None
            else str(q_cfg.get("sources", "")).strip()
        )

        cmd = [
            sys.executable,
            str(engine_script),
            query_text,
            "--emit=json",
            "--json-profile=agent",
            "--quick",
            "--days",
            str(min(max(lookback_days, 1), 30)),
            "--no-browser-cookies",
        ]
        if mock:
            cmd.append("--mock")
        else:
            cmd.append("--auto-resolve")
            if sources_arg:
                cmd.extend(["--search", sources_arg])

        try:
            logger.info("Running last30days trend query: '%s'", query_text)
            completed = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                timeout=timeout_seconds,
                check=False,
            )
            if completed.returncode != 0:
                logger.warning(
                    "last30days exited with code %s for query '%s': %s",
                    completed.returncode,
                    query_text,
                    completed.stderr[:250].strip(),
                )
                continue

            payload = _parse_json_from_output(completed.stdout)
            for item in payload.get("results", []):
                item_source = str(item.get("source", "web")).lower()
                if item_source in EXCLUDED_RESULT_SOURCES:
                    continue

                url = str(item.get("url", "")).strip()
                title = str(item.get("title", "")).strip()
                if not url or not title:
                    continue

                post_id = hashlib.md5(url.encode("utf-8")).hexdigest()
                if post_id in seen_ids:
                    continue
                seen_ids.add(post_id)

                summary = str(item.get("summary", "")).strip()
                score = _compute_engagement_score(item.get("engagement"))

                posts.append(
                    RawPost(
                        id=post_id,
                        source="last30days",
                        author_or_subreddit=f"last30days:{item_source}",
                        title=title,
                        url=url,
                        published_at=_normalize_published_at(item.get("published_at")),
                        content=(summary or title)[:1500],
                        score=score,
                        category=category,
                    )
                )
        except subprocess.TimeoutExpired:
            logger.warning("last30days timed out after %ds for query '%s'.", timeout_seconds, query_text)
        except Exception as exc:
            logger.warning("last30days query '%s' failed: %s", query_text, exc)

    logger.info(
        "Collected %d trend post(s) via last30days across %d query(ies).",
        len(posts),
        len(selected_queries),
    )
    return posts
