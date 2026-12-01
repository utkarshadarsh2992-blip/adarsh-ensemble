'use strict';
/* Website Builder UI: state machine, engine-call flows (fake Backend, no DOM), bridge routing and source-level safety.
   Plain node: does not need jsdom. */
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const UI = path.resolve(__dirname, '..');
const read = (p) => fs.readFileSync(path.join(UI, p), 'utf8');
const SITE_SRC = read('src/js/04-site.js');

function load(backend, extra = {}) {
  const calls = [];
  const ctx = { Backend: { site: async (op, o) => { calls.push(op); return backend(op, o); } }, App: { show() {} },
    confirmSheet: (o) => { ctx._sheets.push(o); }, _sheets: [], toast() {}, h() { throw new Error('no DOM in this test'); }, icon() {}, console,
    AbortController, DOMException, setTimeout, clearTimeout, atob, Uint8Array, Blob, URL, document: {}, window: {}, ...extra };
  vm.createContext(ctx);
  vm.runInContext(SITE_SRC.replace("if (typeof module !== 'undefined') module.exports = { Site };", '') + '\nthis.Site = Site;', ctx);
  return { Site: ctx.Site, calls, ctx };
}
const P = (o = {}) => ({ id: 'robot-ab12cd', title: 'Robot Portfolio', summary: 'A portfolio.', current: 1, latest: 1, previewed_version: null, exported_version: null, files: [{ path: 'index.html', bytes: 10 }], ...o });
const J = (v) => JSON.parse(JSON.stringify(v));   // values built inside the vm realm have other prototypes
const ok = (extra) => ({ ok: true, ...extra });

test('state: generating then success lands in the project with only "Generated"', () => {
  const { Site } = load(() => ok());
  let s = Site.reduce(Site.initial(), { type: 'NEW' });
  s = Site.reduce(s, { type: 'GEN_START' });
  assert.equal(s.phase, 'generating');
  s = Site.reduce(s, { type: 'GEN_OK', project: P() });
  assert.equal(s.screen, 'project'); assert.equal(s.phase, 'idle');
  assert.deepEqual(J(Site.stateChips(s.project)), ['Generated']);
});

test('state: generation failure keeps brief/plan/open project and shows the error', () => {
  const { Site } = load(() => ok());
  let s = { ...Site.initial(), screen: 'plan', brief: 'my brief', plan: { questions: [], proposal: { pages: ['Home'] } }, project: P() };
  const before = JSON.stringify({ b: s.brief, p: s.plan, pr: s.project });
  s = Site.reduce(s, { type: 'GEN_START' });
  s = Site.reduce(s, { type: 'GEN_FAIL', code: 'model_failed', error: 'No configured Website model could answer.' });
  assert.equal(s.phase, 'idle'); assert.equal(s.error.code, 'model_failed');
  assert.equal(JSON.stringify({ b: s.brief, p: s.plan, pr: s.project }), before);
});

test('state: revision failure keeps the project and says so in the log', () => {
  const { Site } = load(() => ok());
  let s = { ...Site.initial(), screen: 'project', project: P() };
  s = Site.reduce(s, { type: 'REV_START' });
  s = Site.reduce(s, { type: 'REV_FAIL', error: 'bad json', instruction: 'make header smaller' });
  assert.equal(s.project.current, 1);
  assert.match(s.log.at(-1).text, /unchanged/);
});

test('state: a second start while busy is refused', () => {
  const { Site } = load(() => ok());
  let s = Site.reduce({ ...Site.initial(), screen: 'project', project: P() }, { type: 'REV_START' });
  assert.equal(Site.reduce(s, { type: 'GEN_START' }).phase, 'revising');
  assert.equal(Site.reduce(s, { type: 'EXPORT_START' }).phase, 'revising');
});

