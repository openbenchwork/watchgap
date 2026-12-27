from __future__ import annotations

import csv
import json

from watchgap.report import render_stress, render_summary, sort_results, write_matrix, write_stress
from watchgap.runner import RunResult


def _result(
    adapter: str = "watchdog",
    scenario: str = "nested_mkdir_p",
    mode: str = "normal",
    repeat: int = 1,
    *,
    verdict: str,
    passed: bool,
    missed: int = 0,
    phantom: int = 0,
    overflow: bool = False,
    events: int = 3,
    trace: dict | None = None,
    library: str = "lib",
    version: str = "1.0.0",
) -> RunResult:
    return RunResult(
        adapter=adapter,
        library=library,
        pinned_library_version=version,
        adapter_version=version,
        scenario=scenario,
        category="mkdir-p",
        description="description",
        expect="consistent",
        mode=mode,
        repeat=repeat,
        status="ok",
        verdict=verdict,
        passed=passed,
        tree_match=verdict in ("match", "match_with_overflow"),
        overflow_reported=overflow,
        missed_count=missed,
        phantom_count=phantom,
        missed=[f"missed-{i}" for i in range(min(missed, 20))],
        phantom=[f"phantom-{i}" for i in range(min(phantom, 20))],
        missed_kinds={"dir": missed, "file": 0, "symlink": 0, "other": 0},
        events_total=events,
        events_applied=events,
        events_ignored=0,
        events_outside_root=0,
        seq_gaps=0,
        adapter_errors=0,
        adapter_error_sample="",
        adapter_exit=0,
        exited_early=False,
        injected_delay_us=100000 if mode == "inject" else None,
        settle_s=0.8,
        watch_mode="recursive",
        initial_paths_count=0,
        actual_paths_count=1,
        trace=trace,
    )


ENV = {
    "watchgap": "0.1.0",
    "os": "TestOS",
    "kernel": "6.0.0-test",
    "arch": "x86_64",
    "python": "3.12.0",
    "cpus": 4,
    "strace": "strace -- version 6.0",
    "inotify": {"max_queued_events": 16384, "max_user_watches": 65536, "max_user_instances": 128},
    "pins": {
        "python_watchdog": "7.1.1",
        "node": "26.15.1",
        "chokidar": "6.0.1",
        "parcel_watcher": "2.6.0",
        "go": "1.27.5",
        "fsnotify": "v1.10.1",
        "rust": "1.101.0",
        "notify_crate": "9.0.1",
    },
}


def _sample_results() -> list[RunResult]:
    trace = {
        "adapter": "parcel",
        "scenario": "nested_mkdir_p",
        "mode": "normal",
        "repeat": 1,
        "minimized": True,
        "events": [{"event": "create", "path": "a"}],
        "missed": ["a/b.txt"],
        "missed_count": 1,
    }
    return [
        _result("watchdog", "nested_mkdir_p", "normal", verdict="match", passed=True),
        _result("watchdog", "nested_mkdir_p", "inject", verdict="match", passed=True, trace=None),
        _result("parcel", "nested_mkdir_p", "normal", verdict="silent_loss", passed=False, missed=2, trace=trace),
        _result("parcel", "nested_mkdir_p", "inject", verdict="silent_loss", passed=False, missed=2, trace=trace),
    ]


def test_write_matrix_files_and_shapes(tmp_path) -> None:
    results = _sample_results()
    write_matrix(tmp_path, results, environment=ENV)

    matrix = json.loads((tmp_path / "matrix.json").read_text())
    assert matrix["schema"] == 1
    assert matrix["run_count"] == 4 == len(matrix["runs"])
    assert matrix["environment"] == ENV
    assert set(matrix["runs"][0]) >= {"adapter", "scenario", "mode", "verdict", "passed", "missed_count"}
    assert "trace" not in matrix["runs"][0]

    with open(tmp_path / "matrix.csv", newline="") as fh:
        rows = list(csv.DictReader(fh))
    assert len(rows) == 4
    assert rows[0]["adapter"] == "watchdog"
    assert rows[0]["missed_kinds"] == '{"dir": 0, "file": 0, "other": 0, "symlink": 0}'

    traces = sorted(p.name for p in (tmp_path / "traces").glob("*.json"))
    assert traces == [
        "parcel__nested_mkdir_p__inject__r1.json",
        "parcel__nested_mkdir_p__normal__r1.json",
    ]
    trace_obj = json.loads((tmp_path / "traces" / traces[0]).read_text())
    assert trace_obj["scenario"] == "nested_mkdir_p"
    assert trace_obj["events"] == [{"event": "create", "path": "a"}]

    summary = (tmp_path / "summary.md").read_text()
    assert "| `watchdog` | lib | 1.0.0 | 1/1 | 1/1 | none | none |" in summary
    assert "parcel" in summary and "silent_loss" in summary
    assert "2/4 passed" in summary
    assert "Protocol and adapter anomalies" in summary


def test_write_matrix_is_deterministic_and_sorts(tmp_path) -> None:
    results = list(reversed(_sample_results()))
    write_matrix(tmp_path / "one", results, environment=ENV)
    write_matrix(tmp_path / "two", _sample_results(), environment=ENV)
    for name in ["matrix.json", "matrix.csv", "summary.md"]:
        assert (tmp_path / "one" / name).read_bytes() == (tmp_path / "two" / name).read_bytes()
    ordered = sort_results(results)
    assert [(r.adapter, r.mode) for r in ordered] == [
        ("watchdog", "normal"),
        ("watchdog", "inject"),
        ("parcel", "normal"),
        ("parcel", "inject"),
    ]


def test_summary_reports_anomalies_and_overflow(tmp_path) -> None:
    bad = _result(
        "notify",
        "queue_overflow",
        "normal",
        verdict="detected_loss",
        passed=True,
        missed=500,
        overflow=True,
        events=8193,
    )
    bad.seq_gaps = 2
    bad.error = "adapter exited early"
    write_matrix(tmp_path, [bad], environment=ENV)
    summary = (tmp_path / "summary.md").read_text()
    assert "Overflow signalled" in summary
    assert "| `notify` | yes | no | detected_loss | 500 | 0 | 8193 |" in summary
    assert "adapter exited early" in summary
    assert "| 2 |" in summary
    # An overflow row has no trace because only unexpected loss cells carry traces.
    assert not list((tmp_path / "traces").glob("*.json"))


def test_write_stress_outputs_rates(tmp_path) -> None:
    results = [
        _result("parcel", "nested_mkdir_p", "normal", repeat=1, verdict="silent_loss", passed=False, missed=2),
        _result("parcel", "nested_mkdir_p", "normal", repeat=2, verdict="silent_loss", passed=False, missed=2),
        _result("parcel", "nested_mkdir_p", "normal", repeat=3, verdict="match", passed=True),
        _result("parcel", "nested_mkdir_p", "normal", repeat=4, verdict="match", passed=True),
    ]
    write_stress(tmp_path / "out", results, environment=ENV)
    stress_json = json.loads((tmp_path / "out" / "stress.json").read_text())
    assert stress_json["kind"] == "stress" and stress_json["run_count"] == 4
    md = (tmp_path / "out" / "stress.md").read_text()
    assert "| `parcel` | `nested_mkdir_p` | 4 | 2 | 2 | 2 | 0 | 2/4 (50%) |" in md

    # Renderers are deterministic functions of the results.
    assert render_stress(results, ENV) == render_stress(list(reversed(results)), ENV)
    assert render_summary(sort_results(_sample_results()), ENV) == render_summary(_sample_results(), ENV)
