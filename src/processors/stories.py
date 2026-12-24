"""Accounts that tell true stories (hackers, spies, leaks, investigations) instead of the news.

A story is read from one Wikipedia page, told as a thread, and checked sentence by sentence like any
other post. These stories name real people and attract legends, so the rules on wording are strict.
"""

from __future__ import annotations

import re
from typing import Any, List, Mapping, Optional, Sequence

from src.scrapers.models import RawPost

STORY_CATEGORY = "story"
STORY_PAGE_CHARS = 40_000
STORY_EXCERPT_CHARS = 6_000

STORY_JUDGE_INTRO = """You are the commissioning editor of an account on X that tells TRUE STORIES to the general public. The subject of the account is given in each request.

A GOOD STORY has all of these:
- A person the reader can follow, who wants something, hides something or notices something.
- A stake anyone understands: a life, a secret, a fortune, a country, a freedom.
- A turn: the moment when what everybody believed stops being true.
- A detail so odd that people repeat it to a friend the same evening (a typo, a billing error, a wrong address).
- A source that states every step. Nothing is added to make it better: no dialogue, thought, motive or scene that the source does not give.

WEAK (never):
- A biography, a definition, a technical description, a list of consequences.
- "He changed the world" without the scene where it happened.
- A story everybody already knows told the usual way. Look for the part people never heard.

REAL PEOPLE:
- Keep the exact status the source gives: suspected, accused, charged, convicted, cleared, pardoned, never tried. A suspect is never "the killer" or "the hacker".
- When the source says that something is disputed, unproven or a legend, the story says it too.
- Victims are named only if the story needs them, without gruesome details. A suicide is never the hook, and its method is never given.
- Never explain how to make a weapon, a poison or a malware, or how to break into something.

"""

STORY_TELLABLE = (
    "- relevance: how well it can be TOLD. 9 = one person, a clear stake and a turn nobody expects. "
    "5 = interesting events without anyone to follow. 2 = a topic, a biography or a list, no story."
)

_HOOKS = """Pick the pattern that fits the facts. The examples show the shape only, never reuse them:
    A) The impossible scene: "In 1925, a man sold the Eiffel Tower for scrap. He didn't own it."
    B) The small thing that changes everything: "In 1862, a soldier found three cigars in a field. They were wrapped in the enemy's battle plan."
    C) The trap: "In 1945, a painter was accused of selling a Vermeer to the Nazis. To save himself, he had to prove it was a fake."
    D) The open question: "Two men dressed as police officers walked into a Boston museum in 1990. The 13 works they took were never found."
    A hook is one or two short sentences, with a person and an action, and it stops BEFORE the explanation. It must be literally true when read alone.
    Never announce the story: no "This is the story of", "What happened next", "You won't believe", "Meet X", "Little did he know"."""

STORY_THREAD = f"""FORMAT BLUEPRINT: TRUE STORY THREAD ("thread"):
- Output 5 to 8 tweets in `tweets` (EVERY tweet STRICTLY <= 270 chars, ZERO em-dashes, no numbering). Fewer is better than padding.
- Tweet 1, THE HOOK. {_HOOKS}
- Tweet 2, THE SCENE: who, where, when, and what this person wants or fears. One concrete detail from the source.
- Middle tweets, THE CLIMB: one event per tweet, in the order it happened, each one making things worse or stranger. End each tweet on the fact that raises the next question, not on a teaser.
- THE TURN: the discovery, mistake or betrayal. Keep it for the second half. Tweet 1 must not give it away.
- Last tweet, THE END: what became of the people, with its date, then the one fact that stays in mind. If the case is still open or disputed, that is the ending. No moral, no lesson, no summary.
- Every tweet is understood alone: repeat the name rather than "he" at the start of a tweet.
- Past tense. Active verbs. Sentences of 5 to 15 words, with one very short sentence when it hits.
- Explain a technical thing by what it did to someone, in a few plain words."""

STORY_POST = f"""FORMAT BLUEPRINT: TRUE STORY IN ONE POST ("single_post"):
- Output EXACTLY 1 tweet in `tweets` (TARGET <= 250 chars, HARD MAX 270 chars): 2 to 4 short sentences, zero em-dashes, emojis or hashtags.
- First sentence, THE HOOK. {_HOOKS}
- Then one sentence with the turn, and stop on the most surprising fact. No moral, no question."""

STORY_LONG_FORM = """
STORY RULES for the long text:
- Open in the middle of the decisive scene, then go back to the beginning and tell it in order. Each H2 opens a new chapter with an event, never a theme.
- Give the doubts and the competing versions their own chapter when the source has any.
- No product pitch, checklist or playbook: the reader came for the story."""

STORY_CHECK = """
These sentences tell a TRUE STORY about real people. Also answer "none" when the sentence:
- makes someone more guilty, more certain or more important than the source does (a suspect called the culprit, "stole" where the source says "allegedly", a theory told as a fact);
- adds a scene, a gesture, a line of dialogue, a thought, a feeling or a motive that the source does not give;
- changes the order of events, or links two events as cause and effect when the source only places them side by side;
- tells as established something the source calls disputed, unproven or a legend.
"""


def tells_stories(account_context: Optional[Mapping[str, Any]]) -> bool:
    """True when the account given to the writer is a storytelling one."""
    context = account_context or {}
    return context.get("content_mode") == "stories" and not context.get("markets")


def story_blueprint(fmt: str, long_form: str) -> str:
    """How to tell the story in this format. ``long_form`` is the usual blueprint of the article formats."""
    if fmt in {"x_article", "substack_article", "article"}:
        return long_form + "\n" + STORY_LONG_FORM
    return STORY_POST if fmt == "single_post" else STORY_THREAD


def excerpt_limit(post: RawPost, usual: int) -> int:
    """A news post needs a paragraph of source. A story needs all its passages, or its middle gets invented."""
    return STORY_EXCERPT_CHARS if post.category == STORY_CATEGORY else usual


def _words(text: str) -> str:
    return " ".join(re.findall(r"\w+", text.lower()))


def story_excerpt(text: str, quotes: Sequence[str], max_chars: int = STORY_EXCERPT_CHARS) -> str:
    """The opening of the page and the passages around the proofs, in the order of the page.

    The opening says how the story ends and what is disputed. The sentences next to a proof carry the
    "allegedly" and "according to" that a quote alone would lose.
    """
    sentences = [s.strip() for s in re.split(r"(?<=[.!?])\s+|\n+", text) if s.strip() and not s.strip().startswith("==")]
    proofs = [_words(q) for q in quotes if q.strip()]
    plain = [_words(s) for s in sentences]
    hits: List[int] = []
    for proof in proofs:
        for i, sentence in enumerate(plain):
            pair = f"{sentence} {plain[i + 1]}" if i + 1 < len(plain) else sentence
            if proof in pair:
                hits += [i] if proof in sentence else [i, i + 1]
                break
    near = [i + step for step in (1, -1, 2, -2) for i in hits]
    kept: set[int] = set()
    used = 0
    for i in [*hits, *range(min(6, len(sentences))), *near, *range(len(sentences))]:
        if i in kept or not 0 <= i < len(sentences) or used + len(sentences[i]) + 1 > max_chars:
            continue
        kept.add(i)
        used += len(sentences[i]) + 1
    return " ".join(sentences[i] for i in sorted(kept))