test('state: previewed/exported chips only for the current version', () => {
  const { Site } = load(() => ok());
  assert.deepEqual(J(Site.stateChips(P({ previewed_version: 1, exported_version: 1 }))), ['Generated', 'Previewed', 'Exported']);
  assert.deepEqual(J(Site.stateChips(P({ current: 2, previewed_version: 1, exported_version: 1 }))), ['Generated']);
  let s = Site.reduce({ ...Site.initial(), screen: 'project', project: P() }, { type: 'EXPORT_START' });
  s = Site.reduce(s, { type: 'EXPORT_OK', name: 'a.zip', path: 'Download/Adarsh/a.zip' });
  assert.match(s.notice, /Not uploaded or published/);
  assert.doesNotMatch(JSON.stringify(s), /hosted|live at/i);
});

test('state: tab switches keep drafts, log and unsaved edit', () => {
  const { Site } = load(() => ok());
  let s = { ...Site.initial(), screen: 'project', project: P(), log: [{ who: 'you', text: 'x' }] };
  s = Site.reduce(s, { type: 'INSTRUCTION', text: 'add a projects page' });
  s = Site.reduce(s, { type: 'EDIT_OPEN', path: 'index.html', text: 'abc' });
  s = Site.reduce(s, { type: 'EDIT_CHANGE', text: 'abcd' });
  for (const tab of ['preview', 'chat', 'files']) s = Site.reduce(s, { type: 'TAB', tab });
  assert.equal(s.instruction, 'add a projects page'); assert.equal(s.edit.text, 'abcd'); assert.equal(s.log.length, 1); assert.equal(s.project.id, 'robot-ab12cd');
});

test('back navigation: dirty or busy asks first, clean steps back, home leaves', () => {
  const { Site } = load(() => ok());
  let s = { ...Site.initial(), screen: 'project', project: P() };
  s = Site.reduce(s, { type: 'EDIT_OPEN', path: 'index.html', text: 'a' });
  s = Site.reduce(s, { type: 'EDIT_CHANGE', text: 'b' });
  const asked = Site.reduce(s, { type: 'BACK' });
  assert.equal(asked.confirmLeave, 'dirty'); assert.equal(asked.screen, 'project'); assert.equal(asked.edit.text, 'b');
  assert.equal(Site.reduce(asked, { type: 'LEAVE_CANCEL' }).edit.text, 'b');
  assert.equal(Site.reduce(asked, { type: 'LEAVE_CONFIRM' }).screen, 'home');
  const clean = Site.reduce({ ...Site.initial(), screen: 'project', project: P() }, { type: 'BACK' });
  assert.equal(clean.screen, 'home'); assert.equal(clean.project, null);
  assert.equal(Site.reduce({ ...Site.initial(), screen: 'plan' }, { type: 'BACK' }).screen, 'brief');
  assert.equal(Site.reduce({ ...Site.initial(), screen: 'brief' }, { type: 'BACK' }).screen, 'home');
  assert.equal(Site.reduce(Site.initial(), { type: 'BACK' }).left, true);
  const busy = Site.reduce({ ...Site.initial(), screen: 'project', project: P(), phase: 'generating' }, { type: 'BACK' });
  assert.equal(busy.confirmLeave, 'busy');
});

test('back(): home+idle is not handled (app leaves); dirty opens the discard sheet and changes nothing', () => {
  const { Site, ctx } = load(() => ok());
  assert.equal(Site.back(), false);
  Site._set(Site.reduce(Site.reduce({ ...Site.initial(), screen: 'project', project: P() }, { type: 'EDIT_OPEN', path: 'a.html', text: 'a' }), { type: 'EDIT_CHANGE', text: 'b' }));
  assert.equal(Site.back(), true);
  assert.equal(ctx._sheets.length, 1); assert.equal(Site.state.screen, 'project'); assert.equal(Site.state.edit.text, 'b');
  ctx._sheets[0].onYes();
  assert.equal(Site.state.screen, 'home');
});

