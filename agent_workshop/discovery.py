"""Find Claude Code sessions and work out what each one is doing.

Two records, both written by Claude Code itself and only ever read here:

- ~/.claude/sessions/<pid>.json — one file per running process: pid, sessionId,
  cwd, name and a live `status` ("busy" while the agent works, "idle" when its
  turn is over). A file whose pid is dead is a leftover.
- ~/.claude/projects/<cwd-slug>/<sessionId>.jsonl — the transcript, one event
  per line, appended as the conversation goes.

Transcripts are parsed incrementally: each file keeps its read offset, so a
poll only reads the lines appended since the last one.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import threading
import time
from datetime import datetime, timezone
from itertools import islice
from pathlib import Path

from .config import claude_home

NEEDS_INPUT, IN_PROGRESS, DONE, CLOSED = "needs_input", "in_progress", "done", "closed"
BUCKET_ORDER = {NEEDS_INPUT: 0, IN_PROGRESS: 1, DONE: 2, CLOSED: 3}

# Registry statuses that mean the agent waits for a human. "busy"/"idle" are the
# two seen in practice; anything else that smells like waiting is treated as such.
WAITING_STATUS_WORDS = ("wait", "input", "permission", "approval", "blocked", "ask")

# Text Claude Code's terminal UI shows while it waits on a prompt. Used only for
# sessions running in a tmux pane, where the workshop can read the screen.
PROMPT_MARKERS = (
    "Do you want to proceed?",
    "Do you want to make this edit",
    "Do you want to create",
    "Do you want to allow",
    "Would you like to proceed?",
    "❯ 1. Yes",
    "Enter to select",
    "Esc to cancel",
)

# A tool call with no result after this long, while the process is not busy,
# is taken to be waiting on a permission prompt.
PENDING_TOOL_GRACE_S = 3.0


def parse_ts(ts: str | None) -> float:
    if not ts:
        return 0.0
    try:
        return datetime.fromisoformat(ts.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return 0.0


def day_of(epoch: float) -> str:
    return datetime.fromtimestamp(epoch).strftime("%Y-%m-%d")


def pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    return True


def process_command(pid: int) -> str:
    """The command line of a running process, or "" if there is none."""
    try:
        return subprocess.run(["ps", "-o", "command=", "-p", str(pid)], capture_output=True, text=True, timeout=5).stdout
    except (OSError, subprocess.SubprocessError):
        return ""


def process_parents() -> dict[int, int]:
    """pid -> ppid for every process, from one `ps` call."""
    try:
        out = subprocess.run(["ps", "-axo", "pid=,ppid="], capture_output=True, text=True, timeout=5).stdout
    except (OSError, subprocess.SubprocessError):
        return {}
    parents = {}
    for line in out.splitlines():
        parts = line.split()
        if len(parts) == 2 and parts[0].isdigit() and parts[1].isdigit():
            parents[int(parts[0])] = int(parts[1])
    return parents


COMPACT_SUMMARY_START = "This session is being continued from a previous conversation"


_COMMAND_NAME = re.compile(r"\A\s*(?:<command-message>.*?</command-message>\s*)?<command-name>\s*(/?[^<\s]+)\s*</command-name>", re.S)
_COMMAND_ARGS = re.compile(r"<command-args>(.*?)</command-args>", re.S)


def slash_command_text(ev: dict) -> str | None:
    """"/name args" if this event is the transcript's record of a typed slash command."""
    if ev.get("type") != "user" or ev.get("isMeta") or ev.get("isSidechain") or ev.get("isCompactSummary"):
        return None
    content = (ev.get("message") or {}).get("content")
    if isinstance(content, list):
        content = "\n".join(c.get("text", "") for c in content if c.get("type") == "text")
    if not isinstance(content, str):
        return None
    m = _COMMAND_NAME.match(content)
    if not m:
        return None
    name = m.group(1) if m.group(1).startswith("/") else "/" + m.group(1)
    a = _COMMAND_ARGS.search(content)
    args = a.group(1).strip() if a else ""
    return f"{name} {args}".strip()


