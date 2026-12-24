"""Build a self-contained multi-account static GitHub Pages bundle.

Outputs to ``_site/`` (ready to publish on ``gh-pages``):
- ``index.html``, ``app.css``, ``core.js``, ``app.js``, ``sw.js``: phone app (``src/web/phone``)
- ``state.json``: what the phone displays, ``accounts`` + ``accounts_state`` map for all accounts
- ``pipeline_store.json``, ``history.json``, and ``accounts/<id>/...`` for durable CI restoration
- ``media/...``: Rendered Retina PNG charts for all accounts
"""

from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Optional

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from src.utils.accounts import (
    DEFAULT_ACCOUNTS_PATH,
    FLAGSHIP_ACCOUNT_ID,
    AccountProfile,
    AccountRegistry,
    resolve_account_paths,
)
from src.utils.config import DATA_DIR, load_settings
from src.utils.logger import get_logger
from src.utils.pipeline_store import DEFAULT_STORE_PATH, PipelineStore

logger = get_logger(__name__)

PHONE_DIR = PROJECT_ROOT / "src" / "web" / "phone"
UNSOURCED_CHARTS = PROJECT_ROOT / "config" / "unsourced_charts.json"
ICONS_DIR = PROJECT_ROOT / "src" / "web" / "static"
PHONE_FILES = ("index.html", "app.css", "core.js", "vault.js", "app.js", "sw.js", "manifest.webmanifest")


def _copy_phone_app(out: Path) -> None:
    """Copy the phone app, stamping its files so a phone never mixes two versions."""
    sources = {name: (PHONE_DIR / name).read_text(encoding="utf-8") for name in PHONE_FILES}
    build = hashlib.sha256("".join(sources.values()).encode("utf-8")).hexdigest()[:10]
    for name, text in sources.items():
        (out / name).write_text(text.replace("__BUILD__", build), encoding="utf-8")
    for icon in ("icon-192.png", "icon-512.png"):
        shutil.copy2(ICONS_DIR / icon, out / icon)


def _flag_unsourced_chart(data: Dict[str, Any], flagged: Dict[str, Any]) -> None:
    """Send drafts whose chart shows made-up figures to review, until they are generated again.

    ``config/unsourced_charts.json`` names the exact draft (idea id + creation time), so a new
    version of the same idea is not flagged.
    """
    draft = data.get("draft")
    if draft and flagged["drafts"].get(data["idea_id"]) == draft["created_at"]:
        data["review_reason"] = flagged["reason"]


def _repair_cut_link(draft: Dict[str, Any]) -> None:
    """Older drafts were cut at 280 characters, sometimes in the middle of the source link."""
    reply = draft.get("link_reply") or ""
    start = reply.rfind("https://")
    cut = reply[start:]
    if start < 0 or len(reply) < 270 or " " in cut:
        return
    full = next((u for u in draft.get("source_urls") or [] if u.startswith(cut)), None)
    if full:
        draft["link_reply"] = reply[:start] + full


def _slim_for_phone(data: Dict[str, Any]) -> None:
    """Drop what the phone never shows. ``pipeline_store.json`` keeps the full record."""
    data.pop("source_posts", None)
    draft = data.get("draft") or {}
    _repair_cut_link(draft)
    for key in ("html_fragment", "design_notes"):
        (draft.get("visual") or {}).pop(key, None)
    (draft.get("fact_check") or {}).pop("market_snapshots", None)


def _export_account_state(
    acct: AccountProfile,
    store_path: Path,
    drafts_root: Path,
    media_out: Path,
    repo_slug: str,
    workflow_file: str,
    gemini_model: str,
    hide_paid_tiers: bool,
) -> Dict[str, Any]:
    store = PipelineStore(store_path=store_path)
    state = store.get_state()

    flagged = json.loads(UNSOURCED_CHARTS.read_text(encoding="utf-8"))
    ideas_payload = []
    for item in state.ideas:
        data: Dict[str, Any] = item.model_dump()
        media_rel: Optional[str] = None
        media_version = ""

        if item.draft and item.draft.visual and item.draft.visual.png_path:
            raw_png = Path(item.draft.visual.png_path)
            candidates = [raw_png, drafts_root / raw_png.parent.name / raw_png.name]
            src_png = next((c for c in candidates if c.is_file()), None)
            if src_png:
                date_folder = src_png.parent.name
                if acct.account_id == FLAGSHIP_ACCOUNT_ID:
                    dest_dir = media_out / date_folder
                    media_rel = f"./media/{date_folder}/{src_png.name}"
                    data["draft"]["visual"]["png_path"] = f"data/drafts/{date_folder}/{src_png.name}"
                else:
                    dest_dir = media_out / "accounts" / acct.account_id / date_folder
                    media_rel = f"./media/accounts/{acct.account_id}/{date_folder}/{src_png.name}"
                    data["draft"]["visual"]["png_path"] = (
                        f"data/accounts/{acct.account_id}/drafts/{date_folder}/{src_png.name}"
                    )
                dest_dir.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src_png, dest_dir / src_png.name)
                media_version = hashlib.sha256(src_png.read_bytes()).hexdigest()[:10]

        if hide_paid_tiers and data.get("draft"):
            if data["draft"].get("subscriber_only_bonus"):
                data["draft"]["subscriber_only_bonus"] = "[Hidden on public GitHub Pages]"
            if data["draft"].get("substack_article_markdown"):
                data["draft"]["substack_article_markdown"] = "[Hidden on public GitHub Pages]"

        data["media_url"] = media_rel
        data["media_version"] = media_version
        _flag_unsourced_chart(data, flagged)
        _slim_for_phone(data)
        ideas_payload.append(data)

    return {
        "account_id": acct.account_id,
        "account": acct.model_dump(),
        "updated_at": state.updated_at,
        "config": {
            **state.config.model_dump(),
            "auto_run": state.config.runs_automatically(acct.account_id == FLAGSHIP_ACCOUNT_ID),
        },
        "ideas": ideas_payload,
        "activity_log": [ev.model_dump() for ev in state.activity_log],
        "runtime": {
            "mode": "github_pages",
            "account_id": acct.account_id,
            "repo_slug": repo_slug,
            "workflow_file": workflow_file,
            "hunt_running": False,
            "generating_ids": [],
            "gemini_configured": True,
            "gemini_model": gemini_model,
            "x_publish_configured": False,
            "next_auto_hunt_at": None,
            "brand": {
                "name": acct.name,
                "handle": acct.handle,
                "niche": acct.niche,
                "language": acct.language,
                "accent_color": acct.accent_color,
                "default_visual_style": acct.default_visual_style,
            },
        },
    }


