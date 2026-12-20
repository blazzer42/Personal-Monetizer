"""Proprietary editorial financial chart generator powered by Apache ECharts (SVG).

Reuses ``apache/echarts`` (~63k stars) bundled locally for 100% offline deterministic SVG rendering
and applies Market Signal Lab's proprietary design system:
- ``stone_paper`` (80% default): Warm stone parchment (#F6F3EC), Deep Verdigris (#0F5C5C), Terracotta (#C84B31).
- ``night_desk`` (20% Tech/AI/Earnings): Obsidian slate (#111315), Bright Verdigris (#2DD4BF), Warm Coral (#E86A4A).
"""

from __future__ import annotations

from datetime import datetime, timezone
import html
import json
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from jinja2 import Environment, FileSystemLoader

from src.processors.llm_client import GeminiClient
from src.processors.models import (
    ChartDataSpec,
    ChartDataset,
    CuratedTopic,
    GeneratedDraft,
    KPIHighlight,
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
    "stone_paper": {
        "name": "stone_paper",
        "canvas_bg": "#F6F3EC",
        "panel_bg": "#ECE7DC",
        "ink": "#14171A",
        "muted": "#5C6268",
        "rule_color": "#D5CEC0",
        "grid_color": "#E3DDD0",
        "accent": "#0F5C5C",
        "kicker_color": "#0F5C5C",
        "headline_font": "Georgia, 'Iowan Old Style', Charter, 'Times New Roman', serif",
        "body_font": "-apple-system, BlinkMacSystemFont, 'Inter', 'Helvetica Neue', Arial, sans-serif",
        "mono_font": "'SFMono-Regular', ui-monospace, Menlo, Consolas, monospace",
        "palette": ["#0F5C5C", "#C84B31", "#335C67", "#B07D2B", "#6B5B95", "#8B8378"],
        "muted_bar": "#C8C0B2",
        "highlight_bar": "#0F5C5C",
        "secondary_bar": "#C84B31",
        "ref_line": "#C84B31",
    },
    "night_desk": {
        "name": "night_desk",
        "canvas_bg": "#111315",
        "panel_bg": "#1A1D21",
        "ink": "#F2EFE9",
        "muted": "#9399A2",
        "rule_color": "#2A2E35",
        "grid_color": "#22262C",
        "accent": "#2DD4BF",
        "kicker_color": "#2DD4BF",
        "headline_font": "-apple-system, BlinkMacSystemFont, 'SF Pro Display', 'Inter', 'Helvetica Neue', sans-serif",
        "body_font": "-apple-system, BlinkMacSystemFont, 'Inter', 'Segoe UI', Roboto, sans-serif",
        "mono_font": "'SFMono-Regular', ui-monospace, Menlo, Consolas, monospace",
        "palette": ["#2DD4BF", "#E86A4A", "#60A5FA", "#FBBF24", "#A78BFA", "#64748B"],
        "muted_bar": "#3A3F4B",
        "highlight_bar": "#2DD4BF",
        "secondary_bar": "#E86A4A",
        "ref_line": "#E86A4A",
    },
}

_LEGACY_THEME_MAP: Dict[str, str] = {
    "ft_paper": "stone_paper",
    "economist": "stone_paper",
    "bloomberg": "night_desk",
    "stone_paper": "stone_paper",
    "night_desk": "night_desk",
}

