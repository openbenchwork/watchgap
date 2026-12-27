// watchgap adapter for the Rust `notify` crate (recommended watcher, recursive mode).
//
// Mapping to canonical events:
//   Create(_)                              -> create
//   Remove(_)                              -> delete
//   Modify(Name(From))                     -> delete (old path)
//   Modify(Name(To))                       -> create (new path)
//   Modify(Name(Both)) with paths [a, b]   -> rename a -> b
//   Modify(Data | Metadata | Any | Other)  -> modify
//   Other with Flag::Rescan                -> overflow
//   Access(_), Any                         -> ignored
//
// Usage: notify-adapter <watched-root>
use std::env;
use std::fs;
use std::io::{self, Write};
use std::path::{Path, PathBuf};
use std::process;
use std::sync::{Arc, Mutex};
use std::thread;
use std::time::{Duration, Instant};

use notify::event::{Flag, ModifyKind, RenameMode};
use notify::{recommended_watcher, Event, EventKind, RecursiveMode, Watcher};

const NOTIFY_VERSION: &str = "9.0.1";

fn esc(s: &str) -> String {
    let mut out = String::with_capacity(s.len() + 8);
    for c in s.chars() {
        match c {
            '"' => out.push_str("\\\""),
            '\\' => out.push_str("\\\\"),
            '\n' => out.push_str("\\n"),
            '\r' => out.push_str("\\r"),
            '\t' => out.push_str("\\t"),
            c if (c as u32) < 0x20 => out.push_str(&format!("\\u{:04x}", c as u32)),
            c => out.push(c),
        }
    }
    out
}

struct Emitter {
    root: PathBuf,
    start: Instant,
    seq: u64,
}

impl Emitter {
    fn rel(&self, p: &Path) -> Option<String> {
        let r = p.strip_prefix(&self.root).ok()?;
        let s = r.to_string_lossy().replace('\\', "/");
        if s.is_empty() || s == "." {
            None
        } else {
            Some(s)
        }
    }

    fn line(&self, body: &str) {
        let stdout = io::stdout();
        let mut lock = stdout.lock();
        let _ = lock.write_all(body.as_bytes());
        let _ = lock.write_all(b"\n");
        let _ = lock.flush();
    }

    fn event(&mut self, event: &str, path: Option<String>, dst: Option<String>, kind: &str, source: &str) {
        self.seq += 1;
        let t = self.start.elapsed().as_secs_f64() * 1000.0;
        let mut s = format!(
            "{{\"type\":\"event\",\"seq\":{},\"event\":\"{}\",\"t\":{:.3}",
            self.seq, event, t
        );
        if let Some(p) = path {
            s.push_str(&format!(",\"path\":\"{}\"", esc(&p)));
        }
        if let Some(d) = dst {
            s.push_str(&format!(",\"dst\":\"{}\"", esc(&d)));
        }
        if !kind.is_empty() {
            s.push_str(&format!(",\"kind\":\"{}\"", kind));
        }
        if !source.is_empty() {
            s.push_str(&format!(",\"source\":\"{}\"", source));
        }
        s.push('}');
        self.line(&s);
    }
}

fn kind_for_create(kind: &EventKind) -> &'static str {
    match kind {
        EventKind::Create(c) => match c {
            notify::event::CreateKind::File => "file",
            notify::event::CreateKind::Folder => "dir",
            _ => "other",
        },
        EventKind::Remove(r) => match r {
            notify::event::RemoveKind::File => "file",
            notify::event::RemoveKind::Folder => "dir",
            _ => "other",
        },
        _ => "other",
    }
}

