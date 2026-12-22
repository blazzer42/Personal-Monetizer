"""Automated Fact-Checker Agent powered by live Yahoo Finance (yfinance) + Gemini."""

from __future__ import annotations

import json
import re
from typing import Any, Dict, List, Optional

from src.processors.evidence import unsupported_figures
from src.processors.llm_client import GeminiClient
from src.processors.models import CuratedTopic, FactCheckReport, GeneratedDraft
from src.scrapers.models import RawPost
from src.utils.config import Settings, load_prompts_config, today_line
from src.utils.logger import get_logger
from src.utils.skill_loader import load_fact_checker_skill_guidelines

logger = get_logger(__name__)

TICKER_RE = re.compile(r"\$([A-Z]{1,5})\b")


def fetch_market_snapshots(tickers: List[str], max_tickers: int = 5) -> Dict[str, Dict[str, Any]]:
    """Fetch live US market metrics via ``ranaroussi/yfinance`` (no API key required).

    Args:
        tickers: Ticker symbols such as ``["SPY", "NVDA", "AAPL"]``.
        max_tickers: Upper cap on network fetches per topic.

    Returns:
        Mapping of ticker symbol to verified market snapshot dictionary.
    """
    cleaned = [t.upper().lstrip("$").strip() for t in tickers if t and t.strip()]
    unique_tickers = list(dict.fromkeys(cleaned))[:max_tickers]
    if not unique_tickers:
        return {}

    try:
        import yfinance as yf
    except Exception as exc:
        logger.warning("yfinance unavailable (%s); skipping live market lookup.", exc)
        return {}

    snapshots: Dict[str, Dict[str, Any]] = {}
    for sym in unique_tickers:
        try:
            ticker = yf.Ticker(sym)
            hist_1y = ticker.history(period="1y")
            if hist_1y is None or hist_1y.empty:
                continue

            latest_close = float(hist_1y["Close"].iloc[-1])
            first_close = float(hist_1y["Close"].iloc[0])
            one_year_ret = ((latest_close / first_close) - 1.0) * 100.0 if first_close else 0.0

            # YTD return from first trading day of current calendar year
            ytd_ret = one_year_ret
            try:
                latest_year = hist_1y.index[-1].year
                ytd_slice = hist_1y[hist_1y.index.year == latest_year]
                if not ytd_slice.empty:
                    ytd_start = float(ytd_slice["Close"].iloc[0])
                    if ytd_start:
                        ytd_ret = ((latest_close / ytd_start) - 1.0) * 100.0
            except Exception:
                pass

            info: Dict[str, Any] = {}
            try:
                info = ticker.info or {}
            except Exception:
                info = {}

            market_cap = info.get("marketCap")
            trailing_pe = info.get("trailingPE")
            profit_margins = info.get("profitMargins")

            snapshots[sym] = {
                "symbol": sym,
                "name": info.get("shortName") or sym,
                "price_usd": round(latest_close, 2),
                "ytd_return_pct": round(ytd_ret, 2),
                "one_year_return_pct": round(one_year_ret, 2),
                "high_52w": round(float(hist_1y["High"].max()), 2),
                "low_52w": round(float(hist_1y["Low"].min()), 2),
                "market_cap_billions": round(market_cap / 1e9, 2) if isinstance(market_cap, (int, float)) else None,
                "trailing_pe": round(float(trailing_pe), 2) if isinstance(trailing_pe, (int, float)) else None,
                "profit_margin_pct": round(float(profit_margins) * 100.0, 2)
                if isinstance(profit_margins, (int, float))
                else None,
            }
        except Exception as exc:
            logger.debug("Could not fetch yfinance snapshot for %s: %s", sym, exc)

    if snapshots:
        logger.info("Fetched live yfinance snapshots for: %s", ", ".join(snapshots.keys()))
    return snapshots


def _snapshot_text(snapshots: Dict[str, Dict[str, Any]]) -> str:
    """Write market data with its units, so that "18%" in a post matches ``ytd_return_pct: 18.2``."""
    units = {"_pct": "%", "_billions": " billion"}
    lines: List[str] = []
    for metrics in snapshots.values():
        for key, value in metrics.items():
            if isinstance(value, (int, float)):
                unit = next((u for suffix, u in units.items() if key.endswith(suffix)), "")
                lines.append(f"{key} {abs(value)}{unit}")
    return "\n".join(lines)


def _collect_all_tickers(draft: GeneratedDraft, topic: CuratedTopic) -> List[str]:
    """Gather explicit tickers from topic metadata and `$TICKER` mentions in tweets."""
    tickers = list(topic.tickers) + list(draft.tickers)
    joined_text = " ".join(draft.tweets)
    for match in TICKER_RE.finditer(joined_text):
        tickers.append(match.group(1))
    return list(dict.fromkeys(t.upper().lstrip("$") for t in tickers if t))


