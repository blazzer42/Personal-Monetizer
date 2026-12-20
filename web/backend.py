"""Where the control panel reads and writes.

GitHubBackend (default when GITHUB_TOKEN + GITHUB_REPOSITORY are set): the panel is stateless and
can be hosted anywhere; the repo stays the single source of truth and GitHub Actions does the work.
LocalBackend: works on the local checkout and runs `pm` commands directly (for development).
"""
from __future__ import annotations

import base64
import json
import os
import shutil
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path

import httpx
from urllib.parse import urlencode

DRAFT_BRANCH_PREFIX = "drafts/"


@dataclass
class ReviewBatch:
    number: int | None            # PR number (GitHub) or None (local)
    title: str
    branch: str
    url: str
    draft_ids: list[str] = field(default_factory=list)


class GitHubBackend:
    name = "github"

    def __init__(self, token: str, repo: str, default_branch: str = "main"):
        self.repo = repo
        self.default_branch = default_branch
        self.http = httpx.Client(
            base_url=f"https://api.github.com/repos/{repo}",
            headers={"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json",
                     "X-GitHub-Api-Version": "2022-11-28"},
            timeout=30,
        )

    # files
    def read(self, path: str, ref: str | None = None) -> bytes | None:
        r = self.http.get(f"/contents/{path}", params={"ref": ref or self.default_branch})
        if r.status_code == 404:
            return None
        r.raise_for_status()
        body = r.json()
        if body.get("encoding") == "base64" and body.get("content"):
            return base64.b64decode(body["content"])
        if body.get("download_url"):  # files over 1 MB
            return self.http.get(body["download_url"]).content
        return b""

    def list(self, path: str, ref: str | None = None) -> list[str]:
        r = self.http.get(f"/contents/{path}", params={"ref": ref or self.default_branch})
        if r.status_code == 404:
            return []
        r.raise_for_status()
        return [i["name"] for i in r.json()]

    def _sha(self, path: str, ref: str) -> str | None:
        r = self.http.get(f"/contents/{path}", params={"ref": ref})
        return r.json().get("sha") if r.status_code == 200 else None

    def write(self, path: str, content: bytes, message: str, ref: str | None = None) -> None:
        ref = ref or self.default_branch
        body = {"message": message, "content": base64.b64encode(content).decode(), "branch": ref}
        sha = self._sha(path, ref)
        if sha:
            body["sha"] = sha
        self.http.put(f"/contents/{path}", json=body).raise_for_status()

    def delete_dir(self, path: str, message: str, ref: str) -> None:
        for name in self.list(path, ref):
            sha = self._sha(f"{path}/{name}", ref)
            if sha:
                self.http.request("DELETE", f"/contents/{path}/{name}",
                                  json={"message": message, "sha": sha, "branch": ref}).raise_for_status()

    def image_url(self, path: str, ref: str | None = None) -> str:
        return "/img?" + urlencode({"ref": ref or self.default_branch, "path": path})

    # review
    def review_batches(self) -> list[ReviewBatch]:
        prs = self.http.get("/pulls", params={"state": "open", "per_page": 50}).raise_for_status().json()
        out = []
        for pr in prs:
            branch = pr["head"]["ref"]
            if not branch.startswith(DRAFT_BRANCH_PREFIX):
                continue
            files = self.http.get(f"/pulls/{pr['number']}/files", params={"per_page": 100}).raise_for_status().json()
            ids = sorted({f["filename"].split("/")[2] for f in files
                          if f["filename"].startswith("content/drafts/") and f["filename"].endswith("draft.json")
                          and f["status"] != "removed"})
            out.append(ReviewBatch(pr["number"], pr["title"], branch, pr["html_url"], ids))
        return out

    def approve(self, batch: ReviewBatch) -> None:
        self.http.put(f"/pulls/{batch.number}/merge", json={"merge_method": "squash"}).raise_for_status()
        # schedule right away instead of waiting for the next publish run
        self.run("publish.yml", {"mode": "schedule-only"})

    def reject(self, batch: ReviewBatch) -> None:
        self.http.patch(f"/pulls/{batch.number}", json={"state": "closed"}).raise_for_status()
        self.http.delete(f"/git/refs/heads/{batch.branch}")

    # actions
    def run(self, workflow: str, inputs: dict[str, str] | None = None) -> None:
        self.http.post(f"/actions/workflows/{workflow}/dispatches",
                       json={"ref": self.default_branch, "inputs": inputs or {}}).raise_for_status()

    def runs(self, n: int = 8) -> list[dict]:
        r = self.http.get("/actions/runs", params={"per_page": n})
        if r.status_code >= 400:
            return []
        return [{"name": x["name"], "status": x["status"], "conclusion": x["conclusion"],
                 "created_at": x["created_at"], "url": x["html_url"]} for x in r.json().get("workflow_runs", [])]


class LocalBackend:
    name = "local"

    def __init__(self, root: Path):
        self.root = root
        self.default_branch = "main"

    def read(self, path: str, ref: str | None = None) -> bytes | None:
        p = self.root / path
        return p.read_bytes() if p.is_file() else None

    def list(self, path: str, ref: str | None = None) -> list[str]:
        p = self.root / path
        return sorted(x.name for x in p.iterdir()) if p.is_dir() else []

    def write(self, path: str, content: bytes, message: str, ref: str | None = None) -> None:
        p = self.root / path
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(content)

    def delete_dir(self, path: str, message: str, ref: str) -> None:
        shutil.rmtree(self.root / path, ignore_errors=True)

    def image_url(self, path: str, ref: str | None = None) -> str:
        return "/img?" + urlencode({"ref": "main", "path": path})

    def review_batches(self) -> list[ReviewBatch]:
        """Locally, drafts awaiting review are queued drafts without a publishing slot."""
        ids = []
        for name in self.list("content/drafts"):
            raw = self.read(f"content/drafts/{name}/draft.json")
            if raw:
                d = json.loads(raw)
                if d.get("status") == "queued" and not d.get("scheduled_for"):
                    ids.append(name)
        return [ReviewBatch(None, "Local drafts", "main", "", ids)] if ids else []

    def approve(self, batch: ReviewBatch) -> None:
        self._pm("schedule")

    def reject(self, batch: ReviewBatch) -> None:
        for i in batch.draft_ids:
            self.delete_dir(f"content/drafts/{i}", "reject", "main")

    def _pm(self, *args: str) -> None:
        subprocess.Popen([sys.executable, "-m", "pm.cli", *args], cwd=self.root,
                         env={**os.environ, "PM_ROOT": str(self.root)})

    def run(self, workflow: str, inputs: dict[str, str] | None = None) -> None:
        inputs = inputs or {}
        if workflow == "daily.yml":
            self._pm("ingest")  # local mode keeps it simple: one step per click
        elif workflow == "draft.yml":
            args = ["draft"]
            if inputs.get("idea_id"):
                args += ["--idea-id", inputs["idea_id"]]
            if inputs.get("topic"):
                args += ["--topic", inputs["topic"], "--fmt", inputs.get("format", "post")]
                if inputs.get("paid") == "true":
                    args.append("--paid")
            self._pm(*args)
        elif workflow == "publish.yml":
            self._pm("schedule")

    def runs(self, n: int = 8) -> list[dict]:
        return []


def get_backend():
    token, repo = os.environ.get("GITHUB_TOKEN"), os.environ.get("GITHUB_REPOSITORY")
    if token and repo:
        return GitHubBackend(token, repo, os.environ.get("GITHUB_BRANCH", "main"))
    return LocalBackend(Path(os.environ.get("PM_ROOT", Path(__file__).resolve().parent.parent)))
