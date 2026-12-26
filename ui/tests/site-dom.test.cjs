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

test('stage transitions reset scroll and move keyboard focus to the new visible heading', async t => {
  const a = mount(t, async op => {
    if (op.op === 'plan') return { ok: true, plan };
    if (op.op === 'generate') return { ok: true, project };
    return { ok: true, projects: [] };
  });
  a.Site.view(a.stack); await wait(0);
  a.scroll.scrollTop = 230;
  [...a.stack.querySelectorAll('button')].find(button => button.textContent === 'Create Website').click();
  assert.equal(a.scroll.scrollTop, 0);
  assert.equal(a.w.document.activeElement, a.stack.querySelector('.site-chat-intro h1'));
  const brief = a.stack.querySelector('textarea'); brief.value = 'A detailed robotics portfolio';
  brief.dispatchEvent(new a.w.Event('input', { bubbles: true }));
  a.scroll.scrollTop = 270;
  [...a.stack.querySelectorAll('button')].find(button => button.textContent === 'Plan website').click();
  await wait(0);
  assert.equal(a.scroll.scrollTop, 0);
  assert.equal(a.w.document.activeElement, a.stack.querySelector('.site-chat-intro h1'));
  a.scroll.scrollTop = 310;
  [...a.stack.querySelectorAll('button')].find(button => button.textContent === 'Build website').click();
  await wait(0);
  assert.equal(a.scroll.scrollTop, 0);
  assert.equal(a.w.document.activeElement, a.stack.querySelector('.site-result-card h1'));
});

