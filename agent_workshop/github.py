"""GitHub through the `gh` CLI: your open PRs, CI runs and notifications.

Uses whatever account `gh auth login` set up; the workshop stores no token.
Results are cached briefly so the page can poll without hammering the API.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import threading
import time

CACHE_S = 45


class GhError(RuntimeError):
    pass


_cache: dict[str, tuple[float, object]] = {}
_lock = threading.Lock()


def available() -> bool:
    return shutil.which("gh") is not None


def gh(*args: str, timeout: int = 30) -> str:
    try:
        p = subprocess.run(["gh", *args], capture_output=True, text=True, timeout=timeout)
    except FileNotFoundError:
        raise GhError("gh is not installed (brew install gh, then gh auth login)")
    except subprocess.TimeoutExpired:
        raise GhError(f"gh {args[0]} timed out")
    if p.returncode != 0:
        raise GhError(p.stderr.strip() or f"gh {args[0]} failed")
    return p.stdout


def gh_json(*args: str):
    out = gh(*args)
    return json.loads(out) if out.strip() else []


def cached(key: str, fn, force: bool = False):
    now = time.time()
    with _lock:
        hit = _cache.get(key)
        if hit and not force and now - hit[0] < CACHE_S:
            return hit[1]
    value = fn()
    with _lock:
        _cache[key] = (now, value)
    return value


def _summarise_checks(rollup: list) -> dict:
    counts = {"success": 0, "failure": 0, "pending": 0, "skipped": 0}
    for c in rollup or []:
        state = (c.get("conclusion") or c.get("state") or c.get("status") or "").upper()
        if state in ("SUCCESS", "NEUTRAL"):
            counts["success"] += 1
        elif state in ("FAILURE", "ERROR", "TIMED_OUT", "CANCELLED", "ACTION_REQUIRED", "STARTUP_FAILURE"):
            counts["failure"] += 1
        elif state == "SKIPPED":
            counts["skipped"] += 1
        else:
            counts["pending"] += 1
    if counts["failure"]:
        overall = "failure"
    elif counts["pending"]:
        overall = "pending"
    elif counts["success"]:
        overall = "success"
    else:
        overall = "none"
    return {"overall": overall, **counts}


def _pr_detail(repo: str, number: int) -> dict:
    d = gh_json(
        "pr", "view", str(number), "-R", repo, "--json",
        "headRefName,statusCheckRollup,reviewDecision,comments,reviews,mergeable,additions,deletions",
    )
    return {
        "branch": d.get("headRefName"),
        "checks": _summarise_checks(d.get("statusCheckRollup")),
        "review": d.get("reviewDecision") or "",
        "comments": len(d.get("comments") or []) + sum(1 for r in d.get("reviews") or [] if r.get("body")),
        "mergeable": d.get("mergeable"),
        "additions": d.get("additions"),
        "deletions": d.get("deletions"),
    }


def pull_requests(force: bool = False) -> list[dict]:
    def load():
        fields = "number,title,repository,url,isDraft,updatedAt,author"
        mine = gh_json("search", "prs", "--author=@me", "--state=open", "--limit", "40", "--json", fields)
        asked = gh_json("search", "prs", "--review-requested=@me", "--state=open", "--limit", "20", "--json", fields)
        prs, seen = [], set()
        for role, rows in (("author", mine), ("reviewer", asked)):
            for r in rows:
                repo = (r.get("repository") or {}).get("nameWithOwner")
                key = (repo, r["number"])
                if key in seen:
                    continue
                seen.add(key)
                item = {
                    "repo": repo,
                    "number": r["number"],
                    "title": r["title"],
                    "url": r["url"],
                    "draft": r.get("isDraft", False),
                    "updated": r.get("updatedAt"),
                    "role": role,
                }
                try:
                    item.update(_pr_detail(repo, r["number"]))
                except GhError as e:
                    item["error"] = str(e)
                prs.append(item)
        prs.sort(key=lambda p: p.get("updated") or "", reverse=True)
        return prs

    return cached("prs", load, force)


def runs(repos: list[str], force: bool = False) -> list[dict]:
    def load():
        rows = []
        for repo in repos:
            try:
                data = gh_json(
                    "run", "list", "-R", repo, "-L", "20", "--json",
                    "databaseId,workflowName,displayTitle,status,conclusion,headBranch,event,createdAt,url",
                )
            except GhError as e:
                rows.append({"repo": repo, "error": str(e)})
                continue
            for r in data:
                r["repo"] = repo
                rows.append(r)
        rows.sort(key=lambda r: r.get("createdAt") or "", reverse=True)
        return rows

    return cached("runs:" + ",".join(repos), load, force)


def _html_url(api_url: str | None, repo: str) -> str:
    if not api_url:
        return f"https://github.com/{repo}"
    url = api_url.replace("https://api.github.com/repos/", "https://github.com/")
    return url.replace("/pulls/", "/pull/").replace("/commits/", "/commit/")


def notifications(force: bool = False) -> list[dict]:
    def load():
        data = gh_json("api", "notifications?per_page=40")
        out = []
        for n in data:
            repo = (n.get("repository") or {}).get("full_name", "")
            subj = n.get("subject") or {}
            out.append(
                {
                    "id": n.get("id"),
                    "repo": repo,
                    "reason": n.get("reason"),
                    "type": subj.get("type"),
                    "title": subj.get("title"),
                    "url": _html_url(subj.get("url"), repo),
                    "updated": n.get("updated_at"),
                    "unread": n.get("unread"),
                }
            )
        return out

    return cached("notifications", load, force)


def mark_read(thread_id: str) -> None:
    gh("api", "-X", "PATCH", f"notifications/threads/{thread_id}")
    with _lock:
        _cache.pop("notifications", None)
