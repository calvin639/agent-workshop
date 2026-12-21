"""One interface over the two terminal backends: Herdr (preferred) and tmux.

`backend` in the config picks which one starts new agents: "auto" (Herdr when
it is installed, else tmux), "herdr" or "tmux". Panes from both are always
listed, so sessions already running under either one stay visible and
controllable. A pane id says which backend owns it: tmux ids start with "%",
Herdr ids look like "w1:p2".
"""

from __future__ import annotations

from . import herdrctl, tmuxctl
from .config import workshop_home


class MuxError(RuntimeError):
    pass


def _mod(pane_id: str):
    return tmuxctl if pane_id.startswith("%") else herdrctl


class Mux:
    def __init__(self, cfg: dict):
        self.cfg = cfg
        if cfg.get("herdr_session"):
            herdrctl.SESSION = cfg["herdr_session"]

    def launcher(self) -> str | None:
        want = self.cfg.get("backend", "auto")
        if want in ("auto", "herdr") and herdrctl.available():
            return "herdr"
        if want in ("auto", "tmux") and tmuxctl.available():
            return "tmux"
        return None

    def status(self) -> dict:
        return {"launcher": self.launcher(), "herdr": herdrctl.available(), "tmux": tmuxctl.available()}

    def panes(self) -> list[dict]:
        return herdrctl.panes() + tmuxctl.panes()

    @staticmethod
    def pane_for_pid(pid: int, panes: list[dict], parents: dict[int, int]) -> dict | None:
        """The pane running `pid` itself or one of its ancestors."""
        owner = {}
        for p in panes:
            for q in p.get("pids") or []:
                owner.setdefault(q, p)
        for _ in range(10):
            if not pid:
                return None
            if pid in owner:
                return owner[pid]
            pid = parents.get(pid, 0)
        return None

    def new_window(self, cwd: str, argv: list[str], name: str) -> str:
        which = self.launcher()
        try:
            if which == "herdr":
                return herdrctl.new_window(self.cfg.get("herdr_workspace", "agents"), cwd, argv, name, str(workshop_home() / "herdr-server.log"))
            if which == "tmux":
                return tmuxctl.new_window(self.cfg["tmux_session"], cwd, argv, name)
        except (herdrctl.HerdrError, tmuxctl.TmuxError) as e:
            raise MuxError(str(e))
        raise MuxError("Neither Herdr nor tmux is installed: brew install herdr (or tmux)")

    def send_text(self, pane_id: str, text: str) -> None:
        self._do(lambda m: m.send_text(pane_id, text), pane_id)

    def send_key(self, pane_id: str, key: str) -> None:
        self._do(lambda m: m.send_key(pane_id, key), pane_id)

    def capture(self, pane_id: str, lines: int = 0) -> str:
        return _mod(pane_id).capture(pane_id, lines)

    def kill(self, pane_id: str) -> None:
        self._do(lambda m: m.kill_window(pane_id), pane_id)

    @staticmethod
    def _do(fn, pane_id: str):
        try:
            return fn(_mod(pane_id))
        except (herdrctl.HerdrError, tmuxctl.TmuxError) as e:
            raise MuxError(str(e))
