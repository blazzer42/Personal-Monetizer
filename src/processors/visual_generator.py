"""Turns a draft into one honest chart or, without data, into an illustration.

1. ``chart_data`` collects what may be drawn (source sentences, verified points, official series).
2. The model picks an angle and points at that evidence. It cannot supply a number of its own.
3. ``check_spec`` refuses anything unsourced, then ``review_chart`` anything that is not comparable or
   not what the source says; the model gets one more try with the reasons.
4. ``chart_render`` draws the result. If nothing honest is left, ``illustration`` draws the subject.
"""

from __future__ import annotations

import html
import json
from typing import Any, Dict, List, Optional, Sequence

from jinja2 import Environment, FileSystemLoader

from src.processors.chart_data import (
    ChartEvidence,
    check_spec,
    collect_chart_evidence,
    sources_for,
    unsupported_numbers,
)
from src.processors.chart_render import (
    PADDING_X,
    choose_form,
    dimensions_for,
    font_face_css,
    format_value,
    load_echarts_bundle,
    render_chart_fragment,
    truncate_clean,
)
from src.processors.chart_review import review_chart
from src.processors.illustration import plan_illustration, render_illustration
from src.processors.llm_client import GeminiClient
from src.processors.models import (
    ChartDataset,
    ChartDataSpec,
    CuratedTopic,
    GeneratedDraft,
    VisualAsset,
    VisualStyle,
)
from src.scrapers.models import RawPost
from src.utils.config import CONFIG_DIR, Settings, load_brand_config, load_prompts_config, load_strategy_config, today_line
from src.utils.logger import get_logger
from src.utils.skill_loader import load_design_skill_guidelines

logger = get_logger(__name__)

__all__ = ["collect_chart_evidence", "dimensions_for", "generate_visual_asset"]

TEMPLATES_DIR = CONFIG_DIR / "templates"
LONG_FORMATS = {"x_article", "substack_article", "article"}
MAX_ATTEMPTS = 2

EDITORIAL_THEMES: Dict[str, Dict[str, Any]] = {
    "datawrapper_clean": {
        "name": "datawrapper_clean",
        "canvas_bg": "#FFFFFF",
        "ink": "#18181B",
        "muted": "#52525B",
        "rule_color": "#E4E4E7",
        "accent": "#1D4ED8",
        "headline_font": "'Inter', Arial, sans-serif",
        "body_font": "'Inter', Arial, sans-serif",
        "palette": ["#1D4ED8", "#EA580C", "#0D9488"],
    },
    "analyst_note": {
        "name": "analyst_note",
        "canvas_bg": "#FBFBFC",
        "ink": "#0F172A",
        "muted": "#475569",
        "rule_color": "#CBD5E1",
        "accent": "#0369A1",
        "headline_font": "'Inter', Arial, sans-serif",
        "body_font": "'Inter', Arial, sans-serif",
        "palette": ["#0369A1", "#EA580C", "#0D9488"],
    },
    "ink_paper": {
        "name": "ink_paper",
        "canvas_bg": "#FAF8F3",
        "ink": "#1C1917",
        "muted": "#57534E",
        "rule_color": "#DFD9CE",
        "accent": "#115E59",
        "headline_font": "Georgia, 'Iowan Old Style', Charter, 'Times New Roman', serif",
        "body_font": "'Inter', Arial, sans-serif",
        "palette": ["#115E59", "#EA580C", "#0D9488"],
    },
}

_LEGACY_THEME_MAP: Dict[str, str] = {
    "datawrapper_clean": "datawrapper_clean",
    "economist": "datawrapper_clean",
    "analyst_note": "analyst_note",
    "night_desk": "analyst_note",
    "bloomberg": "analyst_note",
    "ink_paper": "ink_paper",
    "stone_paper": "ink_paper",
    "ft_paper": "ink_paper",
}


def normalize_theme_name(style: Optional[str]) -> Optional[str]:
    """Map current or legacy theme names to ``datawrapper_clean``, ``analyst_note``, or ``ink_paper``."""
    if not style:
        return None
    return _LEGACY_THEME_MAP.get(style.strip().lower())


