"""Multi-account registry and per-account credential/path/automation resolution.

Allows managing multiple independent X + Substack publications (e.g. Finance, Cybersecurity, Tech)
from one Workflow Studio UI, with isolated queues, sources, autopilot settings, and credentials.
Raw secrets are NEVER stored in ``config/accounts.json``—they live strictly in the gitignored
local ``data/secrets_vault.json`` (chmod 0600) or environment variables / GitHub Secrets.
"""

from __future__ import annotations

import json
import os
import re
import threading
from pathlib import Path
from typing import Any, Dict, List, Literal, Optional, Tuple

from pydantic import BaseModel, Field

from src.processors.models import VisualStyle
from src.utils.config import CONFIG_DIR, DATA_DIR, MonetizationStage, Settings
from src.utils.logger import get_logger
from src.utils.secrets_vault import SecretsVault

logger = get_logger(__name__)

DEFAULT_ACCOUNTS_PATH = CONFIG_DIR / "accounts.json"
FLAGSHIP_ACCOUNT_ID = "market_signal_lab"

ContentMode = Literal["news", "stories"]
AutomationMode = Literal["manual", "auto_generate", "auto_publish"]


class AccountCredentialsEnv(BaseModel):
    """Environment variable / GitHub Secret NAMES bound to this account (never raw secret values)."""

    x_api_key_env: str = "X_API_KEY"
    x_api_secret_env: str = "X_API_SECRET"
    x_access_token_env: str = "X_ACCESS_TOKEN"
    x_access_token_secret_env: str = "X_ACCESS_TOKEN_SECRET"
    x_bearer_token_env: str = "X_BEARER_TOKEN"
    substack_publication_url: str = ""
    substack_sid_env: str = "SUBSTACK_SID"
    webhook_url_env: str = "WEBHOOK_URL"


class AccountAutomationConfig(BaseModel):
    """Per-account end-to-end automation settings."""

    mode: AutomationMode = "manual"
    min_auto_publish_score: float = Field(default=9.5, ge=7.0, le=10.0)
    max_posts_per_day: int = Field(default=2, ge=1, le=10)
    auto_publish_substack: bool = False


class AccountSources(BaseModel):
    """Per-account custom RSS/Substack feeds, Hacker News keywords, subreddits, and priorities."""

    preferred_sources: List[str] = Field(
        default_factory=lambda: ["substack", "hackernews", "reddit", "last30days"]
    )
    substacks: List[Dict[str, Any]] = Field(default_factory=list)
    hackernews_queries: List[str] = Field(default_factory=list)
    subreddits: List[Dict[str, Any]] = Field(default_factory=list)
    last30days_queries: List[str] = Field(default_factory=list)
    wikipedia_pages: List[str] = Field(default_factory=list)  # stories to tell first, each used once


class AccountProfile(BaseModel):
    """Configuration for one independent publication/account managed in Workflow Studio."""

    account_id: str
    name: str
    handle: str = "@Account"
    niche: str = "Global Economy, Stock Markets & Macro"
    language: str = "en"
    tagline: str = ""
    tone: str = ""
    content_mode: ContentMode = "news"
    disclaimer: str = ""
    accent_color: str = "#1D4ED8"
    default_visual_style: VisualStyle = "datawrapper_clean"
    monetization_stage: MonetizationStage = "growth"
    editorial_pillars: List[str] = Field(default_factory=list)
    sources: AccountSources = Field(default_factory=AccountSources)
    credentials: AccountCredentialsEnv = Field(default_factory=AccountCredentialsEnv)
    automation: AccountAutomationConfig = Field(default_factory=AccountAutomationConfig)

    @property
    def markets(self) -> bool:
        """The main account keeps the finance rules, examples and feeds. The others have only their own."""
        return self.account_id == FLAGSHIP_ACCOUNT_ID

    @property
    def stories(self) -> bool:
        """True stories read on Wikipedia instead of the news."""
        return self.content_mode == "stories" and not self.markets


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
    """Return ``(store_path, history_path, drafts_dir)`` isolated per account."""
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
    vault: Optional[SecretsVault] = None,
) -> Settings:
    """Resolve credentials (Vault -> Env var -> Flagship fallback) & isolated storage paths."""
    data_root = base_data_dir or base_settings.history_file.parent
    _, history_path, drafts_dir = resolve_account_paths(account.account_id, base_data_dir=data_root)

    creds = account.credentials
    is_flagship = account.account_id == FLAGSHIP_ACCOUNT_ID
    vault_secrets = vault.get_account_secrets(account.account_id) if vault else {}
    # A new profile carries the default names, which hold the main account's X keys: using them would
    # publish its posts on the main account.
    main_x_keys = {
        name for key, name in AccountCredentialsEnv().model_dump().items() if key.startswith("x_") and not is_flagship
    }

    def _pick(vault_key: str, env_name: str, fallback: Optional[str]) -> Optional[str]:
        if vault_secrets.get(vault_key):
            return vault_secrets[vault_key]
        env_name = (env_name or "").strip()
        val = os.getenv(env_name) if env_name and env_name not in main_x_keys else None
        if val:
            return val
        return fallback if is_flagship else None

    return base_settings.model_copy(
        update={
            "monetization_stage": account.monetization_stage,
            "drafts_dir": drafts_dir,
            "history_file": history_path,
            "x_api_key": _pick("x_api_key", creds.x_api_key_env, base_settings.x_api_key),
            "x_api_secret": _pick("x_api_secret", creds.x_api_secret_env, base_settings.x_api_secret),
            "x_access_token": _pick("x_access_token", creds.x_access_token_env, base_settings.x_access_token),
            "x_access_token_secret": _pick(
                "x_access_token_secret",
                creds.x_access_token_secret_env,
                base_settings.x_access_token_secret,
            ),
            "x_bearer_token": _pick("x_bearer_token", creds.x_bearer_token_env, base_settings.x_bearer_token),
            "webhook_url": _pick("webhook_url", creds.webhook_url_env, base_settings.webhook_url),
        }
    )


