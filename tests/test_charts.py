"""Charts: only sourced numbers are drawn, and every chart is made of shapes."""

from __future__ import annotations

import json
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from src.main import _produce_verified_draft
from src.processors import chart_data
from src.processors.chart_data import (
    FRED_CATALOG,
    TimeSeries,
    check_spec,
    collect_chart_evidence,
    parse_fred_csv,
    parse_numbers,
    same_number,
)
from src.processors.chart_render import choose_form, format_value, is_drawable, render_chart_fragment
from src.processors.models import ChartDataSpec, CriticReview, CuratedTopic, FactCheckReport, GeneratedDraft
from src.processors.visual_generator import (
    dimensions_for,
    generate_visual_asset,
    resolve_editorial_theme,
    series_tag_for,
)
from src.scrapers.models import RawPost
from src.utils.config import CONFIG_DIR, Settings


def _post(content: str, title: str = "A story") -> RawPost:
    return RawPost(
        id="p1", source="substack", author_or_subreddit="MarketWatch", title=title,
        url="https://example.com/a", published_at="2026-12-21T00:00:00+00:00", content=content,
    )


def _topic(**kwargs) -> CuratedTopic:
    base = dict(topic_id="t", title="A story", angle="", why_it_works="", visual_idea="", source_post_ids=["p1"], source_names=["MarketWatch"])
    return CuratedTopic(**{**base, **kwargs})


def _draft(fmt: str = "single_post", text: str = "A post.") -> GeneratedDraft:
    return GeneratedDraft(
        draft_id="d", created_at="2026-12-22T00:00:00+00:00", monetization_stage="growth", format_type=fmt,
        topic_title="A story", angle="", hook=text, tweets=[text],
    )


def _evidence(content: str, topic: CuratedTopic | None = None, snapshots=None):
    return collect_chart_evidence(topic or _topic(), [_post(content)], snapshots, fetch_series=False)


def _spec(**kwargs) -> ChartDataSpec:
    base = dict(chart_type="bar", headline="A plain sentence", subtitle="Something, %", unit_suffix="%")
    return ChartDataSpec.model_validate({**base, **kwargs})


def _generate(payload, evidence, **kwargs):
    client = MagicMock()
    client.complete_json.side_effect = lambda **_: json.loads(json.dumps(payload))
    asset = generate_visual_asset(_draft(**kwargs), _topic(), Settings(), llm_client=client, evidence=evidence)
    return asset, client


# ---------------------------------------------------------------- numbers


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("$1.2 billion", [(1.2e9, "$")]),
        ("around $16.46M or more", [(16.46e6, "$")]),
        ("$705,000 a year", [(705000, "$")]),
        ("73% of 300 investors", [(73, "%"), (300, "")]),
        ("5 percent", [(5, "%")]),
        ("30 B300 chips", [(30, "")]),
    ],
)
def test_parse_numbers(text, expected):
    assert [(n.value, n.unit) for n in parse_numbers(text)] == expected


def test_same_number_accepts_rounding_only():
    assert same_number(16.5, 16.46)
    assert same_number(73, 73.4)
    assert not same_number(74, 73.4)
    assert not same_number(1, 1.3)


# ---------------------------------------------------------------- the gate


def test_invented_series_is_refused():
    """The 22 December mortgage chart: a debt series that no source contains."""
    evidence = _evidence("Home buyers may be stuck with 7% mortgage rates next year.")
    spec = _spec(
        chart_type="line", labels=["2022", "2023", "2024"],
        datasets=[{"label": "Debt ($B)", "values": [45, 135, 340]}], point_refs=["S1", "S1", "S1"],
        unit_prefix="$", unit_suffix="B",
    )
    assert len(check_spec(spec, evidence)) == 3


