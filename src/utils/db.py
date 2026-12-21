"""Database / history utility for anti-duplication tracking."""

from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, Iterable, Optional, Set

from src.utils.logger import get_logger

logger = get_logger(__name__)

HISTORY_FILE = "data/history.json"


def load_history(history_path: str | Path = HISTORY_FILE) -> Set[str]:
    """Load processed post IDs from ``data/history.json``.

    Args:
        history_path: Optional override path for the JSON history store.

    Returns:
        Set of previously seen post identifiers.
    """
    path = Path(history_path)
    if not path.exists():
        return set()
    try:
        with path.open("r", encoding="utf-8") as handle:
            data = json.load(handle)
            return set(data.get("processed_ids", []))
    except Exception as exc:
        # An empty set here would make the next save erase the whole dedupe history.
        logger.error("Could not load history from %s: %s", path, exc)
        raise RuntimeError(f"Corrupt history file {path}: {exc}") from exc


def save_history(
    processed_ids: Iterable[str],
    history_path: str | Path = HISTORY_FILE,
    metadata: Optional[Dict[str, str]] = None,
) -> None:
    """Save processed post IDs to ``data/history.json``.

    Args:
        processed_ids: Collection of post IDs to persist.
        history_path: Optional override path for the JSON history store.
        metadata: Optional metadata map (e.g. last run timestamp, generated count).
    """
    path = Path(history_path)
    os.makedirs(path.parent, exist_ok=True)
    sorted_ids = sorted(set(processed_ids))
    payload = {
        "updated_at": datetime.now(timezone.utc).isoformat(),
        "count": len(sorted_ids),
        "processed_ids": sorted_ids,
    }
    if metadata:
        payload["metadata"] = metadata

    # Atomic write: a killed run must never leave a half-written history file.
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
    tmp.replace(path)
