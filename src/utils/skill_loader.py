"""Surgical section-based loader for installed open-source GitHub skills in ``.agents/skills/``.

Extracts the exact actionable checklists from ``humanizer``, ``social`` (including ``x-algorithm.md``),
``copywriting`` (including ``references/ai-tells.md``), and ``ui-ux-pro-max``—never slicing blindly
across the top of a file before the real rules even begin.
"""

from __future__ import annotations

import re
from functools import lru_cache
from pathlib import Path
from typing import Dict, Iterable, Literal

from src.utils.config import SKILLS_DIR
from src.utils.logger import get_logger

logger = get_logger(__name__)

SkillFormat = Literal["single_post", "thread", "substack_article", "article"]

_HEADING_RE = re.compile(r"(?m)^(#{2,3})\s+(.+?)\s*$")
_BEFORE_AFTER_RE = re.compile(
    r"(?m)^\*\*Before\*\*\n(?:>.*\n?)+\n*\*\*After\*\*\n(?:>.*\n?)+",
)
_KEEP_BLOCK_RE = re.compile(r"(?m)^\*\*Keep.*?\*\*\n(?:>.*\n?)+")


def _strip_frontmatter(text: str) -> str:
    if text.startswith("---"):
        parts = text.split("---", 2)
        if len(parts) == 3:
            return parts[2].strip()
    return text.strip()


def _extract_sections(
    rel_path: str,
    target_headings: Iterable[str],
    *,
    strip_examples: bool = True,
    max_chars: int = 1200,
) -> str:
    """Extract only the requested Markdown ``##`` / ``###`` sections from an installed skill."""
    full_path: Path = SKILLS_DIR / rel_path
    if not full_path.exists():
        logger.debug("Skill file not found: %s", full_path)
        return ""

    text = _strip_frontmatter(full_path.read_text(encoding="utf-8", errors="ignore"))
    targets = [h.strip().lower() for h in target_headings]
    matches = list(_HEADING_RE.finditer(text))
    extracted: list[str] = []

    for i, match in enumerate(matches):
        level = len(match.group(1))
        title = match.group(2).strip().lower()
        if not any(t == title or title.startswith(t) for t in targets):
            continue

        start = match.start()
        end = len(text)
        for nxt in matches[i + 1 :]:
            if len(nxt.group(1)) <= level:
                end = nxt.start()
                break

        chunk = text[start:end].strip()
        if strip_examples:
            chunk = _BEFORE_AFTER_RE.sub("", chunk)
            chunk = _KEEP_BLOCK_RE.sub("", chunk)
            chunk = re.sub(r"\n{3,}", "\n\n", chunk)
        extracted.append(chunk.strip())

    joined = "\n\n".join(extracted).strip()
    if len(joined) > max_chars:
        trimmed = joined[:max_chars]
        return trimmed.rsplit("\n", 1)[0].strip() or trimmed
    return joined


def _extract_x_writing_rules(max_chars: int = 950) -> str:
    """Extract only the copy-relevant X algorithm rules (1, 3, 4, 6, 7, 8) + reach killers."""
    raw = _extract_sections(
        "social/references/x-algorithm.md",
        ["The 10 rules", "What kills reach"],
        strip_examples=False,
        max_chars=3200,
    )
    if not raw:
        return ""

    kept_lines: list[str] = []
    skip_rule = False
    for line in raw.splitlines():
        stripped = line.strip()
        # Skip purely operational rules (60-min spacing, video duration, 30-min reply presence)
        if re.match(r"^(2|5|9|10)\.\s", stripped):
            skip_rule = True
            continue
        if re.match(r"^(1|3|4|6|7|8)\.\s", stripped) or stripped.startswith("##"):
            skip_rule = False
        if not skip_rule:
            kept_lines.append(line)

    compact = re.sub(r"\n{3,}", "\n\n", "\n".join(kept_lines)).strip()
    if len(compact) > max_chars:
        return compact[:max_chars].rsplit("\n", 1)[0].strip()
    return compact


