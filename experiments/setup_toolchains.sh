#!/usr/bin/env bash
# Fetch pinned toolchains and build all real watcher adapters into .runtime/.
# Everything downloaded or built here is ignored by git (see .gitignore).
# Usage: experiments/setup_toolchains.sh [--skip-node] [--skip-go] [--skip-rust]
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
RUNTIME="$ROOT/.runtime"
TOOLS="$RUNTIME/toolchains"
DOWNLOADS="$RUNTIME/downloads"
BIN="$RUNTIME/bin"
mkdir -p "$TOOLS" "$DOWNLOADS" "$BIN"

NODE_VERSION="26.15.1"
GO_VERSION="1.27.5"
RUST_VERSION="1.101.0"
RUSTUP_VERSION="1.29.4"
ARCH="x86_64"
NODE_NAME="node-v${NODE_VERSION}-linux-x64"
NODE_URL="https://nodejs.org/dist/v${NODE_VERSION}/${NODE_NAME}.tar.xz"
GO_TARBALL="go${GO_VERSION}.linux-amd64.tar.gz"
GO_URL="https://go.dev/dl/${GO_TARBALL}"

SKIP_NODE=0
SKIP_GO=0
SKIP_RUST=0
for arg in "$@"; do
  case "$arg" in
    --skip-node) SKIP_NODE=1 ;;
    --skip-go) SKIP_GO=1 ;;
    --skip-rust) SKIP_RUST=1 ;;
    *) echo "unknown argument: $arg" >&2; exit 2 ;;
  esac
done

log() { echo "[setup] $*" >&2; }

fetch() { # url dest
  local url="$1" dest="$2"
  if [[ ! -s "$dest" ]]; then
    log "downloading $url"
    curl -fsSL --retry 3 --retry-delay 2 -o "$dest.part" "$url"
    mv "$dest.part" "$dest"
  fi
}

check_sha256() { # file expected
  local actual
  actual="$(sha256sum "$1" | awk '{print $1}')"
  if [[ "$actual" != "$2" ]]; then
    echo "checksum mismatch for $1: got $actual expected $2" >&2
    exit 1
  fi
}

# ---------------------------------------------------------------- Node.js
NODE_DIR="$TOOLS/$NODE_NAME"
if [[ "$SKIP_NODE" == 0 ]]; then
  if [[ ! -x "$NODE_DIR/bin/node" ]]; then
    tarball="$DOWNLOADS/$NODE_NAME.tar.xz"
    fetch "$NODE_URL" "$tarball"
    fetch "https://nodejs.org/dist/v${NODE_VERSION}/SHASUMS256.txt" "$DOWNLOADS/SHASUMS256-node-${NODE_VERSION}.txt"
    expected="$(awk -v f="$NODE_NAME.tar.xz" '$2 == f {print $1}' "$DOWNLOADS/SHASUMS256-node-${NODE_VERSION}.txt")"
    [[ -n "$expected" ]] || { echo "no node checksum found" >&2; exit 1; }
    check_sha256 "$tarball" "$expected"
    tar -xJf "$tarball" -C "$TOOLS"
  fi
  log "node $("$NODE_DIR/bin/node" --version)"
  export PATH="$NODE_DIR/bin:$PATH"

  # npm ci uses the committed lockfiles; lockfiles are regenerated only with --relock.
  for pkg in node_chokidar node_parcel; do
    dir="$ROOT/adapters/$pkg"
    if [[ "${WATCHGAP_RELOCK:-0}" == 1 && -f "$dir/package.json" ]]; then
      (cd "$dir" && npm install --no-audit --no-fund)
    fi
    if [[ -f "$dir/package-lock.json" ]]; then
      (cd "$dir" && npm ci --no-audit --no-fund)
    else
      (cd "$dir" && npm install --no-audit --no-fund)
    fi
  done
fi

# ---------------------------------------------------------------- Go
GO_DIR="$TOOLS/go"
if [[ "$SKIP_GO" == 0 ]]; then
  if [[ ! -x "$GO_DIR/bin/go" ]]; then
    tarball="$DOWNLOADS/$GO_TARBALL"
    fetch "$GO_URL" "$tarball"
    fetch "https://go.dev/dl/?mode=json&include=all" "$DOWNLOADS/go-releases.json"
    expected="$(python3 - "$DOWNLOADS/go-releases.json" "$GO_TARBALL" <<'PY'
import json, sys
data = json.load(open(sys.argv[1]))
for release in data:
    for f in release.get("files", []):
        if f.get("filename") == sys.argv[2]:
            print(f["sha256"])
            raise SystemExit(0)
raise SystemExit("go tarball not found in release index")
PY
)"
    check_sha256 "$tarball" "$expected"
    rm -rf "$GO_DIR"
    tar -xzf "$tarball" -C "$TOOLS"
  fi
  log "go $("$GO_DIR/bin/go" version)"
  (
    cd "$ROOT/adapters/go_fsnotify"
    env GOROOT="$GO_DIR" PATH="$GO_DIR/bin:$PATH" \
      GOCACHE="$RUNTIME/gocache" GOPATH="$RUNTIME/gopath" GOMODCACHE="$RUNTIME/gomodcache" \
      GOTOOLCHAIN=local CGO_ENABLED=0 GOFLAGS=-mod=readonly \
      go build -trimpath -o "$BIN/fsnotify-adapter" .
  )
fi

# ---------------------------------------------------------------- Rust
if [[ "$SKIP_RUST" == 0 ]]; then
  RUSTUP_HOME="$TOOLS/rustup"
  CARGO_HOME="$TOOLS/cargo"
  export RUSTUP_HOME CARGO_HOME
  if [[ ! -x "$CARGO_HOME/bin/cargo" ]]; then
    fetch "https://static.rust-lang.org/rustup/dist/${ARCH}-unknown-linux-gnu/rustup-init" "$DOWNLOADS/rustup-init-${RUSTUP_VERSION}"
    fetch "https://static.rust-lang.org/rustup/dist/${ARCH}-unknown-linux-gnu/rustup-init.sha256" "$DOWNLOADS/rustup-init-${RUSTUP_VERSION}.sha256"
    expected="$(awk '{print $1}' "$DOWNLOADS/rustup-init-${RUSTUP_VERSION}.sha256")"
    check_sha256 "$DOWNLOADS/rustup-init-${RUSTUP_VERSION}" "$expected"
    chmod +x "$DOWNLOADS/rustup-init-${RUSTUP_VERSION}"
    "$DOWNLOADS/rustup-init-${RUSTUP_VERSION}" -y --no-modify-path --profile minimal \
      --default-toolchain "$RUST_VERSION"
  fi
  log "$("$CARGO_HOME/bin/rustc" --version)"
  (
    cd "$ROOT/adapters/rust_notify"
    env PATH="$CARGO_HOME/bin:$PATH" CARGO_NET_RETRY=3 \
      cargo build --release --locked --target-dir "$RUNTIME/cargo-target"
  )
  cp "$RUNTIME/cargo-target/release/notify-adapter" "$BIN/notify-adapter"
fi

log "adapters:"
ls -l "$BIN" 2>/dev/null || true
log "done"
