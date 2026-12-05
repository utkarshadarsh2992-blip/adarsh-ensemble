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
  const fakeBackend = { site: async (op, o) => { calls.push(op); return backend(op, o); } };
  if (extra.native !== undefined) fakeBackend.isNative = () => !!extra.native;
  const ctx = { Backend: fakeBackend, App: { show() {} },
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
  assert.equal(Site.initial().site_mode, '2d'); assert.equal(Site.initial().language, 'auto');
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
    plan: { questions: [{ id: 'aud', question: 'Audience?' }], proposal: { pages: ['Home', 'Projects'], direction: 'dark' } }, answers: { aud: 'Recruiters' } });
  await Site.flows.generate();
  const g = calls.find(c => c.op === 'generate');
  assert.deepEqual(J(g.proposal), { pages: ['Home', 'Projects'], direction: 'dark' });
  assert.deepEqual(J(g.answers), [{ id: 'aud', question: 'Audience?', answer: 'Recruiters' }]);
  assert.equal(g.project_id, undefined);
  assert.equal(g.site_mode, '2d'); assert.equal(g.language, 'auto'); assert.equal(g.team_enabled, true);
  assert.equal(Site.state.screen, 'project');
});

test('flow: plan and generate pass selected 3D mode, bounded language and enabled team', async () => {
  const { Site, calls } = load(op => op.op === 'plan' ? ok({ plan: { questions: [], proposal: { pages: ['Home'], direction: 'Bright' } } }) : ok({ project: P() }));
  Site._set({ ...Site.initial(), screen: 'brief', brief: 'A site for an art studio', site_mode: '3d', language: 'ar' });
  await Site.flows.plan();
  const planRequest = calls.find(c => c.op === 'plan');
  assert.equal(planRequest.site_mode, '3d'); assert.equal(planRequest.language, 'ar'); assert.equal(planRequest.team_enabled, true);
  await Site.flows.generate();
  const generateRequest = calls.find(c => c.op === 'generate');
  assert.equal(generateRequest.site_mode, '3d'); assert.equal(generateRequest.language, 'ar'); assert.equal(generateRequest.team_enabled, true);
});

test('state: invalid modes and language tags recover to safe defaults; valid bounded tags canonicalize', () => {
  const { Site } = load(() => ok());
  let s = Site.reduce(Site.initial(), { type: 'MODE', value: 'unknown' });
  s = Site.reduce(s, { type: 'LANGUAGE', value: 'not_a_tag' });
  assert.equal(s.site_mode, '2d'); assert.equal(s.language, 'auto');
  s = Site.reduce(s, { type: 'MODE', value: '3d' });
  s = Site.reduce(s, { type: 'LANGUAGE', value: 'en-gb' });
  assert.equal(s.site_mode, '3d'); assert.equal(s.language, 'en-GB');
});

test('flow: revision prefers saved project mode/language metadata over workspace selection', async () => {
  const { Site, calls } = load(op => op.op === 'list' ? ok({ projects: [] }) : ok({ project: P({ current: 2 }) }));
  Site._set({ ...Site.initial(), screen: 'project', site_mode: '2d', language: 'fr', project: P({ site_mode: '3d', language: 'ar' }), instruction: 'Add a contact section' });
  await Site.flows.revise();
  const request = calls.find(c => c.op === 'revise');
  assert.equal(request.site_mode, '3d'); assert.equal(request.language, 'ar'); assert.equal(request.team_enabled, true);
});

