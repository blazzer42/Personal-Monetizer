"""What changes in the prompts when an account is not about markets.

The original prompts were written for Equity Open Lab. Accounts on any other subject share the same
rules (sources, tone, length) but none of the finance examples, which the models would copy.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping, Optional, Sequence, Tuple

from src.processors.stories import tells_stories

GENERAL_JUDGE_INTRO = """You are the commissioning editor of an account on X about ONE subject, given in each request and written for the general public.

A GOOD IDEA has all of these:
- One surprising thing that a non-specialist understands in 5 seconds: a number, a contrast, a fact, a true story, how something works, or an episode of history.
- It is squarely about the subject of the account, and an ordinary person sees why it matters to them.
- It comes from a source. Figures are welcome when they exist, never required, and never invented.
- It states what happened, not what it "threatens" or "signals". Causes are claimed only if the source shows them.

WEAK (never):
- A news recap with dramatic words and no fact.
- A claim about a cause the source only suggests.
- A product launch, an update or a release note that only specialists would notice.
- "Record", "massive" or "unprecedented" without the figure.

"""

GENERAL_RELEVANCE = (
    "- relevance: 9 = at the heart of the account's subject and touches many people. "
    "5 = one company or a narrow group. 2 = specialists only, or beside the subject."
)

# Same five hook formulas, illustrated without money so that they do not pull a post towards finance.
_GENERAL_EXAMPLES = {
    "Use ONE proven finance formula": "Use ONE proven formula",
    "Apple now spends more on buybacks than Nike is worth.": "Cleopatra lived closer to the Moon landing than to the building of the Great Pyramid.",
    "In 2000, a house cost 4x income. Today it's 7x.": "In 1969, the computer that landed on the Moon had 4 KB of memory. Your phone has a million times more.",
    "The US now pays $3 billion a day in interest. That's $9 per American.": "A light-year is 9.5 trillion kilometers. At highway speed, that's 10 million years of driving.",
    "The stock market's best days happen during recessions.": "Most of the Sahara is rock and gravel. Only about a quarter is sand.",
}


def general_blueprint(text: str) -> str:
    """The format instructions without the finance examples."""
    for finance, general in _GENERAL_EXAMPLES.items():
        text = text.replace(finance, general)
    return text.partition("\n- REAL EXAMPLES from this account:")[0]


def is_markets(account_context: Optional[Mapping[str, Any]]) -> bool:
    """No account given means the original one, Equity Open Lab."""
    return bool((account_context or {}).get("markets", True))


def writer_system(prompts: Mapping[str, str], account_context: Optional[Mapping[str, Any]]) -> str:
    if tells_stories(account_context):
        key = "writer_system_stories"
    else:
        key = "writer_system" if is_markets(account_context) else "writer_system_general"
    return prompts.get(key, "You are a sharp independent analyst writer.")


@dataclass(frozen=True)
class Beat:
    """The subject an account covers, as the idea prompts need it."""

    niche: str
    scope: str
    markets: bool
    judge_system: str
    rank_system: str
    stories: bool = False
    pages: Tuple[str, ...] = ()  # Wikipedia pages chosen for a storytelling account.

    @property
    def off_topic(self) -> str:
        return "hors marchés et macroéconomie" if self.markets else "hors du thème du compte"

    @property
    def scope_scale(self) -> str:
        return "10 = squarely markets or macro, 1 = out of scope" if self.markets else "10 = squarely on the subject, 1 = off topic"


def theme_scope(niche: str, pillars: Sequence[str]) -> str:
    """Keyword searches bring back many homonyms: say what the account is about, and what it is not."""
    angles = f"\nIts usual angles: {'; '.join(pillars)}." if pillars else ""
    return (
        f"SCOPE (mandatory, comes before every other criterion): {niche}.{angles}\n"
        "The story itself must be about this subject. A post that only shares a word with it, or that needs "
        '"this could affect it" to be justified, is out of scope.'
    )
