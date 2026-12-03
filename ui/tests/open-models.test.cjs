'use strict';
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const { JSDOM } = require('jsdom');
const { webcrypto } = require('node:crypto');

const UI = path.resolve(__dirname, '..');
const read = name => fs.readFileSync(path.join(UI, 'src/js', name), 'utf8');
const INDEX = fs.readFileSync(path.join(UI, 'src/index.html'), 'utf8');
const ORDER = [...INDEX.matchAll(/<script\s+src="([^"]+)"\s*><\/script>/g)].map(m => m[1]);
const wait = ms => new Promise(resolve => setTimeout(resolve, ms));
const text = el => (el?.textContent || '').replace(/\s+/g, ' ').trim();

function backendVm({ native = false, fetch = async () => { throw new Error('network used'); }, custom = null } = {}) {
  const calls = [];
  const ctx = {
    window: { ADARSH_BACKEND: custom || (native ? { native: true, send: async () => ({ ok: true }) } : undefined) },
    S: { conn: { url: 'https://controller.example/chat', token: 'token' }, settings: { lang: 'en-IN' } },
    fetch: async (...args) => { calls.push(args); return fetch(...args); },
    location: { href: 'https://app.example/' }, URL, console, DOMException, AbortController, setTimeout, clearTimeout,
    enabledAbilities: () => ({})
  };
  vm.createContext(ctx);
  vm.runInContext(read('07-backend.js') + '\nthis.TEST = { Backend, HttpBackend };', ctx);
  return { ...ctx, ...ctx.TEST, calls };
}

test('offline chat is rejected locally before custom, HTTP, or demo transport', async () => {
  let sent = 0;
  const a = backendVm({ custom: { send: async () => { sent++; } } });
  await assert.rejects(a.Backend.send({ mode: 'open_models', open_models: { backend: 'offline', model: 'local-1' }, text: 'hello' }, {}), /only in the Android app/);
  assert.equal(sent, 0);
  assert.equal(a.calls.length, 0);
});

test('API chat forwards an explicit Open Models snapshot and does not add online context fields', async () => {
  let body;
  const a = backendVm({ fetch: async (_url, opts) => {
    body = JSON.parse(opts.body);
    return { ok: true, status: 200, headers: { get: () => 'application/json' }, json: async () => ({ type: 'text', text: 'ok' }) };
  } });
  a.S.philosophy = 'private philosophy';
  await a.Backend.send({ mode: 'open_models', text: 'question', open_models: { backend: 'api', model: 'controller-alias', context: 2048, max_tokens: 512, temperature: .7 }, history: [], app_context: { private: true }, learn: { private: true }, truth: { private: true }, briefing: { private: true } }, { onProgress() {} });
  assert.deepEqual(body.open_models, { backend: 'api', model: 'controller-alias', context: 2048, max_tokens: 512, temperature: .7 });
  assert.equal(body.mode, 'open_models');
  assert.equal(body.app_context, undefined);
  assert.equal(body.learn, undefined);
  assert.equal(body.truth, undefined);
  assert.equal(body.briefing, undefined);
  assert.equal(body.philosophy, undefined);
});

test('API catalog uses the quiet open_models payload and accepts the direct Controller result', async () => {
  let body;
  const a = backendVm({ fetch: async (_url, opts) => {
    body = JSON.parse(opts.body);
    return { ok: true, status: 200, json: async () => ({ ok: true, models: [{ id: 'alias-1', name: 'Qwen', provider: 'Controller', model: 'qwen', ready: true }] }) };
  } });
  const result = await a.Backend.openModels({ op: 'models', backend: 'api' });
  assert.deepEqual(body, { open_models: { op: 'models', backend: 'api' } });
  assert.equal(result.models[0].id, 'alias-1');
  assert.equal(result.models[0].ready, true);
});

