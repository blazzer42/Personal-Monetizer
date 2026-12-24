"""An account that tells true stories: no news, richer sources, strict wording about real people."""
import json

import pytest

from src import cli_actions, engine
from src.main import _build_demo_posts
from src.processors import topic_judge
from src.processors.curator import build_fallback_topics
from src.processors.fact_checker import fact_check_draft
from src.processors.idea_developer import find_story
from src.processors.stories import STORY_CATEGORY, STORY_EXCERPT_CHARS, story_excerpt
from src.processors.writer import build_fallback_draft, generate_draft
from src.scrapers import evergreen
from src.scrapers.models import RawPost
from src.utils.account_form import apply_account_form
from src.utils.accounts import AccountProfile, AccountRegistry
from src.utils.config import CONFIG_DIR, Settings
from src.utils.pipeline_store import PipelineStore
from tests.test_multi_accounts import FINANCE, FORM, Recorder

ACCOUNT = AccountRegistry().get_account("cyber_signal_desk")
OPENING = "The courier was an American clerk who worked for the embassy in 1951."
TURN = "In 1953 a cleaner found a hollow coin that opened when she dropped it on the stairs."
DOUBT = "Investigators alleged that the clerk owned it, but he was never charged."
FILLER = " ".join(f"The embassy kept a register of its visitors and closed page number {n}." for n in range(1000, 1400))
PAGE = f"{OPENING} {FILLER}\n\n== The coin ==\n{TURN} {DOUBT} {FILLER}"


class Scripted:
    """Stands in for Gemini: one answer per kind of request, and every prompt kept."""

    def __init__(self, titles=("Coin",), topic=None):
        self.titles, self.prompts, self.max_tokens = list(titles), [], []
        self.topic = topic if topic is not None else {
            "title": "A cleaner dropped a coin and it opened", "angle": "a", "recommended_format": "", "visual_type": "bar_chart",
            "visual_idea": "a coin",
            "key_facts": [{"fact": "In 1953 a cleaner found a hollow coin.", "quote": "a cleaner found a hollow coin that opened"}]}

    def complete_json(self, system_prompt, user_prompt, max_tokens=0, **_):
        self.prompts.append(f"{system_prompt}\n{user_prompt}")
        self.max_tokens.append(max_tokens)
        if '"titles"' in user_prompt:
            return {"titles": self.titles}
        if "Competing ideas" in user_prompt:
            return {"scores": [{"n": n, "surprise": 8, "relevance": 8, "clarity": 8, "chart": 8, "timeliness": 5, "scope": 9} for n in range(9)]}
        return self.topic


@pytest.fixture
def pages(monkeypatch):
    read = []

    def fetch(title, max_chars=20_000):
        read.append(title)
        return RawPost(id=evergreen.page_id(title), source="web", author_or_subreddit="Wikipedia", title=title,
                       url="https://en.wikipedia.org/wiki/Coin", published_at="2026-01-01T00:00:00+00:00", content=PAGE[:max_chars])

    monkeypatch.setattr(topic_judge, "fetch_page", fetch)
    return read


def _beat():
    return topic_judge.make_beat(ACCOUNT.niche, False, ACCOUNT.editorial_pillars, True, ACCOUNT.sources.wikipedia_pages)


def test_cyber_account_tells_stories_and_every_page_has_a_copy():
    assert ACCOUNT.stories
    titles = ACCOUNT.sources.wikipedia_pages
    copies = json.loads((CONFIG_DIR / "evergreen/stories.json").read_text(encoding="utf-8"))
    assert len(titles) == len(set(titles)) >= 40 and {"2001 anthrax attacks", "Edward Snowden"} <= set(titles)
    assert set(titles) == set(copies)
    assert all(len(page["text"]) >= 800 for page in copies.values())


def test_copies_are_used_when_wikipedia_refuses(monkeypatch):
    def refused(*_, **__):
        raise evergreen.requests.ConnectionError("429 Too Many Requests")

    monkeypatch.setattr(evergreen.requests, "get", refused)
    page = evergreen.fetch_page("Edward Snowden", 40_000)
    assert page and "Snowden" in page.content and len(page.content) > 20_000


def test_hunt_reads_stories_and_never_the_news(tmp_path, monkeypatch, pages):
    client = Scripted()
    monkeypatch.setattr(engine, "scrape_fresh_posts_parallel", lambda **_: pytest.fail("the news was scraped"))
    monkeypatch.setattr(engine, "GeminiClient", lambda **_: client)
    settings = Settings(gemini_api_key="x", history_file=tmp_path / "history.json", drafts_dir=tmp_path)
    ideas = engine.hunt_ideas(PipelineStore(tmp_path / "s.json"), settings, target_ideas=1, account=ACCOUNT)
    assert len(ideas) == 1 and set(pages) <= set(ACCOUNT.sources.wikipedia_pages)
    topic = ideas[0].topic
    assert (topic.recommended_format, topic.visual_type) == ("thread", "illustration")
    for prompt in client.prompts:
        assert "tells TRUE STORIES" in prompt or "how well it can be TOLD" in prompt
        assert not [w for w in FINANCE if w in prompt.lower()]


