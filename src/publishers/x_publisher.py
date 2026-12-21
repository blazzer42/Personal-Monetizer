"""Optional X (Twitter) API v2 publisher for approved drafts.

Uses standard-library OAuth 1.0a HMAC-SHA1 signing so no extra SDK dependency is needed.
By default, publishing is gated behind ``HUMAN_VALIDATION_REQUIRED=false`` or explicit
CLI invocation via ``python -m src.main --publish-draft <path.json>``.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import secrets
import time
import urllib.parse
from pathlib import Path
from typing import Dict, List, Optional

import requests

from src.processors.models import GeneratedDraft
from src.utils.config import Settings
from src.utils.logger import get_logger

logger = get_logger(__name__)

X_TWEETS_ENDPOINT = "https://api.x.com/2/tweets"
X_USERS_ME_ENDPOINT = "https://api.x.com/2/users/me"
X_MEDIA_UPLOAD_ENDPOINT = "https://upload.twitter.com/1.1/media/upload.json"


def tweet_url_from_id(tweet_id: str, handle: str = "") -> str:
    """Return a clickable X status URL for a published tweet ID."""
    clean_handle = handle.strip().lstrip("@")
    if clean_handle:
        return f"https://x.com/{clean_handle}/status/{tweet_id}"
    return f"https://x.com/i/web/status/{tweet_id}"


def verify_x_credentials(settings: Settings) -> Dict[str, str]:
    """Verify OAuth 1.0a X API credentials by calling ``GET /2/users/me``."""
    required = [
        settings.x_api_key,
        settings.x_api_secret,
        settings.x_access_token,
        settings.x_access_token_secret,
    ]
    if not all(required):
        raise ValueError(
            "Clés X incomplètes (API Key, API Secret, Access Token et Access Token Secret requis)."
        )

    auth_header = build_oauth1_header(
        method="GET",
        url=X_USERS_ME_ENDPOINT,
        api_key=settings.x_api_key or "",
        api_secret=settings.x_api_secret or "",
        access_token=settings.x_access_token or "",
        access_token_secret=settings.x_access_token_secret or "",
    )
    response = requests.get(
        X_USERS_ME_ENDPOINT,
        headers={"Authorization": auth_header},
        timeout=15,
    )
    if not (200 <= response.status_code < 300):
        raise RuntimeError(
            f"Échec d'authentification X ({response.status_code}): {response.text[:220]}"
        )
    data = response.json().get("data", {})
    return {
        "id": str(data.get("id", "")),
        "username": str(data.get("username", "")),
        "name": str(data.get("name", "")),
    }


def _percent_encode(value: str) -> str:
    """RFC 3986 percent-encoding required by OAuth 1.0a."""
    return urllib.parse.quote(str(value), safe="~")


def build_oauth1_header(
    method: str,
    url: str,
    api_key: str,
    api_secret: str,
    access_token: str,
    access_token_secret: str,
    extra_params: Optional[Dict[str, str]] = None,
) -> str:
    """Build an OAuth 1.0a ``Authorization`` header for X API requests."""
    oauth_params: Dict[str, str] = {
        "oauth_consumer_key": api_key,
        "oauth_nonce": secrets.token_hex(16),
        "oauth_signature_method": "HMAC-SHA1",
        "oauth_timestamp": str(int(time.time())),
        "oauth_token": access_token,
        "oauth_version": "1.0",
    }

    sig_params = dict(oauth_params)
    if extra_params:
        sig_params.update(extra_params)

    sorted_items = sorted(
        (_percent_encode(k), _percent_encode(v)) for k, v in sig_params.items()
    )
    param_string = "&".join(f"{k}={v}" for k, v in sorted_items)
    base_string = "&".join(
        [method.upper(), _percent_encode(url), _percent_encode(param_string)]
    )
    signing_key = f"{_percent_encode(api_secret)}&{_percent_encode(access_token_secret)}"
    digest = hmac.new(
        signing_key.encode("utf-8"),
        base_string.encode("utf-8"),
        hashlib.sha1,
    ).digest()
    oauth_params["oauth_signature"] = base64.b64encode(digest).decode("utf-8")

    header_parts = [
        f'{_percent_encode(k)}="{_percent_encode(v)}"'
        for k, v in sorted(oauth_params.items())
    ]
    return "OAuth " + ", ".join(header_parts)


def _upload_media_png(png_path: Path, settings: Settings) -> Optional[str]:
    """Upload a PNG visual to X and return its ``media_id_string``."""
    if not png_path.exists():
        logger.warning("Visual PNG not found at %s; posting without media.", png_path)
        return None

    auth_header = build_oauth1_header(
        method="POST",
        url=X_MEDIA_UPLOAD_ENDPOINT,
        api_key=settings.x_api_key or "",
        api_secret=settings.x_api_secret or "",
        access_token=settings.x_access_token or "",
        access_token_secret=settings.x_access_token_secret or "",
    )
    with png_path.open("rb") as img_file:
        response = requests.post(
            X_MEDIA_UPLOAD_ENDPOINT,
            headers={"Authorization": auth_header},
            files={"media": (png_path.name, img_file, "image/png")},
            timeout=30,
        )

    if 200 <= response.status_code < 300:
        media_id = response.json().get("media_id_string")
        logger.info("Uploaded media %s -> media_id=%s", png_path.name, media_id)
        return media_id

    logger.warning(
        "X media upload failed (%s): %s", response.status_code, response.text[:200]
    )
    return None


def publish_draft_to_x(draft: GeneratedDraft, settings: Settings) -> List[str]:
    """Publish a single post or chained thread to X via API v2.

    Args:
        draft: Approved ``GeneratedDraft`` containing tweets and optional PNG visual.
        settings: Settings containing X OAuth 1.0a credentials.

    Returns:
        List of created Tweet IDs.

    Raises:
        ValueError: If required X API credentials are missing.
    """
    required = [
        settings.x_api_key,
        settings.x_api_secret,
        settings.x_access_token,
        settings.x_access_token_secret,
    ]
    if not all(required):
        raise ValueError(
            "Missing X API credentials (X_API_KEY, X_API_SECRET, "
            "X_ACCESS_TOKEN, X_ACCESS_TOKEN_SECRET)."
        )

    media_id: Optional[str] = None
    if draft.visual and draft.visual.png_path:
        media_id = _upload_media_png(Path(draft.visual.png_path), settings)

    posted_ids: List[str] = []
    previous_tweet_id: Optional[str] = None

    for idx, tweet_text in enumerate(draft.tweets):
        body: Dict[str, object] = {"text": tweet_text}
        if idx == 0 and media_id:
            body["media"] = {"media_ids": [media_id]}
        if previous_tweet_id:
            body["reply"] = {"in_reply_to_tweet_id": previous_tweet_id}

        auth_header = build_oauth1_header(
            method="POST",
            url=X_TWEETS_ENDPOINT,
            api_key=settings.x_api_key or "",
            api_secret=settings.x_api_secret or "",
            access_token=settings.x_access_token or "",
            access_token_secret=settings.x_access_token_secret or "",
        )
        response = requests.post(
            X_TWEETS_ENDPOINT,
            headers={
                "Authorization": auth_header,
                "Content-Type": "application/json",
            },
            json=body,
            timeout=20,
        )
        if not (200 <= response.status_code < 300):
            raise RuntimeError(
                f"X API tweet publish failed at tweet {idx + 1} "
                f"({response.status_code}): {response.text[:300]}"
            )

        tweet_id = response.json()["data"]["id"]
        posted_ids.append(tweet_id)
        previous_tweet_id = tweet_id
        logger.info("Published tweet %d/%d -> id=%s", idx + 1, len(draft.tweets), tweet_id)

    return posted_ids
