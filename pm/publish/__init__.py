"""Publish approved drafts that are due. A draft on the main branch with status "queued" is approved
(it got there by merging its review PR)."""
from __future__ import annotations

import traceback
from datetime import datetime, timedelta, timezone

from .. import store
from ..config import get_config
from ..models import Draft
from . import newsletter, x


def assign_slots(drafts: list[Draft]) -> list[Draft]:
    """Give every unscheduled queued draft the next free publishing slot."""
    cfg = get_config()
    tz = cfg.tz
    sched = cfg.pipeline.get("schedule", {})
    slots = sched.get("slots", ["09:00", "13:00", "17:00"])
    gap = timedelta(minutes=sched.get("min_gap_minutes", 90))
    taken = sorted(d.scheduled_for for d in store.list_drafts() if d.scheduled_for and d.status in ("queued", "published"))
    now = datetime.now(tz)
    changed = []
    for d in sorted(drafts, key=lambda d: d.created_at):
        if d.status != "queued" or d.scheduled_for:
            continue
        day = now.date()
        placed = False
        for _ in range(14):
            for hhmm in slots:
                h, m = map(int, hhmm.split(":"))
                cand = datetime(day.year, day.month, day.day, h, m, tzinfo=tz)
                if cand < now + timedelta(minutes=10):
                    continue
                if all(abs(cand - t) >= gap for t in taken):
                    d.scheduled_for = cand.astimezone(timezone.utc)
                    taken.append(cand)
                    placed = True
                    break
            if placed:
                break
            day += timedelta(days=1)
        changed.append(d)
    return changed


def publish_due(dry_run: bool = False, force_id: str | None = None) -> list[str]:
    log = []
    now = datetime.now(timezone.utc)
    for d in store.list_drafts():
        if d.status != "queued":
            continue
        due = d.scheduled_for and d.scheduled_for <= now
        if force_id:
            due = d.id == force_id
        if not due:
            continue
        folder = store.draft_dir(d.id)
        try:
            if dry_run:
                log.append(f"[dry-run] would publish {d.id}: {d.title}")
                continue
            if d.kind == "article":
                d.newsletter_url = newsletter.publish(d, folder)
                nl_cfg = get_config().brand.get("newsletter", {})
                if nl_cfg.get("teaser_link_in_post") and d.newsletter_url.startswith("http") and d.posts:
                    d.posts[-1] = f"{d.posts[-1]}\n\n{d.newsletter_url}"
            d.x_post_ids = x.publish_thread(d, folder)
            d.status = "published"
            d.published_at = datetime.now(timezone.utc)
            log.append(f"published {d.id}: {d.title}")
        except Exception as exc:
            traceback.print_exc()
            d.status = "failed"
            d.error = str(exc)[:500]
            log.append(f"FAILED {d.id}: {exc}")
        store.save_draft(d)
    return log
