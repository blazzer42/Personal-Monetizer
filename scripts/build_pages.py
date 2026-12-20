"""Build a self-contained static GitHub Pages bundle from the current PipelineStore.

Outputs to ``_site/`` (ready to publish on the ``gh-pages`` branch):
- ``index.html``: Unified Workflow Studio UI (auto-detects GitHub Pages vs FastAPI)
- ``state.json``: Persistent ideas, drafts, logs, and normalized ``./media/...`` URLs
- ``history.json``: Deduplication history preserved across CI runs
- ``media/<date>/<file>.png``: Rendered Chart.js Retina PNG charts
- ``.nojekyll``: Disables Jekyll processing on GitHub Pages
"""

from __future__ import annotations

import argparse
import json
import shutil
import sys
from pathlib import Path
from typing import Any, Dict, Optional

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from src.utils.config import DATA_DIR, load_brand_config, load_settings
from src.utils.logger import get_logger
from src.utils.pipeline_store import DEFAULT_STORE_PATH, PipelineStore

logger = get_logger(__name__)

STATIC_INDEX = PROJECT_ROOT / "src" / "web" / "static" / "index.html"


def build_pages_site(
    output_dir: str | Path = "_site",
    store_path: str | Path = DEFAULT_STORE_PATH,
    history_path: str | Path = DATA_DIR / "history.json",
    drafts_dir: str | Path = DATA_DIR / "drafts",
    repo_slug: str = "blazzer42/Personal-Monetizer",
    workflow_file: str = "pipeline.yml",
    hide_paid_tiers: bool = False,
) -> Path:
    """Assemble the static GitHub Pages directory containing UI, state JSON, and PNG media."""
    out = Path(output_dir)
    if out.exists():
        shutil.rmtree(out)
    out.mkdir(parents=True, exist_ok=True)
    media_out = out / "media"
    media_out.mkdir(parents=True, exist_ok=True)

    # 1. Copy unified Workflow Studio HTML + disable Jekyll
    shutil.copy2(STATIC_INDEX, out / "index.html")
    (out / ".nojekyll").write_text("", encoding="utf-8")

    # 2. Load store and copy referenced PNG charts into _site/media/
    store = PipelineStore(store_path=store_path)
    state = store.get_state()
    settings = load_settings()
    drafts_root = Path(drafts_dir)

    ideas_payload = []
    for item in state.ideas:
        data: Dict[str, Any] = item.model_dump()
        media_rel: Optional[str] = None

        if item.draft and item.draft.visual and item.draft.visual.png_path:
            raw_png = Path(item.draft.visual.png_path)
            candidates = [
                raw_png,
                drafts_root / raw_png.parent.name / raw_png.name,
            ]
            src_png = next((c for c in candidates if c.is_file()), None)
            if src_png:
                date_folder = src_png.parent.name
                dest_dir = media_out / date_folder
                dest_dir.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src_png, dest_dir / src_png.name)
                media_rel = f"./media/{date_folder}/{src_png.name}"
                # Keep relative path portable across CI runs
                data["draft"]["visual"]["png_path"] = f"data/drafts/{date_folder}/{src_png.name}"

        if hide_paid_tiers and data.get("draft"):
            if data["draft"].get("subscriber_only_bonus"):
                data["draft"]["subscriber_only_bonus"] = (
                    "[Hidden on public GitHub Pages — available in private Discord/Artifact or VPS]"
                )
            if data["draft"].get("substack_article_markdown"):
                data["draft"]["substack_article_markdown"] = (
                    "[Hidden on public GitHub Pages — available in private Discord/Artifact or VPS]"
                )

        data["media_url"] = media_rel
        ideas_payload.append(data)

    # 3. Export state.json for static UI hydration + persistent CI restoration
    site_state = {
        "updated_at": state.updated_at,
        "config": state.config.model_dump(),
        "ideas": ideas_payload,
        "activity_log": [ev.model_dump() for ev in state.activity_log],
        "runtime": {
            "mode": "github_pages",
            "repo_slug": repo_slug,
            "workflow_file": workflow_file,
            "hunt_running": False,
            "generating_ids": [],
            "gemini_configured": True,
            "gemini_model": settings.gemini_model,
            "x_publish_configured": False,
            "next_auto_hunt_at": None,
            "brand": load_brand_config().model_dump(),
        },
    }
    (out / "state.json").write_text(
        json.dumps(site_state, indent=2, ensure_ascii=False),
        encoding="utf-8",
    )

    # 4. Also persist raw store & history on gh-pages for durable zero-expiry CI state
    raw_store_path = Path(store_path)
    if raw_store_path.is_file():
        shutil.copy2(raw_store_path, out / "pipeline_store.json")
    hist_path = Path(history_path)
    if hist_path.is_file():
        shutil.copy2(hist_path, out / "history.json")

    logger.info(
        "Built GitHub Pages bundle at %s (%d idea(s), %d PNG(s)).",
        out,
        len(ideas_payload),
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
