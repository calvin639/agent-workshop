"""Agent Workshop: one local page to run and watch all your Claude Code sessions.

    agent-workshop serve                 # then open http://127.0.0.1:8090

Standard library only (Python 3.9+). Binds to 127.0.0.1. See README.md.
"""

from __future__ import annotations

import argparse
import hmac
import json
import mimetypes
import os
import re
import sys
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, quote, urlparse

from . import files, github, grills, machines, skills
from .config import load_config, login_token, token_required, workshop_home
from .mux import MuxError
from .service import UserError, Workshop

STATIC = Path(__file__).resolve().parent / "static"


def write_header_ok(headers) -> bool:
    """Every write carries a custom header, which a browser can't add cross-site.
    X-Agent-Console is the name from before the rename; older clients still send it."""
    return headers.get("X-Agent-Workshop") == "1" or headers.get("X-Agent-Console") == "1"


class Handler(BaseHTTPRequestHandler):
    workshop: Workshop
    port: int
    hosts: set = set()
    token: str = ""  # empty = no login needed
    server_version = "agent-workshop"

    def log_message(self, fmt, *args):  # quiet: the page polls every second
        if os.environ.get("AGENT_WORKSHOP_DEBUG"):
            super().log_message(fmt, *args)

    # ── plumbing ─────────────────────────────────────────────────────────────
    def _host_ok(self) -> bool:
        # Refuse requests addressed to any other host name (DNS rebinding).
        host = (self.headers.get("Host") or "").lower()
        return host in self.hosts

    def _authed(self) -> bool:
        if not self.token:
            return True
        given = ""
        for part in (self.headers.get("Cookie") or "").split(";"):
            k, _, v = part.strip().partition("=")
            if k == "ac_token":
                given = v
        auth = self.headers.get("Authorization") or ""
        if auth.startswith("Bearer "):
            given = auth[7:]
        return bool(given) and hmac.compare_digest(given, self.token)

    def _login(self, q: dict):
        """GET /login?token=… sets a cookie; without a valid token, a small form."""
        tok = q.get("token", "")
        if self.token and tok and hmac.compare_digest(tok, self.token):
            self.send_response(303)
            self.send_header("Location", "/")
            self.send_header("Set-Cookie", f"ac_token={self.token}; HttpOnly; SameSite=Strict; Path=/; Max-Age=2592000")
            self.end_headers()
            return
        page = (
            "<!doctype html><meta name=viewport content='width=device-width'><title>Agent Workshop</title>"
            "<body style='font:14px system-ui;background:#0f1115;color:#e4e6eb;display:grid;place-items:center;height:90vh'>"
            "<form action=/login><p>Agent Workshop login token<br><small>(in ~/.agent-workshop/token, or run <code>agent-workshop token</code>)</small></p>"
            "<input name=token type=password autofocus style='width:22em;padding:6px'> <button>Open</button></form>"
        )
        self._send(401 if tok else 200, page.encode(), "text/html; charset=utf-8")

    def _send(self, code: int, body: bytes, ctype: str, extra: dict | None = None):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def json(self, data, code: int = 200):
        self._send(code, json.dumps(data).encode(), "application/json")

    def error(self, code: int, msg: str):
        self.json({"error": msg}, code)

    def body(self) -> dict:
        n = int(self.headers.get("Content-Length") or 0)
        if n > 1_000_000:
            raise UserError("request too large")
        raw = self.rfile.read(n) if n else b"{}"
        try:
            return json.loads(raw or b"{}")
        except ValueError:
            raise UserError("bad JSON")

    def dispatch(self, method: str):
        if not self._host_ok():
            return self.error(403, "bad host")
        # Writes need a custom header: a page on another site can't add one
        # without a CORS preflight, which this server never approves.
        if method != "GET" and not write_header_ok(self.headers):
            return self.error(403, "missing X-Agent-Workshop header")
        url = urlparse(self.path)
        q = {k: v[0] for k, v in parse_qs(url.query).items()}
        if url.path == "/login" and method == "GET":
            return self._login(q)
        if not self._authed():
            if method == "GET" and url.path == "/":
                return self._login({})
            return self.error(401, "login required: open /login")
        try:
            route(self, method, url.path, q)
        except UserError as e:
            self.error(400, str(e))
        except (PermissionError, FileNotFoundError) as e:
            self.error(404 if isinstance(e, FileNotFoundError) else 403, str(e) or type(e).__name__)
        except (github.GhError, MuxError, machines.MachineError, grills.GrillError, ValueError) as e:
            self.error(400, str(e))
        except Exception as e:  # keep serving; show the error on the page
            traceback.print_exc()
            self.error(500, f"{type(e).__name__}: {e}")

    def do_GET(self):
        self.dispatch("GET")

    def do_POST(self):
        self.dispatch("POST")

    def do_PUT(self):
        self.dispatch("PUT")


