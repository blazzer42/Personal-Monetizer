"""AI curation processor powered by Gemini selecting high-signal US finance topics."""

from __future__ import annotations

import json
import re
from typing import Dict, List, Optional

from src.processors.llm_client import GeminiClient
from src.processors.models import CuratedTopic
from src.scrapers.models import RawPost
from src.utils.config import Settings, load_prompts_config, load_strategy_config
from src.utils.logger import get_logger

logger = get_logger(__name__)

TICKER_CANDIDATE_RE = re.compile(r"\$([A-Z]{1,5})\b|\b(SPY|QQQ|NVDA|AAPL|MSFT|AMZN|META|GOOGL|TSLA|BRK-B)\b")


def _format_posts_digest(posts: List[RawPost], max_posts: int) -> str:
    """Serialize candidate posts into a balanced compact JSON digest for Gemini."""
    substacks = [p for p in posts if p.source == "substack"]
    trends = sorted(
        [p for p in posts if p.source == "last30days"],
        key=lambda p: p.score or 0,
        reverse=True,
    )
    x_posts = [p for p in posts if p.source == "x"]
    reddits = [p for p in posts if p.source == "reddit"]

    selected: List[RawPost] = []
    buckets = [substacks, trends, x_posts, reddits]
    idx = 0
    while len(selected) < max_posts and any(buckets):
        bucket = buckets[idx % len(buckets)]
        if bucket:
            selected.append(bucket.pop(0))
        idx += 1

    compact = [
        {
            "id": p.id,
            "source": p.source,
            "author_or_subreddit": p.author_or_subreddit,
            "category": p.category,
            "title": p.title,
            "published_at": p.published_at,
            "score": p.score,
            "url": p.url,
            "excerpt": p.content[:600],
        }
        for p in selected
    ]
    return json.dumps(compact, indent=2, ensure_ascii=False)


def _extract_tickers_from_text(text: str) -> List[str]:
    """Extract plausible US ticker symbols mentioned in raw text."""
    found: List[str] = []
    for match in TICKER_CANDIDATE_RE.finditer(text):
        sym = match.group(1) or match.group(2)
        if sym and sym not in found:
            found.append(sym)
    return found[:4]


def build_fallback_topics(posts: List[RawPost], max_topics: int = 2) -> List[CuratedTopic]:
    """Deterministically build sample topics for dry-runs or offline tests."""
    topics: List[CuratedTopic] = []
    for index, post in enumerate(posts[:max_topics], start=1):
        tickers = _extract_tickers_from_text(f"{post.title} {post.content}")
        if not tickers and "S&P 500" in f"{post.title} {post.content}":
            tickers = ["SPY"]
        topics.append(
            CuratedTopic(
                topic_id=f"topic_{index:02d}",
                title=post.title,
                angle=(
                    f"Why most investors misread '{post.title}'—and what the underlying cash-flow math shows."
                ),
                why_it_works=(
                    f"High-signal debate from {post.author_or_subreddit} ({post.source}) with strong visual contrast."
                ),
                recommended_format="thread" if index == 1 else "single_post",
                novelty_score=8,
                visual_type="bar_chart" if index == 1 else "horizontal_bar",
                visual_idea="High-contrast Chart.js bar comparison showing the structural gap.",
                tickers=tickers,
                key_facts=[
                    f"Source: {post.author_or_subreddit}",
                    post.content[:220] if post.content else post.title,
                ],
                source_post_ids=[post.id],
                source_urls=[post.url],
                source_names=[post.author_or_subreddit],
            )
        )
    return topics


