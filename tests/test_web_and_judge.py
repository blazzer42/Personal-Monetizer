"""Tests for Early-Stop 10/10 Topic Quality Judge, PipelineStore, and FastAPI Workflow Studio."""

from __future__ import annotations

import base64
import json
import time
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient

from scripts.build_pages import build_pages_site
from src.processors.topic_judge import judge_topics_early_stop
from src.scrapers.models import RawPost
from src.utils.config import Settings
from src.utils.pipeline_store import PipelineStore
from src.web.app import create_app


def _many_fresh_posts(count: int = 20) -> list[RawPost]:
    return [
        RawPost(
            id=f"post_{i:02d}",
            source="substack" if i % 2 == 0 else "reddit",
            author_or_subreddit="Of Dollars and Data" if i % 2 == 0 else "r/investing",
            title=f"Market Signal #{i}: S&P 500 Earnings Gap",
            url=f"https://example.com/post-{i}",
            published_at=f"2026-12-20T{10 + (i % 10):02d}:00:00+00:00",
            content=f"Concrete financial data point #{i} showing a 35% vs 25% market gap.",
            score=100 + i,
            category="stock_market",
        )
        for i in range(count)
    ]


def test_topic_judge_stops_early_after_first_batch_of_two_10s() -> None:
    posts = _many_fresh_posts(24)  # Would be 3 batches of 8 without early stopping
    mock_client = MagicMock()
    mock_client.complete_json.return_value = {
        "evaluated_ideas": [
            {
                "quality_score": 10,
                "timeliness_score": 10,
                "viral_potential_score": 10,
                "chart_potential_score": 10,
                "judge_rationale": "Timely contrarian S&P 500 earnings angle with exact chart numbers.",
                "title": "S&P 500 Concentration vs Cash Flow",
                "angle": "Why today's top-10 weights are backed by real net income.",
                "why_it_works": "Sparks huge debate among index investors.",
                "recommended_format": "thread",
                "visual_type": "bar_chart",
                "visual_idea": "Bar chart comparing 2000 vs today.",
                "tickers": ["SPY"],
                "key_facts": ["Top 10 = 35% weight", "Top 10 = 25% net income"],
                "source_post_ids": ["post_00"],
            },
            {
                "quality_score": 10,
                "timeliness_score": 10,
                "viral_potential_score": 10,
                "chart_potential_score": 10,
                "judge_rationale": "Surprising net buyback yield math after SBC dilution.",
                "title": "Net Buyback Yield Beats Dividends",
                "angle": "Gross buybacks hide massive employee stock dilution.",
                "why_it_works": "High bookmark and DM-share ratio.",
                "recommended_format": "single_post",
                "visual_type": "horizontal_bar",
                "visual_idea": "Gross vs net buyback yield bars.",
                "tickers": ["AAPL"],
                "key_facts": ["Net buybacks outperform dividends"],
                "source_post_ids": ["post_01"],
            },
        ]
    }

    settings = Settings()
    ideas = judge_topics_early_stop(
        posts=posts,
        settings=settings,
        target_ideas=2,
        min_quality_score=10,
        batch_size=8,
        max_batches=4,
        llm_client=mock_client,
    )

    assert len(ideas) == 2
    assert all(i.quality_score == 10 for i in ideas)
    # CRITICAL: stopped immediately after batch 1 — never called Gemini for batch 2 or 3!
    assert mock_client.complete_json.call_count == 1


def test_pipeline_store_deduplicates_and_persists_config(tmp_path: Path) -> None:
    store = PipelineStore(tmp_path / "store.json")
    cfg = store.update_config({"enabled": True, "interval_minutes": 120, "target_ideas": 2})
    assert cfg.enabled is True
    assert cfg.interval_minutes == 120

    ideas = judge_topics_early_stop(_many_fresh_posts(4), Settings(), target_ideas=2, dry_run=True)
    added_first = store.add_ideas(ideas)
    added_second = store.add_ideas(ideas)
    assert len(added_first) == 2
    assert len(added_second) == 0


