"""Weekly newsletter issue ("The Sunday Lab") built from the week's best posts.

The X posts are the top of the funnel; the weekly issue turns the five that
performed best (measured results first, then quality score) into one Substack piece.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import List, Optional

from src.processors.models import CuratedTopic, IdeaItem
from src.processors.performance import engagement_score
from src.utils.pipeline_store import PipelineStore

MIN_STORIES = 3
MAX_STORIES = 5


def _recent(item: IdeaItem, since: datetime) -> bool:
    stamp = item.published_at or (item.draft.created_at if item.draft else item.created_at)
    try:
        return datetime.fromisoformat(stamp.replace("Z", "+00:00")) >= since
    except (AttributeError, ValueError):
        return False


def pick_week_stories(ideas: List[IdeaItem], now: Optional[datetime] = None) -> List[IdeaItem]:
    """Best drafted stories of the last 7 days: published ones first, ranked by real results."""
    now = now or datetime.now(timezone.utc)
    since = now - timedelta(days=7)
    pool = [
        i
        for i in ideas
        if i.draft is not None and i.origin != "digest" and i.status in {"ready", "published"} and _recent(i, since)
    ]

    def rank(item: IdeaItem) -> tuple:
        return (
            item.status == "published",
            engagement_score(item.metrics) if item.metrics else 0.0,
            item.quality_score,
        )

    return sorted(pool, key=rank, reverse=True)[:MAX_STORIES]


def build_weekly_digest(store: PipelineStore, dry_run: bool = False) -> Optional[IdeaItem]:
    """Create the weekly issue idea in the store, or return None if the week is too thin."""
    state = store.get_state()
    stories = pick_week_stories(state.ideas)
    if len(stories) < MIN_STORIES:
        return None

    now = datetime.now(timezone.utc)
    week = now.strftime("%G-W%V")
    idea_id = f"idea_digest_{week.replace('-', '_')}"
    existing = store.get_idea(idea_id)
    if existing:
        return existing

    facts: List[str] = []
    urls: List[str] = []
    names: List[str] = []
    for idx, item in enumerate(stories, start=1):
        hook = item.draft.tweets[0] if item.draft and item.draft.tweets else item.topic.title
        facts.append(f"Story {idx}: {item.topic.title}. Post: {hook}")
        facts.extend(f"Story {idx} fact: {f}" for f in item.topic.key_facts[:3])
        urls.extend(u for u in item.topic.source_urls[:2] if u not in urls)
        names.extend(n for n in item.topic.source_names[:2] if n not in names)

    topic = CuratedTopic(
        topic_id=f"digest_{week}",
        title=f"The {len(stories)} charts that explained the week of {(now - timedelta(days=6)).strftime('%b %-d')}",
        angle=(
            "Weekly roundup issue. For each story: a '## ' heading that states the takeaway, the key number, "
            "and 3-4 plain sentences on why it matters to a normal person's money. Then put <!-- PAYWALL --> "
            "and go deeper on the single most important story: the mechanism, the history, what to watch next week."
        ),
        why_it_works="Résumé hebdo des posts qui ont le mieux marché : la newsletter recycle ce qui a prouvé son intérêt.",
        recommended_format="substack_article",
        format_rationale="Newsletter hebdomadaire (The Sunday Lab).",
        novelty_score=8,
        visual_type="horizontal_bar",
        visual_idea="Chart ONE story of the week: the one with the best comparable figures. Never mix figures from different stories",
        tickers=[t for s in stories for t in s.topic.tickers][:5],
        key_facts=facts[:20],
        source_urls=urls[:8],
        source_names=names[:8],
    )
    idea = IdeaItem(
        idea_id=idea_id,
        created_at=now.isoformat(),
        status="queued",
        quality_score=max(s.quality_score for s in stories),
        judge_rationale=f"Newsletter de la semaine {week} : {len(stories)} meilleurs sujets.",
        topic=topic,
        source_posts=[p for s in stories for p in s.source_posts][:10],
        origin="digest",
    )
    # The issue reuses the week's sources on purpose: skip the URL/title dedupe.
    store.add_ideas([idea], dedupe=False)
    return store.get_idea(idea_id)
