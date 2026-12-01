'use strict';
/* 04-site.js : standalone Website mode (independent of Coding chat mode and model route).
   - Site.reduce is a PURE state machine (no DOM, no network): every screen/phase change goes through it, so the
     generate / failure / preview / export / back-navigation rules are unit-tested in tests/site.test.cjs.
   - The engine does the work (site_builder.py): validation, versions, ZIP. This file only asks and shows.
   - Generated content is untrusted. It is NEVER rendered in this page (no iframe, no innerHTML): preview is a separate
     native screen (SitePreviewActivity) with its own WebView, no bridge and no network. Outside the Android app there is
     no preview, and the screen says so.
   - "Generated", "Previewed", "Exported" are three different facts, taken from the engine's project record. Nothing here
     claims hosting or publishing. */
const Site = (() => {
  const MODEL_OPS = ['plan', 'generate', 'revise'];
  const BUSY = ['planning', 'generating', 'revising', 'exporting'];

  const initial = () => ({
    screen: 'home',          // home | brief | plan | project
    tab: 'chat',             // chat | files | preview   (inside a project)
    phase: 'idle',           // idle | planning | generating | revising | exporting
    projects: [], project: null,
    brief: '', plan: null, answers: {}, pagesText: '', direction: '',
    instruction: '', log: [],            // drafts and revision history survive tab switches
    edit: null,                          // { path, text, orig } : unsaved file edit
    error: null, notice: null, confirmLeave: null
  });

  const dirty = (s) => !!(s.edit && s.edit.text !== s.edit.orig);
  const busy = (s) => BUSY.includes(s.phase);
  const fail = (s, ev) => ({ ...s, phase: 'idle', error: { code: ev.code || 'error', message: String(ev.error || 'Something went wrong.') } });

  function reduce(s, ev) {
    switch (ev.type) {
      case 'LIST_OK': return { ...s, projects: ev.projects || [] };
      case 'DELETE_OK': return { ...s, screen: 'home', project: null, edit: null, log: [], projects: s.projects.filter(p => p.id !== ev.id), error: null, notice: 'Website project deleted.' };
      case 'DELETE_FAIL': return { ...s, error: { code: ev.code || 'delete', message: String(ev.error || 'Could not delete the project.') }, notice: null };
      case 'NEW': return busy(s) ? s : { ...s, screen: 'brief', brief: '', plan: null, answers: {}, pagesText: '', direction: '', error: null, notice: null };
      case 'BRIEF': return { ...s, brief: ev.text };
      case 'INSTRUCTION': return { ...s, instruction: ev.text };
      case 'ANSWER': return { ...s, answers: { ...s.answers, [ev.id]: ev.value } };
      case 'PAGES': return { ...s, pagesText: ev.text };
      case 'DIRECTION': return { ...s, direction: ev.text };
      case 'PLAN_START': return busy(s) ? s : { ...s, phase: 'planning', error: null };
      case 'PLAN_OK': return { ...s, phase: 'idle', screen: 'plan', plan: ev.plan,
        pagesText: (ev.plan.proposal.pages || []).join(', '), direction: ev.plan.proposal.direction || '' };
      case 'PLAN_FAIL': return fail(s, ev);
      case 'GEN_START': return busy(s) ? s : { ...s, phase: 'generating', error: null };
      case 'GEN_OK': return { ...s, phase: 'idle', screen: 'project', tab: 'chat', project: ev.project, edit: null, instruction: '',
        log: [{ who: 'adarsh', text: 'Generated: ' + (ev.project.summary || ev.project.title || 'your website') }], error: null };
      case 'GEN_FAIL': return fail(s, ev);   // brief, plan and any open project stay exactly as they were
      case 'REV_START': return busy(s) || dirty(s) ? s : { ...s, phase: 'revising', error: null };
      case 'REV_OK': return { ...s, phase: 'idle', project: ev.project, instruction: '', error: null,
        log: [...s.log, { who: 'you', text: ev.instruction }, { who: 'adarsh', text: 'Done. Now version ' + ev.project.current + '.' }] };
      case 'REV_FAIL': return fail({ ...s, log: [...s.log, { who: 'you', text: ev.instruction || '' }, { who: 'adarsh', text: 'Not applied: ' + String(ev.error || '').slice(0, 160) + ' Your site is unchanged.' }] }, ev);
      case 'OPEN': return busy(s) ? s : { ...s, screen: 'project', tab: 'chat', project: ev.project, edit: null, instruction: '', error: null, notice: null,
        log: s.project && s.project.id === ev.project.id ? s.log : [] };
      case 'TAB': return { ...s, tab: ev.tab };          // never touches project, drafts, or the unsaved edit
      case 'EDIT_OPEN': return { ...s, tab: 'files', edit: { path: ev.path, text: ev.text, orig: ev.text } };
      case 'EDIT_CHANGE': return s.edit ? { ...s, edit: { ...s.edit, text: ev.text } } : s;
      case 'EDIT_CLOSE': return { ...s, edit: null };
      case 'SAVE_OK': return { ...s, project: ev.project, edit: s.edit ? { ...s.edit, orig: s.edit.text } : null, error: null, notice: 'Saved as a new version.' };
      case 'SAVE_FAIL': return fail(s, ev);               // edit text is kept so nothing typed is lost
      case 'PREVIEW_OK': return { ...s, project: ev.project || s.project, error: null, notice: 'Preview opened. It runs offline and sandboxed.' };
      case 'PREVIEW_FAIL': return { ...s, error: { code: 'preview', message: String(ev.error || 'Preview is not available.') } };
      case 'EXPORT_START': return busy(s) ? s : { ...s, phase: 'exporting', error: null };
      case 'EXPORT_OK': return { ...s, phase: 'idle', project: ev.project || s.project, notice: 'Exported ' + ev.name + (ev.path ? ' to ' + ev.path : '') + '. Not uploaded or published.' };
      case 'EXPORT_FAIL': return fail(s, ev);
      case 'DISMISS': return { ...s, error: null, notice: null };
      case 'BACK': {
        if (s.confirmLeave) return s;
        if (busy(s) || dirty(s)) return { ...s, confirmLeave: busy(s) ? 'busy' : 'dirty' };
        if (s.screen === 'project') return { ...s, screen: 'home', project: null, edit: null, log: [], error: null, notice: null };
        if (s.screen === 'plan') return { ...s, screen: 'brief', error: null };
        if (s.screen === 'brief') return { ...s, screen: 'home', error: null };
        return { ...s, left: true };                        // home: the app leaves the builder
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

  /* ---------------- engine calls ---------------- */
  const call = (op, o) => Backend.site(op, o);
  let ST = initial(), root = null, aborter = null, redrawOuter = null;
  const dispatch = (ev) => { ST = reduce(ST, ev); paint(); return ST; };
  const quiet = (ev) => { ST = reduce(ST, ev); };   // state only: no repaint (typing must not lose focus)

  async function refreshList() { const r = await call({ op: 'list' }); if (r && r.ok) dispatch({ type: 'LIST_OK', projects: r.projects }); }
  async function modelOp(op, start, ok, bad, extra = {}) {
    const before = ST.phase;
    dispatch({ type: start });
    if (before !== 'idle' || ST.phase === 'idle') return;   // refused by the state machine (busy / unsaved edit): no call
    aborter = new AbortController();
    try {
      const r = await call(op, { signal: aborter.signal, onProgress: (t) => { if (root) { const p = root.querySelector('.site-prog'); if (p) p.textContent = String(t).slice(0, 120); } } });
      if (r && r.ok) { dispatch({ type: ok, ...(r.plan ? { plan: r.plan } : { project: r.project }), ...extra }); refreshList(); }
      else dispatch({ type: bad, code: r && r.code, error: (r && r.error) || 'No answer from the engine.', ...extra });
    } catch (e) {
      dispatch({ type: bad, code: e && e.name === 'AbortError' ? 'cancelled' : 'error', error: e && e.name === 'AbortError' ? 'Stopped. Your project was not changed.' : 'Could not reach the engine.', ...extra });
    } finally { aborter = null; }
  }
  const pagesList = () => ST.pagesText.split(',').map(x => x.trim()).filter(Boolean).slice(0, 10);
  const answersList = () => ((ST.plan && ST.plan.questions) || []).map(q => ({ id: q.id, question: q.question, answer: ST.answers[q.id] || '' })).filter(a => a.answer);

  const doPlan = () => modelOp({ op: 'plan', brief: ST.brief }, 'PLAN_START', 'PLAN_OK', 'PLAN_FAIL');
  const doGenerate = (replaceId, skipQuestions = false) => {
    // A new site can only be generated from a successfully returned plan; rebuilding an existing
    // site remains an explicit replacement action from its project screen.
    if (!replaceId && (ST.screen !== 'plan' || !ST.plan)) return;
    return modelOp({ op: 'generate', brief: ST.brief, answers: skipQuestions ? [] : answersList(), proposal: { pages: pagesList(), direction: ST.direction },
      ...(replaceId ? { project_id: replaceId, confirm_replace: true } : {}) }, 'GEN_START', 'GEN_OK', 'GEN_FAIL');
  };
  const doRevise = () => {
    const instruction = ST.instruction.trim(); if (!instruction || !ST.project) return;
    return modelOp({ op: 'revise', project_id: ST.project.id, instruction }, 'REV_START', 'REV_OK', 'REV_FAIL', { instruction });
  };
  async function openProject(id) {
    const r = await call({ op: 'get', project_id: id });
    if (r && r.ok) dispatch({ type: 'OPEN', project: r.project }); else dispatch({ type: 'PREVIEW_FAIL', error: (r && r.error) || 'Could not open the project.' });
  }
  async function openFile(path) {
    const r = await call({ op: 'read_file', project_id: ST.project.id, path });
    if (r && r.ok) dispatch({ type: 'EDIT_OPEN', path, text: r.content }); else dispatch({ type: 'SAVE_FAIL', error: (r && r.error) || 'Could not open the file.' });
  }
  async function saveFile() {
    if (!ST.edit) return;
    const r = await call({ op: 'save_file', project_id: ST.project.id, path: ST.edit.path, content: ST.edit.text });
    if (r && r.ok) { dispatch({ type: 'SAVE_OK', project: r.project }); refreshList(); } else dispatch({ type: 'SAVE_FAIL', code: r && r.code, error: (r && r.error) || 'Could not save.' });
  }
  async function preview() {
    const N = window.AdarshNative, p = ST.project;
    if (!N || !N.sitePreview) return dispatch({ type: 'PREVIEW_FAIL', error: 'Preview works inside the Android app only. Nothing was opened.' });
    try {
      const r = JSON.parse(N.sitePreview(p.id, p.current));
      if (!r.ok) return dispatch({ type: 'PREVIEW_FAIL', error: r.error || 'Preview could not open.' });
      const m = await call({ op: 'mark', project_id: p.id, what: 'previewed' });   // "previewed" is recorded only after it really opened
      dispatch({ type: 'PREVIEW_OK', project: m && m.ok ? { ...p, previewed_version: m.project.previewed_version } : p });
    } catch (e) { dispatch({ type: 'PREVIEW_FAIL', error: 'Preview could not open.' }); }
  }
  async function exportZip() {
    dispatch({ type: 'EXPORT_START' });
    try {
      const r = await call({ op: 'export', project_id: ST.project.id });
      if (!r || !r.ok) return dispatch({ type: 'EXPORT_FAIL', code: r && r.code, error: (r && r.error) || 'Export failed.' });
      let saved = null;
      const N = window.AdarshNative;
      if (N && N.saveZip) saved = JSON.parse(N.saveZip(r.name, r.base64));
      else {                                      // browser: a normal download of the validated ZIP
        const bin = atob(r.base64), arr = new Uint8Array(bin.length); for (let i = 0; i < bin.length; i++) arr[i] = bin.charCodeAt(i);
        const url = URL.createObjectURL(new Blob([arr], { type: 'application/zip' }));
        const a = h('a', { href: url, download: r.name }); document.body.appendChild(a); a.click(); a.remove(); setTimeout(() => URL.revokeObjectURL(url), 4000);
        saved = { ok: true, path: 'your downloads' };
      }
      if (!saved || !saved.ok) return dispatch({ type: 'EXPORT_FAIL', error: (saved && (saved.message || saved.error)) || 'The ZIP could not be saved.' });
      await call({ op: 'mark', project_id: ST.project.id, what: 'exported' });   // recorded only after the save really succeeded
      const g = await call({ op: 'get', project_id: ST.project.id });
      dispatch({ type: 'EXPORT_OK', name: saved.name || r.name, path: saved.path, project: g && g.ok ? g.project : null });
      refreshList();
    } catch (e) { dispatch({ type: 'EXPORT_FAIL', error: 'The ZIP could not be saved.' }); }
  }

  function deleteProject(p) {
    if (!p || !p.id || busy(ST) || dirty(ST)) return;
    confirmSheet({ title: 'Delete website project?',
      text: '“' + String(p.title || 'Website').slice(0, 80) + '” and all saved versions will be deleted from this device. This cannot be undone.',
      label: 'Delete project', danger: true, onYes: async () => {
        try {
          const r = await call({ op: 'delete', project_id: p.id, confirm: true });
          if (!r || !r.ok) return dispatch({ type: 'DELETE_FAIL', code: r && r.code, error: (r && r.error) || 'Could not delete the project.' });
          dispatch({ type: 'DELETE_OK', id: p.id });
          await refreshList();
        } catch (_) { dispatch({ type: 'DELETE_FAIL', error: 'Could not delete the project.' }); }
      } });
  }

  /* ---------------- view ---------------- */
  const btn = (cls, label, fn, o = {}) => h('button', { class: 'btn ' + cls, disabled: !!o.disabled, 'aria-label': o.aria || null, on: { click: fn } }, label);
  const field = (label, el) => h('label', { class: 'site-f' }, h('span', {}, label), el);
  const chips = (p) => h('div', { class: 'site-chips', 'aria-label': 'Project state' }, stateChips(p).map(c => h('span', { class: 'chip site-' + c.toLowerCase() }, c)));

  function banners(s) {
    const out = [];
    if (s.error) out.push(h('div', { class: 'site-msg bad', role: 'alert' }, h('span', {}, s.error.message), h('button', { class: 'sbtn', on: { click: () => dispatch({ type: 'DISMISS' }) } }, 'Dismiss')));
    if (s.notice) out.push(h('div', { class: 'site-msg', role: 'status' }, h('span', {}, s.notice), h('button', { class: 'sbtn', on: { click: () => dispatch({ type: 'DISMISS' }) } }, 'OK')));
    return out;
  }
  const progress = (s) => busy(s) ? h('div', { class: 'site-busy', role: 'status', 'aria-live': 'polite' },
    h('span', { class: 'site-prog' }, ({ planning: 'Planning…', generating: 'Writing your website…', revising: 'Applying your change…', exporting: 'Preparing ZIP…' })[s.phase]),
    s.phase === 'exporting' ? null : btn('ghost', 'Stop', () => { if (aborter) aborter.abort(); }, { aria: 'Stop and keep the project as it was' })) : null;

  function home(s) {
    return [
      h('p', { class: 'site-lead' }, 'Describe a website. Your enabled Website model writes static HTML, CSS and JavaScript. Nothing is published.'),
      btn('pri', 'Build a new website', () => dispatch({ type: 'NEW' })),
      s.projects.length ? h('div', { class: 'grp', role: 'list', 'aria-label': 'Your websites' }, s.projects.map(p =>
        h('button', { class: 'item', role: 'listitem', on: { click: () => openProject(p.id) } }, icon('globe'),
          h('span', { class: 't' }, h('b', {}, p.title || p.id), h('small', {}, 'Version ' + p.current + ' · ' + stateChips(p).join(' · ')))))) : h('p', { class: 'site-empty' }, 'No websites yet.')
    ];
  }
  function brief(s) {
    const ta = h('textarea', { rows: '6', placeholder: 'e.g. A clean portfolio website for my robotics projects', maxlength: '4000', value: s.brief, 'aria-label': 'Describe your website', on: { input: () => quiet({ type: 'BRIEF', text: ta.value }) } });
    ta.value = s.brief;
    return [field('What should the website be?', ta), progress(s),
      btn('pri', 'Next: plan the site', () => { if (ta.value.trim().length < 8) return toast('Write at least a sentence.'); quiet({ type: 'BRIEF', text: ta.value }); doPlan(); }, { disabled: busy(s) })];
  }
  function plan(s) {
    const qs = (s.plan && s.plan.questions) || [];
    const pages = h('input', { type: 'text', value: s.pagesText, disabled: busy(s), 'aria-label': 'Pages, separated by commas', on: { input: () => quiet({ type: 'PAGES', text: pages.value }) } }); pages.value = s.pagesText;
    const dir = h('input', { type: 'text', value: s.direction, disabled: busy(s), 'aria-label': 'Visual direction', on: { input: () => quiet({ type: 'DIRECTION', text: dir.value }) } }); dir.value = s.direction;
    return [
      h('p', { class: 'site-lead' }, 'Optional choices can refine the proposal. Select an option, type your own answer, or skip questions and use the proposal.'),
      qs.map(q => h('fieldset', { class: 'site-q' }, h('legend', {}, q.question),
        h('div', { class: 'site-opts', role: 'radiogroup', 'aria-label': q.question }, (q.options || []).map(o =>
          h('button', { class: 'chip' + (s.answers[q.id] === o ? ' on' : ''), disabled: busy(s), role: 'radio', 'aria-checked': String(s.answers[q.id] === o), on: { click: () => dispatch({ type: 'ANSWER', id: q.id, value: o }) } }, o))),
        (() => { const answer = h('input', { type: 'text', value: s.answers[q.id] || '', disabled: busy(s), placeholder: 'Type a custom answer (optional)', 'aria-label': 'Custom answer for ' + q.question, on: { input: () => quiet({ type: 'ANSWER', id: q.id, value: answer.value }) } }); answer.value = s.answers[q.id] || ''; return answer; })())),
      field('Pages', pages), field('Visual direction', dir), progress(s),
      h('div', { class: 'frow' },
        btn('pri', 'Use proposal & build website', () => { quiet({ type: 'PAGES', text: pages.value }); quiet({ type: 'DIRECTION', text: dir.value }); doGenerate(); }, { disabled: busy(s) }),
        btn('ghost', 'Skip questions / use proposal', () => { quiet({ type: 'PAGES', text: pages.value }); quiet({ type: 'DIRECTION', text: dir.value }); doGenerate(undefined, true); }, { disabled: busy(s) }))
    ];
  }
  function projectView(s) {
    const p = s.project; if (!p) return [];
    const tab = (id, label) => h('button', { role: 'tab', id: 'site-tab-' + id, 'aria-selected': String(s.tab === id), 'aria-controls': 'site-panel', class: 'site-tab' + (s.tab === id ? ' on' : ''),
      on: { click: () => dispatch({ type: 'TAB', tab: id }) } }, label);
    let panel;
    if (s.tab === 'chat') {
      const ta = h('textarea', { rows: '3', placeholder: 'e.g. Make the header smaller, or add a projects page', maxlength: '2000', 'aria-label': 'Describe a change', on: { input: () => quiet({ type: 'INSTRUCTION', text: ta.value }) } });
      ta.value = s.instruction;
      panel = [h('div', { class: 'site-log', 'aria-live': 'polite' }, s.log.map(m => h('div', { class: 'site-bub ' + m.who }, m.text))),
        field('Ask for a change', ta), progress(s),
        h('div', { class: 'frow' }, btn('pri', 'Apply change', () => { quiet({ type: 'INSTRUCTION', text: ta.value }); doRevise(); }, { disabled: busy(s) || dirty(s) }),
          btn('ghost', 'Rebuild from brief', () => confirmSheet({ title: 'Replace the current site?', text: 'A new site is generated from the original brief. Your current version is kept as an earlier version.', label: 'Rebuild', onYes: () => { quiet({ type: 'BRIEF', text: p.brief || ST.brief }); doGenerate(p.id); } }), { disabled: busy(s) })),
        dirty(s) ? h('small', { class: 'site-hint' }, 'Save or discard your file edit first.') : null];
    } else if (s.tab === 'files') {
      if (s.edit) {
        const ta = h('textarea', { class: 'site-code', rows: '16', spellcheck: 'false', 'aria-label': 'Edit ' + s.edit.path, on: { input: () => quiet({ type: 'EDIT_CHANGE', text: ta.value }) } });
        ta.value = s.edit.text;
        panel = [h('div', { class: 'site-fh' }, h('b', {}, s.edit.path), dirty(s) ? h('span', { class: 'chip' }, 'Unsaved') : null), ta,
          h('div', { class: 'frow' }, btn('pri', 'Save', saveFile, { disabled: !dirty(s) }), btn('ghost', 'Close file', () => { if (dirty(s)) confirmSheet({ title: 'Discard your edit?', text: 'Your unsaved changes to this file will be lost.', label: 'Discard', danger: true, onYes: () => dispatch({ type: 'EDIT_CLOSE' }) }); else dispatch({ type: 'EDIT_CLOSE' }); }))];
      } else {
        panel = [h('div', { class: 'grp', role: 'list', 'aria-label': 'Project files' }, (p.files || []).map(f =>
          h('button', { class: 'item', role: 'listitem', on: { click: () => openFile(f.path) } }, icon('file'), h('span', { class: 't' }, h('b', {}, f.path), h('small', {}, f.bytes + ' bytes')))))];
      }
    } else {
      const warn = (p.warnings || []);
      panel = [h('p', { class: 'site-lead' }, 'The preview opens in a separate, sandboxed screen: no network, no access to this app or your keys.'),
        warn.length ? h('p', { class: 'site-hint' }, 'These files point at the internet and will not load in the preview: ' + warn.join(', ')) : null,
        btn('pri', 'Open preview', preview, { disabled: busy(s) })];
    }
    return [h('div', { class: 'site-head' }, h('b', {}, p.title), chips(p), h('small', {}, 'Version ' + p.current)),
      h('div', { class: 'site-tabs', role: 'tablist', 'aria-label': 'Builder sections' }, tab('chat', 'Chat'), tab('files', 'Files'), tab('preview', 'Preview')),
      h('div', { id: 'site-panel', role: 'tabpanel', 'aria-labelledby': 'site-tab-' + s.tab, class: 'site-panel' }, panel),
      h('div', { class: 'site-foot' }, h('div', { class: 'frow' }, btn('', 'Export ZIP', exportZip, { disabled: busy(s) || dirty(s), aria: 'Export the project as a ZIP file' }),
        btn('ghost site-delete', 'Delete project', () => deleteProject(p), { disabled: busy(s) || dirty(s), aria: 'Delete this website project' })),
        h('small', {}, 'Export saves a ZIP to your Downloads. It does not upload or host anything.'))];
  }

  function paint() {
    if (!root) return;
    const s = ST;
    const body = s.screen === 'home' ? home(s) : s.screen === 'brief' ? brief(s) : s.screen === 'plan' ? plan(s) : projectView(s);
    const keepScroll = root.parentNode ? root.parentNode.scrollTop : 0;
    root.textContent = '';
    root.append(...banners(s), ...body.flat().filter(Boolean));
    if (root.parentNode) root.parentNode.scrollTop = keepScroll;
  }

  /* Called by the app shell for header Back and Android Back. true = handled here. */
  function askLeave(kind) {
    confirmSheet({ title: 'Leave without saving?', danger: true, label: kind === 'busy' ? 'Stop and leave' : 'Discard',
      text: kind === 'busy' ? 'The model is still working. Leaving stops it; your project stays as it was.' : 'Your unsaved file edit will be lost.',
      onYes: () => { if (aborter) aborter.abort(); dispatch({ type: 'LEAVE_CONFIRM' }); } });
  }
  function back() {
    if (ST.screen === 'home' && !busy(ST) && !dirty(ST)) return false;
    const next = reduce(ST, { type: 'BACK' });
    if (next.confirmLeave) { askLeave(next.confirmLeave); return true; }   // nothing changes until the user confirms
    ST = next; paint(); return true;
  }

  function view(st) {
    root = h('div', { class: 'site' });
    st.append(root);
    paint();
    refreshList();
  }
  const open = () => App.show('site');
  /* flows + _set are exposed so tests/site.test.cjs can drive the real async code with a fake Backend and no DOM */
  const flows = { plan: doPlan, generate: doGenerate, revise: doRevise, preview, exportZip, deleteProject, openFile, saveFile, openProject };
  return { initial, reduce, stateChips, dirty, busy, view, back, open, MODEL_OPS, flows, _set(x) { ST = x; }, get state() { return ST; } };
})();
if (typeof module !== 'undefined') module.exports = { Site };
