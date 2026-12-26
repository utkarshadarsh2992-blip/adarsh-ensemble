'use strict';
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const { webcrypto } = require('node:crypto');
const { JSDOM } = require('jsdom');

const UI = path.resolve(__dirname, '..');
const INDEX = fs.readFileSync(path.join(UI, 'src/index.html'), 'utf8');
const ORDER = [...INDEX.matchAll(/<script\s+src="([^"]+)"\s*><\/script>/g)].map(m => m[1]);
const wait = ms => new Promise(resolve => setTimeout(resolve, ms));
const text = el => (el?.textContent || '').replace(/\s+/g, ' ').trim();

function mount({ native, settings } = {}) {
  const dom = new JSDOM(INDEX, { url: 'https://appassets.androidplatform.net/assets/index.html', runScripts: 'outside-only', pretendToBeVisual: true });
  const w = dom.window;
  w.matchMedia = () => ({ matches: false, addListener() {}, removeListener() {}, addEventListener() {}, removeEventListener() {} });
  w.scrollTo = () => {};
  w.HTMLElement.prototype.scrollTo = () => {};
  w.requestAnimationFrame = cb => { cb(Date.now()); return 1; };
  if (!w.crypto?.subtle) Object.defineProperty(w, 'crypto', { configurable: true, value: webcrypto });
  w.TextEncoder = TextEncoder; w.TextDecoder = TextDecoder; w.navigator.vibrate = () => true; w.open = () => null;
  w.fetch = async () => { throw new Error('network disabled in test'); };
  w.Notification = undefined; w.console = console;
  if (settings) w.localStorage.setItem('adarsh.ui.v3', JSON.stringify({ settings: { ui4: 1, ...settings } }));
  if (native) w.AdarshNative = native;
  w.ADARSH_BACKEND = { async send() { return { type: 'text', text: 'ok' }; }, async ping() { return { ok: true }; } };
  const ctx = dom.getInternalVMContext();
  for (const file of ORDER) new vm.Script(fs.readFileSync(path.join(UI, 'src', file), 'utf8'), { filename: path.join(UI, 'src', file) }).runInContext(ctx);
  new vm.Script('globalThis.TEST = { S, App };').runInContext(ctx);
  return { dom, window: w, document: w.document, ...w.TEST, close: () => dom.window.close() };
}

function nativeHarness({ models, session = null } = {}) {
  const catalog = models || [{ id: 'registry:native-model', name: 'Native model', provider: 'native-provider', ready: true }];
  const calls = [], cancelled = [], pendingStarts = [], pendingSends = [];
  let app;
  let activeSession = session ? { ...session } : null;
  let statusCalls = 0;
  const status = () => {
    statusCalls += 1;
    return JSON.stringify({ ok: true, supported: true, active: !!activeSession, enabled: true, connected: !!activeSession, ...(activeSession || {}) });
  };
  const deliver = (id, value) => app.window.__adarshResult(id, JSON.stringify(value), null);
  const native = {
    backendToken: () => '',
    status: () => JSON.stringify({ ready: true, providers: { gemini: true } }),
    phoneControlStatus: status,
    phoneControlSettings: () => JSON.stringify({ ok: true, supported: true, enabled: true, service_enabled: true }),
    phoneControlStart: (id, json) => {
      const body = JSON.parse(json);
      calls.push({ kind: 'start', id, body });
      pendingStarts.push({ id, body });
    },
    phoneControlStop: () => {
      calls.push({ kind: 'stop' });
      pendingStarts.forEach(p => { p.cancelled = true; });
      activeSession = null;
      return JSON.stringify({ ok: true, active: false });
    },
    sendQuiet: (id, json) => native.send(id, json),
    send: (id, json) => {
      const body = JSON.parse(json);
      calls.push({ kind: 'send', id, body });
      if (body.main_models) deliver(id, { ok: true, models: catalog });
      else pendingSends.push({ id, body });
    },
    cancel: id => cancelled.push(id),
    setNotify: () => 'granted'
  };
  return {
    native, calls, cancelled, pendingStarts, pendingSends,
    get statusCalls() { return statusCalls; },
    setApp: x => { app = x; },
    resolveStart(result = {}) {
      const pending = pendingStarts.shift();
      assert.ok(pending, 'native start is pending');
      const reply = { ok: true, active: true, connected: true, editor: pending.body.editor, model: pending.body.model, provider: pending.body.provider, ...result };
      if (reply.active === true && !pending.cancelled) activeSession = { editor: reply.editor, model: reply.model, provider: reply.provider };
      deliver(pending.id, reply);
      return pending;
    },
    resolveSend(result = { ok: true, text: 'Task finished.' }) {
      const pending = pendingSends.shift();
      assert.ok(pending, 'backend phone task is pending');
      activeSession = null;
      deliver(pending.id, result);
      return pending;
    }
  };
}

