"""Develop an idea typed by the creator into a full, researched idea card.

Flow: the creator's raw idea -> trend research (last30days on that exact query,
Hacker News search, Google Search grounding through Gemini) -> one ``IdeaItem``
with an angle, key facts, a chart concept and real source links.
"""

from __future__ import annotations

import json
import re
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from functools import partial
from typing import Callable, List, Optional

from src.processors.evidence import figures
from src.processors.llm_client import GeminiClient, SearchUnavailable
from src.processors.models import CuratedTopic, IdeaItem
from src.processors.topic_judge import develop_story, judge_system, make_beat, verify_facts
from src.scrapers.hackernews import scrape_hackernews
from src.scrapers.last30days_scraper import scrape_last30days
from src.scrapers.models import RawPost
from src.utils.accounts import AccountProfile
from src.utils.config import Settings, today_line
from src.utils.logger import get_logger

logger = get_logger(__name__)

MAX_IDEA_CHARS = 600
VALID_FORMATS = {"single_post", "thread", "x_article", "substack_article"}
VALID_VISUALS = {
    "bar_chart",
    "horizontal_bar",
    "line_chart",
    "area_chart",
    "doughnut",
    "illustration",
    "stat_spotlight",
    "framework_diagram",
}


def _search_query(text: str) -> str:
    """Short keyword query for search engines (the raw idea can be a full sentence)."""
    words = re.findall(r"[\w$&.%-]+", text)
    return " ".join(words[:12])


def research_idea(
    text: str,
    settings: Settings,
    enable_last30days: bool = True,
    emit: Optional[Callable[[str], None]] = None,
) -> List[RawPost]:
    """Collect recent posts about the creator's idea from last30days and Hacker News."""
    query = _search_query(text)
    say = emit or logger.info
    tasks = {
        "HackerNews": lambda: scrape_hackernews(lookback_days=30, min_points=5, queries_override=[query]),
    }
    if enable_last30days and settings.enable_last30days:
        tasks["last30days"] = lambda: scrape_last30days(
            lookback_days=30,
            max_queries=1,
            timeout_seconds=150,
            sources_override="reddit,hackernews,polymarket",
            queries_override=[query],
        )

    posts: List[RawPost] = []
    with ThreadPoolExecutor(max_workers=len(tasks)) as pool:
        futures = {name: pool.submit(fn) for name, fn in tasks.items()}
        for name, fut in futures.items():
            try:
                found = fut.result()
                posts.extend(found)
                say(f"Research {name}: {len(found)} post(s) about '{query}'.")
            except Exception as exc:  # research is best effort; Google Search still runs
                say(f"Research {name} failed gracefully: {exc}")
    seen: set[str] = set()
    unique = [p for p in posts if not (p.id in seen or seen.add(p.id))]
    unique.sort(key=lambda p: p.score or 0, reverse=True)
    return unique[:16]


def find_story(
    text: str,
    account: AccountProfile,
    settings: Settings,
    emit: Optional[Callable[[str], None]] = None,
    llm_client: Optional[GeminiClient] = None,
) -> Optional[IdeaItem]:
    """On a storytelling account, look for the idea on Wikipedia before searching the news."""
    text = (text or "").strip()[:MAX_IDEA_CHARS]
    if not text:
        return None
    say = emit or logger.info
    client = llm_client or GeminiClient(api_key=settings.gemini_api_key or "", model=settings.gemini_model)
    beat = make_beat(account.niche, account.markets, account.editorial_pillars, stories=True)
    try:
        idea = develop_story(text, beat, client, emit=say)
    except Exception as exc:  # The usual research still runs.
        say(f"Recherche sur Wikipedia impossible : {str(exc)[:120]}")
        return None
    if idea is None:
        say("Histoire introuvable sur Wikipedia : recherche dans les autres sources.")
    return idea


