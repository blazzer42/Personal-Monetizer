"""Idea selection: invented figures, old articles, repeats and weak drafts must not get through."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from src import main as pipeline
from src.engine import weak_draft_reason
from src.processors import topic_judge
from src.processors.evidence import is_verified_fact, numeric_excerpt, unsupported_figures
from src.processors.llm_client import BudgetExceeded
from src.processors.models import ChartDataSpec, CriticReview, FactCheckReport, GeneratedDraft, VisualAsset
from src.processors.topic_judge import (
    balanced_sample,
    compute_quality,
    is_repeat,
    is_stale,
    select_best_ideas,
)
from src.processors.writer import _link_reply
from src.scrapers.article import Article, _is_public_url, parse_article
from src.scrapers.models import RawPost
from src.utils.config import Settings, load_settings, today_line

JOBS = "The non-employment rate of men aged 25-54 rose from 2.9% in 1965 to 11.1% in 2023."


def _post(pid: str, author: str = "Feed", title: str | None = None, content: str = JOBS) -> RawPost:
    return RawPost(
        id=pid, source="substack", author_or_subreddit=author, title=title or f"Story {pid}",
        url=f"https://example.com/{pid}", published_at="2026-12-22T10:00:00+00:00", content=content,
    )


# --- figures -------------------------------------------------------------------------------

@pytest.mark.parametrize(
    ("claim", "source"),
    [
        ("Wealth needs $16.5 million", "around $16.46M or more"),
        ("73% expect a peak", "73 percent of respondents"),
        ("It cost $1,200", "a price of 1200 dollars"),
        ("The S&P 500 is up 8%", "gains of 8%"),
        ("Only 2 reasons", "no figure here"),
    ],
)
def test_supported_figures(claim: str, source: str) -> None:
    assert unsupported_figures(claim, source) == []


@pytest.mark.parametrize(
    ("claim", "source"),
    [
        ("Debt reached $340 billion", "Americans' lives are tied to AI's future"),
        ("73% agree", "73 people agreed"),
        ("It is $16.46M", "around $16.5 million"),
        ("In 1969", "In 1999"),
    ],
)
def test_unsupported_figures(claim: str, source: str) -> None:
    assert unsupported_figures(claim, source)


def test_simple_arithmetic_on_verified_facts_is_accepted() -> None:
    facts = ["Top 1% income is $705,000", "Top 1% wealth is $16.46M"]
    assert unsupported_figures("A 23x gap", "", facts) == []
    assert unsupported_figures("A 40x gap", "", facts) == ["40"]


def test_fact_needs_a_real_figure() -> None:
    assert is_verified_fact(JOBS, JOBS)
    assert not is_verified_fact("Bond yields hit record lows in 2026", "record lows in 2026")


def test_excerpt_keeps_the_sentences_with_figures() -> None:
    text = "Opening line. " + "Words without data here. " * 60 + "Rents rose 42% in ten years."
    excerpt = numeric_excerpt(text, 300)
    assert excerpt.startswith("Opening line.") and excerpt.endswith("Rents rose 42% in ten years.")
    assert len(excerpt) <= 300


# --- articles ------------------------------------------------------------------------------

def test_article_text_and_date() -> None:
    html = (
        '<html><head><title>T</title><meta property="article:published_time" content="2024-06-26T10:00:00Z"></head>'
        "<body><nav><p>Menu entry that is long enough to be mistaken for text</p></nav>"
        "<article><p>The model uses 2.5 watts to produce 100 words per second.</p></article></body></html>"
    )
    article = parse_article(html, "https://e.com")
    assert "2.5 watts" in article.text and "Menu entry" not in article.text
    assert is_stale(article)
    assert not is_stale(Article("u", "t", "x", datetime.now(timezone.utc) - timedelta(days=3)))
    assert not is_stale(Article("u", "t", "x", None))


def test_private_addresses_are_refused() -> None:
    for url in ("http://127.0.0.1/x", "http://169.254.169.254/latest", "file:///etc/passwd", "http://localhost"):
        assert not _is_public_url(url)


# --- selection -----------------------------------------------------------------------------

def test_quality_is_computed_and_capped() -> None:
    assert compute_quality(dict(surprise=8, relevance=8, clarity=8, chart=8)) == 8
    assert compute_quality(dict(surprise=10, relevance=10, clarity=10, chart=2)) == 6
    assert compute_quality({"surprise": "x"}) == 1


def test_repeats_and_balanced_sources() -> None:
    assert is_repeat("Why the AI spending boom peaks by 2028", ["AI spending boom peaks in 2028, investors say"])
    assert not is_repeat("Men out of work since 1965", ["Coffee prices doubled"])
    posts = [_post(f"m{i}", "Busy") for i in range(10)] + [_post("a", "Small")]
    assert "a" in [p.id for p in balanced_sample(posts, 3)]


class FakeGemini:
    """Answers the three kinds of prompts of a hunt."""

    def __init__(self, developed: dict, scores: dict) -> None:
        self.developed, self.scores, self.ranked = developed, scores, []

    def complete_json(self, system_prompt, user_prompt, use_google_search=False, **_):
        if system_prompt == topic_judge.RANK_SYSTEM:
            self.ranked = [t for t in self.scores if t in user_prompt]
            order = sorted(self.ranked, key=user_prompt.index)
            return {"scores": [{"n": n, **self.scores[t]} for n, t in enumerate(order)]}
        if use_google_search:
            return next(v for k, v in self.developed.items() if f'"id": "{k}"' in user_prompt)
        return {"leads": [{"post_ids": [k], "potential": 8} for k in self.developed]}


def _idea(title: str, facts=None) -> dict:
    facts = facts or ["The rate was 2.9% in 1965", "The rate was 11.1% in 2023"]
    return {
        "title": title, "angle": "a", "key_facts": [{"fact": f, "source_url": ""} for f in facts],
        "data_points": [{"label": "1965", "value": 2.9, "unit": "%"}, {"label": "2023", "value": 11.1, "unit": "%"}],
        "visual_type": "comparison_card",
    }


def _marks(value: int) -> dict:
    return dict(surprise=value, relevance=value, clarity=value, chart=value, timeliness=value)


@pytest.fixture(autouse=True)
def _offline(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(topic_judge, "fetch_article", lambda url: None)


def _hunt(client, ids, log=None, **kwargs):
    return select_best_ideas(
        [_post(i) for i in ids], Settings(), llm_client=client, on_progress=(log.append if log is not None else None),
        **kwargs,
    )


def test_hunt_compares_all_ideas_and_rejects_weak_ones() -> None:
    client = FakeGemini(
        {
            "a": _idea("Men without a job: 11.1%"),
            "b": _idea("Invented debt of $340 billion"),
            "c": _idea("Only words", ["Yields hit record lows", "Everyone worries"]),
            "d": _idea("Best story, 2.9% then"),
            "e": _idea("Dull story about rates"),
        },
        {"Men without a job: 11.1%": _marks(7), "Best story, 2.9% then": _marks(9), "Dull story about rates": _marks(5)},
    )
    log: list[str] = []
    ideas = _hunt(client, "abcde", log, target_ideas=3, min_quality_score=10)
    assert [(i.topic.title, i.quality_score) for i in ideas] == [
        ("Best story, 2.9% then", 9), ("Men without a job: 11.1%", 7),
    ]
    assert [p.value for p in ideas[0].topic.data_points] == [2.9, 11.1]
    assert ideas[0].topic.visual_type == "bar_chart"
    summary = " ".join(log)
    assert "chiffre introuvable" in summary and "note 5/10" in summary and "0 chiffre(s)" in summary


def test_chart_series_with_one_unknown_value_is_dropped() -> None:
    idea = _idea("Men without a job: 11.1%")
    idea["data_points"].append({"label": "1995", "value": 8.4, "unit": "%"})
    ideas = _hunt(FakeGemini({"a": idea}, {idea["title"]: _marks(8)}), "a")
    assert ideas[0].topic.data_points == []


def test_old_article_is_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    old = Article("https://e.com", "t", JOBS, datetime(2024, 6, 26, tzinfo=timezone.utc))
    monkeypatch.setattr(topic_judge, "fetch_article", lambda url: old)
    log: list[str] = []
    assert _hunt(FakeGemini({"a": _idea("Men: 11.1%")}, {}), "a", log) == []
    assert "article ancien" in " ".join(log)


def test_only_one_ai_story_per_hunt() -> None:
    first, second = "AI jobs: 11.1% gone", "Nvidia staff grew 2.9%"
    client = FakeGemini({"a": _idea(first), "b": _idea(second)}, {first: _marks(9), second: _marks(8)})
    assert [i.topic.title for i in _hunt(client, "ab")] == [first]
    busy = ["AI one", "AI two", "Nvidia three", "OpenAI four"]
    assert _hunt(client, "ab", recent_titles=busy) == []


def test_total_api_failure_is_visible() -> None:
    def broken(exc):
        def call(*_, **__):
            raise exc
        return SimpleNamespace(complete_json=call)

    with pytest.raises(RuntimeError, match="could not read any batch"):
        _hunt(broken(ValueError("503")), "a")
    with pytest.raises(BudgetExceeded):
        _hunt(broken(BudgetExceeded("limit")), "a")


# --- drafts --------------------------------------------------------------------------------

def _draft(text: str, score: float, status: str = "VERIFIED") -> GeneratedDraft:
    return GeneratedDraft(
        draft_id="d", created_at="2026-12-22", monetization_stage="growth", format_type="single_post",
        topic_title="t", angle="a", hook=text, tweets=[text],
        critic_review=CriticReview(overall_score=score), fact_check=FactCheckReport(status=status),
    )


def test_weak_draft_is_held() -> None:
    settings = Settings(min_critic_score=7.5)
    assert weak_draft_reason(_draft("x", 9), settings) is None
    assert "4.2/10" in weak_draft_reason(_draft("x", 4.2), settings)
    assert "confirmé" in weak_draft_reason(_draft("x", 9, "WARNING"), settings)


def test_revision_never_replaces_a_better_version(tmp_path, monkeypatch: pytest.MonkeyPatch) -> None:
    """22 December: a draft went from 7.2 to 4.5 in revision and the 4.5 was kept."""
    versions, scores, images = iter(["first", "second"]), iter([7.2, 4.5]), iter([b"one", b"two"])
    monkeypatch.setattr(pipeline, "fetch_comments_for_posts", lambda posts: [])
    monkeypatch.setattr(pipeline, "generate_draft", lambda **_: _draft(next(versions), 1))
    monkeypatch.setattr(
        pipeline, "generate_visual_asset",
        lambda **_: VisualAsset(
            title="t", subtitle="s", source_attribution="x",
            chart_spec=ChartDataSpec(headline="h", subtitle="s", labels=["A", "B"]),
        ),
    )
    monkeypatch.setattr(pipeline, "collect_chart_evidence", lambda *_: None)
    monkeypatch.setattr(pipeline, "render_html_to_png", lambda html, path, **_: path.write_bytes(next(images)))
    monkeypatch.setattr(pipeline, "fact_check_draft", lambda **_: FactCheckReport())
    monkeypatch.setattr(
        pipeline, "review_draft_as_creator",
        lambda previous_scores=None, **_: (
            lambda s: CriticReview(
                overall_score=s, verdict="REVISE", copy_improvements=["c"], visual_improvements=["v"],
                score_history=[*(previous_scores or []), s],
            )
        )(next(scores)),
    )
    topic = SimpleNamespace(tickers=[], source_post_ids=[])
    result = pipeline._produce_verified_draft(
        topic, [], tmp_path, Settings(max_revision_rounds=1), effective_dry_run=False, skip_render=False
    )
    assert result.tweets == ["first"]
    assert result.critic_review.score_history == [7.2, 4.5]
    assert (tmp_path / "d.png").read_bytes() == b"one"


def test_link_reply_never_cuts_the_url() -> None:
    url = "https://www.marketwatch.com/story/" + "long-slug-" * 20 + "f6be1957"
    reply = _link_reply("One extra fact about this story. " * 9 + f"Source: {url}?mod=mw_rss", [url])
    assert url in reply and "mod=" not in reply
    assert len(reply.replace(url, "x" * 23)) <= 280


def test_prompts_know_the_date_and_editor_model(monkeypatch: pytest.MonkeyPatch) -> None:
    assert str(datetime.now(timezone.utc).year) in today_line()
    monkeypatch.setenv("GEMINI_EDITOR_MODEL", "")
    assert load_settings().gemini_editor_model == "gemini-3.5-flash"
