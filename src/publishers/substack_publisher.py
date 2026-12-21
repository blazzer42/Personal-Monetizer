"""Substack draft publisher converting Markdown + Chart PNG into native Substack drafts.

Uses the account's Substack publication URL (``https://<pub>.substack.com``) and persisted
``substack.sid`` session cookie (stored securely in the local gitignored vault or env var).
Creates a clean draft in the publication's Substack Dashboard with native ``paywall`` block
support so the creator can review or publish live in one click.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Dict, List, Optional

import requests

from src.processors.models import GeneratedDraft
from src.utils.logger import get_logger

logger = get_logger(__name__)

_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
    ),
    "Accept": "application/json",
}


def normalize_publication_url(raw_url: str) -> str:
    """Normalize a Substack URL to ``https://<pub>.substack.com`` without trailing slash."""
    url = raw_url.strip().rstrip("/")
    if not url:
        return ""
    if not url.startswith(("http://", "https://")):
        url = f"https://{url}"
    return url


def _parse_inline_marks(text: str) -> List[Dict[str, Any]]:
    """Convert basic Markdown ``**bold**`` and ``*italic*`` spans into ProseMirror text nodes."""
    nodes: List[Dict[str, Any]] = []
    pattern = re.compile(r"(\*\*[^*]+\*\*|\*[^*]+\*)")
    pos = 0
    for m in pattern.finditer(text):
        if m.start() > pos:
            nodes.append({"type": "text", "text": text[pos : m.start()]})
        token = m.group(0)
        if token.startswith("**") and token.endswith("**"):
            nodes.append({"type": "text", "text": token[2:-2], "marks": [{"type": "strong"}]})
        else:
            nodes.append({"type": "text", "text": token[1:-1], "marks": [{"type": "em"}]})
        pos = m.end()
    if pos < len(text):
        nodes.append({"type": "text", "text": text[pos:]})
    return nodes or [{"type": "text", "text": text}]


def markdown_to_substack_prosemirror(
    markdown_text: str,
    image_url: Optional[str] = None,
) -> tuple[str, str, Dict[str, Any]]:
    """Convert Markdown essay into ``(title, subtitle, prosemirror_doc)`` for Substack API."""
    lines = markdown_text.strip().splitlines()
    title = ""
    subtitle = ""
    blocks: List[Dict[str, Any]] = []
    bullet_buffer: List[Dict[str, Any]] = []
    image_inserted = False

    def flush_bullets() -> None:
        nonlocal bullet_buffer
        if bullet_buffer:
            blocks.append({"type": "bullet_list", "content": bullet_buffer})
            bullet_buffer = []

    def make_image_node(src: str) -> Dict[str, Any]:
        return {
            "type": "captionedImage",
            "content": [
                {
                    "type": "image2",
                    "attrs": {
                        "src": src,
                        "fullscreen": False,
                        "imageSize": "normal",
                        "resizeWidth": 728,
                    },
                }
            ],
        }

    for raw_line in lines:
        line = raw_line.strip()
        if not line:
            flush_bullets()
            continue

        if line.startswith("# ") and not title:
            title = line[2:].strip()
            continue

        if not subtitle and not blocks and line.startswith("*") and line.endswith("*") and not line.startswith("**"):
            subtitle = line.strip("*").strip()
            continue

        if "<!-- PAYWALL -->" in line or "[PAID SUBSCRIBERS ONLY]" in line.upper():
            flush_bullets()
            blocks.append({"type": "paywall"})
            continue

        if line == "---":
            flush_bullets()
            blocks.append({"type": "horizontal_rule"})
            continue

        if line.startswith("### "):
            flush_bullets()
            blocks.append({"type": "heading", "attrs": {"level": 3}, "content": _parse_inline_marks(line[4:].strip())})
            continue

        if line.startswith("## "):
            flush_bullets()
            if image_url and not image_inserted:
                blocks.append(make_image_node(image_url))
                image_inserted = True
            blocks.append({"type": "heading", "attrs": {"level": 2}, "content": _parse_inline_marks(line[3:].strip())})
            continue

        if line.startswith(("- ", "* ")):
            bullet_buffer.append(
                {
                    "type": "list_item",
                    "content": [{"type": "paragraph", "content": _parse_inline_marks(line[2:].strip())}],
                }
            )
            continue

        flush_bullets()
        if line.startswith("[Chart:") and image_url and not image_inserted:
            blocks.append(make_image_node(image_url))
            image_inserted = True
            continue

        blocks.append({"type": "paragraph", "content": _parse_inline_marks(line)})

    flush_bullets()
    if image_url and not image_inserted:
        blocks.insert(min(1, len(blocks)), make_image_node(image_url))

    if not blocks:
        blocks.append({"type": "paragraph", "content": [{"type": "text", "text": markdown_text}]})

    return title, subtitle, {"type": "doc", "content": blocks}


