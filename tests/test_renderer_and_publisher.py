"""Tests for Playwright PNG rendering, draft exporter, webhooks, and X OAuth signing."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock, patch

from src.main import run_pipeline
from src.publishers.draft_exporter import export_drafts, format_github_step_summary
from src.publishers.webhook import notify_drafts
from src.publishers.x_publisher import build_oauth1_header
from src.utils.config import Settings


def test_demo_visual_pipeline_renders_real_png_and_dashboard(tmp_path: Path) -> None:
    settings = Settings(
        monetization_stage="x_subscriptions",
        drafts_dir=tmp_path / "drafts",
        history_file=tmp_path / "history.json",
        daily_topics_to_select=1,
    )
    drafts = run_pipeline(
        settings=settings,
        demo_visual=True,
        max_posts=1,
        save_to_history=False,
    )

    assert len(drafts) == 1
    draft = drafts[0]
    assert draft.visual is not None
    assert draft.visual.png_path is not None

    png_file = Path(draft.visual.png_path)
    assert png_file.exists()
    raw_bytes = png_file.read_bytes()
    # Verify valid PNG magic header and non-trivial file size
    assert raw_bytes[:8] == b"\x89PNG\r\n\x1a\n"
    assert len(raw_bytes) > 15_000

    day_dir = png_file.parent
    assert (day_dir / "index.html").exists()
    assert (day_dir / f"{draft.draft_id}.md").exists()
    assert (day_dir / f"{draft.draft_id}.json").exists()

    summary = format_github_step_summary(drafts, day_dir)
    assert draft.topic_title in summary
    assert "X Subscriber-Only Bonus" in summary


@patch("src.publishers.webhook.requests.post")
def test_discord_webhook_attaches_png(mock_post: MagicMock, tmp_path: Path) -> None:
    mock_post.return_value = MagicMock(status_code=204, text="")
    settings = Settings(
        monetization_stage="growth",
        drafts_dir=tmp_path / "drafts",
        history_file=tmp_path / "history.json",
        webhook_url="https://discord.com/api/webhooks/12345/fake_token",
    )
    drafts = run_pipeline(
        settings=settings,
        demo_visual=True,
        max_posts=1,
        save_to_history=False,
    )

    sent = notify_drafts(drafts, settings)
    assert sent == 1
    assert mock_post.called
    _, kwargs = mock_post.call_args
    assert "files" in kwargs
    assert "file" in kwargs["files"]


def test_oauth1_header_format() -> None:
    header = build_oauth1_header(
        method="POST",
        url="https://api.x.com/2/tweets",
        api_key="test_key",
        api_secret="test_secret",
        access_token="test_token",
        access_token_secret="test_token_secret",
    )
    assert header.startswith("OAuth ")
    assert 'oauth_consumer_key="test_key"' in header
    assert 'oauth_signature_method="HMAC-SHA1"' in header
    assert "oauth_signature=" in header
