"""FastAPI Multi-Account Workflow Studio backend for Personal Monetizer.

Supports managing multiple independent X + Substack publications (e.g. Finance, Cybersecurity)
from a single control center:
- Isolated Idea Queues, Drafts, History, Sources, and API credential env mappings per account.
- Stage 1: On-demand & scheduled Auto-Hunt across all active accounts with early-stopping.
- Stage 2: Single-click content + human Apache ECharts PNG + Fact-Check + 10/10 Quality Agent.
- Inline draft editing (`PATCH /api/ideas/{id}/draft`) and full UI account configuration.
"""

from __future__ import annotations

import base64
import os
import secrets
import threading
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Set

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse, HTMLResponse, Response
from pydantic import BaseModel, Field

from src.engine import generate_content_for_idea, hunt_ideas
from src.main import _build_demo_posts
from src.processors.models import ContentFormat, VisualStyle
from src.publishers.x_publisher import publish_draft_to_x
from src.utils.accounts import (
    DEFAULT_ACCOUNTS_PATH,
    FLAGSHIP_ACCOUNT_ID,
    AccountProfile,
    AccountRegistry,
    account_credentials_status,
    resolve_account_paths,
    resolve_account_settings,
    slugify_account_id,
)
from src.utils.config import DATA_DIR, MonetizationStage, Settings, load_settings
from src.utils.logger import get_logger
from src.utils.pipeline_store import DEFAULT_STORE_PATH, PipelineStore

logger = get_logger(__name__)

STATIC_DIR = Path(__file__).resolve().parent / "static"


class HuntRequest(BaseModel):
    """Payload to launch an immediate Idea Hunt job."""

    account_id: Optional[str] = None
    target_ideas: Optional[int] = Field(default=None, ge=1, le=6)
    min_quality_score: Optional[int] = Field(default=None, ge=6, le=10)
    freshness_days: Optional[int] = Field(default=None, ge=1, le=14)
    enable_last30days: Optional[bool] = None
    preferred_sources: Optional[List[str]] = None
    dry_run: bool = False
    demo_mode: bool = False


class GenerateRequest(BaseModel):
    """Payload to trigger Stage 2 generation for one queued idea."""

    account_id: Optional[str] = None
    monetization_stage: Optional[MonetizationStage] = None
    content_format: Optional[ContentFormat] = None
    visual_style: VisualStyle = "auto"
    dry_run: bool = False


class StatusUpdateRequest(BaseModel):
    """Payload to mark an idea as published, archived, or queued."""

    status: str


class DraftUpdateRequest(BaseModel):
    """Payload to save inline user edits to tweets, X Article, Substack, or bonus."""

    tweets: Optional[List[str]] = None
    x_article_markdown: Optional[str] = None
    substack_article_markdown: Optional[str] = None
    subscriber_only_bonus: Optional[str] = None


class ConfigUpdateRequest(BaseModel):
    """Payload to update Auto-Hunt scheduler and pipeline defaults for an account."""

    enabled: Optional[bool] = None
    interval_minutes: Optional[int] = Field(default=None, ge=15, le=1440)
    target_ideas: Optional[int] = Field(default=None, ge=1, le=6)
    min_quality_score: Optional[int] = Field(default=None, ge=6, le=10)
    freshness_days: Optional[int] = Field(default=None, ge=1, le=14)
    monetization_stage: Optional[MonetizationStage] = None
    enable_last30days: Optional[bool] = None
    preferred_sources: Optional[List[str]] = None


