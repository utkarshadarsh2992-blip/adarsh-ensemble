'use strict';
/* Answer UI: delegated copy affordances and structured markdown behavior. */
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const { webcrypto } = require('node:crypto');
const { JSDOM } = require('jsdom');
const UI = path.resolve(__dirname, '..');
const INDEX = fs.readFileSync(path.join(UI, 'src/index.html'), 'utf8');
const APP_CSS = fs.readFileSync(path.join(UI, 'src/css/app.css'), 'utf8');
const ORDER = [...INDEX.matchAll(/<script\s+src="([^"]+)"\s*><\/script>/g)].map(m => m[1]);
const wait = (ms = 0) => new Promise(resolve => setTimeout(resolve, ms));
const text = el => (el?.textContent || '').replace(/\s+/g, ' ').trim();

function mount() {
  const dom = new JSDOM(INDEX, { url: 'https://appassets.androidplatform.net/assets/index.html', runScripts: 'outside-only', pretendToBeVisual: true });
  const w = dom.window;
  let copied = null;
  w.matchMedia = () => ({ matches: false, addListener() {}, removeListener() {}, addEventListener() {}, removeEventListener() {} });
  w.scrollTo = () => {};
  w.HTMLElement.prototype.scrollTo = () => {};
  w.requestAnimationFrame = cb => { cb(Date.now()); return 1; };
  if (!w.crypto?.subtle) Object.defineProperty(w, 'crypto', { configurable: true, value: webcrypto });
  w.TextEncoder = TextEncoder; w.TextDecoder = TextDecoder;
  w.navigator.vibrate = () => true;
  Object.defineProperty(w.navigator, 'clipboard', { configurable: true, value: { writeText: async value => { copied = value; } } });
  w.fetch = async () => { throw new Error('network disabled in test'); };
  w.console = console;
  w.ADARSH_BACKEND = { async send() { return { type: 'text', text: 'ok' }; }, async ping() { return { ok: true }; } };
  const ctx = dom.getInternalVMContext();
  for (const file of ORDER) new vm.Script(fs.readFileSync(path.join(UI, 'src', file), 'utf8'), { filename: file }).runInContext(ctx);
  new vm.Script('globalThis.TEST = { S, Chat, md, plainText, sectionText };').runInContext(ctx);
  return { dom, window: w, document: w.document, get copied() { return copied; }, ...w.TEST, close: () => dom.window.close() };
}

function addToThread(app, node) {
  app.document.querySelector('#v-chat .col').append(node);
  return node;
}

test('tapping a user bubble shows one pill and copies the exact question', async t => {
  const app = mount(); t.after(() => app.close());
  const question = '  Sir, exact line\nwith spacing?  ';
  app.S.chats = [{ id: 'c1', title: 'Question', ts: 1, msgs: [{ id: 'u1', role: 'user', text: question, ts: 1 }] }];
  app.S.cur = 'c1'; app.Chat.renderThread();
  const bubble = app.document.querySelector('.bubble');
  assert.equal(bubble.getAttribute('role'), 'button');
  assert.equal(bubble.getAttribute('aria-label'), 'Copy question');
  bubble.click();
  const pill = app.document.querySelector('.copy-popover');
  assert.ok(pill && !pill.hidden, 'copy pill is visible');
  bubble.click();
  assert.ok(app.document.querySelector('.copy-popover').hidden, 'second tap hides the pill');
  bubble.click();
  pill.click(); await wait();
  assert.equal(app.copied, question);
  assert.match(text(app.document.querySelector('.toast')), /^Copied$/);
});

test('section extraction keeps heading, bullets, tab-separated tables, and code', t => {
  const app = mount(); t.after(() => app.close());
  const root = app.md('## Plan\n\nIntro line.\n\n- First\n- Second\n\n| Name | Value |\n| --- | --- |\n| A | 1 |\n\n```js\nconst x = 1;\n```\n\n## Next\n\nDo not include this.');
  const heading = root.querySelector('.answer-heading');
  assert.equal(app.sectionText(heading), 'Plan\nIntro line.\n- First\n- Second\nName\tValue\nA\t1\nconst x = 1;');
  assert.equal(app.plainText(root.querySelector('.copy-list ul')), '- First\n- Second');
  assert.equal(app.plainText(root.querySelector('.mdtable')), 'Name\tValue\nA\t1');
});

test('long answer primitives stay contained while code, tables, and display math keep their scrollers', t => {
  const app = mount(); t.after(() => app.close());
  const long = 'https://example.test/' + 'x'.repeat(320);
  const root = app.md([
    '# ' + long,
    '',
    'Inline formula $' + 'x'.repeat(180) + '$ stays in the prose width.',
    '',
    '| Header ' + long + ' | Value |',
    '| --- | --- |',
    '| cell | 1 |',
    '',
    '```js',
    'const longToken = "' + 'y'.repeat(320) + '";',
    '```',
    '',
    '$$' + 'z'.repeat(180) + '$$'
  ].join('\n'));
  assert.ok(root.querySelector('.answer-heading'));
  assert.ok(root.querySelector('.math'));
  assert.ok(root.querySelector('.mdtable'));
  assert.ok(root.querySelector('.codeblock pre'));
  assert.ok(root.querySelector('.mathblock'));
  assert.match(APP_CSS, /\.prose h3,\.prose h4\{[^}]*min-width:0[^}]*max-width:100%/);
  assert.match(APP_CSS, /\.codeblock\{[^}]*max-width:100%/);
  assert.match(APP_CSS, /\.mdtable\{[^}]*max-width:100%/);
  assert.match(APP_CSS, /\.math\{[^}]*white-space:normal[^}]*overflow-wrap:anywhere/);
  assert.match(APP_CSS, /\.mathblock\{[^}]*max-width:100%[^}]*overflow-x:auto/);
  assert.match(APP_CSS, /:is\(\.math,\.mathblock\) \.sqrt\{[^}]*white-space:normal[^}]*overflow-wrap:anywhere/);
});

