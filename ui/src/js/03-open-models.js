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
  let catalogUnavailable = false;
  let listed = false;
  let refreshToken = 0;
  let expanded = false;
  let serverConfig = { available: false, base_url: '', has_key: false, protocol: 'openai', send_model: false };
  let serverConfigLoaded = false;
  let serverSaving = false;
  let manualActionMessage = '';

  const MODEL_ID_RE = /^[A-Za-z0-9@][A-Za-z0-9._:/@+-]{0,199}$/;
  const serverProtocol = value => value === 'ollama_chat' ? 'ollama_chat' : 'openai';
  const manualAlias = id => 'manual-server:' + id;
  function manualEntries() {
    const raw = setting('openModelsServerManualModels', []);
    if (!Array.isArray(raw)) return [];
    const seen = new Set();
    return raw.filter(x => x && typeof x.id === 'string' && MODEL_ID_RE.test(x.id) && !seen.has(x.id) && seen.add(x.id))
      .map(x => ({ id: x.id, name: typeof x.name === 'string' ? x.name.trim().slice(0, 120) : '' }));
  }
  function manualRows() {
    return manualEntries().map(x => ({ id: manualAlias(x.id), name: x.name || x.id, model: x.id, provider: 'Saved locally', ready: true, localManual: true }));
  }
  function catalogModels() {
    if (backend() !== 'api') return models;
    const rows = models.slice();
    manualRows().forEach(row => {
      const at = rows.findIndex(x => x.id === row.id);
      if (at >= 0) rows[at] = row; else rows.push(row);
    });
    return rows;
  }
  function endpointError(endpoint, protocol) {
    const value = String(endpoint || '').trim();
    if (!value || value.length > 500) return 'Enter a valid HTTPS endpoint (maximum 500 characters).';
    try {
      const u = new URL(value);
      if (u.protocol !== 'https:' || u.username || u.password || u.hash) return 'Use a full HTTPS endpoint without embedded credentials or a fragment.';
      if (protocol === 'ollama_chat' && (!u.pathname.endsWith('/api/chat') || !value.endsWith('/api/chat') || u.search)) return 'Ollama /api/chat needs a full HTTPS endpoint ending in /api/chat.';
    } catch (_) { return 'Enter a valid full HTTPS endpoint.'; }
    return '';
  }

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
    models = []; listed = false; error = ''; serverError = ''; catalogUnavailable = false; busy = false; importing = false;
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
        if (value && value.ok) serverConfig = { available: value.available === true, base_url: String(value.base_url || '').slice(0, 500), has_key: value.has_key === true, protocol: serverProtocol(value.protocol), send_model: value.send_model === true };
        render();
      }).catch(() => {});
    } catch (_) { /* Browser preview has no Android secure-key bridge. */ }
  }
  async function saveServer(baseUrl, key, protocol = serverConfig.protocol, sendModel = serverConfig.send_model) {
    if (serverSaving) return false;
    const url = String(baseUrl || '').trim(), secret = String(key || '');
    protocol = serverProtocol(protocol);
    catalogUnavailable = false; serverError = '';
    const invalidEndpoint = endpointError(url, protocol);
    if (invalidEndpoint) { error = invalidEndpoint; render(); return false; }
    if (secret.length > 8192 || /[\u0000-\u0008\u000b\u000c\u000e-\u001f\u007f]/.test(secret)) { error = 'API key field invalid hai.'; render(); return false; }
    serverSaving = true; error = ''; render();
    try {
      const r = await Backend.openModelsServerSave(url, secret, protocol, sendModel === true);
      if (!r || r.ok !== true) throw new Error((r && r.error) || 'Server settings could not be saved.');
      serverConfig = { available: true, base_url: String(r.base_url || url).slice(0, 500), has_key: typeof r.has_key === 'boolean' ? r.has_key : (secret.trim().length > 0 || serverConfig.has_key), protocol: serverProtocol(r.protocol || protocol), send_model: typeof r.send_model === 'boolean' ? r.send_model : sendModel === true };
      serverConfigLoaded = true; serverSaving = false; render();
      await refresh();
      return true;
    } catch (e) {
      serverSaving = false; error = String(e && e.message || 'Server settings could not be saved.').slice(0, 220); render(); return false;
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
  async function addManualModel(id, name, endpoint, key, protocol, sendModel) {
    const modelId = String(id || '').trim(), displayName = String(name || '').trim();
    manualActionMessage = '';
    if (!MODEL_ID_RE.test(modelId)) { manualActionMessage = 'Model ID must be 1–200 characters and use letters, numbers, . _ : / @ + or -.'; render(); return false; }
    if (displayName.length > 120) { manualActionMessage = 'Display name must be 120 characters or fewer.'; render(); return false; }
    if (!await saveServer(endpoint, key, protocol, sendModel)) return false;
    const entries = manualEntries(), entry = { id: modelId, name: displayName };
    const at = entries.findIndex(x => x.id === modelId);
    if (at >= 0) entries[at] = entry; else entries.push(entry);
    S.settings.openModelsServerManualModels = entries;
    save();
    manualActionMessage = 'Model saved on this device. Select it below to use it.';
    render();
    return true;
  }
  function removeManualModel(id) {
    const modelId = String(id || ''), alias = manualAlias(modelId);
    S.settings.openModelsServerManualModels = manualEntries().filter(x => x.id !== modelId);
    if (selected('api') === alias) S.settings.openModelsApiModel = '';
    save(); render(); Bus.emit('open-models:changed', snapshot());
  }
  function setModel(id) {
    const b = backend();
    S.settings[modelKey(b)] = String(id || '').slice(0, 240);
    save(); render(); Bus.emit('open-models:changed', snapshot());
  }
  function normalize(result, b) {
    const r = result && typeof result === 'object' ? result : { ok: false, error: 'Open Models returned no result.' };
    if (Array.isArray(r.models)) models = r.models.filter(x => x && typeof x.id === 'string').map(x => ({ ...x, id: String(x.id) }));
    if (b === 'api') {
      serverError = typeof r.server_error === 'string' ? r.server_error.slice(0, 220) : '';
      catalogUnavailable = r.ok === false || !!serverError;
    }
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
    if (b === 'api') { catalogUnavailable = false; serverError = ''; }
    error = ''; render();
    try {
      const r = await Backend.openModels({ op: 'models', backend: b });
      if (token !== refreshToken || b !== backend()) return r;
      return normalize(r, b);
    } catch (e) {
      if (token !== refreshToken) return { ok: false, error: 'stale' };
      if (b === 'api') catalogUnavailable = true;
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
      const savedManual = manualEntries().some(x => manualAlias(x.id) === snap.model);
      if (savedManual) return { ok: true };
      const m = catalogModels().find(x => x.id === snap.model);
      if (listed && (!m || m.ready !== true)) return { ok: false, error: 'That Controller model is not ready. Choose a ready model.' };
    }
    return { ok: true };
  }
  function note(text) { return h('p', { class: 'open-model-note' }, text); }
  function modelRow(m, b) {
    const id = String(m.id), on = id === selected(b), ready = b === 'offline' ? true : (m.localManual === true || m.ready === true);
    const label = m.name || (m.model ? m.model : id);
    const provider = m.localManual ? 'Saved locally' : (m.provider === 'open_models_server' ? 'Self-hosted server' : (m.provider || 'Controller'));
    const sub = b === 'offline' ? [m.bytes ? fmtBytes(m.bytes) : '', loaded === id ? 'loaded' : ''].filter(Boolean).join(' · ') : [provider, m.ready === true ? 'ready' : 'not ready'].join(' · ');
    const pick = h('button', { class: 'open-model-pick' + (on ? ' selected' : ''), type: 'button', 'aria-pressed': String(on), disabled: !ready, on: { click: () => setModel(id) } }, h('span', { class: 'open-model-radio' }), h('span', { class: 'open-model-copy' }, h('b', {}, label), h('small', {}, sub || 'Model ' + id)));
    if (b === 'offline') {
      const actions = h('span', { class: 'open-model-actions' });
      if (loaded === id) actions.append(h('button', { class: 'btn ghost', type: 'button', on: { click: e => { e.stopPropagation(); unloadModel(); } } }, 'Unload'));
      else actions.append(h('button', { class: 'btn ghost', type: 'button', disabled: busy || importing, on: { click: e => { e.stopPropagation(); loadModel(id); } } }, 'Load'));
      actions.append(h('button', { class: 'btn ghost', type: 'button', disabled: loaded === id || busy || importing, on: { click: e => { e.stopPropagation(); deleteModel(id); } } }, 'Delete'));
      return h('div', { class: 'open-model-row' }, pick, actions);
    }
    if (m.localManual) {
      const remove = h('button', { class: 'btn ghost', type: 'button', 'aria-label': 'Remove model ' + String(m.model || ''), on: { click: e => { e.stopPropagation(); removeManualModel(String(m.model || '')); } } }, 'Remove');
      return h('div', { class: 'open-model-row open-model-manual-row' }, pick, h('span', { class: 'open-model-actions' }, remove));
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
        h('span', { class: 'open-model-active' }, b === 'offline' ? 'Local model' : 'Hosted model'),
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
    const protocolInput = h('select', { 'aria-label': 'Server protocol', disabled: serverSaving },
      h('option', { value: 'openai' }, 'OpenAI-compatible'), h('option', { value: 'ollama_chat' }, 'Ollama /api/chat'));
    protocolInput.value = serverProtocol(serverConfig.protocol);
    let protocol = serverProtocol(protocolInput.value);
    let ollama = protocol === 'ollama_chat';
    const endpointLabel = h('span', {}, ollama ? 'Full HTTPS endpoint ending /api/chat' : 'OpenAI-compatible endpoint');
    const urlInput = h('input', { type: 'url', maxlength: '500', autocomplete: 'url', placeholder: protocol === 'ollama_chat' ? 'https://your-tunnel.example/api/chat' : 'https://your-server.example/v1', value: serverConfig.base_url, 'aria-label': 'Open Models server endpoint', disabled: serverSaving });
    const updateProtocolFields = () => {
      protocol = serverProtocol(protocolInput.value);
      serverConfig.protocol = protocol;
      ollama = protocol === 'ollama_chat';
      endpointLabel.textContent = ollama ? 'Full HTTPS endpoint ending /api/chat' : 'OpenAI-compatible endpoint';
      urlInput.placeholder = ollama ? 'https://your-tunnel.example/api/chat' : 'https://your-server.example/v1';
      if (typeof sendModelInput !== 'undefined') {
        sendModelInput.disabled = serverSaving || !ollama;
        if (!ollama) sendModelInput.checked = false;
      }
      protocolHelp.textContent = ollama
        ? 'Ollama /api/chat uses Bearer auth, Bypass-Tunnel-Reminder: 1, User-Agent: curl/8.0, JSON messages, stream:false and options.num_predict. The model field is omitted unless enabled above.'
        : 'OpenAI-compatible servers use their standard chat-completions request format and include the selected model.';
      catalogDiscoveryNote.textContent = ollama
        ? 'Ollama /api/chat does not need /models discovery. Manually added entries remain available if catalog discovery fails.'
        : 'Refresh the catalog to inspect server-discovered models; manually added entries remain available too.';
      if (catalogUnavailable) {
        host?.querySelectorAll('[data-catalog-failure="true"]').forEach(node => { node.hidden = ollama; });
        catalogFailureNote.hidden = !ollama;
      }
    };
    protocolInput.addEventListener('change', updateProtocolFields);
    const keyInput = h('input', { type: 'password', maxlength: '8192', autocomplete: 'new-password', placeholder: serverConfig.has_key ? 'Saved Bearer key · leave blank to keep' : 'Paste server Bearer key', 'aria-label': 'Self-hosted model server API key', disabled: serverSaving });
    const sendModelInput = h('input', { type: 'checkbox', checked: ollama && serverConfig.send_model === true, 'aria-label': 'Send model ID in request body', disabled: serverSaving || !ollama });
    const modelIdInput = h('input', { type: 'text', maxlength: '200', autocomplete: 'off', placeholder: 'e.g. qwen3.6:35b', 'aria-label': 'Manual model ID', disabled: serverSaving });
    const modelNameInput = h('input', { type: 'text', maxlength: '120', autocomplete: 'off', placeholder: 'Optional display name', 'aria-label': 'Optional model display name', disabled: serverSaving });
    const availableModels = catalogModels();
    const hideCatalogFailure = ollama && catalogUnavailable;
    const protocolHelp = note(ollama
      ? 'Ollama /api/chat uses Bearer auth, Bypass-Tunnel-Reminder: 1, User-Agent: curl/8.0, JSON messages, stream:false and options.num_predict. The model field is omitted unless enabled above.'
      : 'OpenAI-compatible servers use their standard chat-completions request format and include the selected model.');
    const catalogDiscoveryNote = note(ollama
      ? 'Ollama /api/chat does not need /models discovery. Manually added entries remain available if catalog discovery fails.'
      : 'Refresh the catalog to inspect server-discovered models; manually added entries remain available too.');
    const catalogFailureNote = note('Catalog discovery is unavailable for this /api/chat endpoint; your manually added model list is still usable.');
    catalogFailureNote.hidden = !hideCatalogFailure;
    return h('div', { class: 'open-model-body' },
      h('section', { class: 'open-model-server-config', 'aria-label': 'Self-hosted model server settings' },
        h('b', {}, 'Your model server'),
        note('Configure your own hosted model directly in this app. Endpoint, protocol and the Bearer key are stored in encrypted app-local storage; the key is never placed in chat or local settings. Changing the endpoint clears the saved key unless you enter a replacement.'),
        h('label', { class: 'open-model-server-field' }, h('span', {}, 'Server protocol'), protocolInput),
        h('label', { class: 'open-model-server-field' }, endpointLabel, urlInput),
        h('label', { class: 'open-model-server-field' }, h('span', {}, 'Bearer API key'), keyInput),
        h('label', { class: 'open-model-server-option' }, sendModelInput, h('span', {}, 'Include the model ID in the /api/chat body (optional)')),
        protocolHelp,
        h('p', { class: 'open-model-server-status', role: 'status' }, serverConfig.has_key ? 'App key saved securely on this phone.' : 'No app-specific server key saved.'),
        h('div', { class: 'open-model-buttons' },
          h('button', { class: 'btn ghost', type: 'button', disabled: serverSaving, on: { click: () => saveServer(urlInput.value, keyInput.value, protocolInput.value, sendModelInput.checked) } }, serverSaving ? 'Saving…' : 'Save server'),
          serverConfig.has_key ? h('button', { class: 'btn ghost', type: 'button', disabled: serverSaving, on: { click: clearServerKey } }, 'Remove saved key') : null,
          h('button', { class: 'btn ghost', type: 'button', disabled: serverSaving, on: { click: () => refresh() } }, 'Refresh catalog')),
        h('div', { class: 'open-model-manual-form' },
          h('b', {}, 'Add a model ID manually'),
          note('The model list is stored only in this app. Adding a model first validates and saves the endpoint/protocol/key above.'),
          h('label', { class: 'open-model-server-field' }, h('span', {}, 'Model ID (required)'), modelIdInput),
          h('label', { class: 'open-model-server-field' }, h('span', {}, 'Display name (optional)'), modelNameInput),
          h('button', { class: 'btn pri', type: 'button', disabled: serverSaving, on: { click: () => addManualModel(modelIdInput.value, modelNameInput.value, urlInput.value, keyInput.value, protocolInput.value, sendModelInput.checked) } }, serverSaving ? 'Saving…' : 'Add model locally'),
          manualActionMessage ? h('p', { class: 'open-model-server-status', role: 'status' }, manualActionMessage) : null)),
      catalogDiscoveryNote,
      !hideCatalogFailure && error ? h('p', { class: 'open-model-error', role: 'alert', 'data-catalog-failure': String(catalogUnavailable) }, error) : null,
      !hideCatalogFailure && serverError ? h('p', { class: 'open-model-error', role: 'alert', 'data-catalog-failure': String(catalogUnavailable) }, serverError) : null,
      catalogFailureNote,
      availableModels.length ? h('div', { class: 'open-model-list' }, availableModels.map(m => modelRow(m, 'api'))) : !listed ? note(ollama ? 'Add one or more model IDs below, then select one from the local list.' : 'Refresh to inspect available server models or add a model ID manually.') : note(ollama ? 'No manual models added yet. Add the model ID your server expects.' : 'No Open Models returned. Check the server connection or add a model ID manually.')
    );
  }
  function mount(el) { host = el; render(); }
  return { mount, render, refresh, snapshot, offlineSnapshot, voiceReady, webSearchEnabled, thinkingEnabled, setThinking, ensureThinkingSearch, setExpanded, isExpanded: () => expanded, valid, setBackend, setModel, importModel, loadModel, unloadModel, deleteModel, saveServer, clearServerKey, addManualModel, removeManualModel,
    isMode, isOffline, getState: () => ({ models: catalogModels().slice(), device: { ...device }, loaded, busy, importing, error, serverError, catalogUnavailable, serverConfig: { ...serverConfig }, listed }) };
})();
