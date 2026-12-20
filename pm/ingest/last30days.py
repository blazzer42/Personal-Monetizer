"""Trend discovery through last30days (https://github.com/mvanhorn/last30days-skill, MIT).

The CI workflow clones the repo into .cache/last30days. Locally, set LAST30DAYS_DIR to your clone.
We call its discovery mode and read the versioned JSON contract (schema 1.x).
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

from ..config import ROOT
from ..models import Signal, short_id


def _engine(cfg: dict) -> Path:
    base = Path(os.environ.get("LAST30DAYS_DIR", ROOT / ".cache" / "last30days"))
    script = base / "skills" / "last30days" / "scripts" / "last30days.py"
    if not script.exists():
        base.parent.mkdir(parents=True, exist_ok=True)
        subprocess.run(["git", "clone", "--depth", "1", cfg["repo"], str(base)], check=True)
    return script


def _run(script: Path, domain: str, cfg: dict) -> dict:
    cmd = [
        sys.executable, str(script), "--discover", domain, "--emit=json",
        "--no-browser-cookies",
    ]
    if cfg.get("shallow", True):
        cmd.append("--discover-shallow")
    if cfg.get("search"):
        cmd += ["--search", cfg["search"]]
    env = {**os.environ, "LAST30DAYS_NO_STAR_PROMPT": "1", "DO_NOT_TRACK": "1"}
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=cfg.get("timeout_seconds", 600), env=env)
    if proc.returncode != 0:
        raise RuntimeError(f"last30days exited {proc.returncode}: {proc.stderr[-500:]}")
    return json.loads(proc.stdout)


def parse(report: dict, domain: str) -> list[Signal]:
    out = []
    for r in report.get("results", []):
        engagement = {}
        for src, eng in (r.get("engagement") or {}).items():
            if isinstance(eng, dict):
                for k, v in eng.items():
                    if isinstance(v, (int, float)):
                        engagement[f"{src}.{k}"] = v
            elif isinstance(eng, (int, float)):
                engagement[src] = eng
        engagement["velocity"] = r.get("velocity_score") or 0
        engagement["corroboration"] = r.get("corroboration_count") or 0
        urls = r.get("evidence_urls") or []
        comment = r.get("top_comment")
        summary = r.get("why_spiking") or ""
        if isinstance(comment, dict) and comment.get("text"):
            summary += f' | Top comment: "{comment["text"][:200]}"'
        out.append(Signal(
            id=short_id("l30", domain, r.get("topic", "")),
            source="last30days",
            origin=f"{domain} ({', '.join(r.get('sources') or [])})",
            title=r.get("topic", ""),
            summary=summary,
            url=urls[0] if urls else "",
            engagement=engagement,
        ))
    return out


def fetch(cfg: dict) -> list[Signal]:
    script = _engine(cfg)
    out: list[Signal] = []
    for domain in cfg.get("domains", []):
        try:
            out.extend(parse(_run(script, domain, cfg), domain))
        except Exception as exc:
            print(f"[last30days] {domain}: {exc}")
    return out
