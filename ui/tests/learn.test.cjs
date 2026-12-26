'use strict';
/* Change 1.2 (js/03-learn.js): check questions checked on the phone, learned words, Standard 2.9 / 9.2. */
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
const settle = (ms = 0) => new Promise(resolve => setTimeout(resolve, ms));
const text = el => (el?.textContent || '').replace(/\s+/g, ' ').trim();
async function until(fn, ms = 4000) { const end = Date.now() + ms; while (!fn()) { if (Date.now() > end) throw new Error('timed out'); await settle(10); } }

const LEARN = {
  concept: 'Inertia', heavy: true,
  checks: [
    { kind: 'mcq', q: 'Bus ruke to aage kyun girte ho?', options: ['Gravity', 'Inertia', 'Friction'], answer: 1, why: 'Body chalti rehna chahti hai.' },
    { kind: 'fill', q: 'Pehla law kis cheez ka hai?', answer: 'inertia', accept: ['jadatva'], why: 'Law of inertia.' }
  ],
  words: [{ w: 'Inertia', m: 'haalat na badalne ki aadat' }, { w: 'Force', m: 'dhakka ya kheench' }]
};

function mount({ settings, store, reply } = {}) {
  const dom = new JSDOM(INDEX, { url: 'https://appassets.androidplatform.net/assets/index.html', runScripts: 'outside-only', pretendToBeVisual: true });
  const w = dom.window;
  w.matchMedia = () => ({ matches: false, addListener() {}, removeListener() {}, addEventListener() {}, removeEventListener() {} });
  w.scrollTo = () => {};
  w.HTMLElement.prototype.scrollTo = () => {};
  w.requestAnimationFrame = cb => { cb(Date.now()); return 1; };
  if (!w.crypto?.subtle) Object.defineProperty(w, 'crypto', { configurable: true, value: webcrypto });
  w.TextEncoder = TextEncoder;
  w.TextDecoder = TextDecoder;
  w.navigator.vibrate = () => true;
  w.open = () => null;
  w.fetch = async () => { throw new Error('network disabled in test'); };
  w.Notification = undefined;
  w.console = console;
  w.localStorage.setItem('adarsh.ui.v3', JSON.stringify({ ...(store || {}), settings: { ui4: 1, bootAnim: false, ...(settings || {}) } }));
  const sent = [];
  w.ADARSH_BACKEND = {
    async send(req) { sent.push(JSON.parse(JSON.stringify(req))); return typeof reply === 'function' ? reply(req) : (reply || { type: 'text', text: 'ok' }); },
    async ping() { return { ok: true, label: 'test' }; }
  };
  const ctx = dom.getInternalVMContext();
  for (const file of ORDER) new vm.Script(fs.readFileSync(path.join(UI, 'src', file), 'utf8'), { filename: path.join(UI, 'src', file) }).runInContext(ctx);
  new vm.Script('globalThis.TEST = { S, Chat, Learn, Modes, App, SourceReview, Backend, Bus };').runInContext(ctx);
  return { dom, window: w, document: w.document, sent, ...w.TEST, close: () => dom.window.close() };
}
const stdReply = () => ({ type: 'text', text: 'Inertia (jadatva) matlab...', std: '2.9', learn: JSON.parse(JSON.stringify(LEARN)), deeper: { q: 'Inertia kya hai?' } });

test('answer checking is local: MCQ index, fill-in spellings, numbers and short phrases', () => {
  const app = mount();
  try {
    const { Learn } = app;
    assert.equal(Learn.isRight(LEARN.checks[0], 1), true);
    assert.equal(Learn.isRight(LEARN.checks[0], 0), false);
    assert.equal(Learn.isRight(LEARN.checks[1], ' INERTIA '), true);
    assert.equal(Learn.isRight(LEARN.checks[1], 'jadatva'), true);
    assert.equal(Learn.isRight(LEARN.checks[1], 'inertia hai'), true);
    assert.equal(Learn.isRight(LEARN.checks[1], 'momentum'), false);
    assert.equal(Learn.isRight(LEARN.checks[1], ''), false);
    const n = { kind: 'fill', answer: '9.8', accept: [] };
    assert.equal(Learn.isRight(n, '9.81'), true);
    assert.equal(Learn.isRight(n, '12'), false);
    assert.equal(Learn.same('गुरुत्वाकर्षण', 'गुरुत्वाकर्षण'), true);   /* Devanagari matras are kept */
    assert.equal(Learn.same('गुरु', 'गुरुत्वाकर्षण'), false);
  } finally { app.close(); }
});