def test_missing_reference_rank_and_mixed_metrics_are_refused():
    snapshots = {"NVDA": {"name": "Nvidia", "market_cap_billions": 3389.28, "trailing_pe": 14.8}, "AMD": {"name": "AMD", "market_cap_billions": 835.7}}
    evidence = _evidence("Nvidia is number 1 and Micron number 2.", snapshots=snapshots)
    two = {"labels": ["a", "b"]}
    assert "has no source" in check_spec(_spec(**two, datasets=[{"label": "x", "values": [99, 1]}], point_refs=["S9", "S9"]), evidence)[0]
    ranks = _spec(**two, datasets=[{"label": "Profit rank", "values": [1, 2]}], point_refs=["S1", "S1"], unit_prefix="#", unit_suffix="")
    assert any("Ranks" in p for p in check_spec(ranks, evidence))
    mixed = _spec(**two, datasets=[{"label": "x", "values": [3389.28, 14.8]}], point_refs=["M:NVDA.market_cap_billions", "M:NVDA.trailing_pe"], unit_suffix="")
    assert check_spec(mixed, evidence)
    caps = _spec(
        **two, datasets=[{"label": "Market value", "values": [3389.28, 835.7]}], unit_prefix="$", unit_suffix="B",
        point_refs=["M:NVDA.market_cap_billions", "M:AMD.market_cap_billions"],
    )
    assert check_spec(caps, evidence, "Congress voted on chip exports.")
    assert check_spec(caps, evidence, "Nvidia is now the biggest company on earth.") == []


def test_model_written_facts_count_only_when_the_source_says_so():
    topic = _topic(key_facts=["73% expect a peak", "Debt hit $340 billion"])
    refs = _evidence("A survey found that 73% see a peak.", topic).items
    assert "F1" in refs and "F2" not in refs


@pytest.mark.parametrize("unit", ["$B", "billion USD", "USD billions", "$ billion"])
def test_free_text_units(unit):
    assert chart_data._with_unit(45, unit) == chart_data.Number(45e9, "$")


def test_verified_data_points_are_evidence():
    topic = SimpleNamespace(
        source_post_ids=[], source_names=["X"], key_facts=[], title="t", angle="", visual_idea="",
        data_points=[
            SimpleNamespace(label="Conventional", value=1.2, unit="$B", source_url="https://www.reuters.com/x"),
            SimpleNamespace(label="New", value=0.4, unit="$B", source_url="https://www.reuters.com/x"),
        ],
    )
    evidence = collect_chart_evidence(topic, [], None, fetch_series=False)
    spec = _spec(labels=["Conventional", "New"], datasets=[{"label": "Cost", "values": [1.2, 0.4]}], point_refs=["D1", "D2"], unit_prefix="$", unit_suffix="B")
    assert check_spec(spec, evidence) == []
    assert evidence.items["D1"].source == "reuters.com"


# ---------------------------------------------------------------- official series


def test_fred_csv_monthly_and_yearly_change():
    rows = ["observation_date,X"] + [f"{y}-{m:02d}-01,{100 * (1.1 if y == 2025 else 1)}" for y in (2024, 2025) for m in range(1, 13)]
    entry = next(e for e in FRED_CATALOG if e.yoy)
    points = parse_fred_csv("\n".join([*rows, "2026-01-01,."]), entry)
    assert len(points) == 12 and {v for _, v in points} == {10.0}


def _series(ref: str, unit: str, start: float) -> TimeSeries:
    return TimeSeries(ref, f"Rate {ref}", unit, "FRED", [(datetime(y, m, 1), start + y - 2020 + m / 100) for y in range(2020, 2026) for m in range(1, 13)])


def test_series_values_come_from_code_not_from_the_model():
    evidence = _evidence("Nothing here.")
    evidence.series = {"FRED:A": _series("FRED:A", "%", 3), "FRED:B": _series("FRED:B", "$", 3)}
    asset, _ = _generate(
        {"chart_type": "line", "headline": "Rates went up", "series_refs": ["FRED:A"], "start_year": 2022, "labels": ["x"], "datasets": [{"label": "fake", "values": [999]}]},
        evidence,
    )
    assert asset.chart_spec is not None
    assert asset.chart_spec.labels[0] == "Jan 2022" and 999 not in asset.chart_spec.datasets[0].values
    assert asset.source_attribution == "FRED" and "echarts.init(" in asset.full_html
    assert "different units" in check_spec(_spec(chart_type="line", series_refs=["FRED:A", "FRED:B"]), evidence)[0]