test('HTTP200 Open Models API errors reject with bounded code and message instead of becoming blank text', async t => {
  const app = mountApp(t, {
    settings: { mode: 'open_models', openModelsBackend: 'api', openModelsApiModel: 'disabled-alias' },
    custom: { send: async () => ({ ok: false, code: 'model_unavailable', error: 'This model is disabled by Controller.' }) }
  });
  app.Modes.set('open_models');
  app.Chat.setDraft('Explain this');
  await app.Chat.submit();
  const reply = app.S.chats[0].msgs.at(-1).reply;
  assert.match(reply.text, /model_unavailable/);
  assert.match(reply.text, /disabled by Controller/);
  assert.notEqual(reply.text.trim(), '');
});

test('Open Models retains only bounded safe metadata and displays the actual route and model', async t => {
  const app = mountApp(t, {
    settings: { mode: 'open_models', openModelsBackend: 'api', openModelsApiModel: 'alias-1' },
    custom: { send: async () => ({
      type: 'text', text: 'answer', reasoning: 'Only the selected API model emitted this.',
      openModel: { backend: 'api', model: 'alias-1', provider: 'Controller', remote_model: 'qwen-real', secret: 'do-not-store' },
      steps: ['checked registry', { unsafe: true }, 'x'.repeat(1000)],
      incomplete: true,
      calls: [{ stage: 'answer', model: 'alias-1', ok: true, secs: 1.5, prompt: 'drop this' }],
      secret: 'drop this too'
    }) }
  });
  app.Modes.set('open_models');
  app.Chat.setDraft('Explain this');
  await app.Chat.submit();
  const reply = app.S.chats[0].msgs.at(-1).reply;
  assert.deepEqual(JSON.parse(JSON.stringify(reply.openModel)), { backend: 'api', model: 'alias-1', provider: 'Controller', remote_model: 'qwen-real' });
  assert.equal(reply.reasoning, 'Only the selected API model emitted this.');
  assert.match(text(app.document.querySelector('.open-reasoning')), /Only the selected API model emitted this/);
  assert.deepEqual(JSON.parse(JSON.stringify(reply.steps)), ['checked registry', 'x'.repeat(240)]);
  assert.equal(reply.incomplete, true);
  assert.deepEqual(JSON.parse(JSON.stringify(reply.calls)), [{ stage: 'answer', model: 'alias-1', ok: true, secs: 1.5 }]);
  assert.equal(reply.secret, undefined);
  assert.match(text(app.document.querySelector('.open-model-actual')), /API \/ server/);
  assert.match(text(app.document.querySelector('.open-model-actual')), /alias-1/);
  assert.match(text(app.document.querySelector('.open-model-actual')), /qwen-real/);
});

test('a stale API catalog response cannot normalize after switching to Offline', async t => {
  let resolveCatalog;
  const app = mountApp(t, {
    settings: { openModelsBackend: 'api' },
    custom: { openModels: () => new Promise(resolve => { resolveCatalog = resolve; }) }
  });
  const pending = app.OpenModels.refresh();
  app.OpenModels.setBackend('offline');
  resolveCatalog({ ok: true, models: [{ id: 'stale-api', name: 'Stale API', ready: true }] });
  await pending;
  assert.deepEqual(JSON.parse(JSON.stringify(app.OpenModels.getState().models)), []);
});

test('native management calls openModels(id,json), ignores late callbacks after cancellation, and keeps API catalog quiet', async () => {
  const calls = [], cancelled = [];
  const N = {
    openModels: (id, json) => calls.push({ id, json: JSON.parse(json) }),
    sendQuiet: (id, json) => calls.push({ id, json: JSON.parse(json) }),
    cancel: id => cancelled.push(id)
  };
  const ctx = { window: { AdarshNative: N }, console, DOMException, setTimeout, clearTimeout };
  vm.createContext(ctx); vm.runInContext(read('00-android-bridge.js'), ctx);
  const offline = ctx.window.ADARSH_BACKEND.openModels({ op: 'import', backend: 'offline' });
  const offlineId = calls[0].id;
  assert.equal(calls[0].json.op, 'import');
  ctx.window.__adarshResult(offlineId, JSON.stringify({ ok: true, models: [], loaded: '', busy: false, importing: false }), null);
  assert.equal((await offline).ok, true);
  const api = ctx.window.ADARSH_BACKEND.openModels({ op: 'models', backend: 'api' });
  const apiId = calls[1].id;
  assert.ok(apiId.startsWith('q'));
  assert.deepEqual(calls[1].json, { open_models: { op: 'models', backend: 'api' } });
  ctx.window.__adarshResult(apiId, JSON.stringify({ ok: true, models: [] }), null);
  assert.equal((await api).ok, true);
  assert.deepEqual(cancelled, []);
});