test('Standard request carries the style and the learned words; reply words are saved at once', async () => {
  const app = mount({ settings: { stdStyle: '9.2' }, store: { vocab: [{ id: 'w1', w: 'Mass', m: 'maal', ts: 5 }] }, reply: stdReply });
  try {
    await app.Chat.submit('Inertia kya hai?');
    await until(() => app.sent.length === 1 && !app.Chat.isBusy());
    const req = app.sent[0];
    assert.equal(req.reply.std, '9.2');
    assert.equal(req.learn.known.join(','), 'Mass');
    assert.equal(req.learn.checks, true);
    assert.equal(app.S.vocab.map(x => x.w).sort().join(','), 'Force,Inertia,Mass');
    await until(() => app.document.querySelector('.lwords')); // optional learning cards follow the typed answer
    const words = app.document.querySelector('.lwords');
    assert.match(text(words), /NAYE SHABD.*Inertia · Force/);
  } finally { app.close(); }
});

test('CHECK starts collapsed, opens only on tap and remembers expansion through local answer redraws', async () => {
  const app = mount({ reply: stdReply });
  try {
    await app.Chat.submit('Inertia kya hai?');
    await until(() => !app.Chat.isBusy() && app.document.querySelector('.lcheck'));
    const card = () => app.document.querySelector('.lcheck');
    assert.equal(card().tagName, 'DETAILS');
    assert.equal(card().open, false, 'a new answer must not expand its quiz');
    assert.equal(card().firstElementChild.tagName, 'SUMMARY');
    card().querySelector('summary').click();
    assert.equal(card().open, true, 'summary tap expands the retained quiz');
    card().querySelector('.lc-opt').click();
    assert.equal(card().open, true, 'checking an answer must not collapse the quiz');
    card().querySelector('summary').click();
    assert.equal(card().open, false, 'second summary tap collapses the quiz');
    await app.Chat.submit('Force kya hai?');
    await until(() => !app.Chat.isBusy() && app.document.querySelectorAll('.lcheck').length === 2);
    assert.ok([...app.document.querySelectorAll('.lcheck')].every(el => !el.open), 'new replies remain independently collapsed');
    assert.equal(app.sent.length, 2, 'disclosure and local checking make no extra model calls');
  } finally { app.close(); }
});

test('check card: MCQ tap and fill-in are checked without any backend call', async () => {
  const app = mount({ reply: stdReply });
  try {
    await app.Chat.submit('Inertia kya hai?');
    await until(() => !app.Chat.isBusy() && app.document.querySelector('.lcheck'));
    const card = () => app.document.querySelector('.lcheck');
    assert.match(text(card().querySelector('.lc-h')), /CHECK.*Inertia.*REASONING.*0\/2/);
    card().querySelector('summary').click();
    assert.equal(card().open, true);
    const wrong = [...card().querySelectorAll('.lc-opt')][0];
    wrong.click();
    assert.ok(card().querySelector('.lc-opt.wrong') && card().querySelector('.lc-opt.right'));
    assert.match(text(card()), /Galat\. Kyun: Body chalti rehna chahti hai\./);
    const inp = card().querySelector('.lc-in');
    inp.value = 'Jadatva'; inp.dispatchEvent(new app.window.Event('input'));
    card().querySelector('.lc-go').click();
    assert.match(text(card().querySelector('.lc-h')), /1\/2/);
    assert.match(text(card()), /Tumhara: Jadatva/);
    assert.equal(app.sent.length, 1, 'checking never calls the backend');
    assert.equal(app.S.learnLog.length, 2);
    assert.equal(app.S.learnLog.map(x => x.ok).sort().join(','), 'false,true');
  } finally { app.close(); }
});

