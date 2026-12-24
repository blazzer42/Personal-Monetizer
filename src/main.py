"""Main orchestrator for the Personal Monetizer automated X finance content pipeline.

Powered 100% by Google Gemini (text + multimodal Vision) and popular open-source GitHub
skills/libraries:
- Trend discovery: ``last30days`` + Substack RSS + Reddit RSS + X scraper
- Human storytelling & X engagement: ``blader/humanizer`` + ``coreyhaines31/marketingskills``
- Data visualization: ``nextlevelbuilder/ui-ux-pro-max-skill`` + ``Chart.js`` + Playwright
- Fact-checking: ``ranaroussi/yfinance`` live market data + Gemini Fact-Checker Agent
- Quality gate: Multimodal Gemini Vision Content Creator Critic with auto-revision loop
"""

from __future__ import annotations

import argparse
import os
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

# Support both `python src/main.py` and `python -m src.main`
PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from src.processors.critic import review_draft_as_creator
from src.processors.curator import curate_topics
from src.processors.fact_checker import fact_check_draft, fetch_market_snapshots
from src.processors.llm_client import GeminiClient
from src.processors.models import ContentFormat, CuratedTopic, GeneratedDraft, VisualAsset, VisualStyle
from src.processors.topic_judge import PUBLISH_BAR, select_best_ideas
from src.processors.visual_generator import collect_chart_evidence, dimensions_for, generate_visual_asset
from src.processors.writer import generate_draft
from src.publishers.draft_exporter import export_drafts, format_github_step_summary
from src.publishers.webhook import notify_drafts
from src.publishers.x_publisher import publish_draft_to_x
from src.scrapers.comments import fetch_comments_for_posts
from src.scrapers.last30days_scraper import scrape_last30days
from src.scrapers.models import RawPost
from src.scrapers.reddit import scrape_reddit
from src.scrapers.substack import scrape_substack
from src.scrapers.x_scraper import scrape_x
from src.utils.config import MonetizationStage, Settings, load_settings
from src.utils.db import load_history, save_history
from src.utils.logger import get_logger
from src.utils.renderer import render_html_to_png

logger = get_logger(__name__)


def _build_demo_posts() -> List[RawPost]:
    """Return realistic sample finance posts for offline ``--demo-visual`` verification."""
    now = datetime.now(timezone.utc).isoformat()
    return [
        RawPost(
            id="demo_sp500_concentration",
            source="substack",
            author_or_subreddit="Of Dollars and Data",
            title="The S&P 500 Top-10 Concentration Trap: What 50 Years of Data Actually Show",
            url="https://ofdollarsanddata.com/",
            published_at=now,
            content=(
                "The top 10 stocks in the S&P 500 ($SPY) now account for roughly 35% of index market cap, "
                "surpassing the 2000 dot-com peak of 27%. Yet unlike 2000, today's top 10 generate "
                "over 25% of index net income with stronger free-cash-flow margins—creating a unique "
                "tension between valuation risk and earnings dominance for passive index investors."
            ),
            score=420,
            category="investing_data",
        ),
        RawPost(
            id="demo_buyback_yield",
            source="reddit",
            author_or_subreddit="r/SecurityAnalysis",
            title="Why Net Buyback Yield Quietly Beat Dividend Yield Over the Last Decade",
            url="https://www.reddit.com/r/SecurityAnalysis/",
            published_at=now,
            content=(
                "Retail investors obsess over 2-3% dividend yields while ignoring companies retiring "
                "4-6% of their float annually after SBC dilution. Comparing gross buybacks vs net "
                "share count reduction exposes which US compounders truly return capital."
            ),
            score=285,
            category="deep_value",
        ),
    ]