test('native Open Models load and delete management payloads use the native model field exactly', async () => {
  const calls = [];
  const N = {
    openModels: (id, json) => calls.push({ id, json: JSON.parse(json) }),
    cancel: () => {}
  };
  const ctx = { window: { AdarshNative: N }, console, DOMException, setTimeout, clearTimeout };
  vm.createContext(ctx); vm.runInContext(read('00-android-bridge.js'), ctx);
  const load = ctx.window.ADARSH_BACKEND.openModels({ op: 'load', backend: 'offline', model: 'local-1' });
  assert.deepEqual(calls[0].json, { op: 'load', backend: 'offline', model: 'local-1' });
  ctx.window.__adarshResult(calls[0].id, JSON.stringify({ ok: true, models: [], loaded: 'local-1', busy: false, importing: false }), null);
  await load;
  const del = ctx.window.ADARSH_BACKEND.openModels({ op: 'delete', backend: 'offline', model: 'local-1' });
  assert.deepEqual(calls[1].json, { op: 'delete', backend: 'offline', model: 'local-1' });
  ctx.window.__adarshResult(calls[1].id, JSON.stringify({ ok: true, models: [], loaded: '', busy: false, importing: false }), null);
  await del;
});

test('Open Models management import uses a long cancellable timeout while Controller jobs keep 20 seconds', async () => {
  const timers = [], cancelled = [];
  const N = {
    openModels: (id) => {},
    controllerSync: (id) => {},
    cancel: id => cancelled.push(id)
  };
  const ctx = {
    window: { AdarshNative: N }, console, DOMException,
    setTimeout: (fn, ms) => { const timer = { fn, ms, cleared: false }; timers.push(timer); return timer; },
    clearTimeout: timer => { if (timer) timer.cleared = true; }
  };
  vm.createContext(ctx); vm.runInContext(read('00-android-bridge.js'), ctx);
  const importing = ctx.window.ADARSH_BACKEND.openModels({ op: 'import', backend: 'offline' });
  assert.equal(timers[0].ms, 30 * 60 * 1000);
  assert.notEqual(timers[0].ms, 20000);
  timers[0].fn();
  await assert.rejects(importing, /Open Models operation timed out/);
  assert.equal(cancelled.length, 1);

  const downloading = ctx.window.ADARSH_BACKEND.openModels({ op: 'download_qwen3_06b', backend: 'offline' });
  assert.equal(timers[1].ms, 30 * 60 * 1000);
  timers[1].fn();
  await assert.rejects(downloading, /Open Models operation timed out/);
  assert.equal(cancelled.length, 2);

  const controller = ctx.window.ADARSH_BACKEND.controllerSync();
  assert.equal(timers[2].ms, 20000);
  timers[2].fn();
  await assert.rejects(controller, /Controller request timeout/);
  assert.equal(cancelled.length, 2, 'Controller timeout behavior must not start using OpenModels cancellation');
});

