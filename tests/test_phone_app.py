"""Phone app: batch actions, the published bundle, and the app's own Node tests."""
import json
import shutil
import subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from src.cli_actions import _run_batch
from src.utils.pipeline_store import MAX_IDEAS
from tests.test_cli_actions import _idea, _store

ROOT = Path(__file__).resolve().parent.parent


def _batch(store, *ops):
    _run_batch(store, json.dumps({"ops": list(ops)}))


def test_batch_applies_every_kind_of_action(tmp_path):
    store = _store(tmp_path)
    store.add_ideas([_idea("a"), _idea("b"), _idea("c", status="published")])
    tapped = (datetime.now(timezone.utc) - timedelta(hours=3)).isoformat()
    _batch(
        store,
        {"action": "status", "idea_id": "a", "status": "published", "at": tapped,
         "post_url": "https://x.com/EquityOpenLab/status/1870000000000000000"},
        {"action": "edit", "idea_id": "b", "fields": {"tweets": ["new text"]}},
        {"action": "metrics", "idea_id": "c", "metrics": {"impressions": 1200}},
        {"action": "config", "config": {"auto_generate_count": 3}},
    )
    a = store.get_idea("a")
    assert (a.status, a.published_at) == ("published", tapped)
    assert a.published_x_url.endswith("1870000000000000000")
    assert store.get_idea("b").draft.tweets == ["new text"]
    assert store.get_idea("c").metrics == {"impressions": 1200}
    assert store.get_state().config.auto_generate_count == 3


def test_one_bad_action_does_not_block_the_others(tmp_path):
    store = _store(tmp_path)
    store.add_ideas([_idea("a"), _idea("b")])
    with pytest.raises(RuntimeError, match="3 batch action"):
        _batch(
            store,
            {"action": "delete_everything"},
            {"action": "status", "idea_id": "a", "status": "published", "post_url": "javascript:alert(1)"},
            {"action": "edit", "idea_id": "a", "fields": {"status": "published"}},
            {"action": "status", "idea_id": "gone", "status": "archived"},
            {"action": "status", "idea_id": "b", "status": "archived"},
        )
    assert store.get_idea("a").status == "ready"
    assert store.get_idea("b").status == "archived"


def test_batch_size_and_future_dates_are_bounded(tmp_path):
    store = _store(tmp_path)
    store.add_ideas([_idea("a")])
    for bad in ("{}", '{"ops": []}', json.dumps({"ops": [{}] * 201})):
        with pytest.raises(ValueError):
            _run_batch(store, bad)
    _batch(store, {"action": "status", "idea_id": "a", "status": "published", "at": "2999-01-01T00:00:00Z"})
    assert store.get_idea("a").published_at < "2100"


def test_full_store_drops_discarded_ideas_and_never_published_ones(tmp_path):
    store = _store(tmp_path)
    store.add_ideas([_idea("pub", status="published", metrics={"impressions": 900}), _idea("discarded", status="archived")])
    store.add_ideas([_idea(f"i{n}") for n in range(MAX_IDEAS)])
    ids = {i.idea_id for i in store.get_state().ideas}
    assert "pub" in ids and "discarded" not in ids
    assert len(ids) == MAX_IDEAS + 1


def test_bundle_is_complete_stamped_and_light(tmp_path):
    from scripts.build_pages import build_pages_site

    store = _store(tmp_path)
    idea = _idea("a")
    idea.source_posts = [{"content": "x" * 5000}]
    store.add_ideas([idea])
    site = build_pages_site(output_dir=tmp_path / "_site", store_path=store.path,
                            history_path=tmp_path / "h.json", drafts_dir=tmp_path / "drafts")
    for name in ("index.html", "app.css", "core.js", "app.js", "sw.js", "manifest.webmanifest", "icon-192.png"):
        assert (site / name).is_file(), name
    assert "__BUILD__" not in (site / "index.html").read_text() + (site / "sw.js").read_text()
    state = json.loads((site / "state.json").read_text())
    assert datetime.fromisoformat(state["built_at"])
    exported = state["accounts_state"]["market_signal_lab"]["ideas"][0]
    assert exported["draft"]["tweets"] and "source_posts" not in exported
    # The durable copy restored by the next run keeps everything.
    assert json.loads((site / "pipeline_store.json").read_text())["ideas"][0]["source_posts"]


def test_link_cut_by_the_old_length_limit_is_restored():
    from scripts.build_pages import _repair_cut_link

    url = "https://example.com/story/" + "long-slug-" * 12 + "f6be1957"
    reply = "One extra fact. " * 9 + f"Source: {url}"
    draft = {"link_reply": reply[:280], "source_urls": [url]}
    _repair_cut_link(draft)
    assert len(reply) > 280 and draft["link_reply"] == reply

    home = {"link_reply": "Read more: https://example.com", "source_urls": [url]}
    _repair_cut_link(home)
    assert home["link_reply"] == "Read more: https://example.com"


def test_draft_with_made_up_figures_is_flagged_until_regenerated():
    from scripts.build_pages import UNSOURCED_CHARTS, _flag_unsourced_chart

    flagged = json.loads(UNSOURCED_CHARTS.read_text(encoding="utf-8"))
    idea_id, created_at = next(iter(flagged["drafts"].items()))
    old = {"idea_id": idea_id, "draft": {"created_at": created_at}}
    new = {"idea_id": idea_id, "draft": {"created_at": "2026-12-23T08:00:00+00:00"}}
    for item in (old, new):
        _flag_unsourced_chart(item, flagged)
    assert old["review_reason"] == flagged["reason"]
    assert "review_reason" not in new


@pytest.mark.skipif(not shutil.which("node"), reason="Node is not installed")
def test_phone_logic():
    result = subprocess.run(["node", "--test", "tests/phone/core.test.js"], cwd=ROOT, capture_output=True, text=True)
    assert result.returncode == 0, result.stdout + result.stderr
