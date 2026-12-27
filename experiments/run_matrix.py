#!/usr/bin/env python3
"""Run the watchgap adapter x scenario x mode matrix and optionally write reports.

Examples:
    uv run python experiments/run_matrix.py --out-dir reports
    uv run python experiments/run_matrix.py --adapters parcel,notify --scenarios nested_mkdir_p --modes both
    uv run python experiments/run_matrix.py --adapters chokidar --out-dir .runtime/ci-reports/chokidar
"""

from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

from watchgap.adapters import adapter_status, select_adapters
from watchgap.report import write_matrix
from watchgap.runner import DEFAULT_DELAY_US, run_once
from watchgap.scenarios import get_scenario, select_names


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--adapters", action="append", default=None, help="adapter ids / comma list (default: all)")
    p.add_argument("--scenarios", action="append", default=None, help="scenario names / comma list (default: all)")
    p.add_argument(
        "--modes",
        default="normal,inject",
        help="comma list of normal,inject (inject only runs on race_sensitive scenarios)",
    )
    p.add_argument("--repeat", type=int, default=1, help="repeat index count per cell (default 1)")
    p.add_argument(
        "--delay-us", type=int, default=DEFAULT_DELAY_US, help="inotify_add_watch delay_enter in microseconds"
    )
    p.add_argument("--settle", type=float, default=None, help="override post-operation settle seconds")
    p.add_argument("--out-dir", default=None, help="write matrix.json, matrix.csv, summary.md, traces/ here")
    p.add_argument("--work-root", default=None, help="scratch directory root (default .runtime/work)")
    p.add_argument("--fail-on-loss", action="store_true", help="exit 1 if any scenario expectation is not met")
    p.add_argument("--quiet", action="store_true")
    return p.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    adapters_arg = None if not args.adapters or "all" in args.adapters else args.adapters
    adapters = select_adapters(adapters_arg)
    scen_arg = None if not args.scenarios or "all" in args.scenarios else args.scenarios
    scenarios = select_names(scen_arg)
    modes = [m.strip() for m in args.modes.split(",") if m.strip()]
    for m in modes:
        if m not in ("normal", "inject"):
            print(f"error: unknown mode {m!r}", file=sys.stderr)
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
            scenario = get_scenario(scenario_name)
            for mode in modes:
                if mode == "inject" and not scenario.race_sensitive:
                    continue
                for repeat in range(1, args.repeat + 1):
                    res = run_once(
                        adapter_id,
                        scenario_name,
                        mode=mode,
                        delay_us=args.delay_us,
                        repeat=repeat,
                        work_root=work_root,
                        settle_s=args.settle,
                    )
                    results.append(res)
                    if not args.quiet:
                        print(res.short(), flush=True)
    elapsed = time.monotonic() - t0

    if args.out_dir:
        write_matrix(args.out_dir, results)
        if not args.quiet:
            print(f"wrote reports to {args.out_dir}", flush=True)

    ok = [r for r in results if r.status == "ok"]
    anomalies = [r for r in results if r.status != "ok" or r.seq_gaps or r.adapter_errors or r.parse_errors or r.error]
    passed = [r for r in results if r.passed]
    print(
        f"matrix done: adapters={len(adapters)} scenarios={len(scenarios)} runs={len(results)} "
        f"ok={len(ok)} expectation_met={len(passed)} anomalies={len(anomalies)} elapsed={elapsed:.1f}s",
        flush=True,
    )
    for r in anomalies:
        print(f"  anomaly: {r.short()} parse_errors={r.parse_errors[:2]} stderr={r.stderr_tail[-2:]}", flush=True)
    if anomalies:
        return 1
    if args.fail_on_loss and len(passed) != len(results):
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