_NIGHT_DESK_KEYWORDS = (
    "ai",
    "ia",
    "nvidia",
    "semiconductor",
    "chip",
    "chips",
    "gpu",
    "micron",
    "tsmc",
    "asml",
    "openai",
    "anthropic",
    "datacenter",
    "data center",
    "hyperscaler",
    "big tech",
    "nasdaq",
    "earnings",
    "résultats",
    "cloud",
    "software",
    "saas",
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
    logger.warning("ECharts bundle missing at %s; falling back to editorial cards.", ECHARTS_BUNDLE_PATH)
    return ""


def normalize_theme_name(style: Optional[str]) -> Optional[str]:
    """Map current or legacy theme identifiers to ``stone_paper`` or ``night_desk``."""
    if not style:
        return None
    return _LEGACY_THEME_MAP.get(style.strip().lower())


def resolve_editorial_theme(
    requested_style: VisualStyle | str = "auto",
    topic: Optional[CuratedTopic] = None,
    accent_override: Optional[str] = None,
) -> Dict[str, Any]:
    """Resolve ``auto`` to proprietary ``stone_paper`` (80%) or ``night_desk`` (20% Tech/AI/Earnings)."""
    mapped = normalize_theme_name(str(requested_style))
    if mapped and str(requested_style).strip().lower() != "auto":
        base = dict(EDITORIAL_THEMES[mapped])
    else:
        title_blob = f" {topic.title} {topic.angle} ".lower() if topic else ""
        use_night = any(
            (f" {kw} " in title_blob if len(kw) <= 3 else kw in title_blob)
            for kw in _NIGHT_DESK_KEYWORDS
        )
        base = dict(EDITORIAL_THEMES["night_desk" if use_night else "stone_paper"])

    if accent_override:
        base["accent"] = accent_override
        base["kicker_color"] = accent_override
        base["highlight_bar"] = accent_override
        base["palette"] = [accent_override] + list(base["palette"][1:])
    return base


def dimensions_for_spec(spec: Optional[ChartDataSpec]) -> Tuple[int, int]:
    """Return optimal ``(width, height)`` canvas dimensions (16:9 default, 4:5 for long rankings)."""
    if spec is None:
        defaults = load_visual_defaults()
        return defaults.width, defaults.height
    if spec.aspect_ratio == "4:5" or (
        spec.chart_type == "horizontal_bar" and len(spec.labels) >= 7
    ):
        return 1080, 1350
    return 1200, 675


def default_edition_stamp() -> str:
    """Return a concise editorial issue stamp such as ``DATA DESK · DEC 2026``."""
    now = datetime.now(timezone.utc)
    return f"DATA DESK · {now.strftime('%b %Y').upper()}"


def wrap_visual_html(
    body_html: str,
    title: str,
    source_attribution: str,
    theme_name: str = "stone_paper",
    kicker: str = "GLOBAL MARKETS",
    edition_stamp: str = "",
    width: Optional[int] = None,
    height: Optional[int] = None,
    accent_override: Optional[str] = None,
    include_echarts: bool = True,
) -> str:
    """Wrap an editorial chart fragment inside Market Signal Lab's proprietary ``visual_wrapper.html``."""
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
        kicker=_truncate_clean(kicker.upper(), 44),
        edition_stamp=edition_stamp or default_edition_stamp(),
        source_attribution=source_attribution,
        brand_name=brand.name,
        brand_handle=brand.handle,
        echarts_inline=_load_echarts_bundle() if include_echarts else "",
        body_html=body_html,
    )


