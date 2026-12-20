"""Draft exporter generating JSON, Markdown review sheets, and a local HTML review dashboard."""

from __future__ import annotations

import html
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import List, Tuple

from src.processors.models import GeneratedDraft
from src.utils.logger import get_logger

logger = get_logger(__name__)


def format_draft_markdown(draft: GeneratedDraft) -> str:
    """Format a ``GeneratedDraft`` as a human-friendly, copy-paste-ready Markdown sheet."""
    lines: List[str] = [
        f"# {draft.topic_title}",
        "",
        f"- **Draft ID**: `{draft.draft_id}`",
        f"- **Created**: {draft.created_at}",
        f"- **Stage**: `{draft.monetization_stage}` | **Format**: `{draft.format_type}`",
        f"- **Angle**: {draft.angle}",
    ]

    if draft.source_names or draft.source_urls:
        sources_md = ", ".join(
            f"[{name}]({url})" if url else name
            for name, url in zip(
                draft.source_names or ["Source"] * len(draft.source_urls),
                draft.source_urls,
            )
        )
        lines.append(f"- **Inspiration Sources**: {sources_md}")

    if draft.visual and draft.visual.png_path:
        png_name = Path(draft.visual.png_path).name
        lines.extend(["", "## Visual Asset", "", f"![{draft.visual.title}](./{png_name})"])
        if draft.visual.design_notes:
            lines.append(f"\n*Design notes: {draft.visual.design_notes}*")

    lines.extend(["", "## X Post / Thread (Free Public Tier)", ""])
    for idx, tweet in enumerate(draft.tweets, start=1):
        char_len = len(tweet)
        status = "OK" if char_len <= 280 else "OVER 280 CHARS"
        lines.append(f"### Tweet {idx}/{len(draft.tweets)} ({char_len} chars — {status})")
        lines.append("")
        lines.append("```text")
        lines.append(tweet)
        lines.append("```")
        lines.append("")

    if draft.x_article_markdown:
        lines.extend(["## X Article (Long-Form)", "", draft.x_article_markdown, ""])

    if draft.subscriber_only_bonus:
        lines.extend(
            [
                "## X Subscriber-Only Bonus (Paid Tier)",
                "",
                "```text",
                draft.subscriber_only_bonus,
                "```",
                "",
            ]
        )

    if draft.substack_article_markdown:
        lines.extend(
            [
                "## Substack Newsletter Draft (Free + Paid Paywall)",
                "",
                draft.substack_article_markdown,
                "",
            ]
        )

    if draft.fact_check:
        lines.extend(
            [
                "",
                f"## Fact-Check Audit (`{draft.fact_check.status}`)",
                "",
                f"- **Summary**: {draft.fact_check.summary}",
            ]
        )
        if draft.fact_check.tickers_checked:
            lines.append(f"- **Tickers Checked (yfinance)**: {', '.join(draft.fact_check.tickers_checked)}")
        if draft.fact_check.issues_found:
            lines.append(f"- **Issues Flagged**: {'; '.join(draft.fact_check.issues_found)}")

    if draft.critic_review:
        cr = draft.critic_review
        lines.extend(
            [
                "",
                f"## Content Creator Critic (`{cr.verdict}` · **{cr.overall_score}/10**)",
                "",
                (
                    f"- Human Voice: **{cr.human_voice_score}/10** | "
                    f"Visual Scroll-Stop: **{cr.scroll_stop_visual_score}/10** | "
                    f"Engagement: **{cr.engagement_potential_score}/10** | "
                    f"Story Clarity: **{cr.clarity_and_story_score}/10**"
                ),
                f"- **Verdict**: {cr.summary}",
            ]
        )

    if draft.editorial_notes:
        lines.extend(["## Editorial & Fact-Check Notes", "", draft.editorial_notes, ""])

    if draft.hashtags:
        lines.append(f"**Suggested tags**: {' '.join(draft.hashtags)}")

    return "\n".join(lines).strip() + "\n"