@lru_cache(maxsize=8)
def load_writer_skill_guidelines(format_type: SkillFormat = "thread") -> str:
    """Load token-efficient, format-specific writing rules from installed GitHub skills."""
    sections: list[str] = []

    if format_type in {"single_post", "thread"}:
        x_rules = _extract_x_writing_rules(max_chars=920)
        social_tells = _extract_sections("social/SKILL.md", ["No AI Tells"], max_chars=580)
        gen2_tells = _extract_sections(
            "copywriting/references/ai-tells.md",
            ["Second-Generation Tells"],
            max_chars=650,
        )
        drafting = _extract_sections(
            "copywriting/SKILL.md",
            ["Drafting Protocol"],
            max_chars=480,
        )
        if x_rules:
            sections.append("### X Algorithm Writing Rules (marketingskills)\n" + x_rules)
        if social_tells:
            sections.append("### Social Anti-AI Rules (marketingskills)\n" + social_tells)
        if gen2_tells:
            sections.append("### Second-Generation AI Tells to Avoid (copywriting)\n" + gen2_tells)
        if drafting:
            sections.append("### Drafting Gate (copywriting)\n" + drafting)
    else:
        build_writer = _extract_sections(
            "copywriting/references/ai-tells.md",
            ["Build a Writer", "Second-Generation Tells"],
            max_chars=1250,
        )
        humanizer_core = _extract_sections(
            "humanizer/SKILL.md",
            [
                "A. Staging instead of stating",
                "C. Inflation and borrowed authority",
                "E. Leftovers from the chat and the draft",
            ],
            strip_examples=True,
            max_chars=950,
        )
        if build_writer:
            sections.append("### Essay Voice & Anti-Slop (copywriting)\n" + build_writer)
        if humanizer_core:
            sections.append("### Humanizer Prose Patterns (blader/humanizer)\n" + humanizer_core)

    return "\n\n".join(sections)


@lru_cache(maxsize=8)
def load_critic_skill_guidelines(format_type: SkillFormat = "thread") -> str:
    """Load exact Self-Check + Second-Generation Tells for the Content Creator Critic."""
    sections: list[str] = []
    self_check = _extract_sections(
        "copywriting/references/ai-tells.md",
        ["The Self-Check", "Second-Generation Tells"],
        max_chars=1050,
    )
    social_tells = _extract_sections("social/SKILL.md", ["No AI Tells"], max_chars=600)
    if self_check:
        sections.append("### AI-Tell Self-Check Audit (copywriting)\n" + self_check)
    if social_tells and format_type in {"single_post", "thread"}:
        sections.append("### Social Anti-AI Audit (marketingskills)\n" + social_tells)
    return "\n\n".join(sections)


@lru_cache(maxsize=2)
def load_fact_checker_skill_guidelines() -> str:
    """Load evidence-protection & supportable-claims rules for the Fact-Checker Agent."""
    sections: list[str] = []
    claims = _extract_sections(
        "copywriting/SKILL.md",
        ["Claims Must Be Supportable"],
        max_chars=700,
    )
    protect = _extract_sections(
        "humanizer/SKILL.md",
        ["What to protect"],
        max_chars=450,
    )
    if claims:
        sections.append("### Evidence & Supportable Claims Gate\n" + claims)
    if protect:
        sections.append("### Factual Integrity Rules (humanizer)\n" + protect)
    return "\n\n".join(sections)


def load_writing_skill_guidelines() -> str:
    """Backward-compatible alias returning the default thread writing guidelines."""
    return load_writer_skill_guidelines("thread")


@lru_cache(maxsize=2)
def load_design_skill_guidelines() -> str:
    """Load distilled UI/UX & chart design guidelines from ``ui-ux-pro-max``."""
    ui_ux = _extract_sections(
        "ui-ux-pro-max/SKILL.md",
        ["Rule Categories by Priority"],
        max_chars=1100,
    )
    charts_path = SKILLS_DIR / "ui-ux-pro-max/data/charts.csv"
    charts_csv = (
        charts_path.read_text(encoding="utf-8", errors="ignore")[:900].strip()
        if charts_path.is_file()
        else ""
    )

    sections = []
    if ui_ux:
        sections.append("### UI/UX Pro Max Guidelines (nextlevelbuilder/ui-ux-pro-max-skill)\n" + ui_ux)
    if charts_csv:
        sections.append("### Chart Type Reference (ui-ux-pro-max)\n" + charts_csv)
    return "\n\n".join(sections)


def list_installed_skills() -> Dict[str, bool]:
    """Return a map of expected GitHub skills and whether each is installed."""
    expected = [
        "last30days",
        "humanizer",
        "social",
        "copywriting",
        "ui-ux-pro-max",
        "yfinance-data",
        "company-valuation",
        "earnings-recap",
    ]
    return {name: (SKILLS_DIR / name / "SKILL.md").is_file() for name in expected}