def test_a_told_story_is_not_told_again(pages):
    used = {evergreen.page_id(t) for t in ACCOUNT.sources.wikipedia_pages}
    leads = topic_judge._evergreen_leads(Scripted(titles=["Edward Snowden", "Coin"]), _beat(), [], used)
    assert [lead.posts[0].title for lead in leads] == ["Coin"]


def test_excerpt_keeps_the_proof_with_the_doubt_next_to_it():
    text = story_excerpt(PAGE, ["a cleaner found a hollow coin that opened"])
    assert len(text) <= STORY_EXCERPT_CHARS and "==" not in text
    assert text.index(OPENING) < text.index(TURN) < text.index(DOUBT)


def test_excerpt_finds_a_proof_that_runs_over_two_sentences():
    text = story_excerpt(PAGE, ["she dropped it on the stairs. Investigators alleged that the clerk"], max_chars=600)
    assert TURN in text and DOUBT in text


def test_writer_and_checker_get_the_whole_story(pages):
    lead = topic_judge._page_leads(["Coin"], _beat())[0]
    topic, reason = topic_judge._develop(lead, Scripted(), _beat())
    assert topic, reason
    post = lead.posts[0]
    assert post.category == STORY_CATEGORY
    padded = post.model_copy(update={"content": f"{'x' * 3000} {DOUBT}"})

    writer = Recorder(tweets=["One.", "Two."])
    draft = generate_draft(topic, [padded], Settings(), llm_client=writer, account_context=engine.account_context(ACCOUNT))
    assert DOUBT in writer.prompts[0]
    assert "TRUE STORY THREAD" in writer.prompts[0] and "never tried" in writer.prompts[0]
    assert not [w for w in FINANCE if w in writer.prompts[0].lower()]

    checker = Recorder(status="VERIFIED", sentences=[{"n": 1, "support": "none"}])
    report = fact_check_draft(draft, topic, [padded], Settings(), llm_client=checker, market_snapshots={})
    assert DOUBT in checker.prompts[0] and "makes someone more guilty" in checker.prompts[0]
    assert report.status == "WARNING" and "One." in report.unsupported_claims


def test_news_posts_are_checked_as_before():
    topic = build_fallback_topics(_build_demo_posts(), max_topics=1)[0]
    checker = Recorder(status="VERIFIED")
    fact_check_draft(build_fallback_draft(topic, Settings()), topic, _build_demo_posts(), Settings(), llm_client=checker, market_snapshots={})
    assert "TRUE STORY" not in checker.prompts[0]


def test_a_typed_idea_is_read_on_wikipedia(pages):
    idea = find_story("la pièce creuse", ACCOUNT, Settings(), llm_client=Scripted())
    assert idea and (idea.origin, idea.user_prompt) == ("user", "la pièce creuse")
    assert idea.topic.source_urls == ["https://en.wikipedia.org/wiki/Coin"] and pages == ["Coin"]


@pytest.mark.parametrize("client", [Scripted(titles=[]), Scripted(topic={"reject": "rien"})])
def test_a_typed_idea_without_story_falls_back(pages, client):
    assert find_story("x", ACCOUNT, Settings(), llm_client=client) is None


def test_typed_idea_uses_the_story_found(tmp_path, monkeypatch, pages):
    from src.processors import idea_developer

    monkeypatch.setattr(idea_developer, "GeminiClient", lambda **_: Scripted())
    monkeypatch.setattr(idea_developer, "research_idea", lambda *_, **__: pytest.fail("the news was searched"))
    from src.utils import accounts as accounts_module
    monkeypatch.setattr(accounts_module, "DATA_DIR", tmp_path)
    real = accounts_module.resolve_account_paths
    monkeypatch.setattr(cli_actions, "resolve_account_paths", lambda account_id: real(account_id, tmp_path))
    cli_actions.main(["--action", "submit_idea", "--account-id", "cyber_signal_desk", "--request-id", "r1",
                      "--payload", json.dumps({"text": "coin", "generate": False})])
    ideas = PipelineStore(real("cyber_signal_desk", tmp_path)[0]).get_state().ideas
    assert [i.idea_id for i in ideas] == ["idea_user_r1"] and ideas[0].topic.title.startswith("A cleaner")


def test_form_switches_an_account_to_stories(tmp_path):
    registry = AccountRegistry(profiles_dir=tmp_path / "accounts")
    account = apply_account_form(registry, {**FORM, "content_mode": "stories", "keywords": []})
    assert account.stories
    old_app = {k: v for k, v in FORM.items() if k != "content_mode"}
    assert apply_account_form(registry, old_app).stories  # an app that has not been updated changes nothing
    with pytest.raises(ValueError):
        apply_account_form(registry, {**FORM, "content_mode": "gossip"})

    cyber = {**FORM, "account_id": "cyber_signal_desk", "niche": ACCOUNT.niche}
    assert apply_account_form(registry, cyber).sources.wikipedia_pages == ACCOUNT.sources.wikipedia_pages
    assert apply_account_form(registry, {**cyber, "niche": "Cooking"}).sources.wikipedia_pages == []


def test_the_main_account_never_tells_stories():
    assert not AccountProfile(account_id="market_signal_lab", name="x", content_mode="stories").stories
