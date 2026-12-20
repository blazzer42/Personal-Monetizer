"""Human-voice storytelling writer powered by Gemini + installed GitHub skills.

Injects anti-AI-slop rules from ``blader/humanizer`` and X ranking mechanics from
``coreyhaines31/marketingskills`` (``x-algorithm.md``), and supports iterative revisions
driven by the Fact-Checker and Content Creator Critic agents.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from src.processors.llm_client import GeminiClient
from src.processors.models import CuratedTopic, GeneratedDraft
from src.scrapers.models import RawPost
from src.utils.config import Settings, load_brand_config, load_prompts_config, load_strategy_config
from src.utils.logger import get_logger
from src.utils.skill_loader import load_writing_skill_guidelines

logger = get_logger(__name__)


def build_fallback_draft(topic: CuratedTopic, settings: Settings) -> GeneratedDraft:
    """Create a deterministic human-style preview draft for dry-runs and offline tests."""
    now = datetime.now(timezone.utc)
    stage = settings.monetization_stage

    tweets = [
        "The top 10 stocks in the S&P 500 now make up ~35% of the index—higher than the 2000 dot-com peak (27%).\n\n"
        "Everyone screams 'bubble.' Almost nobody checks the second bar on the chart.",
        "In 2000, the biggest 10 companies were priced on hype and thin profits.\n\n"
        "Today, those 10 firms generate over 25% of the entire S&P 500's net income with fortress free-cash-flow margins.",
        "That leaves index investors with a real dilemma: you're buying stronger businesses than 2000, "
        "yet your 'diversified' S&P 500 ETF now rides heavily on one cluster of mega-caps.",
        "If AI capex slows or margins normalize even 3 points, passive flows amplify the move on the way down too.\n\n"
        "Are you still 100% cap-weighted S&P 500, or pairing it with equal-weight / international? Curious how people are positioning.",
    ]

    if "Buyback" in topic.title:
        tweets = [
            "Dividends get all the glory on Wall Street, yet net buyback yield quietly beat dividend yield for a decade.\n\n"
            "One catch almost every retail investor misses: gross buybacks lie.",
            "If a company announces a $5B buyback while issuing $4B in stock-based comp to employees, "
            "shareholders didn't get a 5% return—they barely broke even.",
            "Track net share count reduction over 3–5 years instead of headline buyback press releases.\n\n"
            "Which US compounder has the cleanest share-count reduction chart on your watchlist?",
        ]

    subscriber_bonus = None
    if stage in {"x_subscriptions", "substack_bundle"}:
        subscriber_bonus = (
            "[Subscriber-Only Deep Dive]\n"
            f"Full screening checklist & historical valuation table for: {topic.title}.\n"
            "Includes our exact dilution filter, bear/base/bull earnings sensitivity, and 3 balance-sheet red flags."
        )

    substack_md = None
    if stage == "substack_bundle":
        substack_md = (
            f"# {topic.title}\n\n"
            f"*{topic.angle}*\n\n"
            "## Why the Headline Number Misleads\n"
            "Most market commentary stops at the scary headline ratio without checking the cash-flow denominator.\n\n"
            "<!-- PAYWALL -->\n\n"
            "## Paid Subscribers Deep Dive\n"
            "Step-by-step portfolio stress test, valuation sensitivity table, and historical parallels.\n"
        )

    return GeneratedDraft(
        draft_id=f"{now.strftime('%Y%m%d')}_{topic.topic_id}",
        created_at=now.isoformat(),
        monetization_stage=stage,
        format_type=topic.recommended_format,
        topic_title=topic.title,
        angle=topic.angle,
        hook=tweets[0],
        tweets=tweets,
        x_article_markdown=None,
        subscriber_only_bonus=subscriber_bonus,
        substack_article_markdown=substack_md,
        cta="Reply with how you're positioning—I read every comment.",
        hashtags=["#StockMarket", "#Investing"],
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
    draft_id_override: Optional[str] = None,
    revision_feedback: Optional[List[str]] = None,
    previous_draft: Optional[GeneratedDraft] = None,
    dry_run: bool = False,
) -> GeneratedDraft:
    """Generate human-sounding, storytelling-driven English X content via Gemini.

    Args:
        topic: Curated topic selected by the curator module.
        source_posts: Full list of scraped posts for factual grounding.
        settings: Runtime pipeline settings including ``monetization_stage``.
        llm_client: Optional pre-initialized ``GeminiClient``.
        market_snapshots: Optional live ``yfinance`` metrics to ground real numbers.
        revision_feedback: Optional list of concrete fixes from Fact-Checker / Critic.
        previous_draft: Prior draft version when running a revision pass.
        dry_run: If True, returns a deterministic preview draft without calling Gemini.

    Returns:
        Validated ``GeneratedDraft`` ready for visual attachment and QA gates.
    """
    if dry_run:
        draft = build_fallback_draft(topic, settings)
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
    skill_guidelines = load_writing_skill_guidelines()

    stage = settings.monetization_stage
    stage_cfg = strategy.get("monetization_stages", {}).get(stage, {})

    posts_by_id: Dict[str, RawPost] = {p.id: p for p in source_posts}
    referenced_context = [
        {
            "source": posts_by_id[pid].author_or_subreddit,
            "title": posts_by_id[pid].title,
            "url": posts_by_id[pid].url,
            "content": posts_by_id[pid].content[:1600],
        }
        for pid in topic.source_post_ids
        if pid in posts_by_id
    ]

    include_sub_bonus = bool(stage_cfg.get("generate_subscriber_bonus", False))
    include_substack = bool(stage_cfg.get("generate_substack_article", False))

    revision_block = ""
    if revision_feedback and previous_draft:
        revision_block = f"""
