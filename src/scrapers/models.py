"""Pydantic data models for raw ingested posts from Substack, Reddit, and X."""

from __future__ import annotations

from typing import List, Literal, Optional

from pydantic import BaseModel, Field

SourceType = Literal["substack", "reddit", "x", "hackernews", "last30days", "web"]


class RawPost(BaseModel):
    """Represents a raw ingested post before AI curation and synthesis.

    Attributes:
        id: Deterministic MD5/unique hash identifying the source post.
        source: Source platform identifier (``substack``, ``reddit``, or ``x``).
        author_or_subreddit: Publication name, subreddit (``r/...``), or X handle (``@...``).
        title: Headline or first-line summary of the post.
        url: Canonical URL of the original post.
        published_at: ISO 8601 UTC publication timestamp.
        content: Cleaned plain-text excerpt or body snippet.
        score: Engagement signal (upvotes, likes, or 0 if unavailable via RSS).
        category: Optional topical tag from ``config/sources.json``.
    """

    id: str
    source: SourceType
    author_or_subreddit: str
    title: str
    url: str
    published_at: str
    content: str
    score: Optional[int] = 0
    category: str = Field(default="general")