def is_human_prompt(ev: dict) -> bool:
    if slash_command_text(ev):
        return True
    if ev.get("type") != "user" or ev.get("isMeta") or ev.get("isSidechain") or ev.get("isCompactSummary"):
        return False
    content = (ev.get("message") or {}).get("content")
    if isinstance(content, str):
        text = content.lstrip()
        # skip command/system wrappers and the handoff summary written after compaction
        # a paste (<pasted_content ...>) is the user's own message, not a wrapper
        wrapper = text.startswith("<") and not text.startswith("<pasted_content")
        return not wrapper and not text.startswith(COMPACT_SUMMARY_START)
    if isinstance(content, list):
        if any(c.get("type") == "tool_result" for c in content):
            return False
        texts = [c.get("text", "") for c in content if c.get("type") == "text"]
        return bool(texts) and not texts[0].lstrip().startswith(COMPACT_SUMMARY_START)
    return False


def text_of(content) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for c in content:
            if c.get("type") == "text":
                parts.append(c.get("text", ""))
            elif c.get("type") == "image":
                parts.append("[image]")
        return "\n".join(parts)
    return ""


def tool_summary(name: str, inp: dict) -> str:
    if not isinstance(inp, dict):
        return ""
    for key in ("command", "file_path", "path", "pattern", "url", "query", "description", "prompt"):
        if key in inp and isinstance(inp[key], str):
            return inp[key][:400]
    return json.dumps(inp)[:400]


class Transcript:
    """Rolling summary of one transcript file, updated from its new lines."""

    def __init__(self, path: Path):
        self.path = path
        self.offset = 0
        self.mtime = 0.0
        self.session_id = path.stem
        self.cwd = ""
        self.branch = ""
        self.title = ""
        self.first_prompt = ""
        self.last_prompt = ""
        self.prompt_text = ""  # everything said in the chat, for search
        self.reply_text = ""
        self.model = ""
        self.context_tokens = 0
        self.started = 0.0
        self.updated = 0.0
        self.last_kind = ""  # "user_prompt" | "tool_result" | "assistant_text" | "assistant_tool"
        self.last_stop = ""
        self.pending: dict[str, dict] = {}  # tool_use id -> {name, input, ts}
        self.prompts_by_day: dict[str, int] = {}
        self.tokens_by_day: dict[str, dict] = {}  # day -> model -> counters
        self.usage_events: list[tuple[float, str, int]] = []  # (time, model, tokens that count toward limits)
        self._seen_msg_ids: set[str] = set()
        self._partial = b""

    def refresh(self) -> bool:
        try:
            st = self.path.stat()
        except OSError:
            return False
        if st.st_size < self.offset:  # rewritten: start over
            self.__init__(self.path)
        if st.st_size == self.offset:
            return False
        with self.path.open("rb") as f:
            f.seek(self.offset)
            chunk = f.read()
        self.offset += len(chunk)
        self.mtime = st.st_mtime
        data = self._partial + chunk
        lines = data.split(b"\n")
        self._partial = lines.pop()  # incomplete last line, if any
        for raw in lines:
            if not raw.strip():
                continue
            try:
                self._apply(json.loads(raw))
            except (ValueError, AttributeError, TypeError):
                continue
        return True

    def _apply(self, ev: dict) -> None:
        t = ev.get("type")
        if t == "ai-title" and ev.get("aiTitle"):
            self.title = ev["aiTitle"]
            return
        if t == "summary" and ev.get("summary") and not self.title:
            self.title = ev["summary"]
            return
        if t not in ("user", "assistant") or ev.get("isSidechain"):
            return
        ts = parse_ts(ev.get("timestamp"))
        if ts:
            self.started = self.started or ts
            self.updated = max(self.updated, ts)
        self.cwd = ev.get("cwd") or self.cwd
        self.branch = ev.get("gitBranch") or self.branch
        self.session_id = ev.get("sessionId") or self.session_id
        msg = ev.get("message") or {}
        content = msg.get("content")

        if t == "user":
            if isinstance(content, list):
                for c in content:
                    if c.get("type") == "tool_result":
                        self.pending.pop(c.get("tool_use_id"), None)
                        self.last_kind = "tool_result"
            if is_human_prompt(ev):
                text = (slash_command_text(ev) or text_of(content)).strip()
                self.first_prompt = self.first_prompt or text[:300]
                self.last_prompt = text[:300]
                self.prompt_text += text + "\n"
                self.last_kind = "user_prompt"
                self.last_stop = ""
                d = day_of(ts or time.time())
                self.prompts_by_day[d] = self.prompts_by_day.get(d, 0) + 1
            return

        # assistant
        self.model = msg.get("model") or self.model
        self.last_stop = msg.get("stop_reason") or self.last_stop
        for c in content if isinstance(content, list) else []:
            if c.get("type") == "tool_use":
                self.pending[c.get("id")] = {"name": c.get("name"), "input": c.get("input") or {}, "ts": ts}
                self.last_kind = "assistant_tool"
            elif c.get("type") == "text" and c.get("text", "").strip():
                self.last_kind = "assistant_text"
                self.reply_text += c["text"] + "\n"
        usage = msg.get("usage") or {}
        mid = msg.get("id")
        if usage:
            self.context_tokens = (
                usage.get("input_tokens", 0)
                + usage.get("cache_read_input_tokens", 0)
                + usage.get("cache_creation_input_tokens", 0)
            )
        # One API response is written as several lines that repeat its usage.
        if usage and mid and mid not in self._seen_msg_ids:
            self._seen_msg_ids.add(mid)
            d = day_of(ts or time.time())
            per_model = self.tokens_by_day.setdefault(d, {}).setdefault(
                self.model or "unknown", {"input": 0, "output": 0, "cache_read": 0, "cache_write": 0}
            )
            per_model["input"] += usage.get("input_tokens", 0)
            per_model["output"] += usage.get("output_tokens", 0)
            per_model["cache_read"] += usage.get("cache_read_input_tokens", 0)
            per_model["cache_write"] += usage.get("cache_creation_input_tokens", 0)
            # Cache reads are cheap and don't meaningfully drain a plan; the rest does.
            counted = usage.get("input_tokens", 0) + usage.get("output_tokens", 0) + usage.get("cache_creation_input_tokens", 0)
            self.usage_events.append((ts or time.time(), self.model or "unknown", counted))

    def pending_question(self) -> dict | None:
        """The newest unanswered tool call, shaped as a question for the human."""
        if not self.pending:
            return None
        call = max(self.pending.values(), key=lambda p: p["ts"])
        name, inp = call["name"], call["input"]
        if name == "AskUserQuestion":
            qs = inp.get("questions") or []
            if qs:
                q = qs[0]
                opts = [o.get("label", "") for o in q.get("options", [])]
                full = [
                    {
                        "text": x.get("question", ""), "header": x.get("header", ""), "multi": bool(x.get("multiSelect")),
                        "options": [{"label": o.get("label", ""), "description": o.get("description", "")} for o in x.get("options", [])],
                    }
                    for x in qs
                ]
                return {"kind": "question", "text": q.get("question", ""), "options": opts, "questions": full, "since": call["ts"]}
        if name == "ExitPlanMode":
            return {"kind": "plan", "text": "Approve the plan?", "detail": (inp.get("plan") or "")[:2000], "options": [], "since": call["ts"]}
        return {"kind": "permission", "text": f"Allow {name}?", "detail": tool_summary(name, inp), "options": [], "since": call["ts"]}


