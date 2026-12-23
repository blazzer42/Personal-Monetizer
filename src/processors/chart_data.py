"""Evidence for charts: which numbers may be drawn, and the gate that refuses the others.

The model never has the last word on a number. It may only point at evidence collected here
(a sentence of a source, a verified data point, a Yahoo Finance metric) or ask for an official
time series, whose values are filled in by code. ``check_spec`` then compares every drawn value
and every number in the chart text with that evidence, and refuses points that cannot be compared.
"""

from __future__ import annotations

import csv
import io
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from itertools import permutations
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

import requests

from src.processors.models import ChartDataset, ChartDataSpec, CuratedTopic
from src.scrapers.models import RawPost
from src.utils.logger import get_logger

logger = get_logger(__name__)

FRED_CSV_URL = "https://fred.stlouisfed.org/graph/fredgraph.csv"
MAX_TEXT_ITEMS = 60
MAX_SOURCE_CHARS = 16000
# 20 years of months: every peak is drawn.
MAX_LINE_POINTS = 240
MAX_BARS = 8


@dataclass(frozen=True)
class FredSeries:
    code: str
    name: str
    unit: str
    keywords: str
    yoy: bool = False


# Official US series, free and without a key. ``yoy`` turns an index into its yearly change.
FRED_CATALOG: Tuple[FredSeries, ...] = (
    FredSeries("MORTGAGE30US", "30-year US mortgage rate", "%", r"mortgage|home ?buy|housing|homeowner"),
    FredSeries("DGS10", "10-year US Treasury yield", "%", r"treasur|10-year|bond|yield|mortgage|interest rate"),
    FredSeries("FEDFUNDS", "US Fed funds rate", "%", r"\bfed\b|federal reserve|rate cut|rate hike|interest rate"),
    FredSeries("CPIAUCSL", "US inflation (CPI, yearly change)", "%", r"inflation|\bcpi\b|cost of living|consumer price", True),
    FredSeries("CUSR0000SAF11", "US grocery prices (yearly change)", "%", r"grocer|food price|supermarket", True),
    FredSeries("CUSR0000SEHA", "US rent (CPI, yearly change)", "%", r"\brent|tenant", True),
    FredSeries("CSUSHPINSA", "US home prices (yearly change)", "%", r"home price|house price|housing", True),
    FredSeries("UNRATE", "US unemployment rate", "%", r"unemploy|jobless|layoff|labor market|jobs report"),
    FredSeries("CES0500000003", "US hourly pay (yearly change)", "%", r"wage|salary|salaries|paycheck|hourly pay", True),
    FredSeries("PSAVERT", "US personal saving rate", "%", r"saving rate|savings|household saving"),
    FredSeries("DRCCLACBS", "US credit card delinquency rate", "%", r"credit card|delinquen|consumer debt"),
    FredSeries("TERMCBCCALLNS", "US credit card interest rate", "%", r"credit card|\bapr\b"),
    FredSeries("GASREGW", "US gasoline price per gallon", "$", r"gasoline|gas price|at the pump"),
    FredSeries("DCOILWTICO", "WTI oil price per barrel", "$", r"\boil\b|crude|opec|barrel"),
    FredSeries("GFDEGDQ188S", "US federal debt, % of GDP", "%", r"national debt|federal debt|deficit"),
)

# Metrics of a Yahoo snapshot that make sense on a chart, with their unit.
MARKET_METRICS: Dict[str, Tuple[str, str]] = {
    "ytd_return_pct": ("return since January 1", "%"),
    "one_year_return_pct": ("return over the past year", "%"),
    "market_cap_billions": ("market value, in billions", "$"),
    "trailing_pe": ("price/earnings ratio", "x"),
    "profit_margin_pct": ("profit margin", "%"),
    "price_usd": ("share price", "$"),
}


@dataclass(frozen=True)
class Number:
    value: float
    unit: str  # "%", "$" or ""


