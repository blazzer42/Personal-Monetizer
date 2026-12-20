"""Human-in-the-loop notification publishers (Discord, Telegram, Slack/Generic Webhook)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import List

import requests

from src.processors.models import GeneratedDraft
from src.utils.config import Settings
from src.utils.logger import get_logger

logger = get_logger(__name__)


def _send_discord_draft(webhook_url: str, draft: GeneratedDraft) -> bool:
    """Send a rich Discord webhook notification, attaching the PNG chart if available."""
    thread_preview = "\n\n---\n\n".join(
        f"**[{i}/{len(draft.tweets)}]**\n{tweet}" for i, tweet in enumerate(draft.tweets, start=1)
    )
    if len(thread_preview) > 3500:
        thread_preview = thread_preview[:3480] + "\n...(truncated)"

    embed = {
        "title": f"[{draft.format_type.upper()}] {draft.topic_title[:200]}",
        "description": thread_preview,
        "color": 3718648,  # #38BDF8
        "fields": [
            {"name": "Stage", "value": draft.monetization_stage, "inline": True},
            {"name": "Tweets", "value": str(len(draft.tweets)), "inline": True},
            *(
                [{"name": "Fact-Check", "value": draft.fact_check.status, "inline": True}]
                if draft.fact_check
                else []
            ),
            *(
                [
                    {
                        "name": "Creator Score",
                        "value": f"{draft.critic_review.verdict} ({draft.critic_review.overall_score}/10)",
                        "inline": True,
                    }
                ]
                if draft.critic_review
                else []
            ),
        ],
        "footer": {"text": f"Draft ID: {draft.draft_id}"},
    }

    if draft.source_urls:
        embed["fields"].append(
            {"name": "Sources", "value": "\n".join(draft.source_urls[:3]), "inline": False}
        )
    if draft.subscriber_only_bonus:
        embed["fields"].append(
            {
                "name": "X Subscriber-Only Bonus",
                "value": draft.subscriber_only_bonus[:1000],
                "inline": False,
            }
        )

    png_path = Path(draft.visual.png_path) if draft.visual and draft.visual.png_path else None
    payload = {
        "content": f"New finance draft ready for review: **{draft.topic_title}**",
        "embeds": [embed],
    }

    try:
        if png_path and png_path.exists():
            embed["image"] = {"url": f"attachment://{png_path.name}"}
            with png_path.open("rb") as img_handle:
                response = requests.post(
                    webhook_url,
                    data={"payload_json": json.dumps(payload)},
                    files={"file": (png_path.name, img_handle, "image/png")},
                    timeout=20,
                )
        else:
            response = requests.post(webhook_url, json=payload, timeout=15)

        if 200 <= response.status_code < 300:
            logger.info("Sent Discord review notification for draft %s.", draft.draft_id)
            return True

        logger.warning(
            "Discord webhook returned %s for draft %s: %s",
            response.status_code,
            draft.draft_id,
            response.text[:200],
        )
        return False
    except Exception as exc:
        logger.error("Failed to send Discord notification: %s", exc)
        return False


def _send_generic_webhook(webhook_url: str, draft: GeneratedDraft) -> bool:
    """Send a Slack-compatible / generic JSON webhook payload."""
    text_lines = [
        f"*{draft.topic_title}* (`{draft.format_type}` | `{draft.monetization_stage}`)",
        "",
        *[f"{i}. {t}" for i, t in enumerate(draft.tweets, start=1)],
    ]
    if draft.source_urls:
        text_lines.append("")
        text_lines.append("Sources: " + ", ".join(draft.source_urls))

    payload = {
        "text": "\n".join(text_lines),
        "draft_id": draft.draft_id,
        "topic_title": draft.topic_title,
        "tweets": draft.tweets,
    }
    try:
        response = requests.post(webhook_url, json=payload, timeout=15)
        if 200 <= response.status_code < 300:
            logger.info("Sent webhook notification for draft %s.", draft.draft_id)
            return True
        logger.warning("Webhook returned %s: %s", response.status_code, response.text[:200])
        return False
    except Exception as exc:
        logger.error("Failed to send generic webhook notification: %s", exc)
        return False


def _send_telegram_draft(bot_token: str, chat_id: str, draft: GeneratedDraft) -> bool:
    """Send a draft visual + text summary to a Telegram chat for mobile review."""
    base_url = f"https://api.telegram.org/bot{bot_token}"
    png_path = Path(draft.visual.png_path) if draft.visual and draft.visual.png_path else None

    try:
        if png_path and png_path.exists():
            caption = f"{draft.topic_title}\n\n{draft.hook}"[:1000]
            with png_path.open("rb") as img_handle:
                resp = requests.post(
                    f"{base_url}/sendPhoto",
                    data={"chat_id": chat_id, "caption": caption},
                    files={"photo": (png_path.name, img_handle, "image/png")},
                    timeout=20,
                )
                if not (200 <= resp.status_code < 300):
                    logger.warning("Telegram sendPhoto failed: %s", resp.text[:200])

        body_parts = [f"[{draft.format_type.upper()}] {draft.topic_title}"]
        for idx, tweet in enumerate(draft.tweets, start=1):
            body_parts.append(f"--- Tweet {idx}/{len(draft.tweets)} ---\n{tweet}")
        if draft.subscriber_only_bonus:
            body_parts.append(f"--- X Subscriber Bonus ---\n{draft.subscriber_only_bonus}")

        full_text = "\n\n".join(body_parts)[:4000]
        resp = requests.post(
            f"{base_url}/sendMessage",
            json={"chat_id": chat_id, "text": full_text, "disable_web_page_preview": True},
            timeout=15,
        )
        if 200 <= resp.status_code < 300:
            logger.info("Sent Telegram review notification for draft %s.", draft.draft_id)
            return True
        logger.warning("Telegram sendMessage returned %s: %s", resp.status_code, resp.text[:200])
        return False
    except Exception as exc:
        logger.error("Failed to send Telegram notification: %s", exc)
        return False


def notify_drafts(drafts: List[GeneratedDraft], settings: Settings) -> int:
    """Dispatch human-validation notifications across configured channels.

    Args:
        drafts: List of generated drafts to notify about.
        settings: Pipeline settings with optional ``webhook_url`` or Telegram credentials.

    Returns:
        Count of successfully delivered notifications.
    """
    sent = 0
    if not settings.webhook_url and not (settings.telegram_bot_token and settings.telegram_chat_id):
        logger.info("No webhook or Telegram credentials configured; skipping remote notifications.")
        return 0

    for draft in drafts:
        if settings.webhook_url:
            if "discord.com/api/webhooks" in settings.webhook_url:
                if _send_discord_draft(settings.webhook_url, draft):
                    sent += 1
            else:
                if _send_generic_webhook(settings.webhook_url, draft):
                    sent += 1

        if settings.telegram_bot_token and settings.telegram_chat_id:
            if _send_telegram_draft(settings.telegram_bot_token, settings.telegram_chat_id, draft):
                sent += 1

    return sent
