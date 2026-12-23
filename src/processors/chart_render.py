"""Draws a checked ``ChartDataSpec`` as HTML, sized to be read on a phone.

X shows a 1080px wide image about 360px wide on a phone, so everything is divided by three:
the smallest text that matters is 32px (about 11px on screen). Bars, columns, shares and squares
are plain HTML; only lines use ECharts.
"""

from __future__ import annotations

import base64
import html
import json
import re
from functools import lru_cache
from typing import Any, Dict, List, Tuple

from src.processors.chart_data import is_time_label, parse_numbers, unit_scale
from src.processors.models import ChartDataSpec, VisualAsset
from src.utils.config import CONFIG_DIR
from src.utils.logger import get_logger

logger = get_logger(__name__)

VENDOR_DIR = CONFIG_DIR / "templates" / "vendor"
ECHARTS_BUNDLE_PATH = VENDOR_DIR / "echarts.min.js"
FONT_PATH = VENDOR_DIR / "inter-latin-wght-normal.woff2"

TALL_SIZE = (1080, 1350)
WIDE_SIZE = (1200, 675)
PADDING_X = 56

_TYPE = {
    "tall": {"headline": 74, "subtitle": 34, "label": 38, "value": 58, "tick": 32, "note": 34, "big": 132, "big_label": 36},
    "wide": {"headline": 50, "subtitle": 26, "label": 27, "value": 38, "tick": 24, "note": 25, "big": 84, "big_label": 26},
}
CONTEXT_GREY = "#A1A1AA"
TRACK_GREY = "#E4E4E7"


@lru_cache(maxsize=1)
def load_echarts_bundle() -> str:
    """The vendored Apache ECharts bundle (charts render offline)."""
    return ECHARTS_BUNDLE_PATH.read_text(encoding="utf-8")


@lru_cache(maxsize=1)
def font_face_css() -> str:
    """Inter, inlined so the image looks the same on every machine."""
    data = base64.b64encode(FONT_PATH.read_bytes()).decode("ascii")
    return (
        "@font-face{font-family:'Inter';font-weight:100 900;font-style:normal;"
        f"src:url(data:font/woff2;base64,{data}) format('woff2');}}"
    )


def truncate_clean(text: str, max_chars: int) -> str:
    """Cut on a word boundary with an ellipsis."""
    cleaned = " ".join((text or "").split())
    if len(cleaned) <= max_chars:
        return cleaned
    return cleaned[: max_chars - 1].rsplit(" ", 1)[0].rstrip(" ,;:-") + "…"


def format_value(value: float, spec: ChartDataSpec) -> str:
    """Shortest honest form: 3635 with suffix B -> $3.6T, 0.705 with suffix M -> $705K."""
    suffix = spec.unit_suffix or ""
    scale = unit_scale(spec)
    sign = "-" if value < 0 else ""
    magnitude = abs(value)
    if scale != 1.0:
        rest = re.sub(r"^\s*(trillion|billion|million|thousand|tn|bn|mn|[TBMK])(?![A-Za-z])", "", suffix, flags=re.I)
        magnitude *= scale
        for size, letter in ((1e12, "T"), (1e9, "B"), (1e6, "M"), (1e3, "K")):
            if magnitude >= size:
                return f"{sign}{spec.unit_prefix}{_digits(magnitude / size)}{letter}{rest}"
        return f"{sign}{spec.unit_prefix}{_digits(magnitude)}{rest}"
    if suffix and suffix[0].isalpha() and suffix not in {"x"}:
        suffix = f" {suffix}"
    if suffix == "%" and 1 <= magnitude < 10:
        # Rates are quoted to the hundredth: 4.98% must not become 5% beside a post that says 4.98%.
        return f"{sign}{f'{magnitude:.2f}'.rstrip('0').rstrip('.')}%"
    return f"{sign}{spec.unit_prefix}{_digits(magnitude, money=spec.unit_prefix == '$')}{suffix}"


def _digits(value: float, money: bool = False) -> str:
    if money and value < 100 and value != int(value):
        return f"{value:.2f}"
    if value >= 100:
        return f"{value:,.0f}"
    return f"{value:.1f}".rstrip("0").rstrip(".") if value >= 1 else f"{value:.2g}"