def test_workflow_studio_web_api_end_to_end(tmp_path: Path) -> None:
    settings = Settings(
        drafts_dir=tmp_path / "drafts",
        history_file=tmp_path / "history.json",
        monetization_stage="growth",
    )
    app = create_app(
        store_path=tmp_path / "pipeline_store.json",
        settings=settings,
        enable_scheduler=False,
    )
    client = TestClient(app)

    # 1. Serves HTML control center
    home = client.get("/")
    assert home.status_code == 200
    assert "Workflow Studio" in home.text

    # 2. Updates Auto-Hunt config
    cfg_resp = client.put(
        "/api/config",
        json={"enabled": True, "interval_minutes": 180, "target_ideas": 2, "min_quality_score": 10},
    )
    assert cfg_resp.status_code == 200
    assert cfg_resp.json()["config"]["enabled"] is True

    # 3. Triggers Stage 1 Idea Hunt in demo mode (early-stops at 2 ideas)
    hunt_resp = client.post("/api/hunt", json={"demo_mode": True, "target_ideas": 2})
    assert hunt_resp.status_code == 200

    # Wait briefly for background hunt thread
    state_data = {}
    for _ in range(40):
        state_data = client.get("/api/state").json()
        if not state_data["runtime"]["hunt_running"] and len(state_data["ideas"]) >= 2:
            break
        time.sleep(0.1)

    assert len(state_data["ideas"]) == 2
    idea_id = state_data["ideas"][0]["idea_id"]

    # 4. Triggers Stage 2 single-idea generation (dry_run renders real Chart.js PNG!)
    gen_resp = client.post(
        f"/api/ideas/{idea_id}/generate",
        json={"monetization_stage": "x_subscriptions", "dry_run": True},
    )
    assert gen_resp.status_code == 200

    ready_idea = None
    for _ in range(80):
        st = client.get("/api/state").json()
        match = next((i for i in st["ideas"] if i["idea_id"] == idea_id), None)
        if match and match["status"] == "ready":
            ready_idea = match
            break
        time.sleep(0.15)

    assert ready_idea is not None
    assert ready_idea["draft"] is not None
    assert ready_idea["draft"]["subscriber_only_bonus"] is not None
    assert ready_idea["media_url"] is not None

    # 5. Verifies the Chart.js/ECharts PNG is served cleanly by /media/...
    media_resp = client.get(ready_idea["media_url"])
    assert media_resp.status_code == 200
    assert media_resp.content[:8] == b"\x89PNG\r\n\x1a\n"

    # 5b. Inline draft editing via PATCH /api/ideas/{id}/draft persists changes
    patch_resp = client.patch(
        f"/api/ideas/{idea_id}/draft",
        json={"tweets": ["Edited sharp hook with $SPY data.", "Second edited tweet."]},
    )
    assert patch_resp.status_code == 200
    assert patch_resp.json()["idea"]["draft"]["tweets"][0] == "Edited sharp hook with $SPY data."
    assert patch_resp.json()["idea"]["draft"]["hook"] == "Edited sharp hook with $SPY data."

    # 6. Marks as published
    pub_resp = client.post(f"/api/ideas/{idea_id}/status", json={"status": "published"})
    assert pub_resp.status_code == 200
    assert pub_resp.json()["idea"]["status"] == "published"

    # 7. Builds static GitHub Pages bundle and verifies state.json + PNG media export
    site_dir = build_pages_site(
        output_dir=tmp_path / "_site",
        store_path=tmp_path / "pipeline_store.json",
        history_path=tmp_path / "history.json",
        drafts_dir=tmp_path / "drafts",
        repo_slug="blazzer42/Personal-Monetizer",
    )
    assert (site_dir / "index.html").is_file()
    assert (site_dir / ".nojekyll").is_file()
    site_state = json.loads((site_dir / "state.json").read_text(encoding="utf-8"))
    account_state = site_state["accounts_state"][site_state["account_id"]]
    assert account_state["runtime"]["mode"] == "github_pages"
    exported_idea = next(i for i in account_state["ideas"] if i["idea_id"] == idea_id)
    assert exported_idea["media_url"].startswith("./media/")
    exported_png = site_dir / exported_idea["media_url"].lstrip("./")
    assert exported_png.is_file()


