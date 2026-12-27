#!/usr/bin/env node
// watchgap adapter for chokidar (default native backend options).
// Usage: node adapter.mjs <watched-root>
import fs from 'node:fs';
import path from 'node:path';
import chokidar from 'chokidar';

const chokidarPkg = JSON.parse(
  fs.readFileSync(new URL('./node_modules/chokidar/package.json', import.meta.url), 'utf8'),
);

const rootArg = process.argv[2];
if (!rootArg) {
  console.error('usage: adapter.mjs <watched-root>');
  process.exit(2);
}
const root = fs.realpathSync(rootArg);
const start = process.hrtime.bigint();
let seq = 0;
let closed = false;

function writeLine(obj) {
  const line = JSON.stringify(obj) + '\n';
  const buf = Buffer.from(line, 'utf8');
  let offset = 0;
  while (offset < buf.length) {
    try {
      offset += fs.writeSync(1, buf, offset, buf.length - offset);
    } catch (err) {
      if (err && err.code === 'EAGAIN') continue;
      throw err;
    }
  }
}

function rel(p) {
  const abs = path.resolve(String(p));
  const r = path.relative(root, abs);
  if (r === '') return '';
  if (r === '..' || r.startsWith('..' + path.sep) || path.isAbsolute(r)) return null;
  return r.split(path.sep).join('/');
}

function emit(event, p, extra = {}) {
  const rp = rel(p);
  if (rp === null || rp === '') return;
  seq += 1;
  writeLine({
    type: 'event',
    seq,
    event,
    path: rp,
    t: Number((process.hrtime.bigint() - start) / 1000n) / 1000,
    ...extra,
  });
}

const options = {
  ignoreInitial: true,
  persistent: true,
};
const watcher = chokidar.watch(root, options);

const map = {
  add: ['create', { kind: 'file' }],
  addDir: ['create', { kind: 'dir' }],
  change: ['modify', { kind: 'file' }],
  unlink: ['delete', { kind: 'file' }],
  unlinkDir: ['delete', { kind: 'dir' }],
};

for (const [name, [canonical, extra]] of Object.entries(map)) {
  watcher.on(name, (p) => emit(canonical, p, extra));
}

watcher.on('error', (err) => {
  console.error(`chokidar adapter error: ${err && err.stack ? err.stack : err}`);
  writeLine({ type: 'adapter_error', message: String(err && err.message ? err.message : err) });
});

watcher.on('ready', () => {
  if (closed) return;
  writeLine({
    type: 'ready',
    adapter: 'chokidar',
    version: chokidarPkg.version,
    pid: process.pid,
    watch_mode: 'recursive',
    options,
    event_types: ['create', 'modify', 'delete', 'overflow'],
  });
  console.error(`watchgap chokidar adapter ${chokidarPkg.version} watching ${root}`);
});

async function shutdown() {
  if (closed) return;
  closed = true;
  try {
    await watcher.close();
  } catch (err) {
    console.error(`chokidar close error: ${err}`);
  }
  process.exit(0);
}
process.on('SIGTERM', shutdown);
process.on('SIGINT', shutdown);
