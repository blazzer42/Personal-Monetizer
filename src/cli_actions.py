"""Unified CLI action dispatcher used by GitHub Actions (multi-account aware)."""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path
from typing import List, Optional

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from src.engine import generate_content_for_idea, hunt_ideas
from src.main import _build_demo_posts
from src.utils.accounts import (
    FLAGSHIP_ACCOUNT_ID,
    AccountRegistry,
    resolve_account_paths,
    resolve_account_settings,
)
from src.utils.config import MonetizationStage, load_settings
from src.utils.logger import get_logger
from src.utils.pipeline_store import PipelineStore

logger = get_logger(__name__)


def parse_args(argv: Optional[List[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Execute a single Workflow Studio action (hunt, generate, status, delete, deploy_only)."
    )
    parser.add_argument(
        "--action",
        choices=["hunt", "generate", "status", "delete", "deploy_only"],
        required=True,
    )
    parser.add_argument("--account-id", type=str, default=FLAGSHIP_ACCOUNT_ID)
    parser.add_argument("--idea-id", type=str, default=None)
    parser.add_argument("--status", type=str, default=None)
    parser.add_argument(
        "--stage",
        choices=["growth", "x_subscriptions", "substack_bundle"],
        default=None,
    )
    parser.add_argument(
        "--format",
        choices=["auto", "single_post", "thread", "x_article", "substack_article"],
        default="auto",
        help="Override generated format.",
    )
    parser.add_argument(
        "--visual-style",
        choices=[
            "auto",
            "datawrapper_clean",
            "analyst_note",
            "ink_paper",
            "stone_paper",
            "night_desk",
            "ft_paper",
            "economist",
            "bloomberg",
        ],
        default="auto",
        help="Human chart style (auto, datawrapper_clean, analyst_note, ink_paper).",
    )
    parser.add_argument("--target-ideas", type=int, default=2)
    parser.add_argument("--min-score", type=int, default=10)
    parser.add_argument("--freshness-days", type=int, default=3)
    parser.add_argument(
        "--sources",
        type=str,
        default="",
        help="Comma-separated preferred sources (substack,hackernews,reddit,x,last30days).",
    )
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--demo-mode", action="store_true")
    parser.add_argument("--skip-last30days", action="store_true")
    return parser.parse_args(argv)


def main(argv: Optional[List[str]] = None) -> None:
    args = parse_args(argv)
    registry = AccountRegistry()
    account = registry.get_account(args.account_id)

    stage_override: Optional[MonetizationStage] = args.stage
    base_settings = load_settings(stage_override=stage_override)
    settings = resolve_account_settings(account, base_settings)
    if stage_override:
        settings = settings.model_copy(update={"monetization_stage": stage_override})
    if args.skip_last30days:
        settings.enable_last30days = False

    store_path, _, _ = resolve_account_paths(account.account_id)
    store = PipelineStore(store_path=store_path)

    if args.action == "deploy_only":
        logger.info("Action 'deploy_only': keeping current stores unchanged.")
        return

    if args.action == "hunt":
        demo_posts = _build_demo_posts() if args.demo_mode else None
        parsed_sources = [s.strip() for s in args.sources.split(",") if s.strip()] if args.sources else None
        added = hunt_ideas(
            store=store,
            settings=settings,
            target_ideas=args.target_ideas,
            min_quality_score=args.min_score,
            freshness_days=args.freshness_days,
            enable_last30days=settings.enable_last30days,
            preferred_sources=parsed_sources or account.sources.preferred_sources,
            account=account,
            dry_run=args.dry_run or args.demo_mode,
            demo_posts=demo_posts,
        )
        summary_path = os.getenv("GITHUB_STEP_SUMMARY")
        if summary_path:
            lines = [
                f"## Idea Hunt Complete — {account.name} ({len(added)} new idea(s) queued)",
                "",
                *[
                    f"- **{item.quality_score}/10** — {item.topic.title} (`{item.idea_id}`)"
                    for item in added
                ],
            ]
            with open(summary_path, "a", encoding="utf-8") as handle:
                handle.write("\n".join(lines) + "\n")
        return

    if args.action == "generate":
        if not args.idea_id:
            raise ValueError("--idea-id is required for action=generate.")
        fmt_override = None if args.format == "auto" else args.format
        draft = generate_content_for_idea(
            idea_id=args.idea_id,
            store=store,
            settings=settings,
            stage_override=stage_override,
            format_override=fmt_override,  # type: ignore[arg-type]
            visual_style=args.visual_style,
            account=account,
            dry_run=args.dry_run or args.demo_mode,
        )
        summary_path = os.getenv("GITHUB_STEP_SUMMARY")
        if summary_path:
            score_txt = (
                f"{draft.critic_review.verdict} ({draft.critic_review.overall_score}/10)"
                if draft.critic_review
                else "N/A"
            )
            with open(summary_path, "a", encoding="utf-8") as handle:
                handle.write(
                    f"## Generated Content — {account.name} (`{args.idea_id}`)\n\n"
                    f"- **Title**: {draft.topic_title}\n"
                    f"- **Format**: {draft.format_type}\n"
                    f"- **Tweets**: {len(draft.tweets)}\n"
                    f"- **Quality Agent**: {score_txt}\n"
                )
        return

    if args.action == "status":
        if not args.idea_id or args.status not in {"queued", "ready", "published", "archived"}:
            raise ValueError("--idea-id and valid --status are required for action=status.")
        updated = store.update_idea_status(args.idea_id, args.status)  # type: ignore[arg-type]
        if not updated:
            raise KeyError(f"Idea not found: {args.idea_id}")
        store.add_activity(f"Marked '{updated.topic.title[:60]}' as {args.status}.")
        return

    if args.action == "delete":
        if not args.idea_id:
            raise ValueError("--idea-id is required for action=delete.")
        deleted = store.delete_idea(args.idea_id)
        if not deleted:
            logger.warning("Idea %s not found during delete.", args.idea_id)
        else:
            store.add_activity(f"Deleted idea {args.idea_id}.")


if __name__ == "__main__":
    main()
