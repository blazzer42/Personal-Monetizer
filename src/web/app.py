"""FastAPI Mission Control backend for Personal Monetizer.

Provides:
- Stage 1: On-demand & scheduled Auto-Hunt for fresh 10/10 ideas with early stopping & cancel.
- Stage 2: Single-click on-demand content + Chart.js PNG + Fact-Check + Vision Critic per idea.
- Live status polling, static PNG media serving, and 1-click status management.
"""

from __future__ import annotations

import base64
import os
import secrets
import threading
import time
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Set

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, Response
from pydantic import BaseModel, Field

from src.engine import generate_content_for_idea, hunt_ideas
from src.main import _build_demo_posts
from src.processors.models import ContentFormat, VisualStyle
from src.publishers.x_publisher import publish_draft_to_x
from src.utils.config import MonetizationStage, Settings, load_brand_config, load_settings
from src.utils.logger import get_logger
from src.utils.pipeline_store import DEFAULT_STORE_PATH, PipelineStore

logger = get_logger(__name__)

STATIC_DIR = Path(__file__).resolve().parent / "static"


class HuntRequest(BaseModel):
    """Payload to launch an immediate Idea Hunt job."""

    target_ideas: Optional[int] = Field(default=None, ge=1, le=6)
    min_quality_score: Optional[int] = Field(default=None, ge=6, le=10)
    freshness_days: Optional[int] = Field(default=None, ge=1, le=14)
    enable_last30days: Optional[bool] = None
    preferred_sources: Optional[List[str]] = None
    dry_run: bool = False
    demo_mode: bool = False


class GenerateRequest(BaseModel):
    """Payload to trigger Stage 2 generation for one queued idea."""

    monetization_stage: Optional[MonetizationStage] = None
    content_format: Optional[ContentFormat] = None
    visual_style: VisualStyle = "auto"
    dry_run: bool = False


class StatusUpdateRequest(BaseModel):
    """Payload to mark an idea as published, archived, or queued."""

    status: str


class DraftUpdateRequest(BaseModel):
    """Payload to save inline user edits to tweets, Substack article, or subscriber bonus."""

    tweets: Optional[List[str]] = None
    substack_article_markdown: Optional[str] = None
    subscriber_only_bonus: Optional[str] = None


class ConfigUpdateRequest(BaseModel):
    """Payload to update Auto-Hunt scheduler and pipeline defaults."""

    enabled: Optional[bool] = None
    interval_minutes: Optional[int] = Field(default=None, ge=15, le=1440)
    target_ideas: Optional[int] = Field(default=None, ge=1, le=6)
    min_quality_score: Optional[int] = Field(default=None, ge=6, le=10)
    freshness_days: Optional[int] = Field(default=None, ge=1, le=14)
    monetization_stage: Optional[MonetizationStage] = None
    enable_last30days: Optional[bool] = None
    preferred_sources: Optional[List[str]] = None