@dataclass
class EvidenceItem:
    ref: str
    text: str
    source: str
    unit: str = ""
    numbers: List[Number] = field(default_factory=list)
    metric: str = ""


@dataclass
class TimeSeries:
    ref: str
    name: str
    unit: str
    source: str
    points: List[Tuple[datetime, float]]

    def since(self, year: Optional[int]) -> List[Tuple[datetime, float]]:
        kept = [p for p in self.points if year is None or p[0].year >= year]
        return kept if len(kept) >= 3 else self.points

    def rebased(self, window: List[Tuple[datetime, float]]) -> List[Tuple[datetime, float]]:
        """Share prices are "% since the start": restart from zero at the start of ``window``."""
        if not self.ref.startswith("PRICE:"):
            return window
        base = 1 + window[0][1] / 100
        return [(d, round(((1 + v / 100) / base - 1) * 100, 1)) for d, v in window]

    def summary(self) -> str:
        """Range, latest value and the extremes of the last 1, 5, 10 and 20 years, for the model."""

        def show(p: Tuple[datetime, float]) -> str:
            return f"{p[1]:g} ({p[0]:%b %Y})"

        pts = self.points
        lines = [f"{self.ref} = {self.name}, unit {self.unit}. Covers {pts[0][0]:%Y} to {pts[-1][0]:%b %Y}. Latest {show(pts[-1])}."]
        for years in (1, 5, 10, 20):
            window = [p for p in pts if (pts[-1][0] - p[0]).days <= years * 365.25 + 20]
            if len(window) < 3 or (pts[-1][0] - pts[0][0]).days < (years - 1) * 365.25:
                break
            window = self.rebased(window)
            lines.append(
                f"Since {window[0][0].year}: start {show(window[0])}, "
                f"low {show(min(window, key=lambda p: p[1]))}, high {show(max(window, key=lambda p: p[1]))}."
            )
        return " ".join(lines)


@dataclass
class ChartEvidence:
    items: Dict[str, EvidenceItem] = field(default_factory=dict)
    series: Dict[str, TimeSeries] = field(default_factory=dict)
    # The articles themselves: dates and definitions are often outside the sentence with the number.
    source_text: str = ""

    def prompt_block(self) -> str:
        lines = [f"[{i.ref}] ({i.source}) {i.text}" for i in self.items.values()]
        lines += [f"[{s.ref}] ({s.source}) {s.summary()}" for s in self.series.values()]
        return "\n".join(lines)

    def __bool__(self) -> bool:
        return bool(self.items or self.series)


# --------------------------------------------------------------------------- numbers

_NUMBER_RE = re.compile(
    r"(?P<cur>[$€£])?\s?(?P<num>(?<![\w.])\d{1,3}(?:,\d{3})+(?:\.\d+)?|(?<![\w.])\d+(?:\.\d+)?|(?<=[$€£])\d+(?:\.\d+)?)"
    # Single letters must touch the number: "$5M" is money, "30 B300 chips" is not.
    r"(?:(?P<scale>\s?(?:trillion|billion|million|thousand|tn|bn|mn)|[TBMK])(?![A-Za-z0-9]))?"
    r"\s?(?P<pct>%|percent\b|per cent\b|pct\b)?",
    re.IGNORECASE,
)
_SCALES = {
    "trillion": 1e12, "tn": 1e12, "t": 1e12,
    "billion": 1e9, "bn": 1e9, "b": 1e9,
    "million": 1e6, "mn": 1e6, "m": 1e6,
    "thousand": 1e3, "k": 1e3,
}
# Digits that are part of a name, not a claim.
_NAME_RE = re.compile(
    r"S&P\s?\d+|(?:Nasdaq|Russell|Fortune|FTSE|CAC|DAX|Dow)[\s-]?\d+|\b\d+[- ](?:year|yr)[- ](?:US |U\.S\. |fixed|mortgage|treasur|bond|yield|note)\w*"
    r"|\btop[- ]\d+(?:\.\d+)?%?|\b\d+-\d+\b|\bQ[1-4]\b|\b\d{1,2}(?:st|nd|rd|th)\b",
    re.IGNORECASE,
)