def collect_new_posts(settings: Settings, use_demo_posts: bool = False) -> Tuple[List[RawPost], set[str]]:
    """Run all configured scrapers and deduplicate against ``data/history.json``."""
    if use_demo_posts:
        return _build_demo_posts(), set()

    history = load_history(settings.history_file)
    logger.info("Loaded %d previously processed post IDs from history.", len(history))

    substack_posts = scrape_substack(lookback_days=settings.lookback_days)
    reddit_posts = scrape_reddit(lookback_days=settings.lookback_days)
    x_posts = scrape_x(
        bearer_token=settings.x_bearer_token,
        lookback_days=settings.lookback_days,
    )
    trend_posts: List[RawPost] = []
    if settings.enable_last30days:
        trend_posts = scrape_last30days(
            lookback_days=settings.lookback_days,
            max_queries=settings.last30days_max_queries,
        )

    all_posts = substack_posts + trend_posts + x_posts + reddit_posts
    seen_in_run: set[str] = set()
    new_posts: List[RawPost] = []
    for post in all_posts:
        if post.id in history or post.id in seen_in_run:
            continue
        seen_in_run.add(post.id)
        new_posts.append(post)

    logger.info(
        "Collected %d raw posts (%d new after deduplication).",
        len(all_posts),
        len(new_posts),
    )
    return new_posts, history


def _draft_rank(draft: GeneratedDraft) -> Tuple[bool, float]:
    """Order draft versions: factual problems first, then the critic's score."""
    clean = not draft.fact_check or draft.fact_check.status != "WARNING"
    return clean, draft.critic_review.overall_score if draft.critic_review else 0.0


