"""Thread-safe JSON persistence for the interactive Idea Queue, Drafts, and Auto-Hunt settings."""

from __future__ import annotations

import json
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from pydantic import BaseModel, Field

from src.processors.models import GeneratedDraft, IdeaItem, IdeaStatus
from src.utils.config import DATA_DIR, MonetizationStage
from src.utils.logger import get_logger

logger = get_logger(__name__)

DEFAULT_STORE_PATH = DATA_DIR / "pipeline_store.json"


class AutoHuntConfig(BaseModel):
    """Persistent user configuration for the Idea Hunter and local Auto-Hunt scheduler."""

    enabled: bool = False
    interval_minutes: int = Field(default=180, ge=15, le=1440)
    target_ideas: int = Field(default=2, ge=1, le=6)
    min_quality_score: int = Field(default=10, ge=6, le=10)
    freshness_days: int = Field(default=3, ge=1, le=14)
    monetization_stage: MonetizationStage = "growth"
    enable_last30days: bool = True
    preferred_sources: List[str] = Field(
        default_factory=lambda: ["substack", "hackernews", "reddit", "last30days"]
    )
    # How many of the best new ideas the daily scheduled run drafts right away.
    auto_generate_count: int = Field(default=2, ge=0, le=5)
    # Include the account in the scheduled runs. None = only the main account, so that a new account
    # does not use the shared Gemini quota before its owner has seen its first drafts.
    auto_run: Optional[bool] = None
    last_hunt_at: Optional[str] = None
    # UTC date of the last scheduled run that drafted the posts of the day.
    last_daily_run: Optional[str] = None

    def runs_automatically(self, is_main_account: bool) -> bool:
        return is_main_account if self.auto_run is None else self.auto_run


class ActivityEvent(BaseModel):
    """Timestamped log entry displayed live in the Control Center UI."""

    timestamp: str
    level: str = "info"
    message: str


class PipelineState(BaseModel):
    """Root persistent state saved in ``data/pipeline_store.json``."""

    updated_at: str = Field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    config: AutoHuntConfig = Field(default_factory=AutoHuntConfig)
    ideas: List[IdeaItem] = Field(default_factory=list)
    activity_log: List[ActivityEvent] = Field(default_factory=list)


MAX_IDEAS = 120
# What may be dropped first when the store is full. Published posts are never dropped:
# their results feed the topic judge and the writer.
_EVICTION_ORDER = ("archived", "queued", "ready")


def _trim(ideas: List[IdeaItem]) -> List[IdeaItem]:
    """Keep the store near ``MAX_IDEAS`` by dropping the oldest discarded ideas first."""
    excess = sum(1 for item in ideas if item.status != "published") - MAX_IDEAS
    dropped: set[str] = set()
    for status in _EVICTION_ORDER:
        for item in reversed(ideas):  # newest first in the list, so this starts with the oldest
            if len(dropped) >= excess:
                break
            if item.status == status:
                dropped.add(item.idea_id)
    return [item for item in ideas if item.idea_id not in dropped]