def build_pages_site(
    output_dir: str | Path = "_site",
    store_path: str | Path = DEFAULT_STORE_PATH,
    history_path: str | Path = DATA_DIR / "history.json",
    drafts_dir: str | Path = DATA_DIR / "drafts",
    accounts_path: str | Path = DEFAULT_ACCOUNTS_PATH,
    repo_slug: str = "blazzer42/Personal-Monetizer",
    workflow_file: str = "pipeline.yml",
    hide_paid_tiers: bool = False,
) -> Path:
    """Assemble the multi-account static GitHub Pages directory."""
    out = Path(output_dir)
    if out.exists():
        shutil.rmtree(out)
    out.mkdir(parents=True, exist_ok=True)
    media_out = out / "media"
    media_out.mkdir(parents=True, exist_ok=True)

    _copy_phone_app(out)
    (out / ".nojekyll").write_text("", encoding="utf-8")

    settings = load_settings()
    base_data_dir = Path(store_path).parent if Path(store_path) != DEFAULT_STORE_PATH else DATA_DIR
    registry = AccountRegistry(path=accounts_path, profiles_dir=base_data_dir / "accounts")
    accounts = registry.list_accounts()

    accounts_state: Dict[str, Dict[str, Any]] = {}
    for acct in accounts:
        if acct.account_id == FLAGSHIP_ACCOUNT_ID:
            acct_store = Path(store_path)
            acct_hist = Path(history_path)
            acct_drafts = Path(drafts_dir)
        else:
            acct_store, acct_hist, acct_drafts = resolve_account_paths(
                acct.account_id,
                base_data_dir=base_data_dir,
            )

        accounts_state[acct.account_id] = _export_account_state(
            acct=acct,
            store_path=acct_store,
            drafts_root=acct_drafts,
            media_out=media_out,
            repo_slug=repo_slug,
            workflow_file=workflow_file,
            gemini_model=settings.gemini_model,
            hide_paid_tiers=hide_paid_tiers,
        )

        # Persist raw store & history for CI restoration
        if acct.account_id == FLAGSHIP_ACCOUNT_ID:
            if acct_store.is_file():
                shutil.copy2(acct_store, out / "pipeline_store.json")
            if acct_hist.is_file():
                shutil.copy2(acct_hist, out / "history.json")
        else:
            dest_acct = out / "accounts" / acct.account_id
            dest_acct.mkdir(parents=True, exist_ok=True)
            if acct_store.is_file():
                shutil.copy2(acct_store, dest_acct / "pipeline_store.json")
            if acct_hist.is_file():
                shutil.copy2(acct_hist, dest_acct / "history.json")
            profile = acct_store.parent / "profile.json"
            if profile.is_file():
                shutil.copy2(profile, dest_acct / "profile.json")

    default_id = registry.get_default_account_id()
    root_state = {
        # The phone keeps showing an action as done until a build newer than its run is online.
        "built_at": datetime.now(timezone.utc).isoformat(),
        "account_id": default_id if default_id in accounts_state else next(iter(accounts_state)),
        "accounts": [a.model_dump() for a in accounts],
        "accounts_state": accounts_state,
    }

    (out / "state.json").write_text(
        json.dumps(root_state, ensure_ascii=False, separators=(",", ":")),
        encoding="utf-8",
    )

    logger.info(
        "Built multi-account GitHub Pages bundle at %s (%d account(s), %d PNG(s)).",
        out,
        len(accounts),
        len(list(media_out.rglob("*.png"))),
    )
    return out


def main() -> None:
    parser = argparse.ArgumentParser(description="Build static GitHub Pages bundle.")
    parser.add_argument("--output-dir", default="_site")
    parser.add_argument("--repo", default="blazzer42/Personal-Monetizer")
    parser.add_argument("--workflow", default="pipeline.yml")
    parser.add_argument("--hide-paid-tiers", action="store_true")
    args = parser.parse_args()

    build_pages_site(
        output_dir=args.output_dir,
        repo_slug=args.repo,
        workflow_file=args.workflow,
        hide_paid_tiers=args.hide_paid_tiers,
    )


if __name__ == "__main__":
    main()
