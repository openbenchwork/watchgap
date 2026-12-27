# watchgap methodology

## Question and scope

On Linux, recursive watchers built on inotify must add a watch for each new
directory. Events generated between a directory's creation (or move into the
watched tree) and the completion of its `inotify_add_watch` call are not
delivered. Libraries can close this gap by scanning directories after adding
watches, by signalling lost events, or by performing a full rescan. `watchgap`
asks a narrow, testable question for each pinned library on its default Linux
path:

> After a scenario's operations complete and a settle window passes, does the
> final directory tree rebuilt only from the events the library emitted equal
> the actual directory tree on disk, and does the library tell the consumer
> when events may have been lost?

Out of scope: macOS/Windows/BSD, polling backends, Watchman, raw Node
`fs.watch`, kernel bugs, event latency/ordering, file contents/sizes, and
performance benchmarks. The suite runs Linux only and is CPU-only.

## Why a state-tree oracle

The oracle models what an application that keeps a path model from watcher
events would believe. It is deliberately **set-based** so the same oracle can
judge five libraries with different event vocabularies:

- Initial state: paths present when the watcher reports READY (what an initial
  recursive scan gives a consumer before changes start).
- `create` / `modify` on path `p`: add `p` and all missing ancestors.
- `delete` on `p`: remove `p` and every descendant.
- `rename` `p -> q`: remove any existing subtree at `q`, move `p` and its
  descendants to `q`; if `p` was not present in the model, add `q` (and
  ancestors). Libraries that never report renames can emit `delete` + `create`.
- `overflow`: set a flag and count; do not change paths.

After replay, `missed = actual - rebuilt` and `phantom = rebuilt - actual`.

Consequences and known limitations:

- A watcher that misses a `modify` event but reported the path earlier still
  passes; this suite targets missed **paths** (the user-visible "file never
  appears / a deletion is never reported" failure), not modify coalescing.
- Directories are implicit in their descendants. A missed empty directory is
  still caught because the directory path itself is absent from the rebuilt
  set. A missed directory whose only known children were reported through
  another route is not separately flagged.
- Kinds (`file`/`dir`/`symlink`) are recorded by the oracle snapshot for
  reporting missed kinds, but the adapter event `kind` is informational because
  `@parcel/watcher` does not report it.
- Renames in libraries that only emit `delete(old)` + `create(new)` lose
  children if the library also does not emit child events; that is a faithful
  consequence of what a consumer receives, not an oracle artifact.
- A library could pass by emitting a synthetic rescan diff; that is a
  legitimate recovery strategy, not a false pass.

Verdicts (`oracle.classify`):

| Verdict | Rebuilt tree matches actual | Library signalled overflow | Consistent scenario | `queue_overflow` scenario |
|---|---|---|---|---|
| `match` | yes | no | pass | pass |
| `match_with_overflow` | yes | yes | pass | pass |
| `detected_loss` | no | yes | fail | pass (loss was announced) |
| `silent_loss` | no | no | fail | fail (silent loss) |

`queue_overflow` is the one scenario that expects loss; it asks whether the
library surfaces the kernel `IN_Q_OVERFLOW`.

## Adapter protocol

Every adapter is a separate process started once per run:

```
<adapter command> <absolute-watched-root>
```

It writes JSON objects, one per line, to stdout and diagnostics to stderr.

- Ready: `{"type":"ready","adapter":...,"version":<library version>,"watch_mode":..., ...}`
  is emitted only after the recursive watch is active. The orchestrator starts
  scenario operations only after this line.
- Event: `{"type":"event","seq":<int>,"event":"create|modify|delete|rename|overflow","path":"rel/path","dst":"rel/dst","kind":"file|dir","source":"kernel|scan", "t":<ms>}`
  - `path`/`dst` are normalized to root-relative POSIX paths; events outside
    the watched root are ignored.
  - `seq` is per-adapter monotonic; gaps are counted and reported.
  - `overflow` means "the library told the consumer events may have been lost"
    through any documented mechanism (event class, error channel, callback
    error, flag).
- Adapter errors are optional `{"type":"adapter_error","message":...}` records.
- Adapters flush every line synchronously; the runner drains stdout and stderr
  in separate threads. At shutdown the runner sends SIGTERM to the adapter's
  process group and escalates to SIGKILL after 3 s.

### Per-library mapping (pinned versions)

| Adapter | Library | Watch setup | Native → canonical |
|---|---|---|---|
| `watchdog` | watchdog 7.1.1 (Python 3.12) | `InotifyObserver`; `schedule(root, recursive=True)`; READY after `observer.start()` (initial watches installed synchronously) | created→create, modified/attrib→modify, deleted→delete, moved→rename (src, dst), `EventsLostEvent`→overflow; opened/closed ignored |
| `chokidar` | chokidar 6.0.1 (Node 26.15.1) | `chokidar.watch(root, {ignoreInitial: true, persistent: true})`, native backend, default `atomic: true` (100 ms), READY on `ready` | add/addDir→create, change→modify, unlink/unlinkDir→delete, error→stderr + adapter_error; no rename pair |
| `parcel` | @parcel/watcher 2.6.0 (Node 26.15.1) | `subscribe(root, callback)`; READY after the promise resolves | create→create, update→modify, delete→delete; callback error→adapter_error (no overflow mapping observed) |
| `fsnotify-naive` | fsnotify v1.10.1 (Go 1.27.5) | public non-recursive API; initial walk adds all dirs; on `Create` of a dir call `watcher.Add` only; READY after initial adds | Create→create, Write/Chmod→modify, Remove→delete, Rename→delete (IN_MOVED_FROM), `ErrEventOverflow`→overflow |
| `fsnotify-reconcile` | fsnotify v1.10.1 (Go 1.27.5) | same wrapper plus: on dir `Create`, remove stale watches at that path, `watcher.Add`, then walk and emit `create` with `source: "scan"` for existing entries and add watches recursively; on dir `Rename`/`Remove` drop stale watches | same as naive plus synthetic scan creates |
| `notify` | notify 9.0.1 (rustc 1.101.0) | `recommended_watcher` (inotify backend), `watch(root, RecursiveMode::Recursive)`; READY after `watch` returns | Create→create, Remove→delete, Modify(Name(From))→delete, Modify(Name(To))→create, Modify(Name(Both))→rename, other Modify→modify, `Other`+`Flag::Rescan`→overflow, Access ignored |

`fsnotify-naive` is the straightforward user-space recursive wrapper many
applications write; `fsnotify-reconcile` is the watch-then-scan pattern
recommended by inotify(7) and upstream comments. Both are included because
fsnotify's public API is not recursive; reporting only one would hide either
the library constraint or the remedy.

## Scenarios

24 scenarios live in `src/watchgap/scenarios.py`. Each has an optional `setup`
run before the watcher starts (the oracle snapshots that initial tree), and a
sleep-free `run` executed after READY. Categories: `mkdir-p` (3), `move-in`
(4), `rename` (5), `delete-recreate` (4), `atomic-save` (3), `burst` (3),
`modify` (1), `overflow` (1).

`race_sensitive` (13 scenarios) marks operations that create or move
directories while the watcher must add watches: `nested_mkdir_p`,
`mkdir_p_files_each_level`, `mkdir_p_delete_recreate`, `move_in_dir_with_files`,
`move_in_deep_tree`, `move_in_under_new_parent`, `move_within_root_then_write`,
`delete_recreate_dir`, `rapid_nested_burst`, `rename_dir_swap`,
`dir_replaced_by_rename`, `interleaved_create_delete`,
`deep_mkdir_rename_parent`. All scenarios run in normal mode; only
race-sensitive scenarios run under injection.

`queue_overflow` differs by design: the runner SIGSTOPs the watcher process
group, the scenario creates `min(max(1000, max_queued_events // 2 + 500), 30000)`
files in the watched root (two events per file exceeds the kernel queue limit),
then SIGCONTs. With the default 16384 limit that is 8692 files. The scenario
checks whether the library surfaces `IN_Q_OVERFLOW`.

### Settle windows

The adapter is given time to deliver events before SIGTERM:

- normal mode: 0.8 s (`NORMAL_SETTLE_S`)
- injected mode: 1.4 s (`INJECT_SETTLE_S`)
- `queue_overflow`: 6.0 s (scenario override)

These are longer than library-internal buffering: watchdog's move-event grouper
holds unmatched `IN_MOVED_FROM` events for 0.5 s, and chokidar's default atomic
save window is 100 ms. An early version of the runner used 0.45 s and reported
spurious `move_out_dir` losses for watchdog; that was a settle artifact, fixed
before any checked-in reports were generated. `queue_overflow` first used 2.0 s;
on a slower GitHub-hosted runner the watchdog adapter was still draining the
queued events at 2.0 s (7290 of 8192 events + no overflow yet), so the settle
was raised to 6.0 s to let every adapter drain the queue and deliver its
overflow signal before the run ends.

## Deterministic injection with strace

In injected mode the runner wraps the adapter command:

```
strace -f -qq -o <run>/strace.log \
  -e trace=inotify_add_watch \
  -e inject=inotify_add_watch:delay_enter=100000 \
  -- <adapter command> <root>
```

Every `inotify_add_watch` system call (all threads, all processes because of
`-f`) is delayed by 100 ms at syscall entry. Scenario operations finish in a
few milliseconds, so files created or moved into a directory before its watch
is installed are invisible unless the library scans or reconciles itself.
Because the delay is in the kernel syscall path, the same injection works for
CPython, Node.js, Go and Rust without patching any library.

Properties and limits:

- `READY` is only emitted after initial watches are installed, so the 100 ms
  delay on setup calls does not race with the scenario; it only lengthens
  startup.
- Injection widens the race window; it does not freeze the watcher at a
  specific instruction. One hundred milliseconds is three orders of magnitude
  above the scenario operation burst on the test machine, and the matrix is
  checked for zero protocol anomalies. Under extreme CI load the margin is
  smaller, but the same verdicts are expected; `tests/test_live_watchers.py`
  pins them per adapter.
- `strace` requires ptrace permission. It works on the EliteDesk host
  (`kernel.yama.ptrace_scope=1`, strace as parent) and on GitHub-hosted
  Ubuntu runners. In restricted containers without `CAP_SYS_PTRACE`, injected
  runs fail loudly rather than skip.
- The first `strace` version used is recorded in `reports/matrix.json`
  (`environment.strace`).
- **Stress mode** (`experiments/run_stress.py`) is the fallback when injection
  is unavailable or when natural rates are wanted: it repeats normal-mode
  scenarios and reports loss rates. Normal-mode rates depend on machine load
  and scheduling; treat them as observations, not constants.

## Trace minimization

For every matrix cell whose rebuilt tree differs from the actual tree, the
runner stores a trace record (`reports/traces/<adapter>__<scenario>__<mode>__r<repeat>.json`):

- For up to 1200 canonical events, `minimize_events` greedily removes events
  while preserving the replay signature `(rebuilt path set, overflow_reported)`.
  The result is 1-minimal: removing any single remaining event changes the
  signature. Timing and sequence fields are dropped from the stored events.
- For larger streams (notably `queue_overflow` with >8k events), the record is
  a summary (counts by event type, overflow events, first 40 and last 20 wire
  events) rather than a delta-minimized trace.
- Each trace record also stores the missed/phantom paths and the actual final
  tree. Note that a minimized trace contains only events that *were* emitted;
  the bug is visible in the mismatch with `missed`/`actual_paths`.

## Running and reading the evidence

- `experiments/run_matrix.py --out-dir reports` runs 6 adapters × (24 normal +
  13 injected) = 222 cells by default and writes `matrix.json`, `matrix.csv`,
  `summary.md`, and `traces/`.
- `experiments/run_stress.py --out-dir reports` repeats six race-sensitive
  scenarios in normal mode for every adapter and writes `stress.json` /
  `stress.md`.
- Reports omit wall-clock timestamps and durations so reruns on the same
  environment produce identical files; `reports/findings.md` and `README.md`
  summarize them by hand with figures copied from the generated files.
- CI runs offline unit tests and build in one job, and shards live work by
  adapter family. Live jobs install the pinned toolchains, run `pytest -m live`,
  the full matrix for those adapters, and 5-repeat stress mode.

## Threats to validity / honest limits

- **Pinned versions, one platform, one filesystem.** Results describe the
  pinned versions on Linux (ext4/overlayfs/tmpfs paths used by the runner) with
  the default inotify sysctls. Watcher behavior can differ on network
  filesystems, BSD/macOS/Windows, or after upstream fixes.
- **Default options only.** chokidar's default `atomic: true` coalesces rapid
  unlink+add; watchdog's move grouper adds 0.5 s latency; these defaults are
  part of what real users get and are kept.
- **Settle windows bound what counts as a miss.** A library that delivers
  events later than the settle window is recorded as loss; settle windows were
  chosen above documented debounce/delay windows, but a pathological stall
  under extreme load could look like a miss. Injected results do not depend on
  this beyond the reading of already-queued events.
- **Overflow detection depends on library API surface.** For Node-based
  adapters, callback errors and `fs.watch` semantics determine whether overflow
  is observable; no artificial detection is added by the adapter.
- **Not a bug count.** Several failures reproduce known open issues or
  documented limitations. See `reports/findings.md` for the classification and
  prior-art links.