def _produce_verified_draft(
    topic: CuratedTopic,
    source_posts: List[RawPost],
    day_dir: Path,
    settings: Settings,
    effective_dry_run: bool,
    skip_render: bool,
    llm_client: Optional[GeminiClient] = None,
    critic_client: Optional[GeminiClient] = None,
    writer_client: Optional[GeminiClient] = None,
    draft_id_override: Optional[str] = None,
    format_override: Optional[ContentFormat] = None,
    visual_style: VisualStyle | str = "auto",
    account_context: Optional[Dict[str, Any]] = None,
) -> GeneratedDraft:
    """Run Comments -> yfinance -> Write -> Chart -> Render -> Fact-Check -> 10/10 Quality Agent."""
    # 1. Pre-fetch live yfinance data (if tickers present) + real community comments
    market_snapshots: Dict[str, Dict[str, Any]] = {}
    if settings.enable_live_fact_check and not effective_dry_run and topic.tickers:
        market_snapshots = fetch_market_snapshots(topic.tickers)

    community_comments: List[Dict[str, str]] = []
    if not effective_dry_run:
        posts_by_id = {p.id: p for p in source_posts}
        referenced = [posts_by_id[pid] for pid in topic.source_post_ids if pid in posts_by_id]
        community_comments = fetch_comments_for_posts(referenced or source_posts[:2])

    accent_override = (account_context or {}).get("accent_color")
    handle_override = (account_context or {}).get("handle")
    effective_visual_style = (
        (account_context or {}).get("default_visual_style") or "auto"
        if visual_style == "auto" and account_context
        else visual_style
    )

    draft = generate_draft(
        topic=topic,
        source_posts=source_posts,
        settings=settings,
        llm_client=writer_client or llm_client,
        market_snapshots=market_snapshots,
        community_comments=community_comments,
        format_override=format_override,
        draft_id_override=draft_id_override,
        account_context=account_context,
        dry_run=effective_dry_run,
    )
    # Fetched once, reused by every revision round.
    evidence = None if effective_dry_run else collect_chart_evidence(topic, source_posts, market_snapshots)
    visual = generate_visual_asset(
        draft=draft,
        topic=topic,
        settings=settings,
        llm_client=llm_client,
        market_snapshots=market_snapshots,
        evidence=evidence,
        visual_style=effective_visual_style,
        accent_override=accent_override,
        brand_handle_override=handle_override,
        dry_run=effective_dry_run,
    )
    png_path = day_dir / f"{draft.draft_id}.png"
    draft.visual = visual

    def render(asset: VisualAsset) -> None:
        asset.png_path = str(png_path)
        if not skip_render:
            vw, vh = dimensions_for(asset)
            render_html_to_png(asset.full_html, png_path, width=vw, height=vh)

    render(visual)

    # 2. Fact-check numbers against primary sources + live yfinance snapshots
    fact_report = fact_check_draft(
        draft=draft,
        topic=topic,
        source_posts=source_posts,
        settings=settings,
        llm_client=llm_client,
        market_snapshots=market_snapshots,
        dry_run=effective_dry_run,
    )
    draft.fact_check = fact_report

    # 3. 10/10 Multimodal Quality & Recommendations Agent inspects PNG + copy
    critic_review = review_draft_as_creator(
        draft=draft,
        png_path=draft.visual.png_path if not skip_render else None,
        settings=settings,
        llm_client=critic_client or llm_client,
        dry_run=effective_dry_run,
    )
    draft.critic_review = critic_review

    # 4. Automatic revision loop toward 10/10 if Fact-Checker OR Quality Agent flagged fixes
    best, best_png = draft.model_copy(deep=True), _read_png(draft)
    rounds = 0
    while not effective_dry_run and rounds < settings.max_revision_rounds:
        needs_fact_fix = fact_report.status in {"CORRECTED", "WARNING"} and bool(
            fact_report.issues_found or fact_report.corrections_applied
        )
        needs_creator_fix = critic_review.verdict == "REVISE"

        if not needs_fact_fix and not needs_creator_fix:
            break

        rounds += 1
        logger.info(
            "Triggering 10/10 revision round %d for '%s' (fact=%s, critic=%s %.1f/10).",
            rounds,
            draft.draft_id,
            fact_report.status,
            critic_review.verdict,
            critic_review.overall_score,
        )

        try:
            copy_feedback = list(fact_report.corrections_applied) + list(critic_review.copy_improvements)
            if critic_review.ai_tells_detected:
                copy_feedback.append(
                    "Remove detected AI tells: " + "; ".join(critic_review.ai_tells_detected)
                )
            visual_feedback = list(critic_review.visual_issues) + list(critic_review.visual_improvements)

            if copy_feedback:
                draft = generate_draft(
                    topic=topic,
                    source_posts=source_posts,
                    settings=settings,
                    llm_client=writer_client or llm_client,
                    market_snapshots=market_snapshots,
                    community_comments=community_comments,
                    format_override=format_override,
                    draft_id_override=draft_id_override,
                    revision_feedback=copy_feedback,
                    previous_draft=draft,
                    account_context=account_context,
                    dry_run=False,
                )

            # An illustration states no fact: only remarks on the picture itself call for a new one.
            illustrated = visual.visual_type == "illustration"
            if visual_feedback or (needs_fact_fix and not illustrated):
                revised = generate_visual_asset(
                    draft=draft,
                    topic=topic,
                    settings=settings,
                    llm_client=llm_client,
                    market_snapshots=market_snapshots,
                    evidence=evidence,
                    visual_feedback=visual_feedback + ([] if illustrated else fact_report.corrections_applied),
                    illustration_only=illustrated,
                    visual_style=effective_visual_style,
                    accent_override=accent_override,
                    brand_handle_override=handle_override,
                    dry_run=False,
                )
                # A chart that passed the data gate beats an illustration, unless a fact in it was wrong.
                if illustrated or revised.chart_spec is not None or needs_fact_fix:
                    visual = revised
                    render(visual)

            draft.visual = visual
            fact_report = fact_check_draft(
                draft=draft,
                topic=topic,
                source_posts=source_posts,
                settings=settings,
                llm_client=llm_client,
                market_snapshots=market_snapshots,
                dry_run=False,
            )
            draft.fact_check = fact_report

            critic_review = review_draft_as_creator(
                draft=draft,
                png_path=draft.visual.png_path if not skip_render else None,
                settings=settings,
                llm_client=critic_client or llm_client,
                previous_scores=critic_review.score_history,
                dry_run=False,
            )
            draft.critic_review = critic_review
            # A revision can make things worse: keep the best version, not the last one.
            if _draft_rank(draft) >= _draft_rank(best):
                best, best_png = draft.model_copy(deep=True), _read_png(draft)
        except Exception as exc:
            # Quota used up or Gemini down: the version already checked is still good.
            logger.warning("Revision of '%s' stopped, keeping the best version: %s", topic.title, exc)
            break

    if rounds and best_png is not None:
        png_path.write_bytes(best_png)
    elif rounds:
        png_path.unlink(missing_ok=True)
    if best.critic_review:
        best.critic_review.score_history = critic_review.score_history
    return best