def render_chart_spec_fragment(
    spec: ChartDataSpec,
    key_facts: Optional[List[str]] = None,
    accent_override: Optional[str] = None,
) -> str:
    """Render a ``ChartDataSpec`` into editorial HTML + Apache ECharts SVG canvas."""
    theme = resolve_editorial_theme(spec.theme, accent_override=accent_override)
    _, canvas_height = dimensions_for_spec(spec)
    is_tall = canvas_height >= 1200

    safe_headline = html.escape(_truncate_clean(spec.headline, 86))
    safe_subtitle = html.escape(_truncate_clean(spec.subtitle, 136))

    # Crisp inline editorial stat strip (no SaaS glowing cards)
    stats_strip = ""
    if spec.kpis:
        items: List[str] = []
        for idx, kpi in enumerate(spec.kpis[:3]):
            sep = f"border-left:1px solid {theme['rule_color']}; padding-left:20px;" if idx > 0 else ""
            if kpi.tone == "negative":
                val_color = theme["secondary_bar"]
            elif idx == 0 or kpi.tone == "accent":
                val_color = theme["accent"]
            else:
                val_color = theme["ink"]
            delta_html = (
                f'<span style="font-size:13px; font-weight:600; color:{theme["muted"]}; margin-left:7px;">'
                f"{html.escape(_truncate_clean(kpi.delta, 26))}</span>"
                if kpi.delta
                else ""
            )
            items.append(
                f"""
                <div style="display:flex; flex-direction:column; {sep}">
                  <span style="font-size:10.5px; font-weight:700; letter-spacing:0.09em; text-transform:uppercase; color:{theme['muted']};">
                    {html.escape(_truncate_clean(kpi.label, 28))}
                  </span>
                  <div style="display:flex; align-items:baseline; margin-top:2px;">
                    <span style="font-size:{'28px' if is_tall else '23px'}; font-weight:800; color:{val_color}; letter-spacing:-0.02em;">
                      {html.escape(_truncate_clean(kpi.value, 22))}
                    </span>
                    {delta_html}
                  </div>
                </div>
                """
            )
        stats_strip = (
            f'<div style="display:flex; gap:24px; padding:10px 0 13px 0; '
            f'border-bottom:1px solid {theme["rule_color"]}; margin-bottom:10px;">'
            f'{"".join(items)}</div>'
        )

    has_chart_data = (
        spec.chart_type != "editorial_cards"
        and len(spec.labels) >= 2
        and len(spec.datasets) >= 1
        and all(len(ds.values) == len(spec.labels) for ds in spec.datasets)
        and bool(_load_echarts_bundle())
    )

    if not has_chart_data:
        facts = [html.escape(_truncate_clean(f, 165)) for f in (key_facts or [spec.subtitle])[:3]]
        headers = ["01 · THE SIGNAL", "02 · THE MECHANISM", "03 · THE IMPACT"]
        cols = []
        for idx, fact in enumerate(facts):
            top_accent = theme["accent"] if idx == 0 else (theme["secondary_bar"] if idx == 2 else theme["ink"])
            cols.append(
                f"""
                <div style="flex:1; background:{theme['panel_bg']}; border-top:3px solid {top_accent};
                            padding:22px 20px; display:flex; flex-direction:column; gap:10px;">
                  <div style="font-family:{theme['mono_font']}; font-size:11px; font-weight:700; letter-spacing:0.09em; color:{top_accent};">
                    {headers[idx % len(headers)]}
                  </div>
                  <div style="font-size:18px; line-height:1.45; color:{theme['ink']}; font-weight:500;">
                    {fact}
                  </div>
                </div>
                """
            )
        direction = "column" if is_tall else "row"
        main_panel = f'<div style="display:flex; flex-direction:{direction}; gap:18px; flex:1; min-height:0; padding-top:8px;">{"".join(cols)}</div>'
    else:
        option = _build_echarts_option(spec, theme, is_tall=is_tall)
        note_html = ""
        if spec.takeaway_note:
            note_html = (
                f'<div style="margin-top:6px; font-size:13px; color:{theme["muted"]}; font-style:italic;">'
                f'{html.escape(_truncate_clean(spec.takeaway_note, 135))}</div>'
            )

        if is_tall:
            chart_height = 935 if spec.kpis else 1015
        else:
            chart_height = 350 if spec.kpis else 412
        if spec.takeaway_note:
            chart_height -= 24

        main_panel = f"""
        <div style="flex:1; min-height:0; display:flex; flex-direction:column; justify-content:space-between;">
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
                    if (s.type === 'pie') return p.name + '\\n' + fmtVal(p.value);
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

    headline_size = "40px" if is_tall else "34px"
    subtitle_size = "18px" if is_tall else "15.5px"

    return f"""
    <div style="display:flex; flex-direction:column; height:100%; justify-content:space-between;">
      <div>
        <h1 style="font-family:{theme['headline_font']}; font-size:{headline_size}; line-height:1.12; font-weight:700;
                   letter-spacing:-0.02em; color:{theme['ink']}; margin-bottom:7px;">
          {safe_headline}
        </h1>
        <p style="font-size:{subtitle_size}; line-height:1.35; color:{theme['muted']}; margin-bottom:6px;">
          {safe_subtitle}
        </p>
      </div>
      {stats_strip}
      {main_panel}
    </div>
    """


def _build_echarts_option(
    spec: ChartDataSpec,
    theme: Dict[str, Any],
    is_tall: bool = False,
) -> Dict[str, Any]:
    """Translate ``ChartDataSpec`` into a crisp editorial Apache ECharts option object."""
    palette = theme["palette"]
    is_horiz = spec.chart_type == "horizontal_bar"
    is_line = spec.chart_type in {"line", "area"}
    is_donut = spec.chart_type == "doughnut"

    mark_line = None
    if spec.reference_value is not None and not is_donut:
        axis_key = "xAxis" if is_horiz else "yAxis"
        ref_text = spec.reference_label or f"Ref: {spec.unit_prefix}{spec.reference_value}{spec.unit_suffix}"
        mark_line = {
            "silent": True,
            "symbol": ["none", "none"],
            "z": 1,
            "lineStyle": {"color": theme["ref_line"], "type": "dashed", "width": 1.6},
            "label": {
                "formatter": ref_text,
                "color": theme["ref_line"],
                "backgroundColor": theme["canvas_bg"],
                "padding": [2, 6],
                "borderRadius": 3,
                "fontWeight": 700,
                "fontSize": 12,
                "position": "end",
                "distance": 8,
            },
            "data": [{axis_key: spec.reference_value}],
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
                    "radius": ["46%", "76%"],
                    "center": ["50%", "52%"],
                    "avoidLabelOverlap": True,
                    "itemStyle": {"borderColor": theme["canvas_bg"], "borderWidth": 3},
                    "label": {
                        "show": True,
                        "color": theme["ink"],
                        "fontSize": 14,
                        "fontWeight": 700,
                        "lineHeight": 19,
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
                "smooth": 0.18,
                "symbol": "circle",
                "symbolSize": 8,
                "lineStyle": {"width": 3.5, "color": color},
                "itemStyle": {"color": color, "borderColor": theme["canvas_bg"], "borderWidth": 2},
                "label": {
                    "show": len(ds.values) <= 8,
                    "position": "top",
                    "distance": 8,
                    "color": theme["ink"],
                    "backgroundColor": theme["canvas_bg"],
                    "padding": [1, 4],
                    "borderRadius": 2,
                    "fontWeight": 700,
                    "fontSize": 13,
                },
            }
            if spec.chart_type == "area":
                s["areaStyle"] = {"color": color, "opacity": 0.13}
            if ds_idx == 0 and mark_line:
                s["markLine"] = mark_line
            series.append(s)
        else:
            # Single series bars: muted baseline bars + highlight peak (verdigris) & latest (terracotta)
            bar_data: List[Any] = ds.values
            if len(spec.datasets) == 1 and len(ds.values) >= 2:
                max_val = max(ds.values)
                bar_data = []
                for idx, val in enumerate(ds.values):
                    if val == max_val:
                        bar_color = theme["highlight_bar"]
                    elif idx == len(ds.values) - 1:
                        bar_color = theme["secondary_bar"]
                    else:
                        bar_color = theme["muted_bar"]
                    bar_data.append({"value": val, "itemStyle": {"color": bar_color}})

            s = {
                "name": ds.label,
                "type": "bar",
                "data": bar_data,
                "barMaxWidth": (44 if is_tall else 36) if is_horiz else 62,
                "itemStyle": {
                    "color": color,
                    "borderRadius": [0, 3, 3, 0] if is_horiz else [3, 3, 0, 0],
                },
                "label": {
                    "show": True,
                    "position": "right" if is_horiz else "top",
                    "distance": 8,
                    "color": theme["ink"],
                    "backgroundColor": theme["canvas_bg"],
                    "padding": [2, 5],
                    "borderRadius": 3,
                    "fontWeight": 700,
                    "fontSize": 15 if is_tall else 14,
                },
            }
            if ds_idx == 0 and mark_line:
                s["markLine"] = mark_line
            series.append(s)

    cat_axis = {
        "type": "category",
        "data": spec.labels,
        "inverse": is_horiz,
        "axisLine": {"lineStyle": {"color": theme["ink"], "width": 1.2}},
        "axisTick": {"show": False},
        "axisLabel": {
            "color": theme["ink"],
            "fontSize": 15 if is_tall else 13,
            "fontWeight": 600,
            "margin": 12,
        },
    }
    val_axis = {
        "type": "value",
        "position": "left",
        "axisLine": {"show": False},
        "axisTick": {"show": False},
        "splitLine": {"lineStyle": {"color": theme["grid_color"], "type": "dashed"}},
        "axisLabel": {"color": theme["muted"], "fontSize": 12, "fontWeight": 600},
    }

    return {
        "animation": False,
        "legend": {
            "show": len(spec.datasets) > 1,
            "top": 0,
            "left": 0,
            "itemWidth": 14,
            "itemHeight": 10,
            "textStyle": {"color": theme["ink"], "fontSize": 13, "fontWeight": 600},
        },
        "grid": {
            "top": 44 if (len(spec.datasets) > 1 or (is_horiz and mark_line)) else 28,
            "left": 14 if not is_horiz else 18,
            "right": 74 if is_horiz else (165 if mark_line else 24),
            "bottom": 28,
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
    """Build a crisp editorial Apache ECharts data spec for dry-run / fallback rendering."""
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
            edition_stamp=default_edition_stamp(),
            headline=_truncate_clean(topic.title, 80),
            subtitle="Year-to-date equity performance of referenced companies (%).",
            badge="EQUITY MARKETS · LIVE DATA",
            labels=labels,
            datasets=[ChartDataset(label="YTD Return (%)", values=returns)],
            unit_suffix="%",
            kpis=[
                KPIHighlight(label="Tickers Checked", value=str(len(labels))),
                KPIHighlight(
                    label="Leader",
                    value=f"{labels[returns.index(max(returns))]}",
                    delta=f"{max(returns)}%",
                ),
            ],
            takeaway_note="Market figures verified live via Yahoo Finance (yfinance).",
        )

    if "Concentration" in topic.title or "S&P 500" in topic.title:
        return ChartDataSpec(
            chart_type="bar",
            theme=theme_key,
            aspect_ratio="16:9",
            edition_stamp=default_edition_stamp(),
            headline="S&P 500 top-10 concentration surpasses the 2000 dot-com peak",
            subtitle="Share of S&P 500 index weight vs share of index net income, %",
            badge="GLOBAL EQUITIES · INDEX CONCENTRATION",
            labels=["2000 Peak (Weight)", "Today (Index Weight)", "Today (Net Income Share)"],
            datasets=[ChartDataset(label="Share of S&P 500 (%)", values=[27.0, 35.0, 25.0])],
            unit_suffix="%",
            reference_value=27.0,
            reference_label="2000 Dot-Com Peak (27%)",
            kpis=[
                KPIHighlight(label="Top-10 Index Weight", value="35%", delta="+8 pts vs 2000"),
                KPIHighlight(label="Top-10 Profit Share", value="25%+", delta="Backed by FCF"),
            ],
            takeaway_note="Index concentration sits above 2000 levels, but earnings power is far deeper.",
        )

    return ChartDataSpec(
        chart_type="horizontal_bar",
        theme=theme_key,
        aspect_ratio="16:9",
        edition_stamp=default_edition_stamp(),
        headline=_truncate_clean(topic.title, 80),
        subtitle="Headline buyback yield vs net shareholder yield after stock-based dilution, %",
        badge="CORPORATE FINANCE · CAPITAL RETURN",
        labels=["Dividend Yield", "Gross Buyback", "Net Buyback (Post-SBC)"],
        datasets=[ChartDataset(label="Annual Yield (%)", values=[2.1, 5.2, 3.8])],
        unit_suffix="%",
        kpis=[
            KPIHighlight(label="Focus Metric", value="Net Share Count"),
            KPIHighlight(label="Hidden Drag", value="-1.4 pts", delta="SBC Dilution", tone="negative"),
        ],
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
    dry_run: bool = False,
) -> VisualAsset:
    """Generate a proprietary Stone Paper / Night Desk Apache ECharts SVG data graphic."""
    source_parts = list(topic.source_names)
    if market_snapshots:
        source_parts.append("Yahoo Finance")
    source_attribution = ", ".join(dict.fromkeys(source_parts)) or "Public Financial & Economic Data"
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
            kicker=spec.badge,
            edition_stamp=spec.edition_stamp,
            width=width,
            height=height,
            accent_override=accent_override,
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
            design_notes=f"Market Signal Lab Apache ECharts ({spec.theme}, {width}x{height}) editorial graphic (dry-run).",
        )

    client = llm_client or GeminiClient(
        api_key=settings.gemini_api_key or "",
        model=settings.gemini_model,
    )
    prompts = load_prompts_config()
    design_guidelines = load_design_skill_guidelines()

    system_prompt = prompts.get("visual_system", "You are the Lead Data Graphics Editor for Market Signal Lab.")
    if design_guidelines:
        system_prompt = f"{system_prompt}\n\n{design_guidelines[:1400]}"

    feedback_block = ""
    if visual_feedback:
        feedback_block = (
            "\nCRITICAL VISUAL REVISION REQUESTED BY CONTENT CREATOR CRITIC:\n"
            + json.dumps(visual_feedback, ensure_ascii=False)
            + "\n"
        )

    user_prompt = f"""Create an original Market Signal Lab Apache ECharts data graphic spec for X.
