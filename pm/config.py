"""Loads YAML config and environment secrets."""
from __future__ import annotations

import os
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import yaml

ROOT = Path(os.environ.get("PM_ROOT", Path(__file__).resolve().parent.parent))
CONFIG_DIR = ROOT / "config"
CONTENT_DIR = ROOT / "content"


def _load(name: str) -> dict[str, Any]:
    path = CONFIG_DIR / name
    if not path.exists():
        return {}
    return yaml.safe_load(path.read_text(encoding="utf-8")) or {}


@dataclass(frozen=True)
class Config:
    brand: dict[str, Any]
    sources: dict[str, Any]
    pipeline: dict[str, Any]

    @property
    def tz(self) -> ZoneInfo:
        return ZoneInfo(self.pipeline.get("timezone", "America/New_York"))

    def model(self, step: str) -> str:
        return self.pipeline.get("models", {}).get(step, "claude-opus-5-5")

    def effort(self, step: str) -> str:
        return self.pipeline.get("models", {}).get("effort", {}).get(step, "medium")


@lru_cache(maxsize=1)
def get_config() -> Config:
    return Config(
        brand=_load("brand.yaml"),
        sources=_load("sources.yaml"),
        pipeline=_load("pipeline.yaml"),
    )


def env(name: str, default: str | None = None) -> str | None:
    value = os.environ.get(name, default)
    return value if value else default
