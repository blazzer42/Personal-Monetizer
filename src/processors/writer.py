"""Human-voice storytelling writer powered by Gemini + surgically loaded GitHub skills.

Uses format-specific blueprints (``single_post``, ``thread``, ``substack_article``),
section-extracted rules from ``blader/humanizer``, ``coreyhaines31/marketingskills``, and
``copywriting/references/ai-tells.md``, plus steelman integration of real source comments.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from src.processors.llm_client import GeminiClient
from src.processors.models import ContentFormat, CuratedTopic, GeneratedDraft
from src.scrapers.models import RawPost
from src.utils.config import Settings, load_brand_config, load_prompts_config, load_strategy_config
from src.utils.logger import get_logger
from src.utils.skill_loader import load_writer_skill_guidelines

logger = get_logger(__name__)


def _format_blueprint(effective_format: ContentFormat) -> str:
    """Return ONLY the targeted format blueprint so Gemini never mixes styles or wastes tokens."""
    if effective_format == "single_post":
        return """FORMAT BLUEPRINT — SINGLE X POST ("single_post"):
- Output EXACTLY 1 self-contained tweet in `tweets` (STRICTLY <= 275 chars) paired with our Apache ECharts graphic.
- Frame the chart so the reader taps to enlarge it (Photo Expand) and forwards it in DMs. Do NOT narrate every bar on the chart.
- Structure (2–3 sentences max):
  1. First 8 words: concrete claim, divergence, or verified figure. First 10 words: exact ticker, country, or asset.
  2. One sharp sentence explaining the overlooked economic mechanism or nuance.
  3. End cleanly on the tension or implication (NO "Thoughts?" / "Agree?" bait).
- Zero em-dashes (—), zero emojis, zero hashtags mid-sentence."""

    if effective_format in {"substack_article", "article"}:
        return """FORMAT BLUEPRINT — DEEP ANALYTICAL SUBSTACK ESSAY ("substack_article"):
1. `substack_article_markdown` (950–1,300 words, clean Markdown):
   - Register: analytical essay (The Economist / Odd Lots / Matt Levine)—measured, specific, slightly skeptical.
   - Uneven density: dedicate ~45% of the essay to the core mechanism and verified numbers; keep background tight. Do NOT make every section identical in length.
   - H2 headings MUST state a concrete claim (e.g., "## Why net buybacks shrunk even as headlines hit records")—NEVER generic labels ("Introduction", "Why It Matters", "Conclusion") and never repeat the heading in sentence 1.
   - Flow: Opening anomaly with verified numbers -> The overlooked mechanism -> The live market debate (steelmanning real community objections) -> `<!-- PAYWALL -->` -> Deeper framework, historical parallel, and what would invalidate the thesis.
   - Max 1–2 em-dashes across the entire essay; no bold-label bullet spam.
2. `tweets` (EXACTLY 2 standalone X teaser tweets, each <= 275 chars, ZERO em-dashes):
   - Tweet 1: sharpest verified stat/contrast + ticker/country in first 10 words; pairs with the chart and stands alone (DM-worthy).
   - Tweet 2: teases the non-obvious nuance or debate inside the full essay without spammy "Link in bio!" hype."""

    return """FORMAT BLUEPRINT — NARRATIVE X THREAD ("thread"):