Selected theme: "{resolved_theme}" (stone_paper warm archival parchment OR night_desk matte obsidian — crisp editorial clarity, ZERO AI neon gradients).
Write ALL chart text (badge, headline, subtitle, labels, kpis, takeaway_note) in crisp ENGLISH matching the X post.

Topic: {topic.title}
Angle: {topic.angle}
Visual idea: {topic.visual_idea}
Paired X Hook: {draft.hook}

Verified facts:
{json.dumps(topic.key_facts, ensure_ascii=False)}

Live yfinance data:
{json.dumps(market_snapshots or {}, ensure_ascii=False)}
{feedback_block}

Rules:
- ONLY plot verified numbers from the facts or yfinance data above.
- Pick the clearest chart type:
  * "bar" for comparisons over categories/time (<= 7 bars, 16:9)
  * "horizontal_bar" for rankings or long category labels (use "4:5" aspect_ratio if >= 7 rows)
  * "line" or "area" for chronological series (>= 3 time points, 16:9)
  * "doughnut" for part-to-whole shares summing to ~100% (<= 5 slices, 16:9)
  * "editorial_cards" ONLY if fewer than 2 verified numeric data points exist.
- Optional `reference_value` & `reference_label`: add a dashed benchmark line when a verified benchmark exists.
- Keep `headline` journalistic and punchy (<= 76 chars), `subtitle` stating exact metric & unit (<= 115 chars), `labels` short (<= 20 chars), and at most 2 concise `kpis`.

