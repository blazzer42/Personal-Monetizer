"""Human-authentic data chart generator powered by Apache ECharts (SVG).

Designed to look like charts actually made by human analysts and data journalists
(Datawrapper, Our World in Data, Apollo Daily Spark / Matplotlib, Substack essays):
- ZERO top banner bar, ZERO colored masthead rectangle, ZERO KPI dashboard boxes.
- Clean whitespace, square bar edges, direct labels, restrained single-accent color,
  and subtle analyst callout annotations.
"""

from __future__ import annotations

import html
import json
from typing import Any, Dict, List, Optional, Tuple

from jinja2 import Environment, FileSystemLoader

from src.processors.llm_client import GeminiClient
from src.processors.models import (
    ChartDataSpec,
    ChartDataset,
    CuratedTopic,
    GeneratedDraft,
    VisualAsset,
    VisualStyle,
)
from src.utils.config import (
    CONFIG_DIR,
    Settings,
    load_brand_config,
    load_prompts_config,
    load_visual_defaults,
)
from src.utils.logger import get_logger
from src.utils.skill_loader import load_design_skill_guidelines

logger = get_logger(__name__)

TEMPLATES_DIR = CONFIG_DIR / "templates"
ECHARTS_BUNDLE_PATH = TEMPLATES_DIR / "vendor" / "echarts.min.js"

