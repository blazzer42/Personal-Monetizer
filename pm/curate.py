"""Curate: rank today's signals into ideas. Also powers free-form brainstorming from the control panel."""
from __future__ import annotations

import json
from datetime import date

from pydantic import BaseModel, Field

from . import llm, store
from .analytics import top_performers
from .config import get_config
from .models import Idea, Signal, short_id
from .prompts import curate_system


class _IdeaOut(BaseModel):
    title: str
    angle: str
    why_now: str
    format: str = Field(description="post | thread | article")
    paid: bool
    score: int
    pillar: str
    tickers: list[str]
    signal_ids: list[str]
    source_urls: list[str]
    chart_idea: str


class _IdeasOut(BaseModel):
    ideas: list[_IdeaOut]


def _signal_digest(signals: list[Signal], limit: int = 120) -> str:
    def weight(s: Signal) -> float:
        return sum(abs(v) for v in s.engagement.values())

    rows = []
    for s in sorted(signals, key=weight, reverse=True)[:limit]:
        rows.append({
            "id": s.id, "source": s.source, "origin": s.origin, "title": s.title,
            "summary": s.summary[:300], "url": s.url, "engagement": s.engagement, "tickers": s.tickers,
        })
    return json.dumps(rows, ensure_ascii=False)


def _to_ideas(out: _IdeasOut) -> list[Idea]:
    ideas = []
    for i in out.ideas:
        fmt = i.format if i.format in ("post", "thread", "article") else "post"
        ideas.append(Idea(
            id=short_id("idea", i.title, date.today().isoformat()),
            title=i.title, angle=i.angle, why_now=i.why_now, format=fmt,
            paid=i.paid and fmt == "article", score=max(0, min(100, i.score)), pillar=i.pillar,
            tickers=i.tickers, signal_ids=i.signal_ids, source_urls=i.source_urls, chart_idea=i.chart_idea,
        ))
    return ideas


def curate(signals: list[Signal], n: int | None = None) -> list[Idea]:
    n = n or get_config().pipeline.get("daily", {}).get("ideas_to_keep", 8)
    recent = store.recent_titles(30)
    winners = top_performers(5)
    user = (
        f"Today is {date.today().isoformat()}. Pick the {n} best ideas.\n\n"
        f"ALREADY COVERED IN THE LAST 30 DAYS (avoid repeats):\n{json.dumps(recent)}\n\n"
        f"OUR BEST-PERFORMING RECENT POSTS (learn from what worked):\n{json.dumps(winners)}\n\n"
        f"RAW SIGNALS (JSON):\n{_signal_digest(signals)}"
    )
    return _to_ideas(llm.structured("curate", curate_system(), user, _IdeasOut))


def brainstorm(prompt: str, n: int = 6, signals: list[Signal] | None = None) -> list[Idea]:
    """Free-form idea generation from the control panel, optionally grounded in today's signals."""
    recent = store.recent_titles(30)
    user = (
        f"Today is {date.today().isoformat()}. The owner asks: \"{prompt}\".\n"
        f"Propose {n} original, specific content ideas that fit the brand.\n\n"
        f"ALREADY COVERED (avoid repeats): {json.dumps(recent)}\n\n"
    )
    if signals:
        user += f"TODAY'S SIGNALS FOR INSPIRATION (JSON):\n{_signal_digest(signals, 60)}"
    return _to_ideas(llm.structured("curate", curate_system(), user, _IdeasOut))
