"""Multi-account registry and per-account credential/path resolution.

Allows managing multiple independent X + Substack publications (e.g. Finance, Cybersecurity, Tech)
from one Workflow Studio UI, with isolated queues, sources, visual styling, and API env-var names.
Zero raw secrets are ever stored in JSON.
"""

from __future__ import annotations

import json
import os
import re
import threading
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from pydantic import BaseModel, Field

from src.processors.models import VisualStyle
from src.utils.config import CONFIG_DIR, DATA_DIR, MonetizationStage, Settings
from src.utils.logger import get_logger

logger = get_logger(__name__)

DEFAULT_ACCOUNTS_PATH = CONFIG_DIR / "accounts.json"
FLAGSHIP_ACCOUNT_ID = "market_signal_lab"


class AccountCredentialsEnv(BaseModel):
    """Environment variable / GitHub Secret NAMES bound to this account (never raw secret values)."""

    x_api_key_env: str = "X_API_KEY"
    x_api_secret_env: str = "X_API_SECRET"
    x_access_token_env: str = "X_ACCESS_TOKEN"
    x_access_token_secret_env: str = "X_ACCESS_TOKEN_SECRET"
    x_bearer_token_env: str = "X_BEARER_TOKEN"
    substack_publication_url: str = ""
    webhook_url_env: str = "WEBHOOK_URL"


class AccountSources(BaseModel):
    """Per-account custom RSS/Substack feeds, Hacker News keywords, subreddits, and priorities."""

    preferred_sources: List[str] = Field(
        default_factory=lambda: ["substack", "hackernews", "reddit", "last30days"]
    )
    substacks: List[Dict[str, Any]] = Field(default_factory=list)
    hackernews_queries: List[str] = Field(default_factory=list)
    subreddits: List[Dict[str, Any]] = Field(default_factory=list)
    last30days_queries: List[str] = Field(default_factory=list)


class AccountProfile(BaseModel):
    """Configuration for one independent publication/account managed in Workflow Studio."""

    account_id: str
    name: str
    handle: str = "@Account"
    niche: str = "Global Economy, Stock Markets & Macro"
    language: str = "en"
    tagline: str = ""
    disclaimer: str = ""
    accent_color: str = "#1D4ED8"
    default_visual_style: VisualStyle = "datawrapper_clean"
    monetization_stage: MonetizationStage = "growth"
    editorial_pillars: List[str] = Field(default_factory=list)
    sources: AccountSources = Field(default_factory=AccountSources)
    credentials: AccountCredentialsEnv = Field(default_factory=AccountCredentialsEnv)


class AccountsFile(BaseModel):
    """Root JSON schema of ``config/accounts.json``."""

    default_account_id: str = FLAGSHIP_ACCOUNT_ID
    accounts: List[AccountProfile] = Field(default_factory=list)


def slugify_account_id(raw: str) -> str:
    """Convert an arbitrary account name into a safe lowercase filesystem/URL slug."""
    slug = re.sub(r"[^a-z0-9]+", "_", raw.strip().lower()).strip("_")
    return slug[:40] or "account"


def resolve_account_paths(
    account_id: str,
    base_data_dir: Path = DATA_DIR,
) -> Tuple[Path, Path, Path]:
    """Return ``(store_path, history_path, drafts_dir)`` isolated per account.

    The flagship account keeps the root ``data/`` paths for 100% backward compatibility.
    """
    clean_id = slugify_account_id(account_id)
    if clean_id == FLAGSHIP_ACCOUNT_ID:
        return (
            base_data_dir / "pipeline_store.json",
            base_data_dir / "history.json",
            base_data_dir / "drafts",
        )
    acct_dir = base_data_dir / "accounts" / clean_id
    return (
        acct_dir / "pipeline_store.json",
        acct_dir / "history.json",
        acct_dir / "drafts",
    )