function mountApp(t, { settings = {}, native = {}, custom = null } = {}) {
  const dom = new JSDOM(INDEX, { url: 'https://appassets.androidplatform.net/assets/index.html', runScripts: 'outside-only', pretendToBeVisual: true });
  const w = dom.window;
  w.matchMedia = () => ({ matches: false, addListener() {}, removeListener() {}, addEventListener() {}, removeEventListener() {} });
  w.scrollTo = () => {}; w.HTMLElement.prototype.scrollTo = () => {};
  w.requestAnimationFrame = cb => { cb(Date.now()); return 1; };
  if (!w.crypto?.subtle) Object.defineProperty(w, 'crypto', { configurable: true, value: webcrypto });
  w.TextEncoder = TextEncoder; w.TextDecoder = TextDecoder; w.fetch = async () => { throw new Error('network disabled'); };
  w.Notification = undefined; w.console = console;
  w.localStorage.setItem('adarsh.ui.v3', JSON.stringify({ settings: { ui4: 1, ...settings } }));
  if (custom) { w.AdarshNative = undefined; w.ADARSH_BACKEND = custom; }
  else w.AdarshNative = native;
  const ctx = dom.getInternalVMContext();
  for (const f of ORDER) new vm.Script(fs.readFileSync(path.join(UI, 'src', f), 'utf8'), { filename: path.join(UI, 'src', f) }).runInContext(ctx);
  new vm.Script('globalThis.TEST = { S, Modes, OpenModels, Chat };').runInContext(ctx);
  const app = { dom, window: w, document: w.document, ...w.TEST, close: () => dom.window.close() };
  t.after(app.close);
  return app;
}

test('Open Models stays separate, starts compact for typing, and expands on Manage without automatic catalog calls', async t => {
  const calls = [];
  const app = mountApp(t, { native: {
    openModels: (id, json) => calls.push({ id, json: JSON.parse(json) }),
    send: () => {}, sendQuiet: () => {}, cancel: () => {}, status: () => JSON.stringify({ ready: true })
  } });
  assert.notEqual(app.Modes.get('open_models'), app.Modes.get('standard'));
  assert.equal(app.Modes.get('open_models').id, 'open_models');
  app.Modes.set('open_models');
  await wait(0);
  const host = app.document.querySelector('.open-model-host');
  assert.equal(host.hidden, false);
  assert.equal(host.classList.contains('collapsed'), true, 'large model controls start minimized');
  assert.equal(host.querySelector('.open-model-body'), null, 'details do not occupy composer height while minimized');
  assert.ok(app.document.querySelector('.box textarea'), 'message composer stays available');
  const manage = host.querySelector('.open-model-toggle');
  assert.equal(manage.getAttribute('aria-expanded'), 'false');
  manage.click();
  assert.equal(host.querySelector('.open-model-body') !== null, true, 'Manage opens model controls');
  assert.equal(host.querySelector('.open-model-toggle').getAttribute('aria-expanded'), 'true');
  host.querySelector('.open-model-toggle').click();
  assert.equal(host.classList.contains('collapsed'), true, 'Hide returns to compact composer');
  assert.equal(calls.length, 0, 'selecting the mode must not trigger management or inference');
  assert.equal(app.document.querySelector('.open-model-active').textContent, 'Local only');
});

test('Open Models selection snapshot is bounded, stored separately, and Controller readiness is enforced', t => {
  const app = mountApp(t, { settings: { openModelsBackend: 'api', openModelsApiModel: 'alias-1', openModelsContext: 99999, openModelsMaxTokens: -4, openModelsTemperature: 3 } });
  assert.equal(JSON.stringify(app.OpenModels.snapshot()), JSON.stringify({ backend: 'api', model: 'alias-1', context: 4096, max_tokens: 64, temperature: 2 }));
  assert.equal(app.OpenModels.valid().ok, true, 'unlisted persisted alias is allowed until an explicit catalog is loaded');
  app.OpenModels.setBackend('offline');
  app.OpenModels.setModel('local-1');
  assert.equal(app.OpenModels.snapshot().backend, 'offline');
  assert.equal(app.OpenModels.snapshot().model, 'local-1');
  assert.equal(app.S.settings.openModelsApiModel, 'alias-1');
  assert.equal(app.S.settings.openModelsOfflineModel, 'local-1');
  app.OpenModels.setBackend('api');
  app.OpenModels._testOnly = true;
  assert.equal(app.OpenModels.snapshot().model, 'alias-1');
});