def resolve_editorial_theme(
    requested_style: VisualStyle | str = "auto",
    accent_override: Optional[str] = None,
) -> Dict[str, Any]:
    """Theme for a style name; ``auto`` keeps one house look so charts are recognised in the feed."""
    base = dict(EDITORIAL_THEMES[normalize_theme_name(str(requested_style)) or "datawrapper_clean"])
    if accent_override:
        base["accent"] = accent_override
        base["palette"] = [accent_override] + list(base["palette"][1:])
    return base


def series_tag_for(format_type: str, handle: Optional[str] = None) -> str:
    """Series name printed in the footer. ``series`` in config/strategy.json belongs to the main account."""
    if handle and handle != load_brand_config().handle:
        return ""
    return str(load_strategy_config().get("series", {}).get(format_type, ""))


def _build_asset(
    spec: ChartDataSpec,
    draft: GeneratedDraft,
    source_attribution: str,
    design_notes: str,
    accent_override: Optional[str],
    brand_handle_override: Optional[str],
) -> VisualAsset:
    theme = resolve_editorial_theme(spec.theme, accent_override=accent_override)
    width, height = dimensions_for(spec)
    fragment = render_chart_fragment(spec, theme)
    # Labels and source names come from scraped text: every value is escaped before it gets here.
    env = Environment(loader=FileSystemLoader(str(TEMPLATES_DIR)), autoescape=False)
    full_html = env.get_template("visual_wrapper.html").render(
        title=html.escape(spec.headline),
        width=width,
        height=height,
        padding_x=PADDING_X,
        theme=theme,
        font_face_css=font_face_css(),
        source_attribution=html.escape(truncate_clean(source_attribution, 70)),
        brand_handle=html.escape(brand_handle_override or load_brand_config().handle),
        series_tag=html.escape(series_tag_for(draft.format_type, brand_handle_override)),
        echarts_inline=load_echarts_bundle() if choose_form(spec) == "line" else "",
        body_html=fragment,
    )
    return VisualAsset(
        title=spec.headline,
        subtitle=spec.subtitle,
        visual_type=choose_form(spec),
        source_attribution=source_attribution,
        chart_spec=spec,
        aspect_ratio=spec.aspect_ratio,
        html_fragment=fragment,
        full_html=full_html,
        design_notes=design_notes,
    )


def _illustrate(
    topic: CuratedTopic,
    draft: GeneratedDraft,
    client: Optional[GeminiClient],
    brand_handle_override: Optional[str],
    accent: Optional[str],
    notes: str,
    feedback: Sequence[str] = (),
) -> VisualAsset:
    """Picture of the subject. ``notes`` says why it is not a chart."""
    logger.info("Illustration for '%s': %s", topic.title, notes)
    wide = draft.format_type in LONG_FORMATS
    plan = plan_illustration(topic, draft, client, feedback)
    source = ", ".join(topic.source_names[:2])
    return VisualAsset(
        title=plan["headline"] or topic.title,
        subtitle="",
        visual_type="illustration",
        source_attribution=source,
        full_html=render_illustration(
            plan, draft.draft_id, wide, source, brand_handle_override or load_brand_config().handle, font_face_css(), accent
        ),
        design_notes=f"{plan['layout']}: {', '.join(plan['objects'])}. {notes}"[:600],
        aspect_ratio="16:9" if wide else "4:5",
    )


def _demo_spec(topic: CuratedTopic) -> ChartDataSpec:
    """Placeholder for dry runs only. The footer says the figures are not real."""
    return ChartDataSpec(
        chart_type="horizontal_bar",
        headline=topic.title,
        subtitle="Demo chart: placeholder figures, %",
        labels=["Option A", "Option B", "Option C", "Option D"],
        datasets=[ChartDataset(label="Demo", values=[42, 31, 18, 9])],
        unit_suffix="%",
    )


