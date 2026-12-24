"""Encrypts everything the public GitHub Pages site holds, with the code chosen by the owner.

GitHub Pages cannot ask for a password: whatever is published can be downloaded by anyone. So
the pages hold only ciphertext, and the phone app decrypts it once the code has been typed.

- key: PBKDF2-SHA256(code, random salt); the browser derives the same one (``vault.js``)
- ``state.enc``: ``SVT1`` | iterations (4 bytes) | salt (16) | nonce (12) | AES-256-GCM(gzip(state.json))
- ``f/<name>``: nonce (12) | AES-256-GCM(file), under a name that says nothing about the file
- ``index.enc``: the real path of each ``f/<name>``

The code comes from the ``STUDIO_CODE`` secret. ``STUDIO_CODE_PREVIOUS`` is only needed for the
first run after a change of code.
"""

from __future__ import annotations

import base64
import gzip
import hashlib
import hmac
import json
import os
import struct
import unicodedata
from pathlib import Path
from typing import List, NamedTuple, Optional

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from src.utils.config import DATA_DIR

MAGIC = b"SVT1"
HEADER = struct.Struct(">4sI16s")
ITERATIONS = 600_000
PAYLOAD_PREFIX = "enc:"
# Salt of the site being updated, kept for the duration of a run.
HEADER_FILE = DATA_DIR / "vault_header.bin"
# The only files published readable: the app itself. Anything else is encrypted, so a file added
# to the bundle later is protected without having to think about it.
PUBLIC_FILES = {
    ".nojekyll", "index.html", "app.css", "core.js", "vault.js", "app.js", "sw.js",
    "manifest.webmanifest", "icon-192.png", "icon-512.png",
}


class VaultError(RuntimeError):
    """The site cannot be opened or closed safely. Messages never contain the code."""


class Key(NamedTuple):
    value: bytes
    header: bytes


def normalize(code: str) -> str:
    return unicodedata.normalize("NFKC", code).strip()


def check_strength(code: str) -> None:
    """The encrypted files are public, so a short code could be guessed offline at leisure."""
    if len(code) < 12 or len(set(code)) < 6 or (code.isdigit() and len(code) < 20):
        raise VaultError(
            "STUDIO_CODE is too weak: use at least 12 characters that are not only digits, "
            "for example five random words."
        )


def codes_from_env() -> List[str]:
    """Current code first, then the previous one when the code is being changed."""
    current = normalize(os.getenv("STUDIO_CODE", ""))
    previous = normalize(os.getenv("STUDIO_CODE_PREVIOUS", ""))
    return [c for c in (current, previous) if c] if current else []


def new_header() -> bytes:
    return HEADER.pack(MAGIC, ITERATIONS, os.urandom(16))


def derive(code: str, header: bytes) -> Key:
    magic, iterations, salt = HEADER.unpack(header)
    if magic != MAGIC:
        raise VaultError("Unknown vault format.")
    return Key(hashlib.pbkdf2_hmac("sha256", normalize(code).encode("utf-8"), salt, iterations), header)


def _mac(key: Key, *parts: bytes) -> bytes:
    sub = hmac.digest(key.value, b"studio-names-and-nonces", "sha256")
    return hmac.digest(sub, b"".join(struct.pack(">Q", len(p)) + p for p in parts), "sha256")


def encrypt(key: Key, data: bytes, label: str) -> bytes:
    # The nonce depends on the content: an unchanged chart gives the same bytes, so deploys do not
    # rewrite every file. Two different contents never share a nonce.
    nonce = _mac(key, label.encode(), data)[:12]
    return nonce + AESGCM(key.value).encrypt(nonce, data, label.encode())


def decrypt(key: Key, blob: bytes, label: str) -> bytes:
    try:
        return AESGCM(key.value).decrypt(blob[:12], blob[12:], label.encode())
    except (InvalidTag, ValueError) as exc:
        raise VaultError(f"Cannot decrypt {label}: wrong code or damaged file.") from exc


def is_sealed(site: Path) -> bool:
    return (site / "state.enc").is_file()


def seal_site(site: Path, code: str, header: Optional[bytes] = None) -> None:
    """Replace every file of the bundle, except the app itself, by its encrypted version."""
    check_strength(normalize(code))
    key = derive(code, header or new_header())
    state = json.loads((site / "state.json").read_text(encoding="utf-8"))
    index, renamed = {}, {}
    vault_dir = site / "f"
    if vault_dir.exists() or is_sealed(site):
        raise VaultError("The bundle is already sealed.")
    files = sorted(p for p in site.rglob("*") if p.is_file())
    vault_dir.mkdir()
    for path in files:
        rel = path.relative_to(site).as_posix()
        if rel in PUBLIC_FILES:
            continue
        if rel != "state.json":
            name = _mac(key, b"name", rel.encode()).hex()[:32]
            (vault_dir / name).write_bytes(encrypt(key, path.read_bytes(), f"f/{name}"))
            index[name] = rel
            renamed[f"./{rel}"] = f"./f/{name}"
        path.unlink()
    for account in state["accounts_state"].values():
        for idea in account["ideas"]:
            if idea.get("media_url"):
                idea["media_url"] = renamed[idea["media_url"]]
    for folder in sorted((p for p in site.rglob("*") if p.is_dir()), reverse=True):
        if folder != vault_dir and not any(folder.iterdir()):
            folder.rmdir()
    packed = gzip.compress(json.dumps(state, ensure_ascii=False, separators=(",", ":")).encode("utf-8"), mtime=0)
    (site / "index.enc").write_bytes(encrypt(key, json.dumps(index).encode("utf-8"), "index"))
    (site / "state.enc").write_bytes(key.header + encrypt(key, packed, "state"))


def open_site(site: Path, codes: List[str]) -> bytes:
    """Put the readable files back in ``site``. Returns the header to seal with next time."""
    sealed = (site / "state.enc").read_bytes()
    header, body = sealed[: HEADER.size], sealed[HEADER.size:]
    if not codes:
        raise VaultError("The published data is encrypted but the STUDIO_CODE secret is missing.")
    for code in codes:
        key = derive(code, header)
        try:
            index = json.loads(decrypt(key, (site / "index.enc").read_bytes(), "index"))
            break
        except VaultError:
            continue
    else:
        raise VaultError(
            "STUDIO_CODE does not open the published data. If you changed the code, "
            "put the old one in STUDIO_CODE_PREVIOUS."
        )
    root = site.resolve()
    for name, rel in index.items():
        target = (site / rel).resolve()
        if root not in target.parents:
            raise VaultError("Unexpected path in the index.")
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(decrypt(key, (site / "f" / name).read_bytes(), f"f/{name}"))
    (site / "state.json").write_bytes(gzip.decompress(decrypt(key, body, "state")))
    return header


def open_payload(raw: str) -> str:
    """Text sent by the phone. It is encrypted because GitHub shows inputs in public run logs."""
    if not raw.startswith(PAYLOAD_PREFIX):
        return raw
    if not HEADER_FILE.is_file():
        raise VaultError("Encrypted action received, but the published data is not encrypted.")
    blob = base64.b64decode(raw[len(PAYLOAD_PREFIX):])
    for code in codes_from_env():
        try:
            return decrypt(derive(code, HEADER_FILE.read_bytes()), blob, "payload").decode("utf-8")
        except VaultError:
            continue
    raise VaultError("The action was encrypted with another code.")
