#!/usr/bin/env python3
"""Stand-in for `claude` in the end-to-end test: writes the same records."""
import json, os, sys, time, uuid
from datetime import datetime, timezone
home = os.environ["AGENT_WORKSHOP_CLAUDE_HOME"]
args = sys.argv[1:]
sid = args[args.index("--session-id") + 1] if "--session-id" in args else args[args.index("--resume") + 1]
prompt = args[-1] if args and not args[-1].startswith("-") and args[-1] != sid else ""
cwd = os.getcwd()
proj = os.path.join(home, "projects", cwd.replace("/", "-"))
os.makedirs(proj, exist_ok=True); os.makedirs(os.path.join(home, "sessions"), exist_ok=True)
reg = os.path.join(home, "sessions", f"{os.getpid()}.json")
tpath = os.path.join(proj, sid + ".jsonl")
now = lambda: datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
def status(s): json.dump({"pid": os.getpid(), "sessionId": sid, "cwd": cwd, "status": s, "updatedAt": int(time.time()*1000)}, open(reg, "w"))
def log(ev): ev.update(sessionId=sid, cwd=cwd, timestamp=now(), gitBranch="main"); open(tpath, "a").write(json.dumps(ev) + "\n")
def assistant(content, stop="end_turn"):
    log({"type": "assistant", "message": {"id": "msg_" + uuid.uuid4().hex, "role": "assistant", "model": "claude-test", "stop_reason": stop, "content": content, "usage": {"input_tokens": 10, "output_tokens": 5, "cache_read_input_tokens": 1000, "cache_creation_input_tokens": 0}}})
status("busy")
if prompt:
    log({"type": "user", "message": {"role": "user", "content": prompt}})
    assistant([{"type": "tool_use", "id": "toolu_1", "name": "Bash", "input": {"command": "rm -rf build"}}], "tool_use")
    status("idle")
    print("Bash: rm -rf build\nDo you want to proceed?\n❯ 1. Yes\n  2. No", flush=True)
    ans = sys.stdin.readline().strip()
    print("\033[2J\033[H", end="", flush=True)  # the real UI redraws over the prompt
    status("busy")
    log({"type": "user", "message": {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "toolu_1", "content": f"answered {ans}"}]}})
    assistant([{"type": "text", "text": f"Done. You chose {ans}."}])
status("idle")
print("> ", end="", flush=True)
for line in sys.stdin:
    status("busy")
    log({"type": "user", "message": {"role": "user", "content": line.strip()}})
    assistant([{"type": "text", "text": "echo: " + line.strip()}])
    status("idle")
    print("> ", end="", flush=True)
