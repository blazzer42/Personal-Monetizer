"""Human-voice storytelling writer powered by Gemini + surgically loaded open-source skills.

Adapts depth strictly to format:
- ``single_post``: Ultra-simple, conversational X post (2-3 plain sentences, <= 240 chars).
- ``thread``: Crisp 4-6 tweet X thread.
- ``x_article``: Detailed long-form native X Article (Markdown) + 1 crisp promo tweet.
- ``substack_article``: In-depth Substack newsletter issue with paywall + 2 X teaser tweets.
"""

from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from src.processors.llm_client import GeminiClient
from src.processors.models import ContentFormat, CuratedTopic, GeneratedDraft
from src.scrapers.models import RawPost
from src.processors.stories import excerpt_limit, story_blueprint, tells_stories
from src.processors.themes import general_blueprint, is_markets, writer_system
from src.utils.config import Settings, load_brand_config, load_prompts_config, load_strategy_config, today_line
from src.utils.logger import get_logger
from src.utils.skill_loader import load_writer_skill_guidelines

logger = get_logger(__name__)


def _format_blueprint(effective_format: ContentFormat, markets: bool = True, stories: bool = False) -> str:
    text = _blueprint(effective_format)
    if stories:
        return story_blueprint(effective_format, text)
    return text if markets else general_blueprint(text)