def resolve_substack_cookie(
    account: AccountProfile,
    vault: Optional[SecretsVault] = None,
) -> Optional[str]:
    """Resolve persisted Substack ``substack.sid`` session cookie from Vault or env var."""
    if vault:
        saved = vault.get_account_secrets(account.account_id).get("substack_sid_cookie")
        if saved:
            return saved
    env_name = account.credentials.substack_sid_env.strip()
    if env_name:
        val = os.getenv(env_name)
        if val:
            return val.strip()
    if account.account_id == FLAGSHIP_ACCOUNT_ID:
        return (os.getenv("SUBSTACK_SID") or "").strip() or None
    return None


def account_credentials_status(
    account: AccountProfile,
    base_settings: Settings,
    vault: Optional[SecretsVault] = None,
) -> Dict[str, Any]:
    """Return safe boolean status + masked tails of this account's X & Substack credentials."""
    resolved = resolve_account_settings(account, base_settings, vault=vault)
    sid = resolve_substack_cookie(account, vault=vault)
    pub_url = account.credentials.substack_publication_url.strip()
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
        "substack_url_configured": bool(pub_url),
        "substack_publish_configured": bool(pub_url and sid),
        "masked_secrets": vault.get_masked_summary(account.account_id) if vault else {},
    }


def _default_flagship_account() -> AccountProfile:
    return AccountProfile(
        account_id=FLAGSHIP_ACCOUNT_ID,
        name="Equity Open Lab",
        handle="@EquityOpenLab",
        niche="Global Economy, Stock Markets & Macro",
        language="en",
        accent_color="#1D4ED8",
        default_visual_style="datawrapper_clean",
    )


class AccountRegistry:
    """Accounts of ``config/accounts.json``, plus those created from the phone.

    The phone cannot commit to the repository, which is public anyway. Its accounts are saved in
    ``data/accounts/<id>/profile.json``, which travels with the encrypted site like the drafts do.
    """

    def __init__(self, path: str | Path = DEFAULT_ACCOUNTS_PATH, profiles_dir: Optional[Path] = None) -> None:
        self.path = Path(path)
        self.profiles_dir = profiles_dir or (DATA_DIR / "accounts" if self.path == DEFAULT_ACCOUNTS_PATH else None)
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

    def _profile_path(self, account_id: str) -> Optional[Path]:
        return self.profiles_dir / account_id / "profile.json" if self.profiles_dir else None

    def _with_profiles(self, accounts: List[AccountProfile]) -> List[AccountProfile]:
        """Phone profiles replace the ones of the same id and are added after the others."""
        merged = {a.account_id: a for a in accounts}
        for path in sorted(self.profiles_dir.glob("*/profile.json")) if self.profiles_dir else []:
            try:
                profile = AccountProfile.model_validate_json(path.read_text(encoding="utf-8"))
            except ValueError as exc:
                logger.error("Unreadable account profile %s: %s", path, exc)
                continue
            if profile.account_id == path.parent.name != FLAGSHIP_ACCOUNT_ID:
                merged[profile.account_id] = profile
        return list(merged.values())

    def save_profile(self, account: AccountProfile) -> None:
        """Save an account created or edited from the phone."""
        path = self._profile_path(account.account_id)
        if path is None or account.account_id == FLAGSHIP_ACCOUNT_ID:
            raise ValueError("This account cannot be edited from the phone.")
        with self._lock:
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_suffix(".tmp")
            tmp.write_text(account.model_dump_json(indent=2), encoding="utf-8")
            tmp.replace(path)

    def list_accounts(self) -> List[AccountProfile]:
        with self._lock:
            return self._with_profiles(self._load_unlocked().accounts)

    def get_default_account_id(self) -> str:
        with self._lock:
            data = self._load_unlocked()
            return data.default_account_id or data.accounts[0].account_id

    def get_account(self, account_id: Optional[str] = None) -> AccountProfile:
        with self._lock:
            data = self._load_unlocked()
            target = (account_id or data.default_account_id or FLAGSHIP_ACCOUNT_ID).strip()
            for acct in self._with_profiles(data.accounts):
                if acct.account_id == target:
                    return acct
            return data.accounts[0]

    def upsert_account(self, account: AccountProfile) -> AccountProfile:
        with self._lock:
            data = self._load_unlocked()
            clean_id = slugify_account_id(account.account_id or account.name)
            account = account.model_copy(update={"account_id": clean_id})
            phone_profile = self._profile_path(clean_id)
            if phone_profile and phone_profile.is_file():
                self.save_profile(account)
                return account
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
