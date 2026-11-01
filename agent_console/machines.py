"""Watch other machines (your Raspberry Pi) over SSH: health, jobs, logs.

Configured in ~/.agent-console/config.json:

    "machines": [{"name": "pi", "ssh": "pi@raspberrypi.local"}]

`ssh` is anything `ssh` accepts, including a Host alias from ~/.ssh/config
(e.g. "mypi"). `wi machine add pi mypi` checks it connects and saves it.
"local" runs the probe on this machine instead (useful when the console runs
on the Pi itself, and in tests).

Each status check is one SSH call that runs a small Python probe on the
machine (Raspberry Pi OS ships python3). It reports systemd timers and
services, failed units, cron entries and Docker containers, so whichever way a
job is scheduled it shows up. Nothing is installed on the machine.
"""

from __future__ import annotations

import json
import re
import subprocess
import threading
import time

NAME_RE = re.compile(r"^[A-Za-z0-9_.@:-]{1,128}$")
SSH_OPTS = ["-o", "BatchMode=yes", "-o", "ConnectTimeout=6", "-o", "ServerAliveInterval=5"]
CACHE_S = 20

# Runs on the machine. Prints one JSON object. Must stay Python 3.7 compatible.
PROBE = r'''
import json, os, shutil, socket, subprocess, time

def run(*a, timeout=10):
    try:
        p = subprocess.run(a, stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True, timeout=timeout)
        return p.returncode, p.stdout
    except Exception as e:
        return 1, ""

def props(unit, names):
    rc, out = run("systemctl", "show", unit, "-p", ",".join(names))
    d = {}
    for line in out.splitlines():
        if "=" in line:
            k, v = line.split("=", 1)
            d[k] = v
    return d

out = {"host": socket.gethostname(), "time": time.time()}
try:
    with open("/proc/uptime") as f:
        out["uptime_s"] = float(f.read().split()[0])
    out["load"] = list(os.getloadavg())
    mem = {}
    with open("/proc/meminfo") as f:
        for line in f:
            k, v = line.split(":", 1)
            mem[k] = int(v.split()[0]) * 1024
    out["mem"] = {"total": mem.get("MemTotal", 0), "available": mem.get("MemAvailable", 0)}
except Exception:
    pass
du = shutil.disk_usage("/")
out["disk"] = {"total": du.total, "used": du.used}
for path in ("/sys/class/thermal/thermal_zone0/temp",):
    try:
        with open(path) as f:
            out["temp_c"] = int(f.read().strip()) / 1000.0
    except Exception:
        pass

jobs = []
if shutil.which("systemctl"):
    rc, units = run("systemctl", "list-units", "--type=timer", "--all", "--no-legend", "--plain", "--no-pager")
    for line in units.splitlines():
        timer = line.split()[0] if line.split() else ""
        if not timer.endswith(".timer"):
            continue
        tp = props(timer, ["Unit", "LastTriggerUSec", "NextElapseUSecRealtime", "ActiveState"])
        svc = tp.get("Unit") or timer[:-6] + ".service"
        sp = props(svc, ["Result", "ExecMainStatus", "ActiveState", "Description", "ExecMainExitTimestamp"])
        jobs.append({"kind": "timer", "name": svc, "timer": timer, "description": sp.get("Description", ""),
                     "last_run": tp.get("LastTriggerUSec", ""), "next_run": tp.get("NextElapseUSecRealtime", ""),
                     "active": sp.get("ActiveState", ""), "result": sp.get("Result", ""),
                     "exit_status": sp.get("ExecMainStatus", ""), "failed": sp.get("Result", "success") not in ("success", "")})
    rc, failed = run("systemctl", "list-units", "--failed", "--no-legend", "--plain", "--no-pager")
    seen = {j["name"] for j in jobs}
    for line in failed.splitlines():
        unit = line.split()[0] if line.split() else ""
        if unit and unit not in seen:
            sp = props(unit, ["Result", "Description", "ExecMainStatus"])
            jobs.append({"kind": "service", "name": unit, "description": sp.get("Description", ""), "active": "failed",
                         "result": sp.get("Result", ""), "exit_status": sp.get("ExecMainStatus", ""), "failed": True})
rc, cron = run("crontab", "-l")
if rc == 0:
    for line in cron.splitlines():
        s = line.strip()
        if s and not s.startswith("#") and not ("=" in s.split()[0]):
            jobs.append({"kind": "cron", "name": s, "failed": False})
if shutil.which("docker"):
    rc, ps = run("docker", "ps", "-a", "--format", "{{json .}}")
    for line in ps.splitlines():
        try:
            c = json.loads(line)
        except ValueError:
            continue
        status = c.get("Status", "")
        bad = status.startswith("Exited") and not status.startswith("Exited (0)") or "Restarting" in status or "unhealthy" in status
        jobs.append({"kind": "docker", "name": c.get("Names", ""), "description": c.get("Image", ""),
                     "active": c.get("State", ""), "result": status, "failed": bool(bad)})
out["jobs"] = jobs
print(json.dumps(out))
'''

