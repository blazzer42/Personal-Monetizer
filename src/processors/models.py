"""Pydantic models for curated topics, charts, fact-checking, critic reviews, and drafts."""

from __future__ import annotations

from typing import Any, Dict, List, Literal, Optional

from pydantic import BaseModel, Field, field_validator

ContentFormat = Literal["single_post", "thread", "x_article", "substack_article", "article"]
VisualStyle = Literal[
    "auto",
    "datawrapper_clean",
    "analyst_note",
    "ink_paper",
    "stone_paper",
    "night_desk",
    "ft_paper",
    "economist",
    "bloomberg",
]
VisualType = Literal[
    "bar_chart",
    "horizontal_bar",
    "line_chart",
    "area_chart",
    "doughnut",
    "comparison_card",
    "stat_spotlight",
    "framework_diagram",
    # A picture of the subject, for facts and stories without a series to plot.
    "illustration",
]


class DataPoint(BaseModel):
    """One plottable value whose number was found in a source text."""

    label: str
    value: float
    unit: str = ""
    source_url: str = ""


class CuratedTopic(BaseModel):
    """High-potential finance topic selected by Gemini from scraped multi-source posts."""

    topic_id: str
    title: str
    angle: str
    why_it_works: str
    recommended_format: ContentFormat = "thread"
    format_rationale: str = ""
    novelty_score: int = Field(default=8, ge=1, le=10)
    visual_type: VisualType = "bar_chart"
    visual_idea: str
    tickers: List[str] = Field(default_factory=list)
    key_facts: List[str] = Field(default_factory=list)
    # Verified series to plot (one unit, comparable). Empty = no plottable data was verified.
    data_points: List[DataPoint] = Field(default_factory=list)
    source_post_ids: List[str] = Field(default_factory=list)
    source_urls: List[str] = Field(default_factory=list)
    source_names: List[str] = Field(default_factory=list)


class ChartDataset(BaseModel):
    """Single data series for a Chart.js visualization."""

    label: str
    values: List[float]
    color: str = "#38BDF8"


class KPIHighlight(BaseModel):
    """Top-level metric callout displayed above or beside a chart."""

    label: str
    value: str
    delta: str = ""
    tone: Literal["neutral", "positive", "negative", "accent"] = "accent"


class ChartDataSpec(BaseModel):
    """Structured Apache ECharts human-style specification rendered deterministically offline."""

    # "editorial_cards" (text cards) is only kept so older stored drafts still load: it is never drawn.
    chart_type: Literal["bar", "horizontal_bar", "line", "area", "doughnut", "waffle", "none", "editorial_cards"] = "bar"
    theme: Literal["datawrapper_clean", "analyst_note", "ink_paper"] = "datawrapper_clean"
    aspect_ratio: Literal["16:9", "4:5"] = "16:9"
    edition_stamp: str = ""
    headline: str
    subtitle: str
    badge: str = ""
    labels: List[str] = Field(default_factory=list)
    datasets: List[ChartDataset] = Field(default_factory=list)
    # Where each value comes from: one evidence id per value, or official series filled in by code.
    point_refs: List[str] = Field(default_factory=list)
    series_refs: List[str] = Field(default_factory=list)
    start_year: Optional[int] = None
    unit_prefix: str = ""
    unit_suffix: str = ""
    reference_value: Optional[float] = None
    reference_label: str = ""
    callout_text: str = ""
    callout_index: Optional[int] = None
    kpis: List[KPIHighlight] = Field(default_factory=list)
    takeaway_note: str = ""
    # One huge number printed beside the headline (e.g. "35%") + its 3-6 word meaning.
    big_number: str = ""
    big_number_label: str = ""

    @field_validator("theme", mode="before")
    @classmethod
    def _normalize_legacy_theme(cls, value: Any) -> str:
        raw = str(value or "datawrapper_clean").strip().lower()
        if raw in {"analyst_note", "night_desk", "bloomberg", "dark"}:
            return "analyst_note"
        if raw in {"ink_paper", "stone_paper", "ft_paper"}:
            return "ink_paper"
        return "datawrapper_clean"


class VisualAsset(BaseModel):
    """Rendered HTML/Chart.js visual asset and output file paths."""

    title: str
    subtitle: str
    visual_type: str = "bar_chart"
    source_attribution: str
    chart_spec: Optional[ChartDataSpec] = None
    html_fragment: str = ""
    # ~1 MB (inlined chart library): rendered to PNG/HTML files during generation,
    # never persisted in the JSON store or the public Pages state.json.
    full_html: str = Field(default="", exclude=True)
    design_notes: str = ""
    html_path: Optional[str] = None
    png_path: Optional[str] = None
    aspect_ratio: Literal["16:9", "4:5"] = "4:5"
    # Older drafts only: posts without data used to go out as text, with this reason (in French).
    no_chart_reason: str = ""


