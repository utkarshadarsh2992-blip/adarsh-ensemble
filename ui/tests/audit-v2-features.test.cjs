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
async function until(fn, timeout = 2000) {
  const end = Date.now() + timeout;
  while (!fn()) {
    if (Date.now() > end) throw new Error('timed out waiting for mock UI state');
    await wait(5);
  }
}

function mount({ settings = {}, native = {} } = {}) {
  const dom = new JSDOM(INDEX, { url: 'https://appassets.androidplatform.net/assets/index.html', runScripts: 'outside-only', pretendToBeVisual: true });
  const w = dom.window;
  w.matchMedia = () => ({ matches: false, addListener() {}, removeListener() {}, addEventListener() {}, removeEventListener() {} });
  w.scrollTo = () => {};
  w.HTMLElement.prototype.scrollTo = () => {};
  w.requestAnimationFrame = cb => { cb(Date.now()); return 1; };
  w.cancelAnimationFrame = () => {};
  if (!w.crypto?.subtle) Object.defineProperty(w, 'crypto', { configurable: true, value: webcrypto });
  w.TextEncoder = TextEncoder;
  w.TextDecoder = TextDecoder;
  w.navigator.vibrate = () => true;
  w.open = () => null;
  w.fetch = async () => { throw new Error('network disabled in audit test'); };
  w.Notification = undefined;
  w.console = console;
  w.localStorage.setItem('adarsh.ui.v3', JSON.stringify({ settings: { ui4: 1, bootAnim: false, ...settings } }));
  w.AdarshNative = native;
  const ctx = dom.getInternalVMContext();
  for (const file of ORDER) new vm.Script(fs.readFileSync(path.join(UI, 'src', file), 'utf8'), { filename: path.join(UI, 'src', file) }).runInContext(ctx);
  new vm.Script('globalThis.TEST = { S, App, News, Live, Voice };').runInContext(ctx);
  return { dom, window: w, document: w.document, ...w.TEST, close: () => dom.window.close() };
}

const newsItem = (id, title, region) => ({ id, title, region, tag: 'WORLD', points: [], score: 5, url: '', sources: [] });

test('audit-v2: changing News filter during an in-flight feed load fetches and renders the selected filter', async t => {
  let firstRequest = null;
  const calls = [];
  let w;
  const native = {
    newsStatus: () => JSON.stringify({ configured: true, url: 'https://news.example.test/api' }),
    newsCall(id, json) {
      const body = JSON.parse(json);
      calls.push({ id, body });
      if (body.action === 'list' && !firstRequest) firstRequest = id;
      else if (body.action === 'list') {
        const items = body.filter === 'CN'
          ? [newsItem('cn-1', 'China only story', 'CN')]
          : [newsItem('all-1', 'Unfiltered story', 'WORLD')];
        w.setTimeout(() => w.__adarshNews(id, JSON.stringify({ ok: true, items, more: false })), 0);
      }
      return '{}';
    }
  };
  const app = mount({ native }); w = app.window; t.after(() => app.close());

  app.App.show('news');
  await until(() => firstRequest);
  const china = [...app.document.querySelectorAll('#v-news .nw-chip')].find(el => text(el) === 'China');
  assert.ok(china, 'China filter is available');
  china.click();
  assert.equal(calls.filter(c => c.body.action === 'list').length, 1, 'the original list request is still in flight');

  w.__adarshNews(firstRequest, JSON.stringify({ ok: true, items: [newsItem('us-1', 'Old all-filter story', 'US')], more: false }));
  await until(() => calls.some(c => c.body.action === 'list' && c.body.filter === 'CN'));
  await until(() => text(app.document.querySelector('#v-news .nw-list')).includes('China only story'));
  assert.equal(app.document.querySelectorAll('#v-news .nw-card').length, 1);
  assert.match(text(app.document.querySelector('#v-news .nw-list')), /China only story/);
  assert.doesNotMatch(text(app.document.querySelector('#v-news .nw-list')), /Old all-filter story/);
});

function liveNative({ stateDelay = 10 } = {}) {
  const calls = { starts: 0, stops: 0 };
  return {
    calls,
    native: {
      liveStart() {
        calls.starts++;
        return JSON.stringify({ ok: true, state: 'connecting', model: 'gemini-3.8-live' });
      },
      liveProbe() {
        setTimeout(() => {
          const ev = JSON.stringify({ type: 'probe', message: 'key ok · HTTP 200' });
          // Dispatch through the current jsdom window supplied after construction.
          if (typeof calls.dispatch === 'function') calls.dispatch(ev);
        }, 0);
        return '{}';
      },
      liveStop() { calls.stops++; return '{}'; },
      liveSwitch() { return JSON.stringify({ ok: true }); },
      liveSendText() { return JSON.stringify({ ok: true }); },
      liveCameraStop() { return JSON.stringify({ ok: true, state: 'off' }); }
    },
    stateDelay
  };
}

function voiceSettings(app) {
  app.App.show('settings');
  const link = [...app.document.querySelectorAll('#v-settings button')].find(el => text(el).includes('Voice & language'));
  assert.ok(link, 'Voice & language settings can be opened');
  link.click();
  const testButton = [...app.document.querySelectorAll('.sheet button')].find(el => text(el) === 'Test');
  assert.ok(testButton, 'Live Test is available when the saved Live switch is on');
  return testButton;
}

test('audit-v2: Settings Live probe result does not replace active Live connection callbacks', async t => {
  const mock = liveNative();
  const app = mount({ settings: { adarshLive: true }, native: mock.native });
  mock.calls.dispatch = encoded => app.window.__adarshLive(JSON.parse(encoded));
  const liveStart = mock.native.liveStart;
  mock.native.liveStart = (...args) => {
    const result = liveStart(...args);
    app.window.setTimeout(() => app.window.__adarshLive({ type: 'state', state: 'listening', model: 'gemini-3.8-live' }), mock.stateDelay);
    return result;
  };
  t.after(() => app.close());

  const testButton = voiceSettings(app);
  testButton.click();
  await until(() => text(app.document.querySelector('.sheet')).includes('key ok'));
  await until(() => text(app.document.querySelector('.sheet')).includes('Live on'));
  assert.match(text(app.document.querySelector('.sheet')), /key ok.*Live on|Live on.*key ok/);
});

test('audit-v2: an old Settings Live-test timeout does not stop a newer foreground voice session', async t => {
  const mock = liveNative();
  const app = mount({ settings: { adarshLive: true }, native: mock.native });
  mock.calls.dispatch = encoded => app.window.__adarshLive(JSON.parse(encoded));
  const liveStart = mock.native.liveStart;
  mock.native.liveStart = (...args) => {
    const result = liveStart(...args);
    app.window.setTimeout(() => app.window.__adarshLive({ type: 'state', state: 'listening', model: 'gemini-3.8-live' }), 5);
    return result;
  };
  const originalTimeout = app.window.setTimeout.bind(app.window);
  app.window.setTimeout = (fn, ms, ...args) => originalTimeout(fn, ms === 8000 ? 40 : ms, ...args);
  t.after(() => app.close());

  voiceSettings(app).click();
  await until(() => mock.calls.starts === 1);
  app.Voice.open();
  await until(() => mock.calls.starts === 2);
  await wait(80);
  assert.equal(mock.calls.stops, 0, 'the Settings test timer must only close the session it started');
  assert.equal(app.Voice.isOpen, true, 'the newer foreground voice session remains open');
});
