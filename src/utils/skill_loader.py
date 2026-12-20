"""Loader for installed open-source GitHub skills in ``.agents/skills/``.

Distills key guidelines from ``humanizer``, ``social`` (including ``x-algorithm.md``),
``ui-ux-pro-max``, and ``yfinance-data`` so the automated Gemini pipeline directly
reuses battle-tested community skills without blowing token budgets.
"""

from __future__ import annotations

from pathlib import Path
from typing import Dict

from src.utils.config import SKILLS_DIR
from src.utils.logger import get_logger

logger = get_logger(__name__)


def _read_trimmed(rel_path: str, max_chars: int = 2400) -> str:
    """Read a skill markdown file safely and trim to a token-friendly budget."""
    full_path: Path = SKILLS_DIR / rel_path
    if not full_path.exists():
        logger.debug("Skill file not found: %s", full_path)
        return ""
    text = full_path.read_text(encoding="utf-8", errors="ignore").strip()
    if text.startswith("---"):
        parts = text.split("---", 2)
        if len(parts) == 3:
            text = parts[2].strip()
    return text[:max_chars]


def load_writing_skill_guidelines() -> str:
    """Load distilled X algorithm & humanizer writing guidelines from installed skills."""
    x_algo = _read_trimmed("social/references/x-algorithm.md", max_chars=2200)
    humanizer = _read_trimmed("humanizer/SKILL.md", max_chars=2200)

    sections = []
    if x_algo:
        sections.append("### X Algorithm Playbook (from coreyhaines31/marketingskills)\n" + x_algo)
    if humanizer:
        sections.append("### Humanizer Anti-AI-Slop Rules (from blader/humanizer)\n" + humanizer)
    return "\n\n".join(sections)


def load_design_skill_guidelines() -> str:
    """Load distilled UI/UX & chart design guidelines from ``ui-ux-pro-max``."""
    ui_ux = _read_trimmed("ui-ux-pro-max/SKILL.md", max_chars=1800)
    charts_csv = _read_trimmed("ui-ux-pro-max/data/charts.csv", max_chars=1200)

    sections = []
    if ui_ux:
        sections.append("### UI/UX Pro Max Guidelines (from nextlevelbuilder/ui-ux-pro-max-skill)\n" + ui_ux)
    if charts_csv:
        sections.append("### Chart Type Reference (ui-ux-pro-max data/charts.csv)\n" + charts_csv)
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
