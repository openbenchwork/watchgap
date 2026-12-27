from __future__ import annotations

import pytest

from watchgap.oracle import actual_tree
from watchgap.scenarios import (
    SCENARIO_BY_NAME,
    SCENARIOS,
    ScenarioEnv,
    get_scenario,
    overflow_scenario_names,
    race_scenario_names,
    select_names,
)

VALID_CATEGORIES = {"mkdir-p", "move-in", "rename", "delete-recreate", "atomic-save", "burst", "modify", "overflow"}

# Paths that must exist after each scenario runs (keyed by scenario name).
EXPECTED_PRESENT: dict[str, set[str]] = {
    "nested_mkdir_p": {"a", "a/b", "a/b/c", "a/b/c/d", "a/b/c/d/deep.txt"},
    "mkdir_p_files_each_level": {"x", "x/f1.txt", "x/y", "x/y/f2.txt", "x/y/z", "x/y/z/f3.txt"},
    "mkdir_p_delete_recreate": {"a", "a/b", "a/b/g.txt"},
    "move_in_dir_with_files": {"incoming", "incoming/one.txt", "incoming/sub/two.txt", "incoming/sub/deep/three.txt"},
    "move_in_deep_tree": {"moved/l1/l2/l3/l4/file.txt", "moved/l1/empty", "moved/l1/l2/l3/l4/empty-deep"},
    "move_in_under_new_parent": {"vendor", "vendor/pkg", "vendor/pkg/module/m.py", "vendor/pkg/README"},
    "move_in_single_file": {"in.txt"},
    "move_within_root_then_write": {"b", "b/one.txt", "b/sub/two.txt", "b/new.txt"},
    "move_out_dir": set(),
    "delete_recreate_file": {"doc.txt"},
    "delete_recreate_dir": {"a", "a/b", "a/b/new.txt"},
    "atomic_save_existing": {"doc.txt"},
    "atomic_save_new": {"fresh.txt"},
    "atomic_save_chain": {"doc.txt"},
    "rapid_file_burst": {"burst-000.txt", "burst-149.txt"},
    "rapid_nested_burst": {"dir-0/f-00.txt", "dir-5/f-14.txt"},
    "rapid_same_file_writes": {"hot.txt"},
    "rename_file_chain": {"f3.txt"},
    "rename_dir_swap": {"a", "a/other.txt", "a/new.txt", "b", "b/base.txt"},
    "dir_replaced_by_rename": {"a", "a/fresh.txt"},
    "interleaved_create_delete": {"a", "a/g.txt"},
    "touch_and_chmod_existing": {"f.txt"},
    "deep_mkdir_rename_parent": {"moved", "moved/q/r/f.txt", "moved/q/r/g.txt"},
    "queue_overflow": {"ov-00000", "ov-00999"},
}

EXPECTED_ABSENT: dict[str, set[str]] = {
    "mkdir_p_delete_recreate": {"a/b/f.txt"},
    "move_within_root_then_write": {"a", "a/one.txt"},
    "move_out_dir": {"a", "a/one.txt"},
    "delete_recreate_dir": {"a/b/old.txt"},
    "atomic_save_existing": {".doc.txt.tmp"},
    "atomic_save_new": {".fresh.tmp"},
    "atomic_save_chain": {".doc.txt.tmp0", ".doc.txt.tmp1"},
    "rename_file_chain": {"f1.txt", "f2.txt"},
    "rename_dir_swap": {"c", "c/other.txt"},
    "interleaved_create_delete": {"a/f.txt"},
    "deep_mkdir_rename_parent": {"p", "p/q/r/f.txt"},
}


