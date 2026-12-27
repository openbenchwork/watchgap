"""Canonical watchgap event model.

Adapters translate each library's native event API into a small, library-neutral
JSON-lines protocol. The oracle only needs these canonical events:

    create   path came into existence
    modify   path was written, truncated, touched, chmod-ed or otherwise changed
    delete   path was removed (for a directory, the whole subtree is gone)
    rename   path moved to dst (optional; adapters may emit delete+create instead)
    overflow the library told the consumer that events may have been lost

Paths are relative to the watched root, use ``/`` separators, and never start
with ``/``.  ``kind`` (file/dir/other) is informational; the oracle compares
path sets so libraries that do not report kinds can be tested fairly.
"""

from __future__ import annotations

import json
import posixpath
from dataclasses import dataclass, field
from typing import Any, Iterable

CANONICAL_EVENTS = ("create", "modify", "delete", "rename", "overflow")


def normalize_rel_path(path: str) -> str | None:
    """Normalize an adapter path to a clean root-relative POSIX path.

    Returns ``None`` for paths outside the root, the root itself, or malformed
    absolute paths.  Backslashes are treated as separators only because some
    libraries normalize to them on other platforms; Linux paths are unaffected.
    """
    if not isinstance(path, str):
        return None
    p = path.replace("\\", "/").strip()
    if not p or p.startswith("/"):
        return None
    if len(p) >= 2 and p[1] == ":":
        return None
    p = posixpath.normpath(p)
    if p in ("", ".", "..") or p.startswith("../") or p.startswith("/"):
        return None
    return p


@dataclass(frozen=True)
class CanonicalEvent:
    """A validated, normalized adapter event."""

    event: str
    path: str = ""
    dst: str = ""
    kind: str = ""
    source: str = ""
    seq: int | None = None
    extra: dict[str, Any] = field(default_factory=dict, compare=False, hash=False)

    def to_dict(self) -> dict[str, Any]:
        d: dict[str, Any] = {"event": self.event}
        if self.path:
            d["path"] = self.path
        if self.dst:
            d["dst"] = self.dst
        if self.kind:
            d["kind"] = self.kind
        if self.source:
            d["source"] = self.source
        return d

    def to_wire(self) -> dict[str, Any]:
        d = self.to_dict()
        if self.seq is not None:
            d["seq"] = self.seq
        return d


def parse_event(obj: dict[str, Any]) -> CanonicalEvent | None:
    """Validate and normalize one adapter event object.

    Returns ``None`` if the object is not a canonical event or carries a path
    that is outside the watched root.  Raises ``ValueError`` for an unknown
    event name on an event-typed record.
    """
    if not isinstance(obj, dict) or obj.get("type") != "event":
        return None
    name = obj.get("event")
    if not isinstance(name, str) or name not in CANONICAL_EVENTS:
        raise ValueError(f"unknown canonical event: {name!r}")
    seq_raw = obj.get("seq")
    seq = seq_raw if isinstance(seq_raw, int) and not isinstance(seq_raw, bool) else None
    kind = obj.get("kind") if isinstance(obj.get("kind"), str) else ""
    source = obj.get("source") if isinstance(obj.get("source"), str) else ""
    if name == "overflow":
        path = normalize_rel_path(obj["path"]) if isinstance(obj.get("path"), str) and obj["path"] else None
        return CanonicalEvent(event=name, path=path or "", kind=kind, source=source, seq=seq)
    raw_path = obj.get("path")
    if not isinstance(raw_path, str):
        return None
    path = normalize_rel_path(raw_path)
    if path is None:
        return None
    dst = ""
    if name == "rename":
        raw_dst = obj.get("dst")
        if not isinstance(raw_dst, str):
            return None
        dst_norm = normalize_rel_path(raw_dst)
        if dst_norm is None:
            return None
        dst = dst_norm
    return CanonicalEvent(event=name, path=path, dst=dst, kind=kind, source=source, seq=seq)


def event_from_dict(obj: dict[str, Any]) -> CanonicalEvent:
    """Parse a minimized-trace event dict (no ``type``/``seq`` wrapper)."""
    wire = dict(obj)
    wire["type"] = "event"
    ev = parse_event(wire)
    if ev is None:
        raise ValueError(f"invalid event: {obj!r}")
    return ev


def load_trace(path: str) -> list[CanonicalEvent]:
    """Load canonical events from a JSON-lines trace file."""
    events: list[CanonicalEvent] = []
    with open(path, encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            obj = json.loads(line)
            if not isinstance(obj, dict):
                continue
            if "type" not in obj and "event" in obj:
                obj = {"type": "event", **obj}
            if obj.get("type") == "event":
                ev = parse_event(obj)
                if ev is not None:
                    events.append(ev)
    return events


def dump_trace(events: Iterable[CanonicalEvent]) -> str:
    return "".join(json.dumps(ev.to_wire(), sort_keys=False) + "\n" for ev in events)
