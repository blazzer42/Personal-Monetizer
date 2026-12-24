"""Several accounts in one app: nothing of the main account may appear in another one's posts."""
import json
import re
from pathlib import Path

import pytest

from src import cli_actions, engine
from src.main import _build_demo_posts, _produce_verified_draft
from src.processors import topic_judge
from src.processors.curator import build_fallback_topics
from src.processors.illustration import BACKDROPS, HOUSE_BLUE, _light, _rgb, render_illustration, tint
from src.processors.visual_generator import series_tag_for
from src.processors.writer import rewrite_tweets
from src.utils import accounts as accounts_module
from src.utils.account_form import apply_account_form
from src.utils.accounts import FLAGSHIP_ACCOUNT_ID, AccountRegistry, resolve_account_settings
from src.utils.config import Settings
from src.utils.pipeline_store import PipelineStore

FORM = {
    "account_id": "compte_space01", "name": "Space Facts Lab", "handle": "SpaceFactsLab", "niche": "Space, planets and rockets",
    "tone": "curious, a little funny", "keywords": ["NASA", "asteroid"], "feeds": ["https://astro.substack.com/p/hello"],
    "subreddits": ["r/space"], "accent_color": "#6d28d9", "substack_url": "https://spacefacts.substack.com/",
}
LEAKS = ("EquityOpenLab", "equityopenlab", "Equity Open Lab", "The Sunday Lab", "Money Explained")
FINANCE = ("finance", "stock market", "mortgage", "buyback", "401k", "nvidia", "macroeconomics", "savings")


@pytest.fixture
def registry(tmp_path):
    return AccountRegistry(profiles_dir=tmp_path / "accounts")


class Recorder:
    """Stands in for Gemini and keeps every prompt."""

    def __init__(self, **answer):
        self.answer, self.prompts = answer, []

    def complete_json(self, system_prompt, user_prompt, **_):
        self.prompts.append(f"{system_prompt}\n{user_prompt}")
        return self.answer


def test_phone_account_is_saved_listed_and_updated(registry):
    account = apply_account_form(registry, FORM)
    assert (account.handle, account.accent_color) == ("@SpaceFactsLab", "#6D28D9")
    assert account.sources.substacks[0]["url"] == "https://astro.substack.com/feed"
    assert account.sources.subreddits[0]["name"] == "space"
    ids = [a.account_id for a in registry.list_accounts()]
    assert ids[0] == FLAGSHIP_ACCOUNT_ID and ids[-1] == "compte_space01"

    apply_account_form(registry, {**FORM, "name": "Space Lab"})
    assert registry.get_account("compte_space01").name == "Space Lab"
    assert len(registry.list_accounts()) == len(ids)


@pytest.mark.parametrize("change", [
    {"account_id": FLAGSHIP_ACCOUNT_ID}, {"account_id": "../../x"}, {"name": ""}, {"niche": ""}, {"keywords": []}, {"handle": "a b"},
    {"accent_color": "red"}, {"feeds": ["http://example.com/rss"]}, {"feeds": ["https://localhost/rss"]}, {"substack_url": "javascript:alert(1)"},
    {"subreddits": ["a/../b"]}, {"keywords": "NASA"}, {"credentials": {}},
])
def test_bad_account_forms_are_refused(registry, change):
    with pytest.raises(ValueError):
        apply_account_form(registry, {**FORM, **change})
    assert "compte_space01" not in [a.account_id for a in registry.list_accounts()]


def test_new_account_never_uses_the_main_x_keys(registry, monkeypatch):
    for name in ("X_API_KEY", "X_API_SECRET", "X_ACCESS_TOKEN", "X_ACCESS_TOKEN_SECRET", "X_BEARER_TOKEN"):
        monkeypatch.setenv(name, "main-account-key")
    settings = resolve_account_settings(apply_account_form(registry, FORM), Settings(x_api_key="main-account-key"))
    assert not any([settings.x_api_key, settings.x_api_secret, settings.x_access_token, settings.x_access_token_secret, settings.x_bearer_token])
    assert resolve_account_settings(registry.get_account(FLAGSHIP_ACCOUNT_ID), Settings()).x_api_key == "main-account-key"


def _write(account, tmp_path):
    client = Recorder(tweets=["A day on Venus is longer than its year."], hook="A day on Venus is longer than its year.",
                      objects=["comet"], layout="hero", headline="Venus turns very slowly")
    topic = build_fallback_topics(_build_demo_posts(), max_topics=1)[0].model_copy(
        update={"title": "Venus", "angle": "a", "key_facts": ["Venus turns slowly"], "tickers": [], "visual_type": "illustration",
                "visual_idea": "a planet", "source_post_ids": [], "source_urls": [], "source_names": ["nasa.gov"]})
    settings = Settings(max_revision_rounds=0, enable_live_fact_check=False)
    draft = _produce_verified_draft(
        topic=topic, source_posts=[], day_dir=tmp_path, settings=settings, effective_dry_run=False, skip_render=True,
        llm_client=client, critic_client=client, writer_client=client, format_override="thread",
        account_context=engine.account_context(account))
    return client.prompts, draft