def parse_numbers(text: str) -> List[Number]:
    """Every number in ``text`` as an absolute value with its unit ("$1.2 billion" -> 1.2e9 $)."""
    found: List[Number] = []
    for m in _NUMBER_RE.finditer(text or ""):
        value = float(m.group("num").replace(",", ""))
        scale = (m.group("scale") or "").strip().lower()
        value *= _SCALES.get(scale, 1.0)
        found.append(Number(value, "%" if m.group("pct") else ("$" if m.group("cur") else "")))
    return found


def _with_unit(value: float, unit: str) -> Number:
    """Read a free-text unit: "$B", "billion USD", "USD billions", "%", "percent"."""
    scale = re.search(r"\b(trillion|billion|million|thousand)s?\b|(?<![A-Za-z])(tn|bn|mn|[TBMK])(?![A-Za-z])", unit, re.IGNORECASE)
    factor = _SCALES[(scale.group(1) or scale.group(2)).lower()] if scale else 1.0
    kind = "%" if re.search(r"%|percent", unit, re.I) else ("$" if re.search(r"\$|\busd\b|dollar", unit, re.I) else "")
    return Number(value * factor, kind)


def _decimals(value: float) -> int:
    text = f"{value:.4f}".rstrip("0")
    return len(text.split(".")[1]) if "." in text else 0


def same_number(shown: float, known: float) -> bool:
    """True when ``shown`` is ``known`` or an honest rounding of it (never more than 3% away)."""
    if known == shown:
        return True
    gap = abs(shown - known)
    if gap > 0.03 * abs(known):
        return False
    if gap <= 0.005 * abs(known):
        return True
    return round(known, _decimals(shown)) == shown


def unit_scale(spec: ChartDataSpec) -> float:
    """Multiplier hidden in the unit suffix ("B" means the values are billions)."""
    word = re.match(r"\s*(trillion|billion|million|thousand|tn|bn|mn|[TBMK])(?![A-Za-z])", spec.unit_suffix or "", re.I)
    return _SCALES[word.group(1).lower()] if word else 1.0


# --------------------------------------------------------------------------- collection


def _monthly(points: List[Tuple[datetime, float]]) -> List[Tuple[datetime, float]]:
    """Keep the last observation of each month."""
    by_month: Dict[Tuple[int, int], Tuple[datetime, float]] = {}
    for p in points:
        by_month[(p[0].year, p[0].month)] = p
    return list(by_month.values())


def parse_fred_csv(text: str, entry: FredSeries) -> List[Tuple[datetime, float]]:
    rows = list(csv.reader(io.StringIO(text)))
    points: List[Tuple[datetime, float]] = []
    for row in rows[1:]:
        if len(row) < 2 or row[1].strip() in {"", "."}:
            continue
        points.append((datetime.strptime(row[0], "%Y-%m-%d"), float(row[1])))
    points = _monthly(points)
    if not entry.yoy:
        return [(d, round(v, 2)) for d, v in points]
    index = {(d.year, d.month): v for d, v in points}
    return [
        (d, round((v / index[(d.year - 1, d.month)] - 1) * 100, 1))
        for d, v in points
        if index.get((d.year - 1, d.month))
    ]


def fetch_fred_series(entry: FredSeries) -> Optional[TimeSeries]:
    try:
        response = requests.get(FRED_CSV_URL, params={"id": entry.code}, timeout=15)
        response.raise_for_status()
        points = parse_fred_csv(response.text, entry)
    except Exception as exc:  # a missing series only means fewer options for the chart
        logger.warning("FRED series %s unavailable: %s", entry.code, exc)
        return None
    if len(points) < 6:
        return None
    return TimeSeries(f"FRED:{entry.code}", entry.name, entry.unit, "FRED", points)


