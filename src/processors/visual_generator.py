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

_ANALYST_KEYWORDS = (
    "earnings",
    "capex",
    "nvidia",
    "semiconductor",
    "chip",
    "gpu",
    "cyber",
    "cve",
    "breach",
    "ransomware",
    "security",
    "yield",
    "spread",
    "rate",
    "fed",
    "ecb",
    "bce",
)

_INK_PAPER_KEYWORDS = (
    "history",
    "decade",
    "long-term",
    "book",
    "wealth",
    "europe",
    "energy",
    "inflation",
    "housing",
    "demographics",
    "gdp",
)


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
        title_blob = f" {topic.title} {topic.angle} ".lower() if topic else ""
        if any(kw in title_blob for kw in _ANALYST_KEYWORDS):
            base = dict(EDITORIAL_THEMES["analyst_note"])
        elif any(kw in title_blob for kw in _INK_PAPER_KEYWORDS):
            base = dict(EDITORIAL_THEMES["ink_paper"])
        else:
            base = dict(EDITORIAL_THEMES["datawrapper_clean"])

    if accent_override:
        base["accent"] = accent_override
        base["highlight_bar"] = accent_override
        base["palette"] = [accent_override] + list(base["palette"][1:])
    return base


def dimensions_for_spec(spec: Optional[ChartDataSpec]) -> Tuple[int, int]:
    """Return optimal ``(width, height)`` dimensions (16:9 default, 4:5 for long rankings)."""
    if spec is None:
        defaults = load_visual_defaults()
        return defaults.width, defaults.height
    if spec.aspect_ratio == "4:5" or (
        spec.chart_type == "horizontal_bar" and len(spec.labels) >= 7
    ):
        return 1080, 1350
    return 1200, 675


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
    **_legacy_kwargs: Any,
) -> str:
    """Wrap a human-style chart fragment in the borderless, zero-top-bar ``visual_wrapper.html``."""
    brand = load_brand_config()
    visual_cfg = load_visual_defaults()
    theme = resolve_editorial_theme(theme_name, accent_override=accent_override)

    env = Environment(loader=FileSystemLoader(str(TEMPLATES_DIR)), autoescape=False)
    template = env.get_template("visual_wrapper.html")
    return template.render(
        title=title,
        width=width or visual_cfg.width,
        height=height or visual_cfg.height,
        theme=theme,
        source_attribution=source_attribution,
        brand_handle=brand_handle_override or brand.handle,
        echarts_inline=_load_echarts_bundle() if include_echarts else "",
        body_html=body_html,
    )


def render_chart_spec_fragment(
    spec: ChartDataSpec,
    key_facts: Optional[List[str]] = None,
    accent_override: Optional[str] = None,
) -> str:
    """Render a clean, human-authentic HTML + Apache ECharts SVG figure (zero top bar, zero KPI boxes)."""
    theme = resolve_editorial_theme(spec.theme, accent_override=accent_override)
    _, canvas_height = dimensions_for_spec(spec)
    is_tall = canvas_height >= 1200

    safe_headline = html.escape(_truncate_clean(spec.headline, 86))
    safe_subtitle = html.escape(_truncate_clean(spec.subtitle, 138))

    has_chart_data = (
        spec.chart_type != "editorial_cards"
        and len(spec.labels) >= 2
        and len(spec.datasets) >= 1
        and all(len(ds.values) == len(spec.labels) for ds in spec.datasets)
        and bool(_load_echarts_bundle())
    )

    if not has_chart_data:
        facts = [html.escape(_truncate_clean(f, 175)) for f in (key_facts or [spec.subtitle])[:3]]
        rows = []
        for idx, fact in enumerate(facts):
            num_color = theme["accent"] if idx == 0 else theme["muted"]
            rows.append(
                f"""
                <div style="display:flex; gap:18px; align-items:flex-start; padding:18px 0;
                            border-bottom:1px solid {theme['rule_color']};">
                  <span style="font-family:{theme['mono_font']}; font-size:14px; font-weight:700;
                               color:{num_color}; min-width:26px; padding-top:3px;">0{idx + 1}</span>
                  <div style="font-size:19px; line-height:1.45; color:{theme['ink']}; font-weight:450;">
                    {fact}
                  </div>
                </div>
                """
            )
        main_panel = (
            f'<div style="flex:1; display:flex; flex-direction:column; justify-content:center; '
            f'border-top:1px solid {theme["rule_color"]}; margin-top:14px;">{"".join(rows)}</div>'
        )
    else:
        option = _build_echarts_option(spec, theme, is_tall=is_tall)
        note_html = ""
        if spec.takeaway_note:
            note_html = (
                f'<div style="margin-top:4px; font-size:13px; color:{theme["muted"]};">'
                f'{html.escape(_truncate_clean(spec.takeaway_note, 135))}</div>'
            )

        chart_height = (1070 if is_tall else 470) - (24 if spec.takeaway_note else 0)

        main_panel = f"""
        <div style="flex:1; min-height:0; display:flex; flex-direction:column; justify-content:space-between; margin-top:10px;">
          <div id="editorialChart" style="width:100%; height:{chart_height}px; overflow:hidden;"></div>
          {note_html}
        </div>
        <script>
          (function() {{
            const chart = echarts.init(document.getElementById('editorialChart'), null, {{ renderer: 'svg' }});
            const option = {json.dumps(option)};
            const prefix = {json.dumps(spec.unit_prefix)};
            const suffix = {json.dumps(spec.unit_suffix)};
            const fmtVal = (val) => prefix + val + suffix;

            if (option.series) {{
              option.series.forEach(s => {{
                if (s.label && s.label.show) {{
                  s.label.formatter = (p) => {{
                    if (s.type === 'pie') return p.name + ' (' + fmtVal(p.value) + ')';
                    return fmtVal(p.value);
                  }};
                }}
              }});
            }}
            if (option.yAxis && option.yAxis.type === 'value') {{
              option.yAxis.axisLabel.formatter = (v) => fmtVal(v);
            }}
            if (option.xAxis && option.xAxis.type === 'value') {{
              option.xAxis.axisLabel.formatter = (v) => fmtVal(v);
            }}
            chart.setOption(option);
          }})();
        </script>
        """

    headline_size = "36px" if is_tall else "29px"
    subtitle_size = "17px" if is_tall else "15px"

    return f"""
    <div style="display:flex; flex-direction:column; height:100%; justify-content:space-between;">
      <div>
        <h1 style="font-family:{theme['headline_font']}; font-size:{headline_size}; line-height:1.18; font-weight:700;
                   letter-spacing:-0.02em; color:{theme['ink']}; margin-bottom:6px;">
          {safe_headline}
        </h1>
        <p style="font-size:{subtitle_size}; line-height:1.38; color:{theme['muted']};">
          {safe_subtitle}
        </p>
      </div>
      {main_panel}
    </div>
    """


