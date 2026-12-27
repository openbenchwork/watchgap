"""Minimize an emitted event trace while preserving its replay result."""

from __future__ import annotations

from typing import Any, Iterable

from .events import CanonicalEvent
from .oracle import StateOracle

MAX_MINIMIZE_EVENTS = 1200


def _signature(events: Iterable[CanonicalEvent], initial_paths: Iterable[str]) -> tuple[frozenset[str], bool]:
    oracle = StateOracle(initial_paths)
    oracle.replay(events)
    return oracle.snapshot()


def minimize_events(
    events: list[CanonicalEvent],
    initial_paths: Iterable[str],
    target_paths: frozenset[str],
    target_overflow: bool,
) -> list[CanonicalEvent]:
    """Greedily drop events whose removal leaves the rebuilt final state unchanged.

    The result is 1-minimal with respect to the replay signature
    ``(rebuilt path set, overflow_reported)``: removing any single remaining
    event changes the signature.
    """
    initial = list(initial_paths)
    target = (frozenset(target_paths), target_overflow)
    kept = list(events)
    if _signature(kept, initial) != target:
        raise ValueError("events do not reproduce the target signature")
    # Walk backwards so later, state-establishing events tend to survive and
    # superseded earlier events are dropped first.  Removing an event can turn
    # an earlier event into a no-op (e.g. a delete whose create was removed), so
    # repeat passes until a full pass removes nothing.
    changed = True
    while changed:
        changed = False
        i = len(kept) - 1
        while i >= 0:
            candidate = kept[:i] + kept[i + 1 :]
            if _signature(candidate, initial) == target:
                kept = candidate
                changed = True
            i -= 1
    return kept


def summarize_trace(events: list[CanonicalEvent], max_events: int = MAX_MINIMIZE_EVENTS) -> dict[str, Any]:
    """Compact summary for traces too large to delta-minimize (e.g. queue overflow)."""
    counts: dict[str, int] = {}
    for ev in events:
        counts[ev.event] = counts.get(ev.event, 0) + 1
    head = [ev.to_wire() for ev in events[:40]]
    tail = [ev.to_wire() for ev in events[-20:]] if len(events) > 40 else []
    return {
        "minimized": False,
        "reason": f"{len(events)} events exceeds minimizer limit {max_events}; stored summary instead",
        "total_events": len(events),
        "counts_by_event": dict(sorted(counts.items())),
        "overflow_events": [ev.to_wire() for ev in events if ev.event == "overflow"][:5],
        "first_events": head,
        "last_events": tail,
    }


def minimal_trace(
    events: list[CanonicalEvent],
    initial_paths: Iterable[str],
    rebuilt_paths: frozenset[str],
    overflow_reported: bool,
    max_events: int = MAX_MINIMIZE_EVENTS,
) -> dict[str, Any]:
    """Build a JSON-serializable trace record for a failing cell."""
    if len(events) > max_events:
        record = summarize_trace(events, max_events)
        record["original_event_count"] = len(events)
        return record
    minimal = minimize_events(events, initial_paths, rebuilt_paths, overflow_reported)
    return {
        "minimized": True,
        "original_event_count": len(events),
        "minimized_event_count": len(minimal),
        # Recompute from the minimized trace so readers can verify it.
        "replay": {
            "paths": len(_signature(minimal, list(initial_paths))[0]),
            "overflow_reported": _signature(minimal, list(initial_paths))[1],
        },
        "events": [ev.to_dict() for ev in minimal],
    }
