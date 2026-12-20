"""Unit tests for scrapers, deduplication history, and configuration loading."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock, patch

from src.scrapers.comments import fetch_comments_for_posts
from src.scrapers.hackernews import scrape_hackernews
from src.scrapers.last30days_scraper import resolve_last30days_script, scrape_last30days
from src.scrapers.models import RawPost
from src.scrapers.reddit import scrape_reddit
from src.scrapers.substack import scrape_substack
from src.scrapers.x_scraper import scrape_x
from src.utils.config import load_prompts_config, load_settings, load_sources_config
from src.utils.db import load_history, save_history

SAMPLE_RSS = b"""<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0">
  <channel>
    <title>Test Finance Feed</title>
    <item>
      <title>Why Free Cash Flow Margins Matter More Than P/E</title>
      <link>https://example.com/fcf-margins</link>
      <description>&lt;p&gt;Companies with &lt;b&gt;30% FCF margins&lt;/b&gt; compound faster.&lt;/p&gt;</description>
    </item>
  </channel>
</rss>
"""


def test_configs_load_cleanly() -> None:
    sources = load_sources_config()
    assert len(sources.get("substacks", [])) >= 5
    assert len(sources.get("subreddits", [])) >= 4
    assert len(sources.get("x_accounts", [])) >= 3

    prompts = load_prompts_config()
    assert "curator_system" in prompts
    assert "writer_system" in prompts
    assert "visual_system" in prompts

    settings = load_settings(stage_override="x_subscriptions")
    assert settings.monetization_stage == "x_subscriptions"


def test_history_roundtrip(tmp_path: Path) -> None:
    hist_file = tmp_path / "history.json"
    assert load_history(hist_file) == set()

    save_history({"id_b", "id_a"}, history_path=hist_file, metadata={"run": "test"})
    loaded = load_history(hist_file)
    assert loaded == {"id_a", "id_b"}


@patch("src.scrapers.substack.requests.get")
@patch("src.scrapers.substack.load_substack_sources")
def test_scrape_substack_parses_rss(mock_sources: MagicMock, mock_get: MagicMock) -> None:
    mock_sources.return_value = [{"name": "Test Substack", "url": "https://example.com/feed"}]
    mock_resp = MagicMock(status_code=200, content=SAMPLE_RSS)
    mock_get.return_value = mock_resp

    posts = scrape_substack(lookback_days=30)
    assert len(posts) == 1
    assert posts[0].source == "substack"
    assert posts[0].author_or_subreddit == "Test Substack"
    assert "30% FCF margins" in posts[0].content


@patch("src.scrapers.reddit.requests.get")
@patch("src.scrapers.reddit.load_reddit_sources")
def test_scrape_reddit_parses_rss(mock_sources: MagicMock, mock_get: MagicMock) -> None:
    mock_sources.return_value = [
        {"name": "investing", "url": "https://www.reddit.com/r/investing/top/.rss?t=week", "limit": 5}
    ]
    mock_resp = MagicMock(status_code=200, content=SAMPLE_RSS)
    mock_get.return_value = mock_resp

    posts = scrape_reddit(lookback_days=30)
    assert len(posts) == 1
    assert posts[0].source == "reddit"
    assert posts[0].author_or_subreddit == "r/investing"


@patch("src.scrapers.x_scraper.load_x_sources")
def test_scrape_x_skips_gracefully_without_credentials(mock_sources: MagicMock) -> None:
    mock_sources.return_value = [{"handle": "charliebilello", "rss_url": ""}]
    posts = scrape_x(bearer_token=None)
    assert posts == []


@patch("src.scrapers.hackernews.requests.get")
@patch("src.scrapers.hackernews.load_hn_queries")
def test_scrape_hackernews_parses_algolia_hits(mock_queries: MagicMock, mock_get: MagicMock) -> None:
    mock_queries.return_value = ["stock market"]
    mock_get.return_value = MagicMock(
        status_code=200,
        json=lambda: {
            "hits": [
                {
                    "objectID": "424242",
                    "title": "Why S&P 500 Equal Weight Lagged Cap Weight",
                    "url": "https://example.com/hn-sp500",
                    "points": 185,
                    "num_comments": 92,
                    "created_at": "2026-12-20T12:00:00Z",
                }
            ]
        },
    )
    posts = scrape_hackernews(lookback_days=3)
    assert len(posts) == 1
    assert posts[0].source == "hackernews"
    assert posts[0].score == 185 + 2 * 92


@patch("src.scrapers.comments.requests.get")
def test_fetch_comments_extracts_hackernews_discussion(mock_get: MagicMock) -> None:
    mock_get.return_value = MagicMock(
        status_code=200,
        json=lambda: {
            "children": [
                {
                    "author": "macro_dev",
                    "text": "<p>European industrial energy costs explain half the valuation gap vs US peers.</p>",
                },
                {"author": "short", "text": "lol"},
            ]
        },
    )
    post = RawPost(
        id="hn_1",
        source="hackernews",
        author_or_subreddit="Hacker News",
        title="Europe vs US Equity Valuation Gap",
        url="https://example.com/europe-stocks",
        published_at="2026-12-20T12:00:00Z",
        content="Discussion: https://news.ycombinator.com/item?id=998877",
    )
    comments = fetch_comments_for_posts([post])
    assert len(comments) == 1
    assert comments[0]["platform"] == "Hacker News"
    assert "European industrial energy costs" in comments[0]["text"]


def test_last30days_skill_installed_and_mock_scrape_works() -> None:
    script = resolve_last30days_script()
    assert script is not None
    assert script.exists()

    posts = scrape_last30days(lookback_days=14, max_queries=1, mock=True)
    assert len(posts) >= 1
    assert all(p.source == "last30days" for p in posts)
    # Jobs noise should be filtered out
    assert all(p.author_or_subreddit != "last30days:jobs" for p in posts)
    assert any((p.score or 0) > 0 for p in posts)
