'use strict';
/* Actual phone-workspace schema exercised across JS and Python, with no model/network calls. */
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const vm = require('node:vm');
const { spawnSync } = require('node:child_process');
const repo = path.resolve(__dirname, '../..');
const source = fs.readFileSync(path.join(repo, 'ui/src/js/04-site.js'), 'utf8');
const python = `
import asyncio, json, sys
import site_builder as sb
op = json.load(sys.stdin)
stages = []
models = []
async def fake_model(messages, stage, **kwargs):
    if stage == 'site:plan':
        return json.dumps({'ready': True, 'questions': [{'id': 'audience', 'question': 'Audience?', 'options': ['Students', 'Teams']}], 'proposal': {'pages': ['Home'], 'direction': 'Blue and technical'}})
    if 'manifest' in stage:
        return json.dumps({'title': 'Robot Portfolio', 'summary': 'Built locally.', 'design': 'Blue and technical', 'files': [
            {'path': 'index.html', 'purpose': 'Portfolio homepage with project navigation'},
            {'path': 'styles.css', 'purpose': 'Responsive layout and shared colours'},
            {'path': 'main.js', 'purpose': 'Working navigation toggle'}]})
    marker = messages[-1]['content'].rsplit('The exact completion marker to place on the final line is:\\n', 1)[1].splitlines()[0]
    path = messages[-1]['content'].split('Create this one file: ', 1)[1].splitlines()[0]
    files = {
        'index.html': '<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>Robot Portfolio</title><link rel="stylesheet" href="styles.css"><script src="main.js" defer></script></head><body><header><a href="#work">Projects</a><button id="nav-toggle" type="button" aria-expanded="false" aria-controls="work">Show work</button></header><main id="work"><h1>Robot Portfolio</h1><p>Experimental robotics projects.</p></main></body></html>',
        'styles.css': ':root{--accent:#0a6f8c}body{margin:0;color:#112233;font-family:system-ui}main{max-width:70rem;padding:clamp(1rem,5vw,4rem);margin:auto}a{color:var(--accent)}button:focus-visible{outline:3px solid var(--accent)}',
        'main.js': 'const toggle=document.getElementById("nav-toggle");toggle.addEventListener("click",()=>toggle.setAttribute("aria-expanded",String(toggle.getAttribute("aria-expanded")!=="true")));'
    }
    if path == 'main.js':
        assert '--accent' in messages[-1]['content'], 'Shared CSS must reach the JavaScript file context'
    if 'broken-link-fixture' in str(op.get('instruction', '')) and path == 'index.html':
        files[path] = files[path].replace('styles.css', 'missing.css')
    return files[path] + '\\n' + marker
sb._ask_model = fake_model
async def fake_team(model_label, messages, stage, **kwargs):
    models.append({'label': model_label, 'stage': stage})
    if stage == 'site:team:architect':
        return json.dumps({'direction': 'Blue and technical', 'pages': ['Home'], 'components': ['Accessible header'], 'acceptance': ['Responsive layout']})
    if stage == 'site:team:frontend-guidance':
        return json.dumps({'component_guidance': ['Use semantic markup and local shared styles.']})
    if stage == 'site:team:media-requirements':
        return json.dumps({'analysis': 'Written brief only.', 'requirements': ['Use local procedural geometry'], 'unknowns': []})
    if stage in ('site:team:visual-source-review', 'site:team:review', 'site:team:review:final'):
        return json.dumps({'findings': []})
    if stage == 'site:team:fixer':
        return json.dumps({'files': []})
    return await fake_model(messages, stage, **kwargs)
sb._ask_team_model = fake_team
# Keep the actual dispatch/contextvar path so opted-in UI requests really use the strict team.
original_ask = sb._ask_model
async def dispatch_fake(messages, stage, **kwargs):
    label = sb._TEAM_MODEL.get()
    return await fake_team(label, messages, stage, **kwargs) if label else await original_ask(messages, stage, **kwargs)
sb._ask_model = dispatch_fake
if sb.is_model_op(op):
    result = asyncio.run(sb.handle_model(op, on_progress=stages.append))
else:
    result = sb.handle_local(op)
print(json.dumps({'result': result, 'stages': stages, 'models': models}))
`;
function invokePython(dir, op) {
  const child = spawnSync(process.env.PYTHON || 'python3', ['-c', python], {
    cwd: repo, input: JSON.stringify(op), encoding: 'utf8', maxBuffer: 2 * 1024 * 1024,
    env: { ...process.env, SITES_DIR: dir }, timeout: 30000
  });
  assert.equal(child.status, 0, child.stderr);
  return JSON.parse(child.stdout);
}
function mount(dir, events, modelEvents = []) {
  const ctx = { Backend: { isNative: () => true, site: async (op, options = {}) => {
    events.push(op.op);
    const output = invokePython(dir, op);
    modelEvents.push(...output.models);
    if (options.onProgress) output.stages.forEach(options.onProgress);
    return output.result;
  } }, App: { show() {} }, h() { throw new Error('No DOM needed'); }, console, window: { AdarshNative: {
    sitePreview: () => JSON.stringify({ ok: true }),
    saveZip: (name, base64) => {
      const output = path.join(dir, name);
      fs.writeFileSync(output, Buffer.from(base64, 'base64'));
      return JSON.stringify({ ok: true, name, path: output });
    }
  } }, document: {},
    setTimeout, clearTimeout, AbortController, DOMException, confirmSheet() {}, toast() {}, icon() {} };
  vm.createContext(ctx); vm.runInContext(source + '\nthis.Site = Site;', ctx);
  return ctx.Site;
}