- Output 4 to 6 tweets in `tweets` (EVERY tweet STRICTLY <= 275 chars, ZERO em-dashes).
- Tweet 1 (Scroll-Stop + Chart Anchor): concrete claim in the first 8 words, exact topic/ticker/country in the first 10 words, sharp tension that earns the click. NO "Thread", NO "Here's why", NO "Let's dive in", NO colon reveals.
- Tweets 2–3 (The Mechanism): unpack how the economic/market mechanic actually works using verified numbers framed in 3D (denominator, delta, direction). Vary tweet lengths naturally; NO broetry.
- Tweet 4 (The Real Pushback): steelman the sharpest objection or nuance from community comments (if provided) or the genuine bear/bull counter-case—admit where it has merit, then show what still holds or breaks.
- Final Tweet (Earned Payoff + Real Debate): end on a concrete implication or unresolved tradeoff + ONE specific, opinionated question a practitioner would actually want to answer (never "Thoughts?")."""


def build_fallback_draft(
    topic: CuratedTopic,
    settings: Settings,
    format_override: Optional[ContentFormat] = None,
) -> GeneratedDraft:
    """Create a clean, tell-free preview draft for dry-runs and offline tests."""
    now = datetime.now(timezone.utc)
    stage = settings.monetization_stage
    effective_format: ContentFormat = format_override or topic.recommended_format

    tweets = [
        "The top 10 stocks in the S&P 500 now represent 35% of index weight, surpassing the 2000 dot-com peak of 27%.\n\n"
        "Most commentators stop at the headline weight and skip the profit denominator.",
        "In 2000, the largest 10 companies traded on thin profits and aggressive multiples.\n\n"
        "Today those 10 firms generate over 25% of index net income with far stronger free-cash-flow margins.",
        "The fair pushback: stronger earnings do not erase concentration risk.\n\n"
        "When one cluster of mega-caps drives a third of a passive index, a 3-point margin dip hits flows fast.",
        "Passive investors now hold higher-quality businesses than in 2000, yet carry heavier single-theme exposure.\n\n"
        "Are you sticking with cap-weighted S&P 500, or balancing with equal-weight and ex-US equities?",
    ]

    if "Buyback" in topic.title:
        tweets = [
            "Net buyback yield quietly beat dividend yield across US equities over the past decade.\n\n"
            "The catch most investors overlook is gross buybacks vs employee stock dilution.",
            "If a company buys back $5B in stock while issuing $4B in stock-based compensation, "
            "shareholders did not get a 5% capital return. They barely broke even.",
            "Tracking net share count reduction over 3 to 5 years filters out press-release theater.\n\n"
            "Which global compounder has the cleanest share-count reduction chart on your watchlist?",
        ]

    if effective_format == "single_post":
        tweets = [tweets[0]]
    elif effective_format in {"substack_article", "article"}:
        tweets = tweets[:2]

    subscriber_bonus = None
    if stage in {"x_subscriptions", "substack_bundle"}:
        subscriber_bonus = (
            "[Subscriber-Only Deep Dive]\n"
            f"Full screening checklist & historical valuation table for: {topic.title}.\n"
            "Includes our exact dilution filter, bear/base/bull earnings sensitivity, and 3 balance-sheet red flags."
        )

    substack_md = None
    if stage == "substack_bundle" or effective_format in {"substack_article", "article"}:
        substack_md = (
            f"# {topic.title}\n\n"
            f"*{topic.angle}*\n\n"
            "## Why the headline weight misses the cash-flow denominator\n"
            "Most market commentary stops at the headline concentration ratio without checking how much profit those companies generate.\n\n"
            "## Where the bear case still has teeth\n"
            "Higher margins cushion valuation risk, yet passive ETF flows amplify any slowdown in mega-cap capex.\n\n"
            "<!-- PAYWALL -->\n\n"
            "## Portfolio stress test & historical parallels\n"
            "Step-by-step valuation sensitivity table, equal-weight comparison, and key triggers to monitor.\n"
        )

    return GeneratedDraft(
        draft_id=f"{now.strftime('%Y%m%d')}_{topic.topic_id}",
        created_at=now.isoformat(),
        monetization_stage=stage,
        format_type=effective_format,
        topic_title=topic.title,
        angle=topic.angle,
        hook=tweets[0],
        tweets=tweets,
        x_article_markdown=None,
        subscriber_only_bonus=subscriber_bonus,
        substack_article_markdown=substack_md,
        cta="Reply with how you are positioning.",
        hashtags=["#Economy", "#Investing"],
        tickers=topic.tickers,
        source_urls=topic.source_urls,
        source_names=topic.source_names,
        editorial_notes="Generated in dry-run preview mode (no Gemini API call made).",
    )


def generate_draft(
    topic: CuratedTopic,
    source_posts: List[RawPost],
    settings: Settings,
    llm_client: Optional[GeminiClient] = None,
    market_snapshots: Optional[Dict[str, Dict[str, Any]]] = None,
    community_comments: Optional[List[Dict[str, str]]] = None,
    format_override: Optional[ContentFormat] = None,
    draft_id_override: Optional[str] = None,
    revision_feedback: Optional[List[str]] = None,
    previous_draft: Optional[GeneratedDraft] = None,
    dry_run: bool = False,
) -> GeneratedDraft:
    """Generate human-sounding, storytelling-driven English content via Gemini."""
    effective_format: ContentFormat = format_override or topic.recommended_format

    if dry_run:
        draft = build_fallback_draft(topic, settings, format_override=effective_format)
        if draft_id_override:
            draft.draft_id = draft_id_override
        draft.source_comments_used = len(community_comments or [])
        if previous_draft:
            draft.revision_count = previous_draft.revision_count + 1
        return draft

    client = llm_client or GeminiClient(
        api_key=settings.gemini_api_key or "",
        model=settings.gemini_model,
    )
    prompts = load_prompts_config()
    strategy = load_strategy_config()
    brand = load_brand_config()
    skill_guidelines = load_writer_skill_guidelines(effective_format)

    stage = settings.monetization_stage
    stage_cfg = strategy.get("monetization_stages", {}).get(stage, {})

    posts_by_id: Dict[str, RawPost] = {p.id: p for p in source_posts}
    referenced_context = [
        {
            "source": posts_by_id[pid].author_or_subreddit,
            "title": posts_by_id[pid].title,
            "content": posts_by_id[pid].content[:1500],
        }
        for pid in topic.source_post_ids
        if pid in posts_by_id
    ]

    topic_brief = {
        "title": topic.title,
        "angle": topic.angle,
        "visual_idea": topic.visual_idea,
        "tickers": topic.tickers,
        "key_facts": topic.key_facts,
    }

    include_sub_bonus = bool(stage_cfg.get("generate_subscriber_bonus", False))
    include_substack = bool(stage_cfg.get("generate_substack_article", False)) or effective_format in {
        "substack_article",
        "article",
    }

    revision_block = ""
    if revision_feedback and previous_draft:
        revision_block = (
            "\nREVISION REQUIRED — Fix EVERY issue flagged below while keeping the prose sharp and human:\n"
            f"Previous tweets: {json.dumps(previous_draft.tweets, separators=(',', ':'))}\n"
            f"Fixes required: {json.dumps(revision_feedback, separators=(',', ':'))}\n"
        )

    market_block = ""
    if market_snapshots:
        market_block = (
            "\nLive verified Yahoo Finance (yfinance) market data (SAFE to cite directly):\n"
            + json.dumps(market_snapshots, separators=(",", ":"))
            + "\n"
        )

    comments_block = ""
    if community_comments:
        comments_block = (
            "\nReal practitioner & reader debate from the source thread(s):\n"
            + json.dumps(community_comments, ensure_ascii=False, separators=(",", ":"))
            + "\nHow to integrate these comments naturally:\n"
            "- Pick ONLY the 1–2 sharpest objections, edge cases, or real-world details that complicate the thesis.\n"
            "- Steelman the objection directly in your own voice ('The strongest pushback is...', 'To be fair...')—"
            "NEVER write 'Reddit commenters say' or invent strawman critics.\n"
        )

    system_prompt = prompts.get("writer_system", "You are a sharp independent global finance writer.")
    if skill_guidelines:
        system_prompt = f"{system_prompt}\n\n{skill_guidelines}"

    user_prompt = f"""Write publish-ready English global economy & finance content for {brand.name} ({brand.handle}).
