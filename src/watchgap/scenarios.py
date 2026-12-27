"""Deterministic filesystem scenarios for recursive watchers.

Every scenario has an optional ``setup`` (run before the watcher starts; the
initial tree is part of the oracle's starting state) and a ``run`` function
that performs a short, sleep-free burst of filesystem operations once the
adapter reports READY.

``race_sensitive`` marks scenarios whose operations create or move directories
while the watcher is expected to be installing new inotify watches.  Those are
the scenarios that watchgap also runs under ``strace`` inotify_add_watch delay
injection.  All scenarios run in normal mode.
"""

from __future__ import annotations

import os
import shutil
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable


@dataclass
class ScenarioEnv:
    """Filesystem locations and watcher controls handed to a scenario."""

    root: Path
    outside: Path
    max_queued_events: int = 16384
    _pause: Callable[[], None] | None = field(default=None, repr=False)
    _resume: Callable[[], None] | None = field(default=None, repr=False)

    def pause_watcher(self) -> None:
        if self._pause is not None:
            self._pause()

    def resume_watcher(self) -> None:
        if self._resume is not None:
            self._resume()


@dataclass(frozen=True)
class Scenario:
    name: str
    category: str
    description: str
    run: Callable[[ScenarioEnv], None]
    setup: Callable[[ScenarioEnv], None] | None = None
    expect: str = "consistent"  # "consistent" | "overflow"
    race_sensitive: bool = False
    settle_s: float | None = None
    notes: str = ""


def _write(env: ScenarioEnv, rel: str, data: str = "x\n") -> None:
    (env.root / rel).write_text(data, encoding="utf-8")


def _put(env: ScenarioEnv, rel: str, data: str = "x\n") -> None:
    p = env.root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(data, encoding="utf-8")


def _stage(env: ScenarioEnv, rel: str, data: str = "x\n") -> None:
    p = env.outside / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(data, encoding="utf-8")


# --------------------------------------------------------------------------
# setup callbacks (pre-existing files; watcher starts after these)
# --------------------------------------------------------------------------


def _setup_move_within(env: ScenarioEnv) -> None:
    _put(env, "a/one.txt", "one\n")
    _put(env, "a/sub/two.txt", "two\n")


def _setup_doc(env: ScenarioEnv) -> None:
    _put(env, "doc.txt", "v1\n")


def _setup_delete_recreate_dir(env: ScenarioEnv) -> None:
    _put(env, "a/b/old.txt", "old\n")


def _setup_rename_dir_swap(env: ScenarioEnv) -> None:
    _put(env, "a/base.txt", "base\n")
    _put(env, "c/other.txt", "other\n")


def _setup_empty_a(env: ScenarioEnv) -> None:
    (env.root / "a").mkdir()


def _setup_hot_file(env: ScenarioEnv) -> None:
    _put(env, "hot.txt", "0")


def _setup_touch_file(env: ScenarioEnv) -> None:
    _put(env, "f.txt", "hello")


# --------------------------------------------------------------------------
# scenario run callbacks
# --------------------------------------------------------------------------


def _run_nested_mkdir_p(env: ScenarioEnv) -> None:
    d = env.root / "a" / "b" / "c" / "d"
    d.mkdir(parents=True)
    (d / "deep.txt").write_text("deep\n", encoding="utf-8")


def _run_mkdir_p_files_each_level(env: ScenarioEnv) -> None:
    d = env.root / "x" / "y" / "z"
    d.mkdir(parents=True)
    (env.root / "x" / "f1.txt").write_text("1\n", encoding="utf-8")
    (d / "f3.txt").write_text("3\n", encoding="utf-8")
    (env.root / "x" / "y" / "f2.txt").write_text("2\n", encoding="utf-8")


def _run_mkdir_p_delete_recreate(env: ScenarioEnv) -> None:
    d = env.root / "a" / "b"
    d.mkdir(parents=True)
    (d / "f.txt").write_text("f\n", encoding="utf-8")
    shutil.rmtree(env.root / "a")
    d.mkdir(parents=True)
    (d / "g.txt").write_text("g\n", encoding="utf-8")


