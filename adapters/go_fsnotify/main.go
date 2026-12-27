// watchgap adapter for github.com/fsnotify/fsnotify (Linux inotify backend).
//
// fsnotify's public API is not recursive, so this adapter implements the two
// user-space recursive patterns users actually write:
//
//   naive (default): on Create/Rename, call watcher.Add on the new directory
//     and rely on kernel events. No scan, no stale-watch cleanup.
//   reconcile (WATCHGAP_FSNOTIFY_MODE=reconcile): on directory Create, drop
//     stale watches, add a watch, then walk the directory to emit creates for
//     entries that appeared before the watch and to add watches recursively.
//     On directory Rename/Remove, drop stale watches first.
//
// Usage: fsnotify-adapter <watched-root>
package main

import (
	"encoding/json"
	"errors"
	"fmt"
	"io/fs"
	"os"
	"os/signal"
	"path/filepath"
	"runtime/debug"
	"strings"
	"sync"
	"syscall"
	"time"

	"github.com/fsnotify/fsnotify"
)

type output struct {
	Type       string   `json:"type"`
	Seq        int64    `json:"seq,omitempty"`
	Event      string   `json:"event,omitempty"`
	Path       string   `json:"path,omitempty"`
	Dst        string   `json:"dst,omitempty"`
	Kind       string   `json:"kind,omitempty"`
	Source     string   `json:"source,omitempty"`
	T          float64  `json:"t,omitempty"`
	Adapter    string   `json:"adapter,omitempty"`
	Version    string   `json:"version,omitempty"`
	Mode       string   `json:"mode,omitempty"`
	PID        int      `json:"pid,omitempty"`
	WatchMode  string   `json:"watch_mode,omitempty"`
	EventTypes []string `json:"event_types,omitempty"`
}

type emitter struct {
	mu      sync.Mutex
	root    string
	start   time.Time
	seq     int64
	mode    string // "naive" | "reconcile"
	watcher *fsnotify.Watcher
	watched map[string]bool
}

func (e *emitter) write(o output) {
	b, err := json.Marshal(o)
	if err != nil {
		fmt.Fprintf(os.Stderr, "fsnotify adapter marshal error: %v\n", err)
		return
	}
	b = append(b, '\n')
	e.mu.Lock()
	defer e.mu.Unlock()
	if _, err := os.Stdout.Write(b); err != nil {
		fmt.Fprintf(os.Stderr, "fsnotify adapter write error: %v\n", err)
	}
}

func (e *emitter) rel(abs string) (string, bool) {
	r, err := filepath.Rel(e.root, abs)
	if err != nil {
		return "", false
	}
	if r == "." || r == ".." || strings.HasPrefix(r, ".."+string(os.PathSeparator)) {
		return "", false
	}
	return filepath.ToSlash(r), true
}

func (e *emitter) emit(event, path, dst, kind, source string) {
	rp, ok := e.rel(path)
	if !ok {
		return
	}
	var rd string
	if dst != "" {
		if v, ok := e.rel(dst); ok {
			rd = v
		} else {
			return
		}
	}
	e.seq++
	e.write(output{
		Type:   "event",
		Seq:    e.seq,
		Event:  event,
		Path:   rp,
		Dst:    rd,
		Kind:   kind,
		Source: source,
		T:      float64(time.Since(e.start).Microseconds()) / 1000.0,
	})
}

func kindOfDir(isDir bool) string {
	if isDir {
		return "dir"
	}
	return "file"
}

// forget drops bookkeeping (and optionally the kernel watch) for path and
// everything below it. Used by reconcile mode only.
func (e *emitter) forget(path string, removeOS bool) {
	prefix := path + string(os.PathSeparator)
	for d := range e.watched {
		if d == path || strings.HasPrefix(d, prefix) {
			if removeOS {
				if err := e.watcher.Remove(d); err != nil && !errors.Is(err, fsnotify.ErrNonExistentWatch) {
					fmt.Fprintf(os.Stderr, "fsnotify adapter remove %s: %v\n", d, err)
				}
			}
			delete(e.watched, d)
		}
	}
}

func (e *emitter) addDirWatch(path string) {
	if !e.watched[path] {
		if err := e.watcher.Add(path); err != nil {
			fmt.Fprintf(os.Stderr, "fsnotify adapter add %s: %v\n", path, err)
			return
		}
		e.watched[path] = true
	}

	// reconcile mode: after the watch exists, walk entries and synthesize
	// create events for anything that appeared before the watch was active.
	if e.mode != "reconcile" {
		return
	}
	entries, err := os.ReadDir(path)
	if err != nil {
		fmt.Fprintf(os.Stderr, "fsnotify adapter readdir %s: %v\n", path, err)
		return
	}
	for _, ent := range entries {
		child := filepath.Join(path, ent.Name())
		if ent.IsDir() {
			e.emit("create", child, "", "dir", "scan")
			e.addDirWatch(child)
		} else {
			kind := "file"
			if ent.Type()&fs.ModeSymlink != 0 {
				kind = "other"
			}
			e.emit("create", child, "", kind, "scan")
		}
	}
}

func (e *emitter) reconcileDir(path string) {
	// A Create event for a directory path can refer to a new inode replacing
	// a directory we already watch at the same path (e.g. an empty watched
	// directory replaced by rename).  Drop any watch for the old inode, add
	// a watch for the current directory, then scan it.  Duplicate create
	// events from the scan are harmless to the set-based oracle.
	e.forget(path, true)
	e.addDirWatch(path)
}

func isDirPath(path string) bool {
	info, err := os.Lstat(path)
	return err == nil && info.IsDir()
}