test('Open Models rejects an output reserve larger than its context before transport', t => {
  const app = mountApp(t, { settings: { openModelsBackend: 'api', openModelsApiModel: 'alias-1', openModelsContext: 512, openModelsMaxTokens: 2048 } });
  const check = app.OpenModels.valid();
  assert.equal(check.ok, false);
  assert.match(check.error, /cannot exceed the context/i);
});

test('native Open Models deltas render in the transient DOM, final answer is not duplicated, and Stop marks partial output incomplete', async t => {
  const calls = [];
  const native = {
    openModels: () => {}, status: () => JSON.stringify({ ready: true }), cancel: id => calls.push({ cancel: id }), sendQuiet: () => {},
    send: (id, json) => { calls.push({ id, req: JSON.parse(json) }); }
  };
  const app = mountApp(t, { settings: { mode: 'open_models', openModelsOfflineModel: 'local-1' }, native });
  app.Modes.set('open_models');
  app.Chat.setDraft('Explain locally');
  const running = app.Chat.submit();
  await wait(0);
  const req = calls.find(x => x.req);
  assert.ok(req);
  assert.deepEqual(req.req.open_models, { backend: 'offline', model: 'local-1', context: 2048, max_tokens: 512, temperature: .7 });
  assert.equal(req.req.mode, 'open_models');
  assert.equal(req.req.app_context, undefined);
  app.window.__adarshProgress(req.id, '\u0001open_delta ' + JSON.stringify({ text: '<think>partial local reasoning</think>partial local answer' }));
  const delta = app.document.querySelector('.open-delta');
  assert.ok(delta);
  assert.match(text(delta), /partial local answer/);
  app.document.querySelector('.circ.send').click();
  await running;
  const messages = app.S.chats[0].msgs;
  assert.equal(messages.filter(m => m.role === 'ai').length, 1);
  assert.match(messages.at(-1).reply.text, /Incomplete — stopped/);
  assert.equal(messages.at(-1).reply.reasoning, 'partial local reasoning');
  assert.match(messages.at(-1).reply.text, /partial local answer/);
  assert.equal(messages[0].localOnly, true);
  assert.equal(messages.at(-1).localOnly, true);
  assert.ok(calls.some(x => x.cancel === req.id));
});

test('explicit <think> tags split streamed local reasoning from the ordered answer without leaking partial tags', async t => {
  const calls = [];
  const native = {
    openModels: () => {}, status: () => JSON.stringify({ ready: true }), cancel: () => {}, sendQuiet: () => {},
    send: (id, json) => calls.push({ id, req: JSON.parse(json) })
  };
  const app = mountApp(t, { settings: { mode: 'open_models', openModelsOfflineModel: 'local-1' }, native });
  app.Modes.set('open_models');
  app.Chat.setDraft('Explain locally');
  const running = app.Chat.submit();
  await wait(0);
  const req = calls[0];
  app.window.__adarshProgress(req.id, '\u0001open_delta ' + JSON.stringify({ text: '<thi' }));
  assert.equal(app.document.querySelector('.open-delta .open-reasoning'), null);
  assert.doesNotMatch(text(app.document.querySelector('.open-delta')), /<thi/);
  app.window.__adarshProgress(req.id, '\u0001open_delta ' + JSON.stringify({ text: '<think>explicit reasoning</think>Answer one.\nAnswer two.' }));
  const live = app.document.querySelector('.open-delta');
  assert.match(text(live.querySelector('.open-reasoning')), /explicit reasoning/);
  const liveAnswer = live.querySelector(':scope > .prose').textContent;
  assert.ok(liveAnswer.indexOf('Answer one.') < liveAnswer.indexOf('Answer two.'));
  const emitted = '<think>explicit reasoning</think>Answer one.\nAnswer two.';
  app.window.__adarshResult(req.id, JSON.stringify({ type: 'text', text: emitted, openModel: { backend: 'offline', model: 'local-1' } }), null);
  await running;
  const reply = app.S.chats[0].msgs.at(-1).reply;
  assert.equal(reply.reasoning, 'explicit reasoning');
  assert.equal(reply.text, 'Answer one.\nAnswer two.');
});

