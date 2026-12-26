'use strict';
/* 00-android-bridge.js : only active inside the Android app (window.AdarshNative is injected by the WebView).
   In a normal browser this file does nothing, so the same build still works with the HTTP backend or the demo.
   Messages go straight to the embedded Python engine: no localhost server. */
(function () {
  const N = window.AdarshNative;
  if (!N) return;

  /* Remote bearer tokens are Android-keystore values, not WebView localStorage values. */
  window.AdarshConnection = {
    getToken() { try { return String(N.backendToken ? N.backendToken() : ''); } catch (e) { return ''; } },
    saveToken(value) { try { return JSON.parse(N.saveBackendToken(String(value || ''))).ok === true; } catch (e) { return false; } },
    removeToken() { try { return JSON.parse(N.deleteBackendToken ? N.deleteBackendToken() : '{"ok":false}').ok === true; } catch (e) { return false; } }
  };

  const pending = {};
  let seq = 0;

  /* called by Kotlin when the engine finished: (id, jsonString) or (id, null, errorString) */
  window.__adarshResult = function (id, json, err) {
    const p = pending[id]; if (!p) return;
    delete pending[id];
    if (err) return p.rej(new Error(err));
    try { p.res(JSON.parse(json)); } catch (e) { p.rej(new Error('The engine returned something unreadable.')); }
  };
  window.__adarshProgress = function (id, text) {
    const p = pending[id];
    if (p && p.onProgress && text) {
      try { p.onProgress(text); } catch (e) { /* A view callback must not break native delivery. */ }
    }
  };

  /* Voice typing: Android's SpeechRecognizer behind the same interface STT uses for platform dictation
     (onPartial / onFinal / onState / start / stop). The WebView itself has no Web Speech API. */
  if (N.speechStart) {
    const L = { partial: [], final: [], state: [] };
    let startWait = null;
    const on = (k, f) => { L[k].push(f); return () => { L[k] = L[k].filter(x => x !== f); }; };
    window.__adarshSpeech = function (type, text) {
      if (type === 'started') { if (startWait) { startWait.res(); startWait = null; } return; }
      if (type === 'error') { if (startWait) { startWait.rej({ code: text }); startWait = null; } else L.state.forEach(f => f({ state: 'idle', reason: 'error', message: text })); return; }
      if (startWait) { startWait.res(); startWait = null; }
      if (type === 'partial') L.partial.forEach(f => f({ text }));
      else if (type === 'final') L.final.forEach(f => f({ text }));
      else if (type === 'processing') L.state.forEach(f => f({ state: 'processing', reason: 'processing' }));
      else if (type === 'state') L.state.forEach(f => f({ state: 'idle', reason: text }));
    };
    window.__adarshDictation = {
      onPartial: (f) => on('partial', f), onFinal: (f) => on('final', f), onState: (f) => on('state', f),
      start: (options = {}) => new Promise((res, rej) => {
        startWait = { res, rej };
        setTimeout(() => { if (startWait) { startWait.rej({ code: 'timeout' }); startWait = null; } }, 15000);  // permission dialog counts
        const offlineOnly = options && options.offlineOnly === true;
        const useBnr = !offlineOnly && !!(typeof S !== 'undefined' && S.settings && S.settings.bnr);
        try { N.speechStart((typeof S !== 'undefined' && S.settings && S.settings.lang) || 'en-IN', useBnr, (typeof S !== 'undefined' && S.settings && S.settings.bnrFunctionId) || '', offlineOnly); } catch (e) { startWait = null; rej({ code: 'unavailable' }); }
      }),
      stop: () => { try { N.speechStop(); } catch (e) {} return Promise.resolve(); }
    };
  }

  /* short engine jobs (natural voice): no foreground-service notification */
  const quiet = (req, ms, signal) => new Promise((res, rej) => {
    const id = 'q' + (++seq) + '_' + Date.now();
    let t;
    let settled = false;
    const cleanup = () => { clearTimeout(t); if (signal) signal.removeEventListener('abort', abort); };
    const finish = (fn, value) => { if (settled) return; settled = true; delete pending[id]; cleanup(); fn(value); };
    const abort = () => { if (settled) return; try { N.cancel(id); } catch (e) {} finish(rej, new DOMException('Aborted', 'AbortError')); };
    pending[id] = { res: v => finish(res, v), rej: e => finish(rej, e) };
    t = setTimeout(() => { if (!pending[id]) return; try { N.cancel(id); } catch (e) {} finish(rej, new Error('timeout')); }, ms || 30000);
    if (signal && signal.aborted) { abort(); return; }
    if (signal) signal.addEventListener('abort', abort, { once: true });
    try { (N.sendQuiet || N.send).call(N, id, JSON.stringify(req)); } catch (e) { finish(rej, e); }
  });
  const nativeJob = (method, ...args) => new Promise((res, rej) => {
    const id = 'c' + (++seq) + '_' + Date.now();
    const t = setTimeout(() => { if (pending[id]) { delete pending[id]; rej(new Error('Controller request timeout')); } }, 20000);
    pending[id] = { res: v => { clearTimeout(t); res(v); }, rej: e => { clearTimeout(t); rej(e); } };
    try { N[method](id, ...args); } catch (e) { clearTimeout(t); delete pending[id]; rej(new Error('Controller bridge unavailable')); }
  });
  /* Native account/login and packet-review dialogs wait for the actual user, not a 20s Controller timer. */
  const socialJob = (method, ...args) => new Promise((res, rej) => {
    if (typeof N[method] !== 'function') return rej(new Error('Content accounts need a newer Android app.'));
    const id = 's' + (++seq) + '_' + Date.now();
    pending[id] = { res, rej };
    try { N[method](id, ...args); } catch (e) { delete pending[id]; rej(new Error('Account bridge unavailable.')); }
  });
  /* Open Models management is not a Controller request: picking/importing a large GGUF can
     legitimately take minutes. Keep this timeout and cancellation policy separate so the
     Controller bridge retains its short request behavior. */
  const openModelsJob = (value) => new Promise((res, rej) => {
    const id = 'm' + (++seq) + '_' + Date.now();
    const op = value && value.op;
    const timeout = op === 'import' ? 30 * 60 * 1000 : op === 'load' ? 10 * 60 * 1000 : op === 'reference_search' ? 20 * 1000 : 2 * 60 * 1000;
    const timeoutError = () => {
      if (!pending[id]) return;
      delete pending[id];
      try { if (typeof N.cancel === 'function') N.cancel(id); } catch (e) {}
      rej(new Error('Open Models operation timed out.'));
    };
    const t = setTimeout(timeoutError, timeout);
    pending[id] = { res: v => { clearTimeout(t); res(v); }, rej: e => { clearTimeout(t); rej(e); } };
    try { N.openModels(id, JSON.stringify(value)); }
    catch (e) { clearTimeout(t); delete pending[id]; rej(new Error('Open Models bridge unavailable')); }
  });
  window.ADARSH_BACKEND = {
    native: true,
    /* {type:'audio', file} | {type:'error', error} */
    tts(req, ms, signal) { return quiet({ tts: req }, ms, signal); },
    /* API usage screen: local counters only, no model call, no foreground service */
    usage() { return quiet({ usage: true }, 15000); },
    controllerStatus() { try { return JSON.parse(N.controllerStatus()); } catch (e) { return { linked: false, revision: 0 }; } },
    controllerPair(code) { return nativeJob('controllerPair', code); },
    controllerSync() { return nativeJob('controllerSync'); },
    controllerAssistantRead() { return nativeJob('controllerAssistantRead'); },
    controllerAssistantUpdate(change) {
      if (!change || typeof change !== 'object' || Array.isArray(change)) return Promise.reject(new Error('Invalid Controller change.'));
      let payload;
      try { payload = JSON.stringify(change); } catch (e) { return Promise.reject(new Error('Invalid Controller change.')); }
      if (typeof payload !== 'string') return Promise.reject(new Error('Invalid Controller change.'));
      return nativeJob('controllerAssistantUpdate', payload);
    },
    /* Phone control is Android-only and deliberately optional so browser sessions and old APKs stay usable. */
    phoneControlStatus() {
      try { return typeof N.phoneControlStatus === 'function' ? JSON.parse(N.phoneControlStatus()) : { ok: false, supported: false, active: false }; }
      catch (e) { return { ok: false, supported: false, active: false, error: 'Phone control is unavailable.' }; }
    },
    phoneControlSettings() {
      try { return typeof N.phoneControlSettings === 'function' ? JSON.parse(N.phoneControlSettings()) : { ok: false, supported: false, enabled: false }; }
      catch (e) { return { ok: false, supported: false, enabled: false, error: 'Phone control settings are unavailable.' }; }
    },
    phoneControlStart(config) {
      if (typeof N.phoneControlStart !== 'function') return Promise.reject(new Error('Phone control needs a newer Android app.'));
      if (!config || typeof config !== 'object' || Array.isArray(config)) return Promise.reject(new Error('Invalid phone-control request.'));
      let payload;
      try { payload = JSON.stringify(config); } catch (e) { return Promise.reject(new Error('Invalid phone-control request.')); }
      return nativeJob('phoneControlStart', payload);
    },
    phoneControlStop() {
      try { return typeof N.phoneControlStop === 'function' ? JSON.parse(N.phoneControlStop()) : { ok: false, supported: false, active: false }; }
      catch (e) { return { ok: false, supported: false, active: false, error: 'Phone control stop is unavailable.' }; }
    },
    /* Open Models management is a native-only file/model lifecycle operation. API catalog reads stay quiet. */
    openModels(op) {
      const value = op && typeof op === 'object' ? op : {};
      if (value.backend === 'offline') {
        if (typeof N.openModels !== 'function') return Promise.reject(new Error('Offline Open Models is unavailable on this Android app version.'));
        return openModelsJob(value);
      }
      return quiet({ open_models: value }, 30000);
    },
    /* The secret is sent only to the trusted native bridge and never serialized into app settings or chat requests. */
    openModelsServerStatus() {
      try { return N.openModelsServerStatus ? JSON.parse(N.openModelsServerStatus()) : { ok: false, available: false, base_url: '', has_key: false, protocol: 'openai', send_model: false }; }
      catch (_) { return { ok: false, available: false, base_url: '', has_key: false, protocol: 'openai', send_model: false }; }
    },
    openModelsServerSave(endpoint, key, protocol, sendModel) { return nativeJob('openModelsServerSave', String(endpoint || ''), String(key || ''), String(protocol || 'openai'), sendModel === true); },
    openModelsServerClearKey() { return nativeJob('openModelsServerClearKey'); },
    qwenKeyStatus() {
      try { return N.qwenKeyStatus ? JSON.parse(N.qwenKeyStatus()) : { ok: false, models: {} }; }
      catch (_) { return { ok: false, models: {} }; }
    },
    qwenKeySave(model, key) {
      const value = String(key || '');
      if (value.length > 4096 || /[\u0000-\u001f\u007f]/.test(value)) return Promise.reject(new Error('Qwen API key must be at most 4096 characters and contain no control characters.'));
      return nativeJob('qwenKeySave', String(model || ''), value);
    },
    qwenKeyClear(model) { return nativeJob('qwenKeyClear', String(model || '')); },
    socialCall(op) { return socialJob('socialCall', JSON.stringify(op || { op: 'status' })); },
    socialConnect(platform) { return socialJob('socialConnect', String(platform || '')); },
    socialDisconnect(platform) { return socialJob('socialDisconnect', String(platform || '')); },
    socialReview(actionId) { return socialJob('socialReview', String(actionId || '')); },
    status() { try { return JSON.parse(N.status()); } catch (e) { return { ready: false }; } },
    send(req, o) {
      return new Promise((res, rej) => {
        const signal = o && o.signal;
        if (signal && signal.aborted) return rej(new DOMException('Aborted', 'AbortError'));
        const id = 'r' + (++seq) + '_' + Date.now();
        const cleanup = () => { if (signal) signal.removeEventListener('abort', stop); };
        const stop = () => {
          if (!pending[id]) return;
          delete pending[id]; cleanup(); try { N.cancel(id); } catch (e) {}
          rej(new DOMException('Aborted', 'AbortError'));
        };
        pending[id] = { res: v => { cleanup(); res(v); }, rej: e => { cleanup(); rej(e); }, onProgress: o && o.onProgress };
        if (signal) signal.addEventListener('abort', stop, { once: true });
        /* attachments are not understood by the engine yet; do not push large data URLs across the bridge */
        const slim = Object.assign({}, req, { attachments: (req.attachments || []).map(a => ({ name: a.name, kind: a.kind, type: a.type, size: a.size })) });
        try { N.send(id, JSON.stringify(slim)); }
        catch (e) { delete pending[id]; cleanup(); rej(new Error('Could not reach the on-device engine.')); }
      });
    },
    offlineSearch(query, o) {
      const q = String(query || '').trim();
      if (q.length < 2 || q.length > 500) return Promise.reject(new Error('Offline search query must be 2..500 characters.'));
      return quiet({ offline_search: { query: q } }, 30000, o && o.signal);
    },
    /* Website Builder: plan/generate/revise use the Website model route (progress + Stop); everything else is local file work */
    site(op, o) {
      if (['plan', 'generate', 'revise'].includes(op && op.op)) return this.send({ site: op }, o);
      return quiet({ site: op }, 30000);
    },
    /* lessons: quick synchronous file work on the device (no model call) */
    lessons(op) { try { return Promise.resolve(JSON.parse(N.lessons(JSON.stringify(op)))); } catch (e) { return Promise.resolve({ ok: false, error: 'Lessons nahi khule.' }); } },
    ping: async () => {
      /* Python (Chaquopy) needs a few seconds to start after the app opens: report "starting" so the UI asks again
         instead of showing Offline for good. A real start error, or no API key at all, gets its own label. */
      try {
        const s = JSON.parse(N.status());
        if (!s.ready) return s.error ? { ok: false, label: 'Engine error', error: s.error } : { ok: false, starting: true, label: 'Engine starting…' };
        const p = s.providers || {}, core = Object.values(p).some(Boolean);
        if (!core) return { ok: false, label: 'No API keys', hint: 'ADARSH Controller ke Keys & settings mein provider key set karo.' };
        return { ok: true, label: 'On-device engine', providers: p };
      } catch (e) { return { ok: false, starting: true, label: 'Engine starting…' }; }
    }
  };

})();
