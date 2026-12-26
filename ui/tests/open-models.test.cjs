'use strict';
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const UI = path.resolve(__dirname, '..');
const read = name => fs.readFileSync(path.join(UI, 'src/js', name), 'utf8');

function backendVm({ fetch = async () => { throw new Error('network used'); }, custom = null } = {}) {
  const calls = [];
  const ctx = {
    window: { ADARSH_BACKEND: custom || undefined },
    S: { conn: { url: 'https://controller.example/chat', token: 'token' }, settings: { lang: 'en-IN' } },
    fetch: async (...args) => { calls.push(args); return fetch(...args); },
    location: { href: 'https://app.example/' }, URL, Headers, console, DOMException, AbortController, setTimeout, clearTimeout,
    enabledAbilities: () => ({})
  };
  vm.createContext(ctx);
  vm.runInContext(read('07-backend.js') + '\nthis.TEST = { Backend, HttpBackend };', ctx);
  return { ...ctx, ...ctx.TEST, calls };
}

test('removed offline chat is rejected locally before custom, HTTP, or demo transport', async () => {
  let sent = 0;
  const a = backendVm({ custom: { send: async () => { sent++; } } });
  await assert.rejects(a.Backend.send({ mode: 'open_models', open_models: { backend: 'offline', model: 'local-1' }, text: 'hello' }, {}), /mode has been removed.*No model request was made/);
  assert.equal(sent, 0);
  assert.equal(a.calls.length, 0);
});

test('legacy hosted Open Models API chat remains callable and forwards its explicit snapshot', async () => {
  const sent = [];
  const a = backendVm({ custom: { send: async req => { sent.push(req); return { type: 'text', text: 'hosted ok' }; } } });
  const snapshot = { backend: 'api', model: 'qwen-hosted', context: 2048 };
  const result = await a.Backend.send({ mode: 'open_models', open_models: snapshot, text: 'hello', history: [] }, {});
  assert.equal(result.text, 'hosted ok');
  assert.deepEqual(sent[0].open_models, snapshot);
  assert.equal(sent[0].mode, 'open_models');
});

test('legacy hosted Open Models catalog uses its API-only payload', async () => {
  const calls = [];
  const a = backendVm({ custom: { openModels: async value => { calls.push(value); return { ok: true, models: [{ id: 'hosted-qwen', ready: true }] }; } } });
  const result = await a.Backend.openModels({ op: 'models', backend: 'api' });
  assert.equal(result.models[0].id, 'hosted-qwen');
  assert.deepEqual(calls, [{ op: 'models', backend: 'api' }]);
});

test('hosted Open Models HTTP errors retain the API label', async () => {
  const a = backendVm({ fetch: async () => ({ ok: true, status: 200, headers: { get: () => 'application/json' }, async json() { return { ok: false, code: 'model_unavailable', error: 'disabled' }; }, async text() { return JSON.stringify({ ok: false, code: 'model_unavailable', error: 'disabled' }); } }) });
  await assert.rejects(a.Backend.send({ mode: 'open_models', open_models: { backend: 'api', model: 'disabled' }, text: 'hello' }, { onProgress() {} }), /Open Models API error \(model_unavailable\)/);
});

test('removed offline route is absent from the mode picker and Chat composer', () => {
  const modes = read('03-modes.js');
  const chat = read('03-chat.js');
  assert.match(modes, /list: \(\) => MODES\.filter\(m => m\.id === 'standard'\)/);
  assert.doesNotMatch(modes, /open-model-entry|open-model-manage-item/);
  assert.doesNotMatch(chat, /open-model-host|think-tool/);
  assert.match(chat, /Offline model mode is no longer available/);
});

test('offline model files remain represented by compatibility settings, not a visible route', () => {
  const boot = read('08-boot.js');
  assert.match(boot, /Keep openModelsOfflineModel/);
  assert.match(boot, /settings\.mode = 'standard'/);
  assert.match(boot, /settings\.mode === 'offline'/);
});