def _read_png(draft: GeneratedDraft) -> Optional[bytes]:
    path = Path(draft.visual.png_path) if draft.visual and draft.visual.png_path else None
    return path.read_bytes() if path and path.exists() else None


def run_pipeline(
    settings: Settings,
    dry_run: bool = False,
    demo_visual: bool = False,
    max_posts: Optional[int] = None,
    save_to_history: bool = True,
    skip_render: bool = False,
    min_quality_score: int = PUBLISH_BAR,
    ideas_only: bool = False,
) -> List[GeneratedDraft]:
    """Execute the end-to-end financial content pipeline with parallel scraping & early stopping."""
    from src.engine import scrape_fresh_posts_parallel
    from src.utils.pipeline_store import PipelineStore

    effective_dry_run = dry_run or demo_visual
    if not effective_dry_run and not settings.gemini_api_key:
        raise ValueError(
            "GEMINI_API_KEY is missing. Set it in .env / GitHub Secrets, "
            "or run with --dry-run / --demo-visual."
        )

    logger.info(
        "Starting Personal Monetizer pipeline (engine=Gemini:%s, stage=%s, target=%s >=%d/10, dry_run=%s)",
        settings.gemini_model,
        settings.monetization_stage,
        max_posts or settings.daily_topics_to_select,
        min_quality_score,
        effective_dry_run,
    )

    if demo_visual:
        new_posts, history = _build_demo_posts(), set()
    else:
        history = load_history(settings.history_file)
        raw_posts = scrape_fresh_posts_parallel(
            settings=settings,
            freshness_days=settings.lookback_days,
            enable_last30days=settings.enable_last30days,
        )
        seen_in_run: set[str] = set()
        new_posts = []
        for post in raw_posts:
            if post.id in history or post.id in seen_in_run:
                continue
            seen_in_run.add(post.id)
            new_posts.append(post)
        logger.info("Collected %d fresh posts (%d unseen).", len(raw_posts), len(new_posts))

    if not new_posts:
        logger.info("No new posts found since last run. Pipeline exiting cleanly.")
        return []

    shared_llm: Optional[GeminiClient] = None
    shared_critic: Optional[GeminiClient] = None
    if not effective_dry_run:
        shared_llm = GeminiClient(
            api_key=settings.gemini_api_key or "",
            model=settings.gemini_model,
        )
        shared_critic = (
            shared_llm
            if settings.gemini_critic_model == settings.gemini_model
            else GeminiClient(
                api_key=settings.gemini_api_key or "",
                model=settings.gemini_critic_model,
            )
        )

    target_count = max_posts or settings.daily_topics_to_select
    judged_ideas = select_best_ideas(
        posts=new_posts,
        settings=settings,
        target_ideas=target_count,
        min_quality_score=min_quality_score,
        llm_client=shared_llm,
        dry_run=effective_dry_run,
    )

    if ideas_only:
        store = PipelineStore()
        added = store.add_ideas(judged_ideas)
        logger.info("Ideas-only mode: queued %d fresh idea(s) into PipelineStore.", len(added))
        return []

    topics: List[CuratedTopic] = [idea.topic for idea in judged_ideas]
    if not topics:
        logger.warning("Quality Gate approved 0 topics meeting >= %d/10. Exiting cleanly.", min_quality_score)
        return []

    date_slug = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    day_dir = settings.drafts_dir / date_slug
    day_dir.mkdir(parents=True, exist_ok=True)

    drafts: List[GeneratedDraft] = []
    for topic in topics:
        draft = _produce_verified_draft(
            topic=topic,
            source_posts=new_posts,
            day_dir=day_dir,
            settings=settings,
            effective_dry_run=effective_dry_run,
            skip_render=skip_render,
            llm_client=shared_llm,
            critic_client=shared_critic,
        )
        drafts.append(draft)

    exported_dir, json_paths = export_drafts(
        drafts=drafts,
        drafts_root=settings.drafts_dir,
        run_date=date_slug,
    )
    logger.info("Review dashboard ready: %s", exported_dir / "index.html")

    step_summary_path = os.getenv("GITHUB_STEP_SUMMARY")
    if step_summary_path:
        summary_md = format_github_step_summary(drafts, exported_dir)
        with open(step_summary_path, "a", encoding="utf-8") as handle:
            handle.write(summary_md + "\n")

    if not effective_dry_run:
        if settings.human_validation_required:
            notify_drafts(drafts, settings)
        else:
            for draft in drafts:
                publish_draft_to_x(draft, settings)

    if save_to_history and not effective_dry_run:
        used_ids = {pid for topic in topics for pid in topic.source_post_ids}
        if not used_ids:
            used_ids = {p.id for p in new_posts[:10]}
        save_history(
            history.union(used_ids),
            history_path=settings.history_file,
            metadata={
                "last_stage": settings.monetization_stage,
                "last_drafts_generated": str(len(drafts)),
                "last_draft_files": ", ".join(str(p) for p in json_paths),
            },
        )
        logger.info("Updated history with %d consumed source post ID(s).", len(used_ids))

    return drafts


