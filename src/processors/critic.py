"""Multimodal Content Creator Critic Agent powered by Gemini Vision.

Inspects BOTH the rendered PNG chart image and the human storytelling copy against
``blader/humanizer`` anti-AI-slop rules and ``x-algorithm.md`` engagement signals.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import List, Optional

from src.processors.llm_client import GeminiClient
from src.processors.models import CriticReview, GeneratedDraft
from src.utils.config import Settings, load_prompts_config
from src.utils.logger import get_logger
from src.utils.skill_loader import load_critic_skill_guidelines

logger = get_logger(__name__)

# Fast deterministic AI-tell patterns distilled from blader/humanizer
AI_TELL_PATTERNS: List[tuple[str, str]] = [
    (r"\bdelve\b", "AI buzzword: 'delve'"),
    (r"\btapestry\b", "AI buzzword: 'tapestry'"),
    (r"\bgame[- ]changer\b", "Cliché phrase: 'game-changer'"),
    (r"\blet'?s dive in\b", "Cliché opener: 'let's dive in'"),
    (r"\bbuckle up\b", "Cliché opener: 'buckle up'"),
    (r"\bhere'?s the (kicker|thing)\b", "AI transition: 'here's the kicker/thing'"),
    (r"\blet that sink in\b|\bread that again\b", "Engagement-bait cliché"),
    (r"\bin today'?s fast-paced\b|\bat its core\b", "AI filler phrase"),
    (r"\b(the result|the catch|why does this matter|the best part)\s*[?:]", "Self-answered question / colon reveal"),
    (r"\bit'?s not just\b.+\bit'?s\b", "AI rhetorical formula: 'It's not just X, it's Y'"),
    (r"\bnot\s+[a-z0-9\s]{2,25},\s+but\s+", "Potential 'not X, but Y' AI contrast"),
    (r"(?m)^\s*(agree|thoughts)\?\s*$", "Generic engagement-bait closer ('Agree?' / 'Thoughts?')"),
    (r"thread\s*🧵|🧵\s*👇", "Spammy thread emoji bait (penalized on X)"),
    (r"🚀", "Rocket emoji spam (penalized on X)"),
]


def detect_ai_tells(
    tweets: List[str],
    substack_markdown: Optional[str] = None,
) -> List[str]:
    """Scan tweets (and optional Substack essay) for AI writing tells and X spam patterns."""
    hits: List[str] = []
    combined = "\n".join(tweets) + (f"\n{substack_markdown}" if substack_markdown else "")
    for pattern, label in AI_TELL_PATTERNS:
        if re.search(pattern, combined, flags=re.IGNORECASE):
            hits.append(label)

    for idx, tweet in enumerate(tweets, start=1):
        if "—" in tweet:
            hits.append(f"Tweet {idx} uses em-dash (—); prefer period or clean line break")
        if len(tweet) > 280:
            hits.append(f"Tweet {idx} exceeds 280 characters ({len(tweet)} chars)")
    return list(dict.fromkeys(hits))


def review_draft_as_creator(
    draft: GeneratedDraft,
    png_path: Optional[str | Path],
    settings: Settings,
    llm_client: Optional[GeminiClient] = None,
    dry_run: bool = False,
) -> CriticReview:
    """Evaluate a draft thread AND visually inspect its rendered PNG chart via Gemini Vision.

    Args:
        draft: Generated draft (ideally after fact-checking).
        png_path: Path to the rendered Retina PNG graphic for multimodal visual audit.
        settings: Pipeline settings (including ``min_critic_score`` threshold).
        llm_client: Optional pre-initialized ``GeminiClient``.
        dry_run: If True, runs deterministic local anti-AI-slop & PNG sanity checks.

    Returns:
        ``CriticReview`` containing scores, detected issues, and actionable revision directives.
    """
    static_tells = detect_ai_tells(draft.tweets, draft.substack_article_markdown)
    has_valid_png = bool(png_path and Path(png_path).exists() and Path(png_path).stat().st_size > 10_000)

    if dry_run:
        visual_issues = [] if has_valid_png else ["Rendered PNG chart is missing or unexpectedly small."]
        human_score = max(5.0, 8.8 - 0.8 * len(static_tells))
        visual_score = 8.6 if has_valid_png else 4.0
        engagement_score = 8.4 if any("?" in t for t in draft.tweets) else 7.4
        clarity_score = 8.5
        overall = round((human_score + visual_score + engagement_score + clarity_score) / 4.0, 2)
        verdict = (
            "APPROVE"
            if overall >= settings.min_critic_score and not static_tells and has_valid_png
            else "REVISE"
        )
        return CriticReview(
            verdict=verdict,
            overall_score=overall,
            human_voice_score=human_score,
            scroll_stop_visual_score=visual_score,
            engagement_potential_score=engagement_score,
            clarity_and_story_score=clarity_score,
            ai_tells_detected=static_tells,
            visual_issues=visual_issues,
            copy_improvements=(
                [f"Remove AI tell: {t}" for t in static_tells] if static_tells else []
            ),
            visual_improvements=visual_issues,
            summary=(
                f"Dry-run creator audit ({verdict}, {overall}/10): "
                f"{'clean human tone & sharp Chart.js PNG.' if verdict == 'APPROVE' else 'needs polish.'}"
            ),
        )

    client = llm_client or GeminiClient(
        api_key=settings.gemini_api_key or "",
        model=settings.gemini_critic_model,
    )
    prompts = load_prompts_config()
    critic_rules = load_critic_skill_guidelines(draft.format_type)

    system_prompt = prompts.get(
        "critic_system",
        "You are a senior global finance content creator reviewing copy and chart visuals.",
    )
    if critic_rules:
        system_prompt = f"{system_prompt}\n\n{critic_rules}"

    fact_summary = draft.fact_check.model_dump() if draft.fact_check else {}
    substack_excerpt = (
        f"\nSubstack essay excerpt (first 1400 chars):\n{draft.substack_article_markdown[:1400]}\n"
        if draft.substack_article_markdown
        else ""
    )

    user_prompt = f"""Review this global economy/finance draft ({draft.format_type}) AND inspect the attached PNG graphic as a top-performing X creator.