test('actual JS job timestamps, choices, generated files and recovery survive Python phone storage', async t => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'adarsh-site-contract-'));
  t.after(() => fs.rmSync(dir, { recursive: true, force: true }));
  const events = [], modelEvents = [], site = mount(dir, events, modelEvents);
  site._set({ ...site.initial(), screen: 'brief', brief: 'A blue portfolio for my robotics projects' });
  await site.flows.plan();
  assert.equal(site.state.screen, 'plan'); assert.equal(site.state.storageError, null);
  site._set({ ...site.state, answers: { audience: 'Teams' }, pagesText: 'Home', direction: 'Blue and technical' });
  await site.flows.generate(); await site.flows.flush();
  assert.equal(site.state.screen, 'project'); assert.equal(site.state.storageError, null);
  assert.equal(site.state.project.team_enabled, true);
  assert.deepEqual([...new Set(modelEvents.map(row => row.label))].sort(), ['kimi-k3.1-pro', 'laguna-xs-2.1', 'glm-5.3-flash', 'nemotron-ultra'].sort());
  assert.equal(site.state.project.files[0].path, 'index.html');
  const disk = JSON.parse(fs.readFileSync(path.join(dir, '.workspace.json'), 'utf8'));
  assert.equal(typeof disk.job.startedAt, 'number'); assert.equal(disk.job.status, 'completed');
  assert.equal(disk.answers.audience, 'Teams'); assert.equal(disk.project_id, site.state.project.id);
  assert.ok(disk.job.steps.length >= 5);
  assert.ok(disk.job.steps.every(step => step.status === 'completed' && typeof step.at === 'number'));
  assert.ok(disk.job.steps.some(step => /styles\.css/.test(step.label)));
  assert.ok(disk.job.steps.some(step => /check|validat/i.test(step.label)));
  assert.ok(disk.job.steps.some(step => /sav/i.test(step.label)));
  assert.equal(site.state.project.quality.scope, 'source');
  assert.ok(Array.isArray(site.state.project.quality.issues));
  assert.ok(fs.existsSync(path.join(dir, disk.project_id, 'versions/v0001/index.html')));
  const restored = mount(dir, []); await restored.flows.recover();
  assert.equal(restored.state.project.id, site.state.project.id);
  assert.equal(restored.state.answers.audience, 'Teams'); assert.equal(restored.state.error, null);
  assert.deepEqual(JSON.parse(JSON.stringify(restored.state.job.steps)), disk.job.steps);
  assert.ok(disk.log.length > 0);
  assert.deepEqual(JSON.parse(JSON.stringify(restored.state.log)), disk.log);
  await restored.flows.preview();
  assert.equal(restored.state.project.previewed_version, 1);
  await restored.flows.exportZip();
  assert.equal(restored.state.error, null);
  assert.equal(restored.state.project.exported_version, 1);
  assert.ok(fs.existsSync(path.join(dir, 'robot-portfolio-v1.zip')));
  await restored.flows.flush();
  assert.ok(events.indexOf('workspace_save') < events.indexOf('generate'));
});

test('production 3D Website UI request reaches all seven Python team roles and keeps RTL settings on recovery', async t => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'adarsh-site-3d-contract-'));
  t.after(() => fs.rmSync(dir, { recursive: true, force: true }));
  const modelEvents = [], site = mount(dir, [], modelEvents);
  site._set({ ...site.initial(), screen: 'brief', site_mode: '3d', language: 'ar', brief: 'A procedural 3D robotics portfolio in Arabic' });
  await site.flows.plan(); await site.flows.generate(); await site.flows.flush();
  assert.equal(site.state.error, null);
  assert.equal(site.state.project.site_mode, '3d');
  assert.equal(site.state.project.language, 'ar');
  assert.equal(site.state.project.team_enabled, true);
  assert.equal(new Set(modelEvents.map(row => row.label)).size, 7);
  assert.ok(modelEvents.some(row => row.label === 'nemotron-super-vl' && row.stage === 'site:team:visual-source-review'));
  assert.ok(modelEvents.some(row => row.label === 'nemotron-lightning' && row.stage === 'site:team:fixer'));
  assert.ok(modelEvents.some(row => row.label === 'nemotron-nano-omni' && row.stage === 'site:team:media-requirements'));
  const content = fs.readFileSync(path.join(dir, site.state.project.id, 'versions/v0001/index.html'), 'utf8');
  assert.match(content, /<html lang="ar" dir="rtl">/);
  const recovered = mount(dir, []); await recovered.flows.recover();
  assert.equal(recovered.state.site_mode, '3d'); assert.equal(recovered.state.language, 'ar');
});

