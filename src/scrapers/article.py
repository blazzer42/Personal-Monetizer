"""Fetch the text and the publication date of a web article (feeds often give one sentence only)."""

from __future__ import annotations

import ipaddress
import re
import socket
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Optional
from urllib.parse import urljoin, urlparse

import requests
from bs4 import BeautifulSoup

from src.scrapers.substack import DEFAULT_HEADERS
from src.utils.logger import get_logger

logger = get_logger(__name__)

MAX_BYTES = 2_500_000
MAX_REDIRECTS = 5
_JSONLD_DATE_RE = re.compile(r'"datePublished"\s*:\s*"([^"]{10,40})"')
_DATE_META = (
    {"property": "article:published_time"},
    {"itemprop": "datePublished"},
    {"name": "date"},
    {"name": "parsely-pub-date"},
    {"name": "citation_publication_date"},
)


@dataclass
class Article:
    """Readable content of one page."""

    url: str
    title: str
    text: str
    published_at: Optional[datetime] = None


def _is_public_url(url: str) -> bool:
    """URLs come from feeds and models: never let one reach a private address."""
    parsed = urlparse(url)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        return False
    try:
        infos = socket.getaddrinfo(parsed.hostname, None)
    except OSError:
        return False
    return all(ipaddress.ip_address(info[4][0].split("%")[0]).is_global for info in infos)


def parse_date(raw: Optional[str]) -> Optional[datetime]:
    """Parse an ISO-like date, or return ``None``."""
    text = (raw or "").strip().replace("/", "-").replace("Z", "+00:00")
    for candidate in (text, text[:10]):
        try:
            parsed = datetime.fromisoformat(candidate)
        except ValueError:
            continue
        return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)
    return None


def parse_article(html: str, url: str) -> Article:
    """Extract title, paragraphs and publication date from an HTML page."""
    soup = BeautifulSoup(html, "html.parser")
    published = None
    for attrs in _DATE_META:
        tag = soup.find("meta", attrs=attrs)
        published = parse_date(str(tag.get("content") or "")) if tag else None
        if published:
            break
    if not published:
        match = _JSONLD_DATE_RE.search(html)
        published = parse_date(match.group(1)) if match else None

    title = soup.title.get_text(strip=True) if soup.title else ""
    for tag in soup(["script", "style", "nav", "footer", "aside", "form"]):
        tag.decompose()
    root = soup.find("article") or soup.find("main") or soup
    blocks = [" ".join(t.get_text(" ", strip=True).split()) for t in root.find_all(["p", "li", "td"])]
    text = "\n".join(dict.fromkeys(b for b in blocks if len(b) >= 40))
    return Article(url=url, title=title[:200], text=text[:20_000], published_at=published)


def fetch_article(url: str, timeout: float = 8.0) -> Optional[Article]:
    """Download one article. Returns ``None`` when it is blocked, paywalled or not HTML."""
    current = url
    try:
        for _ in range(MAX_REDIRECTS + 1):
            if not _is_public_url(current):
                return None
            with requests.get(
                current, headers=DEFAULT_HEADERS, timeout=timeout, stream=True, allow_redirects=False
            ) as resp:
                if resp.is_redirect:
                    current = urljoin(current, resp.headers["Location"])
                    continue
                if resp.status_code != 200 or "html" not in resp.headers.get("Content-Type", "").lower():
                    return None
                raw = b""
                for chunk in resp.iter_content(65_536):
                    raw += chunk
                    if len(raw) > MAX_BYTES:
                        break
                encoding = resp.encoding if "charset" in resp.headers.get("Content-Type", "").lower() else "utf-8"
            return parse_article(raw.decode(encoding or "utf-8", errors="replace"), current)
    except (requests.RequestException, LookupError) as exc:
        logger.info("Could not read article %s: %s", url, str(exc)[:120])
    return None