def test_series_failure_is_not_fatal():
    with patch.object(chart_data.requests, "get", side_effect=OSError("down")):
        evidence = collect_chart_evidence(_topic(title="Mortgage rates at 7%"), [_post("Stuck with 7% rates.")])
    assert evidence.items and not evidence.series


# ---------------------------------------------------------------- end to end


def test_no_data_means_an_illustration_instead_of_a_text_card():
    evidence = _evidence("We spent $35,000 on our home.")
    asset, client = _generate({"chart_type": "editorial_cards", "headline": "x", "subtitle": "y"}, evidence)
    assert asset.chart_spec is None and asset.visual_type == "illustration"
    assert 'class="object"' in asset.full_html
    assert client.complete_json.call_count == 3  # chart, one retry with the reasons, picture


def test_model_failure_never_draws_placeholder_numbers():
    client = MagicMock()
    client.complete_json.side_effect = RuntimeError("429")
    asset = generate_visual_asset(_draft(), _topic(), Settings(), llm_client=client, evidence=_evidence("Up 12% and 30%."))
    assert asset.chart_spec is None and 'class="object"' in asset.full_html
    assert "12%" not in asset.full_html


def test_single_share_becomes_100_squares():
    evidence = _evidence("78% of Gen Z shoppers want screen-free gifts.")
    asset, _ = _generate(
        {"chart_type": "waffle", "headline": "Most Gen Z shoppers want gifts without a screen", "subtitle": "Share of shoppers, %",
         "labels": ["of Gen Z shoppers"], "datasets": [{"label": "Share", "values": [78]}], "point_refs": ["S1"], "unit_suffix": "%"},
        evidence,
    )
    assert asset.html_fragment.count("background:#1D4ED8") == 78
    assert asset.html_fragment.count('class="mark"') == 100
    assert asset.source_attribution == "MarketWatch"


def test_text_with_unsupported_numbers_is_removed():
    evidence = _evidence("Costs went from $30 to $6 per user.")
    asset, client = _generate(
        {"chart_type": "bar", "headline": "It costs 90% less", "subtitle": "Cost per user, $", "labels": ["Before", "After"],
         "datasets": [{"label": "Cost per user", "values": [30, 6]}], "point_refs": ["S1", "S1"], "unit_prefix": "$", "unit_suffix": "",
         "big_number": "5x", "big_number_label": "cheaper", "takeaway_note": "Saves $900 a year."},
        evidence,
    )
    spec = asset.chart_spec
    assert client.complete_json.call_count == 2
    assert spec.headline == "Before: $30"
    assert spec.big_number == "5x" and spec.takeaway_note == ""


def test_illustration_replaces_the_image_and_is_not_redrawn_for_a_fact_fix(tmp_path):
    client = MagicMock()
    client.complete_json.return_value = {"objects": ["house"], "layout": "hero", "headline": "A home"}
    asset = generate_visual_asset(_draft(), _topic(visual_type="illustration"), Settings(), llm_client=client)
    calls = MagicMock(return_value=asset)
    wrong = FactCheckReport(status="WARNING", issues_found=["x"])
    with (
        patch("src.main.generate_draft", return_value=_draft()),
        patch("src.main.generate_visual_asset", calls),
        patch("src.main.collect_chart_evidence"),
        patch("src.main.fetch_comments_for_posts", return_value=[]),
        patch("src.main.fact_check_draft", return_value=wrong),
        patch("src.main.review_draft_as_creator", return_value=CriticReview(verdict="REVISE")),
        patch("src.main.render_html_to_png") as render,
    ):
        draft = _produce_verified_draft(_topic(), [], tmp_path, Settings(max_revision_rounds=1), effective_dry_run=False, skip_render=False)
    assert calls.call_count == 1 and draft.visual.png_path == str(tmp_path / "d.png")
    assert render.call_args.kwargs == {"width": 1080, "height": 1350}


