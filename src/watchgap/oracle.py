"""State-tree oracle: rebuild the final directory tree from emitted events and
compare it with the actual directory tree on disk.

The model is deliberately simple and consumer-centric:

* State is the set of existing paths (files and directories, relative to the
  watched root).  Directories are implied by their descendants, so an empty
  directory that was never reported is still a miss.
* The initial state is the tree snapshot taken when the watcher became ready
  (what a watcher's initial scan would give a consumer).
* ``create`` / ``modify`` add the path (and any missing ancestors).
* ``delete`` removes the path and every descendant.
* ``rename`` moves the subtree ``path`` to ``dst``; if ``path`` is not in the
  model it degrades to adding ``dst``.
* ``overflow`` only flips the "library told us events may be lost" flag.

A path that exists on disk but not in the rebuilt tree is *missed*; a path in
the rebuilt tree that does not exist on disk is *phantom*.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable

from .events import CanonicalEvent, event_from_dict


def _ancestors(path: str) -> list[str]:
    parts = path.split("/")
    return ["/".join(parts[:i]) for i in range(1, len(parts))]


def actual_tree(root: str | os.PathLike[str]) -> dict[str, str]:
    """Snapshot the real tree below ``root`` as ``{relative_path: kind}``.

    Kinds are ``dir``, ``file``, ``symlink`` or ``other``.  Symlinks are not
    followed.  Sorted iteration makes the result deterministic.
    """
    root_path = Path(root)
    tree: dict[str, str] = {}

    def walk(directory: Path, prefix: str) -> None:
        try:
            entries = sorted(os.scandir(directory), key=lambda e: e.name)
        except FileNotFoundError:
            return
        for entry in entries:
            rel = f"{prefix}/{entry.name}" if prefix else entry.name
            try:
                if entry.is_symlink():
                    kind = "symlink"
                elif entry.is_dir(follow_symlinks=False):
                    kind = "dir"
                elif entry.is_file(follow_symlinks=False):
                    kind = "file"
                else:
                    kind = "other"
            except OSError:
                kind = "other"
            tree[rel] = kind
            if kind == "dir":
                walk(Path(entry.path), rel)

    walk(root_path, "")
    return tree


@dataclass
class Replay:
    """Result of replaying a canonical event stream."""

    paths: set[str] = field(default_factory=set)
    overflow_reported: bool = False
    overflow_count: int = 0
    applied: int = 0
    ignored: int = 0
    events: list[CanonicalEvent] = field(default_factory=list)

    def snapshot(self) -> tuple[frozenset[str], bool]:
        return frozenset(self.paths), self.overflow_reported


def _add_with_ancestors(paths: set[str], path: str) -> None:
    for anc in _ancestors(path):
        paths.add(anc)
    paths.add(path)


def _remove_subtree(paths: set[str], path: str) -> None:
    prefix = path + "/"
    for p in [p for p in paths if p == path or p.startswith(prefix)]:
        paths.remove(p)


class StateOracle:
    """Mutable replay of canonical events over an initial path set."""

    def __init__(self, initial_paths: Iterable[str] = ()) -> None:
        self.paths: set[str] = set(initial_paths)
        self.overflow_reported = False
        self.overflow_count = 0
        self.applied = 0
        self.ignored = 0

    def snapshot(self) -> tuple[frozenset[str], bool]:
        return frozenset(self.paths), self.overflow_reported

    def apply(self, ev: CanonicalEvent) -> None:
        if ev.event == "overflow":
            self.overflow_reported = True
            self.overflow_count += 1
            self.applied += 1
            return
        if ev.event == "rename":
            if not ev.path or not ev.dst:
                self.ignored += 1
                return
            if ev.path == ev.dst:
                self.applied += 1
                return
            prefix = ev.path + "/"
            moved = [p for p in self.paths if p == ev.path or p.startswith(prefix)]
            # Rename replaces whatever was at the destination.
            _remove_subtree(self.paths, ev.dst)
            for p in moved:
                self.paths.discard(p)
            suffix = ev.dst
            _add_with_ancestors(self.paths, suffix)
            for p in moved:
                rest = p[len(ev.path) :]
                if rest:
                    _add_with_ancestors(self.paths, suffix + rest)
            self.applied += 1
            return
        if ev.event == "delete":
            if not ev.path:
                self.ignored += 1
                return
            _remove_subtree(self.paths, ev.path)
            self.applied += 1
            return
        if ev.event in ("create", "modify"):
            if not ev.path:
                self.ignored += 1
                return
            _add_with_ancestors(self.paths, ev.path)
            self.applied += 1
            return
        raise ValueError(f"unknown event: {ev.event!r}")

    def replay(self, events: Iterable[CanonicalEvent]) -> "StateOracle":
        for ev in events:
            self.apply(ev)
        return self


def replay_events(events: Iterable[CanonicalEvent], initial_paths: Iterable[str] = ()) -> Replay:
    """Replay events and return a plain Replay snapshot."""
    oracle = StateOracle(initial_paths)
    ev_list = list(events)
    oracle.replay(ev_list)
    return Replay(
        paths=set(oracle.paths),
        overflow_reported=oracle.overflow_reported,
        overflow_count=oracle.overflow_count,
        applied=oracle.applied,
        ignored=oracle.ignored,
        events=ev_list,
    )


@dataclass(frozen=True)
class Diff:
    missed: tuple[str, ...]
    phantom: tuple[str, ...]
    reconstructed: frozenset[str]

    @property
    def matches(self) -> bool:
        return not self.missed and not self.phantom

    def to_dict(self) -> dict[str, object]:
        return {
            "matches": self.matches,
            "missed_count": len(self.missed),
            "phantom_count": len(self.phantom),
            "missed": list(self.missed),
            "phantom": list(self.phantom),
        }


def compare(reconstructed: Iterable[str], actual: dict[str, str] | Iterable[str]) -> Diff:
    """Compare rebuilt paths with the actual tree."""
    rec = frozenset(reconstructed)
    actual_set = frozenset(actual.keys() if isinstance(actual, dict) else actual)
    return Diff(
        missed=tuple(sorted(actual_set - rec)),
        phantom=tuple(sorted(rec - actual_set)),
        reconstructed=rec,
    )


def reconstruct(
    events: Iterable[CanonicalEvent],
    initial_paths: Iterable[str],
    actual: dict[str, str] | Iterable[str],
) -> tuple[Replay, Diff]:
    """Replay events from the initial snapshot and diff against the actual tree."""
    rep = replay_events(events, initial_paths)
    return rep, compare(rep.paths, actual)


def reconstruct_dicts(
    events: Iterable[dict],
    initial_paths: Iterable[str],
    actual: dict[str, str] | Iterable[str],
) -> tuple[Replay, Diff]:
    """Convenience wrapper accepting minimized-trace event dicts."""
    parsed = [event_from_dict(e) if isinstance(e, dict) else e for e in events]
    return reconstruct(parsed, initial_paths, actual)


@dataclass(frozen=True)
class Verdict:
    verdict: str
    passed: bool

    @property
    def tree_match(self) -> bool:
        return self.verdict in ("match", "match_with_overflow")


def classify(diff: Diff, overflow_reported: bool, expect: str) -> Verdict:
    """Classify one run into one of four verdicts.

    ``consistent`` scenarios pass only when the rebuilt tree matches.
    ``overflow`` scenarios pass when the mismatch was at least announced via an
    overflow signal (``detected_loss``), or when no paths were lost.
    """
    if diff.matches:
        verdict = "match_with_overflow" if overflow_reported else "match"
        return Verdict(verdict, True)
    verdict = "detected_loss" if overflow_reported else "silent_loss"
    if expect == "overflow":
        return Verdict(verdict, overflow_reported)
    return Verdict(verdict, False)


def loss_kinds(missed: Iterable[str], actual: dict[str, str]) -> dict[str, int]:
    """Count missed paths by actual kind (dir/file/symlink/other)."""
    counts = {"dir": 0, "file": 0, "symlink": 0, "other": 0}
    for p in missed:
        counts[actual.get(p, "other")] = counts.get(actual.get(p, "other"), 0) + 1
    return counts
