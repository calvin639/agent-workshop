"""Skills across your repos, and which of them every Claude session can use.

Where Claude Code looks for skills:
- ~/.claude/skills/<name>/          user level: available in every repo
- <repo>/.claude/skills/<name>/     project level: available in that repo
- <repo>/<dir>/.claude/skills/...   directory scoped: used when working in <dir>

The monorepo's root .claude/skills/ is the source of truth for shared skills.
"Install everywhere" symlinks one of them into ~/.claude/skills, so editing the
repo copy updates every session. The console only ever creates or removes those
symlinks; it never deletes a real skill folder.
"""

from __future__ import annotations

import os
import re
import shutil
from pathlib import Path

from .config import claude_home

NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")

# Other agents' skill folders (Omarchy links its skill into all of these).
# A link is only made where that agent's home folder exists, i.e. it's installed.
OTHER_AGENT_DIRS = [Path("~/.codex/skills"), Path("~/.agents/skills"), Path("~/.pi/agent/skills")]


def agent_skill_dirs() -> list[Path]:
    dirs = [claude_home() / "skills"]
    for d in OTHER_AGENT_DIRS:
        d = d.expanduser()
        if d.parent.exists():
            dirs.append(d)
    return dirs


def read_frontmatter(skill_md: Path) -> dict:
    meta = {}
    try:
        text = skill_md.read_text(errors="replace")
    except OSError:
        return meta
    if not text.startswith("---"):
        return meta
    end = text.find("\n---", 3)
    for line in text[3:end if end > 0 else 0].splitlines():
        if ":" in line and not line.startswith(" "):
            k, v = line.split(":", 1)
            meta[k.strip()] = v.strip().strip("\"'")
    return meta


def _scan_dir(skills_dir: Path, scope: str, where: str) -> list[dict]:
    out = []
    if not skills_dir.is_dir():
        return out
    for d in sorted(skills_dir.iterdir()):
        md = d / "SKILL.md"
        if not md.is_file():
            continue
        meta = read_frontmatter(md)
        out.append(
            {
                "name": meta.get("name") or d.name,
                "dir": d.name,
                "description": meta.get("description", ""),
                "flow": meta.get("flow", "").lower() == "true",
                "scope": scope,
                "where": where,
                "path": str(d),
                "link_target": os.path.realpath(d) if d.is_symlink() else None,
            }
        )
    return out


def scan(workspaces: list[dict]) -> dict:
    user_dir = claude_home() / "skills"
    user = _scan_dir(user_dir, "user", "~/.claude/skills")
    installed = {s["dir"]: s for s in user}
    repos = []
    for w in workspaces:
        root = Path(w["path"])
        shared = _scan_dir(root / ".claude" / "skills", "repo", w["name"])
        scoped = []
        for sub in sorted(root.glob("*/.claude/skills")) + sorted(root.glob("*/*/.claude/skills")):
            rel = sub.parent.parent.relative_to(root)
            scoped += _scan_dir(sub, "directory", f"{w['name']}/{rel}")
        for s in shared:
            u = installed.get(s["dir"])
            s["installed"] = bool(u and u["link_target"] == os.path.realpath(s["path"]))
            s["shadowed"] = bool(u and not s["installed"])
        repos.append({"workspace": w["name"], "path": str(root), "shared": shared, "scoped": scoped})
    return {"user": user, "repos": repos}


def _shared_skill(workspaces: list[dict], workspace: str, name: str) -> Path:
    if not NAME_RE.match(name):
        raise ValueError("bad skill name")
    for w in workspaces:
        if w["name"] == workspace:
            p = Path(w["path"]) / ".claude" / "skills" / name
            if (p / "SKILL.md").is_file():
                return p
    raise ValueError("skill not found in that workspace's .claude/skills")


def install(workspaces: list[dict], workspace: str, name: str) -> list[str]:
    """Link a repo skill into every installed agent's skills folder."""
    src = _shared_skill(workspaces, workspace, name)
    dirs = agent_skill_dirs()
    for d in dirs:
        dest = d / name
        if dest.exists() and not dest.is_symlink():
            raise ValueError(f"{dest} already exists and is not a console link; move it first")
    done = []
    for d in dirs:
        dest = d / name
        d.mkdir(parents=True, exist_ok=True)
        if dest.is_symlink():
            dest.unlink()
        dest.symlink_to(src, target_is_directory=True)
        done.append(str(dest))
    return done


def uninstall(name: str) -> None:
    if not NAME_RE.match(name):
        raise ValueError("bad skill name")
    if not (claude_home() / "skills" / name).is_symlink():
        raise ValueError("only symlinked skills can be removed here")
    for d in agent_skill_dirs():
        dest = d / name
        if dest.is_symlink():
            dest.unlink()


def adopt(workspaces: list[dict], target_ws: str, source_path: str) -> str:
    """Copy a skill folder (from ~/.claude/skills or another repo) into a workspace's shared skills."""
    src = Path(source_path).resolve()
    if not (src / "SKILL.md").is_file():
        raise ValueError("source is not a skill folder")
    allowed = [claude_home() / "skills"] + [Path(w["path"]) for w in workspaces]
    if not any(str(src).startswith(str(a.resolve()) + os.sep) for a in allowed):
        raise ValueError("source must be under ~/.claude/skills or a configured workspace")
    target = next((Path(w["path"]) for w in workspaces if w["name"] == target_ws), None)
    if target is None:
        raise ValueError("unknown workspace")
    dest = target / ".claude" / "skills" / src.name
    if dest.exists():
        raise ValueError(f"{dest} already exists")
    shutil.copytree(src, dest, symlinks=False)
    return str(dest)