def _repair_text(spec: ChartDataSpec, evidence: ChartEvidence, final: bool) -> List[str]:
    """Drop optional text with unsupported numbers; report the headline and subtitle."""
    if unsupported_numbers(f"{spec.big_number} {spec.big_number_label}", spec, evidence):
        spec.big_number = spec.big_number_label = ""
    if unsupported_numbers(spec.takeaway_note, spec, evidence):
        spec.takeaway_note = ""
    if spec.reference_value is not None and unsupported_numbers(
        f"{format_value(spec.reference_value, spec)} {spec.reference_label}", spec, evidence
    ):
        spec.reference_value, spec.reference_label = None, ""

    problems = []
    for name in ("headline", "subtitle"):
        bad = unsupported_numbers(getattr(spec, name), spec, evidence)
        if bad:
            problems.append(f"The {name} states {', '.join(bad)}, which is not in the evidence or the chart.")
    if problems and final:
        # The data itself is sound: fall back to a plain description of it.
        ds = spec.datasets[0]
        if "headline" in " ".join(problems):
            spec.headline = f"{ds.label if len(ds.values) > 8 else spec.labels[0]}: {format_value(ds.values[-1 if len(ds.values) > 8 else 0], spec)}"
        if "subtitle" in " ".join(problems):
            spec.subtitle = ds.label
        return []
    return problems


def _chart_prompt(topic: CuratedTopic, draft: GeneratedDraft, evidence: ChartEvidence, feedback: Sequence[str]) -> str:
    feedback_block = f"\nFIX THESE PROBLEMS FROM THE LAST VERSION:\n{json.dumps(list(feedback), ensure_ascii=False)}\n" if feedback else ""
    return f"""Design ONE chart for the post below. It is read on a PHONE in 3 seconds by people who are not specialists.
{today_line()}
Write all chart text in plain English.

Topic: {topic.title}
Post: {json.dumps(draft.tweets[:3], ensure_ascii=False)}
Chart idea (follow it only if the evidence supports it): {topic.visual_idea}

EVIDENCE. Nothing else exists. Each line starts with its [reference]:
{evidence.prompt_block()}
{feedback_block}
Data rules (a program checks them and refuses the chart):
- Copy values from the evidence and give the reference of each one in `point_refs`. Never estimate, interpolate, compute or remember a value.
- Or draw an official series: put 1 to 3 references starting with FRED: or PRICE: in `series_refs`, choose `start_year`, and leave labels, datasets and point_refs empty. The program fills in the values. Series in one chart share one unit.
- All values share one measure, one unit, one period and one starting point. A fall since the peak and a rise over one year cannot share a chart. Neither can a total and one of its parts, or two dates, unless the chart shows one subject over time.
- Ranks are not values.
- The chart must prove what the post says. A related company's share price or market value proves nothing about a story on something else.
- If the chart idea has no data, look for another angle of the same story that the evidence does support.
- If no chart is honest, return "chart_type": "none". The post then gets an illustration, which is better than a chart that proves nothing.

Choose the shape:
- "line": change over time. Prefer series_refs.
- "bar": 2 to 8 things compared.
- "waffle": ONE percentage of a whole ("78% of shoppers"), drawn as 100 squares. Exactly one value.
- "doughnut": 2 to 5 shares that add up to 100% and are ALL in the evidence.

Text rules:
- Claim only what the evidence states. "Largest", "record" or a cause must be written there. A deal belongs to a total only if the evidence says so.
- headline (<= 65 chars): the takeaway as a plain sentence. subtitle (<= 90 chars): what is measured, unit, period.
- labels: <= 22 chars, everyday words ("Apple", not "AAPL").
- big_number (<= 8 chars) and big_number_label (<= 6 words): only for a gap or ratio the bars do not already print, such as "23x". Otherwise empty.
- takeaway_note (<= 90 chars): one "so what" that adds something to the headline. Otherwise empty.
- callout_index: position of the value the post is about.
- For large money use unit_suffix "K", "M", "B" or "T" and scale the values to match.

Return strictly valid JSON:
{{
  "chart_type": "line | bar | waffle | doughnut | none",
  "headline": "", "subtitle": "",
  "labels": ["Label 1", "Label 2"],
  "datasets": [{{"label": "What is measured", "values": [12.4, 28.9]}}],
  "point_refs": ["S1", "S2"],
  "series_refs": [], "start_year": null,
  "unit_prefix": "", "unit_suffix": "%",
  "reference_value": null, "reference_label": "",
  "callout_index": null,
  "takeaway_note": "", "big_number": "", "big_number_label": "",
  "design_notes": "One sentence: which claim of the post this chart proves"
}}
"""


