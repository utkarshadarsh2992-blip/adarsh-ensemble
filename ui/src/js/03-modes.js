'use strict';
/* 03-modes.js : chat modes and the picker in the composer (Claude-style menu above the input box).

   HOW TO EDIT
   - Rename a mode, change its description, placeholder or starter prompts in MODES below. Nothing else needs to change.
   - The chosen mode id goes to the backend as `mode` on every request (07-backend.js). The UI never rewrites the question,
     so what a mode actually does is decided on your side, in your backend or adapter.
   - ids used today: standard, v, physics, math, business, coding. Each id has its OWN model combination and checks on the
     backend (mode_plans.py); `how` is only the one-line summary shown in the menu.

   Starter = { t: text on the card, p: text put in the box, send: true to send it straight away, ic: icon name }. */

const Modes = (() => {
  const MODES = [
    { id: 'standard', how: 'Instant: ONE fast model answers straight away. No council, no falsifiers. Use a mode below for deep checking', name: 'Standard', ic: 'sparkle', desc: 'Everyday questions, writing and quick help.',
      /* change 1.2: two Standard styles, both one concept per answer (learning.py on the backend) */
      variants: [
        { std: '2.9', name: 'Standard 2.9', desc: 'Pehle chhota jawab', how: '1 concept · short core + imagine-this · check question · Groq only' },
        { std: '9.2', name: 'Standard 9.2', desc: 'Poora gehra jawab', how: '1 concept · problem → trigger → mechanism → limits · check questions · Groq only' }
      ],
      placeholder: 'Message Adarsh', hello: 'What are we working on?',
      starters: [
        { ic: 'sun', t: 'Brief me on today', p: 'Brief me on today', send: true },
        { ic: 'globe', t: 'Research something', p: 'Research ' },
        { ic: 'tasks', t: 'Add a task or reminder', p: 'Remind me to ' }
      ] },
    { id: 'v', how: 'Always deep · 3 falsifiers · always debates · both reviewers · must research', name: 'V', ic: 'vee', desc: 'Zaroori facts verify karta hai.',
      placeholder: 'Ask something that must be right…',
      starters: [
        { t: 'Fact-check a claim', p: 'Fact-check this claim: ' },
        { t: 'Verify a calculation', p: 'Verify this calculation step by step: ' },
        { t: 'Is this statistic reliable?', p: 'Is this statistic reliable? ' }
      ] },
    { id: 'physics', how: 'gpt-oss + nemotron + gemini · units & limits checks · method review', name: 'Physics', ic: 'atom', desc: 'Physics concepts aur derivations.',
      placeholder: 'Ask a physics question…',
      starters: [
        { t: 'Derive the escape velocity of Earth', p: 'Derive the escape velocity of Earth' },
        { t: 'Why is the sky blue?', p: 'Why is the sky blue?' },
        { t: 'Check the units of an equation', p: 'Check the units of this equation: ' },
        { t: 'Solve a projectile motion problem', p: 'A ball is thrown at 20 m/s at 30° above the horizontal. Find the range.' }
      ] },
    { id: 'math', how: 'Strongest reasoners · counter-examples · every step re-derived', name: 'Math', ic: 'sigma', desc: 'Math problems, step by step.',
      placeholder: 'Enter a problem to solve…',
      starters: [
        { t: 'Solve x² − 5x + 6 = 0', p: 'Solve x^2 - 5x + 6 = 0 step by step' },
        { t: 'Prove that √2 is irrational', p: 'Prove that sqrt(2) is irrational' },
        { t: 'Differentiate x·ln x', p: 'Find the derivative of x ln x' },
        { t: 'Explain eigenvalues intuitively', p: 'Explain eigenvalues and eigenvectors intuitively' }
      ] },
    { id: 'business', how: 'kimi specialist · always researches · every number checked', name: 'Business', ic: 'trend', desc: 'Business aur market analysis.',
      placeholder: 'Describe your business question…',
      starters: [
        { t: 'Compare two pricing strategies', p: 'Compare these two pricing strategies: ' },
        { t: 'Work out unit economics', p: 'Work out the unit economics for ' },
        { t: 'SWOT analysis', p: 'Do a SWOT analysis for ' },
        { t: 'Outline a go-to-market plan', p: 'Outline a go-to-market plan for ' }
      ] },
    { id: 'coding', how: 'qwen + glm + laguna · edge-case attacks · code review', name: 'Coding', ic: 'code', desc: 'Code likho ya debug karo.',
      placeholder: 'Paste code or describe what to build…',
      starters: [
        { t: 'Explain this error message', p: 'Explain this error and how to fix it:\n' },
        { t: 'Review a function for bugs', p: 'Review this function for bugs and edge cases:\n' },
        { t: 'Write a Python script', p: 'Write a Python script that ' },
        { t: 'Optimise a slow SQL query', p: 'Optimise this SQL query:\n' }
      ] },
    { id: 'open_models', how: 'Phone-local GGUF or a user-selected Controller model · no automatic downloads', name: 'Open Models', ic: 'server', desc: 'Choose an imported local model or a ready Controller API model.',
      placeholder: 'Ask the selected Open Model…',
      starters: [
        { t: 'Explain a concept', p: 'Explain this concept clearly: ' },
        { t: 'Summarise my note', p: 'Summarise this note: ' },
        { t: 'Draft a short plan', p: 'Draft a short plan for ' }
      ] }
  ];

  /* Old mode IDs remain readable by internal legacy screens, but are no longer offered in main chat. */
  if (S.settings.mode && !['standard', 'open_models'].includes(S.settings.mode)) {
    S.settings.mode = 'standard'; save();
  }
  const get = (id) => MODES.find(m => m.id === id) || MODES[0];
  const current = () => get(S.settings.mode);
  const variant = (m = current()) => (m.variants ? m.variants.find(v => v.std === (S.settings.stdStyle || '2.9')) || m.variants[0] : null);
  const label = (m = current()) => m.id === 'standard' ? (S.settings.mainModelName || S.settings.mainModel || 'Qwen 3.8 27B') : m.name;
  function set(id) {
    const m = get(id); if (S.settings.mode === m.id) return;
    S.settings.mode = m.id; save(); vibe(); Bus.emit('mode:changed', m);
  }

  /* ---------- picker ---------- */
  let layer = null, anchorBtn = null;
  function close() {
    if (!layer) return;
    layer.remove(); layer = null;
    document.removeEventListener('keydown', onKey, true);
    if (anchorBtn) { anchorBtn.setAttribute('aria-expanded', 'false'); anchorBtn.focus({ preventScroll: true }); }
  }
  function onKey(e) {
    if (e.key === 'Escape') { e.preventDefault(); e.stopPropagation(); close(); return; }
    if (e.key !== 'ArrowDown' && e.key !== 'ArrowUp') return;
    const items = $$('.pop-item:not(:disabled)', layer); if (!items.length) return;
    e.preventDefault();
    const at = items.indexOf(document.activeElement);
    const next = e.key === 'ArrowDown' ? (at + 1) % items.length : (at <= 0 ? items.length - 1 : at - 1);
    items[next].focus();
  }
  function open(btn) {
    if (layer) return close();
    anchorBtn = btn;
    const phone = $('#phone'), box = btn.closest('.box') || btn;
    const bottom = Math.max(8, Math.round(phone.getBoundingClientRect().bottom - box.getBoundingClientRect().top + 8));
    const now = current().id, selected = S.settings.mainModel || 'own-qwen27';
    const list = h('div', { class: 'main-model-list' }, h('p', { class: 'muted main-model-loading' }, 'Loading available models…'));
    const modelItem = (m) => {
      const on = m.id === selected, ready = m.ready === true;
      return h('button', { class: 'pop-item main-model-item', role: 'menuitemradio', disabled: !ready,
        'aria-checked': String(on), on: { click: () => {
          S.settings.mainModel = m.id; S.settings.mainModelName = m.name || m.id; save();
          if (current().id !== 'standard') set('standard');
          vibe(); Bus.emit('main-model:changed', m); close();
        } } },
        h('span', { class: 'pi-ic' }, icon('sparkle')),
        h('span', { class: 'pi-t' }, h('b', {}, m.name || m.id), h('small', {}, (m.provider || 'Provider') + (ready ? '' : (m.reason === 'disabled' ? ' · Disabled in Controller' : ' · Provider key missing')))),
        h('span', { class: 'pi-ck' }, on ? icon('check', 's') : null));
    };
    const primaryMeta = typeof PRIMARY_QWEN_MODELS !== 'undefined' ? PRIMARY_QWEN_MODELS : [{ id: 'own-qwen27', name: 'Qwen 3.8 27B' }, { id: 'own-qwen35', name: 'Qwen 3.6 35B' }];
    const primaryIds = new Set(primaryMeta.map(x => x.id));
    const fillModels = (allModels) => {
      list.replaceChildren();
      /* The compact composer is intentionally policy-scoped. Other registered providers,
         including a saved legacy choice, remain available from Settings > Other models. */
      const models = allModels.filter(m => m && m.primary === true && primaryIds.has(String(m.id || '')))
        .map(m => ({ ...m, name: m.name || (primaryMeta.find(x => x.id === m.id) || {}).name || m.id }));
      if (!models.length) list.append(h('p', { class: 'muted main-model-loading' }, 'No registry models were returned. Connect the Controller backend and try again.'));
      if (models.length) list.append(h('div', { class: 'main-model-group' }, 'Qwen'));
      models.forEach(m => list.append(modelItem(m)));
      if (models.length && !models.some(m => m.ready === true)) list.append(h('p', { class: 'muted main-model-loading' }, 'No models are ready. Add or enable a provider key in Controller.'));
    };
    const website = Site.isEnabled() ? h('button', { class: 'pop-item', role: 'menuitem', on: { click: () => { close(); App.show('site'); } } },
      h('span', { class: 'pi-ic' }, icon('globe')),
      h('span', { class: 'pi-t' }, h('b', {}, 'Website'), h('small', {}, 'Build, preview and export a website.')),
      h('span', { class: 'pi-ck' })) : null;
    const openModels = h('button', { class: 'pop-item open-model-entry', role: 'menuitem', on: { click: () => { set('open_models'); close(); } } },
      h('span', { class: 'pi-ic' }, icon('server')),
      h('span', { class: 'pi-t' }, h('b', {}, 'Open Models'), h('small', {}, 'Separate local GGUF or manual server setup.')),
      h('span', { class: 'pi-ck' }, now === 'open_models' ? icon('check', 's') : null));
    const manageModels = now === 'open_models' ? h('button', { class: 'pop-item open-model-manage-item', role: 'menuitem', on: { click: () => {
      OpenModels.setExpanded(!OpenModels.isExpanded()); close();
    } } }, h('span', { class: 'pi-ic' }, icon('sliders')),
      h('span', { class: 'pi-t' }, h('b', {}, OpenModels.isExpanded() ? 'Hide model controls' : 'Manage Open Models'), h('small', {}, 'Import or switch models.')),
      h('span', { class: 'pi-ck' })) : null;
    const menu = h('div', { class: 'pop main-model-pop', role: 'menu', 'aria-label': 'Choose a provider and model', style: 'bottom:' + bottom + 'px' },
      h('div', { class: 'pop-h' }, 'Primary models'), list, openModels, manageModels, ...(website ? [website] : []));
    layer = h('div', { class: 'pop-scrim', on: { click: (e) => { if (e.target === layer) close(); } } }, menu);
    phone.appendChild(layer);
    btn.setAttribute('aria-expanded', 'true');
    document.addEventListener('keydown', onKey, true);
    openModels.focus({ preventScroll: true });
    const requestLayer = layer;
    Backend.send({ main_models: { op: 'catalog' } }, { onProgress: () => {} }).then((result) => {
      if (layer !== requestLayer) return;
      if (!result || !Array.isArray(result.models)) throw new Error('Provider catalog is unavailable.');
      fillModels(result.models);
      const first = $('.pop-item[aria-checked="true"]:not(:disabled)', menu) || $('.pop-item:not(:disabled)', menu);
      if (first) first.focus({ preventScroll: true });
    }).catch((error) => {
      if (layer !== requestLayer) return;
      list.replaceChildren(h('p', { class: 'muted main-model-loading' }, String(error && error.message || 'Provider catalog is unavailable.')));
    });
  }

  return { list: () => MODES.filter(m => ['standard', 'open_models'].includes(m.id)), get, current, variant, label, set, open, close, isOpen: () => !!layer };
})();
