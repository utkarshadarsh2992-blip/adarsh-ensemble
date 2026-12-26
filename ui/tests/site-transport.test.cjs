'use strict';
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const read = name => fs.readFileSync(path.join(__dirname, '../src/js', name), 'utf8');
const plain = value => JSON.parse(JSON.stringify(value));

function adapter(custom) {
  const calls = [];
  const ctx = { window: { ADARSH_BACKEND: custom }, S: { conn: { url: 'https://remote.example/chat', token: 'test-token' }, settings: {} }, location: { href: 'https://app.example/' },
    fetch: async (...args) => { calls.push(args); throw new Error('No network allowed'); }, URL, console };
  vm.createContext(ctx);
  vm.runInContext(read('07-backend.js') + '\nthis.B = Backend; this.H = HttpBackend;', ctx);
  return { ...ctx, calls };
}

for (const op of ['list', 'get', 'read_file', 'save_file', 'workspace_get', 'workspace_save', 'workspace_clear', 'plan', 'generate', 'revise', 'export', 'delete', 'mark']) {
  test('Website ' + op + ' never uses configured remote storage', async () => {
    let customCalls = 0;
    const a = adapter({ site: async () => { customCalls++; return { ok: true }; } });
    const r = await a.B.site({ op, brief: 'private draft', workspace: { brief: 'private draft' } });
    assert.equal(r.ok, false); assert.equal(r.code, 'local_only');
    assert.equal(customCalls, 0); assert.equal(a.calls.length, 0);
    assert.equal((await a.H.site({ op })).code, 'local_only');
    assert.equal(a.calls.length, 0);
  });
}

test('Website native route wins over a configured HTTP chat connection', async () => {
  const calls = [];
  const native = { native: true, site: async (op, o) => { calls.push([op, o]); return { ok: true, workspace: null }; } };
  const a = adapter(native), o = { signal: new AbortController().signal };
  assert.deepEqual(plain(await a.B.site({ op: 'workspace_get' }, o)), { ok: true, workspace: null });
  assert.equal(calls.length, 1); assert.equal(calls[0][1], o); assert.equal(a.calls.length, 0);
});

function bridge() {
  const calls = [], cancel = [];
  const N = { send: (id, payload) => calls.push([id, JSON.parse(payload)]), sendQuiet: (id, payload) => calls.push([id, JSON.parse(payload)]), cancel: id => cancel.push(id) };
  const ctx = { window: { AdarshNative: N }, console, DOMException, setTimeout, clearTimeout };
  vm.createContext(ctx); vm.runInContext(read('00-android-bridge.js'), ctx);
  return { w: ctx.window, B: ctx.window.ADARSH_BACKEND, N, calls, cancel };
}

test('native Website pre-aborted request spends no model call', async () => {
  const b = bridge(), c = new AbortController(); c.abort();
  await assert.rejects(b.B.site({ op: 'generate' }, { signal: c.signal }), { name: 'AbortError' });
  assert.equal(b.calls.length, 0);
});

test('native Website Stop rejects once and ignores late progress and result', async () => {
  const b = bridge(), c = new AbortController(), progress = [];
  const promise = b.B.site({ op: 'generate' }, { signal: c.signal, onProgress: t => progress.push(t) });
  const id = b.calls[0][0]; b.w.__adarshProgress(id, 'Writing file 1/2: index.html');
  c.abort(); await assert.rejects(promise, { name: 'AbortError' });
  b.w.__adarshProgress(id, 'late'); b.w.__adarshResult(id, '{"ok":true}', null);
  assert.deepEqual(progress, ['Writing file 1/2: index.html']); assert.deepEqual(b.cancel, [id]);
});

test('successful native delivery removes Stop listener; throwing progress callback cannot break delivery', async () => {
  const b = bridge(), c = new AbortController();
  const promise = b.B.site({ op: 'plan' }, { signal: c.signal, onProgress: () => { throw new Error('detached view'); } });
  const id = b.calls[0][0];
  assert.doesNotThrow(() => b.w.__adarshProgress(id, 'Planning'));
  b.w.__adarshResult(id, '{"ok":true,"plan":{"proposal":{"pages":["Home"]}}}', null);
  assert.equal((await promise).ok, true); c.abort(); assert.equal(b.cancel.length, 0);
});

test('private workspace ops use quiet native file work and no chat foreground request', async () => {
  const b = bridge();
  const p = b.B.site({ op: 'workspace_save', workspace: { schema: 1, brief: 'Phone only' } });
  const [id, req] = b.calls[0]; assert.ok(id.startsWith('q')); assert.equal(req.site.op, 'workspace_save');
  b.w.__adarshResult(id, '{"ok":true}', null); assert.equal((await p).ok, true);
});
