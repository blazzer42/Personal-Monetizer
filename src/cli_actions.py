"""Unified CLI action dispatcher used by GitHub Actions (multi-account aware)."""

from __future__ import annotations

import argparse
import json
import os
import re
import signal
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import List, Optional

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from src.engine import account_context, generate_content_for_idea, hunt_ideas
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
from src.utils.vault import open_payload

logger = get_logger(__name__)


def parse_args(argv: Optional[List[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Execute a single Workflow Studio action (hunt, generate, status, delete, deploy_only)."
    )
    parser.add_argument(
        "--action",
        choices=[
            "hunt",
            "generate",
            "hunt_generate",
            "submit_idea",
            "batch",
            "edit",
            "rewrite",
            "config",
            "metrics",
            "weekly_digest",
            "status",
            "delete",
            "account",
            "deploy_only",
        ],
        required=True,
    )
    parser.add_argument("--account-id", type=str, default=FLAGSHIP_ACCOUNT_ID)
    parser.add_argument(
        "--idea-id",
        type=str,
        default=None,
        help="One idea id, or several separated by commas (generate/status/delete run on each).",
    )
    parser.add_argument(
        "--payload",
        type=str,
        default="",
        help='JSON edits for action=edit, e.g. {"tweets": ["...", "..."], "x_article_markdown": "..."}.',
    )
    parser.add_argument(
        "--generate-count",
        type=int,
        default=2,
        help="For action=hunt_generate: how many of the best new ideas to draft right away.",
    )
    parser.add_argument("--status", type=str, default=None)
    parser.add_argument(
        "--stage",
        choices=["", "growth", "x_subscriptions", "substack_bundle"],
        default="",
        help="Empty = the account's own monetization stage.",
    )
    parser.add_argument(
        "--request-id",
        type=str,
        default="",
        help="Id sent by the phone with each dispatch (shown in the run name, makes submit_idea idempotent).",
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
    parser.add_argument("--target-ideas", type=int, default=None)
    parser.add_argument("--min-score", type=int, default=None)
    parser.add_argument("--freshness-days", type=int, default=None)
    parser.add_argument(
        "--sources",
        type=str,
        default="",
        help="Comma-separated preferred sources (substack,hackernews,reddit,x,last30days).",
    )
    parser.add_argument(
        "--from-config",
        action="store_true",
        help="Scheduled runs: take sources / counts from the settings saved with action=config.",
    )
    parser.add_argument(
        "--every-account",
        action="store_true",
        help="Scheduled runs: repeat the action for each account that has automatic runs turned on.",
    )
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--demo-mode", action="store_true")
    parser.add_argument("--skip-last30days", action="store_true")
    return parser.parse_args(argv)


IDEA_ID_RE = re.compile(r"^[A-Za-z0-9_.:-]{1,80}$")
ACCOUNT_ID_RE = re.compile(r"^[a-z0-9_-]{1,64}$")
EDITABLE_FIELDS = {"tweets", "x_article_markdown", "substack_article_markdown", "subscriber_only_bonus"}
CONFIG_FIELDS = {"preferred_sources", "target_ideas", "min_quality_score", "freshness_days", "auto_generate_count", "auto_run"}
ALL_SOURCES = {"substack", "hackernews", "reddit", "x", "last30days"}
X_STATUS_URL_RE = re.compile(r"^https://(x|twitter)\.com/[A-Za-z0-9_]{1,15}/status/\d{5,25}(\?.*)?$")


def _json_object(raw: str, name: str = "--payload") -> dict:
    try:
        payload = json.loads(raw or "{}")
    except json.JSONDecodeError as exc:
        raise ValueError(f"{name} is not valid JSON: {exc}") from exc
    if not isinstance(payload, dict):
        raise ValueError(f"{name} must be a JSON object.")
    return payload


def _parse_config_payload(raw: str) -> dict:
    payload = _json_object(raw)
    unknown = set(payload) - CONFIG_FIELDS
    if not payload or unknown:
        raise ValueError(f"config payload needs fields among {sorted(CONFIG_FIELDS)}; got unknown {sorted(unknown)}")
    if "preferred_sources" in payload:
        sources = payload["preferred_sources"]
        if not isinstance(sources, list) or not sources or not set(sources) <= ALL_SOURCES:
            raise ValueError(f"preferred_sources must be a non-empty list among {sorted(ALL_SOURCES)}.")
    if "auto_run" in payload and not isinstance(payload["auto_run"], bool):
        raise ValueError("auto_run must be true or false.")
    for key in CONFIG_FIELDS - {"preferred_sources", "auto_run"}:
        if key in payload and not isinstance(payload[key], int):
            raise ValueError(f"{key} must be an integer.")
    return payload


def _idea_ids(raw: Optional[str]) -> List[str]:
    """Split and validate a comma-separated list of idea ids (workflow inputs are untrusted)."""
    ids = [part.strip() for part in (raw or "").split(",") if part.strip()]
    for idea_id in ids:
        if not IDEA_ID_RE.match(idea_id):
            raise ValueError(f"Invalid idea id: {idea_id!r}")
    return ids


def _parse_edit_payload(raw: str) -> dict:
    try:
        payload = json.loads(raw or "{}")
    except json.JSONDecodeError as exc:
        raise ValueError(f"--payload is not valid JSON: {exc}") from exc
    if not isinstance(payload, dict) or not payload:
        raise ValueError("--payload must be a non-empty JSON object.")
    unknown = set(payload) - EDITABLE_FIELDS
    if unknown:
        raise ValueError(f"--payload has fields that can't be edited: {sorted(unknown)}")
    if "tweets" in payload:
        tweets = payload["tweets"]
        if not isinstance(tweets, list) or not all(isinstance(t, str) for t in tweets) or not tweets:
            raise ValueError("payload.tweets must be a non-empty list of strings.")
    return payload


def _summary(lines: List[str]) -> None:
    summary_path = os.getenv("GITHUB_STEP_SUMMARY")
    if summary_path:
        with open(summary_path, "a", encoding="utf-8") as handle:
            handle.write("\n".join(lines) + "\n")


BATCH_ACTIONS = {"status", "edit", "metrics", "config"}
MAX_BATCH_OPS = 200


def _tap_time(raw: object) -> str:
    """When the creator tapped, so a batch sent later keeps the real publication time."""
    now = datetime.now(timezone.utc)
    try:
        at = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
    except ValueError:
        return now.isoformat()
    if at.tzinfo is None or at > now or now - at > timedelta(days=30):
        return now.isoformat()
    return at.isoformat()


def _apply_batch_op(store: PipelineStore, op: object) -> bool:
    """Apply one phone action. Returns False when the idea no longer exists."""
    if not isinstance(op, dict) or op.get("action") not in BATCH_ACTIONS:
        raise ValueError(f"Unknown batch action: {op!r:.120}")
    if op["action"] == "config":
        store.update_config(_parse_config_payload(json.dumps(op.get("config"))))
        return True

    ids = _idea_ids(str(op.get("idea_id", "")))
    if len(ids) != 1:
        raise ValueError("Each batch action needs exactly one idea_id.")
    idea_id = ids[0]

    if op["action"] == "edit":
        fields = _parse_edit_payload(json.dumps(op.get("fields")))
        return store.update_idea_draft_copy(idea_id, **fields) is not None

    if op["action"] == "metrics":
        from src.processors.performance import clean_metrics

        metrics = clean_metrics(op.get("metrics") or {})
        if not metrics:
            raise ValueError("metrics is empty.")
        return store.set_metrics(idea_id, metrics)

    status = op.get("status")
    if status not in {"queued", "ready", "published", "archived"}:
        raise ValueError(f"Invalid status: {status!r}")
    post_url = str(op.get("post_url") or "").strip() or None
    if post_url and not X_STATUS_URL_RE.match(post_url):
        raise ValueError(f"post_url must be an x.com status link, got {post_url!r}")
    updated = store.update_idea_status(
        idea_id,
        status,
        published_x_url=post_url,
        published_at=_tap_time(op.get("at")) if status == "published" else None,
    )
    return updated is not None


def _run_batch(store: PipelineStore, raw: str) -> None:
    """Apply many quick phone actions in one run. One bad action never blocks the others."""
    ops = _json_object(raw).get("ops")
    if not isinstance(ops, list) or not 0 < len(ops) <= MAX_BATCH_OPS:
        raise ValueError(f"payload.ops must be a list of 1 to {MAX_BATCH_OPS} actions.")
    applied, errors = 0, []
    for op in ops:
        try:
            if _apply_batch_op(store, op):
                applied += 1
            else:
                logger.warning("Batch: idea %s no longer exists, skipped.", op.get("idea_id"))
        except (ValueError, TypeError) as exc:
            logger.error("Batch action refused: %s", exc)
            errors.append(str(exc))
    if applied:
        store.add_activity(f"{applied} action(s) du téléphone enregistrée(s).")
    if errors:
        raise RuntimeError(f"{len(errors)} batch action(s) refused: " + "; ".join(errors[:5]))


REQUEST_ID_RE = re.compile(r"^[A-Za-z0-9_-]{0,40}$")


def _on_sigterm(signum, frame):  # noqa: ANN001
    # GitHub cancels a run with SIGTERM: turn it into an exception so the engine's
    # except-path puts the idea back in the queue instead of leaving it "generating".
    raise KeyboardInterrupt("Run cancelled (SIGTERM)")


def main(argv: Optional[List[str]] = None) -> None:
    signal.signal(signal.SIGTERM, _on_sigterm)
    try:
        args = parse_args(argv)
        args.payload = open_payload(args.payload)
        _run(args)
    finally:
        from src.processors.llm_client import USAGE, usage_summary

        if USAGE["calls"]:
            logger.info(usage_summary())
            _summary(["", f"_{usage_summary()}_"])


def _run_every_account(args: argparse.Namespace, registry: AccountRegistry) -> None:
    """Repeat a scheduled action for each account. A failure on one must not stop the next.

    The daily drafts have several start times (see pipeline.yml): an account is done once a day.
    """
    from src.processors.llm_client import USAGE, usage_summary

    daily = args.action == "hunt_generate"
    today = datetime.now(timezone.utc).date().isoformat()
    failures: List[str] = []
    for account in registry.list_accounts():
        store_path, _, _ = resolve_account_paths(account.account_id)
        store = PipelineStore(store_path=store_path)
        config = store.get_state().config
        if not config.runs_automatically(account.account_id == FLAGSHIP_ACCOUNT_ID):
            continue
        if daily and config.last_daily_run == today:
            logger.info("Posts of the day already drafted for %s.", account.account_id)
            continue
        if USAGE["calls"]:
            logger.info(usage_summary())
            USAGE.update(dict.fromkeys(USAGE, 0))  # GEMINI_MAX_CALLS applies to each account
        logger.info("Scheduled %s for account %s.", args.action, account.account_id)
        try:
            _run(argparse.Namespace(**{**vars(args), "account_id": account.account_id, "every_account": False}))
            if daily:
                PipelineStore(store_path=store_path).update_config({"last_daily_run": today})
        except Exception as exc:
            logger.exception("Scheduled run failed for %s", account.account_id)
            failures.append(f"{account.account_id}: {exc}")
    if failures:
        raise RuntimeError("Scheduled run failed for " + "; ".join(failures))


def _run(args: argparse.Namespace) -> None:
    if not REQUEST_ID_RE.match(args.request_id or ""):
        raise ValueError(f"Invalid request id: {args.request_id!r}")
    if not ACCOUNT_ID_RE.match(args.account_id or ""):
        raise ValueError(f"Invalid account id: {args.account_id!r}")
    registry = AccountRegistry()
    if args.action == "account":
        from src.utils.account_form import apply_account_form

        saved = apply_account_form(registry, _json_object(args.payload))
        store_path, _, _ = resolve_account_paths(saved.account_id)
        PipelineStore(store_path=store_path).add_activity(f"Compte « {saved.name} » enregistré.")
        return
    if args.every_account:
        _run_every_account(args, registry)
        return
    known_ids = {acct.account_id for acct in registry.list_accounts()}
    if args.account_id not in known_ids:
        # Never fall back to another account: a typo would write into the flagship store.
        raise ValueError(f"Unknown account id {args.account_id!r}. Known: {sorted(known_ids)}")
    account = registry.get_account(args.account_id)
    idea_ids = _idea_ids(args.idea_id)

    stage_override: Optional[MonetizationStage] = args.stage or None  # type: ignore[assignment]
    base_settings = load_settings(stage_override=stage_override)
    settings = resolve_account_settings(account, base_settings)
    if stage_override:
        settings = settings.model_copy(update={"monetization_stage": stage_override})
    if args.skip_last30days:
        settings.enable_last30days = False

    store_path, _, _ = resolve_account_paths(account.account_id)
    store = PipelineStore(store_path=store_path)

    stale = store.reset_stale_generating()
    if stale:
        logger.warning("Reset %d idea(s) left in 'generating' by an interrupted run.", stale)

    # One precedence rule for every run parameter:
    # explicit input > settings saved from the phone (store config) > account profile > constants.
    cfg = store.get_state().config
    if not args.sources:
        args.sources = ",".join(cfg.preferred_sources or account.sources.preferred_sources)
    if args.target_ideas is None:
        args.target_ideas = cfg.target_ideas
    if args.min_score is None:
        args.min_score = cfg.min_quality_score
    if args.freshness_days is None:
        args.freshness_days = cfg.freshness_days
    if args.from_config:
        args.generate_count = cfg.auto_generate_count
        logger.info("Scheduled run: sources=%s, draft %d.", args.sources, args.generate_count)

    if args.action == "config":
        cfg = store.update_config(_parse_config_payload(args.payload))
        store.add_activity(
            f"Réglages du run auto : sources {', '.join(cfg.preferred_sources)}, "
            f"{cfg.auto_generate_count} brouillon(s) rédigé(s)."
        )
        return

    if args.action == "deploy_only":
        logger.info("Action 'deploy_only': keeping current stores unchanged.")
        return

    if args.action in {"hunt", "hunt_generate"}:
        demo_posts = _build_demo_posts() if args.demo_mode else None
        parsed_sources = [s.strip() for s in args.sources.split(",") if s.strip()] if args.sources else None
        added = hunt_ideas(
            store=store,
            settings=settings,
            target_ideas=args.target_ideas,
            min_quality_score=args.min_score,
            freshness_days=args.freshness_days,
            enable_last30days=settings.enable_last30days,
            preferred_sources=parsed_sources,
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
        if args.action == "hunt":
            return
        # hunt_generate: draft the best new ideas right away so posts are ready on the phone.
        best = sorted(added, key=lambda item: item.quality_score, reverse=True)
        idea_ids = [item.idea_id for item in best[: max(0, args.generate_count)]]
        if not idea_ids:
            logger.info("hunt_generate: no new idea to draft.")
            return

    if args.action == "submit_idea":
        from src.processors.idea_developer import develop_user_idea, find_story, research_idea

        payload = _json_object(args.payload)
        text = str(payload.get("text", "")).strip()
        dry = args.dry_run or args.demo_mode
        store.add_activity(f"Recherche sur ton idée : « {text[:70]} »…")
        if args.request_id and store.get_idea(f"idea_user_{args.request_id}"):
            logger.info("submit_idea %s already processed; skipping duplicate dispatch.", args.request_id)
            return
        idea = None if dry or not account.stories else find_story(text, account, settings, emit=store.add_activity)
        if idea is None:
            posts = [] if dry else research_idea(text, settings, emit=store.add_activity)
            idea = develop_user_idea(
                text,
                settings,
                account_niche=account.niche,
                markets=account.markets,
                posts=posts,
                dry_run=dry,
            )
        if args.request_id:
            idea.idea_id = f"idea_user_{args.request_id}"
        store.add_ideas([idea])
        store.add_activity(f"Idée développée : {idea.topic.title[:70]} ({len(idea.topic.source_urls)} source(s)).")
        _summary([f"## Idea developed — {idea.topic.title}", "", *[f"- {u}" for u in idea.topic.source_urls]])
        if not payload.get("generate", True):
            return
        idea_ids = [idea.idea_id]

    if args.action == "metrics":
        from src.processors.performance import clean_metrics

        if len(idea_ids) != 1:
            raise ValueError("action=metrics needs exactly one --idea-id.")
        metrics = clean_metrics(_json_object(args.payload).get("metrics") or {})
        if not metrics:
            raise ValueError("payload.metrics is empty.")
        if not store.set_metrics(idea_ids[0], metrics):
            raise KeyError(f"Idea not found: {idea_ids[0]}")
        store.add_activity(f"Résultats enregistrés ({metrics.get('impressions', 0):,} vues).")
        return

    if args.action == "weekly_digest":
        from src.processors.digest import build_weekly_digest

        digest = build_weekly_digest(store, dry_run=args.dry_run or args.demo_mode)
        if digest is None:
            store.add_activity("Pas assez de posts cette semaine pour la newsletter.")
            return
        idea_ids = [digest.idea_id]
        args.format = "substack_article"
        stage_override = "substack_bundle"
        settings = settings.model_copy(update={"monetization_stage": "substack_bundle"})

    if args.action in {"generate", "hunt_generate", "submit_idea", "weekly_digest"}:
        if not idea_ids:
            raise ValueError("--idea-id is required for action=generate.")
        fmt_override = None if args.format == "auto" else args.format
        failures: List[str] = []

        def draft_all(ids: List[str]) -> bool:
            """Draft each idea; True when at least one is ready to post."""
            for idea_id in ids:
                try:
                    draft = generate_content_for_idea(
                        idea_id=idea_id,
                        store=store,
                        settings=settings,
                        stage_override=stage_override,
                        format_override=fmt_override,  # type: ignore[arg-type]
                        visual_style=args.visual_style,
                        account=account,
                        dry_run=args.dry_run or args.demo_mode,
                        # Nobody asked for this precise draft: do not present a weak one as ready.
                        hold_weak=args.action == "hunt_generate",
                    )
                except Exception as exc:  # keep going: one bad idea must not block the batch
                    logger.exception("Generation failed for %s", idea_id)
                    failures.append(f"{idea_id}: {exc}")
                    continue
                score_txt = (
                    f"{draft.critic_review.verdict} ({draft.critic_review.overall_score}/10)"
                    if draft.critic_review
                    else "N/A"
                )
                _summary([
                    f"## Generated Content — {account.name} (`{idea_id}`)",
                    "",
                    f"- **Title**: {draft.topic_title}",
                    f"- **Format**: {draft.format_type}",
                    f"- **Tweets**: {len(draft.tweets)}",
                    f"- **Quality Agent**: {score_txt}",
                ])
            stored = [store.get_idea(i) for i in ids]
            return any(item and item.status == "ready" for item in stored)

        if not draft_all(idea_ids) and args.action == "hunt_generate" and not (args.dry_run or args.demo_mode):
            # Every draft was held back: a hunt must still end with something to post.
            store.add_activity("Brouillons mis de côté : je cherche un sujet intemporel pour les remplacer.")
            spare = hunt_ideas(store=store, settings=settings, target_ideas=1, account=account, demo_posts=[])
            draft_all([item.idea_id for item in spare])
        if failures:
            raise RuntimeError("Some ideas failed to generate: " + "; ".join(failures))
        return

    if args.action == "batch":
        _run_batch(store, args.payload)
        return

    if args.action == "edit":
        if len(idea_ids) != 1:
            raise ValueError("action=edit needs exactly one --idea-id.")
        payload = _parse_edit_payload(args.payload)
        updated = store.update_idea_draft_copy(idea_ids[0], **payload)
        if not updated:
            raise KeyError(f"Idea not found or has no draft: {idea_ids[0]}")
        store.add_activity(f"Edited draft '{updated.topic.title[:60]}' from the phone.")
        return

    if args.action == "rewrite":
        from src.processors.writer import rewrite_tweets

        if len(idea_ids) != 1:
            raise ValueError("action=rewrite needs exactly one --idea-id.")
        payload = _json_object(args.payload)
        instruction = str(payload.get("instruction", "")).strip()[:400]
        item = store.get_idea(idea_ids[0])
        if not item or not item.draft:
            raise KeyError(f"Idea not found or has no draft: {idea_ids[0]}")
        current = item.draft.tweets
        if "tweets" in payload:
            # The text on the phone's screen: save it first, so an edit survives a failed rewrite.
            current = _parse_edit_payload(json.dumps({"tweets": payload["tweets"]}))["tweets"]
            store.update_idea_draft_copy(idea_ids[0], tweets=current)
        result = rewrite_tweets(
            current,
            instruction,
            settings,
            topic_title=item.topic.title,
            key_facts=item.topic.key_facts,
            account_context=account_context(account),
            dry_run=args.dry_run or args.demo_mode,
        )
        updated = store.update_idea_draft_copy(idea_ids[0], tweets=result["tweets"])
        if updated and result.get("hook_variants"):
            store.set_hook_variants(idea_ids[0], result["hook_variants"])
        store.add_activity(f"Réécrit « {item.topic.title[:50]} » ({instruction[:40]}).")
        return

    if args.action == "status":
        if not idea_ids or args.status not in {"queued", "ready", "published", "archived"}:
            raise ValueError("--idea-id and valid --status are required for action=status.")
        post_url = None
        if args.payload:
            post_url = str(_json_object(args.payload).get("post_url", "")).strip() or None
            if post_url and not X_STATUS_URL_RE.match(post_url):
                raise ValueError(f"post_url must be an x.com status link, got {post_url!r}")
        for idea_id in idea_ids:
            updated = store.update_idea_status(
                idea_id,
                args.status,  # type: ignore[arg-type]
                published_x_url=post_url,
                published_at=(
                    datetime.now(timezone.utc).isoformat() if args.status == "published" else None
                ),
            )
            if not updated:
                raise KeyError(f"Idea not found: {idea_id}")
            store.add_activity(f"Marked '{updated.topic.title[:60]}' as {args.status}.")
        return

    if args.action == "delete":
        if not idea_ids:
            raise ValueError("--idea-id is required for action=delete.")
        for idea_id in idea_ids:
            if store.delete_idea(idea_id):
                store.add_activity(f"Deleted idea {idea_id}.")
            else:
                logger.warning("Idea %s not found during delete.", idea_id)


if __name__ == "__main__":
    main()