test('assistant answer text above 12,000 characters is not clipped by chat normalization', t => {
  const app = mount(); t.after(() => app.close());
  const long = 'Answer line. '.repeat(1200);
  app.S.chats = [{ id: 'long-answer', title: 'Long answer', ts: 1, msgs: [] }];
  app.S.cur = 'long-answer';
  app.Chat.push({ type: 'text', text: long }, { chatId: 'long-answer' });
  const saved = app.S.chats[0].msgs.find(m => m.role === 'ai')?.reply?.text;
  assert.equal(saved, long);
});

test('Sources blocks collapse into a counted card with clickable links', t => {
  const app = mount(); t.after(() => app.close());
  const root = app.md('Answer.\n\n**Sources**\n- [One](https://one.example/a)\n- [Two](https://two.example/b)');
  const card = root.querySelector('.source-fold');
  assert.ok(card);
  assert.equal(card.open, false);
  assert.match(text(card.querySelector('summary')), /Sources \(2\)/);
  assert.deepEqual([...card.querySelectorAll('.source-link-wrap > a:first-child')].map(a => a.href), ['https://one.example/a', 'https://two.example/b']);
  const plain = app.md('Answer.\n\nSources:\n[S1] [One](https://one.example/a)\n[S2] Two https://two.example/b');
  assert.match(text(plain.querySelector('.source-fold summary')), /Sources \(2\)/);
  const mixed = app.md('Answer.\n\nSources:\n[S1] Provider: One — https://one.example/a\n[S2] Provider: Two — https://two.example/b\n\n**Sources**\n- [One again](https://one.example/a)\n- [Unsafe](javascript:alert(1))');
  const mixedCard = mixed.querySelector('.source-fold');
  assert.match(text(mixedCard.querySelector('summary')), /Sources \(3\)/);
  assert.deepEqual([...mixedCard.querySelectorAll('.source-link-wrap > a:first-child')].map(a => a.getAttribute('href')), ['https://one.example/a', 'https://two.example/b']);
  assert.equal(mixedCard.querySelectorAll('a[href^="javascript:"]').length, 0);
  assert.match(text(mixedCard), /javascript:alert\(1\)/);
  assert.equal([...mixed.querySelectorAll('p')].some(p => /Provider: One/.test(text(p))), false);
});

test('consulted source cards preserve sparse turn IDs without rebinding them', t => {
  const app = mount(); t.after(() => app.close());
  const root = app.md('Claim [S5].\n\n**Sources consulted**\n[S2] [Two](https://two.example/a)\n[S5] [Five](https://five.example/b)');
  const card = root.querySelector('.source-fold');
  assert.ok(card);
  assert.equal(card.open, false);
  assert.deepEqual([...card.querySelectorAll('.source-row b')].map(text), ['S2', 'S5']);
  assert.deepEqual([...card.querySelectorAll('.source-link-wrap > a:first-child')].map(a => a.href), ['https://two.example/a', 'https://five.example/b']);
  assert.match(text(card.querySelector('summary')), /Sources \(2\)/);
});

test('bare source URLs become clickable and the web action opens a source list', t => {
  const app = mount(); t.after(() => app.close());
  const opened = [];
  app.window.AdarshNative = { openExternal(url) { opened.push(url); return true; } };
  const reply = 'Gravity is a force.\n\nSources:\narXiv: Poincaré Gauge Theories for Lineal Gravity — http://arxiv.org/abs/gr-qc/9209013v2';
  const prose = app.md(reply);
  const sourceLink = prose.querySelector('.source-link-wrap > a:first-child');
  assert.ok(sourceLink, 'publisher/title row is clickable');
  assert.equal(sourceLink.href, 'https://arxiv.org/abs/gr-qc/9209013v2');
  const bare = app.md('See https://example.org/report for details. p.').querySelector('a');
  assert.equal(bare.href, 'https://example.org/report');
  assert.equal(bare.nextSibling.textContent, ' for details. p.');

  app.S.chats = [{ id: 'source-chat', title: 'Sources', ts: 1, msgs: [{ id: 'assistant-1', role: 'assistant', ts: 2, reply: { type: 'text', text: reply } }] }];
  app.S.cur = 'source-chat'; app.Chat.renderThread();
  const web = app.document.querySelector('button[aria-label="Open web sources"]');
  assert.ok(web, 'the answer action row has a web button');
  web.click();
  const sheet = app.document.querySelector('.sheet[aria-label="Web sources"]');
  assert.ok(sheet);
  const link = sheet.querySelector('a[href="https://arxiv.org/abs/gr-qc/9209013v2"]');
  assert.ok(link);
  link.click();
  assert.deepEqual(opened, ['https://arxiv.org/abs/gr-qc/9209013v2']);
});

test('normal paragraph taps do nothing, while code copy uses copyText', async t => {
  const app = mount(); t.after(() => app.close());
  const paragraph = addToThread(app, app.md('A normal paragraph must not open a copy pill.').querySelector('p').parentElement);
  paragraph.querySelector('p').click();
  assert.equal(app.document.querySelector('.copy-popover'), null);
  const code = addToThread(app, app.md('```python\nprint("safe")\n```'));
  code.querySelector('.cb-copy').click(); await wait();
  assert.equal(app.copied, 'print("safe")');
  assert.equal(text(code.querySelector('.cb-copy')), 'Copied');
});
