"""Topic Quality Gate Agent with batch evaluation and early stopping at 10/10."""

from __future__ import annotations

import json
import threading
from datetime import datetime, timezone
from typing import Callable, Dict, List, Optional

from src.processors.curator import build_fallback_topics
from src.processors.llm_client import GeminiClient
from src.processors.models import CuratedTopic, IdeaItem
from src.scrapers.models import RawPost
from src.utils.config import Settings, load_strategy_config
from src.utils.logger import get_logger

logger = get_logger(__name__)

ProgressCallback = Callable[[str], None]

TOPIC_JUDGE_SYSTEM = """You are a sharp Global Economy & Financial Markets Editor-in-Chief acting as a strict Topic Quality Gate.
Your job is to inspect a small batch of recent economy, macro, and financial market posts (worldwide: US, Europe/ECB, Asia/China, commodities, currencies, tech/corporate economics, personal finance—NOT exclusively US) and identify ONLY elite, timely topics worth turning into viral posts or videos.

CRITICAL LANGUAGE RULE:
Even though the raw source posts are in English, you MUST write ALL descriptive fields (`title`, `angle`, `why_it_works`, `judge_rationale`, `visual_idea`, `key_facts`) in crisp, natural FRENCH so the founder can scan and pick ideas effortlessly in French inside their Workflow Studio dashboard.

Scoring rubric (1 to 10):
- timeliness_score (1-10): Is this fresh, relevant RIGHT NOW (current macro shift, earnings, central bank move, energy/commodities, market tension)?
- viral_potential_score (1-10): Does it have sharp contrarian tension, a surprising contrast, or a debate-triggering angle that makes everyday readers reply and share?
- chart_potential_score (1-10): Are there concrete numbers, percentages, multiples, or named tickers/indices (SPY, ASML, NVDA, EZU, GLD, etc.) we can turn into a scroll-stopping Chart.js graphic?
- quality_score (1-10): Overall editorial verdict. Award 9-10 to genuinely compelling, timely, high-conviction economy/finance topics.

Return strictly valid JSON matching the requested schema."""


def _make_idea_item(
    topic: CuratedTopic,
    posts_by_id: Dict[str, RawPost],
    quality_score: int,
    timeliness_score: int,
    viral_potential_score: int,
    chart_potential_score: int,
    rationale: str,
    seq: int,
) -> IdeaItem:
    now = datetime.now(timezone.utc)
    attached_posts = [
        posts_by_id[pid].model_dump()
        for pid in topic.source_post_ids
        if pid in posts_by_id
    ]
    return IdeaItem(
        idea_id=f"idea_{now.strftime('%Y%m%d_%H%M%S')}_{seq:02d}",
        created_at=now.isoformat(),
        status="queued",
        quality_score=max(1, min(10, quality_score)),
        timeliness_score=max(1, min(10, timeliness_score)),
        viral_potential_score=max(1, min(10, viral_potential_score)),
        chart_potential_score=max(1, min(10, chart_potential_score)),
        judge_rationale=rationale,
        topic=topic,
        source_posts=attached_posts,
    )