def _build_dashboard_html(drafts: List[GeneratedDraft], run_date: str) -> str:
    """Generate a single-file interactive HTML review gallery for daily human validation."""
    cards_html: List[str] = []
    for draft in drafts:
        png_img_html = ""
        if draft.visual and draft.visual.png_path:
            png_filename = html.escape(Path(draft.visual.png_path).name)
            png_img_html = (
                f'<div class="visual-box"><img src="{png_filename}" '
                f'alt="{html.escape(draft.topic_title)}" /></div>'
            )

        tweets_html = []
        for idx, tweet in enumerate(draft.tweets, start=1):
            escaped = html.escape(tweet)
            over_cls = " over" if len(tweet) > 280 else ""
            tweets_html.append(
                f"""
                <div class="tweet-card">
                  <div class="tweet-meta">
                    <span>Tweet {idx}/{len(draft.tweets)}</span>
                    <span class="char-badge{over_cls}">{len(tweet)} / 280</span>
                    <button class="copy-btn" onclick="copyText(this)">Copy</button>
                  </div>
                  <pre class="tweet-body">{escaped}</pre>
                </div>
                """
            )

        bonus_html = ""
        if draft.subscriber_only_bonus:
            bonus_html = f"""
            <div class="paid-section">
              <div class="tweet-meta">
                <span>X Subscriber-Only Bonus</span>
                <button class="copy-btn" onclick="copyText(this)">Copy</button>
              </div>
              <pre class="tweet-body">{html.escape(draft.subscriber_only_bonus)}</pre>
            </div>
            """

        substack_html = ""
        if draft.substack_article_markdown:
            substack_html = f"""
            <div class="paid-section">
              <div class="tweet-meta">
                <span>Substack Article Draft (Markdown)</span>
                <button class="copy-btn" onclick="copyText(this)">Copy</button>
              </div>
              <pre class="tweet-body">{html.escape(draft.substack_article_markdown)}</pre>
            </div>
            """

        sources_links = " &middot; ".join(
            f'<a href="{html.escape(url)}" target="_blank" rel="noopener">{html.escape(url)}</a>'
            for url in draft.source_urls
        )

        qa_badges = ""
        if draft.fact_check or draft.critic_review:
            fc_html = ""
            if draft.fact_check:
                fc_html = (
                    f'<div class="qa-pill"><strong>Fact-Check:</strong> '
                    f'{html.escape(draft.fact_check.status)} &mdash; '
                    f'{html.escape(draft.fact_check.summary)}</div>'
                )
            cr_html = ""
            if draft.critic_review:
                cr = draft.critic_review
                cr_html = (
                    f'<div class="qa-pill"><strong>Creator Critic ({html.escape(cr.verdict)} · {cr.overall_score}/10):</strong> '
                    f'Human {cr.human_voice_score} · Visual {cr.scroll_stop_visual_score} · '
                    f'Engage {cr.engagement_potential_score} &mdash; {html.escape(cr.summary)}</div>'
                )
            qa_badges = f'<div class="qa-box">{fc_html}{cr_html}</div>'

        cards_html.append(
            f"""
            <article class="draft-card">
              <div class="draft-header">
                <div>
                  <span class="pill">{html.escape(draft.monetization_stage)}</span>
                  <span class="pill secondary">{html.escape(draft.format_type)}</span>
                  <h2>{html.escape(draft.topic_title)}</h2>
                  <p class="angle">{html.escape(draft.angle)}</p>
                </div>
              </div>
              {qa_badges}
              {png_img_html}
              <div class="tweets-grid">
                {''.join(tweets_html)}
              </div>
              {bonus_html}
              {substack_html}
              <div class="footer-meta">
                <strong>Sources:</strong> {sources_links or "N/A"}<br/>
                <strong>Editorial notes:</strong> {html.escape(draft.editorial_notes or "None")}
              </div>
            </article>
            """
        )

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>Personal Monetizer — Daily Drafts ({html.escape(run_date)})</title>
  <style>
    body {{
      margin: 0; padding: 32px; background: #0B1120; color: #F8FAFC;
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
    }}
    .container {{ max-width: 1080px; margin: 0 auto; }}
    header {{ margin-bottom: 28px; border-bottom: 1px solid #1E293B; padding-bottom: 16px; }}
    h1 {{ margin: 0 0 6px 0; font-size: 28px; }}
    .subtitle {{ color: #94A3B8; margin: 0; }}
    .draft-card {{
      background: #111827; border: 1px solid #1E293B; border-radius: 16px;
      padding: 24px; margin-bottom: 28px;
    }}
    .pill {{
      display: inline-block; font-size: 11px; font-weight: 700; text-transform: uppercase;
      letter-spacing: 0.08em; padding: 4px 10px; border-radius: 999px;
      background: rgba(56,189,248,0.16); color: #38BDF8; margin-right: 6px;
    }}
    .pill.secondary {{ background: rgba(52,211,153,0.16); color: #34D399; }}
    .angle {{ color: #94A3B8; margin-top: 6px; }}
    .visual-box {{ margin: 18px 0; border-radius: 12px; overflow: hidden; border: 1px solid #1E293B; }}
    .visual-box img {{ width: 100%; display: block; }}
    .tweet-card, .paid-section {{
      background: #0F172A; border: 1px solid #1E293B; border-radius: 12px;
      padding: 14px 16px; margin-bottom: 12px;
    }}
    .paid-section {{ border-left: 3px solid #FBBF24; margin-top: 16px; }}
    .tweet-meta {{
      display: flex; justify-content: space-between; align-items: center;
      font-size: 12px; color: #94A3B8; margin-bottom: 8px; gap: 12px;
    }}
    .char-badge {{ color: #34D399; font-weight: 600; margin-left: auto; }}
    .char-badge.over {{ color: #F87171; }}
    .copy-btn {{
      background: #1E293B; color: #F8FAFC; border: 1px solid #334155;
      border-radius: 6px; padding: 4px 10px; cursor: pointer; font-size: 12px;
    }}
    .copy-btn:hover {{ background: #38BDF8; color: #0B1120; }}
    .tweet-body {{
      margin: 0; white-space: pre-wrap; font-family: inherit;
      font-size: 15px; line-height: 1.5; color: #F1F5F9;
    }}
    .footer-meta {{ font-size: 13px; color: #94A3B8; margin-top: 16px; line-height: 1.6; }}
    .qa-box {{ margin: 14px 0; display: flex; flex-direction: column; gap: 8px; }}
    .qa-pill {{
      background: rgba(56,189,248,0.08); border: 1px solid rgba(56,189,248,0.22);
      border-radius: 10px; padding: 10px 14px; font-size: 13px; color: #E2E8F0;
    }}
    a {{ color: #38BDF8; text-decoration: none; }}
  </style>
</head>
<body>
  <div class="container">
    <header>
      <h1>Personal Monetizer &middot; Daily Review Queue</h1>
      <p class="subtitle">Run date: {html.escape(run_date)} &middot; {len(drafts)} draft(s) ready for quick human validation</p>
    </header>
    {''.join(cards_html)}
  </div>
  <script>
    function copyText(btn) {{
      const pre = btn.closest('.tweet-card, .paid-section').querySelector('pre');
      navigator.clipboard.writeText(pre.innerText).then(() => {{
        const prev = btn.innerText;
        btn.innerText = 'Copied!';
        setTimeout(() => btn.innerText = prev, 1400);
      }});
    }}
  </script>
</body>
</html>
"""


def export_drafts(
    drafts: List[GeneratedDraft],
    drafts_root: str | Path = "data/drafts",
    run_date: str | None = None,
) -> Tuple[Path, List[Path]]:
    """Save generated drafts as JSON, Markdown, HTML visuals, and an interactive dashboard.

    Args:
        drafts: List of ``GeneratedDraft`` objects (ideally with rendered PNGs).
        drafts_root: Base directory for daily draft folders.
        run_date: Optional ``YYYY-MM-DD`` folder name (defaults to UTC today).

    Returns:
        Tuple of ``(day_dir_path, list_of_exported_json_paths)``.
    """
    date_slug = run_date or datetime.now(timezone.utc).strftime("%Y-%m-%d")
    day_dir = Path(drafts_root) / date_slug
    day_dir.mkdir(parents=True, exist_ok=True)

    json_paths: List[Path] = []
    for draft in drafts:
        if draft.visual:
            html_path = day_dir / f"{draft.draft_id}.html"
            html_path.write_text(draft.visual.full_html, encoding="utf-8")
            draft.visual.html_path = str(html_path)

        json_path = day_dir / f"{draft.draft_id}.json"
        json_path.write_text(draft.model_dump_json(indent=2), encoding="utf-8")
        json_paths.append(json_path)

        md_path = day_dir / f"{draft.draft_id}.md"
        md_path.write_text(format_draft_markdown(draft), encoding="utf-8")

    dashboard_path = day_dir / "index.html"
    dashboard_path.write_text(_build_dashboard_html(drafts, date_slug), encoding="utf-8")

    logger.info("Exported %d draft(s) and review dashboard to %s", len(drafts), day_dir)
    return day_dir, json_paths


def format_github_step_summary(drafts: List[GeneratedDraft], day_dir: Path) -> str:
    """Format a concise Markdown summary suitable for ``$GITHUB_STEP_SUMMARY``."""
    lines = [
        f"## Daily Content Drafts ({day_dir.name})",
        "",
        f"Generated **{len(drafts)}** publish-ready draft(s). Download the workflow artifact to access PNG charts and `index.html`.",
        "",
    ]
    for idx, draft in enumerate(drafts, start=1):
        lines.append(f"### {idx}. {draft.topic_title} (`{draft.format_type}` | `{draft.monetization_stage}`)")
        lines.append("")
        lines.append(f"> {draft.hook.replace(chr(10), ' ')}")
        lines.append("")
        lines.append(f"- Tweets: **{len(draft.tweets)}**")
        if draft.fact_check:
            lines.append(f"- Fact-Check: **`{draft.fact_check.status}`** ({draft.fact_check.summary})")
        if draft.critic_review:
            cr = draft.critic_review
            lines.append(
                f"- Creator Critic: **`{cr.verdict}` ({cr.overall_score}/10)** — "
                f"Human {cr.human_voice_score} | Visual {cr.scroll_stop_visual_score} | Engage {cr.engagement_potential_score}"
            )
        if draft.subscriber_only_bonus:
            lines.append("- Includes **X Subscriber-Only Bonus**")
        if draft.substack_article_markdown:
            lines.append("- Includes **Substack Paid Article Draft**")
        if draft.source_urls:
            lines.append(f"- Sources: {', '.join(draft.source_urls)}")
        lines.append("")
    return "\n".join(lines)