_OPT_RE = re.compile(r"^\s*[❯>]?\s*(\d+)\.\s+(\[[ xX✔✓]?\]\s*)?(.+?)\s*$")


def screen_question(screen: str | None) -> dict | None:
    """Read a Claude Code question menu off the terminal screen.

    The transcript may not hold the question while it waits, but the screen always
    does: the question, then numbered options (with [ ] boxes
    when several can be ticked) and an indented description under each.
    """
    lines = [ln.rstrip() for ln in (screen or "").splitlines()]
    first = next((i for i, ln in enumerate(lines) if _OPT_RE.match(ln)), None)
    if first is None:
        return None
    # The question text is the nearest non-empty line above the first option.
    qi = next((i for i in range(first - 1, -1, -1) if lines[i].strip()), None)
    if qi is None:
        return None
    text = lines[qi].strip()
    options, multi = [], False
    for ln in lines[first:]:
        m = _OPT_RE.match(ln)
        if m:
            multi = multi or m.group(2) is not None
            options.append({"label": m.group(3), "description": ""})
        elif options and ln.startswith("   ") and ln.strip() and not ln.strip().startswith(("Enter", "Esc", "↑", "Tab")):
            d = options[-1]["description"]
            options[-1]["description"] = (d + " " + ln.strip()).strip()
        elif options and not ln.strip():
            continue
        elif options and not ln.startswith(" "):
            break
    if len(options) < 2 and not multi:
        return None
    return {
        "kind": "question", "text": text, "options": [o["label"] for o in options], "screen": True,
        "questions": [{"text": text, "header": "", "multi": multi, "options": options}],
    }


HERDR_BUCKETS = {"working": IN_PROGRESS, "idle": DONE, "done": DONE}