def choose_form(spec: ChartDataSpec) -> str:
    """Pick the shape from the data, whatever the model asked for."""
    if spec.chart_type == "waffle":
        return "waffle"
    values = spec.datasets[0].values
    chronological = all(is_time_label(label) for label in spec.labels)
    if spec.series_refs or (spec.chart_type in {"line", "area"} and chronological):
        return "line" if len(values) >= 5 or len(spec.datasets) > 1 else "columns"
    if spec.chart_type == "doughnut":
        return "share"
    if min(values) < 0:
        return "bars"
    if chronological and len(values) <= 6:
        return "columns"
    return "columns" if len(values) <= 3 else "bars"


def is_drawable(spec: ChartDataSpec) -> bool:
    """A chart needs shapes: at least two values, or one share of 100."""
    if spec.chart_type in {"none", "editorial_cards"} or not spec.datasets:
        return False
    if any(len(ds.values) != len(spec.labels) for ds in spec.datasets):
        return False
    return len(spec.labels) >= (1 if spec.chart_type == "waffle" else 2)


def dimensions_for(visual: ChartDataSpec | VisualAsset) -> Tuple[int, int]:
    """4:5 for the feed (posts, threads), 16:9 for article covers."""
    return WIDE_SIZE if visual.aspect_ratio == "16:9" else TALL_SIZE


def _focal_index(spec: ChartDataSpec) -> int:
    values = spec.datasets[0].values
    if spec.callout_index is not None and 0 <= spec.callout_index < len(values):
        return spec.callout_index
    return max(range(len(values)), key=lambda i: abs(values[i]))


def _text_width(text: str, size: float) -> float:
    """Rough width of bold Inter, enough to reserve room."""
    return sum(0.34 if c in ".,:;|!'il " else 0.92 if c in "%MW" else 0.66 for c in text) * size


def _bars(spec: ChartDataSpec, theme: Dict[str, Any], t: Dict[str, int], width: int) -> str:
    focal = _focal_index(spec)
    rows = sorted(
        ((lbl, val, i == focal) for i, (lbl, val) in enumerate(zip(spec.labels, spec.datasets[0].values))),
        key=lambda r: r[1],
        reverse=True,
    )
    values = [r[1] for r in rows]
    # Many rows: labels move to the left of the bars, so the bars stay thick.
    side_labels = len(rows) >= (4 if spec.aspect_ratio == "16:9" else 6)
    value_size = round(t["value"] * 0.82) if side_labels else t["value"]
    label_width = 0
    if side_labels:
        label_width = round(min(0.32 * width, max(_text_width(r[0], t["label"]) for r in rows)))
        width -= label_width + 20
    room = max(_text_width(format_value(v, spec), value_size) for v in values) + 24
    low, high = min(0.0, min(values)), max(0.0, max(values))
    # Keep room for the value after each bar, on the side where the bar grows.
    left_room = room if low < 0 else 0
    right_room = room if high > 0 else 0
    plot = width - left_room - right_room
    unit = plot / ((high - low) or 1)
    zero = left_room - low * unit
    # With losses and gains, a zero line inside each row (not across the labels) anchors the bars.
    axis = f'<div style="position:absolute;top:-6px;bottom:-6px;left:{zero - 2:.0f}px;width:4px;background:{theme["ink"]};"></div>' if low < 0 else ""
    out = []
    for label, value, is_focal in rows:
        length = max(abs(value) * unit, 4)
        color = theme["accent"] if is_focal else CONTEXT_GREY
        ink = theme["accent"] if is_focal else theme["ink"]
        if value >= 0:
            bar = f"left:{zero:.0f}px;border-radius:0 8px 8px 0;"
            text = f"left:{zero + length + 18:.0f}px;"
        else:
            bar = f"left:{zero - length:.0f}px;border-radius:8px 0 0 8px;"
            text = f"right:{width - zero + length + 18:.0f}px;"
        out.append(
            f'<div class="bar-row{" side" if side_labels else ""}"><div class="bar-label" style="font-size:{t["label"]}px;{f"width:{label_width}px;" if side_labels else ""}">{html.escape(truncate_clean(label, 40))}</div>'
            f'<div class="bar-track"><div class="mark" style="position:absolute;top:0;bottom:0;{bar}width:{length:.0f}px;background:{color};"></div>'
            f'<div class="bar-value" style="{text}font-size:{value_size}px;color:{ink};">{html.escape(format_value(value, spec))}</div>{axis}</div></div>'
        )
    return f'<div class="bars">{"".join(out)}</div>'


