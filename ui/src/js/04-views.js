'use strict';
/* 04-views.js : App shell (navigation, drawer, theme) + Today, Tasks, Memory, Philosophy, Settings */

const ABILITIES = [
  { id: 'research', ic: 'globe', name: 'Research & verify', desc: 'Kai sources dekhkar har claim check karta hai.', try: 'Research whether intermittent fasting really improves focus' },
  { id: 'debate', ic: 'chat', name: 'Debate', desc: 'Dono paksh, phir faisla.', try: 'Debate: should I learn Rust or Go first?' },
  { id: 'patterns', ic: 'search2', name: 'Patterns & connections', desc: 'Notes, chats aur memory mein pattern dhoondta hai.', try: 'What patterns do you see in my last week of notes?' },
  { id: 'memory', ic: 'brain', name: 'Memory', desc: 'Batayi baatein yaad rakhta hai.', try: 'Remember that I prefer short answers in Hinglish' },
  { id: 'tasks', ic: 'tasks', name: 'Local productivity', desc: 'Tasks (time ke saath reminder), Alarms, Notes aur Work.', try: 'task add karo kal 11 baje bank jana' },
  { id: 'proactive', ic: 'bell', name: 'Proactive briefings', desc: 'Subah ki briefing aur due-task alerts.', try: 'Brief me on today' },
  { id: 'selfeng', ic: 'code', name: 'Architecture (read-only)', desc: 'Apna architecture samjhata hai; code nahi badalta.', try: 'Tumhara architecture kaise kaam karta hai?' }
];
const isOn = () => true;  // Abilities page removed (v1.0.71): every ability stays on
const enabledAbilities = () => ABILITIES.filter(a => isOn(a.id)).map(a => a.id);

