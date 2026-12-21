"""Grill sessions: questions an agent asks, answered by clicking in the workshop.

Stored one file per session under ~/.agent-workshop/grills/. The agent creates
them (`agent-workshop grill new`), the page answers them, and Send types the answers back
into the agent's session as a single line.
"""

from __future__ import annotations

import json
import re
import threading
import time
import uuid

from .config import workshop_home

ID_RE = re.compile(r"^[a-f0-9]{8,32}$")


class GrillError(ValueError):
    pass


def _clip(v, n: int) -> str:
    return str(v or "").strip()[:n]


def _is_int(v) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)


class Grills:
    def __init__(self):
        self.lock = threading.RLock()

    @property
    def dir(self):
        return workshop_home() / "grills"

    def _path(self, gid: str):
        if not ID_RE.match(gid or ""):
            raise GrillError("bad grill id")
        return self.dir / f"{gid}.json"

    def _load(self, gid: str) -> dict:
        try:
            return json.loads(self._path(gid).read_text())
        except OSError:
            raise GrillError("grill not found")

    def _save(self, g: dict) -> dict:
        g["updated"] = time.time()
        self.dir.mkdir(parents=True, exist_ok=True)
        p = self._path(g["id"])
        tmp = p.with_suffix(".tmp")
        tmp.write_text(json.dumps(g, indent=2))
        tmp.replace(p)
        return g

    # ── questions ────────────────────────────────────────────────────────────
    @staticmethod
    def _questions(raw, start: int) -> list[dict]:
        if not isinstance(raw, list) or not raw:
            raise GrillError("questions must be a non-empty list")
        out = []
        for i, q in enumerate(raw):
            if not isinstance(q, dict) or not _clip(q.get("title") or q.get("text"), 300):
                raise GrillError(f"question {i + 1} needs a title")
            opts = []
            for o in q.get("options") or []:
                label = _clip(o.get("label") if isinstance(o, dict) else o, 300)
                if label:
                    opts.append({"label": label, "description": _clip(o.get("description"), 600) if isinstance(o, dict) else ""})
            rec = q.get("recommended")
            rec = rec if _is_int(rec) and 0 <= rec < len(opts) else None
            out.append({
                "id": f"q{start + i + 1}",
                "title": _clip(q.get("title") or q.get("text"), 300),
                "body": _clip(q.get("body"), 4000),
                "options": opts,
                "recommended": rec,
                "answer": None,
                "sent": False,
            })
        return out

    def create(self, title: str, questions, session_id: str = "", cwd: str = "") -> dict:
        title = _clip(title, 160)
        if not title:
            raise GrillError("a grill needs a title")
        g = {
            "id": uuid.uuid4().hex[:12], "title": title, "session_id": _clip(session_id, 64), "cwd": _clip(cwd, 500),
            "created": time.time(), "updated": time.time(), "questions": self._questions(questions, 0),
        }
        with self.lock:
            return self._save(g)

    def add_round(self, gid: str, questions) -> dict:
        with self.lock:
            g = self._load(gid)
            g["questions"] += self._questions(questions, len(g["questions"]))
            return self._save(g)

    def get(self, gid: str) -> dict:
        return self._load(gid)

    def list(self) -> list[dict]:
        out = []
        if self.dir.is_dir():
            for p in self.dir.glob("*.json"):
                try:
                    g = json.loads(p.read_text())
                    qs = g.get("questions", [])
                    out.append({
                        "id": g["id"], "title": g["title"], "created": g["created"], "updated": g.get("updated", g["created"]),
                        "total": len(qs), "answered": sum(1 for q in qs if q.get("answer")),
                        "unsent": sum(1 for q in qs if not q.get("sent")), "session_id": g.get("session_id", ""),
                    })
                except (OSError, ValueError, KeyError):
                    continue
        return sorted(out, key=lambda r: -r["updated"])

    def answer(self, gid: str, qid: str, answer) -> dict:
        with self.lock:
            g = self._load(gid)
            q = next((q for q in g["questions"] if q["id"] == qid), None)
            if q is None:
                raise GrillError("question not found")
            if q["sent"]:
                raise GrillError("already sent to the agent")
            if answer is None:
                q["answer"] = None
            else:
                kind = answer.get("kind") if isinstance(answer, dict) else None
                if kind == "option":
                    i = answer.get("index")
                    if not _is_int(i) or not 0 <= i < len(q["options"]):
                        raise GrillError("no such option")
                    q["answer"] = {"kind": "option", "index": i}
                elif kind == "custom":
                    text = _clip(answer.get("text"), 4000)
                    if not text:
                        raise GrillError("type an answer first")
                    q["answer"] = {"kind": "custom", "text": text}
                elif kind == "defer":
                    q["answer"] = {"kind": "defer"}
                else:
                    raise GrillError("unknown answer kind")
            return self._save(g)

    # ── sending ──────────────────────────────────────────────────────────────
    def pending(self, gid: str) -> tuple[dict, list[dict]]:
        g = self._load(gid)
        todo = [q for q in g["questions"] if not q["sent"]]
        if not todo:
            raise GrillError("nothing new to send")
        missing = sum(1 for q in todo if not q["answer"])
        if missing:
            raise GrillError(f"{missing} question{'s' if missing != 1 else ''} still unanswered: pick an option, type your own, or defer")
        return g, todo

    @staticmethod
    def message(g: dict, todo: list[dict]) -> str:
        parts = []
        for q in todo:
            a = q["answer"]
            if a["kind"] == "option":
                text = q["options"][a["index"]]["label"] + (" (your recommendation)" if q["recommended"] == a["index"] else "")
            elif a["kind"] == "custom":
                text = a["text"]
            else:
                text = "DEFERRED, not decided yet: carry on without it or ask again later"
            parts.append(f"{q['id'].upper()} {q['title']}: {' '.join(text.split())}")
        return f"Grill answers for \"{g['title']}\" - " + " | ".join(parts)

    def mark_sent(self, gid: str, ids: list[str]) -> dict:
        with self.lock:
            g = self._load(gid)
            for q in g["questions"]:
                if q["id"] in ids:
                    q["sent"] = True
            return self._save(g)

    def delete(self, gid: str) -> None:
        self._path(gid).unlink(missing_ok=True)