class JobManager:
    """Manages per-account background Idea Hunt, generation jobs, and multi-account Auto-Hunt."""

    def __init__(
        self,
        registry: AccountRegistry,
        base_data_dir: Path = DATA_DIR,
        flagship_store_override: Optional[Path] = None,
        settings: Optional[Settings] = None,
    ) -> None:
        self.registry = registry
        self.base_data_dir = Path(base_data_dir)
        self._flagship_store_override = Path(flagship_store_override) if flagship_store_override else None
        self._settings_override = settings
        self._lock = threading.Lock()
        self._stores: Dict[str, PipelineStore] = {}
        self._hunt_threads: Dict[str, threading.Thread] = {}
        self._hunt_cancels: Dict[str, threading.Event] = {}
        self._hunt_meta: Dict[str, Dict[str, Any]] = {}
        self._generating_ids: Dict[str, Set[str]] = {}
        self._scheduler_stop = threading.Event()
        self._scheduler_thread: Optional[threading.Thread] = None

    def get_base_settings(self) -> Settings:
        return self._settings_override or load_settings()

    def get_account(self, account_id: Optional[str] = None) -> AccountProfile:
        return self.registry.get_account(account_id)

    def get_store(self, account_id: Optional[str] = None) -> PipelineStore:
        acct = self.get_account(account_id)
        with self._lock:
            if acct.account_id not in self._stores:
                if acct.account_id == FLAGSHIP_ACCOUNT_ID and self._flagship_store_override:
                    store_path = self._flagship_store_override
                else:
                    store_path, _, _ = resolve_account_paths(acct.account_id, base_data_dir=self.base_data_dir)
                self._stores[acct.account_id] = PipelineStore(store_path=store_path)
            return self._stores[acct.account_id]

    def get_account_settings(self, account_id: Optional[str] = None) -> Settings:
        acct = self.get_account(account_id)
        base = self.get_base_settings()
        return resolve_account_settings(acct, base, base_data_dir=self.base_data_dir)

    def is_hunt_running(self, account_id: str) -> bool:
        t = self._hunt_threads.get(account_id)
        return t is not None and t.is_alive()

    def start_scheduler(self) -> None:
        if self._scheduler_thread and self._scheduler_thread.is_alive():
            return
        self._scheduler_stop.clear()
        self._scheduler_thread = threading.Thread(
            target=self._auto_hunt_loop,
            name="multi-account-auto-hunt",
            daemon=True,
        )
        self._scheduler_thread.start()

    def stop_scheduler(self) -> None:
        self._scheduler_stop.set()
        for ev in self._hunt_cancels.values():
            ev.set()

    def _auto_hunt_loop(self) -> None:
        while not self._scheduler_stop.wait(timeout=30.0):
            for acct in self.registry.list_accounts():
                try:
                    store = self.get_store(acct.account_id)
                    cfg = store.get_state().config
                    if not cfg.enabled or self.is_hunt_running(acct.account_id):
                        continue

                    due = True
                    if cfg.last_hunt_at:
                        last_dt = datetime.fromisoformat(cfg.last_hunt_at.replace("Z", "+00:00"))
                        due = datetime.now(timezone.utc) >= last_dt + timedelta(minutes=cfg.interval_minutes)

                    if due:
                        settings = self.get_account_settings(acct.account_id)
                        if not settings.gemini_api_key:
                            store.add_activity(
                                "Auto-Hunt skipped: GEMINI_API_KEY not configured in .env.",
                                level="warning",
                            )
                            continue
                        store.add_activity(
                            f"Auto-Hunt triggered for {acct.name} (every {cfg.interval_minutes} min)."
                        )
                        self.start_hunt(HuntRequest(account_id=acct.account_id), account_id=acct.account_id)
                except Exception as exc:
                    logger.warning("Auto-Hunt check failed for %s: %s", acct.account_id, exc)

    def start_hunt(self, req: HuntRequest, account_id: Optional[str] = None) -> bool:
        acct = self.get_account(account_id or req.account_id)
        aid = acct.account_id
        store = self.get_store(aid)

        with self._lock:
            if self.is_hunt_running(aid):
                return False
            cancel_ev = threading.Event()
            self._hunt_cancels[aid] = cancel_ev
            self._hunt_meta[aid] = {
                "started_at": datetime.now(timezone.utc).isoformat(),
                "step": f"Scraping parallèle ({acct.name})...",
                "percent": 12,
            }

            cfg = store.get_state().config
            target = req.target_ideas or cfg.target_ideas
            min_score = req.min_quality_score or cfg.min_quality_score
            freshness = req.freshness_days or cfg.freshness_days
            use_l30 = cfg.enable_last30days if req.enable_last30days is None else req.enable_last30days
            pref_sources = (
                req.preferred_sources
                if req.preferred_sources is not None
                else (cfg.preferred_sources or acct.sources.preferred_sources)
            )

            def _on_progress(msg: str) -> None:
                meta = self._hunt_meta.setdefault(aid, {})
                meta["step"] = msg
                low = msg.lower()
                cur = int(meta.get("percent", 12))
                if "scraping" in low or "source " in low:
                    meta["percent"] = max(cur, 30)
                elif "ready for quality gate" in low:
                    meta["percent"] = max(cur, 48)
                elif "reviewing batch" in low:
                    meta["percent"] = max(cur, 68)
                elif "approved (" in low:
                    meta["percent"] = max(cur, 84)
                elif "early-stop" in low or "queued" in low:
                    meta["percent"] = 96

            def _worker() -> None:
                try:
                    settings = self.get_account_settings(aid)
                    demo_posts = _build_demo_posts() if req.demo_mode else None
                    hunt_ideas(
                        store=store,
                        settings=settings,
                        target_ideas=target,
                        min_quality_score=min_score,
                        freshness_days=freshness,
                        enable_last30days=use_l30,
                        preferred_sources=pref_sources,
                        account=acct,
                        dry_run=req.dry_run or req.demo_mode,
                        demo_posts=demo_posts,
                        cancel_event=cancel_ev,
                        on_progress=_on_progress,
                    )
                    self._hunt_meta.setdefault(aid, {})["percent"] = 100
                except Exception as exc:
                    logger.error("Idea hunt failed for %s: %s", aid, exc)
                    store.add_activity(f"Idea hunt error: {exc}", level="error")
                finally:
                    self._hunt_meta.setdefault(aid, {})["started_at"] = None

            t = threading.Thread(target=_worker, name=f"hunt-{aid}", daemon=True)
            self._hunt_threads[aid] = t
            t.start()
            return True

    def stop_hunt(self, account_id: Optional[str] = None) -> bool:
        acct = self.get_account(account_id)
        aid = acct.account_id
        if not self.is_hunt_running(aid):
            return False
        ev = self._hunt_cancels.get(aid)
        if ev:
            ev.set()
        self.get_store(aid).add_activity("Stop requested by user — halting current Idea Hunt...", level="warning")
        return True

    def start_generation(self, idea_id: str, req: GenerateRequest, account_id: Optional[str] = None) -> bool:
        acct = self.get_account(account_id or req.account_id)
        aid = acct.account_id
        store = self.get_store(aid)

        with self._lock:
            gen_set = self._generating_ids.setdefault(aid, set())
            if idea_id in gen_set:
                return False
            if not store.get_idea(idea_id):
                raise KeyError(f"Idea not found: {idea_id}")
            gen_set.add(idea_id)

        cfg = store.get_state().config
        stage = req.monetization_stage or cfg.monetization_stage or acct.monetization_stage

        def _worker() -> None:
            try:
                settings = self.get_account_settings(aid)
                generate_content_for_idea(
                    idea_id=idea_id,
                    store=store,
                    settings=settings,
                    stage_override=stage,
                    format_override=req.content_format,
                    visual_style=req.visual_style,
                    account=acct,
                    dry_run=req.dry_run,
                )
            except Exception as exc:
                logger.error("Generation failed for %s (%s): %s", idea_id, aid, exc)
            finally:
                with self._lock:
                    self._generating_ids.setdefault(aid, set()).discard(idea_id)

        threading.Thread(target=_worker, name=f"gen-{aid}-{idea_id}", daemon=True).start()
        return True

    def get_runtime_status(self, account_id: Optional[str] = None) -> Dict[str, Any]:
        acct = self.get_account(account_id)
        aid = acct.account_id
        settings = self.get_account_settings(aid)
        cfg = self.get_store(aid).get_state().config
        meta = self._hunt_meta.get(aid, {})
        running = self.is_hunt_running(aid)

        next_run_iso: Optional[str] = None
        if cfg.enabled:
            if cfg.last_hunt_at:
                last_dt = datetime.fromisoformat(cfg.last_hunt_at.replace("Z", "+00:00"))
                next_run_iso = (last_dt + timedelta(minutes=cfg.interval_minutes)).isoformat()
            else:
                next_run_iso = datetime.now(timezone.utc).isoformat()

        cred_status = account_credentials_status(acct, self.get_base_settings())
        return {
            "account_id": aid,
            "hunt_running": running,
            "hunt_started_at": meta.get("started_at") if running else None,
            "hunt_step": meta.get("step", ""),
            "hunt_percent": int(meta.get("percent", 0)) if running else 0,
            "generating_ids": sorted(self._generating_ids.get(aid, set())),
            "gemini_configured": bool(settings.gemini_api_key),
            "gemini_model": settings.gemini_model,
            "x_publish_configured": cred_status["x_publish_configured"],
            "credentials_status": cred_status,
            "next_auto_hunt_at": next_run_iso,
            "brand": {
                "name": acct.name,
                "handle": acct.handle,
                "niche": acct.niche,
                "language": acct.language,
                "accent_color": acct.accent_color,
                "default_visual_style": acct.default_visual_style,
            },
        }


