"""Control panel: dashboard, idea generation, review, publishing queue, settings.

Run locally:   uvicorn web.app:app --reload
Deploy:        see Dockerfile / README (Render, Fly.io, Railway...). Installable on a phone as a PWA.
"""
from __future__ import annotations

import hmac
import json
import mimetypes
import os
from datetime import date, datetime, timezone
from pathlib import Path

import yaml
from fastapi import FastAPI, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from itsdangerous import BadSignature, URLSafeTimedSerializer

from pm.models import Draft, Idea, Signal
from pm.store import parse_draft_md, render_draft_md

from .backend import ReviewBatch, get_backend

HERE = Path(__file__).resolve().parent
app = FastAPI(title="Personal Monetizer")
app.mount("/static", StaticFiles(directory=HERE / "static"), name="static")
templates = Jinja2Templates(directory=HERE / "templates")

PASSWORD = os.environ.get("APP_PASSWORD", "")
SECRET = os.environ.get("APP_SECRET", PASSWORD or "dev-secret")
signer = URLSafeTimedSerializer(SECRET, salt="pm-session")
COOKIE = "pm_session"
SESSION_DAYS = 30
EDITABLE_CONFIG = ("brand.yaml", "sources.yaml", "pipeline.yaml")


def backend():
    return get_backend()


def _tz():
    from zoneinfo import ZoneInfo
    return ZoneInfo(os.environ.get("DISPLAY_TZ", "Europe/Paris"))


def _local(dt: str | datetime | None) -> str:
    if not dt:
        return ""
    if isinstance(dt, str):
        dt = datetime.fromisoformat(dt.replace("Z", "+00:00"))
    return dt.astimezone(_tz()).strftime("%a %d %b, %H:%M")


templates.env.filters["local"] = _local


def render(request: Request, name: str, **ctx):
    ctx.setdefault("flash", request.query_params.get("msg", ""))
    ctx["backend_name"] = backend().name
    return templates.TemplateResponse(request, name, ctx)


# ---- auth ------------------------------------------------------------------

@app.middleware("http")
async def auth(request: Request, call_next):
    open_paths = ("/login", "/static", "/manifest.webmanifest", "/sw.js", "/healthz")
    if not PASSWORD or request.url.path.startswith(open_paths):
        return await call_next(request)
    token = request.cookies.get(COOKIE, "")
    try:
        signer.loads(token, max_age=SESSION_DAYS * 86400)
    except BadSignature:
        return RedirectResponse("/login", status_code=303)
    return await call_next(request)


@app.get("/login", response_class=HTMLResponse)
def login_page(request: Request):
    return render(request, "login.html")


@app.post("/login")
def login(password: str = Form(...)):
    if not PASSWORD or not hmac.compare_digest(password, PASSWORD):
        return RedirectResponse("/login?msg=Wrong+password", status_code=303)
    resp = RedirectResponse("/", status_code=303)
    resp.set_cookie(COOKIE, signer.dumps("ok"), max_age=SESSION_DAYS * 86400, httponly=True,
                    secure=os.environ.get("APP_INSECURE_COOKIE") != "1", samesite="lax")
    return resp


@app.get("/healthz")
def healthz():
    return {"ok": True}


@app.get("/manifest.webmanifest")
def manifest():
    return Response((HERE / "static" / "manifest.webmanifest").read_text(), media_type="application/manifest+json")


@app.get("/sw.js")
def sw():
    return Response((HERE / "static" / "sw.js").read_text(), media_type="application/javascript")


# ---- data helpers ----------------------------------------------------------

def _json(path: str, ref: str | None = None, default=None):
    raw = backend().read(path, ref)
    return json.loads(raw) if raw else default


def _latest(folder: str) -> tuple[str, list]:
    names = sorted(n for n in backend().list(folder) if n.endswith(".json"))
    if not names:
        return "", []
    return names[-1][:-5], _json(f"{folder}/{names[-1]}", default=[])


def _load_draft(draft_id: str, ref: str | None = None) -> Draft | None:
    raw = _json(f"content/drafts/{draft_id}/draft.json", ref)
    if not raw:
        return None
    d = Draft(**raw)
    md = backend().read(f"content/drafts/{draft_id}/draft.md", ref)
    if md:
        posts, article = parse_draft_md(md.decode())
        if posts:
            d.posts = posts
        if article is not None and d.kind == "article":
            d.article_md = article
    return d