def test_vps_basic_auth_protects_studio_when_password_set(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("STUDIO_USERNAME", "brothers")
    monkeypatch.setenv("STUDIO_PASSWORD", "super-secret-pass")

    app = create_app(
        store_path=tmp_path / "store.json",
        settings=Settings(drafts_dir=tmp_path / "drafts", history_file=tmp_path / "history.json"),
        enable_scheduler=False,
    )
    client = TestClient(app)

    assert client.get("/api/state").status_code == 401
    token = base64.b64encode(b"brothers:super-secret-pass").decode("utf-8")
    ok = client.get("/api/state", headers={"Authorization": f"Basic {token}"})
    assert ok.status_code == 200


def test_multi_account_crud_and_isolated_queues(tmp_path: Path) -> None:
    accounts_file = tmp_path / "accounts.json"
    app = create_app(
        store_path=tmp_path / "pipeline_store.json",
        accounts_path=accounts_file,
        settings=Settings(drafts_dir=tmp_path / "drafts", history_file=tmp_path / "history.json"),
        enable_scheduler=False,
    )
    client = TestClient(app)

    # 1. Create a second independent account (Cybersecurity) with separate API env mapping
    create_resp = client.post(
        "/api/accounts",
        json={
            "account_id": "cyber_desk",
            "name": "Cyber Desk",
            "handle": "@CyberDeskHQ",
            "niche": "Cybersecurity & Zero-Days",
            "language": "en",
            "accent_color": "#0F766E",
            "default_visual_style": "analyst_note",
            "credentials": {
                "x_api_key_env": "CYBER_X_API_KEY",
                "x_api_secret_env": "CYBER_X_API_SECRET",
                "x_access_token_env": "CYBER_X_ACCESS_TOKEN",
                "x_access_token_secret_env": "CYBER_X_ACCESS_TOKEN_SECRET",
                "x_bearer_token_env": "CYBER_X_BEARER_TOKEN",
                "substack_publication_url": "https://cyberdesk.substack.com",
                "webhook_url_env": "CYBER_WEBHOOK_URL",
            },
        },
    )
    assert create_resp.status_code == 200
    assert any(a["account_id"] == "cyber_desk" for a in create_resp.json()["accounts"])

    # 2. Hunt in cyber_desk only — flagship market_signal_lab must remain empty!
    hunt = client.post("/api/hunt?account_id=cyber_desk", json={"demo_mode": True, "target_ideas": 2})
    assert hunt.status_code == 200
    cyber_state = {}
    for _ in range(40):
        cyber_state = client.get("/api/state?account_id=cyber_desk").json()
        if not cyber_state["runtime"]["hunt_running"] and len(cyber_state["ideas"]) >= 2:
            break
        time.sleep(0.1)

    flagship_state = client.get("/api/state?account_id=market_signal_lab").json()
    assert len(cyber_state["ideas"]) == 2
    assert len(flagship_state["ideas"]) == 0
    assert cyber_state["runtime"]["brand"]["handle"] == "@CyberDeskHQ"

    # 3. Export multi-account GitHub Pages bundle
    site_dir = build_pages_site(
        output_dir=tmp_path / "_site_multi",
        store_path=tmp_path / "pipeline_store.json",
        history_path=tmp_path / "history.json",
        drafts_dir=tmp_path / "drafts",
        accounts_path=accounts_file,
    )
    bundle = json.loads((site_dir / "state.json").read_text(encoding="utf-8"))
    assert "cyber_desk" in bundle["accounts_state"]
    assert len(bundle["accounts_state"]["cyber_desk"]["ideas"]) == 2
    assert len(bundle["accounts_state"]["market_signal_lab"]["ideas"]) == 0


def test_secrets_vault_direct_publish_and_schedule(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from src.publishers.substack_publisher import markdown_to_substack_prosemirror

    accounts_file = tmp_path / "accounts.json"
    vault_file = tmp_path / "secrets_vault.json"
    app = create_app(
        store_path=tmp_path / "pipeline_store.json",
        accounts_path=accounts_file,
        vault_path=vault_file,
        settings=Settings(drafts_dir=tmp_path / "drafts", history_file=tmp_path / "history.json"),
        enable_scheduler=False,
    )
    client = TestClient(app)

    # 1. Save X + Substack credentials into local chmod-600 vault (masked output, never raw!)
    sec_resp = client.put(
        "/api/accounts/market_signal_lab/secrets",
        json={
            "x_api_key": "test_key_1234",
            "x_api_secret": "test_sec_5678",
            "x_access_token": "test_tok_9012",
            "x_access_token_secret": "test_tsec_3456",
            "substack_sid_cookie": "s%3Afake_cookie_7890",
        },
    )
    assert sec_resp.status_code == 200
    body = sec_resp.json()
    assert body["credentials_status"]["x_publish_configured"] is True
    assert body["masked_secrets"]["x_api_key"] == "••••1234"
    assert "test_key_1234" not in json.dumps(body)
    assert vault_file.is_file()

    # 2. Generate a draft in dry_run, schedule it, then publish to mocked X & Substack
    client.post("/api/hunt", json={"demo_mode": True, "target_ideas": 1})
    idea_id = ""
    for _ in range(40):
        st = client.get("/api/state").json()
        if st["ideas"]:
            idea_id = st["ideas"][0]["idea_id"]
            break
        time.sleep(0.05)
    assert idea_id

    client.post(f"/api/ideas/{idea_id}/generate", json={"content_format": "substack_article", "dry_run": True})
    for _ in range(60):
        st = client.get("/api/state").json()
        if st["ideas"][0]["status"] == "ready":
            break
        time.sleep(0.1)

    # Schedule draft
    sched = client.post(
        f"/api/ideas/{idea_id}/schedule",
        json={"scheduled_at": "2026-12-25T14:00:00Z"},
    )
    assert sched.status_code == 200
    assert sched.json()["idea"]["status"] == "scheduled"

    # Mock X & Substack publishers
    monkeypatch.setattr("src.web.app.publish_draft_to_x", lambda draft, settings: ["1999999999999"])
    monkeypatch.setattr(
        "src.web.app.publish_draft_to_substack",
        lambda draft, pub_url, sid: {"draft_id": "sub_42", "edit_url": "https://msl.substack.com/publish/post/sub_42"},
    )
    # Add Substack URL to account profile
    acct = client.get("/api/state").json()["account"]
    acct["credentials"]["substack_publication_url"] = "https://msl.substack.com"
    client.put("/api/accounts/market_signal_lab", json=acct)

    pub_x = client.post(f"/api/ideas/{idea_id}/publish-x")
    assert pub_x.status_code == 200
    assert pub_x.json()["published_x_url"].endswith("/status/1999999999999")

    pub_sub = client.post(f"/api/ideas/{idea_id}/publish-substack")
    assert pub_sub.status_code == 200
    assert pub_sub.json()["published_substack_url"] == "https://msl.substack.com/publish/post/sub_42"

    # Verify ProseMirror paywall conversion
    title, subtitle, doc = markdown_to_substack_prosemirror(
        "# Title\n\n*Sub*\n\n## Section\n\nBody text\n\n<!-- PAYWALL -->\n\nPaid section"
    )
    assert title == "Title"
    assert subtitle == "Sub"
    assert any(node.get("type") == "paywall" for node in doc["content"])
