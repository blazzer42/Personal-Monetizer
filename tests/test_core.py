import json
from datetime import datetime, timedelta, timezone

from pm import store
from pm.compliance import run_checks
from pm.ingest.last30days import parse
from pm.llm import _schema_for
from pm.models import ChartSpec, Draft, SeriesSpec, SourceRef
from pm.review import pr_body


def _draft(**kw):
    base = dict(id="d1", kind="thread", title="Why bank stocks ripped",
                posts=["Regional banks rose 6% this week.", "Deposits stabilized per the Fed H.8 data."],
                sources=[SourceRef(title="Fed H.8", url="https://www.federalreserve.gov/releases/h8/")],
                research_notes="- Regional bank index +6% week to Dec 19 (source)\n- H.8 deposits")
    base.update(kw)
    return Draft(**base)


def test_draft_md_roundtrip_and_edits():
    d = _draft()
    store.save_draft(d)
    md_path = store.draft_dir("d1") / "draft.md"
    text = md_path.read_text().replace("Deposits stabilized", "Deposits clearly stabilized")
    text = text.replace("## Posts\n\n", "## Posts\n\nNew opener post.\n===\n")
    md_path.write_text(text)
    loaded = store.load_draft("d1")
    assert loaded.posts[0] == "New opener post."
    assert "clearly stabilized" in loaded.posts[2]
    assert len(loaded.posts) == 3


def test_compliance_flags_advice_links_and_unsourced_numbers():
    d = _draft(posts=["You should buy this now, guaranteed 40% upside https://x.com/a"], sources=[])
    issues = "\n".join(run_checks(d))
    assert "investment-advice" in issues
    assert "contains a link" in issues
    assert "No sources" in issues
    assert "40%" in issues


def test_compliance_clean_draft():
    assert run_checks(_draft()) == []


def test_article_needs_disclaimer():
    d = _draft(kind="article", article_md="word " * 600)
    assert any("disclaimer" in c for c in run_checks(d))


def test_slots_are_assigned_in_future_and_spaced():
    from pm.publish import assign_slots

    drafts = [_draft(id=f"s{i}", title=f"t{i}") for i in range(3)]
    for d in drafts:
        store.save_draft(d)
    placed = assign_slots(store.list_drafts())
    times = sorted(d.scheduled_for for d in placed if d.id.startswith("s"))
    assert len(times) == 3
    assert times[0] > datetime.now(timezone.utc)
    assert all(b - a >= timedelta(minutes=90) for a, b in zip(times, times[1:]))


def test_last30days_parse():
    report = {"schema_version": "1.1", "kind": "discovery", "results": [{
        "rank": 1, "topic": "Private credit redemptions", "why_spiking": "Funds gating withdrawals",
        "sources": ["reddit", "hackernews"], "engagement": {"reddit": {"upvotes": 5400}, "hackernews": {"points": 320}},
        "velocity_score": 8.2, "evidence_urls": ["https://example.com/a"], "corroboration_count": 2,
        "top_comment": {"text": "This is 2007 all over again", "author": "u/x"},
    }]}
    sigs = parse(report, "stock market")
    assert sigs[0].title == "Private credit redemptions"
    assert sigs[0].engagement["reddit.upvotes"] == 5400
    assert "Top comment" in sigs[0].summary


def test_structured_schema_is_strict():
    from pm.write import _DraftOut

    schema = _schema_for(_DraftOut)
    assert schema["additionalProperties"] is False
    assert set(schema["required"]) == set(schema["properties"])
    chart = schema["properties"]["charts"]["items"]
    assert chart["additionalProperties"] is False
    assert "$ref" not in json.dumps(schema)


def test_pr_body_lists_posts_and_checks():
    d = _draft(checks=["Numbers to double-check: 6%"])
    d.charts = [ChartSpec(kind="stat", title="x", stat_value="6%", file="chart-1.png")]
    d.image_post_index = [0]
    body = pr_body([d], "drafts/test")
    assert "Why bank stocks ripped" in body and "- [ ] Numbers" in body and "chart-1.png" in body


def test_chart_render_inline(tmp_path):
    from pm.visuals.render import render_chart

    spec = ChartSpec(kind="line", title="Test", y_format="pct", series=[
        SeriesSpec(label="A", source="inline", points=[("2025-01-01", 1.0), ("2025-02-01", 2.0), ("2025-03-01", 1.5)])])
    out = render_chart(spec, tmp_path / "c.png")
    assert out.stat().st_size > 10_000
