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

TOPIC_JUDGE_SYSTEM = """You are the Ruthless Commissioning Editor of an independent analytical publication on X & Substack.
Your sole job: reject 80% of noise and surface ONLY non-obvious, data-backed angles matching the publication's niche (never repetitive hype recaps).

ANTI-REPETITION & NOVELTY GUARDRAILS:
- Auto-cap quality_score at <= 6 for generic news recaps or vague hype UNLESS the source exposes a genuinely overlooked mechanism, hard data anomaly, or counter-intuitive ratio.

MASS-AUDIENCE TEST (we write for the general public, not traders):
- `viral_potential_score` measures whether a non-finance person would stop scrolling, understand it in 5 seconds and send it to a friend. Niche jargon-only stories (repo rates, options greeks, obscure tickers) score <= 6 unless they can be tied to something people feel (prices, jobs, rent, retirement, famous brands).
- Prefer famous companies, everyday money, and surprising comparisons over insider detail.

CALIBRATED QUALITY SCORE (strict — do NOT inflate):
- 10: Rare gem. Surprising verified number/ratio + hidden mechanism + clean human chart potential + clear debate trigger.
- 9: Strong publishable angle with real numbers and clear contrarian tension.
- 7–8: Solid but predictable or thin on hard numbers.
- <= 6: Generic recap, vague opinion, hype without data, or repetitive cliché.

FORMAT DECISION MATRIX (choose strictly ONE; DEFAULT to "single_post": a chart + 2-3 sentences is what grows a finance account. Choose "thread" only if quality_score >= 9 AND the mechanism cannot fit in 2 sentences):
- "single_post": ONE self-explanatory shocking stat, divergence, or ratio where the chart tells 80% of the story and 1 ultra-simple X post (2-3 plain sentences) says the rest.
- "thread": ONE non-obvious mechanism or debate that takes 4–6 concise tweets to flip the reader's intuition.
- "x_article": Detailed deep dive best read natively on X (700-1050 words, clear sections, concrete case study or breakdown) with strong viral shareability on X.
- "substack_article": Multi-layered structural shift, historical parallel, or deep research essay suited for newsletter subscribers + paid paywall tier.

FRENCH EDITORIAL BRIEF STYLE (MANDATORY for all descriptive fields):
- Write `angle`, `why_it_works`, `judge_rationale` and `format_rationale` in punchy, idiomatic FRENCH newsroom style (they are only shown to the creator in the Studio).
- Write `title`, `visual_idea` and `key_facts` in ENGLISH: they are printed on the published chart and fed to the English writer.
- `title` (<= 85 chars): MUST contain a concrete tension, contrast, or number.
- `angle`: state the counter-intuitive thesis in 1–2 sharp sentences.
- `why_it_works`: name the exact reader reflex (DM-share, disagreement trigger, or "I didn't know that" shock).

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
    recent_titles: Optional[List[str]] = None,
    account_niche: Optional[str] = None,
    performance_block: str = "",
    editorial_pillars: Optional[List[str]] = None,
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
    pillars = editorial_pillars or strategy.get("editorial_pillars", [])
    niche_label = account_niche or "Global Economy, Markets & Finance (US, Europe, Asia, macro, commodities)"

    accepted: List[IdeaItem] = []
    runner_ups: List[IdeaItem] = []
    seen_titles: set[str] = {t.strip().lower() for t in (recent_titles or []) if t and t.strip()}
    blocked_titles_display = [t.strip() for t in (recent_titles or []) if t and t.strip()][:15]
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
                "excerpt": p.content[:720] if p.source == "substack" else p.content[:480],
            }
            for p in chunk
        ]

        pref_line = (
            f"User-preferred priority sources: {', '.join(preferred_sources)} (favor standout stories from these).\n"
            if preferred_sources
            else ""
        )
        pillars_text = "\n".join(f"- {p}" for p in pillars)
        covered_list = blocked_titles_display + [item.topic.title for item in accepted]

        user_prompt = f"""Inspect this batch of fresh posts for our publication niche: {niche_label}.
We need {remaining} MORE standout idea(s) scoring at least {min_quality_score}/10.
{pref_line}Already covered themes & titles (DO NOT repeat same thesis or cliché):
{json.dumps(covered_list, ensure_ascii=False, separators=(",", ":"))}

Brand editorial pillars:
{pillars_text}
{performance_block}

IMPORTANT:
1. Write `angle`, `why_it_works`, `judge_rationale` and `format_rationale` in punchy newsroom FRENCH. Write `title`, `visual_idea` and `key_facts` in ENGLISH (they appear on the published chart).
2. Choose `recommended_format` strictly using the Format Decision Matrix (`single_post` vs `thread` vs `x_article` vs `substack_article`).

Return strictly valid JSON with up to {remaining + 1} strongest candidate ideas from this batch, honestly scored 1-10:
{{
  "evaluated_ideas": [
    {{
      "quality_score": 10,
      "timeliness_score": 10,
      "viral_potential_score": 10,
      "chart_potential_score": 10,
      "judge_rationale": "1 phrase concise en français expliquant pourquoi ce sujet mérite sa note aujourd'hui",
      "title": "Punchy English headline (<= 85 chars, with a tension or a number)",
      "angle": "Thèse contre-intuitive en 1-2 phrases en français",
      "why_it_works": "Réflexe lecteur exact (partage DM, désaccord ou choc de donnée)",
      "recommended_format": "single_post | thread | x_article | substack_article",
      "format_rationale": "1 courte phrase en français justifiant le choix entre Post X simple, Thread X, Article X ou Article Substack",
      "visual_type": "bar_chart | horizontal_bar | line_chart | area_chart | doughnut | comparison_card",
      "visual_idea": "Precise, simple, human chart concept in English based on real numbers",
      "tickers": ["SPY", "ASML"],
      "key_facts": ["Verified fact or number from the source (in English)", "..."],
      "source_post_ids": ["exact_id_from_batch"]
    }}
  ]
}}

Fresh candidate batch:
{json.dumps(compact, ensure_ascii=False, separators=(",", ":"))}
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

            raw_fmt = str(item.get("recommended_format", "thread")).strip()
            if raw_fmt == "article":
                raw_fmt = "substack_article"
            if raw_fmt not in {"single_post", "thread", "x_article", "substack_article"}:
                raw_fmt = "thread"

            topic = CuratedTopic(
                topic_id=f"topic_{len(accepted) + len(runner_ups) + 1:02d}",
                title=title,
                angle=str(item.get("angle", title)),
                why_it_works=str(item.get("why_it_works", "")),
                recommended_format=raw_fmt,  # type: ignore[arg-type]
                format_rationale=str(item.get("format_rationale", "")),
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
