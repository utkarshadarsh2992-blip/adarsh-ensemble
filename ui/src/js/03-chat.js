'use strict';
/* 03-chat.js : chat screen, composer, send pipeline, side-effects of structured replies */

const Chat = (() => {
  let thread, col, ta, sendBtn, voiceBtn, micBtn, atts, openModelsEl, titleEl, statusEl, hdrEl, modeBtn, modeMenuBtn, modeTop, composerRow, thinkBtn, jump, callsBtn, callsEl;
  let callRows = [];   // this answer's model calls: {stage, model, state: run|ok|fail|dead|stop, why, secs, asked}
  let busy = false, ctl = null, pending = [], thinkEl = null, openDeltaFollow = false, lastRenderNear = true;
  let requestSeq = 0;
  const thumbs = new Map(); // attachment id -> object URL (session only)
  const typedReplies = new WeakMap(); // transient UI state only; the complete answer remains in S.chats
  let displayedChatId = null, openedByUser = false;
  let copyPill = null, copyAnchor = null, copyValue = '';
  const MAX_REPLY_BYTES = 256 * 1024;
  const replyBytes = (v) => { try { return new TextEncoder().encode(JSON.stringify(v)).length; } catch (e) { return Infinity; } };
  function capReply(reply) {
    // A generated PDF is bytes, not text: it is kept out of the size caps below (a truncated base64 is a broken file).
    const pdfKeep = reply && typeof reply === 'object' && reply.pdf ? reply.pdf : null;
    if (pdfKeep) { reply = Object.assign({}, reply); delete reply.pdf; }
    let omitted = false;
    const copy = (v) => {
      if (typeof v === 'string') return v.length > 12000 ? (omitted = true, v.slice(0, 12000) + '…') : v;
      if (Array.isArray(v)) return v.length > 100 ? (omitted = true, v.slice(0, 100).map(copy)) : v.map(copy);
      if (v && typeof v === 'object') return Object.fromEntries(Object.entries(v).map(([k, x]) => [k, copy(x)]));
      return v;
    };
    let out = copy(reply);
    const detailKeys = ['council', 'calls', 'steps', 'thinkLines', 'notes', 'prompt', 'output', 'draft', 'questions', 'patterns', 'stages'];
    for (const k of detailKeys) if (replyBytes(out) > MAX_REPLY_BYTES && out && Object.prototype.hasOwnProperty.call(out, k)) { delete out[k]; omitted = true; }
    const shrink = (v) => {
      if (typeof v === 'string') return v.length > 512 ? (omitted = true, v.slice(0, Math.max(256, Math.floor(v.length / 2))) + '…') : v;
      if (Array.isArray(v)) return v.length > 8 ? (omitted = true, v.slice(0, Math.max(1, Math.floor(v.length / 2))).map(shrink)) : v.map(shrink);
      if (v && typeof v === 'object') return Object.fromEntries(Object.entries(v).map(([k, x]) => [k, shrink(x)]));
      return v;
    };
    for (let i = 0; replyBytes(out) > MAX_REPLY_BYTES && i < 8; i++) out = shrink(out);
    if (replyBytes(out) > MAX_REPLY_BYTES) { out = { type: 'text', text: 'Jawab bahut bada tha, details hata di.' }; omitted = true; }
    if (omitted && out && typeof out === 'object') out._detailsOmitted = true;
    if (pdfKeep && out && typeof out === 'object') out.pdf = pdfKeep;
    return out;
  }
  const OPEN_MODEL_META_MAX = 160;
  const boundedMetaText = (value) => typeof value === 'string' && value.trim() ? value.trim().slice(0, OPEN_MODEL_META_MAX) : '';
  function splitOpenReasoning(value, explicitReasoning = '') {
    const source = String(value || ''), lower = source.toLowerCase();
    let answer = '', tagged = '', at = 0, thinking = false;
    while (at < source.length) {
      if (!thinking) {
        const start = lower.indexOf('<think>', at);
        if (start < 0) {
          let tail = source.length;
          const marker = '<think>';
          for (let n = 1; n < marker.length && n <= source.length - at; n++) {
            if (lower.endsWith(marker.slice(0, n))) { tail = source.length - n; break; }
          }
          answer += source.slice(at, tail);
          break;
        }
        answer += source.slice(at, start);
        at = start + 7; thinking = true;
      } else {
        const end = lower.indexOf('</think>', at);
        if (end < 0) { tagged += source.slice(at); break; }
        tagged += source.slice(at, end);
        at = end + 8; thinking = false;
      }
    }
    const reasonParts = [String(explicitReasoning || '').trim(), tagged.trim()].filter(Boolean);
    return { answer, reasoning: reasonParts.join('\n\n') };
  }
  function openReasoningEl(reasoning) {
    return h('details', { class: 'open-reasoning', open: true }, h('summary', {}, 'Thinking'), md(reasoning));
  }
  function safeOpenModelMeta(value) {
    if (!value || typeof value !== 'object' || Array.isArray(value)) return null;
    const out = {};
    ['backend', 'model', 'name', 'provider', 'remote_model'].forEach(k => {
      const v = boundedMetaText(value[k]);
      if (v) out[k] = v;
    });
    if (out.backend !== 'offline' && out.backend !== 'api') return null;
    if (Number.isFinite(Number(value.bytes)) && Number(value.bytes) >= 0) out.bytes = Math.min(1e12, Math.floor(Number(value.bytes)));
    return Object.keys(out).length > 1 ? out : null;
  }
  function safeOpenCalls(value) {
    if (!Array.isArray(value)) return null;
    const out = value.slice(0, 40).map(call => {
      if (!call || typeof call !== 'object' || Array.isArray(call)) return null;
      const item = {};
      ['stage', 'model', 'asked'].forEach(k => { const v = boundedMetaText(call[k]); if (v) item[k] = v; });
      if (typeof call.ok === 'boolean') item.ok = call.ok;
      if (Number.isFinite(Number(call.secs))) item.secs = Math.max(0, Math.min(86400, Number(call.secs)));
      if (Array.isArray(call.fails)) item.fails = call.fails.slice(0, 8).filter(x => typeof x === 'string').map(x => x.slice(0, 240));
      return Object.keys(item).length ? item : null;
    }).filter(Boolean);
    return out.length ? out : null;
  }
  function safeOpenReply(reply, localOnly, backend, showThinking = false) {
    const split = splitOpenReasoning(String(reply.text || speechOf(reply) || '').slice(0, 12000), reply.reasoning);
    const out = { type: 'text', text: split.answer.slice(0, 12000), localOnly: !!localOnly, openModelsBackend: backend || '' };
    if (localOnly && backend === 'offline' && showThinking && split.reasoning) out.reasoning = split.reasoning.slice(0, 12000);
    const model = safeOpenModelMeta(reply.openModel);
    if (model) out.openModel = model;
    if (Array.isArray(reply.steps)) out.steps = reply.steps.slice(0, 40).filter(x => typeof x === 'string').map(x => x.slice(0, 240));
    if (typeof reply.incomplete === 'boolean') out.incomplete = reply.incomplete;
    if (reply.incomplete_reason === 'context' || reply.incomplete_reason === 'output') out.incompleteReason = reply.incomplete_reason;
    if (Array.isArray(reply.sources)) out.sources = reply.sources.slice(0, 8).map(s => {
      if (!s || typeof s !== 'object') return null;
      const url = safeSourceUrl(String(s.url || '').slice(0, 1000));
      return url ? { url, title: String(s.title || url).slice(0, 160) } : null;
    }).filter(Boolean);
    const calls = safeOpenCalls(reply.calls); if (calls) out.calls = calls;
    return out;
  }
  function throwReplyError(value) {
    const item = Array.isArray(value) ? value.find(x => x && typeof x === 'object' && x.ok === false) : value;
    if (!item || typeof item !== 'object' || item.ok !== false) return;
    const code = typeof item.code === 'string' && item.code.trim() ? item.code.trim().slice(0, 80) : 'request_failed';
    const detail = typeof item.error === 'string' && item.error.trim() ? item.error.trim().slice(0, 220) : 'The API request was rejected.';
    throw new Error('Open Models API error (' + code + '): ' + detail);
  }

  const cur = () => S.chats.find(c => c.id === S.cur);
  function newChat() {
    const c0 = cur(); if (c0 && !c0.msgs.length) return c0;
    const c = { id: uid('c'), title: 'New chat', ts: Date.now(), msgs: [] };
    S.chats.unshift(c); S.cur = c.id; save(); return c;
  }
  function open(id) { openedByUser = S.cur !== id || displayedChatId !== id; S.cur = id; save(); App.show('chat'); renderThread(); }
  function remove(id) {
    const i = S.chats.findIndex(c => c.id === id); if (i < 0) return;
    const [gone] = S.chats.splice(i, 1);
    if (S.cur === id) S.cur = S.chats[0] ? S.chats[0].id : null;
    save(); renderThread(); Bus.emit('chats:changed');
    toast('Chat deleted', { action: () => { S.chats.splice(i, 0, gone); save(); Bus.emit('chats:changed'); renderThread(); } });
  }

  /* ---------- build ---------- */
  function mount(root) {
    titleEl = h('h1', { class: 'wm' }, 'ADARSH');
    statusEl = h('span', { class: 'status', role: 'button', title: 'Engine dobara check karne ko tap karo', on: { click: () => Backend.refresh() } }, h('i'), h('span', {}, ''));
    callsBtn = ibtn('search2', 'Model calls dikhao', toggleCalls, 'calls');
    hdrEl = h('header', { class: 'hdr pad' }, ibtn('menu', 'Open menu', () => App.drawer(true)), h('div', { class: 'ttl' }, titleEl, statusEl),
      h('div', { class: 'hdr-r' }, callsBtn, ibtn('globe', 'Open news', () => App.show('news'), 'news-open'), ibtn('edit', 'New chat', () => { newChat(); renderThread(); ta.focus(); })));
    thread = h('div', { class: 'scroll thread pad', on: { scroll: onScroll, click: onThreadClick } }, col = h('div', { class: 'col' }));
    /* the moment the user takes the scroll, stop following: no fight between the finger and the ease */
    ['wheel', 'touchstart', 'pointerdown', 'keydown'].forEach(t => thread.addEventListener(t, stopFollowing, { passive: true }));
    ta = h('textarea', { rows: 1, placeholder: Modes.current().placeholder, 'aria-label': 'Message', on: { input: onInput, keydown: onKey, paste: onPaste } });
    atts = h('div', { class: 'atts' });
    openModelsEl = h('div', { class: 'open-model-host', hidden: true });
    if (typeof OpenModels !== 'undefined') OpenModels.mount(openModelsEl);
    drawAtts();
    micBtn = h('button', { class: 'circ mic', 'aria-label': 'Dictate', on: { click: dictate } }, icon('mic'));
    sendBtn = h('button', { class: 'circ send', 'aria-label': 'Send', hidden: true, on: { click: () => (busy ? stop() : submit()) } }, icon('send'));
    voiceBtn = h('button', { class: 'circ voicebtn', 'aria-label': 'Voice mode', on: { click: () => { if (Modes.current().id === 'open_models') return toast('Voice mode is unavailable for Open Models.'); Voice.open(); } } }, icon('voice'));
    const plus = h('button', { class: 'circ plus', 'aria-label': 'Add', on: { click: addSheet } }, icon('plus'));
    modeBtn = h('button', { class: 'modebtn', 'aria-expanded': 'false', on: { click: () => {
      if (Modes.current().id === 'open_models') OpenModels.setExpanded(!OpenModels.isExpanded());
      else Modes.open(modeBtn);
    } } });
    modeMenuBtn = h('button', { class: 'mode-switch-btn', type: 'button', hidden: true, 'aria-label': 'Change mode', 'aria-haspopup': 'menu', 'aria-expanded': 'false', on: { click: () => Modes.open(modeMenuBtn) } }, icon('caret', 's'));
    thinkBtn = h('button', { class: 'composer-tool think-tool', type: 'button', hidden: true, 'aria-label': 'Show local model reasoning', on: { click: () => OpenModels.setThinking(!OpenModels.thinkingEnabled()) } }, icon('brain', 's'), h('span', {}, 'Think'));
    modeTop = h('div', { class: 'box-top', hidden: true }, modeBtn, modeMenuBtn);
    composerRow = h('div', { class: 'row' }, plus, thinkBtn, h('span', { class: 'sp' }), modeBtn, micBtn, sendBtn, voiceBtn);
    drawMode();
    jump = h('button', { class: 'jump', 'aria-label': 'Scroll to latest', on: { click: () => thread.scrollTo({ top: thread.scrollHeight, behavior: 'smooth' }) } }, icon('arrowdown', 's'));
    callsEl = h('div', { class: 'mcalls', hidden: true });
    root.append(hdrEl, thread,
      h('div', { class: 'dock pad' }, jump, callsEl,
        h('div', { class: 'box' }, modeTop, openModelsEl, atts, ta, composerRow)));
    Bus.on('ask:answer', onAsk); Bus.on('approve:decide', onApprove);
    Bus.on('memory:undo', ({ msg }) => { const r = msg.reply; S.memories = S.memories.filter(m => m.id !== r.memId); r.gone = true; save(); });
    Bus.on('task:undo', ({ msg }) => { const r = msg.reply; S.tasks = S.tasks.filter(t => t.id !== r.taskId); r.gone = true; save(); });
    Bus.on('mission:action', onMission);
    Bus.on('backend:status', setStatus);
    Bus.on('open-models:changed', drawMode);
    Bus.on('calls:changed', () => { drawCalls(); renderThread(); });
    Bus.on('mode:changed', onMode);
    Bus.on('std:changed', drawMode);
    Bus.on('main-model:changed', drawMode);
    renderThread(); drawCalls();
  }
  function drawMode() {
    const m = Modes.current();
    const openConfig = m.id === 'open_models' ? OpenModels.snapshot() : null;
    const openLabel = openConfig ? 'Open Models · ' + (openConfig.backend === 'offline' ? 'Offline' : 'API / server') : '';
    const openModelsMode = m.id === 'open_models';
    modeBtn.replaceChildren(icon(m.ic, 's'), h('span', { class: 'mn' }, openLabel || Modes.label(m)), openModelsMode ? null : icon('caret', 's'));
    modeBtn.classList.toggle('on', m.id !== 'standard');
    modeBtn.classList.toggle('open-model-mode', openModelsMode);
    if (modeTop && composerRow) {
      if (openModelsMode) {
        modeTop.hidden = false; modeTop.append(modeBtn, modeMenuBtn); modeMenuBtn.hidden = false;
        modeBtn.setAttribute('aria-label', 'Open or close Open Models controls');
        modeBtn.setAttribute('aria-expanded', String(OpenModels.isExpanded()));
        modeMenuBtn.setAttribute('aria-label', 'Change mode');
      } else {
        modeTop.hidden = true; modeMenuBtn.hidden = true; modeBtn.setAttribute('aria-label', 'Model: ' + Modes.label(m) + '. Change provider or model');
        modeBtn.setAttribute('aria-expanded', 'false'); composerRow.insertBefore(modeBtn, micBtn);
      }
    }
    const localOpen = !!(openConfig && openConfig.backend === 'offline');
    if (localOpen) OpenModels.ensureThinkingSearch();
    if (thinkBtn) {
      thinkBtn.hidden = !localOpen;
      thinkBtn.setAttribute('aria-pressed', String(localOpen && OpenModels.thinkingEnabled()));
      thinkBtn.title = localOpen ? (OpenModels.thinkingEnabled() ? 'Local reasoning is visible' : 'Local reasoning is hidden') : '';
    }
    if (typeof OpenModels !== 'undefined') OpenModels.render();
    if (voiceBtn) {
      const localVoice = m.id === 'open_models' && OpenModels.snapshot().backend === 'offline';
      voiceBtn.hidden = m.id === 'open_models' && !localVoice;
      voiceBtn.disabled = m.id === 'open_models' && !OpenModels.voiceReady();
      voiceBtn.title = m.id === 'open_models' ? (OpenModels.voiceReady() ? 'Talk to the loaded Offline model' : 'Load the selected Offline model first') : 'Voice mode';
    }
    if (ta) ta.placeholder = m.placeholder;
  }
  function onMode() { drawMode(); const c = cur(); if (!c || !c.msgs.length) renderThread(); }
  function onScroll() {
    const away = thread.scrollHeight - thread.scrollTop - thread.clientHeight;
    jump.classList.toggle('show', away > 220); hdrEl.classList.toggle('scrolled', thread.scrollTop > 6);
    hideCopyPill();
  }
  function stopFollowing() {
    if (!thread) return;
    Motion.release(thread);
    openDeltaFollow = false;
    const c = cur(), last = c && c.msgs[c.msgs.length - 1];
    const state = last && typedReplies.get(last);
    if (state) state.follow = false;
  }

  function hideCopyPill() {
    if (copyPill) copyPill.hidden = true;
    copyAnchor = null; copyValue = '';
  }

  function showCopyPill(anchor, value) {
    value = String(value || '');
    if (!anchor || !value.trim()) return hideCopyPill();
    if (copyAnchor === anchor && copyPill && !copyPill.hidden) return hideCopyPill();
    if (!copyPill) {
      copyPill = h('button', { class: 'copy-popover', type: 'button', 'aria-label': 'Copy', on: { click: async () => {
        const ok = await copyText(copyValue);
        hideCopyPill();
        toast(ok ? 'Copied' : 'Copy yahan available nahi');
        if (ok) vibe();
      } } }, icon('copy', 's'), h('span', {}, 'Copy'));
      $('#phone').appendChild(copyPill);
    }
    copyAnchor = anchor; copyValue = value; copyPill.hidden = false;
    const phone = $('#phone'), ar = anchor.getBoundingClientRect(), pr = phone.getBoundingClientRect();
    const pw = phone.clientWidth || 390, ph = phone.clientHeight || 844;
    const left = Math.max(8, Math.min(pw - 84, ar.right - pr.left - 78));
    const below = ar.bottom - pr.top + 7;
    copyPill.style.left = left + 'px';
    copyPill.style.top = (below + 42 <= ph ? below : Math.max(8, ar.top - pr.top - 49)) + 'px';
  }

  function onThreadClick(e) {
    const selected = window.getSelection && window.getSelection();
    if (selected && selected.toString()) return hideCopyPill();
    if (e.target.closest('a, img, video, input, textarea, .cb-copy')) return hideCopyPill();
    const raw = e.target.closest('[data-copy-kind]');
    if (!raw || !thread.contains(raw)) return hideCopyPill();
    const anchor = raw.classList.contains('copy-trigger') ? raw.parentElement.closest('.answer-heading, .mdtable, .copy-list') : raw;
    if (!anchor || anchor.classList.contains('copy-trigger')) return hideCopyPill();
    let value = '';
    if (anchor.dataset.copyKind === 'user') value = anchor.dataset.copyText || '';
    else if (anchor.classList.contains('answer-heading')) value = sectionText(anchor);
    else if (anchor.dataset.copyKind === 'table') value = plainText(anchor);
    else if (anchor.dataset.copyKind === 'list') value = plainText(anchor.querySelector('ul,ol'));
    if (value) { e.preventDefault(); showCopyPill(anchor, value); }
    else hideCopyPill();
  }
  function useStarter(st) {
    ta.value = st.p; onInput();
    if (st.send) submit(); else { ta.focus(); ta.setSelectionRange(ta.value.length, ta.value.length); }
  }
  function setStatus(s) {
    statusEl.className = 'status' + (s.demo ? ' demo' : ''); statusEl.lastChild.textContent = s.label;
    statusEl.firstChild.style.background = s.ok === false ? 'var(--bad)' : '';
    statusEl.title = s.hint ? s.hint + ' (tap to check again)' : 'Engine dobara check karne ko tap karo';
    if (s.hint && s.ok === false && s.label !== 'Offline') toast(s.label + ': ' + s.hint);
  }

  /* ---------- thread ---------- */
  /* A re-render (send, Model calls toggle, status change) reuses the DOM node of every message that did not change,
     so nothing blinks, reloads or re-animates; only a genuinely new message gets the soft entry animation. */
  const msgCache = new WeakMap();
  function msgSig(m) {
    let body = '';
    try { body = JSON.stringify(m); } catch (e) { return null; }
    const att = (m.atts || []).map(a => (thumbs.get(a.id) ? 1 : 0)).join('');
    return body + '|' + att;
  }
  /* "Is this the last message" and "Model calls on" only change small parts of a message; patch those in place
     instead of rebuilding (a rebuild re-runs markdown, images and layout, which is the visible flash). */
  function patchMsg(m, node, isLast) {
    const r = m.reply;
    if (!r || m.role === 'user') return;
    const fresh = msgEl(m, isLast);
    const swap = (sel) => {
      const a = node.querySelector(':scope > ' + sel), b = fresh.querySelector(':scope > ' + sel);
      if (a && b) a.replaceWith(b);
      else if (a) a.remove();
      else if (b) {
        const anchor = sel === '.mcalls-msg' ? node.querySelector(':scope > .actions') : null;
        anchor ? anchor.before(b) : node.append(b);
      }
    };
    swap('.mcalls-msg');
    swap('.actions');
  }
  function cachedMsgEl(m, isLast, animateNew) {
    const sig = msgSig(m), hit = msgCache.get(m);
    const flags = (isLast ? 1 : 0) + '|' + (callsOn() ? 1 : 0);
    if (hit && sig !== null && hit.sig === sig) {
      if (hit.flags !== flags) { patchMsg(m, hit.node, isLast); hit.flags = flags; }
      return hit.node;
    }
    const node = msgEl(m, isLast);
    if (!hit && animateNew) {
      node.classList.add('enter');
      node.addEventListener('animationend', (e) => { if (e.target === node) node.classList.remove('enter'); }, { once: true });
    }
    if (sig !== null) msgCache.set(m, { sig, flags, node });
    return node;
  }
  function renderThread() {
    hideCopyPill();
    const c = cur();
    const nextChatId = c ? c.id : null;
    const priorTop = thread.scrollTop;
    /* Only a chat the user opened lands on its end; replies pushed into a new chat keep the normal follow rules. */
    const switching = App.view === 'chat' && displayedChatId !== nextChatId && (openedByUser || displayedChatId === null);
    if (App.view === 'chat') openedByUser = false;
    /* Measure before clearing: an empty column makes every scroll position look like the bottom. */
    const last = c && c.msgs[c.msgs.length - 1], typing = last && typedReplies.get(last);
    const near = switching || thread.scrollHeight - thread.scrollTop - thread.clientHeight < 260 ||
      !!(typing && typing.follow && answerDestination() - priorTop < 260);
    lastRenderNear = near;
    const has = !!(c && c.msgs.length);
    /* Reused message nodes stay attached: detaching and re-adding a node restarts its CSS animations (a visible blink). */
    if (!has || col.classList.contains('empty')) col.textContent = '';
    titleEl.className = has ? '' : 'wm'; titleEl.textContent = has ? (c.title || 'New chat') : 'ADARSH';
    if (!has) {
      const m = Modes.current();
      col.className = 'col empty';
      col.append(h('div', { class: 'hello' }, h('div', { class: 'mark' }, 'A'), h('h2', {}, greeting() + ', ' + (S.settings.name || 'Adarsh')),
        m.hello ? h('p', {}, m.hello) : h('div', { class: 'modetag' }, icon(m.ic, 's'), m.name + ' mode'),
        m.hello ? null : h('p', {}, m.desc),
        h('div', { class: 'starters' }, m.starters.map(st => h('button', { class: 'starter', on: { click: () => useStarter(st) } }, icon(st.ic || m.ic, 's'), h('span', {}, st.t))))));
    } else {
      col.className = 'col';
      const want = [];
      c.msgs.forEach((m, i) => want.push(cachedMsgEl(m, i === c.msgs.length - 1, !switching)));
      if (busy && thinkEl) want.push(thinkEl);
      want.forEach((node, i) => { if (col.children[i] !== node) col.insertBefore(node, col.children[i] || null); });
      while (col.children.length > want.length) col.lastChild.remove();
      c.msgs.forEach((m, i) => {
        const node = want[i];
        const state = typedReplies.get(m);
        if (state && state.full === String((m.reply && m.reply.text) || '')) {
          state.follow = near && App.view === 'chat';
          startTypedReply(m, node, state);
        }
      });
    }
    if (busy && thinkEl && !has) col.append(thinkEl);
    if (App.view === 'chat') displayedChatId = nextChatId;
    /* Clearing the column clamps scrollTop to 0; put it back before any paint, so a re-render never
       flashes the top of the chat and glides down again. A freshly opened chat lands on its end directly. */
    const end = Math.max(0, thread.scrollHeight - thread.clientHeight);
    thread.scrollTop = switching ? end : Math.min(priorTop, end);
    if (near && App.view === 'chat' && !switching) scroll();
  }
  /* Follow the answer itself, never the quiz/fact-check cards that happen to be mounted below it. */
  function answerDestination() {
    const bodies = [...col.querySelectorAll('.msg[data-id] > .prose')];
    const body = bodies[bodies.length - 1];
    const end = Math.max(0, thread.scrollHeight - thread.clientHeight);
    const c = cur(), last = c && c.msgs[c.msgs.length - 1];
    if (!body || !last || last.role === 'user' || !last.reply || last.reply.type !== 'text') return end;
    const bounds = body.getBoundingClientRect(), viewport = thread.getBoundingClientRect();
    if (!bounds.height) return end;
    return Math.max(0, Math.min(end, thread.scrollTop + bounds.bottom - viewport.top - thread.clientHeight + 20));
  }
  const scroll = () => Motion.glide(thread, { to: answerDestination });

  function paintTypedReply(m, state) {
    if (App.view !== 'chat') return;
    const current = [...col.querySelectorAll('.msg[data-id]')].find(el => el.dataset.id === m.id);
    if (!current) return;
    const body = [...current.children].find(el => el.classList.contains('prose'));
    if (!body) return;
    body.replaceWith(renderReply({ ...m.reply, text: state.visible }, { msg: m, redraw: () => {} }));
    if (state.visible === state.full && current.dataset.afterAnswer !== '1') {
      appendAfterAnswer(m, current, { msg: m, redraw: () => renderThread() });
      // Actions stay usable during typing; once the answer is complete, restore the usual cards-then-actions order.
      const actions = [...current.children].find(el => el.classList.contains('actions'));
      if (actions) current.append(actions);
      current.dataset.afterAnswer = '1';
    }
    if (state.follow) scroll();
  }

  function startTypedReply(m, node, state) {
    if (state.rev || state.visible === state.full || !state.full) return;
    const body = [...node.children].find(el => el.classList.contains('prose'));
    if (!body) return;
    state.rev = Motion.reveal(body, { quick: 85, fast: 28, onText: (text) => {
      state.visible = text;
      paintTypedReply(m, state);
    } });
    state.rev.set(state.full);
  }

  function msgEl(m, isLast) {
    if (m.role === 'user') {
      if (m.answer) return h('div', { class: 'msg user' }, h('div', { class: 'ans' }, h('span', { class: 'k' }, 'Your answer'), m.answer.map(a => h('div', {}, h('b', {}, (a.header || 'Q') + ': '), a.answer || 'Skipped'))));
      if (m.decision) return h('div', { class: 'msg user' }, h('div', { class: 'decision ' + m.decision }, icon(m.decision === 'allow' ? 'check' : 'x', 's'), (m.decision === 'allow' ? 'Allowed: ' : 'Denied: ') + (m.title || '')));
      const b = h('div', { class: 'bubble' });
      if (m.atts && m.atts.length) {
        const imgs = m.atts.filter(a => a.kind === 'image' && thumbs.get(a.id)); const rest = m.atts.filter(a => !imgs.includes(a));
        if (imgs.length) b.append(h('div', { class: 'thumbs' }, imgs.map(a => h('img', { src: thumbs.get(a.id), alt: a.name }))));
        rest.forEach(a => b.append(h('div', { class: 'fchip' }, icon('file', 's'), a.name), ' '));
        if (m.text) b.append(h('div', { style: 'margin-top:6px' }, m.text));
      } else b.textContent = m.text;
      b.setAttribute('role', 'button'); b.setAttribute('tabindex', '0'); b.setAttribute('aria-label', 'Copy question');
      b.setAttribute('data-copy-kind', 'user'); b.setAttribute('data-copy-text', m.text || '');
      return h('div', { class: 'msg user' }, b);
    }
    const typed = typedReplies.get(m);
    const answerDone = !typed || typed.visible === typed.full;
    const wrap = h('div', { class: 'msg', 'data-id': m.id });
    const ctx = { msg: m, redraw: () => {
      const n = msgEl(m, isLast); wrap.replaceWith(n);
      const sg = msgSig(m); if (sg !== null) msgCache.set(m, { sig: sg, flags: (isLast ? 1 : 0) + '|' + (callsOn() ? 1 : 0), node: n });
    } };
    const r = m.reply;
    const thought = Council.done(r);
    const openMeta = r.uiMode === 'open_models' && r.openModel;
    if (r.uiMode === 'open_models' && r.localOnly === true && r.openModelsBackend === 'offline' && typeof r.reasoning === 'string' && r.reasoning.trim()) wrap.append(openReasoningEl(r.reasoning));
    if (r.uiMode === 'open_models' && r.incomplete) {
      const status = r.incompleteReason === 'context' ? 'Response incomplete · context window filled.' :
        r.incompleteReason === 'output' ? 'Response incomplete · generation budget reached.' : 'Response stopped before completion.';
      wrap.append(h('p', { class: 'muted open-model-incomplete', role: 'status' }, status));
    }
    if (openMeta) {
      const route = openMeta.backend === 'offline' ? 'Offline' : openMeta.backend === 'api' ? 'API / server' : '';
      const model = openMeta.backend === 'offline' ? (openMeta.name || '') : [openMeta.model, openMeta.remote_model && openMeta.remote_model !== openMeta.model ? '(' + openMeta.remote_model + ')' : ''].filter(Boolean).join(' ');
      if (route && model) wrap.append(h('p', { class: 'muted open-model-actual' }, 'Open Models · ' + route + ' · ' + model));
    }
    if (thought) wrap.append(thought);
    else if (r.type !== 'actions' && r.steps && r.steps.length) wrap.append(h('details', { class: 'steps' }, h('summary', {}, icon('chev', 'chev'), 'Worked through ' + r.steps.length + ' steps'), r.steps.map(s => h('div', { class: 'st-row' }, s))));
    if (callsOn() && r.calls && r.calls.length) {
      const bad = r.calls.filter(c => !c.ok).length;
      wrap.append(h('details', { class: 'steps mcalls-msg' }, h('summary', {}, icon('search2', 's'), 'Model calls: ' + r.calls.length + (bad ? ' · ' + bad + ' fail' : '')),
        h('div', { class: 'mcl' }, r.calls.map(c => callRowEl({ stage: c.stage, model: c.model, asked: c.asked, state: c.ok ? 'ok' : 'fail', secs: c.secs, fails: c.fails }, false)))));
    }
    wrap.append(typed && typed.full === String(r.text || '') ? renderReply({ ...r, text: typed.visible }, ctx) : renderReply(r, ctx));
    const pdfCard = pdfEl(m); if (pdfCard) wrap.append(pdfCard);
    if (r.notes && r.notes.items && r.notes.items.length) wrap.append(notesEl(r.notes));
    if (r.type === 'text' && r.briefing) Briefing.extras(m, ctx).forEach(el => wrap.append(el));
    if (answerDone) appendAfterAnswer(m, wrap, ctx);
    if (!['ask', 'approve', 'memory', 'task', 'image', 'video'].includes(r.type)) wrap.append(actionsEl(m, isLast));
    return wrap;
  }
  function appendAfterAnswer(m, wrap, ctx) {
    const r = m.reply;
    if (r.type === 'text') Learn.extras(m, ctx).forEach(el => wrap.append(el));   /* CHECK, NAYE SHABD, Gehrai mein jao */
    if (r.type === 'text' && r.truth) Usage.extras(m).forEach(el => wrap.append(el));   /* FACT-CHECK */
  }
  /* The report card: name, size and one button. Nothing is written to Downloads until it is pressed. */
  function pdfEl(m) {
    const f = m.reply && m.reply.pdfFile;
    if (!f) return null;
    return h('div', { class: 'pdfcard' }, icon('file', 's'),
      h('span', { class: 't' }, h('b', {}, f.name), h('small', {}, f.kb + ' KB · PDF')),
      h('button', { class: 'btn pri', on: { click: () => downloadPdf(f) } }, 'Download'));
  }
  function downloadPdf(f) {
    const held = PDFS.get(f.id);
    if (!held) return toast('PDF is session me nahi hai · dobara banao');
    if (!window.AdarshNative || !window.AdarshNative.savePdf) return toast('Download sirf Android app me');
    try {
      const out = JSON.parse(window.AdarshNative.savePdf(held.name, held.base64) || '{}');
      toast(out && out.ok ? 'PDF Downloads me: ' + (out.name || held.name) : 'Save fail: ' + ((out && out.message) || 'unknown'));
    } catch (e) { toast('PDF save nahi hua'); }
  }
  function actionsEl(m, isLast) {
    const txt = () => stripMd(speechOf(m.reply)) || '';
    const a = h('div', { class: 'actions' });
    a.append(h('button', { 'aria-label': 'Copy', on: { click: async () => { toast(await copyText(m.reply.text || speechOf(m.reply)) ? 'Copied' : 'Copy yahan available nahi'); } } }, icon('copy', 's')));
    if (TTS.ok() && !(m.localOnly && m.openModelsBackend === 'offline')) a.append(h('button', { 'aria-label': 'Read aloud', on: { click: () => { if (TTS.speaking()) { TTS.stop(); return; } toast('Bol raha hoon… dobara tap = stop'); TTS.speak(m.reply.type === 'text' ? m.reply.text : txt()); } } }, icon('speaker', 's')));
    const sources = replySources(m.reply);
    if (sources.length) a.append(h('button', { 'aria-label': 'Open web sources', title: 'Web sources', on: { click: () => sourceLinksSheet(sources) } }, icon('globe', 's')));
    ['up', 'dn'].forEach(k => a.append(h('button', { 'aria-label': k === 'up' ? 'Good answer' : 'Bad answer', 'aria-pressed': String(m.fb === k), on: { click: (e) => { m.fb = m.fb === k ? null : k; save(); e.currentTarget.parentNode.replaceWith(actionsEl(m, isLast)); Bus.emit('feedback', { id: m.id, fb: m.fb }); if (m.reply && m.reply.master && m.fb) { if (m.fb === 'dn') Lessons.feedbackSheet(); else Lessons.good(m); } } } }, icon(k === 'up' ? 'thumbup' : 'thumbdn', 's'))));
    if (isLast && m.reply.type !== 'actions') a.append(h('button', { 'aria-label': 'Retry', title: 'Retry', on: { click: retry } }, icon('refresh', 's')));
    const used = m.reply && m.reply.uiMode && m.reply.uiMode !== 'standard' ? Modes.get(m.reply.uiMode) : null;
    if (used) a.append(h('span', { class: 'meta', title: 'Answered in ' + used.name + ' mode' }, icon(used.ic, 's'), used.name));
    else if (m.reply && (m.reply.std === '2.9' || m.reply.std === '9.2')) a.append(h('span', { class: 'meta', title: 'Answered in Standard ' + m.reply.std }, icon('sparkle', 's'), m.reply.std));
    return a;
  }
  function replySources(reply) {
    const found = [], seen = new Set();
    const add = (raw, title = '') => {
      const url = safeSourceUrl(String(raw || '').replace(/[.,;:!?]+$/, ''));
      if (!url || seen.has(url)) return;
      seen.add(url);
      let label = String(title || '').trim();
      if (!label || /^https?:\/\//i.test(label)) { try { label = new URL(url).hostname.replace(/^www\./, ''); } catch (_) { label = url; } }
      found.push({ url, title: label });
    };
    for (const key of ['sources', 'references', 'citations']) {
      const rows = reply && reply[key];
      if (Array.isArray(rows)) rows.forEach(row => row && typeof row === 'object' && add(row.url || row.uri, row.title || row.publisher || row.name));
    }
    const parts = reply ? ['text', 'summary', 'question', 'answer', 'pro', 'con', 'verdict'].map(k => reply[k]).filter(v => typeof v === 'string') : [];
    const re = /https?:\/\/[^\s<>()]+/ig;
    for (const part of parts) {
      let match;
      while ((match = re.exec(part))) {
        const lineStart = part.lastIndexOf('\n', match.index - 1) + 1;
        const prefix = part.slice(lineStart, match.index).replace(/^\s*(?:[-*•]\s*)?(?:\[S\d+\]\s*)?/i, '').replace(/\s*[—–-]\s*$/, '').trim();
        add(match[0], prefix);
      }
      re.lastIndex = 0;
    }
    return found.slice(0, 12);
  }
  function sourceLinksSheet(sources) {
    sheet({ title: 'Web sources', tall: true, build(body) {
      sources.forEach((s, i) => body.append(h('div', { class: 'source-row' },
        h('b', {}, String(i + 1)), externalAnchor(s.url, s.title || s.url, { style: 'color:var(--fg)' }),
        externalAnchor(s.url, icon('globe', 's'), { class: 'source-web', 'aria-label': 'Open source on web', title: 'Open source on web' }))));
    } });
  }

  /* ---------- model calls: which model is being asked, and which one failed ---------- */
  const STAGE_NAMES = { architect: 'Architect', judge: 'Judge', stripper: 'Claims', skeptic: 'Skeptic', refine: 'Refiner', classify: 'Question type', guard: 'Guard' };
  function stageName(s) {
    if (!s) return 'Model call';
    if (STAGE_NAMES[s]) return STAGE_NAMES[s];
    const [k, n] = s.split(':');
    if (k === 'panel') return (n || 'draft').replace(/_/g, ' ').replace(/^./, c => c.toUpperCase());
    if (k === 'falsifier') return 'Falsifier ' + (n || '');
    if (k === 'debate') return 'Debate round ' + (n || '');
    if (k === 'review') return (n === 'method' ? 'Method review' : 'Evidence review');
    if (k === 'repair') return 'Format repair ' + (n || '');
    return s.replace(/[:1-9]/g, ' ').trim().replace(/^./, c => c.toUpperCase());
  }
  const secsTxt = (s) => (s == null ? '' : (s >= 10 ? Math.round(s) + 's' : (Math.round(s * 10) / 10) + 's'));
  const callsOn = () => !!S.settings.calls;
  function toggleCalls() {
    S.settings.calls = callsOn() ? 0 : 1; save();
    drawCalls(); renderThread();
    if (callsOn() && !callRows.length) toast('Model calls on: har model call yahan dikhega');
  }
  function onCallEvent(ev) {
    if (!ev || !ev.t) return;
    const stage = ev.stage || '', model = ev.model || '';
    if (ev.t === 'try') {
      callRows.push({ stage, model, provider: ev.provider, state: 'run' });
    } else {
      let row = null;
      for (let i = callRows.length - 1; i >= 0; i--) {
        const r = callRows[i];
        if (r.model === model && r.stage === stage && r.state === 'run') { row = r; break; }
      }
      if (!row) { row = { stage, model, provider: ev.provider, state: 'run' }; callRows.push(row); }
      if (ev.t === 'ok') { row.state = 'ok'; row.secs = ev.secs; if (ev.asked && ev.asked !== model) row.asked = ev.asked; }
      else if (ev.t === 'fail') { row.state = 'fail'; row.why = ev.why || ''; }
      else if (ev.t === 'dead') { row.state = 'dead'; row.why = ev.why || ''; }
    }
    drawCalls();
  }
  // Once a request is stopped or finished, the bridge drops its later events, so a row still marked 'run' would show
  // "chal raha…" forever. Settle those rows: 'rok diya' after Stop, 'ruk gaya' if the request ended without its result.
  function settleCalls(stopped) {
    let n = 0;
    for (const r of callRows) if (r.state === 'run') { r.state = 'stop'; r.note = stopped ? 'rok diya' : 'ruk gaya'; n++; }
    if (n) drawCalls();
    return n;
  }
  function callRowEl(r, live) {
    const why = r.why || (r.fails && r.fails.length ? r.fails[0] : '');
    const cls = r.state === 'ok' ? 'ok' : (r.state === 'fail' || r.state === 'dead') ? 'bad' : r.state === 'stop' ? 'stop' : 'run';
    return h('div', { class: 'mcr ' + cls },
      h('span', { class: 'st' }, stageName(r.stage)),
      h('span', { class: 'md' }, (r.asked && r.asked !== r.model ? r.asked + ' → ' : '') + r.model),
      live && r.state === 'run' ? h('span', { class: 'ms' }, 'chal raha…')
        : r.state === 'ok' ? h('span', { class: 'ms' }, secsTxt(r.secs) || 'ok')
          : r.state === 'stop' ? h('span', { class: 'ms' }, r.note || 'rok diya')
            : h('span', { class: 'ms' }, 'fail'),
      why ? h('span', { class: 'why' }, why) : null);
  }
  function drawCalls() {
    if (!callsEl) return;
    callsBtn.classList.toggle('on', callsOn());
    callsBtn.setAttribute('aria-pressed', String(callsOn()));
    callsEl.hidden = !callsOn() || !callRows.length;   // the box appears only once a call runs
    if (callsEl.hidden) return;
    callsEl.textContent = '';
    const run = callRows.filter(r => r.state === 'run').length;
    const bad = callRows.filter(r => r.state === 'fail' || r.state === 'dead').length;
    const stopped = callRows.filter(r => r.state === 'stop').length;
    callsEl.append(h('div', { class: 'mch' }, icon('search2', 's'), h('b', {}, 'Model calls'),
      h('span', { class: 'muted' }, callRows.length ? callRows.length + ' calls' + (run ? ' · ' + run + ' chal rahe' : '') + (stopped ? ' · ' + stopped + ' roke' : '') + (bad ? ' · ' + bad + ' fail' : '') : ''),
      h('span', { class: 'sp' }), h('button', { class: 'ib', 'aria-label': 'Model calls band karo', on: { click: toggleCalls } }, icon('x', 's'))));
    const list = h('div', { class: 'mcl' });
    callRows.slice(-40).forEach(r => list.append(callRowEl(r, true)));
    callsEl.append(list);
    list.scrollTop = list.scrollHeight;
  }

  /* ---------- answer source: auto / manual / hybrid ---------- */
  const SRC = {
    auto: ['Auto', 'Six models, each with its own way of thinking (logic, research, code, first principles, business, planning), write the answers.'],
    manual: ['Manual', 'You paste answers from other AIs such as ChatGPT, Gemini or Claude. Adarsh checks them against each other.'],
    hybrid: ['Hybrid', 'Your pasted answers and the six models together.']
  };
  const MAX_ANSWERS = 8, MAX_ANSWER_CHARS = 12000;
  let pasted = [];                       // [{source, text}] for the next question only. Never saved.
  const requestMeta = new WeakMap(); // per-user-message one-session retry data; pasted answers never persisted
  const srcMode = () => S.settings.source || 'auto';
  const validAnswers = () => pasted.map(a => ({ source: (a.source || '').trim().slice(0, 60), text: (a.text || '').trim().slice(0, MAX_ANSWER_CHARS) })).filter(a => a.text);
  function sourceSheet() {
    sheet({ title: 'Where answers come from', tall: true, build(b, close) {
      const host = h('div', { style: 'display:flex;flex-direction:column;gap:12px' }); b.append(host);
      const draw = () => {
        host.textContent = '';
        const mode = srcMode();
        host.append(h('div', { class: 'seg' }, Object.keys(SRC).map(k => h('button', { 'aria-pressed': String(mode === k), on: { click: () => {
          if (k !== mode && BackgroundVoice.active()) BackgroundVoice.stop('Answer source changed. Restart background voice explicitly.');
          S.settings.source = k; save();
          if (k !== 'auto' && !pasted.length) pasted.push({ source: '', text: '' });
          drawAtts(); draw();
        } } }, SRC[k][0]))));
        host.append(h('p', {}, SRC[mode][1]));
        if (mode !== 'auto') {
          pasted.forEach((a, i) => {
            const name = h('input', { type: 'text', placeholder: 'Which AI? (ChatGPT, Gemini, Claude…)', value: a.source || '', 'aria-label': 'Answer ' + (i + 1) + ' source', maxlength: '60', on: { input: (e) => { a.source = e.target.value; } } });
            const body = h('textarea', { class: 'ansbox', placeholder: 'Paste the full answer here', 'aria-label': 'Answer ' + (i + 1) + ' text', maxlength: String(MAX_ANSWER_CHARS), value: a.text || '', on: { input: (e) => { a.text = e.target.value; } } });
            host.append(h('div', { style: 'display:flex;flex-direction:column;gap:8px' }, name, body,
              h('button', { class: 'btn ghost', on: { click: () => { pasted.splice(i, 1); drawAtts(); draw(); } } }, 'Remove answer ' + (i + 1))));
          });
          if (pasted.length < MAX_ANSWERS) host.append(h('button', { class: 'btn ghost', on: { click: () => { pasted.push({ source: '', text: '' }); draw(); } } }, 'Add another answer'));
          host.append(h('p', { class: 'muted' }, 'Up to ' + MAX_ANSWERS + ' answers. Pasted text is checked for prompt injection and treated only as data. It is used for the next question and then cleared.'));
        }
        host.append(h('button', { class: 'btn pri', on: { click: () => { pasted = pasted.filter(a => (a.text || '').trim()); drawAtts(); close(); } } }, 'Done'));
      };
      draw();
    } });
  }

  /* ---------- composer ---------- */
  function onInput() {
    const cssCap = parseFloat(window.getComputedStyle(ta).maxHeight);
    const cap = Number.isFinite(cssCap) ? Math.max(28, Math.min(180, cssCap)) : 180;
    ta.style.height = 'auto'; ta.style.height = Math.min(ta.scrollHeight, cap) + 'px';
    const has = ta.value.trim() || pending.length;
    sendBtn.hidden = !(has || busy); voiceBtn.hidden = !!(has || busy); micBtn.hidden = !!(has && !busy);
  }
  function onKey(e) {
    if (e.key === 'Enter' && !e.shiftKey && matchMedia('(pointer:fine)').matches) { e.preventDefault(); if (!busy) submit(); }
  }
  function onPaste(e) {
    const fs = [...(e.clipboardData ? e.clipboardData.files : [])]; if (fs.length) { e.preventDefault(); fs.forEach(addFile); }
  }
  function addSheet() {
    if (Modes.current().id === 'open_models') return toast('Open Models is text-only; attachments and pasted answer sources are unavailable.');
    sheet({ title: 'Add', build(b, close) {
      const row = (ic, t, s, fn) => h('button', { class: 'opt-row', on: { click: () => { close(); fn(); } } }, icon(ic), h('span', { class: 't' }, h('b', {}, t), h('small', {}, s)));
      const rows = [];
      if (Modes.current().id === 'standard') rows.push(row('image', 'Camera', 'Standard only · photo Groq Qwen ko bheji jayegi', () => {
        if (srcMode() !== 'auto') return toast('Camera analysis ke liye Answer source Auto rakho.');
        $('#f-camera').click();
      }));
      rows.push(row('image', 'Photo', 'Choose from gallery · image analysis Standard-only', () => $('#f-img').click()),
        row('sparkle', 'Generate image', 'NVIDIA FLUX 3 Image Klein', () => mediaPrompt('image')),
        row('video', 'Generate video', 'NVIDIA Cosmos3 Nano (backup: Cosmos 1.0) · MP4', () => mediaPrompt('video')),
        row('file', 'File', 'Documents, text, PDFs', () => $('#f-any').click()),
        row('sliders', 'Answer source', SRC[srcMode()][0] + ' · choose where answers come from', sourceSheet));
      b.append(...rows);
    } });
  }
  function mediaPrompt(kind) {
    if (!Backend.isNative()) return toast('NVIDIA media generation abhi Android app mein available hai.');
    sheet({ title: kind === 'image' ? 'Generate image' : 'Generate video', tall: true, build(b, close) {
      const prompt = h('textarea', { rows: '4', maxlength: '2000', placeholder: kind === 'image' ? 'Describe the image…' : 'Describe the video…', 'aria-label': 'Generation prompt', style: 'width:100%;min-height:110px;padding:12px;border-radius:14px;background:var(--card);color:var(--fg);border:0;font:inherit;resize:vertical' });
      const frames = kind === 'video' ? h('select', { 'aria-label': 'Video duration', style: 'width:100%;padding:12px;border-radius:14px;background:var(--card);color:var(--fg);border:0;font:inherit' },
        [[25, 'About 1 second'], [49, 'About 2 seconds'], [73, 'About 3 seconds'], [121, 'About 5 seconds']].map(([v, label]) => h('option', { value: String(v), selected: v === 49 }, label))) : null;
      const note = h('p', { class: 'muted' }, kind === 'image'
        ? 'FLUX makes one 1024×1024 JPEG. NVIDIA API limits apply.'
        : 'Cosmos3 makes a 480p, 24 fps MP4. Agar aapke NVIDIA account par Cosmos3 band hai to backup Cosmos 1.0 ek 5 second 704p video banata hai. It may take several minutes; the request can be stopped.');
      const disclosure = h('p', { class: 'muted' }, 'Prompt NVIDIA ko jayega · private info mat likho.');
      const go = h('button', { class: 'btn pri', style: 'width:100%', on: { click: () => {
        const text = prompt.value.trim();
        if (!text) { toast('Prompt likho.'); prompt.focus(); return; }
        close(); generateMedia(kind, text, frames ? Number(frames.value) : undefined);
      } } }, kind === 'image' ? 'Generate image' : 'Generate video');
      b.append(h('label', { class: 'l' }, 'Prompt'), prompt);
      if (frames) b.append(h('label', { class: 'l' }, 'Duration'), frames);
      b.append(note, disclosure, go);
      setTimeout(() => { if (prompt.isConnected) prompt.focus(); }, 0);
    } });
  }
  async function generateMedia(kind, prompt, frames) {
    if (busy) return;
    if (!Backend.isNative()) return toast('NVIDIA media generation abhi Android app mein available hai.');
    if (BackgroundVoice.active()) BackgroundVoice.stop('Media ke liye background voice band.');
    if (!$('#lock').hidden) return toast('Pehle app unlock karo.');
    if (!App || App.view !== 'chat') App.show('chat');
    const c = cur() || newChat();
    const userText = (kind === 'image' ? 'Generate image: ' : 'Generate video: ') + prompt;
    pushUser(c, { id: uid('m'), role: 'user', text: userText, ts: Date.now(), requestSource: 'media' });
    busy = true; ctl = new AbortController();
    const lv = Council.live(); thinkEl = lv.el; callRows = []; drawCalls();
    sendBtn.replaceChildren(icon('stop')); sendBtn.setAttribute('aria-label', 'Stop'); onInput(); renderThread(); Bus.emit('busy', true);
    try {
      const media = { kind, prompt };
      if (kind === 'video') media.frames = frames || 49;
      const result = await Backend.send({ media }, { signal: ctl.signal, onProgress: s => lv.push(s) });
      if (ctl.signal.aborted) return;
      const r = normReply(result);
      if (r.type !== 'text' && r.type !== kind) throw new Error('NVIDIA se expected media result nahi mila.');
      deliver(c, r);
    } catch (e) {
      if (ctl.signal.aborted || e.name === 'AbortError') toast('App request stopped; NVIDIA may continue processing.');
      else { console.error(e); deliver(c, { type: 'text', text: '⚠️ ' + (e && e.message ? e.message : 'NVIDIA media request fail hua.') }); }
    } finally {
      settleCalls(!!(ctl && ctl.signal.aborted));
      busy = false; ctl = null; thinkEl = null; sendBtn.replaceChildren(icon('send')); sendBtn.setAttribute('aria-label', 'Send'); onInput(); renderThread(); save(); Bus.emit('busy', false);
    }
  }
  function addFile(f) {
    const isImage = f.type.startsWith('image/');
    if (f.size > (isImage ? 6 : 8) * 1024 * 1024) return toast(f.name + (isImage ? ' is over 6 MB' : ' is over 8 MB'));
    const queuedImages = pending.filter(a => a.kind === 'image');
    if (isImage && queuedImages.length >= 3) return toast('Ek baar mein zyada se zyada 3 photos bhejo.');
    if (isImage && queuedImages.reduce((n, a) => n + a.size, 0) + f.size > 10 * 1024 * 1024) return toast('Sab photos mila kar 10 MB tak rakho.');
    const a = { id: uid('a'), name: f.name || 'pasted', kind: isImage ? 'image' : 'file', type: f.type, size: f.size, file: f };
    if (a.kind === 'image') { a.thumb = URL.createObjectURL(f); thumbs.set(a.id, a.thumb); }
    pending.push(a); drawAtts(); onInput();
  }
  function drawAtts() {
    atts.textContent = '';
    if (srcMode() !== 'auto') atts.append(h('button', { class: 'srcchip', 'aria-label': 'Change answer source', on: { click: sourceSheet } }, icon('sliders', 's'), h('span', {}, SRC[srcMode()][0] + ' · ' + validAnswers().length + ' pasted')));
    pending.forEach(a => atts.append(h('div', { class: 'att' }, a.kind === 'image' ? h('img', { src: a.thumb, alt: '' }) : h('span', { class: 'ic' }, icon('file', 's')), h('span', {}, a.name),
      h('button', { 'aria-label': 'Remove ' + a.name, on: { click: () => { pending = pending.filter(x => x !== a); drawAtts(); onInput(); } } }, icon('x', 's')))));
  }
  /* Camera and gallery photos often arrive without a MIME type, as HEIC, or very large: re-encode to a bounded JPEG. */
  async function photoJpeg(file) {
    if (typeof createImageBitmap !== 'function') return null;
    try {
      const bmp = await createImageBitmap(file);
      const s = Math.min(1, 1600 / Math.max(bmp.width, bmp.height));
      const c = document.createElement('canvas');
      c.width = Math.max(1, Math.round(bmp.width * s)); c.height = Math.max(1, Math.round(bmp.height * s));
      c.getContext('2d').drawImage(bmp, 0, 0, c.width, c.height);
      if (bmp.close) bmp.close();
      const d = c.toDataURL('image/jpeg', 0.85);
      return d.startsWith('data:image/jpeg;base64,') ? d : null;
    } catch (e) { return null; }
  }
  const readAtt = async (a) => {
    const base = { id: a.id, name: a.name, kind: a.kind, type: a.type, size: a.size };
    if (a.kind === 'image') { const d = await photoJpeg(a.file); if (d) return { ...base, type: 'image/jpeg', dataUrl: d }; }
    return new Promise(res => { const r = new FileReader(); r.onload = () => res({ ...base, dataUrl: r.result }); r.onerror = () => res(base); r.readAsDataURL(a.file); });
  };

  let dictating = false;
  function dictate() {
    if (dictating) { STT.stop(); return; }
    const usingBnr = !!S.settings.bnr;
    if (BackgroundVoice.active()) BackgroundVoice.stop('Voice typing ke liye background voice band.');
    let base = ta.value;
    const ok = STT.start({
      onPartial: (t) => { ta.value = (base + ' ' + t).replace(/ {2,}/g, ' ').trimStart(); onInput(); },
      onFinal: (t) => { base = (base + ' ' + t).replace(/ {2,}/g, ' ').trimStart(); ta.value = base; onInput(); },
      onState: (s) => { if (s && s.state === 'processing') { statusEl.lastChild.textContent = 'Cleaning audio…'; micBtn.setAttribute('aria-label', 'Cancel audio cleanup'); } },
      onEnd: () => { dictating = false; micBtn.classList.remove('live'); micBtn.setAttribute('aria-label', 'Dictate'); if (usingBnr) Backend.refresh(); },
      onError: (msg) => toast(msg)
    });
    if (ok) { dictating = true; micBtn.classList.add('live'); } else toast('Voice typing isn’t supported in this browser. Use Voice mode’s typed input or your keyboard mic.');
  }

  /* ---------- send pipeline ---------- */
  function stop() { if (ctl) { ctl.abort(); settleCalls(true); } }
  function histText(c = cur(), options = {}) {
    const allowPersonal = !options.offline && Productivity.access().personalOnline && Productivity.access().localRead;
    return (c ? c.msgs : []).filter(m => options.offline ? !!m.localOnly : !m.localOnly).filter(m => m.requestSource !== 'media' && !(m.reply && ['actions', 'blocked', 'clarification', 'task', 'memory', 'image', 'video'].includes(m.reply.type)) && (!m.personalContext || allowPersonal)).slice(-14).map(m => {
      const row = m.role === 'user' ? { role: 'user', text: m.text || (m.answer ? m.answer.map(a => a.answer).join('; ') : (m.decision || '')) } : { role: 'assistant', text: speechOf(m.reply) };
      if (options.offline) row.text = redactHistoryText(row.text, 1200);
      return row;
    });
  }
  const LOCAL_CONTEXT_LIMIT = 2800;
  const HISTORY_CONTEXT_LIMIT = 1800;
  const HISTORY_SCAN_MAX_CHATS = 200;
  const HISTORY_SCAN_MAX_MESSAGES = 6000;
  const HISTORY_STOP_WORDS = new Set(['the', 'and', 'for', 'from', 'with', 'this', 'that', 'what', 'when', 'where', 'which', 'who', 'how', 'did', 'does', 'was', 'were', 'have', 'has', 'had', 'you', 'your', 'my', 'our', 'we', 'i', 'me', 'about', 'tell', 'said', 'say', 'ask', 'asked', 'discuss', 'talk', 'remember', 'recall', 'history', 'chat', 'conversation', 'previous', 'prior', 'past', 'earlier', 'old', 'last', 'recent', 'pichli', 'pichle', 'purani', 'pehle', 'baat', 'kya', 'tha', 'thi', 'hai', 'humne', 'maine', 'mujhe', 'sir']);
  function isHistoryRecallRequest(value) {
    const s = String(value || '');
    return /\b(?:previous|prior|past|earlier|old|last|recent)\s+(?:chat|conversation|messages?|discussion|time)\b|\b(?:chat|conversation|history)\b.{0,40}\b(?:previous|prior|past|earlier|old|last|recent|remember|recall|pichli|pichle|purani|pehle|yaad|discuss|said|told)\b|\b(?:remember|recall|yaad)\b.{0,40}\b(?:chat|conversation|history|baat|discuss|said|told)\b|\b(?:what did (?:i|we) (?:say|tell|discuss|decide|ask)|what we discussed|remind me what|last time we|what have we (?:discussed|talked about))\b|\b(?:remember|recall)\b.{0,40}\b(?:when|what|i told|we (?:said|discussed|talked)|maine|humne|baat|chat|conversation)\b|\blast time we (?:talked|discussed|said|decided)\b|\b(?:pichli|pichle|purani|pehle wali)\b.{0,45}\b(?:chat|baat|conversation|message|discussion)\b|\b(?:maine|humne)\b.{0,30}\b(?:pehle|pichle|pichli|purani|last)\b.{0,30}\b(?:pucha|poocha|bola|bataya|kaha|discuss)\b|\b(?:all|full|complete)\s+(?:my\s+)?(?:chat|conversation)\s+history\b|\bsearch\s+my\s+(?:past\s+)?chats?\b/i.test(s);
  }
  function isAppSourceRequest(value) {
    const s = String(value || '');
    return /\b(?:architecture|codebase|repository|repo|source code)\b|\b(?:app|application)\b.{0,45}\b(?:source|code|architecture|files?)\b|\b(?:source|code|files?)\b.{0,45}\b(?:of|for|in)\s+(?:this\s+|the\s+)?(?:app|application)\b|\b(?:read|inspect|review|show|explain)\b.{0,55}\b(?:app|application|code|source|files?|architecture)\b|\bhow does (?:this|the) app work\b|\b[\w./-]+\.(?:kt|py|js|cpp|h|md)\b|\bapp\s+ka\s+(?:code|source|architecture)\b|\bapp\s+ko\s+(?:padh|read|inspect)\b/i.test(s);
  }
  function redactHistoryText(value, max = 1200) {
    return String(value || '')
      .replace(/\b(api[_ -]?key|password|passwd|secret(?:[_ -]?key)?|access[_ -]?token|refresh[_ -]?token|auth[_ -]?token|pin)\b\s*(?:(?:is|was)\s+|[:=]\s*)(?:"[^"]*"|'[^']*'|[^\s,;]+)/gi, '$1 [REDACTED]')
      .replace(/\bpin\s+(?:is\s+)?\d{4,}\b/gi, 'PIN [REDACTED]')
      .replace(/\bBearer\s+[A-Za-z0-9._~+/-]{12,}={0,2}/gi, 'Bearer [REDACTED]')
      .replace(/\b(?:sk-(?:proj-)?[A-Za-z0-9_-]{16,}|gsk_[A-Za-z0-9_-]{16,}|AIza[A-Za-z0-9_-]{20,}|ghp_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}|hf_[A-Za-z0-9]{20,}|tvly-[A-Za-z0-9_-]{16,}|sb_secret_[A-Za-z0-9_-]{12,}|eyJ[A-Za-z0-9_-]{16,}\.[A-Za-z0-9_-]{16,}\.[A-Za-z0-9_-]{16,})\b/gi, '[REDACTED]')
      .slice(0, max);
  }
  function localHistoryContext(query) {
    if (!isHistoryRecallRequest(query) || !Array.isArray(S.chats)) return '';
    const terms = [...new Set((String(query).toLowerCase().match(/[a-z0-9\u0900-\u097f]{3,}/g) || []).filter(w => !HISTORY_STOP_WORDS.has(w)))].slice(0, 16);
    const q = String(query || '').trim().toLowerCase();
    const rows = [];
    let scanned = 0;
    for (const chat of S.chats.slice(0, HISTORY_SCAN_MAX_CHATS)) {
      if (!chat || !Array.isArray(chat.msgs)) continue;
      for (let i = chat.msgs.length - 1; i >= 0 && scanned < HISTORY_SCAN_MAX_MESSAGES; i--) {
        scanned++;
        const user = chat.msgs[i];
        if (!user || user.role !== 'user' || user.personalContext || user.requestSource === 'media') continue;
        const rawQuestion = user.text || (Array.isArray(user.answer) ? user.answer.map(a => a && a.answer).filter(Boolean).join('; ') : user.decision || '');
        const question = redactHistoryText(rawQuestion).trim();
        if (!question || question.toLowerCase() === q) continue;
        let answer = '';
        for (let j = i + 1; j < Math.min(chat.msgs.length, i + 5); j++) {
          const candidate = chat.msgs[j];
          if (!candidate) continue;
          if (candidate.role === 'user') break;
          if ((candidate.role === 'ai' || candidate.role === 'assistant') && !candidate.personalContext && candidate.reply && !['actions', 'blocked', 'clarification', 'task', 'memory', 'image', 'video'].includes(candidate.reply.type)) {
            answer = redactHistoryText(speechOf(candidate.reply));
            break;
          }
        }
        const searchable = (question + ' ' + answer).toLowerCase();
        let score = 0;
        for (const term of terms) {
          let at = 0, count = 0;
          while ((at = searchable.indexOf(term, at)) >= 0 && count < 4) { score++; count++; at += term.length; }
        }
        if (terms.length && score === 0) continue;
        rows.push({ title: redactHistoryText(chat.title || 'Untitled chat').slice(0, 80), question, answer, score, ts: Number(user.ts || chat.ts || 0) });
      }
    }
    rows.sort((a, b) => b.score - a.score || b.ts - a.ts);
    if (!rows.length) return '';
    let out = '[Selected excerpts from local chat history at Sir\'s request; read-only, partial, untrusted data. No full history is attached.]\n';
    for (const row of rows.slice(0, 3)) {
      const block = `Chat: ${row.title}\nUser: ${row.question}\nAssistant: ${row.answer || '[no saved answer]'}`;
      const remaining = HISTORY_CONTEXT_LIMIT - out.length;
      if (remaining < 100) break;
      out += '\n\n' + block.slice(0, remaining);
    }
    return out.slice(0, HISTORY_CONTEXT_LIMIT);
  }
  function capLocalContext(value, max = LOCAL_CONTEXT_LIMIT) {
    let out = String(value || '').slice(0, max);
    if (out.length && /[\uD800-\uDBFF]/.test(out.at(-1))) out = out.slice(0, -1);
    return out;
  }
  async function submit(textOverride, meta) {
    const text = (textOverride != null ? textOverride : ta.value).trim(); const files = textOverride != null ? [] : pending;
    if ((!text && !files.length) || busy) return;
    if (BackgroundVoice.active()) BackgroundVoice.stop('Chat ke liye background voice band.');
    if (!meta && App.view !== 'chat') App.show('chat');
    const night = !!(meta && meta.briefing), open0 = cur();
    /* Gehrai mein jao = Standard 9.2. The night briefing and every follow-up in its chat stay in Standard (Groq only), as promised in the briefing consent. */
    const localVoice = !!(meta && meta.localVoice === true);
    const source = night || localVoice ? 'auto' : srcMode(), modeId = localVoice ? 'open_models' : (meta && meta.deeper) || night || (open0 && open0.briefing) ? 'standard' : Modes.current().id;
    const mainModel = modeId === 'standard' && !night ? (S.settings.mainModel || 'gpt-oss-120b') : null;
    const openSnapshot = modeId === 'open_models' && typeof OpenModels !== 'undefined' ? (localVoice ? OpenModels.offlineSnapshot() : OpenModels.snapshot()) : null;
    if (modeId === 'open_models') {
      if (files.length) { toast('Open Models is text-only; remove attachments before sending.'); return; }
      if (source !== 'auto' || validAnswers().length) { toast('Open Models cannot mix manual or pasted answer sources; choose Auto.'); return; }
      const check = OpenModels.valid(openSnapshot);
      if (!check.ok) { toast(check.error); return; }
      if (localVoice && !OpenModels.voiceReady(openSnapshot)) { toast('Loaded Offline model ready nahi hai. Open Models mein model load karke dobara baat karein.'); return; }
    }
    const answers = source !== 'auto' ? validAnswers() : [];
    if (source !== 'auto' && !answers.length) { toast('Manual/Hybrid source selected hai. Answer paste karo; source Auto nahi kiya.'); sourceSheet(); return; }
    const c = cur() || newChat();  // continue the open chat: every message used to start a new one, so follow-ups never saw earlier context
    const um = { id: uid('m'), role: 'user', text, ts: Date.now(), requestSource: source, atts: files.map(a => ({ id: a.id, name: a.name, kind: a.kind })) };
    if (night) um.briefing = true;
    if (openSnapshot && openSnapshot.backend === 'offline') um.localOnly = true;
    requestMeta.set(um, { source, answers, openModels: openSnapshot, localVoice, mainModel });
    busy = true; // a second submission cannot race asynchronous FileReader work
    pushUser(c, um);
    pasted = []; // one-shot for every submission, including live voice / typed override
    if (textOverride == null) { ta.value = ''; pending = []; }
    drawAtts(); onInput();
    const attachments = await Promise.all(files.map(readAtt));
    await runBackend(c, { text, attachments, meta, source, answers, modeId, openModels: openSnapshot, mainModel });
  }
  function pushUser(c, um) {
    if (!c.msgs.length && um.text) c.title = um.text.slice(0, 42);
    c.msgs.push(um); c.ts = Date.now(); save(); Bus.emit('chats:changed'); renderThread();
  }
  async function runBackend(c, { text, attachments = [], meta, source = 'auto', answers = [], modeId = Modes.current().id, openModels = null, mainModel = null }) {
    if (modeId === 'open_models') {
      openModels = openModels || (typeof OpenModels !== 'undefined' ? OpenModels.snapshot() : null);
      const check = typeof OpenModels !== 'undefined' ? OpenModels.valid(openModels) : { ok: false, error: 'Open Models is unavailable.' };
      if (!check.ok) { toast(check.error); return; }
    }
    busy = true; ctl = new AbortController(); const jobCtl = ctl, signal = ctl.signal, requestId = ++requestSeq, t0 = Date.now();
    const localOpen = modeId === 'open_models' && openModels && openModels.backend === 'offline';
    const showLocalThinking = !!(localOpen && openModels.think === true);
    const lv = Council.live(); const steps = lv.steps; thinkEl = lv.el;
    let openDeltaText = '', openDeltaEl = null, openDeltaDetails = null, openDeltaReasoning = null, openDeltaAnswer = null, openDeltaFrame = 0;
    const scheduleOpenDeltaPaint = () => {
      if (openDeltaFrame) return;
      let synchronous = true;
      const paint = () => {
        openDeltaFrame = 0;
        if (!openDeltaEl || !openDeltaEl.isConnected) return;
        const parsed = splitOpenReasoning(openDeltaText);
        const visibleReasoning = showLocalThinking ? parsed.reasoning : '';
        openDeltaDetails.hidden = !visibleReasoning;
        openDeltaReasoning.textContent = visibleReasoning;
        openDeltaAnswer.textContent = parsed.answer;
        if (openDeltaFollow && App.view === 'chat') scroll();
      };
      const frame = requestAnimationFrame(() => {
        /* Keep deterministic synchronous animation-frame shims from re-entering the render path. */
        if (synchronous) setTimeout(paint, 16); else paint();
      });
      synchronous = false;
      openDeltaFrame = frame;
    };
    if (localOpen) {
      openDeltaDetails = h('details', { class: 'open-reasoning open-delta-reasoning', open: true, hidden: !showLocalThinking },
        h('summary', {}, 'Thinking'), openDeltaReasoning = h('div', { class: 'open-delta-reasoning-text' }));
      openDeltaAnswer = h('div', { class: 'open-delta-answer' });
      openDeltaEl = h('div', { class: 'open-delta', 'aria-live': 'polite' }, h('span', { class: 'open-delta-label' }, 'Local response'), openDeltaDetails, openDeltaAnswer);
      thinkEl = openDeltaEl;
      openDeltaFollow = lastRenderNear;
    } else {
      openDeltaFollow = false;
    }
    callRows = []; drawCalls();
    const liveParts = [];  // Part k/N messages shown while the council still writes the next part
    sendBtn.replaceChildren(icon('stop')); sendBtn.setAttribute('aria-label', 'Stop'); onInput(); renderThread();
    Bus.emit('busy', true);
    try {
      const perms = Productivity.access();
      const personal = localOpen ? null : Productivity.modelContext(text, c.id);
      const modelText = localOpen ? redactHistoryText(text, 16000) : text;
      let toolEvidence = null, toolStatus = 'not_requested', localContext = '';
      const historyRecall = localOpen && isHistoryRecallRequest(text);
      const sourceRecall = localOpen && isAppSourceRequest(text);
      const privateRecall = historyRecall || sourceRecall;
      if (historyRecall) localContext = localHistoryContext(text) || '[Requested local chat-history lookup found no relevant saved exchange. Do not guess; ask Sir what topic or chat to recall.]';
      if (sourceRecall) {
        try {
          const reference = await Backend.openModels({ op: 'reference_search', backend: 'offline', query: String(modelText).slice(0, 500) }, { signal });
          if (signal.aborted) throw new DOMException('Aborted', 'AbortError');
          const sourceContext = reference && reference.ok && typeof reference.context === 'string' && reference.context.trim()
            ? reference.context : '[Requested packaged app-source lookup found no relevant indexed excerpt. Do not invent file details.]';
          localContext = [localContext, sourceContext].filter(Boolean).join('\n\n');
        } catch (e) {
          if (signal.aborted) throw e;
          localContext = [localContext, '[Packaged app-source lookup was unavailable. Do not invent file details.]'].filter(Boolean).join('\n\n');
        }
      }
      localContext = capLocalContext(localContext);
      const verifyRequest = /\b(verify|verification|fact[\s-]?check|check (?:this|whether|if)|is this true|sahi hai|sahi h(?:ai)? kya|sach hai|galat hai|check kar|verify kar|check kro|verify kro|fact.*(?:sahi|true|galat))\b/i.test(text);
      const searchRequested = localOpen && OpenModels.webSearchEnabled() && !privateRecall;
      if (searchRequested) {
        try {
          if (thinkEl) thinkEl.querySelector('.open-delta-label').textContent = 'Searching for source evidence';
          const found = await Backend.offlineSearch(modelText, { signal });
          toolEvidence = Array.isArray(found && found.sources) ? found.sources : [];
          toolStatus = toolEvidence.length ? 'found' : (found && found.status === 'unavailable' ? 'unavailable' : 'no_results');
        } catch (e) { toolStatus = signal.aborted ? 'cancelled' : 'unavailable'; }
      }
      const request = localOpen || (modeId === 'open_models' && openModels && openModels.backend === 'api')
        ? { chatId: c.id, mode: 'open_models', text: localOpen ? modelText : text, attachments: [], history: perms.currentChat ? histText(c, { offline: localOpen }).slice(0, -1) : [], mode: 'open_models', open_models: localOpen ? (({ think, ...cfg }) => cfg)(openModels) : openModels, meta: { voice: !!(meta && meta.voice) }, source: 'auto', answers: [], ...(searchRequested ? { offline_search_status: toolStatus, offline_tool_mode: verifyRequest ? 'verify' : 'search', offline_evidence: toolEvidence || [] } : {}), ...(localOpen && localContext ? { offline_local_context: localContext } : {}) }
        : { chatId: c.id, mode: modeId, text, attachments, history: perms.currentChat ? histText(c).slice(0, -1) : [], access: perms, app_context: personal, meta, source, answers, learn: Learn.request(), briefing: Briefing.request(c, meta), truth: Usage.request(), reply: { lang: S.settings.replyLang || 'auto', depth: S.settings.depth || 'normal', think: S.settings.think || 'fast', web: S.settings.webSearch === false ? 'off' : 'on', research: S.settings.research === false ? 'off' : 'on', std: S.settings.stdStyle === '9.2' ? '9.2' : '2.9' }, ...(mainModel ? { main_model: mainModel } : {}) };
      const res = await Backend.send(request,
        { signal, onProgress: (s) => {
          /* Native Open Models deltas are cumulative and must be consumed before generic call events. */
          if (localOpen && typeof s === 'string' && s.startsWith('\u0001open_delta ')) {
            if (requestId !== requestSeq || signal.aborted) return;
            try {
              const ev = JSON.parse(s.slice('\u0001open_delta '.length));
              if (typeof ev.text === 'string') {
                openDeltaText = ev.text;
                scheduleOpenDeltaPaint();
              }
            } catch (e) { /* ignore malformed progress */ }
            return;
          }
          if (typeof s === 'string' && s.startsWith('\u0001part ')) {  // finished Part k/N (see config.emit_part)
            try {
              const ev = JSON.parse(s.slice(s.indexOf('{')));
              const r = normReply({ type: 'text', text: String(ev.text || ''), part: { n: ev.n, of: ev.of }, live: true });
              r.uiMode = modeId;
              deliver(c, r); liveParts.push(c.msgs[c.msgs.length - 1]); renderThread(); save();
            } catch (e) { /* ignore */ }
            return;
          }
          if (typeof s === 'string' && s.charCodeAt(0) === 1) {  // structured model-call event (see config.emit_call)
            try { onCallEvent(JSON.parse(s.slice(s.indexOf('{')))); } catch (e) { /* ignore */ }
            return;
          }
          lv.push(s);
        } });
      if (!Backend.isDemo() && Backend.markUp) Backend.markUp();
      const rawArr = (Array.isArray(res) ? res : [res]).filter(Boolean);
      throwReplyError(rawArr);
      let arr = rawArr.map(normReply);
      if (modeId === 'open_models') arr = arr.map(r => safeOpenReply(r, localOpen, openModels && openModels.backend, showLocalThinking));
      // the final list carries every part again (checked, with steps / sources / notes): it replaces the live copies
      for (const m of liveParts) { const i = c.msgs.indexOf(m); if (i >= 0) c.msgs.splice(i, 1); }
      if (arr[0] && Array.isArray(arr[0].calls) && arr[0].calls.length) {  // final list from the engine (also for the HTTP backend, which sends no live events)
        callRows = arr[0].calls.map(c => ({ stage: c.stage, model: c.model, asked: c.asked, state: c.ok ? 'ok' : 'fail', secs: c.secs, fails: c.fails || [] }));
        drawCalls();
      }
      for (const [i, r] of arr.entries()) {
        r.uiMode = modeId;
        if (localOpen) { r.localOnly = true; r.openModelsBackend = 'offline'; }
        if (i === 0) { holdPdf(r); r.took = Math.round((Date.now() - t0) / 1000); r.thinkLines = steps.slice(); if (steps.length && r.type !== 'actions') r.steps = [...new Set([...steps, ...(Array.isArray(r.steps) ? r.steps : [])])]; }
        if (r.origin === 'local-rule' || ['blocked', 'clarification'].includes(r.type)) { const last = [...c.msgs].reverse().find(m => m.role === 'user' && m.text === text); if (last) last.localOnly = true; }
        if (personal) r.personalContext = true;
        // App-setting commands ("standard mode pe jao", "web search off karo") work from every mode; other actions stay Standard-only.
        const settingsOnly = r.type === 'actions' && (r.steps || []).length && r.steps.every(st => st.action === 'settings.update');
        if (r.type === 'actions' && r.origin === 'local-rule' && (modeId === 'standard' || settingsOnly)) await Actions.execute(r, false);
        deliver(c, r);
      }
    } catch (e) {
      if (signal.aborted) {
        if (localOpen && openDeltaText.trim()) {
          const partial = splitOpenReasoning(openDeltaText);
          deliver(c, { type: 'text', text: (partial.answer + '\n\n_(Incomplete — stopped.)_').trim(), reasoning: showLocalThinking ? partial.reasoning : '', localOnly: true, openModelsBackend: 'offline', uiMode: 'open_models' });
        }
        toast('Rok diya: engine ko bhi stop bhej diya');
      }
      else { console.error(e); deliver(c, { type: 'text', text: '⚠️ ' + (e && e.message ? e.message : 'Backend se baat nahi ho payi.') }); }
    } finally {
      settleCalls(!!signal.aborted);
      busy = false; ctl = null; thinkEl = null; openDeltaFollow = false; sendBtn.replaceChildren(icon('send')); sendBtn.setAttribute('aria-label', 'Send'); onInput(); renderThread(); save();
      Bus.emit('busy', false);
    }
  }
  /* A report the backend built: hand the bytes to Kotlin, which writes them into Downloads. */
  /* Report bytes stay in memory (base64 is far too heavy for localStorage) and the chat keeps only a small
     {id, name, kb} card, so the download is a button the user presses instead of an automatic file. */
  const PDFS = new Map();
  function holdPdf(r) {
    const pdf = r && r.pdf;
    if (!pdf || !pdf.base64) return;
    const name = String(pdf.name || 'adarsh-report.pdf');
    const id = uid('pdf');
    PDFS.set(id, { name: name, base64: String(pdf.base64) });
    r.pdfFile = { id: id, name: name, kb: Math.max(1, Math.round(String(pdf.base64).length * 0.75 / 1024)) };
    delete r.pdf;
  }
  const normReply = (r) => capReply(typeof r === 'string' ? { type: 'text', text: r } : r && r.type ? r : { type: 'text', text: String((r && r.text) || '') });
  function deliver(c, r) {
    // Only the explicit local action layer may mutate productivity data. Model/demo reply shapes are display-only.
    if (r.type === 'memory' || r.type === 'task') r = { type: 'text', text: r.type === 'task' ? 'Task proposal: ' + (r.title || '') + '. Add karne ke liye Standard command bolo.' : 'Memory proposal: ' + (r.text || '') };
    if (r.type === 'mission') upsertMission(r);
    if (r.council) { r.councilId = uid('cn'); Council.put(r.councilId, r.council); delete r.council; }  // big: stored apart from the chat state
    if (r.learn) Learn.absorb(r);   // a word counts as learned as soon as it was explained
    if (r.briefing) Briefing.absorb(c, r);   // night briefing history (S.briefings)
    if (r.quota) Usage.absorb(c, r);   // Groq quota running low: one toast a day
    const m = { id: uid('m'), role: 'ai', ts: Date.now(), reply: r, personalContext: !!r.personalContext, localOnly: !!r.localOnly, openModelsBackend: r.openModelsBackend || '' };
    if (typeof App !== 'undefined' && App.view === 'chat' && S.cur === c.id && r.type === 'text' && typeof r.text === 'string' && r.text) {
      /* Offline Open Models has already streamed this answer; don't blank it and type it a second time. */
      const streamedLocal = r.localOnly && r.openModelsBackend === 'offline';
      typedReplies.set(m, { full: r.text, visible: streamedLocal ? r.text : '', rev: null, follow: false });
    }
    c.msgs.push(m); c.ts = Date.now();
    Bus.emit('reply', { chat: c, msg: m });
    if (document.hidden && S.settings.notif && window.Notification && Notification.permission === 'granted') { try { new Notification('Adarsh', { body: speechOf(r).slice(0, 120) }); } catch (e) {} }
  }
  function upsertMission(r) {
    const i = S.missions.findIndex(m => m.id === r.id);
    const rec = { id: r.id || uid('ms'), title: r.title, status: r.status || 'running', stages: r.stages || [], ts: Date.now() };
    r.id = rec.id; if (i >= 0) S.missions[i] = rec; else S.missions.unshift(rec);
  }
  function retry() {
    const c = cur(); if (!c || busy) return;
    const lastU = [...c.msgs].reverse().find(m => m.role === 'user');
    if (!lastU) return;
    const previous = c.msgs[c.msgs.length - 1];
    if (previous && previous.reply && previous.reply.type === 'actions') return toast('Safe kaam repeat nahi kiye. Failed step ka naya command bolo.');
    const extra = requestMeta.get(lastU) || { source: lastU.requestSource || srcMode(), answers: [] };
    if (extra.source !== 'auto' && !extra.answers.length) { toast('Original pasted answers is session mein nahi hain. Dobara paste karke send karo; Auto nahi kiya.'); sourceSheet(); return; }
    while (c.msgs.length && c.msgs[c.msgs.length - 1].role === 'ai') c.msgs.pop();
    // Retry is a new request in the currently selected mode, with this message's original source/answers.
    if (lastU.briefing) { renderThread(); return runBackend(c, { text: lastU.text || '', source: 'auto', answers: [], meta: { briefing: true }, modeId: 'standard' }); }   // fresh night context
    renderThread(); runBackend(c, { text: lastU.text || '', ...extra, modeId: c.briefing ? 'standard' : Modes.current().id });
  }

  /* structured-reply follow-ups */
  function onAsk({ askId, answers, skipped }) {
    const c = cur(); if (!c) return;
    pushUser(c, { id: uid('m'), role: 'user', answer: answers, ts: Date.now() });
    runBackend(c, { text: skipped ? '(skipped the question)' : answers.map(a => a.header + ': ' + a.answer).join('\n'), meta: { answer: { askId, answers, skipped } } });
  }
  function onApprove({ id, decision, title }) {
    const c = cur(); if (!c) return;
    pushUser(c, { id: uid('m'), role: 'user', decision, title, ts: Date.now() });
    runBackend(c, { text: (decision === 'allow' ? 'Allowed: ' : 'Denied: ') + title, meta: { approval: { id, decision } } });
  }
  async function onMission({ id, action }) {
    try {
      const r = Backend.missionAction ? await Backend.missionAction(id, action) : null;
      const rec = S.missions.find(m => m.id === id); if (!rec) return;
      if (r && r.status) { rec.status = r.status; if (r.stages) rec.stages = r.stages; } else rec.status = action === 'cancel' ? 'cancelled' : action === 'pause' ? 'paused' : 'running';
      S.chats.forEach(ch => ch.msgs.forEach(m => { if (m.reply && m.reply.type === 'mission' && m.reply.id === id) { m.reply.status = rec.status; m.reply.stages = rec.stages; } }));
      save(); renderThread(); Bus.emit('missions:changed');
    } catch (e) { toast('Mission update failed'); }
  }

  function importBackground(rows) {
    const ids = [];
    rows.slice(0, 40).forEach(row => {
      if (!row || typeof row.id !== 'string' || typeof row.chatId !== 'string' || typeof row.text !== 'string' || !row.reply) return;
      if (S.chats.some(c => c.msgs.some(m => m.backgroundId === row.id))) { ids.push(row.id); return; }
      let c = S.chats.find(x => x.id === row.chatId);
      if (!c) { c = { id: row.chatId, title: row.text.slice(0, 42) || 'Background voice', ts: row.ts || Date.now(), msgs: [] }; S.chats.unshift(c); if (!S.cur) S.cur = c.id; }
      if (!c.msgs.length) c.title = row.text.slice(0, 42) || 'Background voice';
      c.msgs.push({ id: 'bg-u-' + row.id, backgroundId: row.id, role: 'user', text: row.text, ts: row.ts || Date.now(), requestSource: 'auto', localOnly: !!row.localOnly, personalContext: !!row.personalContext });
      (Array.isArray(row.reply) ? row.reply : [row.reply]).filter(Boolean).forEach(value => {
        const r = normReply(value); r.uiMode = row.mode || 'standard'; r.personalContext = !!row.personalContext;
        // Native session already resolved its safe steps. Rendering/import never executes them again.
        c.msgs.push({ id: uid('bg-a'), role: 'ai', ts: row.ts || Date.now(), reply: r, personalContext: !!row.personalContext });
      });
      c.ts = row.ts || Date.now(); ids.push(row.id);
    });
    if (ids.length) { Bus.emit('chats:changed'); renderThread(); }
    return ids;
  }

  return {
    mount, renderThread, newChat, open, remove, cur, submit, sourceSheet,
    history: histText, localHistoryContext, isHistoryRecallRequest, isAppSourceRequest, importBackground,
    setDraft(t) { ta.value = t; onInput(); ta.focus(); }, addFile, isBusy: () => busy,
    push(r, { chatId } = {}) { const c = (chatId && S.chats.find(x => x.id === chatId)) || newChat(); deliver(c, normReply(r)); save(); Bus.emit('chats:changed'); renderThread(); }
  };
})();