const App = (() => {
  let view = 'chat'; const root = () => $('#phone');
  const NAV = [['chat', 'chat', 'Chat'], ['today', 'sun', 'Today'], ['goals', 'target', 'Goals'], ['tasks', 'tasks', 'Tasks'], ['work', 'book', 'Work'], ['alarms', 'cal', 'Alarms & timers'], ['notes', 'file', 'Notes'], ['library', 'brain', 'Memory'], ['philosophy', 'sparkle', 'Philosophy'], ['news', 'globe', 'News'], ...(Site.isEnabled() ? [['site', 'globe', 'Website']] : [])];
  const TITLES = { today: 'Today', goals: 'Goals', usage: 'API usage', news: 'News', site: 'Website', tasks: 'Tasks', work: 'Work', alarms: 'Alarms & timers', notes: 'Notes', library: 'Memory', philosophy: 'Philosophy', settings: 'Settings' };
  const BUILD = {};
  let q = '';

  let themeSeen = '', themeTimer = 0;
  function applyTheme() {
    const r = document.documentElement; const t = S.settings.theme;
    const key = t + '|' + S.settings.font;
    if (themeSeen && themeSeen !== key) {   /* a grade change cross-fades instead of flashing */
      r.classList.add('theme-anim'); clearTimeout(themeTimer);
      themeTimer = setTimeout(() => r.classList.remove('theme-anim'), 450);
    }
    themeSeen = key;
    if (t === 'light' || t === 'dark') r.setAttribute('data-theme', t); else r.removeAttribute('data-theme');
    r.setAttribute('data-font', S.settings.font);
  }
  /* The glide-in plays once per navigation; redraws of an open screen (a toggle, a refresh) never replay it. */
  let navTimer = 0;
  function navIn(el) {
    if (!el) return;
    $$('.view.nav-in').forEach(v => v.classList.remove('nav-in'));
    void el.offsetWidth; el.classList.add('nav-in');
    clearTimeout(navTimer); navTimer = setTimeout(() => el.classList.remove('nav-in'), 700);
  }
  function show(name) {
    if (name === 'site' && !Site.isEnabled()) return;
    const prev = view;
    if (prev === 'site' && name !== 'site') Site.suspend();
    view = name;
    if (prev !== name) document.documentElement.setAttribute('data-nav', name === 'chat' ? 'back' : 'fwd');
    $$('.view').forEach(v => v.classList.toggle('on', v.id === 'v-' + name));
    if (prev !== name) navIn($('#v-' + name));
    if (name === 'settings' && BackgroundVoice.active()) BackgroundVoice.stop('Settings opened. Restart background voice after changes.');
    drawer(false); if (name !== 'chat') build(name); else Chat.renderThread();
    drawerList();
    if (prev !== name) Bus.emit('view:changed', { view: name, previous: prev });
  }
  /* keep: a redraw of the screen already open keeps its scroll position (no jump to the top and back) */
  function build(name, keep = false) {
    const el = $('#v-' + name);
    const prior = keep ? (($('#v-' + name + ' .scroll') || {}).scrollTop || 0) : 0;
    el.textContent = '';
    const body = h('div', { class: 'scroll pad' }, h('div', { class: 'stack' }));
    const stack = body.firstChild;
    el.append(h('header', { class: 'hdr pad' }, ibtn('back', 'Back to chat', () => { if (name === 'site' && Site.back()) return; show('chat'); }), h('h1', {}, TITLES[name]), name === 'settings' ? h('span') : ibtn('sliders', 'Settings', () => show('settings'))), body);
    BUILD[name](stack, () => build(name, true));
    if (prior) body.scrollTop = prior;
  }
  function drawer(open) {
    root().classList.toggle('open', open);
    if (open) { drawerList(); } else q = '';
  }
  function buildDrawer() {
    const d = $('#drawer'); d.textContent = '';
    const top = h('div', { class: 'd-top pad' });
    const searching = () => top.classList.contains('s');
    const draw = () => {
      top.textContent = '';
      if (searching()) {
        const inp = h('input', { type: 'text', placeholder: 'Search chats', 'aria-label': 'Search chats', value: q, on: { input: () => { q = inp.value; drawerList(); } } });
        top.append(inp, ibtn('x', 'Close search', () => { top.classList.remove('s'); q = ''; draw(); drawerList(); })); setTimeout(() => inp.focus(), 30);
      } else top.append(h('span', { class: 'wm' }, 'ADARSH'), ibtn('search', 'Search chats', () => { top.classList.add('s'); draw(); }), ibtn('x', 'Close menu', () => drawer(false)));
    };
    draw();
    const nav = h('nav', { class: 'd-nav pad' }, NAV.map(([id, ic, t]) => h('button', { 'data-nav': id, on: { click: () => show(id) } }, icon(ic), t,
      id === 'tasks' ? h('span', { class: 'badge', id: 'bg-tasks' }) : null)));
    d.append(top, nav, h('div', { class: 'rule pad' }), h('div', { class: 'd-list pad', id: 'd-list' }),
      h('div', { class: 'd-foot pad' },
        h('button', { class: 'acct', 'aria-label': 'Settings', on: { click: () => show('settings') } }, h('span', { class: 'avatar' }, (S.settings.name || 'A')[0].toUpperCase()),
          h('span', { class: 'an' }, h('b', {}, S.settings.name || 'Adarsh'), h('small', {}, 'Settings'))),
        h('button', { class: 'fab', on: { click: () => { Chat.newChat(); show('chat'); Chat.renderThread(); } } }, icon('plus', 's'), 'New chat')));
    const sc = $('#scrim'); if (sc) sc.onclick = () => drawer(false);
  }
  const bucket = (ts) => {
    const t0 = new Date(); t0.setHours(0, 0, 0, 0); const day = 864e5, t = t0.getTime();
    return ts >= t ? 'Today' : ts >= t - day ? 'Yesterday' : ts >= t - 7 * day ? 'Previous 7 days' : 'Earlier';
  };
  function drawerList() {
    const list = $('#d-list'); if (!list) return; list.textContent = '';
    $$('#drawer [data-nav]').forEach(b => b.setAttribute('aria-current', String(b.dataset.nav === view)));
    const openT = S.tasks.filter(t => !t.done).length, liveM = S.missions.filter(m => m.status === 'running').length;
    const bt = $('#bg-tasks'), bm = $('#bg-ms'); if (bt) bt.textContent = openT || ''; if (bm) bm.textContent = liveM || '';
    const cs = S.chats.filter(c => c.msgs.length && (!q || c.title.toLowerCase().includes(q.toLowerCase()))).sort((x, y) => (y.ts || 0) - (x.ts || 0));
    if (!cs.length) { list.append(h('div', { class: 'd-empty' }, q ? 'No chats match.' : 'No chats yet. Start one with New chat.')); return; }
    let lastGroup = '';
    cs.forEach(c => {
      const g = bucket(c.ts || 0);
      if (g !== lastGroup) { list.append(h('div', { class: 'd-group' }, g)); lastGroup = g; }
      list.append(h('div', { class: 'rc', role: 'button', tabindex: '0', 'aria-current': String(c.id === S.cur && view === 'chat'), on: { click: () => Chat.open(c.id), keydown: (e) => { if (e.key === 'Enter') Chat.open(c.id); } } },
        h('span', {}, c.title), h('button', { class: 'del', 'aria-label': 'Delete chat', on: { click: (e) => { e.stopPropagation(); Chat.remove(c.id); } } }, icon('trash', 's'))));
    });
  }
  /* run something in chat from anywhere */
  const ask = (text) => { show('chat'); Chat.submit(text); };
  const draft = (text) => { show('chat'); Chat.setDraft(text); };
  Bus.on('chats:changed', drawerList); Bus.on('missions:changed', drawerList);
  Bus.on('reply', () => drawerList());

  /* ================= Today ================= */
  BUILD.today = (st) => {
    const now = new Date();
    st.append(h('div', { class: 'today-hero' }, h('h2', {}, greeting() + ', ' + (S.settings.name || 'Adarsh')), h('p', {}, now.toLocaleDateString([], { weekday: 'long', day: 'numeric', month: 'long' }))));
    const Q = (ic, t, fn) => h('button', { class: 'qbtn', on: { click: fn } }, icon(ic), h('b', {}, t));
    st.append(h('div', { class: 'qgrid' },
      Q('sun', 'Brief me', () => ask('Brief me on today')), Q('cal', 'Plan my day', () => ask('Plan my day around my open tasks')),
      Q('globe', 'Research', () => draft('Research ')), Q('book', 'Work', () => show('work'))));
    const open = S.tasks.filter(t => !t.done).sort((a, b) => (a.due || 9e15) - (b.due || 9e15)).slice(0, 4);
    st.append(h('div', { class: 'sech' }, 'Due soon', h('button', { on: { click: () => show('tasks') } }, 'See all')));
    st.append(open.length ? h('div', { class: 'grp' }, open.map(t => { const f = fmtDue(t.due); return h('button', { class: 'item', on: { click: () => show('tasks') } }, icon('tasks'), h('span', { class: 't' }, h('b', { style: 'font-weight:500' }, t.title), f.t ? h('small', {}, f.t) : null)); }))
      : h('div', { class: 'item' }, h('span', { class: 't', style: 'color:var(--muted)' }, 'Kuch due nahi')));
    const pins = S.memories.filter(m => m.pin).slice(0, 3);
    if (pins.length) { st.append(h('div', { class: 'sech' }, 'Pinned memory')); st.append(h('div', { class: 'grp' }, pins.map(m => h('div', { class: 'item' }, icon('pin'), h('span', { class: 't' }, m.text))))); }
    const sugg = (Backend.suggestions && !Backend.isDemo()) ? Backend.suggestions() : [];
    if (sugg.length) {
      st.append(h('div', { class: 'sech' }, 'Suggested'));
      st.append(h('div', { class: 'grp' }, sugg.map(s => h('button', { class: 'item sug', on: { click: () => ask(s.prompt) } }, icon(s.ic || 'bolt'), h('span', { class: 't' }, h('b', { style: 'font-weight:500' }, s.title), h('small', {}, s.sub)), icon('chev', 'chev')))));
    }
  };

  /* ================= Tasks ================= */
  ['tasks', 'work', 'alarms', 'notes'].forEach(k => { BUILD[k] = ProductivityViews[k]; });
  Bus.on('records:changed', () => { drawerList(); if (['tasks', 'work', 'alarms', 'notes', 'today', 'library'].includes(view)) build(view, true); });
  /* ================= Mission, retained local usage history, and news views ================= */
  BUILD.goals = (st, redraw) => Mission.view(st, redraw);
  BUILD.usage = (st, redraw) => Usage.view(st, redraw);
  BUILD.news = (st, redraw) => News.view(st, redraw);
  BUILD.site = (st) => Site.view(st);
  Bus.on('mission:changed', () => {
    if (view === 'today') build('today', true);
    if (view !== 'goals') return;
    build('goals', true);
  });

  Bus.on('missions:changed', () => { if (view === 'tasks') build('tasks', true); });

  /* ================= Memory ================= */
  BUILD.library = (st, redraw) => {
    const inp = h('input', { type: 'text', placeholder: 'Add something to remember', 'aria-label': 'New memory' });
    const add = () => { const t = inp.value.trim(); if (!t) return; S.memories.unshift({ id: uid('mem'), text: t, pin: false, ts: Date.now() }); save(); redraw(); };
    inp.addEventListener('keydown', e => { if (e.key === 'Enter') add(); });
    st.append(h('div', { class: 'addbar', style: 'padding:0' }, inp, h('button', { class: 'go', on: { click: add } }, 'Save')));
    if (!S.memories.length) st.append(h('div', { class: 'empty' }, icon('brain'), h('div', {}, 'Khaali')));
    const sorted = [...S.memories].sort((a, b) => (b.pin ? 1 : 0) - (a.pin ? 1 : 0));
    sorted.forEach((m, i) => st.append(h('div', { class: 'mem' }, h('span', { class: 'id' }, '#' + (S.memories.length - S.memories.indexOf(m))), h('p', {}, m.text),
      h('button', { 'aria-label': m.pin ? 'Unpin' : 'Pin', 'aria-pressed': String(!!m.pin), on: { click: () => { m.pin = !m.pin; save(); redraw(); } } }, icon('pin', 's')),
      h('button', { 'aria-label': 'Delete memory', on: { click: () => { const k = S.memories.indexOf(m); S.memories.splice(k, 1); save(); redraw(); toast('Memory deleted', { action: () => { S.memories.splice(k, 0, m); save(); if (view === 'library') redraw(); } }); } } }, icon('trash', 's')))));
  };

  /* ================= Philosophy =================
     The user's own principles. Saved only on this phone; sent with every answer request (all modes, live voice and
     background voice) so the model follows it. Never edited by the AI. */
  const PHILOSOPHY_MAX = 3000;
  BUILD.philosophy = (st) => {
    const ta = h('textarea', { rows: '12', maxlength: String(PHILOSOPHY_MAX), 'aria-label': 'Meri philosophy', placeholder: 'Usool, soch, priorities…',
      style: 'width:100%;min-height:260px;padding:14px;border-radius:14px;background:var(--card);color:var(--fg);border:0;font:inherit;line-height:1.5;resize:vertical' });
    ta.value = S.philosophy || '';
    const count = h('small', { class: 'muted' });
    const paint = () => { count.textContent = ta.value.length + ' / ' + PHILOSOPHY_MAX; };
    ta.addEventListener('input', paint); paint();
    const saveIt = () => { S.philosophy = ta.value.trim().slice(0, PHILOSOPHY_MAX); save(); toast(S.philosophy ? 'Philosophy save ho gayi' : 'Philosophy khaali hai'); };
    st.append(ta,
      h('div', { style: 'display:flex;justify-content:space-between;align-items:center;gap:12px' }, count, h('button', { class: 'btn pri', on: { click: saveIt } }, 'Save')));
  };

  /* ================= Settings ================= */
  const swItem = (ic, title, sub, get, set) => h('button', { class: 'item', role: 'switch', 'aria-checked': String(!!get()), on: { click: (e) => { set(!get()); save(); e.currentTarget.setAttribute('aria-checked', String(!!get())); } } },
    icon(ic), h('span', { class: 't' }, title, sub ? h('small', {}, sub) : null), h('span', { class: 'sw' }));
  const navItem = (ic, title, sub, fn) => h('button', { class: 'item', 'aria-label': title, on: { click: fn } }, icon(ic), h('span', { class: 't' }, title, sub ? h('small', {}, sub) : null), icon('chev', 'chev'));

  /* ================= Android Phone control =================
     This is intentionally a small module-local state machine. A closed sheet must not abort an
     Android overlay, while opening it again must show the last known result without starting a
     timer or silently re-requesting consent. */
  const PHONE_EDITORS = Object.freeze([
    { id: 'capcut', name: 'CapCut' },
    { id: 'alight_motion', name: 'Alight Motion' }
  ]);
  const PHONE = { models: [], editor: 'capcut', model: '', provider: '', controller: null, running: false, starting: false, nativeActive: false, session: null, result: null, task: '', generation: 0, startPromise: null };
  const phoneBridge = () => window.ADARSH_BACKEND && typeof window.ADARSH_BACKEND.phoneControlStatus === 'function' ? window.ADARSH_BACKEND : null;
  const phoneSupported = () => !!(phoneBridge() && window.AdarshNative && typeof window.AdarshNative.phoneControlStatus === 'function');
  const phoneStatus = () => { try { return phoneBridge() ? (phoneBridge().phoneControlStatus() || {}) : { supported: false }; } catch (e) { return { supported: false, error: 'Phone control is unavailable.' }; } };
  const phoneSummary = () => {
    if (!phoneSupported()) return 'Android app only';
    const s = phoneStatus();
    if (s.active) return s.connected === false ? 'Running · reconnecting' : 'Running';
    if (s.connected === false) return 'Service needs enabling';
    return 'Set editor, consent and run';
  };
  const phoneSafeResult = (raw) => {
    const r = raw && typeof raw === 'object' ? raw : {};
    const out = {};
    ['ok', 'active', 'connected', 'editor', 'model', 'main_model', 'provider', 'status', 'message', 'text', 'error', 'steps', 'max_steps'].forEach(k => {
      if (r[k] === undefined || r[k] === null || typeof r[k] === 'object') return;
      out[k] = typeof r[k] === 'string' ? String(r[k]).slice(0, 1600) : r[k];
    });
    return out;
  };
  const phoneResultText = (raw) => {
    const r = phoneSafeResult(raw);
    return r.text || r.message || r.status || (r.ok === false ? r.error || 'Phone task failed.' : r.ok === true ? 'Task finished.' : 'No result yet.');
  };
  function phoneControlSheet() {
    if (!phoneSupported()) {
      sheet({ title: 'Phone control', build(b) { b.append(h('p', { class: 'muted', role: 'status' }, 'Phone control is available in the Android app on a newer APK. Browser aur purane APK mein yeh feature disabled hai.')); } });
      return;
    }
    const native = phoneBridge();
    sheet({ title: 'Phone control', tall: true, build(b) {
      const status = h('p', { class: 'muted', role: 'status' });
      const service = h('p', { class: 'muted' });
      const task = h('textarea', { rows: '4', maxlength: '2000', 'aria-label': 'Phone task', placeholder: 'CapCut mein video trim karke export karo…', style: 'width:100%;min-height:120px;padding:14px;border-radius:14px;background:var(--card);color:var(--fg);border:0;font:inherit;line-height:1.45;resize:vertical' });
      task.value = PHONE.task || '';
      task.addEventListener('input', () => { PHONE.task = task.value; });
      const editor = h('select', { 'aria-label': 'Phone editor', style: 'width:100%;padding:12px;border-radius:14px;background:var(--card);color:var(--fg);border:0;font:inherit', on: { change: () => { PHONE.editor = editor.value; } } },
        PHONE_EDITORS.map(x => h('option', { value: x.id }, x.name)));
      editor.value = PHONE.editor;
      const model = h('select', { 'aria-label': 'Phone control model', disabled: true, style: 'width:100%;padding:12px;border-radius:14px;background:var(--card);color:var(--fg);border:0;font:inherit' },
        h('option', { value: '' }, 'Loading registered models…'));
      const modelMeta = h('p', { class: 'muted', role: 'status' }, S.settings.mainModelName || S.settings.mainModel ? 'Current saved model: ' + String(S.settings.mainModelName || '') + ' · alias: ' + String(S.settings.mainModel || '') : 'Choose an available registered model.');
      const share = h('input', { type: 'checkbox', 'aria-label': 'Allow editor screen sharing', checked: false });
      const screenshots = h('input', { type: 'checkbox', 'aria-label': 'Allow optional screenshots', checked: false });
      const run = h('button', { class: 'btn pri', style: 'flex:1', on: { click: runTask } }, 'Run task');
      const stop = h('button', { class: 'btn danger', style: 'flex:1', hidden: true, on: { click: stopTask } }, 'Stop');
      const refresh = h('button', { class: 'btn ghost', on: { click: refreshState } }, 'Refresh service status');
      const openSettings = h('button', { class: 'btn ghost', hidden: true, on: { click: () => openPhoneSettings() } }, 'Open Android settings');
      const result = h('div', { class: 'grp', hidden: true, 'aria-live': 'polite' });
      const copyResult = h('button', { class: 'btn ghost', hidden: true, on: { click: async () => { const ok = await copyText(JSON.stringify(phoneSafeResult(PHONE.result), null, 2)); toast(ok ? 'Safe result copied' : 'Copy not available here'); } } }, 'Copy safe result JSON');
      const fields = h('div', { class: 'grp' },
        h('div', { class: 'fld' }, h('label', { class: 'l', for: 'phone-task' }, 'Task'), task),
        h('div', { class: 'fld' }, h('label', { class: 'l' }, 'Editor'), editor),
        h('div', { class: 'fld' }, h('label', { class: 'l' }, 'Model'), model, modelMeta));
      task.id = 'phone-task';
      const consent = h('div', { class: 'grp' },
        h('label', { class: 'item', style: 'cursor:pointer' }, share, h('span', { class: 't' }, 'Share selected editor screen', h('small', {}, 'Required for this task · unchecked by default'))),
        h('label', { class: 'item', style: 'cursor:pointer' }, screenshots, h('span', { class: 't' }, 'Allow optional screenshots', h('small', {}, 'Unchecked by default · no upload when inactive'))));
      const disclosure = h('p', { class: 'muted' }, 'Editor ki screen selected API provider ko jayegi. Password/keys redact hote hain; unlabeled controls ki checking limited hai.');

      function setControls(busy) {
        const locked = busy || PHONE.running || PHONE.starting || PHONE.nativeActive;
        [task, editor, model, share, screenshots, run, refresh, openSettings].forEach(x => { if (x) x.disabled = locked; });
        stop.hidden = !locked;
        run.hidden = locked;
      }
      function paintResult(raw) {
        if (raw === undefined) return;
        PHONE.result = raw;
        result.hidden = false; result.textContent = '';
        result.append(h('strong', {}, 'Latest result'), h('p', {}, phoneResultText(raw)), copyResult);
        copyResult.hidden = false;
      }
      function syncNativeSession(s) {
        if (s.active !== true) {
          if (!PHONE.running && !PHONE.starting) PHONE.session = null;
          return;
        }
        const source = s.session && typeof s.session === 'object' ? s.session : s;
        const nativeEditor = source.editor == null ? '' : String(source.editor);
        const nativeModel = source.model == null ? '' : String(source.model);
        const nativeProvider = source.provider == null ? '' : String(source.provider);
        if (PHONE_EDITORS.some(x => x.id === nativeEditor)) { PHONE.editor = nativeEditor; editor.value = nativeEditor; }
        if (nativeModel) PHONE.model = nativeModel;
        if (nativeProvider) PHONE.provider = nativeProvider;
        if (PHONE.model) PHONE.session = { editor: PHONE.editor, model: PHONE.model, provider: PHONE.provider };
      }
      function paintState(s, cfg) {
        s = s || {};
        if (s.active !== undefined) PHONE.nativeActive = s.active === true;
        syncNativeSession(s);
        const active = s.active === true || PHONE.running;
        status.textContent = active ? (s.connected === false ? 'Phone control active · editor connection pending.' : 'Phone control active · task can continue while this sheet is closed.') : (s.error || (s.connected === false ? 'Android service needs enabling.' : 'Phone control ready.'));
        const connected = s.connected === true;
        service.textContent = connected ? 'Android Accessibility service connected.' : 'Android service is not connected. Enable it manually in Android Settings, then tap Refresh service status.';
        openSettings.hidden = connected || PHONE.running || PHONE.starting || PHONE.nativeActive;
        if (s.result) paintResult(s.result);
        setControls(PHONE.running);
      }
      function refreshState() {
        refresh.disabled = true;
        try { paintState(phoneStatus()); } finally { refresh.disabled = false; }
      }
      function openPhoneSettings() {
        try {
          const result = native.phoneControlSettings();
          status.textContent = result && result.code === 'settings_opened' ? 'Android Settings khul gaya. Enable karke yahan Refresh dabao.' : 'Android Settings kholkar Adarsh Phone control service manually enable karo, phir Refresh dabao.';
        } catch (e) {}
      }
      async function loadModels() {
        try {
          const r = await Backend.send({ main_models: { op: 'catalog' } }, { onProgress: () => {} });
          const rows = Array.isArray(r && r.models) ? r.models.filter(m => m && m.id != null) : [];
          PHONE.models = rows;
          model.textContent = '';
          model.append(h('option', { value: '' }, 'Choose a ready registered model…'));
          rows.forEach(m => model.append(h('option', { value: String(m.id), disabled: m.ready !== true }, String(m.name || m.id) + ' · ' + String(m.provider || 'Provider') + (m.ready === true ? '' : ' · unavailable'))));
          const selectedAlias = (PHONE.session && PHONE.session.model) || S.settings.mainModel || '';
          const selected = rows.find(m => m.ready === true && String(m.id) === String(selectedAlias));
          model.disabled = !rows.length || PHONE.running || PHONE.starting || PHONE.nativeActive;
          if (selected) { PHONE.model = String(selected.id); PHONE.provider = String(selected.provider || ''); model.value = PHONE.model; modelMeta.textContent = 'Selected registry alias: ' + PHONE.model + ' · provider: ' + PHONE.provider; }
          else { PHONE.model = ''; PHONE.provider = ''; modelMeta.textContent = rows.length ? 'Choose an available registered model; no fallback is selected automatically.' : 'Provider catalog unavailable.'; }
          model.addEventListener('change', () => { const m = PHONE.models.find(x => String(x.id) === String(model.value) && x.ready === true); PHONE.model = m ? String(m.id) : ''; PHONE.provider = m ? String(m.provider || '') : ''; modelMeta.textContent = m ? 'Selected registry alias: ' + PHONE.model + ' · provider: ' + PHONE.provider : 'Choose an available registered model.'; });
        } catch (e) { model.textContent = ''; model.append(h('option', { value: '' }, 'Provider catalog unavailable')); modelMeta.textContent = e && e.message ? e.message : 'Provider catalog unavailable.'; model.disabled = true; }
      }
      async function runTask() {
        if (PHONE.running || PHONE.starting || PHONE.nativeActive) return;
        const text = task.value.trim();
        const chosen = PHONE.models.find(m => m.ready === true && String(m.id) === String(model.value));
        if (!text) { status.textContent = 'Task likho pehle.'; task.focus(); return; }
        if (!chosen) { status.textContent = 'Ready registered model select karo; alias/provider verify nahi hua.'; return; }
        if (!share.checked) { status.textContent = 'Editor screen sharing checkbox explicitly select karo.'; return; }
        if (PHONE.session && (PHONE.session.editor !== editor.value || PHONE.session.model !== String(chosen.id) || PHONE.session.provider !== String(chosen.provider || ''))) {
          status.textContent = 'Existing native session is bound to another editor/model. Stop it before changing choices.'; return;
        }
        const generation = ++PHONE.generation;
        PHONE.running = true; PHONE.starting = true; setControls(true); status.textContent = 'Native confirmation khul raha hai…';
        let startPromise;
        let started;
        try {
          startPromise = native.phoneControlStart({ editor: editor.value, model: String(chosen.id), provider: String(chosen.provider || ''), share_screen: true, screenshots: screenshots.checked });
          PHONE.startPromise = startPromise;
          started = await startPromise;
        } catch (e) {
          if (generation === PHONE.generation) { PHONE.running = false; PHONE.starting = false; status.textContent = e && e.message ? e.message : 'Native confirmation unavailable.'; setControls(false); }
          return;
        } finally {
          if (PHONE.startPromise === startPromise) PHONE.startPromise = null;
          if (generation !== PHONE.generation && !PHONE.startPromise && PHONE.starting) { PHONE.running = false; PHONE.starting = false; refreshState(); }
        }
        if (generation !== PHONE.generation) {
          if (!PHONE.startPromise && PHONE.starting) { PHONE.running = false; PHONE.starting = false; refreshState(); }
          return;
        }
        if (!started || started.ok !== true || started.active !== true) { PHONE.running = false; PHONE.starting = false; status.textContent = (started && (started.error || started.message)) || 'Phone control was not started.'; setControls(false); return; }
        PHONE.starting = false;
        PHONE.session = { editor: editor.value, model: String(chosen.id), provider: String(chosen.provider || '') }; PHONE.nativeActive = true;
        const controller = new AbortController(); PHONE.controller = controller;
        setControls(true); status.textContent = 'Consented · running ' + editor.options[editor.selectedIndex].text + ' with ' + String(chosen.name || chosen.id) + ' · ' + String(chosen.provider || 'Provider');
        try {
          const reply = await Backend.send({ phone_control: { task: text, editor: editor.value, max_steps: 30 }, main_model: String(chosen.id) }, { signal: controller.signal, onProgress: p => { if (status.isConnected) status.textContent = String(p || 'Phone task running…'); } });
          if (generation !== PHONE.generation) return;
          paintResult(reply); status.textContent = phoneResultText(reply);
        } catch (e) {
          if (generation !== PHONE.generation) return;
          if (e && e.name === 'AbortError') status.textContent = 'Phone task stopped.';
          else status.textContent = e && e.message ? e.message : 'Phone task failed.';
          PHONE.result = { ok: false, error: status.textContent }; paintResult(PHONE.result);
        } finally {
          if (generation !== PHONE.generation) { if (PHONE.controller === controller) PHONE.controller = null; return; }
          PHONE.controller = null; PHONE.running = false; PHONE.starting = false;
          refreshState();
        }
      }
      function stopTask() {
        const wasStarting = PHONE.starting && !!PHONE.startPromise;
        ++PHONE.generation;
        if (PHONE.controller) { PHONE.controller.abort(); PHONE.controller = null; }
        try { const stopped = native.phoneControlStop(); if (stopped && stopped.result) paintResult(stopped.result); } catch (e) {}
        PHONE.running = false; PHONE.nativeActive = false; PHONE.session = null;
        if (wasStarting) { status.textContent = 'Phone control stopping…'; setControls(true); return; }
        PHONE.starting = false; status.textContent = 'Phone control stopped.'; setControls(false);
      }

      b.append(status, service, fields, disclosure, consent, h('div', { class: 'frow' }, run, stop), refresh, openSettings, result);
      paintState(phoneStatus());
      if (PHONE.result) paintResult(PHONE.result);
      loadModels();
    } });
  }
  function contentAccountsSheet() {
    sheet({ title: 'Content accounts', tall: true, build(b) {
      const status = h('p', { class: 'muted', role: 'status' }, Backend.isNative() ? 'Checking accounts…' : 'Android app only · accounts are not connected in browser previews.');
      const accounts = h('div', { class: 'stack' });
      const drafts = h('div', { class: 'stack' });
      let generation = 0;
      const loadAccounts = async () => {
        const current = ++generation;
        try {
          const result = await Backend.socialCall({ op: 'status' });
          if (!b.isConnected || current !== generation) return;
          accounts.textContent = '';
          if (!result || result.ok === false) { status.textContent = result?.error || 'Accounts unavailable.'; return; }
          status.textContent = 'Tokens stay in native encrypted storage. Publishing needs complete current KQE and exact user approval.';
          ['instagram', 'youtube'].forEach(platform => {
            const account = result.accounts?.[platform] || {};
            const name = platform === 'instagram' ? 'Instagram' : 'YouTube';
            const identity = account.identity || {};
            const row = h('div', { class: 'grp' }, h('div', { class: 'item' }, h('span', { class: 't' }, h('b', {}, name),
              h('small', {}, account.connected ? 'Verified · ' + String(identity.username || identity.title || identity.id || '') : String(account.status || 'disconnected') + ' · ' + String(account.reason || 'connect required')))));
            const connect = h('button', { class: 'btn', on: { click: async () => {
              connect.disabled = true;
              try { const r = await Backend.socialConnect(platform); status.textContent = r?.ok ? 'Account verified and connected.' : r?.error || 'Connection not completed.'; }
              catch (e) { status.textContent = e.message || 'Connection unavailable.'; }
              finally { connect.disabled = false; }
              if (b.isConnected) loadAccounts();
            } } }, account.connected ? 'Reconnect token' : 'Connect token');
            const view = h('button', { class: 'btn', disabled: !account.connected, on: { click: async () => {
              view.disabled = true;
              try {
                const r = await Backend.socialCall({ op: 'list', platform });
                if (b.isConnected) { drafts.textContent = ''; drafts.append(h('pre', { style: 'white-space:pre-wrap;overflow-wrap:anywhere' }, JSON.stringify(r, null, 2))); }
              } catch (e) { status.textContent = e.message || 'Content unavailable.'; }
              finally { view.disabled = !account.connected; }
            } } }, 'Read content');
            const disconnect = h('button', { class: 'btn', disabled: !account.connected, on: { click: async () => {
              try { const r = await Backend.socialDisconnect(platform); if (!r?.ok) status.textContent = r?.error || 'Disconnect failed.'; }
              catch (e) { status.textContent = e.message || 'Disconnect unavailable.'; }
              if (b.isConnected) loadAccounts();
            } } }, 'Disconnect locally');
            row.append(h('div', { class: 'seg' }, connect, view, disconnect)); accounts.append(row);
          });
        } catch (e) { if (b.isConnected) status.textContent = e.message || 'Account bridge unavailable.'; }
      };
      const pending = h('button', { class: 'btn', on: { click: async () => {
        pending.disabled = true;
        try {
          const r = await Backend.socialCall({ op: 'drafts' });
          if (!b.isConnected) return;
          drafts.textContent = '';
          if (r?.ok === false) { status.textContent = r.error || 'Drafts unavailable.'; return; }
          const rows = r?.drafts || [];
          if (!rows.length) drafts.append(h('p', { class: 'muted' }, 'No pending drafts. Ask a content agent to prepare a post in a managed KQE project.'));
          rows.forEach(item => drafts.append(h('div', { class: 'grp' }, h('div', { class: 'item' }, h('span', { class: 't' },
            h('b', {}, String(item.platform || '') + ' · ' + String(item.status || 'pending')),
            h('small', {}, String(item.payload?.title || item.payload?.caption || item.action_id || '')))),
            h('button', { class: 'btn', disabled: item.status !== 'PENDING_REVIEW', on: { click: async () => {
              try { const out = await Backend.socialReview(item.action_id); status.textContent = out?.ok ? 'Publication completed; see the platform result.' : out?.error || out?.status || 'Publication not approved.'; }
              catch (e) { status.textContent = e.message || 'Native review unavailable.'; }
            } } }, 'Review exact packet'))));
        } catch (e) { status.textContent = e.message || 'Drafts unavailable.'; }
        finally { pending.disabled = false; }
      } } }, 'Pending drafts');
      b.append(status, accounts, h('div', { class: 'seg' }, h('button', { class: 'btn', on: { click: loadAccounts } }, 'Refresh accounts'), pending), drafts);
      if (Backend.isNative()) loadAccounts();
    } });
  }

  BUILD.settings = (st, redraw) => {
    const label = (t) => h('div', { class: 'glabel' }, t);
    st.append(h('button', { class: 'prof', on: { click: nameSheet } }, h('span', { class: 'avatar' }, (S.settings.name || 'A')[0].toUpperCase()), h('span', { class: 't' }, h('b', {}, S.settings.name || 'Adarsh'), null), icon('chev', 'chev')));
    const seg = (opts, get, set) => h('div', { class: 'seg' }, opts.map(([v, l]) => h('button', { 'aria-pressed': String(get() === v), on: { click: () => { set(v); save(); redraw(); } } }, l)));
    st.append(label('Appearance'),
      h('div', { class: 'themes' }, [['light', 'Light', 'tl'], ['dark', 'Dark', 'td'], ['system', 'Auto', 'ts']].map(([v, l, c]) => h('button', { class: c, 'aria-pressed': String(S.settings.theme === v), on: { click: () => { S.settings.theme = v; save(); applyTheme(); redraw(); } } }, h('span', { class: 'tile' }, h('i')), l))),
      h('div', { class: 'glabel', style: 'padding:6px 2px 0' }, 'Reply font'), seg([['serif', 'Serif'], ['sans', 'Sans']], () => S.settings.font, v => { S.settings.font = v; applyTheme(); }));
    st.append(label('Assistant'), h('div', { class: 'grp' },
      navItem('sliders', 'Answer source', ({ auto: 'Auto', manual: 'Manual', hybrid: 'Hybrid' })[S.settings.source || 'auto'], () => Chat.sourceSheet()),
      navItem('edit', 'Reply style', replySummary(), replySheet),
      swItem('globe', 'Built-in web search', 'Chat aur Adarsh Live Google Search', () => S.settings.webSearch !== false, v => { S.settings.webSearch = v; toast(v ? 'Web search on' : 'Web search off'); }),
      swItem('search', 'Research sources', '', () => S.settings.research !== false, v => { S.settings.research = v; toast(v ? 'Sources on' : 'Sources off'); }),
      navItem('book', 'Lessons', '', () => Lessons.listSheet()),
      navItem('mic', 'Voice & language', (S.settings.voiceEngine === 'device' ? 'Phone' : (S.settings.voiceName || 'Orus')) + ' · ' + S.settings.lang, voiceSheet),
      phoneSupported() ? navItem('server', 'Phone control', phoneSummary(), phoneControlSheet) : null,
      swItem('mic', 'Hey Adarsh', wakeWordSummary(), () => WakeWord.status().enabled, v => {
        const state = WakeWord.setEnabled(v);
        toast(state.message || (v ? 'Hey Adarsh on' : 'Hey Adarsh off'));
        redraw();
      })));
    st.append(label('Qwen'), h('div', { class: 'grp' },
      navItem('shield', 'Qwen API keys', 'Optional · encrypted app-local', qwenKeySheet),
      navItem('server', 'Other models', 'Full registered provider list', otherModelsSheet),
      swItem('code', 'Automatic code review', 'Foreground idle · one chunk per app session', () => S.settings.autoCodeReview !== false, v => {
        S.settings.autoCodeReview = v; toast(v ? 'Automatic code review on' : 'Automatic code review off');
        if (!v) SourceReview.cancelAutomatic();
      }),
      navItem('search2', 'App source review', sourceReviewSummary(), sourceReviewSheet)));
    st.append(label('Content agents'), h('div', { class: 'grp' },
      navItem('globe', 'Instagram & YouTube accounts', 'Verified access · drafts · native approval', contentAccountsSheet)));
    /* permission dialogs and the native service report state later; keep the switch text current without a redraw */
    const wakeEl = [...st.querySelectorAll('[role=switch]')].find(n => /Hey Adarsh/.test(n.textContent));
    if (wakeEl) {
      const off = Bus.on('wake-word-status', ws => {
        if (!wakeEl.isConnected) { off(); return; }
        wakeEl.setAttribute('aria-checked', String(!!ws.enabled));
        const sm = wakeEl.querySelector('small'); if (sm) sm.textContent = wakeWordSummary(ws);
      });
    }
    st.append(label('Learning'), h('div', { class: 'grp' },
      navItem('sparkle', 'Standard style', Learn.styleName(), () => Learn.styleSheet(redraw)),
      swItem('ask', 'Check questions', '', () => S.settings.checks !== false, v => { S.settings.checks = v; toast(v ? 'Check questions on' : 'Check questions off · naye shabd phir bhi save honge'); }),
      navItem('book', 'Seekhe shabd', (S.vocab || []).length + ' shabd', () => Learn.vocabSheet())));
    st.append(label('Goals & briefing'), h('div', { class: 'grp' },
      navItem('target', 'Goals', ((n, m) => n + (n === 1 ? ' goal' : ' goals') + ' · ' + m + (m === 1 ? ' project' : ' projects'))(Mission.goals().length, Mission.projects().length), () => show('goals')),
      navItem('shield', 'Briefing privacy', S.settings.briefingConsent ? 'Allowed' : 'Not set', () => Briefing.privacySheet(() => redraw()))));
    st.append(label('News'), h('div', { class: 'grp' },
      navItem('globe', 'News dashboard', News.summary(), () => show('news'))));
    st.append(label('System'), h('div', { class: 'grp' },
      navItem('refresh', 'App updates', '', () => MobileUpdates.open())));
    st.append(label('Alerts'), h('div', { class: 'grp' },
      swItem('bell', 'Notifications', '', () => S.settings.notif, async (v) => {
        S.settings.notif = v;
        if (window.AdarshNative && AdarshNative.setNotify) {   // Android: the app posts the notification itself
          let r = ''; try { r = AdarshNative.setNotify(v); } catch (e) {}
          if (r === 'denied') { S.settings.notif = false; save(); toast('Permission blocked · phone Settings me allow karo'); redraw(); }
          else if (r === 'granted') toast('Notifications on');
        } else if (v && window.Notification && Notification.permission === 'default') { try { await Notification.requestPermission(); } catch (e) {} }
      }),
      swItem('kbd', 'Haptics', '', () => S.settings.haptics, v => { S.settings.haptics = v; if (v) vibe(30); })));
    st.append(label('Adarsh'), h('div', { class: 'grp' },
      navItem('shield', 'AI access', '', aiAccessSheet)));
    st.append(label('Security'), h('div', { class: 'grp' },
      navItem('lock', 'App lock (PIN)', S.lock ? 'On' : 'Off', () => Lock.manage(redraw)),
      S.lock ? swItem('shield', 'App chhupne par lock', '30 s', () => S.settings.lockOnHide, v => { S.settings.lockOnHide = v; }) : null,
      window.AdarshNative && window.ADARSH_BACKEND && window.ADARSH_BACKEND.controllerStatus
        ? navItem('server', 'ADARSH Control Center', controllerSummary(), controllerSheet) : null,
      navItem('server', 'Connection', Backend.isNative() ? 'On-device' : Backend.isDemo() ? 'Demo' : (S.conn.url || 'Server'), connSheet)));
    st.append(label('Data'), h('div', { class: 'grp' },
      navItem('download', 'Export data', '', exportSheet),
      navItem('upload', 'Import data', '', () => $('#f-import').click()),
      navItem('trash', 'Clear all chats', '', () => confirmSheet({ title: 'Saari chats clear karein?', text: 'Memory aur tasks rahenge.', label: 'Clear', danger: true, onYes: () => { S.chats = []; S.cur = null; save(); Chat.renderThread(); drawerList(); toast('Chats cleared'); } }))));
    /* which build is running: one mono line, nothing else */
    let build = '';
    try { if (window.AdarshNative && AdarshNative.appVersion) build = AdarshNative.appVersion(); } catch (e) {}
    if (build) st.append(h('div', { class: 'buildline' }, 'ADARSH v' + build));

  };
  function wakeWordSummary(s = WakeWord.status()) {
    const eng = s.engine === 'system' ? 'phone speech service' : 'on-device';
    if (s.state === 'unsupported' || s.supported === false) return s.message || 'Is phone par speech recognizer nahi mila';
    if (s.state === 'permission_required') return 'Mic permission chahiye · ' + (s.message || '');
    if (s.state === 'notification_required') return 'Notifications allow karo · standby notice ke liye';
    if (s.state === 'busy') return 'Pehle chal rahi voice/dictation band karo';
    if (s.state === 'error') return s.message || 'Wake word ruk gaya · dobara on karo';
    if (s.state === 'paused') return 'On · voice chal rahi hai, abhi ruka hua';
    if (s.state === 'triggered') return 'On · Hey Adarsh suna';
    if (s.active) return 'On · “Hey Adarsh” bolo · ' + eng;
    return s.enabled ? (s.message || 'On · shuru ho raha hai') : 'Off · on karke “Hey Adarsh” bolo';
  }
  function nameSheet() {
    sheet({ title: 'Your name', build(b, close) {
      const i = h('input', { type: 'text', value: S.settings.name || '', 'aria-label': 'Name' });
      b.append(i, h('button', { class: 'btn pri', on: { click: () => { S.settings.name = i.value.trim() || 'Adarsh'; save(); close(); buildDrawer(); drawerList(); build('settings'); } } }, 'Save'));
    } });
  }
  function aiAccessSheet() {
    sheet({ title: 'AI access', tall: true, build(b) {
      const rows = [
        ['localRead', 'Records read', 'Tasks, Work, Notes, Memory'],
        ['localEdit', 'Add / edit', 'Save, edit, complete'],
        ['personalOnline', 'Share context online', 'Har sawaal par'],
        ['oldChats', 'Old chats', 'Purani chats padhna'],
        ['currentChat', 'Current chat', 'Follow-up context'],
        ['architecture', 'Architecture', 'Read-only']
      ];
      b.append(h('div', { class: 'grp' }, rows.map(([key, title, sub]) => swItem('shield', title, sub, () => Productivity.access()[key], v => { S.settings.aiAccess = { ...Productivity.access(), [key]: v }; }))));
      b.append(h('p', { class: 'muted' }, 'AI edit kar sakta hai · delete, keys aur PIN kabhi nahi.'));
    } });
  }
  function controllerState() {
    try { return window.ADARSH_BACKEND.controllerStatus(); } catch (e) { return { linked: false, revision: 0 }; }
  }
  function controllerSummary() {
    const state = controllerState();
    return state.linked ? 'Paired · revision ' + (state.revision || 0) : 'Not paired';
  }
  function controllerSheet() {
    const native = window.ADARSH_BACKEND;
    sheet({ title: 'ADARSH Control Center', tall: true, build(b) {
      const status = h('p', { class: 'muted', role: 'status' });
      const code = h('input', { type: 'text', maxlength: '128', autocomplete: 'off', autocapitalize: 'off', spellcheck: 'false',
        placeholder: 'One-time pairing code', 'aria-label': 'One-time pairing code' });
      const pairButton = h('button', { class: 'btn pri', style: 'flex:1', on: { click: async () => {
        const value = code.value.trim();
        if (!value) { status.textContent = 'PWA se one-time pairing code paste karo.'; code.focus(); return; }
        code.value = ''; pairButton.disabled = true; status.textContent = 'Secure pairing chal rahi hai…';
        try {
          const result = await native.controllerPair(value);
          status.textContent = result && result.ok
            ? 'Phone pair hua · config revision ' + (result.revision || 0) + ' agle request se apply hoga.'
            : (result && result.error) || 'Pairing nahi hui.';
        } catch (e) { status.textContent = 'Pairing nahi hui. Code expiry check karke dobara try karo.'; }
        finally { pairButton.disabled = false; }
      } } }, 'Pair phone');
      const syncButton = h('button', { class: 'btn ghost', style: 'flex:1', on: { click: async () => {
        syncButton.disabled = true; status.textContent = 'Config aur prompt-free usage sync ho raha hai…';
        try {
          const result = await native.controllerSync();
          status.textContent = result && result.ok
            ? 'Sync hua · revision ' + (result.revision || 0) + ' · controls active requests ke baad apply honge.'
            : (result && result.error) || 'Sync fail hua; last-known-good config chalti rahegi.';
        } catch (e) { status.textContent = 'Sync fail hua; last-known-good config chalti rahegi.'; }
        finally { syncButton.disabled = false; }
      } } }, 'Sync now');
      const state = controllerState();
      status.textContent = state.linked
        ? 'Paired · revision ' + (state.revision || 0) + (state.config_cached ? ' · cached config ready' : '')
        : 'Not paired.';
      b.append(status, code, h('div', { class: 'frow' }, pairButton, syncButton));
    } });
  }
  function qwenKeyStatus() {
    try { return Backend.qwenKeyStatus ? Backend.qwenKeyStatus() : { ok: false, models: {} }; }
    catch (_) { return { ok: false, models: {} }; }
  }
  function qwenKeySheet() {
    sheet({ title: 'Qwen API keys', tall: true, build(b) {
      const note = h('p', { class: 'muted' }, 'Keys encrypted app-local hain. Raw key ya Bearer key accepted hai; key chat, export, localStorage ya AI prompts mein nahi jaati.');
      const state = h('p', { class: 'muted', role: 'status' }, 'Status check ho raha hai…');
      const rows = [];
      const paint = (outcome = '') => {
        const models = (qwenKeyStatus() || {}).models || {};
        state.textContent = (outcome ? outcome + ' ' : '') + 'Qwen 3.8 27B: ' + (models['own-qwen27'] ? 'key saved' : 'not configured') + ' · Qwen 3.6 35B: ' + (models['own-qwen35'] ? 'key saved' : 'not configured');
        rows.forEach(row => { row.input.value = ''; row.input.placeholder = models[row.model] ? 'Saved · enter a replacement key' : 'Paste API key (raw or Bearer …)'; row.clear.disabled = !models[row.model]; });
      };
      const add = (model, name) => {
        const input = h('input', { type: 'password', autocomplete: 'off', autocapitalize: 'off', spellcheck: 'false', maxlength: '4096', 'aria-label': name + ' API key' });
        const saveBtn = h('button', { class: 'btn pri', on: { click: async () => {
          const value = input.value;
          if (!value.trim()) { state.textContent = 'Key paste karo ya Clear dabao.'; input.focus(); return; }
          saveBtn.disabled = true; state.textContent = name + ' key save ho rahi hai…';
          let outcome = '';
          try { const r = await Backend.qwenKeySave(model, value); outcome = r && r.ok ? name + ' key saved securely.' : ((r && r.error) || 'Key save nahi hui.'); }
          catch (e) { outcome = 'Key save nahi hui.'; }
          finally { saveBtn.disabled = false; paint(outcome); }
        } } }, 'Save');
        const clear = h('button', { class: 'btn ghost', disabled: true, on: { click: async () => {
          clear.disabled = true; state.textContent = name + ' key clear ho rahi hai…';
          let outcome = '';
          try { const r = await Backend.qwenKeyClear(model); outcome = r && r.ok ? name + ' key cleared.' : ((r && r.error) || 'Key clear nahi hui.'); }
          catch (e) { outcome = 'Key clear nahi hui.'; }
          finally { paint(outcome); }
        } } }, 'Clear');
        const row = { model, input, clear };
        rows.push(row);
        b.append(h('div', { class: 'fld' }, h('label', { class: 'l' }, name), input, h('div', { class: 'frow' }, saveBtn, clear)));
      };
      b.append(note, state);
      add('own-qwen27', 'Qwen 3.8 27B'); add('own-qwen35', 'Qwen 3.6 35B');
      paint();
    } });
  }
  function otherModelsSheet() {
    sheet({ title: 'Other models', tall: true, build(b, close) {
      const status = h('p', { class: 'muted', role: 'status' }, 'Loading registered models…');
      const list = h('div', { class: 'grp' }); b.append(status, list);
      Backend.send({ main_models: { op: 'catalog' } }, { onProgress: () => {} }).then(result => {
        const models = Array.isArray(result && result.models) ? result.models : [];
        if (!models.length) { status.textContent = 'No registered models returned.'; return; }
        status.textContent = 'Legacy and additional registry choices remain available here.';
        models.forEach(m => {
          const selected = String(S.settings.mainModel || '') === String(m.id || '');
          list.append(h('button', { class: 'item', disabled: m.ready !== true, 'aria-pressed': String(selected), on: { click: () => {
            S.settings.mainModel = String(m.id || ''); S.settings.mainModelName = String(m.name || m.id || '');
            if (Modes.current().id !== 'standard') Modes.set('standard');
            save(); Bus.emit('main-model:changed', m); close(); toast('Model selected: ' + S.settings.mainModelName);
          } } }, icon('server'), h('span', { class: 't' }, h('b', {}, m.name || m.id), h('small', {}, (m.provider || 'Provider') + (m.ready === false ? ' · unavailable' : ''))), selected ? icon('check', 's') : null));
        });
      }).catch(e => { status.textContent = e && e.message ? e.message : 'Provider catalog unavailable.'; });
    } });
  }
  function sourceReviewSummary(r = SourceReview.cached()) {
    if (!r) return 'Not checked';
    if (r.ok === false) return r.error || 'Unavailable';
    const status = String(r.status || 'ready').replace(/_/g, ' ');
    return status + ' · ' + Number(r.reviewedChunks || r.reviewed || 0) + '/' + Number(r.totalChunks || r.total || 0) + ' chunks' +
      (r.snapshot ? ' · ' + String(r.snapshot).slice(0, 8) : '');
  }
  function sourceReviewSheet() {
    sheet({ title: 'App source review', tall: true, build(b) {
      const status = h('p', { class: 'muted', role: 'status' }, 'Status check ho raha hai…');
      const report = h('pre', { style: 'white-space:pre-wrap;overflow-wrap:anywhere;font:inherit;line-height:1.45;max-height:360px;overflow:auto' });
      const run = h('button', { class: 'btn pri', on: { click: async () => {
        run.disabled = true; status.textContent = 'Review running · dono Qwen models, bounded source snapshot…';
        const r = await SourceReview.run(true); render(r); run.disabled = false;
      } } }, 'Run review now');
      const render = (r) => {
        r = r || {};
        status.textContent = sourceReviewSummary(r) + (Number(r.failures || 0) ? ' · ' + Number(r.failures) + ' failed attempts' : '');
        const lines = ['Model proposals · untested. ' + (r.auditComplete === true ? 'Packaged source coverage complete; not a bug-free guarantee.' : 'Partial scan; not a complete audit.')];
        if (r.coverage && typeof r.coverage === 'object') lines.push('Coverage: ' + Object.entries(r.coverage).map(([k, v]) => k + '=' + String(v)).join(' · '));
        if (Array.isArray(r.findings)) r.findings.forEach((f, i) => lines.push('Finding ' + (i + 1) + ': ' + (typeof f === 'string' ? f : (f && (f.text || f.summary || f.title)) || JSON.stringify(f))));
        if (Array.isArray(r.reports)) r.reports.forEach((row, i) => lines.push('Proposal ' + (i + 1) + ': ' +
          (typeof row === 'string' ? row : row && row.file ?
            '[' + (row.severity || 'medium') + '] ' + row.file + ':' + row.line + ' · ' + row.model + '\nEvidence: ' + row.evidence + '\nProposal: ' + row.proposal :
            (row && (row.text || row.summary || row.report)) || JSON.stringify(row))));
        if (r.note) lines.push(String(r.note));
        if (r.error) lines.push(String(r.error));
        report.textContent = lines.join('\n\n') || 'No findings or reports yet. A partial scan is not marked complete.';
      };
      b.append(h('p', { class: 'muted' }, 'App code is sent to your Qwen servers; keys and private data excluded.'), status, report, run);
      SourceReview.status().then(render);
    } });
  }
  function architectureSheet() {
    sheet({ title: 'Architecture · read-only', tall: true, build(b) {
      const output = h('div', {}, h('p', {}, 'Reference padh raha hoon…')); b.append(output);
      Backend.send({ architecture: true, mode: Modes.current().id, access: Productivity.access() }, { onProgress: () => {} }).then(r => {
        output.replaceChildren(); const d = Array.isArray(r) ? r[0] : r;
        if (!d || !d.reference) { output.append(h('p', {}, (d && d.text) || 'Is backend mein reference available nahi hai.')); return; }
        output.append(h('p', {}, 'Read-only.'), h('p', { class: 'muted' }, 'Selected mode: ' + Modes.current().name));
        (d.reference.modules || []).forEach(m => output.append(h('div', { class: 'item' }, h('span', { class: 't' }, h('b', {}, m.path), h('small', {}, m.purpose)))));
        output.append(h('details', {}, h('summary', {}, 'Model plans / voice / boundaries'), h('pre', { style: 'white-space:pre-wrap;overflow-wrap:anywhere;font-size:12px' }, JSON.stringify(d.reference, null, 2))));
      }).catch(e => output.replaceChildren(h('p', {}, 'Reference nahi khula: ' + e.message)));
    } });
  }
  /* V6: offline neural voice pack (Hindi + English male, ~42 MB once). Only shown inside the Android app. */
  function offlineBlock() {
    const N = window.AdarshNative;
    if (!N || !N.neuralStatus) return null;
    const msg = h('p', { class: 'muted' }); const btn = h('button', { class: 'btn ghost', on: { click: () => { try { N.neuralInstall(); } catch (e) {} paint(); poll(); } } }, 'Download');
    const st = () => { try { return JSON.parse(N.neuralStatus()); } catch (e) { return {}; } };
    function paint() {
      const s = st();
      if (s.installing) { msg.textContent = 'Downloading · ' + (s.progress || 0) + '%'; btn.disabled = true; return; }
      btn.disabled = false;
      if (s.hi && s.en) { msg.textContent = 'Ready · offline'; btn.hidden = true; }
      else msg.textContent = s.error ? 'Fail · ' + s.error : 'Piper · ~42 MB';
    }
    function poll() { paint(); if (st().installing) setTimeout(poll, 800); }
    window.__adarshNeural = () => paint();
    paint();
    return h('div', { class: 'fld' }, h('label', { class: 'l' }, 'Offline voice'), h('div', { class: 'inline' }, msg, btn));
  }
  function voiceSheet() {
    sheet({ title: 'Voice & language', tall: true, build(b) {
      const segOf = (opts, get, set) => {
        const seg = h('div', { class: 'seg' });
        opts.forEach(([v, l]) => seg.append(h('button', { 'aria-pressed': String(get() === v), on: { click: (e) => { set(v); save(); [...seg.children].forEach(x => x.setAttribute('aria-pressed', 'false')); e.currentTarget.setAttribute('aria-pressed', 'true'); } } }, l)));
        return seg;
      };
      const rate = h('input', { type: 'range', min: '0.7', max: '1.4', step: '0.05', value: String(S.settings.rate), 'aria-label': 'Speaking speed', on: { change: () => { S.settings.rate = +rate.value; save(); } } });
      const bnrSupported = !!(window.AdarshNative && window.AdarshNative.bnrSupported && window.AdarshNative.bnrSupported());
      const bnrFunctionId = h('input', { type: 'text', value: S.settings.bnrFunctionId || '', placeholder: 'NVIDIA BNR Function ID', 'aria-label': 'NVIDIA BNR Function ID', autocomplete: 'off', autocapitalize: 'off', spellcheck: 'false', on: { change: () => { S.settings.bnrFunctionId = bnrFunctionId.value.trim(); save(); } } });
      const pick = h('select', { 'aria-label': 'Natural voice', style: 'width:100%;padding:12px;border-radius:14px;background:var(--card);color:var(--fg);border:0;font:inherit', on: { change: () => { S.settings.voiceName = pick.value; save(); TTS.speak('Namaste, main Adarsh hoon. Ye meri nayi awaaz hai.'); } } },
        TTS.VOICES.map(([v, d]) => { const o = h('option', { value: v }, v + ' · ' + d); if ((S.settings.voiceName || 'Orus') === v) o.selected = true; return o; }));
      const status = h('p', { class: 'muted' });
      /* phone TTS voices come from the system engine: names are cryptic, so the gender is shown and each tap is spoken */
      const devPick = (() => {
        const A = window.AdarshNative;
        if (!(A && A.ttsVoices)) return null;
        let list = [];
        try { list = JSON.parse(A.ttsVoices()) || []; } catch (e) { list = []; }
        if (!list.length) return null;
        const sel = h('select', { 'aria-label': 'Phone voice', style: 'width:100%;padding:12px;border-radius:14px;background:var(--card);color:var(--fg);border:0;font:inherit',
          on: { change: () => {
            S.settings.deviceVoice = sel.value === '__auto' ? '' : sel.value; save();
            try { A.ttsSetVoice(S.settings.deviceVoice || ''); } catch (e) {}
            try { A.ttsSpeak('pv' + Date.now(), 'Namaste Sir, ye phone ki awaaz hai.', S.settings.lang, +S.settings.rate || 1); } catch (e) {}
          } } },
          h('option', { value: '__auto' }, 'Auto · best available (male preferred)'));
        list.forEach(v => {
          const o = h('option', { value: v.name }, v.name + (v.gender ? ' · ' + v.gender : '') + ' · ' + v.locale + (v.network ? ' · net' : ''));
          if ((S.settings.deviceVoice || '') === v.name) o.selected = true;
          sel.append(o);
        });
        if (!S.settings.deviceVoice) sel.value = '__auto';
        return h('div', { class: 'fld' }, h('label', { class: 'l' }, 'Phone voice'), sel);
      })();
      const note = () => {
        const n = Backend.canTts() && !Backend.isDemo();
        status.textContent = n ? '' : 'Natural voice is backend mein nahi hai.';
        if (TTS.info.last === 'device' && TTS.info.why) status.textContent = 'Phone voice · natural fail (' + TTS.info.why + ')';
      };
      note();
      /* Adarsh Live: Gemini Live socket on the voice screen only (never background, never Standard text chat).
         The row is always shown, so a build that cannot reach the native bridge still shows the switch and says why. */
      const liveNative = !!(window.AdarshNative && (window.AdarshNative.liveStart || window.AdarshNative.liveProbe));
      const livePick = h('select', { 'aria-label': 'Adarsh Live model', style: 'width:100%;padding:12px;border-radius:14px;background:var(--card);color:var(--fg);border:0;font:inherit',
        on: { change: () => { S.settings.liveModel = livePick.value; save(); liveHelp.textContent = liveModelHelp(); } } },
        (typeof LIVE_MODELS !== 'undefined' ? LIVE_MODELS : []).map(([v, l]) => { const o = h('option', { value: v }, l); if ((S.settings.liveModel || 'auto') === v) o.selected = true; return o; }));
      const liveModelHelp = () => {
        return liveNative ? '' : 'Browser preview · audio sirf Android app mein.';
      };
      const liveHelp = h('p', { class: 'muted', hidden: !liveModelHelp() }, liveModelHelp());
      const liveOut = h('p', { class: 'muted' }, liveNative ? '' : 'Sirf Android app mein');
      const liveTest = h('button', { class: 'btn ghost', on: { click: () => {
        if (!liveNative) { liveOut.textContent = 'Adarsh Live sirf Android app mein chalta hai.'; return; }
        liveOut.textContent = 'Testing…';
        const lines = [];
        Live.start({ onState: (s, m, ev) => { if (s === 'connecting' && ev && ev.attempt) liveOut.textContent = ev.attempt > 1 ? 'Connecting… retry' : 'Connecting…'; if (s === 'listening') { lines.push('Live on' + (m ? ' · ' + m : '')); liveOut.textContent = lines.join(' · '); } },
          onProbe: (m) => { lines.push('Key: ' + m); liveOut.textContent = lines.join(' · '); },
          onNotice: (m) => { lines.push(m); liveOut.textContent = lines.join(' · '); },
          onRole: (r, l) => { if (r && l) { lines.push(l); liveOut.textContent = lines.join(' · '); } },
          onError: (m) => { lines.push('Live: ' + m); liveOut.textContent = lines.join(' · '); Live.stop(); },
          onClosed: () => {} });
        Live.probe({ onProbe: (m) => { lines.push('Key: ' + m); liveOut.textContent = lines.join(' · '); } });
        setTimeout(() => { if (Live.isOn) { Live.stop(); if (!liveOut.textContent || /Testing/.test(liveOut.textContent)) liveOut.textContent = 'Live connected.'; } }, 8000);
      } } }, 'Test');
      const liveBlock = [
        h('div', { class: 'grp' },
          swItem('voice', 'Adarsh Live', 'Google Gemini Live', () => S.settings.adarshLive === true, v => { S.settings.adarshLive = v; if (!v && typeof Live !== 'undefined' && Live) Live.stop(); })),
        h('div', { class: 'fld' }, h('label', { class: 'l' }, 'Adarsh Live model'), livePick, liveHelp),
        S.settings.adarshLive ? h('div', { class: 'inline' }, liveTest, liveOut) : null
      ];
      const kids = [
        swItem('speaker', 'Chat jawab bolkar sunao', '', () => S.settings.speak, v => { S.settings.speak = v; if (!v) TTS.stop(); }),
        ...liveBlock,
        h('label', { class: 'l' }, 'Voice engine'),
        segOf([['auto', 'Auto'], ['natural', 'Natural'], ['device', 'Phone']], () => S.settings.voiceEngine || 'auto', v => { S.settings.voiceEngine = v; }),
        h('p', { class: 'muted' }, 'Auto: natural, fail par phone.'),
        h('label', { class: 'l' }, 'Natural voice'), pick,
        devPick,
        h('label', { class: 'l' }, 'Language'),
        segOf([['hi-IN', 'Hindi'], ['en-IN', 'English (IN)'], ['en-US', 'English (US)']], () => S.settings.lang, v => { S.settings.lang = v; }),
        h('label', { class: 'l' }, 'Speed'), rate,
        bnrSupported ? h('div', { class: 'grp' }, swItem('mic', 'Noise removal (NVIDIA)', 'Online', () => !!S.settings.bnr, v => { S.settings.bnr = v; })) : null,
        bnrSupported ? h('div', { class: 'fld' }, h('label', { class: 'l' }, 'NVIDIA Function ID'), bnrFunctionId) : null,
        offlineBlock(),
        TTS.ok() ? h('button', { class: 'btn pri', on: { click: () => { status.textContent = 'Bol raha hoon…'; TTS.speak('Namaste! Main Adarsh hoon. Aap jo bhi poochoge, main seedha aur saaf jawab dunga.', note); } } }, 'Test voice') : null,
        status
      ];
      b.append(...kids.filter(Boolean));
    } });
  }
  function replySummary() {
    const L = { auto: 'Auto language', hinglish: 'Hinglish', english: 'English', hindi: 'Hindi' }, D = { simple: 'Simple', normal: 'Normal', detailed: 'Detailed' };
    return (L[S.settings.replyLang || 'auto'] || 'Auto') + ' · ' + (D[S.settings.depth || 'normal'] || 'Normal') + ' · ' + (S.settings.think === 'deep' ? 'Deep' : 'Fast');
  }
  function replySheet() {
    sheet({ title: 'Reply style', build(b) {
      const group = (title, key, def, opts, note) => {
        const seg = h('div', { class: 'seg' });
        opts.forEach(([v, label]) => seg.append(h('button', { 'aria-pressed': String((S.settings[key] || def) === v), on: { click: () => {
          S.settings[key] = v; save();
          [...seg.children].forEach(x => x.setAttribute('aria-pressed', 'false'));
          seg.children[opts.findIndex(o => o[0] === v)].setAttribute('aria-pressed', 'true');
          if (view === 'settings') build('settings');
        } } }, label)));
        const kids = [h('label', { class: 'l' }, title), seg];
        if (note) kids.push(h('p', { class: 'muted' }, note));
        b.append(...kids);
      };
      group('Language', 'replyLang', 'auto', [['auto', 'Auto'], ['hinglish', 'Hinglish'], ['english', 'English'], ['hindi', 'Hindi']],
        'Sawaal ki bhasha.');
      group('Council', 'think', 'fast', [['fast', 'Fast'], ['deep', 'Deep']],
        'Deep = zyada models, slow.');
      group('Depth', 'depth', 'normal', [['simple', 'Simple'], ['normal', 'Normal'], ['detailed', 'Detailed']],
        '');
    } });
  }
  /* Android: there is no server to point at. Show what the on-device engine is really doing. */
  const diagnosticText = (r) => {
    const raw = String((r && r.text) || '').replace(/\*\*/g, '');
    const configured = Number.isFinite(Number(r && r.models_configured)) ? Number(r.models_configured) : null;
    const available = Number.isFinite(Number(r && r.models_available)) ? Number(r.models_available) : null;
    const keys = Number.isFinite(Number(r && r.keys_configured)) ? Number(r.keys_configured) : null;
    if (configured != null || available != null) {
      const modelLine = (available == null ? '?' : available) + ' of ' + (configured == null ? '?' : configured) + ' models available';
      const keyLine = keys == null ? '' : ' · ' + keys + ' key slots set';
      return modelLine + keyLine + (raw ? '\n' + raw : '');
    }
    return raw.replace(/(\d+)\s*\/\s*(\d+)\s*(?:configured\s+)?models?\s*(?:mile|found|available)/i, '$1 of $2 models available');
  };
  function engineSheet() {
    sheet({ title: 'On-device engine', tall: true, build(b) {
      const B = window.ADARSH_BACKEND, st = B.status ? B.status() : {};
      const row = (k, v) => h('div', { class: 'item' }, h('span', { class: 't' }, h('b', { style: 'font-weight:500' }, k), h('small', {}, v)));
      const p = st.providers || {}; const on = Object.keys(p).filter(k => p[k]);
      const v = st.voice || {};
      b.append(h('div', { class: 'grp' },
          row('Engine', st.ready ? 'On-device · Python ' + (st.python || '?') : st.error ? 'Error · ' + st.error : 'Starting…'),
          row('Providers', on.length ? on.join(', ') : 'None'),
          row('Natural voice', v.gemini ? 'Ready' : v.groq_english ? 'English only' : 'Phone voice'),
          row('Plan', (st.plan_problems || []).length ? st.plan_problems.slice(0, 3).join('; ') : 'Valid')));
      const res = h('p', { style: 'white-space:pre-wrap;user-select:text' });
      b.append(h('button', { class: 'btn pri', on: { click: async () => { res.textContent = 'Testing…'; try { const r = await B.send({ diagnose: true }, {}); res.textContent = diagnosticText(r); } catch (e) { res.textContent = 'Test failed: ' + e.message; } } } }, 'Test connection'), res,
        h('button', { class: 'btn ghost', on: { click: () => { Backend.refresh(); toast('Checking…'); } } }, 'Recheck status'));
    } });
  }
  function connSheet() {
    if (Backend.isNative()) return engineSheet();
    sheet({ title: 'Connection', tall: true, build(b, close) {
      const url = h('input', { type: 'text', placeholder: 'https://your-server.example/api/chat', value: S.conn.url, 'aria-label': 'Backend URL', autocapitalize: 'off', autocomplete: 'off' });
      const tok = h('input', { type: 'password', placeholder: 'Secret token', value: S.conn.token, 'aria-label': 'Secret token', autocomplete: 'off' });
      const out = h('p', {});
      b.append(h('label', { class: 'l' }, 'Backend URL'), url, h('label', { class: 'l' }, 'Token'), tok, out,
        h('div', { class: 'frow' }, h('button', { class: 'btn ghost', style: 'flex:1', on: { click: async () => { S.conn.url = url.value.trim(); S.conn.token = tok.value; out.textContent = 'Testing…'; const r = await Backend.ping(); out.textContent = r.ok ? '✓ ' + r.label : '✗ ' + r.label; } } }, 'Test'),
          h('button', { class: 'btn pri', style: 'flex:1', on: { click: () => { S.conn.url = url.value.trim(); S.conn.token = tok.value; save(); Backend.refresh(); close(); if (view === 'settings') build('settings'); toast('Connection saved'); } } }, 'Save')),
        h('p', { class: 'muted' }, 'Token Bearer header me jata hai.'));
    } });
  }
  function exportSheet() {
    sheet({ title: 'Export data', tall: true, build(b) {
      Productivity.sync();
      const data = JSON.stringify({ version: 2, chats: S.chats, memories: S.memories, records: Productivity.exportRecords(), missions: S.missions, settings: S.settings, abilities: S.abilities }, (k, v) => k === '_ctx' ? undefined : v, 1);
      const ta = h('textarea', { readonly: '', style: 'width:100%;flex:1;min-height:200px;background:var(--card);border:0;border-radius:16px;padding:12px;font:12px var(--mono);color:var(--fg)' }); ta.value = data;
      const N = window.AdarshNative;
      window.__adarshSaved = (ok) => { if (ok === null) return; toast(ok ? 'File saved' : 'File save nahi hui'); };
      const kids = [
        h('p', { class: 'muted' }, 'JSON backup · PIN aur keys include nahi'), ta,
        N && N.saveFile ? h('button', { class: 'btn pri', on: { click: () => { try { N.saveFile('adarsh-backup-' + new Date().toISOString().slice(0, 10) + '.json', data); } catch (e) { toast('Save dialog nahi khula'); } } } }, 'Save as file') : null,
        h('button', { class: N && N.saveFile ? 'btn ghost' : 'btn pri', on: { click: async () => { if (await copyText(data)) toast('Copied'); else { ta.focus(); ta.select(); toast('Select all and copy'); } } } }, 'Copy JSON'),
        N && N.shareText ? h('button', { class: 'btn ghost', on: { click: () => { try { N.shareText(data); } catch (e) {} } } }, 'Share…') : null,
        !(N && N.saveFile) ? h('button', { class: 'btn ghost', on: { click: () => { const a = h('a', { href: URL.createObjectURL(new Blob([data], { type: 'application/json' })), download: 'adarsh-backup.json' }); document.body.append(a); a.click(); a.remove(); } } }, 'Download file') : null
      ];
      b.append(...kids.filter(Boolean));
    } });
  }
  document.addEventListener('change', (e) => {
    const t = e.target;
    if (t.id === 'f-import' && t.files[0]) {
      /* audit M8: bounded size, known version, typed + capped lists before anything replaces local data */
      const MAX_IMPORT_BYTES = 8 * 1024 * 1024, CAPS = { chats: 500, memories: 2000, missions: 500 };
      if (t.files[0].size > MAX_IMPORT_BYTES) { toast('Backup file bahut badi hai (8 MB max).'); t.value = ''; return; }
      t.files[0].text().then(txt => {
        if (txt.length > MAX_IMPORT_BYTES) return toast('Backup file bahut badi hai (8 MB max).');
        let d;
        try { d = JSON.parse(txt); } catch (err) { return toast('That file is not valid JSON'); }
        if (!d || typeof d !== 'object' || Array.isArray(d)) return toast('Yeh ADARSH backup file nahi hai.');
        if (d.version !== undefined && d.version !== 1 && d.version !== 2) return toast('Backup version ' + String(d.version).slice(0, 12) + ' support nahi hai.');
        if (d.records !== undefined && !Array.isArray(d.records)) return toast('Backup ke records galat format me hain.');
        const isObj = x => !!x && typeof x === 'object' && !Array.isArray(x);
        const lists = {};
        for (const k of Object.keys(CAPS)) {
          if (d[k] === undefined) continue;
          if (!Array.isArray(d[k])) return toast('Backup me "' + k + '" galat format me hai.');
          if (d[k].length > CAPS[k]) return toast('Backup me ' + k + ' bahut zyada hain (max ' + CAPS[k] + ').');
          lists[k] = d[k].filter(isObj);
        }
        if (lists.chats) lists.chats = lists.chats.filter(c => typeof c.id === 'string' && c.id.length <= 200 && (c.messages === undefined || Array.isArray(c.messages)));
        const legacy = { tasks: 'task', reminders: 'reminder', alarms: 'alarm', timers: 'timer', notes: 'note', work: 'work' };
        const records = Array.isArray(d.records) ? d.records : Object.entries(legacy).flatMap(([key, kind]) => (Array.isArray(d[key]) ? d[key].slice(0, 2000) : []).filter(isObj).map(r => ({ ...r, kind, at: r.at || r.due || 0, created: r.created || r.ts || Date.now() })));
        confirmSheet({ title: 'Import this backup?', text: 'Chats aur memory replace honge.', label: 'Import', onYes: () => {
          try {
            const r = Productivity.importRecords(records); if (!r.ok) return toast(r.message || r.error || 'Records import fail hua; purana data preserve hai.');
            ['chats', 'memories', 'missions'].forEach(k => { if (Array.isArray(lists[k])) S[k] = lists[k]; });
            S.cur = S.chats[0] ? S.chats[0].id : null; saveNow(); Chat.renderThread(); drawerList(); toast('Imported');
          } catch (e) { toast('Import fail: ' + e.message); }
        } });
      }).catch(() => toast('Backup file padh nahi paya')); t.value = '';
    }
    if ((t.id === 'f-any' || t.id === 'f-img' || t.id === 'f-camera') && t.files) { [...t.files].forEach(Chat.addFile); t.value = ''; }
  });

  let edgeSwipeBound = false;
  const swipeBlocked = (target) => !!(target && target.closest && target.closest(
    'button,a,input,textarea,select,[contenteditable="true"],[role="button"],.drawer,.scrim,.shade,.sheet,.pop,.pop-scrim,.voice,.lock'
  ));
  function inHorizontalScroller(target, stop) {
    for (let el = target; el && el !== stop; el = el.parentElement) {
      if (el.scrollWidth <= el.clientWidth + 4) continue;
      const overflow = window.getComputedStyle ? window.getComputedStyle(el).overflowX : '';
      if (/auto|scroll/.test(overflow)) return true;
    }
    return false;
  }
  function bindNewsEdgeSwipe() {
    if (edgeSwipeBound) return;
    edgeSwipeBound = true;
    let pointerStart = null, touchStart = null;
    function begin(target, x, y) {
      const lock = $('#lock'), voice = $('#voice');
      const closingNews = view === 'news';
      if (root().classList.contains('open') || document.querySelector('.shade,.pop-scrim') ||
          (lock && !lock.hidden) || (voice && !voice.hidden) || swipeBlocked(target)) return null;
      const phone = root(), rect = phone.getBoundingClientRect();
      const left = rect.width > 0 ? rect.left : 0;
      const width = rect.width > 0 ? rect.width : (window.innerWidth || 480);
      const right = rect.width > 0 ? rect.right : (window.innerWidth || 480);
      const top = rect.height > 0 ? rect.top : 0, bottom = rect.height > 0 ? rect.bottom : Infinity;
      if (x < left || x > right || y < top || y > bottom || inHorizontalScroller(target, phone)) return null;
      if (!closingNews && x < left + width / 2) return null;
      return { x, y, closingNews };
    }
    function finish(target, x, y, from, e) {
      if (!from) return;
      const dx = x - from.x, dy = y - from.y;
      const valid = from.closingNews ? dx >= 56 : dx <= -56;
      if (!valid || Math.abs(dy) > 80 || Math.abs(dx) < Math.abs(dy) * 1.2 || swipeBlocked(target)) return;
      if (e.cancelable) e.preventDefault();
      show(from.closingNews ? 'chat' : 'news');
    }
    document.addEventListener('pointerdown', e => {
      pointerStart = null;
      if (e.isPrimary === false || (e.pointerType && e.pointerType !== 'touch')) return;
      pointerStart = begin(e.target, e.clientX, e.clientY);
    }, { passive: true });
    document.addEventListener('pointerup', e => {
      const from = pointerStart; pointerStart = null;
      finish(e.target, e.clientX, e.clientY, from, e);
    }, { passive: false });
    document.addEventListener('pointercancel', () => { pointerStart = null; }, { passive: true });

    // Android WebView can cancel pointer events when it classifies a horizontal move as a native gesture.
    // Keep a Touch Events path as a fallback and claim a clear left-swipe before the browser takes it over.
    document.addEventListener('touchstart', e => {
      touchStart = null;
      if (!e.touches || e.touches.length !== 1) return;
      const t = e.touches[0]; touchStart = begin(e.target, t.clientX, t.clientY);
    }, { passive: true });
    document.addEventListener('touchmove', e => {
      if (!touchStart || !e.touches || e.touches.length !== 1) return;
      const t = e.touches[0], dx = t.clientX - touchStart.x, dy = t.clientY - touchStart.y;
      if (dx < -12 && Math.abs(dx) > Math.abs(dy) * 1.15 && e.cancelable) e.preventDefault();
    }, { passive: false });
    document.addEventListener('touchend', e => {
      const from = touchStart; touchStart = null;
      const t = e.changedTouches && e.changedTouches[0];
      if (t) finish(e.target, t.clientX, t.clientY, from, e);
    }, { passive: false });
    document.addEventListener('touchcancel', () => { touchStart = null; }, { passive: true });
  }
  bindNewsEdgeSwipe();

  return { show, drawer, buildDrawer, drawerList, applyTheme, ask, draft, get view() { return view; } };
})();
