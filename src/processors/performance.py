"""Turn the results typed in after posting into lessons for the judge and the writer.

The creator types the numbers shown by the X app (impressions, likes, reposts,
replies, bookmarks, follows) after a post has run for a day. Without that loop the
pipeline optimizes for Gemini's taste instead of the audience's.
"""

from __future__ import annotations

from typing import Dict, List, Sequence

from src.processors.models import IdeaItem

METRIC_KEYS = ("impressions", "likes", "reposts", "replies", "bookmarks", "follows")


def clean_metrics(raw: Dict[str, object]) -> Dict[str, int]:
    """Keep known keys with non-negative integer values (input comes from a phone form)."""
    out: Dict[str, int] = {}
    for key in METRIC_KEYS:
        if key not in raw or raw[key] in ("", None):
            continue
        try:
            value = int(float(str(raw[key]).replace(",", "").replace(" ", "")))
        except ValueError as exc:
            raise ValueError(f"metrics.{key} must be a number") from exc
        if value < 0 or value > 10**10:
            raise ValueError(f"metrics.{key} out of range")
        out[key] = value
    return out


def engagement_score(metrics: Dict[str, int]) -> float:
    """Weighted actions per 1,000 impressions (bookmarks and follows matter most for growth)."""
    actions = (
        metrics.get("bookmarks", 0) * 3
        + metrics.get("reposts", 0) * 2
        + metrics.get("replies", 0) * 2
        + metrics.get("likes", 0)
        + metrics.get("follows", 0) * 20
    )
    impressions = metrics.get("impressions", 0)
    return round(actions * 1000 / impressions, 1) if impressions >= 50 else float(actions)


def _hook(item: IdeaItem) -> str:
    return (item.draft.tweets[0] if item.draft and item.draft.tweets else item.topic.title)[:200]


def performance_notes(ideas: Sequence[IdeaItem], n: int = 4) -> str:
    """Prompt block with the best and worst measured posts, or '' when nothing was measured."""
    measured: List[IdeaItem] = [i for i in ideas if i.metrics and i.metrics.get("impressions", 0) >= 50]
    if len(measured) < 3:
        return ""
    ranked = sorted(measured, key=lambda i: engagement_score(i.metrics), reverse=True)
    best = ranked[:n]
    worst = [i for i in ranked[-n:] if i not in best]
    lines = ["WHAT WORKED FOR OUR AUDIENCE (real results, weighted actions per 1k views). Do more of the top, avoid the bottom:"]
    for item in best:
        fmt = item.draft.format_type if item.draft else item.topic.recommended_format
        lines.append(f"+ {engagement_score(item.metrics)} | {fmt} | {_hook(item)}")
    for item in worst:
        fmt = item.draft.format_type if item.draft else item.topic.recommended_format
        lines.append(f"- {engagement_score(item.metrics)} | {fmt} | {_hook(item)}")
    return "\n".join(lines)
