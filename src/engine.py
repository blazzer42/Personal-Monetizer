"""High-level decoupled workflow engine shared by the Web Control Center and CLI.

Stage 1 (``hunt_ideas``): Fast parallel multi-source scrape -> recency sort ->
scout, research and side-by-side comparison of ideas (see topic_judge).

Stage 2 (``generate_content_for_idea``): On-demand single-idea generation running
yfinance -> human storytelling writer -> Chart.js PNG -> Fact-Checker -> Gemini Vision Critic.
"""

from __future__ import annotations

import threading
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple

from src.processors.llm_client import GeminiClient
from src.processors.models import ContentFormat, GeneratedDraft, IdeaItem, VisualStyle
from src.processors.topic_judge import PUBLISH_BAR, TechnicalFailure, select_best_ideas
from src.publishers.draft_exporter import export_drafts
from src.publishers.webhook import notify_drafts
from src.scrapers.hackernews import scrape_hackernews
from src.processors.performance import performance_notes
from src.scrapers.last30days_scraper import scrape_last30days
from src.utils.config import load_strategy_config
from src.scrapers.models import RawPost
from src.scrapers.reddit import scrape_reddit
from src.scrapers.substack import scrape_substack
from src.scrapers.x_scraper import scrape_x
from src.utils.accounts import AccountProfile
from src.utils.config import MonetizationStage, Settings
from src.utils.db import load_history, save_history
from src.utils.logger import get_logger
from src.utils.pipeline_store import PipelineStore

logger = get_logger(__name__)

ProgressCallback = Callable[[str], None]


ALL_SOURCES = ("substack", "hackernews", "reddit", "x", "last30days")


def editor_client(settings: Settings) -> GeminiClient:
    """Client for the two steps that decide quality: choosing the ideas and writing the post."""
    return GeminiClient(api_key=settings.gemini_api_key or "", model=settings.gemini_editor_model)


def normalize_sources(preferred_sources: Optional[List[str]]) -> List[str]:
    """Normalize and validate user-selected source names."""
    if not preferred_sources:
        return ["substack", "hackernews", "reddit", "last30days"]
    cleaned = [s.strip().lower() for s in preferred_sources if s and s.strip().lower() in ALL_SOURCES]
    return list(dict.fromkeys(cleaned)) or ["substack", "hackernews"]


