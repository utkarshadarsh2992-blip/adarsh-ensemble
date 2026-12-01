'use strict';
/* 04-site.js : standalone Website mode. Generated files are never rendered in this page. */
const Site = (() => {
  const MODEL_OPS = ['plan', 'generate', 'revise'];
  const BUSY = ['planning', 'generating', 'revising', 'exporting'];
  const SCHEMA = 1;
  const VALID_SCREENS = ['home', 'brief', 'plan', 'project'];
  const VALID_TABS = ['chat', 'files', 'preview'];
  const ID_RE = /^[a-z0-9][a-z0-9-]{2,39}$/;
  const PATH_RE = /^[A-Za-z0-9][A-Za-z0-9._-]*(?:\/[A-Za-z0-9][A-Za-z0-9._-]*)*$/;

  const initial = () => ({
    screen: 'home', tab: 'chat', phase: 'idle',
    projects: [], project: null,
    brief: '', plan: null, answers: {}, pagesText: '', direction: '',
    instruction: '', log: [], edit: null,
    error: null, storageError: null, notice: null, confirmLeave: null,
    job: null, draftAvailable: false,
    /* Internal-only retry metadata. It is deliberately not written to workspace storage. */
    lastRequest: null, retryFingerprint: null
  });

  const dirty = (s) => !!(s.edit && s.edit.text !== s.edit.orig);
  const busy = (s) => BUSY.includes(s.phase);
  const nativeBackend = () => typeof Backend !== 'undefined' && typeof Backend.isNative === 'function';
  const nativeOnlyBlocked = () => nativeBackend() && !Backend.isNative();
  const now = () => Date.now();
  const copy = (v) => { try { return JSON.parse(JSON.stringify(v)); } catch (_) { return v; } };
  const safeScreen = (v) => VALID_SCREENS.includes(v) ? v : 'home';
  const safeTab = (v) => VALID_TABS.includes(v) ? v : 'chat';
  const projectOK = (p) => {
    if (!p || typeof p !== 'object' || Array.isArray(p) || typeof p.id !== 'string' || !ID_RE.test(p.id)) return false;
    if (typeof p.title !== 'string' || !p.title.trim() || typeof p.summary !== 'string') return false;
    if (!Number.isInteger(p.current) || p.current <= 0 || !Number.isInteger(p.latest) || p.latest <= 0 || p.current > p.latest) return false;
    if (!Array.isArray(p.files) || !p.files.length) return false;
    const paths = new Set();
    for (const f of p.files) {
      if (!f || typeof f !== 'object' || typeof f.path !== 'string' || !PATH_RE.test(f.path) || paths.has(f.path)) return false;
      if (!Number.isInteger(f.bytes) || f.bytes < 0) return false;
      paths.add(f.path);
    }
    return paths.has('index.html');
  };
  const planOK = (p) => {
    if (!p || typeof p !== 'object' || Array.isArray(p) || !p.proposal || typeof p.proposal !== 'object') return false;
    if (!Array.isArray(p.proposal.pages) || !p.proposal.pages.length || p.proposal.pages.some(x => typeof x !== 'string' || !x.trim())) return false;
    if (typeof p.proposal.direction !== 'string') return false;
    if (p.questions != null && (!Array.isArray(p.questions) || p.questions.some(q => {
      if (!q || typeof q !== 'object' || Array.isArray(q) || typeof q.id !== 'string' || !q.id.trim() || typeof q.question !== 'string' || !q.question.trim()) return true;
      return q.options != null && (!Array.isArray(q.options) || q.options.some(o => typeof o !== 'string' || !o.trim()));
    }))) return false;
    return true;
  };

  const jobStart = (s, op, stage) => ({ ...s, job: { op, stage, startedAt: now(), status: 'running' } });
  const jobEnd = (s, status) => s.job ? { ...s, job: { ...s.job, status, endedAt: now() } } : s;
  const fail = (s, ev) => {
    const next = { ...s, phase: 'idle', error: { code: ev.code || 'error', message: String(ev.error || 'Something went wrong.') } };
    return jobEnd(next, ev.code === 'cancelled' ? 'cancelled' : 'failed');
  };

  function reduce(s, ev) {
    switch (ev.type) {
      case 'LIST_OK': return { ...s, projects: Array.isArray(ev.projects) ? ev.projects : [] };
      case 'DELETE_OK': return { ...s, screen: 'home', project: null, edit: null, log: [], projects: s.projects.filter(p => p.id !== ev.id), error: null, notice: 'Website project deleted.' };
      case 'DELETE_FAIL': return { ...s, error: { code: ev.code || 'delete', message: String(ev.error || 'Could not delete the project.') }, notice: null };
      case 'NEW': return busy(s) ? s : { ...s, screen: 'brief', tab: 'chat', project: null, edit: null, brief: '', plan: null, answers: {}, pagesText: '', direction: '', instruction: '', log: [], error: null, notice: null, storageError: null, job: null, lastRequest: null, retryFingerprint: null, draftAvailable: true };
      case 'CONTINUE': return busy(s) ? s : { ...s, screen: planOK(s.plan) ? 'plan' : 'brief', notice: null };
      case 'BRIEF': return { ...s, brief: ev.text, draftAvailable: true };
      case 'INSTRUCTION': return { ...s, instruction: ev.text, draftAvailable: true };
      case 'ANSWER': return { ...s, answers: { ...s.answers, [ev.id]: ev.value }, draftAvailable: true };
      case 'PAGES': return { ...s, pagesText: ev.text, draftAvailable: true };
      case 'DIRECTION': return { ...s, direction: ev.text, draftAvailable: true };
      case 'PLAN_START': return busy(s) ? s : jobStart({ ...s, phase: 'planning', error: null, storageError: null }, 'plan', 'Planning website');
      case 'PLAN_OK': return jobEnd({ ...s, phase: 'idle', screen: 'plan', plan: ev.plan,
        pagesText: (ev.plan.proposal.pages || []).join(', '), direction: ev.plan.proposal.direction || '', error: null, draftAvailable: true }, 'completed');
      case 'PLAN_FAIL': return fail(s, ev);
      case 'GEN_START': return busy(s) ? s : jobStart({ ...s, phase: 'generating', error: null, storageError: null }, 'generate', 'Writing website');
      case 'GEN_OK': return jobEnd({ ...s, phase: 'idle', screen: 'project', tab: 'chat', project: ev.project, edit: null, instruction: '',
        log: [{ who: 'adarsh', text: 'Generated: ' + (ev.project.summary || ev.project.title || 'your website') }], error: null, draftAvailable: true, lastRequest: null, retryFingerprint: null }, 'completed');
      case 'GEN_FAIL': return fail(s, ev);
      case 'REV_START': return busy(s) || dirty(s) ? s : jobStart({ ...s, phase: 'revising', error: null, storageError: null }, 'revise', 'Applying change');
      case 'REV_OK': return jobEnd({ ...s, phase: 'idle', project: ev.project, instruction: '', error: null, lastRequest: null, retryFingerprint: null,
        log: [...s.log, { who: 'you', text: ev.instruction }, { who: 'adarsh', text: 'Done. Now version ' + ev.project.current + '.' }] }, 'completed');
      case 'REV_FAIL': return fail({ ...s, log: [...s.log, { who: 'you', text: ev.instruction || '' }, { who: 'adarsh', text: 'Not applied: ' + String(ev.error || '').slice(0, 160) + ' Your site is unchanged.' }] }, ev);
      case 'OPEN': return { ...s, screen: 'project', tab: 'chat', project: ev.project, edit: null, instruction: '', error: null, notice: null,
        draftAvailable: true, log: s.project && s.project.id === ev.project.id ? s.log : [] };
      case 'OPEN_FAIL': return { ...s, error: { code: ev.code || 'open', message: String(ev.error || 'Could not open the project.') } };
      case 'TAB': return { ...s, tab: safeTab(ev.tab) };
      case 'EDIT_OPEN': return { ...s, tab: 'files', edit: { path: ev.path, text: ev.text, orig: ev.text }, draftAvailable: true };
      case 'EDIT_CHANGE': return s.edit ? { ...s, edit: { ...s.edit, text: ev.text }, draftAvailable: true } : s;
      case 'EDIT_CLOSE': return { ...s, edit: null };
      case 'SAVE_OK': return { ...s, project: ev.project, edit: s.edit ? { ...s.edit, orig: s.edit.text } : null, error: null, notice: 'Saved as a new version.' };
      case 'SAVE_FAIL': return { ...s, error: { code: ev.code || 'save', message: String(ev.error || 'Could not save.') } };
      case 'PREVIEW_OK': return { ...s, project: ev.project || s.project, error: null, notice: ev.marked === false ? 'Preview opened, but its saved status could not be updated.' : 'Preview opened. It runs offline and sandboxed.' };
      case 'PREVIEW_FAIL': return { ...s, error: { code: 'preview', message: String(ev.error || 'Preview is not available.') } };
      case 'EXPORT_START': return busy(s) || dirty(s) ? s : jobStart({ ...s, phase: 'exporting', error: null }, 'export', 'Preparing ZIP');
      case 'EXPORT_OK': return jobEnd({ ...s, phase: 'idle', project: ev.project || s.project, notice: 'Exported ' + ev.name + (ev.path ? ' to ' + ev.path : '') + '. Not uploaded or published.' }, 'completed');
      case 'EXPORT_SAVED_UNMARKED': return jobEnd({ ...s, phase: 'idle', error: { code: 'export_metadata', message: 'ZIP saved, but export record could not be updated.' } }, 'failed');
      case 'EXPORT_FAIL': return fail(s, ev);
      case 'JOB_PROGRESS': return s.job ? { ...s, job: { ...s.job, stage: String(ev.stage || '').slice(0, 160) || s.job.stage } } : s;
      case 'CANCELLED': return fail({ ...s, error: null }, { code: 'cancelled', error: 'Stopped. Your project was not changed.' });
      case 'WORKSPACE_SAVE_ERROR': return { ...s, storageError: { code: ev.code || 'workspace_save', message: String(ev.error || 'This phone could not save the Website draft.') } };
      case 'WORKSPACE_SAVE_OK': return { ...s, storageError: null };
      case 'MODEL_SAVE_BLOCKED': return { ...s, phase: 'idle', job: null, lastRequest: null, retryFingerprint: null, error: null };
      case 'RECOVER': return { ...s, screen: safeScreen(ev.workspace.screen), tab: safeTab(ev.workspace.tab), brief: typeof ev.workspace.brief === 'string' ? ev.workspace.brief : '',
        plan: planOK(ev.workspace.plan) ? ev.workspace.plan : null,
        answers: ev.workspace.answers && typeof ev.workspace.answers === 'object' ? ev.workspace.answers : {},
        pagesText: typeof ev.workspace.pagesText === 'string' ? ev.workspace.pagesText : '',
        direction: typeof ev.workspace.direction === 'string' ? ev.workspace.direction : '',
        instruction: typeof ev.workspace.instruction === 'string' ? ev.workspace.instruction : '',
        log: Array.isArray(ev.workspace.log) ? ev.workspace.log : [],
        edit: ev.workspace.edit && typeof ev.workspace.edit === 'object' ? ev.workspace.edit : null,
        error: ev.workspace.error || null, job: ev.workspace.job || null, project: null,
        draftAvailable: true };
      case 'RECOVER_INTERRUPTED': return { ...s, error: { code: 'interrupted', message: 'Previous build was interrupted. Check saved projects before retrying; your draft is kept.' }, job: s.job ? { ...s.job, status: 'failed', endedAt: now() } : null, draftAvailable: true };
      case 'DISMISS': return { ...s, error: null, notice: null, storageError: null };
      case 'BACK': {
        if (s.confirmLeave) return s;
        if (busy(s) || dirty(s)) return { ...s, confirmLeave: busy(s) ? 'busy' : 'dirty' };
        if (s.screen === 'project') return { ...s, screen: 'home', project: null, edit: null, log: [] };
        if (s.screen === 'plan') return { ...s, screen: 'brief' };
        if (s.screen === 'brief') return { ...s, screen: 'home' };
        return { ...s, left: true };
      }
      case 'LEAVE_CONFIRM': {
        const base = { ...s, confirmLeave: null, phase: 'idle', edit: null };
        return s.screen === 'project' ? { ...base, screen: 'home', project: null, log: [] } : { ...base, screen: 'home' };
      }
      case 'LEAVE_CANCEL': return { ...s, confirmLeave: null };
      default: return s;
    }
  }

  const stateChips = (p) => {
    const chips = ['Generated'];
    if (p && p.previewed_version && p.previewed_version === p.current) chips.push('Previewed');
    if (p && p.exported_version && p.exported_version === p.current) chips.push('Exported');
    return chips;
  };

  const call = (op, o) => Backend.site(op, o);
  let ST = initial(), root = null, aborter = null, redrawOuter = null;
  let operationToken = 0, localToken = 0, stateVersion = 0, elapsedTimer = 0;
  let localSaveBusy = false;
  let saveTimer = 0, savePending = false, saveChain = Promise.resolve(), workspaceAttempted = false;
  const isDraftMutation = (ev) => !['LIST_OK', 'WORKSPACE_SAVE_OK', 'WORKSPACE_SAVE_ERROR', 'JOB_PROGRESS'].includes(ev.type);
  const invalidateLocal = () => { localToken++; localSaveBusy = false; };
  const dispatch = (ev, opts = {}) => {
    if (ev.type === 'LIST_OK') {
      ST = reduce(ST, ev);
      if (ST.screen === 'home') paint();
      return ST;
    }
    if (['NEW', 'OPEN', 'DELETE_OK', 'EDIT_OPEN', 'EDIT_CLOSE', 'BACK', 'LEAVE_CONFIRM'].includes(ev.type)) invalidateLocal();
    const before = ST; ST = reduce(ST, ev); if (ST !== before && isDraftMutation(ev)) stateVersion++;
    paint();
    if (!opts.silent) scheduleWorkspaceSave();
    return ST;
  };
  const quiet = (ev) => { const before = ST; ST = reduce(ST, ev); if (ST !== before && isDraftMutation(ev)) stateVersion++; scheduleWorkspaceSave(); };

  const workspaceEnabled = () => nativeBackend() && Backend.isNative();
  const workspaceData = () => ({ schema: SCHEMA, screen: ST.screen, tab: ST.tab, brief: ST.brief, plan: copy(ST.plan), answers: copy(ST.answers),
    pagesText: ST.pagesText, direction: ST.direction, instruction: ST.instruction, project_id: ST.project ? ST.project.id : null,
    log: copy(ST.log.slice(-40)), edit: copy(ST.edit), error: copy(ST.error), job: copy(ST.job) });
  const workspaceStatus = (ev) => {
    const before = ST;
    ST = reduce(ST, ev);
    if (ST !== before) updateStatusDom();
  };
  const workspaceError = (code, message) => workspaceStatus({ type: 'WORKSPACE_SAVE_ERROR', code, error: message });
  function enqueueWorkspaceSave() {
    if (!workspaceEnabled()) return Promise.resolve(true);
    savePending = false;
    const snapshot = workspaceData();
    saveChain = saveChain.catch(() => false).then(async () => {
      try {
        const r = await call({ op: 'workspace_save', workspace: snapshot });
        if (!r || r.ok !== true) { workspaceError((r && r.code) || 'workspace_save', (r && r.error) || 'Could not save this Website draft on the phone.'); return false; }
        workspaceStatus({ type: 'WORKSPACE_SAVE_OK' }); return true;
      } catch (_) { workspaceError('workspace_save', 'Could not save this Website draft on the phone.'); return false; }
    });
    return saveChain;
  }
  function scheduleWorkspaceSave() {
    if (!workspaceEnabled()) return;
    savePending = true; clearTimeout(saveTimer);
    saveTimer = setTimeout(() => { saveTimer = 0; enqueueWorkspaceSave(); }, 180);
  }
  async function flushWorkspace() {
    if (!workspaceEnabled()) return true;
    clearTimeout(saveTimer); saveTimer = 0;
    if (savePending) await enqueueWorkspaceSave();
    try { await saveChain; } catch (_) { return false; }
    return !ST.storageError;
  }
  async function clearWorkspace() {
    if (!workspaceEnabled()) return true;
    if (!(await flushWorkspace())) return false;
    try {
      const r = await call({ op: 'workspace_clear' });
      if (!r || r.ok !== true) { workspaceError((r && r.code) || 'workspace_clear', (r && r.error) || 'Could not clear the saved Website draft.'); return false; }
      ST = { ...ST, draftAvailable: false }; stateVersion++; paint();
      return true;
    } catch (_) { workspaceError('workspace_clear', 'Could not clear the saved Website draft.'); return false; }
  }

  const fingerprint = () => JSON.stringify({ brief: ST.brief, plan: ST.plan, answers: ST.answers, pagesText: ST.pagesText, direction: ST.direction,
    instruction: ST.instruction, project: ST.project && ST.project.id, edit: ST.edit && { path: ST.edit.path, text: ST.edit.text } });
  const canRetry = (s = ST) => !!(s.lastRequest && s.retryFingerprint && s.retryFingerprint === fingerprint());
  const stageFor = (phase) => ({ planning: 'Planning website', generating: 'Writing website', revising: 'Applying change', exporting: 'Preparing ZIP' })[phase] || 'Working';
  const elapsed = (job) => job && job.startedAt ? Math.max(0, (job.status === 'running' ? now() : (job.endedAt || now())) - job.startedAt) : 0;
  const elapsedText = (ms) => { const sec = Math.floor(ms / 1000); return String(Math.floor(sec / 60)).padStart(2, '0') + ':' + String(sec % 60).padStart(2, '0'); };
  function updateProgressDom() {
    if (!root || !ST.job) return;
    const p = root.querySelector('.site-prog'), e = root.querySelector('.site-elapsed');
    if (p) p.textContent = ST.job.stage || stageFor(ST.phase);
    if (e) e.textContent = elapsedText(elapsed(ST.job));
  }
  const progressTick = () => { updateProgressDom(); if (ST.job && ST.job.status === 'running') elapsedTimer = setTimeout(progressTick, 1000); };

  function setProgress(token, text) {
    if (token !== operationToken || !ST.job) return;
    ST = reduce(ST, { type: 'JOB_PROGRESS', stage: text });
    updateProgressDom(); scheduleWorkspaceSave();
  }
  function requestMeta(req, start, ok, bad, extra) { return { req: copy(req), start, ok, bad, extra: extra || {}, fingerprint: fingerprint() }; }
  function validResponse(r, op) {
    if (!r || r.ok !== true) return { ok: false, code: (r && r.code) || 'error', error: (r && r.error) || 'No answer from the engine.' };
    if (op.op === 'plan' && !planOK(r.plan)) return { ok: false, code: 'bad_response', error: 'The Website model returned an invalid plan. Your draft was kept.' };
    if ((op.op === 'generate' || op.op === 'revise') && !projectOK(r.project)) return { ok: false, code: 'bad_response', error: 'The Website model returned no valid project. Your last-good project was kept.' };
    return { ok: true };
  }

  async function modelOp(op, start, ok, bad, extra = {}, meta = null) {
    if (nativeOnlyBlocked()) { dispatch({ type: bad, code: 'native_required', error: 'Website building is available in the Android app only. Open the Android app to continue.' }); return; }
    if (busy(ST) || (start === 'REV_START' && dirty(ST))) return;
    if (!(await flushWorkspace()) || busy(ST)) return;
    const before = ST.phase; dispatch({ type: start }, { silent: true });
    if (before !== 'idle' || ST.phase === 'idle') return;
    const token = ++operationToken;
    const reqMeta = meta || requestMeta(op, start, ok, bad, extra);
    ST = { ...ST, lastRequest: reqMeta, retryFingerprint: reqMeta.fingerprint };
    scheduleWorkspaceSave();
    if (!(await flushWorkspace())) {
      if (token === operationToken) dispatch({ type: 'MODEL_SAVE_BLOCKED' }, { silent: true });
      return;
    }
    if (token !== operationToken || !busy(ST)) return;
    aborter = new AbortController();
    try {
      const r = await call(op, { signal: aborter.signal, onProgress: (t) => setProgress(token, t) });
      if (token !== operationToken) { refreshList().catch(() => {}); return; }
      const checked = validResponse(r, op);
      if (checked.ok) { dispatch({ type: ok, ...(r.plan ? { plan: r.plan } : { project: r.project }), ...extra }); refreshList().catch(() => {}); }
      else dispatch({ type: bad, code: checked.code, error: checked.error, ...extra });
    } catch (e) {
      if (token !== operationToken) return;
      dispatch({ type: bad, code: e && e.name === 'AbortError' ? 'cancelled' : 'error', error: e && e.name === 'AbortError' ? 'Stopped. Your project was not changed.' : 'Could not reach the engine.', ...extra });
    } finally { if (token === operationToken) aborter = null; }
  }
  const pagesList = () => String(ST.pagesText || '').split(',').map(x => x.trim()).filter(Boolean).slice(0, 10);
  const answersList = () => (planOK(ST.plan) ? (ST.plan.questions || []) : []).map(q => ({ id: q.id, question: q.question, answer: ST.answers[q.id] || '' })).filter(a => a.answer);
  const doPlan = () => modelOp({ op: 'plan', brief: ST.brief }, 'PLAN_START', 'PLAN_OK', 'PLAN_FAIL');
  const doGenerate = (replaceId, skipQuestions = false) => {
    if (!replaceId && (ST.screen !== 'plan' || !planOK(ST.plan))) return;
    return modelOp({ op: 'generate', brief: ST.brief, answers: skipQuestions ? [] : answersList(), proposal: { pages: pagesList(), direction: ST.direction },
      ...(replaceId ? { project_id: replaceId, confirm_replace: true } : {}) }, 'GEN_START', 'GEN_OK', 'GEN_FAIL');
  };
  const doRevise = () => { const instruction = ST.instruction.trim(); if (!instruction || !ST.project) return;
    return modelOp({ op: 'revise', project_id: ST.project.id, instruction }, 'REV_START', 'REV_OK', 'REV_FAIL', { instruction }); };
  const retryLast = () => { if (!canRetry() || busy(ST)) return; const m = ST.lastRequest; return modelOp(m.req, m.start, m.ok, m.bad, m.extra, m); };

  async function refreshList() { if (nativeOnlyBlocked()) return; try { const r = await call({ op: 'list' }); if (r && r.ok) dispatch({ type: 'LIST_OK', projects: r.projects }, { silent: true }); } catch (_) {} }
  async function openProject(id, options = {}) {
    if (!id || busy(ST) || nativeOnlyBlocked()) return;
    invalidateLocal();
    if (!(await flushWorkspace())) return;
    const version = stateVersion, token = ++operationToken;
    try {
      const r = await call({ op: 'get', project_id: id });
      if (token !== operationToken || version !== stateVersion) return;
      if (r && r.ok === true && projectOK(r.project)) dispatch({ type: 'OPEN', project: r.project });
      else dispatch({ type: 'OPEN_FAIL', code: (r && r.code) || 'bad_response', error: (r && r.error) || 'The engine returned no valid project.' });
    } catch (_) { if (token === operationToken && version === stateVersion) dispatch({ type: 'OPEN_FAIL', error: 'Could not open the project.' }); }
  }
  async function continueDraft() {
    if (!ST.draftAvailable || busy(ST)) return;
    if (ST.project && ST.project.id) return openProject(ST.project.id);
    dispatch({ type: 'CONTINUE' });
  }
  async function openFile(path) {
    if (!ST.project || ST.screen !== 'project' || ST.tab !== 'files' || busy(ST) || dirty(ST)) return;
    const token = ++localToken, projectId = ST.project.id;
    try {
      const r = await call({ op: 'read_file', project_id: projectId, path });
      if (token !== localToken || !ST.project || ST.project.id !== projectId || ST.screen !== 'project' || ST.tab !== 'files') return;
      if (r && r.ok === true && typeof r.content === 'string') dispatch({ type: 'EDIT_OPEN', path, text: r.content });
      else dispatch({ type: 'SAVE_FAIL', code: (r && r.code) || 'bad_response', error: (r && r.error) || 'Could not open the file.' });
    } catch (_) {
      if (token === localToken && ST.project && ST.project.id === projectId && ST.screen === 'project' && ST.tab === 'files') dispatch({ type: 'SAVE_FAIL', error: 'Could not open the file.' });
    }
  }
  async function saveFile() {
    if (localSaveBusy || !ST.edit || !ST.project || busy(ST) || !dirty(ST)) return;
    localSaveBusy = true;
    const token = ++localToken, projectId = ST.project.id, path = ST.edit.path, content = ST.edit.text;
    try {
      const r = await call({ op: 'save_file', project_id: projectId, path, content });
      if (token !== localToken || !ST.project || ST.project.id !== projectId || !ST.edit || ST.edit.path !== path || ST.edit.text !== content) return;
      if (r && r.ok === true && projectOK(r.project)) { dispatch({ type: 'SAVE_OK', project: r.project }); refreshList().catch(() => {}); }
      else dispatch({ type: 'SAVE_FAIL', code: (r && r.code) || 'bad_response', error: (r && r.error) || 'Could not save.' });
    } catch (_) {
      if (token === localToken && ST.project && ST.project.id === projectId && ST.edit && ST.edit.path === path && ST.edit.text === content) dispatch({ type: 'SAVE_FAIL', error: 'Could not save.' });
    } finally {
      if (token === localToken) localSaveBusy = false;
    }
  }
  async function preview() {
    if (!ST.project || busy(ST) || dirty(ST)) return;
    const token = ++operationToken, N = window.AdarshNative, p = ST.project, projectId = p.id;
    if (!N || !N.sitePreview) return dispatch({ type: 'PREVIEW_FAIL', error: 'Preview works inside the Android app only. Nothing was opened.' });
    let opened = false;
    try {
      const r = JSON.parse(N.sitePreview(p.id, p.current));
      if (!r || !r.ok) return dispatch({ type: 'PREVIEW_FAIL', error: (r && r.error) || 'Preview could not open.' });
      opened = true;
      if (token !== operationToken || !ST.project || ST.project.id !== projectId) return;
      let m = null;
      try { m = await call({ op: 'mark', project_id: projectId, what: 'previewed' }); } catch (_) {}
      if (token !== operationToken || !ST.project || ST.project.id !== projectId) return;
      if (m && m.ok === true && projectOK(m.project)) dispatch({ type: 'PREVIEW_OK', project: m.project, marked: true });
      else dispatch({ type: 'PREVIEW_OK', project: p, marked: false });
    } catch (_) {
      if (token === operationToken && !opened) dispatch({ type: 'PREVIEW_FAIL', error: 'Preview could not open.' });
    }
  }
  async function exportZip() {
    if (!ST.project || busy(ST) || dirty(ST)) return;
    dispatch({ type: 'EXPORT_START' }); if (!busy(ST)) return;
    const token = ++operationToken, projectId = ST.project.id;
    try {
      const r = await call({ op: 'export', project_id: projectId });
      if (token !== operationToken) return;
      if (!r || r.ok !== true) return dispatch({ type: 'EXPORT_FAIL', code: r && r.code, error: (r && r.error) || 'Export failed.' });
      let saved = null; const N = window.AdarshNative;
      if (N && N.saveZip) saved = JSON.parse(N.saveZip(r.name, r.base64));
      else if (typeof atob === 'function') { const bin = atob(r.base64), arr = new Uint8Array(bin.length); for (let i = 0; i < bin.length; i++) arr[i] = bin.charCodeAt(i);
        const url = URL.createObjectURL(new Blob([arr], { type: 'application/zip' })), a = h('a', { href: url, download: r.name }); document.body.appendChild(a); a.click(); a.remove(); setTimeout(() => URL.revokeObjectURL(url), 4000); saved = { ok: true, path: 'your downloads' }; }
      if (!saved || !saved.ok) return dispatch({ type: 'EXPORT_FAIL', error: (saved && (saved.message || saved.error)) || 'The ZIP could not be saved.' });
      if (token !== operationToken) return;
      let marked = null;
      try { marked = await call({ op: 'mark', project_id: projectId, what: 'exported' }); } catch (_) {}
      if (token !== operationToken) return;
      if (!marked || marked.ok !== true || !projectOK(marked.project)) return dispatch({ type: 'EXPORT_SAVED_UNMARKED' });
      let current = marked.project;
      try {
        const g = await call({ op: 'get', project_id: projectId });
        if (g && g.ok === true && projectOK(g.project)) current = g.project;
      } catch (_) {}
      if (token !== operationToken) return;
      dispatch({ type: 'EXPORT_OK', name: saved.name || r.name, path: saved.path, project: current }); refreshList().catch(() => {});
    } catch (_) { if (token === operationToken) dispatch({ type: 'EXPORT_FAIL', error: 'The ZIP could not be saved.' }); }
  }

  function deleteProject(p) {
    if (!p || !p.id || busy(ST) || dirty(ST) || nativeOnlyBlocked()) return;
    confirmSheet({ title: 'Delete website project?', text: '“' + String(p.title || 'Website').slice(0, 80) + '” and all saved versions will be deleted from this device. This cannot be undone.', label: 'Delete project', danger: true, onYes: async () => {
      try { const r = await call({ op: 'delete', project_id: p.id, confirm: true });
        if (!r || !r.ok) return dispatch({ type: 'DELETE_FAIL', code: r && r.code, error: (r && r.error) || 'Could not delete the project.' });
        dispatch({ type: 'DELETE_OK', id: p.id }); await clearWorkspace(); await refreshList();
      } catch (_) { dispatch({ type: 'DELETE_FAIL', error: 'Could not delete the project.' }); }
    } });
  }

  const btn = (cls, label, fn, o = {}) => h('button', { class: 'btn ' + cls, disabled: !!o.disabled, 'aria-label': o.aria || null, on: { click: fn } }, label);
  const field = (label, el) => h('label', { class: 'site-f' }, h('span', {}, label), el);
  const chips = (p) => h('div', { class: 'site-chips', 'aria-label': 'Project state' }, stateChips(p).map(c => h('span', { class: 'chip site-' + c.toLowerCase() }, c)));
  function banners(s) {
    const out = [];
    if (s.storageError) out.push(h('div', { class: 'site-msg bad site-storage', role: 'alert' }, h('span', {}, 'Saved draft issue: ' + s.storageError.message), h('button', { class: 'sbtn', on: { click: () => dispatch({ type: 'DISMISS' }) } }, 'Dismiss')));
    if (s.error) out.push(h('div', { class: 'site-msg bad', role: 'alert' }, h('span', {}, s.error.message), canRetry(s) ? btn('ghost site-retry', 'Retry', retryLast) : h('button', { class: 'sbtn', on: { click: () => dispatch({ type: 'DISMISS' }) } }, 'Dismiss')));
    if (s.notice) out.push(h('div', { class: 'site-msg', role: 'status' }, h('span', {}, s.notice), h('button', { class: 'sbtn', on: { click: () => dispatch({ type: 'DISMISS' }) } }, 'OK')));
    return out;
  }
  const activity = (s) => !s.job ? null : h('div', { class: 'site-activity', role: 'status', 'aria-live': 'polite' },
    h('div', { class: 'site-activity-line' }, h('b', { class: 'site-prog' }, s.job.stage || stageFor(s.phase)), h('span', { class: 'site-elapsed' }, elapsedText(elapsed(s.job))), s.job.status === 'running' && s.phase !== 'exporting' ? btn('ghost', 'Stop', cancelCurrent, { aria: 'Stop and keep the project as it was' }) : null),
    h('small', {}, s.job.status === 'running' ? 'Activity updates from the engine · no percentage estimate' : (s.job.status === 'completed' ? 'Completed' : s.job.status === 'cancelled' ? 'Cancelled' : 'Failed')));
  const statusRail = (s) => h('div', { class: 'site-status', 'aria-live': 'polite' }, ...banners(s), activity(s));
  function updateStatusDom() {
    if (!root) return;
    const rail = root.querySelector('.site-status');
    if (!rail) return;
    const current = rail.querySelector('.site-storage');
    const next = banners(ST).find(node => node.classList && node.classList.contains('site-storage'));
    if (current && next) current.replaceWith(next);
    else if (current) current.remove();
    else if (next) rail.prepend(next);
  }
  function cancelCurrent() { if (!busy(ST)) return; operationToken++; if (aborter) { try { aborter.abort(); } catch (_) {} } aborter = null; dispatch({ type: 'CANCELLED' }); }

  function gate() { return [h('p', { class: 'site-lead' }, 'Website building runs in the Android app and keeps drafts on this phone.'), h('p', { class: 'site-note' }, 'Open the Android app to build. This browser page does not silently save Website data to a server.'), btn('pri', 'Open Android app', () => toast('Open the Android app to continue.'))]; }
  const hasDraftContent = (s) => !!(s.brief.trim() || planOK(s.plan) || Object.keys(s.answers || {}).length || s.pagesText.trim() || s.direction.trim() || s.instruction.trim() || s.edit || s.project);
  function studioHeader(s) {
    const active = s.screen === 'project' ? 'build' : s.screen === 'plan' ? 'plan' : 'brief';
    return h('div', { class: 'site-studio-head' },
      h('div', { class: 'site-studio-title' }, h('div', { class: 'site-kicker' }, 'Website Studio'), h('p', {}, 'Static sites, kept on this phone.')),
      h('div', { class: 'site-stepper', 'aria-label': 'Website build phases' }, ['brief', 'plan', 'build'].map((step, i) => h('span', { class: 'site-step' + (active === step ? ' on' : '') + ((['brief', 'plan', 'build'].indexOf(active) > i) ? ' done' : '') }, String(i + 1).padStart(2, '0') + ' ' + step[0].toUpperCase() + step.slice(1)))));
  }
  function home(s) {
    if (nativeOnlyBlocked()) return gate();
    return [h('p', { class: 'site-lead' }, 'Describe a website. Your enabled Website model writes static HTML, CSS and JavaScript. Nothing is published.'),
      h('p', { class: 'site-note' }, 'Saved on this phone · Generation uses your model API'),
      s.draftAvailable && hasDraftContent(s) ? btn('ghost', 'Continue', continueDraft, { disabled: busy(s) }) : null,
      btn('pri', 'Build a new website', () => dispatch({ type: 'NEW' }), { disabled: busy(s) }),
      h('div', { class: 'site-library-head' }, h('b', {}, 'Saved projects'), h('span', {}, s.projects.length + ' on this phone')),
      s.projects.length ? h('div', { class: 'site-library', role: 'list', 'aria-label': 'Your saved websites' }, s.projects.map(p => h('button', { class: 'site-project-card', role: 'listitem', disabled: busy(s), on: { click: () => openProject(p.id) } }, icon('globe'), h('span', { class: 't' }, h('b', {}, p.title || p.id), h('small', {}, 'Version ' + p.current + ' · ' + stateChips(p).join(' · ')))))) : h('p', { class: 'site-empty' }, 'No saved websites yet.')];
  }
  function brief(s) {
    const ta = h('textarea', { rows: '6', placeholder: 'e.g. A clean portfolio website for my robotics projects', maxlength: '4000', value: s.brief, disabled: busy(s), 'aria-label': 'Describe your website', on: { input: () => quiet({ type: 'BRIEF', text: ta.value }) } });
    ta.value = s.brief;
    return [field('What should the website be?', ta), btn('pri', 'Next: plan the site', async () => { if (ta.value.trim().length < 8) return toast('Write at least a sentence.'); quiet({ type: 'BRIEF', text: ta.value }); await doPlan(); }, { disabled: busy(s) })];
  }
  function plan(s) {
    const qs = (s.plan && s.plan.questions) || [];
    const pages = h('input', { type: 'text', value: s.pagesText, disabled: busy(s), 'aria-label': 'Pages, separated by commas', on: { input: () => quiet({ type: 'PAGES', text: pages.value }) } }); pages.value = s.pagesText;
    const dir = h('input', { type: 'text', value: s.direction, disabled: busy(s), 'aria-label': 'Visual direction', on: { input: () => quiet({ type: 'DIRECTION', text: dir.value }) } }); dir.value = s.direction;
    return [h('p', { class: 'site-lead' }, 'Optional choices can refine the proposal. Select an option, type your own answer, or skip questions and use the proposal.'),
      qs.map(q => h('fieldset', { class: 'site-q' }, h('legend', {}, q.question), h('div', { class: 'site-opts', role: 'radiogroup', 'aria-label': q.question }, (q.options || []).map(o => h('button', { class: 'chip' + (s.answers[q.id] === o ? ' on' : ''), disabled: busy(s), role: 'radio', 'aria-checked': String(s.answers[q.id] === o), on: { click: () => dispatch({ type: 'ANSWER', id: q.id, value: o }) } }, o))), (() => { const answer = h('input', { type: 'text', value: s.answers[q.id] || '', disabled: busy(s), placeholder: 'Type a custom answer (optional)', 'aria-label': 'Custom answer for ' + q.question, on: { input: () => quiet({ type: 'ANSWER', id: q.id, value: answer.value }) } }); answer.value = s.answers[q.id] || ''; return answer; })())),
      field('Pages', pages), field('Visual direction', dir), h('div', { class: 'frow' },
        btn('pri', 'Use proposal & build website', () => { quiet({ type: 'PAGES', text: pages.value }); quiet({ type: 'DIRECTION', text: dir.value }); doGenerate(); }, { disabled: busy(s) }),
        btn('ghost', 'Skip questions / use proposal', () => { quiet({ type: 'PAGES', text: pages.value }); quiet({ type: 'DIRECTION', text: dir.value }); doGenerate(undefined, true); }, { disabled: busy(s) }))];
  }
  function projectView(s) {
    const p = s.project; if (!p) return [];
    const tab = (id, label) => h('button', { role: 'tab', id: 'site-tab-' + id, 'aria-selected': String(s.tab === id), 'aria-controls': 'site-panel', class: 'site-tab' + (s.tab === id ? ' on' : ''), disabled: busy(s), on: { click: () => dispatch({ type: 'TAB', tab: id }) } }, label);
    let panel;
    if (s.tab === 'chat') {
      const ta = h('textarea', { rows: '3', placeholder: 'e.g. Make the header smaller, or add a projects page', maxlength: '2000', 'aria-label': 'Describe a change', disabled: busy(s), on: { input: () => quiet({ type: 'INSTRUCTION', text: ta.value }) } }); ta.value = s.instruction;
      panel = [h('div', { class: 'site-log', 'aria-live': 'polite' }, s.log.map(m => h('div', { class: 'site-bub ' + m.who }, m.text))), field('Ask for a change', ta), h('div', { class: 'frow' }, btn('pri', 'Apply change', () => { quiet({ type: 'INSTRUCTION', text: ta.value }); doRevise(); }, { disabled: busy(s) || dirty(s) }), btn('ghost', 'Rebuild from brief', () => confirmSheet({ title: 'Replace the current site?', text: 'A new site is generated from the original brief. Your current version is kept as an earlier version.', label: 'Rebuild', onYes: () => { quiet({ type: 'BRIEF', text: p.brief || ST.brief }); doGenerate(p.id); } }), { disabled: busy(s) || dirty(s) })), dirty(s) ? h('small', { class: 'site-hint' }, 'Save or discard your file edit first.') : null];
    } else if (s.tab === 'files') {
      if (s.edit) {
        const ta = h('textarea', { class: 'site-code', rows: '16', spellcheck: 'false', disabled: busy(s), 'aria-label': 'Edit ' + s.edit.path, on: { input: () => quiet({ type: 'EDIT_CHANGE', text: ta.value }) } }); ta.value = s.edit.text;
        panel = [h('div', { class: 'site-fh' }, h('b', {}, s.edit.path), dirty(s) ? h('span', { class: 'chip' }, 'Unsaved') : null), ta, h('div', { class: 'frow' }, btn('pri', 'Save', saveFile, { disabled: !dirty(s) || busy(s) }), btn('ghost', 'Close file', () => { if (dirty(s)) confirmSheet({ title: 'Discard your edit?', text: 'Your unsaved changes to this file will be lost.', label: 'Discard', danger: true, onYes: () => dispatch({ type: 'EDIT_CLOSE' }) }); else dispatch({ type: 'EDIT_CLOSE' }); }, { disabled: busy(s) }))];
      } else panel = [h('div', { class: 'grp', role: 'list', 'aria-label': 'Project files' }, (p.files || []).map(f => h('button', { class: 'item', role: 'listitem', disabled: busy(s), on: { click: () => openFile(f.path) } }, icon('file'), h('span', { class: 't' }, h('b', {}, f.path), h('small', {}, f.bytes + ' bytes')))))];
    } else {
      const warn = p.warnings || []; panel = [h('p', { class: 'site-lead' }, 'The preview opens in a separate, sandboxed screen: no network, no access to this app or your keys.'), warn.length ? h('p', { class: 'site-hint' }, 'These files point at the internet and will not load in the preview: ' + warn.join(', ')) : null, btn('pri', 'Open preview', preview, { disabled: busy(s) || dirty(s) })];
    }
    return [h('div', { class: 'site-head' }, h('b', {}, p.title), chips(p), h('small', {}, 'Version ' + p.current)), h('div', { class: 'site-tabs', role: 'tablist', 'aria-label': 'Builder sections' }, tab('chat', 'Chat'), tab('files', 'Files'), tab('preview', 'Preview')), h('div', { id: 'site-panel', role: 'tabpanel', 'aria-labelledby': 'site-tab-' + s.tab, class: 'site-panel' }, panel), h('div', { class: 'site-foot' }, h('div', { class: 'frow' }, btn('', 'Export ZIP', exportZip, { disabled: busy(s) || dirty(s) }), btn('ghost site-delete', 'Delete project', () => deleteProject(p), { disabled: busy(s) || dirty(s) })), h('small', {}, 'Export saves a ZIP to your Downloads. It does not upload or host anything.'))];
  }
  function paint() {
    if (!root) return;
    clearTimeout(elapsedTimer);
    const s = ST, body = s.screen === 'home' ? home(s) : s.screen === 'brief' ? brief(s) : s.screen === 'plan' ? plan(s) : projectView(s);
    const scroller = root.closest ? root.closest('.scroll') : null;
    const keepScroll = scroller ? scroller.scrollTop : 0;
    root.textContent = '';
    root.append(statusRail(s), studioHeader(s), ...body.flat().filter(Boolean));
    if (scroller) scroller.scrollTop = keepScroll;
    progressTick();
  }

  async function recoverWorkspace() {
    if (workspaceAttempted || !workspaceEnabled()) return; workspaceAttempted = true;
    const version = stateVersion;
    try {
      const r = await call({ op: 'workspace_get' });
      if (!r || r.ok !== true) return workspaceError((r && r.code) || 'workspace_get', (r && r.error) || 'Could not load the saved Website draft from this phone.');
      const w = r.workspace;
      if (w == null) return;
      if (typeof w !== 'object' || w.schema !== SCHEMA || stateVersion !== version) return workspaceError('bad_response', 'The saved Website draft is not readable; your live draft was kept.');
      const interrupted = !!(w.job && w.job.status === 'running');
      dispatch({ type: 'RECOVER', workspace: w }, { silent: true });
      if (interrupted) dispatch({ type: 'RECOVER_INTERRUPTED' });
      if (w.project_id && ST.screen === 'project') {
        const reopenVersion = stateVersion, token = ++operationToken;
        try {
          const p = await call({ op: 'get', project_id: w.project_id });
          if (token !== operationToken || stateVersion !== reopenVersion) return;
          if (p && p.ok === true && projectOK(p.project)) {
            dispatch({ type: 'OPEN', project: p.project });
            ST = { ...ST, tab: safeTab(w.tab), instruction: typeof w.instruction === 'string' ? w.instruction : '', edit: w.edit && typeof w.edit === 'object' ? w.edit : null, error: w.error || null };
            stateVersion++; paint(); scheduleWorkspaceSave();
            if (interrupted) dispatch({ type: 'RECOVER_INTERRUPTED' });
          }
          else dispatch({ type: 'OPEN_FAIL', code: (p && p.code) || 'bad_response', error: (p && p.error) || 'The saved project could not be reopened.' });
        } catch (_) { if (token === operationToken && stateVersion === reopenVersion) dispatch({ type: 'OPEN_FAIL', error: 'The saved project could not be reopened.' }); }
      }
    } catch (_) { workspaceError('workspace_get', 'Could not load the saved Website draft from this phone.'); }
  }

  function askLeave(kind) {
    confirmSheet({ title: 'Leave without saving?', danger: true, label: kind === 'busy' ? 'Stop and leave' : 'Discard',
      text: kind === 'busy' ? 'The model is still working. Leaving stops it; your project stays as it was.' : 'Your unsaved file edit will be lost.',
      onYes: () => {
        cancelCurrent();
        if (!workspaceEnabled()) { dispatch({ type: 'LEAVE_CONFIRM' }); return; }
        flushWorkspace().then(ok => { if (ok) dispatch({ type: 'LEAVE_CONFIRM' }); }).catch(() => {});
      } });
  }
  function back() {
    if (ST.screen === 'home' && !busy(ST) && !dirty(ST)) return false;
    const next = reduce(ST, { type: 'BACK' });
    if (next.confirmLeave) { askLeave(next.confirmLeave); return true; }
    invalidateLocal(); operationToken++;
    const version = stateVersion;
    flushWorkspace().then((ok) => {
      if (!ok || version !== stateVersion) return;
      ST = next; stateVersion++; paint(); scheduleWorkspaceSave();
    }).catch(() => {});
    return true;
  }
  function view(st) { root = h('div', { class: 'site' }); st.append(root); paint(); recoverWorkspace().catch(() => {}); refreshList().catch(() => {}); }
  const suspend = () => flushWorkspace().catch(() => false);
  if (typeof document !== 'undefined' && document.addEventListener) {
    document.addEventListener('visibilitychange', () => { if (document.hidden) suspend(); });
    if (typeof window !== 'undefined' && window.addEventListener) window.addEventListener('pagehide', suspend);
  }
  const open = () => App.show('site');
  const flows = { plan: doPlan, generate: doGenerate, revise: doRevise, retry: retryLast, cancel: cancelCurrent, preview, exportZip, deleteProject, openFile, saveFile, openProject, continueDraft, recover: recoverWorkspace, flush: flushWorkspace, clear: clearWorkspace, suspend };
  return { initial, reduce, stateChips, dirty, busy, view, back, open, flushWorkspace, clearWorkspace, suspend, MODEL_OPS, flows, _set(x) { ST = x; stateVersion++; scheduleWorkspaceSave(); }, get state() { return ST; } };
})();
if (typeof module !== 'undefined') module.exports = { Site };