def resolve_account_settings(
    account: AccountProfile,
    base_settings: Settings,
    base_data_dir: Optional[Path] = None,
) -> Settings:
    """Resolve account-specific env credentials and isolated storage paths into ``Settings``."""
    data_root = base_data_dir or base_settings.history_file.parent
    _, history_path, drafts_dir = resolve_account_paths(account.account_id, base_data_dir=data_root)

    creds = account.credentials
    is_flagship = account.account_id == FLAGSHIP_ACCOUNT_ID

    def _env(var_name: str, fallback: Optional[str]) -> Optional[str]:
        val = os.getenv(var_name.strip()) if var_name and var_name.strip() else None
        if val:
            return val
        return fallback if is_flagship else None

    return base_settings.model_copy(
        update={
            "monetization_stage": account.monetization_stage,
            "drafts_dir": drafts_dir,
            "history_file": history_path,
            "x_api_key": _env(creds.x_api_key_env, base_settings.x_api_key),
            "x_api_secret": _env(creds.x_api_secret_env, base_settings.x_api_secret),
            "x_access_token": _env(creds.x_access_token_env, base_settings.x_access_token),
            "x_access_token_secret": _env(creds.x_access_token_secret_env, base_settings.x_access_token_secret),
            "x_bearer_token": _env(creds.x_bearer_token_env, base_settings.x_bearer_token),
            "webhook_url": _env(creds.webhook_url_env, base_settings.webhook_url),
        }
    )


def account_credentials_status(account: AccountProfile, base_settings: Settings) -> Dict[str, Any]:
    """Return safe boolean status of whether this account's X/Webhook env vars are populated."""
    resolved = resolve_account_settings(account, base_settings)
    return {
        "x_publish_configured": all(
            [
                resolved.x_api_key,
                resolved.x_api_secret,
                resolved.x_access_token,
                resolved.x_access_token_secret,
            ]
        ),
        "x_bearer_configured": bool(resolved.x_bearer_token),
        "webhook_configured": bool(resolved.webhook_url),
        "substack_configured": bool(account.credentials.substack_publication_url.strip()),
    }


def _default_flagship_account() -> AccountProfile:
    return AccountProfile(
        account_id=FLAGSHIP_ACCOUNT_ID,
        name="Market Signal Lab",
        handle="@MarketSignalLab",
        niche="Global Economy, Stock Markets & Macro",
        language="en",
        accent_color="#1D4ED8",
        default_visual_style="datawrapper_clean",
    )


class AccountRegistry:
    """Thread-safe JSON persistence for ``config/accounts.json``."""

    def __init__(self, path: str | Path = DEFAULT_ACCOUNTS_PATH) -> None:
        self.path = Path(path)
        self._lock = threading.RLock()

    def _load_unlocked(self) -> AccountsFile:
        if not self.path.exists():
            return AccountsFile(accounts=[_default_flagship_account()])
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
            parsed = AccountsFile.model_validate(raw)
            if not parsed.accounts:
                parsed.accounts = [_default_flagship_account()]
            return parsed
        except Exception as exc:
            logger.warning("Could not parse %s (%s); using default flagship account.", self.path, exc)
            return AccountsFile(accounts=[_default_flagship_account()])

    def _save_unlocked(self, data: AccountsFile) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(data.model_dump_json(indent=2), encoding="utf-8")
        tmp.replace(self.path)

    def list_accounts(self) -> List[AccountProfile]:
        with self._lock:
            return self._load_unlocked().accounts

    def get_default_account_id(self) -> str:
        with self._lock:
            data = self._load_unlocked()
            return data.default_account_id or data.accounts[0].account_id

    def get_account(self, account_id: Optional[str] = None) -> AccountProfile:
        with self._lock:
            data = self._load_unlocked()
            target = (account_id or data.default_account_id or FLAGSHIP_ACCOUNT_ID).strip()
            for acct in data.accounts:
                if acct.account_id == target:
                    return acct
            return data.accounts[0]

    def upsert_account(self, account: AccountProfile) -> AccountProfile:
        with self._lock:
            data = self._load_unlocked()
            clean_id = slugify_account_id(account.account_id or account.name)
            account = account.model_copy(update={"account_id": clean_id})
            replaced = False
            for idx, existing in enumerate(data.accounts):
                if existing.account_id == clean_id:
                    data.accounts[idx] = account
                    replaced = True
                    break
            if not replaced:
                data.accounts.append(account)
            self._save_unlocked(data)
            return account

    def delete_account(self, account_id: str) -> bool:
        with self._lock:
            data = self._load_unlocked()
            if account_id == FLAGSHIP_ACCOUNT_ID or len(data.accounts) <= 1:
                return False
            before = len(data.accounts)
            data.accounts = [a for a in data.accounts if a.account_id != account_id]
            if len(data.accounts) < before:
                if data.default_account_id == account_id:
                    data.default_account_id = data.accounts[0].account_id
                self._save_unlocked(data)
                return True
            return False
