'use strict';
/* 04-site.js : standalone Website mode. Generated files are never rendered in this page. */
const Site = (() => {
  // Temporarily hidden from Adarsh app entry points; keep builder code and phone-local projects intact.
  // Re-enable the complete Website Studio by changing this one flag back to true.
  const APP_ENTRY_ENABLED = false;
  const isEnabled = () => APP_ENTRY_ENABLED;
  const MODEL_OPS = ['plan', 'generate', 'revise'];
  const BUSY = ['planning', 'generating', 'revising', 'exporting', 'restoring'];
  const SCHEMA = 1;
  const VALID_SCREENS = ['home', 'brief', 'plan', 'project'];
  const VALID_TABS = ['chat', 'files', 'preview'];
  const ID_RE = /^[a-z0-9][a-z0-9-]{2,39}$/;
  const PATH_RE = /^[A-Za-z0-9][A-Za-z0-9._-]*(?:\/[A-Za-z0-9][A-Za-z0-9._-]*)*$/;
  const MAX_STEPS = 40;
  const COMMON_LANGUAGES = [['auto', 'Automatic'], ['en', 'English'], ['hi', 'Hindi'], ['ar', 'Arabic'], ['es', 'Spanish'], ['fr', 'French'], ['de', 'German'], ['pt', 'Portuguese'], ['ja', 'Japanese'], ['zh', 'Chinese']];

  const safeMode = value => value === '3d' ? '3d' : '2d';
  const safeLanguage = value => {
    const raw = String(value == null ? '' : value).trim();
    if (!raw || raw.toLowerCase() === 'auto') return 'auto';
    if (raw.length > 35 || !/^[A-Za-z]{2,3}(?:-[A-Za-z0-9]{2,8}){0,3}$/.test(raw)) return 'auto';
    return raw.split('-').map((part, i) => i === 0 ? part.toLowerCase() : part.length === 2 && /^[A-Za-z]+$/.test(part) ? part.toUpperCase() : part.toLowerCase()).join('-');
  };

  const initial = () => ({
    screen: 'home', tab: 'chat', phase: 'idle', projects: [], project: null,
    site_mode: '2d', language: 'auto',
    brief: '', plan: null, answers: {}, pagesText: '', direction: '', instruction: '',
    log: [], edit: null, error: null, storageError: null, notice: null,
    confirmLeave: null, job: null, draftAvailable: false,
    /* Internal-only retry metadata. It is deliberately not written to workspace storage. */
    lastRequest: null, retryFingerprint: null
  });

  const dirty = s => !!(s.edit && s.edit.text !== s.edit.orig);
  const busy = s => BUSY.includes(s.phase);
  const nativeBackend = () => typeof Backend !== 'undefined' && typeof Backend.isNative === 'function';
  const nativeOnlyBlocked = () => nativeBackend() && !Backend.isNative();
  const now = () => Date.now();
  const copy = v => { try { return JSON.parse(JSON.stringify(v)); } catch (_) { return v; } };
  const safeScreen = v => VALID_SCREENS.includes(v) ? v : 'home';
  const safeTab = v => VALID_TABS.includes(v) ? v : 'chat';
  const cleanLabel = v => String(v || '').replace(/[\u0000-\u001f]/g, ' ').trim().slice(0, 160);

  const projectOK = p => {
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

  const planOK = p => {
    if (!p || typeof p !== 'object' || Array.isArray(p) || !p.proposal || typeof p.proposal !== 'object') return false;
    if (!Array.isArray(p.proposal.pages) || !p.proposal.pages.length || p.proposal.pages.some(x => typeof x !== 'string' || !x.trim())) return false;
    if (typeof p.proposal.direction !== 'string') return false;
    if (p.questions != null && (!Array.isArray(p.questions) || p.questions.some(q => {
      if (!q || typeof q !== 'object' || Array.isArray(q) || typeof q.id !== 'string' || !q.id.trim() || typeof q.question !== 'string' || !q.question.trim()) return true;
      return q.options != null && (!Array.isArray(q.options) || q.options.some(o => typeof o !== 'string' || !o.trim()));
    }))) return false;
    return true;
  };

  const normalizeSteps = (job) => {
    if (!job || typeof job !== 'object') return [];
    if (!Array.isArray(job.steps)) {
      const legacy = cleanLabel(job.stage);
      return legacy ? [{ label: legacy, status: job.status === 'running' ? 'running' : (job.status === 'cancelled' ? 'cancelled' : job.status === 'failed' ? 'failed' : 'completed'), at: Number(job.startedAt) || now() }] : [];
    }
    return job.steps.slice(-MAX_STEPS).map((step, i) => ({
      label: cleanLabel(step && step.label) || (i ? 'Website build' : cleanLabel(job.stage) || 'Website build'),
      status: ['running', 'completed', 'failed', 'cancelled'].includes(step && step.status) ? step.status : 'completed',
      at: Number(step && step.at) || Number(job.startedAt) || now()
    }));
  };

  const jobStart = (s, op, stage) => {
    const label = cleanLabel(stage) || 'Working';
    const at = now();
    return { ...s, job: { op, stage: label, startedAt: at, status: 'running', steps: [{ label, status: 'running', at }] } };
  };

  const jobEnd = (s, status) => {
    if (!s.job) return s;
    const job = { ...s.job, status, endedAt: now(), steps: normalizeSteps(s.job) };
    const steps = job.steps.slice();
    const active = steps.map((step, i) => step.status === 'running' ? i : -1).filter(i => i >= 0).pop();
    if (active != null) steps[active] = { ...steps[active], status: status === 'completed' ? 'completed' : status === 'cancelled' ? 'cancelled' : 'failed', at: steps[active].at || job.endedAt };
    job.steps = steps.slice(-MAX_STEPS);
    return { ...s, job };
  };

  const fail = (s, ev) => {
    const next = { ...s, phase: 'idle', error: { code: ev.code || 'error', message: String(ev.error || 'Something went wrong.') } };
    return jobEnd(next, ev.code === 'cancelled' ? 'cancelled' : 'failed');
  };

  const progressJob = (job, raw) => {
    if (!job) return job;
    const label = cleanLabel(raw);
    if (!label) return job;
    const steps = normalizeSteps(job);
    if (/^Website builder:\s*failed\b/i.test(label)) {
      const status = /operation cancelled/i.test(label) ? 'cancelled' : 'failed';
      return { ...job, stage: label, steps: steps.map(step => step.status === 'running' ? { ...step, status } : step) };
    }
    const last = steps[steps.length - 1];
    if (last && last.label === label && last.status === 'running') return { ...job, stage: label, steps };
    if (last && last.label === label && last.status !== 'running') return { ...job, stage: label, steps };
    for (let i = steps.length - 1; i >= 0; i -= 1) {
      if (steps[i].status === 'running') steps[i] = { ...steps[i], status: 'completed' };
    }
    steps.push({ label, status: 'running', at: now() });
    return { ...job, stage: label, steps: steps.slice(-MAX_STEPS) };
  };

  function reduce(s, ev) {
    switch (ev.type) {
      case 'LIST_OK': return { ...s, projects: Array.isArray(ev.projects) ? ev.projects : [] };
      case 'DELETE_OK': return { ...s, screen: 'home', project: null, edit: null, log: [], projects: s.projects.filter(p => p.id !== ev.id), error: null, notice: 'Website project deleted.' };
      case 'DELETE_FAIL': return { ...s, error: { code: ev.code || 'delete', message: String(ev.error || 'Could not delete the project.') }, notice: null };
      case 'NEW': return busy(s) ? s : { ...s, screen: 'brief', tab: 'chat', project: null, edit: null, site_mode: '2d', language: 'auto', brief: '', plan: null, answers: {}, pagesText: '', direction: '', instruction: '', log: [], error: null, notice: null, storageError: null, job: null, lastRequest: null, retryFingerprint: null, draftAvailable: true };
      case 'MODE': return { ...s, site_mode: safeMode(ev.value), draftAvailable: true };
      case 'LANGUAGE': return { ...s, language: safeLanguage(ev.value), draftAvailable: true };
      case 'CONTINUE': return busy(s) ? s : { ...s, screen: planOK(s.plan) ? 'plan' : 'brief', notice: null };
      case 'BRIEF': return { ...s, brief: ev.text, draftAvailable: true };
      case 'INSTRUCTION': return { ...s, instruction: ev.text, draftAvailable: true };
      case 'ANSWER': return { ...s, answers: { ...s.answers, [ev.id]: ev.value }, draftAvailable: true };
      case 'PAGES': return { ...s, pagesText: ev.text, draftAvailable: true };
      case 'DIRECTION': return { ...s, direction: ev.text, draftAvailable: true };
      case 'PLAN_START': return busy(s) ? s : jobStart({ ...s, phase: 'planning', error: null, storageError: null }, 'plan', 'Planning website');
      case 'PLAN_OK': return jobEnd({ ...s, phase: 'idle', screen: 'plan', plan: ev.plan, pagesText: (ev.plan.proposal.pages || []).join(', '), direction: ev.plan.proposal.direction || '', error: null, draftAvailable: true }, 'completed');
      case 'PLAN_FAIL': return fail(s, ev);
      case 'GEN_START': return busy(s) ? s : jobStart({ ...s, phase: 'generating', error: null, storageError: null }, 'generate', 'Writing website');
      case 'GEN_OK': return jobEnd({ ...s, phase: 'idle', screen: 'project', tab: 'preview', project: ev.project, edit: null, instruction: '', log: [{ who: 'adarsh', text: 'Your site is ready to preview.' }], error: null, draftAvailable: true, lastRequest: null, retryFingerprint: null }, 'completed');
      case 'GEN_FAIL': return fail(s, ev);
      case 'REV_START': return busy(s) || dirty(s) ? s : jobStart({ ...s, phase: 'revising', error: null, storageError: null }, 'revise', 'Applying change');
      case 'REV_OK': return jobEnd({ ...s, phase: 'idle', project: ev.project, instruction: '', error: null, lastRequest: null, retryFingerprint: null, log: [...s.log, { who: 'you', text: ev.instruction }, { who: 'adarsh', text: 'Change applied. Version ' + ev.project.current + '.' }] }, 'completed');
      case 'REV_FAIL': return fail({ ...s, log: [...s.log, { who: 'you', text: ev.instruction || '' }, { who: 'adarsh', text: 'Not applied: ' + String(ev.error || '').slice(0, 160) + ' Your site is unchanged.' }] }, ev);
      case 'OPEN': {
        // Recovery already loaded this project's workspace; a library switch has no such link.
        const retain = ev.recover === true || (s.project && s.project.id === ev.project.id);
        return { ...s, screen: 'project', tab: 'preview', project: ev.project, site_mode: safeMode(ev.project.site_mode || '2d'), language: safeLanguage(ev.project.language || 'auto'), edit: null, instruction: '', error: null,
          notice: null, draftAvailable: true, log: retain ? s.log : [], job: retain ? s.job : null };
      }
      case 'OPEN_FAIL': return { ...s, error: { code: ev.code || 'open', message: String(ev.error || 'Could not open the project.') } };
      case 'TAB': return { ...s, tab: safeTab(ev.tab) };
      case 'EDIT_OPEN': return { ...s, tab: 'files', edit: { path: ev.path, text: ev.text, orig: ev.text }, draftAvailable: true };
      case 'EDIT_CHANGE': return s.edit ? { ...s, edit: { ...s.edit, text: ev.text }, draftAvailable: true } : s;
      case 'EDIT_CLOSE': return { ...s, edit: null };
      case 'SAVE_OK': return { ...s, project: ev.project, edit: s.edit ? { ...s.edit, orig: s.edit.text } : null, error: null, notice: 'Saved as a new version.' };
      case 'SAVE_FAIL': return { ...s, error: { code: ev.code || 'save', message: String(ev.error || 'Could not save.') } };
      case 'RESTORE_START': return busy(s) || dirty(s) ? s : jobStart({ ...s, phase: 'restoring', error: null }, 'restore', 'Restoring saved version');
      case 'RESTORE_OK': return jobEnd({ ...s, phase: 'idle', project: ev.project, site_mode: safeMode(ev.project.site_mode), language: safeLanguage(ev.project.language), edit: null, error: null, notice: 'Previous version restored as a new version.' }, 'completed');
      case 'RESTORE_FAIL': return fail(s, ev);
      case 'PREVIEW_OK': return { ...s, project: ev.project || s.project, error: null, notice: ev.marked === false ? 'Preview opened, but its saved status could not be updated.' : 'Preview opened. It runs offline and sandboxed.' };
      case 'PREVIEW_FAIL': return { ...s, error: { code: 'preview', message: String(ev.error || 'Preview is not available.') } };
      case 'EXPORT_START': return busy(s) || dirty(s) ? s : jobStart({ ...s, phase: 'exporting', error: null }, 'export', 'Preparing ZIP');
      case 'EXPORT_OK': return jobEnd({ ...s, phase: 'idle', project: ev.project || s.project, notice: 'Exported ' + ev.name + (ev.path ? ' to ' + ev.path : '') + '. Not uploaded or published.' }, 'completed');
      case 'EXPORT_SAVED_UNMARKED': return jobEnd({ ...s, phase: 'idle', error: { code: 'export_metadata', message: 'ZIP saved, but export record could not be updated.' } }, 'failed');
      case 'EXPORT_FAIL': return fail(s, ev);
      case 'JOB_PROGRESS': return s.job ? { ...s, job: progressJob(s.job, ev.stage) } : s;
      case 'CANCELLED': return fail({ ...s, error: null }, { code: 'cancelled', error: 'Stopped. Your project was not changed.' });
      case 'WORKSPACE_SAVE_ERROR': return { ...s, storageError: { code: ev.code || 'workspace_save', message: String(ev.error || 'This phone could not save the Website draft.') } };
      case 'WORKSPACE_SAVE_OK': return { ...s, storageError: null };
      case 'MODEL_SAVE_BLOCKED': return { ...s, phase: 'idle', job: null, lastRequest: null, retryFingerprint: null, error: null };
      case 'RECOVER': {
        const recoveredJob = ev.workspace.job && typeof ev.workspace.job === 'object' ? { ...ev.workspace.job, steps: normalizeSteps(ev.workspace.job) } : null;
        return { ...s, screen: safeScreen(ev.workspace.screen), tab: safeTab(ev.workspace.tab), site_mode: safeMode(ev.workspace.site_mode), language: safeLanguage(ev.workspace.language), brief: typeof ev.workspace.brief === 'string' ? ev.workspace.brief : '', plan: planOK(ev.workspace.plan) ? ev.workspace.plan : null, answers: ev.workspace.answers && typeof ev.workspace.answers === 'object' ? ev.workspace.answers : {}, pagesText: typeof ev.workspace.pagesText === 'string' ? ev.workspace.pagesText : '', direction: typeof ev.workspace.direction === 'string' ? ev.workspace.direction : '', instruction: typeof ev.workspace.instruction === 'string' ? ev.workspace.instruction : '', log: Array.isArray(ev.workspace.log) ? ev.workspace.log : [], edit: ev.workspace.edit && typeof ev.workspace.edit === 'object' ? ev.workspace.edit : null, error: ev.workspace.error || null, job: recoveredJob, project: null, draftAvailable: true };
      }
      case 'RECOVER_INTERRUPTED': {
        const ended = jobEnd({ ...s }, 'failed');
        return { ...ended, error: { code: 'interrupted', message: 'Previous build was interrupted. Check saved projects before retrying; your draft is kept.' }, draftAvailable: true };
      }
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

  const stateChips = p => {
    const chips = ['Generated'];
    if (p && p.previewed_version && p.previewed_version === p.current) chips.push('Previewed');
    if (p && p.exported_version && p.exported_version === p.current) chips.push('Exported');
    return chips;
  };

  const call = (op, o) => Backend.site(op, o);
  let ST = initial(), root = null, aborter = null;
  let operationToken = 0, localToken = 0, stateVersion = 0, elapsedTimer = 0, renderedScreen = null;
  let localSaveBusy = false;
  let saveTimer = 0, savePending = false, saveChain = Promise.resolve(), workspaceAttempted = false;
  const isDraftMutation = ev => !['LIST_OK', 'WORKSPACE_SAVE_OK', 'WORKSPACE_SAVE_ERROR', 'JOB_PROGRESS'].includes(ev.type);
  const invalidateLocal = () => { localToken += 1; localSaveBusy = false; };

  const dispatch = (ev, opts = {}) => {
    if (ev.type === 'LIST_OK') {
      ST = reduce(ST, ev);
      if (ST.screen === 'home') paint();
      return ST;
    }
    if (['NEW', 'OPEN', 'DELETE_OK', 'EDIT_OPEN', 'EDIT_CLOSE', 'BACK', 'LEAVE_CONFIRM'].includes(ev.type)) invalidateLocal();
    const before = ST;
    ST = reduce(ST, ev);
    if (ST !== before && isDraftMutation(ev)) stateVersion += 1;
    paint();
    if (!opts.silent) scheduleWorkspaceSave();
    return ST;
  };

  const quiet = ev => {
    const before = ST;
    ST = reduce(ST, ev);
    if (ST !== before && isDraftMutation(ev)) stateVersion += 1;
    scheduleWorkspaceSave();
  };

  const workspaceEnabled = () => nativeBackend() && Backend.isNative();
  const workspaceData = () => ({
    schema: SCHEMA, screen: ST.screen, tab: ST.tab, site_mode: safeMode(ST.site_mode), language: safeLanguage(ST.language), brief: ST.brief, plan: copy(ST.plan), answers: copy(ST.answers),
    pagesText: ST.pagesText, direction: ST.direction, instruction: ST.instruction, project_id: ST.project ? ST.project.id : null,
    log: copy(ST.log.slice(-40)), edit: copy(ST.edit), error: copy(ST.error), job: copy(ST.job)
  });

  const workspaceStatus = ev => {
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
        if (!r || r.ok !== true) {
          workspaceError((r && r.code) || 'workspace_save', (r && r.error) || 'Could not save this Website draft on the phone.');
          return false;
        }
        workspaceStatus({ type: 'WORKSPACE_SAVE_OK' });
        return true;
      } catch (_) {
        workspaceError('workspace_save', 'Could not save this Website draft on the phone.');
        return false;
      }
    });
    return saveChain;
  }

  function scheduleWorkspaceSave() {
    if (!workspaceEnabled()) return;
    savePending = true;
    clearTimeout(saveTimer);
    saveTimer = setTimeout(() => { saveTimer = 0; enqueueWorkspaceSave(); }, 180);
  }

  async function flushWorkspace() {
    if (!workspaceEnabled()) return true;
    clearTimeout(saveTimer);
    saveTimer = 0;
    if (savePending) await enqueueWorkspaceSave();
    try { await saveChain; } catch (_) { return false; }
    return !ST.storageError;
  }

  async function clearWorkspace() {
    if (!workspaceEnabled()) return true;
    if (!(await flushWorkspace())) return false;
    try {
      const r = await call({ op: 'workspace_clear' });
      if (!r || r.ok !== true) {
        workspaceError((r && r.code) || 'workspace_clear', (r && r.error) || 'Could not clear the saved Website draft.');
        return false;
      }
      ST = { ...ST, draftAvailable: false };
      stateVersion += 1;
      paint();
      return true;
    } catch (_) {
      workspaceError('workspace_clear', 'Could not clear the saved Website draft.');
      return false;
    }
  }

  const fingerprint = () => JSON.stringify({ site_mode: safeMode(ST.site_mode), language: safeLanguage(ST.language), brief: ST.brief, plan: ST.plan, answers: ST.answers, pagesText: ST.pagesText, direction: ST.direction, instruction: ST.instruction, project: ST.project && ST.project.id, edit: ST.edit && { path: ST.edit.path, text: ST.edit.text } });
  const canRetry = (s = ST) => !!(s.lastRequest && s.retryFingerprint && s.retryFingerprint === fingerprint());
  const stageFor = phase => ({ planning: 'Planning website', generating: 'Writing website', revising: 'Applying change', exporting: 'Preparing ZIP' })[phase] || 'Working';
  const elapsed = job => job && job.startedAt ? Math.max(0, (job.status === 'running' ? now() : (job.endedAt || now())) - job.startedAt) : 0;
  const elapsedText = ms => { const sec = Math.floor(ms / 1000); return String(Math.floor(sec / 60)).padStart(2, '0') + ':' + String(sec % 60).padStart(2, '0'); };

  function setProgress(token, text) {
    if (token !== operationToken || !ST.job) return;
    ST = reduce(ST, { type: 'JOB_PROGRESS', stage: text });
    updateJobDom();
    scheduleWorkspaceSave();
  }

  function requestMeta(req, start, ok, bad, extra) {
    return { req: copy(req), start, ok, bad, extra: extra || {}, fingerprint: fingerprint() };
  }

  const transportError = (error) => {
    const raw = error && typeof error.message === 'string' ? error.message : '';
    const message = raw.replace(/[\u0000-\u001f\u007f]/g, ' ').replace(/\s+/g, ' ').trim().slice(0, 220);
    /* Native exceptions are normally already stable, but never surface a provider/key-shaped payload. */
    if (!message || /(?:api[_ -]?key|access[_ -]?token|password|secret|bearer\s+|(?:sk|gsk|nvapi)-[a-z0-9_-]{8,}|AIza[a-z0-9_-]{12,})/i.test(message)) {
      return 'Could not reach the engine.';
    }
    return message;
  };

  function validResponse(r, op) {
    if (!r || r.ok !== true) return { ok: false, code: (r && r.code) || 'error', error: (r && r.error) || 'No answer from the engine.' };
    if (op.op === 'plan' && !planOK(r.plan)) return { ok: false, code: 'bad_response', error: 'The Website model returned an invalid plan. Your draft was kept.' };
    if ((op.op === 'generate' || op.op === 'revise') && !projectOK(r.project)) return { ok: false, code: 'bad_response', error: 'The Website model returned no valid project. Your last-good project was kept.' };
    return { ok: true };
  }

  async function modelOp(op, start, ok, bad, extra = {}, meta = null) {
    if (nativeOnlyBlocked()) {
      dispatch({ type: bad, code: 'native_required', error: 'Website building is available in the Android app only. Open the Android app to continue.' });
      return;
    }
    if (busy(ST) || (start === 'REV_START' && dirty(ST))) return;
    if (!(await flushWorkspace()) || busy(ST)) return;
    const before = ST.phase;
    dispatch({ type: start }, { silent: true });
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
      const r = await call(op, { signal: aborter.signal, onProgress: t => setProgress(token, t) });
      if (token !== operationToken) { refreshList().catch(() => {}); return; }
      const checked = validResponse(r, op);
      if (checked.ok) {
        dispatch({ type: ok, ...(r.plan ? { plan: r.plan } : { project: r.project }), ...extra });
        refreshList().catch(() => {});
      } else {
        dispatch({ type: bad, code: checked.code, error: checked.error, ...extra });
      }
    } catch (e) {
      if (token !== operationToken) return;
      dispatch({ type: bad, code: e && e.name === 'AbortError' ? 'cancelled' : 'error', error: e && e.name === 'AbortError' ? 'Stopped. Your project was not changed.' : transportError(e), ...extra });
    } finally {
      if (token === operationToken) aborter = null;
    }
  }

  const pagesList = () => String(ST.pagesText || '').split(',').map(x => x.trim()).filter(Boolean).slice(0, 10);
  const answersList = () => (planOK(ST.plan) ? (ST.plan.questions || []) : []).map(q => ({ id: q.id, question: q.question, answer: ST.answers[q.id] || '' })).filter(a => a.answer);
  const doPlan = () => modelOp({ op: 'plan', brief: ST.brief, site_mode: safeMode(ST.site_mode), language: safeLanguage(ST.language), team_enabled: true }, 'PLAN_START', 'PLAN_OK', 'PLAN_FAIL');
  const doGenerate = (replaceId, skipQuestions = false) => {
    if (!replaceId && (ST.screen !== 'plan' || !planOK(ST.plan))) return;
    const project = replaceId && ST.project && ST.project.id === replaceId ? ST.project : null;
    return modelOp({ op: 'generate', brief: ST.brief, answers: skipQuestions ? [] : answersList(), proposal: { pages: pagesList(), direction: ST.direction }, site_mode: safeMode(project ? (project.site_mode || '2d') : ST.site_mode), language: safeLanguage(project ? (project.language || 'auto') : ST.language), team_enabled: true, ...(replaceId ? { project_id: replaceId, confirm_replace: true } : {}) }, 'GEN_START', 'GEN_OK', 'GEN_FAIL');
  };
  const doRevise = () => {
    const instruction = ST.instruction.trim();
    if (!instruction || !ST.project) return;
    const project = ST.project;
    return modelOp({ op: 'revise', project_id: project.id, instruction, site_mode: safeMode(project.site_mode || '2d'), language: safeLanguage(project.language || 'auto'), team_enabled: true }, 'REV_START', 'REV_OK', 'REV_FAIL', { instruction });
  };
  const retryLast = () => {
    if (!canRetry() || busy(ST)) return;
    const m = ST.lastRequest;
    return modelOp(m.req, m.start, m.ok, m.bad, m.extra, m);
  };

  async function refreshList() {
    if (nativeOnlyBlocked()) return;
    try {
      const r = await call({ op: 'list' });
      if (r && r.ok) dispatch({ type: 'LIST_OK', projects: r.projects }, { silent: true });
    } catch (_) {}
  }

  async function openProject(id) {
    if (!id || busy(ST) || nativeOnlyBlocked()) return;
    invalidateLocal();
    if (!(await flushWorkspace())) return;
    const version = stateVersion;
    const token = ++operationToken;
    try {
      const r = await call({ op: 'get', project_id: id });
      if (token !== operationToken || version !== stateVersion) return;
      if (r && r.ok === true && projectOK(r.project)) dispatch({ type: 'OPEN', project: r.project });
      else dispatch({ type: 'OPEN_FAIL', code: (r && r.code) || 'bad_response', error: (r && r.error) || 'The engine returned no valid project.' });
    } catch (_) {
      if (token === operationToken && version === stateVersion) dispatch({ type: 'OPEN_FAIL', error: 'Could not open the project.' });
    }
  }

  async function continueDraft() {
    if (!ST.draftAvailable || busy(ST)) return;
    if (ST.project && ST.project.id) return openProject(ST.project.id);
    dispatch({ type: 'CONTINUE' });
  }

  async function openFile(path) {
    if (!ST.project || ST.screen !== 'project' || ST.tab !== 'files' || busy(ST) || dirty(ST)) return;
    const token = ++localToken;
    const projectId = ST.project.id;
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
    const token = ++localToken;
    const projectId = ST.project.id;
    const path = ST.edit.path;
    const content = ST.edit.text;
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
    const token = ++operationToken;
    const N = window.AdarshNative;
    const p = ST.project;
    const projectId = p.id;
    if (!N || !N.sitePreview) return dispatch({ type: 'PREVIEW_FAIL', error: 'Preview works inside the Android app only. Nothing was opened.' });
    let opened = false;
    try {
      const r = JSON.parse(N.sitePreview(p.id, p.current));
      if (!r || !r.ok) return dispatch({ type: 'PREVIEW_FAIL', error: (r && r.error) || 'Preview could not open.' });
      opened = true;
      if (token !== operationToken || !ST.project || ST.project.id !== projectId) return;
      let marked = null;
      try { marked = await call({ op: 'mark', project_id: projectId, what: 'previewed' }); } catch (_) {}
      if (token !== operationToken || !ST.project || ST.project.id !== projectId) return;
      if (marked && marked.ok === true && projectOK(marked.project)) dispatch({ type: 'PREVIEW_OK', project: marked.project, marked: true });
      else dispatch({ type: 'PREVIEW_OK', project: p, marked: false });
    } catch (_) {
      if (token === operationToken && !opened) dispatch({ type: 'PREVIEW_FAIL', error: 'Preview could not open.' });
    }
  }

  async function restorePrevious(version, confirmed = false) {
    if (!ST.project || busy(ST) || dirty(ST)) return;
    const project = ST.project;
    const earlier = (project.versions || []).filter(v => Number.isInteger(v) && v > 0 && v < project.current).sort((a, b) => b - a);
    const target = version === undefined ? earlier[0] : version;
    if (!earlier.includes(target)) return toast('No retained earlier version is available.');
    if (!confirmed) return confirmSheet({ title: 'Restore version ' + target + '?', text: 'The selected version becomes a new saved version. Your current version is kept.', label: 'Restore', onYes: () => restorePrevious(target, true) });
    dispatch({ type: 'RESTORE_START' });
    if (ST.phase !== 'restoring') return;
    const token = ++operationToken;
    try {
      const result = await call({ op: 'restore', project_id: project.id, version: target, confirm: true, expected_current: project.current });
      if (token !== operationToken || ST.phase !== 'restoring') return;
      if (result && result.ok === true && projectOK(result.project)) {
        dispatch({ type: 'RESTORE_OK', project: result.project });
        refreshList().catch(() => {});
      } else dispatch({ type: 'RESTORE_FAIL', code: result && result.code, error: result && result.error || 'Could not restore that version.' });
    } catch (_) {
      if (token === operationToken) dispatch({ type: 'RESTORE_FAIL', error: 'Could not restore that version. Reopen the project to check its saved state.' });
    }
  }

  async function exportZip() {
    if (!ST.project || busy(ST) || dirty(ST)) return;
    dispatch({ type: 'EXPORT_START' });
    if (!busy(ST)) return;
    const token = ++operationToken;
    const projectId = ST.project.id;
    try {
      const r = await call({ op: 'export', project_id: projectId });
      if (token !== operationToken) return;
      if (!r || r.ok !== true) return dispatch({ type: 'EXPORT_FAIL', code: r && r.code, error: (r && r.error) || 'Export failed.' });
      let saved = null;
      const N = window.AdarshNative;
      if (N && N.saveZip) saved = JSON.parse(N.saveZip(r.name, r.base64));
      else if (typeof atob === 'function') {
        const bin = atob(r.base64);
        const arr = new Uint8Array(bin.length);
        for (let i = 0; i < bin.length; i += 1) arr[i] = bin.charCodeAt(i);
        const url = URL.createObjectURL(new Blob([arr], { type: 'application/zip' }));
        const a = h('a', { href: url, download: r.name });
        document.body.appendChild(a); a.click(); a.remove();
        setTimeout(() => URL.revokeObjectURL(url), 4000);
        saved = { ok: true, path: 'your downloads' };
      }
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
      dispatch({ type: 'EXPORT_OK', name: saved.name || r.name, path: saved.path, project: current });
      refreshList().catch(() => {});
    } catch (_) {
      if (token === operationToken) dispatch({ type: 'EXPORT_FAIL', error: 'The ZIP could not be saved.' });
    }
  }

  function deleteProject(p) {
    if (!p || !p.id || busy(ST) || dirty(ST) || nativeOnlyBlocked()) return;
    confirmSheet({
      title: 'Delete website project?',
      text: '“' + String(p.title || 'Website').slice(0, 80) + '” and all saved versions will be deleted from this device. This cannot be undone.',
      label: 'Delete project', danger: true,
      onYes: async () => {
        try {
          const r = await call({ op: 'delete', project_id: p.id, confirm: true });
          if (!r || !r.ok) return dispatch({ type: 'DELETE_FAIL', code: r && r.code, error: (r && r.error) || 'Could not delete the project.' });
          dispatch({ type: 'DELETE_OK', id: p.id });
          await clearWorkspace();
          await refreshList();
        } catch (_) { dispatch({ type: 'DELETE_FAIL', error: 'Could not delete the project.' }); }
      }
    });
  }

  const btn = (cls, label, fn, o = {}) => h('button', { class: 'btn ' + cls, disabled: !!o.disabled, 'aria-label': o.aria || null, on: { click: fn } }, label);
  const field = (label, el) => h('label', { class: 'site-f' }, h('span', {}, label), el);
  const chips = p => h('div', { class: 'site-chips', 'aria-label': 'Project state' }, stateChips(p).map(c => h('span', { class: 'chip site-' + c.toLowerCase() }, c)));

  function banners(s) {
    const out = [];
    if (s.storageError) out.push(h('div', { class: 'site-msg bad site-storage', role: 'alert' }, h('span', {}, 'Saved draft issue: ' + s.storageError.message), h('button', { class: 'sbtn', on: { click: () => dispatch({ type: 'DISMISS' }) } }, 'Dismiss')));
    if (s.error) out.push(h('div', { class: 'site-msg bad', role: 'alert' }, h('span', {}, s.error.message), canRetry(s) ? btn('ghost site-retry', 'Retry', retryLast) : h('button', { class: 'sbtn', on: { click: () => dispatch({ type: 'DISMISS' }) } }, 'Dismiss')));
    if (s.notice) out.push(h('div', { class: 'site-msg', role: 'status' }, h('span', {}, s.notice), h('button', { class: 'sbtn', on: { click: () => dispatch({ type: 'DISMISS' }) } }, 'OK')));
    return out;
  }

  const stepStatusLabel = status => status === 'running' ? 'In progress' : status === 'completed' ? 'Complete' : status === 'cancelled' ? 'Stopped' : 'Failed';
  const liveStage = label => {
    const raw = cleanLabel(label) || 'Working';
    const short = raw.replace(/^Website builder:\s*/i, '').replace(/[.…]+$/, '');
    const file = short.match(/^(writing|repairing) file (\d+\/\d+):\s*(.+)$/i);
    if (file) return file[1][0].toUpperCase() + file[1].slice(1) + ' ' + file[3] + ' · ' + file[2];
    if (/creating the file plan/i.test(short)) return 'Design & file plan';
    if (/checking source references/i.test(short)) return 'Checking links & assets';
    if (/saving the website/i.test(short)) return 'Saving on phone';
    return short[0].toUpperCase() + short.slice(1);
  };
  const stepRow = step => h('div', { class: 'site-step-row is-' + step.status, role: 'listitem', 'aria-label': step.label + ': ' + stepStatusLabel(step.status) }, h('span', { class: 'site-step-dot', 'aria-hidden': 'true' }, step.status === 'completed' ? '✓' : step.status === 'failed' ? '!' : step.status === 'cancelled' ? '–' : ''), h('span', { class: 'site-step-label' }, liveStage(step.label)), h('span', { class: 'site-step-state' }, stepStatusLabel(step.status)));

  function timeline(job, compact = false) {
    if (!job) return null;
    const steps = normalizeSteps(job);
    const active = steps.filter(step => step.status === 'running').at(-1) || steps.at(-1);
    const old = steps.filter(step => step !== active && step.status !== 'running');
    const visible = old.slice(-3);
    const rows = [visible.map(stepRow), active && stepRow(active)];
    if (old.length > visible.length) rows.unshift(h('details', { class: 'site-past-steps' }, h('summary', {}, (old.length - visible.length) + ' earlier steps'), old.slice(0, -3).map(stepRow)));
    return h('div', { class: 'site-timeline', role: 'list', 'aria-label': 'Website build steps' }, rows);
  }

  function activity(s) {
    if (!s.job || s.job.status !== 'running') return null;
    const head = h('div', { class: 'site-activity-head' },
      h('span', { class: 'site-eyebrow' }, 'Adarsh'),
      h('span', { class: 'site-elapsed' }, elapsedText(elapsed(s.job))),
      s.phase === 'restoring' ? null : btn('ghost site-stop', 'Stop', cancelCurrent, { aria: 'Stop and keep the project as it was' }));
    return h('div', { class: 'site-activity', role: 'status', 'aria-live': 'polite' }, head, timeline(s.job));
  }

  function endedActivity(s) {
    if (s.project || !['brief', 'plan'].includes(s.screen) || !s.job || !['failed', 'cancelled'].includes(s.job.status)) return null;
    const name = s.job.op === 'plan' ? 'Plan' : 'Build';
    const status = s.job.status === 'cancelled' ? 'stopped' : s.error && s.error.code === 'interrupted' ? 'interrupted' : 'failed';
    return h('details', { class: 'site-ended-activity', open: true },
      h('summary', {}, name + ' ' + status, ' · ', elapsedText(elapsed(s.job))),
      timeline(s.job));
  }

  const statusRail = s => h('div', { class: 'site-status' }, ...banners(s), endedActivity(s));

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

  function updateJobDom() {
    if (!root) return;
    const current = root.querySelector('.site-activity');
    if (!current || !ST.job || ST.job.status !== 'running') return;
    const next = activity(ST);
    if (!next) return;
    const wasOpen = current.querySelector('.site-past-steps[open]');
    const history = next.querySelector('.site-past-steps');
    if (wasOpen && history) history.open = true;
    const focused = typeof document !== 'undefined' ? document.activeElement : null;
    const keepStop = focused && focused.classList && focused.classList.contains('site-stop');
    const keepHistory = focused && focused.tagName === 'SUMMARY' && current.contains(focused);
    current.replaceWith(next);
    const target = keepStop ? next.querySelector('.site-stop') : keepHistory ? next.querySelector('.site-past-steps summary') : null;
    if (target && target.focus) target.focus({ preventScroll: true });
  }

  const progressTick = () => {
    const clock = root && root.querySelector('.site-elapsed');
    if (clock && ST.job) clock.textContent = elapsedText(elapsed(ST.job));
    if (ST.job && ST.job.status === 'running') elapsedTimer = setTimeout(progressTick, 1000);
  };

  function cancelCurrent() {
    if (!busy(ST) || ST.phase === 'restoring') return;
    operationToken += 1;
    if (aborter) { try { aborter.abort(); } catch (_) {} }
    aborter = null;
    dispatch({ type: 'CANCELLED' });
  }

  function gate() {
    return [h('div', { class: 'site-gate' }, h('span', { class: 'site-eyebrow' }, 'Website Studio'), h('h2', {}, 'Build in the Android app'), h('p', { class: 'site-lead' }, 'Your draft stays on this phone. Open the Android app to start.'), btn('pri', 'Open Android app', () => toast('Open the Android app to continue.'))), h('details', { class: 'site-info' }, h('summary', {}, 'About storage and generation'), h('p', {}, 'Saved on phone · generation uses your model API. This browser page does not save Website data to a server.'))];
  }

  const hasDraftContent = s => !!(s.site_mode !== '2d' || s.language !== 'auto' || s.brief.trim() || planOK(s.plan) || Object.keys(s.answers || {}).length || s.pagesText.trim() || s.direction.trim() || s.instruction.trim() || s.edit || s.project);

  function busyChat(s) {
    const text = s.job && s.job.op === 'revise' ? s.instruction : s.job && s.job.op === 'export' ? 'Export ' + (s.project ? s.project.title : 'website') : s.brief;
    return [h('section', { class: 'site-conversation', 'aria-label': 'Website conversation' },
      h('div', { class: 'site-bub you' }, text || 'Website brief'), activity(s))];
  }

  function studioHeader(s) {
    const names = ['My Websites', 'Create Website', 'Build Workspace', 'Preview / Deliver'];
    const current = ({ home: 0, brief: 1, plan: 2, project: 3 })[s.screen] || 0;
    return h('div', { class: 'site-studio-head' },
      h('div', { class: 'site-studio-title' }, h('div', { class: 'site-kicker' }, 'Website Studio'), h('span', { class: 'site-private' }, 'On this phone')),
      h('nav', { class: 'site-stepper', 'aria-label': 'Website Studio stages' }, names.map((name, i) => h('div', { class: 'site-step' + (i === current ? ' on' : i < current ? ' done' : ''), 'aria-current': i === current ? 'step' : null }, h('span', { class: 'site-step-num', 'aria-hidden': 'true' }, String(i + 1)), h('span', {}, name)))),
      current > 0 ? btn('ghost site-back', 'Back', back) : null);
  }

  function modeLanguageControls(s) {
    const options = [['2d', '2D', 'Standard website'], ['3d', '3D', 'Immersive experience']];
    const language = safeLanguage(s.language);
    const common = COMMON_LANGUAGES.some(([code]) => code === language);
    let custom;
    const selector = h('select', { class: 'site-select', 'aria-label': 'Website language', on: { change: () => {
      if (selector.value === 'custom') { custom.hidden = false; custom.focus(); return; }
      dispatch({ type: 'LANGUAGE', value: selector.value });
    } } }, ...COMMON_LANGUAGES.map(([code, label]) => h('option', { value: code }, label)), h('option', { value: 'custom' }, 'Custom language code…'));
    selector.value = common ? language : 'custom';
    custom = h('input', { type: 'text', class: 'site-language-code', maxlength: '35', placeholder: 'e.g. hi, ar, en-GB', value: common ? '' : language, hidden: common, 'aria-label': 'Custom language code', on: { input: () => {
      const raw = custom.value.trim();
      if (raw && safeLanguage(raw) !== 'auto') quiet({ type: 'LANGUAGE', value: raw });
    } } });
    return h('div', { class: 'site-config' },
      h('fieldset', { class: 'site-mode-group' }, h('legend', {}, 'Site format'), h('div', { class: 'site-mode-options', role: 'radiogroup', 'aria-label': 'Site format' }, options.map(([value, label, description]) => h('button', { type: 'button', class: 'site-mode-option' + (safeMode(s.site_mode) === value ? ' on' : ''), role: 'radio', 'aria-checked': String(safeMode(s.site_mode) === value), on: { click: () => dispatch({ type: 'MODE', value }) } }, h('b', {}, label), h('small', {}, description), h('span', { class: 'site-mode-team' }, (value === '3d' ? '7' : '4') + '-model team'))))),
      safeMode(s.site_mode) === '3d' ? h('p', { class: 'site-hint' }, '3D is procedural WebGL/CSS/canvas only; GLB imports and a React build pipeline are not supported.') : null,
      field('Website language', h('div', { class: 'site-language' }, selector, custom)));
  }

  function categorySuggestions() {
    const suggestions = [
      ['Portfolio', 'A portfolio website for my work, with an about section and selected projects.'],
      ['Small business', 'A small business website explaining services, hours, and how to get in touch.'],
      ['Event', 'An event website with a schedule, location, speakers, and registration details.'],
      ['Community', 'A community website introducing the group and its activities.']
    ];
    return h('div', { class: 'site-category-block' }, h('span', { class: 'site-field-label' }, 'Start with a category'), h('div', { class: 'site-category-list' }, suggestions.map(([label, text]) => btn('ghost site-category', label, () => dispatch({ type: 'BRIEF', text })))));
  }

  function home(s) {
    if (nativeOnlyBlocked()) return gate();
    return [h('section', { class: 'site-welcome' }, h('span', { class: 'site-eyebrow' }, 'Your project dashboard'), h('h1', {}, 'My Websites'), h('p', { class: 'site-lead' }, 'Create, refine, and export sites saved on this phone.'), btn('pri site-create', 'Create Website', () => dispatch({ type: 'NEW' }), { disabled: busy(s) })),
      s.draftAvailable && hasDraftContent(s) ? btn('ghost site-continue', 'Continue draft', continueDraft, { disabled: busy(s) }) : null,
      h('details', { class: 'site-info' }, h('summary', {}, 'Saved on phone · model API'), h('p', {}, 'Your Website projects stay on this phone. Nothing here publishes or uploads your site.')),
      h('div', { class: 'site-library-head' }, h('b', {}, 'Projects'), h('span', {}, s.projects.length ? s.projects.length + ' saved' : 'Empty')),
      s.projects.length ? h('div', { class: 'site-library', role: 'list', 'aria-label': 'Your saved websites' }, s.projects.map(p => h('button', { class: 'site-project-card', role: 'listitem', disabled: busy(s), on: { click: () => openProject(p.id) } }, icon('globe'), h('span', { class: 't' }, h('b', {}, p.title || p.id), h('small', {}, 'Version ' + p.current + ' · ' + stateChips(p).join(' · '))), icon('chev', 'site-card-chevron')))) : h('p', { class: 'site-empty' }, 'Your saved sites will appear here.')];
  }

  function brief(s) {
    const ta = h('textarea', { rows: '6', placeholder: 'A clean portfolio for my robotics projects…', maxlength: '4000', value: s.brief, disabled: busy(s), 'aria-label': 'Describe your website', on: { input: () => quiet({ type: 'BRIEF', text: ta.value }) } });
    ta.value = s.brief;
    return [h('div', { class: 'site-chat-intro' }, h('span', { class: 'site-eyebrow' }, 'Stage 2 · New project'), h('h1', {}, 'Create Website'), h('p', { class: 'site-lead' }, 'Choose a format and language, then describe what you need.')), categorySuggestions(), modeLanguageControls(s), h('div', { class: 'site-composer' }, ta, h('div', { class: 'site-composer-foot' }, h('small', {}, 'Your brief stays editable'), btn('pri', 'Plan website', async () => { if (ta.value.trim().length < 8) return toast('Add a little more detail first.'); quiet({ type: 'BRIEF', text: ta.value }); await doPlan(); }, { disabled: busy(s) })))];
  }

  function questionBlock(s, q) {
    const answer = h('input', { type: 'text', value: s.answers[q.id] || '', disabled: busy(s), placeholder: 'Type a custom answer (optional)', 'aria-label': 'Custom answer for ' + q.question, on: { input: () => quiet({ type: 'ANSWER', id: q.id, value: answer.value }) } });
    answer.value = s.answers[q.id] || '';
    return h('fieldset', { class: 'site-q' }, h('legend', {}, q.question), h('div', { class: 'site-opts', role: 'radiogroup', 'aria-label': q.question }, (q.options || []).map(o => h('button', { class: 'chip' + (s.answers[q.id] === o ? ' on' : ''), disabled: busy(s), role: 'radio', 'aria-checked': String(s.answers[q.id] === o), on: { click: () => dispatch({ type: 'ANSWER', id: q.id, value: o }) } }, o))), answer);
  }

  function plan(s) {
    const qs = (s.plan && s.plan.questions) || [];
    const pages = h('input', { type: 'text', value: s.pagesText, disabled: busy(s), 'aria-label': 'Pages, separated by commas', on: { input: () => quiet({ type: 'PAGES', text: pages.value }) } });
    const dir = h('input', { type: 'text', value: s.direction, disabled: busy(s), 'aria-label': 'Visual direction', on: { input: () => quiet({ type: 'DIRECTION', text: dir.value }) } });
    const proposal = s.plan && s.plan.proposal;
    return [h('div', { class: 'site-chat-intro' }, h('span', { class: 'site-eyebrow' }, 'Stage 3 · Build workspace'), h('h1', {}, 'Build Workspace'), h('p', { class: 'site-lead' }, 'Review the proposal, then start the build. Progress and errors reflect actual builder events.')), h('div', { class: 'site-build-config' }, h('b', {}, safeMode(s.site_mode).toUpperCase() + ' · ' + (safeLanguage(s.language) === 'auto' ? 'Automatic language' : safeLanguage(s.language))), h('span', {}, (safeMode(s.site_mode) === '3d' ? '7' : '4') + '-model team')),
      proposal ? h('div', { class: 'site-proposal' }, h('div', { class: 'site-proposal-head' }, h('b', {}, 'Build proposal'), h('span', {}, 'Ready')), h('div', { class: 'site-proposal-row' }, h('span', {}, 'Pages'), h('strong', {}, (proposal.pages || []).join(' · '))), h('div', { class: 'site-proposal-row' }, h('span', {}, 'Direction'), h('strong', {}, proposal.direction || 'Open'))) : null,
      qs.length ? h('details', { class: 'site-options' }, h('summary', {}, 'Optional questions (' + qs.length + ')'), qs.map(q => questionBlock(s, q))) : null,
      h('div', { class: 'site-fields-grid' }, field('Pages', pages), field('Direction', dir)),
      h('div', { class: 'site-action-row' }, btn('pri', 'Build website', () => { quiet({ type: 'PAGES', text: pages.value }); quiet({ type: 'DIRECTION', text: dir.value }); doGenerate(); }, { disabled: busy(s) }), btn('ghost', 'Skip questions / use proposal', () => { quiet({ type: 'PAGES', text: pages.value }); quiet({ type: 'DIRECTION', text: dir.value }); doGenerate(undefined, true); }, { disabled: busy(s) }))];
  }

  const qualityIssues = p => p && p.quality && p.quality.scope === 'source' && Array.isArray(p.quality.issues) ? p.quality.issues.filter(x => x && typeof x.message === 'string').slice(0, 12) : [];

  function qualityNotes(p) {
    const issues = qualityIssues(p);
    if (!issues.length) return null;
    return h('details', { class: 'site-quality' }, h('summary', {}, issues.length + ' source notes'), h('ul', {}, issues.map(issue => h('li', {}, h('b', {}, issue.path || 'Source'), ' ', issue.message))));
  }

  function resultCard(s, p) {
    const notes = qualityNotes(p);
    return h('div', { class: 'site-result-card' }, h('span', { class: 'site-eyebrow' }, 'Stage 4 · Preview / Deliver'), h('h1', {}, p.title), p.summary ? h('p', { class: 'site-lead' }, p.summary) : null,
      h('div', { class: 'site-result-actions' }, btn('pri site-preview-action', 'Responsive preview', preview, { disabled: busy(s) || dirty(s) })),
      notes, s.job ? h('details', { class: 'site-build-history' }, h('summary', {}, s.job.status === 'completed' ? 'Build activity' : 'Build ended: ' + stepStatusLabel(s.job.status)), timeline(s.job, true)) : null);
  }

  function projectView(s) {
    const p = s.project;
    if (!p) return [];
    const tab = (id, label) => h('button', { role: 'tab', id: 'site-tab-' + id, 'aria-selected': String(s.tab === id), 'aria-controls': 'site-panel', class: 'site-tab' + (s.tab === id ? ' on' : ''), disabled: busy(s), on: { click: () => dispatch({ type: 'TAB', tab: id }) } }, label);
    let panel;
    if (s.tab === 'chat') {
      const ta = h('textarea', { rows: '3', placeholder: 'Make the header quieter, add a projects page…', maxlength: '2000', 'aria-label': 'Describe a change', disabled: busy(s), on: { input: () => quiet({ type: 'INSTRUCTION', text: ta.value }) } });
      ta.value = s.instruction;
      panel = [s.log.map(m => h('div', { class: 'site-bub ' + m.who }, m.text)), h('div', { class: 'site-composer' }, ta, h('div', { class: 'site-composer-foot' }, h('small', {}, 'Creates a new saved version'), btn('pri', 'Refine', () => { quiet({ type: 'INSTRUCTION', text: ta.value }); doRevise(); }, { disabled: busy(s) || dirty(s) }))), h('div', { class: 'site-action-row' }, btn('ghost', 'Rebuild', () => confirmSheet({ title: 'Replace the current site?', text: 'A new site is generated from the original brief. Your current version is kept as an earlier version.', label: 'Rebuild', onYes: () => { quiet({ type: 'BRIEF', text: p.brief || ST.brief }); doGenerate(p.id); } }), { disabled: busy(s) || dirty(s) })), dirty(s) ? h('small', { class: 'site-hint' }, 'Save or discard your file edit first.') : null];
    } else if (s.tab === 'files') {
      if (s.edit) {
        const ta = h('textarea', { class: 'site-code', rows: '16', spellcheck: 'false', disabled: busy(s), 'aria-label': 'Edit ' + s.edit.path, on: { input: () => quiet({ type: 'EDIT_CHANGE', text: ta.value }) } });
        ta.value = s.edit.text;
        panel = [h('div', { class: 'site-fh' }, h('b', {}, s.edit.path), dirty(s) ? h('span', { class: 'chip site-unsaved' }, 'Unsaved') : null), ta, h('div', { class: 'site-action-row' }, btn('pri', 'Save', saveFile, { disabled: !dirty(s) || busy(s) }), btn('ghost', 'Close file', () => { if (dirty(s)) confirmSheet({ title: 'Discard your edit?', text: 'Your unsaved changes to this file will be lost.', label: 'Discard', danger: true, onYes: () => dispatch({ type: 'EDIT_CLOSE' }) }); else dispatch({ type: 'EDIT_CLOSE' }); }, { disabled: busy(s) }))];
      } else {
        panel = [h('div', { class: 'site-file-list', role: 'list', 'aria-label': 'Project files' }, (p.files || []).map(f => h('button', { class: 'site-file', role: 'listitem', disabled: busy(s), on: { click: () => openFile(f.path) } }, icon('file'), h('span', { class: 't' }, h('b', {}, f.path), h('small', {}, f.bytes + ' bytes')), icon('chev', 'site-card-chevron'))))];
      }
    } else {
      const warn = p.warnings || [];
      panel = warn.length ? [h('p', { class: 'site-hint' }, 'Offline preview cannot load external references: ' + warn.join(', '))] : [];
    }
    return [h('div', { class: 'site-head site-project-head' }, h('div', {}, h('span', { class: 'site-eyebrow' }, 'Saved site'), h('small', {}, 'Version ' + p.current)), chips(p)), resultCard(s, p),
      h('div', { class: 'site-tabs', role: 'tablist', 'aria-label': 'Builder sections' }, tab('preview', 'Preview & export'), tab('chat', 'Edit'), tab('files', 'Files (advanced)')),
      h('div', { id: 'site-panel', role: 'tabpanel', 'aria-labelledby': 'site-tab-' + s.tab, class: 'site-panel', hidden: !panel.length }, panel),
      h('div', { class: 'site-foot' }, btn('ghost', 'Export offline ZIP', exportZip, { disabled: busy(s) || dirty(s) }),
        h('details', { class: 'site-info' }, h('summary', {}, 'Project options'),
          h('p', {}, 'ZIP export saves to Downloads; it does not publish this site.'),
          (p.versions || []).some(v => Number.isInteger(v) && v > 0 && v < p.current) ? btn('ghost', 'Restore previous version', () => restorePrevious(), { disabled: busy(s) || dirty(s) }) : null,
          btn('ghost site-delete', 'Delete project', () => deleteProject(p), { disabled: busy(s) || dirty(s) })))];
  }

  function paint() {
    if (!root) return;
    clearTimeout(elapsedTimer);
    const s = ST;
    const body = busy(s) ? busyChat(s) : s.screen === 'home' ? home(s) : s.screen === 'brief' ? brief(s) : s.screen === 'plan' ? plan(s) : projectView(s);
    const stageChanged = renderedScreen !== null && renderedScreen !== s.screen;
    const scroller = root.closest ? root.closest('.scroll') : null;
    const keepScroll = scroller ? scroller.scrollTop : 0;
    root.textContent = '';
    root.append(studioHeader(s), statusRail(s), ...body.flat().filter(Boolean));
    if (scroller) scroller.scrollTop = stageChanged ? 0 : keepScroll;
    renderedScreen = s.screen;
    if (stageChanged) {
      const heading = root.querySelector('.site-welcome h1, .site-chat-intro h1, .site-result-card h1');
      if (heading) { heading.setAttribute('tabindex', '-1'); heading.focus({ preventScroll: true }); }
    }
    progressTick();
  }

  async function recoverWorkspace() {
    if (workspaceAttempted || !workspaceEnabled()) return;
    workspaceAttempted = true;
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
        const reopenVersion = stateVersion;
        const token = ++operationToken;
        try {
          const p = await call({ op: 'get', project_id: w.project_id });
          if (token !== operationToken || stateVersion !== reopenVersion) return;
          if (p && p.ok === true && projectOK(p.project)) {
            dispatch({ type: 'OPEN', project: p.project, recover: true });
            ST = { ...ST, tab: safeTab(w.tab), instruction: typeof w.instruction === 'string' ? w.instruction : '', edit: w.edit && typeof w.edit === 'object' ? w.edit : null, error: w.error || null };
            stateVersion += 1;
            paint();
            scheduleWorkspaceSave();
            if (interrupted) dispatch({ type: 'RECOVER_INTERRUPTED' });
          } else dispatch({ type: 'OPEN_FAIL', code: (p && p.code) || 'bad_response', error: (p && p.error) || 'The saved project could not be reopened.' });
        } catch (_) {
          if (token === operationToken && stateVersion === reopenVersion) dispatch({ type: 'OPEN_FAIL', error: 'The saved project could not be reopened.' });
        }
      }
    } catch (_) { workspaceError('workspace_get', 'Could not load the saved Website draft from this phone.'); }
  }

  function askLeave(kind) {
    confirmSheet({ title: 'Leave without saving?', danger: true, label: kind === 'busy' ? 'Stop and leave' : 'Discard', text: kind === 'busy' ? 'The model is still working. Leaving stops it; your project stays as it was.' : 'Your unsaved file edit will be lost.', onYes: () => { cancelCurrent(); if (!workspaceEnabled()) { dispatch({ type: 'LEAVE_CONFIRM' }); return; } flushWorkspace().then(ok => { if (ok) dispatch({ type: 'LEAVE_CONFIRM' }); }).catch(() => {}); } });
  }

  function back() {
    if (ST.phase === 'restoring') { toast('Finishing the local version restore.'); return true; }
    if (ST.screen === 'home' && !busy(ST) && !dirty(ST)) return false;
    const next = reduce(ST, { type: 'BACK' });
    if (next.confirmLeave) { askLeave(next.confirmLeave); return true; }
    invalidateLocal();
    operationToken += 1;
    const version = stateVersion;
    flushWorkspace().then(ok => { if (!ok || version !== stateVersion) return; ST = next; stateVersion += 1; paint(); scheduleWorkspaceSave(); }).catch(() => {});
    return true;
  }

  function view(st) {
    root = h('div', { class: 'site' });
    st.append(root);
    paint();
    recoverWorkspace().catch(() => {});
    refreshList().catch(() => {});
  }

  const suspend = () => flushWorkspace().catch(() => false);
  if (typeof document !== 'undefined' && document.addEventListener) {
    document.addEventListener('visibilitychange', () => { if (document.hidden) suspend(); });
    if (typeof window !== 'undefined' && window.addEventListener) window.addEventListener('pagehide', suspend);
  }
  const open = () => App.show('site');
  const flows = { plan: doPlan, generate: doGenerate, revise: doRevise, retry: retryLast, cancel: cancelCurrent, preview, restorePrevious, exportZip, deleteProject, openFile, saveFile, openProject, continueDraft, recover: recoverWorkspace, flush: flushWorkspace, clear: clearWorkspace, suspend };
  return { isEnabled, initial, reduce, stateChips, dirty, busy, view, back, open, flushWorkspace, clearWorkspace, suspend, MODEL_OPS, flows, _set(x) { ST = x; stateVersion += 1; scheduleWorkspaceSave(); }, get state() { return ST; } };
})();
if (typeof module !== 'undefined') module.exports = { Site };
