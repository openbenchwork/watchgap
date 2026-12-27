# watchgap findings — v0.1.0 (2026-12-27)

This is the hand-written narrative for the generated evidence in
`reports/summary.md`, `reports/matrix.json`, `reports/matrix.csv`,
`reports/traces/`, `reports/stress.md` and `reports/stress.json`. Generated
numbers are not edited here; if the scripts are rerun, re-check this file.

## Scope and what was actually run

- **Matrix:** 6 adapter configurations over 5 libraries × (24 normal-mode
  scenarios + 13 race-sensitive scenarios under `strace` delay injection) =
  **222 runs**. All 222 runs reached READY, exited on request and had gap-free
  sequence numbers (0 anomalies).
  - Host: Ubuntu 26.04.1 LTS, kernel `7.0.0-48-generic` x86_64, 14 CPUs, Python
    3.12.13, `strace -- version 6.19`, inotify `max_queued_events=16384`.
  - Pins: watchdog 7.1.1, Node 26.15.1, chokidar 6.0.1, @parcel/watcher 2.6.0,
    Go 1.27.5, fsnotify v1.10.1, rustc 1.101.0, notify 9.0.1.
  - Injected mode: `strace -f -e inject=inotify_add_watch:delay_enter=100000`
    (100 ms delay per watch addition), 78 runs (6 adapters × 13 scenarios).
  - `queue_overflow`: SIGSTOP watcher, create 8692 files (2 events per file
    exceeds the 16384 queue), SIGCONT.
- **Stress:** `experiments/run_stress.py --repeat 5` ran 6 race-sensitive
  scenarios × 5 repeats × 6 adapters = 180 normal-mode (no injection) runs.
  Result: **74/180 runs (41%) lost paths**, 0 anomalies.
  - `watchdog`, `chokidar` and `fsnotify-reconcile`: 0/30 losses each.
  - `fsnotify-naive`: 30/30 losses (all 6 scenarios 5/5).
  - `parcel`: 20/30 losses — `nested_mkdir_p` 5/5,
    `move_in_dir_with_files` 5/5, `move_within_root_then_write` 5/5,
    `rename_dir_swap` 5/5, `rapid_nested_burst` 3/5, `delete_recreate_dir` 2/5.
  - `notify`: 19/30 losses — `move_in_dir_with_files` 5/5,
    `move_within_root_then_write` 5/5, `rename_dir_swap` 5/5,
    `rapid_nested_burst` 2/5, `nested_mkdir_p` 1/5, `delete_recreate_dir` 1/5.
  - Natural-mode rates are much lower than the 100%-loss injected matrix for
    some cells (e.g. notify `nested_mkdir_p` 1/5, `delete_recreate_dir` 1/5;
    parcel `rapid_nested_burst` 3/5), which is why injection is used for the
    deterministic matrix. The stress runs happened on a busy shared host; full
    table in `reports/stress.md`.
- **Not run:** macOS/Windows/BSD, Watchman, raw Node `fs.watch`, polling
  backends, Parcel PR #270 branch, notify docs PR #1142 branch, other inotify
  sysctls, and any upstream issue/PR filing. No maintainers were contacted.

## Headline results

Checked-in matrix: **146/222 runs met the scenario expectation** (6 adapters ×
24 normal + 13 injected race scenarios), 0 protocol/anomaly runs, 80 trace
records in `reports/traces/`.

| Adapter | Library | Normal pass | Injected pass (13) | `queue_overflow` | Trace records |
|---|---|---|---|---|---|
| `watchdog` | watchdog 7.1.1 | 24/24 | 13/13 | `detected_loss` (signalled) | 1 |
| `chokidar` | chokidar 6.0.1 | 23/24 | 13/13 | `silent_loss` | 1 |
| `parcel` | @parcel/watcher 2.6.0 | 11/24 | 0/13 | `silent_loss` | 26 |
| `fsnotify-naive` | fsnotify v1.10.1 | 11/24 | 0/13 | `detected_loss` (signalled) | 27 |
| `fsnotify-reconcile` | fsnotify v1.10.1 | 24/24 | 13/13 | `detected_loss` (signalled) | 1 |
| `notify` | notify 9.0.1 | 14/24 | 0/13 | `detected_loss` (signalled) | 24 |

"Normal pass" counts the `queue_overflow` scenario as passing when the library
signalled overflow (watchdog, both fsnotify wrappers, notify) and failing when
it did not (chokidar, parcel). Trace records exist for every cell whose rebuilt
tree differed, including the `detected_loss` overflow cells that still pass the
scenario expectation (summary records, not minimized event lists). Details and
exact missed/phantom counts per cell are in `reports/summary.md`.

