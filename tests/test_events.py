from __future__ import annotations

import pytest

from watchgap.events import (
    CanonicalEvent,
    dump_trace,
    event_from_dict,
    load_trace,
    normalize_rel_path,
    parse_event,
)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("a", "a"),
        ("a/b/c", "a/b/c"),
        ("./a/b", "a/b"),
        ("a//b/", "a/b"),
        ("a/./b", "a/b"),
        ("a\\b", "a/b"),
        ("..hidden", "..hidden"),
    ],
)
def test_normalize_rel_path_accepts(raw: str, expected: str) -> None:
    assert normalize_rel_path(raw) == expected


@pytest.mark.parametrize("raw", ["", ".", "..", "../x", "a/../../b", "/abs/path", "C:/windows", "a/../.."])
def test_normalize_rel_path_rejects(raw: str) -> None:
    assert normalize_rel_path(raw) is None


def test_normalize_rel_path_rejects_non_string() -> None:
    assert normalize_rel_path(None) is None  # type: ignore[arg-type]
    assert normalize_rel_path(b"a") is None  # type: ignore[arg-type]


def test_parse_create_event() -> None:
    ev = parse_event({"type": "event", "seq": 7, "event": "create", "path": "./dir/file.txt", "kind": "file"})
    assert ev == CanonicalEvent(event="create", path="dir/file.txt", kind="file", seq=7)


def test_parse_rename_event_requires_valid_dst() -> None:
    ev = parse_event({"type": "event", "event": "rename", "path": "a/one.txt", "dst": "b/two.txt"})
    assert ev is not None
    assert (ev.event, ev.path, ev.dst) == ("rename", "a/one.txt", "b/two.txt")
    assert parse_event({"type": "event", "event": "rename", "path": "a"}) is None
    assert parse_event({"type": "event", "event": "rename", "path": "a", "dst": "../escape"}) is None
    assert parse_event({"type": "event", "event": "rename", "path": "a", "dst": 5}) is None


def test_parse_overflow_event_without_path() -> None:
    ev = parse_event({"type": "event", "seq": 3, "event": "overflow", "source": "ErrEventOverflow"})
    assert ev == CanonicalEvent(event="overflow", source="ErrEventOverflow", seq=3)
    assert parse_event({"type": "event", "event": "overflow", "path": "../outside"}) is not None


def test_parse_event_rejects_unknown_event_and_non_events() -> None:
    with pytest.raises(ValueError):
        parse_event({"type": "event", "event": "chmod", "path": "a"})
    assert parse_event({"type": "ready", "adapter": "x"}) is None
    assert parse_event({"event": "create", "path": "a"}) is None
    assert parse_event({"type": "event", "event": "create", "path": "../outside"}) is None
    assert parse_event({"type": "event", "event": "delete", "path": "/absolute"}) is None
    assert parse_event({"type": "event", "event": "modify"}) is None


def test_event_wire_roundtrip() -> None:
    ev = CanonicalEvent(event="create", path="a/b", kind="file", source="scan", seq=11)
    wire = ev.to_wire()
    assert wire == {"event": "create", "path": "a/b", "kind": "file", "source": "scan", "seq": 11}
    parsed = parse_event({"type": "event", **wire})
    assert parsed == ev
    minimal = event_from_dict(ev.to_dict())
    assert minimal == CanonicalEvent(event="create", path="a/b", kind="file", source="scan", seq=None)
    with pytest.raises(ValueError):
        event_from_dict({"event": "nope", "path": "a"})


def test_dump_and_load_trace(tmp_path) -> None:
    events = [
        CanonicalEvent(event="create", path="a", seq=1),
        CanonicalEvent(event="modify", path="a/b.txt", seq=2),
        CanonicalEvent(event="overflow", source="Rescan", seq=3),
    ]
    path = tmp_path / "trace.jsonl"
    path.write_text(dump_trace(events) + "\n", encoding="utf-8")
    loaded = load_trace(str(path))
    assert loaded == events
