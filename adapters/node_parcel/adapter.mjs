#!/usr/bin/env node
// watchgap adapter for @parcel/watcher (native inotify backend on Linux).
// Usage: node adapter.mjs <watched-root>
import fs from 'node:fs';
import path from 'node:path';
import { createRequire } from 'node:module';

const require = createRequire(import.meta.url);
const parcel = require('@parcel/watcher');
const parcelPkg = JSON.parse(
  fs.readFileSync(new URL('./node_modules/@parcel/watcher/package.json', import.meta.url), 'utf8'),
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
let subscription = null;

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
  const obj = {
    type: 'event',
    seq,
    event,
    path: rp,
    t: Number((process.hrtime.bigint() - start) / 1000n) / 1000,
    ...extra,
  };
  writeLine(obj);
}

const typeMap = { create: 'create', update: 'modify', delete: 'delete' };

async function main() {
  subscription = await parcel.subscribe(root, (err, events) => {
    if (closed) return;
    if (err) {
      console.error(`parcel adapter callback error: ${err && err.stack ? err.stack : err}`);
      writeLine({ type: 'adapter_error', message: String(err && err.message ? err.message : err) });
      return;
    }
    if (!events) return;
    for (const ev of events) {
      const canonical = typeMap[ev.type];
      if (!canonical) {
        console.error(`parcel adapter unknown event type: ${JSON.stringify(ev)}`);
        continue;
      }
      emit(canonical, ev.path);
    }
  });
  if (closed) {
    await subscription.unsubscribe();
    return;
  }
  writeLine({
    type: 'ready',
    adapter: 'parcel',
    version: parcelPkg.version,
    pid: process.pid,
    watch_mode: 'recursive',
    event_types: ['create', 'modify', 'delete', 'overflow'],
  });
  console.error(`watchgap parcel adapter ${parcelPkg.version} watching ${root}`);
}

async function shutdown() {
  if (closed) return;
  closed = true;
  try {
    if (subscription) await subscription.unsubscribe();
  } catch (err) {
    console.error(`parcel unsubscribe error: ${err}`);
  }
  process.exit(0);
}
process.on('SIGTERM', shutdown);
process.on('SIGINT', shutdown);

main().catch((err) => {
  console.error(`parcel adapter fatal: ${err && err.stack ? err.stack : err}`);
  process.exit(1);
});