def _run_move_in_dir_with_files(env: ScenarioEnv) -> None:
    _stage(env, "incoming/one.txt", "one\n")
    _stage(env, "incoming/sub/two.txt", "two\n")
    _stage(env, "incoming/sub/deep/three.txt", "three\n")
    os.rename(env.outside / "incoming", env.root / "incoming")


def _run_move_in_deep_tree(env: ScenarioEnv) -> None:
    _stage(env, "moved/l1/l2/l3/l4/file.txt", "file\n")
    _stage(env, "moved/l1/l2/empty-two/.keep", "")
    (env.outside / "moved" / "l1" / "empty").mkdir(parents=True)
    (env.outside / "moved" / "l1" / "l2" / "l3" / "l4" / "empty-deep").mkdir(parents=True)
    os.rename(env.outside / "moved", env.root / "moved")


def _run_move_in_under_new_parent(env: ScenarioEnv) -> None:
    _stage(env, "pkg/module/m.py", "print('hi')\n")
    _stage(env, "pkg/README", "readme\n")
    (env.root / "vendor").mkdir()
    os.rename(env.outside / "pkg", env.root / "vendor" / "pkg")


def _run_move_in_single_file(env: ScenarioEnv) -> None:
    _stage(env, "in.txt", "in\n")
    os.rename(env.outside / "in.txt", env.root / "in.txt")


def _run_move_within_root_then_write(env: ScenarioEnv) -> None:
    os.rename(env.root / "a", env.root / "b")
    (env.root / "b" / "new.txt").write_text("new\n", encoding="utf-8")


def _run_move_out_dir(env: ScenarioEnv) -> None:
    parked = env.outside / "parked"
    parked.mkdir()
    os.rename(env.root / "a", parked / "a")


def _run_delete_recreate_file(env: ScenarioEnv) -> None:
    p = env.root / "doc.txt"
    p.unlink()
    p.write_text("v2\n", encoding="utf-8")


def _run_delete_recreate_dir(env: ScenarioEnv) -> None:
    shutil.rmtree(env.root / "a")
    d = env.root / "a" / "b"
    d.mkdir(parents=True)
    (d / "new.txt").write_text("new\n", encoding="utf-8")


def _run_atomic_save_existing(env: ScenarioEnv) -> None:
    tmp = env.root / ".doc.txt.tmp"
    tmp.write_text("v2\n", encoding="utf-8")
    os.replace(tmp, env.root / "doc.txt")


def _run_atomic_save_new(env: ScenarioEnv) -> None:
    tmp = env.root / ".fresh.tmp"
    tmp.write_text("fresh\n", encoding="utf-8")
    os.replace(tmp, env.root / "fresh.txt")


def _run_atomic_save_chain(env: ScenarioEnv) -> None:
    for i, body in enumerate(("v2\n", "v3\n")):
        tmp = env.root / f".doc.txt.tmp{i}"
        tmp.write_text(body, encoding="utf-8")
        os.replace(tmp, env.root / "doc.txt")


def _run_rapid_file_burst(env: ScenarioEnv) -> None:
    for i in range(150):
        (env.root / f"burst-{i:03d}.txt").write_text(f"{i}\n", encoding="utf-8")


def _run_rapid_nested_burst(env: ScenarioEnv) -> None:
    for d in range(6):
        directory = env.root / f"dir-{d}"
        directory.mkdir()
        for i in range(15):
            (directory / f"f-{i:02d}.txt").write_text("x\n", encoding="utf-8")


def _run_rapid_same_file_writes(env: ScenarioEnv) -> None:
    with open(env.root / "hot.txt", "a", encoding="utf-8") as fh:
        for _ in range(200):
            fh.write("x")


def _run_rename_file_chain(env: ScenarioEnv) -> None:
    f1 = env.root / "f1.txt"
    f2 = env.root / "f2.txt"
    f3 = env.root / "f3.txt"
    f1.write_text("chain\n", encoding="utf-8")
    os.rename(f1, f2)
    os.rename(f2, f3)


def _run_rename_dir_swap(env: ScenarioEnv) -> None:
    a, b, c = env.root / "a", env.root / "b", env.root / "c"
    os.rename(a, b)
    os.rename(c, a)
    (a / "new.txt").write_text("new\n", encoding="utf-8")


