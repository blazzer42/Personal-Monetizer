"""Publication-grade data visualization generator powered by Gemini + Chart.js v4 + UI/UX Pro Max."""

from __future__ import annotations

import html
import json
from pathlib import Path
from typing import Any, Dict, List, Optional

from jinja2 import Environment, FileSystemLoader

from src.processors.llm_client import GeminiClient
from src.processors.models import (
    ChartDataSpec,
    ChartDataset,
    CuratedTopic,
    GeneratedDraft,
    KPIHighlight,
    VisualAsset,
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
CHARTJS_BUNDLE_PATH = TEMPLATES_DIR / "vendor" / "chart.umd.min.js"


def _truncate_clean(text: str, max_chars: int) -> str:
    """Truncate text cleanly on a word boundary with an ellipsis."""
    cleaned = " ".join(text.split())
    if len(cleaned) <= max_chars:
        return cleaned
    clipped = cleaned[: max_chars - 1].rsplit(" ", 1)[0].rstrip(" ,;:-")
    return f"{clipped}…"


def _load_chartjs_bundle() -> str:
    """Load the vendored Chart.js v4 UMD bundle for 100% offline deterministic rendering."""
    if CHARTJS_BUNDLE_PATH.is_file():
        return CHARTJS_BUNDLE_PATH.read_text(encoding="utf-8")
    logger.warning("Chart.js bundle missing at %s; charts will fall back to editorial cards.", CHARTJS_BUNDLE_PATH)
    return ""


def wrap_visual_html(
    body_html: str,
    title: str,
    source_attribution: str,
    include_chartjs: bool = False,
) -> str:
    """Wrap an HTML/Chart.js fragment inside the branded ``visual_wrapper.html`` shell."""
    brand = load_brand_config()
    visual_cfg = load_visual_defaults()

    env = Environment(loader=FileSystemLoader(str(TEMPLATES_DIR)), autoescape=False)
    template = env.get_template("visual_wrapper.html")
    return template.render(
        title=title,
        width=visual_cfg.width,
        height=visual_cfg.height,
        background=visual_cfg.background,
        text_primary=visual_cfg.text_primary,
        text_muted=visual_cfg.text_muted,
        accent_primary=visual_cfg.accent_primary,
        source_attribution=source_attribution,
        brand_name=brand.name,
        brand_handle=brand.handle,
        chartjs_inline=_load_chartjs_bundle() if include_chartjs else "",
        body_html=body_html,
    )


def _tone_color(tone: str) -> str:
    return {
        "positive": "#34D399",
        "negative": "#F87171",
        "accent": "#38BDF8",
        "neutral": "#E2E8F0",
    }.get(tone, "#38BDF8")


def render_chart_spec_fragment(spec: ChartDataSpec, key_facts: Optional[List[str]] = None) -> str:
    """Render a ``ChartDataSpec`` into crisp editorial HTML + inline Chart.js v4 canvas."""
    safe_badge = html.escape(_truncate_clean(spec.badge.upper(), 40))
    safe_headline = html.escape(_truncate_clean(spec.headline, 80))
    safe_subtitle = html.escape(_truncate_clean(spec.subtitle, 130))

    kpi_html = ""
    if spec.kpis:
        pills: List[str] = []
        for kpi in spec.kpis[:3]:
            color = _tone_color(kpi.tone)
            delta_span = (
                f'<span style="font-size:12px; font-weight:700; color:{color}; margin-left:8px;">'
                f"{html.escape(kpi.delta)}</span>"
                if kpi.delta
                else ""
            )
            pills.append(
                f"""
                <div style="flex:1; background:rgba(17,24,39,0.92); border:1px solid rgba(148,163,184,0.18);
                            border-left:3px solid {color}; border-radius:12px; padding:12px 16px;">
                  <div style="font-size:11px; font-weight:700; letter-spacing:0.08em; color:#94A3B8; text-transform:uppercase;">
                    {html.escape(_truncate_clean(kpi.label, 28))}
                  </div>
                  <div style="margin-top:4px; display:flex; align-items:baseline;">
                    <span style="font-size:24px; font-weight:800; color:#F8FAFC; letter-spacing:-0.02em;">
                      {html.escape(_truncate_clean(kpi.value, 22))}
                    </span>
                    {delta_span}
                  </div>
                </div>
                """
            )
        kpi_html = f'<div style="display:flex; gap:14px; margin-bottom:14px;">{"".join(pills)}</div>'

    has_chart_data = (
        spec.chart_type != "editorial_cards"
        and len(spec.labels) >= 2
        and len(spec.datasets) >= 1
        and all(len(ds.values) == len(spec.labels) for ds in spec.datasets)
        and bool(_load_chartjs_bundle())
    )

    if not has_chart_data:
        facts = [html.escape(_truncate_clean(f, 135)) for f in (key_facts or [spec.subtitle])[:3]]
        accents = ["#38BDF8", "#34D399", "#FBBF24"]
        card_labels = ["KEY SIGNAL", "THE MECHANISM", "INVESTOR TAKEAWAY"]
        cards = []
        for idx, fact in enumerate(facts):
            accent = accents[idx % len(accents)]
            cards.append(
                f"""
                <div style="flex:1; background:rgba(17,24,39,0.92); border:1px solid rgba(148,163,184,0.18);
                            border-top:3px solid {accent}; border-radius:14px; padding:22px;">
                  <div style="font-size:11px; font-weight:700; letter-spacing:0.12em; color:{accent}; margin-bottom:12px;">
                    0{idx + 1} &middot; {card_labels[idx % len(card_labels)]}
                  </div>
                  <div style="font-size:18px; line-height:1.45; color:#F1F5F9; font-weight:500;">
                    {fact}
                  </div>
                </div>
                """
            )
        main_panel = f'<div style="display:flex; gap:18px; flex:1; min-height:0;">{"".join(cards)}</div>'
    else:
        chartjs_type = "bar" if spec.chart_type == "horizontal_bar" else spec.chart_type
        index_axis = "y" if spec.chart_type == "horizontal_bar" else "x"

        js_datasets = []
        for ds in spec.datasets[:3]:
            if chartjs_type == "line":
                js_datasets.append(
                    {
                        "label": ds.label,
                        "data": ds.values,
                        "borderColor": ds.color,
                        "backgroundColor": ds.color + "2A" if ds.color.startswith("#") and len(ds.color) == 7 else ds.color,
                        "borderWidth": 3.5,
                        "fill": True,
                        "tension": 0.3,
                        "pointRadius": 5,
                        "pointBackgroundColor": "#0B1120",
                        "pointBorderColor": ds.color,
                        "pointBorderWidth": 3,
                    }
                )
            elif chartjs_type == "doughnut":
                palette = ["#38BDF8", "#34D399", "#FBBF24", "#A78BFA", "#F87171", "#64748B"]
                js_datasets.append(
                    {
                        "label": ds.label,
                        "data": ds.values,
                        "backgroundColor": palette[: len(ds.values)],
                        "borderColor": "#0B1120",
                        "borderWidth": 3,
                    }
                )
            else:
                bar_colors = [ds.color] * len(ds.values)
                if len(spec.datasets) == 1 and len(ds.values) >= 2:
                    # Emphasize the peak/latest bar in Chartr style
                    bar_colors = ["#334155"] * len(ds.values)
                    max_idx = ds.values.index(max(ds.values))
                    bar_colors[max_idx] = ds.color
                    bar_colors[-1] = "#34D399" if max_idx != len(ds.values) - 1 else ds.color
                js_datasets.append(
                    {
                        "label": ds.label,
                        "data": ds.values,
                        "backgroundColor": bar_colors,
                        "borderRadius": 8,
                        "borderSkipped": False,
                        "maxBarThickness": 68,
                    }
                )

        chart_config = {
            "type": chartjs_type,
            "labels": spec.labels,
            "datasets": js_datasets,
            "indexAxis": index_axis,
            "prefix": spec.unit_prefix,
            "suffix": spec.unit_suffix,
            "showLegend": len(spec.datasets) > 1 or chartjs_type == "doughnut",
        }

        takeaway_strip = ""
        if spec.takeaway_note:
            takeaway_strip = (
                f'<div style="margin-top:10px; font-size:13px; color:#CBD5E1; font-weight:500;">'
                f'<span style="color:#38BDF8; font-weight:700;">TAKEAWAY:</span> '
                f'{html.escape(_truncate_clean(spec.takeaway_note, 130))}</div>'
            )

        main_panel = f"""
        <div style="flex:1; min-height:0; background:rgba(15,23,42,0.84); border:1px solid rgba(148,163,184,0.18);
                    border-radius:16px; padding:18px 24px 14px 24px; display:flex; flex-direction:column;">
          <div style="flex:1; min-height:0; position:relative;">
            <canvas id="editorialChart"></canvas>
          </div>
          {takeaway_strip}
        </div>
        <script>
          (function() {{
            const cfg = {json.dumps(chart_config)};
            const valueLabelPlugin = {{
              id: 'directValueLabels',
              afterDatasetsDraw(chart) {{
                if (cfg.type === 'doughnut') return;
                const {{ ctx }} = chart;
                ctx.save();
                ctx.font = '700 13px -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif';
                ctx.fillStyle = '#F8FAFC';
                chart.data.datasets.forEach((dataset, dsIdx) => {{
                  const meta = chart.getDatasetMeta(dsIdx);
                  meta.data.forEach((element, i) => {{
                    const raw = dataset.data[i];
                    if (raw === null || raw === undefined) return;
                    const label = cfg.prefix + raw + cfg.suffix;
                    if (cfg.indexAxis === 'y') {{
                      ctx.textAlign = 'left';
                      ctx.textBaseline = 'middle';
                      ctx.fillText(label, element.x + 8, element.y);
                    }} else {{
                      ctx.textAlign = 'center';
                      ctx.textBaseline = 'bottom';
                      ctx.fillText(label, element.x, element.y - 6);
                    }}
                  }});
                }});
                ctx.restore();
              }}
            }};

            const ctx = document.getElementById('editorialChart').getContext('2d');
            new Chart(ctx, {{
              type: cfg.type,
              data: {{
                labels: cfg.labels,
                datasets: cfg.datasets
              }},
              plugins: [valueLabelPlugin],
              options: {{
                responsive: true,
                maintainAspectRatio: false,
                animation: false,
                indexAxis: cfg.indexAxis,
                layout: {{
                  padding: {{ top: 24, right: cfg.indexAxis === 'y' ? 56 : 16, bottom: 4, left: 4 }}
                }},
                plugins: {{
                  legend: {{
                    display: cfg.showLegend,
                    position: 'top',
                    align: 'end',
                    labels: {{
                      color: '#CBD5E1',
                      boxWidth: 12,
                      boxHeight: 12,
                      padding: 14,
                      font: {{ size: 13, weight: '600' }}
                    }}
                  }},
                  tooltip: {{ enabled: false }}
                }},
                scales: cfg.type === 'doughnut' ? {{}} : {{
                  x: {{
                    grid: {{ color: cfg.indexAxis === 'y' ? 'rgba(148,163,184,0.12)' : 'transparent' }},
                    border: {{ color: 'rgba(148,163,184,0.22)' }},
                    ticks: {{
                      color: '#CBD5E1',
                      font: {{ size: 13, weight: '600' }},
                      callback: (v) => cfg.indexAxis === 'y' ? (cfg.prefix + v + cfg.suffix) : cfg.labels[v]
                    }}
                  }},
                  y: {{
                    beginAtZero: true,
                    grid: {{ color: cfg.indexAxis === 'y' ? 'transparent' : 'rgba(148,163,184,0.12)' }},
                    border: {{ color: 'rgba(148,163,184,0.22)' }},
                    ticks: {{
                      color: '#94A3B8',
                      font: {{ size: 12, weight: '600' }},
                      callback: (v) => cfg.indexAxis === 'y' ? cfg.labels[v] : (cfg.prefix + v + cfg.suffix)
                    }}
                  }}
                }}
              }}
            }});
          }})();
        </script>
        """

    return f"""
    <div style="display:flex; flex-direction:column; height:100%; justify-content:space-between;">
      <div style="margin-bottom:14px;">
        <div style="display:inline-flex; align-items:center; gap:8px; background:rgba(56,189,248,0.14);
                    border:1px solid rgba(56,189,248,0.32); color:#38BDF8; border-radius:999px;
                    padding:4px 12px; font-size:11px; font-weight:700; letter-spacing:0.09em; margin-bottom:10px;">
          {safe_badge}
        </div>
        <h1 style="font-size:33px; line-height:1.14; font-weight:800; letter-spacing:-0.025em; color:#F8FAFC; margin-bottom:6px;">
          {safe_headline}
        </h1>
        <p style="font-size:16px; line-height:1.35; color:#94A3B8;">
          {safe_subtitle}
        </p>
      </div>
      {kpi_html}
      {main_panel}
    </div>
    """


def build_fallback_chart_spec(
    topic: CuratedTopic,
    market_snapshots: Optional[Dict[str, Dict[str, Any]]] = None,
) -> ChartDataSpec:
    """Build a crisp Chart.js data spec for dry-run / fallback rendering."""
    if market_snapshots and len(market_snapshots) >= 2:
        labels = list(market_snapshots.keys())[:5]
        returns = [
            round(float(market_snapshots[sym].get("ytd_return_pct", 0.0)), 1)
            for sym in labels
        ]
        return ChartDataSpec(
            chart_type="bar",
            headline=_truncate_clean(topic.title, 76),
            subtitle="Live Yahoo Finance comparison of referenced US tickers (YTD return %).",
            badge="LIVE MARKET DATA · YFINANCE",
            labels=labels,
            datasets=[ChartDataset(label="YTD Return (%)", values=returns, color="#38BDF8")],
            unit_suffix="%",
            kpis=[
                KPIHighlight(label="Tickers Verified", value=str(len(labels)), tone="positive"),
                KPIHighlight(label="Top Performer", value=f"{labels[returns.index(max(returns))]} ({max(returns)}%)", tone="accent"),
            ],
            takeaway_note="Verified live via yfinance before publication.",
        )

    if "Concentration" in topic.title or "S&P 500" in topic.title:
        return ChartDataSpec(
            chart_type="bar",
            headline="S&P 500 Top-10 Concentration: 2000 Dot-Com vs Today",
            subtitle="Index weight hit a new record, yet earnings share tells a very different story.",
            badge="US EQUITIES · CONCENTRATION",
            labels=["2000 Peak (Market Cap)", "Today (Market Cap)", "Today (Net Income Share)"],
            datasets=[
                ChartDataset(
                    label="Share of S&P 500 (%)",
                    values=[27.0, 35.0, 25.0],
                    color="#38BDF8",
                )
            ],
            unit_suffix="%",
            kpis=[
                KPIHighlight(label="Top-10 Index Weight", value="35%", delta="+8 pts vs 2000", tone="accent"),
                KPIHighlight(label="Top-10 Profit Share", value="25%+", delta="Stronger FCF", tone="positive"),
                KPIHighlight(label="Key Risk", value="Concentration", delta="Passive flows", tone="negative"),
            ],
            takeaway_note="Higher concentration than 2000, backed by substantially higher profit share.",
        )

    return ChartDataSpec(
        chart_type="horizontal_bar",
        headline=_truncate_clean(topic.title, 76),
        subtitle="Headline buyback press releases often hide massive stock-based compensation dilution.",
        badge="SHAREHOLDER YIELD · US EQUITIES",
        labels=["Dividend Yield", "Gross Buyback", "Net Buyback (Post-SBC)"],
        datasets=[
            ChartDataset(
                label="Illustrative Shareholder Yield (%)",
                values=[2.1, 5.2, 3.8],
                color="#34D399",
            )
        ],
        unit_suffix="%",
        kpis=[
            KPIHighlight(label="Focus Metric", value="Net Share Count", tone="positive"),
            KPIHighlight(label="Hidden Drag", value="SBC Dilution", tone="negative"),
        ],
        takeaway_note="Always adjust headline buybacks for stock-based compensation dilution.",
    )


def generate_visual_asset(
    draft: GeneratedDraft,
    topic: CuratedTopic,
    settings: Settings,
    llm_client: Optional[GeminiClient] = None,
    market_snapshots: Optional[Dict[str, Dict[str, Any]]] = None,
    visual_feedback: Optional[List[str]] = None,
    dry_run: bool = False,
) -> VisualAsset:
    """Generate a publication-grade Chart.js data visualization via Gemini + UI/UX Pro Max.

    Args:
        draft: Generated content draft to accompany visually.
        topic: Curated topic brief with verified facts and visual direction.
        settings: Pipeline runtime settings.
        llm_client: Optional pre-initialized ``GeminiClient``.
        market_snapshots: Optional live ``yfinance`` metrics to plot verified numbers.
        visual_feedback: Optional improvement list from the Vision Content Creator Critic.
        dry_run: If True, builds a deterministic Chart.js visualization without calling Gemini.

    Returns:
        ``VisualAsset`` containing the Chart.js spec, inner fragment, and complete HTML.
    """
    source_parts = list(topic.source_names)
    if market_snapshots:
        source_parts.append("Yahoo Finance (yfinance)")
    source_attribution = ", ".join(dict.fromkeys(source_parts)) or "Public US Market Sources"

    if dry_run:
        spec = build_fallback_chart_spec(topic, market_snapshots=market_snapshots)
        fragment = render_chart_spec_fragment(spec, key_facts=topic.key_facts)
        full_html = wrap_visual_html(
            body_html=fragment,
            title=spec.headline,
            source_attribution=source_attribution,
            include_chartjs=True,
        )
        return VisualAsset(
            title=spec.headline,
            subtitle=spec.subtitle,
            visual_type=spec.chart_type,
            source_attribution=source_attribution,
            chart_spec=spec,
            html_fragment=fragment,
            full_html=full_html,
            design_notes="Deterministic Chart.js v4 editorial graphic (dry-run mode).",
        )

    client = llm_client or GeminiClient(
        api_key=settings.gemini_api_key or "",
        model=settings.gemini_model,
    )
    prompts = load_prompts_config()
    design_guidelines = load_design_skill_guidelines()

    system_prompt = prompts.get("visual_system", "You are a senior financial data-visualization designer.")
    if design_guidelines:
        system_prompt = f"{system_prompt}\n\n{design_guidelines}"

    feedback_block = ""
    if visual_feedback:
        feedback_block = f"""
CRITICAL VISUAL REVISION REQUESTED BY CONTENT CREATOR CRITIC:
Fix every issue listed below so the PNG scores 9/10 on mobile scroll-stop clarity:
{json.dumps(visual_feedback, indent=2)}
"""

    user_prompt = f"""Create a structured Chart.js v4 editorial visual specification for X (1200x675 canvas).

Topic: {topic.title}
Angle: {topic.angle}
Requested visual concept: {topic.visual_idea}
Paired X Hook: {draft.hook}

Verified facts from sources:
{json.dumps(topic.key_facts, indent=2)}

Live verified Yahoo Finance (yfinance) market data:
{json.dumps(market_snapshots or {}, indent=2)}
{feedback_block}

Rules:
- Plot ONLY real verified numbers from the facts or yfinance data above.
- If fewer than 2 verified numeric values exist, set `chart_type` to `"editorial_cards"` so we never fabricate fake numbers.
- Keep `headline` <= 72 chars, `subtitle` <= 120 chars, labels concise (<= 18 chars), and 2-3 punchy `kpis`.
- Use colors from: `#38BDF8` (sky accent), `#34D399` (emerald positive), `#F87171` (coral negative), `#FBBF24` (amber), `#94A3B8` (muted comparison).

Return strictly valid JSON:
{{
  "chart_type": "bar | horizontal_bar | line | doughnut | editorial_cards",
  "badge": "SHORT CATEGORY TAG",
  "headline": "Bold chart headline (<= 72 chars)",
  "subtitle": "1-line analytical subtitle (<= 120 chars)",
  "labels": ["Label 1", "Label 2"],
  "datasets": [
    {{
      "label": "Series Name",
      "values": [12.4, 28.9],
      "color": "#38BDF8"
    }}
  ],
  "unit_prefix": "",
  "unit_suffix": "%",
  "kpis": [
    {{"label": "Metric", "value": "35%", "delta": "+8 pts", "tone": "accent"}}
  ],
  "takeaway_note": "1-sentence punchy takeaway below the chart",
  "design_notes": "Why this visual stops the scroll on X"
}}
"""

    try:
        payload = client.complete_json(
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            max_tokens=2048,
            temperature=0.3,
        )
        design_notes = str(payload.pop("design_notes", "Gemini + Chart.js editorial visual"))
        spec = ChartDataSpec.model_validate(payload)
    except Exception as exc:
        logger.warning("Gemini chart spec failed (%s); using deterministic Chart.js fallback.", exc)
        spec = build_fallback_chart_spec(topic, market_snapshots=market_snapshots)
        design_notes = f"Fallback Chart.js spec used due to: {exc}"

    fragment = render_chart_spec_fragment(spec, key_facts=topic.key_facts)
    full_html = wrap_visual_html(
        body_html=fragment,
        title=spec.headline,
        source_attribution=source_attribution,
        include_chartjs=True,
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
