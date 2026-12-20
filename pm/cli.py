"""Command line entry point: `pm <command>`. Each GitHub Actions workflow calls these commands."""
from __future__ import annotations

import json
from datetime import date
from pathlib import Path

import typer

from . import analytics, ingest, spend, store
from .config import get_config

app = typer.Typer(no_args_is_help=True, help="Personal Monetizer content pipeline")


def _today() -> date:
    return date.today()


@app.command("ingest")
def ingest_cmd(only: str = typer.Option("", help="Comma-separated sources, e.g. rss,hackernews")) -> None:
    """Collect signals from every enabled source."""
    signals, report = ingest.run([s for s in only.split(",") if s] or None)
    path = store.save_signals(_today(), signals)
    typer.echo(json.dumps(report, indent=2))
    typer.echo(f"{len(signals)} signals -> {path}")
    Path(".pm-ingest-report.json").write_text(json.dumps(report))


@app.command()
def curate(n: int = typer.Option(0, help="Number of ideas to keep")) -> None:
    """Rank today's signals into ideas with Claude."""
    from .curate import curate as run

    signals = store.load_signals(_today())
    if not signals:
        raise typer.Exit("No signals for today. Run `pm ingest` first.")
    ideas = run(signals, n or None)
    path = store.save_ideas(_today(), ideas)
    for i in ideas:
        typer.echo(f"[{i.score:3d}] {i.format:7s} {i.title}")
    typer.echo(f"-> {path}")


def _pick_ideas(count: int, min_score: int, want_article: bool) -> list:
    ideas = [i for i in store.load_ideas(_today()) if i.status == "new" and i.score >= min_score]
    picked = []
    if want_article:
        art = next((i for i in ideas if i.format == "article"), None)
        if art:
            picked.append(art)
    for i in ideas:
        if len(picked) >= count:
            break
        if i not in picked and (i.format != "article" or not want_article):
            picked.append(i)
    return picked[:count]


@app.command()
def draft(
    count: int = typer.Option(0, help="How many drafts (default from config)"),
    idea_id: str = typer.Option("", help="Draft one specific idea id"),
    topic: str = typer.Option("", help="Draft a free-form topic instead of a curated idea"),
    fmt: str = typer.Option("post", help="Format for --topic: post | thread | article"),
    paid: bool = typer.Option(False, help="For --topic articles: paid newsletter"),
    min_score: int = typer.Option(0, help="Only draft ideas at or above this score"),
) -> None:
    """Research and write drafts, render their charts, run compliance checks."""
    from .models import Idea, short_id
    from .visuals import render_draft_charts
    from .write import write

    cfg = get_config().pipeline.get("daily", {})
    if topic:
        ideas = [Idea(id=short_id("manual", topic), title=topic, angle=topic, why_now="Requested from the control panel",
                      format=fmt if fmt in ("post", "thread", "article") else "post", paid=paid, score=100)]
    elif idea_id:
        day = store.latest_ideas_day() or _today()
        ideas = [i for i in store.load_ideas(day) if i.id == idea_id]
        if not ideas:
            raise typer.Exit(f"Idea {idea_id} not found")
    else:
        every = int(cfg.get("article_every_n_days", 2))
        want_article = every > 0 and _today().toordinal() % every == 0 and min_score == 0
        ideas = _pick_ideas(count or int(cfg.get("drafts_per_day", 3)), min_score, want_article)
    made = []
    for idea in ideas:
        typer.echo(f"Writing: {idea.title}")
        d = write(idea)
        folder = store.save_draft(d)
        d.checks += render_draft_charts(d, folder)
        store.save_draft(d)
        idea.status = "drafted"
        made.append(d.id)
    if not topic:
        day = store.latest_ideas_day() or _today()
        all_ideas = store.load_ideas(day)
        for i in all_ideas:
            if i.id in {x.id for x in ideas}:
                i.status = "drafted"
        store.save_ideas(day, all_ideas)
    Path(".pm-new-drafts.json").write_text(json.dumps(made))
    typer.echo(f"{len(made)} drafts: {made}")


@app.command("pr-body")
def pr_body_cmd(branch: str, out: str = "pr-body.md") -> None:
    """Write the review PR description for the drafts created in this run."""
    from .review import pr_body

    ids = json.loads(Path(".pm-new-drafts.json").read_text()) if Path(".pm-new-drafts.json").exists() else []
    report = json.loads(Path(".pm-ingest-report.json").read_text()) if Path(".pm-ingest-report.json").exists() else None
    drafts = [store.load_draft(i) for i in ids]
    Path(out).write_text(pr_body(drafts, branch, report), encoding="utf-8")
    typer.echo(f"{len(drafts)} drafts -> {out}")


@app.command()
def schedule() -> None:
    """Assign publishing slots to approved drafts that have none."""
    from .publish import assign_slots

    for d in assign_slots(store.list_drafts()):
        store.save_draft(d)
        local = d.scheduled_for.astimezone(get_config().tz) if d.scheduled_for else None
        typer.echo(f"{d.id} -> {local}")


@app.command()
def publish(dry_run: bool = False, draft_id: str = typer.Option("", help="Publish this draft now")) -> None:
    """Publish approved drafts whose slot has come."""
    from .publish import publish_due

    for line in publish_due(dry_run=dry_run, force_id=draft_id or None):
        typer.echo(line)


@app.command()
def stats() -> None:
    """Refresh X metrics for recent posts."""
    typer.echo(f"updated {analytics.refresh_metrics()} posts")
    typer.echo(json.dumps(analytics.top_performers(5), indent=2))


@app.command()
def budget() -> None:
    """Show this month's API spend against caps."""
    typer.echo(json.dumps({"month": spend.month_totals(), "caps": get_config().pipeline.get("budget", {})}, indent=2))


@app.command()
def check(draft_id: str) -> None:
    """Re-run compliance checks on a (possibly edited) draft."""
    from .compliance import run_checks

    d = store.load_draft(draft_id)
    d.checks = run_checks(d)
    store.save_draft(d)
    typer.echo("\n".join(d.checks) or "all clear")


@app.command()
def render(draft_id: str) -> None:
    """Re-render a draft's charts (after editing its chart specs in draft.json)."""
    from .visuals import render_draft_charts

    d = store.load_draft(draft_id)
    warnings = render_draft_charts(d, store.draft_dir(draft_id))
    store.save_draft(d)
    typer.echo("\n".join(warnings) or "rendered")


if __name__ == "__main__":
    app()