def scrape_fresh_posts_parallel(
    settings: Settings,
    freshness_days: int = 3,
    enable_last30days: bool = True,
    preferred_sources: Optional[List[str]] = None,
    account: Optional[AccountProfile] = None,
    on_progress: Optional[ProgressCallback] = None,
) -> List[RawPost]:
    """Run ONLY the user-selected scrapers concurrently (using per-account sources when set)."""
    def emit(msg: str) -> None:
        logger.info(msg)
        if on_progress:
            on_progress(msg)

    active = normalize_sources(preferred_sources)
    src_cfg = account.sources if account else None
    # The default feeds are about finance: another account uses its own, or skips the source.
    own = account is not None and not account.markets
    emit(
        f"Scraping selected sources in parallel ({', '.join(active)} | window: {freshness_days}d"
        f"{f' | account: {account.name}' if account else ''})..."
    )

    tasks: Dict[str, Callable[[], List[RawPost]]] = {}
    if "substack" in active:
        feeds = src_cfg.substacks if (src_cfg and src_cfg.substacks) else None
        if feeds or not own:
            tasks["Substack"] = lambda feeds=feeds: scrape_substack(
                lookback_days=freshness_days,
                sources_override=feeds,
            )
    if "hackernews" in active:
        hn_q = src_cfg.hackernews_queries if (src_cfg and src_cfg.hackernews_queries) else ([account.niche] if own else None)
        tasks["HackerNews"] = lambda hn_q=hn_q: scrape_hackernews(
            lookback_days=freshness_days,
            min_points=40,  # below that, mostly niche links that nobody discussed
            queries_override=hn_q,
        )
    if "reddit" in active:
        subs = src_cfg.subreddits if (src_cfg and src_cfg.subreddits) else None
        if subs or not own:
            tasks["Reddit"] = lambda subs=subs: scrape_reddit(
                lookback_days=freshness_days,
                subreddits_override=subs,
            )
    if "x" in active and not own:
        tasks["X"] = lambda: scrape_x(
            bearer_token=settings.x_bearer_token,
            lookback_days=freshness_days,
        )
    if "last30days" in active and enable_last30days and settings.enable_last30days:
        l30_targets = [] if own else ["polymarket", "fxmacrodata"]
        l30_queries = list(src_cfg.last30days_queries) if src_cfg else []
        if own and not l30_queries:
            l30_queries = [account.niche]
        if "hackernews" in active:
            l30_targets.append("hackernews")
        if "reddit" in active:
            l30_targets.append("reddit")
        if "x" in active:
            l30_targets.append("x")
        l30_arg = ",".join(dict.fromkeys(l30_targets)) or "hackernews"
        tasks["last30days"] = lambda: scrape_last30days(
            lookback_days=freshness_days,
            max_queries=1,
            timeout_seconds=75,  # 12s almost always timed out on Actions runners
            sources_override=l30_arg,
            queries_override=l30_queries or None,
        )

    if not tasks:
        emit("No active scrapers enabled.")
        return []

    all_posts: List[RawPost] = []
    with ThreadPoolExecutor(max_workers=len(tasks)) as pool:
        future_map = {pool.submit(fn): name for name, fn in tasks.items()}
        for future in as_completed(future_map):
            src_name = future_map[future]
            try:
                result = future.result()
                all_posts.extend(result)
                emit(f"Source {src_name}: {len(result)} fresh item(s).")
            except Exception as exc:
                emit(f"Source {src_name} failed gracefully: {exc}")

    # Prioritize checked sources & recency/engagement so Batch 1 hits the strongest signals first
    all_posts.sort(key=lambda p: (p.published_at or "", p.score or 0), reverse=True)
    return all_posts


