# watchgap

Deterministic missed-event tests for Linux recursive file watchers.

`watchgap` drives real file-watching libraries through small, sleep-free
filesystem scenarios, rebuilds the final directory tree from the events each
library emits, and compares that rebuilt tree with the actual tree on disk. It
then wraps the same adapters in `strace` delay injection on `inotify_add_watch`
to make the classic watch-setup race deterministic across CPython, Node.js, Go
and Rust without patching any library.

- Linux only (inotify backends), CPU-only, no network services, no secrets.
- Real pinned libraries: Python `watchdog`, Node `chokidar` and
  `@parcel/watcher`, Go `fsnotify` (with naive and reconciling user-space
  recursive wrappers), and Rust `notify`.
- 24 scenarios, a set-based state-tree oracle, minimized event traces,
  repeated-run stress mode, generated reports and live tests.

## Snapshot (v0.1.0, 2026-12-27)

All numbers below come from the checked-in files under `reports/`, generated
by `experiments/run_matrix.py` and `experiments/run_stress.py`. Generated
files are never hand-edited; rerun the scripts to refresh them.

- Host: Ubuntu 26.04.1 LTS, kernel `7.0.0-48-generic` (x86_64), 14 CPUs,
  Python 3.12.13, `strace -- version 6.19`, inotify limits
  `max_queued_events=16384`, `max_user_watches=65536`, `max_user_instances=128`.
- Pinned versions: watchdog 7.1.1, Node 26.15.1, chokidar 6.0.1,
  @parcel/watcher 2.6.0, Go 1.27.5, fsnotify v1.10.1, rustc 1.101.0, notify 9.0.1.
- Matrix: **222 runs** (6 adapters × 24 normal + 13 injected race scenarios),
  **146/222 met the scenario expectation**, **0 protocol/anomaly runs**
  (every adapter became ready, exited on request, and emitted gap-free
  sequence numbers). Full tables: `reports/summary.md`,
  `reports/matrix.json`, `reports/matrix.csv`; 80 trace records in
  `reports/traces/` (every cell whose rebuilt tree differed, including compact
  summaries for queue-overflow cells).

| Adapter | Library | Normal (24) | Injected (13 race) | `queue_overflow` | What the evidence shows |
|---|---|---|---|---|---|
| `watchdog` | watchdog 7.1.1 | 24/24 | 13/13 | signalled (`detected_loss`) | Reconciles recursive watches; passes both modes. |
| `chokidar` | chokidar 6.0.1 | 23/24 | 13/13 | silent (`silent_loss`) | Passes every injected race; only queue overflow lost events without a signal. |
| `parcel` | @parcel/watcher 2.6.0 | 11/24 | 0/13 | silent (`silent_loss`) | Loses files in new/moved-in directories in every injected race; 11/13 race scenarios also lose in normal mode, and one natural-mode burst lost 1 of 150 files. |
| `fsnotify-naive` | fsnotify v1.10.1 | 11/24 | 0/13 | signalled (`detected_loss`) | Non-recursive public API; the common add-watch-on-Create wrapper loses all 13 race scenarios in both modes. |
| `fsnotify-reconcile` | fsnotify v1.10.1 | 24/24 | 13/13 | signalled (`detected_loss`) | Same library with watch-then-scan-add-recursively wrapper: passes both modes. |
| `notify` | notify 9.0.1 | 14/24 | 0/13 | signalled (`detected_loss`) | Loses files in new directories and moved-in trees in every injected race; surfaces overflow via `Flag::Rescan`. |

Normal mode has no injection; natural outcomes depend on machine load (for
example, in an earlier exploratory run parcel and notify passed a few normal
scenarios that they lost in the final checked-in run). Stress mode repeats six
race scenarios in normal mode (`experiments/run_stress.py`):

- **Stress:** 180 normal-mode runs (6 adapters × 6 race scenarios × 5 repeats):
  **74/180 runs (41%) lost paths**, 0 anomalies.
  - `watchdog`, `chokidar` and `fsnotify-reconcile`: 0/30 losses each.
  - `fsnotify-naive`: 30/30 losses; `parcel`: 20/30; `notify`: 19/30.
  - `move_in_dir_with_files`, `move_within_root_then_write` and
    `rename_dir_swap` lost paths in 5/5 runs for parcel, fsnotify-naive and
    notify. `nested_mkdir_p` lost in 5/5 parcel, 5/5 fsnotify-naive and 1/5
    notify runs (normal-mode rates are load-dependent). Full table:
    `reports/stress.md`.

Key findings are detailed in [`reports/findings.md`](reports/findings.md):