def judge_topics_early_stop(
    posts: List[RawPost],
    settings: Settings,
    target_ideas: int = 2,
    min_quality_score: int = 10,
    batch_size: int = 8,
    max_batches: int = 4,
    preferred_sources: Optional[List[str]] = None,
    llm_client: Optional[GeminiClient] = None,
    dry_run: bool = False,
    cancel_event: Optional[threading.Event] = None,
    on_progress: Optional[ProgressCallback] = None,
) -> List[IdeaItem]:
    """Evaluate fresh candidate posts in small batches and STOP IMMEDIATELY once target 10/10 ideas are found.

    Args:
        posts: Fresh candidate posts ordered newest-first.
        settings: Pipeline runtime settings.
        target_ideas: Number of top-tier ideas needed before stopping immediately.
        min_quality_score: Minimum quality score required to accept an idea (default: 10/10).
        batch_size: Number of posts inspected per fast Gemini call.
        max_batches: Safety cap on batches evaluated so token spend stays bounded.
        llm_client: Optional shared ``GeminiClient``.
        dry_run: If True, builds deterministic 10/10 preview ideas without API calls.
        cancel_event: Optional threading event allowing instant user cancellation.
        on_progress: Optional callback streaming live status lines to the Web UI.

    Returns:
        List of up to ``target_ideas`` accepted ``IdeaItem`` objects.
    """
    def emit(msg: str) -> None:
        logger.info(msg)
        if on_progress:
            on_progress(msg)

    if not posts:
        emit("No fresh candidate posts available to judge.")
        return []

    posts_by_id = {p.id: p for p in posts}

    if dry_run:
        fallback_topics = build_fallback_topics(posts, max_topics=target_ideas)
        accepted = [
            _make_idea_item(
                topic=t,
                posts_by_id=posts_by_id,
                quality_score=10,
                timeliness_score=10,
                viral_potential_score=10,
                chart_potential_score=10,
                rationale="Dry-run perfect 10/10 sample idea: sharp data contrast + clear Chart.js angle.",
                seq=i,
            )
            for i, t in enumerate(fallback_topics, start=1)
        ]
        emit(f"Dry-run: found {len(accepted)}/{target_ideas} ideas (10/10) — stopped early.")
        return accepted

    client = llm_client or GeminiClient(
        api_key=settings.gemini_api_key or "",
        model=settings.gemini_model,
    )
    strategy = load_strategy_config()
    pillars = strategy.get("editorial_pillars", [])

    accepted: List[IdeaItem] = []
    runner_ups: List[IdeaItem] = []
    seen_titles: set[str] = set()
    total_batches = min(max_batches, (len(posts) + batch_size - 1) // batch_size)

    for batch_idx in range(total_batches):
        if cancel_event and cancel_event.is_set():
            emit("Idea hunt cancelled by user.")
            break

        remaining = target_ideas - len(accepted)
        if remaining <= 0:
            break

        chunk = posts[batch_idx * batch_size : (batch_idx + 1) * batch_size]
        emit(
            f"Quality Gate Agent reviewing batch {batch_idx + 1}/{total_batches} "
            f"({len(chunk)} fresh posts; need {remaining} more >= {min_quality_score}/10)..."
        )

        compact = [
            {
                "id": p.id,
                "source": p.source,
                "author_or_subreddit": p.author_or_subreddit,
                "published_at": p.published_at,
                "score": p.score,
                "title": p.title,
                "url": p.url,
                "excerpt": p.content[:550],
            }
            for p in chunk
        ]

        pref_line = (
            f"User-preferred priority sources: {', '.join(preferred_sources)} (favor standout stories from these).\n"
            if preferred_sources
            else ""
        )

        user_prompt = f"""Inspect this batch of fresh global economy & finance posts (US, Europe, Asia, commodities, macro, markets).
We need {remaining} MORE standout idea(s) scoring at least {min_quality_score}/10.
{pref_line}Already selected titles (do NOT duplicate): {json.dumps(sorted(seen_titles), ensure_ascii=False)}

Brand editorial pillars:
{json.dumps(pillars, indent=2)}

IMPORTANT: Write `title`, `angle`, `why_it_works`, `judge_rationale`, `visual_idea`, and `key_facts` strictly in FRENCH!

Return strictly valid JSON with up to {remaining + 1} strongest candidate ideas from this batch, honestly scored 1-10:
{{
  "evaluated_ideas": [
    {{
      "quality_score": 10,
      "timeliness_score": 10,
      "viral_potential_score": 10,
      "chart_potential_score": 10,
      "judge_rationale": "1 phrase concise en français expliquant pourquoi ce sujet mérite sa note aujourd'hui",
      "title": "Titre éditorial percutant en français",
      "angle": "Angle analytique original ou contrarian en français",
      "why_it_works": "Pourquoi ce sujet déclenche des likes, partages et commentaires",
      "recommended_format": "thread | single_post | article",
      "visual_type": "bar_chart | horizontal_bar | line_chart | doughnut | comparison_card",
      "visual_idea": "Concept précis de graphique Chart.js en français basé sur des chiffres réels",
      "tickers": ["SPY", "ASML"],
      "key_facts": ["Fait ou chiffre vérifié issu de la source (en français)", "..."],
      "source_post_ids": ["exact_id_from_batch"]
    }}
  ]
}}

Fresh candidate batch:
{json.dumps(compact, indent=2, ensure_ascii=False)}
"""

        try:
            payload = client.complete_json(
                system_prompt=TOPIC_JUDGE_SYSTEM,
                user_prompt=user_prompt,
                max_tokens=2200,
                temperature=0.25,
            )
        except Exception as exc:
            emit(f"Warning: Batch {batch_idx + 1} judgment failed ({exc}); moving to next batch.")
            continue

        candidates = payload.get("evaluated_ideas", [])
        candidates.sort(key=lambda x: int(x.get("quality_score", 0)), reverse=True)

        for item in candidates:
            q_score = int(item.get("quality_score", 0))
            title = str(item.get("title", "")).strip()
            if not title or title.lower() in seen_titles:
                continue

            if q_score < 7:
                continue

            source_ids = [sid for sid in item.get("source_post_ids", []) if sid in posts_by_id]
            if not source_ids and chunk:
                source_ids = [chunk[0].id]

            source_urls = [posts_by_id[sid].url for sid in source_ids]
            source_names = sorted({posts_by_id[sid].author_or_subreddit for sid in source_ids})
            tickers = [
                str(t).upper().lstrip("$").strip()
                for t in item.get("tickers", [])
                if str(t).strip()
            ][:5]

            topic = CuratedTopic(
                topic_id=f"topic_{len(accepted) + len(runner_ups) + 1:02d}",
                title=title,
                angle=str(item.get("angle", title)),
                why_it_works=str(item.get("why_it_works", "")),
                recommended_format=item.get("recommended_format", "thread"),
                novelty_score=max(1, min(10, q_score)),
                visual_type=item.get("visual_type", "bar_chart"),
                visual_idea=str(item.get("visual_idea", "")),
                tickers=tickers,
                key_facts=[str(f) for f in item.get("key_facts", [])],
                source_post_ids=source_ids,
                source_urls=source_urls,
                source_names=source_names,
            )

            idea = _make_idea_item(
                topic=topic,
                posts_by_id=posts_by_id,
                quality_score=q_score,
                timeliness_score=int(item.get("timeliness_score", q_score)),
                viral_potential_score=int(item.get("viral_potential_score", q_score)),
                chart_potential_score=int(item.get("chart_potential_score", q_score)),
                rationale=str(item.get("judge_rationale", "")),
                seq=len(accepted) + len(runner_ups) + 1,
            )
            seen_titles.add(title.lower())

            if q_score < min_quality_score:
                runner_ups.append(idea)
                continue

            accepted.append(idea)
            emit(
                f"APPROVED ({q_score}/10): '{title}' "
                f"[{len(accepted)}/{target_ideas} target reached]"
            )

            if len(accepted) >= target_ideas:
                emit(
                    f"Early-stop triggered! Found {len(accepted)}/{target_ideas} ideas "
                    f"scoring >= {min_quality_score}/10 in batch {batch_idx + 1}/{total_batches}."
                )
                return accepted

    # Best-available safety net: never return empty when strong >=7/10 runner-ups exist
    if len(accepted) < target_ideas and runner_ups:
        runner_ups.sort(key=lambda x: x.quality_score, reverse=True)
        needed = target_ideas - len(accepted)
        promoted = runner_ups[:needed]
        accepted.extend(promoted)
        emit(
            f"Promoted {len(promoted)} best-available runner-up(s) "
            f"(scores: {[p.quality_score for p in promoted]}) so your queue stays active."
        )

    emit(
        f"Idea hunt complete: selected {len(accepted)}/{target_ideas} ideas "
        f"across {total_batches} batch(es)."
    )
    return accepted
