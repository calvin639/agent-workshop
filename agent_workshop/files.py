"""Browse, view, download and upload files inside the configured workspaces."""

from __future__ import annotations

import mimetypes
import os
import time
import uuid
from pathlib import Path

from .config import workshop_home

HIDDEN = {".git", "node_modules", ".dart_tool", "__pycache__", ".aws-sam", ".ruff_cache", ".DS_Store"}
MAX_VIEW = 1_000_000
MAX_UPLOAD = 50_000_000


def safe_path(root: str, rel: str) -> Path:
    """Resolve `rel` under `root`, refusing anything that escapes it (.. or symlinks)."""
    base = Path(root).resolve()
    p = (base / (rel or "").lstrip("/")).resolve()
    if p != base and base not in p.parents:
        raise PermissionError("path outside the workspace")
    return p


def listing(root: str, rel: str) -> dict:
    p = safe_path(root, rel)
    if not p.is_dir():
        raise FileNotFoundError(rel)
    entries = []
    for e in sorted(p.iterdir(), key=lambda e: (not e.is_dir(), e.name.lower())):
        if e.name in HIDDEN:
            continue
        try:
            st = e.stat()
        except OSError:
            continue
        entries.append({"name": e.name, "dir": e.is_dir(), "size": st.st_size, "mtime": st.st_mtime})
    base = Path(root).resolve()
    return {"path": "" if p == base else str(p.relative_to(base)), "entries": entries}


def describe(root: str, rel: str) -> tuple[Path, str, bool]:
    """(path, mime, is_text) for a file."""
    p = safe_path(root, rel)
    if not p.is_file():
        raise FileNotFoundError(rel)
    mime = mimetypes.guess_type(p.name)[0] or "application/octet-stream"
    is_text = False
    if p.stat().st_size <= MAX_VIEW:
        with p.open("rb") as f:
            head = f.read(4096)
        is_text = b"\0" not in head and (mime.startswith("text/") or mime in ("application/json", "application/javascript", "application/x-sh", "application/xml", "application/toml", "application/yaml") or mime == "application/octet-stream")
        if is_text:
            try:
                head.decode("utf-8")
            except UnicodeDecodeError:
                is_text = False
    return p, mime, is_text


def save_upload(root: str, rel_dir: str, name: str, stream, length: int) -> str:
    if length > MAX_UPLOAD:
        raise ValueError("upload too large")
    name = os.path.basename(name or "")
    if not name or name in (".", ".."):
        raise ValueError("bad file name")
    d = safe_path(root, rel_dir)
    if not d.is_dir():
        raise FileNotFoundError(rel_dir)
    dest = safe_path(root, os.path.join(rel_dir or "", name))
    remaining = length
    with dest.open("wb") as f:
        while remaining > 0:
            chunk = stream.read(min(65536, remaining))
            if not chunk:
                break
            f.write(chunk)
            remaining -= len(chunk)
    return str(dest.relative_to(Path(root).resolve()))


PASTE_EXT = {"image/png": ".png", "image/jpeg": ".jpg", "image/gif": ".gif", "image/webp": ".webp"}


def save_paste(stream, length: int, mime: str) -> str:
    """Save a pasted image under ~/.agent-workshop/pastes (outside every repo, so
    git never sees it) and return its absolute path for the agent to read."""
    ext = PASTE_EXT.get((mime or "").split(";")[0].strip().lower())
    if not ext:
        raise ValueError("only png, jpeg, gif and webp images can be pasted")
    if length <= 0 or length > MAX_UPLOAD:
        raise ValueError("bad image size")
    d = workshop_home() / "pastes"
    d.mkdir(parents=True, exist_ok=True)
    dest = d.resolve() / f"paste-{time.strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:6]}{ext}"
    remaining = length
    with dest.open("wb") as f:
        while remaining > 0:
            chunk = stream.read(min(65536, remaining))
            if not chunk:
                break
            f.write(chunk)
            remaining -= len(chunk)
    return str(dest)