test('initial project-list refresh cannot suppress saved Website draft recovery', async t => {
  const a = mount(t, async op => {
    if (op.op === 'workspace_get') { await wait(15); return { ok: true, workspace: { schema: 1, screen: 'home', brief: 'Recovered phone draft', plan, answers: {}, pagesText: 'Home', direction: 'Blue', log: [] } }; }
    if (op.op === 'list') return { ok: true, projects: [project] };
    return { ok: true };
  });
  a.Site.view(a.stack); await wait(35);
  assert.equal(a.Site.state.brief, 'Recovered phone draft');
  const button = [...a.stack.querySelectorAll('button')].find(b => b.textContent === 'Continue draft');
  assert.ok(button); button.click();
  assert.equal(a.Site.state.screen, 'plan');
  assert.ok(a.stack.querySelector('.site-stepper').textContent.includes('Build Workspace'));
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
  assert.equal(a.stack.querySelector('.site-result-card h1').textContent, 'Robot');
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

test('real build progress updates the timeline without repainting the focused workspace', async t => {
  let request;
  let release;
  const a = mount(t, async (op, opts) => {
    if (op.op === 'generate') {
      request = opts;
      return new Promise(resolve => { release = resolve; });
    }
    return { ok: true, projects: [] };
  });
  a.Site._set({ ...a.Site.initial(), screen: 'plan', brief: 'A robotics portfolio', plan, pagesText: 'Home', direction: 'Blue' });
  a.Site.view(a.stack);
  await wait(0);
  a.scroll.scrollTop = 211;
  const run = a.Site.flows.generate();
  await wait(0);
  assert.ok(run);
  assert.ok(request);
  a.stack.tabIndex = 0;
  a.stack.focus();
  const workspace = a.stack;
  const activityBefore = a.stack.querySelector('.site-activity');
  request.onProgress('Website builder: validating files…');
  assert.equal(a.Site.state.job.steps.at(-1).label, 'Website builder: validating files…');
  assert.equal(a.w.document.activeElement, workspace);
  assert.equal(a.scroll.scrollTop, 211);
  assert.ok(activityBefore);
  a.Site.flows.cancel();
  release({ ok: true, project });
  await run;
});

test('elapsed ticks preserve expanded build history and Stop focus, including real stage transitions', async t => {
  let options, release;
  const a = mount(t, async (op, opts) => {
    if (op.op === 'generate') { options = opts; return new Promise(resolve => { release = resolve; }); }
    return { ok: true, projects: [] };
  });
  a.Site._set({ ...a.Site.initial(), screen: 'plan', brief: 'A robotics portfolio', plan, pagesText: 'Home', direction: 'Blue' });
  a.Site.view(a.stack); await wait(0);
  const run = a.Site.flows.generate(); await wait(0);
  for (const stage of ['creating the file plan (manifest)', 'writing file 1/3: index.html', 'writing file 2/3: styles.css', 'writing file 3/3: main.js', 'validating files']) {
    options.onProgress('Website builder: ' + stage + '…');
  }
  const history = a.stack.querySelector('.site-past-steps');
  assert.ok(history);
  history.open = true;
  const stop = a.stack.querySelector('.site-stop'); stop.focus();
  a.scroll.scrollTop = 89;
  await wait(1100);
  assert.equal(a.stack.querySelector('.site-past-steps'), history, 'A clock tick must not rebuild history');
  assert.equal(history.open, true);
  assert.equal(a.w.document.activeElement, stop);
  assert.equal(a.scroll.scrollTop, 89);
  options.onProgress('Website builder: checking source references…');
  assert.equal(a.stack.querySelector('.site-past-steps').open, true);
  assert.ok(a.w.document.activeElement.classList.contains('site-stop'));
  assert.equal(a.scroll.scrollTop, 89);
  assert.ok(a.stack.querySelector('.site-timeline').textContent.includes('Checking links & assets'));
  assert.equal(a.stack.querySelector('.site-timeline').textContent.includes('Website builder:'), false);
  const conversation = a.stack.querySelector('.site-conversation');
  assert.ok(conversation.firstElementChild.classList.contains('you'));
  assert.ok(conversation.lastElementChild.classList.contains('site-activity'));
  a.Site.flows.cancel(); release({ ok: true, project }); await run;
});

test('failed and stopped new builds retain a visible timeline before a project exists', async t => {
  let opts, release;
  const a = mount(t, async (op, options) => {
    if (op.op === 'generate') { opts = options; return new Promise(resolve => { release = resolve; }); }
    return { ok: true, projects: [] };
  });
  a.Site._set({ ...a.Site.initial(), screen: 'plan', brief: 'A robotics portfolio', plan, pagesText: 'Home', direction: 'Blue' });
  a.Site.view(a.stack); await wait(0);
  const first = a.Site.flows.generate(); await wait(0);
  opts.onProgress('Website builder: checking source references…');
  opts.onProgress('Website builder: failed — source checks did not pass.');
  release({ ok: false, code: 'quality_failed', error: 'Source checks failed.' }); await first;
  assert.equal(a.Site.state.project, null);
  assert.equal(a.Site.state.job.status, 'failed');
  assert.ok(a.stack.querySelector('.site-ended-activity .site-timeline .is-failed'));
  const second = a.Site.flows.generate(); await wait(0);
  opts.onProgress('Website builder: writing file 1/2: index.html…');
  a.Site.flows.cancel();
  assert.equal(a.Site.state.job.status, 'cancelled');
  assert.ok(a.stack.querySelector('.site-ended-activity .site-timeline .is-cancelled'));
  release({ ok: true, project }); await second;
});

test('dashboard creates a project with category, mode, language controls and sends the chosen plan metadata', async t => {
  const a = mount(t, async op => op.op === 'plan' ? { ok: true, plan } : { ok: true, projects: [] });
  a.Site.view(a.stack); await wait(0);
  assert.ok([...a.stack.querySelectorAll('.site-step')].some(el => el.textContent.includes('My Websites')));
  const create = [...a.stack.querySelectorAll('button')].find(b => b.textContent === 'Create Website');
  assert.ok(create); create.click();
  assert.equal(a.Site.state.screen, 'brief');
  assert.ok(a.stack.textContent.includes('Start with a category'));
  [...a.stack.querySelectorAll('button')].find(b => b.textContent === 'Portfolio').click();
  const prompt = a.stack.querySelector('textarea');
  assert.match(prompt.value, /portfolio website/i);
  [...a.stack.querySelectorAll('button')].find(b => b.textContent.includes('3D')).click();
  assert.match(a.stack.textContent, /procedural WebGL\/CSS\/canvas only/);
  const language = a.stack.querySelector('select[aria-label="Website language"]');
  language.value = 'hi'; language.dispatchEvent(new a.w.Event('change', { bubbles: true }));
  language.value = 'custom'; language.dispatchEvent(new a.w.Event('change', { bubbles: true }));
  const custom = a.stack.querySelector('input[aria-label="Custom language code"]');
  custom.value = 'ar'; custom.dispatchEvent(new a.w.Event('input', { bubbles: true }));
  assert.equal(a.Site.state.site_mode, '3d'); assert.equal(a.Site.state.language, 'ar');
  const button = [...a.stack.querySelectorAll('button')].find(b => b.textContent === 'Plan website');
  assert.ok(button); button.click(); await wait(0); await a.Site.flows.flush();
  assert.equal(a.Site.state.screen, 'plan');
  assert.equal(a.Site.state.brief, prompt.value);
  assert.equal(a.calls.filter(op => op.op === 'plan').length, 1);
  assert.equal(a.calls.filter(op => op.op === 'generate').length, 0);
  const request = a.calls.find(op => op.op === 'plan');
  assert.equal(request.site_mode, '3d'); assert.equal(request.language, 'ar'); assert.equal(request.team_enabled, true);
  assert.ok(a.stack.textContent.includes('Build Workspace'));
});