async function openPhone(app, h) {
  h.setApp(app);
  await wait(20);
  app.App.show('settings');
  app.document.querySelector('[aria-label="Phone control"]').click();
  await wait(20);
  const dialog = app.document.querySelector('[role="dialog"][aria-label="Phone control"]');
  assert.ok(dialog, 'Phone control dialog');
  return dialog;
}

function chooseModel(dialog, id) {
  const model = dialog.querySelector('[aria-label="Phone control model"]');
  model.value = id;
  model.dispatchEvent(new dialog.ownerDocument.defaultView.Event('change'));
  return model;
}

test('native phone-control bridge wraps sync methods and the async id/json callback contract', async () => {
  const calls = [];
  const ctx = { window: { AdarshNative: {
    phoneControlStatus: () => JSON.stringify({ ok: true, active: false }),
    phoneControlSettings: () => JSON.stringify({ ok: true, enabled: true }),
    phoneControlStart: (id, json) => calls.push({ id, json: JSON.parse(json) }),
    phoneControlStop: () => JSON.stringify({ ok: true, active: false })
  } }, console, DOMException, setTimeout, clearTimeout };
  vm.createContext(ctx); vm.runInContext(fs.readFileSync(path.join(UI, 'src/js/00-android-bridge.js'), 'utf8'), ctx);
  assert.deepEqual(JSON.parse(JSON.stringify(ctx.window.ADARSH_BACKEND.phoneControlStatus())), { ok: true, active: false });
  assert.deepEqual(JSON.parse(JSON.stringify(ctx.window.ADARSH_BACKEND.phoneControlSettings())), { ok: true, enabled: true });
  const pending = ctx.window.ADARSH_BACKEND.phoneControlStart({ editor: 'capcut', main_model: 'registry:capcut', provider: 'exact-provider' });
  assert.equal(calls.length, 1);
  assert.equal(calls[0].id.startsWith('c'), true);
  assert.deepEqual(calls[0].json, { editor: 'capcut', main_model: 'registry:capcut', provider: 'exact-provider' });
  ctx.window.__adarshResult(calls[0].id, JSON.stringify({ ok: true, active: true, editor: 'capcut', model: 'registry:capcut', provider: 'exact-provider' }), null);
  assert.equal((await pending).active, true);
  assert.deepEqual(JSON.parse(JSON.stringify(ctx.window.ADARSH_BACKEND.phoneControlStop())), { ok: true, active: false });
});

test('old APK/browser remains unsupported without phone-control native methods', t => {
  const app = mount({ native: { status: () => JSON.stringify({ ready: true }) }, settings: { bootAnim: false } });
  t.after(() => app.close());
  app.App.show('settings');
  assert.equal([...app.document.querySelectorAll('button')].some(b => /Phone control/.test(text(b))), false);
});

test('Phone control sends native model, keeps backend main_model, and refreshes inactive state after completion', async t => {
  const h = nativeHarness({ models: [{ id: 'registry:native-model', name: 'Native model', provider: 'native-provider', ready: true }] });
  const app = mount({ native: h.native, settings: { bootAnim: false, mainModel: 'registry:native-model', mainModelName: 'Saved display name' } });
  t.after(() => app.close());
  const dialog = await openPhone(app, h);
  const share = dialog.querySelector('[aria-label="Allow editor screen sharing"]');
  const screenshots = dialog.querySelector('[aria-label="Allow optional screenshots"]');
  assert.equal(share.checked, false);
  assert.equal(screenshots.checked, false);
  dialog.querySelector('[aria-label="Phone task"]').value = 'Trim the intro and export';
  const run = [...dialog.querySelectorAll('button')].find(b => text(b) === 'Run task');
  run.click();
  await wait(0);
  assert.equal(h.calls.some(x => x.kind === 'start'), false, 'screen sharing consent is required before native confirmation');
  share.checked = true;
  run.click();
  await wait(0);
  const start = h.calls.find(x => x.kind === 'start');
  assert.deepEqual(start.body, { editor: 'capcut', model: 'registry:native-model', provider: 'native-provider', share_screen: true, screenshots: false });
  for (const selector of ['[aria-label="Phone task"]', '[aria-label="Phone editor"]', '[aria-label="Phone control model"]', '[aria-label="Allow editor screen sharing"]', '[aria-label="Allow optional screenshots"]']) {
    assert.equal(dialog.querySelector(selector).disabled, true, selector + ' disabled during native confirmation');
  }
  h.resolveStart();
  await wait(0);
  const send = h.calls.find(x => x.kind === 'send' && x.body.phone_control);
  assert.ok(send, 'backend task request sent after native confirmation');
  assert.deepEqual(send.body.phone_control, { task: 'Trim the intro and export', editor: 'capcut', max_steps: 30 });
  assert.equal(send.body.main_model, 'registry:native-model');
  app.window.__adarshProgress(send.id, 'Python progress string');
  assert.match(text(dialog), /Python progress string/);
  h.resolveSend();
  await wait(0);
  assert.equal(h.statusCalls > 1, true, 'completion re-reads native status');
  assert.equal(dialog.querySelector('[aria-label="Phone task"]').disabled, false, 'task enabled after native auto-stop');
  assert.equal([...dialog.querySelectorAll('button')].find(b => text(b) === 'Stop').hidden, true, 'stop hidden after native auto-stop');
});