class PipelineStore:
    """Thread-safe JSON-backed repository for ideas, generated drafts, and UI activity logs."""

    def __init__(self, store_path: str | Path = DEFAULT_STORE_PATH) -> None:
        self.path = Path(store_path)
        self._lock = threading.RLock()
        self.path.parent.mkdir(parents=True, exist_ok=True)

    def _load_unlocked(self) -> PipelineState:
        if not self.path.exists():
            return PipelineState()
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
            return PipelineState.model_validate(raw)
        except Exception as exc:
            # Never silently start fresh: the next save would overwrite every idea and draft.
            backup = self.path.with_name(
                f"{self.path.stem}.corrupt-{datetime.now(timezone.utc):%Y%m%dT%H%M%S}.json"
            )
            try:
                backup.write_bytes(self.path.read_bytes())
            except OSError:
                pass
            logger.error("Could not parse pipeline store %s (%s); backup at %s.", self.path, exc, backup)
            raise RuntimeError(f"Corrupt pipeline store {self.path}: {exc}. Backup saved to {backup}.") from exc

    def _save_unlocked(self, state: PipelineState) -> None:
        state.updated_at = datetime.now(timezone.utc).isoformat()
        tmp_path = self.path.with_suffix(".tmp")
        tmp_path.write_text(state.model_dump_json(indent=2), encoding="utf-8")
        tmp_path.replace(self.path)

    def get_state(self) -> PipelineState:
        """Return a snapshot of the complete pipeline state."""
        with self._lock:
            return self._load_unlocked()

    def update_config(self, updates: Dict[str, Any]) -> AutoHuntConfig:
        """Merge partial updates into ``AutoHuntConfig`` and persist."""
        with self._lock:
            state = self._load_unlocked()
            merged = state.config.model_dump()
            merged.update({k: v for k, v in updates.items() if v is not None})
            state.config = AutoHuntConfig.model_validate(merged)
            self._save_unlocked(state)
            return state.config

    def add_activity(self, message: str, level: str = "info") -> None:
        """Append a live activity log line (capped to latest 60 entries)."""
        with self._lock:
            state = self._load_unlocked()
            state.activity_log.insert(
                0,
                ActivityEvent(
                    timestamp=datetime.now(timezone.utc).isoformat(),
                    level=level,
                    message=message,
                ),
            )
            state.activity_log = state.activity_log[:60]
            self._save_unlocked(state)

    def add_ideas(self, new_ideas: List[IdeaItem], dedupe: bool = True) -> List[IdeaItem]:
        """Insert newly discovered ideas at the top of the queue, avoiding duplicate URLs/titles."""
        with self._lock:
            state = self._load_unlocked()
            existing_titles = {item.topic.title.strip().lower() for item in state.ideas}
            existing_urls = {url for item in state.ideas for url in item.topic.source_urls}
            added: List[IdeaItem] = []

            for idea in new_ideas:
                title_key = idea.topic.title.strip().lower()
                url_overlap = any(u in existing_urls for u in idea.topic.source_urls)
                if dedupe and (title_key in existing_titles or url_overlap):
                    continue
                if any(item.idea_id == idea.idea_id for item in state.ideas):
                    continue
                state.ideas.insert(0, idea)
                existing_titles.add(title_key)
                existing_urls.update(idea.topic.source_urls)
                added.append(idea)

            state.ideas = _trim(state.ideas)
            self._save_unlocked(state)
            return added

    def get_idea(self, idea_id: str) -> Optional[IdeaItem]:
        """Look up a single ``IdeaItem`` by its identifier."""
        with self._lock:
            state = self._load_unlocked()
            for item in state.ideas:
                if item.idea_id == idea_id:
                    return item
            return None

    def update_idea_status(
        self,
        idea_id: str,
        status: IdeaStatus,
        draft: Optional[GeneratedDraft] = None,
        error_message: Optional[str] = None,
        scheduled_at: Optional[str] = None,
        clear_schedule: bool = False,
        published_at: Optional[str] = None,
        published_x_url: Optional[str] = None,
        published_substack_url: Optional[str] = None,
    ) -> Optional[IdeaItem]:
        """Update an idea's lifecycle status, schedule, or published URLs."""
        with self._lock:
            state = self._load_unlocked()
            for idx, item in enumerate(state.ideas):
                if item.idea_id == idea_id:
                    item.status = status
                    if draft is not None:
                        item.draft = draft
                    item.error_message = error_message
                    if clear_schedule:
                        item.scheduled_at = None
                    elif scheduled_at is not None:
                        item.scheduled_at = scheduled_at
                    if published_at is not None:
                        item.published_at = published_at
                    if published_x_url is not None:
                        item.published_x_url = published_x_url
                    if published_substack_url is not None:
                        item.published_substack_url = published_substack_url
                    state.ideas[idx] = item
                    self._save_unlocked(state)
                    return item
            return None

    def count_published_today(self) -> int:
        """Return how many ideas were published today (UTC) for daily autopilot caps."""
        today_prefix = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        with self._lock:
            state = self._load_unlocked()
            return sum(
                1
                for item in state.ideas
                if item.status == "published"
                and (item.published_at or "").startswith(today_prefix)
            )

    def update_idea_draft_copy(
        self,
        idea_id: str,
        tweets: Optional[List[str]] = None,
        x_article_markdown: Optional[str] = None,
        substack_article_markdown: Optional[str] = None,
        subscriber_only_bonus: Optional[str] = None,
    ) -> Optional[IdeaItem]:
        """Update editable copy fields of an idea's generated draft in-place."""
        with self._lock:
            state = self._load_unlocked()
            for idx, item in enumerate(state.ideas):
                if item.idea_id == idea_id:
                    if item.draft is None:
                        return None
                    if tweets is not None:
                        cleaned = [str(t) for t in tweets]
                        item.draft.tweets = cleaned
                        if cleaned:
                            item.draft.hook = cleaned[0]
                    if x_article_markdown is not None:
                        item.draft.x_article_markdown = x_article_markdown
                    if substack_article_markdown is not None:
                        item.draft.substack_article_markdown = substack_article_markdown
                    if subscriber_only_bonus is not None:
                        item.draft.subscriber_only_bonus = subscriber_only_bonus
                    state.ideas[idx] = item
                    self._save_unlocked(state)
                    return item
            return None

    def reset_stale_generating(self, reason: str = "Run interrompu avant la fin. Relance la rédaction.") -> int:
        """Put ideas left in 'generating' by a killed run back in the queue.

        Workflow runs are serialized (one concurrency group), so any 'generating'
        idea found when a run starts belongs to a run that died.
        """
        with self._lock:
            state = self._load_unlocked()
            count = 0
            for item in state.ideas:
                if item.status == "generating":
                    item.status = "queued"
                    item.error_message = reason
                    count += 1
            if count:
                self._save_unlocked(state)
            return count

    def set_metrics(self, idea_id: str, metrics: Dict[str, int]) -> bool:
        """Store the post's results (typed from the X app) for the feedback loop."""
        with self._lock:
            state = self._load_unlocked()
            for item in state.ideas:
                if item.idea_id == idea_id:
                    item.metrics = {**item.metrics, **metrics}
                    self._save_unlocked(state)
                    return True
            return False

    def set_hook_variants(self, idea_id: str, variants: List[str]) -> None:
        """Replace the alternative hooks offered for tweet 1."""
        with self._lock:
            state = self._load_unlocked()
            for item in state.ideas:
                if item.idea_id == idea_id and item.draft is not None:
                    item.draft.hook_variants = [str(v) for v in variants][:3]
                    self._save_unlocked(state)
                    return

    def delete_idea(self, idea_id: str) -> bool:
        """Permanently remove an idea card from the queue."""
        with self._lock:
            state = self._load_unlocked()
            before = len(state.ideas)
            state.ideas = [item for item in state.ideas if item.idea_id != idea_id]
            if len(state.ideas) < before:
                self._save_unlocked(state)
                return True
            return False
