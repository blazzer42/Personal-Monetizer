"""10/10 Editorial Quality & Recommendations Agent powered by Gemini Vision.

Inspects BOTH the rendered PNG chart image and the copy (tweets, X Article, Substack) against:
- ``copy-editing`` Seven Sweeps & Expert Panel Rubric
- ``blader/humanizer`` + ``copywriting/references/ai-tells.md``
- ``scientific-visualization`` human chart integrity (rejects AI-template bars/clutter)
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import List, Optional

from src.processors.llm_client import GeminiClient
from src.processors.models import CriticReview, GeneratedDraft
from src.utils.config import Settings, load_prompts_config, today_line
from src.utils.logger import get_logger
from src.utils.skill_loader import load_critic_skill_guidelines

logger = get_logger(__name__)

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
    (r"\b(like|rt|retweet|repost) if\b", "Engagement bait ('Like if' / 'RT if'): X predicts 'not interested'"),
    (r"\bbookmark this\b|\bfollow for more\b|\bsave this\b", "Engagement bait CTA"),
    (r"\bthis is huge\b|\bhere'?s what\b", "Hype filler ('This is huge' / 'Here's what')"),
    (r"👇", "Pointing-down emoji bait"),
    (r"!.*!", "More than one exclamation mark"),
    (r"(?i)\b(you should (buy|sell)|buy now|sell now|price target|guaranteed returns?)\b", "Financial-advice wording (compliance risk)"),
]


def detect_ai_tells(
    tweets: List[str],
    substack_markdown: Optional[str] = None,
    x_article_markdown: Optional[str] = None,
) -> List[str]:
    """Scan tweets, X Article, and Substack essay for AI writing tells and X spam patterns."""
    hits: List[str] = []
    parts = list(tweets)
    if substack_markdown:
        parts.append(substack_markdown)
    if x_article_markdown:
        parts.append(x_article_markdown)
    combined = "\n".join(parts)

    for pattern, label in AI_TELL_PATTERNS:
        if re.search(pattern, combined, flags=re.IGNORECASE):
            hits.append(label)

    if tweets and re.search(r"\bfollow\b|\bsubscribe\b|substack\.com|https?://", tweets[0], flags=re.IGNORECASE):
        hits.append("CTA or link in tweet 1 (kills the hook and the reach; move it to the last tweet or the first reply)")
    if tweets and any(re.search(r"(?<!\w)#\w", t) for t in tweets):
        hits.append("Hashtags in the post (read as spam on finance X)")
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
    previous_scores: Optional[List[float]] = None,
    dry_run: bool = False,
) -> CriticReview:
    """Audit copy + PNG chart strictly toward a 10/10 standard with actionable recommendations."""
    static_tells = detect_ai_tells(
        draft.tweets,
        draft.substack_article_markdown,
        draft.x_article_markdown,
    )
    if draft.format_type == "single_post" and draft.tweets:
        opening = re.split(r"(?<=[.!?])\s", draft.tweets[0].strip(), maxsplit=1)[0]
        if len(opening.split()) > 16:
            static_tells.append(f"First sentence is too long ({len(opening.split())} words, max 12): lead with the figure")
    has_valid_png = bool(png_path and Path(png_path).exists() and Path(png_path).stat().st_size > 8_000)
    history = list(previous_scores or [])

    if dry_run:
        visual_issues = [] if has_valid_png else ["Rendered PNG chart is missing or unexpectedly small."]
        human_score = max(5.0, 9.6 - 0.8 * len(static_tells))
        visual_score = 9.5 if has_valid_png else 4.0
        authenticity_score = 9.6 if has_valid_png else 4.0
        engagement_score = 9.4 if (draft.format_type == "single_post" or any("?" in t for t in draft.tweets)) else 8.6
        clarity_score = 9.5
        overall = round(
            (human_score + visual_score + engagement_score + clarity_score + authenticity_score) / 5.0,
            2,
        )
        history.append(overall)
        verdict = (
            "APPROVE"
            if overall >= settings.min_critic_score and not static_tells and has_valid_png
            else "REVISE"
        )
        recs = (
            [f"Supprimer le tic IA : {t}" for t in static_tells]
            if static_tells
            else [
                "Post simple et lisible, zéro tic IA détecté.",
                "Graphique épuré sans bannière en haut : prêt à publier.",
            ]
        )
        return CriticReview(
            verdict=verdict,
            overall_score=overall,
            human_voice_score=human_score,
            scroll_stop_visual_score=visual_score,
            engagement_potential_score=engagement_score,
            clarity_and_story_score=clarity_score,
            chart_authenticity_score=authenticity_score,
            ai_tells_detected=static_tells,
            visual_issues=visual_issues,
            copy_improvements=[f"Remove AI tell: {t}" for t in static_tells],
            visual_improvements=visual_issues,
            recommendations=recs,
            score_history=history,
            summary=(
                f"Audit Qualité ({verdict}, {overall}/10) : "
                f"{'voix humaine naturelle et graphique sobre prêt pour X.' if verdict == 'APPROVE' else 'révision requise avant publication.'}"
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
        "You are a ruthless 10/10 Editorial Quality & Recommendations Agent.",
    )
    if critic_rules:
        system_prompt = f"{system_prompt}\n\n{critic_rules}"

    fact_summary = draft.fact_check.model_dump() if draft.fact_check else {}
    long_excerpt = ""
    if draft.x_article_markdown:
        long_excerpt += f"\nX Article excerpt (first 1500 chars):\n{draft.x_article_markdown[:1500]}\n"
    if draft.substack_article_markdown:
        long_excerpt += f"\nSubstack essay excerpt (first 1500 chars):\n{draft.substack_article_markdown[:1500]}\n"

    format_check = (
        "CRITICAL CHECK for `single_post`: Is it genuinely SIMPLE (2–3 short plain sentences, zero bloat)? Penalize if it feels lecture-y or dense."
        if draft.format_type == "single_post"
        else (
            "CRITICAL CHECK for long-form (`x_article` / `substack_article`): Does it go genuinely deep with real mechanics and numbers, not surface fluff?"
            if draft.format_type in {"x_article", "substack_article", "article"}
            else "CRITICAL CHECK for `thread`: Is every tweet tight, scannable, human, and free of thread clichés?"
        )
    )

    # An illustration is chosen when there is no data to plot. It is judged as a picture, not as a chart.
    illustrated = bool(draft.visual and draft.visual.visual_type == "illustration")
    chart_check = (
        """2. `chart_authenticity_score`: The attached PNG is an ILLUSTRATION on purpose (no data to plot). Do its objects show the subject of the post, without suggesting anything false? Score >= 8 if the link is clear, <= 5 if it is unrelated. Never ask for a chart, figures, axes or units.
