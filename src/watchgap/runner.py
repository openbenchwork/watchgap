"""Run one watcher adapter against one scenario, with optional strace delay injection."""

from __future__ import annotations

import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
from collections import deque
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from .adapters import PROJECT_ROOT, AdapterSpec, get_adapter
from .events import CanonicalEvent, parse_event
from .minimize import minimal_trace
from .oracle import actual_tree, classify, compare, loss_kinds, replay_events
from .scenarios import Scenario, ScenarioEnv, get_scenario

DEFAULT_WORK_ROOT = PROJECT_ROOT / ".runtime" / "work"
DEFAULT_DELAY_US = 100_000
# Settle windows must exceed library-internal buffering windows: watchdog's
# inotify move-event grouper holds unmatched IN_MOVED_FROM events for 0.5 s,
# and chokidar's default atomic window is 100 ms.  Under injection, watch
# additions for newly created directories can also still be draining.
NORMAL_SETTLE_S = 0.8
INJECT_SETTLE_S = 1.4


class AdapterUnavailable(RuntimeError):
    """Raised when an adapter has not been built/installed."""


class InjectionUnavailable(RuntimeError):
    """Raised when strace delay injection cannot be used."""


@dataclass
class RunResult:
    adapter: str
    library: str
    pinned_library_version: str
    adapter_version: str
    scenario: str
    category: str
    description: str
    expect: str
    mode: str
    repeat: int
    status: str
    verdict: str
    passed: bool
    tree_match: bool
    overflow_reported: bool
    missed_count: int
    phantom_count: int
    missed: list[str]
    phantom: list[str]
    missed_kinds: dict[str, int]
    events_total: int
    events_applied: int
    events_ignored: int
    events_outside_root: int
    seq_gaps: int
    adapter_errors: int
    adapter_error_sample: str
    adapter_exit: int | None
    exited_early: bool
    injected_delay_us: int | None
    settle_s: float
    watch_mode: str
    initial_paths_count: int
    actual_paths_count: int
    parse_errors: list[str] = field(default_factory=list)
    stderr_tail: list[str] = field(default_factory=list)
    trace: dict[str, Any] | None = field(default=None, repr=False)
    workdir: str = field(default="", repr=False)
    error: str = ""

    def to_row(self) -> dict[str, Any]:
        """JSON/CSV-safe row without the (separately written) trace."""
        d = asdict(self)
        d.pop("trace", None)
        d.pop("workdir", None)
        return d

    def short(self) -> str:
        flags = []
        if self.mode == "inject":
            flags.append(f"inject={self.injected_delay_us}us")
        extra = f" [{', '.join(flags)}]" if flags else ""
        if self.status != "ok":
            return f"{self.adapter} {self.scenario}{extra}: {self.status} ({self.error or 'no detail'})"
        detail = f"missed={self.missed_count} phantom={self.phantom_count} overflow={self.overflow_reported}"
        return f"{self.adapter} {self.scenario}{extra}: {self.verdict} {detail} events={self.events_total}"