_cache: dict[str, tuple[float, dict]] = {}
_lock = threading.Lock()


class MachineError(RuntimeError):
    pass


def _target(machines: list[dict], name: str) -> str:
    for m in machines:
        if m.get("name") == name:
            return m["ssh"]
    raise MachineError(f"unknown machine {name}")


def _run_on(target: str, argv: list[str] | None, stdin: str | None = None, timeout: int = 25) -> str:
    """Run argv (or `python3 -` with stdin) on the machine."""
    if target == "local":
        cmd = argv or ["python3", "-"]
    else:
        remote = " ".join(_q(a) for a in (argv or ["python3", "-"]))
        cmd = ["ssh", *SSH_OPTS, target, remote]
    try:
        p = subprocess.run(cmd, input=stdin, capture_output=True, text=True, timeout=timeout)
    except FileNotFoundError:
        raise MachineError("ssh is not installed")
    except subprocess.TimeoutExpired:
        raise MachineError(f"{target}: timed out")
    if p.returncode != 0 and not p.stdout:
        raise MachineError(f"{target}: {p.stderr.strip() or 'command failed'}")
    return p.stdout


def _q(s: str) -> str:
    import shlex

    return shlex.quote(s)


def status(machines: list[dict], name: str, force: bool = False) -> dict:
    now = time.time()
    with _lock:
        hit = _cache.get(name)
    if hit and not force and now - hit[0] < CACHE_S:
        return hit[1]
    target = _target(machines, name)
    try:
        data = json.loads(_run_on(target, None, PROBE))
        data["ok"] = True
    except (MachineError, ValueError) as e:
        data = {"ok": False, "error": str(e)}
    data["name"], data["ssh"] = name, target
    with _lock:
        _cache[name] = (now, data)
    return data


def all_status(machines: list[dict], force: bool = False) -> list[dict]:
    return [status(machines, m["name"], force) for m in machines]


def logs(machines: list[dict], name: str, kind: str, job: str, lines: int = 200) -> str:
    """Recent logs for one job: journal for systemd units, `docker logs` for containers."""
    if not NAME_RE.match(job or ""):
        raise MachineError("bad job name")
    lines = max(10, min(int(lines), 2000))
    target = _target(machines, name)
    if kind in ("timer", "service"):
        argv = ["journalctl", "-u", job, "-n", str(lines), "--no-pager", "-o", "short-iso"]
    elif kind == "docker":
        argv = ["docker", "logs", "--tail", str(lines), job]
    else:
        raise MachineError("logs are available for systemd units and docker containers")
    return _run_on(target, argv)


def failure_prompt(machine: dict, job: dict, log_tail: str) -> str:
    """The task handed to an agent when a job fails (Omarchy's crash → agent idea)."""
    return (
        f"The {job.get('kind')} job `{job.get('name')}` on machine `{machine['name']}` "
        f"(ssh {machine['ssh']}) is failing: result={job.get('result')!r}, exit={job.get('exit_status')!r}.\n"
        f"Last log lines:\n```\n{log_tail[-3000:]}\n```\n"
        "Find the cause. You can inspect the machine over ssh (read-only first: logs, unit files, configs). "
        "If the job's code lives in this repo (see infra/pi/), fix it there with a test where you can, and "
        "say exactly how to redeploy it. Ask me before changing anything on the machine itself."
    )