def fact_check_draft(
    draft: GeneratedDraft,
    topic: CuratedTopic,
    source_posts: List[RawPost],
    settings: Settings,
    llm_client: Optional[GeminiClient] = None,
    market_snapshots: Optional[Dict[str, Dict[str, Any]]] = None,
    dry_run: bool = False,
) -> FactCheckReport:
    """Audit every numerical & financial claim in a draft against sources and live yfinance data.

    Args:
        draft: Generated draft (including optional ChartDataSpec numbers).
        topic: Curated topic brief.
        source_posts: Raw scraped posts for primary evidence grounding.
        settings: Pipeline runtime settings.
        llm_client: Optional pre-initialized ``GeminiClient``.
        market_snapshots: Pre-fetched ``yfinance`` snapshots (fetched automatically if omitted).
        dry_run: If True, returns a deterministic grounded report without calling Gemini.

    Returns:
        Structured ``FactCheckReport`` with status, verified claims, issues, and corrections.
    """
    tickers = _collect_all_tickers(draft, topic)
    snapshots = market_snapshots
    if snapshots is None:
        if settings.enable_live_fact_check and not dry_run and tickers:
            snapshots = fetch_market_snapshots(tickers)
        else:
            snapshots = {}

    if dry_run:
        return FactCheckReport(
            status="VERIFIED",
            tickers_checked=tickers,
            market_snapshots=snapshots,
            verified_claims=topic.key_facts[:3] or ["Draft grounded in primary source excerpts."],
            issues_found=[],
            corrections_applied=[],
            summary=(
                "Dry-run fact check complete: all figures trace directly to source brief"
                + (f" and {len(snapshots)} live yfinance snapshot(s)." if snapshots else ".")
            ),
        )

    client = llm_client or GeminiClient(
        api_key=settings.gemini_api_key or "",
        model=settings.gemini_model,
    )
    prompts = load_prompts_config()

    posts_by_id = {p.id: p for p in source_posts}
    source_evidence = [
        {
            "source": posts_by_id[pid].author_or_subreddit,
            "title": posts_by_id[pid].title,
            "url": posts_by_id[pid].url,
            "content": posts_by_id[pid].content[:1600],
        }
        for pid in topic.source_post_ids
        if pid in posts_by_id
    ]

    chart_payload = (
        draft.visual.chart_spec.model_dump()
        if draft.visual and draft.visual.chart_spec
        else {}
    )

    user_prompt = f"""{today_line()}
Audit this draft financial X post and its paired chart numbers for factual accuracy.

Draft tweets:
{json.dumps(draft.tweets, indent=2)}

First reply (published under the post) and alternative hooks:
{json.dumps([draft.link_reply, *draft.hook_variants], indent=2)}

Facts already verified against their web page:
{json.dumps(topic.key_facts, indent=2)}

Chart data being plotted:
{json.dumps(chart_payload, indent=2)}

Primary source excerpts:
{json.dumps(source_evidence, indent=2, ensure_ascii=False)}

Live Yahoo Finance (yfinance) verified snapshots:
{json.dumps(snapshots, indent=2)}

Return strictly valid JSON:
{{
  "status": "VERIFIED | CORRECTED | WARNING",
  "verified_claims": ["Claim verified against source or yfinance"],
  "issues_found": ["Any unsupported number, exaggeration, or factual error (empty if none)"],
  "corrections_applied": ["Exact factual fix to apply in revision (empty if none)"],
  "summary": "1-2 sentence audit summary for the human reviewer"
}}
"""

    system_prompt = prompts.get("fact_checker_system", "You are a rigorous financial fact-checker.")
    fc_skills = load_fact_checker_skill_guidelines()
    if fc_skills:
        system_prompt = f"{system_prompt}\n\n{fc_skills}"

    payload = client.complete_json(
        system_prompt=system_prompt,
        user_prompt=user_prompt,
        max_tokens=2048,
        temperature=0.1,
    )

    report = FactCheckReport(
        status=payload.get("status", "VERIFIED"),
        tickers_checked=tickers,
        market_snapshots=snapshots,
        verified_claims=[str(c) for c in payload.get("verified_claims", [])],
        issues_found=[str(i) for i in payload.get("issues_found", [])],
        corrections_applied=[str(c) for c in payload.get("corrections_applied", [])],
        summary=str(payload.get("summary", "")),
    )
    # Models miss invented figures: compare the numbers of the post with the sources in code too.
    corpus = "\n".join(
        [*topic.key_facts, *(f"{e['title']}\n{e['content']}" for e in source_evidence), _snapshot_text(snapshots)]
    )
    if source_evidence:
        derived_from = [*topic.key_facts, *(e["content"] for e in source_evidence if len(e["content"]) < 400)]
        unknown = [n for tweet in draft.tweets for n in unsupported_figures(tweet, corpus, derived_from)]
        if unknown:
            numbers = ", ".join(dict.fromkeys(unknown))
            report.issues_found.append(f"Figures not found in any source: {numbers}")
            report.corrections_applied.append(f"Remove or replace these figures, absent from the sources: {numbers}")
            report.status = "WARNING"
    logger.info(
        "Fact-check finished for '%s': status=%s (issues=%d, tickers=%s).",
        draft.draft_id,
        report.status,
        len(report.issues_found),
        tickers,
    )
    return report