def fetch_price_history(symbol: str, name: str) -> Optional[TimeSeries]:
    """Five years of month-end prices, expressed as % change since the first month."""
    try:
        import yfinance as yf

        closes = yf.Ticker(symbol).history(period="5y", interval="1mo")["Close"].dropna()
        raw = [(datetime(d.year, d.month, 1), float(v)) for d, v in closes.items()]
    except Exception as exc:
        logger.warning("Price history of %s unavailable: %s", symbol, exc)
        return None
    if len(raw) < 6 or not raw[0][1]:
        return None
    base = raw[0][1]
    points = [(d, round((v / base - 1) * 100, 1)) for d, v in _monthly(raw)]
    return TimeSeries(f"PRICE:{symbol}", f"{name} share price, change since {raw[0][0]:%b %Y}", "%", "Yahoo Finance", points)


def _sentences(text: str) -> Iterable[str]:
    for part in re.split(r"(?<=[.!?])\s+|\n+", text or ""):
        cleaned = " ".join(part.split())
        if cleaned:
            yield cleaned[:320]


def collect_chart_evidence(
    topic: CuratedTopic,
    source_posts: Sequence[RawPost] = (),
    market_snapshots: Optional[Dict[str, Dict[str, Any]]] = None,
    fetch_series: bool = True,
) -> ChartEvidence:
    """Gather everything a chart about ``topic`` is allowed to draw."""
    evidence = ChartEvidence()

    def add(ref: str, text: str, source: str, unit: str = "", numbers: Optional[List[Number]] = None, metric: str = "") -> None:
        evidence.items[ref] = EvidenceItem(ref, text, source, unit, numbers or parse_numbers(text), metric)

    # Verified figures attached to the idea by the research step.
    for idx, point in enumerate(getattr(topic, "data_points", None) or [], start=1):
        unit = str(point.unit or "")
        host = re.sub(r"^https?://(www\.)?", "", str(point.source_url or "")).split("/")[0]
        text = f"{point.label}: {point.value:g} {unit}".strip()
        add(f"D{idx}", text, host or ", ".join(topic.source_names[:1]) or "source", numbers=[_with_unit(point.value, unit)])

    wanted = set(topic.source_post_ids)
    referenced = [p for p in source_posts if p.id in wanted or p.source == "web"] or list(source_posts)
    evidence.source_text = "\n\n".join(f"{p.title}\n{p.content}" for p in referenced)[:MAX_SOURCE_CHARS]
    seq = 0
    for post in referenced:
        for sentence in dict.fromkeys([post.title, *_sentences(post.content)]):
            # Forum counters ("192 points, 29 comments") are not data.
            if seq >= MAX_TEXT_ITEMS or "Hacker News trending" in sentence or "ycombinator.com" in sentence:
                continue
            if parse_numbers(_NAME_RE.sub(" ", sentence)):
                seq += 1
                add(f"S{seq}", sentence, post.author_or_subreddit)

    # Key facts are written by a model: keep one only if all its figures are in the sources above.
    known = [n for item in evidence.items.values() for n in item.numbers]
    for idx, fact in enumerate(topic.key_facts, start=1):
        figures = parse_numbers(_NAME_RE.sub(" ", fact))
        if figures and all(any(same_number(f.value, k.value) and f.unit in {k.unit, ""} for k in known) for f in figures):
            add(f"F{idx}", fact, ", ".join(topic.source_names[:2]) or "source")

    for symbol, snap in (market_snapshots or {}).items():
        for metric, (meaning, unit) in MARKET_METRICS.items():
            value = snap.get(metric)
            if isinstance(value, (int, float)):
                scale = 1e9 if metric == "market_cap_billions" else 1.0
                add(
                    f"M:{symbol}.{metric}",
                    f"{snap.get('name') or symbol}: {meaning} = {value:g}{unit if unit != '$' else ' USD'}",
                    "Yahoo Finance",
                    unit=unit,
                    numbers=[Number(value * scale, unit if unit in {"%", "$"} else "")],
                    metric=metric,
                )

    if fetch_series:
        haystack = " ".join([topic.title, topic.angle, topic.visual_idea, *topic.key_facts, *(p.title for p in referenced)])
        for entry in [e for e in FRED_CATALOG if re.search(e.keywords, haystack, re.IGNORECASE)][:4]:
            found = fetch_fred_series(entry)
            if found:
                evidence.series[found.ref] = found
        for symbol, snap in list((market_snapshots or {}).items())[:3]:
            found = fetch_price_history(symbol, str(snap.get("name") or symbol))
            if found:
                evidence.series[found.ref] = found
    return evidence