Monetization stage: "{stage}" ({stage_cfg.get("cta_style", "")}).

Topic brief (may be in French; output final copy in idiomatic English):
{json.dumps(topic_brief, ensure_ascii=False, separators=(",", ":"))}

Primary source excerpts (grounding ONLY—write 100% original prose):
{json.dumps(referenced_context, ensure_ascii=False, separators=(",", ":"))}
{comments_block}{market_block}{revision_block}

{_format_blueprint(effective_format)}

Extra tier fields:
- `subscriber_only_bonus`: {"REQUIRED (150-300 words): concrete valuation table, watchlist criteria, or bear/base/bull matrix." if include_sub_bonus else "null"}
- `substack_article_markdown`: {"REQUIRED (950-1300 words Markdown with `<!-- PAYWALL -->`)." if include_substack else "null"}

Return strictly valid JSON:
{{
  "format_type": "{effective_format}",
  "hook": "Exact text of tweet 1",
  "tweets": ["Tweet 1 (<=275 chars)"],
  "x_article_markdown": null,
  "subscriber_only_bonus": null,
  "substack_article_markdown": null,
  "cta": "Short summary of the discussion/growth CTA",
  "hashtags": ["#Economy", "#Markets"],
  "editorial_notes": "1-sentence note on story arc and verified numbers"
}}
"""

    payload = client.complete_json(
        system_prompt=system_prompt,
        user_prompt=user_prompt,
        max_tokens=4096,
        temperature=0.55,
    )

    now = datetime.now(timezone.utc)
    tweets = [str(t).strip() for t in payload.get("tweets", []) if str(t).strip()]
    hook = str(payload.get("hook", "")).strip() or (tweets[0] if tweets else topic.title)

    resolved_draft_id = (
        previous_draft.draft_id
        if previous_draft
        else (draft_id_override or f"{now.strftime('%Y%m%d')}_{topic.topic_id}")
    )

    draft = GeneratedDraft(
        draft_id=resolved_draft_id,
        created_at=previous_draft.created_at if previous_draft else now.isoformat(),
        monetization_stage=stage,
        format_type=effective_format,
        topic_title=topic.title,
        angle=topic.angle,
        hook=hook,
        tweets=tweets,
        x_article_markdown=payload.get("x_article_markdown"),
        subscriber_only_bonus=payload.get("subscriber_only_bonus") if include_sub_bonus else None,
        substack_article_markdown=(
            payload.get("substack_article_markdown") if include_substack else None
        ),
        cta=str(payload.get("cta", "")),
        hashtags=[str(tag) for tag in payload.get("hashtags", [])][:3],
        tickers=topic.tickers,
        source_urls=topic.source_urls,
        source_names=topic.source_names,
        source_comments_used=len(community_comments or []),
        revision_count=(previous_draft.revision_count + 1) if previous_draft else 0,
        editorial_notes=str(payload.get("editorial_notes", "")),
    )

    logger.info(
        "Generated %s draft '%s' (%d tweets, stage=%s, rev=%d).",
        draft.format_type,
        draft.draft_id,
        len(draft.tweets),
        stage,
        draft.revision_count,
    )
    return draft