REVISION REQUIRED — Fix EVERY issue flagged below while keeping the story sharp and human:
Previous tweets:
{json.dumps(previous_draft.tweets, indent=2)}

Specific feedback to address:
{json.dumps(revision_feedback, indent=2)}
"""

    market_block = ""
    if market_snapshots:
        market_block = f"""
Live verified Yahoo Finance (yfinance) market data (SAFE to cite directly):
{json.dumps(market_snapshots, indent=2)}
"""

    comments_block = ""
    if community_comments:
        comments_block = f"""
Real community comments & debates from the source post(s) (USE THESE!):
Weave the sharpest reader objections, real-world counter-arguments, or overlooked nuances from these comments into your storytelling (without quoting usernames verbatim unless helpful) so your post captures the live debate and sparks replies:
{json.dumps(community_comments, indent=2, ensure_ascii=False)}
"""

    system_prompt = prompts.get("writer_system", "You are a sharp human global finance writer on X.")
    if skill_guidelines:
        system_prompt = f"{system_prompt}\n\n{skill_guidelines}"

    user_prompt = f"""Write publish-ready English economy & finance content for X for our brand {brand.name} ({brand.handle}).
Note: The curated topic brief may be in French for internal review, while the final X posts/articles MUST be written in crisp, natural English for a global economy & markets audience.

Active monetization stage: "{stage}"
Stage objective: {stage_cfg.get("description", "")}
CTA style: {stage_cfg.get("cta_style", "")}

Curated topic brief:
{topic.model_dump_json(indent=2)}

Original source excerpts (for factual grounding ONLY—never copy phrasing):
{json.dumps(referenced_context, indent=2, ensure_ascii=False)}
{comments_block}
{market_block}
{revision_block}

Requirements:
1. Voice & Storytelling: Write like a thoughtful, slightly contrarian human market observer—not a corporate newsletter or AI bot. Open with a concrete claim in the first 8 words and name the topic/ticker in the first 10 words. End with an organic question or sharp tension that sparks real comments.
2. Format: "{topic.recommended_format}"
   - "single_post": 1 punchy tweet (<= 275 chars) paired with the chart, plus 1 follow-up reply with context/question.
   - "thread": 4 to 6 tight tweets (each STRICTLY <= 275 chars). Tweet 1 stops the scroll and pairs with the chart.
   - "article": 2 promotional teaser tweets (<= 275 chars each) + long-form `x_article_markdown` (600-900 words).
3. Subscriber-only bonus (`subscriber_only_bonus`): {"REQUIRED — high-value X Subscriber-Only bonus (150-300 words) with deeper framework, valuation checklist, or risk matrix." if include_sub_bonus else "Set to null (free growth phase)."}
4. Substack article (`substack_article_markdown`): {"REQUIRED — structured Substack Markdown article (700-1100 words) with free narrative intro, `<!-- PAYWALL -->`, and paid deep dive." if include_substack else "Set to null."}
5. Zero AI tells, zero fabricated statistics, zero personalized 'buy now' financial advice.

Return strictly valid JSON:
{{
  "format_type": "{topic.recommended_format}",
  "hook": "Exact text of tweet 1",
  "tweets": ["Tweet 1 (<=275 chars)", "Tweet 2 (<=275 chars)"],
  "x_article_markdown": null,
  "subscriber_only_bonus": null,
  "substack_article_markdown": null,
  "cta": "Short summary of the conversation/growth CTA",
  "hashtags": ["#StockMarket", "#Investing"],
  "editorial_notes": "Brief note on story arc and key verified facts"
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
        format_type=payload.get("format_type", topic.recommended_format),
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