def generate_visual_asset(
    draft: GeneratedDraft,
    topic: CuratedTopic,
    settings: Settings,
    llm_client: Optional[GeminiClient] = None,
    market_snapshots: Optional[Dict[str, Dict[str, Any]]] = None,
    source_posts: Sequence[RawPost] = (),
    evidence: Optional[ChartEvidence] = None,
    visual_feedback: Optional[List[str]] = None,
    visual_style: VisualStyle | str = "auto",
    accent_override: Optional[str] = None,
    brand_handle_override: Optional[str] = None,
    illustration_only: bool = False,
    dry_run: bool = False,
) -> VisualAsset:
    """Draw a chart whose every value is sourced, or an illustration when there is none to draw.

    Args:
        evidence: Reuse the evidence of an earlier version (revision rounds) instead of fetching again.
        illustration_only: Skip the chart, which an earlier version already ruled out.
        visual_feedback: Fixes requested by the reviewer for the next version.
    """
    aspect = "16:9" if draft.format_type in LONG_FORMATS else "4:5"
    theme_name = normalize_theme_name(str(visual_style)) or "datawrapper_clean"

    if dry_run:
        spec = _demo_spec(topic)
        spec.theme, spec.aspect_ratio = theme_name, aspect  # type: ignore[assignment]
        return _build_asset(spec, draft, "demo data, not real figures", "Dry run.", accent_override, brand_handle_override)

    client = llm_client or GeminiClient(api_key=settings.gemini_api_key or "", model=settings.gemini_model)

    def illustrate(notes: str, remarks: Sequence[str] = ()) -> VisualAsset:
        return _illustrate(topic, draft, client, brand_handle_override, accent_override, notes, remarks)

    if topic.visual_type == "illustration" or illustration_only:
        return illustrate("This subject is not a chart.", visual_feedback or ())

    if evidence is None:
        evidence = collect_chart_evidence(topic, source_posts, market_snapshots)
    if not evidence:
        return illustrate("The sources contain no figure.")

    system_prompt = load_prompts_config().get("visual_system", "You are a data journalist who draws honest charts.")
    guidelines = load_design_skill_guidelines()
    if guidelines:
        system_prompt = f"{system_prompt}\n\n{guidelines[:1800]}"

    post_text = " ".join([topic.title, draft.hook, *draft.tweets])
    feedback = list(visual_feedback or [])
    problems: List[str] = []
    for attempt in range(1, MAX_ATTEMPTS + 1):
        try:
            payload = client.complete_json(
                system_prompt=system_prompt,
                user_prompt=_chart_prompt(topic, draft, evidence, feedback),
                max_tokens=2048,
                temperature=0.2,
            )
        except Exception as exc:
            return illustrate(f"Gemini failed on the chart: {exc}")
        try:
            payload = {k: v for k, v in payload.items() if v is not None}
            design_notes = str(payload.pop("design_notes", ""))
            spec = ChartDataSpec.model_validate(
                {"headline": topic.title, "subtitle": "", **payload, "theme": theme_name, "aspect_ratio": aspect}
            )
            problems = check_spec(spec, evidence, post_text)
        except (ValueError, TypeError) as exc:
            problems = [f"Invalid JSON: {str(exc)[:300]}"]
        if not problems:
            problems = _repair_text(spec, evidence, final=attempt == MAX_ATTEMPTS)
        if not problems:
            try:
                problems = review_chart(spec, evidence, client)
            except Exception as exc:
                return illustrate(f"The chart could not be checked: {exc}")
        if not problems:
            return _build_asset(
                spec, draft, sources_for(spec, evidence), design_notes, accent_override, brand_handle_override
            )
        logger.info("Chart attempt %d refused for '%s': %s", attempt, topic.title, problems)
        feedback = list(visual_feedback or []) + problems
    return illustrate("No honest chart: " + " ".join(problems))
