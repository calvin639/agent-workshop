"""The Todos tab: your own list, kept in git, plus what a timer finds open.

Your todos are checkbox lines in TODO.md at the repo root, so agents and editors
can change them too. Every change is committed, that one file only: other work
in the tree stays out of the commit. A commit that fails (a busy git index, a
rebase) leaves the file changed and the next scan tries again.

Detected items are worked out on each scan from git and GitHub and are never
stored: they vanish once the thing is fixed.
"""

from __future__ import annotations

import hashlib
import re
import subprocess
import threading
import time
from pathlib import Path

from . import github

ITEM_RE = re.compile(r"^- \[( |x|X)\] (.+)$")
HEADER = "# Todos\n\nKept by the Agent Workshop's Todos tab. Every change is committed. Edit by hand if you like.\n\n"
BASE_BRANCH = "main"
MAX_TEXT = 300
FAILED = {"failure", "timed_out", "startup_failure"}


def item_id(text: str) -> str:
    return hashlib.sha1(text.encode()).hexdigest()[:10]


def parse(text: str) -> list[dict]:
    out = []
    for line in text.splitlines():
        m = ITEM_RE.match(line)
        if m:
            out.append({"id": item_id(m[2]), "text": m[2], "done": m[1] != " "})
    return out


def _area(path: str) -> str:
    """The app or top-level folder a changed file belongs to."""
    parts = path.split("/")
    if parts[0] == "apps" and len(parts) > 2:
        return "/".join(parts[:2])
    return parts[0] if len(parts) > 1 else "repo root"


def _plural(n: int, word: str, plural: str = "") -> str:
    return f"{n} {word if n == 1 else plural or word + 's'}"


