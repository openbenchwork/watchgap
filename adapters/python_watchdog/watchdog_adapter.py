#!/usr/bin/env python3
"""watchgap adapter for Python watchdog's Linux inotify observer.

Emits one JSON object per line on stdout:
  {"type":"ready", ...}                          once the recursive watch is active
  {"type":"event","seq":n,"event":"create",...} canonical events (see docs/methodology.md)

Usage: watchdog_adapter.py <watched-root>
"""

from __future__ import annotations

import argparse
import importlib.metadata
import json
import os
import signal
import sys
import threading
import time
from typing import Any

from watchdog.events import FileSystemEvent, FileSystemEventHandler
from watchdog.observers import Observer


class Emitter:
    def __init__(self, root: str) -> None:
        self.root = root
        self.lock = threading.Lock()
        self.seq = 0
        self.start = time.monotonic()
        self.raw_count = 0

    def rel(self, path: str | bytes) -> str:
        if isinstance(path, bytes):
            path = os.fsdecode(path)
        r = os.path.relpath(os.path.abspath(path), self.root)
        if r == ".":
            return ""
        if r.startswith(".." + os.sep) or r == "..":
            return ""
        return r.replace(os.sep, "/")

    def write(self, obj: dict[str, Any]) -> None:
        with self.lock:
            if obj.get("type") == "event":
                self.seq += 1
                obj["seq"] = self.seq
                obj["t"] = round((time.monotonic() - self.start) * 1000.0, 3)
            sys.stdout.write(json.dumps(obj, separators=(",", ":")) + "\n")
            sys.stdout.flush()

    def event(self, name: str, path: str = "", **extra: Any) -> None:
        self.raw_count += 1
        obj: dict[str, Any] = {"type": "event", "event": name, "path": path}
        obj.update(extra)
        self.write(obj)


class Handler(FileSystemEventHandler):
    def __init__(self, emitter: Emitter) -> None:
        super().__init__()
        self.emitter = emitter

    def on_any_event(self, event: FileSystemEvent) -> None:
        et = event.event_type
        is_dir = bool(getattr(event, "is_directory", False))
        extras: dict[str, Any] = {
            "kind": "dir" if is_dir else "file",
            "synthetic": bool(getattr(event, "is_synthetic", False)),
        }
        if et == "created":
            self.emitter.event("create", self.emitter.rel(event.src_path), **extras)
        elif et in ("modified", "attrib"):
            self.emitter.event("modify", self.emitter.rel(event.src_path), **extras)
        elif et == "deleted":
            self.emitter.event("delete", self.emitter.rel(event.src_path), **extras)
        elif et == "moved":
            src = self.emitter.rel(event.src_path)
            dst = self.emitter.rel(getattr(event, "dest_path", ""))
            self.emitter.event("rename", src, dst=dst, **extras)
        elif et == "events_lost":
            self.emitter.event(
                "overflow", self.emitter.rel(event.src_path), kind="dir" if is_dir else "file", source="EventsLostEvent"
            )
        # closed / closed_no_write / opened are not state-changing; ignore them.


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("root")
    args = parser.parse_args()
    root = os.path.realpath(args.root)
    version = importlib.metadata.version("watchdog")
    observer_cls = Observer
    emitter = Emitter(root)
    handler = Handler(emitter)

    observer = observer_cls()
    observer.schedule(handler, root, recursive=True)
    # BaseThread.start() runs on_thread_start() synchronously, which builds the
    # InotifyWatchGroup and adds the initial recursive watches before returning.
    observer.start()

    emitter.write(
        {
            "type": "ready",
            "adapter": "watchdog",
            "version": version,
            "pid": os.getpid(),
            "watch_mode": "recursive",
            "observer": observer_cls.__name__,
            "event_types": ["create", "modify", "delete", "rename", "overflow"],
        }
    )
    print(f"watchgap watchdog adapter {version} watching {root}", file=sys.stderr, flush=True)

    stop = threading.Event()

    def on_signal(signum: int, _frame: Any) -> None:
        stop.set()

    signal.signal(signal.SIGTERM, on_signal)
    signal.signal(signal.SIGINT, on_signal)
    while not stop.wait(0.1):
        pass
    observer.stop()
    observer.join(timeout=5.0)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