def test_posts_and_images_of_another_account_hold_nothing_of_the_main_one(registry, tmp_path, monkeypatch):
    monkeypatch.setattr("src.main.fetch_comments_for_posts", lambda *_: [])
    prompts, draft = _write(apply_account_form(registry, FORM), tmp_path)
    everything = "\n".join(prompts) + draft.visual.full_html
    assert not [w for w in LEAKS if w in everything]
    writer = next(p for p in prompts if "Publication niche" in p)
    assert not [w for w in FINANCE if w in writer.lower()]
    for own in ("Space, planets and rockets", "curious, a little funny", "https://spacefacts.substack.com", "Follow @SpaceFactsLab"):
        assert own in writer
    assert "@SpaceFactsLab" in draft.visual.full_html and HOUSE_BLUE not in draft.visual.full_html

    no_handle, _ = _write(apply_account_form(registry, {**FORM, "handle": "", "substack_url": ""}), tmp_path)
    assert not [w for w in LEAKS if w in "\n".join(no_handle)]


def test_main_account_keeps_its_own_voice_and_links(registry, tmp_path, monkeypatch):
    monkeypatch.setattr("src.main.fetch_comments_for_posts", lambda *_: [])
    prompts, draft = _write(registry.get_account(FLAGSHIP_ACCOUNT_ID), tmp_path)
    writer = next(p for p in prompts if "Publication niche" in p)
    for own in ("Follow @EquityOpenLab", "https://equityopenlab.substack.com", "401k", "buybacks"):
        assert own in writer
    assert "{handle}" not in writer and "@EquityOpenLab" in draft.visual.full_html
    assert series_tag_for("thread", "@EquityOpenLab") and not series_tag_for("thread", "@SpaceFactsLab")


def test_rewrite_uses_the_voice_of_the_account(registry):
    client = Recorder(tweets=["new"])
    rewrite_tweets(["old"], "shorter", Settings(), llm_client=client, account_context=engine.account_context(apply_account_form(registry, FORM)))
    assert "401k" not in client.prompts[0]


def test_idea_prompts_follow_the_theme(registry):
    account = apply_account_form(registry, FORM)
    client = Recorder(leads=[], titles=[], scores=[])
    beat = topic_judge.make_beat(account.niche, account.markets, account.editorial_pillars)
    post = _build_demo_posts()[0].model_copy(update={"title": "Asteroid", "content": "rock"})
    topic_judge._scout([post], client, beat, [], [], "", lambda _: None, None)
    topic_judge._evergreen_leads(client, beat, [], [])
    topic_judge._develop(topic_judge._Lead([post], "t", "r", corpus="rock"), client, beat)
    topic = build_fallback_topics(_build_demo_posts(), max_topics=1)[0].model_copy(
        update={"title": "Venus", "angle": "a", "key_facts": [], "visual_idea": "", "data_points": []})
    topic_judge._rank([topic], client, [], "", beat)
    assert len(client.prompts) == 4
    for prompt in client.prompts:
        assert "SCOPE (mandatory, comes before every other criterion): Space, planets and rockets" in prompt
        assert not [w for w in FINANCE if w in prompt.lower()], prompt[:200]


def test_searches_use_only_the_sources_of_the_account(registry, monkeypatch):
    calls = {}
    for name in ("substack", "reddit", "hackernews", "x", "last30days"):
        monkeypatch.setattr(engine, f"scrape_{name}", lambda _n=name, **kw: calls.setdefault(_n, kw) and [])
    everything = ["substack", "reddit", "hackernews", "x", "last30days"]
    engine.scrape_fresh_posts_parallel(Settings(), preferred_sources=everything, account=apply_account_form(registry, FORM))
    assert calls["hackernews"]["queries_override"] == calls["last30days"]["queries_override"] == ["NASA", "asteroid"]
    assert "fxmacrodata" not in calls["last30days"]["sources_override"] and "x" not in calls

    calls.clear()  # without feeds or subreddits, the finance ones must not be used instead
    engine.scrape_fresh_posts_parallel(
        Settings(), preferred_sources=everything, account=apply_account_form(registry, {**FORM, "feeds": [], "subreddits": []}))
    assert set(calls) == {"hackernews", "last30days"}


