"""Unit tests for Gemini processors, Fact-Checker, Vision Critic, and installed skills."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from src.processors.critic import detect_ai_tells, review_draft_as_creator
from src.processors.curator import curate_topics
from src.processors.fact_checker import fact_check_draft
from src.processors.llm_client import GeminiClient, extract_json_payload, rank_auto_gemini_models
from src.processors.visual_generator import dimensions_for_spec, generate_visual_asset
from src.processors.writer import generate_draft
from src.scrapers.models import RawPost
from src.utils.config import Settings
from src.utils.skill_loader import (
    list_installed_skills,
    load_critic_skill_guidelines,
    load_design_skill_guidelines,
    load_fact_checker_skill_guidelines,
    load_writer_skill_guidelines,
    load_writing_skill_guidelines,
)


def _sample_posts() -> list[RawPost]:
    return [
        RawPost(
            id="post_1",
            source="substack",
            author_or_subreddit="Of Dollars and Data",
            title="S&P 500 Concentration vs Earnings Power",
            url="https://ofdollarsanddata.com/sp500-concentration",
            published_at="2026-12-19T12:00:00+00:00",
            content="Top 10 stocks in $SPY represent 35% of index market cap and 26% of net income.",
            score=100,
            category="investing_data",
        ),
        RawPost(
            id="post_2",
            source="reddit",
            author_or_subreddit="r/SecurityAnalysis",
            title="Net Buyback Yield Breakdown",
            url="https://reddit.com/r/SecurityAnalysis/comments/xyz",
            published_at="2026-12-19T10:00:00+00:00",
            content="Comparing gross buybacks vs share-based compensation dilution.",
            score=210,
            category="deep_value",
        ),
    ]


def test_github_skills_installed_and_loaded() -> None:
    installed = list_installed_skills()
    for required in (
        "last30days",
        "humanizer",
        "social",
        "copywriting",
        "copy-editing",
        "content-strategy",
        "emails",
        "paywalls",
        "x-article-publisher",
        "scientific-visualization",
        "matplotlib",
        "ui-ux-pro-max",
        "yfinance-data",
    ):
        assert installed[required] is True

    writing = load_writing_skill_guidelines()
    assert "X Algorithm" in writing

    writer_thread = load_writer_skill_guidelines("thread")
    assert "The 10 rules" in writer_thread
    assert "Second-Generation" in writer_thread
    assert "Sweep 1: Clarity" in writer_thread

    writer_x_art = load_writer_skill_guidelines("x_article")
    assert "Shareable" in writer_x_art
    assert "x-article-publisher" in writer_x_art

    writer_substack = load_writer_skill_guidelines("substack_article")
    assert "Humanizer" in writer_substack
    assert "Newsletter & Substack Craft" in writer_substack
    assert "Paywall" in writer_substack

    critic_rules = load_critic_skill_guidelines("thread")
    assert "Self-Check" in critic_rules
    assert "Seven Sweeps" in critic_rules
    assert "scientific-visualization" in critic_rules

    fc_rules = load_fact_checker_skill_guidelines()
    assert "Supportable Claims" in fc_rules or "Factual Integrity" in fc_rules

    design = load_design_skill_guidelines()
    assert "scientific-visualization" in design
    assert "matplotlib" in design


def test_rank_auto_gemini_models_prefers_newest_stable_flash_lite() -> None:
    models = [
        "models/text-embedding-004",
        "models/veo-3.0-generate",
        "models/gemini-2.5-pro",
        "models/gemini-2.5-flash",
        "models/gemini-3.5-flash-preview",
        "models/gemini-3.5-flash",
        "models/gemini-3.5-flash-lite",
        "models/gemini-3.5-flash-tts",
    ]
    ranked = rank_auto_gemini_models(models)
    assert ranked[0] == "gemini-3.5-flash-lite"
    assert ranked[1] == "gemini-3.5-flash"
    assert all("embedding" not in m and "veo" not in m and "tts" not in m for m in ranked)


@patch("src.processors.llm_client.time.sleep")
@patch("src.processors.llm_client.genai.Client")
def test_gemini_client_falls_back_on_503_high_demand(
    mock_genai_client: MagicMock,
    _mock_sleep: MagicMock,
) -> None:
    mock_sdk = MagicMock()
    mock_genai_client.return_value = mock_sdk
    mock_sdk.models.list.return_value = [
        MagicMock(name="m1", supported_actions=["generateContent"]),
    ]
    mock_sdk.models.list.return_value[0].name = "models/gemini-3.8-flash"
    m2 = MagicMock(supported_actions=["generateContent"])
    m2.name = "models/gemini-3.5-flash-lite"
    mock_sdk.models.list.return_value.append(m2)

    ok_resp = MagicMock(text='{"status": "ok"}')
    mock_sdk.models.generate_content.side_effect = [
        RuntimeError("503 UNAVAILABLE: high demand"),
        RuntimeError("503 UNAVAILABLE: high demand"),
        ok_resp,
    ]

    client = GeminiClient(api_key="fake-key", model="auto")
    assert client.model == "gemini-3.5-flash-lite"
    result = client.complete_json("sys", "usr")
    assert result == {"status": "ok"}
    # Sticky switch to healthy fallback model
    assert client.model == "gemini-3.8-flash"


def test_extract_json_payload_handles_fences_and_prose() -> None:
    raw = 'Here is the JSON:\n```json\n{"topics": [{"title": "Alpha"}]}\n```\nDone.'
    parsed = extract_json_payload(raw)
    assert parsed["topics"][0]["title"] == "Alpha"

    with pytest.raises(ValueError):
        extract_json_payload("Not json at all")


def test_curator_with_mock_gemini() -> None:
    mock_client = MagicMock()
    mock_client.complete_json.return_value = {
        "topics": [
            {
                "topic_id": "topic_01",
                "title": "Why S&P 500 Concentration Isn't 2000",
                "angle": "Compare market cap share vs actual net income share.",
                "why_it_works": "Contrarian chart-driven take retail investors bookmark.",
                "recommended_format": "thread",
                "novelty_score": 9,
                "visual_type": "bar_chart",
                "visual_idea": "Two-bar comparison of 2000 vs today.",
                "tickers": ["SPY"],
                "key_facts": ["Top 10 = 35% market cap", "Top 10 = 26% net income"],
                "source_post_ids": ["post_1"],
            }
        ]
    }
    settings = Settings(monetization_stage="growth")
    topics = curate_topics(_sample_posts(), settings=settings, max_topics=1, llm_client=mock_client)

    assert len(topics) == 1
    assert topics[0].tickers == ["SPY"]
    assert topics[0].source_urls == ["https://ofdollarsanddata.com/sp500-concentration"]


@pytest.mark.parametrize(
    ("stage", "expect_sub_bonus", "expect_substack"),
    [
        ("growth", False, False),
        ("x_subscriptions", True, False),
        ("substack_bundle", True, True),
    ],
)
def test_writer_adapts_to_monetization_stage(
    stage: str,
    expect_sub_bonus: bool,
    expect_substack: bool,
) -> None:
    settings = Settings(monetization_stage=stage)  # type: ignore[arg-type]
    posts = _sample_posts()
    topics = curate_topics(posts, settings=settings, max_topics=1, dry_run=True)
    draft = generate_draft(topics[0], source_posts=posts, settings=settings, dry_run=True)

    assert draft.monetization_stage == stage
    assert len(draft.tweets) >= 1
    assert (draft.subscriber_only_bonus is not None) is expect_sub_bonus
    assert (draft.substack_article_markdown is not None) is expect_substack


def test_writer_respects_format_override_single_x_article_and_substack() -> None:
    settings = Settings(monetization_stage="growth")
    posts = _sample_posts()
    topic = curate_topics(posts, settings=settings, max_topics=1, dry_run=True)[0]

    single = generate_draft(topic, posts, settings, format_override="single_post", dry_run=True)
    assert single.format_type == "single_post"
    assert len(single.tweets) == 1
    assert single.x_article_markdown is None
    assert single.substack_article_markdown is None

    x_art = generate_draft(topic, posts, settings, format_override="x_article", dry_run=True)
    assert x_art.format_type == "x_article"
    assert len(x_art.tweets) == 1
    assert x_art.x_article_markdown is not None
    assert "## " in x_art.x_article_markdown

    sub = generate_draft(topic, posts, settings, format_override="substack_article", dry_run=True)
    assert sub.format_type == "substack_article"
    assert len(sub.tweets) == 2
    assert sub.substack_article_markdown is not None


def test_visual_generator_builds_human_zero_top_bar_styles() -> None:
    settings = Settings(monetization_stage="growth")
    posts = _sample_posts()
    topic = curate_topics(posts, settings=settings, max_topics=1, dry_run=True)[0]
    draft = generate_draft(topic, source_posts=posts, settings=settings, dry_run=True)

    mock_client = MagicMock()
    mock_client.complete_json.return_value = {
        "chart_type": "bar",
        "theme": "datawrapper_clean",
        "headline": "Top-10 S&P 500 Share: 2000 vs Today",
        "subtitle": "Share of index weight vs share of net income, %",
        "labels": ["2000 Peak", "Today Weight", "Today Earnings"],
        "datasets": [{"label": "Share (%)", "values": [27, 35, 26]}],
        "unit_prefix": "",
        "unit_suffix": "%",
        "reference_value": 27.0,
        "reference_label": "2000 Peak (27%)",
        "takeaway_note": "Earnings concentration tracks market-cap concentration.",
        "design_notes": "Clean Datawrapper white 3-bar layout.",
    }
    visual = generate_visual_asset(
        draft,
        topic,
        settings=settings,
        llm_client=mock_client,
        visual_style="datawrapper_clean",
    )
    assert "<!DOCTYPE html>" in visual.full_html
    assert "editorialChart" in visual.full_html
    assert "echarts.init(" in visual.full_html
    assert "masthead-bar" not in visual.full_html
    assert "masthead-block" not in visual.full_html
    assert "#FFFFFF" in visual.full_html
    assert visual.chart_spec is not None
    assert visual.chart_spec.theme == "datawrapper_clean"
    assert dimensions_for_spec(visual.chart_spec) == (1200, 675)

    # 7+ horizontal bars auto-upgrade to 4:5 and analyst_note framed research plot works
    mock_client.complete_json.return_value = {
        "chart_type": "horizontal_bar",
        "theme": "analyst_note",
        "headline": "Top 8 AI Capex Spenders in 2026",
        "subtitle": "Annual capital expenditure, $B",
        "labels": ["MSFT", "AMZN", "GOOGL", "META", "ORCL", "TSM", "NVDA", "INTC"],
        "datasets": [{"label": "Capex ($B)", "values": [80, 75, 65, 58, 25, 34, 18, 22]}],
        "unit_prefix": "$",
        "unit_suffix": "B",
    }
    note_visual = generate_visual_asset(
        draft,
        topic,
        settings=settings,
        llm_client=mock_client,
        visual_style="analyst_note",
    )
    assert note_visual.chart_spec is not None
    assert note_visual.chart_spec.theme == "analyst_note"
    assert note_visual.chart_spec.aspect_ratio == "4:5"
    assert dimensions_for_spec(note_visual.chart_spec) == (1080, 1350)
    assert "#FBFBFC" in note_visual.full_html


def test_fact_checker_and_vision_critic_with_mocks(tmp_path: Path) -> None:
    settings = Settings(monetization_stage="growth", min_critic_score=7.5)
    posts = _sample_posts()
    topic = curate_topics(posts, settings=settings, max_topics=1, dry_run=True)[0]
    draft = generate_draft(topic, source_posts=posts, settings=settings, dry_run=True)

    # AI-tell static detector catches clichés, em-dashes in tweets, generic closers, and Substack tells
    tells = detect_ai_tells(
        ["Let's dive in! It's not just a game-changer — it's a tapestry 🚀 Thoughts?"],
        substack_markdown="## Summary\n\nIn a world where markets pivot, here's the kicker: margins matter.",
    )
    assert len(tells) >= 5

    mock_fact = MagicMock()
    mock_fact.complete_json.return_value = {
        "status": "VERIFIED",
        "verified_claims": ["Top 10 market cap share is ~35%"],
        "issues_found": [],
        "corrections_applied": [],
        "summary": "All claims match primary sources.",
    }
    fc = fact_check_draft(
        draft,
        topic,
        posts,
        settings=settings,
        llm_client=mock_fact,
        market_snapshots={"SPY": {"price_usd": 595.0, "ytd_return_pct": 18.2}},
    )
    # The model says everything is fine, but the sample tweet quotes a 2000 peak its source never gives.
    assert fc.status == "WARNING"
    assert "27%" in fc.issues_found[0]

    draft.tweets = ["Ten stocks are 35% of the S&P 500. They earn 26% of its profits. The index is up 18.2% this year."]
    fc = fact_check_draft(
        draft,
        topic,
        posts,
        settings=settings,
        llm_client=mock_fact,
        market_snapshots={"SPY": {"price_usd": 595.0, "ytd_return_pct": 18.2}},
    )
    assert fc.status == "VERIFIED"
    assert "SPY" in fc.market_snapshots

    fake_png = tmp_path / "chart.png"
    fake_png.write_bytes(b"\x89PNG\r\n\x1a\n" + b"0" * 15000)

    mock_critic = MagicMock()
    mock_critic.complete_json_with_image.return_value = {
        "verdict": "APPROVE",
        "overall_score": 9.6,
        "human_voice_score": 9.7,
        "chart_authenticity_score": 9.8,
        "scroll_stop_visual_score": 9.5,
        "engagement_potential_score": 9.5,
        "clarity_and_story_score": 9.5,
        "ai_tells_detected": [],
        "visual_issues": [],
        "copy_improvements": [],
        "visual_improvements": [],
        "recommendations": ["Prêt à publier : graphique sobre et voix naturelle."],
        "summary": "Graphique sobre type Datawrapper et voix humaine 9.6/10.",
    }
    review = review_draft_as_creator(draft, fake_png, settings=settings, llm_client=mock_critic)
    assert review.verdict == "APPROVE"
    assert review.overall_score == 9.6
    assert review.chart_authenticity_score == 9.8
    assert len(review.recommendations) == 1
    assert review.score_history == [9.6]
    assert mock_critic.complete_json_with_image.called
