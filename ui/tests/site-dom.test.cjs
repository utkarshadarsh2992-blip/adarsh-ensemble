'use strict';
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { JSDOM } = require('jsdom');
const read = name => fs.readFileSync(path.join(__dirname, '../src/js', name), 'utf8');
const wait = ms => new Promise(r => setTimeout(r, ms));
const plan = { questions: [], proposal: { pages: ['Home'], direction: 'Blue' } };
const project = { id: 'robot-abc123', title: 'Robot', summary: '', current: 1, latest: 1, files: [{ path: 'index.html', bytes: 80 }] };
function mount(t, backend = async () => ({ ok: true })) {
  const dom = new JSDOM('<div class="scroll"><div class="stack"></div></div>', { url: 'https://app.test/', runScripts: 'outside-only', pretendToBeVisual: true });
  t.after(() => dom.window.close());
  const w = dom.window, calls = [], sheets = [];
  w.Backend = { isNative: () => true, site: async (op, options) => { calls.push(op); return backend(op, options); } };
  w.App = { show() {} }; w.confirmSheet = sheet => sheets.push(sheet); w.toast = () => {};
  // Reuse the exact production DOM/icon helpers, without mounting unrelated app features.
  w.eval(read('01-core.js').split('\n').slice(0, 65).join('\n') + '\n' + read('04-site.js') + '\nwindow.TEST_SITE = Site;');
  const Site = w.TEST_SITE, stack = w.document.querySelector('.stack'), scroll = stack.parentNode;
  return { w, Site, stack, scroll, calls, sheets };
}

test('Website autosave keeps the same focused input, cursor and actual phone scroller', async t => {
  const a = mount(t);
  a.Site._set({ ...a.Site.initial(), screen: 'brief', brief: 'My robotics portfolio' });
  a.Site.view(a.stack);
  await wait(0);
  const input = a.stack.querySelector('textarea'); input.focus(); input.value += ' with projects'; input.setSelectionRange(4, 9);
  a.scroll.scrollTop = 173;
  input.dispatchEvent(new a.w.Event('input', { bubbles: true }));
  await wait(220); await a.Site.flows.flush();
  assert.equal(a.w.document.activeElement, input);
  assert.equal(a.stack.querySelector('textarea'), input);
  assert.equal(input.selectionStart, 4); assert.equal(input.selectionEnd, 9);
  assert.equal(a.scroll.scrollTop, 173);
  assert.ok(a.calls.some(op => op.op === 'workspace_save' && op.workspace.brief.endsWith('with projects')));
});

test('initial project-list refresh cannot suppress saved Website draft recovery', async t => {
  const a = mount(t, async op => {
    if (op.op === 'workspace_get') { await wait(15); return { ok: true, workspace: { schema: 1, screen: 'home', brief: 'Recovered phone draft', plan, answers: {}, pagesText: 'Home', direction: 'Blue', log: [] } }; }
    if (op.op === 'list') return { ok: true, projects: [project] };
    return { ok: true };
  });
  a.Site.view(a.stack); await wait(35);
  assert.equal(a.Site.state.brief, 'Recovered phone draft');
  const button = [...a.stack.querySelectorAll('button')].find(b => b.textContent === 'Continue');
  assert.ok(button); button.click();
  assert.equal(a.Site.state.screen, 'plan');
  assert.ok(a.stack.querySelector('.site-stepper'));
});

test('Back confirmation dismissed during a build does not discard its eventual result', async t => {
  let finish;
  const a = mount(t, async op => {
    if (op.op === 'generate') return new Promise(resolve => { finish = resolve; });
    return { ok: true, projects: [], workspace: null };
  });
  a.Site._set({ ...a.Site.initial(), screen: 'plan', brief: 'A robotics portfolio', plan, pagesText: 'Home', direction: 'Blue' });
  a.Site.view(a.stack); await wait(0);
  const running = a.Site.flows.generate(); await wait(0);
  assert.equal(a.Site.back(), true); assert.equal(a.sheets.length, 1);
  // The user closes the sheet without choosing Stop and leave.
  finish({ ok: true, project }); await running;
  assert.equal(a.Site.state.phase, 'idle'); assert.equal(a.Site.state.screen, 'project');
  assert.equal(a.Site.state.error, null);
  assert.equal(a.stack.querySelector('.site-head b').textContent, 'Robot');
});


test('a delayed saved-project refresh does not replace a focused draft editor', async t => {
  let finishList;
  const a = mount(t, async op => {
    if (op.op === 'list') return new Promise(resolve => { finishList = resolve; });
    return { ok: true, workspace: null };
  });
  a.Site._set({ ...a.Site.initial(), screen: 'brief', brief: 'My robotics portfolio' });
  a.Site.view(a.stack);
  const input = a.stack.querySelector('textarea'); input.focus();
  finishList({ ok: true, projects: [project] }); await wait(0);
  assert.equal(a.w.document.activeElement, input);
  assert.equal(a.stack.querySelector('textarea'), input);
});