class JobManager:
    """Manages background Idea Hunt, per-idea generation jobs, and local Auto-Hunt scheduler."""

    def __init__(self, store: PipelineStore, settings: Optional[Settings] = None) -> None:
        self.store = store
        self._settings_override = settings
        self._lock = threading.Lock()
        self._hunt_thread: Optional[threading.Thread] = None
        self._hunt_cancel = threading.Event()
        self._hunt_started_at: Optional[str] = None
        self._hunt_step: str = ""
        self._hunt_percent: int = 0
        self._generating_ids: Set[str] = set()
        self._scheduler_stop = threading.Event()
        self._scheduler_thread: Optional[threading.Thread] = None

    def get_settings(self) -> Settings:
        return self._settings_override or load_settings()

    @property
    def hunt_running(self) -> bool:
        return self._hunt_thread is not None and self._hunt_thread.is_alive()

    def start_scheduler(self) -> None:
        """Start the background Auto-Hunt daemon checking schedule every 30s."""
        if self._scheduler_thread and self._scheduler_thread.is_alive():
            return
        self._scheduler_stop.clear()
        self._scheduler_thread = threading.Thread(
            target=self._auto_hunt_loop,
            name="auto-hunt-scheduler",
            daemon=True,
        )
        self._scheduler_thread.start()

    def stop_scheduler(self) -> None:
        self._scheduler_stop.set()
        self._hunt_cancel.set()

    def _auto_hunt_loop(self) -> None:
        while not self._scheduler_stop.wait(timeout=30.0):
            try:
                cfg = self.store.get_state().config
                if not cfg.enabled or self.hunt_running:
                    continue

                due = True
                if cfg.last_hunt_at:
                    last_dt = datetime.fromisoformat(cfg.last_hunt_at.replace("Z", "+00:00"))
                    next_dt = last_dt + timedelta(minutes=cfg.interval_minutes)
                    due = datetime.now(timezone.utc) >= next_dt

                if due:
                    settings = self.get_settings()
                    if not settings.gemini_api_key:
                        self.store.add_activity(
                            "Auto-Hunt skipped: GEMINI_API_KEY not configured in .env.",
                            level="warning",
                        )
                        continue
                    self.store.add_activity(
                        f"Auto-Hunt triggered automatically (every {cfg.interval_minutes} min)."
                    )
                    self.start_hunt(HuntRequest())
            except Exception as exc:
                logger.warning("Auto-Hunt scheduler check failed: %s", exc)

    def start_hunt(self, req: HuntRequest) -> bool:
        """Launch a background Idea Hunt thread if one is not already active."""
        with self._lock:
            if self.hunt_running:
                return False
            self._hunt_cancel.clear()
            self._hunt_started_at = datetime.now(timezone.utc).isoformat()
            self._hunt_step = "Démarrage du scraping parallèle..."
            self._hunt_percent = 12

            cfg = self.store.get_state().config
            target = req.target_ideas or cfg.target_ideas
            min_score = req.min_quality_score or cfg.min_quality_score
            freshness = req.freshness_days or cfg.freshness_days
            use_l30 = cfg.enable_last30days if req.enable_last30days is None else req.enable_last30days
            pref_sources = req.preferred_sources if req.preferred_sources is not None else cfg.preferred_sources

            def _on_progress(msg: str) -> None:
                self._hunt_step = msg
                low = msg.lower()
                if "scraping" in low or "source " in low:
                    self._hunt_percent = max(self._hunt_percent, 30)
                elif "ready for quality gate" in low:
                    self._hunt_percent = max(self._hunt_percent, 48)
                elif "reviewing batch" in low:
                    self._hunt_percent = max(self._hunt_percent, 68)
                elif "approved (" in low:
                    self._hunt_percent = max(self._hunt_percent, 84)
                elif "early-stop" in low or "queued" in low:
                    self._hunt_percent = 96

            def _worker() -> None:
                try:
                    settings = self.get_settings()
                    demo_posts = _build_demo_posts() if req.demo_mode else None
                    hunt_ideas(
                        store=self.store,
                        settings=settings,
                        target_ideas=target,
                        min_quality_score=min_score,
                        freshness_days=freshness,
                        enable_last30days=use_l30,
                        preferred_sources=pref_sources,
                        dry_run=req.dry_run or req.demo_mode,
                        demo_posts=demo_posts,
                        cancel_event=self._hunt_cancel,
                        on_progress=_on_progress,
                    )
                    self._hunt_percent = 100
                except Exception as exc:
                    logger.error("Idea hunt background job failed: %s", exc)
                    self.store.add_activity(f"Idea hunt error: {exc}", level="error")
                finally:
                    self._hunt_started_at = None

            self._hunt_thread = threading.Thread(target=_worker, name="idea-hunter", daemon=True)
            self._hunt_thread.start()
            return True

    def stop_hunt(self) -> bool:
        if not self.hunt_running:
            return False
        self._hunt_cancel.set()
        self.store.add_activity("Stop requested by user — halting current Idea Hunt...", level="warning")
        return True

    def start_generation(self, idea_id: str, req: GenerateRequest) -> bool:
        """Launch Stage 2 content + Chart.js PNG generation for one specific idea."""
        with self._lock:
            if idea_id in self._generating_ids:
                return False
            if not self.store.get_idea(idea_id):
                raise KeyError(f"Idea not found: {idea_id}")
            self._generating_ids.add(idea_id)

        cfg = self.store.get_state().config
        stage = req.monetization_stage or cfg.monetization_stage

        def _worker() -> None:
            try:
                settings = self.get_settings()
                generate_content_for_idea(
                    idea_id=idea_id,
                    store=self.store,
                    settings=settings,
                    stage_override=stage,
                    format_override=req.content_format,
                    visual_style=req.visual_style,
                    dry_run=req.dry_run,
                )
            except Exception as exc:
                logger.error("Generation job failed for %s: %s", idea_id, exc)
            finally:
                with self._lock:
                    self._generating_ids.discard(idea_id)

        threading.Thread(target=_worker, name=f"gen-{idea_id}", daemon=True).start()
        return True

    def get_runtime_status(self) -> Dict[str, Any]:
        settings = self.get_settings()
        cfg = self.store.get_state().config
        next_run_iso: Optional[str] = None
        if cfg.enabled:
            if cfg.last_hunt_at:
                last_dt = datetime.fromisoformat(cfg.last_hunt_at.replace("Z", "+00:00"))
                next_run_iso = (last_dt + timedelta(minutes=cfg.interval_minutes)).isoformat()
            else:
                next_run_iso = datetime.now(timezone.utc).isoformat()

        return {
            "hunt_running": self.hunt_running,
            "hunt_started_at": self._hunt_started_at,
            "hunt_step": self._hunt_step,
            "hunt_percent": self._hunt_percent if self.hunt_running else 0,
            "generating_ids": sorted(self._generating_ids),
            "gemini_configured": bool(settings.gemini_api_key),
            "gemini_model": settings.gemini_model,
            "x_publish_configured": all(
                [
                    settings.x_api_key,
                    settings.x_api_secret,
                    settings.x_access_token,
                    settings.x_access_token_secret,
                ]
            ),
            "next_auto_hunt_at": next_run_iso,
            "brand": load_brand_config().model_dump(),
        }