def develop_user_idea(
    text: str,
    settings: Settings,
    account_niche: Optional[str] = None,
    markets: bool = True,
    posts: Optional[List[RawPost]] = None,
    llm_client: Optional[GeminiClient] = None,
    dry_run: bool = False,
) -> IdeaItem:
    """Turn the creator's idea into a researched ``IdeaItem`` ready to draft."""
    text = (text or "").strip()
    if not text:
        raise ValueError("The idea text is empty.")
    if len(text) > MAX_IDEA_CHARS:
        raise ValueError(f"The idea is too long ({len(text)} chars, max {MAX_IDEA_CHARS}).")

    posts = posts or []
    posts_by_id = {p.id: p for p in posts}
    now = datetime.now(timezone.utc)

    if dry_run:
        payload = {
            "quality_score": 8,
            "timeliness_score": 8,
            "viral_potential_score": 8,
            "chart_potential_score": 8,
            "judge_rationale": "Idée soumise depuis le studio (mode démo, pas de recherche).",
            "title": text[:85],
            "angle": text,
            "why_it_works": "Sujet choisi par toi.",
            "recommended_format": "thread",
            "format_rationale": "",
            "visual_type": "bar_chart",
            "visual_idea": "Simple bar chart of the key numbers",
            "tickers": [],
            "key_facts": [],
            "source_post_ids": [p.id for p in posts[:2]],
            "web_sources": [],
        }
    else:
        client = llm_client or GeminiClient(api_key=settings.gemini_api_key or "", model=settings.gemini_model)
        compact = [
            {
                "id": p.id,
                "source": p.author_or_subreddit,
                "published_at": p.published_at,
                "score": p.score,
                "title": p.title,
                "url": p.url,
                "excerpt": p.content[:400],
            }
            for p in posts
        ]
        user_prompt = f"""{today_line()}
The creator submitted this idea for a post (it may be in French or English, short or vague):
\"\"\"{text}\"\"\"

Publication niche: {account_niche or "Markets, money and the economy for a general audience"}.

1. Use Google Search to find what is happening on this topic RIGHT NOW (last 30 days): the hard numbers, the latest news, and what people argue about.
2. Use the recent community posts below as extra signal on what is trending.
3. Develop the single strongest angle for a general audience on X. Keep the creator's intent; sharpen it, don't replace it.
Only use numbers you found in search results or in the posts below.

Recent community posts (from last30days / Hacker News):
{json.dumps(compact, ensure_ascii=False, separators=(",", ":"))}

Return ONLY a JSON object (no prose, no code fence) with these keys:
{{
  "quality_score": 1-10, "timeliness_score": 1-10, "viral_potential_score": 1-10, "chart_potential_score": 1-10,
  "judge_rationale": "1 phrase en français: ce que la recherche a trouvé et pourquoi c'est intéressant maintenant",
  "title": "Punchy English headline (<= 85 chars, with a tension or a number)",
  "angle": "Thèse en 1-2 phrases en français",
  "why_it_works": "Réflexe lecteur visé, en français",
  "recommended_format": "single_post | thread | x_article | substack_article",
  "format_rationale": "1 phrase en français",
  "visual_type": "bar_chart | horizontal_bar | line_chart | area_chart | doughnut | illustration",
  "visual_idea": "English: the comparison to plot, or for an illustration 1 to 3 common concrete objects to draw",
  "tickers": ["NVDA"],
  "key_facts": [{{"fact": "Fact with its figure and date, copied from the page (English)", "quote": "passage of 6+ words copied from the page", "source_url": "https://..."}}],
  "source_post_ids": ["ids from the posts above that you used"],
  "web_sources": [{{"title": "Page title", "url": "https://..."}}]
}}"""
        ask = partial(client.complete_json, system_prompt=judge_system(markets), max_tokens=3000, temperature=0.3)
        try:
            payload = ask(user_prompt=user_prompt, use_google_search=True)
        except SearchUnavailable:
            payload = ask(
                user_prompt=user_prompt
                + "\n\nGoogle Search is unavailable: skip step 1 and state only facts found in the posts above."
            )
        corpus = "\n".join(f"{p.title}\n{p.content}" for p in posts)
        verified = verify_facts(payload.get("key_facts"), corpus).facts
        stated = [str(f.get("fact") if isinstance(f, dict) else f) for f in payload.get("key_facts") or []]
        # The creator chose this subject, so it is never rejected: say what could not be checked instead.
        payload["key_facts"] = verified or [f for f in stated if f and not figures(f)]
        if len(verified) < len(stated):
            payload["judge_rationale"] = (
                f"{payload.get('judge_rationale', '')} "
                f"({len(verified)} chiffre(s) vérifié(s) sur {len(stated)}, les autres ont été retirés.)"
            ).strip()

    source_ids = [sid for sid in payload.get("source_post_ids", []) if sid in posts_by_id]
    urls = [posts_by_id[sid].url for sid in source_ids]
    names = [posts_by_id[sid].author_or_subreddit for sid in source_ids]
    for src in payload.get("web_sources", []) or []:
        url = str((src or {}).get("url", "")).strip()
        # Grounding redirect links expire; keep only direct, readable URLs.
        if url.startswith("https://") and "vertexaisearch" not in url and url not in urls:
            urls.append(url)
            names.append(str((src or {}).get("title", "")).strip()[:80] or url.split("/")[2])

    fmt = str(payload.get("recommended_format", "thread")).strip()
    fmt = fmt if fmt in VALID_FORMATS else "thread"
    visual = str(payload.get("visual_type", "bar_chart")).strip()
    visual = visual if visual in VALID_VISUALS else "bar_chart"

    def score(key: str) -> int:
        try:
            return max(1, min(10, int(payload.get(key, 8))))
        except (TypeError, ValueError):
            return 8

    title = str(payload.get("title", "")).strip() or text[:85]
    topic = CuratedTopic(
        topic_id=f"user_{now.strftime('%H%M%S')}",
        title=title[:120],
        angle=str(payload.get("angle", text)),
        why_it_works=str(payload.get("why_it_works", "")),
        recommended_format=fmt,  # type: ignore[arg-type]
        format_rationale=str(payload.get("format_rationale", "")),
        novelty_score=score("quality_score"),
        visual_type=visual,  # type: ignore[arg-type]
        visual_idea=str(payload.get("visual_idea", "")),
        tickers=[str(t).upper().lstrip("$").strip() for t in payload.get("tickers", []) if str(t).strip()][:5],
        key_facts=[str(f) for f in payload.get("key_facts", [])][:8],
        source_post_ids=source_ids,
        source_urls=urls[:6],
        source_names=names[:6],
    )
    return IdeaItem(
        idea_id=f"idea_{now.strftime('%Y%m%d_%H%M%S')}_u",
        created_at=now.isoformat(),
        status="queued",
        quality_score=score("quality_score"),
        timeliness_score=score("timeliness_score"),
        viral_potential_score=score("viral_potential_score"),
        chart_potential_score=score("chart_potential_score"),
        judge_rationale=str(payload.get("judge_rationale", "")),
        topic=topic,
        source_posts=[posts_by_id[sid].model_dump() for sid in source_ids],
        origin="user",
        user_prompt=text,
    )
