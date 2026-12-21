"""agent-workshop: start the Workshop and talk to it from a terminal or an agent.

    agent-workshop start            run the server in the background and open the page
    agent-workshop grill new q.json send question cards to the Grill tab
    agent-workshop help             the full list
"""

from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

from . import machines
from .config import load_config, login_token, migrate_legacy_home, workshop_home


def die(msg: str, code: int = 1):
    print(f"agent-workshop: {msg}", file=sys.stderr)
    sys.exit(code)


def port() -> int:
    return int(load_config()["port"])


def base_url() -> str:
    return f"http://127.0.0.1:{port()}"


def api(method: str, path: str, body: dict | None = None, quiet: bool = False):
    """Call the running server. None means it isn't running."""
    req = urllib.request.Request(base_url() + path, method=method)
    if body is not None:
        req.data = json.dumps(body).encode()
        req.add_header("Content-Type", "application/json")
    req.add_header("X-Agent-Workshop", "1")
    tok = workshop_home() / "token"
    if tok.exists():
        req.add_header("Authorization", "Bearer " + tok.read_text().strip())
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            return json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        if quiet:
            return None
        die(json.loads(e.read() or b"{}").get("error", str(e)))
    except OSError:
        return None


NOT_RUNNING = "the Workshop isn't running (agent-workshop start)"


# ── the server ───────────────────────────────────────────────────────────────
def _stop() -> bool:
    pid_file = workshop_home() / "server.pid"
    try:
        pid = int(pid_file.read_text().strip())
        os.kill(pid, signal.SIGTERM)
    except (OSError, ValueError):
        return False
    for _ in range(20):
        try:
            os.kill(pid, 0)
        except OSError:
            break
        time.sleep(0.1)
    pid_file.unlink(missing_ok=True)
    return True


def cmd_start(args):
    """start [--port N] [--no-open]: run the server in the background (re-run to restart)"""
    no_open = "--no-open" in args
    args = [a for a in args if a != "--no-open"]
    p = int(args[args.index("--port") + 1]) if "--port" in args and args.index("--port") + 1 < len(args) else port()
    home = workshop_home()
    home.mkdir(parents=True, exist_ok=True)
    _stop()
    from shutil import which

    if not which("herdr") and not which("tmux"):
        print("note: install Herdr (brew install herdr) so the Workshop can start and answer agents", file=sys.stderr)
    log = open(home / "server.log", "w")
    proc = subprocess.Popen([sys.executable, "-m", "agent_workshop", "serve", "--port", str(p)],
                            stdout=log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, start_new_session=True)
    (home / "server.pid").write_text(f"{proc.pid}\n")
    time.sleep(1)
    if proc.poll() is not None:
        die(f"the server exited at once; see {home / 'server.log'}")
    url = f"http://127.0.0.1:{p}"
    print(f"Agent Workshop: {url}   (log: {home / 'server.log'})")
    if not no_open:
        _open(url)


def cmd_stop(args):
    """stop: stop the background server (agents keep running in Herdr or tmux)"""
    print("stopped" if _stop() else "not running")


def cmd_serve(args):
    """serve [--port N]: run the server in the foreground"""
    from . import server

    server.main(args)


def cmd_status(args):
    """status: is the server up, and where"""
    meta = api("GET", "/api/meta", quiet=True)
    print(f"{'up' if meta else 'down'} on {base_url()}   state in {workshop_home()}")
    sys.exit(0 if meta else 1)