test('Phone control leaves the model select blank when no saved alias is ready', async t => {
  const h = nativeHarness({ models: [
    { id: 'registry:first-ready', name: 'First ready', provider: 'first-provider', ready: true },
    { id: 'registry:unavailable', name: 'Unavailable', provider: 'other-provider', ready: false }
  ] });
  const app = mount({ native: h.native, settings: { bootAnim: false } });
  t.after(() => app.close());
  const dialog = await openPhone(app, h);
  const model = dialog.querySelector('[aria-label="Phone control model"]');
  assert.equal(model.value, '');
  assert.equal(model.options[0].value, '');
  assert.match(text(dialog), /no fallback is selected automatically/i);
});

test('Stop cancels pending native confirmation, prevents late dispatch, and blocks a new run until it settles', async t => {
  const h = nativeHarness();
  const app = mount({ native: h.native, settings: { bootAnim: false, mainModel: 'registry:native-model' } });
  t.after(() => app.close());
  const dialog = await openPhone(app, h);
  dialog.querySelector('[aria-label="Phone task"]').value = 'Keep running until stopped';
  dialog.querySelector('[aria-label="Allow editor screen sharing"]').checked = true;
  chooseModel(dialog, 'registry:native-model');
  const run = [...dialog.querySelectorAll('button')].find(b => text(b) === 'Run task');
  run.click();
  await wait(0);
  assert.equal(run.disabled, true);
  assert.equal(dialog.querySelector('[aria-label="Phone task"]').disabled, true);
  [...dialog.querySelectorAll('button')].find(b => text(b) === 'Stop').click();
  assert.equal(h.calls.some(x => x.kind === 'stop'), true);
  assert.equal(h.calls.some(x => x.kind === 'send' && x.body.phone_control), false);
  assert.equal(run.disabled, true, 'a second run is blocked while the cancelled start promise is pending');
  h.resolveStart();
  await wait(0);
  assert.equal(h.calls.some(x => x.kind === 'send' && x.body.phone_control), false, 'late native confirmation does not dispatch a task');
  assert.equal(run.disabled, false, 'new run is allowed only after the old confirmation settles');
  run.click();
  await wait(0);
  assert.equal(h.calls.filter(x => x.kind === 'start').length, 2);
  h.resolveStart();
  await wait(0);
  [...dialog.querySelectorAll('button')].find(b => text(b) === 'Stop').click();
});

test('Reopening an active native session uses its editor and model alias and disables choices', async t => {
  const h = nativeHarness({
    session: { editor: 'alight_motion', model: 'registry:native-active', provider: 'active-provider' },
    models: [
      { id: 'registry:first-ready', name: 'First ready', provider: 'first-provider', ready: true },
      { id: 'registry:native-active', name: 'Active native model', provider: 'active-provider', ready: true }
    ]
  });
  const app = mount({ native: h.native, settings: { bootAnim: false, mainModel: 'registry:first-ready' } });
  t.after(() => app.close());
  let dialog = await openPhone(app, h);
  assert.equal(dialog.querySelector('[aria-label="Phone editor"]').value, 'alight_motion');
  assert.equal(dialog.querySelector('[aria-label="Phone control model"]').value, 'registry:native-active');
  assert.equal(dialog.querySelector('[aria-label="Phone control model"]').disabled, true);
  assert.equal(dialog.querySelector('[aria-label="Phone editor"]').disabled, true);
  dialog.querySelector('[aria-label="Close"]').click();
  await wait(0);
  app.document.querySelector('[aria-label="Phone control"]').click();
  await wait(20);
  dialog = app.document.querySelector('[role="dialog"][aria-label="Phone control"]');
  assert.equal(dialog.querySelector('[aria-label="Phone editor"]').value, 'alight_motion');
  assert.equal(dialog.querySelector('[aria-label="Phone control model"]').value, 'registry:native-active');
  assert.equal(dialog.querySelector('[aria-label="Phone control model"]').disabled, true);
});