# --------------------------------------------------------------------------- series -> chart


def _thin(points: List[Any], limit: int) -> List[Any]:
    if len(points) <= limit:
        return points
    step = (len(points) - 1) / (limit - 1)
    return [points[round(i * step)] for i in range(limit)]


def fill_series(spec: ChartDataSpec, evidence: ChartEvidence) -> List[str]:
    """Replace labels and values of a series chart with the fetched data. Returns the problems."""
    chosen = [evidence.series[r] for r in spec.series_refs if r in evidence.series][:3]
    if len(chosen) != len(spec.series_refs):
        return [f"series_refs must be among: {', '.join(evidence.series) or 'none available'}."]
    if len({s.unit for s in chosen}) > 1:
        return ["Series with different units cannot share one chart. Keep one unit."]
    windows = [{(d.year, d.month): v for d, v in s.since(spec.start_year)} for s in chosen]
    months = sorted(set.intersection(*(set(w) for w in windows)))
    if len(months) < 3:
        return ["These series have no common period."]
    if all(s.ref.startswith("PRICE:") for s in chosen):
        # A window that starts later needs its own zero, else "change since" would be wrong.
        windows = [
            {(d.year, d.month): v for d, v in series.rebased([(datetime(*m, 1), w[m]) for m in months])}
            for series, w in zip(chosen, windows)
        ]
        start = f"{datetime(*months[0], 1):%b %Y}"
        names = [s.name.split(" share price")[0] for s in chosen]
        spec.subtitle = f"Share price change since {start}, %"
    else:
        names = [s.name for s in chosen]
        if len(chosen) == 1:
            spec.subtitle = chosen[0].name if "%" in chosen[0].name else f"{chosen[0].name}, {chosen[0].unit}"
    months = _thin(months, MAX_LINE_POINTS)
    spec.chart_type = "line"
    spec.labels = [f"{datetime(y, m, 1):%b %Y}" for y, m in months]
    spec.datasets = [ChartDataset(label=n, values=[w[m] for m in months]) for n, w in zip(names, windows)]
    spec.point_refs = []
    spec.unit_prefix = "$" if chosen[0].unit == "$" else ""
    spec.unit_suffix = "%" if chosen[0].unit == "%" else ""
    return []


# --------------------------------------------------------------------------- the gate


def _allowed_in_text(spec: ChartDataSpec, evidence: ChartEvidence) -> List[float]:
    """Numbers the chart text may state: cited evidence, plus simple arithmetic on drawn values."""
    scale = unit_scale(spec)
    allowed: List[float] = [n.value for r in spec.point_refs if r in evidence.items for n in evidence.items[r].numbers]
    for ds in spec.datasets:
        values = [v * scale for v in ds.values]
        allowed += values + [abs(v) for v in values]
        keys = values if len(values) <= MAX_BARS else [values[0], values[-1], min(values), max(values)]
        for a, b in permutations(keys, 2):
            allowed.append(abs(a - b))
            if b:
                allowed += [abs(a / b), abs(a / b - 1) * 100, abs(a / b) * 100]
        if len(values) <= MAX_BARS:
            allowed.append(sum(values))
    return allowed


