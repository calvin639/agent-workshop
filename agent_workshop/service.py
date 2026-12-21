"""The workshop's behaviour, independent of HTTP: list sessions, act on them."""

from __future__ import annotations

import os
import re
import shlex
import signal
import subprocess
import threading
import time
import uuid
from pathlib import Path

from . import discovery, github, grills, machines, skills, todos
from .mux import Mux, MuxError
from .config import JsonStore, workshop_home

SESSION_ID_RE = re.compile(r"^[A-Za-z0-9-]{8,64}$")
MODEL_RE = re.compile(r"^[A-Za-z0-9._:\[\]-]{1,64}$")
# CLIs that refuse a positional first message, by command name -> the flag they take it with.
PROMPT_FLAGS = {"agy": "--prompt-interactive"}
# A new pane's terminal takes ~1024 bytes per line until the agent starts, and the first
# message rides on the launch command line. Past this many bytes it is sent after launch.
MAX_LAUNCH_LINE = 900
WAIT_PROMPT = "Wait for instructions."
REPO_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")


class UserError(ValueError):
    """A request the workshop refuses, with a message fit to show the user."""


class Workshop:
    def __init__(self, cfg: dict):
        self.cfg = cfg
        self.disc = discovery.Discovery(cfg["history_days"])
        self.names = JsonStore("names.json", {})
        self.limit_store = JsonStore("usage_limits.json", {})
        self.archive = JsonStore("archive.json", [])
        # Sessions the workshop launched: sessionId -> {pane_id, cwd, started}.
        self.launched = JsonStore("launched.json", {})
        self.links = JsonStore("quick-links.json", [])
        self.mux = Mux(cfg)
        self.grills = grills.Grills()
        self.settings = JsonStore("settings.json", {})
        self.todos = todos.Todos(Path(cfg["workspaces"][0]["path"]) / os.path.expanduser(cfg.get("todo_file", "TODO.md")), cfg["github_repos"], cfg.get("todo_scan_minutes", 5))

    # ── helpers ──────────────────────────────────────────────────────────────
    def check_id(self, sid: str) -> str:
        if not SESSION_ID_RE.match(sid or ""):
            raise UserError("bad session id")
        return sid

    def workspace_path(self, name: str, sub: str = "") -> str:
        for w in self.cfg["workspaces"]:
            if w["name"] == name:
                from .files import safe_path

                p = safe_path(w["path"], sub)
                if not p.is_dir():
                    raise UserError(f"{sub} is not a folder in {name}")
                return str(p)
        raise UserError(f"unknown workspace {name}")

    def project_label(self, cwd: str) -> str:
        for w in self.cfg["workspaces"]:
            if cwd == w["path"] or cwd.startswith(w["path"] + os.sep):
                rel = cwd[len(w["path"]):].lstrip(os.sep)
                return w["name"] + ("/" + rel if rel else "")
        return cwd.replace(str(Path.home()), "~")

    def claude_argv(self) -> list[str]:
        return shlex.split(self.cfg["claude_cmd"])

    def agent_kinds(self) -> dict:
        """Agent CLIs the workshop can start. Claude Code is the only one whose
        transcripts it reads; the others are tracked through their pane."""
        kinds = {"claude": self.cfg["claude_cmd"]}
        kinds.update(self.cfg.get("agents") or {})
        return kinds

    def agent_models(self) -> dict:
        return {kind: self.cfg["models"].get(kind, []) for kind in self.agent_kinds()}

    def _model_args(self, kind: str, model: str = "") -> list[str]:
        model = model or self.cfg["default_models"].get(kind, "")
        if not model:
            return []
        known = self.cfg["models"].get(kind)
        if not MODEL_RE.match(model) or (known and model not in known):
            raise UserError(f"unknown model {model} for {kind}")
        return ["--model", model]

    def _prompt_args(self, kind: str, prompt: str) -> list[str]:
        """The first message as launch arguments. The message is always the last one."""
        if not prompt:
            return []
        flag = PROMPT_FLAGS.get(os.path.basename(shlex.split(self.agent_kinds()[kind])[0]))
        return [flag, prompt] if flag else [prompt]

    def default_agent(self) -> str:
        d = self.settings.read().get("default_agent") or self.cfg.get("default_agent") or "claude"
        return d if d in self.agent_kinds() else "claude"

    def set_default_agent(self, kind: str) -> None:
        if kind not in self.agent_kinds():
            raise UserError(f"unknown agent {kind}")
        self.settings.update(lambda d: {**d, "default_agent": kind})

    @staticmethod
    def pane_row_id(pane_id: str) -> str:
        return "pane-" + re.sub(r"[^A-Za-z0-9]", "-", pane_id).strip("-")

    # ── listing ──────────────────────────────────────────────────────────────
    def sessions(self, query: str = "") -> dict:
        now = time.time()
        live = self.disc.registry()
        transcripts = {t.session_id: t for t in self.disc.scan()}
        panes = self.mux.panes()
        parents = discovery.process_parents() if panes else {}
        pane_ids = {p["pane_id"]: p for p in panes if not p["dead"]}
        # With Herdr's Claude integration a pane names its session exactly.
        by_session = {p["agent_session"]: p for p in panes if p.get("agent_session")}
        names = self.names.read()
        archived = set(self.archive.read())
        launched = self.launched.read()
        prs_by_branch = {}
        hit = github._cache.get("prs")
        if hit:
            for pr in hit[1]:
                if pr.get("branch"):
                    prs_by_branch.setdefault(pr["branch"], pr)

        ids = set(transcripts) | set(live) | {
            sid for sid, l in launched.items() if l.get("pane_id") in pane_ids and l.get("kind", "claude") == "claude"
        }
        rows = []
        used_panes = set()
        for sid in ids:
            t = transcripts.get(sid)
            entry = live.get(sid)
            pane = by_session.get(sid)
            if pane is None and entry:
                pane = Mux.pane_for_pid(int(entry["pid"]), panes, parents)
            if pane is None and sid in launched and launched[sid].get("pane_id") in pane_ids:
                pane = pane_ids[launched[sid]["pane_id"]]
                # Launched but not registered yet (still starting): treat as live.
                entry = entry or {"status": "busy" if now - launched[sid].get("started", 0) < 20 else "idle", "pid": (pane["pids"] or [0])[0]}
            # Herdr reports its own agent state; tmux panes (and Herdr's
            # "unknown") need the screen read and the transcript checked.
            mux_state = pane.get("status") if pane else None
            screen = self.mux.capture(pane["pane_id"]) if pane and mux_state in (None, "unknown") else None
            if t is None:
                t = discovery.Transcript(Path("/dev/null"))
                t.session_id = sid
                t.cwd = (entry or {}).get("cwd") or launched.get(sid, {}).get("cwd", "")
                t.updated = ((entry or {}).get("updatedAt") or 0) / 1000 or launched.get(sid, {}).get("started", now)
                t.started = t.updated
            if pane:
                used_panes.add(pane["pane_id"])
            bucket, question = discovery.classify(t, entry, screen, now, mux_state)
            if bucket == discovery.NEEDS_INPUT and pane and not (question or {}).get("questions"):
                # No question in the transcript yet: read the menu off the screen.
                question = discovery.screen_question(screen or self.mux.capture(pane["pane_id"])) or question
            title = names.get(sid) or t.title or t.first_prompt or (entry or {}).get("name") or "New session"
            ctx = t.context_tokens
            rows.append(
                {
                    "id": sid,
                    "title": title[:160],
                    "custom_name": sid in names,
                    "project": self.project_label(t.cwd) if t.cwd else "",
                    "cwd": t.cwd,
                    "branch": t.branch,
                    "model": t.model,
                    "context_tokens": ctx,
                    "context_pct": round(100 * ctx / self.cfg["context_window"]) if ctx else 0,
                    "compact_at_pct": self.cfg["compact_at_pct"],
                    "bucket": bucket,
                    "question": question,
                    "updated": t.updated,
                    "started": t.started,
                    "last_prompt": t.last_prompt,
                    "live": bool(entry),
                    "pid": (entry or {}).get("pid"),
                    "status": (entry or {}).get("status"),
                    "entrypoint": (entry or {}).get("entrypoint"),
                    "pane_id": pane["pane_id"] if pane else None,
                    "backend": pane["backend"] if pane else None,
                    "mux_state": mux_state,
                    "archived": sid in archived,
                    "pr": {k: prs_by_branch[t.branch][k] for k in ("repo", "number", "url", "title")} if t.branch in prs_by_branch else None,
                }
            )
        rows += self._other_agent_rows(panes, used_panes, launched, names, archived, now)
        rows.sort(key=lambda r: (discovery.BUCKET_ORDER[r["bucket"]], -r["updated"]))
        if query:
            for r in rows:
                t = transcripts.get(r["id"])
                meta = f'{r["project"]} {r["branch"]}'
                r["score"], r["snippet"] = discovery.search_score(query, r["title"], meta, *((t.prompt_text, t.reply_text) if t else ()))
        return {"sessions": rows, "mux": self.mux.status(), "now": now, "default_agent": self.default_agent()}

    def _other_agent_rows(self, panes, used, launched, names, archived, now) -> list[dict]:
        """Agents other than Claude Code (Codex, Gemini, ...): no transcript to
        read, so they are tracked by pane, with Herdr's state when it has one."""
        rows = []
        by_pane = {l.get("pane_id"): (rid, l) for rid, l in launched.items() if l.get("kind", "claude") != "claude"}
        for p in panes:
            if p["pane_id"] in used or p.get("dead"):
                continue
            launch = by_pane.get(p["pane_id"])
            kind = (launch[1].get("kind") if launch else None) or p.get("agent")
            if not kind or kind == "claude":
                continue
            rid = launch[0] if launch else self.pane_row_id(p["pane_id"])
            started = launch[1].get("started", now) if launch else now
            state = p.get("status")
            bucket = {"blocked": discovery.NEEDS_INPUT, "working": discovery.IN_PROGRESS, "idle": discovery.DONE, "done": discovery.DONE}.get(
                state or "", discovery.IN_PROGRESS if now - started < 60 else discovery.DONE
            )
            cwd = (launch[1].get("cwd") if launch else None) or p.get("path", "")
            rows.append(
                {
                    "id": rid, "title": (names.get(rid) or (launch[1].get("title") if launch else None) or f"{kind} agent")[:160],
                    "custom_name": rid in names, "project": self.project_label(cwd) if cwd else "", "cwd": cwd,
                    "branch": "", "model": kind, "context_tokens": 0, "context_pct": 0, "bucket": bucket,
                    "question": {"kind": "prompt", "text": "Waiting for your answer in the terminal", "options": []} if bucket == discovery.NEEDS_INPUT else None,
                    "updated": started, "started": started, "last_prompt": "", "live": True, "pid": None, "status": state,
                    "entrypoint": kind, "pane_id": p["pane_id"], "backend": p["backend"], "mux_state": state,
                    "archived": rid in archived, "pr": None, "agent": kind, "no_transcript": True,
                }
            )
        return rows

    def conversation(self, sid: str) -> dict:
        self.check_id(sid)
        t = self.disc.find(sid)
        if t is None:
            return {"items": [], "updated": 0}
        return {"items": discovery.read_conversation(t.path), "updated": t.updated}

    def _pane(self, sid: str) -> str:
        for row in self.sessions()["sessions"]:
            if row["id"] == sid:
                if row["pane_id"]:
                    return row["pane_id"]
                if row["live"]:
                    raise UserError("This session runs in a plain terminal, so the workshop can't type into it. Reply there, or quit it there and press Resume here. Sessions started inside Herdr can be controlled from here.")
                raise UserError("This session is closed. Press Resume to continue it here.")
        raise UserError("session not found")

    def screen(self, sid: str) -> dict:
        self.check_id(sid)
        pane = self._pane(sid)
        return {"screen": self.mux.capture(pane, 200)}

    # ── actions ──────────────────────────────────────────────────────────────
    def _launch(self, cwd: str, extra: list[str], name: str, sid: str | None, kind: str = "claude", title: str = "") -> dict:
        base = self.claude_argv() if kind == "claude" else shlex.split(self.agent_kinds()[kind])
        try:
            pane = self.mux.new_window(cwd, base + extra, name)
        except MuxError as e:
            raise UserError(str(e))
        sid = sid or self.pane_row_id(pane)

        def remember(d):
            d[sid] = {"pane_id": pane, "cwd": cwd, "started": time.time(), "kind": kind, "title": title}
            return d

        self.launched.update(remember)
        return {"id": sid, "pane_id": pane}

    def _defer_long(self, base: list[str], extra: list[str], prompt: str) -> tuple[list[str], str]:
        """Swap a first message too long for the launch line for WAIT_PROMPT. Returns (extra, text to send later)."""
        if not prompt or len(" ".join(shlex.quote(a) for a in base + extra).encode()) <= MAX_LAUNCH_LINE:
            return extra, ""
        return extra[:-1] + [WAIT_PROMPT], prompt

    def _send_when_ready(self, pane: str, text: str, poll: float = 0.5, settle: float = 1.5, timeout: float = 90) -> None:
        """Send `text` once the agent shows it started: its own echo of WAIT_PROMPT is on screen.

        The shell's echo of the launch command also holds WAIT_PROMPT, but quoted; that one means
        the terminal is still in line mode, where a long line is refused. Retries on a refusal.
        """
        deadline = time.time() + timeout
        while time.time() < deadline:
            try:
                lines = self.mux.capture(pane, 100).splitlines()
                if any(WAIT_PROMPT in ln and "'" not in ln and '"' not in ln for ln in lines):
                    time.sleep(settle)
                    self.mux.send_text(pane, text)
                    return
            except MuxError:
                pass
            time.sleep(poll)

    def _launch_with_first_message(self, cwd, base, extra, prompt, name, sid, kind, title) -> dict:
        extra, later = self._defer_long(base, extra, prompt)
        r = self._launch(cwd, extra, name, sid, kind, title)
        if later:
            threading.Thread(target=self._send_when_ready, args=(r["pane_id"], later), daemon=True).start()
        return r

    def new_session(self, workspace: str, subdir: str, prompt: str, model: str, flow: str, agent: str = "") -> dict:
        cwd = self.workspace_path(workspace, subdir)
        kind = agent or self.default_agent()
        if kind not in self.agent_kinds():
            raise UserError(f"unknown agent {kind}")
        if kind != "claude":
            prompt = (prompt or "").strip()
            if flow:
                if not skills.NAME_RE.match(flow):
                    raise UserError("bad flow name")
                prompt = f"Use the {flow} skill. {prompt}".strip()
            extra = self._model_args(kind, model) + self._prompt_args(kind, prompt)
            base = shlex.split(self.agent_kinds()[kind])
            return self._launch_with_first_message(cwd, base, extra, prompt, f"{kind}-{uuid.uuid4().hex[:4]}", None, kind, prompt[:60])
        sid = str(uuid.uuid4())
        extra = ["--session-id", sid] + self._model_args(kind, model)
        prompt = (prompt or "").strip()
        if flow:
            if not skills.NAME_RE.match(flow):
                raise UserError("bad flow name")
            prompt = f"/{flow} {prompt}".strip()
        if prompt:
            extra.append(prompt)
        if flow:  # plain sessions get Claude's own title; flows get their task
            self.names.update(lambda d: {**d, sid: prompt[:60]})
        return self._launch_with_first_message(cwd, self.claude_argv(), extra, prompt, (flow or "agent") + "-" + sid[:4], sid, "claude", "")

    def resume(self, sid: str) -> dict:
        self.check_id(sid)
        t = self.disc.find(sid)
        if t is None or not t.cwd:
            raise UserError("no transcript for that session")
        if sid in self.disc.registry():
            raise UserError("That session is still running. Quit it in its terminal first, then resume here.")
        if not os.path.isdir(t.cwd):
            raise UserError(f"its folder no longer exists: {t.cwd}")
        return self._launch(t.cwd, ["--resume", sid], "resume-" + sid[:4], sid)

    def send(self, sid: str, text: str) -> None:
        self.check_id(sid)
        if not text.strip():
            raise UserError("empty message")
        try:
            self.mux.send_text(self._pane(sid), text)
        except MuxError as e:
            raise UserError(str(e))

    def key(self, sid: str, key: str) -> None:
        self.check_id(sid)
        try:
            self.mux.send_key(self._pane(sid), key)
        except MuxError as e:
            raise UserError(str(e))

    def interrupt(self, sid: str) -> dict:
        """Stop a busy agent's turn and rewind its conversation to before the last message.

        Escape stops the turn; Claude Code's own rewind (Escape twice, pick the last
        message, "Restore conversation") then drops that message and everything after
        it from the agent's context, and Ctrl-C clears the text it puts back in the
        input box. The caller shows that text for editing. Never restores code.
        """
        self.check_id(sid)
        pane = self._pane(sid)
        row = next((r for r in self.sessions()["sessions"] if r["id"] == sid), None)
        if not row or row.get("bucket") != discovery.IN_PROGRESS:
            return {"rewound": False}

        def press(*keys: str) -> None:
            try:
                for k in keys:
                    self.mux.send_key(pane, k)
                    time.sleep(0.3)
            except MuxError as e:
                raise UserError(str(e))

        def wait_for(test, what: str) -> str:
            for _ in range(40):
                screen = self.mux.capture(pane)
                if test(screen):
                    return screen
                time.sleep(0.15)
            press("Escape")  # back out of whatever screen we are stuck on
            raise UserError(f"Interrupted, but couldn't rewind: {what}. Your last message is still in the chat.")

        press("Escape")
        wait_for(lambda s: "Interrupted" in s, "the agent didn't acknowledge the interrupt")
        press("Escape", "Escape")
        wait_for(lambda s: "Rewind" in s, "the rewind screen didn't open")
        press("Up", "Enter")
        confirm = wait_for(lambda s: re.search(r"^\s*\W?\s*\d\.\s*Restore conversation\s*$", s, re.M) is not None, "no 'Restore conversation' option")
        number = re.search(r"^\s*\W?\s*(\d)\.\s*Restore conversation\s*$", confirm, re.M).group(1)
        press(number)
        wait_for(lambda s: "Rewind" not in s and "Restore conversation" not in s, "the rewind didn't finish")

        def typed() -> str:
            lines = [ln.strip() for ln in self.mux.capture(pane).splitlines() if ln.lstrip().startswith("\u276f")]
            return lines[-1][1:].strip() if lines else ""

        # The restored message takes a moment to appear. Only clear it once it is there:
        # Ctrl-C on an empty box would arm "press again to exit".
        for _ in range(15):
            if typed():
                press("CtrlC")
                break
            time.sleep(0.15)
        if typed():
            raise UserError("Rewound, but the input box still has text: clear it in the terminal before sending.")
        return {"rewound": True}

    def close(self, sid: str) -> None:
        self.check_id(sid)
        row = next((r for r in self.sessions()["sessions"] if r["id"] == sid), None)
        if row is None:
            raise UserError("session not found")
        pid = (self.disc.registry().get(sid) or {}).get("pid")
        if row["pane_id"]:
            self.mux.kill(row["pane_id"])
        elif pid:
            # A plain terminal has no pane to close, so signal the agent itself.
            # The registry can outlive its process, and pids get reused.
            if "claude" not in discovery.process_command(int(pid)):
                raise UserError("That process is no longer a Claude session.")
            os.kill(int(pid), signal.SIGTERM)
        else:
            raise UserError("This session is already closed.")
        # Wait for the agent to exit so the list (and Resume) see it closed.
        for _ in range(30):
            if not pid or not discovery.pid_alive(int(pid)):
                return
            time.sleep(0.1)
        raise UserError("The agent is still shutting down. Try again in a moment.")

    def rename(self, sid: str, name: str) -> None:
        self.check_id(sid)
        name = (name or "").strip()[:120]

        def upd(d):
            if name:
                d[sid] = name
            else:
                d.pop(sid, None)
            return d

        self.names.update(upd)

    def set_archived(self, sid: str, archived: bool) -> None:
        self.check_id(sid)

        def upd(lst):
            s = set(lst)
            (s.add if archived else s.discard)(sid)
            return sorted(s)

        self.archive.update(upd)

    # ── grill sessions ───────────────────────────────────────────────────────
    def create_grill(self, title: str, questions, session_id: str = "", cwd: str = "") -> dict:
        """Store a grill. Without a session id, the agent is the most recently
        active live session in `cwd`."""
        if not session_id and cwd:
            live = [r for r in self.sessions()["sessions"] if r["live"] and r["pane_id"] and r["cwd"] == cwd]
            if live:
                session_id = max(live, key=lambda r: r["updated"])["id"]
        if session_id:
            self.check_id(session_id)
        return self.grills.create(title, questions, session_id, cwd)

    def send_grill(self, gid: str) -> dict:
        g, todo = self.grills.pending(gid)
        if not g.get("session_id"):
            raise UserError("This grill has no agent session to send to. Copy the answers into the chat yourself.")
        self.send(g["session_id"], self.grills.message(g, todo))
        return self.grills.mark_sent(gid, [q["id"] for q in todo])

    def _local_repo(self, repo: str) -> str:
        if not REPO_RE.match(repo or ""):
            raise UserError("bad repo")
        local = self.cfg["repo_paths"].get(repo)
        if not local or not os.path.isdir(local):
            raise UserError(f"No local checkout configured for {repo}. Add it to repo_paths in ~/.agent-workshop/config.json.")
        return local

    def _worktree(self, local: str, name: str, setup: list[list[str]]) -> str:
        """A fresh worktree under ~/.agent-workshop/worktrees, so agents never
        switch branches under your own checkout or under each other."""
        wt = workshop_home() / "worktrees" / name
        if not wt.exists():
            wt.parent.mkdir(parents=True, exist_ok=True)
            p = subprocess.run(["git", "-C", local, "worktree", "add", "--detach", str(wt)], capture_output=True, text=True)
            if p.returncode != 0:
                raise UserError("git worktree add failed: " + p.stderr.strip())
            for cmd in setup:
                p = subprocess.run(cmd, cwd=wt, capture_output=True, text=True)
                if p.returncode != 0:
                    raise UserError(f"{' '.join(cmd[:3])} failed: " + p.stderr.strip())
        return str(wt)

    def _start_task(self, cwd: str, prompt: str, title: str, window: str) -> dict:
        """Start the default agent on a task (Omarchy's `omarchy agent prompt`)."""
        kind = self.default_agent()
        if kind != "claude":
            return self._launch(cwd, self._model_args(kind) + self._prompt_args(kind, prompt), window, None, kind, title)
        sid = str(uuid.uuid4())
        self.names.update(lambda d: {**d, sid: title})
        return self._launch(cwd, ["--session-id", sid] + self._model_args(kind) + [prompt], window, sid)

    def start_on_pr(self, repo: str, number: int, url: str) -> dict:
        local = self._local_repo(repo)
        number = int(number)
        wt = self._worktree(local, f"{repo.replace('/', '-')}-pr-{number}", [["gh", "pr", "checkout", str(number), "-R", repo]])
        prompt = (
            f"You're working on PR #{number} in {repo} ({url}), checked out in this worktree. "
            f"Read the PR description, its CI status (`gh pr checks {number}`) and the review comments "
            f"(`gh pr view {number} --comments`). Summarise what is outstanding, then fix it. "
            f"Run the project's tests before committing, and ask me before you push."
        )
        return self._start_task(wt, prompt, f"PR #{number} · {repo.split('/')[1]}", f"pr-{number}")

    def start_on_run(self, repo: str, run_id: int, branch: str, workflow: str, url: str) -> dict:
        """A failed CI run → an agent that finds the cause and fixes it."""
        local = self._local_repo(repo)
        run_id = int(run_id)
        if branch and not re.match(r"^[A-Za-z0-9._/-]{1,200}$", branch):
            raise UserError("bad branch")
        setup = [["git", "fetch", "origin", branch], ["git", "checkout", "--detach", "FETCH_HEAD"]] if branch else []
        wt = self._worktree(local, f"{repo.replace('/', '-')}-run-{run_id}", setup)
        prompt = (
            f"The GitHub Actions run `{workflow}` on branch `{branch}` failed: {url}. "
            f"Read the failing logs with `gh run view {run_id} -R {repo} --log-failed`, find the cause, and fix it on a "
            f"new branch from this worktree with a test where possible. Run the project's tests before committing. "
            f"If the failure is flaky or infrastructure (secrets, quota, runner), say so instead of changing code. "
            f"Ask me before you push or re-run anything."
        )
        return self._start_task(wt, prompt, f"Fix CI · {workflow[:40]}", f"ci-{run_id}")

    # ── machines (the Pi) ────────────────────────────────────────────────────
    def machines(self, force: bool = False) -> list[dict]:
        return machines.all_status(self.cfg.get("machines") or [], force)

    def machine_logs(self, name: str, kind: str, job: str) -> str:
        try:
            return machines.logs(self.cfg.get("machines") or [], name, kind, job)
        except machines.MachineError as e:
            raise UserError(str(e))

    def start_on_job(self, name: str, kind: str, job_name: str) -> dict:
        ms = self.cfg.get("machines") or []
        machine = next((m for m in ms if m["name"] == name), None)
        if machine is None:
            raise UserError("unknown machine")
        status = machines.status(ms, name)
        job = next((j for j in status.get("jobs", []) if j["name"] == job_name and j["kind"] == kind), None)
        if job is None:
            raise UserError("job not found on that machine")
        try:
            tail = machines.logs(ms, name, kind, job_name, 80) if kind in ("timer", "service", "docker") else ""
        except machines.MachineError as e:
            tail = f"(could not read logs: {e})"
        root = self.cfg["workspaces"][0]["path"]
        return self._start_task(root, machines.failure_prompt(machine, job, tail), f"Fix {name} · {job_name[:40]}", f"{name}-job")

    # ── usage ────────────────────────────────────────────────────────────────
    def usage(self) -> dict:
        prices = self.cfg.get("prices") or {}
        days: dict[str, dict] = {}
        per_session = []

        def cost(model: str, c: dict) -> float | None:
            p = prices.get(model)
            if not p:
                return None
            return sum(c[k] * p.get(k, 0) for k in ("input", "output", "cache_read", "cache_write")) / 1e6

        names = self.names.read()
        for t in self.disc.scan():
            s_tok = {"input": 0, "output": 0, "cache_read": 0, "cache_write": 0}
            s_cost, prompts = 0.0, sum(t.prompts_by_day.values())
            for d, n in t.prompts_by_day.items():
                days.setdefault(d, {"prompts": 0, "sessions": set(), "tokens": dict.fromkeys(s_tok, 0), "cost": 0.0})["prompts"] += n
            for d, models in t.tokens_by_day.items():
                day = days.setdefault(d, {"prompts": 0, "sessions": set(), "tokens": dict.fromkeys(s_tok, 0), "cost": 0.0})
                day["sessions"].add(t.session_id)
                for model, c in models.items():
                    for k in s_tok:
                        day["tokens"][k] += c[k]
                        s_tok[k] += c[k]
                    cc = cost(model, c)
                    if cc is not None:
                        day["cost"] += cc
                        s_cost += cc
            per_session.append(
                {
                    "id": t.session_id,
                    "title": (names.get(t.session_id) or t.title or t.first_prompt or t.session_id)[:120],
                    "project": self.project_label(t.cwd),
                    "model": t.model,
                    "prompts": prompts,
                    "tokens": s_tok,
                    "cost": round(s_cost, 4) if prices else None,
                    "updated": t.updated,
                }
            )
        out_days = [
            {"day": d, "prompts": v["prompts"], "sessions": len(v["sessions"]), "tokens": v["tokens"], "cost": round(v["cost"], 4) if prices else None}
            for d, v in sorted(days.items())
        ]
        per_session.sort(key=lambda s: s["tokens"]["output"] + s["tokens"]["input"], reverse=True)
        return {"days": out_days, "sessions": per_session[:50], "priced": bool(prices), "plan": self.plan_usage()}

    # ── plan limits ──────────────────────────────────────────────────────────
    FIVE_HOURS = 5 * 3600
    WEEK = 7 * 86400

    @staticmethod
    def model_family(model: str) -> str:
        m = (model or "").lower()
        for fam in ("opus", "sonnet", "haiku", "fable"):
            if fam in m:
                return fam
        return "other"

    def limits(self) -> dict:
        """Budgets: config defaults overridden by what was calibrated in the UI."""
        return {**(self.cfg.get("usage_limits") or {}), **self.limit_store.read()}

    def set_limit(self, key: str, percent: float) -> None:
        """Calibrate: claude.ai says `percent` is used and we counted `used`, so budget = used / percent."""
        plan = self.plan_usage()
        base, _, fam = key.partition(":")
        if base not in ("five_hour", "week"):
            raise UserError("unknown limit")
        rows = plan[base]["by_model"] if fam else None
        used = next((r["used"] for r in rows if r["model"] == fam), 0) if rows is not None else plan[base]["used"]
        if not (0 < percent <= 100) or used <= 0:
            raise UserError("need a percentage between 1 and 100, and some counted usage in that window")
        self.limit_store.update(lambda d: {**d, key: int(used * 100 / percent)})

    def clear_limit(self, key: str) -> None:
        self.limit_store.update(lambda d: {k: v for k, v in d.items() if k != key})

    def plan_usage(self, now: float | None = None) -> dict:
        """Rolling five-hour and seven-day usage, counted from the local transcripts.

        The five-hour window opens with the first message after the previous one
        closed and ends five hours later, like the plan's own session window.
        """
        now = now or time.time()
        events = sorted(e for t in self.disc.scan() for e in t.usage_events if e[2] > 0)
        limits = self.limits()

        start = None
        for ts, _, _ in events:
            if start is None or ts >= start + self.FIVE_HOURS:
                start = ts
        five = {"used": 0, "resets_at": None, "by_model": {}}
        if start is not None and now < start + self.FIVE_HOURS:
            five["resets_at"] = start + self.FIVE_HOURS
            for ts, model, n in events:
                if ts >= start:
                    fam = self.model_family(model)
                    five["used"] += n
                    five["by_model"][fam] = five["by_model"].get(fam, 0) + n

        week = {"used": 0, "resets_at": None, "by_model": {}}
        week_events = [e for e in events if e[0] > now - self.WEEK]
        if week_events:
            week["resets_at"] = week_events[0][0] + self.WEEK  # when the oldest counted usage rolls off
        for _, model, n in week_events:
            fam = self.model_family(model)
            week["used"] += n
            week["by_model"][fam] = week["by_model"].get(fam, 0) + n

        def shape(key: str, w: dict) -> dict:
            limit = limits.get(key)
            out = {"key": key, "used": w["used"], "limit": limit, "resets_at": w["resets_at"], "by_model": []}
            if limit:
                out["used_pct"] = round(100 * w["used"] / limit, 1)
                out["left_pct"] = round(max(0.0, 100 - out["used_pct"]), 1)
            for fam, n in sorted(w["by_model"].items(), key=lambda kv: -kv[1]):
                row = {"model": fam, "used": n, "share_pct": round(100 * n / w["used"], 1) if w["used"] else 0}
                fl = limits.get(f"{key}:{fam}")
                if fl:
                    row["limit"] = fl
                    row["used_pct"] = round(100 * n / fl, 1)
                    row["left_pct"] = round(max(0.0, 100 - row["used_pct"]), 1)
                out["by_model"].append(row)
            return out

        return {"now": now, "five_hour": shape("five_hour", five), "week": shape("week", week), "calibrated": bool(limits)}
