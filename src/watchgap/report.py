"""Deterministic report writers for watchgap matrix and stress runs."""

from __future__ import annotations

import csv
import json
import os
import platform
import shutil
import subprocess
import sys
from collections import defaultdict
from pathlib import Path
from typing import Any, Iterable

from . import __version__
from .adapters import (
    ADAPTER_BY_ID,
    ADAPTER_ORDER,
    CHOKIDAR_VERSION,
    FSNOTIFY_VERSION,
    GO_VERSION,
    NODE_VERSION,
    NOTIFY_VERSION,
    PARCEL_VERSION,
    RUST_VERSION,
    WATCHDOG_VERSION,
)
from .runner import RunResult, read_max_queued_events
from .scenarios import SCENARIOS

MODE_ORDER = {"normal": 0, "inject": 1}


def _os_pretty_name() -> str:
    try:
        for line in Path("/etc/os-release").read_text().splitlines():
            if line.startswith("PRETTY_NAME="):
                return line.split("=", 1)[1].strip().strip('"')
    except OSError:
        pass
    return platform.platform()


def _cmd_first_line(cmd: list[str]) -> str:
    try:
        out = subprocess.run(cmd, capture_output=True, text=True, timeout=10, check=False)
        text = (out.stdout or out.stderr).strip()
        return text.splitlines()[0] if text else ""
    except (OSError, subprocess.SubprocessError):
        return ""


def environment_info() -> dict[str, Any]:
    uname = os.uname()
    return {
        "watchgap": __version__,
        "os": _os_pretty_name(),
        "kernel": uname.release,
        "arch": uname.machine,
        "python": sys.version.split()[0],
        "cpus": os.cpu_count() or 0,
        "strace": _cmd_first_line(["strace", "--version"]),
        "inotify": {
            "max_queued_events": read_max_queued_events(),
            "max_user_watches": _read_sysctl("/proc/sys/fs/inotify/max_user_watches"),
            "max_user_instances": _read_sysctl("/proc/sys/fs/inotify/max_user_instances"),
        },
        "pins": {
            "python_watchdog": WATCHDOG_VERSION,
            "node": NODE_VERSION,
            "chokidar": CHOKIDAR_VERSION,
            "parcel_watcher": PARCEL_VERSION,
            "go": GO_VERSION,
            "fsnotify": FSNOTIFY_VERSION,
            "rust": RUST_VERSION,
            "notify_crate": NOTIFY_VERSION,
        },
    }


def _read_sysctl(path: str) -> int | None:
    try:
        return int(Path(path).read_text().strip())
    except (OSError, ValueError):
        return None


def _adapter_rank(adapter: str) -> int:
    return ADAPTER_ORDER.index(adapter) if adapter in ADAPTER_ORDER else len(ADAPTER_ORDER)


def _scenario_rank(name: str) -> int:
    names = [s.name for s in SCENARIOS]
    return names.index(name) if name in names else len(names)


def sort_results(results: Iterable[RunResult]) -> list[RunResult]:
    return sorted(
        results,
        key=lambda r: (_adapter_rank(r.adapter), _scenario_rank(r.scenario), MODE_ORDER.get(r.mode, 9), r.repeat),
    )


def _row(r: RunResult) -> dict[str, Any]:
    d = r.to_row()
    return d