def hunt_ideas(
    store: PipelineStore,
    settings: Settings,
    target_ideas: int = 2,
    min_quality_score: int = PUBLISH_BAR,
    freshness_days: int = 3,
    enable_last30days: bool = True,
    preferred_sources: Optional[List[str]] = None,
    account: Optional[AccountProfile] = None,
    dry_run: bool = False,
    demo_posts: Optional[List[RawPost]] = None,
    cancel_event: Optional[threading.Event] = None,
    on_progress: Optional[ProgressCallback] = None,
) -> List[IdeaItem]:
    """Run Stage 1: parallel scrape -> scout, research and compare -> save the best ideas."""
    def emit(msg: str) -> None:
        logger.info(msg)
        store.add_activity(msg)
        if on_progress:
            on_progress(msg)

    if not dry_run and not settings.gemini_api_key:
        raise ValueError("GEMINI_API_KEY is missing. Set it in .env or use dry-run/demo mode.")

    active_sources = normalize_sources(preferred_sources)

    stories = account is not None and account.stories
    if demo_posts is not None:
        raw_posts = list(demo_posts)
    elif stories:
        raw_posts = []  # nothing to scrape: the stories are read on Wikipedia
    else:
        raw_posts = scrape_fresh_posts_parallel(
            settings=settings,
            freshness_days=freshness_days,
            enable_last30days=enable_last30days,
            preferred_sources=active_sources,
            account=account,
            on_progress=emit,
        )

    if cancel_event and cancel_event.is_set():
        emit("Hunt cancelled before judging.")
        return []

    # Deduplicate against both history.json and ideas already sitting in PipelineStore
    history = load_history(settings.history_file)
    existing_state = store.get_state()
    queued_post_ids = {
        pid
        for item in existing_state.ideas
        for pid in item.topic.source_post_ids
    }
    blocked_ids = history.union(queued_post_ids)

    seen: set[str] = set()
    fresh_candidates: List[RawPost] = []
    for post in raw_posts:
        if post.id in blocked_ids or post.id in seen:
            continue
        seen.add(post.id)
        fresh_candidates.append(post)

    # If tight freshness window yielded too few unseen items, relax to 14 days once
    if len(fresh_candidates) < target_ideas and demo_posts is None and not stories and freshness_days < 14:
        emit(
            f"Only {len(fresh_candidates)} unseen post(s) in {freshness_days}d window; "
            "widening search to 14d..."
        )
        wider = scrape_fresh_posts_parallel(
            settings=settings,
            freshness_days=14,
            enable_last30days=False,
            preferred_sources=active_sources,
            account=account,
            on_progress=emit,
        )
        for post in wider:
            if post.id not in blocked_ids and post.id not in seen:
                seen.add(post.id)
                fresh_candidates.append(post)

    if not stories:
        emit(f"{len(fresh_candidates)} unseen fresh candidate(s) ready for Quality Gate.")
    shared_llm: Optional[GeminiClient] = None
    if not dry_run:
        shared_llm = GeminiClient(
            api_key=settings.gemini_api_key or "",
            model=settings.gemini_model,
        )

    recent_titles = [item.topic.title for item in existing_state.ideas[:30]]
    try:
        approved = select_best_ideas(
            posts=fresh_candidates,
            settings=settings,
            target_ideas=target_ideas,
            min_quality_score=min_quality_score,
            recent_titles=recent_titles,
            used_ids=blocked_ids,
            finance_only=account is None or account.markets,
            stories=stories,
            story_pages=account.sources.wikipedia_pages if account else (),
            account_niche=account.niche if account else None,
            performance_block=performance_notes(existing_state.ideas),
            editorial_pillars=(account.editorial_pillars if (account and account.editorial_pillars) else None),
            llm_client=shared_llm,
            editor_client=editor_client(settings) if shared_llm else None,
            dry_run=dry_run,
            cancel_event=cancel_event,
            on_progress=emit,
        )
    except TechnicalFailure as exc:
        store.update_config({"last_hunt_at": datetime.now(timezone.utc).isoformat()})
        emit(f"Panne technique : aucun sujet n'a pu être étudié. Relance dans quelques minutes. Détail : {exc}")
        raise

    # Repeats were already refused; two ideas may share a source page (Wikipedia, a statistics office).
    added = store.add_ideas(approved, dedupe=dry_run)
    store.update_config({"last_hunt_at": datetime.now(timezone.utc).isoformat()})
    emit(f"Queued {len(added)} new idea(s) into the pipeline.")
    return added


def account_context(account: Optional[AccountProfile]) -> Dict[str, Any]:
    """What the writer and the images need to know about the account.

    Every value is the account's own: an empty one must never fall back to the main account, or a post
    would send its readers to somebody else's profile or newsletter.
    """
    if account is None:
        return {"newsletter_url": str(load_strategy_config().get("newsletter_url") or "")}
    own_newsletter = account.credentials.substack_publication_url
    return {
        **account.model_dump(),
        "handle": account.handle or account.name,
        "markets": account.markets,
        "newsletter_url": str((account.markets and load_strategy_config().get("newsletter_url")) or own_newsletter or ""),
    }


def weak_draft_reason(draft: GeneratedDraft, settings: Settings) -> Optional[str]:
    """Why an automatic draft should not be shown as ready to post, or ``None`` when it is good."""
    if draft.fact_check and draft.fact_check.status == "WARNING":
        return "À revoir : un chiffre ou une affirmation du brouillon n'est pas confirmé par les sources."
    review = draft.critic_review
    if review and review.overall_score < settings.min_critic_score:
        return f"À revoir : brouillon noté {review.overall_score:g}/10, sous le seuil de {settings.min_critic_score:g}."
    return None


