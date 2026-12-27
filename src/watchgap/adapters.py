"""Registry of real watcher adapters and pinned runtime versions."""

from __future__ import annotations

import importlib.util
import os
import sys
from dataclasses import dataclass, field
from pathlib import Path

# Keep these pins in sync with experiments/setup_toolchains.sh and the adapter
# manifests; tests/test_packaging.py checks that they agree.
NODE_VERSION = "26.15.1"
GO_VERSION = "1.27.5"
RUST_VERSION = "1.101.0"
WATCHDOG_VERSION = "7.1.1"
CHOKIDAR_VERSION = "6.0.1"
PARCEL_VERSION = "2.6.0"
FSNOTIFY_VERSION = "v1.10.1"
NOTIFY_VERSION = "9.0.1"

PROJECT_ROOT = Path(os.environ.get("WATCHGAP_PROJECT_ROOT", Path(__file__).resolve().parents[2]))
RUNTIME_DIR = PROJECT_ROOT / ".runtime"
NODE_BIN = RUNTIME_DIR / "toolchains" / f"node-v{NODE_VERSION}-linux-x64" / "bin" / "node"
ADAPTER_BIN_DIR = RUNTIME_DIR / "bin"
FSNOTIFY_BIN = ADAPTER_BIN_DIR / "fsnotify-adapter"
NOTIFY_BIN = ADAPTER_BIN_DIR / "notify-adapter"


@dataclass(frozen=True)
class AdapterSpec:
    id: str
    library: str
    runtime: str
    pinned_library_version: str
    pinned_toolchain: str
    command: tuple[str, ...]
    env: dict[str, str] = field(default_factory=dict)
    injection_supported: bool = True
    setup_hint: str = "experiments/setup_toolchains.sh"
    notes: str = ""

    def missing_file(self) -> str | None:
        """Return the first required executable/script that is missing."""
        if not self.command:
            return "<empty command>"
        for part in self.command:
            if part.startswith("-"):
                continue
            p = Path(part)
            if p.is_absolute() and not p.exists():
                return str(p)
        if self.id == "watchdog" and importlib.util.find_spec("watchdog") is None:
            return "python package watchdog"
        return None

    def available(self) -> bool:
        return self.missing_file() is None


def _python_adapter_command() -> tuple[str, ...]:
    script = PROJECT_ROOT / "adapters" / "python_watchdog" / "watchdog_adapter.py"
    return (sys.executable, str(script))


ADAPTERS: list[AdapterSpec] = [
    AdapterSpec(
        id="watchdog",
        library="watchdog",
        runtime="python",
        pinned_library_version=WATCHDOG_VERSION,
        pinned_toolchain="CPython 3.12",
        command=_python_adapter_command(),
        notes="Observer(InotifyObserver on Linux), recursive=True, EventsLostEvent mapped to overflow",
    ),
    AdapterSpec(
        id="chokidar",
        library="chokidar",
        runtime="node",
        pinned_library_version=CHOKIDAR_VERSION,
        pinned_toolchain=f"Node.js {NODE_VERSION}",
        command=(str(NODE_BIN), str(PROJECT_ROOT / "adapters" / "node_chokidar" / "adapter.mjs")),
        notes="default native backend, ignoreInitial=true; atomic=true default normalizes rapid unlink+add to change",
    ),
    AdapterSpec(
        id="parcel",
        library="@parcel/watcher",
        runtime="node",
        pinned_library_version=PARCEL_VERSION,
        pinned_toolchain=f"Node.js {NODE_VERSION}",
        command=(str(NODE_BIN), str(PROJECT_ROOT / "adapters" / "node_parcel" / "adapter.mjs")),
        notes="watcher.subscribe(root) native inotify backend",
    ),
    AdapterSpec(
        id="fsnotify-naive",
        library="fsnotify",
        runtime="go",
        pinned_library_version=FSNOTIFY_VERSION,
        pinned_toolchain=f"Go {GO_VERSION}",
        command=(str(FSNOTIFY_BIN),),
        env={"WATCHGAP_FSNOTIFY_MODE": "naive"},
        notes="non-recursive fsnotify API wrapped with the common user-space pattern: Add(dir) on Create, no scan, no stale-watch cleanup",
    ),
    AdapterSpec(
        id="fsnotify-reconcile",
        library="fsnotify",
        runtime="go",
        pinned_library_version=FSNOTIFY_VERSION,
        pinned_toolchain=f"Go {GO_VERSION}",
        command=(str(FSNOTIFY_BIN),),
        env={"WATCHGAP_FSNOTIFY_MODE": "reconcile"},
        notes="non-recursive fsnotify API wrapped with watch-first + directory scan + recursive Add on new dirs, stale-watch cleanup on rename/remove",
    ),
    AdapterSpec(
        id="notify",
        library="notify",
        runtime="rust",
        pinned_library_version=NOTIFY_VERSION,
        pinned_toolchain=f"rustc {RUST_VERSION}",
        command=(str(NOTIFY_BIN),),
        notes="notify::recommended_watcher (inotify on Linux), RecursiveMode::Recursive",
    ),
]

ADAPTER_BY_ID: dict[str, AdapterSpec] = {a.id: a for a in ADAPTERS}
ADAPTER_ORDER: list[str] = [a.id for a in ADAPTERS]


def get_adapter(adapter_id: str) -> AdapterSpec:
    try:
        return ADAPTER_BY_ID[adapter_id]
    except KeyError:
        raise KeyError(f"unknown adapter {adapter_id!r}; known: {', '.join(ADAPTER_ORDER)}") from None


def select_adapters(ids: list[str] | None) -> list[str]:
    """Resolve ``None``/``all``/comma-separated ids to a deduplicated list."""
    if not ids:
        return list(ADAPTER_ORDER)
    out: list[str] = []
    for entry in ids:
        for part in entry.split(","):
            part = part.strip()
            if not part:
                continue
            if part == "all":
                for a in ADAPTER_ORDER:
                    if a not in out:
                        out.append(a)
                continue
            if part not in ADAPTER_BY_ID:
                raise KeyError(f"unknown adapter {part!r}; known: {', '.join(ADAPTER_ORDER)}")
            if part not in out:
                out.append(part)
    return out


def adapter_status() -> list[dict[str, str | bool]]:
    rows = []
    for spec in ADAPTERS:
        missing = spec.missing_file()
        rows.append(
            {
                "id": spec.id,
                "library": spec.library,
                "library_version": spec.pinned_library_version,
                "toolchain": spec.pinned_toolchain,
                "available": missing is None,
                "missing": missing or "",
                "notes": spec.notes,
            }
        )
    return rows