def _open(url: str):
    opener = "open" if sys.platform == "darwin" else "xdg-open"
    try:
        subprocess.call([opener, url], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except OSError:
        pass


def cmd_token(args):
    """token: print the login token"""
    print(login_token())


def cmd_open(args):
    """open: open the page in a browser, logged in"""
    url = base_url()
    if (workshop_home() / "token").exists():
        url += "/login?token=" + login_token()
    _open(url)


# ── agents ───────────────────────────────────────────────────────────────────
def _workspace_for(cwd: Path, cfg: dict) -> tuple[str, str]:
    """The configured workspace that holds cwd, and cwd's path inside it."""
    for w in cfg["workspaces"]:
        root = Path(w["path"])
        if cwd == root or root in cwd.parents:
            return w["name"], str(cwd.relative_to(root))
    return cfg["workspaces"][0]["name"], ""


def cmd_agent(args):
    """agent "<task>" [--agent NAME] [--workspace NAME] [--in SUBDIR] | agent default [NAME]"""
    if args and args[0] == "default":
        if len(args) > 1:
            r = api("POST", "/api/settings", {"default_agent": args[1]})
            if r is None:
                die(NOT_RUNNING)
            print(f"default agent: {r['default_agent']}")
        else:
            meta = api("GET", "/api/meta")
            print((meta or {}).get("default_agent", "claude (Workshop not running)"))
        return
    opts, words = {}, []
    it = iter(args)
    for a in it:
        if a in ("--agent", "--in", "--workspace"):
            opts[a] = next(it, "")
        else:
            words.append(a)
    task = " ".join(words).strip()
    if not task:
        die('usage: agent-workshop agent "<task>" [--agent claude|codex|…] [--workspace NAME] [--in SUBDIR]')
    ws, sub = _workspace_for(Path.cwd().resolve(), load_config())
    if "--workspace" in opts:
        ws, sub = opts["--workspace"], ""
    sub = opts.get("--in", sub if sub != "." else "")
    r = api("POST", "/api/sessions/new", {"workspace": ws, "subdir": sub, "prompt": task, "agent": opts.get("--agent", "")})
    if r is not None:
        print(f"started {r['id']}: follow it in the Workshop: {base_url()}")
        return
    agent = opts.get("--agent") or "claude"
    print("Workshop not running: starting the agent here instead")
    if opts.get("--in"):
        os.chdir(opts["--in"])
    os.execvp(agent, [agent, task])


def cmd_grill(args):
    """grill new <file|-> | grill add <id> <file|->: question cards for the Grill tab; prints the link"""
    if not args or args[0] not in ("new", "add") or len(args) < (3 if args[0] == "add" else 2):
        die('usage: agent-workshop grill new <file.json|->  |  agent-workshop grill add <id> <file.json|->\n'
            '  JSON: {"title": "...", "questions": [{"title": "...", "body": "...", "options": [{"label": "...", "description": "..."}], "recommended": 0}]}\n'
            '  "add" takes {"questions": [...]} or a bare list. Prints the link to send the user.')
    src = args[-1]
    try:
        data = json.loads(sys.stdin.read() if src == "-" else Path(src).read_text())
    except (OSError, ValueError) as e:
        die(f"can't read the questions JSON: {e}")
    if args[0] == "new":
        body = {"title": data.get("title", ""), "questions": data.get("questions"), "cwd": os.getcwd(),
                "session_id": data.get("session_id") or os.environ.get("CLAUDE_SESSION_ID", "")}
        r = api("POST", "/api/grills", body)
    else:
        r = api("POST", f"/api/grills/{args[1]}/round", {"questions": data["questions"] if isinstance(data, dict) else data})
    if r is None:
        die(NOT_RUNNING)
    print(f"{base_url()}/#grill/{r['id']}")


# ── machines ─────────────────────────────────────────────────────────────────
def _machine_cfg() -> list[dict]:
    return load_config().get("machines") or []


def _save_machine(name: str, target: str):
    path = workshop_home() / "config.json"
    cfg = json.loads(path.read_text()) if path.exists() else {}
    cfg["machines"] = [m for m in cfg.get("machines", []) if m.get("name") != name] + [{"name": name, "ssh": target}]
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(cfg, indent=2) + "\n")
    print(f"saved {name} → ssh {target} in {path}")


