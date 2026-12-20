"""Write: research an idea, then draft posts/threads/articles with chart specs."""
from __future__ import annotations

import json

from pydantic import BaseModel

from . import llm
from .compliance import run_checks
from .config import get_config
from .models import ChartSpec, Draft, Idea, SeriesSpec, SourceRef, short_id
from .prompts import write_system


class _Series(BaseModel):
    label: str
    source: str
    id: str
    transform: str
    points: list[list[str]]  # inline only: [[x, value-as-string], ...]


class _Chart(BaseModel):
    kind: str
    title: str
    subtitle: str
    series: list[_Series]
    start: str
    y_format: str
    source_note: str
    stat_value: str
    stat_label: str


class _Source(BaseModel):
    title: str
    url: str
    author: str


class _DraftOut(BaseModel):
    title: str
    posts: list[str]
    article_md: str
    charts: list[_Chart]
    image_post_index: list[int]
    sources: list[_Source]


def _chart(c: _Chart) -> ChartSpec | None:
    try:
        series = []
        for s in c.series:
            pts = []
            for p in s.points:
                if len(p) >= 2:
                    try:
                        pts.append((str(p[0]), float(str(p[1]).replace(",", "").replace("%", ""))))
                    except ValueError:
                        continue
            series.append(SeriesSpec(
                label=s.label,
                source=s.source if s.source in ("fred", "price", "inline") else "inline",
                id=s.id,
                transform=s.transform if s.transform in ("level", "yoy", "index100", "pct_from_start") else "level",
                points=pts,
            ))
        return ChartSpec(
            kind=c.kind if c.kind in ("line", "bar", "stat") else "line",
            title=c.title, subtitle=c.subtitle, series=series, start=c.start,
            y_format=c.y_format if c.y_format in ("pct", "usd", "num", "x") else "num",
            source_note=c.source_note, stat_value=c.stat_value, stat_label=c.stat_label,
        )
    except Exception as exc:
        print(f"[write] dropping invalid chart spec: {exc}")
        return None


def write(idea: Idea) -> Draft:
    cfg = get_config()
    daily = cfg.pipeline.get("daily", {})
    context = json.dumps(idea.model_dump(mode="json", include={"title", "angle", "why_now", "source_urls", "tickers", "chart_idea"}))
    notes = ""
    if daily.get("use_web_research", True):
        notes = llm.research(f"{idea.title}. Angle: {idea.angle}", context, daily.get("max_web_searches", 5))

    user = (
        f"Write a {idea.format} for this idea.\n\nIDEA:\n{context}\n\n"
        f"RESEARCH NOTES (the only allowed source of numbers besides chart data):\n{notes or '(none)'}\n\n"
        f"{'This article is for PAID subscribers: go deeper than anything free.' if idea.paid else ''}"
    )
    out = llm.structured("write", write_system(), user, _DraftOut)
    charts = [c for c in (_chart(c) for c in out.charts) if c]
    d = Draft(
        id=short_id("draft", idea.id, idea.title),
        idea_id=idea.id,
        kind=idea.format,
        title=out.title,
        posts=[p.strip() for p in out.posts if p.strip()],
        article_md=out.article_md if idea.format == "article" else "",
        paid=idea.paid,
        charts=charts,
        image_post_index=out.image_post_index[: len(charts)],
        sources=[SourceRef(**s.model_dump()) for s in out.sources],
        research_notes=notes,
    )
    d.checks = run_checks(d)
    return d