def generate_content_for_idea(
    idea_id: str,
    store: PipelineStore,
    settings: Settings,
    stage_override: Optional[MonetizationStage] = None,
    format_override: Optional[ContentFormat] = None,
    visual_style: VisualStyle | str = "auto",
    account: Optional[AccountProfile] = None,
    dry_run: bool = False,
    skip_render: bool = False,
    hold_weak: bool = False,
    on_progress: Optional[ProgressCallback] = None,
) -> GeneratedDraft:
    """Run Stage 2 on a single queued idea: Write -> Chart.js PNG -> Fact-Check -> Vision Critic."""
    from src.main import _produce_verified_draft

    def emit(msg: str) -> None:
        logger.info(msg)
        store.add_activity(msg)
        if on_progress:
            on_progress(msg)

    idea = store.get_idea(idea_id)
    if not idea:
        raise KeyError(f"Idea not found: {idea_id}")

    if not dry_run and not settings.gemini_api_key:
        raise ValueError("GEMINI_API_KEY is missing. Set it in .env before live generation.")

    effective_settings = settings.model_copy(
        update={"monetization_stage": stage_override or settings.monetization_stage}
    )

    store.update_idea_status(idea_id, "generating", error_message=None)
    emit(
        f"Generating content & Chart.js visual for '{idea.topic.title}' "
        f"(stage={effective_settings.monetization_stage})..."
    )

    try:
        source_posts = [RawPost.model_validate(raw) for raw in idea.source_posts]
        date_slug = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        day_dir = effective_settings.drafts_dir / date_slug
        day_dir.mkdir(parents=True, exist_ok=True)

        shared_llm: Optional[GeminiClient] = None
        shared_critic: Optional[GeminiClient] = None
        if not dry_run:
            shared_llm = GeminiClient(
                api_key=effective_settings.gemini_api_key or "",
                model=effective_settings.gemini_model,
            )
            shared_critic = (
                shared_llm
                if effective_settings.gemini_critic_model == effective_settings.gemini_model
                else GeminiClient(
                    api_key=effective_settings.gemini_api_key or "",
                    model=effective_settings.gemini_critic_model,
                )
            )

        draft = _produce_verified_draft(
            topic=idea.topic,
            source_posts=source_posts,
            day_dir=day_dir,
            settings=effective_settings,
            effective_dry_run=dry_run,
            skip_render=skip_render,
            llm_client=shared_llm,
            critic_client=shared_critic,
            writer_client=editor_client(effective_settings) if shared_llm else None,
            draft_id_override=idea.idea_id,
            format_override=format_override,
            visual_style=visual_style,
            account_context={
                **account_context(account),
                "performance_notes": performance_notes(store.get_state().ideas),
            },
        )

        # Export standalone JSON/MD/HTML alongside the PNG
        export_drafts([draft], drafts_root=effective_settings.drafts_dir, run_date=date_slug)
        weakness = weak_draft_reason(draft, effective_settings) if hold_weak else None
        store.update_idea_status(idea_id, "queued" if weakness else "ready", draft=draft, error_message=weakness)

        if not dry_run:
            history = load_history(effective_settings.history_file)
            save_history(
                history.union(idea.topic.source_post_ids),
                history_path=effective_settings.history_file,
            )
            if effective_settings.human_validation_required:
                notify_drafts([draft], effective_settings)

        score_txt = (
            f" | Critic {draft.critic_review.overall_score}/10"
            if draft.critic_review
            else ""
        )
        if weakness:
            emit(f"Brouillon mis de côté pour '{idea.topic.title}' : {weakness}")
            return draft
        emit(f"Ready! Generated {len(draft.tweets)} tweet(s) + PNG for '{idea.topic.title}'{score_txt}.")
        return draft
    except Exception as exc:
        store.update_idea_status(idea_id, "queued", error_message=str(exc))
        emit(f"Generation failed for '{idea.topic.title}': {exc}")
        raise