test('ordinary Open Models answer text is never presented as reasoning without an explicit signal', async t => {
  const app = mountApp(t, {
    settings: { mode: 'open_models', openModelsBackend: 'api', openModelsApiModel: 'alias-1' },
    custom: { send: async () => ({ type: 'text', text: 'I am thinking aloud in an ordinary answer.' }) }
  });
  app.Modes.set('open_models');
  app.Chat.setDraft('Explain');
  await app.Chat.submit();
  const reply = app.S.chats[0].msgs.at(-1).reply;
  assert.equal(reply.text, 'I am thinking aloud in an ordinary answer.');
  assert.equal(reply.reasoning, undefined);
  assert.equal(app.document.querySelector('.open-reasoning'), null);
});

test('Qwen3 0.6B downloads only after confirmation and selects the verified native model', async t => {
  const calls = [];
  const app = mountApp(t, { native: {
    openModels: (id, json) => calls.push({ id, req: JSON.parse(json) }),
    send: () => {}, sendQuiet: () => {}, cancel: () => {}, status: () => JSON.stringify({ ready: true })
  } });
  app.Modes.set('open_models');
  app.OpenModels.downloadQwen();
  assert.equal(calls.length, 0, 'opening the confirmation cannot start a download');
  assert.match(text(app.document.body), /639 MB/);
  const confirm = [...app.document.querySelectorAll('button')].find(b => text(b) === 'Download');
  assert.ok(confirm);
  confirm.click();
  await wait(0);
  assert.equal(calls.length, 1);
  assert.deepEqual(calls[0].req, { op: 'download_qwen3_06b', backend: 'offline' });
  assert.equal(app.OpenModels.getState().busy, true);
  const id = 'm_0123456789abcdef0123456789abcdef';
  app.window.__adarshResult(calls[0].id, JSON.stringify({ ok: true, downloaded_model: id, models: [{ id, name: 'Qwen3-0.6B-Q8_0.gguf', bytes: 639446688 }], busy: false, importing: false, loaded: '' }), null);
  await wait(0);
  assert.equal(app.OpenModels.snapshot().model, id);
  assert.equal(app.OpenModels.getState().busy, false);
  assert.equal(calls.length, 1, 'download does not load or infer automatically');
  app.OpenModels.loadModel(id);
  assert.deepEqual(calls[1].req, { op: 'load', model: id, context: 2048, backend: 'offline' });
  app.window.__adarshResult(calls[1].id, JSON.stringify({ ok: true, models: [{ id }], loaded: id, busy: false, importing: false }), null);
  await wait(0);
  assert.equal(app.OpenModels.getState().busy, false);
  const other = 'm_fedcba9876543210fedcba9876543210';
  app.OpenModels.setModel(other);
  app.OpenModels.loadModel(other);
  app.window.__adarshResult(calls[2].id, JSON.stringify({ ok: true, models: [{ id }, { id: other }], downloaded_model: id, loaded: other, busy: false, importing: false }), null);
  await wait(0);
  assert.equal(app.OpenModels.snapshot().model, other, 'cached download metadata must not reselect Qwen on another model load');
});

test('switching backend clears the old catalog rather than showing API aliases as local files', async t => {
  const app = mountApp(t, { settings: { openModelsBackend: 'api' }, custom: { openModels: async () => ({ ok: true, models: [{ id: 'api-only', ready: true }] }) } });
  await app.OpenModels.refresh();
  assert.equal(app.OpenModels.getState().models.length, 1);
  app.OpenModels.setBackend('offline');
  assert.equal(app.OpenModels.getState().models.length, 0);
  assert.equal(app.OpenModels.getState().listed, false);
});