Return strictly valid JSON:
{{
  "chart_type": "bar | horizontal_bar | line | area | doughnut | editorial_cards",
  "theme": "{resolved_theme}",
  "aspect_ratio": "16:9 | 4:5",
  "badge": "SHORT SECTION KICKER (e.g. GLOBAL MACRO · EUROPE)",
  "headline": "Sharp journalistic headline (<= 76 chars)",
  "subtitle": "Metric description and units (e.g. Annual GDP growth, %)",
  "labels": ["Label 1", "Label 2"],
  "datasets": [
    {{"label": "Series Name", "values": [12.4, 28.9]}}
  ],
  "unit_prefix": "",
  "unit_suffix": "%",
  "reference_value": null,
  "reference_label": "",
  "kpis": [
    {{"label": "Key Figure", "value": "35%", "delta": "+8 pts vs 2000", "tone": "accent"}}
  ],
  "takeaway_note": "Optional 1-line journalistic footnote below the chart",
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
        design_notes = str(payload.pop("design_notes", f"Apache ECharts ({resolved_theme})"))
        explicit = normalize_theme_name(str(visual_style))
        if str(visual_style).strip().lower() != "auto" and explicit:
            payload["theme"] = explicit
        elif normalize_theme_name(str(payload.get("theme"))) not in EDITORIAL_THEMES:
            payload["theme"] = resolved_theme
        payload.setdefault("edition_stamp", default_edition_stamp())
        spec = ChartDataSpec.model_validate(payload)
    except Exception as exc:
        logger.warning("Gemini ECharts spec failed (%s); using editorial fallback.", exc)
        spec = build_fallback_chart_spec(
            topic,
            market_snapshots=market_snapshots,
            visual_style=resolved_theme,
        )
        design_notes = f"Fallback ECharts spec used due to: {exc}"

    if spec.chart_type == "horizontal_bar" and len(spec.labels) >= 7:
        spec.aspect_ratio = "4:5"
    if not spec.edition_stamp:
        spec.edition_stamp = default_edition_stamp()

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
        kicker=spec.badge,
        edition_stamp=spec.edition_stamp,
        width=width,
        height=height,
        accent_override=accent_override,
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