test('no "Gehrai mein jao" / "Samajh gaya" buttons under a Standard 2.9 answer', async () => {
  const app = mount({ settings: { mode: 'standard', stdStyle: '2.9' }, reply: stdReply });
  try {
    await app.Chat.submit('Inertia kya hai?');
    await until(() => !app.Chat.isBusy() && app.document.querySelector('.msg'));
    assert.equal(app.document.querySelector('.ldeep'), null);
    assert.doesNotMatch(app.document.body.textContent, /Gehrai mein jao|Samajh gaya/);
  } finally { app.close(); }
});

test('main chat picker shows both primary Qwens, hosted content agents, and no Open Models route', async () => {
  const app = mount({ reply: req => req.main_models
    ? { ok: true, models: [
      { id: 'own-qwen27', name: 'Qwen 3.8 27B', provider: 'qwen27', ready: true, primary: true },
      { id: 'own-qwen35', name: 'Qwen 3.6 35B', provider: 'qwen35', ready: true, primary: true },
      { id: 'kimi-k3.1-pro', name: 'kimi-k3.1-pro', provider: 'kimi', ready: true },
      { id: 'gpt-oss-120b', name: 'gpt-oss-120b', provider: 'groq', ready: true },
      { id: 'gemini-3.8-flash', name: 'gemini-3.8-flash', provider: 'gemini', ready: true }
    ] }
    : { type: 'text', text: 'Pinned response.' } });
  try {
    const btn = app.document.querySelector('.modebtn');
    assert.match(text(btn), /Qwen 3.8 27B/);
    app.Modes.open(btn);
    await until(() => app.document.querySelector('.main-model-item'));
    const popup = app.document.querySelector('.main-model-pop');
    assert.match(text(popup), /Primary models/);
    assert.doesNotMatch(text(popup), /Open Models|Physics|Business|Standard 9\.2|Standard 2\.9|gpt-oss-120b/);
    assert.match(text(popup), /Content agents/);
    assert.match(text(popup), /Script writer · Kimi/);
    assert.match(text(popup), /Channel manager · Gemini/);
    assert.equal(app.Modes.list().map(m => m.id).join(','), 'standard');
    const qwen35 = [...popup.querySelectorAll('.main-model-item')].find(el => text(el).includes('Qwen 3.6 35B'));
    qwen35.click();
    assert.equal(app.S.settings.mainModel, 'own-qwen35');
    assert.equal(app.Modes.current().id, 'standard');
    await app.Chat.submit('Explain this simply.');
    await until(() => app.sent.some(req => req.text === 'Explain this simply.') && !app.Chat.isBusy());
    assert.equal(app.sent.find(req => req.text === 'Explain this simply.').main_model, 'own-qwen35');
    assert.ok(app.sent.some(req => req.main_models && req.main_models.op === 'catalog'));
    app.Modes.set('open_models');
    app.App.show('settings');
    [...app.document.querySelectorAll('#v-settings button')].find(b => text(b).includes('Other models')).click();
    await until(() => [...app.document.querySelectorAll('.sheet button')].some(b => text(b).includes('gemini-3.8-flash')));
    [...app.document.querySelectorAll('.sheet button')].find(b => text(b).includes('gemini-3.8-flash')).click();
    assert.equal(app.S.settings.mainModel, 'gemini-3.8-flash');
    assert.equal(app.Modes.current().id, 'standard', 'legacy mode selection stays Standard');
  } finally { app.close(); }
});

test('removed Open Models/offline selections migrate to Standard without deleting local model settings', async () => {
  const app = mount({ settings: { mode: 'open_models', openModelsBackend: 'offline', openModelsOfflineModel: 'local-gguf-keep' } });
  try {
    assert.equal(app.S.settings.mode, 'standard');
    assert.equal(app.S.settings.openModelsBackend, 'offline');
    assert.equal(app.S.settings.openModelsOfflineModel, 'local-gguf-keep');
    assert.equal(app.Modes.current().id, 'standard');
    app.Modes.set('open_models');
    assert.equal(app.Modes.current().id, 'standard');
  } finally { app.close(); }
});

