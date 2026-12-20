"""Application configuration and external JSON config loaders."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Dict, Literal, Optional

from dotenv import load_dotenv
from pydantic import BaseModel, Field

load_dotenv()

MonetizationStage = Literal["growth", "x_subscriptions", "substack_bundle"]

PROJECT_ROOT = Path(__file__).resolve().parents[2]
CONFIG_DIR = PROJECT_ROOT / "config"
DATA_DIR = PROJECT_ROOT / "data"
SKILLS_DIR = PROJECT_ROOT / ".agents" / "skills"


class BrandConfig(BaseModel):
    """Editorial brand identity configuration."""

    name: str = "Market Signal Lab"
    handle: str = "@MarketSignalLab"
    tagline: str = "Data-backed stock market & macro insights for curious retail investors"
    language: str = "en"
    disclaimer: str = "Not financial advice. For educational and informational purposes only."


class VisualDefaults(BaseModel):
    """Default styling and dimensions for rendered visual assets."""

    theme: str = "editorial_dark"
    width: int = 1200
    height: int = 675
    device_scale_factor: int = 2
    accent_primary: str = "#38BDF8"
    accent_secondary: str = "#34D399"
    accent_negative: str = "#F87171"
    background: str = "#0B1120"
    surface: str = "#111827"
    text_primary: str = "#F8FAFC"
    text_muted: str = "#94A3B8"


class Settings(BaseModel):
    """Runtime settings populated strictly from environment variables."""

    # Google Gemini API (zero Anthropic/Claude token usage)
    gemini_api_key: Optional[str] = None
    gemini_model: str = "gemini-3.5-flash-lite"
    gemini_critic_model: str = "gemini-3.5-flash-lite"

    # Strategy & quality gates
    monetization_stage: MonetizationStage = "growth"
    human_validation_required: bool = True
    min_critic_score: float = Field(default=7.5, ge=1.0, le=10.0)
    max_revision_rounds: int = Field(default=1, ge=0, le=3)
    enable_live_fact_check: bool = True

    # Optional scraping / publishing credentials
    x_bearer_token: Optional[str] = None
    x_api_key: Optional[str] = None
    x_api_secret: Optional[str] = None
    x_access_token: Optional[str] = None
    x_access_token_secret: Optional[str] = None

    # Notification channels
    webhook_url: Optional[str] = None
    telegram_bot_token: Optional[str] = None
    telegram_chat_id: Optional[str] = None

    # Pipeline tuning
    lookback_days: int = Field(default=14, ge=1, le=90)
    daily_topics_to_select: int = Field(default=2, ge=1, le=10)
    enable_last30days: bool = True
    last30days_max_queries: int = Field(default=2, ge=1, le=6)
    drafts_dir: Path = DATA_DIR / "drafts"
    history_file: Path = DATA_DIR / "history.json"


def _parse_bool(value: Optional[str], default: bool = True) -> bool:
    """Parse common truthy/falsy strings from environment variables."""
    if value is None or value.strip() == "":
        return default
    return value.strip().lower() in {"1", "true", "yes", "y", "on"}


def load_settings(stage_override: Optional[MonetizationStage] = None) -> Settings:
    """Load runtime settings from environment variables and strategy defaults.

    Args:
        stage_override: Optional CLI override for ``MONETIZATION_STAGE``.

    Returns:
        Validated ``Settings`` instance.
    """
    strategy = load_strategy_config()
    pipeline_cfg = strategy.get("pipeline", {})

    raw_stage = stage_override or os.getenv("MONETIZATION_STAGE", "growth").strip() or "growth"
    if raw_stage not in {"growth", "x_subscriptions", "substack_bundle"}:
        raw_stage = "growth"

    lookback = int(os.getenv("LOOKBACK_DAYS", str(pipeline_cfg.get("lookback_days", 14))))
    daily_topics = int(
        os.getenv("DAILY_TOPICS_TO_SELECT", str(pipeline_cfg.get("daily_topics_to_select", 2)))
    )
    gemini_key = os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY") or None
    default_model = os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite")

    return Settings(
        gemini_api_key=gemini_key,
        gemini_model=default_model,
        gemini_critic_model=os.getenv("GEMINI_CRITIC_MODEL", default_model),
        monetization_stage=raw_stage,  # type: ignore[arg-type]
        human_validation_required=_parse_bool(os.getenv("HUMAN_VALIDATION_REQUIRED"), default=True),
        min_critic_score=float(os.getenv("MIN_CRITIC_SCORE", "7.5")),
        max_revision_rounds=int(os.getenv("MAX_REVISION_ROUNDS", "1")),
        enable_live_fact_check=_parse_bool(os.getenv("ENABLE_LIVE_FACT_CHECK"), default=True),
        x_bearer_token=os.getenv("X_BEARER_TOKEN") or None,
        x_api_key=os.getenv("X_API_KEY") or None,
        x_api_secret=os.getenv("X_API_SECRET") or None,
        x_access_token=os.getenv("X_ACCESS_TOKEN") or None,
        x_access_token_secret=os.getenv("X_ACCESS_TOKEN_SECRET") or None,
        webhook_url=os.getenv("WEBHOOK_URL") or None,
        telegram_bot_token=os.getenv("TELEGRAM_BOT_TOKEN") or None,
        telegram_chat_id=os.getenv("TELEGRAM_CHAT_ID") or None,
        lookback_days=lookback,
        daily_topics_to_select=daily_topics,
        enable_last30days=_parse_bool(os.getenv("ENABLE_LAST30DAYS"), default=True),
        last30days_max_queries=int(os.getenv("LAST30DAYS_MAX_QUERIES", "2")),
    )


def load_json_config(filename: str) -> Dict[str, Any]:
    """Load a JSON configuration file from the ``config/`` directory."""
    path = CONFIG_DIR / filename
    if not path.exists():
        return {}
    with path.open("r", encoding="utf-8") as handle:
        return json.load(handle)


def load_sources_config() -> Dict[str, Any]:
    """Load scraping source definitions from ``config/sources.json``."""
    return load_json_config("sources.json")


def load_strategy_config() -> Dict[str, Any]:
    """Load editorial and monetization strategy from ``config/strategy.json``."""
    return load_json_config("strategy.json")


def load_prompts_config() -> Dict[str, str]:
    """Load Gemini system prompts from ``config/prompts.json``."""
    return load_json_config("prompts.json")


def load_brand_config() -> BrandConfig:
    """Load validated brand configuration from ``config/strategy.json``."""
    strategy = load_strategy_config()
    return BrandConfig(**strategy.get("brand", {}))


def load_visual_defaults() -> VisualDefaults:
    """Load validated visual defaults from ``config/strategy.json``."""
    strategy = load_strategy_config()
    return VisualDefaults(**strategy.get("visual_defaults", {}))
