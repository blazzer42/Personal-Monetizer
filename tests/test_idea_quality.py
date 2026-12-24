"""Idea selection: invented figures, old articles, repeats and weak drafts must not get through."""

from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from src import engine
from src import main as pipeline
from src.engine import weak_draft_reason
from src.processors import llm_client, topic_judge
from src.processors.critic import review_draft_as_creator
from src.processors.evidence import is_verified_fact, numeric_excerpt, sentences_of, unsupported_figures
from src.processors.fact_checker import check_claims
from src.processors.llm_client import BudgetExceeded, GeminiClient, SearchUnavailable
from src.processors.models import ChartDataSpec, CriticReview, FactCheckReport, GeneratedDraft, VisualAsset
from src.processors.topic_judge import (
    TechnicalFailure,
    balanced_sample,
    compute_quality,
    is_repeat,
    is_stale,
    select_best_ideas,
    verify_facts,
)
from src.processors.writer import _link_reply
from src.scrapers import evergreen
from src.scrapers.article import Article, _is_public_url, parse_article
from src.scrapers.evergreen import page_id
from src.scrapers.models import RawPost
from src.utils.config import Settings, load_settings, today_line
from src.utils.pipeline_store import PipelineStore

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
        self.search_down = False

    def complete_json(self, system_prompt, user_prompt, use_google_search=False, **_):
        if system_prompt == topic_judge.RANK_SYSTEM:
            self.ranked = [t for t in self.scores if t in user_prompt]
            order = sorted(self.ranked, key=user_prompt.index)
            return {"scores": [{"n": n, "scope": 9, **self.scores[t]} for n, t in enumerate(order)]}
        if "Article text:" in user_prompt:
            if use_google_search and self.search_down:
                raise SearchUnavailable("429")
            return next(v for k, v in self.developed.items() if f'"id": "{k}"' in user_prompt)
        return {"leads": [{"post_ids": [k], "potential": 8} for k in self.developed if len(k) == 1]}


def _idea(title: str, facts=None) -> dict:
    facts = facts or ["The jobless rate was 2.9% in 1965", "The jobless rate was 11.1% in 2023"]
    return {
        "title": title, "angle": "a", "market": "jobs_and_wages", "key_facts": [{"fact": f, "source_url": ""} for f in facts],
        "data_points": [{"label": "1965", "value": 2.9, "unit": "%"}, {"label": "2023", "value": 11.1, "unit": "%"}],
        "visual_type": "comparison_card",
    }


PASSAGE = "Lustig posed as a government official and sold the Eiffel Tower for scrap metal"


def _page(title: str) -> RawPost:
    return _post(page_id(title), "Wikipedia", title, f"{PASSAGE}. " + "He then fled to Austria by train. " * 40)


PAGES = {"Victor Lustig": _page("Victor Lustig")}
STORY = "A con man fooled the scrap metal market"


def _story(quote: str = PASSAGE) -> dict:
    return {
        "title": STORY, "angle": "a", "market": "commodities", "visual_type": "illustration", "visual_idea": "a tower and a pile of coins",
        "key_facts": [{"fact": "Lustig sold the Eiffel Tower for scrap.", "quote": quote}],
    }


LUSTIG = page_id("Victor Lustig")


def _marks(value: int) -> dict:
    return dict(surprise=value, relevance=value, clarity=value, chart=value, timeliness=value)