test('content-agent picker rows are disabled until the registry marks them ready', async () => {
  const app = mount({ reply: req => req.main_models
    ? { ok: true, models: [
      { id: 'kimi-k3.1-pro', provider: 'kimi', ready: false, reason: 'disabled' },
      { id: 'gemini-3.8-flash', provider: 'gemini', ready: true }
    ] }
    : { type: 'text', text: 'ok' } });
  try {
    app.Modes.open(app.document.querySelector('.modebtn'));
    await until(() => app.document.querySelectorAll('.main-model-item').length === 2);
    const kimi = [...app.document.querySelectorAll('.main-model-item')].find(x => text(x).includes('Script writer · Kimi'));
    const gemini = [...app.document.querySelectorAll('.main-model-item')].find(x => text(x).includes('Channel manager · Gemini'));
    assert.equal(kimi.disabled, true);
    assert.equal(gemini.disabled, false);
    kimi.click();
    assert.equal(app.S.settings.mainModel, 'own-qwen27');
    gemini.click();
    assert.equal(app.S.settings.mainModel, 'gemini-3.8-flash');
    assert.equal(app.Modes.current().id, 'standard');
  } finally { app.close(); }
});

test('check questions off is sent to the backend; Seekhe shabd sheet adds, finds and deletes', async () => {
  const app = mount({ settings: { checks: false } });
  try {
    await app.Chat.submit('hello there friend');
    await until(() => app.sent.length === 1 && !app.Chat.isBusy());
    assert.equal(app.sent[0].learn.checks, false);
    app.Learn.vocabSheet();
    const sh = app.document.querySelector('.sheet');
    const [word, meaning] = sh.querySelectorAll('.frow input');
    word.value = 'Orbit'; meaning.value = 'gol chakkar ka raasta';
    [...sh.querySelectorAll('button')].find(b => text(b) === 'Save word').click();
    assert.equal(app.S.vocab.map(x => x.w).join(','), 'Orbit');
    assert.match(text(sh), /1 shabd/);
    word.value = 'orbit';
    [...sh.querySelectorAll('button')].find(b => text(b) === 'Save word').click();
    assert.equal(app.S.vocab.length, 1, 'no duplicates, case-insensitive');
    sh.querySelector('.lvocab button[aria-label="Delete Orbit"]').click();
    assert.equal(app.S.vocab.length, 0);
  } finally { app.close(); }
});

test('learned-word sheet keeps long definitions in non-shrinking, wrapped rows', () => {
  const meaning = 'checking payment info before service use · cloud GPU providers require payment and availability varies by region';
  const app = mount({ store: { vocab: [
    { id: 'long-1', w: 'Cloud GPU', m: meaning, src: 'Inertia', ts: 2 },
    { id: 'long-2', w: 'GPU memory', m: 'VRAM size of a graphics card · high-memory GPU availability on inference platforms', src: 'Inertia', ts: 1 }
  ] } });
  try {
    app.Learn.vocabSheet();
    const rows = [...app.document.querySelectorAll('.lvocab>.item')];
    assert.equal(rows.length, 2);
    assert.equal(rows[0].querySelector('.t>b').textContent, 'Cloud GPU');
    assert.match(rows[0].querySelector('.t>small').textContent, /checking payment info.*region/);
    assert.equal(rows[1].querySelector('.t>b').textContent, 'GPU memory');
    assert.match(rows[1].querySelector('.t>small').textContent, /VRAM size.*platforms/);
    const css = fs.readFileSync(path.join(UI, 'src/css/learn.css'), 'utf8');
    assert.match(css, /\.lvocab\s*\{\s*flex:\s*0\s+0\s+auto/);
    assert.match(css, /\.lvocab\s+\.item\s*\{[^}]*flex:\s*0\s+0\s+auto/);
    assert.match(css, /\.lvocab\s+\.item>\.t>small\s*\{[^}]*white-space:\s*normal[^}]*overflow-wrap:\s*anywhere/);
  } finally { app.close(); }
});