def classify(t: Transcript, live: dict | None, screen: str | None, now: float, mux_state: str | None = None) -> tuple[str, dict | None]:
    """Return (bucket, question).

    `live` is the registry entry if the process runs. `mux_state` is Herdr's own
    agent state for the pane (working/blocked/done/idle/unknown), when known.
    """
    if not live:
        return CLOSED, None
    status = str(live.get("status") or "").lower()
    q = t.pending_question()
    if mux_state == "blocked":
        return NEEDS_INPUT, q or {"kind": "prompt", "text": "Waiting for your answer in the terminal", "options": []}
    if mux_state in HERDR_BUCKETS:
        # A question or plan in the transcript outranks Herdr's view of the screen.
        if q and q["kind"] in ("question", "plan"):
            return NEEDS_INPUT, q
        return HERDR_BUCKETS[mux_state], None
    # Only the bottom of the visible screen counts: an answered prompt can
    # linger higher up, and only a live prompt sits at the bottom.
    tail = "\n".join([ln for ln in (screen or "").splitlines() if ln.strip()][-12:])
    screen_waiting = status != "busy" and any(m in tail for m in PROMPT_MARKERS)

    if any(w in status for w in WAITING_STATUS_WORDS):
        return NEEDS_INPUT, q or {"kind": "prompt", "text": "Waiting for input", "options": []}
    if q and q["kind"] in ("question", "plan"):
        return NEEDS_INPUT, q
    if screen_waiting:
        return NEEDS_INPUT, q or {"kind": "prompt", "text": "Terminal prompt waiting", "options": []}
    if q and status != "busy" and now - (q.get("since") or now) > PENDING_TOOL_GRACE_S:
        return NEEDS_INPUT, q
    if status == "busy":
        return IN_PROGRESS, None
    if status == "idle":
        return DONE, None
    # No usable status: fall back to the transcript.
    if t.last_kind == "assistant_text" and t.last_stop in ("end_turn", "stop_sequence", ""):
        return DONE, None
    if now - t.updated < 60:
        return IN_PROGRESS, None
    return DONE, None


def search_score(query: str, title: str, meta: str, prompts: str = "", replies: str = "") -> tuple[int, str]:
    """(score, snippet) for a session; 0 unless every word of the query matches.

    Words match at the start of a word, so "pi" finds "pipeline" but not "api".
    A title hit counts most, then the project or branch, then what you said,
    then what the agent said. Repeats count up to 5 times per word.
    """
    words = query.split()
    if not words:
        return 0, ""
    score = 0
    for word in words:
        pat = re.compile(r"(?<!\w)" + re.escape(word), re.I)
        hits = 10 * bool(pat.search(title)) + 5 * bool(pat.search(meta))
        hits += 2 * sum(1 for _ in islice(pat.finditer(prompts), 5))
        hits += sum(1 for _ in islice(pat.finditer(replies), 5))
        if not hits:
            return 0, ""
        score += hits
    phrase = re.compile(r"(?<!\w)" + re.escape(" ".join(words)), re.I)
    if len(words) > 1:
        score += 20 * bool(phrase.search(title)) + 5 * bool(phrase.search(prompts + replies))
    if phrase.search(title):
        return score, ""
    first = re.compile(r"(?<!\w)" + re.escape(words[0]), re.I)
    for text in (prompts, replies):
        m = phrase.search(text) or first.search(text)
        if m:
            return score, " ".join(text[max(0, m.start() - 40) : m.end() + 60].split())
    return score, ""


class Discovery:
    def __init__(self, history_days: int = 14):
        self.history_days = history_days
        self.transcripts: dict[Path, Transcript] = {}
        self.lock = threading.Lock()

    def registry(self) -> dict[str, dict]:
        """sessionId -> live registry entry, for processes that are still alive."""
        live = {}
        sdir = claude_home() / "sessions"
        for f in sdir.glob("*.json") if sdir.is_dir() else []:
            try:
                d = json.loads(f.read_text())
                pid = int(d.get("pid"))
            except (OSError, ValueError, TypeError):
                continue
            if d.get("sessionId") and pid_alive(pid):
                prev = live.get(d["sessionId"])
                if not prev or d.get("updatedAt", 0) > prev.get("updatedAt", 0):
                    live[d["sessionId"]] = d
        return live

    def scan(self) -> list[Transcript]:
        cutoff = time.time() - self.history_days * 86400
        pdir = claude_home() / "projects"
        seen = set()
        with self.lock:
            for f in pdir.glob("*/*.jsonl") if pdir.is_dir() else []:
                try:
                    if f.stat().st_mtime < cutoff:
                        continue
                except OSError:
                    continue
                seen.add(f)
                t = self.transcripts.get(f)
                if t is None:
                    t = self.transcripts[f] = Transcript(f)
                t.refresh()
            for f in list(self.transcripts):
                if f not in seen:
                    del self.transcripts[f]
            return [t for t in self.transcripts.values() if t.started]

    def find(self, session_id: str) -> Transcript | None:
        with self.lock:
            for t in self.transcripts.values():
                if t.session_id == session_id:
                    return t
        return None