test('flow: generate sends brief, answers and confirmed proposal; success opens the project', async () => {
  const { Site, calls } = load((op) => op.op === 'list' ? ok({ projects: [] }) : ok({ project: P() }));
  Site._set({ ...Site.initial(), screen: 'plan', brief: 'robotics portfolio', pagesText: 'Home, Projects', direction: 'dark',
    plan: { questions: [{ id: 'aud', question: 'Audience?' }] }, answers: { aud: 'Recruiters' } });
  await Site.flows.generate();
  const g = calls.find(c => c.op === 'generate');
  assert.deepEqual(J(g.proposal), { pages: ['Home', 'Projects'], direction: 'dark' });
  assert.deepEqual(J(g.answers), [{ id: 'aud', question: 'Audience?', answer: 'Recruiters' }]);
  assert.equal(g.project_id, undefined);
  assert.equal(Site.state.screen, 'project');
});

test('flow: rebuild of an existing project passes explicit confirm_replace', async () => {
  const { Site, calls } = load((op) => op.op === 'list' ? ok({ projects: [] }) : ok({ project: P({ current: 2 }) }));
  Site._set({ ...Site.initial(), screen: 'project', project: P(), brief: 'robotics portfolio site' });
  await Site.flows.generate('robot-ab12cd');
  const g = calls.find(c => c.op === 'generate');
  assert.equal(g.project_id, 'robot-ab12cd'); assert.equal(g.confirm_replace, true);
});

test('flow: engine failure surfaces the error and keeps the project', async () => {
  const { Site } = load((op) => op.op === 'list' ? ok({ projects: [] }) : { ok: false, code: 'timeout', error: 'Timed out. Your project was not changed.' });
  Site._set({ ...Site.initial(), screen: 'project', project: P(), instruction: 'make the header smaller' });
  await Site.flows.revise();
  assert.equal(Site.state.error.code, 'timeout'); assert.equal(Site.state.project.current, 1); assert.equal(Site.state.phase, 'idle');
});

test('flow: thrown/aborted call is reported as cancelled, project unchanged', async () => {
  const { Site } = load((op) => { if (op.op === 'list') return ok({ projects: [] }); const e = new Error('x'); e.name = 'AbortError'; throw e; });
  Site._set({ ...Site.initial(), screen: 'project', project: P(), instruction: 'make the header smaller' });
  await Site.flows.revise();
  assert.equal(Site.state.error.code, 'cancelled'); assert.equal(Site.state.project.current, 1);
});

test('flow: revision is refused with an unsaved edit and makes NO engine call', async () => {
  const { Site, calls } = load(() => ok({ projects: [] }));
  Site._set(Site.reduce(Site.reduce({ ...Site.initial(), screen: 'project', project: P(), instruction: 'change it' }, { type: 'EDIT_OPEN', path: 'a.html', text: 'a' }), { type: 'EDIT_CHANGE', text: 'b' }));
  await Site.flows.revise();
  assert.equal(calls.length, 0);
});

test('flow: second generate while one runs makes no second engine call', async () => {
  let release; const gate = new Promise(r => { release = r; });
  const { Site, calls } = load(async (op) => { if (op.op === 'list') return ok({ projects: [] }); await gate; return ok({ project: P() }); });
  Site._set({ ...Site.initial(), screen: 'plan', brief: 'robotics portfolio', plan: { questions: [], proposal: { pages: ['Home'], direction: '' } } });
  const first = Site.flows.generate();
  await Site.flows.generate();
  release(); await first;
  assert.equal(calls.filter(c => c.op === 'generate').length, 1);
});

test('flow: generate is refused until a successful plan exists', async () => {
  const { Site, calls } = load(() => ok({ projects: [] }));
  Site._set({ ...Site.initial(), screen: 'brief', brief: 'robotics portfolio' });
  await Site.flows.generate();
  assert.equal(calls.length, 0);
});

test('flow: preview outside Android opens nothing and says so; no "previewed" mark is written', async () => {
  const { Site, calls } = load(() => ok({ projects: [] }), { window: {} });
  Site._set({ ...Site.initial(), screen: 'project', project: P() });
  await Site.flows.preview();
  assert.match(Site.state.error.message, /Android app only/); assert.equal(calls.length, 0);
});