def _to_media_url(png_path: Optional[str], drafts_dir: Path) -> Optional[str]:
    """Convert an absolute/relative PNG path inside ``data/drafts/`` to a ``/media/...`` URL."""
    if not png_path:
        return None
    p = Path(png_path)
    if not p.exists():
        return None
    try:
        rel = p.resolve().relative_to(drafts_dir.resolve())
        return f"/media/{rel.as_posix()}"
    except Exception:
        return f"/media/{p.parent.name}/{p.name}"


def create_app(
    store_path: str | Path = DEFAULT_STORE_PATH,
    settings: Optional[Settings] = None,
    enable_scheduler: bool = True,
) -> FastAPI:
    """Create and configure the Personal Monetizer Mission Control FastAPI app."""
    store = PipelineStore(store_path=store_path)
    manager = JobManager(store=store, settings=settings)

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        if enable_scheduler:
            manager.start_scheduler()
        yield
        manager.stop_scheduler()

    app = FastAPI(title="Personal Monetizer — Workflow Studio", lifespan=lifespan)
    app.state.store = store
    app.state.manager = manager

    studio_user = os.getenv("STUDIO_USERNAME", "admin").strip()
    studio_pass = os.getenv("STUDIO_PASSWORD", "").strip()
    if studio_pass:

        @app.middleware("http")
        async def basic_auth_guard(request: Request, call_next):
            auth = request.headers.get("Authorization", "")
            authorized = False
            if auth.startswith("Basic "):
                try:
                    decoded = base64.b64decode(auth[6:]).decode("utf-8")
                    req_user, req_pass = decoded.split(":", 1)
                    authorized = secrets.compare_digest(req_user, studio_user) and secrets.compare_digest(
                        req_pass, studio_pass
                    )
                except Exception:
                    authorized = False
            if not authorized:
                return Response(
                    content="Authentication required",
                    status_code=401,
                    headers={"WWW-Authenticate": 'Basic realm="Personal Monetizer Studio"'},
                )
            return await call_next(request)

    @app.get("/", response_class=HTMLResponse)
    def serve_dashboard() -> HTMLResponse:
        index_file = STATIC_DIR / "index.html"
        if not index_file.exists():
            return HTMLResponse("<h1>Dashboard UI not found</h1>", status_code=404)
        return HTMLResponse(index_file.read_text(encoding="utf-8"))

    @app.get("/api/state")
    def get_state() -> Dict[str, Any]:
        state = store.get_state()
        cur_settings = manager.get_settings()
        ideas_payload = []
        for item in state.ideas:
            data = item.model_dump()
            if item.draft and item.draft.visual and item.draft.visual.png_path:
                data["media_url"] = _to_media_url(item.draft.visual.png_path, cur_settings.drafts_dir)
            else:
                data["media_url"] = None
            ideas_payload.append(data)

        return {
            "updated_at": state.updated_at,
            "config": state.config.model_dump(),
            "ideas": ideas_payload,
            "activity_log": [e.model_dump() for e in state.activity_log],
            "runtime": manager.get_runtime_status(),
        }

    @app.put("/api/config")
    def update_config(req: ConfigUpdateRequest) -> Dict[str, Any]:
        updated = store.update_config(req.model_dump(exclude_none=True))
        state_txt = "ON" if updated.enabled else "OFF"
        store.add_activity(
            f"Settings updated: Auto-Hunt {state_txt} (every {updated.interval_minutes}m, "
            f"target {updated.target_ideas} ideas >= {updated.min_quality_score}/10, "
            f"freshness {updated.freshness_days}d)."
        )
        return {"config": updated.model_dump(), "runtime": manager.get_runtime_status()}

    @app.post("/api/hunt")
    def trigger_hunt(req: HuntRequest) -> Dict[str, Any]:
        started = manager.start_hunt(req)
        if not started:
            raise HTTPException(status_code=409, detail="An Idea Hunt is already running.")
        return {"started": True, "runtime": manager.get_runtime_status()}

    @app.post("/api/hunt/stop")
    def stop_hunt() -> Dict[str, Any]:
        stopped = manager.stop_hunt()
        return {"stopped": stopped, "runtime": manager.get_runtime_status()}

    @app.post("/api/ideas/{idea_id}/generate")
    def trigger_generation(idea_id: str, req: GenerateRequest) -> Dict[str, Any]:
        try:
            started = manager.start_generation(idea_id, req)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        if not started:
            raise HTTPException(status_code=409, detail="Generation already running for this idea.")
        return {"started": True, "idea_id": idea_id}

    @app.post("/api/ideas/{idea_id}/status")
    def set_idea_status(idea_id: str, req: StatusUpdateRequest) -> Dict[str, Any]:
        if req.status not in {"queued", "ready", "published", "archived"}:
            raise HTTPException(status_code=400, detail="Invalid status.")
        updated = store.update_idea_status(idea_id, req.status)  # type: ignore[arg-type]
        if not updated:
            raise HTTPException(status_code=404, detail="Idea not found.")
        store.add_activity(f"Marked '{updated.topic.title[:60]}' as {req.status}.")
        return {"idea": updated.model_dump()}

    @app.patch("/api/ideas/{idea_id}/draft")
    def update_idea_draft(idea_id: str, req: DraftUpdateRequest) -> Dict[str, Any]:
        updated = store.update_idea_draft_copy(
            idea_id=idea_id,
            tweets=req.tweets,
            substack_article_markdown=req.substack_article_markdown,
            subscriber_only_bonus=req.subscriber_only_bonus,
        )
        if not updated:
            raise HTTPException(status_code=404, detail="Idea or generated draft not found.")
        store.add_activity(f"Saved manual copy edits for '{updated.topic.title[:60]}'.")
        return {"idea": updated.model_dump()}

    @app.delete("/api/ideas/{idea_id}")
    def remove_idea(idea_id: str) -> Dict[str, Any]:
        deleted = store.delete_idea(idea_id)
        if not deleted:
            raise HTTPException(status_code=404, detail="Idea not found.")
        return {"deleted": True, "idea_id": idea_id}

    @app.post("/api/ideas/{idea_id}/publish-x")
    def publish_idea_to_x(idea_id: str) -> Dict[str, Any]:
        idea = store.get_idea(idea_id)
        if not idea or not idea.draft:
            raise HTTPException(status_code=404, detail="Generated draft not found for this idea.")
        cur_settings = manager.get_settings()
        try:
            tweet_ids = publish_draft_to_x(idea.draft, cur_settings)
            store.update_idea_status(idea_id, "published")
            store.add_activity(f"Published '{idea.topic.title[:55]}' directly to X ({len(tweet_ids)} tweets).")
            return {"published": True, "tweet_ids": tweet_ids}
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/media/{date_slug}/{filename}")
    def serve_media(date_slug: str, filename: str) -> FileResponse:
        cur_settings = manager.get_settings()
        safe_path = (cur_settings.drafts_dir / date_slug / filename).resolve()
        drafts_root = cur_settings.drafts_dir.resolve()
        if not str(safe_path).startswith(str(drafts_root)) or not safe_path.is_file():
            raise HTTPException(status_code=404, detail="Media asset not found.")
        return FileResponse(safe_path, media_type="image/png")

    return app


app = create_app()


def main() -> None:
    """Launch the Workflow Studio web server (local or VPS)."""
    import uvicorn

    host = os.getenv("STUDIO_HOST", "127.0.0.1")
    port = int(os.getenv("STUDIO_PORT", "8000"))
    logger.info("Launching Personal Monetizer Workflow Studio at http://%s:%d", host, port)
    uvicorn.run("src.web.app:app", host=host, port=port, reload=False)


if __name__ == "__main__":
    main()
