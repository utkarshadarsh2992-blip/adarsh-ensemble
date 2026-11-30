'use strict';
/* Focused regressions for streamed chat rendering, retry context, and composer cancellation. */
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
const wait = (ms = 0) => new Promise(resolve => setTimeout(resolve, ms));
async function until(fn, ms = 2500) {
  const end = Date.now() + ms;
  while (!fn()) {
    if (Date.now() > end) throw new Error('timed out waiting for UI request');
    await wait(10);
  }
}

function mount({ route, fileReader, savedState } = {}) {
  const dom = new JSDOM(INDEX, { url: 'https://appassets.androidplatform.net/assets/index.html', runScripts: 'outside-only', pretendToBeVisual: true });
  const w = dom.window;
  w.matchMedia = () => ({ matches: false, addListener() {}, removeListener() {}, addEventListener() {}, removeEventListener() {} });
  w.scrollTo = () => {};
  w.HTMLElement.prototype.scrollTo = () => {};
  w.requestAnimationFrame = cb => { cb(Date.now()); return 1; };
  if (!w.crypto?.subtle) Object.defineProperty(w, 'crypto', { configurable: true, value: webcrypto });
  w.TextEncoder = TextEncoder; w.TextDecoder = TextDecoder;
  w.navigator.vibrate = () => true;
  w.fetch = async () => { throw new Error('network disabled in test'); };
  w.console = console;
  if (fileReader) w.FileReader = fileReader;
  if (savedState) w.localStorage.setItem('adarsh.ui.v3', JSON.stringify(savedState));
  w.ADARSH_BACKEND = {
    async send(req, options = {}) { return route ? route(req, options) : { type: 'text', text: 'ok' }; },
    async ping() { return { ok: true }; }
  };
  const ctx = dom.getInternalVMContext();
  for (const file of ORDER) new vm.Script(fs.readFileSync(path.join(UI, 'src', file), 'utf8'), { filename: file }).runInContext(ctx);
  new vm.Script('globalThis.TEST = { S, Chat, App };').runInContext(ctx);
  return { dom, window: w, document: w.document, ...w.TEST, close: () => dom.window.close() };
}

async function waitForIdle(app) {
  await until(() => !app.Chat.isBusy());
}

async function triggerRetry(app, requests, firstRequest) {
  await until(() => requests.length === 1);
  await waitForIdle(app);
  const retry = app.document.querySelector('.msg[data-id] .actions button[aria-label="Retry"]');
  assert.ok(retry, 'retry control appears on the completed follow-up');
  retry.click();
  await until(() => requests.length === 2);
  await waitForIdle(app);
  assert.equal(requests[1].text, firstRequest.text, 'retry reuses the exact follow-up prompt');
  return requests[1];
}

test('audit-v2-render: streamed text and collapsed extras catch up after navigating away', async t => {
  const app = mount(); t.after(() => app.close());
  const answer = 'A streamed reply should finish while another screen is open.';
  app.Chat.push({
    type: 'text', text: answer,
    learn: { concept: 'GPU', words: [{ w: 'GPU', m: 'graphics processor' }], checks: [{ kind: 'fill', q: 'What is VRAM?', answer: 'video memory' }] },
    truth: { claims: [{ c: 'g = 9.8', v: 'ok', why: '' }], basis: 'model', ok: 1, shak: 0, galat: 0 }
  });
  app.App.show('settings');
  await wait(1200);
  app.App.show('chat');
  const prose = app.document.querySelector('#v-chat .msg[data-id] > .prose');
  assert.ok(prose, 'the answer body remains mounted');
  assert.equal(prose.textContent, answer, 'the visible answer catches up to the stored completed text');
  assert.ok(app.document.querySelector('.lcheck'), 'the CHECK card appears after completion');
  assert.ok(app.document.querySelector('.lwords'), 'the vocabulary card appears after completion');
  assert.ok(app.document.querySelector('.fcheck'), 'the fact-check card appears after completion');
});

