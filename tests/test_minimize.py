from __future__ import annotations

import pytest

from watchgap.events import CanonicalEvent as E
from watchgap.minimize import minimal_trace, minimize_events, summarize_trace
from watchgap.oracle import StateOracle


def _signature(events, initial=()):
    oracle = StateOracle(initial).replay(events)
    return oracle.snapshot()


def test_minimize_drops_superseded_events_and_stays_one_minimal() -> None:
    events = [
        E(event="create", path="tmp.txt"),
        E(event="modify", path="tmp.txt"),
        E(event="delete", path="tmp.txt"),
        E(event="create", path="dir"),
        E(event="modify", path="dir"),
        E(event="create", path="dir/f.txt"),
        E(event="modify", path="dir/f.txt"),
    ]
    target = frozenset({"dir", "dir/f.txt"})
    minimal = minimize_events(events, [], target, False)
    assert _signature(minimal) == (target, False)
    assert len(minimal) < len(events)
    # 1-minimal: removing any remaining event changes the replay signature.
    for i in range(len(minimal)):
        assert _signature(minimal[:i] + minimal[i + 1 :]) != (target, False)


def test_minimize_preserves_overflow_signal() -> None:
    events = [E(event="create", path="a"), E(event="overflow"), E(event="create", path="b"), E(event="overflow")]
    target = frozenset({"a", "b"})
    minimal = minimize_events(events, [], target, True)
    assert _signature(minimal) == (target, True)
    assert sum(1 for e in minimal if e.event == "overflow") == 1


def test_minimize_keeps_rename_that_moves_initial_subtree() -> None:
    initial = ["a", "a/f.txt"]
    events = [E(event="rename", path="a", dst="b"), E(event="create", path="b/g.txt")]
    target = frozenset({"b", "b/f.txt", "b/g.txt"})
    minimal = minimize_events(events, initial, target, False)
    assert _signature(minimal, initial) == (target, False)
    assert [e.event for e in minimal] == ["rename", "create"]


def test_minimize_raises_when_events_do_not_reproduce_target() -> None:
    with pytest.raises(ValueError):
        minimize_events([E(event="create", path="a")], [], frozenset({"b"}), False)


def test_summarize_trace_for_large_event_lists() -> None:
    events = [E(event="create", path=f"f-{i:04d}.txt", seq=i + 1) for i in range(100)]
    events.append(E(event="overflow", seq=101))
    summary = summarize_trace(events, max_events=50)
    assert summary["minimized"] is False
    assert summary["total_events"] == 101
    assert summary["counts_by_event"] == {"create": 100, "overflow": 1}
    assert len(summary["first_events"]) == 40
    assert len(summary["last_events"]) == 20
    assert summary["overflow_events"][0]["event"] == "overflow"


def test_minimal_trace_uses_minimizer_or_summary() -> None:
    events = [E(event="create", path="a"), E(event="modify", path="a"), E(event="create", path="b")]
    rebuilt = frozenset({"a", "b"})
    trace = minimal_trace(events, [], rebuilt, False)
    assert trace["minimized"] is True
    assert trace["original_event_count"] == 3
    assert trace["minimized_event_count"] == 2
    assert trace["replay"] == {"paths": 2, "overflow_reported": False}
    assert all(set(e) <= {"event", "path", "dst", "kind", "source"} for e in trace["events"])
    big_trace = minimal_trace(
        [E(event="create", path=f"f{i}") for i in range(10)], [], frozenset(), False, max_events=3
    )
    assert big_trace["minimized"] is False
    assert big_trace["original_event_count"] == 10
