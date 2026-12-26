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
const tick = () => new Promise(resolve => setTimeout(resolve, 0));
function mount(native) {
  const dom = new JSDOM(INDEX, { url: 'https://appassets.androidplatform.net/assets/index.html', runScripts: 'outside-only', pretendToBeVisual: true });
  const w = dom.window;
  w.matchMedia = () => ({ matches: false, addListener() {}, removeListener() {}, addEventListener() {}, removeEventListener() {} });
  w.scrollTo = () => {}; w.HTMLElement.prototype.scrollTo = () => {};
  w.requestAnimationFrame = cb => { cb(Date.now()); return 1; };
  if (!w.crypto?.subtle) Object.defineProperty(w, 'crypto', { configurable: true, value: webcrypto });
  w.TextEncoder = TextEncoder; w.TextDecoder = TextDecoder; w.navigator.vibrate = () => true;
  w.fetch = async () => { throw new Error('network forbidden'); };
  const calls = [];
  w.ADARSH_BACKEND = { native, async send() { return { type: 'text', text: 'ok' }; }, async ping() { return { ok: true }; },
    async socialCall(op) { calls.push(op); return op.op === 'drafts' ? { ok: true, drafts: [] } : { ok: true, accounts: { instagram: { connected: false, status: 'disconnected' }, youtube: { connected: true, identity: { title: 'Verified test channel' } } } }; },
    async socialConnect(platform) { calls.push({ connect: platform }); return { ok: true }; },
    async socialDisconnect(platform) { calls.push({ disconnect: platform }); return { ok: true }; },
    async socialReview(actionId) { calls.push({ review: actionId }); return { ok: false, status: 'BLOCKED' }; } };
  const ctx = dom.getInternalVMContext();
  for (const file of ORDER) new vm.Script(fs.readFileSync(path.join(UI, 'src', file), 'utf8')).runInContext(ctx);
  vm.runInContext('globalThis.TEST = { App, Backend, S };', ctx);
  w.TEST.App.show('settings');
  const button = [...w.document.querySelectorAll('button')].find(x => x.textContent.includes('Instagram & YouTube accounts'));
  assert.ok(button); button.click();
  return { dom, w, calls, ...w.TEST, close() { dom.window.close(); } };
}

test('Settings account sheet shows verified identity, not a fake connected account', async () => {
  const app = mount(true);
  try {
    await tick();
    const sheet = app.w.document.querySelector('.shade');
    assert.match(sheet.textContent, /Instagram/);
    assert.match(sheet.textContent, /disconnected/);
    assert.match(sheet.textContent, /Verified test channel/);
    assert.equal(sheet.querySelectorAll('input[type=password]').length, 0);
    assert.equal(app.calls.filter(x => x.op === 'status').length, 1);
    assert.ok(!app.w.localStorage.getItem('adarsh.ui.v3')?.includes('Verified test channel'));
  } finally { app.close(); }
});

test('Connect requests a native token dialog and never stores credentials in UI settings', async () => {
  const app = mount(true);
  try {
    await tick();
    [...app.w.document.querySelectorAll('.shade button')].find(x => x.textContent === 'Connect token').click();
    await tick();
    assert.deepEqual(app.calls.find(x => x.connect), { connect: 'instagram' });
    assert.ok(!JSON.stringify(app.S.settings).includes('access_token'));
  } finally { app.close(); }
});

test('Browser preview does not forward account requests to an HTTP backend', async () => {
  const app = mount(false);
  try {
    await tick();
    assert.match(app.w.document.querySelector('.shade').textContent, /Android app only/);
    assert.equal(app.calls.length, 0);
    const out = await app.Backend.socialConnect('youtube');
    assert.equal(out.ok, false);
    assert.equal(app.calls.length, 0);
  } finally { app.close(); }
});

test('Native social dialog transport has no Controller 20-second timer or token argument', async () => {
  let called, context;
  const timers = [];
  const N = { socialConnect(id, platform) { called = { id, platform }; } };
  context = { window: { AdarshNative: N }, console, Date, JSON, Promise, DOMException, setTimeout(fn, ms) { timers.push(ms); return 1; }, clearTimeout() {} };
  vm.createContext(context);
  vm.runInContext(fs.readFileSync(path.join(UI, 'src/js/00-android-bridge.js'), 'utf8'), context);
  const pending = context.window.ADARSH_BACKEND.socialConnect('youtube');
  assert.equal(called.platform, 'youtube');
  assert.deepEqual(timers, []);
  context.window.__adarshResult(called.id, '{"ok":true}', null);
  assert.equal((await pending).ok, true);
});

test('Native bridge offers only a review dialog, not a callable direct-publish approval', () => {
  const source = fs.readFileSync(path.join(UI, '../android/app/src/main/java/app/adarsh/ensemble/AdarshBridge.kt'), 'utf8');
  assert.match(source, /fun socialReview/);
  assert.ok(!/@JavascriptInterface\s+fun (?:socialPublish|publish_social_action|approve)/.test(source));
  const ui = fs.readFileSync(path.join(UI, '../android/app/src/main/java/app/adarsh/ensemble/SocialAccountUi.kt'), 'utf8');
  assert.match(ui, /I approve this packet — publish/);
  assert.match(ui, /AWAITING_USER_APPROVAL/);
  assert.match(ui, /FLAG_SECURE/);
});
