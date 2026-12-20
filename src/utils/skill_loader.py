"""Surgical section-based loader for installed open-source GitHub skills in ``.agents/skills/``.

Extracts the exact actionable checklists from published open-source skills:
- ``social`` + ``copywriting`` + ``copy-editing`` + ``content-strategy`` + ``emails`` + ``paywalls`` (coreyhaines31/marketingskills)
- ``humanizer`` (blader/humanizer)
- ``x-article-publisher`` (wshuyi/x-article-publisher-skill)
- ``scientific-visualization`` + ``matplotlib`` (K-Dense-AI/claude-scientific-skills)
- ``ui-ux-pro-max`` (nextlevelbuilder/ui-ux-pro-max-skill)
"""

from __future__ import annotations

import re
from functools import lru_cache
from pathlib import Path
from typing import Dict, Iterable, Literal

from src.utils.config import SKILLS_DIR
from src.utils.logger import get_logger

logger = get_logger(__name__)

SkillFormat = Literal["single_post", "thread", "x_article", "substack_article", "article"]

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


def _extract_x_writing_rules(max_chars: int = 920) -> str:
    """Extract only copy-relevant X algorithm rules (1, 3, 4, 6, 7, 8) + reach killers."""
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


@lru_cache(maxsize=12)
def load_writer_skill_guidelines(format_type: SkillFormat = "thread") -> str:
    """Load format-specific writing playbooks from installed open-source GitHub skills."""
    sections: list[str] = []

    if format_type in {"single_post", "thread"}:
        x_rules = _extract_x_writing_rules(max_chars=860)
        social_tells = _extract_sections("social/SKILL.md", ["No AI Tells"], max_chars=520)
        gen2_tells = _extract_sections(
            "copywriting/references/ai-tells.md",
            ["Second-Generation Tells"],
            max_chars=580,
        )
        copy_edit = _extract_sections(
            "copy-editing/SKILL.md",
            ["Sweep 1: Clarity", "Sweep 2: Voice and Tone", "Sweep 5: Specificity"],
            max_chars=580,
        )
        if x_rules:
            sections.append("### X Algorithm Writing Rules (marketingskills/social)\n" + x_rules)
        if social_tells:
            sections.append("### Social Anti-AI Rules (marketingskills/social)\n" + social_tells)
        if gen2_tells:
            sections.append("### Second-Generation AI Tells to Avoid (marketingskills/copywriting)\n" + gen2_tells)
        if copy_edit:
            sections.append("### Editorial Clarity & Specificity (marketingskills/copy-editing)\n" + copy_edit)

    elif format_type == "x_article":
        x_rules = _extract_x_writing_rules(max_chars=650)
        content_strat = _extract_sections(
            "content-strategy/SKILL.md",
            ["Treat Content Like a Product", "When Writing Shareable Content"],
            max_chars=750,
        )
        x_article_fmt = _extract_sections(
            "x-article-publisher/SKILL.md",
            ["Dividers (---)", "Tables → PNG"],
            max_chars=420,
        )
        humanizer_core = _extract_sections(
            "humanizer/SKILL.md",
            ["A. Staging instead of stating", "C. Inflation and borrowed authority"],
            strip_examples=True,
            max_chars=700,
        )
        if x_rules:
            sections.append("### X Distribution & Hook Rules (marketingskills/social)\n" + x_rules)
        if content_strat:
            sections.append("### Shareable Long-Form Depth (marketingskills/content-strategy)\n" + content_strat)
        if x_article_fmt:
            sections.append("### X Articles Formatting Rules (wshuyi/x-article-publisher)\n" + x_article_fmt)
        if humanizer_core:
            sections.append("### Humanizer Essay Voice (blader/humanizer)\n" + humanizer_core)

    else:
        # Substack newsletter / long-form article
        email_principles = _extract_sections(
            "emails/SKILL.md",
            ["Core Principles", "Subject Line Strategy", "Preview Text"],
            max_chars=820,
        )
        paywall_rules = _extract_sections(
            "paywalls/SKILL.md",
            ["Core Principles"],
            max_chars=520,
        )
        build_writer = _extract_sections(
            "copywriting/references/ai-tells.md",
            ["Build a Writer", "Second-Generation Tells"],
            max_chars=850,
        )
        humanizer_core = _extract_sections(
            "humanizer/SKILL.md",
            [
                "A. Staging instead of stating",
                "C. Inflation and borrowed authority",
                "E. Leftovers from the chat and the draft",
            ],
            strip_examples=True,
            max_chars=800,
        )
        if email_principles:
            sections.append("### Newsletter & Substack Craft (marketingskills/emails)\n" + email_principles)
        if paywall_rules:
            sections.append("### Substack Paywall Conversion (marketingskills/paywalls)\n" + paywall_rules)
        if build_writer:
            sections.append("### Essay Voice & Anti-Slop (marketingskills/copywriting)\n" + build_writer)
        if humanizer_core:
            sections.append("### Humanizer Prose Patterns (blader/humanizer)\n" + humanizer_core)

    return "\n\n".join(sections)