def _all_drafts() -> list[Draft]:
    out = []
    for name in backend().list("content/drafts"):
        d = _load_draft(name)
        if d:
            out.append(d)
    return out


def _find_batch(branch: str) -> ReviewBatch | None:
    return next((b for b in backend().review_batches() if b.branch == branch), None)


# ---- pages -----------------------------------------------------------------

@app.get("/", response_class=HTMLResponse)
def dashboard(request: Request):
    b = backend()
    drafts = _all_drafts()
    now = datetime.now(timezone.utc)
    upcoming = sorted([d for d in drafts if d.status == "queued" and d.scheduled_for and d.scheduled_for > now],
                      key=lambda d: d.scheduled_for)
    failed = [d for d in drafts if d.status == "failed"]
    published = sorted([d for d in drafts if d.status == "published"], key=lambda d: d.published_at or now, reverse=True)
    spend = _json("content/analytics/spend.json", default={}).get(now.strftime("%Y-%m"), {})
    return render(request, "dashboard.html", batches=b.review_batches(), upcoming=upcoming, failed=failed,
                  published=published[:5], runs=b.runs(), spend=spend, spend_total=sum(spend.values()))


@app.post("/run/{what}")
def run(what: str):
    workflows = {"daily": ("daily.yml", {}), "breaking": ("breaking.yml", {}),
                 "publish": ("publish.yml", {}), "stats": ("stats.yml", {})}
    if what not in workflows:
        return RedirectResponse("/?msg=Unknown+action", status_code=303)
    wf, inputs = workflows[what]
    backend().run(wf, inputs)
    return RedirectResponse(f"/?msg=Started+{what}.+Results+show+up+in+a+few+minutes.", status_code=303)


@app.get("/ideas", response_class=HTMLResponse)
def ideas(request: Request):
    day, raw = _latest("content/ideas")
    sig_day, signals = _latest("content/signals")
    by_source: dict[str, int] = {}
    for s in signals:
        by_source[s.get("source", "?")] = by_source.get(s.get("source", "?"), 0) + 1
    return render(request, "ideas.html", day=day, ideas=[Idea(**i) for i in raw], brainstormed=[],
                  sig_day=sig_day, by_source=by_source)


@app.post("/ideas/brainstorm", response_class=HTMLResponse)
def brainstorm(request: Request, prompt: str = Form(...), use_signals: bool = Form(False)):
    from pm.curate import brainstorm as run_brainstorm

    sig_day, signals = _latest("content/signals")
    try:
        new = run_brainstorm(prompt, 6, [Signal(**s) for s in signals] if use_signals else None)
        error = ""
    except Exception as exc:  # surfaced in the page, e.g. missing ANTHROPIC_API_KEY or budget cap
        new, error = [], str(exc)
    day, raw = _latest("content/ideas")
    return render(request, "ideas.html", day=day, ideas=[Idea(**i) for i in raw], brainstormed=new,
                  prompt=prompt, sig_day=sig_day, by_source={}, flash=error)


@app.post("/ideas/draft")
def draft_idea(idea_id: str = Form(""), topic: str = Form(""), format: str = Form("post"), paid: bool = Form(False)):
    inputs = {"idea_id": idea_id} if idea_id else {"topic": topic[:500], "format": format, "paid": str(paid).lower()}
    backend().run("draft.yml", inputs)
    return RedirectResponse("/ideas?msg=Drafting+started.+A+review+PR+will+appear+on+the+dashboard.", status_code=303)


@app.get("/review/{branch:path}", response_class=HTMLResponse)
def review(request: Request, branch: str):
    batch = _find_batch(branch)
    if not batch:
        return RedirectResponse("/?msg=This+batch+is+no+longer+open", status_code=303)
    drafts = [d for d in (_load_draft(i, branch) for i in batch.draft_ids) if d]
    imgs = {d.id: {c.file: backend().image_url(f"content/drafts/{d.id}/{c.file}", branch)
                   for c in d.charts if c.file} for d in drafts}
    return render(request, "review.html", batch=batch, drafts=drafts, imgs=imgs)