def _to_media_url(png_path: Optional[str], drafts_dir: Path, account_id: str) -> Optional[str]:
    if not png_path:
        return None
    p = Path(png_path)
    if not p.exists():
        return None
    try:
        rel = p.resolve().relative_to(drafts_dir.resolve()).as_posix()
    except Exception:
        rel = f"{p.parent.name}/{p.name}"
    if account_id == FLAGSHIP_ACCOUNT_ID:
        return f"/media/{rel}"
    return f"/media/accounts/{account_id}/{rel}"


def create_app(
    store_path: str | Path = DEFAULT_STORE_PATH,
    settings: Optional[Settings] = None,
    accounts_path: str | Path = DEFAULT_ACCOUNTS_PATH,
    enable_scheduler: bool = True,
) -> FastAPI:
    """Create and configure the Multi-Account Workflow Studio FastAPI app."""
    store_p = Path(store_path)
    base_data_dir = store_p.parent if store_p != DEFAULT_STORE_PATH else DATA_DIR
    registry = AccountRegistry(path=accounts_path)
    manager = JobManager(
        registry=registry,
        base_data_dir=base_data_dir,
        flagship_store_override=store_p,
        settings=settings,
    )

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        if enable_scheduler:
            manager.start_scheduler()
        yield
        manager.stop_scheduler()

    app = FastAPI(title="Personal Monetizer — Multi-Account Workflow Studio", lifespan=lifespan)
    app.state.registry = registry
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

    def _serialize_accounts() -> List[Dict[str, Any]]:
        base = manager.get_base_settings()
        out = []
        for acct in registry.list_accounts():
            row = acct.model_dump()
            row["credentials_status"] = account_credentials_status(acct, base)
            out.append(row)
        return out

    @app.get("/api/accounts")
    def list_accounts() -> Dict[str, Any]:
        return {
            "default_account_id": registry.get_default_account_id(),
            "accounts": _serialize_accounts(),
        }

    @app.post("/api/accounts")
    def create_account(profile: AccountProfile) -> Dict[str, Any]:
        clean = profile.model_copy(
            update={"account_id": slugify_account_id(profile.account_id or profile.name)}
        )
        saved = registry.upsert_account(clean)
        manager.get_store(saved.account_id).add_activity(
            f"Account '{saved.name}' ({saved.handle}) configured in Workflow Studio."
        )
        return {"account": saved.model_dump(), "accounts": _serialize_accounts()}

    @app.put("/api/accounts/{account_id}")
    def update_account(account_id: str, profile: AccountProfile) -> Dict[str, Any]:
        saved = registry.upsert_account(profile.model_copy(update={"account_id": account_id}))
        manager.get_store(saved.account_id).add_activity(
            f"Updated account settings & API mapping for '{saved.name}'."
        )
        return {"account": saved.model_dump(), "accounts": _serialize_accounts()}

    @app.delete("/api/accounts/{account_id}")
    def remove_account(account_id: str) -> Dict[str, Any]:
        deleted = registry.delete_account(account_id)
        if not deleted:
            raise HTTPException(
                status_code=400,
                detail="Cannot delete the primary flagship account or unknown account.",
            )
        return {"deleted": True, "accounts": _serialize_accounts()}

    @app.get("/api/state")
    def get_state(account_id: Optional[str] = Query(default=None)) -> Dict[str, Any]:
        acct = manager.get_account(account_id)
        store = manager.get_store(acct.account_id)
        state = store.get_state()
        cur_settings = manager.get_account_settings(acct.account_id)
        ideas_payload = []
        for item in state.ideas:
            data = item.model_dump()
            if item.draft and item.draft.visual and item.draft.visual.png_path:
                data["media_url"] = _to_media_url(
                    item.draft.visual.png_path,
                    cur_settings.drafts_dir,
                    acct.account_id,
                )
            else:
                data["media_url"] = None
            ideas_payload.append(data)

        return {
            "account_id": acct.account_id,
            "account": acct.model_dump(),
            "accounts": _serialize_accounts(),
            "updated_at": state.updated_at,
            "config": state.config.model_dump(),
            "ideas": ideas_payload,
            "activity_log": [e.model_dump() for e in state.activity_log],
            "runtime": manager.get_runtime_status(acct.account_id),
        }

    @app.put("/api/config")
    def update_config(
        req: ConfigUpdateRequest,
        account_id: Optional[str] = Query(default=None),
    ) -> Dict[str, Any]:
        acct = manager.get_account(account_id)
        store = manager.get_store(acct.account_id)
        updated = store.update_config(req.model_dump(exclude_none=True))
        state_txt = "ON" if updated.enabled else "OFF"
        store.add_activity(
            f"Settings updated ({acct.name}): Auto-Hunt {state_txt} (every {updated.interval_minutes}m, "
            f"target {updated.target_ideas} ideas >= {updated.min_quality_score}/10, freshness {updated.freshness_days}d)."
        )
        return {"config": updated.model_dump(), "runtime": manager.get_runtime_status(acct.account_id)}

    @app.post("/api/hunt")
    def trigger_hunt(
        req: HuntRequest,
        account_id: Optional[str] = Query(default=None),
    ) -> Dict[str, Any]:
        aid = account_id or req.account_id
        started = manager.start_hunt(req, account_id=aid)
        if not started:
            raise HTTPException(status_code=409, detail="An Idea Hunt is already running for this account.")
        return {"started": True, "runtime": manager.get_runtime_status(aid)}

    @app.post("/api/hunt/stop")
    def stop_hunt(account_id: Optional[str] = Query(default=None)) -> Dict[str, Any]:
        stopped = manager.stop_hunt(account_id=account_id)
        return {"stopped": stopped, "runtime": manager.get_runtime_status(account_id)}

    @app.post("/api/ideas/{idea_id}/generate")
    def trigger_generation(
        idea_id: str,
        req: GenerateRequest,
        account_id: Optional[str] = Query(default=None),
    ) -> Dict[str, Any]:
        aid = account_id or req.account_id
        try:
            started = manager.start_generation(idea_id, req, account_id=aid)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        if not started:
            raise HTTPException(status_code=409, detail="Generation already running for this idea.")
        return {"started": True, "idea_id": idea_id}

    @app.post("/api/ideas/{idea_id}/status")
    def set_idea_status(
        idea_id: str,
        req: StatusUpdateRequest,
        account_id: Optional[str] = Query(default=None),
    ) -> Dict[str, Any]:
        if req.status not in {"queued", "ready", "published", "archived"}:
            raise HTTPException(status_code=400, detail="Invalid status.")
        store = manager.get_store(account_id)
        updated = store.update_idea_status(idea_id, req.status)  # type: ignore[arg-type]
        if not updated:
            raise HTTPException(status_code=404, detail="Idea not found.")
        store.add_activity(f"Marked '{updated.topic.title[:60]}' as {req.status}.")
        return {"idea": updated.model_dump()}

    @app.patch("/api/ideas/{idea_id}/draft")
    def update_idea_draft(
        idea_id: str,
        req: DraftUpdateRequest,
        account_id: Optional[str] = Query(default=None),
    ) -> Dict[str, Any]:
        store = manager.get_store(account_id)
        updated = store.update_idea_draft_copy(
            idea_id=idea_id,
            tweets=req.tweets,
            x_article_markdown=req.x_article_markdown,
            substack_article_markdown=req.substack_article_markdown,
            subscriber_only_bonus=req.subscriber_only_bonus,
        )
        if not updated:
            raise HTTPException(status_code=404, detail="Idea or generated draft not found.")
        store.add_activity(f"Saved manual copy edits for '{updated.topic.title[:60]}'.")
        return {"idea": updated.model_dump()}

    @app.delete("/api/ideas/{idea_id}")
    def remove_idea(
        idea_id: str,
        account_id: Optional[str] = Query(default=None),
    ) -> Dict[str, Any]:
        deleted = manager.get_store(account_id).delete_idea(idea_id)
        if not deleted:
            raise HTTPException(status_code=404, detail="Idea not found.")
        return {"deleted": True, "idea_id": idea_id}

    @app.post("/api/ideas/{idea_id}/publish-x")
    def publish_idea_to_x(
        idea_id: str,
        account_id: Optional[str] = Query(default=None),
    ) -> Dict[str, Any]:
        acct = manager.get_account(account_id)
        store = manager.get_store(acct.account_id)
        idea = store.get_idea(idea_id)
        if not idea or not idea.draft:
            raise HTTPException(status_code=404, detail="Generated draft not found for this idea.")
        cur_settings = manager.get_account_settings(acct.account_id)
        try:
            tweet_ids = publish_draft_to_x(idea.draft, cur_settings)
            store.update_idea_status(idea_id, "published")
            store.add_activity(
                f"Published '{idea.topic.title[:55]}' to {acct.handle} ({len(tweet_ids)} tweets)."
            )
            return {"published": True, "tweet_ids": tweet_ids}
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/media/accounts/{account_id}/{date_slug}/{filename}")
    def serve_account_media(account_id: str, date_slug: str, filename: str) -> FileResponse:
        cur_settings = manager.get_account_settings(account_id)
        safe_path = (cur_settings.drafts_dir / date_slug / filename).resolve()
        drafts_root = cur_settings.drafts_dir.resolve()
        if not str(safe_path).startswith(str(drafts_root)) or not safe_path.is_file():
            raise HTTPException(status_code=404, detail="Media asset not found.")
        return FileResponse(safe_path, media_type="image/png")

    @app.get("/media/{date_slug}/{filename}")
    def serve_media(date_slug: str, filename: str) -> FileResponse:
        cur_settings = manager.get_account_settings(FLAGSHIP_ACCOUNT_ID)
        safe_path = (cur_settings.drafts_dir / date_slug / filename).resolve()
        drafts_root = cur_settings.drafts_dir.resolve()
        if not str(safe_path).startswith(str(drafts_root)) or not safe_path.is_file():
            raise HTTPException(status_code=404, detail="Media asset not found.")
        return FileResponse(safe_path, media_type="image/png")

    return app


app = create_app()


def main() -> None:
    """Launch the Multi-Account Workflow Studio web server (local or VPS)."""
    import uvicorn

    host = os.getenv("STUDIO_HOST", "127.0.0.1")
    port = int(os.getenv("STUDIO_PORT", "8000"))
    logger.info("Launching Personal Monetizer Workflow Studio at http://%s:%d", host, port)
    uvicorn.run("src.web.app:app", host=host, port=port, reload=False)


if __name__ == "__main__":
    main()
