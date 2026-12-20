"""End-to-end with Claude mocked: idea -> draft -> charts -> review body."""
from pm import llm, store
from pm.models import Idea


def test_write_with_mocked_claude(monkeypatch, tmp_path):
    from pm import write as write_mod
    from pm.visuals import render_draft_charts

    monkeypatch.setattr(llm, "research", lambda *a, **k: "- 10y yield 4.1% on Dec 18 (FRED DGS10)")

    def fake_structured(step, system, user, output):
        assert "NON-NEGOTIABLE" in system
        return output.model_validate({
            "title": "The 10-year is quietly falling",
            "posts": ["The 10-year Treasury yield is at 4.1%.", "Here is why that matters for mortgages."],
            "article_md": "",
            "charts": [{"kind": "line", "title": "10y yield", "subtitle": "", "start": "", "y_format": "pct",
                        "source_note": "Source: FRED", "stat_value": "", "stat_label": "",
                        "series": [{"label": "10y", "source": "inline", "id": "", "transform": "level",
                                    "points": [["2025-10-01", "4.4"], ["2025-11-01", "4.2"], ["2025-12-01", "4.1"]]}]}],
            "image_post_index": [0],
            "sources": [{"title": "FRED DGS10", "url": "https://fred.stlouisfed.org/series/DGS10", "author": ""}],
        })

    monkeypatch.setattr(llm, "structured", fake_structured)
    idea = Idea(id="i1", title="10y falling", angle="mortgages", why_now="CPI", format="thread", score=80)
    d = write_mod.write(idea)
    folder = store.save_draft(d)
    assert render_draft_charts(d, folder) == []
    assert (folder / "chart-1.png").exists()
    assert d.checks == []