Nine scenarios pass for all six adapters in normal mode: `move_in_single_file`,
`move_out_dir`, `delete_recreate_file`, `atomic_save_existing`,
`atomic_save_new`, `atomic_save_chain`, `rapid_same_file_writes`,
`rename_file_chain`, `touch_and_chmod_existing`. `rapid_file_burst` failed only
for parcel in the checked-in run (1 of 150 files lost, 149 events), a
natural-mode variation under load; the differentiation otherwise comes from
the 13 directory/move/delete-recreate race scenarios and `queue_overflow`.

## Findings by library

### @parcel/watcher 2.6.0 (Node 26.15.1)

- **Normal:** 11/24. Fails 11 of 13 race scenarios, `queue_overflow`, and (in
  this checked-in run) `rapid_file_burst`, where 1 of 150 files in the already
  watched root was missed (149 events emitted: `burst-002.txt` missing).
  Natural-mode outcomes are load-sensitive: this run passed
  `mkdir_p_delete_recreate` and `interleaved_create_delete`, while an earlier
  exploratory run passed `rapid_nested_burst` and `interleaved_create_delete`
  and failed `mkdir_p_delete_recreate`.
- **Injected:** 0/13, every failure a `silent_loss` with no overflow signal.
  Examples (missed paths): `nested_mkdir_p` 4/5 (`a/b`, `a/b/c`, `a/b/c/d`,
  `a/b/c/d/deep.txt` missing; only `a` reported); `move_in_dir_with_files`
  5/9; `move_in_deep_tree` 9/11; `rapid_nested_burst` 90/96;
  `delete_recreate_dir` 2; `rename_dir_swap` 2 missed + 1 phantom. The
  minimized traces show events only for the top directory or partial
  create/modify sets, e.g. `traces/parcel__nested_mkdir_p__inject__r1.json`.
- **Mechanism:** consistent with the long-standing inotify backend gap: a new
  or moved-in directory gets a single `inotify_add_watch` and no scan of entries
  already present. Moving a staged tree in yields one `create` event for its
  root; files and subdirectories inside never appear. Renaming directories
  inside the tree leaves the event stream with old/new path mixtures and
  self-contradictory phantom paths (e.g. child events under a directory already
  reported deleted).
- **Overflow:** `queue_overflow` emitted 8192 create events, no error and no
  overflow event; 500 of 8692 files were silently missed (`silent_loss`).
  The callback did not receive an error.