test('Python phone storage preserves completed steps and fails only the active step after interruption', async t => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'adarsh-site-timeline-'));
  t.after(() => fs.rmSync(dir, { recursive: true, force: true }));
  const at = Date.now() - 20000;
  const workspace = {
    schema: 1, screen: 'plan', tab: 'chat', brief: 'A robotics portfolio', answers: {}, log: [],
    job: { op: 'generate', stage: 'Writing styles.css', status: 'running', startedAt: at, steps: [
      { label: 'Creating the design and file plan', status: 'completed', at },
      { label: 'Writing styles.css', status: 'running', at: at + 10000 }
    ] }
  };
  const saved = invokePython(dir, { op: 'workspace_save', workspace }).result;
  assert.equal(saved.ok, true);
  assert.equal(saved.workspace.job.steps.length, 2);
  const site = mount(dir, []); await site.flows.recover();
  assert.equal(site.state.error.code, 'interrupted');
  assert.equal(site.state.job.status, 'failed');
  assert.equal(site.state.job.steps[0].status, 'completed');
  assert.equal(site.state.job.steps[1].status, 'failed');
  const disk = JSON.parse(fs.readFileSync(path.join(dir, '.workspace.json'), 'utf8'));
  assert.equal(disk.job.steps[0].status, 'completed');
  assert.equal(disk.job.steps[1].status, 'failed');
  // Old schema-1 workspaces without steps continue to load safely.
  delete workspace.job.steps;
  workspace.job.status = 'completed';
  assert.equal(invokePython(dir, { op: 'workspace_save', workspace }).result.ok, true);
  const legacy = mount(dir, []); await legacy.flows.recover();
  assert.equal(legacy.state.storageError, null);
  assert.equal(legacy.state.brief, workspace.brief);
});

test('a source-check repair failure travels through the real engine without committing a broken revision', async t => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'adarsh-site-quality-'));
  t.after(() => fs.rmSync(dir, { recursive: true, force: true }));
  const site = mount(dir, []);
  site._set({ ...site.initial(), screen: 'brief', brief: 'A blue portfolio for my robotics projects' });
  await site.flows.plan(); await site.flows.generate();
  assert.equal(site.state.screen, 'project');
  const id = site.state.project.id;
  const original = fs.readFileSync(path.join(dir, id, 'versions/v0001/index.html'), 'utf8');
  site._set({ ...site.state, instruction: 'Apply the broken-link-fixture revision' });
  await site.flows.revise(); await site.flows.flush();
  assert.equal(site.state.project.id, id);
  assert.equal(site.state.project.current, 1);
  assert.equal(site.state.project.latest, 1);
  assert.ok(site.state.error, 'The broken revision must be an explicit failure');
  assert.equal(site.state.job.status, 'failed');
  assert.ok(site.state.job.steps.some(step => /repair/i.test(step.label)));
  assert.equal(site.state.job.steps.at(-1).status, 'failed');
  assert.equal(fs.readFileSync(path.join(dir, id, 'versions/v0001/index.html'), 'utf8'), original);
  assert.equal(fs.existsSync(path.join(dir, id, 'versions/v0002')), false);
  const disk = JSON.parse(fs.readFileSync(path.join(dir, '.workspace.json'), 'utf8'));
  assert.equal(disk.instruction, 'Apply the broken-link-fixture revision');
  assert.equal(disk.job.status, 'failed');
});

test('Website restore confirmation copies a retained version into a new phone-local revision', async t => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'adarsh-site-restore-contract-'));
  t.after(() => fs.rmSync(dir, { recursive: true, force: true }));
  const events = [], site = mount(dir, events);
  site._set({ ...site.initial(), screen: 'brief', brief: 'A portfolio for robotics projects' });
  await site.flows.plan(); await site.flows.generate();
  const id = site.state.project.id;
  const original = fs.readFileSync(path.join(dir, id, 'versions/v0001/index.html'), 'utf8');
  const edit = invokePython(dir, { op: 'save_file', project_id: id, path: 'index.html', content: original.replace('Experimental robotics', 'Updated robotics') });
  assert.equal(edit.result.ok, true);
  await site.flows.openProject(id);
  assert.equal(site.state.project.current, 2);
  await site.flows.restorePrevious();
  assert.equal(site.state.project.current, 2, 'No restore without the confirmation callback');
  assert.equal(events.includes('restore'), false);
  await site.flows.restorePrevious(1, true); await site.flows.flush();
  assert.equal(site.state.phase, 'idle'); assert.equal(site.state.error, null);
  assert.equal(site.state.project.current, 3);
  assert.ok(events.includes('restore'));
  assert.equal(fs.readFileSync(path.join(dir, id, 'versions/v0003/index.html'), 'utf8'), original);
  assert.match(fs.readFileSync(path.join(dir, id, 'versions/v0002/index.html'), 'utf8'), /Updated robotics/);
});