class _Collector:
    """Drains adapter stdout/stderr in background threads and parses JSON lines."""

    def __init__(self) -> None:
        self.cond = threading.Condition()
        self.items: list[dict[str, Any]] = []
        self.ready: dict[str, Any] | None = None
        self.adapter_errors: list[dict[str, Any]] = []
        self.protocol_errors: list[str] = []
        self.stderr_lines: deque[str] = deque(maxlen=60)
        self.stderr_bytes = 0
        self._threads: list[threading.Thread] = []

    def start(self, proc: subprocess.Popen[str]) -> None:
        t_out = threading.Thread(target=self._read_stdout, args=(proc,), daemon=True)
        t_err = threading.Thread(target=self._read_stderr, args=(proc,), daemon=True)
        t_out.start()
        t_err.start()
        self._threads = [t_out, t_err]

    def _read_stdout(self, proc: subprocess.Popen[str]) -> None:
        try:
            assert proc.stdout is not None
            for line in proc.stdout:
                line = line.strip()
                if not line:
                    continue
                try:
                    obj = json.loads(line)
                except json.JSONDecodeError:
                    with self.cond:
                        self.protocol_errors.append(f"non-JSON stdout line: {line[:200]!r}")
                        self.cond.notify_all()
                    continue
                if not isinstance(obj, dict):
                    with self.cond:
                        self.protocol_errors.append(f"non-object stdout JSON: {line[:200]!r}")
                        self.cond.notify_all()
                    continue
                typ = obj.get("type")
                with self.cond:
                    if typ == "ready":
                        if self.ready is None:
                            self.ready = obj
                    elif typ == "event":
                        self.items.append(obj)
                    elif typ == "adapter_error":
                        self.adapter_errors.append(obj)
                        self.items.append(obj)
                    else:
                        self.protocol_errors.append(f"unknown record type {typ!r}: {line[:200]!r}")
                    self.cond.notify_all()
        except (ValueError, OSError):
            # Pipe closed while shutting down.
            pass
        finally:
            with self.cond:
                self.cond.notify_all()

    def _read_stderr(self, proc: subprocess.Popen[str]) -> None:
        try:
            assert proc.stderr is not None
            for line in proc.stderr:
                with self.cond:
                    self.stderr_bytes += len(line)
                    self.stderr_lines.append(line.rstrip("\n"))
        except (ValueError, OSError):
            pass

    def join(self, timeout: float = 3.0) -> None:
        for t in self._threads:
            t.join(timeout=timeout)

    def stderr_tail(self, n: int = 12) -> list[str]:
        with self.cond:
            lines = list(self.stderr_lines)
        return lines[-n:]


def read_max_queued_events() -> int:
    try:
        return int(Path("/proc/sys/fs/inotify/max_queued_events").read_text().strip())
    except (OSError, ValueError):
        return 16384


def _wait_ready(proc: subprocess.Popen[str], collector: _Collector, timeout_s: float) -> bool:
    deadline = time.monotonic() + timeout_s
    with collector.cond:
        while collector.ready is None:
            if proc.poll() is not None:
                # Let the reader thread drain whatever was written before exit.
                collector.cond.wait(0.15)
                return collector.ready is not None
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return False
            collector.cond.wait(min(remaining, 0.05))
        return True


def _signal_group(proc: subprocess.Popen[Any], sig: int) -> bool:
    try:
        os.killpg(proc.pid, sig)
        return True
    except (ProcessLookupError, PermissionError):
        return False


def _stop_process(proc: subprocess.Popen[Any]) -> None:
    if proc.poll() is None:
        _signal_group(proc, signal.SIGTERM)
        try:
            proc.wait(timeout=3.0)
        except subprocess.TimeoutExpired:
            _signal_group(proc, signal.SIGKILL)
            try:
                proc.wait(timeout=3.0)
            except subprocess.TimeoutExpired:
                pass


def _build_command(
    spec: AdapterSpec, root: Path, mode: str, delay_us: int, strace_log: Path
) -> tuple[list[str], dict[str, str]]:
    base = list(spec.command)
    env = os.environ.copy()
    env.update(spec.env)
    if mode == "inject":
        strace = shutil.which("strace")
        if strace is None:
            raise InjectionUnavailable("strace is not installed")
        cmd = [
            strace,
            "-f",
            "-qq",
            "-o",
            str(strace_log),
            "-e",
            "trace=inotify_add_watch",
            "-e",
            f"inject=inotify_add_watch:delay_enter={delay_us}",
            "--",
            *base,
            str(root),
        ]
    else:
        cmd = [*base, str(root)]
    return cmd, env