@lru_cache(maxsize=12)
def load_critic_skill_guidelines(format_type: SkillFormat = "thread") -> str:
    """Load Seven-Sweeps copy-editing + Expert Panel Rubric + AI-Tell Self-Check for 10/10 QA."""
    sections: list[str] = []
    self_check = _extract_sections(
        "copywriting/references/ai-tells.md",
        ["The Self-Check", "Second-Generation Tells"],
        max_chars=950,
    )
    seven_sweeps = _extract_sections(
        "copy-editing/SKILL.md",
        ["The Seven Sweeps Framework", "Scoring Rubric"],
        max_chars=900,
    )
    social_tells = _extract_sections("social/SKILL.md", ["No AI Tells"], max_chars=520)
    sci_viz_review = _extract_sections(
        "scientific-visualization/SKILL.md",
        ["Non-negotiable guardrails", "6. Inspect, compare, and review"],
        max_chars=650,
    )
    if self_check:
        sections.append("### AI-Tell Self-Check Audit (marketingskills/copywriting)\n" + self_check)
    if seven_sweeps:
        sections.append("### Seven Sweeps & Scoring Rubric (marketingskills/copy-editing)\n" + seven_sweeps)
    if social_tells and format_type in {"single_post", "thread"}:
        sections.append("### Social Anti-AI Audit (marketingskills/social)\n" + social_tells)
    if sci_viz_review:
        sections.append("### Human Chart Integrity Audit (K-Dense-AI/scientific-visualization)\n" + sci_viz_review)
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
    """Backward-compatible alias returning default thread writing guidelines."""
    return load_writer_skill_guidelines("thread")


@lru_cache(maxsize=2)
def load_design_skill_guidelines() -> str:
    """Load human publication chart guardrails from ``scientific-visualization``, ``matplotlib``, & ``ui-ux-pro-max``."""
    sci_viz = _extract_sections(
        "scientific-visualization/SKILL.md",
        ["Non-negotiable guardrails", "2. Choose an honest encoding"],
        max_chars=950,
    )
    mpl = _extract_sections(
        "matplotlib/SKILL.md",
        ["Best Practices"],
        max_chars=650,
    )
    ui_ux = _extract_sections(
        "ui-ux-pro-max/SKILL.md",
        ["Rule Categories by Priority"],
        max_chars=650,
    )

    sections = []
    if sci_viz:
        sections.append("### Publication Chart Guardrails (K-Dense-AI/scientific-visualization)\n" + sci_viz)
    if mpl:
        sections.append("### Clean Plot Best Practices (K-Dense-AI/matplotlib)\n" + mpl)
    if ui_ux:
        sections.append("### UI/UX Pro Max Guidelines (nextlevelbuilder/ui-ux-pro-max-skill)\n" + ui_ux)
    return "\n\n".join(sections)


def list_installed_skills() -> Dict[str, bool]:
    """Return a map of expected open-source GitHub skills and whether each is installed."""
    expected = [
        "last30days",
        "humanizer",
        "social",
        "copywriting",
        "copy-editing",
        "content-strategy",
        "emails",
        "paywalls",
        "x-article-publisher",
        "scientific-visualization",
        "matplotlib",
        "ui-ux-pro-max",
        "yfinance-data",
        "company-valuation",
        "earnings-recap",
    ]
    return {name: (SKILLS_DIR / name / "SKILL.md").is_file() for name in expected}
