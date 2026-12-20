"""File-based storage. The git repo is the database: every change is reviewable and revertible.

Layout:
  content/signals/YYYY-MM-DD.json      raw signals of the day
  content/ideas/YYYY-MM-DD.json        curated ideas of the day
  content/drafts/<id>/draft.json       draft metadata + text
  content/drafts/<id>/draft.md         human-editable text (wins over draft.json when edited)
  content/drafts/<id>/*.png            rendered charts
  content/analytics/spend.json         API spend log
"""
from __future__ import annotations

import json
import re
from datetime import date, datetime
from pathlib import Path

from .config import CONTENT_DIR
from .models import Draft, Idea, Signal

POST_SEPARATOR = "==="


def _write_json(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False, default=str) + "\n", encoding="utf-8")


def _read_json(path: Path, default):
    if not path.exists():
        return default
    return json.loads(path.read_text(encoding="utf-8"))


# ---- signals & ideas -------------------------------------------------------

def save_signals(day: date, signals: list[Signal], root: Path = CONTENT_DIR) -> Path:
    path = root / "signals" / f"{day.isoformat()}.json"
    existing = {s["id"]: s for s in _read_json(path, [])}
    for s in signals:
        existing[s.id] = s.model_dump(mode="json")
    _write_json(path, list(existing.values()))
    return path


def load_signals(day: date, root: Path = CONTENT_DIR) -> list[Signal]:
    return [Signal(**s) for s in _read_json(root / "signals" / f"{day.isoformat()}.json", [])]


def save_ideas(day: date, ideas: list[Idea], root: Path = CONTENT_DIR) -> Path:
    path = root / "ideas" / f"{day.isoformat()}.json"
    existing = {i["id"]: i for i in _read_json(path, [])}
    for i in ideas:
        existing[i.id] = i.model_dump(mode="json")
    ranked = sorted(existing.values(), key=lambda i: -i["score"])
    _write_json(path, ranked)
    return path


def load_ideas(day: date, root: Path = CONTENT_DIR) -> list[Idea]:
    return [Idea(**i) for i in _read_json(root / "ideas" / f"{day.isoformat()}.json", [])]


def latest_ideas_day(root: Path = CONTENT_DIR) -> date | None:
    files = sorted((root / "ideas").glob("*.json"))
    return date.fromisoformat(files[-1].stem) if files else None


# ---- drafts ----------------------------------------------------------------

def draft_dir(draft_id: str, root: Path = CONTENT_DIR) -> Path:
    return root / "drafts" / draft_id


def render_draft_md(d: Draft) -> str:
    """Human-editable view. Edit the text between the markers in the PR; it is read back on publish."""
    lines = [
        f"# {d.title}",
        "",
        f"<!-- kind: {d.kind} | paid: {str(d.paid).lower()} | id: {d.id} -->",
        "<!-- Edit the posts below. Separate thread posts with a line containing only === -->",
        "",
        "## Posts",
        "",
        f"\n{POST_SEPARATOR}\n".join(p.strip() for p in d.posts),
        "",
    ]
    if d.kind == "article":
        lines += ["## Article", "", d.article_md.strip(), ""]
    return "\n".join(lines)


def parse_draft_md(text: str) -> tuple[list[str], str | None]:
    """Returns (posts, article_md or None) from a possibly edited draft.md."""
    m = re.search(r"^## Posts\s*\n(.*?)(?=^## Article\s*$|\Z)", text, flags=re.S | re.M)
    posts: list[str] = []
    if m:
        chunks = re.split(rf"^\s*{re.escape(POST_SEPARATOR)}\s*$", m.group(1), flags=re.M)
        posts = [c.strip() for c in chunks if c.strip()]
    a = re.search(r"^## Article\s*\n(.*)\Z", text, flags=re.S | re.M)
    return posts, (a.group(1).strip() if a else None)


def save_draft(d: Draft, root: Path = CONTENT_DIR) -> Path:
    folder = draft_dir(d.id, root)
    _write_json(folder / "draft.json", d.model_dump(mode="json"))
    (folder / "draft.md").write_text(render_draft_md(d), encoding="utf-8")
    return folder


def load_draft(draft_id: str, root: Path = CONTENT_DIR, apply_md_edits: bool = True) -> Draft:
    folder = draft_dir(draft_id, root)
    d = Draft(**_read_json(folder / "draft.json", {}))
    md = folder / "draft.md"
    if apply_md_edits and md.exists():
        posts, article = parse_draft_md(md.read_text(encoding="utf-8"))
        if posts:
            d.posts = posts
        if article is not None and d.kind == "article":
            d.article_md = article
    return d


def list_drafts(root: Path = CONTENT_DIR) -> list[Draft]:
    out = []
    for f in sorted((root / "drafts").glob("*/draft.json")):
        try:
            out.append(load_draft(f.parent.name, root))
        except Exception as exc:  # a malformed hand edit must not break the whole run
            print(f"[store] skipping {f}: {exc}")
    return out


def recent_titles(days: int = 30, root: Path = CONTENT_DIR) -> list[str]:
    cutoff = datetime.now().astimezone().timestamp() - days * 86400
    titles = []
    for d in list_drafts(root):
        if d.created_at.timestamp() >= cutoff:
            titles.append(d.title)
    return titles