SESSION_ACTION = re.compile(r"^/api/sessions/([A-Za-z0-9-]{8,64})/([a-z]+)$")


def route(h: Handler, method: str, path: str, q: dict):
    c = h.workshop
    ws = {w["name"]: w["path"] for w in c.cfg["workspaces"]}

    if method == "GET" and (path == "/" or path.startswith("/static/")):
        name = "index.html" if path == "/" else path[len("/static/"):]
        p = (STATIC / name).resolve()
        if STATIC.resolve() not in p.parents or not p.is_file():
            return h.error(404, "not found")
        return h._send(200, p.read_bytes(), mimetypes.guess_type(p.name)[0] or "application/octet-stream")

    if method == "GET" and path == "/api/meta":
        flows = []
        for repo in skills.scan(c.cfg["workspaces"])["repos"]:
            flows += [{"name": s["dir"], "description": s["description"], "flow": s["flow"], "workspace": repo["workspace"]} for s in repo["shared"]]
        return h.json(
            {
                "workspaces": c.cfg["workspaces"],
                "github_repos": c.cfg["github_repos"],
                "mux": c.mux.status(),
                "tmux_session": c.cfg["tmux_session"],
                "herdr_workspace": c.cfg.get("herdr_workspace", "agents"),
                "gh": github.available(),
                "links": c.links.read(),
                "flows": flows,
                "home": str(workshop_home()),
                "agents": sorted(c.agent_kinds()),
                "default_agent": c.default_agent(),
                "models": c.agent_models(),
                "default_models": c.cfg["default_models"],
                "machines": [m["name"] for m in c.cfg.get("machines") or []],
            }
        )

    if method == "GET" and path == "/api/sessions":
        return h.json(c.sessions(q.get("q", "")))

    m = SESSION_ACTION.match(path)
    if m:
        sid, action = m.groups()
        if method == "GET" and action == "conversation":
            return h.json(c.conversation(sid))
        if method == "GET" and action == "screen":
            return h.json(c.screen(sid))
        if method == "POST":
            b = h.body()
            if action == "send":
                c.send(sid, str(b.get("text", "")))
            elif action == "key":
                c.key(sid, str(b.get("key", "")))
            elif action == "interrupt":
                return h.json({"ok": True, **c.interrupt(sid)})
            elif action == "resume":
                return h.json(c.resume(sid))
            elif action == "close":
                c.close(sid)
            elif action == "rename":
                c.rename(sid, str(b.get("name", "")))
            elif action == "archive":
                c.set_archived(sid, bool(b.get("archived", True)))
            else:
                return h.error(404, "unknown action")
            return h.json({"ok": True})

    if method == "POST" and path == "/api/sessions/new":
        b = h.body()
        return h.json(c.new_session(str(b.get("workspace", "")), str(b.get("subdir", "")), str(b.get("prompt", "")), str(b.get("model", "")), str(b.get("flow", "")), str(b.get("agent", ""))))
    if method == "POST" and path == "/api/settings":
        b = h.body()
        if "default_agent" in b:
            c.set_default_agent(str(b["default_agent"]))
        return h.json({"ok": True, "default_agent": c.default_agent()})

    # ── grills ───────────────────────────────────────────────────────────────
    if method == "GET" and path == "/api/grills":
        return h.json({"grills": c.grills.list()})
    if method == "POST" and path == "/api/grills":
        b = h.body()
        return h.json(c.create_grill(str(b.get("title", "")), b.get("questions"), str(b.get("session_id", "")), str(b.get("cwd", ""))))
    gm = re.match(r"^/api/grills/([a-f0-9]{8,32})(?:/([a-z]+))?$", path)
    if gm:
        gid, action = gm.groups()
        if method == "GET" and not action:
            return h.json(c.grills.get(gid))
        if method == "POST":
            b = h.body()
            if action == "round":
                return h.json(c.grills.add_round(gid, b.get("questions")))
            if action == "answer":
                return h.json(c.grills.answer(gid, str(b.get("question", "")), b.get("answer")))
            if action == "send":
                return h.json(c.send_grill(gid))
            if action == "delete":
                c.grills.delete(gid)
                return h.json({"ok": True})

    # ── todos ────────────────────────────────────────────────────────────────
    if method == "GET" and path == "/api/todos":
        return h.json(c.todos.state())
    if method == "POST" and path == "/api/todos/add":
        c.todos.add(str(h.body().get("text", "")))
        return h.json(c.todos.state())
    if method == "POST" and path == "/api/todos/done":
        b = h.body()
        c.todos.set_done(str(b.get("id", "")), bool(b.get("done", True)))
        return h.json(c.todos.state())
    if method == "POST" and path == "/api/todos/remove":
        c.todos.remove(str(h.body().get("id", "")))
        return h.json(c.todos.state())
    if method == "POST" and path == "/api/todos/scan":
        c.todos.scan()
        return h.json(c.todos.state())

    # ── machines ─────────────────────────────────────────────────────────────
    if method == "GET" and path == "/api/machines":
        return h.json({"machines": c.machines(force=q.get("refresh") == "1")})
    if method == "GET" and path == "/api/machines/logs":
        return h.json({"logs": c.machine_logs(q.get("name", ""), q.get("kind", ""), q.get("job", ""))})
    if method == "POST" and path == "/api/machines/start":
        b = h.body()
        return h.json(c.start_on_job(str(b.get("name", "")), str(b.get("kind", "")), str(b.get("job", ""))))

    # ── GitHub ───────────────────────────────────────────────────────────────
    if method == "GET" and path == "/api/prs":
        return h.json({"prs": github.pull_requests(force=q.get("refresh") == "1")})
    if method == "POST" and path == "/api/prs/start":
        b = h.body()
        return h.json(c.start_on_pr(str(b.get("repo", "")), int(b.get("number", 0)), str(b.get("url", ""))))
    if method == "POST" and path == "/api/runs/start":
        b = h.body()
        return h.json(c.start_on_run(str(b.get("repo", "")), int(b.get("run_id", 0)), str(b.get("branch", "")), str(b.get("workflow", ""))[:80], str(b.get("url", ""))))
    if method == "GET" and path == "/api/runs":
        return h.json({"runs": github.runs(c.cfg["github_repos"], force=q.get("refresh") == "1")})
    if method == "GET" and path == "/api/notifications":
        return h.json({"notifications": github.notifications(force=q.get("refresh") == "1")})
    if method == "POST" and path == "/api/notifications/read":
        tid = str(h.body().get("id", ""))
        if not tid.isdigit():
            raise UserError("bad notification id")
        github.mark_read(tid)
        return h.json({"ok": True})

    # ── skills ───────────────────────────────────────────────────────────────
    if method == "GET" and path == "/api/skills":
        return h.json(skills.scan(c.cfg["workspaces"]))
    if method == "POST" and path == "/api/skills/install":
        b = h.body()
        skills.install(c.cfg["workspaces"], str(b.get("workspace", "")), str(b.get("name", "")))
        return h.json({"ok": True})
    if method == "POST" and path == "/api/skills/uninstall":
        skills.uninstall(str(h.body().get("name", "")))
        return h.json({"ok": True})
    if method == "POST" and path == "/api/skills/adopt":
        b = h.body()
        return h.json({"path": skills.adopt(c.cfg["workspaces"], str(b.get("workspace", "")), str(b.get("path", "")))})

    # ── pasted images: saved outside the repo so git never sees them ──────────
    if method == "PUT" and path == "/api/paste":
        n = int(h.headers.get("Content-Length") or 0)
        return h.json({"path": files.save_paste(h.rfile, n, h.headers.get("Content-Type", ""))})

    # ── files ────────────────────────────────────────────────────────────────
    if path.startswith("/api/files/"):
        root = ws.get(q.get("ws", ""))
        if not root:
            raise UserError("unknown workspace")
        rel = q.get("path", "")
        if method == "GET" and path == "/api/files/list":
            return h.json(files.listing(root, rel))
        if method == "GET" and path == "/api/files/view":
            p, mime, is_text = files.describe(root, rel)
            if is_text:
                return h.json({"text": p.read_text(errors="replace"), "mime": mime})
            return h.json({"text": None, "mime": mime, "size": p.stat().st_size})
        if method == "GET" and path == "/api/files/raw":
            p, mime, _ = files.describe(root, rel)
            disp = "attachment" if q.get("download") == "1" else "inline"
            # Served as an image or as a download only — never as live HTML.
            if (disp == "inline" and not mime.startswith("image/")) or mime == "image/svg+xml":
                disp, mime = "attachment", "application/octet-stream"
            return h._send(200, p.read_bytes(), mime, {"Content-Disposition": f"{disp}; filename*=UTF-8''{quote(p.name)}", "Content-Security-Policy": "sandbox"})
        if method == "PUT" and path == "/api/files/upload":
            name = q.get("name", "")
            target = files.safe_path(root, os.path.join(rel, os.path.basename(name)))
            if target.exists() and q.get("overwrite") != "1":
                return h.error(409, f"{os.path.basename(name)} already exists")
            n = int(h.headers.get("Content-Length") or 0)
            return h.json({"path": files.save_upload(root, rel, name, h.rfile, n)})

    if method == "GET" and path == "/api/usage":
        return h.json(c.usage())
    if method == "GET" and path == "/api/usage/plan":
        return h.json(c.plan_usage())
    if method == "POST" and path == "/api/usage/limit":
        b = h.body()
        try:
            pct = float(b.get("percent"))
        except (TypeError, ValueError):
            return h.error(400, "percent must be a number")
        c.set_limit(str(b.get("key", "")), pct)
        return h.json(c.plan_usage())
    if method == "POST" and path == "/api/usage/limit/clear":
        c.clear_limit(str(h.body().get("key", "")))
        return h.json(c.plan_usage())

    h.error(404, "not found")


