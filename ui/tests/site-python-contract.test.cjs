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
async def fake_model(messages, stage, **kwargs):
    if stage == 'site:plan':
        return json.dumps({'ready': True, 'questions': [{'id': 'audience', 'question': 'Audience?', 'options': ['Students', 'Teams']}], 'proposal': {'pages': ['Home'], 'direction': 'Blue and technical'}})
    if 'manifest' in stage:
        return json.dumps({'title': 'Robot Portfolio', 'summary': 'Built locally.', 'design': 'Blue and technical', 'files': [{'path': 'index.html', 'purpose': 'Portfolio homepage'}]})
    marker = messages[-1]['content'].rsplit('The exact completion marker to place on the final line is:\\n', 1)[1].splitlines()[0]
    return '<!doctype html><html><head><title>Robot</title></head><body><h1>Robot</h1></body></html>\\n' + marker
sb._ask_model = fake_model
if sb.is_model_op(op):
    result = asyncio.run(sb.handle_model(op, on_progress=stages.append))
else:
    result = sb.handle_local(op)
print(json.dumps({'result': result, 'stages': stages}))
`;
function mount(dir, events) {
  const ctx = { Backend: { isNative: () => true, site: async (op, options = {}) => {
    events.push(op.op);
    const child = spawnSync(process.env.PYTHON || 'python3', ['-c', python], {
      cwd: repo, input: JSON.stringify(op), encoding: 'utf8', maxBuffer: 2 * 1024 * 1024,
      env: { ...process.env, SITES_DIR: dir }, timeout: 30000
    });
    assert.equal(child.status, 0, child.stderr);
    const output = JSON.parse(child.stdout);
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
  const events = [], site = mount(dir, events);
  site._set({ ...site.initial(), screen: 'brief', brief: 'A blue portfolio for my robotics projects' });
  await site.flows.plan();
  assert.equal(site.state.screen, 'plan'); assert.equal(site.state.storageError, null);
  site._set({ ...site.state, answers: { audience: 'Teams' }, pagesText: 'Home', direction: 'Blue and technical' });
  await site.flows.generate(); await site.flows.flush();
  assert.equal(site.state.screen, 'project'); assert.equal(site.state.storageError, null);
  assert.equal(site.state.project.files[0].path, 'index.html');
  const disk = JSON.parse(fs.readFileSync(path.join(dir, '.workspace.json'), 'utf8'));
  assert.equal(typeof disk.job.startedAt, 'number'); assert.equal(disk.job.status, 'completed');
  assert.equal(disk.answers.audience, 'Teams'); assert.equal(disk.project_id, site.state.project.id);
  assert.ok(fs.existsSync(path.join(dir, disk.project_id, 'versions/v0001/index.html')));
  const restored = mount(dir, []); await restored.flows.recover();
  assert.equal(restored.state.project.id, site.state.project.id);
  assert.equal(restored.state.answers.audience, 'Teams'); assert.equal(restored.state.error, null);
  await restored.flows.preview();
  assert.equal(restored.state.project.previewed_version, 1);
  await restored.flows.exportZip();
  assert.equal(restored.state.error, null);
  assert.equal(restored.state.project.exported_version, 1);
  assert.ok(fs.existsSync(path.join(dir, 'robot-portfolio-v1.zip')));
  await restored.flows.flush();
  assert.ok(events.indexOf('workspace_save') < events.indexOf('generate'));
});