class Todos:
    def __init__(self, path: Path, repos: list[str], scan_minutes: float = 5):
        self.path = Path(path)
        self.repo = self.path.parent
        self.repos = repos
        self.interval = max(1.0, float(scan_minutes)) * 60
        self.lock = threading.Lock()  # the file and its commits
        self.scan_lock = threading.Lock()
        self.detected: list[dict] = []
        self.errors: list[str] = []
        self.scanned = 0.0
        self.commit_error = ""

    # ── your list ────────────────────────────────────────────────────────────
    def _read(self) -> str:
        try:
            return self.path.read_text()
        except FileNotFoundError:
            return ""

    def _write(self, text: str, message: str):
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(text)
        tmp.replace(self.path)
        self._commit(message)

    def _git(self, *args: str) -> subprocess.CompletedProcess:
        return subprocess.run(["git", *args], cwd=self.repo, capture_output=True, text=True, timeout=30)

    def _commit(self, message: str):
        """Commit the todo file alone. The caller holds the lock."""
        name = self.path.name
        for attempt in range(4):
            if not self._git("status", "--porcelain", "--", name).stdout.strip():
                self.commit_error = ""
                return
            p = self._git("add", "--", name)
            if p.returncode == 0:
                p = self._git("commit", "--only", "-m", message, "--", name)
            if p.returncode == 0:
                self.commit_error = ""
                return
            self.commit_error = (p.stderr or p.stdout).strip()[:300]
            if "index.lock" not in self.commit_error:  # another git command running: wait for it
                return
            time.sleep(0.5 * (attempt + 1))

    def add(self, text: str) -> dict:
        text = " ".join(str(text).split())[:MAX_TEXT]
        if not text:
            raise ValueError("write something first")
        with self.lock:
            current = self._read()
            if any(i["text"] == text for i in parse(current)):
                raise ValueError("that's already on the list")
            body = current.rstrip("\n") + "\n" if current else HEADER
            self._write(body + f"- [ ] {text}\n", f"workshop: todo: {text[:60]}")
        return {"id": item_id(text), "text": text, "done": False}

    def _rewrite(self, tid: str, change, verb: str):
        """Apply change(line, text) to the todo's line; returning None drops it."""
        with self.lock:
            lines = self._read().splitlines()
            for i, line in enumerate(lines):
                m = ITEM_RE.match(line)
                if m and item_id(m[2]) == tid:
                    new = change(m[2])
                    lines[i:i + 1] = [] if new is None else [new]
                    self._write("\n".join(lines) + "\n", f"workshop: todo {verb}: {m[2][:60]}")
                    return
        raise ValueError("that todo has gone: refresh the page")

    def set_done(self, tid: str, done: bool):
        mark = "x" if done else " "
        self._rewrite(tid, lambda text: f"- [{mark}] {text}", "done" if done else "reopened")

    def remove(self, tid: str):
        self._rewrite(tid, lambda text: None, "removed")

    def state(self) -> dict:
        return {
            "todos": parse(self._read()),
            "detected": self.detected,
            "errors": self.errors,
            "scanned": self.scanned,
            "interval": self.interval,
            "commit_error": self.commit_error,
            "file": self.path.name,
        }

    # ── what's open ──────────────────────────────────────────────────────────
    def _branch(self) -> str:
        return self._git("branch", "--show-current").stdout.strip()

    def _scan_git(self, branch: str) -> list[dict]:
        items = []
        areas: dict[str, int] = {}
        for line in self._git("status", "--porcelain", "--no-renames").stdout.splitlines():
            path = line[3:].strip('"')
            if path != self.path.name:
                areas[_area(path)] = areas.get(_area(path), 0) + 1
        for area, n in sorted(areas.items()):
            items.append({"source": "git", "title": f"Commit or discard {_plural(n, 'changed file')} in {area}"})

        p = self._git("rev-list", "--left-right", "--count", "@{upstream}...HEAD")
        if p.returncode:
            if branch:
                items.append({"source": "git", "title": f"Push {branch}: it has no upstream"})
        else:
            behind, ahead = (int(x) for x in p.stdout.split())
            if ahead:
                items.append({"source": "git", "title": f"Push {_plural(ahead, 'commit')} on {branch or 'HEAD'}"})
            if behind:
                items.append({"source": "git", "title": f"Pull {_plural(behind, 'commit')} into {branch or 'HEAD'}"})

        stashes = len(self._git("stash", "list").stdout.splitlines())
        if stashes:
            items.append({"source": "git", "title": f"Apply or drop {_plural(stashes, 'stash', 'stashes')}"})

        merged = self._git("branch", "--merged", "HEAD", "--format=%(refname:short)").stdout.split()
        spare = [b for b in merged if b not in (branch, BASE_BRANCH)]
        if spare:
            items.append({"source": "git", "title": f"Delete {_plural(len(spare), 'merged local branch', 'merged local branches')}", "detail": ", ".join(spare)})
        return items

    def _unmerged(self, branch: str, prs: list[dict]) -> list[dict]:
        """A working branch that's ahead of main with no PR to land it."""
        if not branch or branch == BASE_BRANCH or any(p.get("branch") == branch for p in prs):
            return []
        p = self._git("rev-list", "--count", f"{BASE_BRANCH}..HEAD")
        n = int(p.stdout.strip() or 0) if p.returncode == 0 else 0
        return [{"source": "git", "title": f"Open a PR for {branch}: {_plural(n, 'commit')} ahead of {BASE_BRANCH}"}] if n else []

    def _scan_runs(self, runs: list[dict]) -> list[dict]:
        latest, items = {}, []
        for r in sorted(runs, key=lambda r: r.get("createdAt") or ""):  # newest wins
            if not r.get("error"):
                latest[(r.get("repo"), r.get("workflowName"), r.get("headBranch"))] = r
        for r in latest.values():
            if r.get("conclusion") in FAILED:
                items.append({"source": "ci", "title": f"Fix failed run: {r.get('workflowName')} on {r.get('headBranch')}", "detail": r.get("displayTitle", ""), "url": r.get("url")})
        return items

    def _scan_prs(self, prs: list[dict]) -> list[dict]:
        items = []
        for p in prs:
            label = f"#{p['number']} {p['title']}"
            if p.get("role") == "reviewer":
                items.append({"source": "pr", "title": f"Review {label}", "url": p.get("url")})
            elif (p.get("checks") or {}).get("overall") == "failure":
                items.append({"source": "pr", "title": f"Fix CI on {label}", "url": p.get("url")})
            elif p.get("review") == "CHANGES_REQUESTED":
                items.append({"source": "pr", "title": f"Answer review on {label}", "url": p.get("url")})
        return items

    def scan(self):
        """Refresh the detected list, and commit any change still waiting."""
        with self.scan_lock:
            with self.lock:
                self._commit("workshop: update todos")
            branch = self._branch()
            items, errors = self._scan_git(branch), []
            if github.available():
                prs = None
                try:
                    prs = github.pull_requests(force=True)
                    items += self._scan_prs(prs)
                except github.GhError as e:
                    errors.append(str(e))
                if prs is not None:
                    items += self._unmerged(branch, prs)
                runs = github.runs(self.repos, force=True)
                errors += [f"{r['repo']}: {r['error']}" for r in runs if r.get("error")]
                items += self._scan_runs(runs)
            else:
                errors.append("gh isn't available, so CI runs and PRs weren't checked")
            for it in items:
                it["id"] = item_id(it["title"])
            self.detected, self.errors, self.scanned = items, errors, time.time()

    def start(self):
        """Scan now and then on the timer, in the background."""

        def loop():
            while True:
                try:
                    self.scan()
                except Exception as e:  # keep the timer alive; show it on the page
                    self.errors = [f"scan failed: {e}"]
                time.sleep(self.interval)

        threading.Thread(target=loop, name="todos-scan", daemon=True).start()