@app.post("/review/{branch:path}/edit/{draft_id}")
def edit_draft(branch: str, draft_id: str, posts: str = Form(...), article_md: str = Form(""),
               status: str = Form("queued")):
    d = _load_draft(draft_id, branch)
    if not d:
        return RedirectResponse(f"/review/{branch}?msg=Draft+not+found", status_code=303)
    from pm.store import POST_SEPARATOR
    import re

    d.posts = [p.strip() for p in re.split(rf"^\s*{POST_SEPARATOR}\s*$", posts.replace("\r", ""), flags=re.M) if p.strip()]
    if d.kind == "article":
        d.article_md = article_md.replace("\r", "")
    d.status = "hold" if status == "hold" else "queued"
    from pm.compliance import run_checks
    try:
        d.checks = run_checks(d)
    except Exception:
        pass
    b = backend()
    b.write(f"content/drafts/{draft_id}/draft.md", render_draft_md(d).encode(), f"Edit draft {draft_id}", branch)
    b.write(f"content/drafts/{draft_id}/draft.json",
            (json.dumps(d.model_dump(mode="json"), indent=2, ensure_ascii=False) + "\n").encode(),
            f"Edit draft {draft_id}", branch)
    return RedirectResponse(f"/review/{branch}?msg=Saved", status_code=303)


@app.post("/review/{branch:path}/drop/{draft_id}")
def drop_draft(branch: str, draft_id: str):
    backend().delete_dir(f"content/drafts/{draft_id}", f"Drop draft {draft_id}", branch)
    return RedirectResponse(f"/review/{branch}?msg=Draft+removed", status_code=303)


@app.post("/review/{branch:path}/approve")
def approve(branch: str):
    batch = _find_batch(branch)
    if batch:
        backend().approve(batch)
    return RedirectResponse("/?msg=Approved.+Drafts+are+queued+for+the+next+slots.", status_code=303)


@app.post("/review/{branch:path}/reject")
def reject(branch: str):
    batch = _find_batch(branch)
    if batch:
        backend().reject(batch)
    return RedirectResponse("/?msg=Batch+rejected", status_code=303)


@app.post("/queue/{draft_id}/now")
def publish_now(draft_id: str):
    backend().run("publish.yml", {"draft_id": draft_id})
    return RedirectResponse("/?msg=Publishing+now", status_code=303)


@app.post("/queue/{draft_id}/hold")
def hold(draft_id: str):
    d = _load_draft(draft_id)
    if d:
        d.status = "hold" if d.status == "queued" else "queued"
        backend().write(f"content/drafts/{draft_id}/draft.json",
                        (json.dumps(d.model_dump(mode="json"), indent=2, ensure_ascii=False) + "\n").encode(),
                        f"Toggle hold {draft_id}")
    return RedirectResponse("/?msg=Updated", status_code=303)


@app.get("/published", response_class=HTMLResponse)
def published(request: Request):
    drafts = sorted([d for d in _all_drafts() if d.status in ("published", "failed", "hold")],
                    key=lambda d: d.published_at or d.created_at, reverse=True)
    return render(request, "published.html", drafts=drafts)


@app.get("/settings", response_class=HTMLResponse)
def settings(request: Request, file: str = "brand.yaml"):
    if file not in EDITABLE_CONFIG:
        file = "brand.yaml"
    raw = backend().read(f"config/{file}") or b""
    return render(request, "settings.html", file=file, files=EDITABLE_CONFIG, content=raw.decode())


@app.post("/settings")
def save_settings(file: str = Form(...), content: str = Form(...)):
    if file not in EDITABLE_CONFIG:
        return RedirectResponse("/settings?msg=Not+editable", status_code=303)
    try:
        yaml.safe_load(content)
    except yaml.YAMLError as exc:
        return RedirectResponse(f"/settings?file={file}&msg=Invalid+YAML:+{str(exc)[:80]}", status_code=303)
    backend().write(f"config/{file}", content.replace("\r", "").encode(), f"Update {file} from control panel")
    return RedirectResponse(f"/settings?file={file}&msg=Saved", status_code=303)


@app.get("/img")
def image(ref: str, path: str):
    """Proxies images from the (private) repo so the panel can show them."""
    if not path.startswith("content/drafts/") or ".." in path or not path.endswith(".png"):
        return Response(status_code=404)
    data = backend().read(path, ref)
    if data is None:
        return Response(status_code=404)
    return Response(data, media_type=mimetypes.guess_type(path)[0] or "image/png",
                    headers={"Cache-Control": "private, max-age=300"})