def unsupported_numbers(text: str, spec: ChartDataSpec, evidence: ChartEvidence) -> List[str]:
    """Numbers written in ``text`` that neither the evidence nor the drawn values support."""
    stripped = _NAME_RE.sub(" ", text or "")
    allowed = _allowed_in_text(spec, evidence)
    context = " ".join([*spec.labels, *(evidence.items[r].text for r in spec.point_refs if r in evidence.items)])
    years = {int(y) for y in re.findall(r"\b(?:19|20)\d{2}\b", context)}
    years.add(datetime.now(timezone.utc).year)
    if spec.start_year and spec.series_refs and spec.labels:
        years.add(spec.start_year)
    bad = []
    for number in parse_numbers(stripped):
        is_year = number.unit == "" and number.value == int(number.value) and 1900 <= number.value <= 2100
        if is_year and int(number.value) in years:
            continue
        if number.unit == "" and number.value in {1, 100}:
            continue
        if any(same_number(number.value, abs(a)) or round(abs(a)) == number.value and abs(a) >= 3 for a in allowed):
            continue
        bad.append(f"{number.value:g}{number.unit}")
    return bad


# What a percentage change is counted from.
_BASES: Dict[str, str] = {
    "from the peak": r"\b(?:from|since|below|off|under)\s+(?:[\w'-]+\s+){0,3}(?:peaks?|highs?)\b"
    r"|\bpeak[- ](?:decline|drop|fall|loss|to[- ]trough)",
    "over one year": r"\byear[- ](?:over|on)[- ]year\b|\byoy\b|\by/y\b|\ba year (?:ago|earlier|before)\b"
    r"|\b(?:in|over) (?:a|one|the past|the last) (?:single )?year\b|\b(?:yearly|annual) change\b",
    "over one month": r"\bmonth[- ](?:over|on)[- ]month\b|\bmom\b|\bm/m\b|\ba month (?:ago|earlier|before)\b",
    "since January": r"\byear[- ]to[- ]date\b|\bytd\b|\bsince january\b",
}
_TOTAL_RE = re.compile(r"\b(?:total|combined|altogether)\b", re.IGNORECASE)


def is_time_label(label: str) -> bool:
    return bool(re.search(r"\b(19|20)\d{2}\b", label)) or label.strip().lower() in {"today", "now"}


def _bases(text: str) -> set:
    return {name for name, pattern in _BASES.items() if re.search(pattern, text, re.IGNORECASE)}


def _clause_with(value: float, text: str) -> str:
    """The part of a sentence that states ``value``: one sentence often mixes two kinds of change."""
    for clause in re.split(r"[;:]|,(?!\d)|\b(?:and|while|but|whereas)\b", text):
        if any(same_number(abs(value), abs(n.value)) for n in parse_numbers(clause)):
            return clause
    return ""


def _comparison_problems(spec: ChartDataSpec, evidence: ChartEvidence) -> List[str]:
    """Real numbers that say nothing side by side. ``chart_review`` covers what wording rules cannot see."""
    if len(spec.labels) < 2:
        return []
    problems: List[str] = []
    dataset = spec.datasets[0]
    if "%" in spec.unit_suffix:
        found = _bases(dataset.label)
        for label, value, ref in zip(spec.labels, dataset.values, spec.point_refs):
            item = evidence.items[ref]
            # A verified point is "what is measured: value": its name says what the change is counted from.
            name = item.text if ref.startswith("D") else ""
            found |= _bases(f"{label} | {name}") or _bases(_clause_with(value, item.text))
        if len(found) > 1:
            problems.append(f"The changes are not counted from the same start ({', '.join(sorted(found))}). Keep one kind.")
    else:
        totals = [bool(_TOTAL_RE.search(label)) for label in spec.labels]
        if any(totals) and not all(totals):
            problems.append("A total and one of its parts are not two things to compare. Compare the parts, or draw no chart.")
    return problems