fn handle(ev: Event, em: &mut Emitter) {
    if ev.need_rescan() || ev.flag() == Some(Flag::Rescan) {
        em.event("overflow", None, None, "", "Rescan");
        return;
    }
    match &ev.kind {
        EventKind::Create(_) => {
            let kind = kind_for_create(&ev.kind);
            for p in &ev.paths {
                if let Some(rp) = em.rel(p) {
                    em.event("create", Some(rp), None, kind, "kernel");
                }
            }
        }
        EventKind::Remove(_) => {
            let kind = kind_for_create(&ev.kind);
            for p in &ev.paths {
                if let Some(rp) = em.rel(p) {
                    em.event("delete", Some(rp), None, kind, "kernel");
                }
            }
        }
        EventKind::Modify(ModifyKind::Name(mode)) => match mode {
            RenameMode::From => {
                for p in &ev.paths {
                    if let Some(rp) = em.rel(p) {
                        em.event("delete", Some(rp), None, "", "kernel");
                    }
                }
            }
            RenameMode::To => {
                for p in &ev.paths {
                    if let Some(rp) = em.rel(p) {
                        em.event("create", Some(rp), None, "", "kernel");
                    }
                }
            }
            RenameMode::Both => {
                if ev.paths.len() >= 2 {
                    if let (Some(src), Some(dst)) = (em.rel(&ev.paths[0]), em.rel(&ev.paths[1])) {
                        em.event("rename", Some(src), Some(dst), "", "kernel");
                    }
                } else {
                    for p in &ev.paths {
                        if let Some(rp) = em.rel(p) {
                            em.event("modify", Some(rp), None, "", "kernel");
                        }
                    }
                }
            }
            _ => {
                for p in &ev.paths {
                    if let Some(rp) = em.rel(p) {
                        em.event("modify", Some(rp), None, "", "kernel");
                    }
                }
            }
        },
        EventKind::Modify(_) => {
            for p in &ev.paths {
                if let Some(rp) = em.rel(p) {
                    em.event("modify", Some(rp), None, "", "kernel");
                }
            }
        }
        EventKind::Access(_) => {}
        EventKind::Any => {
            for p in &ev.paths {
                if let Some(rp) = em.rel(p) {
                    em.event("modify", Some(rp), None, "", "kernel");
                }
            }
        }
        EventKind::Other => {
            eprintln!("notify adapter: unhandled Other event: {:?}", ev);
        }
    }
}

fn main() {
    let args: Vec<String> = env::args().collect();
    if args.len() != 2 {
        eprintln!("usage: notify-adapter <watched-root>");
        process::exit(2);
    }
    let root = match fs::canonicalize(&args[1]) {
        Ok(p) => p,
        Err(e) => {
            eprintln!("notify adapter root: {e}");
            process::exit(2);
        }
    };
    let emitter = Arc::new(Mutex::new(Emitter {
        root: root.clone(),
        start: Instant::now(),
        seq: 0,
    }));
    let cb_emitter = Arc::clone(&emitter);
    let mut watcher = match recommended_watcher(move |res: notify::Result<Event>| match res {
        Ok(ev) => {
            if let Ok(mut em) = cb_emitter.lock() {
                handle(ev, &mut em);
            }
        }
        Err(e) => {
            eprintln!("notify adapter watcher error: {e}");
        }
    }) {
        Ok(w) => w,
        Err(e) => {
            eprintln!("notify adapter create: {e}");
            process::exit(1);
        }
    };
    if let Err(e) = watcher.watch(&root, RecursiveMode::Recursive) {
        eprintln!("notify adapter watch: {e}");
        process::exit(1);
    }
    {
        let em = emitter.lock().unwrap();
        let pid = process::id();
        let ready = format!(
            "{{\"type\":\"ready\",\"adapter\":\"notify\",\"version\":\"{}\",\"pid\":{},\"watch_mode\":\"recursive\",\"event_types\":[\"create\",\"modify\",\"delete\",\"rename\",\"overflow\"]}}",
            NOTIFY_VERSION, pid
        );
        em.line(&ready);
    }
    eprintln!("watchgap notify adapter {} watching {}", NOTIFY_VERSION, root.display());
    // The watcher and its event loop stay alive on this thread until the process
    // is terminated (SIGTERM/SIGINT default disposition).
    loop {
        thread::sleep(Duration::from_secs(3600));
    }
}