test('flow: native preview opens, then (and only then) marks previewed', async () => {
  const order = [];
  const win = { AdarshNative: { sitePreview: (id, v) => { order.push('native:' + id + ':' + v); return JSON.stringify({ ok: true }); } } };
  const { Site } = load((op) => { order.push(op.op); return ok({ project: P({ previewed_version: 1 }) }); }, { window: win });
  Site._set({ ...Site.initial(), screen: 'project', project: P() });
  await Site.flows.preview();
  assert.deepEqual(order, ['native:robot-ab12cd:1', 'mark']);
  assert.match(Site.state.notice, /Preview opened/);
});

test('flow: native preview failure is reported and nothing is marked', async () => {
  const order = [];
  const win = { AdarshNative: { sitePreview: () => JSON.stringify({ ok: false, error: 'nope' }) } };
  const { Site } = load((op) => { order.push(op.op); return ok({}); }, { window: win });
  Site._set({ ...Site.initial(), screen: 'project', project: P() });
  await Site.flows.preview();
  assert.equal(Site.state.error.message, 'nope'); assert.deepEqual(order, []);
});

test('flow: export saves through native saveZip and reports it as exported, not published', async () => {
  let saved;
  const win = { AdarshNative: { saveZip: (n, b) => { saved = [n, b]; return JSON.stringify({ ok: true, name: n, path: 'Download/Adarsh/' + n }); } } };
  const { Site, calls } = load((op) => op.op === 'export' ? ok({ name: 'robot-v1.zip', base64: 'UEsDBA==' }) : op.op === 'get' ? ok({ project: P({ exported_version: 1 }) }) : ok({ projects: [] }), { window: win });
  Site._set({ ...Site.initial(), screen: 'project', project: P() });
  await Site.flows.exportZip();
  assert.deepEqual(saved, ['robot-v1.zip', 'UEsDBA==']);
  assert.deepEqual(calls.map(c => c.op + (c.what ? ':' + c.what : '')).filter(x => x !== 'list'), ['export', 'mark:exported', 'get']);
  assert.deepEqual(J(Site.stateChips(Site.state.project)), ['Generated', 'Exported']);
  assert.match(Site.state.notice, /Not uploaded or published/); assert.equal(Site.state.phase, 'idle');
});

test('flow: export failure (native refuses) keeps the project and reports it', async () => {
  const win = { AdarshNative: { saveZip: () => JSON.stringify({ ok: false, message: 'ZIP data kharab hai' }) } };
  const { Site, calls } = load((op) => op.op === 'export' ? ok({ name: 'a-v1.zip', base64: 'UEsDBA==' }) : ok({ projects: [] }), { window: win });
  Site._set({ ...Site.initial(), screen: 'project', project: P() });
  await Site.flows.exportZip();
  assert.equal(Site.state.error.message, 'ZIP data kharab hai'); assert.equal(Site.state.project.exported_version, null);
  assert.ok(!calls.some(c => c.op === 'mark'), 'a failed save must not be recorded as exported');
});

test('flow: deleting a project requires confirmation and then returns home', async () => {
  const { Site, calls, ctx } = load((op) => op.op === 'delete' ? ok({ deleted: op.project_id }) : ok({ projects: [] }));
  Site._set({ ...Site.initial(), screen: 'project', project: P(), projects: [P()] });
  Site.flows.deleteProject(P());
  assert.equal(ctx._sheets.length, 1);
  assert.equal(calls.some(c => c.op === 'delete'), false);
  assert.match(ctx._sheets[0].text, /all saved versions/);
  await ctx._sheets[0].onYes();
  assert.deepEqual(calls.map(c => c.op), ['delete', 'list']);
  assert.equal(Site.state.screen, 'home'); assert.equal(Site.state.project, null);
  assert.match(Site.state.notice, /deleted/);
});