class FactCheckReport(BaseModel):
    """Output of the automated Fact-Checker Agent (sources + live yfinance verification)."""

    status: Literal["VERIFIED", "CORRECTED", "WARNING"] = "VERIFIED"
    tickers_checked: List[str] = Field(default_factory=list)
    market_snapshots: Dict[str, Dict[str, Any]] = Field(default_factory=dict)
    verified_claims: List[str] = Field(default_factory=list)
    issues_found: List[str] = Field(default_factory=list)
    corrections_applied: List[str] = Field(default_factory=list)
    # Sentences of the post the source does not support, and sentences whose proof was not found.
    unsupported_claims: List[str] = Field(default_factory=list)
    unproved_claims: List[str] = Field(default_factory=list)
    summary: str = ""

    @property
    def accuracy_score(self) -> int:
        """10 = every sentence is proved by the source."""
        return max(1, 10 - 4 * len(self.unsupported_claims) - len(self.unproved_claims))


class CriticReview(BaseModel):
    """Output of the 10/10 Editorial Quality & Recommendations Agent reviewing copy + PNG."""

    verdict: Literal["APPROVE", "REVISE"] = "APPROVE"
    overall_score: float = Field(default=8.0, ge=1.0, le=10.0)
    human_voice_score: float = Field(default=8.0, ge=1.0, le=10.0)
    scroll_stop_visual_score: float = Field(default=8.0, ge=1.0, le=10.0)
    engagement_potential_score: float = Field(default=8.0, ge=1.0, le=10.0)
    clarity_and_story_score: float = Field(default=8.0, ge=1.0, le=10.0)
    chart_authenticity_score: float = Field(default=8.0, ge=1.0, le=10.0)
    ai_tells_detected: List[str] = Field(default_factory=list)
    visual_issues: List[str] = Field(default_factory=list)
    copy_improvements: List[str] = Field(default_factory=list)
    visual_improvements: List[str] = Field(default_factory=list)
    recommendations: List[str] = Field(default_factory=list)
    score_history: List[float] = Field(default_factory=list)
    summary: str = ""


class GeneratedDraft(BaseModel):
    """Complete fact-checked, critic-reviewed content package ready for review/publishing."""

    draft_id: str
    created_at: str
    monetization_stage: str
    format_type: ContentFormat
    topic_title: str
    angle: str
    hook: str
    tweets: List[str] = Field(default_factory=list)
    x_article_markdown: Optional[str] = None
    subscriber_only_bonus: Optional[str] = None
    substack_article_markdown: Optional[str] = None
    cta: str = ""
    hashtags: List[str] = Field(default_factory=list)
    tickers: List[str] = Field(default_factory=list)
    source_urls: List[str] = Field(default_factory=list)
    source_names: List[str] = Field(default_factory=list)
    visual: Optional[VisualAsset] = None
    fact_check: Optional[FactCheckReport] = None
    critic_review: Optional[CriticReview] = None
    source_comments_used: int = 0
    revision_count: int = 0
    editorial_notes: str = ""
    # Alternative openers for tweet 1, so the phone can swap the hook in one tap.
    hook_variants: List[str] = Field(default_factory=list)
    # First reply carrying the source link (links in the main post lose reach on X).
    link_reply: str = ""


IdeaStatus = Literal["queued", "generating", "ready", "scheduled", "published", "archived"]


class IdeaItem(BaseModel):
    """A high-scoring topic sitting in the interactive pipeline queue awaiting generation/publishing."""

    idea_id: str
    created_at: str
    status: IdeaStatus = "queued"
    quality_score: int = Field(default=10, ge=1, le=10)
    timeliness_score: int = Field(default=10, ge=1, le=10)
    viral_potential_score: int = Field(default=10, ge=1, le=10)
    chart_potential_score: int = Field(default=10, ge=1, le=10)
    judge_rationale: str = ""
    topic: CuratedTopic
    source_posts: List[Dict[str, Any]] = Field(default_factory=list)
    draft: Optional[GeneratedDraft] = None
    scheduled_at: Optional[str] = None
    published_at: Optional[str] = None
    published_x_url: Optional[str] = None
    published_substack_url: Optional[str] = None
    error_message: Optional[str] = None
    # "hunt" = found by the scrapers, "user" = submitted from the studio and developed with research.
    origin: Literal["hunt", "user", "digest"] = "hunt"
    # Results typed in from the X app after posting (impressions, likes, reposts, replies, bookmarks, follows).
    metrics: Dict[str, int] = Field(default_factory=dict)
    user_prompt: Optional[str] = None