3. `scroll_stop_visual_score`: At phone size (360px wide), is the subject recognised in one second? The flat blue style and the short headline are our house style: never penalize them."""
        if illustrated
        else """2. `chart_authenticity_score`: Inspect the attached PNG. Does it plot real quantities as shapes (bars, columns, line, 100 squares), and does it prove what the post claims? Score <= 5 if it is mostly text or unrelated to the post. The large blue figure, thick bars and white background are our house style: never penalize them.
3. `scroll_stop_visual_score`: At phone size (360px wide), is the message understood in 3 seconds? Penalize overlapping or cut-off text, missing units, unclear labels."""
    )

    user_prompt = f"""{today_line()}
Audit this draft ({draft.format_type}) AND visually inspect the attached PNG {"illustration" if illustrated else "chart"} toward a **10/10 publication standard**.
Approval bar: `overall_score >= {settings.min_critic_score}` AND zero AI tells AND a clear, honest {"illustration" if illustrated else "chart"}.
{format_check}

Draft tweets:
{json.dumps(draft.tweets, ensure_ascii=False, separators=(",", ":"))}
{long_excerpt}
Static AI-tell pre-scan alerts:
{json.dumps(static_tells, separators=(",", ":"))}

Fact-check report:
{json.dumps(fact_summary, ensure_ascii=False, separators=(",", ":"))}

