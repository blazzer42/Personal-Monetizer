"""Checks the account form sent by the phone. Everything in it is untrusted text."""

from __future__ import annotations

import re
from typing import Any, Dict, List
from urllib.parse import urlparse

from src.utils.accounts import FLAGSHIP_ACCOUNT_ID, AccountProfile, AccountRegistry

ACCOUNT_ID_RE = re.compile(r"^[a-z0-9_]{3,40}$")
HANDLE_RE = re.compile(r"^@?([A-Za-z0-9_]{1,15})$")
SUBREDDIT_RE = re.compile(r"^(?:/?r/)?([A-Za-z0-9_]{2,21})$")
COLOR_RE = re.compile(r"^#[0-9A-Fa-f]{6}$")
FIELDS = {"account_id", "name", "handle", "niche", "tone", "keywords", "feeds", "subreddits", "accent_color", "substack_url", "content_mode"}
MAX_ITEMS = 12


def _text(form: Dict[str, Any], key: str, limit: int, required: bool = False) -> str:
    value = form.get(key) or ""
    if not isinstance(value, str):
        raise ValueError(f"{key} must be a text.")
    value = " ".join(value.split())
    if len(value) > limit or (required and not value):
        raise ValueError(f"{key} must hold 1 to {limit} characters.")
    return value


def _items(form: Dict[str, Any], key: str) -> List[str]:
    raw = form.get(key) or []
    if not isinstance(raw, list) or len(raw) > MAX_ITEMS or not all(isinstance(v, str) and len(v) <= 300 for v in raw):
        raise ValueError(f"{key} must be a list of at most {MAX_ITEMS} texts.")
    return list(dict.fromkeys(v.strip() for v in raw if v.strip()))


def _https(url: str) -> str:
    parsed = urlparse(url)
    if parsed.scheme != "https" or not parsed.hostname or "." not in parsed.hostname or parsed.username or re.search(r"\s", url):
        raise ValueError(f"Not a public https address: {url!r}")
    return url


def _feed(url: str) -> Dict[str, Any]:
    """A Substack home page is enough: its feed is always at /feed."""
    host = str(urlparse(_https(url)).hostname)
    if host.endswith(".substack.com"):
        url = f"https://{host}/feed"
    return {"name": host.removeprefix("www."), "url": url, "category": "account"}


def _match(pattern: re.Pattern[str], value: str, what: str) -> str:
    found = pattern.match(value)
    if not found:
        raise ValueError(f"Invalid {what}: {value!r}")
    return found.group(1)


def apply_account_form(registry: AccountRegistry, form: Dict[str, Any]) -> AccountProfile:
    """Create the account, or update it and keep what the form does not show."""
    unknown = set(form) - FIELDS
    if unknown:
        raise ValueError(f"Unknown account fields: {sorted(unknown)}")
    account_id = str(form.get("account_id") or "")
    if not ACCOUNT_ID_RE.match(account_id) or account_id == FLAGSHIP_ACCOUNT_ID:
        raise ValueError("Invalid account id.")
    existing = next((a for a in registry.list_accounts() if a.account_id == account_id), None)
    base = existing or AccountProfile(account_id=account_id, name="-", disclaimer="")

    niche = _text(form, "niche", 160, required=True)
    handle = _text(form, "handle", 16)
    color = _text(form, "accent_color", 7, required=True)
    if not COLOR_RE.match(color):
        raise ValueError("Invalid accent_color.")
    keywords = _items(form, "keywords")
    mode = form.get("content_mode") or base.content_mode
    if mode not in ("news", "stories"):
        raise ValueError("Invalid content_mode.")
    if not keywords and mode == "news":
        raise ValueError("At least one keyword is needed to search for ideas.")
    same_theme = existing is not None and niche == base.niche
    substack = _text(form, "substack_url", 200)
    account = base.model_copy(
        update={
            "name": _text(form, "name", 50, required=True),
            "handle": "@" + _match(HANDLE_RE, handle, "X handle") if handle else "",
            "niche": niche,
            "tone": _text(form, "tone", 300),
            # Written for the previous theme, they would keep pulling the ideas towards it.
            "editorial_pillars": base.editorial_pillars if same_theme else [],
            "content_mode": mode,
            "accent_color": color.upper(),
            "sources": base.sources.model_copy(
                update={
                    "hackernews_queries": keywords,
                    "last30days_queries": keywords,
                    "wikipedia_pages": base.sources.wikipedia_pages if same_theme else [],
                    "substacks": [_feed(u) for u in _items(form, "feeds")],
                    "subreddits": [
                        {"name": _match(SUBREDDIT_RE, s, "subreddit"), "limit": 10, "category": "account"}
                        for s in _items(form, "subreddits")
                    ],
                }
            ),
            "credentials": base.credentials.model_copy(
                update={"substack_publication_url": _https(substack).rstrip("/") if substack else ""}
            ),
        }
    )
    registry.save_profile(account)
    return account
