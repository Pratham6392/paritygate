"""Shared helper for the CI guardrails: which files changed relative to a base ref."""

from __future__ import annotations

import subprocess
from dataclasses import dataclass

STATUS_ADDED = "A"
STATUS_UNTRACKED = "?"


@dataclass(frozen=True)
class Change:
    status: str  # git's one-letter status: A, M, D, R, C, T, or "?" for untracked
    path: str


class GitError(RuntimeError):
    pass


def _git(*args: str) -> str:
    result = subprocess.run(["git", *args], capture_output=True, text=True)
    if result.returncode != 0:
        raise GitError(f"git {' '.join(args)} failed: {result.stderr.strip()}")
    return result.stdout


def changes_since(base: str) -> list[Change]:
    """Committed + uncommitted + untracked changes since the merge-base with `base`."""
    merge_base = _git("merge-base", base, "HEAD").strip()
    changes = []
    for line in _git("diff", "--name-status", "--find-renames", merge_base).splitlines():
        status, *paths = line.split("\t")
        changes.append(Change(status[0], paths[0]))  # for renames, report the old (locked) path
    for path in _git("ls-files", "--others", "--exclude-standard").splitlines():
        changes.append(Change(STATUS_UNTRACKED, path))
    return changes
