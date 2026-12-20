import json

from fastapi.testclient import TestClient

from pm import store
from pm.models import Draft, Idea
from datetime import date


def test_panel_pages_render():
    from web.app import app

    store.save_ideas(date.today(), [Idea(id="w1", title="Idea one", angle="a", why_now="b", format="post", score=70)])
    store.save_draft(Draft(id="wdraft", kind="post", title="Draft for panel", posts=["hello"]))
    c = TestClient(app)
    for path in ("/", "/ideas", "/published", "/settings", "/settings?file=sources.yaml", "/healthz", "/manifest.webmanifest"):
        r = c.get(path)
        assert r.status_code == 200, path
    home = c.get("/").text
    assert "Local drafts" in home
    review = c.get("/review/main").text
    assert "Draft for panel" in review
    r = c.post("/review/main/edit/wdraft", data={"posts": "first\n===\nsecond", "status": "queued"}, follow_redirects=False)
    assert r.status_code == 303
    assert store.load_draft("wdraft").posts == ["first", "second"]
    bad = c.post("/settings", data={"file": "brand.yaml", "content": "a: [unclosed"}, follow_redirects=False)
    assert "Invalid" in bad.headers["location"]