- Under 100 ms `inotify_add_watch` delay injection, every race-sensitive
  scenario produced a silent, unannounced loss for `@parcel/watcher` 2.6.0,
  `notify` 9.0.1, and the naive `fsnotify` recursive wrapper (13/13 each),
  while `watchdog` 7.1.1, `chokidar` 6.0.1 and the watch-then-scan
  `fsnotify-reconcile` wrapper passed 13/13.
- Injected runs are effectively all-or-nothing per adapter: 39/39 passing
  injected cells belong to adapters that reconcile or scan new directories;
  39/39 other injected cells are `silent_loss`.
- Queue overflow separates libraries cleanly: `watchdog` (`EventsLostEvent`),
  `fsnotify` (`ErrEventOverflow`) and `notify` (`Flag::Rescan`) tell the
  consumer, while `@parcel/watcher` and `chokidar` lose the undelivered tail
  silently (500 of 8692 files in our `queue_overflow` scenario).
- Most of these reproduce known open or documented issues rather than new
  discoveries: parcel-bundler/watcher#97, #243, #270, #280; notify-rs/notify#1137;
  microsoft/vscode#350854; libuv#5433; watchdog 7.1.x changelog entries.
  `reports/findings.md` separates known reproductions, documented behavior and
  candidate (not maintainer-confirmed) observations.

## Success, kill criteria and status

The source proposal proposed: at least 90% reproducibility per known race, 4
new confirmed bugs, and 2 upstream regression tests merged; its kill condition
was failure to reproduce the known Parcel and notify races with injection, or
maintainers classifying most findings as documented behavior.

What v0.1.0 establishes and what it does not:

- **Injection works and reproduces the races.** Parcel and notify lost paths in
  13 of 13 injected race scenarios on the pinned versions, and the passing
  adapters passed all 13 in the same runs with zero anomalies. The kill
  condition (injection cannot reproduce the races) did not trigger.
- **No new bugs are claimed as confirmed, and no upstream PRs were filed.**
  This build delivers the harness, fixtures, traces, reports and
  documentation. Most findings map to existing issues or documented behavior;
  the few candidate items in `reports/findings.md` are explicitly marked
  "candidate; not maintainer-confirmed".
- **Upstream adoption has not happened.** The proposal's "4 new confirmed bugs
  and 2 merged upstream tests" targets are not met by v0.1.0; it is a
  reproducible differential test kit that others (or a follow-up effort) can
  use to pursue them.

## Quick start