def main(argv: list[str] | None = None):
    cfg = load_config()
    ap = argparse.ArgumentParser(prog="agent-workshop serve", description="Agent Workshop")
    ap.add_argument("--port", type=int, default=cfg["port"])
    args = ap.parse_args(argv)
    workshop_home().mkdir(parents=True, exist_ok=True)
    Handler.workshop = Workshop(cfg)
    Handler.port = args.port
    Handler.hosts = {f"127.0.0.1:{args.port}", f"localhost:{args.port}"} | {h.lower() for h in cfg.get("allowed_hosts") or []}
    Handler.token = login_token() if token_required(cfg) else ""
    srv = ThreadingHTTPServer((cfg["bind"], args.port), Handler)
    srv.daemon_threads = True
    Handler.workshop.todos.start()
    print(f"Agent Workshop on http://127.0.0.1:{args.port}  (listening on {cfg['bind']}, state in {workshop_home()})")
    if Handler.token:
        print(f"  login required: open http://127.0.0.1:{args.port}/login?token=<token from {workshop_home() / 'token'}>")
    launcher = Handler.workshop.mux.launcher()
    if launcher:
        print(f"  new agents start in {launcher}")
    else:
        print("  ! neither herdr nor tmux found — sessions are visible but the workshop can't start or type into them (brew install herdr)")
    if not github.available():
        print("  ! gh not found — the GitHub tabs will be empty (brew install gh && gh auth login)")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