def _failure_result(
    spec: AdapterSpec,
    scenario: Scenario,
    mode: str,
    repeat: int,
    status: str,
    error: str,
    collector: _Collector,
    returncode: int | None,
    delay_us: int | None,
    settle: float,
    workdir: str,
) -> RunResult:
    return RunResult(
        adapter=spec.id,
        library=spec.library,
        pinned_library_version=spec.pinned_library_version,
        adapter_version="",
        scenario=scenario.name,
        category=scenario.category,
        description=scenario.description,
        expect=scenario.expect,
        mode=mode,
        repeat=repeat,
        status=status,
        verdict="error",
        passed=False,
        tree_match=False,
        overflow_reported=False,
        missed_count=0,
        phantom_count=0,
        missed=[],
        phantom=[],
        missed_kinds={"dir": 0, "file": 0, "symlink": 0, "other": 0},
        events_total=0,
        events_applied=0,
        events_ignored=0,
        events_outside_root=0,
        seq_gaps=0,
        adapter_errors=len(collector.adapter_errors),
        adapter_error_sample=str(collector.adapter_errors[0])[:300] if collector.adapter_errors else "",
        adapter_exit=returncode,
        exited_early=False,
        injected_delay_us=delay_us if mode == "inject" else None,
        settle_s=settle,
        watch_mode="",
        initial_paths_count=0,
        actual_paths_count=0,
        parse_errors=list(collector.protocol_errors)[:10],
        stderr_tail=collector.stderr_tail(),
        trace=None,
        workdir=workdir,
        error=error,
    )


