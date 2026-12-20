"""Builds the review PR description: every draft with its text, images, checks and sources."""
from __future__ import annotations

import os

from .models import Draft


def _img_url(path: str, branch: str) -> str:
    repo = os.environ.get("GITHUB_REPOSITORY", "")
    if not repo:
        return path
    return f"https://github.com/{repo}/blob/{branch}/{path}?raw=true"


def pr_body(drafts: list[Draft], branch: str, ingest_report: dict[str, str] | None = None) -> str:
    out = [
        "## Drafts to review",
        "",
        "**Merge = approve.** Every draft in this PR is then queued for the next free slot.",
        "- Edit text: change `draft.md` in this PR (keep the `===` lines between thread posts).",
        "- Drop one draft: delete its folder in this PR. Pause one: set `\"status\": \"hold\"` in its `draft.json`.",
        "- Reject everything: close the PR.",
        "",
    ]
    for d in drafts:
        tag = {"post": "Post", "thread": "Thread", "article": "Article + teaser"}[d.kind]
        paid = " · **PAID newsletter**" if d.paid else ""
        out += [f"---", f"### {tag}{paid}: {d.title}", f"`content/drafts/{d.id}/draft.md`", ""]
        for i, p in enumerate(d.posts):
            prefix = f"**{i + 1}/{len(d.posts)}** " if len(d.posts) > 1 else ""
            quoted = "\n".join(f"> {line}" if line else ">" for line in p.splitlines())
            out += [f"{prefix}({len(p)} chars)", quoted, ""]
            for chart, idx in zip(d.charts, d.image_post_index or []):
                if idx == i and chart.file:
                    out += [f"![{chart.title}]({_img_url(f'content/drafts/{d.id}/{chart.file}', branch)})", ""]
        if d.kind == "article":
            words = len(d.article_md.split())
            out += [f"<details><summary>Newsletter article ({words} words)</summary>", "", d.article_md, "", "</details>", ""]
        if d.checks:
            out += ["**Checks to look at:**"] + [f"- [ ] {c}" for c in d.checks] + [""]
        else:
            out += ["Checks: all clear.", ""]
        if d.sources:
            out += ["Sources: " + " · ".join(f"[{s.title or s.url}]({s.url})" for s in d.sources), ""]
        if d.research_notes:
            out += ["<details><summary>Research notes</summary>", "", d.research_notes, "", "</details>", ""]
    if ingest_report:
        out += ["---", "Ingest: " + " · ".join(f"{k}: {v}" for k, v in ingest_report.items())]
    body = "\n".join(out)
    return body[:64000]  # GitHub PR body limit is 65,536 chars