# ---------------------------------------------------------------- drawing


@pytest.mark.parametrize(
    ("kwargs", "form"),
    [
        ({"labels": ["Apple", "Nvidia"], "datasets": [{"label": "x", "values": [3, 5]}]}, "columns"),
        ({"labels": ["1965", "2023"], "chart_type": "line", "datasets": [{"label": "x", "values": [2.9, 11.1]}]}, "columns"),
        ({"labels": ["a", "b"], "datasets": [{"label": "x", "values": [3, -5]}]}, "bars"),
        ({"labels": list("abcde"), "datasets": [{"label": "x", "values": [1, 2, 3, 4, 5]}]}, "bars"),
        ({"labels": ["a", "b"], "chart_type": "doughnut", "datasets": [{"label": "x", "values": [60, 40]}]}, "share"),
    ],
)
def test_shape_follows_the_data(kwargs, form):
    spec = _spec(**kwargs)
    assert choose_form(spec) == form
    assert 'class="mark' in render_chart_fragment(spec, resolve_editorial_theme())


def test_text_card_cannot_be_rendered():
    spec = _spec(chart_type="editorial_cards", labels=["a", "b"], datasets=[{"label": "x", "values": [1, 2]}])
    assert not is_drawable(spec)
    with pytest.raises(ValueError):
        render_chart_fragment(spec, resolve_editorial_theme())


def test_values_are_short_and_labels_escaped():
    money = _spec(unit_prefix="$", unit_suffix="B")
    assert [format_value(v, money) for v in (3634.66, 0.5, -12)] == ["$3.6T", "$500M", "-$12B"]
    assert format_value(0.705, _spec(unit_prefix="$", unit_suffix="M")) == "$705K"
    assert format_value(0.6, _spec(unit_prefix="$", unit_suffix="")) == "$0.60"
    assert format_value(4, _spec(unit_suffix="yrs")) == "4 yrs"
    fragment = render_chart_fragment(_spec(labels=["<b>", "b"], datasets=[{"label": "x", "values": [1, 2]}]), resolve_editorial_theme())
    assert "<b>" not in fragment


def test_formats_and_themes():
    assert dimensions_for(_spec(aspect_ratio="4:5")) == (1080, 1350)
    assert dimensions_for(_spec(aspect_ratio="16:9")) == (1200, 675)
    for fmt, ratio in (("single_post", "4:5"), ("thread", "4:5"), ("x_article", "16:9")):
        asset = generate_visual_asset(_draft(fmt), _topic(), Settings(), visual_style="analyst_note", dry_run=True)
        assert asset.chart_spec.aspect_ratio == ratio
        assert "#FBFBFC" in asset.full_html and "demo data, not real figures" in asset.full_html


def test_no_wording_implies_one_chart_per_day():
    assert series_tag_for("single_post") == ""
    text = " ".join(p.read_text(encoding="utf-8").lower() for p in CONFIG_DIR.glob("*.json"))
    assert "daily chart" not in text and "every day" not in text and "tomorrow's" not in text


def test_share_prices_restart_from_zero_at_the_chosen_year():
    prices = TimeSeries("PRICE:X", "X share price, change since Jan 2022", "%", "Yahoo Finance",
                        [(datetime(y, m, 1), float((y - 2022) * 100)) for y in (2022, 2023, 2024) for m in range(1, 13)])
    evidence = _evidence("Nothing here.")
    evidence.series = {"PRICE:X": prices}
    spec = _spec(chart_type="line", series_refs=["PRICE:X"], start_year=2023)
    assert check_spec(spec, evidence) == []
    assert spec.datasets[0].values[0] == 0 and spec.datasets[0].values[-1] == 50.0
    assert spec.subtitle == "Share price change since Jan 2023, %"