def _run_dir_replaced_by_rename(env: ScenarioEnv) -> None:
    _stage(env, "replacement/fresh.txt", "fresh\n")
    os.rename(env.outside / "replacement", env.root / "a")


def _run_interleaved_create_delete(env: ScenarioEnv) -> None:
    a = env.root / "a"
    a.mkdir()
    (a / "f.txt").write_text("f\n", encoding="utf-8")
    shutil.rmtree(a)
    a.mkdir()
    (a / "g.txt").write_text("g\n", encoding="utf-8")


def _run_touch_and_chmod_existing(env: ScenarioEnv) -> None:
    p = env.root / "f.txt"
    os.utime(p, None)
    os.chmod(p, 0o640)
    with open(p, "a", encoding="utf-8") as fh:
        fh.write(" world\n")


def _run_deep_mkdir_rename_parent(env: ScenarioEnv) -> None:
    p = env.root / "p"
    (p / "q" / "r").mkdir(parents=True)
    (p / "q" / "r" / "f.txt").write_text("f\n", encoding="utf-8")
    moved = env.root / "moved"
    os.rename(p, moved)
    (moved / "q" / "r" / "g.txt").write_text("g\n", encoding="utf-8")


def _run_queue_overflow(env: ScenarioEnv) -> None:
    # Each file creation + write produces at least two inotify events
    # (IN_CREATE + IN_MODIFY).  With the watcher stopped, generate more than
    # max_queued_events so the kernel queues IN_Q_OVERFLOW and drops the rest.
    queued = max(1000, env.max_queued_events)
    n = min(queued // 2 + 500, 30000)
    env.pause_watcher()
    try:
        for i in range(n):
            with open(env.root / f"ov-{i:05d}", "w", encoding="utf-8") as fh:
                fh.write("x")
    finally:
        env.resume_watcher()


SCENARIOS: list[Scenario] = [
    Scenario(
        "nested_mkdir_p",
        "mkdir-p",
        "mkdir -p a/b/c/d, then write a/b/c/d/deep.txt immediately",
        _run_nested_mkdir_p,
        race_sensitive=True,
    ),
    Scenario(
        "mkdir_p_files_each_level",
        "mkdir-p",
        "mkdir -p x/y/z and write one file at each level in the same burst",
        _run_mkdir_p_files_each_level,
        race_sensitive=True,
    ),
    Scenario(
        "mkdir_p_delete_recreate",
        "delete-recreate",
        "mkdir -p a/b + write f, rmtree a, recreate a/b + write g immediately",
        _run_mkdir_p_delete_recreate,
        race_sensitive=True,
    ),
    Scenario(
        "move_in_dir_with_files",
        "move-in",
        "stage incoming/{one.txt,sub/two.txt,sub/deep/three.txt} and rename into root",
        _run_move_in_dir_with_files,
        race_sensitive=True,
    ),
    Scenario(
        "move_in_deep_tree",
        "move-in",
        "stage a 4-level tree with files and empty dirs, then rename into root",
        _run_move_in_deep_tree,
        race_sensitive=True,
    ),
    Scenario(
        "move_in_under_new_parent",
        "move-in",
        "mkdir vendor and rename staged pkg tree to vendor/pkg immediately",
        _run_move_in_under_new_parent,
        race_sensitive=True,
    ),
    Scenario(
        "move_in_single_file",
        "move-in",
        "rename one staged file from outside into the watched root",
        _run_move_in_single_file,
    ),
    Scenario(
        "move_within_root_then_write",
        "rename",
        "rename a (with files) to b inside root, then write b/new.txt immediately",
        _run_move_within_root_then_write,
        setup=_setup_move_within,
        race_sensitive=True,
    ),
    Scenario(
        "move_out_dir",
        "rename",
        "rename a (with files) out of the watched root; its subtree must disappear",
        _run_move_out_dir,
        setup=_setup_move_within,
    ),
    Scenario(
        "delete_recreate_file",
        "delete-recreate",
        "unlink doc.txt and recreate it at the same path immediately",
        _run_delete_recreate_file,
        setup=_setup_doc,
    ),
    Scenario(
        "delete_recreate_dir",
        "delete-recreate",
        "rmtree a/b, then mkdir -p a/b and write a/b/new.txt immediately",
        _run_delete_recreate_dir,
        setup=_setup_delete_recreate_dir,
        race_sensitive=True,
    ),
    Scenario(
        "atomic_save_existing",
        "atomic-save",
        "write .doc.txt.tmp then os.replace it over existing doc.txt",
        _run_atomic_save_existing,
        setup=_setup_doc,
    ),
    Scenario(
        "atomic_save_new",
        "atomic-save",
        "write .fresh.tmp then os.replace it to new fresh.txt",
        _run_atomic_save_new,
    ),
    Scenario(
        "atomic_save_chain",
        "atomic-save",
        "two temp-write + os.replace saves of doc.txt in one burst",
        _run_atomic_save_chain,
        setup=_setup_doc,
    ),
    Scenario(
        "rapid_file_burst",
        "burst",
        "create 150 files in the already-watched root as fast as possible",
        _run_rapid_file_burst,
    ),
    Scenario(
        "rapid_nested_burst",
        "burst",
        "create 6 new directories and 15 files in each immediately",
        _run_rapid_nested_burst,
        race_sensitive=True,
    ),
    Scenario(
        "rapid_same_file_writes",
        "burst",
        "append 200 writes to one already-watched file in a tight loop",
        _run_rapid_same_file_writes,
        setup=_setup_hot_file,
    ),
    Scenario(
        "rename_file_chain",
        "rename",
        "create f1.txt, rename f1->f2->f3 in one burst",
        _run_rename_file_chain,
    ),
    Scenario(
        "rename_dir_swap",
        "rename",
        "rename a->b, c->a, then write a/new.txt in one burst",
        _run_rename_dir_swap,
        setup=_setup_rename_dir_swap,
        race_sensitive=True,
    ),
    Scenario(
        "dir_replaced_by_rename",
        "rename",
        "atomically replace empty watched dir a with a staged dir containing fresh.txt",
        _run_dir_replaced_by_rename,
        setup=_setup_empty_a,
        race_sensitive=True,
    ),
    Scenario(
        "interleaved_create_delete",
        "delete-recreate",
        "mkdir a, write a/f, rmtree a, mkdir a, write a/g in one burst",
        _run_interleaved_create_delete,
        race_sensitive=True,
    ),
    Scenario(
        "touch_and_chmod_existing",
        "modify",
        "utime, chmod and append to an existing file",
        _run_touch_and_chmod_existing,
        setup=_setup_touch_file,
    ),
    Scenario(
        "deep_mkdir_rename_parent",
        "rename",
        "mkdir -p p/q/r + write f, rename p->moved, write moved/q/r/g immediately",
        _run_deep_mkdir_rename_parent,
        race_sensitive=True,
    ),
    Scenario(
        "queue_overflow",
        "overflow",
        "SIGSTOP the watcher, create >max_queued_events/2 files, SIGCONT; "
        "check whether the library surfaces the kernel overflow and whether the tree still matches",
        _run_queue_overflow,
        expect="overflow",
        settle_s=2.0,
        notes="writes max(1000, max_queued_events // 2 + 500) files (capped at 30000) while stopped",
    ),
]

SCENARIO_BY_NAME: dict[str, Scenario] = {s.name: s for s in SCENARIOS}


def get_scenario(name: str) -> Scenario:
    try:
        return SCENARIO_BY_NAME[name]
    except KeyError:
        raise KeyError(f"unknown scenario {name!r}; known: {', '.join(SCENARIO_BY_NAME)}") from None


def select_names(names: list[str] | None) -> list[str]:
    if not names:
        return [s.name for s in SCENARIOS]
    out: list[str] = []
    for entry in names:
        for part in entry.split(","):
            part = part.strip()
            if part and part not in out:
                if part not in SCENARIO_BY_NAME:
                    raise KeyError(f"unknown scenario {part!r}")
                out.append(part)
    return out


def race_scenario_names() -> list[str]:
    return [s.name for s in SCENARIOS if s.race_sensitive]


def overflow_scenario_names() -> list[str]:
    return [s.name for s in SCENARIOS if s.expect == "overflow"]