@pytest.fixture
def cli(tmp_path, monkeypatch):
    """The command line, working in a temporary data folder."""
    monkeypatch.setattr(accounts_module, "DATA_DIR", tmp_path)
    real = accounts_module.resolve_account_paths
    monkeypatch.setattr(cli_actions, "resolve_account_paths", lambda account_id: real(account_id, tmp_path))
    return tmp_path


def test_scheduled_run_covers_the_chosen_accounts_and_survives_a_failure(cli, monkeypatch):
    cli_actions.main(["--action", "account", "--payload", json.dumps(FORM)])
    hunted = []

    def hunt(account, **_):
        hunted.append(account.account_id)
        if account.account_id == FLAGSHIP_ACCOUNT_ID:
            raise RuntimeError("quota")
        return []

    monkeypatch.setattr(cli_actions, "hunt_ideas", hunt)
    scheduled = ["--action", "hunt", "--from-config", "--every-account"]
    with pytest.raises(RuntimeError, match="market_signal_lab"):
        cli_actions.main(scheduled)
    assert hunted == [FLAGSHIP_ACCOUNT_ID]  # a new account waits for its owner to turn it on

    cli_actions.main(["--action", "config", "--account-id", "compte_space01", "--payload", '{"auto_run": true}'])
    with pytest.raises(RuntimeError):
        cli_actions.main(scheduled)
    assert hunted[1:] == [FLAGSHIP_ACCOUNT_ID, "compte_space01"]


def test_daily_posts_are_drafted_once_even_with_several_start_times(cli, monkeypatch):
    """24 December: GitHub never started the only daily run."""
    outcomes = iter([RuntimeError("quota"), None, None])
    runs = []

    def run(args):
        runs.append(args.account_id)
        failure = next(outcomes)
        if failure:
            raise failure

    monkeypatch.setattr(cli_actions, "_run", run)
    args = cli_actions.parse_args(["--action", "hunt_generate", "--from-config", "--every-account"])
    registry = AccountRegistry(profiles_dir=cli / "accounts")
    with pytest.raises(RuntimeError):
        cli_actions._run_every_account(args, registry)  # a failed try leaves the day open
    for _ in range(3):
        cli_actions._run_every_account(args, registry)
    assert runs == [FLAGSHIP_ACCOUNT_ID] * 2
    PipelineStore(store_path=cli / "pipeline_store.json").update_config({"last_daily_run": "2026-12-23"})
    cli_actions._run_every_account(args, registry)
    assert len(runs) == 3


def test_every_cron_ends_with_the_pattern_that_picks_its_action():
    text = (Path(cli_actions.__file__).parents[1] / ".github/workflows/pipeline.yml").read_text(encoding="utf-8")
    crons = re.findall(r"cron: '([^']+)'", text)
    ends = [" ".join(c.split()[2:]) for c in crons]
    assert ends == ["* * *"] * 3 + ["* * 1-5", "* * 0"]
    assert not any(c.split()[0] in {"0", "30"} for c in crons)  # busiest minutes at GitHub


def test_phone_account_survives_the_trip_through_the_site(cli):
    from scripts.build_pages import build_pages_site

    cli_actions.main(["--action", "account", "--payload", json.dumps(FORM)])
    main_store = PipelineStore(store_path=cli / "pipeline_store.json")
    main_store.add_activity("x")
    site = build_pages_site(output_dir=cli / "_site", store_path=main_store.path, history_path=cli / "h.json", drafts_dir=cli / "drafts")
    state = json.loads((site / "state.json").read_text())
    assert "compte_space01" in [a["account_id"] for a in state["accounts"]]
    assert state["accounts_state"]["compte_space01"]["config"]["auto_run"] is False
    assert state["accounts_state"][FLAGSHIP_ACCOUNT_ID]["config"]["auto_run"] is True
    # What the next run restores into data/accounts/.
    restored = AccountRegistry(profiles_dir=site / "accounts")
    assert restored.get_account("compte_space01").niche == FORM["niche"]


@pytest.mark.parametrize("accent", ["#0F766E", "#15803D", "#6D28D9", "#BE185D", "#C2410C"])
def test_illustrations_take_the_account_colour_and_stay_as_readable(accent):
    for look in BACKDROPS:
        for shade in (look.sky, look.disc, look.ground):
            assert abs(_light(_rgb(tint(shade, accent))) - _light(_rgb(shade))) < 3
            assert tint(shade, HOUSE_BLUE) == shade
    page = render_illustration({"objects": ["house"], "layout": "hero", "headline": "Hi"}, "s", False, "", "@x", "", accent)
    assert HOUSE_BLUE not in page
