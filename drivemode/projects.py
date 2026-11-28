"""Turn a spoken project name ("finance platform") into a folder."""

from __future__ import annotations

import os
import re
from collections.abc import Sequence
from pathlib import Path

from .tasks import TaskError

MAX_DEPTH = 3
MAX_CANDIDATES = 5
SKIPPED_FOLDERS = frozenset({"node_modules", "venv", "__pycache__", "dist", "build", "target", "Library"})


def normalize(name: str) -> str:
    return re.sub(r"[^a-z0-9]", "", name.lower())


def resolve_place(project: str | None, home: Path, roots: Sequence[Path]) -> tuple[str, Path]:
    """Return (spoken label, folder). No project means the home folder."""
    text = (project or "").strip()
    if not text:
        return "home", home
    if text.startswith(("/", "~")) or re.match(r"[A-Za-z]:[\\/]", text):
        path = Path(text).expanduser().resolve()
        if not path.is_dir():
            raise TaskError(f"There is no folder at {path}.")
        return path.name or str(path), path
    wanted = normalize(text)
    if not wanted:
        raise TaskError("Say the project's name or folder path.")
    folders = list(dict.fromkeys(_folders(roots)))
    exact = [f for f in folders if normalize(f.name) == wanted]
    matches = exact or [f for f in folders if wanted in normalize(f.name)]
    if len(matches) == 1:
        return matches[0].name, matches[0]
    if matches:
        shown = ", ".join(str(m) for m in sorted(matches)[:MAX_CANDIDATES])
        raise TaskError(f"Several folders match {text!r}: {shown}. Which one?")
    where = ", ".join(str(r) for r in roots) or "no project folders (set project_roots)"
    raise TaskError(f"I could not find a project called {text!r} in {where}. Say its folder path instead.")


def _folders(roots: Sequence[Path]):
    for root in roots:
        stack = [(root, 0)]
        while stack:
            folder, depth = stack.pop()
            try:
                entries = list(os.scandir(folder))
            except OSError:
                continue
            for entry in entries:
                if entry.name.startswith(".") or entry.name in SKIPPED_FOLDERS:
                    continue
                if entry.is_dir(follow_symlinks=False):
                    path = Path(entry.path)
                    yield path
                    if depth + 1 < MAX_DEPTH:
                        stack.append((path, depth + 1))
