from __future__ import annotations

import json
import sys

import pytest

from watchgap.adapters import AdapterSpec
from watchgap.runner import (
    AdapterUnavailable,
    InjectionUnavailable,
    run_once,
)
from watchgap.scenarios import Scenario

FAKE_ADAPTER = r"""
import json, os, sys, time

root = sys.argv[1]
mode = os.environ.get("FAKE_MODE", "scripted")
events = json.loads(os.environ.get("FAKE_EVENTS", "[]"))
trigger = os.environ.get("FAKE_TRIGGER", "")
extra_lines = json.loads(os.environ.get("FAKE_RAW_LINES", "[]"))


def out(obj, flush=True):
    sys.stdout.write(json.dumps(obj) + "\n")
    if flush:
        sys.stdout.flush()


def sleep_forever():
    while True:
        time.sleep(0.05)


if mode == "exit_before_ready":
    sys.stderr.write("boom before ready\n")
    sys.stderr.flush()
    sys.exit(3)
if mode == "no_ready_sleep":
    sleep_forever()
if mode == "ready_then_exit":
    out({"type": "ready", "adapter": "fake", "version": "0.0.1", "watch_mode": "fake"})
    sys.exit(4)

out({"type": "ready", "adapter": "fake", "version": "0.0.1", "watch_mode": "fake"})
for line in extra_lines:
    sys.stdout.write(line + "\n")
sys.stdout.flush()
if trigger:
    deadline = time.time() + 5.0
    while time.time() < deadline and not os.path.exists(os.path.join(root, trigger)):
        time.sleep(0.005)
else:
    time.sleep(0.15)
for obj in events:
    out({"type": "event", **obj})
sleep_forever()
"""


@pytest.fixture
def fake_adapter(monkeypatch, tmp_path):
    script = tmp_path / "fake_adapter.py"
    script.write_text(FAKE_ADAPTER, encoding="utf-8")
    work_root = tmp_path / "work"

    def install(*, env: dict[str, str] | None = None, command: tuple[str, ...] | None = None) -> AdapterSpec:
        spec = AdapterSpec(
            id="fake",
            library="fake",
            runtime="python",
            pinned_library_version="0.0.1",
            pinned_toolchain="python",
            command=command or (sys.executable, str(script)),
            env=env or {},
        )
        monkeypatch.setattr("watchgap.runner.get_adapter", lambda _adapter_id: spec)
        return spec

    install.work_root = work_root  # type: ignore[attr-defined]
    return install


def _run(fake_adapter, scenario: str, **overrides):
    kwargs = dict(
        mode="normal",
        work_root=fake_adapter.work_root,
        settle_s=0.12,
        ready_timeout_s=2.0,
    )
    kwargs.update(overrides)
    return run_once("fake", scenario, **kwargs)


def test_scripted_matching_events_pass(fake_adapter) -> None:
    fake_adapter(
        env={"FAKE_TRIGGER": "in.txt", "FAKE_EVENTS": json.dumps([{"event": "create", "path": "in.txt", "seq": 1}])}
    )
    res = _run(fake_adapter, "move_in_single_file")
    assert res.status == "ok"
    assert (res.verdict, res.passed, res.tree_match) == ("match", True, True)
    assert res.missed_count == 0 and res.phantom_count == 0
    assert res.events_total == 1 and res.events_applied == 1
    assert res.adapter_version == "0.0.1" and res.watch_mode == "fake"
    assert res.seq_gaps == 0 and res.parse_errors == []
    assert res.trace is None
    assert res.adapter_exit in (-15, 0, 143)


def test_missing_and_phantom_events_are_silent_loss_with_trace(fake_adapter) -> None:
    fake_adapter(
        env={
            "FAKE_TRIGGER": "in.txt",
            "FAKE_EVENTS": json.dumps([{"event": "create", "path": "unrelated.txt", "seq": 1}]),
        }
    )
    res = _run(fake_adapter, "move_in_single_file")
    assert res.status == "ok"
    assert (res.verdict, res.passed, res.tree_match) == ("silent_loss", False, False)
    assert res.missed == ["in.txt"] and res.missed_count == 1
    assert res.phantom == ["unrelated.txt"] and res.phantom_count == 1
    assert res.missed_kinds["file"] == 1
    assert res.trace is not None
    assert res.trace["scenario"] == "move_in_single_file"
    assert res.trace["missed"] == ["in.txt"]
    assert res.trace["minimized"] is True
    assert [e["path"] for e in res.trace["events"]] == ["unrelated.txt"]


def test_overflow_event_is_reported_loss(fake_adapter) -> None:
    fake_adapter(env={"FAKE_TRIGGER": "in.txt", "FAKE_EVENTS": json.dumps([{"event": "overflow", "seq": 1}])})
    res = _run(fake_adapter, "move_in_single_file")
    assert (res.verdict, res.passed, res.overflow_reported) == ("detected_loss", False, True)
    assert res.missed_count == 1
    assert res.trace is not None and res.trace["overflow_reported"] is True
    assert [e["event"] for e in res.trace["events"]] == ["overflow"]


def test_delete_then_recreate_event_order_matches(fake_adapter) -> None:
    events = [
        {"event": "create", "path": "in.txt", "seq": 1},
        {"event": "delete", "path": "in.txt", "seq": 2},
        {"event": "create", "path": "in.txt", "seq": 3},
    ]
    fake_adapter(env={"FAKE_TRIGGER": "in.txt", "FAKE_EVENTS": json.dumps(events)})
    res = _run(fake_adapter, "move_in_single_file")
    assert res.verdict == "match" and res.events_total == 3