def publish_single_draft_file(draft_json_path: str, settings: Settings) -> None:
    """Load an approved draft JSON file and publish it to X."""
    path = Path(draft_json_path)
    if not path.exists():
        raise FileNotFoundError(f"Draft file not found: {path}")

    draft = GeneratedDraft.model_validate_json(path.read_text(encoding="utf-8"))
    tweet_ids = publish_draft_to_x(draft, settings)
    logger.info("Successfully published draft '%s' to X. Tweet IDs: %s", draft.draft_id, tweet_ids)


def parse_args(argv: Optional[List[str]] = None) -> argparse.Namespace:
    """Parse CLI arguments."""
    parser = argparse.ArgumentParser(
        description="Personal Monetizer — Gemini-powered US finance content & Chart.js pipeline for X."
    )
    parser.add_argument(
        "--stage",
        choices=["growth", "x_subscriptions", "substack_bundle"],
        default=None,
        help="Override MONETIZATION_STAGE from .env.",
    )
    parser.add_argument(
        "--max-posts",
        type=int,
        default=None,
        help="Override number of daily drafts to generate.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Run live scrapers but skip Gemini API calls, webhooks, and history updates.",
    )
    parser.add_argument(
        "--demo-visual",
        action="store_true",
        help="Run offline with sample US finance posts and render real Chart.js Playwright PNGs.",
    )
    parser.add_argument(
        "--skip-render",
        action="store_true",
        help="Skip Playwright Chromium PNG rendering.",
    )
    parser.add_argument(
        "--no-save-history",
        action="store_true",
        help="Do not update data/history.json after this run.",
    )
    parser.add_argument(
        "--skip-last30days",
        action="store_true",
        help="Disable last30days trend discovery for this run.",
    )
    parser.add_argument(
        "--min-score",
        type=int,
        default=PUBLISH_BAR,
        help=f"Minimum idea score (default and maximum: {PUBLISH_BAR}).",
    )
    parser.add_argument(
        "--freshness-days",
        type=int,
        default=None,
        help="Override LOOKBACK_DAYS for fresher multi-daily topics (e.g. 1 or 3).",
    )
    parser.add_argument(
        "--ideas-only",
        action="store_true",
        help="Only run Stage 1 (find ideas & save to data/pipeline_store.json).",
    )
    parser.add_argument(
        "--publish-draft",
        type=str,
        default=None,
        help="Path to an approved draft JSON file to publish directly to X.",
    )
    return parser.parse_args(argv)


def main(argv: Optional[List[str]] = None) -> None:
    """CLI entry point."""
    args = parse_args(argv)
    stage_override: Optional[MonetizationStage] = args.stage
    settings = load_settings(stage_override=stage_override)
    if args.skip_last30days:
        settings.enable_last30days = False
    if args.freshness_days:
        settings.lookback_days = args.freshness_days

    if args.publish_draft:
        publish_single_draft_file(args.publish_draft, settings)
        return

    run_pipeline(
        settings=settings,
        dry_run=args.dry_run,
        demo_visual=args.demo_visual,
        max_posts=args.max_posts,
        save_to_history=not args.no_save_history,
        skip_render=args.skip_render,
        min_quality_score=args.min_score,
        ideas_only=args.ideas_only,
    )


if __name__ == "__main__":
    main()
