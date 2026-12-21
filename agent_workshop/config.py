"""Workshop configuration and the workshop's own small state files.

Everything the workshop owns lives under ~/.agent-workshop/ (override with
AGENT_WORKSHOP_HOME). Deleting that folder loses nothing important: session
names, the archive list and cached GitHub results. The workshop never writes to
Claude Code's own records under ~/.claude.
"""

from __future__ import annotations

import json
import os
import threading
from pathlib import Path

LEGACY_HOME = Path.home() / ".agent-console"  # the name before the project was called Agent Workshop

DEFAULTS = {
    "port": 8090,
    # Folders the Files tab can browse and where new sessions can start.
    # Left empty, the folder the server was started in is the one workspace.
    "workspaces": [],  # e.g. [{"name": "myrepo", "path": "~/code/myrepo"}]
    # GitHub repos to watch for PRs, CI runs and notifications (owner/name).
    "github_repos": [],  # e.g. ["owner/myrepo"]
    # Local checkout for each repo, used to start an agent on a PR.
    "repo_paths": {},  # e.g. {"owner/myrepo": "~/code/myrepo"}
    "claude_cmd": "claude",
    # Other agent CLIs the workshop can start: name -> command. Claude Code is always available.
    "agents": {},  # e.g. {"codex": "codex"}
    # The model dropdown for each agent, and what's used when none is chosen
    # (passed as --model). An agent with no list starts on its own default.
    "models": {"claude": ["haiku", "sonnet", "opus", "fable"]},
    "default_models": {"claude": "sonnet"},
    "default_agent": "claude",  # changeable from the page; stored in settings.json
    # Machines to watch over SSH, e.g. [{"name": "pi", "ssh": "pi@raspberrypi.local"}]
    "machines": [],
    # The Todos tab: your list, in this file at the root of the first workspace
    # (or an absolute path), and how often
    # to look for open work (uncommitted changes, failed runs, PRs).
    "todo_file": "TODO.md",
    "todo_scan_minutes": 5,
    # Network: keep 127.0.0.1 unless you reach the workshop from another device.
    "bind": "127.0.0.1",
    # Extra Host headers to accept, e.g. ["agentbox.tailnet-name.ts.net:8090"].
    "allowed_hosts": [],
    # "auto" requires a login token whenever bind is not loopback.
    "token_required": "auto",
    # Where new agents run: "auto" (Herdr if installed, else tmux), "herdr" or "tmux".
    "backend": "auto",
    "herdr_workspace": "agents",  # Herdr workspace label for workshop-started agents
    "herdr_session": "",  # named Herdr session; "" = Herdr's default
    "tmux_session": "agents",
    # Only list transcripts touched within this many days.
    "history_days": 14,
    "context_window": 200000,
    # Context % at which Claude Code is about to auto-compact; the bar flashes from here.
    "compact_at_pct": 92,
    # Plan budgets in tokens (input + output + cache writes), for the Usage tab's "left"
    # figures and the low-usage alerts. Easiest to set from the Usage tab (Calibrate).
    # Keys: "five_hour", "week", and optionally "week:opus", "week:sonnet", "week:haiku".
    "usage_limits": {},
    # Optional USD per million tokens, e.g.
    # {"claude-opus-5-5": {"input": 0, "output": 0, "cache_read": 0, "cache_write": 0}}
    # Left empty, the Usage tab shows tokens only.
    "prices": {},
}


def workshop_home() -> Path:
    return Path(os.environ.get("AGENT_WORKSHOP_HOME", Path.home() / ".agent-workshop"))


def migrate_legacy_home() -> bool:
    """Move ~/.agent-console to ~/.agent-workshop once, leaving a symlink at the
    old path so worktrees and scripts that recorded it keep working."""
    new = Path.home() / ".agent-workshop"
    if os.environ.get("AGENT_WORKSHOP_HOME") or new.exists() or LEGACY_HOME.is_symlink() or not LEGACY_HOME.is_dir():
        return False
    LEGACY_HOME.rename(new)
    LEGACY_HOME.symlink_to(new)
    return True


def claude_home() -> Path:
    return Path(os.environ.get("AGENT_WORKSHOP_CLAUDE_HOME", Path.home() / ".claude"))


def load_config() -> dict:
    cfg = json.loads(json.dumps(DEFAULTS))
    path = workshop_home() / "config.json"
    if path.exists():
        try:
            cfg.update(json.loads(path.read_text()))
        except (OSError, ValueError) as e:
            print(f"agent-workshop: ignoring unreadable {path}: {e}")
    # Environment overrides, handy in a container.
    for key, env in (("bind", "AGENT_WORKSHOP_BIND"), ("token_required", "AGENT_WORKSHOP_TOKEN_REQUIRED")):
        if os.environ.get(env):
            cfg[key] = os.environ[env]
    if os.environ.get("AGENT_WORKSHOP_PORT"):
        cfg["port"] = int(os.environ["AGENT_WORKSHOP_PORT"])
    if not cfg["workspaces"]:
        cfg["workspaces"] = [{"name": Path.cwd().name, "path": str(Path.cwd())}]
    for w in cfg["workspaces"]:
        w["path"] = str(Path(os.path.expanduser(w["path"])).resolve())
    cfg["repo_paths"] = {k: os.path.expanduser(v) for k, v in cfg["repo_paths"].items()}
    return cfg


class JsonStore:
    """A tiny JSON file under workshop_home(), safe across request threads."""

    def __init__(self, name: str, default):
        self.path = workshop_home() / name
        self.default = default
        self.lock = threading.Lock()

    def read(self):
        with self.lock:
            try:
                return json.loads(self.path.read_text())
            except (OSError, ValueError):
                return json.loads(json.dumps(self.default))

    def update(self, fn):
        with self.lock:
            try:
                data = json.loads(self.path.read_text())
            except (OSError, ValueError):
                data = json.loads(json.dumps(self.default))
            data = fn(data)
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(data, indent=2))
            tmp.replace(self.path)
            return data


def login_token() -> str:
    """The workshop's login token, created on first use (~/.agent-workshop/token)."""
    import secrets

    path = workshop_home() / "token"
    try:
        tok = path.read_text().strip()
        if tok:
            return tok
    except OSError:
        pass
    tok = secrets.token_urlsafe(24)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(tok + "\n")
    os.chmod(path, 0o600)
    return tok


def token_required(cfg: dict) -> bool:
    v = str(cfg.get("token_required", "auto")).lower()
    if v in ("1", "true", "yes"):
        return True
    if v in ("0", "false", "no"):
        return False
    return cfg.get("bind") not in ("127.0.0.1", "localhost", "::1")