test('backup import keeps learned words typed and capped', () => {
  const app = mount();
  try {
    const out = app.Learn.cleanImport({ vocab: [{ w: 'Force', m: 'push' }, { w: 'force', m: 'dup' }, { w: '', m: 'x' }, 'bad', { w: 'x'.repeat(90), m: 7 }], learnLog: [{ ts: 1, ok: 'yes', q: 'q' }] });
    assert.equal(out.vocab.map(x => x.w.length).join(','), '5,40');
    assert.equal(out.learnLog[0].ok, false);
  } finally { app.close(); }
});

test('source review shows real chunk coverage and grounded untested proposals', async () => {
  const result = { ok: true, status: 'partial', snapshot: 'abcdef123456', reviewedChunks: 2, totalChunks: 7,
    findings: 1, failures: 1, auditComplete: false, reports: [{ file: 'chat_adapter.py', line: 42,
      severity: 'high', model: 'own-qwen35', evidence: 'return value', proposal: 'Validate the value first.' }] };
  const app = mount({ reply: req => req.source_review ? result : { type: 'text', text: 'ok' } });
  try {
    app.App.show('settings');
    [...app.document.querySelectorAll('#v-settings button')].find(b => text(b).includes('App source review')).click();
    await until(() => text(app.document.querySelector('.sheet')).includes('Validate the value first.'));
    const report = text(app.document.querySelector('.sheet'));
    assert.match(report, /partial · 2\/7 chunks · abcdef12/);
    assert.match(report, /chat_adapter.py:42.*own-qwen35.*return value.*Validate the value first/);
    assert.match(report, /untested.*Partial scan; not a complete audit/);
    [...app.document.querySelectorAll('.sheet button')].find(b => text(b) === 'Run review now').click();
    await until(() => app.sent.some(req => req.source_review?.op === 'run'));
    assert.equal(app.sent.find(req => req.source_review?.op === 'run').source_review.automatic, false);
    assert.ok(app.sent.filter(req => req.source_review).every(req => !req.text && !req.history && !req.app_context && !req.philosophy));
  } finally { app.close(); }
});

test('automatic source review starts on backend ready schema and stops for chat activity', async () => {
  let runSignal;
  const app = mount();
  try {
    app.window.ADARSH_BACKEND.native = true;
    app.window.ADARSH_BACKEND.send = (req, options) => {
      app.sent.push(req);
      if (req.source_review?.op === 'status') return Promise.resolve({ ok: true, status: 'ready', reviewed: 0, total: 4, snapshot: 'revision1' });
      if (req.source_review?.op === 'run') {
        runSignal = options.signal;
        return new Promise((resolve, reject) => options.signal.addEventListener('abort', () => reject(new app.window.DOMException('Aborted', 'AbortError')), { once: true }));
      }
      return Promise.resolve({ type: 'text', text: 'ok' });
    };
    app.SourceReview.startup();
    await until(() => runSignal, 3500);
    assert.equal(app.sent.find(req => req.source_review?.op === 'run').source_review.automatic, true);
    app.Bus.emit('busy', true);
    await until(() => app.SourceReview.cached()?.status === 'cancelled');
    assert.equal(runSignal.aborted, true);
    app.SourceReview.startup();
    await settle(20);
    assert.equal(app.sent.filter(req => req.source_review?.op === 'run').length, 1, 'one automatic attempt per session');
  } finally { app.close(); }
});

test('automatic source review is never started while disabled or app-locked', async () => {
  const app = mount({ settings: { autoCodeReview: false } });
  try {
    app.window.ADARSH_BACKEND.native = true;
    app.SourceReview.startup();
    app.S.settings.autoCodeReview = true;
    app.document.querySelector('#lock').hidden = false;
    app.SourceReview.startup();
    await settle(2300);
    assert.equal(app.sent.filter(req => req.source_review).length, 0);
  } finally { app.close(); }
});