// knownDir reports whether path was a watched directory (or an ancestor of
// one). Needed for Rename/Remove events, which are read after the entry may
// already be gone from its old path.
func (e *emitter) knownDir(path string) bool {
	prefix := path + string(os.PathSeparator)
	for d := range e.watched {
		if d == path || strings.HasPrefix(d, prefix) {
			return true
		}
	}
	return false
}

func (e *emitter) eventIsDir(path string) bool {
	return isDirPath(path) || e.knownDir(path)
}

func libVersion() string {
	info, ok := debug.ReadBuildInfo()
	if ok {
		for _, dep := range info.Deps {
			if dep.Path == "github.com/fsnotify/fsnotify" {
				return dep.Version
			}
		}
	}
	return "unknown"
}

func main() {
	if len(os.Args) != 2 {
		fmt.Fprintln(os.Stderr, "usage: fsnotify-adapter <watched-root>")
		os.Exit(2)
	}
	root, err := filepath.EvalSymlinks(os.Args[1])
	if err != nil {
		fmt.Fprintf(os.Stderr, "fsnotify adapter root: %v\n", err)
		os.Exit(2)
	}
	root, err = filepath.Abs(root)
	if err != nil {
		fmt.Fprintf(os.Stderr, "fsnotify adapter root abs: %v\n", err)
		os.Exit(2)
	}
	mode := os.Getenv("WATCHGAP_FSNOTIFY_MODE")
	if mode == "" {
		mode = "naive"
	}
	if mode != "naive" && mode != "reconcile" {
		fmt.Fprintf(os.Stderr, "unknown WATCHGAP_FSNOTIFY_MODE %q\n", mode)
		os.Exit(2)
	}

	watcher, err := fsnotify.NewWatcher()
	if err != nil {
		fmt.Fprintf(os.Stderr, "fsnotify adapter new watcher: %v\n", err)
		os.Exit(1)
	}
	e := &emitter{
		root:    root,
		start:   time.Now(),
		mode:    mode,
		watcher: watcher,
		watched: map[string]bool{},
	}

	// Initial recursive watch of the existing tree (no synthetic events).
	err = filepath.WalkDir(root, func(path string, d fs.DirEntry, walkErr error) error {
		if walkErr != nil {
			fmt.Fprintf(os.Stderr, "fsnotify adapter initial walk %s: %v\n", path, walkErr)
			return nil
		}
		if !d.IsDir() {
			return nil
		}
		if err := watcher.Add(path); err != nil {
			fmt.Fprintf(os.Stderr, "fsnotify adapter initial add %s: %v\n", path, err)
			return nil
		}
		e.watched[path] = true
		return nil
	})
	if err != nil {
		fmt.Fprintf(os.Stderr, "fsnotify adapter initial walk: %v\n", err)
		os.Exit(1)
	}

	version := libVersion()
	e.write(output{
		Type:       "ready",
		Adapter:    "fsnotify",
		Version:    version,
		Mode:       mode,
		PID:        os.Getpid(),
		WatchMode:  "recursive-user-space-" + mode,
		EventTypes: []string{"create", "modify", "delete", "rename", "overflow"},
	})
	fmt.Fprintf(os.Stderr, "watchgap fsnotify adapter %s mode=%s watching %s\n", version, mode, root)

	signals := make(chan os.Signal, 1)
	signal.Notify(signals, syscall.SIGTERM, syscall.SIGINT)

	for {
		select {
		case ev, ok := <-watcher.Events:
			if !ok {
				return
			}
			if ev.Op&fsnotify.Create != 0 {
				isDir := isDirPath(ev.Name)
				e.emit("create", ev.Name, "", kindOfDir(isDir), "kernel")
				if isDir {
					if mode == "reconcile" {
						e.reconcileDir(ev.Name)
					} else if !e.watched[ev.Name] {
						if err := watcher.Add(ev.Name); err != nil {
							fmt.Fprintf(os.Stderr, "fsnotify adapter add %s: %v\n", ev.Name, err)
						} else {
							e.watched[ev.Name] = true
						}
					}
				}
				continue
			}
			if ev.Op&fsnotify.Rename != 0 {
				isDir := e.eventIsDir(ev.Name)
				e.emit("delete", ev.Name, "", kindOfDir(isDir), "kernel")
				if mode == "reconcile" && isDir {
					e.forget(ev.Name, true)
				}
				continue
			}
			if ev.Op&fsnotify.Remove != 0 {
				isDir := e.eventIsDir(ev.Name)
				e.emit("delete", ev.Name, "", kindOfDir(isDir), "kernel")
				if mode == "reconcile" && isDir {
					e.forget(ev.Name, false)
				}
				continue
			}
			if ev.Op&(fsnotify.Write|fsnotify.Chmod) != 0 {
				isDir := e.eventIsDir(ev.Name)
				e.emit("modify", ev.Name, "", kindOfDir(isDir), "kernel")
				continue
			}
			fmt.Fprintf(os.Stderr, "fsnotify adapter unhandled op %v on %s\n", ev.Op, ev.Name)
		case err, ok := <-watcher.Errors:
			if !ok {
				return
			}
			if errors.Is(err, fsnotify.ErrEventOverflow) {
				e.seq++
				e.write(output{
					Type:   "event",
					Seq:    e.seq,
					Event:  "overflow",
					Source: "ErrEventOverflow",
					T:      float64(time.Since(e.start).Microseconds()) / 1000.0,
				})
			} else {
				fmt.Fprintf(os.Stderr, "fsnotify adapter watcher error: %v\n", err)
			}
		case sig := <-signals:
			fmt.Fprintf(os.Stderr, "fsnotify adapter stopping on %v\n", sig)
			if err := watcher.Close(); err != nil {
				fmt.Fprintf(os.Stderr, "fsnotify adapter close: %v\n", err)
			}
			return
		}
	}
}
