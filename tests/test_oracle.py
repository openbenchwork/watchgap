from __future__ import annotations

import os

from watchgap.events import CanonicalEvent as E
from watchgap.oracle import (
    StateOracle,
    actual_tree,
    classify,
    compare,
    loss_kinds,
    reconstruct,
    reconstruct_dicts,
    replay_events,
)


def test_create_and_modify_add_paths_with_ancestors() -> None:
    oracle = StateOracle().replay(
        [
            E(event="create", path="a/b/c.txt"),
            E(event="modify", path="x/y.txt"),
        ]
    )
    assert oracle.paths == {"a", "a/b", "a/b/c.txt", "x", "x/y.txt"}
    assert oracle.applied == 2 and oracle.ignored == 0


def test_delete_removes_subtree_but_not_ancestors() -> None:
    oracle = StateOracle(["a", "a/b", "a/b/f.txt", "a/c.txt", "z.txt"]).replay([E(event="delete", path="a/b")])
    assert oracle.paths == {"a", "a/c.txt", "z.txt"}


def test_empty_or_malformed_events_are_ignored() -> None:
    oracle = StateOracle().replay([E(event="create", path=""), E(event="delete", path=""), E(event="rename", path="a")])
    assert oracle.paths == set()
    assert oracle.ignored == 3


def test_rename_moves_whole_subtree() -> None:
    initial = ["a", "a/one.txt", "a/sub", "a/sub/two.txt", "keep.txt"]
    oracle = StateOracle(initial).replay([E(event="rename", path="a", dst="b")])
    assert oracle.paths == {"b", "b/one.txt", "b/sub", "b/sub/two.txt", "keep.txt"}


def test_rename_replaces_destination_subtree() -> None:
    initial = ["a", "a/new.txt", "b", "b/old.txt", "b/old-dir", "b/old-dir/x"]
    oracle = StateOracle(initial).replay([E(event="rename", path="a", dst="b")])
    assert oracle.paths == {"b", "b/new.txt"}


def test_rename_with_unknown_source_degrades_to_create() -> None:
    oracle = StateOracle().replay([E(event="rename", path="missing/src", dst="new/dst.txt")])
    assert oracle.paths == {"new", "new/dst.txt"}


def test_rename_same_path_is_noop() -> None:
    oracle = StateOracle(["a", "a/f"]).replay([E(event="rename", path="a", dst="a")])
    assert oracle.paths == {"a", "a/f"}


def test_overflow_only_sets_flag_and_counts() -> None:
    oracle = StateOracle(["a"]).replay([E(event="overflow"), E(event="overflow", source="x")])
    assert oracle.paths == {"a"}
    assert oracle.overflow_reported and oracle.overflow_count == 2
    assert oracle.applied == 2


def test_replay_snapshot_and_reconstruct() -> None:
    events = [E(event="create", path="a/f.txt"), E(event="delete", path="a/f.txt"), E(event="create", path="a/g.txt")]
    rep = replay_events(events, initial_paths=["old.txt"])
    assert rep.paths == {"old.txt", "a", "a/g.txt"}
    assert not rep.overflow_reported
    actual = {"old.txt": "file", "a": "dir", "a/g.txt": "file", "a/missed.txt": "file"}
    rep2, diff = reconstruct(events, ["old.txt"], actual)
    assert rep2.paths == rep.paths
    assert diff.missed == ("a/missed.txt",)
    assert diff.phantom == ()
    assert not diff.matches
    assert diff.to_dict()["missed_count"] == 1


def test_compare_reports_phantom_paths() -> None:
    diff = compare(["a", "a/ghost.txt"], {"a": "dir"})
    assert diff.missed == ()
    assert diff.phantom == ("a/ghost.txt",)
    assert diff.reconstructed == frozenset({"a", "a/ghost.txt"})


def test_reconstruct_dicts_accepts_minimal_trace_dicts() -> None:
    rep, diff = reconstruct_dicts(
        [{"event": "create", "path": "a/f.txt"}], initial_paths=[], actual={"a": "dir", "a/f.txt": "file"}
    )
    assert diff.matches
    assert rep.paths == {"a", "a/f.txt"}


def test_actual_tree_kinds_symlinks_and_no_follow(tmp_path) -> None:
    (tmp_path / "dir" / "sub").mkdir(parents=True)
    (tmp_path / "dir" / "sub" / "f.txt").write_text("x")
    (tmp_path / "top.txt").write_text("x")
    outside = tmp_path.parent / "outside-target"
    outside.mkdir(exist_ok=True)
    (outside / "inside.txt").write_text("x")
    os.symlink(tmp_path / "dir", tmp_path / "link-dir")
    os.symlink(outside, tmp_path / "link-out")
    os.symlink(tmp_path / "does-not-exist", tmp_path / "broken-link")
    tree = actual_tree(tmp_path)
    assert tree["dir"] == "dir"
    assert tree["dir/sub"] == "dir"
    assert tree["dir/sub/f.txt"] == "file"
    assert tree["top.txt"] == "file"
    assert tree["link-dir"] == "symlink"
    assert tree["link-out"] == "symlink"
    assert tree["broken-link"] == "symlink"
    assert "link-dir/sub" not in tree
    assert not any(k.startswith("link-out/") for k in tree)


def test_classify_consistent_and_overflow_expectations() -> None:
    match = compare({"a"}, {"a": "dir"})
    lost = compare({"a"}, {"a": "dir", "a/b": "file"})
    assert classify(match, False, "consistent").verdict == "match"
    assert classify(match, False, "consistent").passed
    assert classify(match, True, "consistent").verdict == "match_with_overflow"
    assert classify(match, True, "consistent").passed
    v = classify(lost, False, "consistent")
    assert (v.verdict, v.passed) == ("silent_loss", False)
    v2 = classify(lost, True, "consistent")
    assert (v2.verdict, v2.passed, v2.tree_match) == ("detected_loss", False, False)
    v3 = classify(lost, True, "overflow")
    assert (v3.verdict, v3.passed) == ("detected_loss", True)
    v4 = classify(lost, False, "overflow")
    assert (v4.verdict, v4.passed) == ("silent_loss", False)


def test_loss_kinds_counts_by_actual_kind() -> None:
    actual = {"a": "dir", "a/f": "file", "a/l": "symlink"}
    assert loss_kinds(["a", "a/f", "a/l"], actual) == {"dir": 1, "file": 1, "symlink": 1, "other": 0}
    assert loss_kinds(["unknown"], actual) == {"dir": 0, "file": 0, "symlink": 0, "other": 1}