def test_sequence_gaps_protocol_and_adapter_errors_are_recorded(fake_adapter) -> None:
    events = [
        {"event": "create", "path": "in.txt", "seq": 1},
        {"event": "create", "path": "../escape.txt", "seq": 2},
        {"event": "modify", "path": "in.txt", "seq": 5},
    ]
    raw = [
        "this is not json",
        json.dumps({"type": "event", "event": "bogus", "path": "x"}),
        json.dumps({"type": "mystery"}),
        json.dumps({"type": "adapter_error", "message": "ENOSPC: watch limit"}),
    ]
    fake_adapter(env={"FAKE_TRIGGER": "in.txt", "FAKE_EVENTS": json.dumps(events), "FAKE_RAW_LINES": json.dumps(raw)})
    res = _run(fake_adapter, "move_in_single_file")
    assert res.status == "ok"
    assert res.verdict == "match"
    assert res.events_total == 2  # the ../escape event is rejected as outside root
    assert res.events_outside_root == 1
    assert res.seq_gaps == 1  # 1 -> 5 (the bogus event is rejected as an unknown event name)
    assert res.adapter_errors == 1 and "ENOSPC" in res.adapter_error_sample
    assert len(res.parse_errors) >= 3
    assert any("not json" in e.lower() for e in res.parse_errors)
    assert any("bogus" in e for e in res.parse_errors)


def test_adapter_exit_before_ready_is_adapter_failed(fake_adapter) -> None:
    fake_adapter(env={"FAKE_MODE": "exit_before_ready"})
    res = _run(fake_adapter, "move_in_single_file")
    assert (res.status, res.verdict, res.passed) == ("adapter_failed", "error", False)
    assert res.adapter_exit == 3
    assert "before READY" in res.error
    assert any("boom before ready" in line for line in res.stderr_tail)


def test_adapter_without_ready_times_out(fake_adapter) -> None:
    fake_adapter(env={"FAKE_MODE": "no_ready_sleep"})
    res = _run(fake_adapter, "move_in_single_file", ready_timeout_s=0.25)
    assert (res.status, res.verdict, res.passed) == ("timeout", "error", False)
    assert "timed out waiting for READY" in res.error


def test_adapter_ready_then_exits_early_is_flagged(fake_adapter) -> None:
    fake_adapter(env={"FAKE_MODE": "ready_then_exit"})
    res = _run(fake_adapter, "move_in_single_file")
    assert res.status == "ok"
    assert res.exited_early is True
    assert res.adapter_exit == 4
    assert "exited before scenario completed" in res.error
    assert res.verdict == "silent_loss"


def test_inject_mode_wires_strace_delay(fake_adapter) -> None:
    events = [
        {"event": "create", "path": "a", "seq": 1},
        {"event": "create", "path": "a/b", "seq": 2},
        {"event": "create", "path": "a/b/c", "seq": 3},
        {"event": "create", "path": "a/b/c/d", "seq": 4},
        {"event": "create", "path": "a/b/c/d/deep.txt", "seq": 5},
    ]
    fake_adapter(env={"FAKE_TRIGGER": "a/b/c/d/deep.txt", "FAKE_EVENTS": json.dumps(events)})
    res = _run(fake_adapter, "nested_mkdir_p", mode="inject", delay_us=15_000)
    assert res.injected_delay_us == 15_000
    assert res.status == "ok"
    assert res.verdict == "match" and res.passed


def test_inject_mode_rejects_non_race_scenario(fake_adapter) -> None:
    fake_adapter()
    with pytest.raises(ValueError, match="not marked race_sensitive"):
        _run(fake_adapter, "move_in_single_file", mode="inject")


def test_unavailable_adapter_raises(fake_adapter, tmp_path) -> None:
    fake_adapter(command=(sys.executable, str(tmp_path / "missing-script.py")))
    with pytest.raises(AdapterUnavailable):
        _run(fake_adapter, "move_in_single_file")


def test_injection_unavailable_when_adapter_disables_it(fake_adapter, monkeypatch) -> None:
    fake_adapter()
    monkeypatch.setattr("watchgap.runner.get_adapter", lambda _id: fake_adapter())
    # Adapter protocol is fine; a missing strace binary is simulated by hiding it.
    monkeypatch.setattr("watchgap.runner.shutil.which", lambda _name: None)
    with pytest.raises(InjectionUnavailable):
        _run(fake_adapter, "nested_mkdir_p", mode="inject")


def test_overflow_expectation_semantics(fake_adapter, monkeypatch) -> None:
    scenario = Scenario(
        name="fake_overflow",
        category="overflow",
        description="fake overflow scenario for runner unit test",
        run=lambda env: (env.root / "x.txt").write_text("x"),
        expect="overflow",
    )
    monkeypatch.setattr("watchgap.runner.get_scenario", lambda name: scenario)

    fake_adapter(
        env={"FAKE_TRIGGER": "x.txt", "FAKE_EVENTS": json.dumps([{"event": "create", "path": "x.txt", "seq": 1}])}
    )
    res = _run(fake_adapter, "fake_overflow")
    assert (res.verdict, res.passed, res.overflow_reported) == ("match", True, False)

    fake_adapter(env={"FAKE_TRIGGER": "x.txt", "FAKE_EVENTS": "[]"})
    res = _run(fake_adapter, "fake_overflow")
    assert (res.verdict, res.passed, res.overflow_reported) == ("silent_loss", False, False)

    fake_adapter(env={"FAKE_TRIGGER": "x.txt", "FAKE_EVENTS": json.dumps([{"event": "overflow", "seq": 1}])})
    res = _run(fake_adapter, "fake_overflow")
    assert (res.verdict, res.passed, res.overflow_reported) == ("detected_loss", True, True)
    # overflow expectation passes on detected loss even though the tree mismatched
    assert res.tree_match is False