- **Prior art / classification:** known open issues, not new:
  [parcel-bundler/watcher#97](https://github.com/parcel-bundler/watcher/issues/97)
  (`mkdir -p` / nested dirs, open since 2022; fix
  [PR #270](https://github.com/parcel-bundler/watcher/pull/270) open, unmerged
  as of 27 Dec 2026),
  [#243](https://github.com/parcel-bundler/watcher/issues/243) (file created
  right after `mkdir` missed), [microsoft/vscode#350854](https://github.com/microsoft/vscode/issues/350854)
  (closed as duplicate of #227252; tracks #97; moved-in folder lost 5/5),
  and [#280](https://github.com/parcel-bundler/watcher/issues/280) (open;
  `IN_Q_OVERFLOW` skipped silently, version 2.6.0). PR #270 was not built or
  tested here; its description says it watches nested subdirectories but does
  not emit events for entries that already existed before the watch.

### notify 9.0.1 (rustc 1.101.0)

- **Normal:** 14/24. Fails 10 of the 13 race-sensitive scenarios in this
  checked-in matrix run: `move_in_dir_with_files`, `move_in_deep_tree`,
  `move_in_under_new_parent`, `move_within_root_then_write`,
  `delete_recreate_dir`, `rapid_nested_burst`, `rename_dir_swap`,
  `dir_replaced_by_rename`, `deep_mkdir_rename_parent` and
  `interleaved_create_delete`. It passes the three `mkdir -p` variants in
  normal mode. Normal-mode results are load-sensitive; see the stress section.
- **Injected:** 0/13, all `silent_loss`.
  - `nested_mkdir_p`: only `a/b/c/d/deep.txt` missed; directories were
    reported (matches the pattern in notify issue #1137). Minimized trace
    `traces/notify__nested_mkdir_p__inject__r1.json` has a single event
    (`create a/b/c/d`).
  - `mkdir_p_files_each_level` misses 3 files; `mkdir_p_delete_recreate`
    misses 1; `rapid_nested_burst` misses 90/96 (all files inside the six new
    dirs).
  - Moved-in trees lose their contents: `move_in_dir_with_files` 5 missed,
    `move_in_deep_tree` 9 missed, `move_in_under_new_parent` 2 missed. Only the
    top directory/parent-level events are emitted. This is the behavior
    discussed in [notify#124](https://github.com/notify-rs/notify/issues/124),
    [#976](https://github.com/notify-rs/notify/pull/976) and
    [#1047](https://github.com/notify-rs/notify/pull/1047) (descendants
    reported on creation, files in moved-in trees not reported by design to
    avoid flooding); the `Watcher::watch` documentation's promise of events
    for all files is the docs half of #1137, with docs PR #1142 referenced.
  - **Stale paths after an in-tree directory rename:** the most interesting
    non-mkdir failure. After `rename(a, b)` and writing `b/new.txt`, notify
    emits `delete a`, `create b`, … and then events for `a/new.txt` (old
    prefix) instead of `b/new.txt`. `move_within_root_then_write` loses 4
    paths and creates 2 phantom paths; `rename_dir_swap` loses 3 and creates 2
    phantoms; `deep_mkdir_rename_parent` loses 4. The minimized trace
    `traces/notify__move_within_root_then_write__inject__r1.json` shows
    `delete a`, `create b`, `create a/new.txt`. The inotify source contains a
    TODO to update the path prefix after `MOVE_SELF`, and notify's own backend
    table documents "Old object, old paths" for inotify renames; this is
    documented/known-code behavior, not a new confirmed bug (see candidates).
  - `interleaved_create_delete`: `silent_loss` in injected mode and in the
    checked-in normal run (1 missed: `a/g.txt`), while it passed in an earlier
    normal-mode run. A manual run emitted `create a`, `delete a/f.txt`,
    `delete a`, `create a`, `modify a/g.txt` (no `create a/g.txt`; the oracle
    treats `modify` of an unknown path as existence). This ordering-dependent
    behavior is a candidate observation only.
- **Overflow:** signalled via `EventKind::Other` + `Flag::Rescan`; 8193 events
  (4096 creates, 4095 modifies, 1 overflow), 4596 of 8692 files missed,
  `detected_loss`. Documented `Flag::Rescan` semantics.
- **Process exit:** notify-adapter exits with `-15` on SIGTERM (no handler);
  treated as normal shutdown by the runner.
- **Prior art / classification:** known open issue
  [notify-rs/notify#1137](https://github.com/notify-rs/notify/issues/1137)
  (opened 11 Dec 2026 against 9.0.0; author reports `dir/file` missed in 42/50
  normal runs; an author comment on 19 Dec 2026 says still 47/50 with PR #1133
  and points to docs PR #1142). Our injected runs reproduce the loss
  deterministically; classification: known open issue plus documented
  moved-in-tree/rename limitations.

### fsnotify v1.10.1 (Go 1.27.5): naive vs reconcile wrapper

fsnotify's public API is not recursive (documented in `fsnotify.go`; a
recursive code path exists behind an unexported `enableRecurse = false` flag
"only enabled in tests"). The two adapters are user-space recursive wrappers,
not library code:

- **`fsnotify-naive`** (initial walk + `watcher.Add(dir)` on directory Create,
  no scan, no stale-watch cleanup): 11/24 normal, 0/13 injected — every
  race-sensitive scenario is a `silent_loss` in both modes (e.g.
  `nested_mkdir_p` 4 missed, `move_in_deep_tree` 9 missed,
  `rapid_nested_burst` 90 missed). Queue overflow is signalled
  (`ErrEventOverflow` → `detected_loss`, 500 missed of 8692, 16385 events).
- **`fsnotify-reconcile`** (on directory Create: drop stale watch at that path,
  `watcher.Add`, walk and emit `create` for existing entries marked
  `source: scan`, add watches recursively; on directory Rename/Remove drop
  stale watches): 24/24 normal and 13/13 injected, with the same overflow
  signal as naive. The forced re-add/scan on every directory Create is what
  makes `dir_replaced_by_rename` pass as well (an empty watched directory is
  replaced by rename at the same path; the parent emits a Create for the path
  without a preceding Remove for the old inode).
- **Classification:** this contrast is the actionable result: the injected
  failures are a property of the naive wrapper design, not evidence of an
  fsnotify bug. Upstream's gated test code comments also acknowledge that
  recursive watching reports newly discovered directories but not
  already-existing files. Operational caveat from
  [fsnotify#803](https://github.com/fsnotify/fsnotify/issues/803): consumers
  must drain `watcher.Errors` or delivery stops at the first error; our
  adapters drain both channels. Not a new bug report.

### chokidar 6.0.1 (Node 26.15.1)

- **Normal:** 23/24 (only `queue_overflow` fails). **Injected:** 13/13 match,
  including all `mkdir -p`, moved-in tree, rename and replacement scenarios;
  `chokidar` 6's reconciliation/buffered handling is robust under the 100 ms
  watch delay in this suite. Default `atomic: true` (100 ms) coalesces rapid
  unlink+add saves as intended, and the atomic-save scenarios still converge
  to the right tree. All trace-producing cells for chokidar: only
  `traces/chokidar__queue_overflow__normal__r1.json`.
- **Overflow:** `queue_overflow` produced 8192 create events, no `error` event
  and no rescan; 500 of 8692 files were silently missed (`silent_loss`).
  This matches the open libuv issue
  [libuv#5433](https://github.com/libuv/libuv/issues/5433) ("linux: inotify
  queue overflow (IN_Q_OVERFLOW) is never reported to uv_fs_event callbacks",
  PR #5434 open), which explicitly names chokidar/Node `fs.watch` on Linux:
  `uv__inotify_read` drops the overflow record because its watch descriptor is
  -1. On Windows Node passes a nameless callback and chokidar rescans; on Linux
  it cannot.
- **Prior art / classification:** overflow silence is a known upstream libuv
  limitation surfaced through chokidar, not a new chokidar-specific bug. The
  bounded search did not find a chokidar issue documenting Linux queue overflow
  itself; chokidar's README covers `ENOSPC` watch limits and recommends
  polling on unusual filesystems, and its v6 rewrite (Oct 2026) added the
  reconciliation machinery that passes the race scenarios here.

### watchdog 7.1.1 (CPython 3.12.13)

- **Normal:** 24/24. **Injected:** 13/13. No failures in the suite, including
  moved-in trees, directory replacement, swaps, bursts and queue overflow.
- **Overflow:** `EventsLostEvent` delivered (`detected_loss`), 8192 events +
  overflow, 4596 of 8692 files missed, watches reconciled afterwards.
- **Methodology note:** watchdog's `InotifyMoveEventGrouper` holds unmatched
  `IN_MOVED_FROM` events for 0.5 s. Our first exploratory runs used a 0.45 s
  settle and reported spurious `move_out_dir` losses; after raising the settle
  window to 0.8 s (normal) / 1.4 s (injected) watchdog passes. That was a
  harness artifact, fixed before generating any checked-in report.
- **Prior art / classification:** expected from documented recent work in the
  watchdog 7.1.0/7.1.1 changelog: reconcile recursively watched directories
  renamed before their source watch was registered (#1383), reconcile after
  queue overflow (#654), watch directories moved in from outside (#1094),
  stop watching moved-out dirs and emit synthetic deletions (#354), and
  report lost events with `EventsLostEvent` (#1440, 7.1.1). Nothing new is
  claimed.

## Cross-library observations

1. **The race is in the inotify contract; the fix is in each consumer.**
   Under identical 100 ms watch-addition delay, 3 configurations pass all 13
   race scenarios and 3 lose paths in all 13. Passing configurations scan or
   reconcile directories after installing watches (watchdog, chokidar 6,
   fsnotify-reconcile); losing ones rely on the watch being installed before
   later events (parcel, notify, fsnotify-naive).
2. **Moved-in trees are the worst case.** `move_in_deep_tree` loses 9 of 11
   paths for parcel, notify and fsnotify-naive under injection; the top
   directory and some first-level entries are reported, deeper entries are not.
3. **Renames expose a second fault line.** Even beyond missing new-dir files,
   events after an in-tree directory rename can carry stale paths (notify) or
   leave old subtrees in the rebuilt view (parcel, fsnotify-naive), producing
   phantom paths that do not exist on disk.
4. **New-directory handling and overflow handling are independent.**
   Chokidar 6 passes every injected new-directory race but is silent on
   overflow; notify surfaces overflow (`Flag::Rescan`) but loses files in new
   directories. watchdog and fsnotify-reconcile do both; parcel does neither;
   fsnotify-naive surfaces overflow but lacks a reconciling wrapper.
5. **Injection made behavior deterministic in this snapshot.** Normal mode was
   variable (parcel lost 1 of 150 files in `rapid_file_burst` while passing
   `mkdir_p_delete_recreate`, and notify lost
   `interleaved_create_delete` while passing the `mkdir -p` scenarios; an
   earlier run differed), whereas injection yielded 39/39 matches for the three
   reconciling configurations and 39/39 silent losses for the other three.
   Stress mode samples the natural rates (see above).

## Closest prior art and search caveats

The closest prior work found is
[composewell/streamly-fsevents PR #38](https://github.com/composewell/streamly-fsevents/pull/38)
(merged 8 Nov 2026): a Linux model-based test suite for one Haskell library
that scans new/moved directories, keeps watches across renames, handles queue
overflow (restart and rescan), and adds a `LinuxModel` test. watchgap is not the
first model-based watcher test; it differs by putting five libraries from four
languages behind one adapter protocol, comparing the rebuilt tree to the actual
tree with a shared oracle, and using `strace` syscall-delay injection to make
the watch-setup race deterministic across languages. The bounded prior-art
search (27 Dec 2026) consisted of web searches and fetching the cited issue/PR
pages plus the installed packages' sources, READMEs and changelogs; it was not
an exhaustive issue-tracker audit, so "not found" does not mean "does not
exist". No maintainer was contacted.

## Classification: reproductions, documented behavior, candidates

| Observation | Where seen | Prior art (bounded search, 27 Dec 2026) | Classification |
|---|---|---|---|
| Files in newly created nested dirs missed | parcel, notify, fsnotify-naive (injected and often normal) | parcel#97, #243, PR #270, vscode#350854; notify#1137 | Known open issues (reproduction) |
| Moved-in tree contents not reported | parcel (all), notify (all), fsnotify-naive | parcel#97 discussion; notify#124, #976, #1047, #1137/#1142 | Known issue / disputed expected behavior; docs ambiguity tracked in #1137/#1142 |
| Events after in-tree dir rename use old path prefix / mismatched paths | notify | notify docs backend table "Old object, old paths", issue #165, source TODO | Documented/known-code limitation; explicit candidate if the stale-prefix tail is undescribed — **candidate; not maintainer-confirmed** |
| `interleaved_create_delete` ordering-dependent loss | notify (injected always; normal mode variable) | Not matched to a specific existing issue in bounded search | **Candidate; not maintainer-confirmed** |
| Queue overflow silently dropped | parcel, chokidar | parcel#280 (open); libuv#5433 / PR #5434 (open, names chokidar) | Known open upstream issues (reproduction) |
| Queue overflow surfaced | watchdog, notify, fsnotify | watchdog 7.1.x changelog #1440; notify `Flag::Rescan`; fsnotify#803 caveat | Documented behavior |
| Empty watched dir replaced by rename loses new child | parcel, notify, fsnotify-naive | Within the parcel#97/#243 and notify#1137 families | Known issue family; not separately confirmed |
| Naive recursive fsnotify wrapper loses races, reconciling wrapper passes | fsnotify-naive vs fsnotify-reconcile | fsnotify public API is non-recursive; internal gated recursive path | User-space pattern result, not a library bug |

**No new bug is claimed as confirmed, and no upstream issues or PRs were
filed.** The candidate rows above are observations worth a maintainer look,
not verified novelty claims: a bounded web search cannot prove absence of
prior reports, and the notify stale-path behavior is close to documented
inotify rename semantics. The main contribution of v0.1.0 is the shared
oracle, scenarios, injection mechanism and cross-library evidence, not a claim
of undocumented novelty.

## Why the proposal's success targets are not claimed

The source proposal set success at ≥90% reproducibility per known race, 4 new
confirmed bugs and 2 upstream regression tests merged, with a kill condition if
injection could not reproduce the Parcel and notify races or if maintainers
classified most findings as documented behavior. In this build:

- Injection reproduced missed events for Parcel and notify in 13/13 race
  scenarios each; the kill condition on injection did not trigger.
- Most findings are known issues or documented behavior, and no upstream
  contact/filing was in scope, so "4 new confirmed bugs" and "2 merged upstream
  tests" are not met. The 24 scenarios, oracle, six adapter configurations,
  minimized traces and stress mode are the reusable artifacts.

## Reproduce

```bash
uv sync --extra dev
bash experiments/setup_toolchains.sh
uv run python experiments/run_matrix.py --out-dir reports   # 222 runs, ~4–5 min locally
uv run python experiments/run_stress.py --repeat 5 --out-dir reports
uv run pytest -q -m "not live"
uv run pytest -q -m live
```

## Limitations

See `docs/methodology.md` for the full list and `README.md` for the summary.
In particular: Linux x86_64 only; path-set oracle (ignores content, modify
delivery, ordering and timing); default options only; pinned-version snapshot;
injection widens the race with ptrace rather than freezing it; settle windows
must exceed library-internal debounce (watchdog 0.5 s move grouper, chokidar
100 ms atomic window); Watchman and raw Node `fs.watch` adapters were not
built; no maintainer confirmation or upstream filing.
