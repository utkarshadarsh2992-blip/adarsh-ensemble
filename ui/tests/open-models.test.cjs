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

test('offline search requires the dedicated native raw-results tool and never falls through to HTTP or answer generation', async () => {
  const toolCalls = [];
  const a = backendVm({ custom: { native: true, send: () => assert.fail('must not route through answer generation'),
    offlineSearch: async (query, options) => { toolCalls.push({ query, options }); return { ok: true, status: 'found', sources: [] }; } } });
  const signal = new AbortController().signal;
  const result = await a.Backend.offlineSearch('  latest source check  ', { signal });
  assert.equal(result.status, 'found');
  assert.deepEqual(toolCalls.map(x => x.query), ['latest source check']);
  assert.equal(toolCalls[0].options.signal, signal);
  assert.equal(a.calls.length, 0, 'no fetch/HTTP path is available');
  await assert.rejects(a.Backend.offlineSearch('x'.repeat(501)), /2\.\.500 characters/);
  const noTool = backendVm({ custom: { native: true, send: async () => ({ ok: true }) } });
  await assert.rejects(noTool.Backend.offlineSearch('latest news'), /tool is unavailable/);
});

test('API chat forwards an explicit Open Models snapshot and does not add online context fields', async () => {
  let body;
  const a = backendVm({ fetch: async (_url, opts) => {
    body = JSON.parse(opts.body);
    return { ok: true, status: 200, headers: { get: () => 'application/json' }, json: async () => ({ type: 'text', text: 'ok' }) };
  } });
  a.S.philosophy = 'private philosophy';
  await a.Backend.send({ mode: 'open_models', text: 'question', open_models: { backend: 'api', model: 'controller-alias', context: 2048, max_tokens: 0, temperature: .7 }, history: [], app_context: { private: true }, learn: { private: true }, truth: { private: true }, briefing: { private: true } }, { onProgress() {} });
  assert.deepEqual(body.open_models, { backend: 'api', model: 'controller-alias', context: 2048, max_tokens: 0, temperature: .7 });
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

test('HTTP Open Models chat transport preserves the Open Models API error label', async () => {
  const a = backendVm({ fetch: async () => ({
    ok: true, status: 200, headers: { get: () => 'application/json' },
    json: async () => ({ ok: false, code: 'model_unavailable', error: 'Selected model is disabled.' })
  }) });
  await assert.rejects(a.Backend.send({ mode: 'open_models', text: 'Explain', open_models: { backend: 'api' } }, { onProgress() {} }),
    /Open Models API error \(model_unavailable\): Selected model is disabled\./);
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
  assert.equal(reply.reasoning, undefined, 'API/server reasoning is never presented as local thinking');
  assert.equal(app.document.querySelector('.open-reasoning'), null);
  assert.deepEqual(JSON.parse(JSON.stringify(reply.steps)), ['checked registry', 'x'.repeat(240)]);
  assert.equal(reply.incomplete, true);
  assert.deepEqual(JSON.parse(JSON.stringify(reply.calls)), [{ stage: 'answer', model: 'alias-1', ok: true, secs: 1.5 }]);
  assert.equal(reply.secret, undefined);
  assert.match(text(app.document.querySelector('.open-model-actual')), /API \/ server/);
  assert.match(text(app.document.querySelector('.open-model-actual')), /alias-1/);
  assert.match(text(app.document.querySelector('.open-model-actual')), /qwen-real/);
});

test('Open Models answer text above 12,000 characters is not clipped by mode normalization', async t => {
  const long = 'Detailed model answer. '.repeat(800);
  const app = mountApp(t, {
    settings: { mode: 'open_models', openModelsBackend: 'api', openModelsApiModel: 'alias-1' },
    custom: { send: async () => ({ type: 'text', text: long, openModel: { backend: 'api', model: 'alias-1' } }) }
  });
  app.Modes.set('open_models');
  app.Chat.setDraft('Explain this in detail');
  await app.Chat.submit();
  const reply = app.S.chats[0].msgs.at(-1).reply;
  assert.equal(reply.text, long);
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

test('Open Models saves a self-hosted API key only through Android secure storage and selects discovered Qwen IDs', async t => {
  const calls = [];
  let app;
  let savedUrl = '', savedKey = false;
  const native = {
    openModelsServerStatus: () => JSON.stringify({ ok: true, available: true, base_url: '', has_key: false, protocol: 'openai', send_model: false }),
    openModelsServerSave: (id, endpoint, key, protocol, sendModel) => {
      calls.push({ op: 'save', endpoint, key, protocol, sendModel });
      if (savedUrl && savedUrl !== endpoint && !key) savedKey = false;
      if (key) savedKey = true;
      savedUrl = endpoint;
      app.window.__adarshResult(id, JSON.stringify({ ok: true, base_url: savedUrl, has_key: savedKey, protocol, send_model: sendModel }), null);
    },
    openModelsServerClearKey: id => {
      calls.push({ op: 'clear' });
      savedKey = false;
      app.window.__adarshResult(id, JSON.stringify({ ok: true, base_url: savedUrl, has_key: false }), null);
    },
    sendQuiet: (id, json) => {
      const body = JSON.parse(json); calls.push({ op: 'catalog', body });
      app.window.__adarshResult(id, JSON.stringify({ ok: true, models: [{ id: 'server:qwen3.6:35b', name: 'qwen3.6:35b', model: 'qwen3.6:35b', provider: 'open_models_server', ready: true }] }), null);
    },
    send: () => {}, openModels: () => {}, cancel: () => {}, status: () => JSON.stringify({ ready: true })
  };
  app = mountApp(t, { settings: { mode: 'open_models', openModelsBackend: 'api' }, native });
  app.Modes.set('open_models');
  app.document.querySelector('.modebtn').click();
  await wait(0);
  const host = app.document.querySelector('.open-model-host');
  const url = host.querySelector('[aria-label="Open Models server endpoint"]');
  const key = host.querySelector('[aria-label="Self-hosted model server API key"]');
  assert.equal(key.type, 'password');
  url.value = 'https://qwen.example/v1';
  key.value = 'server-secret-do-not-persist';
  [...host.querySelectorAll('button')].find(button => text(button) === 'Save server').click();
  await wait(10);
  assert.deepEqual(calls[0], { op: 'save', endpoint: 'https://qwen.example/v1', key: 'server-secret-do-not-persist', protocol: 'openai', sendModel: false });
  assert.equal(host.querySelector('[aria-label="Self-hosted model server API key"]').value, '', 'the password field is cleared after a successful save');
  assert.match(text(host), /App key saved securely on this phone/);
  const stored = app.window.localStorage.getItem('adarsh.ui.v3') || '';
  assert.equal(stored.includes('server-secret-do-not-persist'), false, 'secret is never serialized into local app settings');
  assert.equal(calls.some(call => call.op === 'catalog' && JSON.stringify(call.body).includes('server-secret')), false, 'catalog requests never carry the key');
  const qwen = [...host.querySelectorAll('.open-model-pick')].find(button => text(button).includes('qwen3.6:35b'));
  assert.ok(qwen, 'server-discovered Qwen model appears in the selector');
  qwen.click();
  assert.equal(app.OpenModels.snapshot().model, 'server:qwen3.6:35b');
  host.querySelector('[aria-label="Open Models server endpoint"]').value = 'https://different.example/v1';
  [...host.querySelectorAll('button')].find(button => text(button) === 'Save server').click();
  await wait(10);
  assert.match(text(host), /No app-specific server key saved/, 'changing the endpoint clears the prior key');
  assert.equal(app.OpenModels.getState().serverConfig.has_key, false, 'the UI trusts native key presence, not stale local state');
  host.querySelector('[aria-label="Self-hosted model server API key"]').value = 'replacement-secret';
  [...host.querySelectorAll('button')].find(button => text(button) === 'Save server').click();
  await wait(10);
  [...host.querySelectorAll('button')].find(button => text(button) === 'Remove saved key').click();
  await wait(10);
  assert.equal(calls.some(call => call.op === 'clear'), true, 'key removal uses native secure storage');
  assert.match(text(host), /No app-specific server key saved/);
});

test('manual Ollama model setup survives catalog failure and reload, keeps secrets native-only, and supports selection/removal', async t => {
  const calls = [];
  let app;
  let secure = { ok: true, base_url: '', has_key: false, protocol: 'openai', send_model: false };
  const secret = 'manual-key-never-local-or-chat';
  const native = {
    openModelsServerStatus: () => JSON.stringify(secure),
    openModelsServerSave: (id, endpoint, key, protocol, sendModel) => {
      calls.push({ kind: 'save', endpoint, key, protocol, sendModel });
      secure = { ok: true, base_url: endpoint, has_key: !!(key || secure.has_key), protocol, send_model: sendModel };
      app.window.__adarshResult(id, JSON.stringify(secure), null);
    },
    sendQuiet: (id, json) => {
      const body = JSON.parse(json); calls.push({ kind: 'catalog', body });
      app.window.__adarshResult(id, null, 'The /models route is unavailable.');
    },
    send: (id, json) => calls.push({ kind: 'chat', id, body: JSON.parse(json) }),
    controllerAssistantUpdate: (...args) => calls.push({ kind: 'controller-write', args }),
    openModels: () => {}, cancel: () => {}, status: () => JSON.stringify({ ready: true })
  };
  const openControls = async target => {
    target.Modes.set('open_models');
    await wait(0);
    const mode = target.document.querySelector('.modebtn');
    if (target.document.querySelector('.open-model-host').hidden) mode.click();
    await wait(0);
    return target.document.querySelector('.open-model-host');
  };
  app = mountApp(t, { settings: { mode: 'open_models', openModelsBackend: 'api' }, native });
  let host = await openControls(app);
  const protocol = host.querySelector('[aria-label="Server protocol"]');
  protocol.value = 'ollama_chat';
  protocol.dispatchEvent(new app.window.Event('change', { bubbles: true }));
  const endpoint = host.querySelector('[aria-label="Open Models server endpoint"]');
  assert.ok([...host.querySelectorAll('.open-model-server-field')].some(field => /Full HTTPS endpoint ending \/api\/chat/.test(text(field))));
  assert.equal(endpoint.placeholder, 'https://your-tunnel.example/api/chat');
  endpoint.value = 'https://host.example/api/chat';
  const key = host.querySelector('[aria-label="Self-hosted model server API key"]');
  assert.equal(key.type, 'password');
  key.value = secret;
  host.querySelector('[aria-label="Send model ID in request body"]').checked = true;
  host.querySelector('[aria-label="Manual model ID"]').value = 'qwen3.6:35b';
  host.querySelector('[aria-label="Optional model display name"]').value = 'Qwen hosted';
  [...host.querySelectorAll('button')].find(button => text(button) === 'Add model locally').click();
  await wait(20);

  assert.deepEqual(calls.find(x => x.kind === 'save'), {
    kind: 'save', endpoint: 'https://host.example/api/chat', key: secret, protocol: 'ollama_chat', sendModel: true
  });
  assert.equal(secure.protocol, 'ollama_chat');
  assert.equal(secure.send_model, true);
  assert.ok(calls.some(x => x.kind === 'catalog'), 'saving may attempt catalog discovery, but it remains a read-only request');
  assert.equal(calls.some(x => x.kind === 'catalog' && JSON.stringify(x.body).includes(secret)), false);
  host = app.document.querySelector('.open-model-host');
  assert.equal(host.querySelector('.open-model-error'), null, '/models failures are not shown as red errors for Ollama chat endpoints');
  assert.match(text(host), /manually added model list is still usable/i);
  assert.match(text(host), /Qwen hosted/);
  assert.deepEqual(JSON.parse(JSON.stringify(app.S.settings.openModelsServerManualModels)), [{ id: 'qwen3.6:35b', name: 'Qwen hosted' }]);
  const pick = [...host.querySelectorAll('.open-model-pick')].find(button => text(button).includes('Qwen hosted'));
  assert.ok(pick);
  pick.click();
  assert.equal(app.OpenModels.snapshot().model, 'manual-server:qwen3.6:35b');
  assert.equal(app.OpenModels.valid().ok, true, 'a saved manual row remains valid after catalog discovery failed');

  app.Chat.setDraft('Hello this hosted model');
  const running = app.Chat.submit();
  await wait(0);
  const chat = calls.find(x => x.kind === 'chat');
  assert.ok(chat);
  assert.equal(chat.body.open_models.model, 'manual-server:qwen3.6:35b');
  assert.doesNotMatch(JSON.stringify(chat.body), /manual-key-never-local-or-chat/);
  app.window.__adarshResult(chat.id, JSON.stringify({ type: 'text', text: 'Hosted answer.', openModel: { backend: 'api', model: 'manual-server:qwen3.6:35b' } }), null);
  await running;
  assert.equal(calls.some(x => x.kind === 'controller-write'), false, 'settings never use a Controller write path');

  app.window.dispatchEvent(new app.window.Event('pagehide'));
  const saved = JSON.parse(app.window.localStorage.getItem('adarsh.ui.v3'));
  const serialized = JSON.stringify(saved);
  assert.equal(serialized.includes(secret), false, 'the key is absent from localStorage');
  assert.equal(serialized.includes('https://host.example/api/chat'), false, 'the endpoint stays in encrypted native preferences');
  assert.equal(serialized.includes('ollama_chat'), false, 'the protocol preference stays in encrypted native preferences');
  assert.deepEqual(saved.settings.openModelsServerManualModels, [{ id: 'qwen3.6:35b', name: 'Qwen hosted' }]);

  const restarted = mountApp(t, { storage: saved, native });
  host = await openControls(restarted);
  assert.equal(restarted.OpenModels.snapshot().model, 'manual-server:qwen3.6:35b', 'the selected alias survives an app restart');
  assert.match(text(host), /Qwen hosted/);
  assert.match(host.querySelector('[aria-label="Open Models server endpoint"]').value, /https:\/\/host\.example\/api\/chat/, 'endpoint is restored from secure native status');
  const remove = host.querySelector('[aria-label="Remove model qwen3.6:35b"]');
  assert.ok(remove);
  remove.click();
  assert.deepEqual(JSON.parse(JSON.stringify(restarted.S.settings.openModelsServerManualModels)), []);
  assert.equal(restarted.OpenModels.snapshot().model, '', 'removing the selected model clears its alias');
  assert.equal(host.querySelector('.open-model-manual-row'), null);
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

  const controller = ctx.window.ADARSH_BACKEND.controllerSync();
  assert.equal(timers[1].ms, 20000);
  timers[1].fn();
  await assert.rejects(controller, /Controller request timeout/);
  assert.equal(cancelled.length, 1, 'Controller timeout behavior must not start using OpenModels cancellation');
});

function mountApp(t, { settings = {}, native = {}, custom = null, storage = null } = {}) {
  const dom = new JSDOM(INDEX, { url: 'https://appassets.androidplatform.net/assets/index.html', runScripts: 'outside-only', pretendToBeVisual: true });
  const w = dom.window;
  w.matchMedia = () => ({ matches: false, addListener() {}, removeListener() {}, addEventListener() {}, removeEventListener() {} });
  w.scrollTo = () => {}; w.HTMLElement.prototype.scrollTo = () => {};
  w.requestAnimationFrame = cb => { cb(Date.now()); return 1; };
  if (!w.crypto?.subtle) Object.defineProperty(w, 'crypto', { configurable: true, value: webcrypto });
  w.TextEncoder = TextEncoder; w.TextDecoder = TextDecoder; w.fetch = async () => { throw new Error('network disabled'); };
  w.Notification = undefined; w.console = console;
  w.localStorage.setItem('adarsh.ui.v3', JSON.stringify(storage || { settings: { ui4: 1, ...settings } }));
  if (custom) { w.AdarshNative = undefined; w.ADARSH_BACKEND = custom; }
  else w.AdarshNative = native;
  const ctx = dom.getInternalVMContext();
  for (const f of ORDER) new vm.Script(fs.readFileSync(path.join(UI, 'src', f), 'utf8'), { filename: path.join(UI, 'src', f) }).runInContext(ctx);
  new vm.Script('globalThis.TEST = { S, Modes, OpenModels, Chat, Motion };').runInContext(ctx);
  const app = { dom, window: w, document: w.document, ...w.TEST, close: () => dom.window.close() };
  t.after(app.close);
  return app;
}

test('Open Models box opens import controls, mode arrow stays accessible, and Think auto-enables local Web Search', async t => {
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
  assert.equal(host.hidden, true, 'model controls stay out of the composer until requested');
  assert.equal(host.querySelector('.open-model-body'), null);
  assert.ok(app.document.querySelector('.box textarea'), 'message composer stays available');
  assert.match(text(app.document.querySelector('.modebtn')), /Open Models · Offline/);
  const think = app.document.querySelector('.think-tool');
  assert.equal(think.hidden, false);
  assert.equal(text(think), 'Think');
  assert.equal(think.getAttribute('aria-pressed'), 'true');
  assert.equal(app.document.querySelector('.web-search-tool'), null, 'Web Search is not shown beside Think');
  assert.equal(app.OpenModels.webSearchEnabled(), true, 'Think automatically enables Offline Web Search');
  think.click();
  assert.equal(think.getAttribute('aria-pressed'), 'false');
  assert.equal(app.OpenModels.webSearchEnabled(), false, 'turning Think off turns off automatic search');
  think.click();
  assert.equal(think.getAttribute('aria-pressed'), 'true');
  assert.equal(app.OpenModels.webSearchEnabled(), true, 'turning Think back on restores automatic search');
  app.document.querySelector('.modebtn').click();
  assert.equal(host.hidden, false, 'tapping the Open Models box opens the hidden import/model controls');
  host.querySelector('.open-model-toggle').click();
  assert.equal(host.hidden, true);
  app.document.querySelector('.mode-switch-btn').click();
  const manage = app.document.querySelector('.open-model-manage-item');
  assert.ok(manage, 'the separate mode arrow still exposes the accessible mode menu');
  manage.click();
  assert.equal(host.hidden, false);
  assert.equal(host.querySelector('.open-model-body') !== null, true, 'Manage opens model controls');
  assert.equal(host.querySelector('.open-model-toggle').getAttribute('aria-expanded'), 'true');
  assert.equal(host.querySelector('.open-model-search'), null, 'Web Search is not repeated in the verbose panel');
  assert.doesNotMatch(text(host), /Search sends only|Turn on Web search/);
  host.querySelector('.open-model-toggle').click();
  assert.equal(host.hidden, true, 'Done returns to compact composer');
  app.OpenModels.setBackend('api');
  assert.equal(think.hidden, true, 'Think is not offered in API/server mode');
  assert.equal(app.OpenModels.webSearchEnabled(), false, 'local Web Search never carries into API/server mode');
  assert.equal(calls.length, 0, 'selecting the mode must not trigger management or inference');
});

test('Open Models selection snapshot is bounded, stored separately, and Controller readiness is enforced', t => {
  const app = mountApp(t, { settings: { openModelsBackend: 'api', openModelsApiModel: 'alias-1', openModelsContext: 99999, openModelsMaxTokens: -4, openModelsTemperature: 3 } });
  assert.equal(JSON.stringify(app.OpenModels.snapshot()), JSON.stringify({ backend: 'api', model: 'alias-1', context: 4096, max_tokens: 0, temperature: 2 }));
  assert.equal(app.OpenModels.valid().ok, true, 'unlisted persisted alias is allowed until an explicit catalog is loaded');
  app.OpenModels.setBackend('offline');
  app.OpenModels.setModel('local-1');
  assert.equal(app.OpenModels.snapshot().backend, 'offline');
  assert.equal(app.OpenModels.snapshot().model, 'local-1');
  assert.equal(app.OpenModels.snapshot().max_tokens, 0, 'Offline ignores a legacy stored fixed output cap');
  assert.equal(app.OpenModels.snapshot().think, true);
  app.OpenModels.setThinking(false);
  assert.equal(app.OpenModels.snapshot().think, false, 'Think preference is persisted in the local-only snapshot');
  assert.equal(app.S.settings.openModelsApiModel, 'alias-1');
  assert.equal(app.S.settings.openModelsOfflineModel, 'local-1');
  app.OpenModels.setBackend('api');
  assert.equal(Object.hasOwn(app.OpenModels.snapshot(), 'think'), false, 'API snapshots never carry local Think state');
  app.OpenModels._testOnly = true;
  assert.equal(app.OpenModels.snapshot().model, 'alias-1');
});

test('Open Models ignores saved output caps and preserves the selected model context', t => {
  const app = mountApp(t, { settings: { openModelsBackend: 'api', openModelsApiModel: 'alias-1', openModelsContext: 512, openModelsMaxTokens: 2048 } });
  const check = app.OpenModels.valid();
  assert.equal(check.ok, true);
  assert.equal(app.OpenModels.snapshot().max_tokens, 0);
});

test('Open Models ignores stored output budgets in both API and offline modes', t => {
  const app = mountApp(t, { settings: { openModelsBackend: 'offline', openModelsMaxTokens: 512 } });
  assert.equal(app.OpenModels.snapshot().max_tokens, 0);
  app.OpenModels.setBackend('api');
  assert.equal(app.OpenModels.snapshot().max_tokens, 0);
});

test('Open Models composer textarea grows, caps to its computed viewport limit, and shrinks again', t => {
  const app = mountApp(t, { settings: { mode: 'open_models' } });
  const ta = app.document.querySelector('.box textarea');
  let scrollHeight = 48;
  Object.defineProperty(ta, 'scrollHeight', { configurable: true, get: () => scrollHeight });
  ta.value = 'A few lines'; ta.dispatchEvent(new app.window.Event('input', { bubbles: true }));
  assert.equal(ta.style.height, '48px');
  app.window.getComputedStyle = () => ({ maxHeight: '120px' });
  scrollHeight = 600;
  ta.value = 'A lot of lines'; ta.dispatchEvent(new app.window.Event('input', { bubbles: true }));
  assert.equal(ta.style.height, '120px', 'the composer respects the dynamic viewport-computed cap');
  app.window.getComputedStyle = () => ({ maxHeight: '240px' });
  ta.dispatchEvent(new app.window.Event('input', { bubbles: true }));
  assert.equal(ta.style.height, '180px', 'the hard safety maximum remains bounded');
  scrollHeight = 32;
  ta.value = 'Short again'; ta.dispatchEvent(new app.window.Event('input', { bubbles: true }));
  assert.equal(ta.style.height, '32px', 'clearing text lets the composer shrink');
  const css = fs.readFileSync(path.join(UI, 'src/css/app.css'), 'utf8');
  assert.ok(css.includes('max-height:min(180px,20dvh)'), 'textarea cap follows the dynamic keyboard-resized viewport');
  assert.ok(css.includes('min-height:40px'), 'message input starts a little taller');
  assert.ok(css.includes('overflow-y:auto;overscroll-behavior:contain'), 'long input scrolls inside the textarea');
  assert.ok(css.includes('max-height:min(32dvh,380px)'), 'expanded model controls are bounded to the dynamic viewport');
});

test('native Open Models deltas render in the transient DOM, final answer is not duplicated, and Stop marks partial output incomplete', async t => {
  const calls = [];
  let app, automaticSearch;
  const native = {
    openModels: () => {}, status: () => JSON.stringify({ ready: true }), cancel: id => calls.push({ cancel: id }),
    sendQuiet: (id, json) => { automaticSearch = JSON.parse(json); app.window.__adarshResult(id, JSON.stringify({ ok: true, status: 'no_results', sources: [] }), null); },
    send: (id, json) => { calls.push({ id, req: JSON.parse(json) }); }
  };
  app = mountApp(t, { settings: { mode: 'open_models', openModelsOfflineModel: 'local-1' }, native });
  app.Modes.set('open_models');
  app.Chat.setDraft('Explain locally');
  const running = app.Chat.submit();
  await wait(0);
  const req = calls.find(x => x.req);
  assert.ok(req);
  assert.deepEqual(automaticSearch, { offline_search: { query: 'Explain locally' } }, 'Think-enabled Offline mode searches automatically before local generation');
  assert.deepEqual(req.req.open_models, { backend: 'offline', model: 'local-1', context: 2048, max_tokens: 0, temperature: .7 });
  assert.equal(req.req.mode, 'open_models');
  assert.equal(req.req.app_context, undefined);
  app.window.__adarshProgress(req.id, '\u0001open_delta ' + JSON.stringify({ text: '<think>partial local reasoning</think>partial local answer' }));
  await wait(20);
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
  const finalText = text(app.document.querySelector('.msg[data-id] > .prose'));
  assert.match(finalText, /partial local answer/);
  assert.match(finalText, /Incomplete — stopped\./);
  assert.equal((finalText.match(/partial local answer/g) || []).length, 1, 'the live answer is not duplicated');
  assert.equal(messages[0].localOnly, true);
  assert.equal(messages.at(-1).localOnly, true);
  assert.ok(calls.some(x => x.cancel === req.id));
});

test('voice turns pin to the loaded local GGUF and pass search evidence without HTTP answer routing', async t => {
  const calls = [];
  const model = 'm_0123456789abcdef0123456789abcdef';
  const native = {
    openModels: (id, json) => calls.push({ method: 'models', id, req: JSON.parse(json) }),
    send: (id, json) => calls.push({ method: 'answer', id, req: JSON.parse(json) }),
    sendQuiet: (id, json) => calls.push({ method: 'search', id, req: JSON.parse(json) }),
    status: () => JSON.stringify({ ready: true }), cancel: () => {}
  };
  const app = mountApp(t, { settings: { mode: 'open_models', openModelsBackend: 'offline', openModelsOfflineModel: model, openModelsWebSearch: true }, native });
  app.Modes.set('open_models');
  app.OpenModels.loadModel(model);
  await wait(0);
  const load = calls.find(x => x.method === 'models');
  app.window.__adarshResult(load.id, JSON.stringify({ ok: true, models: [{ id: model, ready: true }], loaded: model, busy: false, importing: false }), null);
  await wait(0);
  assert.equal(app.OpenModels.voiceReady(), true);

  const running = app.Chat.submit('Verify whether the local test claim is true', { voice: true, localVoice: true });
  await wait(0);
  const search = calls.find(x => x.method === 'search');
  assert.ok(search, 'the opt-in search uses the quiet native tool route');
  assert.deepEqual(search.req, { offline_search: { query: 'Verify whether the local test claim is true' } });
  assert.equal(calls.some(x => x.method === 'answer'), false, 'search itself never starts answer generation');
  const source = { title: 'Official test source', url: 'https://example.org/evidence', text: 'The source says the test claim was published on the stated date.', via: 'web' };
  app.window.__adarshResult(search.id, JSON.stringify({ ok: true, status: 'found', sources: [source] }), null);
  await wait(0);
  const answer = calls.find(x => x.method === 'answer');
  assert.ok(answer, 'the selected local model receives the actual voice turn');
  assert.equal(answer.req.mode, 'open_models');
  assert.equal(answer.req.open_models.backend, 'offline');
  assert.equal(answer.req.open_models.model, model);
  assert.equal(answer.req.meta.voice, true);
  assert.equal(answer.req.offline_tool_mode, 'verify');
  assert.deepEqual(JSON.parse(JSON.stringify(answer.req.offline_evidence)), [source]);
  assert.equal(answer.req.offline_search_status, 'found');
  app.window.__adarshResult(answer.id, JSON.stringify({ type: 'text', text: 'The source supports the claim. [S1]', openModel: { backend: 'offline', model }, sources: [source] }), null);
  await running;
  const reply = app.S.chats[0].msgs.at(-1).reply;
  assert.equal(reply.localOnly, true);
  assert.equal(reply.openModelsBackend, 'offline');
  assert.equal(reply.sources[0].url, source.url);
  assert.equal(calls.filter(x => x.method === 'search').length, 1);
});

test('explicit model-emitted think tags update stable local stream nodes and keep final text visible', async t => {
  const calls = [];
  let app;
  const native = {
    openModels: () => {}, status: () => JSON.stringify({ ready: true }), cancel: () => {},
    sendQuiet: id => app.window.__adarshResult(id, JSON.stringify({ ok: true, status: 'no_results', sources: [] }), null),
    send: (id, json) => calls.push({ id, req: JSON.parse(json) })
  };
  app = mountApp(t, { settings: { mode: 'open_models', openModelsOfflineModel: 'local-1' }, native });
  app.Modes.set('open_models');
  app.Chat.setDraft('Explain locally');
  const running = app.Chat.submit();
  await wait(0);
  const req = calls[0];
  app.window.__adarshProgress(req.id, '\u0001open_delta ' + JSON.stringify({ text: '<thi' }));
  await wait(20);
  assert.equal(app.document.querySelector('.open-delta .open-delta-reasoning').hidden, true);
  assert.doesNotMatch(text(app.document.querySelector('.open-delta')), /<thi/);
  app.window.__adarshProgress(req.id, '\u0001open_delta ' + JSON.stringify({ text: '<think>explicit reasoning</think>Answer one.\nAnswer two.' }));
  await wait(20);
  const live = app.document.querySelector('.open-delta');
  const label = live.querySelector('.open-delta-label');
  const details = live.querySelector('.open-delta-reasoning');
  const reasoning = live.querySelector('.open-delta-reasoning-text');
  const answer = live.querySelector('.open-delta-answer');
  assert.equal(details.hidden, false);
  assert.equal(reasoning.textContent, 'explicit reasoning');
  const liveAnswer = answer.textContent;
  assert.ok(liveAnswer.indexOf('Answer one.') < liveAnswer.indexOf('Answer two.'));
  const emitted = '<think>explicit reasoning</think>Answer one.\nAnswer two.\nAnswer three.';
  app.window.__adarshProgress(req.id, '\u0001open_delta ' + JSON.stringify({ text: emitted }));
  await wait(20);
  assert.equal(app.document.querySelector('.open-delta'), live, 'stream root is not replaced while new tokens arrive');
  assert.equal(live.querySelector('.open-delta-label'), label, 'stream label remains mounted');
  assert.equal(live.querySelector('.open-delta-reasoning'), details, 'reasoning disclosure remains mounted');
  assert.equal(live.querySelector('.open-delta-reasoning-text'), reasoning, 'reasoning text node stays stable');
  assert.equal(live.querySelector('.open-delta-answer'), answer, 'answer surface stays stable');
  assert.equal(answer.textContent, 'Answer one.\nAnswer two.\nAnswer three.');
  app.window.__adarshResult(req.id, JSON.stringify({ type: 'text', text: emitted, openModel: { backend: 'offline', model: 'local-1' } }), null);
  await running;
  const reply = app.S.chats[0].msgs.at(-1).reply;
  assert.equal(reply.reasoning, 'explicit reasoning');
  assert.equal(reply.text, 'Answer one.\nAnswer two.\nAnswer three.');
  assert.equal(text(app.document.querySelector('.msg[data-id] > .prose')).replace(/\s/g, ''), reply.text.replace(/\s/g, ''), 'finalization does not clear or truncate the streamed answer');
});

test('local stream refreshes smooth follow while active, then respects a reader scroll', async t => {
  const calls = [];
  const native = {
    openModels: () => {}, status: () => JSON.stringify({ ready: true }), cancel: () => {}, sendQuiet: () => {},
    send: (id, json) => calls.push({ id, req: JSON.parse(json) })
  };
  const app = mountApp(t, { settings: { mode: 'open_models', openModelsOfflineModel: 'local-1', openModelsThink: false }, native });
  const glides = [];
  app.Motion.glide = (thread, opts) => glides.push({ thread, opts });
  app.Modes.set('open_models'); app.Chat.setDraft('Explain locally');
  const running = app.Chat.submit(); await wait(0);
  glides.length = 0;
  const req = calls[0];
  app.window.__adarshProgress(req.id, '\u0001open_delta ' + JSON.stringify({ text: '<think>thinking</think>first answer' }));
  await wait(20);
  assert.ok(glides.length > 0, 'new live content refreshes the smooth chase while following');
  const chased = glides.length;
  app.document.querySelector('.thread').dispatchEvent(new app.window.Event('wheel', { bubbles: true }));
  app.window.__adarshProgress(req.id, '\u0001open_delta ' + JSON.stringify({ text: '<think>thinking</think>first answer plus more' }));
  await wait(20);
  assert.equal(glides.length, chased, 'after a manual scroll, the stream does not pull the reader back');
  app.window.__adarshResult(req.id, JSON.stringify({ type: 'text', text: 'first answer plus more', openModel: { backend: 'offline', model: 'local-1' } }), null);
  await running;
});

test('ordinary untagged local-model output stays answer-only', async t => {
  const calls = [];
  const native = {
    openModels: () => {}, status: () => JSON.stringify({ ready: true }), cancel: () => {}, sendQuiet: () => {},
    send: (id, json) => calls.push({ id, req: JSON.parse(json) })
  };
  const app = mountApp(t, { settings: { mode: 'open_models', openModelsOfflineModel: 'local-1', openModelsThink: false }, native });
  app.Modes.set('open_models'); app.Chat.setDraft('Explain');
  const running = app.Chat.submit(); await wait(0);
  app.window.__adarshResult(calls[0].id, JSON.stringify({ type: 'text', text: 'I am thinking aloud in an ordinary answer.', openModel: { backend: 'offline', model: 'local-1' } }), null);
  await running;
  const reply = app.S.chats[0].msgs.at(-1).reply;
  assert.equal(reply.text, 'I am thinking aloud in an ordinary answer.');
  assert.equal(reply.reasoning, undefined);
  assert.equal(app.document.querySelector('.open-reasoning'), null);
});

test('Think hides tagged local reasoning without hiding the answer', async t => {
  const calls = [];
  const native = {
    openModels: () => {}, status: () => JSON.stringify({ ready: true }), cancel: () => {}, sendQuiet: () => {},
    send: (id, json) => calls.push({ id, req: JSON.parse(json) })
  };
  const app = mountApp(t, { settings: { mode: 'open_models', openModelsOfflineModel: 'local-1', openModelsThink: false }, native });
  app.Modes.set('open_models'); app.Chat.setDraft('Explain locally');
  const running = app.Chat.submit(); await wait(0);
  assert.equal(Object.hasOwn(calls[0].req.open_models, 'think'), false, 'the display preference is not sent as a generation control');
  app.window.__adarshResult(calls[0].id, JSON.stringify({ type: 'text', text: '<think>hidden local reasoning</think>Visible answer.', openModel: { backend: 'offline', model: 'local-1' } }), null);
  await running;
  const reply = app.S.chats[0].msgs.at(-1).reply;
  assert.equal(reply.reasoning, undefined);
  assert.equal(reply.text, 'Visible answer.');
  assert.equal(app.document.querySelector('.open-reasoning'), null);
  assert.match(text(app.document.querySelector('.msg[data-id] > .prose')), /Visible answer/);
});

test('truncated model-emitted reasoning stays genuine and context-exhaustion notice is out of band', async t => {
  const calls = [];
  let app;
  const native = {
    openModels: () => {}, status: () => JSON.stringify({ ready: true }), cancel: () => {},
    sendQuiet: id => app.window.__adarshResult(id, JSON.stringify({ ok: true, status: 'no_results', sources: [] }), null),
    send: (id, json) => calls.push({ id, req: JSON.parse(json) })
  };
  app = mountApp(t, { settings: { mode: 'open_models', openModelsOfflineModel: 'local-1' }, native });
  app.Modes.set('open_models'); app.Chat.setDraft('Explain locally');
  const running = app.Chat.submit(); await wait(0);
  const req = calls[0], sampled = '<think>only sampled thought before the limit';
  app.window.__adarshProgress(req.id, '\u0001open_delta ' + JSON.stringify({ text: sampled }));
  await wait(20);
  app.window.__adarshResult(req.id, JSON.stringify({ type: 'text', text: sampled, incomplete: true, incomplete_reason: 'context', openModel: { backend: 'offline', model: 'local-1' } }), null);
  await running;
  const reply = app.S.chats[0].msgs.at(-1).reply;
  assert.equal(reply.reasoning, 'only sampled thought before the limit');
  assert.equal(reply.text, '');
  assert.equal(reply.incomplete, true);
  assert.match(text(app.document.querySelector('.open-model-incomplete')), /context window filled/i);
  assert.doesNotMatch(reply.reasoning, /incomplete|token limit/i, 'runtime status is never added to model-emitted reasoning');
});

test('offline Open Models has no fixed Qwen downloader and only imports a phone-picked GGUF', async t => {
  const calls = [];
  const app = mountApp(t, { native: {
    openModels: (id, json) => calls.push({ id, req: JSON.parse(json) }),
    send: () => {}, sendQuiet: () => {}, cancel: () => {}, status: () => JSON.stringify({ ready: true })
  } });
  app.Modes.set('open_models');
  await wait(0);
  assert.equal(app.OpenModels.downloadQwen, undefined);
  assert.doesNotMatch(text(app.document.body), /Get Qwen3 0\.6B|Download Qwen3|639 MB/);
  const host = app.document.querySelector('.open-model-host');
  app.document.querySelector('.modebtn').click();
  assert.equal(host.hidden, false);
  assert.match(text(host), /never downloads weights/i);
  assert.ok([...host.querySelectorAll('button')].some(b => text(b) === 'Import GGUF'));
  host.querySelector('.open-model-buttons button').click();
  await wait(0);
  assert.equal(calls.length, 1);
  assert.deepEqual(calls[0].req, { op: 'import', backend: 'offline' });
  assert.equal(app.OpenModels.getState().busy, true);
  const id = 'm_0123456789abcdef0123456789abcdef';
  app.window.__adarshResult(calls[0].id, JSON.stringify({ ok: true, models: [{ id, name: 'phone-model.gguf', bytes: 4096 }], busy: false, importing: false, loaded: '' }), null);
  await wait(0);
  assert.equal(app.OpenModels.snapshot().model, '', 'import does not silently select or load a model');
  assert.equal(app.OpenModels.getState().busy, false);
  assert.equal(app.OpenModels.getState().models[0].name, 'phone-model.gguf');
  app.OpenModels.setModel(id);
  app.OpenModels.loadModel(id);
  assert.deepEqual(calls[1].req, { op: 'load', model: id, context: 2048, backend: 'offline' });
  app.window.__adarshResult(calls[1].id, JSON.stringify({ ok: true, models: [{ id }], loaded: id, busy: false, importing: false }), null);
  await wait(0);
  assert.equal(app.OpenModels.getState().busy, false);
});

test('switching backend clears the old catalog rather than showing API aliases as local files', async t => {
  const app = mountApp(t, { settings: { openModelsBackend: 'api' }, custom: { openModels: async () => ({ ok: true, models: [{ id: 'api-only', ready: true }] }) } });
  await app.OpenModels.refresh();
  assert.equal(app.OpenModels.getState().models.length, 1);
  app.OpenModels.setBackend('offline');
  assert.equal(app.OpenModels.getState().models.length, 0);
  assert.equal(app.OpenModels.getState().listed, false);
});

test('explicit prior-chat recall is relevant, redacted, bounded, read-only, and never sent to web search', async t => {
  const calls = [];
  let app;
  const native = {
    openModels: (id, json) => calls.push({ kind: 'management', id, req: JSON.parse(json) }),
    sendQuiet: (id, json) => { calls.push({ kind: 'search', id, req: JSON.parse(json) }); app.window.__adarshResult(id, JSON.stringify({ ok: true, status: 'no_results', sources: [] }), null); },
    send: (id, json) => calls.push({ kind: 'answer', id, req: JSON.parse(json) }),
    status: () => JSON.stringify({ ready: true }), cancel: () => {}
  };
  app = mountApp(t, { settings: { mode: 'open_models', openModelsOfflineModel: 'local-1', openModelsThink: true }, native });
  app.Modes.set('open_models');
  app.S.chats.push({ id: 'old-chat', title: 'Model timeout discussion', ts: 1000, msgs: [
    { id: 'old-u', role: 'user', text: 'We discussed the local model timeout and source routing.', ts: 1000 },
    { id: 'old-a', role: 'ai', reply: { type: 'text', text: 'Keep the timeout at 301 seconds. API key: TOP_SECRET_SENTINEL' }, ts: 1001 }
  ] });
  const before = JSON.stringify(app.S.chats);
  assert.equal(app.Chat.localHistoryContext('What did we discuss in the previous chat about model timeout routing?').includes('TOP_SECRET_SENTINEL'), false);
  assert.ok(app.Chat.localHistoryContext('What did we discuss in the previous chat about model timeout routing?').length <= 1800);
  assert.equal(JSON.stringify(app.S.chats), before, 'history retrieval does not mutate persisted conversations');
  const currentHistory = app.Chat.history({ msgs: [
    { role: 'user', localOnly: true, text: 'PIN is 123456 and API key: sk-proj-12345678901234567890' },
    { role: 'user', localOnly: true, personalContext: true, text: 'private profile marker' }
  ] }, { offline: true });
  assert.doesNotMatch(JSON.stringify(currentHistory), /123456|sk-proj-|private profile marker/);
  assert.equal(app.Chat.localHistoryContext('Explain photosynthesis').length, 0, 'old chats are not read for unrelated prompts');

  app.Chat.setDraft('What did we discuss in the previous chat about model timeout routing?');
  const running = app.Chat.submit();
  await wait(0);
  assert.equal(calls.some(c => c.kind === 'search'), false, 'private recall suppresses automatic web search even when Think is on');
  const answer = calls.find(c => c.kind === 'answer');
  assert.ok(answer);
  assert.match(answer.req.offline_local_context, /local chat history/);
  assert.match(answer.req.offline_local_context, /301 seconds/);
  assert.doesNotMatch(answer.req.offline_local_context, /TOP_SECRET_SENTINEL/);
  assert.equal(answer.req.offline_search_status, undefined);
  app.window.__adarshResult(answer.id, JSON.stringify({ type: 'text', text: 'The prior chat discussed a 301-second timeout.', openModel: { backend: 'offline', model: 'local-1' } }), null);
  await running;
});

test('app architecture recall queries the packaged native reader and do not invoke external search', async t => {
  const calls = [];
  let app;
  const native = {
    openModels: (id, json) => calls.push({ kind: 'management', id, req: JSON.parse(json) }),
    sendQuiet: (id, json) => { calls.push({ kind: 'search', id, req: JSON.parse(json) }); app.window.__adarshResult(id, JSON.stringify({ ok: true, status: 'no_results', sources: [] }), null); },
    send: (id, json) => calls.push({ kind: 'answer', id, req: JSON.parse(json) }),
    status: () => JSON.stringify({ ready: true }), cancel: () => {}
  };
  app = mountApp(t, { settings: { mode: 'open_models', openModelsOfflineModel: 'local-1', openModelsThink: true }, native });
  app.Modes.set('open_models');
  const question = 'Explain how this app architecture routes Offline Open Models source reading.';
  assert.equal(app.Chat.isAppSourceRequest(question), true);
  app.Chat.setDraft(question);
  const running = app.Chat.submit();
  await wait(0);
  const lookup = calls.find(c => c.kind === 'management' && c.req.op === 'reference_search');
  assert.ok(lookup, 'source requests use the dedicated native asset reader');
  assert.equal(lookup.req.backend, 'offline');
  app.window.__adarshResult(lookup.id, JSON.stringify({ ok: true, found: true, files: ['docs/OFFLINE_SOURCE_ACCESS.md'], context: '[Packaged app source excerpts]\ndocs/OFFLINE_SOURCE_ACCESS.md: ' + 'read-only allowlist '.repeat(300) }), null);
  await wait(0);
  assert.equal(calls.some(c => c.kind === 'search'), false, 'source recall does not send the query to web search');
  const answer = calls.find(c => c.kind === 'answer');
  assert.ok(answer);
  assert.match(answer.req.offline_local_context, /read-only allowlist/);
  assert.ok(answer.req.offline_local_context.length <= 2800, 'source excerpts are capped before native inference');
  assert.equal(answer.req.offline_search_status, undefined);
  app.window.__adarshResult(answer.id, JSON.stringify({ type: 'text', text: 'The app reads a packaged, allowlisted asset.', openModel: { backend: 'offline', model: 'local-1' } }), null);
  await running;
});

test('Offline current prompt and optional search redact credential values before either tool sees them', async t => {
  const calls = [];
  let app;
  const native = {
    openModels: () => {},
    sendQuiet: (id, json) => { calls.push({ kind: 'search', id, req: JSON.parse(json) }); app.window.__adarshResult(id, JSON.stringify({ ok: true, status: 'no_results', sources: [] }), null); },
    send: (id, json) => calls.push({ kind: 'answer', id, req: JSON.parse(json) }),
    status: () => JSON.stringify({ ready: true }), cancel: () => {}
  };
  app = mountApp(t, { settings: { mode: 'open_models', openModelsOfflineModel: 'local-1', openModelsThink: true }, native });
  app.Modes.set('open_models');
  const secret = 'gsk_abcdefghijklmnopqrstuvwx';
  const running = app.Chat.submit('Explain this API key:' + secret + ' and PIN is 123456');
  await wait(0);
  const search = calls.find(c => c.kind === 'search');
  const answer = calls.find(c => c.kind === 'answer');
  assert.ok(search && answer);
  assert.doesNotMatch(search.req.offline_search.query, /gsk_abcdefghijkl|123456/);
  assert.doesNotMatch(answer.req.text, /gsk_abcdefghijkl|123456/);
  assert.match(answer.req.text, /REDACTED/);
  app.window.__adarshResult(answer.id, JSON.stringify({ type: 'text', text: 'I cannot see credential values.', openModel: { backend: 'offline', model: 'local-1' } }), null);
  await running;
});
