"""Illustrations: always an image, in the house colours, with no figure on it."""

from __future__ import annotations

import re
from unittest.mock import MagicMock, patch

import pytest

from src.processors import critic, illustration
from src.processors.illustration import _KEYWORDS, LAYOUTS, load_objects, object_svg, plan_illustration, render_illustration
from src.processors.models import CuratedTopic, GeneratedDraft, VisualAsset
from src.processors.visual_generator import generate_visual_asset
from src.utils.config import Settings


def _topic(title: str = "Mortgage pain", **kwargs) -> CuratedTopic:
    return CuratedTopic(**{**dict(topic_id="t", title=title, angle="", why_it_works="", visual_idea="", visual_type="illustration", source_names=["CNBC"]), **kwargs})


def _draft(fmt: str = "single_post") -> GeneratedDraft:
    return GeneratedDraft(
        draft_id="d", created_at="2026-12-22T00:00:00+00:00", monetization_stage="growth", format_type=fmt,
        topic_title="t", angle="", hook="h", tweets=["Buying a home got harder."],
    )


def _client(**payload) -> MagicMock:
    client = MagicMock()
    client.complete_json.return_value = payload
    return client


def test_every_fallback_object_exists():
    objects = load_objects()
    names = {name for _, name in _KEYWORDS} | illustration.AIRBORNE | {"newspaper", "globe-showing-americas"}
    assert names <= set(objects)
    assert not [n for n in objects if "chart" in n or "flag-for" in n]


@pytest.mark.parametrize("client", [None, _client(), _client(objects="house"), _client(objects=["unknown thing"], layout=7)])
def test_an_image_is_planned_even_without_a_usable_answer(client):
    plan = plan_illustration(_topic(), _draft(), client)
    assert plan["objects"][0] == "house-with-garden" and plan["layout"] == "hero"
    assert plan["headline"] == "Mortgage pain"


def test_unknown_subject_still_gets_an_image():
    topic = _topic("Zyx")
    draft = _draft()
    draft.tweets = ["Qwerty."]
    assert plan_illustration(topic, draft, None)["objects"] == ["newspaper", "globe-showing-americas"]


def test_figures_never_reach_the_picture():
    plan = plan_illustration(_topic("Rates hit 7%"), _draft(), _client(objects=["bank"], headline="Rates are 9% now"))
    assert plan["headline"] == ""


def test_layouts_that_need_two_objects_fall_back():
    assert plan_illustration(_topic(), _draft(), _client(objects=["bank"], layout="versus"))["layout"] == "hero"


def test_refused_chart_idea_is_not_used_as_a_scene():
    client = _client(objects=["bank"])
    plan_illustration(_topic(visual_type="line_chart", visual_idea="Dual-axis line of debt"), _draft(), client)
    assert "Dual-axis" not in client.complete_json.call_args.kwargs["user_prompt"]


def test_colours_are_only_blues_and_greys():
    for name in load_objects():
        for code in re.findall(r'"#([0-9A-F]{6})"', object_svg(name, "x")):
            r, _, b = (int(code[i : i + 2], 16) for i in (0, 2, 4))
            assert b >= r, (name, code)


@pytest.mark.parametrize("layout", LAYOUTS)
@pytest.mark.parametrize("wide", [False, True])
def test_every_layout_renders_escaped(layout, wide):
    page = render_illustration({"objects": ["house", "robot"], "layout": layout, "headline": "<b>Hi"}, "seed", wide, "A&B", "@x", "")
    assert "<b>Hi" not in page and "A&amp;B" in page
    assert page.count('class="object"') == (12 if layout == "crowd" else 2)
    ids = re.findall(r'\bid="([^"]+)"', page)
    assert len(ids) == len(set(ids))


def test_illustration_topic_skips_the_chart_and_follows_the_format():
    client = _client(objects=["house"], layout="hero", headline="A home")
    asset = generate_visual_asset(_draft("x_article"), _topic(), Settings(), llm_client=client)
    assert client.complete_json.call_count == 1
    assert (asset.visual_type, asset.aspect_ratio, asset.no_chart_reason) == ("illustration", "16:9", "")


def test_reviewer_judges_it_as_a_picture(tmp_path):
    png = tmp_path / "d.png"
    png.write_bytes(b"0" * 9000)
    draft = _draft()
    draft.visual = VisualAsset(title="t", subtitle="", source_attribution="", visual_type="illustration")
    client = MagicMock()
    client.complete_json_with_image.return_value = {
        "chart_authenticity_score": 7, "scroll_stop_visual_score": 8, "human_voice_score": 8,
        "engagement_potential_score": 8, "clarity_and_story_score": 8,
    }
    with patch.object(critic, "detect_ai_tells", return_value=[]):
        review = critic.review_draft_as_creator(draft, png, Settings(), llm_client=client)
    assert review.verdict == "APPROVE"
    assert "ILLUSTRATION on purpose" in client.complete_json_with_image.call_args.kwargs["user_prompt"]