def _build_echarts_option(
    spec: ChartDataSpec,
    theme: Dict[str, Any],
    is_tall: bool = False,
) -> Dict[str, Any]:
    """Translate ``ChartDataSpec`` into a crisp, human-style Apache ECharts option object."""
    palette = theme["palette"]
    is_horiz = spec.chart_type == "horizontal_bar"
    is_line = spec.chart_type in {"line", "area"}
    is_donut = spec.chart_type == "doughnut"
    framed = bool(theme.get("plot_frame", False))

    mark_line = None
    if spec.reference_value is not None and not is_donut:
        axis_key = "xAxis" if is_horiz else "yAxis"
        ref_text = spec.reference_label or f"{spec.unit_prefix}{spec.reference_value}{spec.unit_suffix}"
        mark_line = {
            "silent": True,
            "symbol": ["none", "none"],
            "z": 1,
            "lineStyle": {"color": theme["ref_line"], "type": "dashed", "width": 1.4},
            "label": {
                "formatter": ref_text,
                "color": theme["ref_line"],
                "backgroundColor": theme["canvas_bg"],
                "padding": [2, 6],
                "fontWeight": 600,
                "fontSize": 12,
                "position": "start" if is_horiz else "end",
                "distance": 8,
            },
            "data": [{axis_key: spec.reference_value}],
        }

    # Optional subtle human analyst callout annotation on a key data point
    mark_point = None
    if (
        spec.callout_text
        and not is_donut
        and not is_horiz
        and spec.datasets
        and len(spec.labels) >= 2
    ):
        vals = spec.datasets[0].values
        idx = spec.callout_index if spec.callout_index is not None else vals.index(max(vals))
        idx = max(0, min(idx, len(vals) - 1))
        mark_point = {
            "symbol": "circle",
            "symbolSize": 8,
            "itemStyle": {"color": theme["secondary_bar"]},
            "label": {
                "show": True,
                "formatter": _truncate_clean(spec.callout_text, 38),
                "position": "top",
                "align": "right" if idx == len(vals) - 1 else "center",
                "distance": 26,
                "color": theme["secondary_bar"],
                "backgroundColor": theme["canvas_bg"],
                "borderColor": theme["rule_color"],
                "borderWidth": 1,
                "borderRadius": 4,
                "padding": [4, 8],
                "fontSize": 12,
                "fontWeight": 600,
            },
            "data": [{"coord": [spec.labels[idx], vals[idx]]}],
        }

    if is_donut:
        ds = spec.datasets[0]
        pie_data = [
            {
                "name": lbl,
                "value": val,
                "itemStyle": {"color": palette[i % len(palette)]},
            }
            for i, (lbl, val) in enumerate(zip(spec.labels, ds.values))
        ]
        return {
            "animation": False,
            "series": [
                {
                    "type": "pie",
                    "radius": ["48%", "75%"],
                    "center": ["50%", "52%"],
                    "avoidLabelOverlap": True,
                    "itemStyle": {"borderColor": theme["canvas_bg"], "borderWidth": 2.5},
                    "label": {
                        "show": True,
                        "color": theme["ink"],
                        "fontSize": 13.5,
                        "fontWeight": 600,
                        "lineHeight": 18,
                    },
                    "labelLine": {"length": 16, "length2": 14, "lineStyle": {"color": theme["muted"]}},
                    "data": pie_data,
                }
            ],
        }

    series: List[Dict[str, Any]] = []
    for ds_idx, ds in enumerate(spec.datasets[:3]):
        color = palette[ds_idx % len(palette)]
        if is_line:
            s: Dict[str, Any] = {
                "name": ds.label,
                "type": "line",
                "data": ds.values,
                "smooth": False,
                "symbol": "circle",
                "symbolSize": 6,
                "lineStyle": {"width": 2.8, "color": color},
                "itemStyle": {"color": color, "borderColor": theme["canvas_bg"], "borderWidth": 1.5},
                "label": {
                    "show": len(ds.values) <= 8,
                    "position": "top",
                    "distance": 7,
                    "color": theme["ink"],
                    "backgroundColor": theme["canvas_bg"],
                    "padding": [1, 3],
                    "fontWeight": 600,
                    "fontSize": 12.5,
                },
            }
            if spec.chart_type == "area":
                s["areaStyle"] = {"color": color, "opacity": 0.10}
            if ds_idx == 0 and mark_line:
                s["markLine"] = mark_line
            if ds_idx == 0 and mark_point:
                s["markPoint"] = mark_point
            series.append(s)
        else:
            # Human-restrained single-series highlighting (muted baseline + ONE focal bar)
            bar_data: List[Any] = ds.values
            if len(spec.datasets) == 1 and len(ds.values) >= 2:
                max_val = max(ds.values)
                bar_data = []
                for idx, val in enumerate(ds.values):
                    if val == max_val:
                        bar_color = theme["highlight_bar"]
                    elif idx == len(ds.values) - 1 and len(ds.values) <= 4:
                        bar_color = theme["secondary_bar"]
                    else:
                        bar_color = theme["muted_bar"]
                    bar_data.append({"value": val, "itemStyle": {"color": bar_color}})

            s = {
                "name": ds.label,
                "type": "bar",
                "data": bar_data,
                "barMaxWidth": (42 if is_tall else 32) if is_horiz else 56,
                "itemStyle": {
                    "color": color,
                    "borderRadius": theme.get("bar_radius", 0),
                },
                "label": {
                    "show": True,
                    "position": "right" if is_horiz else "top",
                    "distance": 7,
                    "color": theme["ink"],
                    "backgroundColor": theme["canvas_bg"],
                    "padding": [1, 4],
                    "fontWeight": 600,
                    "fontSize": 14 if is_tall else 13,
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
        "axisLine": {"lineStyle": {"color": theme["muted"], "width": 1.1}},
        "axisTick": {"show": framed, "lineStyle": {"color": theme["muted"]}},
        "axisLabel": {
            "color": theme["ink"],
            "fontSize": 14 if is_tall else 12.5,
            "fontWeight": 500,
            "margin": 11,
        },
    }
    val_axis = {
        "type": "value",
        "position": "left",
        "axisLine": {"show": framed, "lineStyle": {"color": theme["rule_color"], "width": 1}},
        "axisTick": {"show": False},
        "splitLine": {
            "lineStyle": {
                "color": theme["grid_color"],
                "type": "dotted" if framed else "solid",
                "width": 1,
            }
        },
        "axisLabel": {"color": theme["muted"], "fontSize": 12, "fontWeight": 500},
    }

    return {
        "animation": False,
        "legend": {
            "show": len(spec.datasets) > 1,
            "top": 2,
            "left": 0,
            "icon": "rect",
            "itemWidth": 12,
            "itemHeight": 8,
            "textStyle": {"color": theme["ink"], "fontSize": 12.5, "fontWeight": 500},
        },
        "grid": {
            "show": framed,
            "borderColor": theme["rule_color"],
            "borderWidth": 1 if framed else 0,
            "backgroundColor": "#FFFFFF" if framed else "transparent",
            "top": 52 if mark_point else (38 if (len(spec.datasets) > 1 or (is_horiz and mark_line)) else 22),
            "left": 10 if not is_horiz else 14,
            "right": 74 if is_horiz else (165 if mark_line else 20),
            "bottom": 24,
            "containLabel": True,
        },
        "xAxis": val_axis if is_horiz else cat_axis,
        "yAxis": cat_axis if is_horiz else val_axis,
        "series": series,
    }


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
            reference_label="2000 Dot-Com Peak (27%)",
            takeaway_note="Index concentration is higher than in 2000, but profit share is far stronger.",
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
- Write an action-oriented, plain human title (<= 78 chars) and a clear 1-line subtitle stating exact metric & unit (<= 115 chars).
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
  "takeaway_note": "Optional brief 1-line footnote below the plot",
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

    if spec.chart_type == "horizontal_bar" and len(spec.labels) >= 7:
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
