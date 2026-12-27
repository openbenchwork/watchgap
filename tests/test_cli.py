from __future__ import annotations

import json

from watchgap import __version__
from watchgap.cli import build_parser, main


def test_cli_version_and_parser(capsys) -> None:
    parser = build_parser()
    assert parser.prog == "watchgap"
    # argparse's --version raises SystemExit(0); check the version string via an explicit call.
    try:
        parser.parse_args(["--version"])
    except SystemExit as exc:
        assert exc.code == 0
    captured = capsys.readouterr()
    assert __version__ in captured.out


def test_cli_scenarios_json(capsys) -> None:
    assert main(["scenarios", "--json"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert len(data) == 24
    assert {item["name"] for item in data} >= {"nested_mkdir_p", "queue_overflow"}
    overflow = next(item for item in data if item["name"] == "queue_overflow")
    assert overflow["expect"] == "overflow" and overflow["race_sensitive"] is False


def test_cli_list_json(capsys) -> None:
    assert main(["list", "--json"]) == 0
    data = json.loads(capsys.readouterr().out)
    ids = [row["id"] for row in data["adapters"]]
    assert ids == ["watchdog", "chokidar", "parcel", "fsnotify-naive", "fsnotify-reconcile", "notify"]
    for row in data["adapters"]:
        assert set(row) >= {"id", "library", "library_version", "available", "missing"}


def test_cli_run_requires_scenario() -> None:
    assert main(["run", "--adapter", "watchdog"]) == 2


def test_cli_run_rejects_inject_for_non_race_scenario() -> None:
    assert main(["run", "--adapter", "watchdog", "--scenario", "move_in_single_file", "--mode", "inject"]) == 2