test('flow: failed deletion keeps the project visible', async () => {
  const { Site, ctx } = load((op) => op.op === 'delete' ? { ok: false, code: 'storage', error: 'disk unavailable' } : ok({ projects: [P()] }));
  Site._set({ ...Site.initial(), screen: 'project', project: P(), projects: [P()] });
  Site.flows.deleteProject(P());
  await ctx._sheets[0].onYes();
  assert.equal(Site.state.project.id, 'robot-ab12cd');
  assert.match(Site.state.error.message, /disk unavailable/);
});

test('bridge: model ops use the cancellable foreground path, local ops the quiet path; request is {site: op}', async () => {
  const sent = [];
  const N = { send: (id, j) => sent.push(['send', JSON.parse(j)]), sendQuiet: (id, j) => sent.push(['quiet', JSON.parse(j)]), cancel() {} };
  const win = { AdarshNative: N };
  const ctx = { window: win, console, setTimeout: () => 0, clearTimeout: () => {}, DOMException, document: {}, S: {} };
  vm.createContext(ctx);
  vm.runInContext(read('src/js/00-android-bridge.js'), ctx);
  const B = win.ADARSH_BACKEND;
  B.site({ op: 'generate', brief: 'x' }, {}); B.site({ op: 'plan', brief: 'x' }, {}); B.site({ op: 'revise' }, {});
  B.site({ op: 'list' }); B.site({ op: 'export' }); B.site({ op: 'save_file' });
  assert.deepEqual(sent.map(s => s[0] + ':' + s[1].site.op), ['send:generate', 'send:plan', 'send:revise', 'quiet:list', 'quiet:export', 'quiet:save_file']);
});

test('source safety: builder never renders generated content in the app page', () => {
  for (const bad of [/innerHTML/, /outerHTML/, /insertAdjacentHTML/, /<iframe/i, /\bsrcdoc\b/, /\beval\(/, /new Function/, /document\.write/, /postMessage/, /localStorage/]) {
    assert.doesNotMatch(SITE_SRC.replace(/\/\*[\s\S]*?\*\//g, ''), bad, String(bad));
  }
});

test('source: plan questions are optional, typed, skippable, and busy-disabled', () => {
  assert.match(SITE_SRC, /Type a custom answer \(optional\)/);
  assert.match(SITE_SRC, /Skip questions \/ use proposal/);
  assert.match(SITE_SRC, /disabled: busy\(s\)/);
});

test('source safety: app CSP still forbids frames; builder files are in the page build', () => {
  const idx = read('src/index.html'); const build = read('build.py');
  assert.match(idx, /frame-src 'none'/); assert.match(build, /frame-src \\'none\\'/);
  assert.match(idx, /js\/04-site\.js/); assert.match(idx, /css\/site\.css/); assert.match(idx, /id="v-site"/);
  assert.match(read('src/js/03-modes.js'), /'Website'/);
});

test('shell: Website is a standalone mode launcher and drawer entry, independent of Coding', () => {
  const modes = read('src/js/03-modes.js');
  assert.match(modes, /role: 'menuitem'.*?App\.show\('site'\)/s);
  assert.match(modes, /Separate model route · independent of Coding/);
  assert.doesNotMatch(modes, /site: true|Build website/);
  const views = read('src/js/04-views.js');
  assert.match(views, /\['site', 'globe', 'Website'\]/);
  assert.doesNotMatch(views, /S\.settings\.mode === 'coding'/);
});


test('flow: skip questions omits their answers but retains the choices if generation fails', async () => {
  const { Site, calls } = load(() => ({ ok: false, code: 'model_failed', error: 'fixture failure' }));
  Site._set({ ...Site.initial(), screen: 'plan', brief: 'A robotics portfolio',
    plan: { questions: [{ id: 'audience', question: 'Audience?', options: ['Students', 'Teams'] }], proposal: { pages: ['Home'], direction: 'clean' } },
    answers: { audience: 'Teams' }, pagesText: 'Home', direction: 'clean' });
  await Site.flows.generate(undefined, true);
  assert.deepEqual(J(calls[0].answers), []);
  assert.equal(Site.state.answers.audience, 'Teams');
  assert.equal(Site.state.screen, 'plan');
});
