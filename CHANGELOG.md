# Changelog

All notable changes to `watchgap` are recorded here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and
[Semantic Versioning](https://semver.org/).

## [0.1.0] - 2026-12-27

First public release: a deterministic missed-event test harness for Linux
recursive file watchers, with checked-in evidence for five real libraries.

### Added

- **State-tree oracle** (`watchgap.oracle`): snapshots the initial tree, replays
  canonical `create`/`modify`/`delete`/`rename`/`overflow` events, rebuilds the
  final path set, and reports `missed` and `phantom` paths against the actual
  tree on disk. Four verdicts: `match`, `match_with_overflow`, `detected_loss`,
  `silent_loss`.
- **24 deterministic scenarios** (`watchgap.scenarios`): nested `mkdir -p`,
  move-in trees/files, in-tree and replacement renames, delete/recreate, atomic
  saves, rapid bursts, chmod/touch, and a SIGSTOP/SIGCONT queue-overflow
  scenario. 13 scenarios are marked `race_sensitive` and run under injection.
- **Six adapter configurations over five pinned libraries**:
  - Python `watchdog` 7.1.1 (`InotifyObserver`, recursive)
  - Node `chokidar` 6.0.1 (default native backend)
  - Node `@parcel/watcher` 2.6.0 (`subscribe`, native inotify)
  - Go `fsnotify` v1.10.1 with two explicit user-space recursive wrappers:
    `fsnotify-naive` and `fsnotify-reconcile`
  - Rust `notify` 9.0.1 (`recommended_watcher`, recursive)
  - Toolchains (Node 26.15.1, Go 1.27.5, rustc 1.101.0) are fetched into ignored
    `.runtime/` by `experiments/setup_toolchains.sh` with checksum verification.
- **Deterministic delay injection**: wraps adapters in
  `strace -f -e inject=inotify_add_watch:delay_enter=100000` to widen the
  watch-setup race across all languages without patching libraries.
- **Repeated-run stress mode** (`experiments/run_stress.py`) as a normal-mode,
  no-injection complement to injected runs.
- **Replay-preserving trace minimizer** (`watchgap.minimize`): produces
  1-minimal event traces for mismatching cells and compact summaries for large
  overflow bursts; checked in under `reports/traces/`.
- **Deterministic reports** (`experiments/run_matrix.py`,
  `experiments/run_stress.py`, `watchgap.report`): `reports/matrix.json`,
  `reports/matrix.csv`, `reports/summary.md`, `reports/stress.json`,
  `reports/stress.md`, plus hand-written narrative `reports/findings.md`.
- **CLI**: `watchgap list`, `watchgap scenarios`, and
  `watchgap run --adapter ... --scenario ... --mode normal|inject|both`.
- **Tests**: offline unit/protocol suite with a scripted fake adapter, plus
  live tests starting every real adapter, including deterministic injected-race
  and queue-overflow snapshots.
- **CI** (`.github/workflows/ci.yml`): lint/offline tests/build job plus sharded
  live jobs per adapter family that install pinned toolchains, run live tests,
  the full matrix for those adapters, and 5-repeat stress mode.
- **Docs**: `docs/methodology.md`, `AGENTS.md`, and a prior-art/limitations
  section in `README.md` and `reports/findings.md`.

### Findings (summary)

- Under 100 ms `inotify_add_watch` delay injection, `@parcel/watcher` 2.6.0 and
  `notify` 9.0.1 lose paths silently in every race-sensitive scenario tested;
  `fsnotify-naive` does too. `watchdog` 7.1.1, `chokidar` 6.0.1 and the
  watch-then-scan `fsnotify-reconcile` wrapper rebuild the tree correctly in
  all injected scenarios.
- Queue overflow is surfaced by `watchdog` (`EventsLostEvent`), `fsnotify`
  (`ErrEventOverflow`) and `notify` (`Flag::Rescan`), and is silent in
  `@parcel/watcher` and `chokidar` (via Node/libuv `fs.watch`).
- These mostly reproduce known open issues or documented upstream behavior
  (parcel-bundler/watcher#97, #243, #270, #280; notify-rs/notify#1137;
  microsoft/vscode#350854; libuv#5433); see `reports/findings.md` for the
  classification and candidate items. No new bug is claimed as confirmed.