Approval threshold: overall_score >= {settings.min_critic_score}.

Draft tweets:
{json.dumps(draft.tweets, separators=(",", ":"))}
{substack_excerpt}
Static AI-tell pre-scan alerts:
{json.dumps(static_tells, separators=(",", ":"))}

Fact-check report:
{json.dumps(fact_summary, separators=(",", ":"))}

Evaluate strictly:
1. Human Storytelling (`human_voice_score`): Does this feel written by a sharp human analyst or an AI bot? Flag every robotic cadence or cliché.
2. Visual Scroll-Stop (`scroll_stop_visual_score`): Inspect the attached PNG image closely! Check text readability on mobile, label clipping/overlaps, chart clarity, contrast, and whether someone would tap to enlarge it (`Photo Expand`).
3. Engagement Potential (`engagement_potential_score`): Will people LIKE, BOOKMARK, DM-SHARE, and COMMENT? If it lacks a sharp point of view or reply trigger, tell us exactly how to fix it.
4. Story & Clarity (`clarity_and_story_score`): Does the argument flow logically and deliver a memorable insight?

Return strictly valid JSON:
{{
  "verdict": "APPROVE | REVISE",
  "overall_score": 8.4,
  "human_voice_score": 8.5,
  "scroll_stop_visual_score": 8.8,
  "engagement_potential_score": 8.2,
  "clarity_and_story_score": 8.1,
  "ai_tells_detected": ["..."],
  "visual_issues": ["..."],
  "copy_improvements": ["Concrete rewrite instruction if score < 8.5"],
  "visual_improvements": ["Concrete chart layout/label improvement if needed"],
  "summary": "2-sentence creator verdict explaining why this will or won't perform on X"
}}
"""

    if png_path and Path(png_path).exists():
        payload = client.complete_json_with_image(
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            image_path=png_path,
            max_tokens=2048,
            temperature=0.25,
        )
    else:
        payload = client.complete_json(
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            max_tokens=2048,
            temperature=0.25,
        )

    h_score = float(payload.get("human_voice_score", 7.5))
    v_score = float(payload.get("scroll_stop_visual_score", 7.5))
    e_score = float(payload.get("engagement_potential_score", 7.5))
    c_score = float(payload.get("clarity_and_story_score", 7.5))
    overall = round(float(payload.get("overall_score", (h_score + v_score + e_score + c_score) / 4.0)), 2)

    merged_tells = list(dict.fromkeys(static_tells + [str(t) for t in payload.get("ai_tells_detected", [])]))
    verdict = payload.get("verdict", "APPROVE")
    if overall < settings.min_critic_score:
        verdict = "REVISE"

    review = CriticReview(
        verdict=verdict,
        overall_score=overall,
        human_voice_score=h_score,
        scroll_stop_visual_score=v_score,
        engagement_potential_score=e_score,
        clarity_and_story_score=c_score,
        ai_tells_detected=merged_tells,
        visual_issues=[str(v) for v in payload.get("visual_issues", [])],
        copy_improvements=[str(c) for c in payload.get("copy_improvements", [])],
        visual_improvements=[str(v) for v in payload.get("visual_improvements", [])],
        summary=str(payload.get("summary", "")),
    )
    logger.info(
        "Creator Critic verdict for '%s': %s (overall=%.1f/10 | human=%.1f visual=%.1f engage=%.1f).",
        draft.draft_id,
        review.verdict,
        review.overall_score,
        review.human_voice_score,
        review.scroll_stop_visual_score,
        review.engagement_potential_score,
    )
    return review
