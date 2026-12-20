"""Posting to X with the v2 API, OAuth 1.0a user context (the account's own keys).

Costs (pay-per-use, Dec 2026): $0.015 per post, $0.20 if it contains a URL.
"""
from __future__ import annotations

import re
from pathlib import Path

from requests_oauthlib import OAuth1Session

from .. import spend
from ..config import env
from ..models import Draft

API = "https://api.x.com/2"


def _session() -> OAuth1Session:
    keys = [env(k) for k in ("X_API_KEY", "X_API_SECRET", "X_ACCESS_TOKEN", "X_ACCESS_TOKEN_SECRET")]
    if not all(keys):
        raise RuntimeError("X_API_KEY, X_API_SECRET, X_ACCESS_TOKEN and X_ACCESS_TOKEN_SECRET must be set")
    return OAuth1Session(keys[0], client_secret=keys[1], resource_owner_key=keys[2], resource_owner_secret=keys[3])


def upload_image(session: OAuth1Session, path: Path) -> str:
    with path.open("rb") as fh:
        resp = session.post(f"{API}/media/upload", files={"media": (path.name, fh, "image/png")},
                            data={"media_category": "tweet_image"}, timeout=60)
    if resp.status_code >= 400:
        raise RuntimeError(f"media upload failed {resp.status_code}: {resp.text[:300]}")
    return resp.json()["data"]["id"]


def create_post(session: OAuth1Session, text: str, reply_to: str | None = None, media_ids: list[str] | None = None) -> str:
    has_link = bool(re.search(r"https?://", text))
    cost = spend.X_PRICES["post_with_link" if has_link else "post"]
    spend.check("x_api", cost)
    body: dict = {"text": text}
    if reply_to:
        body["reply"] = {"in_reply_to_tweet_id": reply_to}
    if media_ids:
        body["media"] = {"media_ids": media_ids}
    resp = session.post(f"{API}/tweets", json=body, timeout=30)
    if resp.status_code >= 400:
        raise RuntimeError(f"post failed {resp.status_code}: {resp.text[:300]}")
    spend.record("x_api", cost)
    return resp.json()["data"]["id"]


def publish_thread(d: Draft, folder: Path) -> list[str]:
    session = _session()
    media_for_post: dict[int, list[str]] = {}
    for chart, idx in zip(d.charts, d.image_post_index or [0] * len(d.charts)):
        if chart.file and (folder / chart.file).exists():
            media_for_post.setdefault(idx, []).append(upload_image(session, folder / chart.file))
    ids: list[str] = []
    for i, text in enumerate(d.posts):
        ids.append(create_post(session, text, reply_to=ids[-1] if ids else None, media_ids=media_for_post.get(i)))
    return ids
