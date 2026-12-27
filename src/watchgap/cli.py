"""Command-line interface for watchgap."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from . import __version__
from .adapters import ADAPTER_ORDER, adapter_status
from .runner import (
    DEFAULT_DELAY_US,
    AdapterUnavailable,
    InjectionUnavailable,
    RunResult,
    run_once,
)
from .scenarios import SCENARIOS, get_scenario


def _cmd_list(args: argparse.Namespace) -> int:
    if args.json:
        print(json.dumps({"adapters": adapter_status()}, indent=2))
        return 0
    print("Adapters (run experiments/setup_toolchains.sh to build the ignored .runtime toolchains):")
    for row in adapter_status():
        state = "available" if row["available"] else f"UNAVAILABLE ({row['missing']})"
        print(f"  {row['id']:<19} {row['library']} {row['library_version']:<8} {state}")
    return 0


def _cmd_scenarios(args: argparse.Namespace) -> int:
    if args.json:
        print(
            json.dumps(
                [
                    {
                        "name": s.name,
                        "category": s.category,
                        "description": s.description,
                        "expect": s.expect,
                        "race_sensitive": s.race_sensitive,
                    }
                    for s in SCENARIOS
                ],
                indent=2,
            )
        )
        return 0
    for s in SCENARIOS:
        flags = []
        if s.race_sensitive:
            flags.append("inject")
        if s.expect != "consistent":
            flags.append(s.expect)
        flag_text = f" [{'/'.join(flags)}]" if flags else ""
        print(f"{s.name:<28} {s.category:<15}{flag_text}  {s.description}")
    return 0


def _split_list(values: list[str] | None) -> list[str]:
    out: list[str] = []
    for v in values or []:
        for part in v.split(","):
            part = part.strip()
            if part and part not in out:
                out.append(part)
    return out


def _cmd_run(args: argparse.Namespace) -> int:
    adapters = _split_list(args.adapter) or ["all"]
    if adapters == ["all"]:
        adapters = list(ADAPTER_ORDER)
    scenarios = _split_list(args.scenario)
    if not scenarios:
        print("error: --scenario is required (see `watchgap scenarios`)", file=sys.stderr)
        return 2
    modes = ["normal", "inject"] if args.mode == "both" else [args.mode]
    results: list[RunResult] = []
    for adapter_id in adapters:
        for scenario_id in scenarios:
            for mode in modes:
                if mode == "inject" and not get_scenario(scenario_id).race_sensitive:
                    if args.mode == "both":
                        continue
                    print(
                        f"error: scenario {scenario_id!r} is not race_sensitive; inject mode is not applicable",
                        file=sys.stderr,
                    )
                    return 2
                try:
                    for repeat in range(1, args.repeat + 1):
                        res = run_once(
                            adapter_id,
                            scenario_id,
                            mode=mode,
                            delay_us=args.delay_us,
                            repeat=repeat,
                            work_root=Path(args.work_root) if args.work_root else None,
                            settle_s=args.settle,
                            keep_workdir=args.keep_workdir,
                        )
                        results.append(res)
                        if not args.json:
                            print(res.short(), flush=True)
                        if args.trace and res.trace is not None:
                            print(json.dumps(res.trace, indent=2), flush=True)
                except (AdapterUnavailable, InjectionUnavailable) as exc:
                    print(f"error: {exc}", file=sys.stderr)
                    return 3
    if args.json:
        print(json.dumps([r.to_row() for r in results], indent=2))
    failed = [r for r in results if not r.passed]
    if args.summary:
        print(
            f"{len(results) - len(failed)}/{len(results)} runs passed; "
            + (
                "failures: " + ", ".join(f"{r.adapter}/{r.scenario}/{r.mode}:{r.verdict}" for r in failed)
                if failed
                else "no failures"
            ),
            file=sys.stderr,
        )
    return 1 if failed else 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="watchgap", description=__doc__)
    parser.add_argument("--version", action="version", version=f"watchgap {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    p_list = sub.add_parser("list", help="list watcher adapters and availability")
    p_list.add_argument("--json", action="store_true")
    p_list.set_defaults(func=_cmd_list)

    p_scen = sub.add_parser("scenarios", help="list the deterministic scenarios")
    p_scen.add_argument("--json", action="store_true")
    p_scen.set_defaults(func=_cmd_scenarios)

    p_run = sub.add_parser("run", help="run one or more adapter/scenario cells")
    p_run.add_argument("--adapter", "-a", action="append", help="adapter id, comma-separated, or 'all' (default: all)")
    p_run.add_argument("--scenario", "-s", action="append", help="scenario name or comma-separated list")
    p_run.add_argument(
        "--mode", choices=["normal", "inject", "both"], default="normal", help="normal, inject (strace delay), or both"
    )
    p_run.add_argument("--repeat", type=int, default=1, help="repeat each cell N times")
    p_run.add_argument(
        "--delay-us", type=int, default=DEFAULT_DELAY_US, help="inotify_add_watch delay in microseconds for inject mode"
    )
    p_run.add_argument("--settle", type=float, default=None, help="override post-operation settle seconds")
    p_run.add_argument("--work-root", default=None, help="directory for scratch watched trees (default: .runtime/work)")
    p_run.add_argument("--keep-workdir", action="store_true", help="keep scratch directories for debugging")
    p_run.add_argument("--json", action="store_true", help="print JSON result rows instead of text lines")
    p_run.add_argument("--trace", action="store_true", help="print minimized trace JSON for cells with a tree mismatch")
    p_run.add_argument("--summary", action="store_true", help="print a one-line summary to stderr")
    p_run.set_defaults(func=_cmd_run)
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    func: Any = args.func
    return int(func(args))


if __name__ == "__main__":
    raise SystemExit(main())