def run_once(
    adapter_id: str,
    scenario_name: str,
    *,
    mode: str = "normal",
    delay_us: int = DEFAULT_DELAY_US,
    repeat: int = 1,
    work_root: Path | None = None,
    settle_s: float | None = None,
    ready_timeout_s: float | None = None,
    keep_workdir: bool = False,
) -> RunResult:
    """Execute one adapter/scenario/mode cell and return its classified result."""
    if mode not in ("normal", "inject"):
        raise ValueError(f"unknown mode {mode!r}")
    spec = get_adapter(adapter_id)
    scenario = get_scenario(scenario_name)
    missing = spec.missing_file()
    if missing is not None:
        raise AdapterUnavailable(
            f"adapter {adapter_id!r} is not available (missing {missing}); run experiments/setup_toolchains.sh"
        )
    if mode == "inject":
        if not scenario.race_sensitive:
            raise ValueError(f"scenario {scenario.name!r} is not marked race_sensitive; injection is not applicable")
        if not spec.injection_supported:
            raise InjectionUnavailable(f"adapter {adapter_id!r} does not support injection")

    work_base = Path(work_root) if work_root else DEFAULT_WORK_ROOT
    work_base.mkdir(parents=True, exist_ok=True)
    run_dir = Path(tempfile.mkdtemp(prefix=f"{scenario.name}--{spec.id}--{mode}--", dir=work_base))
    root = run_dir / "watched"
    outside = run_dir / "outside"
    root.mkdir()
    outside.mkdir()
    strace_log = run_dir / "strace.log"
    collector = _Collector()
    proc: subprocess.Popen[str] | None = None
    settle = (
        scenario.settle_s
        if scenario.settle_s is not None
        else (INJECT_SETTLE_S if mode == "inject" else NORMAL_SETTLE_S)
    )
    if settle_s is not None:
        settle = settle_s
    workdir_str = str(run_dir) if keep_workdir else ""

    try:
        env_info = ScenarioEnv(root=root, outside=outside, max_queued_events=read_max_queued_events())
        if scenario.setup is not None:
            scenario.setup(env_info)
        initial_tree = actual_tree(root)

        def pause() -> None:
            if proc is not None and proc.poll() is None:
                _signal_group(proc, signal.SIGSTOP)
                time.sleep(0.05)

        def resume() -> None:
            if proc is not None and proc.poll() is None:
                _signal_group(proc, signal.SIGCONT)

        env_info._pause = pause
        env_info._resume = resume

        cmd, env = _build_command(spec, root, mode, delay_us, strace_log)
        proc = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            stdin=subprocess.DEVNULL,
            env=env,
            cwd=str(run_dir),
            start_new_session=True,
            text=True,
            bufsize=1,
            errors="replace",
        )
        collector.start(proc)
        timeout = ready_timeout_s if ready_timeout_s is not None else (25.0 if mode == "inject" else 15.0)
        ready = _wait_ready(proc, collector, timeout)
        if not ready:
            alive = proc.poll() is None
            _stop_process(proc)
            collector.join()
            error = "timed out waiting for READY" if alive else f"adapter exited before READY (exit={proc.returncode})"
            if mode == "inject" and strace_log.exists():
                tail = strace_log.read_text(errors="replace").strip().splitlines()[-5:]
                if tail and alive:
                    error += f"; strace: {' | '.join(tail)}"
            return _failure_result(
                spec,
                scenario,
                mode,
                repeat,
                "timeout" if alive else "adapter_failed",
                error,
                collector,
                proc.returncode,
                delay_us if mode == "inject" else None,
                settle,
                workdir_str,
            )

        ready_obj = collector.ready or {}
        adapter_version = str(ready_obj.get("version", ""))
        watch_mode = str(ready_obj.get("watch_mode", ready_obj.get("mode", "")))

        scenario.run(env_info)
        time.sleep(settle)
        exited_early = proc.poll() is not None
        final_tree = actual_tree(root)
        _stop_process(proc)
        collector.join()
        returncode = proc.returncode

        events: list[CanonicalEvent] = []
        parse_errors = list(collector.protocol_errors)
        seq_gaps = 0
        prev_seq: int | None = None
        outside_root = 0
        with collector.cond:
            items = list(collector.items)
            adapter_errors = list(collector.adapter_errors)
        for obj in items:
            if obj.get("type") != "event":
                continue
            seq = obj.get("seq")
            if isinstance(seq, int) and not isinstance(seq, bool):
                if prev_seq is not None and seq != prev_seq + 1:
                    seq_gaps += 1
                prev_seq = seq
            try:
                ev = parse_event(obj)
            except ValueError as exc:
                parse_errors.append(str(exc))
                continue
            if ev is None:
                outside_root += 1
                continue
            events.append(ev)

        rep = replay_events(events, initial_tree.keys())
        diff = compare(rep.paths, final_tree)
        verdict = classify(diff, rep.overflow_reported, scenario.expect)
        trace: dict[str, Any] | None = None
        if not diff.matches:
            body = minimal_trace(events, initial_tree.keys(), rep.paths, rep.overflow_reported)
            trace = {
                "adapter": spec.id,
                "library": spec.library,
                "library_version": adapter_version or spec.pinned_library_version,
                "scenario": scenario.name,
                "mode": mode,
                "repeat": repeat,
                "injected_delay_us": delay_us if mode == "inject" else None,
                "overflow_reported": rep.overflow_reported,
                "missed_count": len(diff.missed),
                "missed": list(diff.missed[:80]),
                "phantom_count": len(diff.phantom),
                "phantom": list(diff.phantom[:80]),
                "initial_paths_count": len(initial_tree),
                "actual_paths_count": len(final_tree),
                **body,
            }
            if len(final_tree) <= 500:
                trace["actual_paths"] = dict(sorted(final_tree.items()))
            else:
                trace["actual_paths_note"] = f"{len(final_tree)} paths; first 40 shown"
                trace["actual_paths_sample"] = sorted(final_tree)[:40]

        error = ""
        err_lines = collector.stderr_tail(6)
        if exited_early:
            error = f"adapter exited before scenario completed (exit={returncode})"
        if adapter_errors and not error:
            first = adapter_errors[0]
            error = f"adapter error: {str(first.get('message', first))[:200]}"

        return _make_result(
            spec=spec,
            scenario=scenario,
            mode=mode,
            repeat=repeat,
            verdict_name=verdict.verdict,
            passed=verdict.passed,
            diff=diff,
            rep=rep,
            final_tree=final_tree,
            initial_tree=initial_tree,
            adapter_version=adapter_version,
            watch_mode=watch_mode,
            returncode=returncode,
            exited_early=exited_early,
            delay_us=delay_us,
            settle=settle,
            events=events,
            parse_errors=parse_errors,
            seq_gaps=seq_gaps,
            outside_root=outside_root,
            adapter_errors=adapter_errors,
            err_lines=err_lines,
            error=error,
            trace=trace,
            workdir=workdir_str,
        )
    finally:
        if proc is not None:
            _stop_process(proc)
        collector.join(timeout=1.0)
        if not keep_workdir:
            shutil.rmtree(run_dir, ignore_errors=True)


