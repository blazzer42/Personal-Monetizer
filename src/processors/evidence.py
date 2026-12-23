"""Deterministic number checks: is a figure really in the source, or did a model make it up?"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Iterable, List, Sequence

_SCALES = {
    "k": 1e3, "thousand": 1e3,
    "m": 1e6, "mn": 1e6, "million": 1e6,
    "b": 1e9, "bn": 1e9, "billion": 1e9,
    "t": 1e12, "tn": 1e12, "trillion": 1e12,
}
_NUMBER_RE = re.compile(
    r"(?<![A-Za-z0-9.,])(?P<num>\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?)"
    r"(?:(?P<pct>\s?%|[\s-]?per\s?cent\b|[\s-]percentage\b)"
    r"|[\s-]?(?P<scale>thousand|million|billion|trillion|mn|bn|tn|[kmbt])\b)?",
    flags=re.IGNORECASE,
)
# Names that contain digits without stating a figure.
_NAMES_RE = re.compile(r"S&P\s?\d+|\b401\(?k\)?|\b24/7\b|\bRussell\s?\d+|\bNasdaq[\s-]?100\b", flags=re.IGNORECASE)


@dataclass(frozen=True)
class Figure:
    """One number found in a text."""

    text: str
    value: float
    decimals: int
    percent: bool
    scale: float

    @property
    def is_year(self) -> bool:
        return not self.percent and self.scale == 1 and self.decimals == 0 and 1900 <= self.value <= 2100

    @property
    def is_trivial(self) -> bool:
        """Small bare integers ("2 reasons", "top 10") carry no claim worth checking."""
        return not self.percent and self.scale == 1 and self.decimals == 0 and self.value <= 12

    @property
    def full(self) -> float:
        return self.value * self.scale


def figures(text: str) -> List[Figure]:
    """Extract the numbers of an English text (product and index names are ignored)."""
    found: List[Figure] = []
    for match in _NUMBER_RE.finditer(_NAMES_RE.sub(" ", text or "")):
        raw = match.group("num").replace(",", "")
        found.append(
            Figure(
                text=match.group(0).strip(),
                value=float(raw),
                decimals=len(raw.split(".")[1]) if "." in raw else 0,
                percent=bool(match.group("pct")),
                scale=_SCALES.get((match.group("scale") or "").lower(), 1.0),
            )
        )
    return found


def _matches(claim: Figure, source: Figure) -> bool:
    if claim.percent != source.percent:
        return False
    # A claim may round the source ("$16.5M" for "$16.46M"), never the reverse.
    tolerance = 0.5 * 10 ** (-claim.decimals) * claim.scale
    if claim.is_year or (claim.scale == 1 and claim.decimals == 0 and source.scale == 1 and source.decimals == 0):
        return claim.value == source.value
    return abs(claim.full - source.full) <= tolerance * 1.0001


def _derived(claim: Figure, base: Sequence[Figure]) -> bool:
    """True when the claim is a ratio, difference or percent change of two verified figures."""
    values = [f for f in base if not f.is_year and f.full]
    step = max(0.5 * 10 ** (-claim.decimals) * claim.scale, 1e-9)
    for a in values:
        for b in values:
            if a is b or a.percent != b.percent:
                continue
            candidates = [a.full - b.full] if claim.percent == a.percent else []
            candidates.append((a.full / b.full - 1) * 100 if claim.percent else a.full / b.full)
            if any(abs(c - claim.full) <= step for c in candidates):
                return True
    return False


def unsupported_figures(text: str, corpus: str, derive_from: Iterable[str] = ()) -> List[str]:
    """Return the numbers of ``text`` that ``corpus`` does not contain.

    Args:
        text: Claim to check (title, fact, tweet).
        corpus: Source text.
        derive_from: Verified facts. Simple arithmetic on their numbers is accepted.
    """
    known = figures(corpus)
    base = [f for fact in derive_from for f in figures(fact)]
    return [
        claim.text
        for claim in figures(text)
        if not claim.is_trivial
        and not any(_matches(claim, source) for source in known)
        and not _derived(claim, base)
    ]


def is_verified_fact(fact: str, corpus: str) -> bool:
    """True when the fact states at least one real figure and all its numbers are in the corpus."""
    stated = [f for f in figures(fact) if not f.is_year and not f.is_trivial]
    return bool(stated) and not unsupported_figures(fact, corpus)


def contains_quote(quote: str, corpus: str, min_words: int = 6) -> bool:
    """True when the passage is really in the source, ignoring case, punctuation and spacing."""
    words = re.findall(r"\w+", (quote or "").lower())
    return len(words) >= min_words and f" {' '.join(words)} " in f" {' '.join(re.findall(r'\w+', corpus.lower()))} "


def sentences_of(text: str) -> List[str]:
    """Split a short English text into sentences ("$4.3 billion" and "U.S. debt" stay whole)."""
    parts = re.split(r"(?<=[.!?])(?<!\b[A-Z]\.)\s+|\n+", text or "")
    return [p.strip() for p in parts if re.search(r"\w", p)]


def count_figures(facts: Iterable[str]) -> int:
    """Number of distinct figures (years and small bare integers excluded) stated by the facts."""
    return len({(f.full, f.percent) for fact in facts for f in figures(fact) if not f.is_year and not f.is_trivial})


def numeric_excerpt(text: str, max_chars: int = 1500) -> str:
    """Keep the sentences that carry numbers (plus the opening), in their original order."""
    sentences = [s.strip() for s in re.split(r"(?<=[.!?])\s+", " ".join((text or "").split())) if s.strip()]
    order = sorted(
        range(len(sentences)),
        key=lambda i: (i != 0, not any(not f.is_trivial for f in figures(sentences[i])), i),
    )
    kept: List[int] = []
    used = 0
    for i in order:
        if used + len(sentences[i]) + 1 > max_chars:
            continue
        kept.append(i)
        used += len(sentences[i]) + 1
    return " ".join(sentences[i] for i in sorted(kept)) or (text or "")[:max_chars]