def discarded_events(lines: list[str]) -> set[int]:
    """Line numbers of events on a branch that a later message rewound away from.

    Claude Code appends to the transcript on rewind: the discarded message and its
    replies stay in the file, and the next message points back at an earlier parent.
    Following parent links from the latest message gives the live branch. A human
    prompt that is off that branch but descends from it was superseded: it and
    everything below it is discarded. Nothing else is touched, so parallel tool
    results, older history and transcripts without uuids are shown in full.
    """
    events: list[tuple[int, dict]] = []
    for n, raw in enumerate(lines):
        try:
            ev = json.loads(raw)
        except ValueError:
            continue
        if isinstance(ev, dict) and ev.get("uuid"):
            events.append((n, ev))
    by_uuid = {ev["uuid"]: ev for _, ev in events}
    leaf = next((ev for _, ev in reversed(events) if ev.get("type") in ("user", "assistant") and not ev.get("isSidechain")), None)
    if leaf is None:
        return set()
    live: set[str] = set()
    cur = leaf["uuid"]
    while cur in by_uuid and cur not in live:
        live.add(cur)
        cur = by_uuid[cur].get("parentUuid")

    def forks_from_live(ev: dict) -> bool:
        cur, seen = ev.get("parentUuid"), set()
        while cur in by_uuid and cur not in seen:
            if cur in live:
                return True
            seen.add(cur)
            cur = by_uuid[cur].get("parentUuid")
        return False

    dead: set[str] = set()
    out: set[int] = set()
    for n, ev in events:
        if ev["uuid"] in live:
            continue
        if ev.get("parentUuid") in dead:
            dead.add(ev["uuid"]); out.add(n)
        elif ev.get("type") == "user" and not ev.get("isSidechain") and is_human_prompt(ev) and forks_from_live(ev):
            dead.add(ev["uuid"]); out.add(n)
    return out


def read_conversation(path: Path, limit: int = 300) -> list[dict]:
    """The readable conversation: prompts, replies and tool calls with results."""
    items: list[dict] = []
    by_tool: dict[str, dict] = {}
    try:
        lines = path.read_text(errors="replace").splitlines()
    except OSError:
        return items
    dead = discarded_events(lines)
    for n, raw in enumerate(lines):
        if n in dead:
            continue
        try:
            ev = json.loads(raw)
        except ValueError:
            continue
        if ev.get("type") not in ("user", "assistant") or ev.get("isSidechain"):
            continue
        ts = ev.get("timestamp")
        msg = ev.get("message") or {}
        content = msg.get("content")
        if ev["type"] == "user":
            if is_human_prompt(ev):
                items.append({"role": "user", "kind": "text", "text": slash_command_text(ev) or text_of(content), "ts": ts})
            elif isinstance(content, list):
                for c in content:
                    if c.get("type") == "tool_result" and c.get("tool_use_id") in by_tool:
                        res = c.get("content")
                        res = text_of(res) if not isinstance(res, str) else res
                        by_tool[c["tool_use_id"]]["result"] = (res or "")[:4000]
                        by_tool[c["tool_use_id"]]["is_error"] = bool(c.get("is_error"))
            continue
        for c in content if isinstance(content, list) else []:
            if c.get("type") == "text" and c.get("text", "").strip():
                items.append({"role": "assistant", "kind": "text", "text": c["text"], "ts": ts})
            elif c.get("type") == "tool_use":
                item = {
                    "role": "assistant",
                    "kind": "tool",
                    "name": c.get("name"),
                    "summary": tool_summary(c.get("name", ""), c.get("input") or {}),
                    "result": None,
                    "ts": ts,
                }
                by_tool[c.get("id")] = item
                items.append(item)
    return items[-limit:]


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()