def _run_scenario(name: str, tmp_path, max_queued_events: int = 1000, calls: list[str] | None = None):
    scenario = get_scenario(name)
    root = tmp_path / "watched"
    outside = tmp_path / "outside"
    root.mkdir(parents=True)
    outside.mkdir(parents=True)

    def pause() -> None:
        if calls is not None:
            calls.append("pause")

    def resume() -> None:
        if calls is not None:
            calls.append("resume")

    env = ScenarioEnv(root=root, outside=outside, max_queued_events=max_queued_events, _pause=pause, _resume=resume)
    if scenario.setup is not None:
        scenario.setup(env)
    initial = actual_tree(root)
    scenario.run(env)
    final = actual_tree(root)
    return initial, final


def test_registry_has_24_unique_well_formed_scenarios() -> None:
    names = [s.name for s in SCENARIOS]
    assert len(SCENARIOS) == 24
    assert len(set(names)) == 24
    assert set(SCENARIO_BY_NAME) == set(names)
    for s in SCENARIOS:
        assert s.category in VALID_CATEGORIES
        assert s.expect in ("consistent", "overflow")
        assert len(s.description) >= 20
        assert callable(s.run)
    assert set(EXPECTED_PRESENT) == set(names)
    assert set(EXPECTED_ABSENT) <= set(names)


def test_registry_race_and_overflow_selection() -> None:
    race = race_scenario_names()
    assert 10 <= len(race) <= 15
    assert all(SCENARIO_BY_NAME[n].race_sensitive for n in race)
    assert overflow_scenario_names() == ["queue_overflow"]
    assert not SCENARIO_BY_NAME["queue_overflow"].race_sensitive
    assert SCENARIO_BY_NAME["queue_overflow"].expect == "overflow"


def test_select_names_and_lookup() -> None:
    assert select_names(None) == [s.name for s in SCENARIOS]
    assert select_names(["nested_mkdir_p,move_out_dir", "nested_mkdir_p"]) == ["nested_mkdir_p", "move_out_dir"]
    with pytest.raises(KeyError):
        select_names(["does_not_exist"])
    with pytest.raises(KeyError):
        get_scenario("does_not_exist")


@pytest.mark.parametrize("name", [s.name for s in SCENARIOS])
def test_scenario_final_tree_and_determinism(name: str, tmp_path) -> None:
    calls: list[str] = []
    initial1, final1 = _run_scenario(name, tmp_path / "run1", calls=calls)
    _, final2 = _run_scenario(name, tmp_path / "run2")
    assert final1 == final2
    present = EXPECTED_PRESENT[name]
    assert present <= set(final1), f"missing {present - set(final1)}"
    for absent in EXPECTED_ABSENT.get(name, set()):
        assert absent not in final1, f"unexpected {absent}"
    if name == "move_out_dir":
        assert final1 == {}
    if name == "queue_overflow":
        assert calls == ["pause", "resume"]
        assert len([p for p in final1 if p.startswith("ov-")]) == 1000
    else:
        assert calls == []
    if name in ("rapid_file_burst",):
        assert len([p for p in final1 if p.startswith("burst-")]) == 150
    if name == "rapid_nested_burst":
        files = [p for p in final1 if final1[p] == "file"]
        assert len(files) == 90


def test_scenario_contents_for_key_cases(tmp_path) -> None:
    for name, rel, content in [
        ("atomic_save_existing", "doc.txt", "v2\n"),
        ("atomic_save_chain", "doc.txt", "v3\n"),
        ("delete_recreate_file", "doc.txt", "v2\n"),
        ("atomic_save_new", "fresh.txt", "fresh\n"),
        ("touch_and_chmod_existing", "f.txt", "hello world\n"),
        ("rapid_same_file_writes", "hot.txt", "0" + "x" * 200),
    ]:
        root = tmp_path / name / "watched"
        outside = tmp_path / name / "outside"
        root.mkdir(parents=True)
        outside.mkdir()
        scenario = get_scenario(name)
        env = ScenarioEnv(root=root, outside=outside, max_queued_events=1000)
        if scenario.setup:
            scenario.setup(env)
        scenario.run(env)
        assert (root / rel).read_text() == content
    mode = (tmp_path / "touch_and_chmod_existing" / "watched" / "f.txt").stat().st_mode & 0o777
    assert mode == 0o640