def _blueprint(effective_format: ContentFormat) -> str:
    """Return ONLY the targeted format blueprint so simple X posts stay simple and articles go deep."""
    if effective_format == "single_post":
        return """FORMAT BLUEPRINT — SIMPLE X POST ("single_post"):
- Output EXACTLY 1 ultra-simple, plain-spoken tweet in `tweets` (TARGET <= 230 chars, HARD MAX 270 chars).
- Keep it genuinely SIMPLE: write like a sharp friend pointing at a chart across the desk.
- Structure (2–3 short sentences MAX):
  1. HOOK (first line <= 12 words). Use ONE proven finance formula:
       A) Number + famous name + surprise: "Apple now spends more on buybacks than Nike is worth."
       B) Then vs now: "In 2000, a house cost 4x income. Today it's 7x."
       C) Everyday translation: "The US now pays $3 billion a day in interest. That's $9 per American."
       D) Contrarian truth: "The stock market's best days happen during recessions."
       E) A true story or fact, told plainly: "In 1925, a man sold the Eiffel Tower for scrap. He didn't own it."
       No figure in the brief? Use E and never add one.
       The hook must be literally true when read alone; if it needs a qualifier to be true, put the qualifier in the hook.
  2. One plain sentence explaining why it matters or what most people miss.
  3. Stop cleanly. Do NOT lecture, do NOT add "Thoughts?"/"Agree?", do NOT summarize every bar on the chart.
- ZERO em-dashes (—), ZERO emojis, ZERO hashtags, ZERO jargon.
- REAL EXAMPLES from this account:
  BAD: "Making $705,000 a year puts you in the top one percent of earners, but reaching the top one percent of wealth requires $16.5 million." (25 words before the point)
  GOOD: "$705,000 a year makes you a top 1% earner. For the top 1% of wealth, you need $16.5 million. Saving more than half of that salary at a 5% return still takes 23 years."
  BAD: "China bond yields are hitting record lows as families hoard cash." (says "record" and never gives the number)
  GOOD: "11% of American men aged 25 to 54 have no job. In 1965 it was 3%. It jumps in every recession and never fully comes back."
  BAD: "Tech giants are borrowing billions to build AI, keeping your mortgage rate at 7 percent." (states a cause the source only suggests)"""

    if effective_format == "x_article":
        return """FORMAT BLUEPRINT — DETAILED X ARTICLE ("x_article"):
1. `x_article_markdown` (700–1,050 words, clean Markdown formatted for X Articles per `x-article-publisher` skill):
   - Start with `# Sharp, Specific Title` (<= 75 chars).
   - Go deep: unpack the real underlying mechanism, concrete numbers, 2nd-order consequences, and real community counter-arguments.
   - Use 3–4 concrete H2 headings (`## ...`) that state a claim (never generic "Introduction" or "Conclusion").
   - Use `---` dividers sparingly; NO raw Markdown pipe tables (X Articles mangles pasted Markdown tables — describe comparisons cleanly in tight prose or bullet points).
   - Include one `[Chart: <1-line description>]` placeholder where the rendered PNG belongs.
   - End with a specific, non-generic closing insight or question for practitioners.
2. `tweets` (EXACTLY 1 crisp, simple X promo post <= 240 chars, ZERO em-dashes):
   - Standalone hook with the sharpest verified number so the post earns bookmarks even before readers open the X Article."""

    if effective_format in {"substack_article", "article"}:
        return """FORMAT BLUEPRINT — IN-DEPTH SUBSTACK POST ("substack_article"):
1. `substack_article_markdown` (950–1,350 words, clean Markdown using `emails`, `paywalls`, and `humanizer` skills):
   - Open with `# Punchy Subject/Title (<= 55 chars)` followed by `*Complementary preview subtitle (<= 85 chars)*`.
   - Zero throat-clearing ("In this issue we will explore..." is banned) — reward the open in sentence 1 with the core anomaly and verified numbers.
   - Dedicate ~45% of the piece to the core mechanism, concrete data, and historical or industry parallel.
   - Address the sharpest real objection from community comments honestly (steelmanning it).
   - Insert `<!-- PAYWALL -->` right after delivering genuine value and right before the deeper framework, watchlist/playbook, or risk triggers (following `paywalls` Value-Before-Ask).
   - Max 1–2 em-dashes across the entire essay; zero bold-label bullet spam.
2. `tweets` (EXACTLY 2 simple, standalone X teaser tweets, each <= 250 chars, ZERO em-dashes):
   - Tweet 1: sharpest verified stat/contrast + exact subject in first 10 words; pairs cleanly with the chart.
   - Tweet 2: 1–2 plain sentences teasing the deeper nuance inside the Substack post (no spammy "Link in bio!")."""

    return """FORMAT BLUEPRINT — NARRATIVE X THREAD ("thread"):
- Output 4 to 6 crisp tweets in `tweets` (EVERY tweet STRICTLY <= 270 chars, ZERO em-dashes).
- Keep each tweet clean, simple, and scannable (1–3 short lines; no walls of text, no broetry).
- Tweet 1: HOOK (first line <= 12 words). Use ONE proven finance formula:
    A) Number + famous name + surprise: "Apple now spends more on buybacks than Nike is worth."
    B) Then vs now: "In 2000, a house cost 4x income. Today it's 7x."
    C) Everyday translation: "The US now pays $3 billion a day in interest. That's $9 per American."
    D) Contrarian truth: "The stock market's best days happen during recessions."
    E) A true story or fact, told plainly: "In 1925, a man sold the Eiffel Tower for scrap. He didn't own it."
    The hook must be literally true when read alone; if it needs a qualifier to be true, put the qualifier in the hook.
  NO "Thread", NO "🧵", NO "Here's why", NO "Let's dive in", NO CTA in tweet 1.
- Tweets 2–3: unpack the mechanism using verified numbers in plain English.
- Tweet 4: steelman the sharpest objection from community comments (if provided) or the genuine counter-case.
- Final Tweet: concrete takeaway + ONE specific, thoughtful question a practitioner would answer (never "Thoughts?")."""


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
        "The top 10 stocks in the S&P 500 now make up 35% of the index, above the 27% peak in 2000.\n\n"
        "Unlike 2000, those 10 companies also generate over 25% of index net income.",
        "In March 2000, mega-cap weights were driven by thin profits and aggressive multiples.\n\n"
        "Today's leaders still carry real free cash flow behind their weight.",
        "The fair pushback: stronger earnings do not erase concentration risk.\n\n"
        "If one cluster drives a third of a passive index, a 3-point margin dip hits flows fast.",
        "Passive buyers hold higher-quality firms than in 2000, with heavier single-theme exposure.\n\n"
        "Are you keeping cap-weighted S&P 500, or balancing with equal-weight and ex-US stocks?",
    ]

    if "Buyback" in topic.title:
        tweets = [
            "Net buyback yield quietly beat dividend yield across US equities over the past decade.\n\n"
            "Most investors look at gross buybacks and miss employee stock dilution.",
            "If a company buys back $5B in stock while issuing $4B in stock-based compensation, "
            "shareholders barely broke even.",
            "Tracking net share count reduction over 3 to 5 years filters out press-release theater.\n\n"
            "Which company has the cleanest share-count reduction chart on your watchlist?",
        ]

    x_article_md = None
    if effective_format == "single_post":
        tweets = [tweets[0]]
    elif effective_format == "x_article":
        tweets = [tweets[0]]
        x_article_md = (
            f"# {topic.title}\n\n"
            f"{topic.angle}\n\n"
            "## What the headline ratio leaves out\n"
            "Most commentary stops at index concentration without checking the underlying profit denominator.\n\n"
            "[Chart: Top-10 index market-cap share vs net income share]\n\n"
            "## Where the real risk sits\n"
            "High free-cash-flow margins cushion valuations, yet passive ETF flows amplify any slowdown in mega-cap capex.\n"
        )
    elif effective_format in {"substack_article", "article"}:
        tweets = tweets[:2]

    subscriber_bonus = None
    if stage in {"x_subscriptions", "substack_bundle"}:
        subscriber_bonus = (
            "[Subscriber-Only Deep Dive]\n"
            f"Full checklist & valuation breakdown for: {topic.title}.\n"
            "Includes our exact dilution filter, bear/base/bull sensitivity, and 3 red flags to monitor."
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
            "## Stress test & historical parallels\n"
            "Step-by-step sensitivity breakdown, equal-weight comparison, and key triggers to watch.\n"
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
        x_article_markdown=x_article_md,
        subscriber_only_bonus=subscriber_bonus,
        substack_article_markdown=substack_md,
        cta="Reply with how you are positioning.",
        hashtags=[],
        tickers=topic.tickers,
        source_urls=topic.source_urls,
        source_names=topic.source_names,
        editorial_notes="Generated in dry-run preview mode (no Gemini API call made).",
        link_reply=_link_reply("", topic.source_urls),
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
    account_context: Optional[Dict[str, Any]] = None,
    dry_run: bool = False,
) -> GeneratedDraft:
    """Generate human-sounding copy via Gemini using installed X, X Articles, and Substack skills."""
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

    acct_name = (account_context or {}).get("name") or brand.name
    acct_handle = (account_context or {}).get("handle") or brand.handle
    acct_niche = (account_context or {}).get("niche") or "Global Economy, Stocks & Macro"
    acct_lang = (account_context or {}).get("language") or brand.language or "en"
    tone = str((account_context or {}).get("tone") or "").strip()
    lang_label = "French" if acct_lang.lower().startswith("fr") else "idiomatic English"

    stage = settings.monetization_stage
    stage_cfg = strategy.get("monetization_stages", {}).get(stage, {})

    cta_style = str(stage_cfg.get("cta_style") or "No CTA in tweet 1.").replace("{handle}", acct_handle)

    posts_by_id: Dict[str, RawPost] = {p.id: p for p in source_posts}
    referenced_context = [
        {
            "source": posts_by_id[pid].author_or_subreddit,
            "title": posts_by_id[pid].title,
            "content": posts_by_id[pid].content[: excerpt_limit(posts_by_id[pid], 1500)],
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
        "source_urls": topic.source_urls[:3],
    }

    include_sub_bonus = bool(stage_cfg.get("generate_subscriber_bonus", False))
    include_x_article = effective_format == "x_article"
    include_substack = bool(stage_cfg.get("generate_substack_article", False)) or effective_format in {
        "substack_article",
        "article",
    }

    revision_block = ""
    if revision_feedback and previous_draft:
        revision_block = (
            "\nREVISION REQUIRED TO HIT 10/10 — Apply EVERY recommendation below while keeping prose natural and human:\n"
            f"Previous tweets: {json.dumps(previous_draft.tweets, separators=(',', ':'))}\n"
            f"Fixes required: {json.dumps(revision_feedback, ensure_ascii=False, separators=(',', ':'))}\n"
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
            "\nReal reader/practitioner comments from the source thread(s):\n"
            + json.dumps(community_comments, ensure_ascii=False, separators=(",", ":"))
            + "\nHow to integrate these naturally:\n"
            "- Pick ONLY the 1–2 sharpest objections or real-world nuances.\n"
            "- Steelman them in your own voice ('The fair pushback is...') — NEVER write 'Reddit commenters say'.\n"
        )

    perf_block = str((account_context or {}).get("performance_notes") or "")
    newsletter_url = str((account_context or {}).get("newsletter_url") or "")
    system_prompt = writer_system(prompts, account_context)
    if skill_guidelines:
        system_prompt = f"{system_prompt}\n\n{skill_guidelines}"

    user_prompt = f"""{today_line()}
Write publish-ready {lang_label} content for {acct_name} ({acct_handle}).
Publication niche: {acct_niche}.
{f"Voice of this account, within the rules above: {tone}" if tone else ""}
Monetization stage: "{stage}" ({cta_style}).

Topic brief (output final publishable copy strictly in {lang_label}):
{json.dumps(topic_brief, ensure_ascii=False, separators=(",", ":"))}

Primary source excerpts (grounding ONLY—write 100% original prose):
{json.dumps(referenced_context, ensure_ascii=False, separators=(",", ":"))}
{comments_block}{market_block}{revision_block}
{perf_block}

Rules for every format: use only figures present in the brief, the sources or the market data, and attribute a cause to its source when it is a theory; no hashtags; no engagement bait ("Like if", "RT if", "Bookmark this", "Follow for more", "This is huge"); at most one exclamation mark; vary sentence length.
CTA placement: {cta_style}
Newsletter link for `link_reply` (only if not empty): {newsletter_url or "none yet"}

{_format_blueprint(effective_format, is_markets(account_context), tells_stories(account_context))}

Extra tier fields:
- `x_article_markdown`: {"REQUIRED (700-1050 words clean Markdown for X Articles, no raw pipe tables)." if include_x_article else "null"}
- `subscriber_only_bonus`: {"REQUIRED (150-300 words): concrete checklist, comparison breakdown, or watchlist triggers." if include_sub_bonus else "null"}
- `substack_article_markdown`: {"REQUIRED (950-1350 words Markdown with `<!-- PAYWALL -->`)." if include_substack else "null"}

Return strictly valid JSON:
{{
  "format_type": "{effective_format}",
  "hook": "Exact text of tweet 1",
  "tweets": ["Tweet 1 (<=270 chars)"],
  "x_article_markdown": null,
  "subscriber_only_bonus": null,
  "substack_article_markdown": null,
  "cta": "Short summary of CTA",
  "hashtags": [],
  "editorial_notes": "1-sentence note on angle and verified numbers",
  "link_reply": "First reply under the post (<= 250 chars): one bonus fact NOT in the post + 'Source: <best source URL from the brief>' + (only if a newsletter link is given) 'Free weekly breakdown: <newsletter link>'",
  "hook_variants": ["3 alternative versions of tweet 1 each using a different hook formula above that the facts allow. Same facts, same length limit."]
}}
"""

    payload = client.complete_json(
        system_prompt=system_prompt,
        user_prompt=user_prompt,
        max_tokens=4096,
        temperature=0.52,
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
        x_article_markdown=payload.get("x_article_markdown") if include_x_article else None,
        subscriber_only_bonus=payload.get("subscriber_only_bonus") if include_sub_bonus else None,
        substack_article_markdown=(
            payload.get("substack_article_markdown") if include_substack else None
        ),
        cta=str(payload.get("cta", "")),
        hashtags=[],  # hashtags read as spam on finance X and cost reach
        tickers=topic.tickers,
        source_urls=topic.source_urls,
        source_names=topic.source_names,
        source_comments_used=len(community_comments or []),
        revision_count=(previous_draft.revision_count + 1) if previous_draft else 0,
        editorial_notes=str(payload.get("editorial_notes", "")),
        hook_variants=[
            str(v).strip() for v in (payload.get("hook_variants") or []) if str(v).strip()
        ][:3],
        link_reply=_link_reply(payload.get("link_reply"), topic.source_urls),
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


def _link_reply(raw: Any, source_urls: List[str]) -> str:
    """Keep the model's link reply, or build a plain one, and make sure it carries a real source URL."""
    text = str(raw or "").strip()
    first_url = next((u for u in source_urls if u.startswith("http")), "")
    if not first_url:
        return text
    if "http" not in text:
        text = (text + "\n\nSource: " if text else "Source: ") + first_url
    return _fit_with_links(text)


_URL_RE = re.compile(r"https?://\S+")


def _fit_with_links(text: str, limit: int = 280) -> str:
    """Shorten the words, never a link: X counts any URL as 23 characters, and a cut URL is dead."""
    text = re.sub(r"[?&](?:utm_\w+|mod)=[^\s&]*", "", text)
    over = len(_URL_RE.sub("x" * 23, text)) - limit
    if over <= 0:
        return text
    head = _URL_RE.split(text, maxsplit=1)[0]
    body, marker, label = head.rpartition("Source:")
    if not marker:
        body, label = head, ""
    kept = body[: max(0, len(body) - over - 1)].rsplit(" ", 1)[0].rstrip(" ,;:")
    return f"{kept}\n\n{marker}{label}{text[len(head):]}".strip()


REWRITE_PRESETS = {
    "stronger_hook": "Rewrite tweet 1 with a much stronger hook: lead with the most surprising verified number or contrast in the first 8 words. Keep the other tweets unless they now repeat it.",
    "simpler": "Make every tweet simpler for a general audience: shorter words, explain or remove any jargon, add one everyday comparison people feel.",
    "shorter": "Make the copy about 30% shorter. Cut filler, keep the key number and the payoff.",
    "question": "End the last tweet with one specific question normal people can answer from their own life (never 'Thoughts?').",
    "variant": "Write a fresh alternative version of the same post with a different angle on the same verified facts.",
}


def rewrite_tweets(
    tweets: List[str],
    instruction: str,
    settings: Settings,
    topic_title: str = "",
    key_facts: Optional[List[str]] = None,
    llm_client: Optional[GeminiClient] = None,
    account_context: Optional[Dict[str, Any]] = None,
    dry_run: bool = False,
) -> Dict[str, Any]:
    """Rewrite an existing tweet set following one short instruction (phone "rewrite" chips).

    ``instruction`` is either a key of ``REWRITE_PRESETS`` or free text from the creator.
    Returns ``{"tweets": [...], "hook_variants": [...]}`` with the same number of tweets.
    """
    resolved = REWRITE_PRESETS.get(instruction, instruction).strip()
    if not resolved:
        raise ValueError("Empty rewrite instruction.")
    if dry_run:
        return {"tweets": [f"{t} (rewritten)" if i == 0 else t for i, t in enumerate(tweets)], "hook_variants": []}

    client = llm_client or GeminiClient(api_key=settings.gemini_api_key or "", model=settings.gemini_model)
    prompts = load_prompts_config()
    user_prompt = f"""Topic: {topic_title}
Verified facts you may use (do not invent others): {json.dumps(key_facts or [], ensure_ascii=False)}

Current tweets:
{json.dumps(tweets, ensure_ascii=False)}

Instruction from the editor: {resolved}

Rules: keep exactly {len(tweets)} tweet(s), each <= 270 characters, zero em-dashes, zero hashtags, no new numbers.
Return strictly valid JSON: {{"tweets": ["..."], "hook_variants": ["2 alternative versions of tweet 1"]}}"""
    payload = client.complete_json(
        system_prompt=writer_system(prompts, account_context),
        user_prompt=user_prompt,
        max_tokens=2048,
        temperature=0.6,
    )
    new_tweets = [str(t).strip() for t in payload.get("tweets", []) if str(t).strip()]
    if not new_tweets:
        raise ValueError("Rewrite returned no tweets.")
    return {
        "tweets": new_tweets,
        "hook_variants": [str(v).strip() for v in payload.get("hook_variants", []) if str(v).strip()][:3],
    }
