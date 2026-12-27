"""Live tests: start each real watcher adapter against real filesystems.

Requires `experiments/setup_toolchains.sh` (ignored `.runtime/` toolchains and
adapters) and, for the injected tests, `strace`.  These tests intentionally do
not skip: a missing toolchain is a setup error, not a pass.

The per-adapter expectations for injected/overflow tests are pinned snapshots
of the versions declared in `watchgap.adapters`; update them together with
`reports/` when a dependency is bumped.
"""

from __future__ import annotations

import pytest

from watchgap.adapters import ADAPTERS, get_adapter
from watchgap.runner import run_once

pytestmark = pytest.mark.live

LIVE_ADAPTERS = [spec.id for spec in ADAPTERS]

# Pinned-version observations for the deterministic injected nested-mkdir_p race.
# True = rebuilt tree matches under strace delay injection; False = silent loss.
NESTED_MKDIR_P_INJECTED_MATCH: dict[str, bool] = {
    "watchdog": True,
    "chokidar": True,
    "parcel": False,
    "fsnotify-naive": False,
    "fsnotify-reconcile": True,
    "notify": False,
}

# Pinned-version observations for queue_overflow: "detected_loss" means the
# library surfaced the kernel overflow signal; "silent_loss" means it did not.
QUEUE_OVERFLOW_VERDICT: dict[str, str] = {
    "watchdog": "detected_loss",
    "chokidar": "silent_loss",
    "parcel": "silent_loss",
    "fsnotify-naive": "detected_loss",
    "fsnotify-reconcile": "detected_loss",
    "notify": "detected_loss",
}


def _assert_protocol_clean(res) -> None:
    assert res.status == "ok", f"{res.error}; stderr={res.stderr_tail}"
    assert res.parse_errors == [], res.parse_errors
    assert res.seq_gaps == 0, f"sequence gaps: {res.seq_gaps}"
    assert res.adapter_errors == 0, res.adapter_error_sample
    assert not res.exited_early, res.error
    assert res.adapter_exit in (0, -15, 143), res.adapter_exit


@pytest.mark.parametrize("adapter", LIVE_ADAPTERS)
def test_live_adapter_ready_and_atomic_save(adapter: str) -> None:
    res = run_once(adapter, "atomic_save_new", mode="normal")
    _assert_protocol_clean(res)
    spec = get_adapter(adapter)
    assert res.adapter_version == spec.pinned_library_version
    assert res.watch_mode, "adapter must report its watch mode"
    assert res.verdict == "match" and res.passed, res.short()
    assert res.events_total >= 1
    assert res.missed_count == 0 and res.phantom_count == 0


@pytest.mark.parametrize("adapter", LIVE_ADAPTERS)
def test_live_adapter_sees_burst_in_watched_root(adapter: str) -> None:
    res = run_once(adapter, "rapid_file_burst", mode="normal")
    _assert_protocol_clean(res)
    assert res.verdict == "match" and res.passed, res.short()
    assert res.events_total >= 150
    assert res.initial_paths_count == 0 and res.actual_paths_count == 150


@pytest.mark.parametrize("adapter", LIVE_ADAPTERS)
def test_live_injected_nested_mkdir_p_pinned_behavior(adapter: str) -> None:
    res = run_once(adapter, "nested_mkdir_p", mode="inject", delay_us=100_000)
    _assert_protocol_clean(res)
    assert res.injected_delay_us == 100_000
    expected_match = NESTED_MKDIR_P_INJECTED_MATCH[adapter]
    if expected_match:
        assert res.verdict == "match" and res.passed, res.short()
        assert res.missed_count == 0 and res.phantom_count == 0
    else:
        assert res.verdict == "silent_loss" and not res.passed, res.short()
        assert res.overflow_reported is False
        assert res.missed_count >= 1
        assert res.missed, "a loss trace must name at least one missed path"
        assert res.trace is not None and res.trace["minimized"] is True


@pytest.mark.parametrize("adapter", LIVE_ADAPTERS)
def test_live_queue_overflow_pinned_behavior(adapter: str) -> None:
    res = run_once(adapter, "queue_overflow", mode="normal")
    _assert_protocol_clean(res)
    expected = QUEUE_OVERFLOW_VERDICT[adapter]
    assert res.verdict == expected, res.short()
    assert res.passed is (expected != "silent_loss")
    assert res.missed_count > 0 and res.actual_paths_count > 8000
    if expected == "detected_loss":
        assert res.overflow_reported is True
    else:
        assert res.overflow_reported is False