EDITORIAL_THEMES: Dict[str, Dict[str, Any]] = {
    "datawrapper_clean": {
        "name": "datawrapper_clean",
        "canvas_bg": "#FFFFFF",
        "panel_bg": "#F8FAFC",
        "ink": "#18181B",
        "muted": "#52525B",
        "rule_color": "#E4E4E7",
        "grid_color": "#ECEEF2",
        "accent": "#1D4ED8",
        "headline_font": "-apple-system, BlinkMacSystemFont, 'Inter', 'Helvetica Neue', Arial, sans-serif",
        "body_font": "-apple-system, BlinkMacSystemFont, 'Inter', 'Helvetica Neue', Arial, sans-serif",
        "mono_font": "'SFMono-Regular', ui-monospace, Menlo, Consolas, monospace",
        "palette": ["#1D4ED8", "#DC2626", "#0F766E", "#D97706", "#475569", "#94A3B8"],
        "muted_bar": "#CBD5E1",
        "highlight_bar": "#1D4ED8",
        "secondary_bar": "#DC2626",
        "ref_line": "#71717A",
        "plot_frame": False,
        "bar_radius": 0,
    },
    "analyst_note": {
        "name": "analyst_note",
        "canvas_bg": "#FBFBFC",
        "panel_bg": "#F3F4F6",
        "ink": "#0F172A",
        "muted": "#475569",
        "rule_color": "#CBD5E1",
        "grid_color": "#E2E8F0",
        "accent": "#0369A1",
        "headline_font": "'Helvetica Neue', -apple-system, BlinkMacSystemFont, Arial, sans-serif",
        "body_font": "'Helvetica Neue', -apple-system, BlinkMacSystemFont, Arial, sans-serif",
        "mono_font": "'SFMono-Regular', ui-monospace, Menlo, Consolas, monospace",
        "palette": ["#0369A1", "#B91C1C", "#334155", "#0D9488", "#CA8A04", "#64748B"],
        "muted_bar": "#94A3B8",
        "highlight_bar": "#0369A1",
        "secondary_bar": "#B91C1C",
        "ref_line": "#B91C1C",
        "plot_frame": True,
        "bar_radius": 0,
    },
    "ink_paper": {
        "name": "ink_paper",
        "canvas_bg": "#FAF8F3",
        "panel_bg": "#F2EEE5",
        "ink": "#1C1917",
        "muted": "#57534E",
        "rule_color": "#DFD9CE",
        "grid_color": "#E8E2D7",
        "accent": "#115E59",
        "headline_font": "Georgia, 'Iowan Old Style', Charter, 'Times New Roman', serif",
        "body_font": "-apple-system, BlinkMacSystemFont, 'Inter', 'Helvetica Neue', Arial, sans-serif",
        "mono_font": "'SFMono-Regular', ui-monospace, Menlo, Consolas, monospace",
        "palette": ["#115E59", "#C2410C", "#334155", "#A16207", "#6B7280", "#A8A29E"],
        "muted_bar": "#D1CBC0",
        "highlight_bar": "#115E59",
        "secondary_bar": "#C2410C",
        "ref_line": "#C2410C",
        "plot_frame": False,
        "bar_radius": 0,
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




def _truncate_clean(text: str, max_chars: int) -> str:
    """Truncate text cleanly on a word boundary with an ellipsis."""
    cleaned = " ".join(text.split())
    if len(cleaned) <= max_chars:
        return cleaned
    clipped = cleaned[: max_chars - 1].rsplit(" ", 1)[0].rstrip(" ,;:-")
    return f"{clipped}…"


def _load_echarts_bundle() -> str:
    """Load the vendored Apache ECharts v5.6 bundle for 100% offline vector rendering."""
    if ECHARTS_BUNDLE_PATH.is_file():
        return ECHARTS_BUNDLE_PATH.read_text(encoding="utf-8")
    logger.warning("ECharts bundle missing at %s; falling back to clean note layout.", ECHARTS_BUNDLE_PATH)
    return ""


def normalize_theme_name(style: Optional[str]) -> Optional[str]:
    """Map current or legacy theme names to ``datawrapper_clean``, ``analyst_note``, or ``ink_paper``."""
    if not style:
        return None
    return _LEGACY_THEME_MAP.get(style.strip().lower())


def resolve_editorial_theme(
    requested_style: VisualStyle | str = "auto",
    topic: Optional[CuratedTopic] = None,
    accent_override: Optional[str] = None,
) -> Dict[str, Any]:
    """Resolve ``auto`` across 3 genuinely distinct human chart styles."""
    mapped = normalize_theme_name(str(requested_style))
    if mapped and str(requested_style).strip().lower() != "auto":
        base = dict(EDITORIAL_THEMES[mapped])
    else:
        # One recognisable house look on every chart (consistency builds recognition in the feed).
        base = dict(EDITORIAL_THEMES["datawrapper_clean"])

    if accent_override:
        base["accent"] = accent_override
        base["highlight_bar"] = accent_override
        base["palette"] = [accent_override] + list(base["palette"][1:])
    return base


def dimensions_for_spec(spec: Optional[ChartDataSpec]) -> Tuple[int, int]:
    """Return ``(width, height)``: 16:9 by default, 4:5 portrait for single posts and long rankings.

    Portrait charts take more height in the X feed (more dwell time) and leave room
    for bigger type, which matters because most people see the chart ~360px wide.
    """
    if spec is None:
        defaults = load_visual_defaults()
        return defaults.width, defaults.height
    if spec.aspect_ratio == "4:5" or (
        spec.chart_type == "horizontal_bar" and len(spec.labels) >= 7
    ):
        return 1080, 1350
    return 1200, 675


# Type scale tuned for phone reading: a 1200px chart is shown ~360px wide in the X feed,
# so 20px on the canvas is ~6px on screen. Nothing important goes below 18px.
_TYPE = {
    "wide": {"headline": 46, "subtitle": 23, "axis": 20, "value_axis": 18, "data": 24, "big": 76, "big_label": 19, "note": 19, "legend": 20},
    "tall": {"headline": 56, "subtitle": 26, "axis": 24, "value_axis": 20, "data": 28, "big": 104, "big_label": 22, "note": 22, "legend": 22},
}


def wrap_visual_html(
    body_html: str,
    title: str,
    source_attribution: str,
    theme_name: str = "datawrapper_clean",
    width: Optional[int] = None,
    height: Optional[int] = None,
    accent_override: Optional[str] = None,
    brand_handle_override: Optional[str] = None,
    include_echarts: bool = True,
    series_tag: str = "",
    **_legacy_kwargs: Any,
) -> str:
    """Wrap a chart fragment in ``visual_wrapper.html`` (source + series tag + handle footer)."""
    brand = load_brand_config()
    visual_cfg = load_visual_defaults()
    theme = resolve_editorial_theme(theme_name, accent_override=accent_override)

    env = Environment(loader=FileSystemLoader(str(TEMPLATES_DIR)), autoescape=False)
    template = env.get_template("visual_wrapper.html")
    return template.render(
        title=html.escape(title),
        width=width or visual_cfg.width,
        height=height or visual_cfg.height,
        theme=theme,
        # Source names come from scraped feeds: escape them (autoescape is off for the body).
        source_attribution=html.escape(_truncate_clean(source_attribution, 90)),
        brand_handle=html.escape(brand_handle_override or brand.handle),
        series_tag=html.escape(series_tag),
        echarts_inline=_load_echarts_bundle() if include_echarts else "",
        body_html=body_html,
    )


def render_chart_spec_fragment(
    spec: ChartDataSpec,
    key_facts: Optional[List[str]] = None,
    accent_override: Optional[str] = None,
) -> str:
    """Render the chart body: big headline, optional giant number, chart filling the canvas."""
    theme = resolve_editorial_theme(spec.theme, accent_override=accent_override)
    _, canvas_height = dimensions_for_spec(spec)
    is_tall = canvas_height >= 1200
    t = _TYPE["tall" if is_tall else "wide"]

    safe_headline = html.escape(_truncate_clean(spec.headline, 70 if not is_tall else 80))
    safe_subtitle = html.escape(_truncate_clean(spec.subtitle, 110))
    big_number = html.escape(_truncate_clean(spec.big_number, 9)) if spec.big_number else ""
    big_label = html.escape(_truncate_clean(spec.big_number_label, 42)) if spec.big_number_label else ""

    has_chart_data = (
        spec.chart_type != "editorial_cards"
        and len(spec.labels) >= 2
        and len(spec.datasets) >= 1
        and all(len(ds.values) == len(spec.labels) for ds in spec.datasets)
        and bool(_load_echarts_bundle())
    )

    if not has_chart_data:
        facts = [html.escape(_truncate_clean(f, 150)) for f in (key_facts or [spec.subtitle])[:3]]
        rows = []
        for idx, fact in enumerate(facts):
            num_color = theme["accent"] if idx == 0 else theme["muted"]
            rows.append(
                f"""
                <div style="display:flex; gap:24px; align-items:flex-start; padding:22px 0;
                            border-bottom:2px solid {theme['rule_color']};">
                  <span style="font-size:{t['data'] + 8}px; font-weight:800; color:{num_color};
                               min-width:44px; line-height:1.1;">{idx + 1}</span>
                  <div style="font-size:{t['subtitle'] + 6}px; line-height:1.35; color:{theme['ink']}; font-weight:550;">
                    {fact}
                  </div>
                </div>
                """
            )
        main_panel = (
            '<div style="flex:1; display:flex; flex-direction:column; justify-content:center; '
            f'margin-top:12px;">{"".join(rows)}</div>'
        )
    else:
        option = _build_echarts_option(spec, theme, is_tall=is_tall)
        note_html = ""
        if spec.takeaway_note:
            note_html = (
                f'<div id="chartNote" style="margin-top:6px; font-size:{t["note"]}px; line-height:1.3; color:{theme["ink"]}; '
                f'font-weight:500;"><span style="color:{theme["accent"]}; font-weight:800;">→</span> '
                f'{html.escape(_truncate_clean(spec.takeaway_note, 110))}</div>'
            )
        main_panel = f"""
        <div style="flex:1; min-height:0; display:flex; flex-direction:column; margin-top:14px;">
          <div id="editorialChart" style="flex:1; min-height:0; width:100%; overflow:hidden;"></div>
          {note_html}
        </div>
        <script>
          // Run after the footer exists, otherwise the plot is sized ~50px too tall and gets clipped.
          document.addEventListener('DOMContentLoaded', function() {{
            const el = document.getElementById('editorialChart');
            // Size the plot to exactly the space left above the note/footer, so it fills the canvas.
            const content = el.closest('.sheet-content') || document.body;
            const note = document.getElementById('chartNote');
            const avail = content.getBoundingClientRect().bottom - el.getBoundingClientRect().top
              - (note ? note.getBoundingClientRect().height + 8 : 0);
            el.style.height = Math.max(200, Math.floor(avail)) + 'px';
            el.style.flex = 'none';
            const chart = echarts.init(el, null, {{ renderer: 'svg', width: el.clientWidth, height: el.clientHeight }});
            const option = {json.dumps(option)};
            const prefix = {json.dumps(spec.unit_prefix)};
            const suffix = {json.dumps(spec.unit_suffix)};
            const nf = (v) => {{
              const n = Number(v);
              if (!isFinite(n)) return String(v);
              const a = Math.abs(n);
              const digits = a >= 100 ? 0 : (a >= 10 ? 1 : 2);
              return n.toLocaleString('en-US', {{ maximumFractionDigits: digits }});
            }};
            const fmtVal = (val) => prefix + nf(val) + suffix;
            if (option.series) {{
              option.series.forEach(s => {{
                if (s.label && s.label.show) {{
                  s.label.formatter = (p) => s.type === 'pie' ? p.name + '\\n' + fmtVal(p.value) : fmtVal(p.value);
                }}
                if (s.endLabel && s.endLabel.show) {{
                  s.endLabel.formatter = (p) => fmtVal(p.value);
                }}
              }});
            }}
            ['xAxis', 'yAxis'].forEach(k => {{
              if (option[k] && option[k].type === 'value') option[k].axisLabel.formatter = (v) => fmtVal(v);
            }});
            chart.setOption(option);
          }});
        </script>
        """

    big_html = ""
    if big_number:
        big_html = f"""
        <div style="flex-shrink:0; text-align:right; max-width:{'38%' if not is_tall else '42%'};">
          <div style="font-size:{t['big']}px; line-height:0.95; font-weight:800; letter-spacing:-0.03em;
                      color:{theme['accent']};">{big_number}</div>
          {f'<div style="margin-top:6px; font-size:{t["big_label"]}px; line-height:1.2; color:{theme["muted"]}; font-weight:600;">{big_label}</div>' if big_label else ''}
        </div>"""

    header_dir = "column" if (is_tall and big_number) else "row"
    return f"""
    <div style="display:flex; flex-direction:column; flex:1; min-height:0;">
      <div style="display:flex; flex-direction:{header_dir}; gap:{'14px' if header_dir == 'column' else '28px'};
                  align-items:{'flex-start' if header_dir == 'column' else 'flex-end'}; justify-content:space-between;">
        <div style="min-width:0;">
          <h1 style="font-family:{theme['headline_font']}; font-size:{t['headline']}px; line-height:1.08; font-weight:800;
                     letter-spacing:-0.025em; color:{theme['ink']}; margin-bottom:10px;">{safe_headline}</h1>
          <p style="font-size:{t['subtitle']}px; line-height:1.3; color:{theme['muted']}; font-weight:500;">{safe_subtitle}</p>
        </div>
        {big_html.replace('text-align:right', 'text-align:left') if header_dir == 'column' else big_html}
      </div>
      {main_panel}
    </div>
    """


def _build_echarts_option(
    spec: ChartDataSpec,
    theme: Dict[str, Any],
    is_tall: bool = False,
) -> Dict[str, Any]:
    """Translate ``ChartDataSpec`` into a bold, phone-readable ECharts option.

    Rules: thick marks, direct value labels (no reading off the axis), one accent
    colour for the focal value and grey for the rest, 3 faint gridlines at most,
    and a plot that fills the canvas.
    """
    t = _TYPE["tall" if is_tall else "wide"]
    palette = theme["palette"]
    is_horiz = spec.chart_type == "horizontal_bar"
    is_line = spec.chart_type in {"line", "area"}
    is_donut = spec.chart_type == "doughnut"
    muted_bar = "#A1A1AA"

    mark_line = None
    if spec.reference_value is not None and not is_donut:
        axis_key = "xAxis" if is_horiz else "yAxis"
        ref_text = spec.reference_label or f"{spec.unit_prefix}{spec.reference_value}{spec.unit_suffix}"
        mark_line = {
            "silent": True,
            "symbol": ["none", "none"],
            "z": 1,
            "lineStyle": {"color": theme["ref_line"], "type": "dashed", "width": 2.5},
            "label": {
                "formatter": _truncate_clean(ref_text, 28),
                "color": theme["ref_line"],
                "backgroundColor": theme["canvas_bg"],
                "padding": [3, 8],
                "fontWeight": 700,
                "fontSize": t["value_axis"],
                "position": "insideEndTop" if not is_horiz else "end",
            },
            "data": [{axis_key: spec.reference_value}],
        }

    mark_point = None
    if spec.callout_text and not is_donut and not is_horiz and spec.datasets and len(spec.labels) >= 2:
        vals = spec.datasets[0].values
        idx = spec.callout_index if spec.callout_index is not None else vals.index(max(vals))
        idx = max(0, min(idx, len(vals) - 1))
        mark_point = {
            "symbol": "circle",
            "symbolSize": 14,
            "itemStyle": {"color": theme["secondary_bar"], "borderColor": theme["canvas_bg"], "borderWidth": 3},
            "label": {
                "show": True,
                "formatter": _truncate_clean(spec.callout_text, 30),
                "position": "top",
                "align": "right" if idx >= len(vals) - 2 else ("left" if idx <= 1 else "center"),
                "distance": 34,
                "color": "#FFFFFF",
                "backgroundColor": theme["secondary_bar"],
                "borderRadius": 6,
                "padding": [6, 12],
                "fontSize": t["value_axis"],
                "fontWeight": 700,
            },
            "data": [{"coord": [spec.labels[idx], vals[idx]]}],
        }

    if is_donut:
        ds = spec.datasets[0]
        pie_data = [
            {"name": lbl, "value": val, "itemStyle": {"color": palette[i % len(palette)]}}
            for i, (lbl, val) in enumerate(zip(spec.labels, ds.values))
        ]
        return {
            "animation": False,
            "series": [{
                "type": "pie",
                "radius": ["44%", "80%"],
                "center": ["50%", "52%"],
                "avoidLabelOverlap": True,
                "itemStyle": {"borderColor": theme["canvas_bg"], "borderWidth": 4},
                "label": {"show": True, "color": theme["ink"], "fontSize": t["axis"], "fontWeight": 700, "lineHeight": t["axis"] + 6},
                "labelLine": {"length": 18, "length2": 16, "lineStyle": {"color": theme["muted"], "width": 2}},
                "data": pie_data,
            }],
        }

    if is_horiz and len(spec.datasets) == 1 and spec.callout_index is None:
        # Rankings read top-down: largest first.
        pairs = sorted(zip(spec.labels, spec.datasets[0].values), key=lambda p: p[1], reverse=True)
        spec = spec.model_copy(deep=True)
        spec.labels = [p[0] for p in pairs]
        spec.datasets[0].values = [p[1] for p in pairs]

    series: List[Dict[str, Any]] = []
    n_points = len(spec.labels)
    for ds_idx, ds in enumerate(spec.datasets[:3]):
        color = palette[ds_idx % len(palette)] if len(spec.datasets) > 1 else theme["accent"]
        if is_line:
            s: Dict[str, Any] = {
                "name": ds.label,
                "type": "line",
                "data": ds.values,
                "smooth": False,
                "symbol": "circle",
                "symbolSize": 12 if n_points <= 12 else 0,
                "showSymbol": n_points <= 12,
                "lineStyle": {"width": 5, "color": color},
                "itemStyle": {"color": color, "borderColor": theme["canvas_bg"], "borderWidth": 2.5},
                # Label the last point big (the "where are we now" number), plus all points when few.
                "endLabel": {"show": True, "color": color, "fontSize": t["data"], "fontWeight": 800, "distance": 10},
                "label": {
                    "show": n_points <= 6,
                    "position": "top",
                    "distance": 12,
                    "color": theme["ink"],
                    "fontWeight": 700,
                    "fontSize": t["data"] - 4,
                },
            }
            if spec.chart_type == "area" or len(spec.datasets) == 1:
                s["areaStyle"] = {"color": color, "opacity": 0.12}
            if ds_idx == 0 and mark_line:
                s["markLine"] = mark_line
            if ds_idx == 0 and mark_point:
                s["markPoint"] = mark_point
            series.append(s)
        else:
            bar_data: List[Any] = ds.values
            if len(spec.datasets) == 1 and len(ds.values) >= 2:
                # One focal bar in the accent colour, the rest grey: the eye lands on the point.
                focal = spec.callout_index if spec.callout_index is not None else ds.values.index(max(ds.values))
                bar_data = [
                    {"value": val, "itemStyle": {"color": theme["highlight_bar"] if idx == focal else muted_bar}}
                    for idx, val in enumerate(ds.values)
                ]
            s = {
                "name": ds.label,
                "type": "bar",
                "data": bar_data,
                "barCategoryGap": "22%" if is_horiz else "26%",
                "barMaxWidth": (180 if is_tall else 110) if is_horiz else 150,
                "itemStyle": {"color": color, "borderRadius": [0, 6, 6, 0] if is_horiz else [6, 6, 0, 0]},
                "label": {
                    "show": True,
                    "position": "right" if is_horiz else "top",
                    "distance": 10,
                    "color": theme["ink"],
                    "fontWeight": 800,
                    "fontSize": t["data"],
                },
            }
            if ds_idx == 0 and mark_line:
                s["markLine"] = mark_line
            if ds_idx == 0 and mark_point:
                s["markPoint"] = mark_point
            series.append(s)

    cat_axis = {
        "type": "category",
        "data": spec.labels,
        "inverse": is_horiz,
        "axisLine": {"show": not is_horiz, "lineStyle": {"color": theme["ink"], "width": 2}},
        "axisTick": {"show": False},
        "axisLabel": {
            "color": theme["ink"],
            "fontSize": t["axis"],
            "fontWeight": 600,
            "margin": 14,
            "interval": 0 if (is_horiz or n_points <= 8) else "auto",
            "width": 260 if is_horiz else max(90, int(1000 / max(1, n_points))),
            "overflow": "break",
            "lineHeight": t["axis"] + 4,
        },
    }
    val_axis = {
        "type": "value",
        "splitNumber": 3,
        "axisLine": {"show": False},
        "axisTick": {"show": False},
        "splitLine": {"lineStyle": {"color": theme["grid_color"], "width": 1.5}},
        # Bars carry their own value labels: hide the redundant value axis there.
        "axisLabel": {"show": is_line, "color": theme["muted"], "fontSize": t["value_axis"], "fontWeight": 500},
    }
    if not is_line:
        val_axis["splitLine"] = {"show": False}

    multi = len(spec.datasets) > 1
    return {
        "animation": False,
        "legend": {
            "show": multi,
            "top": 0,
            "left": 0,
            "icon": "roundRect",
            "itemWidth": 22,
            "itemHeight": 14,
            "itemGap": 24,
            "textStyle": {"color": theme["ink"], "fontSize": t["legend"], "fontWeight": 600},
        },
        "grid": {
            "top": (60 if mark_point else 44) if (multi or mark_point) else (40 if not is_horiz else 6),
            "left": 4,
            "right": (110 if is_line else (120 if is_horiz else 8)) if not mark_line or is_horiz else 150,
            "bottom": 4,
            "containLabel": True,
        },
        "xAxis": val_axis if is_horiz else cat_axis,
        "yAxis": cat_axis if is_horiz else val_axis,
        "series": series,
    }


SERIES_BY_FORMAT = {
    "single_post": "The Daily Chart",
    "thread": "Money Explained",
    "x_article": "Money Explained",
    "substack_article": "The Sunday Lab",
    "article": "The Sunday Lab",
}


def series_tag_for(format_type: str) -> str:
    """Recurring series name printed on the chart (recognisable formats grow followers)."""
    try:
        from src.utils.config import load_strategy_config

        custom = load_strategy_config().get("series", {})
    except Exception:  # config is optional
        custom = {}
    return str(custom.get(format_type) or SERIES_BY_FORMAT.get(format_type, ""))


def build_fallback_chart_spec(
    topic: CuratedTopic,
    market_snapshots: Optional[Dict[str, Dict[str, Any]]] = None,
    visual_style: VisualStyle | str = "auto",
) -> ChartDataSpec:
    """Build a crisp human-style Apache ECharts data spec for dry-run / fallback rendering."""
    theme = resolve_editorial_theme(visual_style, topic)
    theme_key = theme["name"]

    if market_snapshots and len(market_snapshots) >= 2:
        labels = list(market_snapshots.keys())[:5]
        returns = [
            round(float(market_snapshots[sym].get("ytd_return_pct", 0.0)), 1)
            for sym in labels
        ]
        return ChartDataSpec(
            chart_type="bar",
            theme=theme_key,
            aspect_ratio="16:9",
            headline=_truncate_clean(topic.title, 80),
            subtitle="Year-to-date stock return of referenced companies, %",
            labels=labels,
            datasets=[ChartDataset(label="YTD Return (%)", values=returns)],
            unit_suffix="%",
            takeaway_note="Figures verified via Yahoo Finance (yfinance).",
        )

    if "Concentration" in topic.title or "S&P 500" in topic.title:
        return ChartDataSpec(
            chart_type="bar",
            theme=theme_key,
            aspect_ratio="16:9",
            headline="Top 10 stocks now make up 35% of the S&P 500, above the 2000 peak",
            subtitle="Share of S&P 500 index market cap vs share of index net income (%)",
            labels=["2000 Peak (Weight)", "Today (Index Weight)", "Today (Net Income)"],
            datasets=[ChartDataset(label="Share of S&P 500 (%)", values=[27.0, 35.0, 25.0])],
            unit_suffix="%",
            reference_value=27.0,
            reference_label="2000 peak: 27%",
            takeaway_note="Index concentration is higher than in 2000, but profit share is far stronger.",
            big_number="35%",
            big_number_label="of the S&P 500 is just 10 stocks",
        )

    return ChartDataSpec(
        chart_type="horizontal_bar",
        theme=theme_key,
        aspect_ratio="16:9",
        headline=_truncate_clean(topic.title, 80),
        subtitle="Headline buyback yield vs net shareholder yield after stock-based dilution (%)",
        labels=["Dividend Yield", "Gross Buyback", "Net Buyback (Post-SBC)"],
        datasets=[ChartDataset(label="Annual Yield (%)", values=[2.1, 5.2, 3.8])],
        unit_suffix="%",
        takeaway_note="Headline buybacks often mask stock-based compensation dilution.",
        big_number="-1.4 pts",
        big_number_label="lost to stock-based pay",
    )


def generate_visual_asset(
    draft: GeneratedDraft,
    topic: CuratedTopic,
    settings: Settings,
    llm_client: Optional[GeminiClient] = None,
    market_snapshots: Optional[Dict[str, Dict[str, Any]]] = None,
    visual_feedback: Optional[List[str]] = None,
    visual_style: VisualStyle | str = "auto",
    accent_override: Optional[str] = None,
    brand_handle_override: Optional[str] = None,
    dry_run: bool = False,
) -> VisualAsset:
    """Generate a human-authentic Apache ECharts SVG graphic (zero top bar, zero AI template look)."""
    source_parts = list(topic.source_names)
    if market_snapshots:
        source_parts.append("Yahoo Finance")
    source_attribution = ", ".join(dict.fromkeys(source_parts)) or "Public Market & Research Data"
    resolved_theme = resolve_editorial_theme(visual_style, topic, accent_override=accent_override)["name"]

    if dry_run:
        spec = build_fallback_chart_spec(
            topic,
            market_snapshots=market_snapshots,
            visual_style=resolved_theme,
        )
        if draft.format_type == "single_post":
            spec.aspect_ratio = "4:5"
        width, height = dimensions_for_spec(spec)
        fragment = render_chart_spec_fragment(
            spec,
            key_facts=topic.key_facts,
            accent_override=accent_override,
        )
        full_html = wrap_visual_html(
            body_html=fragment,
            title=spec.headline,
            source_attribution=source_attribution,
            theme_name=spec.theme,
            width=width,
            height=height,
            accent_override=accent_override,
            brand_handle_override=brand_handle_override,
            include_echarts=True,
            series_tag=series_tag_for(draft.format_type),
        )
        return VisualAsset(
            title=spec.headline,
            subtitle=spec.subtitle,
            visual_type=spec.chart_type,
            source_attribution=source_attribution,
            chart_spec=spec,
            html_fragment=fragment,
            full_html=full_html,
            design_notes=f"Human-style Apache ECharts ({spec.theme}, {width}x{height}) graphic (dry-run).",
        )

    client = llm_client or GeminiClient(
        api_key=settings.gemini_api_key or "",
        model=settings.gemini_model,
    )
    prompts = load_prompts_config()
    design_guidelines = load_design_skill_guidelines()

    system_prompt = prompts.get("visual_system", "You are a human data journalist creating Datawrapper/Matplotlib charts.")
    if design_guidelines:
        system_prompt = f"{system_prompt}\n\n{design_guidelines[:1800]}"

    feedback_block = ""
    if visual_feedback:
        feedback_block = (
            "\nCRITICAL VISUAL REVISION REQUESTED BY 10/10 QUALITY AGENT:\n"
            + json.dumps(visual_feedback, ensure_ascii=False)
            + "\n"
        )

    user_prompt = f"""Create a clean, unmistakably HUMAN-made data chart (like Datawrapper, Our World in Data, or Apollo Daily Spark).
Style: "{resolved_theme}" (datawrapper_clean = pure white open chart | analyst_note = framed matplotlib/Apollo research desk plot | ink_paper = warm minimal book/Substack paper).
ZERO top header bars, ZERO KPI dashboard boxes, ZERO marketing badges, ZERO AI clichés.
Write ALL chart text in crisp plain ENGLISH matching the post.

Topic: {topic.title}
Angle: {topic.angle}
Visual idea: {topic.visual_idea}
Paired Hook: {draft.hook}

Verified facts:
{json.dumps(topic.key_facts, ensure_ascii=False)}

Live yfinance data:
{json.dumps(market_snapshots or {}, ensure_ascii=False)}
{feedback_block}

Rules:
- ONLY plot verified numbers from the facts or yfinance data above.
- The chart is read on a PHONE in 3 seconds by non-experts: one message, zero thinking required.
- Title (<= 60 chars): the takeaway as a plain sentence, not a topic ("10 stocks now own a third of the S&P 500", not "S&P 500 concentration").
- Subtitle (<= 90 chars): exact metric, unit and period.
- `big_number`: the single most striking number of the story (<= 8 chars, e.g. "35%", "$3.1T", "7x"), and `big_number_label` (<= 6 words) saying what it means. Leave both empty only if no number stands out.
- Keep category labels SHORT (<= 18 chars; use "Apple", "2000", "Today"). Max 8 bars or 3 lines.
- Pick the cleanest honest encoding:
  * "bar" for <= 7 categories (16:9)
  * "horizontal_bar" for rankings or long labels (use "4:5" if >= 7 rows)
  * "line" or "area" for chronological series (>= 3 time points, 16:9)
  * "doughnut" ONLY for part-to-whole shares summing to ~100% (<= 5 slices)
  * "editorial_cards" ONLY if fewer than 2 verified numbers exist.
- Optional `reference_value` & `reference_label`: add a dashed benchmark line only when a verified benchmark exists.
- Optional `callout_text` (<= 24 chars) & `callout_index`: short human analyst note highlighting one surprising inflection point on a line/bar chart (leave empty if obvious).

Return strictly valid JSON:
{{
  "chart_type": "bar | horizontal_bar | line | area | doughnut | editorial_cards",
  "theme": "{resolved_theme}",
  "aspect_ratio": "16:9 | 4:5",
  "headline": "Plain, human insight headline (<= 78 chars)",
  "subtitle": "Exact metric and units (e.g. Annual GDP growth, %)",
  "labels": ["Label 1", "Label 2"],
  "datasets": [
    {{"label": "Series Name", "values": [12.4, 28.9]}}
  ],
  "unit_prefix": "",
  "unit_suffix": "%",
  "reference_value": null,
  "reference_label": "",
  "callout_text": "",
  "callout_index": null,
  "takeaway_note": "Optional 1-line plain-English 'so what' (<= 90 chars)",
  "big_number": "35%",
  "big_number_label": "of the index in 10 stocks",
  "design_notes": "1-sentence rationale on chart choice"
}}
"""

    try:
        payload = client.complete_json(
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            max_tokens=2048,
            temperature=0.3,
        )
        design_notes = str(payload.pop("design_notes", f"Human Apache ECharts ({resolved_theme})"))
        explicit = normalize_theme_name(str(visual_style))
        if str(visual_style).strip().lower() != "auto" and explicit:
            payload["theme"] = explicit
        elif normalize_theme_name(str(payload.get("theme"))) not in EDITORIAL_THEMES:
            payload["theme"] = resolved_theme
        spec = ChartDataSpec.model_validate(payload)
    except Exception as exc:
        logger.warning("Gemini ECharts spec failed (%s); using human-style fallback.", exc)
        spec = build_fallback_chart_spec(
            topic,
            market_snapshots=market_snapshots,
            visual_style=resolved_theme,
        )
        design_notes = f"Fallback human ECharts spec used due to: {exc}"

    if (spec.chart_type == "horizontal_bar" and len(spec.labels) >= 7) or draft.format_type == "single_post":
        # Single posts live on the chart alone: portrait takes more of the feed.
        spec.aspect_ratio = "4:5"

    width, height = dimensions_for_spec(spec)
    fragment = render_chart_spec_fragment(
        spec,
        key_facts=topic.key_facts,
        accent_override=accent_override,
    )
    full_html = wrap_visual_html(
        body_html=fragment,
        title=spec.headline,
        source_attribution=source_attribution,
        theme_name=spec.theme,
        width=width,
        height=height,
        accent_override=accent_override,
        brand_handle_override=brand_handle_override,
        include_echarts=True,
        series_tag=series_tag_for(draft.format_type),
    )
    return VisualAsset(
        title=spec.headline,
        subtitle=spec.subtitle,
        visual_type=spec.chart_type,
        source_attribution=source_attribution,
        chart_spec=spec,
        html_fragment=fragment,
        full_html=full_html,
        design_notes=design_notes,
    )
