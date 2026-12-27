#!/usr/bin/env python3
"""Repeated-run stress mode (normal mode, no strace injection).

This measures how often natural timing (without delay injection) reproduces
missed events, as a complement to the deterministic injected matrix.

Examples:
    uv run python experiments/run_stress.py --out-dir reports
    uv run python experiments/run_stress.py --adapters parcel,notify --repeat 10
    uv run python experiments/run_stress.py --adapters chokidar --out-dir .runtime/ci-reports/chokidar
"""

from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

from watchgap.adapters import adapter_status, select_adapters
from watchgap.report import write_stress
from watchgap.runner import run_once
from watchgap.scenarios import get_scenario, select_names

DEFAULT_STRESS_SCENARIOS = [
    "nested_mkdir_p",
    "move_in_dir_with_files",
    "move_within_root_then_write",
    "delete_recreate_dir",
    "rapid_nested_burst",
    "rename_dir_swap",
]


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--adapters", action="append", default=None, help="adapter ids / comma list (default: all)")
    p.add_argument(
        "--scenarios",
        action="append",
        default=None,
        help="scenario names / comma list (default: " + ",".join(DEFAULT_STRESS_SCENARIOS) + ")",
    )
    p.add_argument("--repeat", type=int, default=10, help="number of normal-mode runs per cell (default 10)")
    p.add_argument("--settle", type=float, default=None, help="override post-operation settle seconds")
    p.add_argument("--out-dir", default=None, help="write stress.json and stress.md here")
    p.add_argument("--work-root", default=None, help="scratch directory root (default .runtime/work)")
    p.add_argument("--quiet", action="store_true")
    return p.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    adapters_arg = None if not args.adapters or "all" in args.adapters else args.adapters
    adapters = select_adapters(adapters_arg)
    if args.scenarios:
        scen_arg = None if "all" in args.scenarios else args.scenarios
        scenarios = select_names(scen_arg) if scen_arg is not None else [s for s in select_names(None)]
    else:
        scenarios = select_names(DEFAULT_STRESS_SCENARIOS)
    for name in scenarios:
        if get_scenario(name).expect != "consistent":
            print(f"error: stress mode supports only consistent scenarios, got {name!r}", file=sys.stderr)
            return 2

    unavailable = [row for row in adapter_status() if row["id"] in adapters and not row["available"]]
    if unavailable:
        for row in unavailable:
            print(f"error: adapter {row['id']} unavailable (missing {row['missing']})", file=sys.stderr)
        print("hint: run experiments/setup_toolchains.sh", file=sys.stderr)
        return 3

    work_root = Path(args.work_root) if args.work_root else None
    results = []
    t0 = time.monotonic()
    for adapter_id in adapters:
        for scenario_name in scenarios:
            losses = 0
            for repeat in range(1, args.repeat + 1):
                res = run_once(
                    adapter_id,
                    scenario_name,
                    mode="normal",
                    repeat=repeat,
                    work_root=work_root,
                    settle_s=args.settle,
                )
                results.append(res)
                if not res.passed:
                    losses += 1
                if not args.quiet:
                    mark = "OK  " if res.passed else "LOSS"
                    print(f"{mark} {res.short()}", flush=True)
            if not args.quiet:
                print(f"  -> {adapter_id} {scenario_name}: {losses}/{args.repeat} runs lost paths", flush=True)
    elapsed = time.monotonic() - t0

    if args.out_dir:
        write_stress(args.out_dir, results)
        if not args.quiet:
            print(f"wrote stress reports to {args.out_dir}", flush=True)

    anomalies = [r for r in results if r.status != "ok" or r.seq_gaps or r.adapter_errors or r.parse_errors or r.error]
    losses = sum(1 for r in results if not r.passed)
    print(
        f"stress done: adapters={len(adapters)} scenarios={len(scenarios)} repeat={args.repeat} "
        f"runs={len(results)} losses={losses} anomalies={len(anomalies)} elapsed={elapsed:.1f}s",
        flush=True,
    )
    for r in anomalies:
        print(f"  anomaly: {r.short()} stderr={r.stderr_tail[-2:]}", flush=True)
    return 1 if anomalies else 0


if __name__ == "__main__":
    raise SystemExit(main())