def write_matrix(out_dir: Path | str, results: Iterable[RunResult], environment: dict[str, Any] | None = None) -> None:
    """Write matrix.json, matrix.csv, summary.md and traces/ into ``out_dir``."""
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    ordered = sort_results(results)
    env = environment or environment_info()

    payload = {
        "schema": 1,
        "environment": env,
        "adapters": {
            a: {
                "library": spec.library,
                "pinned_library_version": spec.pinned_library_version,
                "pinned_toolchain": spec.pinned_toolchain,
                "notes": spec.notes,
            }
            for a, spec in ADAPTER_BY_ID.items()
        },
        "scenarios": {
            s.name: {
                "category": s.category,
                "description": s.description,
                "expect": s.expect,
                "race_sensitive": s.race_sensitive,
                "notes": s.notes,
            }
            for s in SCENARIOS
        },
        "run_count": len(ordered),
        "runs": [_row(r) for r in ordered],
    }
    (out / "matrix.json").write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")

    csv_fields = [
        "adapter",
        "library",
        "adapter_version",
        "pinned_library_version",
        "scenario",
        "category",
        "expect",
        "mode",
        "repeat",
        "status",
        "verdict",
        "passed",
        "tree_match",
        "overflow_reported",
        "missed_count",
        "phantom_count",
        "missed_kinds",
        "events_total",
        "events_applied",
        "seq_gaps",
        "adapter_errors",
        "adapter_exit",
        "exited_early",
        "injected_delay_us",
        "settle_s",
        "watch_mode",
        "initial_paths_count",
        "actual_paths_count",
        "missed",
        "phantom",
        "error",
    ]
    with open(out / "matrix.csv", "w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=csv_fields, extrasaction="ignore")
        writer.writeheader()
        for r in ordered:
            row = _row(r)
            row["missed_kinds"] = json.dumps(row["missed_kinds"], sort_keys=True)
            row["missed"] = "|".join(row["missed"])
            row["phantom"] = "|".join(row["phantom"])
            writer.writerow(row)

    write_traces(out / "traces", ordered)
    (out / "summary.md").write_text(render_summary(ordered, env), encoding="utf-8")


def write_traces(traces_dir: Path, results: list[RunResult]) -> None:
    if traces_dir.exists():
        shutil.rmtree(traces_dir)
    traces_dir.mkdir(parents=True, exist_ok=True)
    for r in results:
        if r.trace is None:
            continue
        name = f"{r.adapter}__{r.scenario}__{r.mode}__r{r.repeat}.json"
        (traces_dir / name).write_text(json.dumps(r.trace, indent=2) + "\n", encoding="utf-8")


def _fmt_verdict(r: RunResult) -> str:
    if r.status != "ok":
        return f"{r.status} ({r.error})"
    if r.passed:
        return r.verdict
    detail = f"missed={r.missed_count}"
    if r.phantom_count:
        detail += f", phantom={r.phantom_count}"
    return f"{r.verdict} ({detail})"


def render_summary(results: list[RunResult], env: dict[str, Any]) -> str:
    lines: list[str] = []
    lines.append("# watchgap matrix summary")
    lines.append("")
    lines.append("Generated by `watchgap.report.write_matrix` / `experiments/run_matrix.py`. Do not hand-edit numbers.")
    lines.append("")
    lines.append(
        f"- Environment: {env.get('os')}, kernel `{env.get('kernel')}` ({env.get('arch')}), "
        f"{env.get('cpus')} CPUs, Python {env.get('python')}, {env.get('strace')}"
    )
    inotify = env.get("inotify", {})
    lines.append(
        f"- inotify limits: max_queued_events={inotify.get('max_queued_events')}, "
        f"max_user_watches={inotify.get('max_user_watches')}, "
        f"max_user_instances={inotify.get('max_user_instances')}"
    )
    pins = env.get("pins", {})
    lines.append(
        "- Pinned: watchdog {python_watchdog}, Node {node}, chokidar {chokidar}, @parcel/watcher {parcel_watcher}, "
        "Go {go}, fsnotify {fsnotify}, rustc {rust}, notify {notify_crate}".format(**pins)
    )
    total = len(results)
    passed = sum(1 for r in results if r.passed)
    lines.append(f"- Runs: {passed}/{total} passed the scenario expectation")
    lines.append("")
    lines.append(
        "Verdicts: `match` = rebuilt tree equals actual tree, no overflow; `match_with_overflow` = tree matches though "
        "an overflow/rescan signal arrived; `detected_loss` = tree differs and the library signalled lost events; "
        "`silent_loss` = tree differs with no signal. The `consistent` scenarios pass only on a tree match; the "
        "`queue_overflow` scenario passes when overflow is signalled (or the tree still matches)."
    )
    lines.append("")

    adapters = sorted({r.adapter for r in results}, key=_adapter_rank)
    lines.append("## Per-adapter pass counts")
    lines.append("")
    lines.append("| Adapter | Library | Version (observed) | Normal | Injected | Normal failures | Injected failures |")
    lines.append("|---|---|---|---|---|---|---|")
    for a in adapters:
        rs = [r for r in results if r.adapter == a]
        normal = [r for r in rs if r.mode == "normal"]
        inject = [r for r in rs if r.mode == "inject"]
        versions = sorted({r.adapter_version for r in rs if r.adapter_version})
        ver = ", ".join(versions) or "?"
        pinned = rs[0].pinned_library_version if rs else ""
        if len(versions) > 1 or any(pinned not in v for v in versions):
            ver += f" (pinned {pinned})"

        def cell(runs: list[RunResult]) -> str:
            if not runs:
                return "n/a"
            ok = sum(1 for r in runs if r.passed)
            return f"{ok}/{len(runs)}"

        def fails(runs: list[RunResult]) -> str:
            bad = [r for r in runs if not r.passed]
            if not bad:
                return "none"
            return ", ".join(f"{r.scenario} ({r.verdict})" for r in bad)

        lib = rs[0].library if rs else ""
        lines.append(f"| `{a}` | {lib} | {ver} | {cell(normal)} | {cell(inject)} | {fails(normal)} | {fails(inject)} |")
    lines.append("")

    lines.append("## Failing cells in normal mode")
    lines.append("")
    bad_normal = [r for r in results if r.mode == "normal" and not r.passed]
    if not bad_normal:
        lines.append("None.")
    else:
        lines.append("| Scenario | Category | Adapter | Verdict | Missed | Phantom | Events emitted |")
        lines.append("|---|---|---|---|---|---|---|")
        for r in bad_normal:
            lines.append(
                f"| `{r.scenario}` | {r.category} | `{r.adapter}` | {r.verdict} | {r.missed_count} | "
                f"{r.phantom_count} | {r.events_total} |"
            )
    lines.append("")

    lines.append("## Injected mode (strace delay_enter on inotify_add_watch)")
    lines.append("")
    inj = [r for r in results if r.mode == "inject"]
    if not inj:
        lines.append("No injected runs in this dataset.")
    else:
        delays = sorted({r.injected_delay_us for r in inj if r.injected_delay_us is not None})
        lines.append(f"Delay per `inotify_add_watch` call: {', '.join(str(d) + ' us' for d in delays)}.")
        lines.append("")
        lines.append("| Adapter | Passed | Failing scenarios (verdict, missed/phantom) |")
        lines.append("|---|---|---|")
        for a in adapters:
            rs = [r for r in inj if r.adapter == a]
            if not rs:
                continue
            ok = sum(1 for r in rs if r.passed)
            bad = [r for r in rs if not r.passed]
            if not bad:
                detail = "none"
            else:
                detail = ", ".join(f"{r.scenario} ({r.verdict}, {r.missed_count}/{r.phantom_count})" for r in bad)
            lines.append(f"| `{a}` | {ok}/{len(rs)} | {detail} |")
    lines.append("")

    lines.append("## Queue overflow scenario")
    lines.append("")
    ov = [r for r in results if r.scenario == "queue_overflow"]
    if not ov:
        lines.append("Not run in this dataset.")
    else:
        lines.append("| Adapter | Overflow signalled | Tree matches | Verdict | Missed | Phantom | Events emitted |")
        lines.append("|---|---|---|---|---|---|---|")
        for r in ov:
            lines.append(
                f"| `{r.adapter}` | {'yes' if r.overflow_reported else 'no'} | {'yes' if r.tree_match else 'no'} | "
                f"{r.verdict} | {r.missed_count} | {r.phantom_count} | {r.events_total} |"
            )
    lines.append("")

    # Sanity signals: wire-level anomalies should be rare and visible.
    anomalies = [r for r in results if r.status != "ok" or r.seq_gaps or r.adapter_errors or r.parse_errors or r.error]
    lines.append("## Protocol and adapter anomalies")
    lines.append("")
    if not anomalies:
        lines.append("None: every run became ready, exited on request, and emitted gap-free sequence numbers.")
    else:
        lines.append(
            "| Adapter | Scenario | Mode | Run # | Status | Seq gaps | Adapter errors | Parse errors | Error |"
        )
        lines.append("|---|---|---|---|---|---|---|---|---|")
        for r in anomalies:
            lines.append(
                f"| `{r.adapter}` | `{r.scenario}` | {r.mode} | {r.repeat} | {r.status} | {r.seq_gaps} | "
                f"{r.adapter_errors} | {len(r.parse_errors)} | {r.error} |"
            )
    lines.append("")
    lines.append(
        "Minimized traces for every cell whose rebuilt tree did not match are in `reports/traces/` "
        "(one JSON file per failing cell)."
    )
    lines.append("")
    return "\n".join(lines)


def write_stress(out_dir: Path | str, results: Iterable[RunResult], environment: dict[str, Any] | None = None) -> None:
    """Write stress.json and stress.md for repeated normal-mode runs."""
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    ordered = sort_results(results)
    env = environment or environment_info()
    payload = {
        "schema": 1,
        "kind": "stress",
        "environment": env,
        "run_count": len(ordered),
        "runs": [_row(r) for r in ordered],
    }
    (out / "stress.json").write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    (out / "stress.md").write_text(render_stress(ordered, env), encoding="utf-8")


def render_stress(results: list[RunResult], env: dict[str, Any]) -> str:
    groups: dict[tuple[str, str], list[RunResult]] = defaultdict(list)
    for r in results:
        groups[(r.adapter, r.scenario)].append(r)
    lines: list[str] = []
    lines.append("# watchgap repeated-run stress summary (normal mode, no injection)")
    lines.append("")
    lines.append("Generated by `watchgap.report.write_stress` / `experiments/run_stress.py`. Do not hand-edit numbers.")
    lines.append("")
    lines.append(
        f"- Environment: {env.get('os')}, kernel `{env.get('kernel')}`, {env.get('cpus')} CPUs, Python {env.get('python')}"
    )
    lines.append(f"- Runs: {len(results)} total across {len(groups)} adapter/scenario cells")
    lines.append("")
    lines.append("| Adapter | Scenario | Runs | Exact match | Loss | Silent loss | Overflow signalled | Failure rate |")
    lines.append("|---|---|---|---|---|---|---|---|")
    for (adapter, scenario), rs in sorted(
        groups.items(), key=lambda kv: (_adapter_rank(kv[0][0]), _scenario_rank(kv[0][1]))
    ):
        n = len(rs)
        exact = sum(1 for r in rs if r.tree_match and not r.overflow_reported)
        loss = sum(1 for r in rs if not r.tree_match)
        silent = sum(1 for r in rs if not r.tree_match and not r.overflow_reported)
        ov = sum(1 for r in rs if r.overflow_reported)
        rate = f"{loss}/{n} ({100.0 * loss / n:.0f}%)" if n else "n/a"
        lines.append(f"| `{adapter}` | `{scenario}` | {n} | {exact} | {loss} | {silent} | {ov} | {rate} |")
    lines.append("")
    lines.append("Failure rate counts runs whose rebuilt tree differed from the actual final tree.")
    lines.append("")
    return "\n".join(lines)