def curate_topics(
    posts: List[RawPost],
    settings: Settings,
    max_topics: Optional[int] = None,
    llm_client: Optional[GeminiClient] = None,
    dry_run: bool = False,
) -> List[CuratedTopic]:
    """Select the top niche, high-engagement finance topics using Gemini.

    Args:
        posts: Deduplicated list of raw posts from Substack, last30days, Reddit, and X.
        settings: Pipeline runtime settings.
        max_topics: Number of topics to select (defaults to ``settings.daily_topics_to_select``).
        llm_client: Optional pre-initialized ``GeminiClient`` (useful for tests).
        dry_run: If True, skips API calls and builds deterministic preview topics.

    Returns:
        Ordered list of ``CuratedTopic`` objects.
    """
    if not posts:
        logger.warning("No raw posts provided to curator.")
        return []

    target_count = max_topics or settings.daily_topics_to_select
    if dry_run:
        logger.info("Dry-run enabled: generating %d deterministic fallback topic(s).", target_count)
        return build_fallback_topics(posts, max_topics=target_count)

    client = llm_client or GeminiClient(
        api_key=settings.gemini_api_key or "",
        model=settings.gemini_model,
    )
    prompts = load_prompts_config()
    strategy = load_strategy_config()

    max_raw = int(strategy.get("pipeline", {}).get("max_raw_posts_for_curation", 45))
    pillars = strategy.get("editorial_pillars", [])
    digest = _format_posts_digest(posts, max_posts=max_raw)

    posts_by_id: Dict[str, RawPost] = {p.id: p for p in posts}

    user_prompt = f"""Analyze the following raw posts from US finance Substacks, Reddit communities, last30days trends, and X accounts.

Editorial pillars for our brand:
{json.dumps(pillars, indent=2)}

Task:
Select the top {target_count} MOST INNOVATIVE, DEBATE-WORTHY, DATA-RICH stock market or finance topics to turn into high-engagement English X content today.
Prioritize stories with concrete numbers, named US tickers/ETFs (so we can live-verify with yfinance), and clear Chart.js visual potential.

Return strictly valid JSON with this exact schema:
{{
  "topics": [
    {{
      "topic_id": "topic_01",
      "title": "Sharp editorial working title",
      "angle": "Contrarian or overlooked analytical angle with a clear human point of view",
      "why_it_works": "Why this triggers replies, bookmarks, and DM shares on X",
      "recommended_format": "thread | single_post | article",
      "novelty_score": 9,
      "visual_type": "bar_chart | horizontal_bar | line_chart | doughnut | comparison_card",
      "visual_idea": "Specific Chart.js chart concept using only verified numbers/metrics",
      "tickers": ["SPY", "NVDA"],
      "key_facts": ["Exact verified fact or number from the source(s)", "..."],
      "source_post_ids": ["exact_id_from_input"]
    }}
  ]
}}

Candidate raw posts:
{digest}
"""

    payload = client.complete_json(
        system_prompt=prompts.get("curator_system", "You are a senior US financial editor."),
        user_prompt=user_prompt,
        max_tokens=2500,
        temperature=0.35,
    )

    curated: List[CuratedTopic] = []
    for idx, item in enumerate(payload.get("topics", [])[:target_count], start=1):
        source_ids = [sid for sid in item.get("source_post_ids", []) if sid in posts_by_id]
        source_urls = [posts_by_id[sid].url for sid in source_ids]
        source_names = sorted({posts_by_id[sid].author_or_subreddit for sid in source_ids})
        tickers = [
            str(t).upper().lstrip("$").strip()
            for t in item.get("tickers", [])
            if str(t).strip()
        ][:5]

        curated.append(
            CuratedTopic(
                topic_id=item.get("topic_id") or f"topic_{idx:02d}",
                title=item["title"],
                angle=item["angle"],
                why_it_works=item.get("why_it_works", ""),
                recommended_format=item.get("recommended_format", "thread"),
                novelty_score=int(item.get("novelty_score", 8)),
                visual_type=item.get("visual_type", "bar_chart"),
                visual_idea=item.get("visual_idea", ""),
                tickers=tickers,
                key_facts=item.get("key_facts", []),
                source_post_ids=source_ids,
                source_urls=source_urls,
                source_names=source_names,
            )
        )

    logger.info("Curated %d topic(s) from %d candidate posts.", len(curated), len(posts))
    return curated