Requirements: Linux x86_64, Python 3.12, [uv](https://docs.astral.sh/uv/),
`strace`, `curl`, `xz-utils`, and a C compiler for the Rust adapter. The setup
script downloads pinned Node.js, Go and Rust toolchains and adapters into the
git-ignored `.runtime/` directory (about 1.4 GB, network needed once).

```bash
uv sync --extra dev
bash experiments/setup_toolchains.sh

uv run watchgap list
uv run watchgap scenarios
uv run watchgap run --adapter watchdog --scenario nested_mkdir_p --mode both
uv run watchgap run --adapter parcel --scenario move_in_dir_with_files --mode inject --trace

# tests
uv run pytest -q -m "not live"   # fast offline suite (97 tests)
uv run pytest -q -m live         # real adapters, 24 tests (~35 s locally)

# regenerate checked-in reports (takes minutes; sequential by design)
uv run python experiments/run_matrix.py --out-dir reports
uv run python experiments/run_stress.py --out-dir reports
uv build
```

The CLI and wheel are meant to be run from a source checkout (adapters and
experiments live in the repository; `WATCHGAP_PROJECT_ROOT` can point to a
checkout when invoking an installed package).

## CLI

```text
watchgap list [--json]              list adapters, pins and availability
watchgap scenarios [--json]         list the 24 scenarios with race/inject flags
watchgap run --adapter A --scenario S [--mode normal|inject|both]
             [--repeat N] [--delay-us 100000] [--settle S] [--json] [--trace]
```

`watchgap run` exits 0 when every run meets its scenario expectation and 1
otherwise (2 for bad arguments, 3 for unavailable adapters/injection).

## Adapters

| ID | Library (pinned) | Native API used | Overflow surfacing |
|---|---|---|---|
| `watchdog` | watchdog 7.1.1 | `Observer().schedule(root, recursive=True)` (Linux `InotifyObserver`) | `EventsLostEvent` → `overflow` |
| `chokidar` | chokidar 6.0.1 | `chokidar.watch(root, {ignoreInitial: true, persistent: true})`, default `atomic: true` | none observed (Node/libuv) |
| `parcel` | @parcel/watcher 2.6.0 | `watcher.subscribe(root, cb)` | none observed |
| `fsnotify-naive` | fsnotify v1.10.1 | public non-recursive API + user-space `Add(dir)` on Create | `ErrEventOverflow` → `overflow` |
| `fsnotify-reconcile` | fsnotify v1.10.1 | same + watch-then-scan-and-add-recursively on Create, stale-watch cleanup on Rename/Remove | `ErrEventOverflow` → `overflow` |
| `notify` | notify 9.0.1 | `recommended_watcher` (inotify), `watch(root, RecursiveMode::Recursive)` | `Flag::Rescan` → `overflow` |

Adapters are separate processes speaking JSON Lines on stdout: a `ready`
record after the recursive watch is active, then canonical events
(`create`/`modify`/`delete`/`rename`/`overflow`) with root-relative paths and
sequence numbers, plus optional `adapter_error` records. Exact mappings are in
[`docs/methodology.md`](docs/methodology.md). Synthetic events produced by an
adapter's own directory scan are marked `"source": "scan"`.

## Scenarios

Each scenario is a short, sleep-free burst of operations executed after READY;
some set up pre-existing files before the watcher starts. `inject` marks the 13
`race_sensitive` scenarios that also run under `strace` delay injection.

| Scenario | Category | Inject | Operations |
|---|---|---|---|
| `nested_mkdir_p` | mkdir-p | yes | `mkdir -p a/b/c/d`, write `a/b/c/d/deep.txt` |
| `mkdir_p_files_each_level` | mkdir-p | yes | `mkdir -p x/y/z`, write files at each level |
| `mkdir_p_delete_recreate` | delete-recreate | yes | `mkdir -p a/b` + file, `rmtree a`, recreate `a/b` + file |
| `move_in_dir_with_files` | move-in | yes | stage tree outside, rename into root |
| `move_in_deep_tree` | move-in | yes | stage 4-level tree with files and empty dirs, rename into root |
| `move_in_under_new_parent` | move-in | yes | `mkdir vendor`, rename staged `pkg` to `vendor/pkg` |
| `move_in_single_file` | move-in | no | rename one staged file into root |
| `move_within_root_then_write` | rename | yes | rename `a` (with files) to `b`, write `b/new.txt` |
| `move_out_dir` | rename | no | rename `a` (with files) out of the watched root |
| `delete_recreate_file` | delete-recreate | no | unlink `doc.txt`, recreate immediately |
| `delete_recreate_dir` | delete-recreate | yes | `rmtree a`, then `mkdir -p a/b` + file |
| `atomic_save_existing` | atomic-save | no | write `.doc.txt.tmp`, `os.replace` over `doc.txt` |
| `atomic_save_new` | atomic-save | no | write `.fresh.tmp`, `os.replace` to `fresh.txt` |
| `atomic_save_chain` | atomic-save | no | two temp-write + `os.replace` saves in one burst |
| `rapid_file_burst` | burst | no | create 150 files in the watched root |
| `rapid_nested_burst` | burst | yes | create 6 new dirs × 15 files immediately |
| `rapid_same_file_writes` | burst | no | append 200 writes to one file |
| `rename_file_chain` | rename | no | create `f1`, rename `f1→f2→f3` |
| `rename_dir_swap` | rename | yes | rename `a→b`, `c→a`, write `a/new.txt` |
| `dir_replaced_by_rename` | rename | yes | rename staged dir over existing empty watched dir `a` |
| `interleaved_create_delete` | delete-recreate | yes | mkdir `a`, write file, `rmtree a`, mkdir `a`, write file |
| `touch_and_chmod_existing` | modify | no | `utime`, `chmod`, append to existing file |
| `deep_mkdir_rename_parent` | rename | yes | `mkdir -p p/q/r` + file, rename `p→moved`, write inside |
| `queue_overflow` | overflow | no | SIGSTOP watcher, create 8692 files (> queue), SIGCONT; checks overflow signal |

`queue_overflow` computes its file count from
`/proc/sys/fs/inotify/max_queued_events` (`max_queued_events // 2 + 500`, capped
at 30000). With the default 16384 it creates 8692 files while the watcher is
stopped: two events per file exceed the queue and the kernel emits one
`IN_Q_OVERFLOW` and drops the rest.

## Evidence and reports

| File | Contents |
|---|---|
| `reports/matrix.json` | full matrix rows + scenario/adapter metadata + environment and pins |
| `reports/matrix.csv` | same rows in CSV |
| `reports/summary.md` | generated pass counts, failures, injected table, overflow table, anomaly check |
| `reports/traces/*.json` | 80 trace records: 1-minimal replay-preserving traces for mismatching cells, compact summaries for large overflow bursts |
| `reports/stress.json`, `reports/stress.md` | repeated normal-mode runs and per-cell loss rates |
| `reports/findings.md` | hand-written narrative: results by library, prior art, candidates, limitations |

Reports omit timestamps and durations so reruns in the same environment produce
identical bytes. See [`docs/methodology.md`](docs/methodology.md) for the oracle
semantics, injection details, minimizer and threats to validity.

## Prior art and honesty

This is a crowded and active area; watchgap is test infrastructure, not a
claim of priority.

- **Closest prior art:** [composewell/streamly-fsevents PR #38](https://github.com/composewell/streamly-fsevents/pull/38)
  (merged Nov 2026) added a Linux model-based test for one Haskell library,
  including scanning new directories, rename handling, overflow restart and a
  `LinuxModel` test. watchgap generalizes that idea across five libraries in
  four languages with a shared adapter protocol, canonical scenarios, and
  `strace` delay injection; it is not the first model-based watcher test.
- **New directories and moved-in trees:** [parcel-bundler/watcher#97](https://github.com/parcel-bundler/watcher/issues/97)
  (open since 2022, [PR #270](https://github.com/parcel-bundler/watcher/pull/270) open/unmerged),
  [#243](https://github.com/parcel-bundler/watcher/issues/243),
  [microsoft/vscode#350854](https://github.com/microsoft/vscode/issues/350854)
  (closed as duplicate of #227252), and [notify-rs/notify#1137](https://github.com/notify-rs/notify/issues/1137)
  (open; docs clarification PR #1142 referenced).
- **Queue overflow:** [parcel-bundler/watcher#280](https://github.com/parcel-bundler/watcher/issues/280)
  (open; `IN_Q_OVERFLOW` skipped silently), [libuv#5433](https://github.com/libuv/libuv/issues/5433)
  (open; Node `fs.watch` never reports overflow, PR #5434 open),
  [fsnotify#803](https://github.com/fsnotify/fsnotify/issues/803) (errors channel
  must be drained), and watchdog 7.1.x changelog entries for `EventsLostEvent`
  and recursive reconciliation (#654, #1094, #1383, #1440, #354).
- **fsnotify recursion:** v1.10.1 has no public recursive API; its recursive
  code path is gated behind an internal `enableRecurse = false` test-only flag,
  and its comments note it reports directories but not already-existing files
  in newly found directories. The two fsnotify adapters here make the
  user-space design choice explicit.

See `reports/findings.md` for the per-library classification (reproduction /
documented behavior / candidate, with caveats) and the bounded searches behind
it.

## Limitations

- Linux x86_64 only; no macOS, Windows, BSD, polling backends, Watchman or raw
  Node `fs.watch` adapter. `@parcel/watcher` PR #270 and notify docs PR #1142
  were not compiled/tested.
- The oracle compares path sets, not contents, sizes, modify delivery,
  ordering, or timing. Missed `modify` events on known paths are invisible.
- Results are pinned snapshots: watchdog 7.1.1, chokidar 6.0.1,
  @parcel/watcher 2.6.0, fsnotify v1.10.1, notify 9.0.1 on one host/kernel and
  default options. Upstream changes can invalidate verdicts (live tests will
  fail loudly).
- Injected mode widens the race (100 ms per `inotify_add_watch`) rather than
  freezing execution at an instruction; it needs `strace`/ptrace. Normal-mode
  rates vary with machine load and are not deterministic; stress mode samples
  them.
- Settle windows are 0.8 s (normal), 1.4 s (injected) and 6.0 s (overflow), chosen
  above watchdog's 0.5 s move-event grouper and chokidar's 100 ms atomic window.
  The overflow settle was raised from 2.0 s after a GitHub-hosted runner showed
  watchdog still draining queued events at 2.0 s.
- No maintainer confirmation, upstream issues, or PRs were produced by this
  build. Candidate items are explicitly unconfirmed.

## Development

- [`AGENTS.md`](AGENTS.md): contributor/agent rules, commands, invariants, gotchas.
- [`docs/methodology.md`](docs/methodology.md): oracle, protocol, adapter
  mappings, scenarios, injection, minimizer, validity threats.
- [`CHANGELOG.md`](CHANGELOG.md): v0.1.0 entry.
- Tests: 97 offline tests (unit, oracle, scenario invariants, minimizer, report
  writers, CLI, packaging pins, runner protocol via a scripted fake adapter)
  and 24 live tests (4 per adapter: baseline atomic save, burst in watched
  root, injected `nested_mkdir_p` snapshot, queue-overflow snapshot).
- CI: `unit` (ruff, offline pytest, `uv build`) and `live` sharded by adapter
  family (toolchain setup, live pytest, full matrix for that adapter family,
  5-repeat stress), all on `ubuntu-latest`.
- License: Apache-2.0.