def _columns(spec: ChartDataSpec, theme: Dict[str, Any], t: Dict[str, int], width: int) -> str:
    values = spec.datasets[0].values
    focal, top = _focal_index(spec), max(values) or 1
    value_size = t["value"] if len(values) > 3 else round(t["value"] * 1.35)
    widest = max(_text_width(format_value(v, spec), 1) for v in values)
    value_size = min(value_size, int(0.94 * width / len(values) / widest))
    out = []
    for i, (label, value) in enumerate(zip(spec.labels, values)):
        color = theme["accent"] if i == focal else CONTEXT_GREY
        ink = theme["accent"] if i == focal else theme["ink"]
        out.append(
            '<div class="col"><div class="col-plot">'
            f'<div class="col-value" style="font-size:{value_size}px;color:{ink};">{html.escape(format_value(value, spec))}</div>'
            f'<div class="mark" style="flex:0 1 {max(value / top * 100, 0.6):.2f}%;background:{color};border-radius:8px 8px 0 0;"></div></div>'
            f'<div class="col-label" style="font-size:{t["label"]}px;border-top:3px solid {theme["ink"]};">{html.escape(truncate_clean(label, 40))}</div></div>'
        )
    # The labels sit on one shared row so every column starts from the same baseline.
    return f'<div class="cols" style="grid-template-columns:repeat({len(values)},1fr);--value:{value_size}px;">{"".join(out)}</div>'


def _share(spec: ChartDataSpec, theme: Dict[str, Any], t: Dict[str, int]) -> str:
    """One full-width bar cut into shares, tall enough to hold its own labels."""
    focal = _focal_index(spec)
    pairs = sorted(enumerate(zip(spec.labels, spec.datasets[0].values)), key=lambda p: p[1][1], reverse=True)
    greys = iter(["#71717A", "#A1A1AA", "#C4C4CC", "#D4D4D8", "#E4E4E7", "#ECECEF", "#F1F1F3"])
    out = []
    for i, (label, value) in pairs:
        color = theme["accent"] if i == focal else next(greys)
        out.append(
            f'<div class="share-row" style="flex:{max(value, 7):.2f} 1 0;"><div class="mark share-block" style="background:{color};"></div>'
            f'<div class="share-text"><span style="font-size:{t["value"]}px;font-weight:800;color:{theme["accent"] if i == focal else theme["ink"]};">'
            f'{html.escape(format_value(value, spec))}</span><span style="font-size:{t["label"]}px;font-weight:600;">{html.escape(truncate_clean(label, 34))}</span></div></div>'
        )
    return f'<div class="share">{"".join(out)}</div>'


def _waffle(spec: ChartDataSpec, theme: Dict[str, Any], t: Dict[str, int]) -> str:
    """100 squares: the most literal picture of a percentage."""
    value = spec.datasets[0].values[0]
    filled = max(1, min(100, round(value)))
    # Filled from the bottom, like a level rising.
    squares = "".join(
        f'<i class="mark" style="background:{theme["accent"] if (9 - r) * 10 + c < filled else TRACK_GREY};"></i>'
        for r in range(10)
        for c in range(10)
    )
    return (
        '<div class="waffle-wrap"><div class="waffle-head">'
        f'<span style="font-size:{round(t["big"] * 1.25)}px;font-weight:800;letter-spacing:-0.04em;line-height:0.9;color:{theme["accent"]};">{html.escape(format_value(value, spec))}</span>'
        f'<span style="font-size:{t["label"]}px;font-weight:600;line-height:1.2;">{html.escape(truncate_clean(spec.labels[0], 60))}</span></div>'
        f'<div class="waffle">{squares}</div></div>'
    )