def _check_points(spec: ChartDataSpec, evidence: ChartEvidence) -> List[str]:
    if len(spec.datasets) != 1:
        return ["Use exactly one dataset, or series_refs for an official time series."]
    values = spec.datasets[0].values
    if len(values) != len(spec.labels) or len(values) != len(spec.point_refs):
        return ["labels, values and point_refs must have the same length: one reference per value."]
    problems: List[str] = []
    scale = unit_scale(spec)
    unit = "%" if "%" in spec.unit_suffix else ("$" if "$" in spec.unit_prefix else "")
    items = []
    for label, value, ref in zip(spec.labels, values, spec.point_refs):
        item = evidence.items.get(ref)
        if item is None:
            problems.append(f"'{label}' = {value:g} has no source: reference '{ref}' does not exist. Remove it.")
            continue
        items.append(item)
        same_unit = [n for n in item.numbers if n.unit == unit or not n.unit or not unit]
        # Text writes falls as positive numbers ("cut by 96%"), so the sign is not compared there.
        signed = bool(item.metric)
        if not any(
            same_number(value * scale if signed else abs(value * scale), n.value if signed else abs(n.value))
            for n in same_unit
        ):
            problems.append(f"'{label}' = {value:g} is not written in {ref}. Never compute or estimate a value.")
    if len({i.metric for i in items}) > 1:
        problems.append("The points do not measure the same thing. Compare one metric only.")
    return problems or _comparison_problems(spec, evidence)


def check_spec(spec: ChartDataSpec, evidence: ChartEvidence, post_text: str = "") -> List[str]:
    """Problems that forbid drawing ``spec`` (empty list = every value is real and comparable)."""
    if spec.chart_type in {"none", "editorial_cards"}:
        return ["No chart was proposed."]
    if spec.series_refs:
        return fill_series(spec, evidence)

    problems = _check_points(spec, evidence)
    if problems:
        return problems
    values = spec.datasets[0].values
    if spec.chart_type == "waffle":
        if len(values) != 1 or "%" not in spec.unit_suffix or not 0 < values[0] <= 100:
            problems.append("waffle needs exactly one share between 0 and 100%.")
        return problems
    if len(values) < 2:
        problems.append("Fewer than 2 values: use waffle for one share, otherwise no chart.")
    elif len(values) > MAX_BARS and spec.chart_type not in {"line", "area"}:
        problems.append(f"At most {MAX_BARS} bars.")
    if len(set(values)) == 1 and len(values) > 1:
        problems.append("All values are equal: there is nothing to see.")
    described = " ".join([spec.subtitle, spec.datasets[0].label, spec.unit_prefix]).lower()
    if "#" in spec.unit_prefix or re.search(r"\brank(ing|ed)?\b", described):
        problems.append("Ranks are not quantities: a bar for rank 1 would be the shortest.")
    if spec.chart_type == "doughnut" and not 97 <= sum(values) <= 103:
        problems.append("Shares of a whole must add up to 100%.")
    if any(r.endswith(".market_cap_billions") for r in spec.point_refs) and not re.search(
        r"market (cap|value)|worth|valu(ed|ation)|trillion|biggest|largest", post_text, re.IGNORECASE
    ):
        problems.append("Market value has nothing to do with this post. Chart what the post claims.")
    return problems


def sources_for(spec: ChartDataSpec, evidence: ChartEvidence) -> str:
    """Names of the sources actually drawn, not of everything that was read."""
    names = [evidence.items[r].source for r in spec.point_refs if r in evidence.items]
    names += [evidence.series[r].source for r in spec.series_refs if r in evidence.series]
    return ", ".join(dict.fromkeys(n for n in names if n))
