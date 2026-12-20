"""Data models shared by every step. Everything is stored as JSON in content/."""
from __future__ import annotations

import hashlib
from datetime import datetime, timezone
from typing import Literal

from pydantic import BaseModel, Field


def now_utc() -> datetime:
    return datetime.now(timezone.utc)


def short_id(*parts: str) -> str:
    return hashlib.sha1("|".join(parts).encode()).hexdigest()[:10]


class Signal(BaseModel):
    """One raw item spotted by an ingest source."""

    id: str
    source: str                 # rss | hackernews | last30days | x | market
    origin: str = ""            # feed name, subreddit, @handle...
    title: str
    summary: str = ""
    url: str = ""
    author: str = ""
    published_at: datetime | None = None
    engagement: dict[str, float] = Field(default_factory=dict)
    tickers: list[str] = Field(default_factory=list)


class Idea(BaseModel):
    id: str
    title: str
    angle: str
    why_now: str
    format: Literal["post", "thread", "article"]
    paid: bool = False
    score: int = Field(ge=0, le=100)
    pillar: str = ""
    tickers: list[str] = Field(default_factory=list)
    signal_ids: list[str] = Field(default_factory=list)
    source_urls: list[str] = Field(default_factory=list)
    chart_idea: str = ""
    created_at: datetime = Field(default_factory=now_utc)
    status: Literal["new", "drafted", "dismissed"] = "new"


class SeriesSpec(BaseModel):
    label: str
    source: Literal["fred", "price", "inline"]
    id: str = ""                # FRED series id or ticker
    transform: Literal["level", "yoy", "index100", "pct_from_start"] = "level"
    points: list[tuple[str, float]] = Field(default_factory=list)  # inline only: (x label/date, value)


class ChartSpec(BaseModel):
    kind: Literal["line", "bar", "stat"]
    title: str
    subtitle: str = ""
    series: list[SeriesSpec] = Field(default_factory=list)
    start: str = ""             # ISO date for fred/price series
    y_format: Literal["pct", "usd", "num", "x"] = "num"
    source_note: str = ""
    highlight_last: bool = True
    stat_value: str = ""        # stat cards only
    stat_label: str = ""
    file: str = ""              # filled by the renderer


class SourceRef(BaseModel):
    title: str
    url: str
    author: str = ""


class Draft(BaseModel):
    id: str
    idea_id: str = ""
    kind: Literal["post", "thread", "article"]
    title: str
    posts: list[str]                         # X posts in order (1 for a single post)
    article_md: str = ""                     # newsletter body (articles only)
    paid: bool = False
    charts: list[ChartSpec] = Field(default_factory=list)
    image_post_index: list[int] = Field(default_factory=list)  # which post each chart attaches to
    sources: list[SourceRef] = Field(default_factory=list)
    research_notes: str = ""
    checks: list[str] = Field(default_factory=list)            # compliance warnings
    status: Literal["queued", "hold", "published", "failed"] = "queued"
    scheduled_for: datetime | None = None
    created_at: datetime = Field(default_factory=now_utc)
    published_at: datetime | None = None
    x_post_ids: list[str] = Field(default_factory=list)
    newsletter_url: str = ""
    error: str = ""
    metrics: dict[str, int] = Field(default_factory=dict)