def cmd_machine(args):
    """machine add <name> <ssh-target> | machine [name] [status|logs <job> [docker]|ssh] | machine --json"""
    if args and args[0] == "--json":
        ms = _machine_cfg()
        print(json.dumps(machines.all_status(ms, force=True) if ms else []))
        return
    if args and args[0] == "add":
        if len(args) != 3:
            die("usage: agent-workshop machine add <name> <ssh-target>   e.g. agent-workshop machine add pi pi@raspberrypi.local")
        name, target = args[1], args[2]
        if not machines.NAME_RE.match(name) or not machines.NAME_RE.match(target):
            die("bad name or target")
        if subprocess.call(["ssh", *machines.SSH_OPTS, target, "true"]) != 0:
            die(f"can't ssh to {target} without a password prompt; check `ssh {target}` works first")
        _save_machine(name, target)
        args = [name, "status"]
    ms = _machine_cfg()
    if not ms:
        die(f'no machines configured; add to {workshop_home() / "config.json"}: "machines": [{{"name": "pi", "ssh": "pi@raspberrypi.local"}}]')
    name = args[0] if args and args[0] in {m["name"] for m in ms} else ms[0]["name"]
    rest = args[1:] if args and args[0] == name else args
    sub = rest[0] if rest else "status"
    if sub == "status":
        st = machines.status(ms, name, force=True)
        if not st.get("ok"):
            die(f"{name} unreachable: {st.get('error')}")
        print(f"{name} ({st['host']})  load {st['load'][0]:.2f}  temp {st.get('temp_c', 0):.0f}°C")
        for j in st["jobs"]:
            print(f"  {'✗' if j['failed'] else '·'} {j['kind']:<7} {j['name'][:60]:<60} {j.get('result') or j.get('active') or ''}")
    elif sub == "logs":
        if len(rest) < 2:
            die("usage: agent-workshop machine [name] logs <job> [docker]")
        print(machines.logs(ms, name, "docker" if "docker" in rest[2:] else "service", rest[1]))
    elif sub == "ssh":
        target = next(m["ssh"] for m in ms if m["name"] == name)
        os.execvp("ssh", ["ssh", target])
    else:
        die("usage: agent-workshop machine [name] [status|logs <job>|ssh]")


# ── bundled skills ───────────────────────────────────────────────────────────
def cmd_skills(args):
    """skills install: link the Workshop's own skills into ~/.claude/skills"""
    if args[:1] != ["install"]:
        die("usage: agent-workshop skills install")
    from .config import claude_home

    dest = claude_home() / "skills"
    dest.mkdir(parents=True, exist_ok=True)
    for src in sorted((Path(__file__).resolve().parent / "skills").iterdir()):
        if not (src / "SKILL.md").exists():
            continue
        link = dest / src.name
        if link.is_symlink():
            link.unlink()
        elif link.exists():
            print(f"skipped {src.name}: {link} exists and is not a link")
            continue
        link.symlink_to(src)
        print(f"linked {link} → {src}")


COMMANDS = {
    "start": cmd_start, "stop": cmd_stop, "serve": cmd_serve, "status": cmd_status, "open": cmd_open, "token": cmd_token,
    "agent": cmd_agent, "grill": cmd_grill, "machine": cmd_machine, "skills": cmd_skills,
}


def main(argv: list[str] | None = None):
    argv = sys.argv[1:] if argv is None else argv
    if not argv or argv[0] in ("-h", "--help", "help"):
        print("agent-workshop: run and track your coding agents from one local page\n")
        for fn in COMMANDS.values():
            print("  " + (fn.__doc__ or "").strip())
        return
    if argv[0] not in COMMANDS:
        die(f"unknown command {argv[0]!r} (agent-workshop help)")
    if migrate_legacy_home():
        print(f"moved ~/.agent-console to {workshop_home()} (the old path is now a link to it)", file=sys.stderr)
    COMMANDS[argv[0]](argv[1:])


if __name__ == "__main__":
    main()
