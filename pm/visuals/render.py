"""Renders ChartSpec objects to PNG with matplotlib. Data is fetched live (FRED / prices) or inline."""
from __future__ import annotations

from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import logging  # noqa: E402

logging.getLogger("matplotlib.font_manager").setLevel(logging.ERROR)
import matplotlib.dates as mdates  # noqa: E402
import matplotlib.pyplot as plt  # noqa: E402
import pandas as pd  # noqa: E402
from matplotlib.ticker import FuncFormatter  # noqa: E402

from .. import data  # noqa: E402
from ..config import get_config  # noqa: E402
from ..models import ChartSpec, Draft, SeriesSpec  # noqa: E402
from . import theme as T  # noqa: E402


def _fmt(kind: str):
    def f(v, _pos=None):
        if kind == "pct":
            return f"{v:.1f}%" if abs(v) < 10 else f"{v:.0f}%"
        if kind == "usd":
            if v == 0:
                return "$0"
            for div, suf in ((1e12, "T"), (1e9, "B"), (1e6, "M"), (1e3, "K")):
                if abs(v) >= div:
                    return f"${v / div:.1f}{suf}"
            return f"${v:,.0f}" if abs(v) >= 100 else f"${v:,.2f}"
        if kind == "x":
            return f"{v:.1f}x"
        return f"{v:,.0f}" if abs(v) >= 100 else f"{v:,.2f}"
    return f


def _series_data(s: SeriesSpec, start: str) -> pd.Series:
    if s.source == "fred":
        raw = data.fred_series(s.id, start)
    elif s.source == "price":
        raw = data.price_series(s.id, start)
    else:
        idx = [p[0] for p in s.points]
        try:
            idx = pd.to_datetime(idx, format="ISO8601")
        except (ValueError, TypeError):
            pass
        raw = pd.Series([p[1] for p in s.points], index=idx)
    return data.transform(raw, s.transform)


def _base_fig():
    plt.rcParams.update({
        "font.family": T.FONT_FAMILY,
        "axes.facecolor": T.SURFACE, "figure.facecolor": T.SURFACE,
        "text.color": T.TEXT, "axes.labelcolor": T.TEXT_2,
        "xtick.color": T.TEXT_2, "ytick.color": T.TEXT_2,
        "axes.edgecolor": T.GRID,
    })
    fig = plt.figure(figsize=(T.WIDTH_PX / T.DPI, T.HEIGHT_PX / T.DPI), dpi=T.DPI)
    return fig


def _frame(fig, spec: ChartSpec):
    brand = get_config().brand
    fig.text(0.055, 0.915, spec.title, fontsize=15, fontweight="bold", color=T.TEXT, va="bottom")
    if spec.subtitle:
        fig.text(0.055, 0.875, spec.subtitle, fontsize=9.5, color=T.TEXT_2, va="bottom")
    fig.text(0.055, 0.035, spec.source_note or "", fontsize=7.5, color=T.TEXT_2)
    fig.text(0.945, 0.035, f"{brand.get('name', '')}  {brand.get('handle', '')}".strip(),
             fontsize=7.5, color=T.TEXT_2, ha="right")


def _style_axes(ax, y_format: str):
    for side in ("top", "right", "left"):
        ax.spines[side].set_visible(False)
    ax.spines["bottom"].set_color(T.GRID)
    ax.grid(axis="y", color=T.GRID, linewidth=0.6)
    ax.set_axisbelow(True)
    ax.tick_params(length=0, labelsize=8)
    ax.yaxis.set_major_formatter(FuncFormatter(_fmt(y_format)))


def _line(fig, spec: ChartSpec):
    ax = fig.add_axes([0.07, 0.14, 0.73, 0.70])
    _style_axes(ax, spec.y_format)
    fmt = _fmt(spec.y_format)
    for i, s in enumerate(spec.series[: len(T.SERIES)]):
        ser = _series_data(s, spec.start)
        color = T.SERIES[i]
        ax.plot(ser.index, ser.values, color=color, linewidth=1.6, solid_capstyle="round")
        if spec.highlight_last and len(ser):
            x, y = ser.index[-1], ser.values[-1]
            ax.scatter([x], [y], s=28, color=color, edgecolor=T.SURFACE, linewidth=1.5, zorder=5)
            label = f"{s.label}  {fmt(y)}" if len(spec.series) > 1 else fmt(y)
            ax.annotate(label, (x, y), xytext=(8, 0), textcoords="offset points",
                        fontsize=8.5, color=T.TEXT, va="center", fontweight="bold")
    if spec.series and spec.series[0].source != "inline" or _is_dates(spec):
        loc = mdates.AutoDateLocator(minticks=4, maxticks=7)
        ax.xaxis.set_major_locator(loc)
        ax.xaxis.set_major_formatter(mdates.ConciseDateFormatter(loc))
    ax.margins(x=0.01)


def _is_dates(spec: ChartSpec) -> bool:
    try:
        pd.to_datetime([p[0] for p in spec.series[0].points])
        return True
    except (ValueError, TypeError, IndexError):
        return False


def _bar(fig, spec: ChartSpec):
    ax = fig.add_axes([0.07, 0.14, 0.86, 0.70])
    _style_axes(ax, spec.y_format)
    s = spec.series[0]
    ser = _series_data(s, spec.start)
    labels = [str(i.date()) if hasattr(i, "date") else str(i) for i in ser.index]
    colors = [T.SERIES[0] if v >= 0 else T.SERIES[1] for v in ser.values]
    bars = ax.bar(range(len(ser)), ser.values, color=colors, width=0.72, edgecolor=T.SURFACE, linewidth=1)
    ax.set_xticks(range(len(ser)), labels, fontsize=8, rotation=0 if len(ser) <= 8 else 45)
    ax.axhline(0, color=T.GRID, linewidth=0.8)
    if len(ser) <= 12:
        fmt = _fmt(spec.y_format)
        for b, v in zip(bars, ser.values):
            ax.annotate(fmt(v), (b.get_x() + b.get_width() / 2, v), xytext=(0, 4 if v >= 0 else -10),
                        textcoords="offset points", ha="center", fontsize=8, color=T.TEXT)


def _stat(fig, spec: ChartSpec):
    fig.text(0.5, 0.52, spec.stat_value, fontsize=64, fontweight="bold", color=T.SERIES[0], ha="center", va="center")
    fig.text(0.5, 0.30, spec.stat_label, fontsize=13, color=T.TEXT, ha="center", va="center", wrap=True)


def render_chart(spec: ChartSpec, out: Path) -> Path:
    fig = _base_fig()
    try:
        _frame(fig, spec)
        {"line": _line, "bar": _bar, "stat": _stat}[spec.kind](fig, spec)
        out.parent.mkdir(parents=True, exist_ok=True)
        fig.savefig(out, dpi=T.DPI, facecolor=T.SURFACE)
    finally:
        plt.close(fig)
    return out


def render_draft_charts(d: Draft, folder: Path) -> list[str]:
    """Renders every chart of a draft; returns warnings for charts that failed."""
    warnings = []
    for i, spec in enumerate(d.charts):
        name = f"chart-{i + 1}.png"
        try:
            render_chart(spec, folder / name)
            spec.file = name
        except Exception as exc:
            warnings.append(f"Chart {i + 1} failed to render ({exc}); post will go out without it")
            spec.file = ""
    return warnings
