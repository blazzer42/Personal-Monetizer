"""Local thread-safe per-account secrets vault (strictly gitignored, chmod 0600).

Allows entering X API keys and Substack session cookies directly from the Workflow Studio UI
so credentials persist across restarts without ever hardcoding or committing secrets to Git.
Raw values are NEVER returned by API endpoints—only masked summaries (e.g. ``••••a9f2``).
"""

from __future__ import annotations

import json
import os
import threading
from pathlib import Path
from typing import Dict, Optional

from src.utils.config import DATA_DIR
from src.utils.logger import get_logger

logger = get_logger(__name__)

DEFAULT_VAULT_PATH = DATA_DIR / "secrets_vault.json"

ALLOWED_SECRET_FIELDS = (
    "x_api_key",
    "x_api_secret",
    "x_access_token",
    "x_access_token_secret",
    "x_bearer_token",
    "substack_sid_cookie",
    "webhook_url",
)


def _mask(value: str) -> str:
    clean = value.strip()
    if not clean:
        return ""
    if len(clean) <= 6:
        return "••••"
    return f"••••{clean[-4:]}"


class SecretsVault:
    """Persistent chmod-600 JSON vault keyed by ``account_id``."""

    def __init__(self, path: str | Path = DEFAULT_VAULT_PATH) -> None:
        self.path = Path(path)
        self._lock = threading.RLock()

    def _load_unlocked(self) -> Dict[str, Dict[str, str]]:
        if not self.path.exists():
            return {}
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
            return raw if isinstance(raw, dict) else {}
        except Exception as exc:
            logger.warning("Could not parse secrets vault %s (%s).", self.path, exc)
            return {}

    def _save_unlocked(self, data: Dict[str, Dict[str, str]]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, indent=2), encoding="utf-8")
        try:
            os.chmod(tmp, 0o600)
        except OSError:
            pass
        tmp.replace(self.path)
        try:
            os.chmod(self.path, 0o600)
        except OSError:
            pass

    def get_account_secrets(self, account_id: str) -> Dict[str, str]:
        """Return stored secret dictionary for one account (internal server use only)."""
        with self._lock:
            data = self._load_unlocked()
            entry = data.get(account_id, {})
            return {k: str(v) for k, v in entry.items() if k in ALLOWED_SECRET_FIELDS and v}

    def set_account_secrets(
        self,
        account_id: str,
        updates: Dict[str, Optional[str]],
        clear_fields: Optional[list[str]] = None,
    ) -> Dict[str, str]:
        """Merge non-empty secret updates for an account and persist to disk."""
        with self._lock:
            data = self._load_unlocked()
            entry = dict(data.get(account_id, {}))
            for field in clear_fields or []:
                if field in ALLOWED_SECRET_FIELDS:
                    entry.pop(field, None)
            for key, val in updates.items():
                if key not in ALLOWED_SECRET_FIELDS or val is None:
                    continue
                cleaned = val.strip()
                if cleaned:
                    entry[key] = cleaned
            data[account_id] = entry
            self._save_unlocked(data)
            return self.get_masked_summary(account_id)

    def clear_account_secrets(self, account_id: str) -> None:
        """Delete all stored secrets for an account."""
        with self._lock:
            data = self._load_unlocked()
            if account_id in data:
                del data[account_id]
                self._save_unlocked(data)

    def get_masked_summary(self, account_id: str) -> Dict[str, str]:
        """Return safe UI-displayable masked tails (never raw secrets)."""
        raw = self.get_account_secrets(account_id)
        return {field: _mask(raw.get(field, "")) for field in ALLOWED_SECRET_FIELDS}
