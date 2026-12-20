"""Automatic checks shown in every review PR. They flag, they never silently fix."""
from __future__ import annotations

import re

from .config import get_config
from .models import Draft

ADVICE_PATTERNS = [
    r"\byou should (buy|sell|hold|invest|short)\b",
    r"\b(buy|sell|short) (it|this|now|the dip)\b",
    r"\bput your (money|savings)\b",
    r"\bguaranteed?\b",
    r"\bcan'?t lose\b",
    r"\b(to the moon|100x|10x your)\b",
    r"\bfinancial advice\b(?!.*not)",
    r"\bour price target\b",
    r"\bstrong buy\b",
]
NUMBER = re.compile(r"(?<![\w.])\$?\d[\d,]*(?:\.\d+)?\s?(?:%|bps|bn|billion|million|trillion|[kKmMbBtT]\b)?")


def _numbers(text: str) -> set[str]:
    return {re.sub(r"[\s,$]", "", m.group(0)).lower() for m in NUMBER.finditer(text) if len(m.group(0).strip()) > 1}


def run_checks(d: Draft) -> list[str]:
    brand = get_config().brand
    issues: list[str] = []
    text = "\n".join(d.posts) + "\n" + d.article_md
    low = text.lower()

    for pat in ADVICE_PATTERNS:
        if re.search(pat, low):
            issues.append(f"Possible investment-advice wording: /{pat}/")

    limit = 1200 if brand.get("x_premium") else 280
    for i, p in enumerate(d.posts):
        if len(p) > limit:
            issues.append(f"Post {i + 1} is {len(p)} chars (limit {limit})")
        if re.search(r"https?://", p):
            issues.append(f"Post {i + 1} contains a link (costs $0.20 via the API instead of $0.015)")
        if p.count("#") > 1:
            issues.append(f"Post {i + 1} has hashtags; the brand guide allows none")

    if d.kind == "article":
        disclaimer = (brand.get("disclaimer") or "").lower()[:30]
        if disclaimer and disclaimer not in d.article_md.lower():
            issues.append("Article is missing the disclaimer")
        words = len(d.article_md.split())
        if words < 500:
            issues.append(f"Article is short ({words} words)")

    if not d.sources:
        issues.append("No sources listed: credit the original authors before approving")

    # numbers in the text that do not appear in research notes or chart specs
    known = _numbers(d.research_notes + " " + " ".join(c.model_dump_json() for c in d.charts))
    unsourced = sorted(n for n in _numbers(text) - known if not re.fullmatch(r"\d{1,2}|20\d\d", n))
    if unsourced:
        issues.append("Numbers to double-check (not found in research notes): " + ", ".join(unsourced[:15]))
    return issues
