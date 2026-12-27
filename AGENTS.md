# AGENTS.md — watchgap

Guidance for agents and contributors working in this repository.

## What this is

`watchgap` tests Linux recursive file watchers for **missed events**. It drives
real watcher libraries through small, sleep-free filesystem scenarios, rebuilds
the final directory tree from the events each library emits, and compares that
rebuilt tree with the actual tree on disk. `strace` delay injection on
`inotify_add_watch` is used to make watch-setup races deterministic. Read
`docs/methodology.md` before changing the oracle, adapter protocol, or scenarios.

## Layout

- `src/watchgap/` — orchestration package:
  - `events.py` canonical event model + JSONL parsing/normalization
  - `oracle.py` state-tree replay and diff (`StateOracle`, `actual_tree`, `classify`)
  - `scenarios.py` 24 deterministic scenarios (`SCENARIOS`, `Scenario`)
  - `runner.py` subprocess orchestration, READY handshake, SIGSTOP/SIGCONT, strace wrapper
  - `minimize.py` replay-preserving 1-minimal trace reducer
  - `adapters.py` adapter registry + pinned versions
  - `report.py` deterministic `matrix.*`, `summary.md`, `stress.*`, traces
  - `cli.py` `watchgap list|scenarios|run`
- `adapters/` — real adapters (each is a subprocess speaking JSONL):
  `python_watchdog/`, `node_chokidar/`, `node_parcel/`, `go_fsnotify/`, `rust_notify/`.
- `experiments/` — `setup_toolchains.sh` (downloads pinned Node/Go/Rust into ignored `.runtime/`),
  `run_matrix.py`, `run_stress.py`.
- `reports/` — checked-in generated evidence (`matrix.json`, `matrix.csv`, `summary.md`,
  `stress.json`, `stress.md`, `traces/*.json`) plus hand-written `findings.md`.
- `tests/` — offline tests plus `live` tests that start real adapters.

## Commands

```bash
uv sync --extra dev                         # Python environment
bash experiments/setup_toolchains.sh        # one-time: toolchains + adapters into .runtime/ (network)
uv run ruff check .
uv run pytest -q -m "not live"              # fast offline suite
uv run pytest -q -m live                    # real watchers (needs .runtime/ + strace)
uv run watchgap list                        # adapter availability
uv run watchgap run -a watchdog -s nested_mkdir_p --mode both
uv run python experiments/run_matrix.py --out-dir reports   # regenerate matrix evidence
uv run python experiments/run_stress.py --out-dir reports   # regenerate stress evidence
uv build
```

CI (`.github/workflows/ci.yml`) has a `unit` job (ruff, offline pytest, `uv build`)
and a sharded `live` job per adapter family (toolchain setup, live pytest, matrix,
5-repeat stress).

## Invariants and rules

- **Never hand-edit generated files in `reports/`** (`matrix.json`, `matrix.csv`,
  `summary.md`, `stress.json`, `stress.md`, `traces/`). Regenerate with the
  experiment scripts. `reports/findings.md` is hand-written narrative and must
  agree with the generated tables.
- **Pins live in several places and must agree**: `src/watchgap/adapters.py`,
  `experiments/setup_toolchains.sh`, adapter manifests (`package.json`, `go.mod`,
  `Cargo.toml`) and their lockfiles. `tests/test_packaging.py` checks them. Bump
  them together, then rerun matrix + stress and update pinned snapshots in
  `tests/test_live_watchers.py` only if behavior actually changed.
- **Oracle semantics are intentionally set-based** (see `docs/methodology.md`).
  Changing them invalidates checked-in reports and live snapshots. Do not make
  the oracle friendlier to a particular library.
- **Settle windows matter**: `watchdog` holds unmatched `IN_MOVED_FROM` events for
  0.5 s in `InotifyMoveEventGrouper` and `chokidar` has a 100 ms default `atomic`
  window. `NORMAL_SETTLE_S = 0.8` and `INJECT_SETTLE_S = 1.4` in `runner.py` are
  sized above those; do not lower them without checking move-out and rename
  scenarios. `queue_overflow` uses a 6.0 s settle to drain the queue; 2.0 s was
  too short for watchdog to drain 8192 queued events on a slower CI runner.
- **Injection only applies to `race_sensitive` scenarios** and delays every
  `inotify_add_watch` call by `delay_us` (default 100 ms). Never call injections
  "deterministic" without rerunning the matrix; the current evidence is in
  `reports/summary.md` and `reports/findings.md`.
- **Adapters must stay faithful** to each library's public event API. Synthetic
  events produced by an adapter's own scan are marked `"source": "scan"`; kernel
  events are `"source": "kernel"`. Do not patch a library inside its adapter.
  `fsnotify-naive` and `fsnotify-reconcile` are two explicit user-space wrappers
  around the non-recursive fsnotify API.
- **No upstream filing, no services, no secrets, no paid APIs.** Work stays local
  and CPU-only; scratch data lives in `.runtime/work/` and is removed per run.
- **Live tests never skip**: a missing toolchain is a setup error. Offline tests
  run with `-m "not live"`.
- **Honesty about findings**: label known/open issues as reproductions, and
  library-documented behavior as documented. Anything else is a candidate, not
  maintainer-confirmed. Do not claim undocumented novelty without bounded-search
  caveats (see `reports/findings.md` prior-art section).

## Gotchas

- `notify-adapter` has no signal handler: SIGTERM terminates it with exit code
  `-15` (expected; runner tolerates `0, -15, 143`).
- `@parcel/watcher` and `chokidar` versions are read from their
  `node_modules/<pkg>/package.json` (their export maps hide `package.json`).
- `fsnotify-reconcile` removes and re-adds a directory watch on every directory
  `Create` event, because a `Create` can be a replacement of an already-watched
  empty directory at the same path (`dir_replaced_by_rename`). Scans can emit
  duplicate creates; the oracle is set-based and idempotent.
- `watchdog_adapter.py` emits READY only after `observer.start()` returns; in
  watchdog 7.x the initial recursive watches are installed synchronously during
  `on_thread_start()`.
- In injected mode the process tree is `strace -> adapter`; the runner signals
  the whole process group (`start_new_session=True`) so `SIGTERM`/`SIGSTOP`
  reach the tracee as well.
- `tests/test_packaging.py` checks that checked-in `reports/matrix.json` and
  `matrix.csv` agree in row count. After changing scenarios or adapters, always
  regenerate both matrix and stress reports before committing.
- Other projects share this machine; keep runs `nice` when doing large local
  matrix/stress sweeps.