def _upload_image_to_substack(
    pub_url: str,
    sid_cookie: str,
    png_path: Path,
) -> Optional[str]:
    """Best-effort PNG upload to Substack's image endpoint returning hosted CDN URL."""
    if not png_path.exists():
        return None
    try:
        resp = requests.post(
            f"{pub_url}/api/v1/image",
            headers=_HEADERS,
            cookies={"substack.sid": sid_cookie},
            files={"image": (png_path.name, png_path.read_bytes(), "image/png")},
            timeout=25,
        )
        if 200 <= resp.status_code < 300:
            return str(resp.json().get("url") or "")
        logger.warning("Substack image upload returned %s: %s", resp.status_code, resp.text[:160])
    except Exception as exc:
        logger.warning("Substack image upload failed: %s", exc)
    return None


def verify_substack_connection(publication_url: str, sid_cookie: str) -> Dict[str, Any]:
    """Verify Substack publication URL + ``substack.sid`` session cookie."""
    pub_url = normalize_publication_url(publication_url)
    if not pub_url or not sid_cookie.strip():
        raise ValueError("URL Substack et cookie substack.sid requis.")

    resp = requests.get(
        f"{pub_url}/api/v1/drafts?limit=1",
        headers=_HEADERS,
        cookies={"substack.sid": sid_cookie.strip()},
        timeout=15,
    )
    if not (200 <= resp.status_code < 300):
        raise RuntimeError(
            f"Connexion Substack refusée ({resp.status_code}) — vérifiez votre URL et votre cookie substack.sid."
        )
    return {"connected": True, "publication_url": pub_url}


def publish_draft_to_substack(
    draft: GeneratedDraft,
    publication_url: str,
    sid_cookie: str,
    audience: str = "everyone",
) -> Dict[str, str]:
    """Create a rich formatted draft (with chart image + paywall) inside Substack Dashboard."""
    pub_url = normalize_publication_url(publication_url)
    cookie = sid_cookie.strip()
    if not pub_url or not cookie:
        raise ValueError("URL Substack et cookie substack.sid requis pour créer un brouillon Substack.")

    raw_md = (
        draft.substack_article_markdown
        or draft.x_article_markdown
        or f"# {draft.topic_title}\n\n*{draft.angle}*\n\n" + "\n\n".join(draft.tweets)
    )

    uploaded_img_url: Optional[str] = None
    if draft.visual and draft.visual.png_path:
        uploaded_img_url = _upload_image_to_substack(pub_url, cookie, Path(draft.visual.png_path))

    parsed_title, parsed_subtitle, doc = markdown_to_substack_prosemirror(
        raw_md,
        image_url=uploaded_img_url,
    )
    final_title = parsed_title or draft.topic_title
    final_subtitle = parsed_subtitle or draft.angle[:140]

    payload = {
        "draft_title": final_title,
        "draft_subtitle": final_subtitle,
        "draft_body": json.dumps(doc),
        "draft_bylines": [],
        "audience": audience,
        "type": "newsletter",
    }

    resp = requests.post(
        f"{pub_url}/api/v1/drafts",
        headers={**_HEADERS, "Content-Type": "application/json"},
        cookies={"substack.sid": cookie},
        json=payload,
        timeout=25,
    )
    if not (200 <= resp.status_code < 300):
        raise RuntimeError(
            f"Création du brouillon Substack échouée ({resp.status_code}): {resp.text[:240]}"
        )

    data = resp.json()
    draft_id = str(data.get("id", ""))
    edit_url = f"{pub_url}/publish/post/{draft_id}" if draft_id else f"{pub_url}/publish/posts"
    logger.info("Created Substack draft '%s' -> %s", final_title, edit_url)
    return {"draft_id": draft_id, "edit_url": edit_url, "title": final_title}
