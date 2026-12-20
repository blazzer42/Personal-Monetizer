"""Newsletter publishing.

- ghost: Ghost Admin API (native paid memberships via Stripe, full posting API). Recommended.
- markdown_export: writes a ready-to-paste file for Substack/Beehiiv, which do not offer
  a general posting API on standard plans.
"""
from __future__ import annotations

import time
from pathlib import Path

import httpx
import jwt
import markdown as md

from ..config import env, get_config
from ..models import Draft


def _ghost_token(admin_key: str) -> str:
    kid, secret = admin_key.split(":")
    iat = int(time.time())
    return jwt.encode({"iat": iat, "exp": iat + 300, "aud": "/admin/"}, bytes.fromhex(secret),
                      algorithm="HS256", headers={"kid": kid})


def _ghost_upload(client: httpx.Client, base: str, path: Path) -> str:
    with path.open("rb") as fh:
        r = client.post(f"{base}/ghost/api/admin/images/upload/", files={"file": (path.name, fh, "image/png")},
                        data={"purpose": "image"})
    r.raise_for_status()
    return r.json()["images"][0]["url"]


def _ghost(d: Draft, folder: Path) -> str:
    base = (env("GHOST_URL") or "").rstrip("/")
    key = env("GHOST_ADMIN_API_KEY")
    if not base or not key:
        raise RuntimeError("GHOST_URL and GHOST_ADMIN_API_KEY must be set")
    headers = {"Authorization": f"Ghost {_ghost_token(key)}", "Accept-Version": "v5.0"}
    with httpx.Client(timeout=60, headers=headers) as client:
        body_md = d.article_md
        feature = None
        for c in d.charts:
            if c.file and (folder / c.file).exists():
                url = _ghost_upload(client, base, folder / c.file)
                feature = feature or url
                body_md = body_md.replace(f"({c.file})", f"({url})")
        sources = "\n".join(f"- [{s.title}]({s.url})" + (f" ({s.author})" if s.author else "") for s in d.sources)
        if sources:
            body_md += f"\n\n## Sources\n{sources}\n"
        post = {
            "title": d.title,
            "html": md.markdown(body_md, extensions=["tables"]),
            "status": "published",
            "visibility": "paid" if d.paid else "public",
            "feature_image": feature,
        }
        newsletter = env("GHOST_NEWSLETTER_SLUG")
        params = {"source": "html"}
        if newsletter:
            params["newsletter"] = newsletter   # also emails it to subscribers
        r = client.post(f"{base}/ghost/api/admin/posts/", params=params, json={"posts": [post]})
        r.raise_for_status()
        return r.json()["posts"][0]["url"]


def _export(d: Draft, folder: Path) -> str:
    out = folder / "newsletter.md"
    sources = "\n".join(f"- [{s.title}]({s.url})" for s in d.sources)
    out.write_text(f"# {d.title}\n\n{d.article_md}\n\n## Sources\n{sources}\n", encoding="utf-8")
    return str(out)


def publish(d: Draft, folder: Path) -> str:
    platform = get_config().brand.get("newsletter", {}).get("platform", "markdown_export")
    return _ghost(d, folder) if platform == "ghost" else _export(d, folder)