Evaluate strictly (1.0–10.0):
1. `human_voice_score`: Reads 100% like a sharp human analyst (zero AI cadence, zero clichés).
{chart_check}
4. `engagement_potential_score`: Earns bookmarks, DM-shares, and thoughtful replies organically.
5. `clarity_and_story_score`: Crystal-clear insight and appropriate depth for `{draft.format_type}`.

Write `recommendations` (2 to 4 short bullet recommendations) and `summary` in clear FRENCH for the creator's Studio dashboard.
Write `copy_improvements` and `visual_improvements` in concise English directives for the auto-revision loop (empty list if score >= {settings.min_critic_score} and verdict is APPROVE).

Return strictly valid JSON:
{{
  "verdict": "APPROVE | REVISE",
  "overall_score": 9.2,
  "human_voice_score": 9.3,
  "chart_authenticity_score": 9.4,
  "scroll_stop_visual_score": 9.2,
  "engagement_potential_score": 9.0,
  "clarity_and_story_score": 9.1,
  "ai_tells_detected": ["..."],
  "visual_issues": ["..."],
  "copy_improvements": ["..."],
  "visual_improvements": ["..."],
  "recommendations": ["Recommandation concrète en français #1", "Recommandation #2"],
  "summary": "Verdict éditorial concis en français (1-2 phrases)"
}}
"""

    if png_path and Path(png_path).exists():
        payload = client.complete_json_with_image(
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            image_path=png_path,
            max_tokens=2048,
            temperature=0.2,
        )
    else:
        payload = client.complete_json(
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            max_tokens=2048,
            temperature=0.2,
        )

    h_score = float(payload.get("human_voice_score", 7.5))
    v_score = float(payload.get("scroll_stop_visual_score", 7.5))
    a_score = float(payload.get("chart_authenticity_score", v_score))
    e_score = float(payload.get("engagement_potential_score", 7.5))
    c_score = float(payload.get("clarity_and_story_score", 7.5))
    overall = round(
        float(payload.get("overall_score", (h_score + v_score + a_score + e_score + c_score) / 5.0)),
        2,
    )
    history.append(overall)

    merged_tells = list(dict.fromkeys(static_tells + [str(t) for t in payload.get("ai_tells_detected", [])]))
    verdict = payload.get("verdict", "APPROVE")
    if overall < settings.min_critic_score or merged_tells or a_score < (7.0 if illustrated else 8.0):
        verdict = "REVISE"

    review = CriticReview(
        verdict=verdict,
        overall_score=overall,
        human_voice_score=h_score,
        scroll_stop_visual_score=v_score,
        engagement_potential_score=e_score,
        clarity_and_story_score=c_score,
        chart_authenticity_score=a_score,
        ai_tells_detected=merged_tells,
        visual_issues=[str(v) for v in payload.get("visual_issues", [])],
        copy_improvements=[str(c) for c in payload.get("copy_improvements", [])],
        visual_improvements=[str(v) for v in payload.get("visual_improvements", [])],
        recommendations=[str(r) for r in payload.get("recommendations", [])][:5],
        score_history=history,
        summary=str(payload.get("summary", "")),
    )
    logger.info(
        "Quality Agent verdict for '%s': %s (overall=%.1f/10 | human=%.1f chart_auth=%.1f engage=%.1f).",
        draft.draft_id,
        review.verdict,
        review.overall_score,
        review.human_voice_score,
        review.chart_authenticity_score,
        review.engagement_potential_score,
    )
    return review
