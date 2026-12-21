"""Run agents in panes of one tmux session and talk to them through the pane.

Every agent the workshop starts gets its own window in the tmux session named by
`tmux_session` (default "agents"). You can attach from any terminal with
`tmux attach -t agents` and see exactly what the workshop sees.
"""

from __future__ import annotations

import shlex
import shutil
import subprocess

# Single keys the key row may send, mapped to tmux key names.
ALLOWED_KEYS = {
    "Enter": "Enter",
    "Escape": "Escape",
    "Up": "Up",
    "Down": "Down",
    "Left": "Left",
    "Right": "Right",
    "Tab": "Tab",
    "Space": "Space",
    "ShiftTab": "BTab",
    "CtrlC": "C-c",
    "y": "y",
    "n": "n",
    **{str(i): str(i) for i in range(1, 10)},
}


class TmuxError(RuntimeError):
    pass


def available() -> bool:
    return shutil.which("tmux") is not None


def _tmux(*args: str, check: bool = True) -> str:
    try:
        p = subprocess.run(["tmux", *args], capture_output=True, text=True, timeout=10)
    except FileNotFoundError:
        raise TmuxError("tmux is not installed (brew install tmux)")
    if check and p.returncode != 0:
        raise TmuxError(p.stderr.strip() or f"tmux {args[0]} failed")
    return p.stdout


def panes() -> list[dict]:
    """Every pane on the tmux server, with the pid of the process it runs."""
    if not available():
        return []
    fmt = "#{session_name}\t#{window_index}\t#{window_name}\t#{pane_id}\t#{pane_pid}\t#{pane_current_command}\t#{pane_current_path}\t#{pane_dead}"
    out = _tmux("list-panes", "-a", "-F", fmt, check=False)
    result = []
    for line in out.splitlines():
        parts = line.split("\t")
        if len(parts) != 8 or not parts[4].isdigit():
            continue
        result.append(
            {
                "backend": "tmux",
                "pids": [int(parts[4])],
                "status": None,
                "agent_session": None,
                "session": parts[0],
                "window": parts[1],
                "window_name": parts[2],
                "pane_id": parts[3],
                "pid": int(parts[4]),
                "command": parts[5],
                "path": parts[6],
                "dead": parts[7] == "1",
            }
        )
    return result


def ensure_session(name: str, cwd: str) -> None:
    if subprocess.run(["tmux", "has-session", "-t", f"={name}"], capture_output=True).returncode != 0:
        _tmux("new-session", "-d", "-s", name, "-n", "console-home", "-c", cwd)


def new_window(session: str, cwd: str, argv: list[str], name: str) -> str:
    """Start `argv` in a new window and return its pane id."""
    ensure_session(session, cwd)
    cmd = " ".join(shlex.quote(a) for a in argv)
    # Keep the pane open after the agent exits so its last screen stays readable.
    out = _tmux(
        "new-window", "-d", "-P", "-F", "#{pane_id}", "-t", f"={session}:", "-n", name[:30], "-c", cwd,
        f"{cmd}; echo; echo '[agent exited — this window can be closed]'; exec $SHELL -l",
    )
    return out.strip()


def send_text(pane_id: str, text: str, submit: bool = True) -> None:
    # -l sends the text literally, so words like "Enter" are not read as keys.
    if text:
        _tmux("send-keys", "-t", pane_id, "-l", text)
    if submit:
        _tmux("send-keys", "-t", pane_id, "Enter")


def send_key(pane_id: str, key: str) -> None:
    if key not in ALLOWED_KEYS:
        raise TmuxError(f"key not allowed: {key}")
    _tmux("send-keys", "-t", pane_id, ALLOWED_KEYS[key])


def capture(pane_id: str, lines: int = 0) -> str:
    """The visible screen, plus `lines` of scrollback above it."""
    args = ["capture-pane", "-p", "-J", "-t", pane_id]
    if lines:
        args += ["-S", f"-{lines}"]
    return _tmux(*args, check=False)


def kill_window(pane_id: str) -> None:
    _tmux("kill-window", "-t", pane_id, check=False)