def _make_result(
    *,
    spec: AdapterSpec,
    scenario: Scenario,
    mode: str,
    repeat: int,
    verdict_name: str,
    passed: bool,
    diff: Any,
    rep: Any,
    final_tree: dict[str, str],
    initial_tree: dict[str, str],
    adapter_version: str,
    watch_mode: str,
    returncode: int | None,
    exited_early: bool,
    delay_us: int,
    settle: float,
    events: list[CanonicalEvent],
    parse_errors: list[str],
    seq_gaps: int,
    outside_root: int,
    adapter_errors: list[dict[str, Any]],
    err_lines: list[str],
    error: str,
    trace: dict[str, Any] | None,
    workdir: str,
) -> RunResult:
    return RunResult(
        adapter=spec.id,
        library=spec.library,
        pinned_library_version=spec.pinned_library_version,
        adapter_version=adapter_version,
        scenario=scenario.name,
        category=scenario.category,
        description=scenario.description,
        expect=scenario.expect,
        mode=mode,
        repeat=repeat,
        status="ok",
        verdict=verdict_name,
        passed=passed,
        tree_match=diff.matches,
        overflow_reported=rep.overflow_reported,
        missed_count=len(diff.missed),
        phantom_count=len(diff.phantom),
        missed=list(diff.missed[:20]),
        phantom=list(diff.phantom[:20]),
        missed_kinds=loss_kinds(diff.missed, final_tree),
        events_total=len(events),
        events_applied=rep.applied,
        events_ignored=rep.ignored + outside_root,
        events_outside_root=outside_root,
        seq_gaps=seq_gaps,
        adapter_errors=len(adapter_errors),
        adapter_error_sample=str(adapter_errors[0])[:300] if adapter_errors else "",
        adapter_exit=returncode,
        exited_early=exited_early,
        injected_delay_us=delay_us if mode == "inject" else None,
        settle_s=settle,
        watch_mode=watch_mode,
        initial_paths_count=len(initial_tree),
        actual_paths_count=len(final_tree),
        parse_errors=parse_errors[:10],
        stderr_tail=err_lines if (not passed or exited_early or error or adapter_errors) else [],
        trace=trace,
        workdir=workdir,
        error=error,
    )


def run_normal_and_injected(
    adapter_id: str,
    scenario_name: str,
    *,
    modes: tuple[str, ...] = ("normal", "inject"),
    repeat: int = 1,
    delay_us: int = DEFAULT_DELAY_US,
    work_root: Path | None = None,
    settle_s: float | None = None,
) -> list[RunResult]:
    """Run a cell in the requested modes; inject is skipped for non-race scenarios."""
    scenario = get_scenario(scenario_name)
    out: list[RunResult] = []
    for mode in modes:
        if mode == "inject" and not scenario.race_sensitive:
            continue
        out.append(
            run_once(
                adapter_id,
                scenario_name,
                mode=mode,
                delay_us=delay_us,
                repeat=repeat,
                work_root=work_root,
                settle_s=settle_s,
            )
        )
    return out


def print_result_line(res: RunResult, stream: Any = None) -> None:
    print(res.short(), file=stream or sys.stdout, flush=True)