test('audit-v2-render: retrying a structured-question follow-up preserves prompt and answer metadata', async t => {
  const requests = [];
  const app = mount({ route: async req => { requests.push(req); return { type: 'text', text: 'Follow-up answer.' }; } });
  t.after(() => app.close());
  app.Chat.push({ type: 'ask', id: 'ask-audit', questions: [{ header: 'Choice', question: 'Pick one', options: [{ label: 'A' }], allowOther: false }] });
  app.document.querySelector('.ask .opt').click();
  app.document.querySelector('.ask-foot .btn.pri').click();
  await until(() => requests.length === 1);
  const retry = await triggerRetry(app, requests, requests[0]);
  assert.deepEqual(JSON.parse(JSON.stringify(retry.meta.answer)), {
    askId: 'ask-audit', answers: [{ header: 'Choice', question: 'Pick one', answer: 'A' }], skipped: false
  });
});

test('audit-v2-render: retrying an approval follow-up preserves the original decision metadata', async t => {
  const requests = [];
  const app = mount({ route: async req => { requests.push(req); return { type: 'text', text: 'Approval follow-up.' }; } });
  t.after(() => app.close());
  app.Chat.push({ type: 'approve', id: 'approval-audit', title: 'Run check', detail: 'Local test action', risk: 'low' });
  app.document.querySelector('.approve .btn.pri').click();
  await until(() => requests.length === 1);
  const retry = await triggerRetry(app, requests, requests[0]);
  assert.equal(retry.meta.approval.id, 'approval-audit');
  assert.equal(retry.meta.approval.decision, 'allow');
});

test('audit-v2-render: structured-question Retry context survives a simulated app reload', async t => {
  const firstRequests = [];
  const first = mount({ route: async req => { firstRequests.push(req); return { type: 'text', text: 'Saved follow-up.' }; } });
  t.after(() => first.close());
  first.Chat.push({ type: 'ask', id: 'ask-reload', questions: [{ header: 'Choice', question: 'Pick one', options: [{ label: 'B' }], allowOther: false }] });
  first.document.querySelector('.ask .opt').click();
  first.document.querySelector('.ask-foot .btn.pri').click();
  await until(() => firstRequests.length === 1);
  await waitForIdle(first);
  await wait(300); // allow the debounced local save to complete
  const saved = JSON.parse(first.window.localStorage.getItem('adarsh.ui.v3'));

  const retried = [];
  const second = mount({ savedState: saved, route: async req => { retried.push(req); return { type: 'text', text: 'Retried follow-up.' }; } });
  t.after(() => second.close());
  const retry = second.document.querySelector('.msg[data-id] .actions button[aria-label="Retry"]');
  assert.ok(retry, 'the saved answer still exposes Retry');
  retry.click();
  await until(() => retried.length === 1);
  await waitForIdle(second);
  assert.equal(retried[0].text, firstRequests[0].text);
  assert.deepEqual(JSON.parse(JSON.stringify(retried[0].meta.answer)), JSON.parse(JSON.stringify(firstRequests[0].meta.answer)));
});

test('audit-v2-render: Stop cancels while attachment bytes are still being read', async t => {
  class PendingFileReader { readAsDataURL() {} }
  const sent = [];
  const app = mount({ fileReader: PendingFileReader, route: async req => { sent.push(req); return { type: 'text', text: 'unexpected' }; } });
  t.after(() => app.close());
  app.Chat.addFile({ name: 'waiting.txt', type: 'text/plain', size: 4 });
  app.Chat.setDraft('Read this file');
  const sending = app.Chat.submit();
  assert.equal(app.Chat.isBusy(), true);
  app.document.querySelector('#v-chat .send').click();
  await Promise.race([sending, wait(300).then(() => { throw new Error('Stop did not release the pending send'); })]);
  assert.equal(app.Chat.isBusy(), false, 'the composer returns to idle');
  assert.equal(sent.length, 0, 'no request reaches the backend after cancellation');
  assert.equal(app.document.querySelector('#v-chat .send').getAttribute('aria-label'), 'Send');
});
