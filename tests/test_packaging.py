from __future__ import annotations

import json
import re
import tomllib
from pathlib import Path

from watchgap import __version__
from watchgap.adapters import (
    CHOKIDAR_VERSION,
    FSNOTIFY_VERSION,
    GO_VERSION,
    NODE_VERSION,
    NOTIFY_VERSION,
    PARCEL_VERSION,
    PROJECT_ROOT,
    RUST_VERSION,
    WATCHDOG_VERSION,
)

ROOT = Path(__file__).resolve().parents[1]


def test_pyproject_metadata() -> None:
    data = tomllib.loads((ROOT / "pyproject.toml").read_text())
    assert data["project"]["name"] == "watchgap"
    assert data["project"]["version"] == __version__
    assert data["project"]["license"] == "Apache-2.0"
    assert f"watchdog=={WATCHDOG_VERSION}" in data["project"]["dependencies"]
    assert data["project"]["scripts"]["watchgap"] == "watchgap.cli:main"
    license_text = (ROOT / "LICENSE").read_text()
    assert "Apache License" in license_text and "Version 2.0" in license_text


def test_pins_match_setup_script_and_adapter_manifests() -> None:
    setup = (ROOT / "experiments" / "setup_toolchains.sh").read_text()
    for name, value in [
        ("NODE_VERSION", NODE_VERSION),
        ("GO_VERSION", GO_VERSION),
        ("RUST_VERSION", RUST_VERSION),
    ]:
        assert f'{name}="{value}"' in setup
    assert "node-v${NODE_VERSION}-linux-x64" in setup
    assert "delay_enter" not in setup  # injection is applied by watchgap.runner, not setup

    chokidar_pkg = json.loads((ROOT / "adapters" / "node_chokidar" / "package.json").read_text())
    assert chokidar_pkg["dependencies"]["chokidar"] == CHOKIDAR_VERSION
    parcel_pkg = json.loads((ROOT / "adapters" / "node_parcel" / "package.json").read_text())
    assert parcel_pkg["dependencies"]["@parcel/watcher"] == PARCEL_VERSION

    go_mod = (ROOT / "adapters" / "go_fsnotify" / "go.mod").read_text()
    assert f"github.com/fsnotify/fsnotify {FSNOTIFY_VERSION}" in go_mod

    cargo = tomllib.loads((ROOT / "adapters" / "rust_notify" / "Cargo.toml").read_text())
    assert cargo["dependencies"]["notify"] == f"={NOTIFY_VERSION}"
    lock = (ROOT / "adapters" / "rust_notify" / "Cargo.lock").read_text()
    assert f'name = "notify"\nversion = "{NOTIFY_VERSION}"' in lock

    lockfiles = [
        ROOT / "adapters" / "node_chokidar" / "package-lock.json",
        ROOT / "adapters" / "node_parcel" / "package-lock.json",
        ROOT / "adapters" / "rust_notify" / "Cargo.lock",
    ]
    for path in lockfiles:
        assert path.is_file() and path.stat().st_size > 0


def test_adapter_sources_and_required_docs_exist() -> None:
    required = [
        "README.md",
        "AGENTS.md",
        "CHANGELOG.md",
        "docs/methodology.md",
        "reports/findings.md",
        "reports/matrix.json",
        "reports/matrix.csv",
        "reports/summary.md",
        "reports/stress.json",
        "reports/stress.md",
        "adapters/python_watchdog/watchdog_adapter.py",
        "adapters/node_chokidar/adapter.mjs",
        "adapters/node_parcel/adapter.mjs",
        "adapters/go_fsnotify/main.go",
        "adapters/rust_notify/src/main.rs",
        "experiments/setup_toolchains.sh",
        "experiments/run_matrix.py",
        "experiments/run_stress.py",
        ".github/workflows/ci.yml",
    ]
    for rel in required:
        path = ROOT / rel
        assert path.is_file(), f"missing {rel}"
        assert path.stat().st_size > 0, f"empty {rel}"
    assert (ROOT / ".gitignore").read_text().count(".runtime/") == 1
    assert (ROOT / ".python-version").read_text().strip() == "3.12"

    # No downloaded toolchains or node_modules are committed.
    assert not (ROOT / "node_modules").exists()
    assert PROJECT_ROOT == ROOT


def test_checked_in_matrix_is_consistent() -> None:
    matrix = json.loads((ROOT / "reports" / "matrix.json").read_text())
    runs = matrix["runs"]
    assert matrix["run_count"] == len(runs) > 0
    assert matrix["environment"]["pins"]["chokidar"] == CHOKIDAR_VERSION
    adapters = {r["adapter"] for r in runs}
    assert adapters == {"watchdog", "chokidar", "parcel", "fsnotify-naive", "fsnotify-reconcile", "notify"}
    scenarios = {r["scenario"] for r in runs}
    assert len(scenarios) == 24
    for r in runs:
        assert r["status"] == "ok", r
        assert r["seq_gaps"] == 0 and not r["parse_errors"], r
        assert r["verdict"] in ("match", "match_with_overflow", "detected_loss", "silent_loss")
        if r["mode"] == "inject":
            assert r["injected_delay_us"] == 100_000
    csv_text = (ROOT / "reports" / "matrix.csv").read_text().strip().splitlines()
    assert len(csv_text) == len(runs) + 1

    stress = json.loads((ROOT / "reports" / "stress.json").read_text())
    assert stress["kind"] == "stress" and stress["run_count"] == len(stress["runs"]) > 0
    for r in stress["runs"]:
        assert r["mode"] == "normal" and r["status"] == "ok"


def test_findings_references_prior_art_and_limitations() -> None:
    findings = (ROOT / "reports" / "findings.md").read_text().lower()
    for needle in [
        "parcel-bundler/watcher#97",
        "notify-rs/notify#1137",
        "vscode#350854",
        "streamly-fsevents",
        "limitation",
    ]:
        assert needle in findings, f"findings.md should mention {needle}"
    assert not re.search(r"\bguarantee[sd]? new bug", findings)
