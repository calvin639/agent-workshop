"""Run and control agents through Herdr (https://herdr.dev), the agent multiplexer.

Herdr owns the terminals. Compared with plain tmux it adds what the workshop
needs most: its own per-agent state (working / blocked / done / idle), read
from each agent's known screens or reported exactly by its hooks, and a JSON
CLI to list agents, read a pane, type into it and close it.

Agents the workshop starts open as tabs in one Herdr workspace (label "agents"
by default), so they also show up in the Herdr app on your Mac. Agents you start
in Herdr yourself are found too, and can be answered from the workshop.

Every call goes through the `herdr` CLI; the workshop never talks to the socket.
"""

from __future__ import annotations

import json
import os
import shlex
import shutil
import subprocess
import threading
import time

# Workshop key names -> Herdr key-combo syntax.
KEYS = {
    "Enter": "enter",
    "Escape": "esc",
    "Up": "up",
    "Down": "down",
    "Left": "left",
    "Right": "right",
    "Tab": "tab",
    "Space": "space",
    "ShiftTab": "shift+tab",
    "CtrlC": "ctrl+c",
    "y": "y",
    "n": "n",
    **{str(i): str(i) for i in range(1, 10)},
}

SESSION = os.environ.get("AGENT_WORKSHOP_HERDR_SESSION", "")  # "" = Herdr's default session
PID_RECHECK_S = 30


class HerdrError(RuntimeError):
    pass


def available() -> bool:
    return shutil.which("herdr") is not None


def _env() -> dict:
    env = dict(os.environ)
    if SESSION:
        env["HERDR_SESSION"] = SESSION
    return env


def _run(*args: str, timeout: int = 10) -> subprocess.CompletedProcess:
    try:
        return subprocess.run(["herdr", *args], capture_output=True, text=True, timeout=timeout, env=_env())
    except FileNotFoundError:
        raise HerdrError("herdr is not installed (brew install herdr)")
    except subprocess.TimeoutExpired:
        raise HerdrError(f"herdr {' '.join(args[:2])} timed out")


def _call(*args: str) -> dict:
    """Run a herdr API command and return its `result` object."""
    p = _run(*args)
    if p.returncode != 0:
        msg = p.stderr.strip() or p.stdout.strip()
        try:
            err = json.loads(msg).get("error") or {}
            msg = f"{err.get('code', 'error')}: {err.get('message', '')}".strip(": ")
        except ValueError:
            pass
        raise HerdrError(f"herdr {' '.join(args[:2])}: {msg or 'failed'}")
    if not p.stdout.strip():  # input commands (pane run, send-keys) print nothing
        return {}
    try:
        return json.loads(p.stdout).get("result") or {}
    except ValueError:
        raise HerdrError(f"herdr {' '.join(args[:2])}: unexpected output")


def server_running() -> bool:
    if not available():
        return False
    try:
        p = _run("status", "server", timeout=5)
    except HerdrError:
        return False
    return p.returncode == 0 and "status: running" in p.stdout


def ensure_server(log_path: str) -> None:
    """Start a headless Herdr server if none runs. The Herdr app attaches to it."""
    if server_running():
        return
    with open(log_path, "ab") as log:
        subprocess.Popen(["herdr", "server"], stdout=log, stderr=log, stdin=subprocess.DEVNULL, env=_env(), start_new_session=True)
    for _ in range(50):
        if server_running():
            return
        time.sleep(0.1)
    raise HerdrError(f"herdr server did not start; see {log_path}")


class _PidCache:
    """pane_id -> pids running in it, from `pane process-info` (one call per pane)."""

    def __init__(self):
        self.lock = threading.Lock()
        self.data: dict[str, tuple[float, list[int]]] = {}

    def get(self, pane_id: str) -> list[int]:
        now = time.time()
        with self.lock:
            hit = self.data.get(pane_id)
        if hit and now - hit[0] < PID_RECHECK_S and all(_alive(p) for p in hit[1]):
            return hit[1]
        try:
            info = _call("pane", "process-info", "--pane", pane_id).get("process_info") or {}
        except HerdrError:
            return hit[1] if hit else []
        pids = [int(p["pid"]) for p in info.get("foreground_processes") or [] if p.get("pid")]
        if info.get("shell_pid"):
            pids.append(int(info["shell_pid"]))
        with self.lock:
            self.data[pane_id] = (now, pids)
        return pids


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except OSError:
        return True
    return True


_pids = _PidCache()


def panes() -> list[dict]:
    """Every pane in the Herdr session, with Herdr's agent state where it detects one."""
    if not server_running():
        return []
    try:
        all_panes = _call("pane", "list").get("panes") or []
        agents = {a["pane_id"]: a for a in _call("agent", "list").get("agents") or []}
    except HerdrError:
        return []
    out = []
    for p in all_panes:
        a = agents.get(p["pane_id"])
        session = (a or p).get("agent_session") or {}
        out.append(
            {
                "backend": "herdr",
                "pane_id": p["pane_id"],
                "tab_id": p.get("tab_id"),
                "workspace_id": p.get("workspace_id"),
                "path": p.get("foreground_cwd") or p.get("cwd") or "",
                "agent": (a or {}).get("agent"),
                "status": (a or {}).get("agent_status") if a else None,
                # Set when Herdr's Claude integration is installed: the exact session id.
                "agent_session": session.get("value") if session.get("agent") in (None, "claude") else None,
                # pids are looked up lazily, only for panes that run an agent.
                "pids": _pids.get(p["pane_id"]) if a else [],
                "dead": False,
            }
        )
    return out


def _workspace(label: str, cwd: str) -> str:
    for w in _call("workspace", "list").get("workspaces") or []:
        if w.get("label") == label:
            return w["workspace_id"]
    return _call("workspace", "create", "--cwd", cwd, "--label", label, "--no-focus")["workspace"]["workspace_id"]


def new_window(group: str, cwd: str, argv: list[str], name: str, log_path: str) -> str:
    """Open a tab in the `group` workspace, start `argv` in it, return the pane id."""
    ensure_server(log_path)
    ws = _workspace(group, cwd)
    res = _call("tab", "create", "--workspace", ws, "--cwd", cwd, "--label", name[:30], "--no-focus")
    pane = res["root_pane"]["pane_id"]
    _call("pane", "run", pane, " ".join(shlex.quote(a) for a in argv))
    return pane


def send_text(pane_id: str, text: str, submit: bool = True) -> None:
    if submit:
        # `pane run` writes the text and Enter together, so nothing lands between them.
        _call("pane", "run", pane_id, text)
    else:
        _call("pane", "send-text", pane_id, text)


def send_key(pane_id: str, key: str) -> None:
    if key not in KEYS:
        raise HerdrError(f"key not allowed: {key}")
    _call("pane", "send-keys", pane_id, KEYS[key])


def capture(pane_id: str, lines: int = 0) -> str:
    args = ["pane", "read", pane_id]
    args += ["--source", "recent", "--lines", str(lines)] if lines else ["--source", "visible"]
    p = _run(*args)
    return p.stdout if p.returncode == 0 else ""


def kill_window(pane_id: str) -> None:
    """Close the tab holding the pane (falls back to closing just the pane)."""
    try:
        tab = (_call("pane", "get", pane_id).get("pane") or {}).get("tab_id")
        if tab:
            _call("tab", "close", tab)
            return
    except HerdrError:
        pass
    try:
        _call("pane", "close", pane_id)
    except HerdrError:
        pass
