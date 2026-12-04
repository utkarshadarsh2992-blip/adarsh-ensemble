'use strict';
/* 03-open-models.js : Open Models controls and the per-turn model snapshot.
   This module only manages the catalog and configuration. It never starts inference by itself. */
const OpenModels = (() => {
  const DEFAULT = { backend: 'offline', context: 2048, max_tokens: 512, temperature: 0.7 };
  let host = null;
  let models = [];
  let device = {};
  let loaded = '';
  let busy = false;
  let importing = false;
  let error = '';
  let serverError = '';
  let listed = false;
  let refreshToken = 0;
  let expanded = false;
  let serverConfig = { available: false, base_url: '', has_key: false };
  let serverConfigLoaded = false;
  let serverSaving = false;

  const setting = (key, fallback) => {
    const v = S && S.settings ? S.settings[key] : undefined;
    return v === undefined || v === null ? fallback : v;
  };
  const backend = () => setting('openModelsBackend', DEFAULT.backend) === 'api' ? 'api' : 'offline';
  const modelKey = b => b === 'api' ? 'openModelsApiModel' : 'openModelsOfflineModel';
  const selected = b => String(setting(modelKey(b), '') || '').trim();
  const clamp = (v, lo, hi, fallback) => {
    const n = Number(v); return Number.isFinite(n) ? Math.min(hi, Math.max(lo, n)) : fallback;
  };
  const fmtBytes = n => {
    n = Number(n) || 0;
    if (n < 1024 * 1024) return Math.round(n / 1024) + ' KB';
    if (n < 1024 * 1024 * 1024) return (n / 1024 / 1024).toFixed(1).replace(/\.0$/, '') + ' MB';
    return (n / 1024 / 1024 / 1024).toFixed(1).replace(/\.0$/, '') + ' GB';
  };
  const native = () => !!(window.AdarshNative && typeof window.AdarshNative.openModels === 'function');
  const isMode = () => typeof Modes !== 'undefined' && Modes.current().id === 'open_models';
  const isOffline = snap => (snap ? snap.backend : backend()) === 'offline';

  function snapshot() {
    const b = backend();
    const result = {
      backend: b,
      model: selected(b),
      context: Math.round(clamp(setting('openModelsContext', DEFAULT.context), 512, 4096, DEFAULT.context)),
      // Offline uses 0 as an auto-budget sentinel: generate into all remaining context.
      max_tokens: b === 'offline' ? 0 : Math.round(clamp(setting('openModelsMaxTokens', DEFAULT.max_tokens), 64, 2048, DEFAULT.max_tokens)),
      temperature: Math.round(clamp(setting('openModelsTemperature', DEFAULT.temperature), 0, 2, DEFAULT.temperature) * 100) / 100
    };
    if (b === 'offline') result.think = thinkingEnabled();
    return result;
  }
  function offlineSnapshot() {
    return { ...snapshot(), backend: 'offline', model: selected('offline'), think: thinkingEnabled() };
  }
  function voiceReady(snap = offlineSnapshot()) {
    return !!(native() && snap.backend === 'offline' && snap.model && loaded === snap.model && !busy && !importing);
  }
  function thinkingEnabled() { return setting('openModelsThink', true) !== false; }
  function webSearchEnabled() { return backend() === 'offline' && thinkingEnabled(); }
  function setThinking(enabled) {
    if (backend() !== 'offline') return;
    S.settings.openModelsThink = enabled === true;
    S.settings.openModelsWebSearch = enabled === true;
    save(); render();
    Bus.emit('open-models:changed', snapshot());
  }
  function setExpanded(value) { expanded = value === true; render(); Bus.emit('open-models:changed', snapshot()); }
  function ensureThinkingSearch() {
    const enabled = backend() === 'offline' && thinkingEnabled();
    if (S.settings.openModelsWebSearch !== enabled) {
      S.settings.openModelsWebSearch = enabled; save();
    }
  }
  function setBackend(b) {
    const next = b === 'api' ? 'api' : 'offline';
    if (S.settings.openModelsBackend === next) return;
    /* A catalog response for the previous backend must never repaint the new one. */
    refreshToken++;
    models = []; listed = false; error = ''; serverError = ''; busy = false; importing = false;
    S.settings.openModelsBackend = next; save(); render();
    if (next === 'api') loadServerConfig();
    Bus.emit('open-models:changed', snapshot());
  }
  function loadServerConfig() {
    if (serverConfigLoaded || typeof Backend === 'undefined') return;
    serverConfigLoaded = true;
    try {
      const r = Backend.openModelsServerStatus();
      Promise.resolve(r).then(value => {
        if (value && value.ok) serverConfig = { available: value.available === true, base_url: String(value.base_url || '').slice(0, 500), has_key: value.has_key === true };
        render();
      }).catch(() => {});
    } catch (_) { /* Browser preview has no Android secure-key bridge. */ }
  }
  async function saveServer(baseUrl, key) {
    if (serverSaving) return;
    const url = String(baseUrl || '').trim(), secret = String(key || '');
    if (!url) { error = 'Enter the server base URL first.'; render(); return; }
    if (secret.length > 8192 || /[\u0000-\u0008\u000b\u000c\u000e-\u001f\u007f]/.test(secret)) { error = 'API key field invalid hai.'; render(); return; }
    serverSaving = true; error = ''; render();
    try {
      const r = await Backend.openModelsServerSave(url, secret);
      if (!r || r.ok !== true) throw new Error((r && r.error) || 'Server settings could not be saved.');
      serverConfig = { available: true, base_url: String(r.base_url || url).slice(0, 500), has_key: typeof r.has_key === 'boolean' ? r.has_key : (secret.trim().length > 0 || serverConfig.has_key) };
      serverConfigLoaded = true; serverSaving = false; render();
      await refresh();
    } catch (e) {
      serverSaving = false; error = String(e && e.message || 'Server settings could not be saved.').slice(0, 220); render();
    }
  }
  async function clearServerKey() {
    if (serverSaving || !serverConfig.has_key) return;
    serverSaving = true; error = ''; render();
    try {
      const r = await Backend.openModelsServerClearKey();
      if (!r || r.ok !== true) throw new Error((r && r.error) || 'Saved server key could not be removed.');
      serverConfig = { ...serverConfig, has_key: false }; serverSaving = false; render();
      await refresh();
    } catch (e) {
      serverSaving = false; error = String(e && e.message || 'Saved server key could not be removed.').slice(0, 220); render();
    }
  }
  function setModel(id) {
    const b = backend();
    S.settings[modelKey(b)] = String(id || '').slice(0, 240);
    save(); render(); Bus.emit('open-models:changed', snapshot());
  }
  function normalize(result, b) {
    const r = result && typeof result === 'object' ? result : { ok: false, error: 'Open Models returned no result.' };
    if (Array.isArray(r.models)) models = r.models.filter(x => x && typeof x.id === 'string').map(x => ({ ...x, id: String(x.id) }));
    if (b === 'api') serverError = typeof r.server_error === 'string' ? r.server_error.slice(0, 220) : '';
    if (b === 'offline') {
      loaded = typeof r.loaded === 'string' ? r.loaded : loaded;
      device = r.device && typeof r.device === 'object' ? r.device : device;
      busy = !!r.busy; importing = !!r.importing;
    }
    if (r.ok === false) error = String(r.error || 'Open Models operation failed.').slice(0, 240);
    else if (r.error) error = String(r.error).slice(0, 240);
    else error = '';
    listed = true; render();
    Bus.emit('open-models:changed', snapshot());
    return r;
  }
  async function refresh() {
    const b = backend(), token = ++refreshToken;
    error = ''; render();
    try {
      const r = await Backend.openModels({ op: 'models', backend: b });
      if (token !== refreshToken || b !== backend()) return r;
      return normalize(r, b);
    } catch (e) {
      if (token !== refreshToken) return { ok: false, error: 'stale' };
      error = e && e.message ? e.message : 'Open Models catalog unavailable.'; listed = true; render();
      return { ok: false, error };
    }
  }
  async function manage(op) {
    const b = backend(); error = '';
    if (b === 'offline') { busy = true; importing = op.op === 'import'; }
    render();
    try {
      const r = await Backend.openModels({ ...op, backend: b });
      if (b !== backend()) return r;
      normalize(r, b);
      return r;
    } catch (e) {
      const message = e && e.message ? e.message : 'Open Models operation failed.';
      /* A timed-out picker/load/delete is no longer allowed to leave stale busy UI behind.
         Reconcile once from native state; this is intentionally not a polling loop. */
      if (b === 'offline') { busy = false; importing = false; }
      error = String(message).slice(0, 240); listed = true; render();
      try {
        const state = await Backend.openModels({ op: 'status', backend: b });
        if (b === backend()) {
          const prior = error;
          normalize(state, b);
          error = prior;
          render();
        }
      } catch (reconcileError) { /* retain the original bounded operation error */ }
      return { ok: false, error };
    }
  }
  function importModel() { if (backend() !== 'offline') return; manage({ op: 'import' }); }
  function loadModel(id) { if (backend() === 'offline') manage({ op: 'load', model: String(id || ''), context: snapshot().context }); }
  function unloadModel() { if (backend() === 'offline') manage({ op: 'unload' }); }
  function deleteModel(id) {
    if (backend() !== 'offline') return;
    confirmSheet({ title: 'Delete imported model?', text: 'This removes the app-private GGUF copy. It cannot be undone.', label: 'Delete', danger: true, onYes: () => manage({ op: 'delete', model: String(id || '') }) });
  }
  function valid(snap = snapshot()) {
    if (!snap.model) return { ok: false, error: 'Choose an Open Model first.' };
    if (snap.max_tokens > snap.context) return { ok: false, error: 'Output reserve cannot exceed the context size.' };
    if (snap.backend === 'offline') {
      if (!native()) return { ok: false, error: 'Offline Open Models run only in the Android app.' };
      const m = models.find(x => x.id === snap.model);
      if (listed && !m) return { ok: false, error: 'That imported model is missing. Refresh and choose another.' };
      if (m && m.architecture && m.ready === false) return { ok: false, error: 'That GGUF model is not ready on this device.' };
    } else {
      const m = models.find(x => x.id === snap.model);
      if (listed && (!m || m.ready !== true)) return { ok: false, error: 'That Controller model is not ready. Choose a ready model.' };
    }
    return { ok: true };
  }
  function note(text) { return h('p', { class: 'open-model-note' }, text); }
  function modelRow(m, b) {
    const id = String(m.id), on = id === selected(b), ready = b === 'offline' ? true : m.ready === true;
    const label = m.name || (m.model ? m.model : id);
    const provider = m.provider === 'open_models_server' ? 'Self-hosted server' : (m.provider || 'Controller');
    const sub = b === 'offline' ? [m.bytes ? fmtBytes(m.bytes) : '', loaded === id ? 'loaded' : ''].filter(Boolean).join(' · ') : [provider, m.ready === true ? 'ready' : 'not ready'].join(' · ');
    const pick = h('button', { class: 'open-model-pick' + (on ? ' selected' : ''), type: 'button', 'aria-pressed': String(on), disabled: !ready, on: { click: () => setModel(id) } }, h('span', { class: 'open-model-radio' }), h('span', { class: 'open-model-copy' }, h('b', {}, label), h('small', {}, sub || 'Model ' + id)));
    if (b === 'offline') {
      const actions = h('span', { class: 'open-model-actions' });
      if (loaded === id) actions.append(h('button', { class: 'btn ghost', type: 'button', on: { click: e => { e.stopPropagation(); unloadModel(); } } }, 'Unload'));
      else actions.append(h('button', { class: 'btn ghost', type: 'button', disabled: busy || importing, on: { click: e => { e.stopPropagation(); loadModel(id); } } }, 'Load'));
      actions.append(h('button', { class: 'btn ghost', type: 'button', disabled: loaded === id || busy || importing, on: { click: e => { e.stopPropagation(); deleteModel(id); } } }, 'Delete'));
      return h('div', { class: 'open-model-row' }, pick, actions);
    }
    return h('div', { class: 'open-model-row' }, pick);
  }
  function render() {
    if (!host) return;
    const b = backend(), snap = snapshot();
    host.hidden = !isMode() || !expanded;
    if (host.hidden) { host.replaceChildren(); return; }
    host.classList.remove('collapsed');
    host.replaceChildren(
      h('div', { class: 'open-model-head' },
        h('span', { class: 'open-model-active' }, b === 'offline' ? 'Local model' : 'Controller model'),
        h('button', { class: 'btn ghost open-model-toggle', type: 'button', 'aria-expanded': 'true', 'aria-label': 'Hide Open Models controls', on: { click: () => setExpanded(false) } }, 'Done')),
      h('div', { class: 'seg open-model-backend' }, ['offline', 'api'].map(k => h('button', { type: 'button', 'aria-pressed': String(b === k), on: { click: () => setBackend(k) } }, k === 'offline' ? 'Offline' : 'API / server'))),
      b === 'offline' ? offlineView(snap) : apiView(snap)
    );
  }
  function offlineView(snap) {
    const deviceText = device.total_ram || device.free_storage ? 'RAM ' + (device.available_ram ? fmtBytes(device.available_ram) + ' free' : fmtBytes(device.total_ram || 0)) + ' · storage ' + fmtBytes(device.free_storage || 0) + ' free' : 'Device capacity appears after Refresh.';
    return h('div', { class: 'open-model-body' },
      h('div', { class: 'open-model-buttons' }, h('button', { class: 'btn ghost', type: 'button', disabled: busy || importing, on: { click: importModel } }, 'Import GGUF'), h('button', { class: 'btn ghost', type: 'button', disabled: busy || importing, on: { click: refresh } }, 'Refresh')),
      note(busy || importing ? 'Model operation in progress. Keep the app open.' : 'Choose a compatible single-file GGUF already on this phone. Offline mode never downloads weights or falls back to cloud.'),
      h('p', { class: 'open-model-device' }, deviceText),
      error ? h('p', { class: 'open-model-error', role: 'alert' }, error) : null,
      !listed ? note('Refresh to inspect imported models.') : models.length ? h('div', { class: 'open-model-list' }, models.map(m => modelRow(m, 'offline'))) : note('No imported GGUF models yet.')
    );
  }
  function apiView(snap) {
    loadServerConfig();
    const urlInput = h('input', { type: 'url', maxlength: '500', autocomplete: 'url', placeholder: 'https://your-server.example/v1', value: serverConfig.base_url, 'aria-label': 'Open Models server base URL', disabled: serverSaving });
    const keyInput = h('input', { type: 'password', maxlength: '8192', autocomplete: 'new-password', placeholder: serverConfig.has_key ? 'Saved key · leave blank only for this server' : 'Paste server API key', 'aria-label': 'Self-hosted model server API key', disabled: serverSaving });
    return h('div', { class: 'open-model-body' },
      h('section', { class: 'open-model-server-config', 'aria-label': 'Self-hosted model server settings' },
        h('b', {}, 'Your model server'),
        note('OpenAI-compatible base URL daalein. API key is phone par encrypted save hoti hai, never in chat/settings. Changing the server URL clears the saved key unless you enter a replacement.'),
        h('label', { class: 'open-model-server-field' }, h('span', {}, 'Server base URL'), urlInput),
        h('label', { class: 'open-model-server-field' }, h('span', {}, 'API key'), keyInput),
        h('p', { class: 'open-model-server-status', role: 'status' }, serverConfig.has_key ? 'App key saved securely on this phone.' : 'No app-specific server key saved.'),
        h('div', { class: 'open-model-buttons' },
          h('button', { class: 'btn ghost', type: 'button', disabled: serverSaving, on: { click: () => saveServer(urlInput.value, keyInput.value) } }, serverSaving ? 'Saving…' : 'Save server'),
          serverConfig.has_key ? h('button', { class: 'btn ghost', type: 'button', disabled: serverSaving, on: { click: clearServerKey } }, 'Remove saved key') : null,
          h('button', { class: 'btn ghost', type: 'button', disabled: serverSaving, on: { click: refresh } }, 'Refresh models'))),
      note('Refresh reads this server’s /models list. Qwen 3.6 35B appears by the exact model ID your server advertises.'),
      error ? h('p', { class: 'open-model-error', role: 'alert' }, error) : null,
      serverError ? h('p', { class: 'open-model-error', role: 'alert' }, serverError) : null,
      !listed ? note('Refresh to inspect available Controller and server models.') : models.length ? h('div', { class: 'open-model-list' }, models.map(m => modelRow(m, 'api'))) : note('No Open Models returned. Check the server connection or Controller model registry.')
    );
  }
  function mount(el) { host = el; render(); }
  return { mount, render, refresh, snapshot, offlineSnapshot, voiceReady, webSearchEnabled, thinkingEnabled, setThinking, ensureThinkingSearch, setExpanded, isExpanded: () => expanded, valid, setBackend, setModel, importModel, loadModel, unloadModel, deleteModel, saveServer, clearServerKey,
    isMode, isOffline, getState: () => ({ models: models.slice(), device: { ...device }, loaded, busy, importing, error, serverError, serverConfig: { ...serverConfig }, listed }) };
})();