def build_line_option(spec: ChartDataSpec, theme: Dict[str, Any], t: Dict[str, int]) -> Dict[str, Any]:
    """ECharts option for one to three lines in the same unit."""
    single = len(spec.datasets) == 1
    everything = [v for ds in spec.datasets for v in ds.values]
    # Start at zero when the data is close to it; otherwise zoom on the movement (and draw no area).
    from_zero = min(everything) >= 0 and min(everything) <= 0.45 * max(everything)
    room = max(_text_width(format_value(ds.values[-1], spec), t["value"]) for ds in spec.datasets) + 34
    series = []
    for i, ds in enumerate(spec.datasets[:3]):
        color = theme["accent"] if single else theme["palette"][i]
        last = len(ds.values) - 1
        opening = ds.values[: max(2, len(ds.values) // 6)]
        rising = sum(opening) / len(opening) >= ds.values[0]
        marks = [
            {
                "coord": [0, ds.values[0]],
                "symbolSize": 18,
                "label": {
                    "show": single,
                    "formatter": format_value(ds.values[0], spec),
                    # On the side the line leaves free.
                    "position": [14, 26] if rising else [14, -t["label"] - 8],
                    "color": theme["ink"],
                    "fontSize": t["label"],
                    "fontWeight": 700,
                },
            },
            {"coord": [last, ds.values[-1]], "symbolSize": 26, "label": {"show": False}},
        ]
        series.append({
            "name": ds.label,
            "type": "line",
            "data": ds.values,
            "showSymbol": False,
            "lineStyle": {"width": 8, "color": color, "cap": "round", "join": "round"},
            "itemStyle": {"color": color},
            "endLabel": {
                "show": True,
                "formatter": format_value(ds.values[-1], spec),
                "color": color,
                "fontSize": t["value"],
                "fontWeight": 800,
                "distance": 18,
            },
            "labelLayout": {"moveOverlap": "shiftY"},
            "markPoint": {"symbol": "circle", "silent": True, "itemStyle": {"color": color, "borderColor": theme["canvas_bg"], "borderWidth": 4}, "data": marks},
            **({"areaStyle": {"color": color, "opacity": 0.12}} if single and from_zero else {}),
        })
    if spec.reference_value is not None:
        series[0]["markLine"] = {
            "silent": True,
            "symbol": "none",
            "lineStyle": {"color": theme["muted"], "type": "dashed", "width": 3},
            "label": {"formatter": truncate_clean(spec.reference_label, 28), "position": "insideStartTop", "fontSize": t["tick"], "fontWeight": 600, "color": theme["muted"]},
            "data": [{"yAxis": spec.reference_value}],
        }
    return {
        "animation": False,
        "textStyle": {"fontFamily": "Inter, Arial, sans-serif"},
        "legend": {
            "show": not single,
            "top": 0,
            "left": 0,
            "orient": "vertical",
            "icon": "roundRect",
            "itemWidth": 34,
            "itemHeight": 16,
            "itemGap": 12,
            "textStyle": {"color": theme["ink"], "fontSize": t["label"] - 4, "fontWeight": 600},
        },
        "grid": {
            "top": 40 if single else 40 + len(spec.datasets) * (t["label"] + 14),
            "left": 6,
            "right": round(room),
            "bottom": 6,
            "containLabel": True,
        },
        "xAxis": {
            "type": "category",
            "data": spec.labels,
            "boundaryGap": False,
            "axisLine": {"onZero": False, "lineStyle": {"color": theme["ink"], "width": 3}},
            "axisTick": {"show": False},
            "axisLabel": {"color": theme["ink"], "fontSize": t["tick"], "fontWeight": 600, "margin": 18, "alignMinLabel": "left", "alignMaxLabel": "right"},
        },
        "yAxis": {
            "type": "value",
            "scale": not from_zero,
            "splitNumber": 4,
            "axisLine": {"show": False},
            "axisTick": {"show": False},
            "splitLine": {"lineStyle": {"color": theme["rule_color"], "width": 2}},
            "axisLabel": {"color": theme["muted"], "fontSize": t["tick"], "fontWeight": 500},
        },
        "series": series,
    }


def _line(spec: ChartDataSpec, theme: Dict[str, Any], t: Dict[str, int]) -> str:
    option = json.dumps(build_line_option(spec, theme, t)).replace("</", "<\\/")
    axis = json.dumps([spec.unit_prefix, spec.unit_suffix]).replace("</", "<\\/")
    ticks = json.dumps(sorted({0, round((len(spec.labels) - 1) / 2), len(spec.labels) - 1}))
    return f"""
    <div id="editorialChart" class="mark" style="flex:1;min-height:0;width:100%;"></div>
    <script>
      document.addEventListener('DOMContentLoaded', async () => {{
        await document.fonts.ready;
        const el = document.getElementById('editorialChart');
        const [prefix, suffix] = {axis};
        const option = {option};
        const ticks = {ticks};
        option.xAxis.axisLabel.interval = (i) => ticks.includes(i);
        option.yAxis.axisLabel.formatter = (v) => (v < 0 ? '-' : '') + prefix + Math.abs(v).toLocaleString('en-US') + suffix;
        echarts.init(el, null, {{ renderer: 'svg', width: el.clientWidth, height: el.clientHeight }}).setOption(option);
      }});
    </script>"""


def _redundant_big_number(spec: ChartDataSpec) -> bool:
    """The big number earns its place only if no mark already shows it."""
    wanted = parse_numbers(spec.big_number)
    drawn = [n.value for ds in spec.datasets for v in ds.values for n in parse_numbers(format_value(v, spec))]
    return not wanted or any(abs(abs(d) - wanted[0].value) <= 0.05 * abs(d) for d in drawn)


def render_chart_fragment(spec: ChartDataSpec, theme: Dict[str, Any]) -> str:
    """Headline, unit line, chart filling the canvas, optional one-line note."""
    if not is_drawable(spec):
        raise ValueError("This spec has no data to draw.")
    width, _ = dimensions_for(spec)
    t = _TYPE["wide" if spec.aspect_ratio == "16:9" else "tall"]
    form = choose_form(spec)
    if form == "waffle":
        plot = _waffle(spec, theme, t)
    elif form == "line":
        plot = _line(spec, theme, t)
    elif form == "share":
        plot = _share(spec, theme, t)
    elif form == "columns":
        plot = _columns(spec, theme, t, width - 2 * PADDING_X)
    else:
        plot = _bars(spec, theme, t, width - 2 * PADDING_X)

    headline = truncate_clean(spec.headline, 90)
    headline_size = t["headline"] if len(headline) <= 60 else round(t["headline"] * 0.84)
    big = ""
    if spec.big_number and form != "waffle" and not _redundant_big_number(spec):
        big = (
            f'<div style="display:flex;align-items:center;gap:26px;margin-top:22px;">'
            f'<span style="font-size:{t["big"]}px;line-height:0.95;font-weight:800;letter-spacing:-0.04em;color:{theme["accent"]};">{html.escape(truncate_clean(spec.big_number, 9))}</span>'
            f'<span style="font-size:{t["big_label"]}px;line-height:1.15;font-weight:600;max-width:420px;">{html.escape(truncate_clean(spec.big_number_label, 42))}</span></div>'
        )
    note = ""
    if spec.takeaway_note:
        note = f'<p style="margin-top:22px;font-size:{t["note"]}px;line-height:1.3;font-weight:500;">{html.escape(truncate_clean(spec.takeaway_note, 110))}</p>'
    return f"""
    <h1 style="font-family:{theme['headline_font']};font-size:{headline_size}px;line-height:1.06;font-weight:800;letter-spacing:-0.03em;text-wrap:balance;">{html.escape(headline)}</h1>
    <p style="margin-top:16px;font-size:{t['subtitle']}px;line-height:1.3;color:{theme['muted']};font-weight:500;">{html.escape(truncate_clean(spec.subtitle, 110))}</p>
    {big}
    <div class="plot">{plot}</div>
    {note}
    """