@pytest.fixture(autouse=True)
def _offline(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(topic_judge, "fetch_article", lambda url: None)
    monkeypatch.setattr(topic_judge, "unused_titles", lambda used, count, pages=None: [t for t in PAGES if page_id(t) not in used])
    monkeypatch.setattr(topic_judge, "fetch_page", lambda title: PAGES[title])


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
            LUSTIG: {"reject": "déjà vu"},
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
    assert "chiffre introuvable" in summary and "note 5/10" in summary and "aucun fait retrouvé" in summary


def test_chart_series_with_one_unknown_value_is_dropped() -> None:
    idea = _idea("Men without a job: 11.1%")
    idea["data_points"].append({"label": "1995", "value": 8.4, "unit": "%"})
    ideas = _hunt(FakeGemini({"a": idea}, {idea["title"]: _marks(8)}), "a")
    assert ideas[0].topic.data_points == []


def test_old_article_is_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    old = Article("https://e.com", "t", JOBS, datetime(2024, 6, 26, tzinfo=timezone.utc))
    monkeypatch.setattr(topic_judge, "fetch_article", lambda url: old)
    log: list[str] = []
    ideas = _hunt(FakeGemini({"a": _idea("Men: 11.1%"), LUSTIG: _story()}, {STORY: _marks(8)}), "a", log)
    assert [i.topic.title for i in ideas] == [STORY]
    assert "article ancien" in " ".join(log)


def test_only_one_ai_story_per_hunt() -> None:
    first, second = "AI jobs: 11.1% gone", "Nvidia staff grew 2.9%"
    client = FakeGemini(
        {"a": _idea(first), "b": _idea(second), LUSTIG: _story()},
        {first: _marks(9), second: _marks(8), STORY: _marks(7)},
    )
    assert [i.topic.title for i in _hunt(client, "ab")] == [first, STORY]
    busy = ["AI one", "AI two", "Nvidia three", "OpenAI four"]
    assert [i.topic.title for i in _hunt(client, "ab", recent_titles=busy)] == [STORY]


def test_story_without_figures_gets_an_illustration_and_its_proof() -> None:
    idea = _hunt(FakeGemini({LUSTIG: _story()}, {STORY: _marks(8)}), "", target_ideas=1)[0]
    assert idea.topic.visual_type == "illustration" and idea.topic.data_points == []
    assert PASSAGE in idea.source_posts[0]["content"]
    assert idea.topic.source_urls and idea.topic.source_post_ids == [LUSTIG]


def test_story_with_an_invented_quote_or_figure_is_refused() -> None:
    corpus = PAGES["Victor Lustig"].content
    fact = "Lustig sold the Eiffel Tower for scrap."
    assert verify_facts([{"fact": fact, "quote": PASSAGE.upper()}], corpus).facts == [fact]
    assert verify_facts([{"fact": fact, "quote": "he sold it twice to the same rich dealer"}], corpus).facts == []
    assert verify_facts([{"fact": "He sold it for $70,000.", "quote": PASSAGE}], corpus).facts == []


def test_hunt_survives_without_google_search(monkeypatch: pytest.MonkeyPatch) -> None:
    """22 December: the free key was refused Google Search, and the hunt said there was no subject."""
    client = FakeGemini({"a": _idea("Men: 11.1%"), LUSTIG: _story()}, {STORY: _marks(8), "Men: 11.1%": _marks(8)})
    client.search_down = True
    log: list[str] = []
    assert [i.topic.title for i in _hunt(client, "a", log)] == [STORY]  # a one-line blurb is not enough
    assert "recherche Google indisponible" in " ".join(log)
    readable = Article("https://example.com/a", "t", f"{JOBS} " * 12)
    monkeypatch.setattr(topic_judge, "fetch_article", lambda url: readable)
    assert len(_hunt(client, "a")) == 2


def test_best_sourced_idea_is_returned_when_none_reaches_the_bar() -> None:
    ideas = _hunt(FakeGemini({"a": _idea("Men: 11.1%"), LUSTIG: _story()}, {"Men: 11.1%": _marks(5), STORY: _marks(6)}), "a")
    assert [(i.topic.title, i.quality_score) for i in ideas] == [(STORY, 6)]
    assert ideas[0].judge_rationale.startswith("Meilleure option")


def test_technical_failure_is_never_called_a_lack_of_subjects(tmp_path, monkeypatch: pytest.MonkeyPatch) -> None:
    def broken(exc):
        def call(*_, **__):
            raise exc
        return SimpleNamespace(complete_json=call)

    for error in (ValueError("503"), BudgetExceeded("limit")):
        with pytest.raises(TechnicalFailure):
            _hunt(broken(error), "a")

    monkeypatch.setattr(engine, "GeminiClient", lambda **_: broken(ValueError("503 down")))
    store = PipelineStore(tmp_path / "s.json")
    settings = Settings(gemini_api_key="k", history_file=tmp_path / "h.json")
    with pytest.raises(TechnicalFailure):
        engine.hunt_ideas(store, settings, demo_posts=[_post("a")])
    assert store.get_state().activity_log[0].message.startswith("Panne technique")


def test_google_search_is_asked_once_then_skipped(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = []

    def refuse(model, **_):
        calls.append(model)
        raise ValueError("429 RESOURCE_EXHAUSTED")

    client = object.__new__(GeminiClient)
    client.model, client._auto_candidates = "gemini-3.5-flash-lite", None
    client.client = SimpleNamespace(models=SimpleNamespace(generate_content=refuse))
    monkeypatch.setattr(GeminiClient, "search_down", False)
    monkeypatch.setitem(llm_client.USAGE, "calls", 0)
    for _ in range(3):
        with pytest.raises(SearchUnavailable):
            client.complete_json("s", "u", use_google_search=True)
    assert calls == []  # no model on a free key: no call is wasted
    monkeypatch.setenv("GEMINI_SEARCH_MODEL", "search-model")
    for _ in range(3):
        with pytest.raises(SearchUnavailable):
            client.complete_json("s", "u", use_google_search=True)
    assert calls == ["search-model"]
    assert client.model == "gemini-3.5-flash-lite"


def test_evergreen_list_is_never_reused() -> None:
    first = evergreen.unused_titles(set(), 5)
    assert len(first) == 5
    everything = {page_id(t) for t in evergreen.unused_titles(set(), 10_000)}
    assert evergreen.unused_titles(everything, 5) == []


def test_hunt_replaces_drafts_that_were_all_held(tmp_path, monkeypatch: pytest.MonkeyPatch) -> None:
    from src import cli_actions

    store = PipelineStore(tmp_path / "s.json")
    monkeypatch.setattr(cli_actions, "PipelineStore", lambda **_: store)
    hunts, drafted = [], []

    def hunt(**kwargs):
        hunts.append(kwargs)
        idea = _hunt(FakeGemini({LUSTIG: _story()}, {STORY: _marks(8)}), "", target_ideas=1)[0]
        idea.idea_id = f"idea_{len(hunts)}"
        return store.add_ideas([idea], dedupe=False)

    def draft(idea_id, **_):
        drafted.append(idea_id)
        store.update_idea_status(idea_id, "ready" if len(drafted) > 1 else "queued")
        return _draft("x", 9)

    monkeypatch.setattr(cli_actions, "hunt_ideas", hunt)
    monkeypatch.setattr(cli_actions, "generate_content_for_idea", draft)
    cli_actions._run(cli_actions.parse_args(["--action", "hunt_generate"]))
    assert drafted == ["idea_1", "idea_2"]
    assert hunts[1]["demo_posts"] == []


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


def test_evergreen_subjects_survive_wikipedia_refusals(monkeypatch) -> None:
    def refused(*_args, **_kwargs):
        raise evergreen.requests.ConnectionError("429 Too Many Requests")

    monkeypatch.setattr(evergreen.requests, "get", refused)
    for title in evergreen.unused_titles(set(), 10_000):
        page = evergreen.fetch_page(title)
        assert page and page.id == page_id(title) and len(page.content) >= 800, title


# --- scope: financial markets and macroeconomics ---------------------------------------------

SMOKING = "Sweden daily smoking rate: 4.6% vs EU average: 20.64%"


def _smoking(market: str) -> dict:
    fact = "Average daily smoking across the EU was 20.64% in 2023."
    return {**_idea(SMOKING, [fact]), "market": market, "data_points": []}


@pytest.fixture
def smoking_page(monkeypatch: pytest.MonkeyPatch) -> None:
    text = "Average daily smoking across the EU was 20.64% in 2023, against 4.6% in Sweden. " * 12
    monkeypatch.setattr(topic_judge, "fetch_article", lambda url: Article(url, "t", text))


@pytest.mark.parametrize("market", ["none", "", "household_wealth"])
def test_smoking_in_sweden_is_never_chosen_again(smoking_page, market: str) -> None:
    """22 December: the only readable page won, although it was not about markets."""
    log: list[str] = []
    ideas = _hunt(FakeGemini({"a": _smoking(market), LUSTIG: _story()}, {SMOKING: _marks(10), STORY: _marks(5)}), "a", log)
    assert [i.topic.title for i in ideas] == [STORY]
    assert "hors marchés" in " ".join(log)


def test_editor_can_refuse_the_scope() -> None:
    title = "Men: 11.1% without a job"
    client = FakeGemini({"a": _idea(title), LUSTIG: _story()}, {title: {**_marks(10), "scope": 3}, STORY: _marks(7)})
    assert [i.topic.title for i in _hunt(client, "a")] == [STORY]


def test_other_accounts_keep_their_own_subjects(smoking_page) -> None:
    ideas = _hunt(FakeGemini({"a": _smoking("none")}, {SMOKING: _marks(8)}), "a", finance_only=False, target_ideas=1)
    assert [i.topic.title for i in ideas] == [SMOKING]


def test_every_prompt_of_a_finance_hunt_carries_the_scope() -> None:
    prompts: list[str] = []

    class Spy(FakeGemini):
        def complete_json(self, system_prompt, user_prompt, **kwargs):
            prompts.append(user_prompt)
            return super().complete_json(system_prompt, user_prompt, **kwargs)

    _hunt(Spy({"a": _idea("Men: 11.1%"), LUSTIG: _story()}, {"Men: 11.1%": _marks(8), STORY: _marks(8)}), "a")
    assert len(prompts) >= 5 and all(topic_judge.MARKET_SCOPE in p for p in prompts)


def test_blocked_articles_do_not_take_the_places(monkeypatch: pytest.MonkeyPatch) -> None:
    readable = Article("u", "t", "The central bank kept rates at 2.0%. " * 40)
    monkeypatch.setattr(topic_judge, "fetch_article", lambda url: readable if url.endswith("/z") else None)
    leads = [topic_judge._Lead([_post(f"p{i}").model_copy(update={"url": f"https://e.com/{i}"})], "", "") for i in range(12)]
    leads.append(topic_judge._Lead([_post("z").model_copy(update={"url": "https://e.com/z"})], "", ""))
    opened, _ = topic_judge._open_leads(leads)
    assert len(opened) == topic_judge.MAX_LEADS and opened[0].posts[0].id == "z"


def test_macro_subjects_pass_the_last_check() -> None:
    """23 December: a comparison of productivity growth was refused as out of scope."""
    for title in ("Australia's productivity growth: 0.3% vs 2% in the US", "UK government borrows less than expected"):
        assert not topic_judge.out_of_scope(SimpleNamespace(title=title, key_facts=[]))
    assert topic_judge.out_of_scope(SimpleNamespace(title=SMOKING, key_facts=[]))


# --- reviewer --------------------------------------------------------------------------------

SILVER = (
    "During the same period, the market price rose from roughly $9 to about $35 per ounce, and to more than $50 in "
    "January 1980. On March 27, 1980, silver closed at $10.80 per ounce, and Hunt-related positions were liquidated."
)


def _entry(n: int, support: str, quote: str = "") -> dict:
    return {"n": n, "support": support, "quote": quote}


def test_each_sentence_is_checked_against_the_source() -> None:
    """23 December: a rule drawn from one episode was published as a fact, and the reviewer gave 9.2."""
    moral = "Cornering a global asset almost always ends in a massive selloff."
    sentences = [
        "Silver went from $9 to over $50 in months.", "Hunt positions were then liquidated.", moral,
        "The brothers were greedy.", "Brokers panicked.",
    ]
    answers = [
        _entry(1, "source"), _entry(2, "source", "Hunt-related positions were liquidated"), _entry(3, "source", "x"),
        _entry(4, "none"), _entry(5, "source", "brokers were seen to panic"),
    ]
    unsupported, unproved = check_claims(sentences, answers, SILVER)
    assert unsupported == [moral, "The brothers were greedy."]  # the first one even if the model accepts it
    assert unproved == ["Brokers panicked."]
    assert check_claims(["It never recovered."], [_entry(1, "source", "it never recovered after that")], "And it never recovered after that.") == ([], [])


def test_sentences_keep_figures_and_initials_whole() -> None:
    text = "MUFG paid $4.3 billion. U.S. debt rose 2.5%! Why?"
    assert sentences_of(text) == ["MUFG paid $4.3 billion.", "U.S. debt rose 2.5%!", "Why?"]


def _review(marks: dict, tmp_path, facts: FactCheckReport) -> CriticReview:
    png = tmp_path / "c.png"
    png.write_bytes(b"0" * 9000)
    draft = _draft("Silver went from $9 to $50.", 1)
    draft.fact_check = facts
    seen: dict = {}

    def answer(**kwargs):
        seen.update(kwargs)
        return {"overall_score": 9.9, "verdict": "APPROVE", "main_weakness": "Trop sec.", **marks}

    review = review_draft_as_creator(draft, png, Settings(), llm_client=SimpleNamespace(complete_json_with_image=answer))
    # The old prompt showed an example with marks, and 12 of 30 drafts got exactly those marks.
    assert not re.search(r'_score": *\d', seen["user_prompt"])
    return review


MARKS = ("human_voice", "chart_authenticity", "scroll_stop_visual", "engagement_potential", "clarity_and_story")


def test_reviewer_score_separates_drafts(tmp_path) -> None:
    def marks(value: int, **changes: int) -> dict:
        return {f"{k}_score": changes.get(k, value) for k in MARKS}

    clean = FactCheckReport()
    invented = FactCheckReport(status="WARNING", unsupported_claims=["It always ends badly."])
    good = _review(marks(8), tmp_path, clean)
    assert (good.overall_score, good.verdict, good.summary) == (8.4, "APPROVE", "Trop sec.")
    dull = _review(marks(6), tmp_path, clean)
    assert dull.overall_score == 6.8 and dull.verdict == "REVISE"
    assert _review(marks(9, engagement_potential=4), tmp_path, clean).overall_score == 6
    wrong = _review(marks(9), tmp_path, invented)
    assert wrong.overall_score == 6 and "It always ends badly." in wrong.summary
    assert _review({}, tmp_path, clean).overall_score == 6  # no marks = average, not good
