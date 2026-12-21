"""FastAPI Multi-Account Workflow Studio backend for Personal Monetizer.

Supports managing multiple independent X + Substack publications from one UI:
- Top-level multi-account registry (`config/accounts.json`) + gitignored chmod-600 SecretsVault (`data/secrets_vault.json`).
- Direct publishing to X (API v2 + PNG chart upload + live URL) and Substack (native draft with paywall).
- Live credential verification (`POST /api/accounts/{id}/test-x` and `/test-substack`).
- Per-account Autopilot (`manual` | `auto_generate` | `auto_publish`) + scheduled post queue (`scheduled_at`).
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
from src.publishers.substack_publisher import (
    publish_draft_to_substack,
    verify_substack_connection,
)
from src.publishers.x_publisher import (
    publish_draft_to_x,
    tweet_url_from_id,
    verify_x_credentials,
)
from src.utils.accounts import (
    DEFAULT_ACCOUNTS_PATH,
    FLAGSHIP_ACCOUNT_ID,
    AccountProfile,
    AccountRegistry,
    account_credentials_status,
    resolve_account_paths,
    resolve_account_settings,
    resolve_substack_cookie,
    slugify_account_id,
)
from src.utils.config import DATA_DIR, MonetizationStage, Settings, load_settings
from src.utils.logger import get_logger
from src.utils.pipeline_store import DEFAULT_STORE_PATH, PipelineStore
from src.utils.secrets_vault import DEFAULT_VAULT_PATH, SecretsVault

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
    auto_chain_generate: bool = False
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
    """Payload to mark an idea as published, archived, scheduled, or queued."""

    status: str
    published_x_url: Optional[str] = None


class ScheduleRequest(BaseModel):
    """Payload to schedule a ready draft for automatic publishing (or clear schedule)."""

    scheduled_at: Optional[str] = None


class DraftUpdateRequest(BaseModel):
    """Payload to save inline user edits to tweets, X Article, Substack, or bonus."""

    tweets: Optional[List[str]] = None
    x_article_markdown: Optional[str] = None
    substack_article_markdown: Optional[str] = None
    subscriber_only_bonus: Optional[str] = None


class AccountSecretsUpdateRequest(BaseModel):
    """Payload to store per-account X API & Substack credentials in the local chmod-600 vault."""

    x_api_key: Optional[str] = None
    x_api_secret: Optional[str] = None
    x_access_token: Optional[str] = None
    x_access_token_secret: Optional[str] = None
    x_bearer_token: Optional[str] = None
    substack_sid_cookie: Optional[str] = None
    webhook_url: Optional[str] = None
    clear_fields: List[str] = Field(default_factory=list)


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
    """Manages per-account hunts, generation, Autopilot chaining, and scheduled publishing."""

    def __init__(
        self,
        registry: AccountRegistry,
        vault: SecretsVault,
        base_data_dir: Path = DATA_DIR,
        flagship_store_override: Optional[Path] = None,
        settings: Optional[Settings] = None,
    ) -> None:
        self.registry = registry
        self.vault = vault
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
        return resolve_account_settings(
            acct,
            base,
            base_data_dir=self.base_data_dir,
            vault=self.vault,
        )

    def is_hunt_running(self, account_id: str) -> bool:
        t = self._hunt_threads.get(account_id)
        return t is not None and t.is_alive()

    def start_scheduler(self) -> None:
        if self._scheduler_thread and self._scheduler_thread.is_alive():
            return
        self._scheduler_stop.clear()
        self._scheduler_thread = threading.Thread(
            target=self._automation_loop,
            name="multi-account-autopilot",
            daemon=True,
        )
        self._scheduler_thread.start()

    def stop_scheduler(self) -> None:
        self._scheduler_stop.set()
        for ev in self._hunt_cancels.values():
            ev.set()

    def publish_idea_everywhere(
        self,
        account_id: str,
        idea_id: str,
        include_x: bool = True,
        include_substack: bool = False,
    ) -> Dict[str, Any]:
        """Publish an idea's ready draft to X and/or Substack and record live links."""
        acct = self.get_account(account_id)
        store = self.get_store(acct.account_id)
        idea = store.get_idea(idea_id)
        if not idea or not idea.draft:
            raise KeyError("Generated draft not found for this idea.")

        cur_settings = self.get_account_settings(acct.account_id)
        x_url: Optional[str] = None
        tweet_ids: List[str] = []
        sub_url: Optional[str] = None

        if include_x:
            tweet_ids = publish_draft_to_x(idea.draft, cur_settings)
            if tweet_ids:
                x_url = tweet_url_from_id(tweet_ids[0], acct.handle)

        if include_substack:
            sid = resolve_substack_cookie(acct, vault=self.vault)
            pub_url = acct.credentials.substack_publication_url
            if pub_url and sid:
                sub_res = publish_draft_to_substack(idea.draft, pub_url, sid)
                sub_url = sub_res.get("edit_url")
            elif not include_x:
                raise ValueError("URL Substack et cookie substack.sid requis dans Comptes & API.")

        now_iso = datetime.now(timezone.utc).isoformat()
        store.update_idea_status(
            idea_id,
            "published" if include_x else idea.status,
            clear_schedule=include_x,
            published_at=now_iso if include_x else idea.published_at,
            published_x_url=x_url or idea.published_x_url,
            published_substack_url=sub_url or idea.published_substack_url,
            error_message=None,
        )

        msg_parts = []
        if x_url:
            msg_parts.append(f"X ({len(tweet_ids)} tweet(s))")
        if sub_url:
            msg_parts.append("brouillon Substack")
        store.add_activity(
            f"Publié '{idea.topic.title[:55]}' sur {' + '.join(msg_parts) or acct.handle}."
        )
        return {
            "published": True,
            "tweet_ids": tweet_ids,
            "published_x_url": x_url,
            "published_substack_url": sub_url,
        }

    def _maybe_auto_publish(self, acct: AccountProfile, idea_id: str) -> None:
        """If account is in ``auto_publish`` mode and quality meets the bar, publish automatically."""
        if acct.automation.mode != "auto_publish":
            return
        store = self.get_store(acct.account_id)
        idea = store.get_idea(idea_id)
        if not idea or not idea.draft or idea.status != "ready":
            return

        if store.count_published_today() >= acct.automation.max_posts_per_day:
            store.add_activity(
                f"Pilote auto : limite quotidienne atteinte ({acct.automation.max_posts_per_day}/jour) pour {acct.name}.",
                level="warning",
            )
            return

        fc = idea.draft.fact_check
        cr = idea.draft.critic_review
        score = cr.overall_score if cr else 0.0
        fact_ok = (fc is None) or (fc.status == "VERIFIED")
        cred = account_credentials_status(acct, self.get_base_settings(), vault=self.vault)

        if not fact_ok or score < acct.automation.min_auto_publish_score:
            store.add_activity(
                f"Pilote auto : brouillon gardé en Studio pour relecture "
                f"(Critic {score:.1f}/10 < {acct.automation.min_auto_publish_score}, Fact-Check {fc.status if fc else 'N/A'}).",
                level="warning",
            )
            return

        if not cred["x_publish_configured"]:
            store.add_activity(
                f"Pilote auto : clés API X manquantes pour {acct.name} — brouillon prêt en Studio.",
                level="warning",
            )
            return

        try:
            self.publish_idea_everywhere(
                acct.account_id,
                idea_id,
                include_x=True,
                include_substack=acct.automation.auto_publish_substack and cred["substack_publish_configured"],
            )
        except Exception as exc:
            store.add_activity(f"Pilote auto : échec publication X ({exc}).", level="error")

    def _automation_loop(self) -> None:
        """Every 30s across all accounts: run due scheduled posts AND due Auto-Hunt/Autopilot jobs."""
        while not self._scheduler_stop.wait(timeout=30.0):
            now = datetime.now(timezone.utc)
            for acct in self.registry.list_accounts():
                try:
                    store = self.get_store(acct.account_id)
                    state = store.get_state()

                    # 1. Publish due scheduled drafts
                    for item in state.ideas:
                        if item.status != "scheduled" or not item.scheduled_at or not item.draft:
                            continue
                        try:
                            due_dt = datetime.fromisoformat(item.scheduled_at.replace("Z", "+00:00"))
                        except ValueError:
                            continue
                        if now >= due_dt:
                            cred = account_credentials_status(acct, self.get_base_settings(), vault=self.vault)
                            if not cred["x_publish_configured"]:
                                store.update_idea_status(
                                    item.idea_id,
                                    "ready",
                                    clear_schedule=True,
                                    error_message="Publication programmée annulée : clés API X non configurées.",
                                )
                                continue
                            try:
                                self.publish_idea_everywhere(
                                    acct.account_id,
                                    item.idea_id,
                                    include_x=True,
                                    include_substack=acct.automation.auto_publish_substack
                                    and cred["substack_publish_configured"],
                                )
                            except Exception as exc:
                                store.update_idea_status(
                                    item.idea_id,
                                    "ready",
                                    clear_schedule=True,
                                    error_message=f"Échec publication programmée : {exc}",
                                )

                    # 2. Trigger due Auto-Hunt (+ optional Auto-Generate / Auto-Publish chain)
                    cfg = state.config
                    if not cfg.enabled or self.is_hunt_running(acct.account_id):
                        continue

                    due = True
                    if cfg.last_hunt_at:
                        last_dt = datetime.fromisoformat(cfg.last_hunt_at.replace("Z", "+00:00"))
                        due = now >= last_dt + timedelta(minutes=cfg.interval_minutes)

                    if due:
                        settings = self.get_account_settings(acct.account_id)
                        if not settings.gemini_api_key:
                            store.add_activity(
                                "Auto-Hunt ignoré : GEMINI_API_KEY manquant dans .env.",
                                level="warning",
                            )
                            continue
                        chain = acct.automation.mode in {"auto_generate", "auto_publish"}
                        store.add_activity(
                            f"Auto-Hunt déclenché pour {acct.name} (mode={acct.automation.mode})."
                        )
                        self.start_hunt(
                            HuntRequest(account_id=acct.account_id, auto_chain_generate=chain),
                            account_id=acct.account_id,
                        )
                except Exception as exc:
                    logger.warning("Automation loop check failed for %s: %s", acct.account_id, exc)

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
            should_chain = req.auto_chain_generate or acct.automation.mode in {"auto_generate", "auto_publish"}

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
                    added = hunt_ideas(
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

                    if should_chain and added and not cancel_ev.is_set():
                        for idea in added:
                            if cancel_ev.is_set():
                                break
                            self.start_generation(
                                idea.idea_id,
                                GenerateRequest(
                                    account_id=aid,
                                    visual_style=acct.default_visual_style,
                                    dry_run=req.dry_run or req.demo_mode,
                                ),
                                account_id=aid,
                                allow_autopublish=not (req.dry_run or req.demo_mode),
                            )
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
        self.get_store(aid).add_activity("Arrêt demandé par l'utilisateur...", level="warning")
        return True

    def start_generation(
        self,
        idea_id: str,
        req: GenerateRequest,
        account_id: Optional[str] = None,
        allow_autopublish: bool = False,
    ) -> bool:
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
                if allow_autopublish:
                    self._maybe_auto_publish(acct, idea_id)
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

        cred_status = account_credentials_status(acct, self.get_base_settings(), vault=self.vault)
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
            "substack_publish_configured": cred_status["substack_publish_configured"],
            "credentials_status": cred_status,
            "automation": acct.automation.model_dump(),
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
    vault_path: Optional[str | Path] = None,
    enable_scheduler: bool = True,
) -> FastAPI:
    """Create and configure the Multi-Account Workflow Studio FastAPI app."""
    store_p = Path(store_path)
    base_data_dir = store_p.parent if store_p != DEFAULT_STORE_PATH else DATA_DIR
    resolved_vault_path = Path(vault_path) if vault_path else (base_data_dir / "secrets_vault.json")
    registry = AccountRegistry(path=accounts_path)
    vault = SecretsVault(path=resolved_vault_path)
    manager = JobManager(
        registry=registry,
        vault=vault,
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
    app.state.vault = vault
    app.state.manager = manager

    @app.middleware("http")
    async def same_origin_guard(request: Request, call_next):
        """Blocks cross-site form posts (CSRF) on every mutating route."""
        if request.method not in {"GET", "HEAD", "OPTIONS"}:
            origin = request.headers.get("origin") or request.headers.get("referer") or ""
            if origin:
                from urllib.parse import urlparse

                if urlparse(origin).netloc != request.headers.get("host", ""):
                    return Response(content="Cross-site request blocked", status_code=403)
            elif request.headers.get("sec-fetch-site") not in (None, "same-origin", "none"):
                return Response(content="Cross-site request blocked", status_code=403)
        return await call_next(request)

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

    @app.get("/{asset}", include_in_schema=False)
    def serve_pwa_asset(asset: str) -> Response:
        """Manifest, service worker and icons that make the Studio installable on a phone."""
        media_types = {
            "manifest.webmanifest": "application/manifest+json",
            "sw.js": "application/javascript",
            "icon-192.png": "image/png",
            "icon-512.png": "image/png",
        }
        if asset not in media_types or not (STATIC_DIR / asset).is_file():
            return Response(status_code=404)
        return Response((STATIC_DIR / asset).read_bytes(), media_type=media_types[asset])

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
            row["credentials_status"] = account_credentials_status(acct, base, vault=vault)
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
            f"Compte '{saved.name}' ({saved.handle}) créé dans Workflow Studio."
        )
        return {"account": saved.model_dump(), "accounts": _serialize_accounts()}

    @app.put("/api/accounts/{account_id}")
    def update_account(account_id: str, profile: AccountProfile) -> Dict[str, Any]:
        saved = registry.upsert_account(profile.model_copy(update={"account_id": account_id}))
        manager.get_store(saved.account_id).add_activity(
            f"Paramètres & automatisation mis à jour pour '{saved.name}'."
        )
        return {"account": saved.model_dump(), "accounts": _serialize_accounts()}

    @app.put("/api/accounts/{account_id}/secrets")
    def save_account_secrets(account_id: str, req: AccountSecretsUpdateRequest) -> Dict[str, Any]:
        acct = manager.get_account(account_id)
        masked = vault.set_account_secrets(
            acct.account_id,
            req.model_dump(exclude={"clear_fields"}),
            clear_fields=req.clear_fields,
        )
        manager.get_store(acct.account_id).add_activity(
            f"Clés API enregistrées localement (coffre sécurisé) pour '{acct.name}'."
        )
        return {
            "account_id": acct.account_id,
            "masked_secrets": masked,
            "credentials_status": account_credentials_status(acct, manager.get_base_settings(), vault=vault),
            "accounts": _serialize_accounts(),
        }

    @app.post("/api/accounts/{account_id}/test-x")
    def test_account_x(account_id: str) -> Dict[str, Any]:
        cur_settings = manager.get_account_settings(account_id)
        try:
            user = verify_x_credentials(cur_settings)
            return {"connected": True, "user": user}
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/accounts/{account_id}/test-substack")
    def test_account_substack(account_id: str) -> Dict[str, Any]:
        acct = manager.get_account(account_id)
        sid = resolve_substack_cookie(acct, vault=vault) or ""
        try:
            res = verify_substack_connection(acct.credentials.substack_publication_url, sid)
            return res
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.delete("/api/accounts/{account_id}")
    def remove_account(account_id: str) -> Dict[str, Any]:
        deleted = registry.delete_account(account_id)
        if not deleted:
            raise HTTPException(
                status_code=400,
                detail="Impossible de supprimer le compte principal ou compte introuvable.",
            )
        vault.clear_account_secrets(account_id)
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
            f"Réglages ({acct.name}) : Auto-Hunt {state_txt} ({updated.interval_minutes}m, "
            f"{updated.target_ideas} idées >= {updated.min_quality_score}/10, {updated.freshness_days}j)."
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
            raise HTTPException(status_code=409, detail="Une chasse est déjà en cours pour ce compte.")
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
            raise HTTPException(status_code=409, detail="Génération déjà en cours pour cette idée.")
        return {"started": True, "idea_id": idea_id}

    @app.post("/api/ideas/{idea_id}/status")
    def set_idea_status(
        idea_id: str,
        req: StatusUpdateRequest,
        account_id: Optional[str] = Query(default=None),
    ) -> Dict[str, Any]:
        if req.status not in {"queued", "ready", "scheduled", "published", "archived"}:
            raise HTTPException(status_code=400, detail="Invalid status.")
        store = manager.get_store(account_id)
        pub_at = datetime.now(timezone.utc).isoformat() if req.status == "published" else None
        updated = store.update_idea_status(
            idea_id,
            req.status,  # type: ignore[arg-type]
            clear_schedule=(req.status != "scheduled"),
            published_at=pub_at,
            published_x_url=(
                req.published_x_url
                if req.published_x_url and req.published_x_url.startswith(("https://x.com/", "https://twitter.com/"))
                else None
            ),
        )
        if not updated:
            raise HTTPException(status_code=404, detail="Idea not found.")
        store.add_activity(f"Marqué '{updated.topic.title[:60]}' comme {req.status}.")
        return {"idea": updated.model_dump()}

    @app.post("/api/ideas/{idea_id}/schedule")
    def schedule_idea(
        idea_id: str,
        req: ScheduleRequest,
        account_id: Optional[str] = Query(default=None),
    ) -> Dict[str, Any]:
        store = manager.get_store(account_id)
        idea = store.get_idea(idea_id)
        if not idea or not idea.draft:
            raise HTTPException(status_code=404, detail="Brouillon prêt introuvable.")
        if req.scheduled_at:
            updated = store.update_idea_status(
                idea_id,
                "scheduled",
                scheduled_at=req.scheduled_at,
                error_message=None,
            )
            store.add_activity(f"Publication programmée pour '{idea.topic.title[:50]}' ({req.scheduled_at}).")
        else:
            updated = store.update_idea_status(idea_id, "ready", clear_schedule=True)
            store.add_activity(f"Programmation annulée pour '{idea.topic.title[:50]}'.")
        return {"idea": updated.model_dump() if updated else None}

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
        store.add_activity(f"Modifications enregistrées pour '{updated.topic.title[:60]}'.")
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
        try:
            return manager.publish_idea_everywhere(
                acct.account_id,
                idea_id,
                include_x=True,
                include_substack=False,
            )
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/ideas/{idea_id}/publish-substack")
    def publish_idea_to_substack(
        idea_id: str,
        account_id: Optional[str] = Query(default=None),
    ) -> Dict[str, Any]:
        acct = manager.get_account(account_id)
        try:
            return manager.publish_idea_everywhere(
                acct.account_id,
                idea_id,
                include_x=False,
                include_substack=True,
            )
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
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
    if host not in {"127.0.0.1", "localhost", "::1"} and not os.getenv("STUDIO_PASSWORD", "").strip():
        # Reachable from the network without a password, anyone could read/replace the
        # X/Substack secrets or publish: refuse to start.
        raise SystemExit("STUDIO_PASSWORD must be set when STUDIO_HOST is not localhost.")
    logger.info("Launching Personal Monetizer Workflow Studio at http://%s:%d", host, port)
    uvicorn.run("src.web.app:app", host=host, port=port, reload=False)


if __name__ == "__main__":
    main()
