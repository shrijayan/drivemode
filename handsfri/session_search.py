"""Rank earlier sessions for a spoken search such as "the four PDFs I uploaded for Hello Robbie"."""

from __future__ import annotations

import math
import re
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

from .backends.base import SessionInfo

MIN_WORD_CHARS = 3
NEAR_BONUS = 0.5
OWN_SESSION_PENALTY = 1.5
STOP_WORDS = frozenset(
    [
        "the",
        "and",
        "for",
        "was",
        "were",
        "that",
        "this",
        "with",
        "from",
        "what",
        "about",
        "into",
        "have",
        "has",
        "had",
        "did",
        "does",
        "you",
        "your",
        "our",
        "can",
        "could",
        "would",
        "should",
        "please",
        "check",
        "status",
        "session",
        "sessions",
        "yesterday",
        "today",
        "last",
        "night",
        "which",
        "where",
        "when",
        "then",
        "there",
        "their",
        "them",
        "they",
        "its",
        "it's",
        "i'm",
        "was",
    ]
)


@dataclass(frozen=True)
class Candidate:
    info: SessionInfo
    text: str  # everything searchable: title, folder, requests, replies, commands


def query_words(query: str) -> list[str]:
    words = re.findall(r"[a-z0-9][a-z0-9._-]*", query.lower())
    return list(dict.fromkeys(w for w in words if len(w) >= MIN_WORD_CHARS and w not in STOP_WORDS))


def rank(
    candidates: Iterable[Candidate],
    query: str,
    *,
    near: Path | None = None,
    within_days: float | None = None,
    demote_prefix: str | None = None,
    now: float,
    limit: int,
) -> list[SessionInfo]:
    """Most matching words first, then most recent. Sessions matching fewer than half the words are dropped.

    A named project only adds a bonus: work about a project often runs from another folder. Titles
    starting with demote_prefix (the bridge's own sessions, often earlier searches for the same
    thing) rank below the work itself.
    """
    words = query_words(query)
    needed = max(1, math.ceil(len(words) / 2))
    scored = []
    for candidate in candidates:
        info = candidate.info
        if within_days is not None and now - info.last_active > within_days * 86400:
            continue
        text = candidate.text.lower()
        hits = sum(1 for w in words if w in text)
        if words and hits < needed:
            continue
        bonus = NEAR_BONUS if near is not None and info.cwd is not None and _inside(info.cwd, near) else 0
        if demote_prefix and info.title.startswith(demote_prefix):
            bonus -= OWN_SESSION_PENALTY
        scored.append((hits + bonus, info.last_active, info))
    scored.sort(key=lambda row: (row[0], row[1]), reverse=True)
    return [info for _, _, info in scored[:limit]]


def _inside(path: Path, folder: Path) -> bool:
    return path == folder or folder in path.parents