test('legacy project without saved mode/language never inherits another draft during open, revise, or rebuild', async () => {
  const { Site, calls } = load(op => op.op === 'list' ? ok({ projects: [] }) : ok({ project: P({ current: 2 }) }));
  const legacy = P();
  let opened = Site.reduce({ ...Site.initial(), site_mode: '3d', language: 'hi' }, { type: 'OPEN', project: legacy });
  assert.equal(opened.site_mode, '2d'); assert.equal(opened.language, 'auto');
  Site._set({ ...Site.initial(), screen: 'project', site_mode: '3d', language: 'hi', project: legacy, instruction: 'Add a page' });
  await Site.flows.revise();
  const revise = calls.find(c => c.op === 'revise');
  assert.equal(revise.site_mode, '2d'); assert.equal(revise.language, 'auto');
  Site._set({ ...Site.initial(), screen: 'project', site_mode: '3d', language: 'hi', project: legacy, brief: 'portfolio site' });
  await Site.flows.generate(legacy.id);
  const rebuild = calls.find(c => c.op === 'generate');
  assert.equal(rebuild.site_mode, '2d'); assert.equal(rebuild.language, 'auto');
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

test('flow: safe native transport errors remain actionable without exposing key-shaped details', async () => {
  const { Site } = load(() => Promise.reject(new Error('Controller request timeout')));
  Site._set({ ...Site.initial(), screen: 'brief', brief: 'robotics portfolio' });
  await Site.flows.plan();
  assert.equal(Site.state.error.message, 'Controller request timeout');

  const { Site: unsafe } = load(() => Promise.reject(new Error('Engine error: Bearer abcdefghijklmnop')));
  unsafe._set({ ...unsafe.initial(), screen: 'brief', brief: 'robotics portfolio' });
  await unsafe.flows.plan();
  assert.equal(unsafe.state.error.message, 'Could not reach the engine.');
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
  const { Site, calls } = load((op) => op.op === 'export' ? ok({ name: 'robot-v1.zip', base64: 'UEsDBA==' }) : op.op === 'get' ? ok({ project: P({ exported_version: 1 }) }) : op.op === 'mark' ? ok({ project: P({ exported_version: 1 }) }) : ok({ projects: [] }), { window: win });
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
  assert.match(SITE_SRC, /const APP_ENTRY_ENABLED = false/);
  assert.match(SITE_SRC, /const isEnabled = \(\) => APP_ENTRY_ENABLED/);
});

test('shell: Website code is preserved but mode and drawer entry points are disabled', () => {
  const modes = read('src/js/03-modes.js');
  assert.match(modes, /Site\.isEnabled\(\) \? h\('button'.*?App\.show\('site'\)/s);
  assert.match(modes, /\.\.\.\(website \? \[website\] : \[\]\)/);
  assert.doesNotMatch(modes, /class: 'pi-how'/, 'internal routing details stay out of the mode menu');
  assert.doesNotMatch(modes, /site: true|Build website/);
  const views = read('src/js/04-views.js');
  assert.match(views, /Site\.isEnabled\(\) \? \[\['site', 'globe', 'Website'\]\] : \[\]\)/);
  assert.match(views, /if \(name === 'site' && !Site\.isEnabled\(\)\) return;/);
  assert.match(SITE_SRC, /function view\(/, 'full Website Studio implementation remains available in source');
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


test('home Continue chooses the retained plan or brief and does not dismiss a failure', async () => {
  const { Site } = load(() => ok({ projects: [] }));
  Site._set({ ...Site.initial(), screen: 'home', draftAvailable: true, brief: 'robotics portfolio',
    plan: { questions: [], proposal: { pages: ['Home'], direction: 'blue' } },
    error: { code: 'model_failed', message: 'kept failure' } });
  await Site.flows.continueDraft();
  assert.equal(Site.state.screen, 'plan');
  assert.equal(Site.state.error.code, 'model_failed');

  Site._set({ ...Site.initial(), screen: 'home', draftAvailable: true, brief: 'robotics portfolio' });
  await Site.flows.continueDraft();
  assert.equal(Site.state.screen, 'brief');
});

test('malformed plan never reaches the engine and malformed project success is rejected', async () => {
  const { Site, calls } = load((op) => op.op === 'generate' ? ok({ project: { id: 'robot-ab12cd' } }) : ok({ projects: [] }), { native: true });
  Site._set({ ...Site.initial(), screen: 'plan', brief: 'robotics portfolio',
    plan: { questions: [{ id: 'bad', question: 4 }], proposal: { pages: ['Home'], direction: 'blue' } } });
  await Site.flows.generate();
  assert.equal(calls.some(c => c.op === 'generate'), false);

  Site._set({ ...Site.initial(), screen: 'plan', brief: 'robotics portfolio',
    plan: { questions: [], proposal: { pages: ['Home'], direction: 'blue' } } });
  await Site.flows.generate();
  assert.equal(Site.state.error.code, 'bad_response');
  assert.equal(Site.state.project, null);
});

test('a failed running workspace save blocks the provider and clears the transient job', async () => {
  let saves = 0;
  const { Site, calls } = load((op) => {
    if (op.op === 'workspace_save') return ++saves === 1 ? ok({}) : { ok: false, code: 'storage', error: 'phone full' };
    return ok({ projects: [] });
  }, { native: true });
  Site._set({ ...Site.initial(), screen: 'plan', brief: 'robotics portfolio',
    plan: { questions: [], proposal: { pages: ['Home'], direction: 'blue' } } });
  await Site.flows.generate();
  assert.equal(calls.some(c => c.op === 'generate'), false);
  assert.equal(Site.state.phase, 'idle');
  assert.equal(Site.state.job, null);
  assert.equal(Site.state.storageError.code, 'storage');
});

test('Back waits for a real workspace flush and does not navigate after a failed save', async () => {
  const { Site } = load((op) => op.op === 'workspace_save' ? { ok: false, code: 'storage', error: 'phone full' } : ok({}), { native: true });
  Site._set({ ...Site.initial(), screen: 'brief', brief: 'robotics portfolio' });
  assert.equal(Site.back(), true);
  await new Promise(resolve => setTimeout(resolve, 0));
  assert.equal(Site.state.screen, 'brief');
});

test('a late file read cannot reopen an edit after Back changes context', async () => {
  let resolveRead;
  const { Site } = load((op) => op.op === 'read_file' ? new Promise(resolve => { resolveRead = resolve; }) : ok({}), { native: false });
  Site._set({ ...Site.initial(), screen: 'project', tab: 'files', project: P() });
  const readRun = Site.flows.openFile('index.html');
  assert.equal(Site.back(), true);
  await new Promise(resolve => setTimeout(resolve, 0));
  resolveRead(ok({ content: '<h1>stale</h1>' }));
  await readRun;
  assert.equal(Site.state.screen, 'home');
  assert.equal(Site.state.edit, null);
});


test('native flow: malformed success is an explicit bad_response and keeps the last-good project', async () => {
  const { Site } = load((op) => op.op === 'generate' ? ok({}) : ok({ projects: [] }), { native: true });
  Site._set({ ...Site.initial(), screen: 'plan', brief: 'robotics portfolio', plan: { questions: [], proposal: { pages: ['Home'], direction: '' } }, project: P() });
  await Site.flows.generate();
  assert.equal(Site.state.error.code, 'bad_response');
  assert.equal(Site.state.project.id, 'robot-ab12cd');
});

test('native flow: late cancelled result is ignored and saved-project list is refreshed', async () => {
  let resolveGenerate;
  const calls = [];
  const { Site } = load(async (op) => {
    calls.push(op.op);
    if (op.op === 'generate') return new Promise(resolve => { resolveGenerate = resolve; });
    if (op.op === 'list') return ok({ projects: [P({ current: 2, latest: 2 })] });
    return ok({});
  }, { native: true });
  Site._set({ ...Site.initial(), screen: 'plan', brief: 'robotics portfolio', plan: { questions: [], proposal: { pages: ['Home'], direction: '' } } });
  const run = Site.flows.generate();
  await new Promise(r => setTimeout(r, 0));
  Site.flows.cancel();
  assert.equal(Site.state.error.code, 'cancelled');
  resolveGenerate(ok({ project: P({ current: 2, latest: 2 }) }));
  await run;
  await new Promise(r => setTimeout(r, 0));
  assert.equal(Site.state.error.code, 'cancelled');
  assert.ok(calls.filter(x => x === 'list').length >= 1);
});

test('native workspace recovery restores choices, edit, error and reopens only the saved project id', async () => {
  const workspace = { schema: 1, screen: 'project', tab: 'files', brief: 'phone draft', plan: { questions: [{ id: 'audience', question: 'Audience?' }], proposal: { pages: ['Home'], direction: 'blue' } }, answers: { audience: 'Teams' }, pagesText: 'Home', direction: 'blue', instruction: 'smaller header', project_id: 'robot-ab12cd', log: [{ who: 'you', text: 'x' }], edit: { path: 'index.html', text: 'draft', orig: 'old' }, error: { code: 'model_failed', message: 'kept error' }, job: { op: 'generate', stage: 'Writing index.html', startedAt: 10, status: 'failed', endedAt: 20 } };
  const { Site, calls } = load((op) => op.op === 'workspace_get' ? ok({ workspace }) : op.op === 'get' ? ok({ project: P() }) : ok({}), { native: true });
  await Site.flows.recover();
  assert.equal(Site.state.screen, 'project');
  assert.equal(Site.state.tab, 'files');
  assert.deepEqual(J(Site.state.log), workspace.log);
  assert.equal(Site.state.answers.audience, 'Teams');
  assert.equal(Site.state.edit.text, 'draft');
  assert.equal(Site.state.site_mode, '2d'); assert.equal(Site.state.language, 'auto');
  assert.equal(Site.state.error.code, 'model_failed');
  assert.deepEqual(calls.map(x => x.op), ['workspace_get', 'get']);
});

test('native workspace persists selected site mode and language with the draft', async () => {
  let saved;
  const { Site, calls } = load(op => {
    if (op.op === 'workspace_save') { saved = op.workspace; return ok({}); }
    return ok({});
  }, { native: true });
  Site._set({ ...Site.initial(), screen: 'brief', brief: 'A Hindi-language site', site_mode: '3d', language: 'hi' });
  await Site.flows.flush();
  assert.equal(saved.site_mode, '3d'); assert.equal(saved.language, 'hi');
  assert.ok(calls.some(op => op.op === 'workspace_save'));
});

test('native workspace recovery makes a running job explicit interrupted error', async () => {
  const workspace = { schema: 1, screen: 'plan', tab: 'chat', brief: 'phone draft', plan: null, answers: {}, pagesText: '', direction: '', instruction: '', project_id: null, log: [], edit: null, error: null, job: { op: 'generate', stage: 'Writing website', startedAt: 10, status: 'running' } };
  const { Site } = load((op) => op.op === 'workspace_get' ? ok({ workspace }) : ok({}), { native: true });
  await Site.flows.recover();
  assert.equal(Site.state.error.code, 'interrupted');
  assert.equal(Site.state.job.status, 'failed');
});

test('native workspace saves are serialized and never let an older write finish last', async () => {
  const order = [];
  let releaseFirst;
  const { Site } = load(async (op) => {
    if (op.op !== 'workspace_save') return ok({ projects: [] });
    order.push(op.workspace.brief);
    if (order.length === 1) await new Promise(resolve => { releaseFirst = resolve; });
    return ok({});
  }, { native: true });
  Site._set({ ...Site.initial(), brief: 'first' });
  const first = Site.flows.flush();
  await new Promise(r => setTimeout(r, 0));
  Site._set({ ...Site.initial(), brief: 'second' });
  const second = Site.flows.flush();
  releaseFirst();
  await Promise.all([first, second]);
  assert.deepEqual(order, ['first', 'second']);
});

test('native progress stores actual stage and elapsed job data without percentage text', async () => {
  let resolveGenerate, request;
  const { Site } = load(async (op, opts) => {
    if (op.op === 'generate') { request = opts; return new Promise(resolve => { resolveGenerate = resolve; }); }
    return ok({ projects: [] });
  }, { native: true });
  Site._set({ ...Site.initial(), screen: 'plan', brief: 'robotics portfolio', plan: { questions: [], proposal: { pages: ['Home'], direction: '' } } });
  const run = Site.flows.generate();
  await new Promise(r => setTimeout(r, 0));
  request.onProgress('Writing index.html');
  assert.equal(Site.state.job.stage, 'Writing index.html');
  assert.equal(Site.state.job.status, 'running');
  assert.doesNotMatch(Site.state.job.stage, /%/);
  resolveGenerate(ok({ project: P() }));
  await run;
});

test('job steps append real stages, deduplicate repeats, and preserve a failed active step', () => {
  const { Site } = load(() => ok());
  let s = Site.reduce({ ...Site.initial(), screen: 'plan' }, { type: 'GEN_START' });
  assert.deepEqual(J(s.job.steps.map(step => [step.label, step.status])), [['Writing website', 'running']]);
  s = Site.reduce(s, { type: 'JOB_PROGRESS', stage: 'Website builder: writing file 1/2: index.html…' });
  s = Site.reduce(s, { type: 'JOB_PROGRESS', stage: 'Website builder: writing file 1/2: index.html…' });
  s = Site.reduce(s, { type: 'JOB_PROGRESS', stage: 'validating files…' });
  assert.deepEqual(J(s.job.steps.map(step => [step.label, step.status])), [['Writing website', 'completed'], ['Website builder: writing file 1/2: index.html…', 'completed'], ['validating files…', 'running']]);
  s = Site.reduce(s, { type: 'GEN_FAIL', code: 'model_failed', error: 'source check failed' });
  assert.equal(s.job.status, 'failed');
  assert.equal(s.job.steps.at(-1).status, 'failed');
  assert.equal(s.job.steps.at(-2).status, 'completed');
});

test('native retry reuses the exact last request, including skip-questions and replacement fields', async () => {
  const requests = [];
  const { Site } = load(async (op) => {
    if (op.op === 'generate') { requests.push(op); return requests.length === 1 ? { ok: false, code: 'model_failed', error: 'try again' } : ok({ project: P() }); }
    return ok({ projects: [] });
  }, { native: true });
  Site._set({ ...Site.initial(), screen: 'plan', brief: 'robotics portfolio', pagesText: 'Home', direction: 'blue', plan: { questions: [{ id: 'a', question: 'Audience?' }], proposal: { pages: ['Home'], direction: 'blue' } }, answers: { a: 'Teams' } });
  await Site.flows.generate(undefined, true);
  const first = JSON.parse(JSON.stringify(requests[0]));
  await Site.flows.retry();
  assert.deepEqual(J(requests[1]), first);
  assert.equal(Site.state.screen, 'project');
});

test('native delete: active project clears the saved workspace after deletion', async () => {
  const order = [];
  const { Site, ctx } = load(async (op) => {
    order.push(op.op);
    if (op.op === 'delete') return ok({ deleted: op.project_id });
    return ok({ projects: [] });
  }, { native: true });
  Site._set({ ...Site.initial(), screen: 'project', project: P(), projects: [P()] });
  Site.flows.deleteProject(P());
  await ctx._sheets[0].onYes();
  assert.equal(Site.state.screen, 'home');
  assert.equal(Site.state.draftAvailable, false);
  assert.ok(order.indexOf('workspace_clear') > order.indexOf('delete'));
});

test('engine terminal failure fails the active source step rather than marking it complete', () => {
  const { Site } = load(() => ok());
  let s = Site.reduce({ ...Site.initial(), screen: 'plan' }, { type: 'GEN_START' });
  s = Site.reduce(s, { type: 'JOB_PROGRESS', stage: 'Website builder: checking source references…' });
  const count = s.job.steps.length;
  s = Site.reduce(s, { type: 'JOB_PROGRESS', stage: 'Website builder: failed — source checks did not pass.' });
  assert.equal(s.job.steps.length, count);
  assert.equal(s.job.steps.at(-1).label, 'Website builder: checking source references…');
  assert.equal(s.job.steps.at(-1).status, 'failed');
  s = Site.reduce(s, { type: 'GEN_FAIL', code: 'quality_failed', error: 'Source checks failed.' });
  assert.equal(s.job.status, 'failed');
  assert.equal(s.job.steps.at(-1).status, 'failed');
});

test('library opens clear unrelated build history while workspace reopen preserves its conversation and steps', () => {
  const { Site } = load(() => ok());
  const first = P(), second = { ...P(), id: 'another-123', title: 'Another site' };
  let s = Site.reduce({ ...Site.initial(), screen: 'plan' }, { type: 'GEN_START' });
  s = Site.reduce(s, { type: 'GEN_OK', project: first });
  const job = s.job;
  s = Site.reduce(s, { type: 'BACK' });
  const switched = Site.reduce(s, { type: 'OPEN', project: second });
  assert.equal(switched.job, null);
  assert.equal(switched.log.length, 0);
  const log = [{ who: 'you', text: 'Make the header quieter' }, { who: 'adarsh', text: 'Change applied' }];
  const recovered = Site.reduce({ ...s, project: null, job, log }, { type: 'OPEN', project: first, recover: true });
  assert.deepEqual(J(recovered.job), J(job));
  assert.deepEqual(J(recovered.log), log);
});
