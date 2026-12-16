/* Builder page controller: edit recipes, resolve their dependencies, and start an explicit Run. */
(() => {
  'use strict';
  // Served by: a row after each model field's, on OpenRouter alone: the serving providers that may answer that model,
  // in order (recipe.py, served_by). Its picker is the Model row's (model-picker.js, list="nb-served"): typing filters
  // the model's providers (POST /new-run/endpoints), a pick or a slug typed and Enter joins the list under it, each
  // removable. Empty: any provider. What a row shows is C.servedRow's; `compiled()` is the server's last compile and
  // the key of the recipe it was made for (C.servedKey).
  // A role whose model is being typed has no row: `typing(role)`.
  function servedRows({C, root, r, compiled, esc, button, providers, typing = () => false}) {
    const NAME = {model: 'model', simulator: 'user simulator', judge: 'judge'};
    // the model a Served by is for, as the step shows it: the field's, else the leaderboard's or the official one
    const shown = (rec, role) => {
      if (role === 'model') return rec.model || '';
      const b = C.standardBench(rec) || {}, lb = rec.model_choice === 'leaderboard' ? C.leaderboard(rec) : null, paper = rec.model_choice === 'paper' || !!lb;
      return (!paper && rec[role + '_model']) || lb && lb[role] || b[role] || '';
    };
    // the server's compile, while what decides the models it names has not changed since
    const known = rec => { const c = compiled(); return c && c.out && c.key === C.servedKey(rec) ? c.out : null; };
    providers.subscribe(model => {
      // A late list for a previous model never draws its row. Shared models update every field still using it,
      // including a list refreshed by opening the picker after the cache expires.
      const current = r(), out = known(current);
      if (C.servedRoles(current).some(role => C.servedModelOf(role, '', out) === model)) sync();
    });
    // A compile's models can still apply after a pin edit; the rest of its answer needs the whole recipe's key.
    const acceptCompile = (rec, last, out, key, currentKey) => ({
      current: key === currentKey,
      served: C.servedKey(JSON.parse(key)) === C.servedKey(rec) ? C.servedCompiled(last, out, key) : last,
    });
    const row = (rec, role) => {
      const out = known(rec), model = C.servedModelOf(role, '', out);
      const entry = C.servedRoles(rec).includes(role) && model ? providers(model) : null;
      return C.servedRow(rec, role, shown(rec, role), out, entry && entry.result);
    };
    const chips = (role, chosen) => chosen.map((slug, i) => `<span class="nb-agentchip std-served-pick"><span class="std-served-slug">${esc(slug) || '“”'}</span>`
      + button('<svg class="ic" aria-hidden="true"><use href="#i-x"/></svg>', `data-served-remove="${i}" data-served-role="${role}" aria-label="Remove ${esc(slug)} from Served by, ${NAME[role]}"`, 'nb-remove') + '</span>').join('');
    const field = (rec, role) => { if (!C.servedRoles(rec).includes(role)) return ''; const s = row(rec, role);
      return `<span class="std-served" title="Tried in this order, and no other provider. Empty: any."${s.visible ? '' : ' hidden'}><input list="nb-served" aria-label="Served by, ${NAME[role]}" data-served-by="${role}" data-served-model="${esc(s.model)}" data-served-pending="${s.pending}" data-chosen="${esc(s.chosen.join(','))}" placeholder="${s.placeholder}" autocomplete="off" spellcheck="false">`
        + `<span class="nb-chips std-served-list" data-served-list="${role}" data-of="${esc(JSON.stringify(s.chosen))}">${chips(role, s.chosen)}</span></span>`; };
    // each Served by drawn again in place, as the recipe holds it now: its list, and the model its providers are listed
    // for. The rest of the form stays as it is: the keyboard stays where it is, and an open menu stays open.
    function sync() {
      const rec = r();
      root.querySelectorAll('input[data-served-by]').forEach(input => {
        const role = input.dataset.servedBy, s = row(rec, role), list = root.querySelector(`[data-served-list="${role}"]`);
        input.closest('.std-served').hidden = !C.servedRoles(rec).includes(role) || !s.visible || typing(role);
        Object.assign(input.dataset, {servedModel: s.model, servedPending: String(s.pending), chosen: s.chosen.join(',')});
        input.placeholder = s.placeholder;
        if (list && list.dataset.of !== JSON.stringify(s.chosen)) { list.dataset.of = JSON.stringify(s.chosen); list.innerHTML = chips(role, s.chosen); }
      });
    }
    return {field, sync, acceptCompile};
  }
  // Reasoning: a select on each model field's line, with the levels its model offers (POST /new-run/reasoning), asked
  // when the model is chosen and kept only while the page is open. A model with none to choose says so, greyed. A field
  // whose agent or benchmark sets its own reasoning in every job (the compile's own_reasoning) shows theirs, greyed.
  function reasoningSelects({C, root, r, esc, request, csrf, compiled}) {
    const FIELD = {model: 'model', simulator: 'simulator_model', judge: 'judge_model'};
    const NAME = {model: 'model', simulator: 'user simulator', judge: 'judge'};
    const asked = new Map();
    const name = v => C.LEVEL_NAMES[v] || v;
    // the model a field names, else the benchmark's official one
    const modelOf = (rec, role) => String(rec[FIELD[role]] || (role === 'model' ? '' : (C.standardBench(rec) || {})[role]) || '').trim();
    function levelsOf(rec, role) {
      const provider = C.roleChoiceOf(rec, role), model = modelOf(rec, role), key = provider + '\n' + model;
      if (!model) return null;
      if (!asked.has(key)) {
        const entry = {result: null};
        asked.set(key, entry);
        request('/new-run/reasoning', {method: 'POST', headers: {'Content-Type': 'application/json', 'X-CSRF-Token': csrf}, body: JSON.stringify({provider, model})})
          .then(res => res.json()).catch(() => ({ok: false, levels: []}))
          .then(result => { entry.result = result; sync(); });
      }
      return asked.get(key).result;
    }
    function select(rec, role) {
      if (!C.reasoningRoles(rec).includes(role)) return '';
      const label = `aria-label="Reasoning, ${NAME[role]}"`, own = ((compiled() || {}).own_reasoning || {})[role];
      if (own && own.length) return `<select data-reasoning="${role}" ${label} title="Set by ${role === 'model' ? 'the agent' : 'the benchmark'}" disabled>`
        + `<option>${esc(own.length === 1 ? name(own[0]) : 'Set by each agent')}</option></select>`;
      const got = levelsOf(rec, role), levels = got && got.ok && Array.isArray(got.levels) ? got.levels : [];
      if (got && got.ok && !levels.length) return `<select data-reasoning="${role}" ${label} disabled><option>No reasoning</option></select>`;   // the model has none to choose
      if (!levels.length) return '';             // not known yet, or the list could not be read
      // nothing chosen: the model's default, shown as a placeholder is, and any level may still be chosen
      const set = (rec.reasoning || {})[role] || '', chosen = set || got.default || '';
      const unset = v => !set && v === chosen ? ' data-placeholder' : '';
      return `<select data-reasoning="${role}" ${label} data-default="${esc(got.default || '')}">` + (got.default ? '' : `<option value=""${unset('')}>Default</option>`)
        + [...levels, ...(chosen && !levels.includes(chosen) ? [chosen] : [])].map(v => `<option value="${esc(v)}"${v === chosen ? ' selected' : ''}${unset(v)}>${esc(name(v))}${v === got.default ? ' (default)' : ''}</option>`).join('')
        + '</select>';
    }
    const line = (rec, role) => `<span class="nb-reasoning" data-reasoning-of="${role}">${select(rec, role)}</span>`;
    // the column's heading, only while a line has a select: empty means hidden
    const head = rec => C.reasoningRoles(rec).some(role => select(rec, role)) ? 'Reasoning' : '';
    // each select drawn again in place when what it shows has changed: its levels arrived, its model or its owner changed
    function sync() {
      const rec = r();
      root.querySelectorAll('[data-reasoning-of]').forEach(span => {
        const html = select(rec, span.dataset.reasoningOf);
        if (span.drawn !== html) { span.drawn = html; span.innerHTML = html; }
      });
      const heading = root.querySelector('[data-reasoning-head]');
      if (heading) heading.textContent = head(rec);
    }
    return {line, head, sync};
  }
  // Saved recipes are the server's (/new-run/recipes, nullius/recipes/store.py); a browser on its host alone writes them.
  // move() sends what this browser kept before (nullius.recipes.v1, and the older nullius.recipes.v1.<workspace> lists)
  // to the lenient import, which skips names already saved, and removes those keys once the server answered. The
  // recipes it refused or skipped are kept under REJECTED, never sent again; move() returns how many of each. On a
  // failure the keys stay for the next visit. `request` is nulliusFetch.
  function recipeStore({request, csrf, storage}) {
    const call = async (url, method, body) => {
      const res = await request(url, method ? {method, headers: {'Content-Type': 'application/json', 'X-CSRF-Token': csrf}, body: JSON.stringify(body || {})} : {});
      const j = await res.json().catch(() => ({}));
      if (!res.ok || j.ok === false) throw Error(j.error || 'HTTP ' + res.status);
      return j;
    };
    const OLD = 'nullius.recipes.v1', REJECTED = OLD + '.rejected';
    const read = k => { try { const l = JSON.parse(storage.getItem(k)); return Array.isArray(l) ? l : [l]; } catch { return [storage.getItem(k)]; } };
    return {
      list: async () => (await call('/new-run/recipes')).recipes,
      save: async (recipe, id) => (await call('/new-run/recipes', 'POST', {recipe, id})).recipe,
      remove: id => call('/new-run/recipes/' + encodeURIComponent(id), 'DELETE'),
      async move() {
        const keys = Array.from({length: storage.length}, (_, i) => storage.key(i)).filter(k => k !== REJECTED && (k === OLD || k.startsWith(OLD + '.')));
        const recipes = keys.flatMap(read);
        if (!keys.length) return {refused: 0, taken: 0};
        const out = recipes.length ? await call('/new-run/recipes/import', 'POST', {recipes, lenient: true}) : {rejected: [], skipped: []};
        const bad = [...out.rejected, ...out.skipped].map(x => recipes[x.index]);
        if (bad.length) storage.setItem(REJECTED, JSON.stringify([...(storage.getItem(REJECTED) ? read(REJECTED) : []), ...bad]));
        keys.forEach(k => storage.removeItem(k));
        return {refused: out.rejected.length, taken: out.skipped.length};
      },
    };
  }
  // The Saved recipes dialog's list: Delete asks first (C.deleteAsk). A browser on another machine gets Delete greyed, `why` its tooltip.
  function savedList({saved, local, why, esc, button, state}) {
    const del = id => local ? `data-ask="${esc(id)}"` : `aria-disabled="true" title="${esc(why)}"`;
    return saved.length ? saved.map(s => `<div class="nb-savedrow"><span><strong>${esc(s.name)}</strong><small>${esc(s.recipe.harness)} · ${esc(nulliusWhen(s.saved))}${state(s.recipe)}</small></span>`
      + `<div>${button('Load', `data-load="${esc(s.id)}"`)} ${button('Delete', del(s.id))}</div></div>`).join('') : '<p class="nb-note">No saved recipes.</p>';
  }
  // The Prerequisites head: a status only beside a Run the machines alone hold; a held or absent Run says why itself.
  function prereqHead(out, busy, run) {
    if (busy) return '<span class="nb-note">checking…</span>';
    if (!out || !run || run.hasAttribute('data-held')) return '';
    return out.ready ? '<span class="nb-note nb-ok">Ready</span>' : '<span class="nb-note nb-error">Missing something: Run waits</span>';
  }
  // An error the server ties to a field (recipe.py: `field`) is said under that field of the open step, the field marked
  // invalid and described by it; each said earlier is taken away first. Returns the step's errors no field here says.
  function fieldErrors(form, errors, esc) {
    form.querySelectorAll('[data-field-error]').forEach(m => m.remove());
    form.querySelectorAll('[aria-invalid][data-field]').forEach(f => { f.removeAttribute('aria-invalid'); f.removeAttribute('aria-describedby'); });
    return errors.filter(e => {
      const f = e.field && form.querySelector(`[data-field="${e.field}"]`);
      if (!f) return true;
      f.setAttribute('aria-invalid', 'true');
      f.setAttribute('aria-describedby', 'nb-error-' + e.field);
      f.closest('.nb-field').insertAdjacentHTML('beforeend', `<small id="nb-error-${e.field}" class="nb-error" data-field-error>${esc(e.message)}</small>`);
      return false;
    });
  }
  // Where the step bar's underline goes: under the active step `on`, raised from the bar's bottom edge (-1px, the last
  // step's row) to on's own row when the steps wrap.
  const underlineAt = (on, last) => ({left: on.offsetLeft, bottom: last.getBoundingClientRect().bottom - on.getBoundingClientRect().bottom - 1, width: on.offsetWidth});
  // Start over's three buttons, by id. An edited recipe is asked about first, in place, as a provider's Remove asks: only Yes
  // resets it, Keep it or Start over again closes the question. An untouched one resets at once.
  function startOver(id, {button, ask, keep}, untouched, reset) {
    const open = button.getAttribute('aria-expanded') === 'true';
    const show = on => { ask.hidden = !on; button.setAttribute('aria-expanded', String(on)); (on ? keep : button).focus({preventScroll: true}); };
    if (id === 'nb-startover' && !open && !untouched()) return show(true);
    show(false);
    if (id === 'nb-startover-yes' || id === 'nb-startover' && !open) reset();
  }
  // Draws `box` again with the keyboard where it was: on the control drawn in the focused one's place (the same id, else
  // the same tag and data attributes, else the first of them alone: a choice can change the others), and in a field on
  // the same selection. A select's menu button (controls.js) is told by its select; the new select takes the focus and
  // hands it to its own button.
  function keepFocus(box, draw) {
    const on = document.activeElement, was = on.matches('.ui-select-trigger') ? on.previousElementSibling : on;
    const data = [...was.attributes].filter(a => a.name.startsWith('data-')), by = some => was.tagName + some.map(a => `[${a.name}="${CSS.escape(a.value)}"]`).join('');
    const at = !box.contains(on) ? [] : was.id ? ['#' + CSS.escape(was.id)] : data.length ? [by(data), by(data.slice(0, 1))] : [];
    draw();
    const now = at.map(sel => box.querySelector(sel)).find(Boolean);
    if (!now) return;
    now.focus({preventScroll: true});
    if (typeof on.selectionStart === 'number') now.setSelectionRange(on.selectionStart, on.selectionEnd, on.selectionDirection);
  }
  // Only an explicit member edit reconciles participants. A loaded partial recipe keeps its choices; a stale
  // response, a failed request, or an empty member selection never supplies a replacement eligibility list.
  function memberChoices({C, r}) {
    let edited = null;
    const key = (rec, members = C.datasetsOf(rec)) => JSON.stringify([rec.benchmark, [...members].sort()]);
    const pending = () => edited && edited.rec === r() && edited.key === key(r()) ? edited : null;
    const mark = before => {
      const rec = r();
      if (!(C.standardBench(rec) || {}).suite || key(rec, before) === key(rec)) return false;
      edited = {rec, key: key(rec)};
      return true;
    };
    const accept = (ticket, choices) => {
      if (!ticket || ticket !== pending() || !C.datasetsOf(r()).length) return null;
      edited = null;
      const rec = r(), allowed = new Set(Object.keys(choices).filter(k => {
        const way = rec.options?.[k]?.way;
        return way === undefined || !choices[k] || choices[k].includes(way);
      }).concat((C.standardBench(rec).controls || []).map(c => c.key)));
      const removed = C.chosenOf(rec).filter(k => !allowed.has(k));
      if (removed.length) {
        rec.others = C.chosenOf(rec).filter(k => allowed.has(k));
        delete rec.other;
        for (const k of removed) if (rec.options) delete rec.options[k];
      }
      return removed;
    };
    return {mark, pending, accept};
  }
  if (typeof module === 'object' && module.exports) { module.exports = {servedRows, reasoningSelects, recipeStore, savedList, prereqHead, fieldErrors, underlineAt, startOver, keepFocus, memberChoices}; return; }
  const root = document.getElementById('nullius-builder');
  if (!root) return;
  const schema = JSON.parse(document.getElementById('nb-schema').textContent);
  const C = window.NulliusRecipe(schema), $ = s => root.querySelector(s);
  const esc = value => String(value ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  const steps = C.STEPS, S = C.STEP, REVIEW = S.review;
  const query = Object.fromEntries(new URLSearchParams(location.search));
  let recipe = C.prefill(query);
  let step = C.openingStep(query, recipe), tab = 'select';
  // What the page shows is kept in the browser as a draft on every change, so
  // leaving for another page and coming back finds the recipe as it was left.
  // A run's own recipe (?run=) or a prefill from a run's fields comes first.
  const draftKey = 'nullius.recipe-draft.v1';
  const loadNotes = [];
  let opened = '', savedId = '';   // savedId: the saved recipe this page holds, which a save updates (renames)
  if (schema.loadRecipe) { try { recipe = C.fromJSON(schema.loadRecipe, loadNotes); step = REVIEW; opened = 'Opened the recipe of run “' + schema.loadRun + '”. Run gives it a new name.'; } catch (e) { opened = 'This run’s recipe cannot be read: ' + e.message; } }
  else if (schema.loadLike) { const o = C.fromJob(schema.loadLike); recipe = o.recipe; step = REVIEW; opened = o.notes.join(' '); }
  else if (schema.loadSaved) { try { recipe = C.fromJSON(schema.loadSaved.recipe, loadNotes); savedId = schema.loadSaved.id; step = REVIEW; opened = 'Loaded “' + schema.loadSaved.name + '”.'; } catch (e) { opened = 'This saved recipe cannot be read: ' + e.message; } }
  // An unsupported draft opens nothing; its rejection is shown as a toast.
  else { let d = null; try { d = C.unpackDraft(localStorage.getItem(draftKey), query, loadNotes); } catch {} if (d && d.recipe) { recipe = d.recipe; step = d.step; tab = d.tab; savedId = d.saved; } else if (d && d.gone) opened = d.gone; }
  const saveDraft = () => { try { localStorage.setItem(draftKey, C.packDraft({recipe, step, tab, saved: savedId})); } catch {} };
  // Settings closed: reload from the draft to read what changed, then focus what opened it
  const settingsBack = 'nullius.settings-closed';
  document.addEventListener('close', e => { if (e.target.id === 'settings-modal') { saveDraft(); try { sessionStorage.setItem(settingsBack, '1'); } catch {} location.replace(location.pathname); } }, true);
  let compiled, pendingDirs, dirsSequence = 0;
  const r = () => recipe;
  const store = recipeStore({request: (...a) => nulliusFetch(...a), csrf: schema.csrf, storage: (() => { try { return localStorage; } catch { return {length: 0}; } })()});
  let saved = [];
  // A message is the shared toast (nulliusNotify), stacked with the page's others; a new one replaces the builder's last.
  const status = text => {
    text = [text, ...loadNotes.splice(0)].filter(Boolean).join(' ');
    if (text) window.nulliusNotify?.(text, {key: 'builder'});
  };
  const button = (label,attrs='',cls='nb-button') => `<button type="button" class="${cls}" ${attrs}>${label}</button>`;
  // Which Harbor runs this recipe: the one it pins (Runner step), or a
  // development checkout typed as a path (a field appears) - labelled as
  // such; Run does not support them.
  const harborExecutableFields = rec => {
    const current = rec.harborDev ? 'dev' : 'path';
    const opts = [['path', 'The Harbor this recipe pins (Runner step)'], ['dev', 'Development checkout · a path, not a release']];
    return `<label class="nb-field">Harbor executable<select data-harbor-choice aria-label="Harbor executable">${opts.map(([v, t]) => `<option value="${esc(v)}" ${v === current ? 'selected' : ''}>${esc(t)}</option>`).join('')}</select></label>`
      + (current === 'dev' ? field('Path to the development harbor', 'harborDev', rec.harborDev, {placeholder: '~/harbor-dev/.venv/bin/harbor', hint: 'Runs from it are labelled development, not acceptance evidence.'}) : '');
  };
  // The Harbor agents as cards, grouped by what they are for. Every selected
  // agent becomes one run command.
  const agentLabel = (id, rec = r()) => C.agentById(id, rec)?.label || id;
  const chip = (id, label, on, extra = '') => `<button type="button" class="nb-agentchip" data-agent="${esc(id)}" aria-pressed="${on}" ${extra}>${esc(label)}${on ? ' <svg class="ic" aria-hidden="true"><use href="#i-check"/></svg>' : ''}</button>`;
  // The agent list: the vocabulary as chips, and custom agents as typed
  // import paths (each one an agent under evaluation).
  const agentCards = rec => {
    const on = id => rec.agents.includes(id);
    const n = rec.agents.length;
    const published = (schema.benchmarks.find(b => b.key === rec.benchmark)?.published || {}).agent;
    const vocab = C.agents().filter(a => !a.benchmarks || a.benchmarks.includes(rec.benchmark)).map(a => a.id === published ? {...a, kind:'reference'} : a);
    let html = `<div class="nb-agentline"><strong>${n} selected${n ? ' · ' + rec.agents.map(id => agentLabel(id, rec)).map(esc).join(', ') : ''}</strong></div>`;
    const ref = vocab.filter(a => a.kind === 'reference'), ctl = vocab.filter(a => a.kind === 'control');
    if (ref.length) html += `<div class="nb-agentrow"><h4>Benchmark reference</h4><div class="nb-chips">${ref.map(a => chip(a.id, a.label, on(a.id), `title="${esc(a.summary || '')}"`)).join('')}</div></div>`;
    html += `<div class="nb-agentrow"><h4>Under evaluation</h4><div class="nb-chips">${vocab.filter(a => a.kind === 'evaluated').map(a => chip(a.id, a.label, on(a.id), `title="${esc(a.summary || '')}"`)).join('')}`
      + rec.customAgents.map((p, i) => `<span class="nb-customagent">${chip('custom-' + i, 'custom', on('custom-' + i))}<input data-custom-agent="${i}" value="${esc(p)}" placeholder="package.module:AgentClass" spellcheck="false" aria-label="Custom agent ${i + 1} import path">${button('<svg class="ic" aria-hidden="true"><use href="#i-x"/></svg>', `data-remove-custom-agent="${i}" aria-label="Remove custom agent ${i + 1}"`, 'nb-remove')}</span>`).join('')
      + button('<svg class="ic" aria-hidden="true"><use href="#i-plus"/></svg> Custom agent', 'id="nb-add-custom-agent"', 'nb-subtab') + '</div></div>';
    // Harbor's own agents: what the recipe's Harbor registers, once it has been scanned (Runner step).
    const builtin = vocab.filter(a => a.kind === 'builtin');
    html += builtin.length ? `<div class="nb-agentrow"><h4>Harbor built-in</h4><div class="nb-chips">${builtin.map(a => chip(a.id, a.label, on(a.id), `title="${esc(a.summary || '')}"`)).join('')}</div></div>`
      : `<p class="nb-note">Harbor's own agents are offered once the Harbor this recipe pins has been scanned: Runner step, <em>Install</em>.</p>`;

    html += `<div class="nb-agentrow"><h4>Controls</h4><div class="nb-chips">${ctl.map(a => chip(a.id, a.label, on(a.id), `title="${esc(a.summary || '')}"`)).join('')}</div></div>`;
    return html;
  };
  // Harbor's per-trial settings, shared by every selected agent.
  // Time limits per phase, in minutes, when the benchmark's declared
  // timeouts are recorded; the multipliers Harbor takes are derived from them
  // and kept out of sight. A benchmark with nothing recorded gets the multipliers.
  const timeLimits = rec => {
    const t = C.effectiveTimeouts(rec);
    if (!t) return `<div class="nb-two">${field('Agent timeout multiplier','timeoutMultiplier',rec.timeoutMultiplier,{type:'number',min:0.01,hint:'This benchmark has no recorded timeouts, so only the multiplier can be set: 1 keeps what each task declares.'})}${field('Agent setup timeout multiplier', 'setupTimeoutMultiplier', rec.setupTimeoutMultiplier, {type: 'number', min: 0.01, placeholder: '1'})}</div>`
      + `<div class="nb-two">${field('Verifier timeout multiplier', 'verifierTimeoutMultiplier', rec.verifierTimeoutMultiplier, {type: 'number', min: 0.01, placeholder: '1'})}${field('Environment build timeout multiplier', 'buildTimeoutMultiplier', rec.buildTimeoutMultiplier, {type: 'number', min: 0.01, placeholder: '1'})}</div>`;
    const fmt=s=>s==null?'–':s>=3600?(s/3600).toFixed(s%3600?1:0)+' h':s>=60&&s%60===0?(s/60)+' min':s>=600?(s/60).toFixed(1)+' min':s+' s';
    return `<div class="nb-note"><table class="nb-timeouts nb-timelimits"><thead><tr><th>Phase</th><th>Declared by the tasks</th><th>Time limit · minutes</th></tr></thead><tbody>${t.phases.map(p=>`<tr><td>${esc(p.label)}</td><td>${fmt(p.declared)}</td><td><input type="number" min="0.1" step="any" data-minutes="${p.key}" value="${p.minutes ?? ''}" aria-label="${esc(p.label)} time limit in minutes"></td></tr>`).join('')}</tbody></table></div>`;
  };
  const commonSettings = rec => `<div class="nb-categoryhead"><h3>Common settings</h3><p>Every trial, whichever agent runs it.</p></div>`
    + `<div id="nb-timeouts">${timeLimits(rec)}</div>`
    + `<div class="nb-two">${field('Attempts per task', 'attempts', rec.attempts, {type: 'number', min: 1, placeholder: '1'})}<span></span></div>`
;
  // One tab per selected agent: the parameters this catalogue knows for it,
  // its extra --ak list, and what else it needs.
  const agentTab = (rec, id) => {
    const a = C.agentById(id, rec);
    let html = `<div class="nb-categoryhead"><h3>${esc(agentLabel(id, rec))}</h3><p>${esc(a?.summary || (a?.custom ? 'Your own agent class, passed to Harbor by import path.' : ''))}</p></div>`;
    if (id === 'tau3-llm-agent') html += parameterRows(id)
      + field('Adapter directory · on the run target', 'adapterPath:' + id, C.adapterPath(rec, id), {list: 'nb-paths', hint: 'Harbor’s source tree holds this agent (adapters/tau3-bench). The run checks this directory before it starts; ~ is the run target’s home.'});
    if (!a?.custom && id !== 'tau3-llm-agent') html += `<p class="nb-note">Harbor lists this agent\'s own options with <code>harbor agents schema ${esc(a?.arg || id)}</code>; this catalogue records none for it.</p>`;
    html += `<div class="fl">Extra --ak for ${esc(agentLabel(id, rec))} only</div><div id="nb-parameters">${customRows(id)}</div>`;
    return html;
  };
  // The standard's recipe as the server compiles it from the definitions (POST
  // /new-run/runner). Nothing typed here is a command; Run sends the choices.
  let runnerOut = null, runnerKey = '', runnerOutKey = '', runnerTimer, runnerServed = null;
  // Served by's rows (servedRows above), given the models the server last named and what decided them (C.servedCompiled)
  const {field: servedField, sync: syncServed, acceptCompile} = servedRows({C, root, r, esc, button, compiled: () => runnerServed, providers: window.NulliusServingProviders,
    typing: role => !!root.querySelector(`[data-field="${role === 'model' ? role : role + '_model'}"][data-typing]`)});
  const {line: reasoningLine, head: reasoningHead, sync: syncReasoning} = reasoningSelects({C, root, r, esc, request: nulliusFetch, csrf: schema.csrf, compiled: () => runnerOut});
  // Switching runner keeps the recipe being edited, one per runner, for as long as the page is open: switching back finds it as it was.
  const keptByRunner = {};
  // Nullius's own mark for the standard; Harbor's for Harbor
  const runnerMark = x => x.standard ? '<span class="brand-mark nb-nullius-mark" aria-hidden="true"></span>'
    : '<svg aria-hidden="true"><use href="/static/brand/marks.svg#harbor"/></svg>';
  // A card per runner that runs the benchmark, alone when only one does: Harbor, and Nullius (the standard).
  const runnerCard = (x, on, label, summary, mark) => tile({attr: 'runner', key: x.key, on, mark, title: label, tip: summary || ''});
  const runnerStep = rec => {
    const has = C.runnersOf(C.benchKey(rec)), list = C.runners().filter(x => x.builtin && has.includes(x.key));
    const cards = list.length ? `<div class="nb-pick-grid">` + list.map(x => runnerCard(x, x.key === rec.harness, x.label, x.summary, runnerMark(x))).join('') + '</div>'
      : `<label class="nb-field ui-field-row"><span class="ui-field-copy">Runner</span><span class="nb-fixed">${esc((C.runners().find(x => x.key === rec.harness) || {}).label || rec.harness)}</span></label>`;
    return `<div class="nb-sectionhead"><h2>What runs it?</h2></div>` + cards + (rec.harness === 'harbor' ? harborPanel(rec) : '');
  };
  // the version a standard recipe names (``key@version``), '' for the default
  const versionOf = rec => C.isStandard(rec) && String(rec.benchmark || '').includes('@') ? String(rec.benchmark).split('@')[1] : '';
  // Every benchmark of both runners in one list, the Benchmarks page's (placeGrid, /new-run/benchmarks); picking one
  // sets the runner that runs it (Nullius when both do).
  const benchmarkStep = rec => {
    const sb = C.standardBase(rec);
    const versions = C.isStandard(rec) && sb && (sb.versions || []).length > 1
      ? `<label class="nb-field ui-field-row"><span class="ui-field-copy">Version of ${esc(sb.label)}<small>Each version pins its own upstream, datasets and proofs.</small></span><select data-std-version>${sb.versions.map(v => `<option value="${esc(v.ref)}" data-origin="${esc(v.origin)}" data-label="${esc(v.choice_label || v.label || v.version)}${v.default ? ' (default)' : ''}" ${v.ref === rec.benchmark || (v.default && rec.benchmark === sb.key) ? 'selected' : ''}>${esc(v.choice_label || v.label || v.version)}${v.origin === 'experiment' ? ' · Experiment' : ' · Official'}${v.default ? ' (default)' : ''}</option>`).join('')}</select></label>` : '';
    return `<div class="nb-sectionhead"><h2>Choose a benchmark.</h2></div><div id="nb-bench-grid"></div>` + versions;
  };
  // Put the recipe on a runner, keeping the one each runner had: the benchmark follows.
  const toRunner = (target, key) => {
    if (target !== r().harness) { keptByRunner[r().harness] = r(); recipe = keptByRunner[target] || (target === 'harbor' ? C.create() : C.createStandard(key)); runnerOut = null; runnerKey = ''; tab = 'select'; dropStartOverAsk(); }
    if (C.benchKey(r()) !== key) { if (C.isStandard(r())) C.setStandardBenchmark(r(), key); else C.setBenchmark(r(), key); }
  };
  // Branch, tag or commit first; then that kind's list, or the commit typed, for the
  // repository a Harbor is pinned from: `o.kindAttr` and `o.refAttr` name the data
  // attributes its two controls answer to.
  const KIND_LABEL = {branch: 'Branch', tag: 'Tag', commit: 'Commit'};
  const cap = s => s.charAt(0).toUpperCase() + s.slice(1);
  const refPicker = o => {
    const got = o.got || {loading: true}, kind = o.kind || 'commit';
    const lists = {branch: got.branches || [], tag: got.tags || []}, totals = {branch: got.branches_total || 0, tag: got.tags_total || 0};
    // A segmented control: one pill slides to the kind chosen (placeThumb), a kind with nothing to offer is dimmed.
    const segments = ['branch', 'tag', 'commit'].map(k => {
      const unknown = k !== 'commit' && (got.loading || got.error), none = k !== 'commit' && !unknown && !totals[k];
      const count = k === 'commit' ? '' : `<span class="nb-seg-count" aria-label="${totals[k] || 'none'}">${totals[k] || '0'}</span>`;
      return `<button type="button" class="nb-seg-btn" role="radio" aria-checked="${k === kind}" tabindex="${k === kind ? 0 : -1}" data-${o.kindAttr}="${k}" ${(unknown || none) && k !== kind ? 'disabled' : ''}>${KIND_LABEL[k]}${count}</button>`;
    }).join('');
    const said = got.loading ? 'Reading branches and tags…' : got.error ? cap(got.error) + '.' : '';
    let body;
    if (kind === 'commit') body = o.commitField;
    else {
      const list = lists[kind], extra = list.some(x => x.name === o.revision) ? [] : [{name: o.revision, date: '', commit: ''}];
      const option = x => `<option value="${esc(x.name)}" ${x.name === o.revision ? 'selected' : ''}>${esc(x.name)}${kind === 'branch' && x.name === got.default_branch ? ' · default' : ''}${x.date ? ' · ' + esc(x.date) : ''}${x.commit ? ' · ' + esc(x.commit.slice(0, 12)) : ''}</option>`;
      body = `<label class="nb-field">${KIND_LABEL[kind]}<select data-${o.refAttr} aria-label="${KIND_LABEL[kind]}">${extra.concat(list).map(option).join('')}</select>`
        + `<small>${totals[kind] > list.length ? (kind === 'tag' ? 'The ' + list.length + ' newest of ' + totals[kind] + '. ' : 'The first ' + list.length + ' of ' + totals[kind] + ', the default first. ') : ''}${o.notes[kind]}</small></label>`;
    }
    return `<div class="nb-field"><span>Version of ${esc(o.source)}</span>${segmented(o.seg, 'Version kind', segments)}${said || o.after ? `<small>${esc(said)}${o.after || ''}</small>` : ''}</div>` + body;
  };
  // Which Harbor runs a Harbor recipe (C.harborPin): one of the five newest
  // releases of the official package on PyPI, the newest preselected, or a repository
  // - a private fork included - at a branch, tag or commit, listed with this
  // machine's git credentials. Read after the page loads, never blocking it.
  // Its agents are asked of it on an explicit choice (a release or a ref
  // picked, or Install): the first ask builds a repository's commit
  // here, later asks read what was kept. Nothing is polled.
  const harbor = {releases: null, refs: {}, scans: {}, kept: {}};
  const harborPanel = rec => {
    const h = rec.harbor || {kind: 'release', version: '', extras: []};
    const kinds = [['release', 'Release'], ['repo', 'Repository']].map(([k, t]) => `<button type="button" class="nb-seg-btn" role="radio" aria-checked="${h.kind === k}" tabindex="${h.kind === k ? 0 : -1}" data-harbor-kind="${k}">${t}</button>`).join('');
    let body = '';
    if (h.kind === 'repo') {
      const url = C.harborRepoUrl(h.repo), got = url ? harbor.refs[url] : null;
      body = `<label class="nb-field">Repository<input data-harbor-repo aria-label="Harbor repository" value="${esc(h.repo || '')}" autocomplete="off" spellcheck="false"><small>owner/name or a git URL</small></label>`;
      if (url) {
        const head = ((got && got.branches) || []).find(x => x.name === h.revision)?.commit;
        body += refPicker({got, kind: h.revisionKind, revision: h.revision, source: C.repoLabel(url), seg: 'harbor-ref', kindAttr: 'harbor-ref-kind', refAttr: 'harbor-ref',
          after: got && !got.loading ? ' ' + button('<svg class="ic" aria-hidden="true"><use href="#i-refresh"/></svg> List again', 'data-harbor-refs-fresh', 'nb-inlinebutton') : '',
          commitField: `<label class="nb-field">Commit<input data-harbor-commit aria-label="Harbor commit" value="${esc(h.commit || '')}" autocomplete="off" spellcheck="false"><small>The full 40-character commit: it is the pin.</small></label>`,
          notes: {branch: 'Pinned at the commit shown' + (h.commit ? ', ' + h.commit.slice(0, 12) : '') + ': the recipe keeps it, and a later push to the branch changes nothing until it is chosen again.' + (head && h.commit && head !== h.commit ? ' The branch has moved to ' + head.slice(0, 12) + ' since; choose it again to move the pin.' : ''),
            tag: 'Pinned at the commit the tag names' + (h.commit ? ', ' + h.commit.slice(0, 12) : '') + '.'}});
      }
    } else {
      const got = harbor.releases || {loading: true}, versions = got.versions || [];
      if (got.loading) body = `<p class="nb-note">Reading Harbor's releases on PyPI…</p>`;
      else if (!versions.length) body = `<label class="nb-field">Version<input data-harbor-version aria-label="Harbor version" value="${esc(h.version || '')}" autocomplete="off" spellcheck="false"><small>${esc(cap(got.error || 'PyPI lists no release'))}. Type a version of the harbor package on PyPI.</small></label>`;
      else {
        // the five newest, and the recipe's own version when it is older than them
        const shown = versions.slice(0, 5), extra = !h.version || shown.some(v => v.version === h.version) ? [] : [{version: h.version, date: ''}];
        body = `<label class="nb-field">Version<select data-harbor-version aria-label="Harbor version">${shown.concat(extra).map(v => `<option value="${esc(v.version)}" ${v.version === h.version ? 'selected' : ''}>${esc(v.version)}${v === versions[0] ? ' · newest' : ''}${v.date ? ' · ' + esc(v.date) : ''}</option>`).join('')}</select>`
          + `<small>The five newest releases on PyPI.</small></label>`;
      }
    }
    return `<div class="nb-harbor"><div class="nb-sectionhead"><h3>Which Harbor?</h3></div><div class="nb-field"><span>Harbor</span>${segmented('harbor-kind', 'Harbor source', kinds)}</div>${body}${harborScanLine(rec)}</div>`;
  };
  // The pinned Harbor: installed here once (a repository's commit built), then asked for the agents it registers.
  const harborScanLine = rec => {
    const pin = C.harborPin(rec);
    if (!pin) return '';
    const s = harbor.scans[C.harborKey(pin)] || {state: 'absent'}, ask = t => schema.local ? ' ' + button(t, 'data-harbor-scan', 'nb-inlinebutton') : '';
    let html;
    if (s.state === 'scanning') html = `<p class="nb-note nb-harbor-busy" role="status">${esc(pin.kind === 'repo' ? 'Building harbor from ' + C.repoLabel(pin.url) + ' at ' + pin.commit.slice(0, 12) + ' here, then asking it for its agents…' : 'Installing harbor ' + pin.version + ' and asking it for its agents…')} The first time takes a minute or two.</p>`;
    else if (s.state === 'asking') html = `<p class="nb-note">Looking for what was kept of this Harbor…</p>`;
    else if (s.state === 'failed') html = `<p class="nb-error"><svg class="ic" aria-hidden="true"><use href="#i-alert-circle"/></svg> ${esc(s.error || 'the scan failed')}</p><p class="nb-note">The builder offers its own agents until this Harbor answers.${ask('Try again')}</p>`;
    else if (s.state === 'ready') {
      const n = (s.agents || []).length;
      html = `<p class="nb-note"><svg class="ic" aria-hidden="true"><use href="#i-check-circle"/></svg> ${esc(C.harborLabel({...pin, extras: []}))} installed · ${n} agent${n === 1 ? '' : 's'} on the Setup step</p>`;
    } else html = `<p class="nb-note">${esc(C.harborLabel({...pin, extras: []}))} is not installed here yet.${schema.local ? ask(pin.kind === 'repo' ? 'Build and install' : 'Install') : ' It is installed from a browser on the application host.'}</p>`;
    return html;
  };
  // The scan for the recipe's pin, when there is one, is what the agent list is merged with.
  const applyScan = () => {
    const rec = r(), pin = rec.harness === 'harbor' ? C.harborPin(rec) : null, s = pin ? harbor.scans[C.harborKey(pin)] : null;
    C.setScanned(s && s.state === 'ready' ? s.agents : null, pin && C.harborLabel({...pin, extras: []}));
  };
  const harborRedraw = () => { if (step === S.runner || step === S.agent || step === REVIEW) renderForm(); refreshPlan(); };
  async function askScan(build) {
    const rec = r(), pin = rec.harness === 'harbor' ? C.harborPin(rec) : null;
    applyScan();
    if (!pin) return;
    const key = C.harborKey(pin), had = harbor.scans[key];
    if (had && (['scanning', 'asking', 'ready'].includes(had.state) || !build)) return;
    if (build && !schema.local) return;
    harbor.scans[key] = {state: build ? 'scanning' : 'asking'};
    harborRedraw();
    let got;
    try {
      const res = build
        ? await nulliusFetch('/new-run/harbor/agents', {method: 'POST', headers: {'Content-Type': 'application/json', 'X-CSRF-Token': schema.csrf}, body: JSON.stringify({harbor: pin})})
        : await nulliusFetch('/new-run/harbor/agents?' + new URLSearchParams({kind: pin.kind, version: pin.version || '', repo: pin.repo || '', revisionKind: pin.revisionKind || '', revision: pin.revision || '', commit: pin.commit || ''}));
      got = await res.json().catch(() => ({}));
      if (!got.state) got = {state: build ? 'failed' : 'absent', error: got.error || 'HTTP ' + res.status};
      if (!build && got.state === 'failed') got = {state: 'absent'};
    } catch (e) { got = {state: build ? 'failed' : 'absent', error: String(e)}; }
    harbor.scans[key] = got;
    applyScan();
    harborRedraw();
  }
  async function loadReleases() {
    if (harbor.releases) return;
    harbor.releases = {loading: true};
    let got;
    try { const res = await nulliusFetch('/new-run/harbor/releases'); got = await res.json(); } catch { got = {versions: [], error: 'PyPI could not be read'}; }
    harbor.releases = got;
    if (step === S.runner) { renderForm(); refreshPlan(); }
  }
  async function loadRefs(url, fresh = false) {
    if (!url || (harbor.refs[url] && !fresh) || !schema.local) return;
    harbor.refs[url] = {loading: true};
    if (step === S.runner) renderForm();
    let got;
    try {
      const res = await nulliusFetch('/new-run/harbor/refs?' + new URLSearchParams({repo: url, ...(fresh ? {fresh: '1'} : {})}));
      got = await res.json();
    } catch { got = {error: 'the branches and tags could not be read'}; }
    harbor.refs[url] = got;
    // a repository just named: its default branch, at its commit, to start with
    const h = r().harbor;
    if (h && h.kind === 'repo' && C.harborRepoUrl(h.repo) === url && !h.commit && h.revisionKind !== 'commit' && !got.error) {
      const list = h.revisionKind === 'tag' ? got.tags || [] : got.branches || [], pick = list.find(x => x.name === (h.revision || got.default_branch)) || list[0];
      if (pick) { h.revision = pick.name; h.commit = pick.commit; }
    }
    if (step === S.runner) renderForm();
    refreshPlan();
    askScan(false);
  }
  // On every render: what the recipe's Harbor needs read, each read once a page.
  const harborFollow = () => {
    const rec = r();
    if (rec.harness !== 'harbor') return applyScan();
    loadReleases();
    if (rec.harbor && rec.harbor.kind === 'repo') loadRefs(C.harborRepoUrl(rec.harbor.repo));
    askScan(false);
  };
  // A release not chosen yet becomes the newest, in front of the person: on the Runner step only.
  const preselectRelease = () => {
    const rec = r(), h = rec.harbor, versions = (harbor.releases && harbor.releases.versions) || [];
    if (step === S.runner && rec.harness === 'harbor' && h && h.kind === 'release' && !h.version && versions.length) h.version = versions[0].version;
  };
  // A segmented control: the segments are buttons with role radio; one pill
  // slides under the chosen one. A re-render draws a new control, so the pill
  // starts where that control's last one was and slides from there. The chosen
  // segment is the group's one tab stop; the arrows choose (keydown below).
  // Harbor's own mark where Harbor fetches the tasks; a plain icon where no one's mark belongs. Square tiles, so
  // a mark is never read as a second radio button.
  const HARBOR_MARK = '<svg class="nb-radio-mark" aria-hidden="true"><use href="/static/brand/marks.svg#harbor"/></svg>';
  const iconTile = name => `<span class="nb-radio-mark nb-radio-icon" aria-hidden="true"><svg class="ic ic-lg"><use href="#i-${name}"/></svg></span>`;
  const SOURCE_MARK = { hub: HARBOR_MARK, registry: HARBOR_MARK,
    local: iconTile('folder'), generate: iconTile('wand') };
  const SOURCE_HINT = { hub: 'Harbor fetches the tasks when the run starts.', registry: 'Harbor fetches the tasks when the run starts.',
    local: 'Task folders already on disk. A run on a host is sent them.', generate: "Built first with the benchmark's own generator, into a folder you name." };
  const segmented = (name, label, segments) => `<div class="nb-seg" role="radiogroup" aria-label="${esc(label)}" data-seg="${name}"><span class="nb-seg-thumb" aria-hidden="true"></span>${segments}</div>`;
  const thumbAt = {};
  const placeThumb = () => {
    for (const seg of root.querySelectorAll('.nb-seg')) {
      const th = seg.querySelector('.nb-seg-thumb'), on = seg.querySelector('[aria-checked="true"]'), was = thumbAt[seg.dataset.seg];
      if (!th || !on) continue;
      const to = {left: on.offsetLeft, width: on.offsetWidth};
      if (was) { th.style.transition = 'none'; th.style.left = was.left + 'px'; th.style.width = was.width + 'px'; th.getBoundingClientRect(); th.style.transition = ''; }
      th.style.left = to.left + 'px'; th.style.width = to.width + 'px'; thumbAt[seg.dataset.seg] = to;
    }
  };
  // The provider is one whose key (an OpenAI-compatible endpoint: its URL) is set in Settings, each endpoint by its
  // name: a select of those alone, at any size; none set, an empty one. A recipe naming one whose key is not set keeps it,
  // shown as nothing chosen, until another is chosen. One set that cannot serve this recipe is shown greyed, with
  // the part it cannot serve.
  const providerField = (rec, offered) => {
    const kind = p => p.split(':')[0], set = C.available();
    const have = set.filter(p => offered.includes(kind(p))), current = C.choiceOf(rec);
    const refused = set.filter(p => !offered.includes(kind(p)));
    return select('Provider', 'provider', current, [...have.map(p => [p, C.labelOf(p)]),
      ...refused.map(p => [p, C.labelOf(p) + ' · does not serve ' + C.refusedPart(rec, kind(p)), true])], 'Choose a provider');
  };
  // The standard's, a role's on its line, the same choices; the judge's and the user simulator's are Same as the
  // agent, or another that serves chat.
  const roleProvider = (rec, role, who) => {
    const own = role !== 'model', offered = own ? C.roleProvidersOf() : C.providersOf(rec), agent = C.choiceOf(rec);
    const kind = p => p.split(':')[0], set = C.available();
    const have = set.filter(p => offered.includes(kind(p))), current = own ? (C.ownRole(rec, role) ? C.roleChoiceOf(rec, role) : '') : agent;
    // the agent's line: one set that cannot serve it, greyed, with what it cannot serve
    const refused = own ? [] : set.filter(p => !offered.includes(kind(p)));
    // only those set. A recipe's own choice not among them shows as none chosen.
    const shown = have.filter(p => !own || p !== agent);
    const options = [...(own ? ['', ...shown] : shown).map(p => [p, p ? C.labelOf(p) : 'Same as ' + who.toLowerCase().replace('module', 'Module')]),
      ...refused.map(p => [p, C.labelOf(p) + ' · does not serve ' + C.refusedPart(rec, kind(p)), true])];
    const none = !options.some(([v, , off]) => v === current && !off) ? '<option value="" selected hidden data-placeholder>Choose a provider</option>' : '';
    return `<select data-field="${own ? role + '_provider' : 'provider'}" aria-label="Provider, ${esc(own ? role : who.toLowerCase())}"${options.some(([, , off]) => !off) ? '' : ' disabled'}>${none}${options.map(([v, t, off]) => `<option value="${esc(v)}" ${v === current && !off ? 'selected' : ''}${off ? ' disabled' : ''}>${esc(t)}</option>`).join('')}</select>`;
  };
  // A role's model field, listing its own provider's models (model-picker.js), or its fixed model like the paper.
  // None while its provider is not one set in Settings, as its Provider list then shows none chosen.
  const modelInput = (rec, role, key, value, placeholder, name) => !C.available().includes(C.roleChoiceOf(rec, role)) ? '' : `<input aria-label="Model, ${esc(name.toLowerCase())}" data-field="${key}" value="${esc(value)}" list="nb-models" data-model-provider="${esc(C.roleChoiceOf(rec, role))}" placeholder="${esc(placeholder)}" autocomplete="off" spellcheck="false">`;
  const fixedModel = (value, whose) => `<span class="nb-fixed">${esc(value)} (${whose})</span>`;
  // One line of the Model step: the role, what it does on hover, its provider, model, reasoning and Served by. Each
  // cell's own word shows where the lines stack (a phone), the heads above them elsewhere.
  const cell = (word, html) => `<span class="nb-field std-role-cell"><small class="std-role-word">${word}</small>${html}</span>`;
  const roleLine = (rec, role, name, tip, model, who) => `<div class="std-role" data-role-line="${role}"><span class="ui-field-copy std-role-name"${tip ? ` title="${esc(tip)}"` : ''}>${esc(name)}</span>`
    + cell('Provider', roleProvider(rec, role, who)) + cell('Model', model) + cell('Reasoning', reasoningLine(rec, role))
    + cell(C.servedRoles(rec).includes(role) ? 'Served by' : '', servedField(rec, role)) + '</div>';
  // What Run waits for, said once here: a key not set, headed so, with its Settings link; a provider that cannot serve
  // the recipe as an error, left to a standard recipe's compile (localErrors, recipe.py). A set key says nothing.
  const keyLine = rec => {
    const blocked = C.providerBlocker(rec, ''), p = C.blockedProvider(rec);
    if (!blocked) return '';
    if (C.unservedBlocker(rec)) return C.isStandard(rec) ? '' : `<p class="nb-error">${esc(blocked)}</p>`;
    // none set: Settings opens on its providers, to add any; else on the key this recipe waits for
    const at = C.available().length ? C.needsOf(p) : 'providers';
    return note('Not set in Settings', esc(blocked) + (p ? ' ' + button('Settings', `data-href="/settings#${at}"`, 'nb-inlinebutton') : ''));
  };
  // The Nullius standard (C.isStandard): a benchmark, then an agent or a Module among every one there is - the
  // ones that have not proved the ports it needs shown greyed, with the reasons - a model and a scope.
  // what a unit is: the benchmark's, or a setup's own when only setups run (a conversation, where the paper batches its questions)
  const unitsOf = rec => { const b = C.standardBench(rec) || {}, runs = C.runsOf(rec), own = (b.setups || []).filter(x => runs.includes(x.key));
    return own.length && own.length === runs.length ? own[0].units : b.units || {noun: 'unit', nouns: 'units'}; };
  // the first clause of a long description, for a line; the whole goes in its title
  // settings as sub-tabs: [key, label, html]; the open one kept while it is there
  let setTab = '';
  const settingsTabs = panes => { panes = panes.filter(([, , h]) => h); if (!panes.length) return '';
    const open = panes.some(([k]) => k === setTab) ? setTab : panes[0][0];
    return `<div class="nb-sectionhead std-controlshead std-sethead"><h3>Settings</h3></div><nav class="nb-subtabs" aria-label="Settings">${panes.map(([k, l]) => button(esc(l), `data-set-tab="${esc(k)}" aria-pressed="${k === open}"`, 'nb-subtab')).join('')}</nav>`
      + panes.map(([k, , html]) => `<div data-settings-pane="${esc(k)}"${k === open ? '' : ' hidden'}>${html}</div>`).join(''); };
  // an option's key read as words: reasoning_effort -> Reasoning effort
  const words = k => { const t = String(k).replace(/[_-]+/g, ' ').trim(); return t.charAt(0).toUpperCase() + t.slice(1); };
  // A control's proof on a dataset: ✓ with what passed (when, in its title), ✕ with the value the last try
  // reached against its bound, or not run. Its source (nullius/standard/contract/definitions.py, SOURCES) is in its title.
  const SOURCE_SAYS = {official: 'from the authors', adapter: 'from Harbor\'s adapter', nullius: 'made by Nullius'};
  const bound = e => { const [k, v] = Object.entries(e || {})[0] || ['at_least', 1]; return [k === 'at_most' ? '>' : '<', v]; };
  // short: a proof that met a bound short of the full mark (prove.short_of) - its tick is not green, its bound on hover
  function proofOf(proven, failed, expect, short) {
    if (proven) return {state: short ? 'part' : 'ok', mark: 'check', text: (proven.passed || '') + (proven.limit ? ' · first ' + proven.limit : ''), title: [short, proven.limit && 'over the first ' + proven.limit, proven.shard && 'shard ' + proven.shard].filter(Boolean).join(' · ')};
    if (failed && failed.value !== undefined) { const [op, v] = bound(failed.expect || expect); return {state: 'no', mark: 'x', text: failed.value + ' ' + op + ' ' + v, title: 'not proven: ' + [failed.passed, ...(failed.problems || [])].filter(Boolean).join(' · ')}; }
    if (failed) return {state: 'no', mark: 'x', text: 'not proven', title: (failed.problems || []).join(' · ')};
    return {state: 'none', text: 'not run'};
  }
  const proofSpan = p => `<span class="std-proof std-proof-${p.state}" title="${esc(p.title || p.text)}">${p.mark === 'check' ? '<svg class="ic" aria-hidden="true"><use href="#i-check"/></svg>' : p.mark === 'x' ? '<svg class="ic" aria-hidden="true"><use href="#i-x-circle"/></svg>' : ''} ${esc(p.text)}</span>`;
  // A control or a check as a plain chip: its name and its proof; where the control comes from is in its title.
  const controlChip = (c, proof = true, of = '') => `<span class="std-ctl" title="${of ? esc(of) + ' · ' : ''}${esc((c.key === 'nop' ? 'no answer at all' : c.key === 'oracle' ? 'the reference answers' : '') + ': must score ' + (c.must || (c.key === 'nop' ? 'nothing' : 'everything')))} - ${esc(SOURCE_SAYS[c.source] || c.source)}: ${esc(c.from)}"><b>${esc(c.key)}</b>${of ? `<em>${esc(of)}</em>` : ''}`
    + (proof ? proofSpan(proofOf(c.proven, c.failed, c.expect, c.short)) : '') + '</span>';
  // A check's chips on the Setup step: its proof on each chosen dataset (the first when none is), never a sum,
  // since a proof is a dataset's own and datasets can share tasks (GSM8K-Platinum is GSM8K test, cleaned).
  // Several: one row each, named by its dataset.
  const controlChips = (o, b, ids) => { if (b.suite) return ''; const chosen = b.datasets.filter(x => ids.includes(x.id)), ds = chosen.length ? chosen : b.datasets.slice(0, 1);
    const chip = x => controlChip(((x || {}).controls || []).find(c => c.key === o.key) || {...o, from: o.summary}, true, ds.length > 1 ? x.label : '');
    return ds.length > 1 ? `<span class="std-ctls">${ds.map(chip).join('')}</span>` : chip(ds[0]); };
  const checkChip = (name, proven, failed, says) => { const p = proofOf(proven, failed); if (p.state === 'ok') { p.title = [says, proven.passed, p.title].filter(Boolean).join(' · '); p.text = ''; }
    return `<span class="std-ctl std-checkchip"><b>${esc(name)}</b>${proofSpan(p)}</span>`; };
  // The yes to an agent running as you: asked only for the local backend, where it is no sandbox. Its field names the
  // error asking for it, said under the box (fieldErrors).
  const consentBox = rec => `<label class="nb-field nb-consent"><span><input type="checkbox" data-field="unsandboxed" data-std-unsandboxed ${rec.unsandboxed ? 'checked' : ''}> Run it as me, not sandboxed</span></label>`;
  // A benchmark whose units each boot a VM of their own (OSWorld's guest): a Where option has a value declaring
  // one (needs.<value>.vm); vmMemory, that VM's memory in GB under the chosen values, 0 for none.
  const bootsVms = b => Object.values((b || {}).options || {}).some(o => o.step === 'where' && Object.values(o.needs || {}).some(n => n && n.vm));
  const vmMemory = (rec, b) => Math.max(0, ...Object.entries((b || {}).options || {}).filter(([, o]) => o.step === 'where')
    .map(([n, o]) => (((o.needs || {})[(rec.bench_options || {})[n] ?? o.default] || {}).vm || {}).memory_gb || 0));
  // Boat's sizes as the account offers them (nullius/standard/backends/boat.py, SIZES), each with why it cannot be chosen:
  // the account cannot start one, or it is too small to boot the unit's own VM (boat.fits).
  const boatSizes = (rec, b) => { const mem = vmMemory(rec, b);
    return ((schema.standardHere || {}).boatSizes || []).map(z => z.why ? {...z, note: 'Not on this account', why: 'Not on this account: ' + z.why}
      : mem && typeof z.memory_gb === 'number' && z.memory_gb <= mem ? {...z, note: 'Too small', why: `Too small for ${b.label}'s ${mem} GB VM`} : {...z, why: ''}); };
  // A container run's network tier (recipe.py: network, network_allow, network_hosts; run --network, --allow): what the
  // benchmark grants a unit beyond the model route, narrowed. Containers alone hold one, so it is asked under Container.
  function networkTier(rec, own) {
    const here = schema.standardHere || {}, tier = rec.network || '', allow = rec.network_allow || [], presets = C.networkPresets(rec) || [];
    // a setup runs the benchmark's own scripts, whose network no tier holds (recipe.py refuses it): nothing to choose
    const why = own ? `${own.label} runs the benchmark's own scripts, whose network no tier holds` : '';
    return '<div class="nb-sectionhead std-wherehead"><h3>Network</h3></div>'
      + `<div class="nb-pick-grid std-backends std-boat-sizes">${(here.networkTiers || []).map(t => tile({attr: 'std-network', key: t.key, on: tier === t.key && !(why && t.key),
          disabled: !!(why && t.key), why, note: why && t.key ? 'Not with ' + own.label : '', title: t.label, tip: t.says})).join('')}</div>`
      // what an allowlist lets through, under its own head: its presets are no more tiers
      + (tier === 'allowlist' && !why ? '<div class="nb-sectionhead std-wherehead"><h3>Allowlist</h3></div>'
        + (presets.length ? `<div class="nb-pick-grid std-backends std-boat-sizes">${presets.map(p => tile({attr: 'std-allow', key: p.key, on: allow.includes(p.key), title: p.label})).join('')}</div>` : '')
        + field('Hosts', 'network_hosts', rec.network_hosts || '', {placeholder: 'example.com:443 *.example.org'}) : '');
  }
  // The standard's Where step. Machines: hosts (this machine, Settings hosts; one shard each) or Boat sandboxes (a VM
  // per unit, as many at once as the account runs), never both. How it runs: on hosts, local processes or a container;
  // in a sandbox, or for a benchmark whose units boot VMs of their own (which a container cannot start), fixed.
  function standardWhere(rec) {
    const here = schema.standardHere || {}, list = C.whereList(rec), H = schema.hosts || [], b = C.standardBench(rec);
    const sandboxes = rec.backend === 'boat', vms = bootsVms(b), noun = unitsOf(rec).noun;
    if (vms && rec.backend === 'container') {                               // recipe.py refuses it: nothing to choose
      rec.backend = 'local'; delete rec.network; delete rec.network_allow; delete rec.network_hosts;      // a tier is a container's
    }
    C.keepContainer(rec);
    const backend = rec.backend || 'local';
    const selected = C.standardOthers(rec).filter(o => C.chosenOf(rec).includes(o.key));
    const dockerWhy = list.includes('local') && here.docker ? 'Not on this machine: ' + here.docker : '';
    // Review's rule (nullius/standard/pages/recipe.py): a setup's image installs what has an install; nothing else reaches its container
    const cannot = selected.some(o => o.setup) ? optionNeeds(rec).host.filter(n => (b.host || {})[n] && !b.host[n].install.length) : [];
    const containerWhy = dockerWhy || (cannot.length ? cannot.map(n => b.host[n].label).join(', ') + ' cannot be provided in a container: choose local processes.' : '');
    const agentRun = b && selected.some(o => !o.control && !o.setup && o.kind === 'agent');      // Review's rule (recipe.py): an agent runs as you
    const kind = (v, label, why = '') => `<button type="button" data-std-machines="${v}" aria-pressed="${(v === 'boat') === sandboxes}"${why ? ` disabled aria-disabled="true" title="${esc(why)}"` : ''}>${label}</button>`;
    const machine = (v, t, sub) => machineTile('std-where', v, t, sub, list.includes(v));
    const how = (v, t, sub, why) => tile({attr: 'std-backend', key: v, on: backend === v && !why, disabled: !!why, why, note: why ? (v === 'local' ? why : 'Not usable here') : v === 'local' ? 'Not sandboxed' : `Each ${noun} in a container`, mark: v === 'local' ? icon('terminal') : icon('container'), title: t, tip: sub});
    const dockerOnly = Object.entries((b || {}).environments || {}).filter(([, e]) => !e.local_ok).map(([n]) => n);
    const web = agentRun && Object.values((b || {}).environments || {}).some(e => e.network);   // an agent's public web proxy
    // a VM benchmark's provider of one value goes on the fixed line; several are its cards (benchOptions)
    const provider = vms && Object.values(b.options || {}).find(o => o.step === 'where' && o.values && o.values.length === 1 && Object.values(o.needs || {}).some(n => n && n.vm));
    let sizes = '';
    if (sandboxes && !here.boat) {
      const offered = boatSizes(rec, b), fit = offered.find(z => !z.why);
      if (fit && !offered.some(z => z.key === (rec.boat_size || 'small') && !z.why)) rec.boat_size = fit.key;
      const size = rec.boat_size || 'small';
      sizes = '<div class="nb-sectionhead std-wherehead"><h3>VM size</h3></div>'
        + `<div class="nb-pick-grid std-backends std-boat-sizes">${offered.map(z => tile({attr: 'std-boat-size', key: z.key, on: size === z.key && !z.why,
          disabled: !!z.why, why: z.why, note: z.note || z.spec, title: z.label})).join('')}</div>`;
    }
    return '<div class="nb-sectionhead"><h2>Where does it run?</h2></div>'
      + `<div class="std-machines" role="group" aria-label="Machines">${kind('hosts', 'Hosts')}${kind('boat', 'Sandboxes', here.boatKey ? here.boat || '' : '')}</div>`
      + (sandboxes ? `<div class="std-boat-card${here.boat ? ' off' : ''}"><strong><img class="std-boat-logo on-light-bg" src="/static/brand/boat.svg" alt="" aria-hidden="true"><img class="std-boat-logo on-dark-bg" src="/static/brand/boat-dark.svg" alt="" aria-hidden="true">Boat</strong>${here.boat ? (here.boatKey ? `<span class="nb-error">${esc(here.boat)}</span>` : button('Add API Key', 'data-href="/settings#sandbox-boat-key"', 'nb-inlinebutton std-boat-key')) : ''}</div>` + sizes
        : `<div class="nb-pick-grid nb-where std-hosts">${machine('local', 'This machine', 'Runs here')}${H.map(h => machine(h.entry, h.label, 'Over SSH')).join('')}</div>`
        + (list.some(w => w !== 'local') ? button('Test connection', 'id="nb-test-host"') + ' <span id="nb-hosttest" class="nb-note"></span>' : ''))
      + '<div class="nb-sectionhead std-wherehead"><h3>Isolation</h3></div>'
      + (sandboxes || vms
        ? (vms && !sandboxes ? `<div class="nb-fixed std-isolation"><span>As you, on the machine</span><small>A container that Nullius starts cannot start the ${esc(noun)}s' VMs</small></div>` : '')
          + `<div class="nb-fixed std-isolation"><span>${vms ? `Each ${esc(noun)} in its own VM` : `The agent alone in each ${esc(noun)}'s VM`}</span>`
          + `<small>${vms ? (provider ? (sandboxes ? `${esc((provider.names || {})[provider.values[0]] || words(provider.values[0]))}, inside the ${esc(noun)}'s Boat VM` : `${esc(provider.label)}: ${esc((provider.names || {})[provider.values[0]] || words(provider.values[0]))}, used by ${esc(b.label)} itself`) : '') : 'Answers and keys stay on this machine'}</small></div>`
        : `<div class="nb-pick-grid std-backends">${how('local', 'Local processes', 'Its commands run as you, on the machine, not sandboxed.', C.containerOnly(rec) ? `Every ${noun} needs a container` : '')}`
          + how('container', 'Container', web ? 'Sandboxed: Nullius starts a container for each unit, whose only ways out are its relay and a public web proxy.'
            : 'Sandboxed: Nullius starts a container for each unit, whose only way out is its relay.', containerWhy) + '</div>'
          + (backend === 'container' ? networkTier(rec, selected.find(o => o.setup)) : ''))
      + (b ? benchOptions(rec, b, 'where') : '')
      + (agentRun && backend === 'local' ? consentBox(rec) : '')
      + (dockerOnly.length && backend !== 'container' && agentRun ? `<p class="nb-note nb-error">${esc(dockerOnly.join(', '))}: ${dockerOnly.length > 1 ? 'these environments need' : 'this environment needs'} a container - ${sandboxes ? 'in a Boat VM' : 'on local processes'} their units are recorded as not run.</p>` : '')
      + (sandboxes ? '' : hostSetup(rec));
  }
  // What the chosen options of the benchmark need: an embedding model, requirements of the machine (standard.json host).
  function optionNeeds(rec) {
    const b = C.standardBench(rec), out = {embeddings: [], host: []};
    if (!b) return out;
    // each participant's values, as the run gets them (definitions.bench_options_of): the setups chosen, and
    // 'yours' for every agent, Module or check; an option applies under its setups and its `when`
    const runs = C.runsOf(rec), setups = (b.setups || []).map(x => x.key);
    const scopes = [...runs.filter(k => setups.includes(k)), ...(runs.some(k => !setups.includes(k)) || !runs.length ? ['yours'] : [])];
    for (const scope of scopes) {
      const opts = Object.entries(b.options || {}).filter(([, o]) => (!o.datasets.length || C.datasetsOf(rec).some(id => o.datasets.includes(id)))
        && (o.setups || ['yours']).some(s => s === scope || (scope === 'yours' && s === 'agent')));
      const vals = Object.fromEntries(opts.map(([n, o]) => [n, (rec.bench_options || {})[n]
        ?? (scope === 'yours' && o.yours && !Object.keys(o.by || {}).length ? o.yours : o.default)]));
      for (const [n, o] of opts) {
        if (!Object.entries(o.when || {}).every(([k, vs]) => vs.includes(vals[k] ?? (b.options[k] || {}).default))) continue;
        const need = (o.needs || {})[vals[n]] || {};
        if (need.embeddings && !out.embeddings.includes(need.embeddings)) out.embeddings.push(need.embeddings);
        for (const h of need.host || []) if (!out.host.includes(h)) out.host.push(h);
      }
    }
    return out;
  }
  // The machines' setup for those requirements: each chosen machine's state, a check, an install on an explicit
  // click (sudo -n: a machine whose sudo asks for a password is told the commands instead), the commands to copy.
  const hostState = {};                                       // benchmark:entry:requirement -> {missing, error, said}
  function hostSetup(rec) {
    const b = C.standardBench(rec), need = optionNeeds(rec).host;
    if (!b || !need.length) return '';
    // a container setup's image installs what it can, and Review refuses the rest: nothing is asked of a machine
    const chosen = C.standardOthers(rec).filter(o => C.chosenOf(rec).includes(o.key));
    if ((rec.backend || 'local') === 'container' && chosen.length && chosen.every(o => o.setup)) return '';
    const reqs = need.map(n => [n, (b.host || {})[n]]).filter(([, r]) => r);
    const local = ((schema.standardHere || {}).host || {})[b.key] || {};
    const lacks = [];                     // a chosen machine known to lack one: said once, under the requirements
    return reqs.map(([name, req]) => {
      const lines = req.install || [];
      const machines = C.whereList(rec);
      const rows = machines.map(w => {
        const st = hostState[b.key + ':' + w + ':' + name] || (w === 'local' ? {missing: local[name] ? {[name]: local[name]} : {}} : null);
        const missing = st && st.missing && st.missing[name];
        if (missing && missing.length) lacks.push(`${w === 'local' ? 'This machine' : C.machineLabel(w)} lacks ${req.label} (${missing.join(', ')})`);
        const state = !st ? 'Not checked' : st.error ? st.error : missing && missing.length ? 'Missing' : 'Ready';
        const attrs = `data-hostreq-name="${esc(name)}"`;
        return `<div class="std-hostreq-row">${machines.length > 1 || w !== 'local' ? `<strong>${esc(w === 'local' ? 'This machine' : C.machineLabel(w))}</strong>` : ''}`
          + `<span class="std-hostreq-names">${esc(req.summary || req.label)}</span>`
          + `<div class="std-hostreq-actions"><span class="${!st || st.error || missing && missing.length ? 'nb-error' : ''}"${missing ? ` title="${esc(missing.join(', '))}"` : ''}>${esc(state)}</span>`
          + button('Check', `data-hostreq-check="${esc(w)}" ${attrs}`, 'nb-button')
          + (lines.length && (missing && missing.length || st && st.error) ? button('Install', `data-hostreq-install="${esc(w)}" ${attrs}`, 'nb-button nb-primary') : '')
          + `</div>${st && st.said ? `<small>${esc(st.said)}</small>` : ''}</div>`;
      }).join('');
      return `<div class="nb-sectionhead std-wherehead"><h3>${esc(req.label)}</h3></div><div class="std-hostreq">${rows}`
        + (lines.length ? `<details><summary>Install manually</summary><div class="std-code"><div class="std-code-head"><span></span><button type="button" class="std-copy" data-copy-code>Copy</button></div><pre><code>${esc(lines.join('\n'))}</code></pre></div></details>` : '') + '</div>';
    }).join('') + (lacks.length ? `<p class="nb-note nb-error std-hostreq-lacks" role="status">${esc(lacks.join('; '))}: ${esc(b.label)} cannot run there. Run waits until it is there.</p>` : '');
  }
  async function hostReq(entry, what, name) {
    const rec = r(), b = C.standardBench(rec), key = b.key + ':' + entry + ':' + name;
    hostState[key] = {...(hostState[key] || {}), said: what === 'install' ? 'Installing…' : 'Checking…', error: ''};
    renderForm();
    try {
      const res = await nulliusFetch('/new-run/host/' + what, {method: 'POST', headers: {'X-CSRF-Token': schema.csrf},
        body: new URLSearchParams({entry, benchmark: b.key, requirements: name})});
      const j = await res.json();
      if (what === 'install' && j.ok) return hostReq(entry, 'check', name);
      hostState[key] = j.ok ? {missing: j.missing || {}} : {...(hostState[key] || {}), error: j.error || ('HTTP ' + res.status), said: j.manual ? 'Use Install manually below' : ''};
    } catch (e) { hostState[key] = {error: String(e)}; }
    renderForm();
  }
  // A benchmark's own options (a search, a mode), for the chosen datasets they apply to, and what a value needs of this
  // machine. Those an agent's or Module's run takes ('yours') on the Setup step, with the agents; those only a setup
  // takes (a retriever, a top-k of the paper's pipeline) in the procedure's tab, while it runs.
  // A benchmark with agents of its own: its agent option is each one's own choice, and an option whose `when` names
  // agents is in the tab of each of them (scope 'own', `agent` the one); else the options of `scope`.
  function benchOptions(rec, b, scope = 'yours', agent = null) {
    const local = ((schema.standardHere || {}).host || {})[b.key] || {};
    const chosen = C.runsOf(rec), owned = C.ownAgentsOf(b).length > 0;
    const given = {...(rec.bench_options || {}), ...(agent ? {agent: agent.agent} : {})};
    return Object.entries(b.options || {}).filter(([, o]) => !o.limit && o.step === (['where', 'dataset'].includes(scope) ? scope : ''))   // a bound of the upstream's own is with the limits
      .filter(([n, o]) => !owned || (n !== 'agent' && (scope === 'own') === !!(o.when || {}).agent))
      .filter(([, o]) => !o.datasets.length || C.datasetsOf(rec).some(id => o.datasets.includes(id)))
      // one that applies only under another's values (a top-k, only with a retrieval) is left out otherwise
      .filter(([, o]) => Object.entries(o.when || {}).every(([k, vs]) => vs.includes(given[k] ?? (b.options[k] || {}).default)))
      .filter(([, o]) => {
        if (scope === 'own') return true;
        const on = o.setups || ['yours'];
        if (o.step) return on.some(s => s === 'yours' ? chosen.some(k => !(b.setups || []).some(x => x.key === k)) : chosen.includes(s));
        const shared = on.includes('yours') && on.includes('original');
        if (scope === 'shared') return shared;
        if (shared) return false;
        // 'agent': an agent's run alone takes it, shown with the agents
        return scope === 'setup' ? !on.includes('yours') && !on.includes('agent') && on.some(k => chosen.includes(k)) : on.includes('yours') || on.includes('agent');
      })
      .map(([n, o]) => {
      // the defaults of the participants it applies to: the setups' own, an agent's or a Module's (yours) when it
      // has one; a value some setups alone take (only) is left out when none of them runs
      const yours = ['shared', 'yours'].includes(scope) && chosen.some(k => !(b.setups || []).some(x => x.key === k)),
        theirs = scope !== 'yours' && (o.setups || []).some(s => chosen.includes(s));
      const defaults = new Set([...(theirs || !yours ? [o.default] : []), ...(yours ? [o.yours && !Object.keys(o.by || {}).length ? o.yours : o.default] : [])]);
      const values = o.values && o.values.filter(v => !(o.only || {})[v] || o.only[v].some(s => chosen.includes(s)));
      const given_ = (rec.bench_options || {})[n], cur = given_ ?? [...defaults][0];
      if (values) o = {...o, values};
      if (scope === 'where' && o.values.length === 1 && Object.values(o.needs || {}).some(x => x && x.vm)) return '';   // on the How it runs line
      if (scope === 'where' && o.values.length === 1) return `<div class="nb-sectionhead std-wherehead"><h3 title="${esc(o.summary)}">${esc(o.label)}</h3></div><p class="nb-fixed"${(o.about || {})[cur] ? ` title="${esc(o.about[cur])}"` : ''}>${esc((o.names || {})[cur] || cur)}</p>`;
      if (o.pattern) return `<label class="nb-field std-optselect" title="${esc(o.summary)}${o.example ? esc(' e.g. ' + o.example) : ''}">${esc(o.label)}<input data-bench-opt-select="${esc(n)}" value="${esc(cur === o.default ? '' : cur)}" placeholder="${esc(o.default === 'default' && !o.limit ? 'Provider default' : o.default)}" aria-label="${esc(o.label)}" pattern="${esc(o.pattern)}" autocomplete="off" spellcheck="false"></label>`;
      const on = v => given_ === undefined ? defaults.has(v) : v === cur, radio = radioOf(o.values, on);
      const tileOf = v => { const need = (o.needs || {})[v] || {};
        const foot = [need.embeddings ? `<span class="nb-tick" title="${esc(need.embeddings)} through the run's relay">${need.embeddings.includes('/') ? 'OpenRouter key' : 'OpenAI or OpenRouter key'}</span>` : '',
          need.reranker ? `<span class="nb-tick">reranker ${esc(need.reranker)}</span>` : '',
          ...(need.host || []).filter(h => local[h]).map(h => `<span class="nb-tick no" title="${esc(((b.host || {})[h] || {}).summary || '')}">needs ${esc(((b.host || {})[h] || {}).label || h)}</span>`),
          defaults.has(v) ? '<span class="nb-tag">default</span>' : ''].join('');
        return tile({attr: 'bench-opt', key: n, data: ` data-bench-val="${esc(v)}"`, on: on(v), radio: radio(v), title: (o.names || {})[v] || v, mark: '', tip: (o.about || {})[v] || '', foot}); };
      return `<div class="nb-sectionhead std-wherehead"><h3 title="${esc(o.summary)}">${esc(o.label)}${o.datasets.length ? ' · ' + esc(o.datasets.join(', ')) : ''}</h3></div>`
        // by the data: every value with its line (or a need) - cards of one size, the line whole; plain values - one small
        // card each, all one size, or a select past five of them (a line some have is their tooltip)
        + (o.values.some(v => ((o.needs || {})[v] || {}).embeddings || ((o.needs || {})[v] || {}).reranker || (((o.needs || {})[v] || {}).host || []).some(h => local[h]))
          ? `<div class="nb-pick-grid std-optgrid" role="radiogroup" aria-label="${esc(o.label)}">${o.values.map(tileOf).join('')}</div>`
          : o.values.length > 5
          ? `<label class="nb-field std-optselect"><select data-bench-opt-select="${esc(n)}" aria-label="${esc(o.label)}">${o.values.map(v => `<option value="${esc(v)}"${v === cur ? ' selected' : ''} title="${esc((o.about || {})[v] || '')}">${esc(v === 'default' && !(o.names || {})[v] ? 'Default' : ((o.names || {})[v] || v) + (defaults.has(v) ? ' (default)' : ''))}</option>`).join('')}</select></label>`
          : `<div class="std-valgrid" style="--w:${Math.max(7, ...o.values.map(v => String((o.names || {})[v] || v).length))}ch" role="radiogroup" aria-label="${esc(o.label)}">${o.values.map(v => `<button class="nb-tile std-val" data-bench-opt="${esc(n)}" data-bench-val="${esc(v)}" ${radio(v)} title="${esc((o.about || {})[v] || (defaults.has(v) ? 'default' : v))}"><strong>${esc((o.names || {})[v] || v)}</strong>${defaults.has(v) ? '<small>default</small>' : ''}</button>`).join('')}</div>`);
    }).join('');
  }
  // Only credentials needing attention belong in the builder. Without a dataset's default
  // environment, a credential may be needed; task setup decides. Shared requirements appear once.
  // A data provider's token (its provider, not its name) is set in Data providers; the rest in Custom keys.
  function credentialWarnings(b, datasets) {
    const needed = new Map(), states = ((schema.standardHere || {}).licences || {})[b.key] || {};
    datasets.forEach(ds => Object.entries(b.environments || {}).filter(([n]) => !ds.environment || n === ds.environment)
      .forEach(([, e]) => (e.needs_secrets || []).forEach(s => { const had = needed.get(s.name) || {};
        needed.set(s.name, {required: had.required || !!ds.environment, provider: had.provider || s.provider || ''}); })));
    return [...needed].map(([name, {required, provider}]) => {
      const state = states[name];
      if (state && !state.expired) return '';
      const settings = provider
        ? button('Data providers', 'data-href="/settings#data-providers"', 'nb-inlinebutton')
        : button('Custom keys', `data-href="/settings#access-${esc(b.key)}"`, 'nb-inlinebutton');
      const what = provider ? `${esc(({huggingface: 'Hugging Face'})[provider] || provider)} token` : esc(name);
      return `<p class="nb-note nb-error">${state ? `Replace the expired ${what}` : `Add ${provider ? 'a ' : ''}${what}`} in ${settings}${required ? '' : ' (some tasks may need it)'}.</p>`;
    }).join('');
  }
  // one tile: {attr, key, on, title, mark, badges, line, note, meta, foot, data (more attributes), tip (its title), radio (its role
  // and state in a group that holds one value, radioOf; else a toggle)}
  const tile = t => `<button class="nb-tile${t.disabled ? ' nb-tile-unfit' : ''}" data-${t.attr}="${esc(t.key)}" ${t.radio || `aria-pressed="${t.on}"`}${t.data || ''}${t.disabled ? ` disabled aria-disabled="true" title="${esc(t.why || '')}"` : t.tip ? ` title="${esc(t.tip)}"` : ''}>`
    + `<span class="nb-tile-head">${t.mark ? `<span class="nb-mark">${t.mark}</span>` : ''}<strong>${esc(t.title)}</strong><span class="nb-tile-check" aria-hidden="true">${t.on ? '<svg class="ic"><use href="#i-check"/></svg>' : ''}</span></span>`
    + (t.badges || '')
    + (t.line ? `<span class="nb-tile-line" title="${esc(t.line)}">${esc(t.line)}</span>` : '') + (t.note ? `<span class="nb-tile-note">${esc(t.note)}</span>` : '')
    + (t.meta || t.foot ? `<span class="nb-tile-foot">${t.meta ? `<span>${esc(t.meta)}</span>` : ''}${t.foot || ''}</span>` : '') + '</button>';
  // A group that holds one value, as radios: radioOf(values, on)(v) is v's role and state. Its one tab stop is the first
  // checked, else the first (two are checked where each participant keeps its own default); the arrows choose (keydown below).
  const radioOf = (values, on) => { const stop = values.find(on) ?? values[0]; return v => `role="radio" aria-checked="${on(v)}" tabindex="${v === stop ? 0 : -1}"`; };
  // a machine to run on: this one or a host, its connection state filled in by Test connection
  const icon = name => `<svg class="ic ic-lg" aria-hidden="true"><use href="#i-${name}"/></svg>`;
  const machineTile = (attr, v, t, sub, on) => tile({attr, key: v, on, mark: v === 'local' ? icon('machine') : icon('network'), title: t, tip: sub,
    foot: v !== 'local' ? `<span class="nb-state nb-hoststate" data-host-state="${esc(v)}"></span>` : ''});
  // The grids drawn by the server and run by the card toolkit (tables.js): the Benchmark step's (/new-run/benchmarks,
  // one choice) and the standard's Setup step's for its benchmark (/new-run/agents, from the Agents page's entries).
  // Each is kept while what it draws is the same, so a search or a filter survives each render, and its cards are
  // pressed as the recipe chooses (nullius-pick changes the recipe).
  const grids = [
    {slot: 'nb-bench-grid', store: 'nb-bench-view', url: () => '/new-run/benchmarks?', chosen: rec => [C.benchKey(rec)], after: benchTasks},
    {slot: 'nb-agent-grid', store: 'nb-agent-view', url: rec => '/new-run/agents?' + new URLSearchParams({benchmark: rec.benchmark,
      ...((C.standardBench(rec) || {}).suite ? {members: JSON.stringify(C.datasetsOf(rec))} : {})}) + '&', chosen: rec => C.chosenOf(rec)},
  ];
  const memberEdits = memberChoices({C, r});
  const gridChoices = node => Object.fromEntries([...node.querySelectorAll('[data-pick]:not([disabled])')].map(e => {
    const ways = e.closest('[data-ways]')?.dataset.ways;
    return [e.dataset.pick, ways ? JSON.parse(ways) : null];
  }));
  const participantWays = (rec, o) => {
    const g = grids[1], ref = g.url(rec) + (g.view === 'table' ? 'view=table' : '');
    return g.node && g.ref === ref ? g.choices[o.key] : o.ways;
  };
  function membersChanged(before) {
    if (!memberEdits.mark(before)) return;
    const g = grids[1];
    g.ref = g.url(r()) + (g.view === 'table' ? 'view=table' : '');
    g.node = null;
    if (C.datasetsOf(r()).length) loadGrid(g, g.ref);
  }
  grids.forEach(g => { g.view = 'cards'; g.ref = ''; g.node = null; try { g.view = localStorage.getItem(g.store) === 'table' ? 'table' : 'cards'; } catch {} });
  const placeGrids = () => grids.forEach(placeGrid);
  function placeGrid(g) {
    const slot = $('#' + g.slot), rec = r();
    if (!slot) return;
    const ref = g.url(rec) + (g.view === 'table' ? 'view=table' : '');
    if (g.ref !== ref) { g.ref = ref; g.node = null; loadGrid(g, ref); }
    if (!g.node) { slot.setAttribute('aria-busy', 'true'); slot.innerHTML = '<div class="page-skeleton" aria-hidden="true">' + '<div class="skel skel-block"></div>'.repeat(3) + '</div>'; return; }
    slot.replaceWith(g.node);
    const chosen = g.chosen(rec);
    g.node.querySelectorAll('[data-pick]').forEach(b => {   // a card's toggle, or a row's box
      const on = !b.disabled && chosen.includes(b.dataset.pick);
      if (b.type === 'checkbox' || b.type === 'radio') b.checked = on; else b.setAttribute('aria-pressed', String(on));
    });
    // a choice made elsewhere (a recipe loaded) that the filters hide: the toolkit draws again, and it shows
    if (g.node.dataset.wired && [...g.node.querySelectorAll('[data-pick]')].some(b => b.matches('[aria-pressed="true"], :checked') && b.closest('[data-card], tr').hidden))
      g.node.querySelector('[data-search]')?.dispatchEvent(new Event('input'));
    g.after?.();
    if (!g.node.dataset.wired) {
      g.node.dataset.wired = '1';
      const cards = g.node.querySelector('[data-cards]'), table = g.node.querySelector('table[data-table]');
      if (cards) NulliusTable.cards(cards);
      const setups = g.node.querySelector('[data-setup-picks]');
      if (setups) NulliusTable.picks(setups);
      if (table) { NulliusTable.sticky(table); NulliusTable.wire(table); }
      g.node.querySelectorAll('.seg-toggle a').forEach(a => a.addEventListener('click', e => {
        e.preventDefault();
        g.view = new URL(a.href).searchParams.get('view') === 'table' ? 'table' : 'cards';
        try { localStorage.setItem(g.store, g.view); } catch {}
        placeGrid(g);
      }));
    }
  }
  // Tasks of a benchmark with versions (data-tasks, {version: {text, label}}, the default's under ''): the
  // chosen benchmark's as the version the recipe names reads, any other's its default's
  function benchTasks() {
    const rec = r(), on = C.benchKey(rec), v = versionOf(rec);
    root.querySelectorAll('#nb-bench-grid [data-tasks]').forEach(el => {
      const key = el.querySelector('[data-pick]')?.dataset.pick;
      const by = JSON.parse(el.dataset.tasks), t = by[key === on && by[v] ? v : ''];
      const dd = el.querySelector('.bench-stats dd'), dt = el.querySelector('.bench-stats dt'), td = el.querySelector('td[data-col="tasks"] > span');
      if (dd) { dd.textContent = t.text; dt.textContent = t.label; }
      if (td) td.textContent = t.text;

    });
  }
  async function loadGrid(g, ref) {
    const request = g.request = {}, edit = g === grids[1] ? memberEdits.pending() : null;
    const res = await nulliusFetch(ref).catch(() => null);
    const html = res && res.ok ? await res.text().catch(() => null) : null;
    if (g.request !== request || g.ref !== ref) return;   // another request, benchmark or view superseded this one
    if (html === null) {         // said once; the next render asks again
      g.ref = '';
      const slot = $('#' + g.slot);
      if (slot) { slot.removeAttribute('aria-busy'); slot.innerHTML = '<p class="nb-note nb-error">Could not load the list. Change step and come back to try again.</p>'; }
      return;
    }
    g.node = Object.assign(document.createElement('div'), {id: g.slot, innerHTML: html});
    g.choices = gridChoices(g.node);
    const removed = memberEdits.accept(edit, g.choices);
    if (removed) {
      if (removed.length) status('Removed setups that cannot run every selected member: ' + removed.map(k => C.standardOthers(r()).find(o => o.key === k)?.label || k).join(', ') + '.');
      refreshPlan();
    }
    if (g === grids[1]) renderForm();
    placeGrid(g);
  }
  function modelChoiceCards(rec) {
    if ((C.standardBench(rec) || {}).suite) return '';     // each member keeps its own judge and user simulator
    const hasPaper = C.paperOffered(rec), on = rec.model_choice || 'any';
    return `<div class="nb-pick-grid std-optgrid" role="group" aria-label="Model choice">${tile({attr:'model-choice',key:'paper',title:'Like the paper',on:on==='paper',disabled:!hasPaper,why:'Paper models unavailable',note:hasPaper?'':'Paper models unavailable'})}`
      + (C.leaderboard(rec) ? tile({attr:'model-choice',key:'leaderboard',title:'Like the leaderboard',on:on==='leaderboard'}) : '')
      + `${tile({attr:'model-choice',key:'any',title:'Any of your choice',on:on==='any'})}</div>`;
  }
  function standardForm(rec) {
    const st = C.standard(), b = C.standardBench(rec);
    if (!b) return note('Choose a benchmark first', button('Benchmark step', `data-step="${S.benchmark}"`, 'nb-inlinebutton'));
    const u = unitsOf(rec);
    if (step === S.dataset) {
      // a benchmark whose lists name the one they are cut from: one dataset each list cut from none, its cuts drawn
      // under Which tasks? as its own task sets (familyChoice); the recipe still names the list a run runs
      const nested = C.nestedDatasets(b), chosen = C.datasetsOf(rec);
      const shown = nested ? b.datasets.filter(x => !x.subset_of) : b.datasets;
      const on = x => nested ? chosen.some(id => C.wholeOf(b, id) === x.id) : chosen.includes(x.id);
      const du = b.units || {noun: 'unit', nouns: 'units'};   // a dataset's count, and a task set's, is the benchmark's, whoever runs it
      const labels = x => !x.labels ? '' : ['capabilities', 'domains'].map(family => !x.labels[family].length ? ''
        : `<span class="run-tags" role="group" aria-label="${esc(words(family) + ': ' + x.labels[family].join(', '))}">${x.labels[family].map(a => `<span class="cat-tag">${esc(a)}</span>`).join('')}</span>`).join('')
        + x.labels.notes.map(n => `<span class="muted small">${esc(n)}</span>`).join('');
      return `<div class="nb-sectionhead"><h2>${b.suite ? 'Members' : 'Which datasets?'}</h2>`
        + (b.suite ? '<div class="bench-card-actions"><button type="button" class="btn ghost sm" data-std-members="all">Select all</button><button type="button" class="btn ghost sm" data-std-members="none">Unselect all</button></div>' : '') + '</div>'
        + `<div class="nb-pick-grid std-optgrid"${b.suite ? ' data-suite-members' : ''}>${shown.map(x => tile({attr: 'std-dataset', key: x.id, on: on(x), title: x.label,
          tip: x.summary || '', badges: b.suite ? labels(x) : '', meta: x.units ? x.units + ' ' + (x.units === 1 ? du.noun : du.nouns) : '', foot: b.suite ? '' : datasetChecks(b, x)})).join('')}</div>`
        + (b.suite ? ''
          : b.datasets.filter(x => chosen.includes(x.id)).map(x => (nested ? familyChoice(rec, b, x, du) : taskSetChoice(rec, b, x, du)) + startChoice(rec, b, x, du)).join('')
            + benchOptions(rec, b, 'dataset') + credentialWarnings(b, b.datasets.filter(x => chosen.includes(x.id))));
    }
    if (step === S.agent) {
      const agent = b.family === 'agent', all = C.standardOthers(rec), others = all.filter(o => !o.control && (!o.setup || o.own));
      const setups = all.filter(o => o.setup && !o.own), controls = all.filter(o => o.control);
      // each chosen agent's options, at its vendor's default unless changed: {ref: {name: word}}
      const chosen = others.filter(o => C.chosenOf(rec).includes(o.key) && !o.why.length), mine = chosen.filter(o => !o.own);
      const optionsOf = o => { const mine = (rec.options || {})[o.key] || {}, opts = Object.entries(o.options || {});
        return !opts.length ? '' : `<div class="std-options">` + opts.map(([n, x]) => {
          const label = x.label || words(n);
          // one the benchmark sets for every agent that has it (recipe.py: agent_options), as its rules require
          if ((b.agent_options || {})[n] !== undefined) return fixed(label, (x.names || {})[b.agent_options[n]] || b.agent_options[n], b.label);
          // one a network tier sets the same way (network_requirements.AGENT_OPTIONS): no proxy holds a provider's own search
          const held = rec.network ? (schema.standardHere || {}).networkAgentOptions || {} : {};
          if (held[n] !== undefined) return fixed(label, (x.names || {})[held[n]] || held[n], 'Network');
          const ways = n === 'way' ? participantWays(rec, o) : null;
          const cur = mine[n] ?? ways?.[0] ?? x.default;
          const values = ways ? x.values.filter(v => ways.includes(v) || v === cur) : x.values;
          return x.values
            ? `<label class="nb-field std-optselect" title="${esc(x.summary)}">${esc(label)}<select data-std-option="${esc(n)}" data-std-option-of="${esc(o.key)}">${values.map(v => `<option value="${esc(v)}" ${v === cur ? 'selected' : ''} ${ways && !ways.includes(v) ? 'disabled' : ''}>${esc((x.names || {})[v] ? x.names[v] + (v === x.default ? ' (default)' : '') : v === 'default' ? 'Default' : v + (v === x.default ? ' (default)' : ''))}</option>`).join('')}</select></label>`
            : `<label class="nb-field std-optselect" title="${esc(x.summary)}${x.example ? esc(' e.g. ' + x.example) : ''}">${esc(label)}<input data-std-option="${esc(n)}" data-std-option-of="${esc(o.key)}" value="${esc(mine[n] ?? '')}" placeholder="${esc(x.default ?? '')} (its default)" spellcheck="false" autocomplete="off"></label>`;
        }).join('') + '</div>'; };
      // the chosen ones' settings, one tab each: the benchmark's own way, the benchmark's settings every agent takes, each one's own
      const controlTile = o => tile({attr: 'std-other', key: o.key, on: C.chosenOf(rec).includes(o.key), mark: o.key === 'nop' ? '<span class="brand-mark" aria-hidden="true"></span>' : icon('oracle'), title: o.label,
        tip: o.summary + (b.judged ? ' The judge still runs.' : ''), foot: controlChips(o, b, C.datasetsOf(rec))});
      const onSetups = setups.filter(o => C.chosenOf(rec).includes(o.key)).concat(chosen.some(o => o.own) ? [{label: b.procedure}] : []);
      return `<div class="nb-sectionhead"><h2>How should it answer?</h2></div>`
        + '<div id="nb-agent-grid"></div>'
        + (others.length || setups.length ? '' : note('None yet', 'Bring one in with the /import-standard skill, or by hand: docs/standard.md.'))
        + settingsTabs([
            ...(chosen.length || onSetups.length ? [['shared', 'Every setup', benchOptions(rec, b, 'shared')]] : []),
            ...(C.runsOf(rec).includes('original') ? [['setup', b.procedure, benchOptions(rec, b, 'setup')]] : []),
            ...(mine.length ? [['yours', agent ? 'Selected agents' : 'Selected Modules', benchOptions(rec, b)]] : []),
            ...chosen.map(o => [o.key, o.label, o.own ? benchOptions(rec, b, 'own', o) : optionsOf(o)])])
        + (controls.length ? `<div class="nb-sectionhead std-controlshead std-sethead"><h3>Checks</h3></div><div class="nb-pick-grid">${controls.map(controlTile).join('')}</div>` : '')
        ;
    }
    if (step === S.model && C.standardKeyless(rec))
      return `<div class="nb-sectionhead"><h2>Choose the model.</h2></div>` + note('No model needed', 'A control calls no model, and its run is handed no key at all.');
    if (step === S.model) {
      const lb = rec.model_choice === 'leaderboard' ? C.leaderboard(rec) : null, paper = rec.model_choice === 'paper' || !!lb;
      // a line per role: the agent's model, the user simulator its conversations need, the judge that grades - each its
      // official one unless named; like the paper, the official one; like the leaderboard, its own and the options it fixes
      const who = 'Main model';
      const lines = [roleLine(rec, 'model', who, '', modelInput(rec, 'model', 'model', rec.model, paper && C.paperListed(rec) ? 'Choose a paper model' : 'Search or enter a model ID', who), who)];
      if (b.simulator) lines.push(roleLine(rec, 'simulator', 'User simulator', (b.needs.includes('agent.conversation/v1') ? 'Plays the user in every conversation.' : 'Plays the desktop’s chat contacts.') + ' Empty: ' + b.label + "'s official one; another compares only with runs that used it.",
        paper ? fixedModel(lb && lb.simulator || b.simulator, lb && lb.simulator ? 'leaderboard' : 'official') : modelInput(rec, 'simulator', 'simulator_model', rec.simulator_model || '', b.simulator + ' (official)', 'User simulator'), who));
      if (b.judge) lines.push(roleLine(rec, 'judge', 'Judge', b.judge_retired ? 'Grades the answers.' : 'Grades the answers. Empty: ' + b.label + "'s official judge; another compares only with runs that used it.",
        paper ? fixedModel(lb && lb.judge || C.judgeOf(rec), lb && lb.judge ? 'leaderboard' : 'official') : modelInput(rec, 'judge', 'judge_model', rec.judge_model || '', b.judge_retired ? 'Search or enter a model ID' : C.judgeOf(rec) + ' (official)', 'Judge'), who));
      // a judge beside the benchmark's score, never its own: run only when a model is named
      if (b.experiment_judge && !paper) lines.push(roleLine(rec, 'judge', b.experiment_judge.label + ' (experiment)', 'A second score beside ' + b.label + "'s, never in its place. Empty: none. Its source used " + b.experiment_judge.model + '.',
        modelInput(rec, 'judge', 'judge_model', rec.judge_model || '', 'None', b.experiment_judge.label), who));
      // the Model heading, only while a line shows a model
      const modelHead = /list="nb-models"|class="nb-fixed"/.test(lines.join('')) ? 'Model' : '';
      return `<div class="nb-sectionhead"><h2>Choose the model.</h2></div>` + modelChoiceCards(rec)
        + `<div class="std-roles" role="group" aria-label="Models"><div class="std-roles-head" aria-hidden="true"><span></span><small>Provider</small><small>${modelHead}</small><small data-reasoning-head>${reasoningHead(rec)}</small><small>${C.servedRoles(rec).length ? 'Served by' : ''}</small></div>${lines.join('')}</div>`
        + (lb ? Object.entries(lb.bench_options || {}).map(([k, v]) => fixed((b.options[k] || {}).label || k, ((b.options[k] || {}).names || {})[v] || v, 'leaderboard')).join('') : '')
        + keyLine(rec);
    }
    if (step === S.limits) {
      const sets = b.datasets.filter(x => C.datasetsOf(rec).includes(x.id)), per = sets.length > 1 ? ' of each dataset' : '';
      // empty is the default, shown as the placeholder: every unit, one at a time, one attempt
      const ds = sets.length === 1 ? sets[0] : null, mine = ds && (ds.sets || []).find(s => s.name === ((rec.task_sets || {})[ds.id] || '').split('@')[0]);
      const all = mine ? String(mine.units) : ds && ds.units ? String(ds.units) : 'all', most = /^\d+$/.test(all) ? all : '';
      // the field takes that many at most: more would be all of them
      return '<div class="nb-sectionhead"><h2>Scope</h2></div><div class="nb-two">'
        + field('Number of ' + u.nouns, 'limit', rec.limit, {type: 'number', min: 1, max: most, placeholder: all,
            hint: 'Empty: all' + (most ? ' ' + most : '') + per + '. Else the first ones, in order.'})
        + field('Concurrent ' + u.nouns, 'concurrency', rec.concurrency, {type: 'number', min: 1, placeholder: rec.backend === 'boat' ? String((schema.standardHere || {}).boatSlots || 'Boat\'s limit') : '1'}) + '</div>'
        + '<div class="nb-two">' + field('Attempts per ' + u.noun, 'repeat', rec.repeat || '', {type: 'number', min: 1, placeholder: '1',
            hint: 'Each ' + esc(u.noun) + ' is run and scored this many times.'})
        + field('Retries after an error', 'retries', rec.retries ?? '', {type: 'number', min: 0, max: 9, placeholder: String(b.retries || 0),
            hint: 'Retry errors such as rate limits or crashes, but not failed ' + esc(u.nouns) + '.'}) + '</div>'
        // a conversation's most agent turns (recipe.py: run --max-turns): only a benchmark that holds conversations has turns
        + ((b.needs || []).includes('agent.conversation/v1')
          ? field('Turns per conversation', 'turns', rec.turns ?? '', {type: 'number', min: 1, placeholder: String((b.timeouts || {}).turns || ''),
              declared: ((b.timeouts || {}).catalogue || []).includes('turns')}) : '')
        // the most model calls a unit's agent may make, the whole unit through (recipe.py: run --max-calls); none calls no model
        // an agent's alone: a Module's route carries the benchmark's reader too (run.py refuses it)
        + (C.standardKeyless(rec) || (b.needs || []).some(n => n.startsWith('cap.')) ? '' : field('Model calls per ' + u.noun, 'max_calls', rec.max_calls ?? '', {type: 'number', min: 1, placeholder: 'none'}))
        // the whole run's, shared by its jobs (recipe.py); a run that calls no model spends nothing: no cap to offer
        + (C.standardKeyless(rec) ? '' : field('Spending cap (USD)', 'max_usd', rec.max_usd ?? '', {type: 'number', min: 0, placeholder: 'none'})
          + field('Spending cap per ' + u.noun + ' (USD)', 'max_usd_per_unit', rec.max_usd_per_unit ?? '', {type: 'number', min: 0, placeholder: 'none'})
          + exchangesKept(rec))
        + standardTimeLimits(rec, b, u) + benchLimits(rec, b);
    }
    return '';
  }
  // What each unit's relay keeps of its agent's calls, read on the trial's Conversation tab (recipe.py: run --exchanges):
  // the pictures and the text, the text alone (each picture's size and kind kept), or nothing; small cards, the first the default
  const KEEPS = [['whole', 'Pictures and text'], ['text', 'Text alone'], ['off', 'Nothing']];
  const exchangesKept = rec => { const radio = radioOf(KEEPS.map(([v]) => v), v => (rec.exchanges || 'whole') === v);
    return '<div class="std-exchanges-row"><span class="ui-field-copy" title="What each trial keeps of its calls to the model, shown on its Conversation tab. The pictures take most of the room.">Model calls saved</span>'
      + `<div class="std-valgrid std-exchanges" role="radiogroup" aria-label="Model calls saved">${KEEPS.map(([v, t]) => `<button type="button" class="nb-tile std-val" data-std-exchanges="${v}" ${radio(v)}><strong>${t}</strong></button>`).join('')}</div></div>`; };
  // A chosen dataset's tasks: all of them, or one of its task sets (its name, its number of tasks), small cards, a
  // select past five; and the page of its tasks, where a set is made. A recipe from before sets were frozen may name
  // one NAME@N: it is that set.
  function taskSetChoice(rec, b, x, u) {
    const on = (rec.task_sets || {})[x.id] || '', sets = x.sets || [], ref = s => s.name;
    const all = 'All ' + (x.units ? x.units + ' ' : '') + u.nouns;
    const page = `/benchmarks/${encodeURIComponent(b.key)}/tasks/${encodeURIComponent(x.id)}`;
    const picked = sets.find(s => on === s.name || on.split('@')[0] === s.name);
    // a set made at another version of the benchmark says which: the run refuses a task that version lacks
    // a set of several datasets says so: its ids here, of all it holds
    const made = s => (s.version && b.version && s.version !== b.version ? ' · made at ' + s.version_label : '')
      + ((s.datasets || []).length > 1 ? ` · ${s.whole} in ${s.datasets.length} datasets` : '');
    const choice = sets.length + 1 > 5
      ? `<label class="nb-field">Tasks of ${esc(x.label)}<select data-std-taskset-select="${esc(x.id)}"><option value="">${esc(all)}</option>`
        + sets.map(s => `<option value="${esc(ref(s))}" ${s === picked ? 'selected' : ''}>${esc(s.label)} · ${s.units} ${esc(u.nouns)}${esc(made(s))}</option>`).join('')
        + (on && !picked ? `<option value="${esc(on)}" selected>${esc(on)}</option>` : '') + '</select></label>'
      : `<div class="nb-pick-grid std-optgrid">` + [tile({attr: 'std-taskset', key: '', data: ` data-of="${esc(x.id)}"`, on: !on, title: all}),
          ...sets.map(s => tile({attr: 'std-taskset', key: ref(s), data: ` data-of="${esc(x.id)}"`, on: s === picked, title: s.label, tip: s.description || '',
            meta: `${s.units} ${s.units === 1 ? u.noun : u.nouns}${made(s)}`})),
          ...(on && !picked ? [tile({attr: 'std-taskset', key: on, data: ` data-of="${esc(x.id)}"`, on: true, title: on})] : [])].join('') + '</div>';
    // the dataset's name only where several are chosen: one chosen is the one above
    const head = C.datasetsOf(rec).length > 1 ? esc(x.label) + ': which tasks?' : 'Which tasks?';
    return `<div class="nb-sectionhead std-sethead"><h3>${head}</h3><a class="btn ghost sm" href="${page}${picked ? '?set=' + encodeURIComponent(picked.name) : ''}">${picked ? 'Open ' + esc(picked.name) : 'Choose its tasks'} <svg class="ic" aria-hidden="true"><use href="#i-chevron-right"/></svg></a></div>` + choice;
  }
  // a dataset's proofs as its card shows them: its controls, then whether its ids are stable and nothing leaks
  const datasetChecks = (b, x) => (x.controls || []).map(c => controlChip(c)).join('') + checkChip('stable', (x.proofs || {}).units, (x.failed || {}).units, 'the same ids twice, each unique')
    + ((b.controls || []).some(c => c.key === 'oracle') ? checkChip('no leak', (x.proofs || {}).leak, (x.failed || {}).leak, 'nothing of the reference shows before the run') : '');
  // Which tasks? of a benchmark whose lists are cut from one (subset_of): all of it, the benchmark's own sets (its
  // lists cut from it), then the user's sets of any of them. A choice names the list the run runs (data-was: the
  // one chosen before) and, for a user's set, the set
  function familyChoice(rec, b, x, u) {
    const whole = b.datasets.find(d => d.id === C.wholeOf(b, x.id)) || x, cuts = b.datasets.filter(d => d.subset_of === whole.id);
    const on = (rec.task_sets || {})[x.id] || '', many = n => n + ' ' + (n === 1 ? u.noun : u.nouns), was = ` data-was="${esc(x.id)}"`;
    const mine = [whole, ...cuts].flatMap(d => (d.sets || []).map(s => ({...s, of: d})));
    const picked = mine.find(s => s.of.id === x.id && s.name === on.split('@')[0]);
    const made = s => s.version && b.version && s.version !== b.version ? ' · made at ' + s.version_label : '';
    const own = [tile({attr: 'std-family', key: whole.id, data: was, on: x.id === whole.id && !on, title: 'All of it', meta: whole.units ? many(whole.units) : ''}),
      ...cuts.map(d => tile({attr: 'std-family', key: d.id, data: was, on: x.id === d.id && !on, title: d.label, tip: d.summary || '',
        meta: d.units ? many(d.units) : '', foot: datasetChecks(b, d)}))];
    const yours = [...mine.map(s => tile({attr: 'std-family-set', key: s.name, data: was + ` data-in="${esc(s.of.id)}"`, on: s === picked, title: s.label,
        tip: s.description || '', meta: many(s.units) + made(s)})),
      ...(on && !picked ? [tile({attr: 'std-family-set', key: on, data: was + ` data-in="${esc(x.id)}"`, on: true, title: on})] : [])];
    const page = `/benchmarks/${encodeURIComponent(b.key)}/tasks/${encodeURIComponent(picked ? picked.of.id : whole.id)}`;
    const head = C.datasetsOf(rec).length > 1 ? esc(whole.label) + ': which tasks?' : 'Which tasks?';
    return `<div class="nb-sectionhead std-sethead"><h3>${head}</h3><a class="btn ghost sm" href="${page}${picked ? '?set=' + encodeURIComponent(picked.name) : ''}">${picked ? 'Open ' + esc(picked.label) : 'Choose its tasks'} <svg class="ic" aria-hidden="true"><use href="#i-chevron-right"/></svg></a></div>`
      + `<div class="nb-pick-grid std-optgrid">${own.join('')}</div>` + (yours.length ? `<div class="nb-pick-grid std-optgrid std-yoursets" aria-label="Your task sets">${yours.join('')}</div>` : '');
  }
  // A chosen dataset's plan started on some of it: all of it, or specific tasks, ticked in the list of the plan's tasks (the
  // dataset's, or the set's it runs; pickTasks), the rest planned and run later from the job's page. A recipe from
  // before holds a number or a task set: shown chosen, as it is, until another choice.
  function startChoice(rec, b, x, u) {
    const on = (rec.start_with || {})[x.id] || '', ids = Array.isArray(on) ? on : null, data = ` data-of="${esc(x.id)}"`;
    const set = typeof on === 'string' && on.startsWith('set:') ? (x.sets || []).find(s => s.name === on.slice(4).split('@')[0]) : null;
    const older = typeof on === 'string' && on ? (/^\d+$/.test(on) ? 'The first ' + on : set ? set.label : on.slice(4)) : '';
    // each tile names its dataset (data-of): the step drawn again finds the tile, not the Change button of the same pick
    const tiles = [tile({attr: 'std-start', key: '', data, on: !on, title: 'All of it'}),
      tile({attr: 'std-start-pick', key: x.id, data, on: !!ids, title: 'Specific ' + u.nouns, meta: ids ? ids.length + ' chosen' : ''}),
      ...(older ? [tile({attr: 'std-start', key: on, data, on: true, title: older})] : [])];
    return `<div class="nb-sectionhead std-sethead"><h3>${C.datasetsOf(rec).length > 1 ? esc(x.label) + ': start with' : 'Start with'}</h3>`
      + (ids ? `<button type="button" class="btn ghost sm" data-std-start-pick="${esc(x.id)}">Change the ${esc(u.nouns)} <svg class="ic" aria-hidden="true"><use href="#i-chevron-right"/></svg></button>` : '')
      + `</div><div class="nb-pick-grid std-optgrid">${tiles.join('')}</div>`;
  }
  // Specific tasks: the tasks page's list (catalogue/tasks.js) in a dialog, of the dataset's tasks at the recipe's
  // version, or of the set it runs; each tick goes into the recipe at once. Closed with none ticked: all of it.
  function pickTasks(id) {
    const rec = r(), b = C.standardBench(rec), x = b && b.datasets.find(d => d.id === id), dialog = document.getElementById('nb-tasks');
    if (!x || !dialog || !globalThis.nulliusTasks) return;
    const u = b.units || {noun: 'unit', nouns: 'units'}, plan = ((rec.task_sets || {})[id] || '').split('@')[0], set = plan && (x.sets || []).find(s => s.name === plan);
    const page = document.getElementById('nb-tasks-list').content.firstElementChild.cloneNode(true);
    // the tasks page's routes: this base, the dataset, then listing, prepare or rows
    Object.assign(page.dataset, {base: `/benchmarks/${encodeURIComponent(b.key)}/tasks/`, dataset: id, csrf: schema.csrf || '',
      local: schema.local ? 'true' : 'false', nouns: u.nouns, version: b.version || '', within: set ? set.name : '',
      limit: rec.limit || '', options: JSON.stringify({...(rec.model_choice === 'leaderboard' ? (b.leaderboard || {}).bench_options : {}), ...rec.bench_options})});
    const go = page.querySelector('#tasks-list-go');
    if (go) go.textContent = 'List ' + u.nouns;
    document.getElementById('nb-tasks-body').replaceChildren(page);
    document.getElementById('nb-tasks-title').textContent = 'Start with: ' + (set ? set.label : x.label);
    const was = (rec.start_with || {})[id];
    globalThis.nulliusTasks(page, {chosen: Array.isArray(was) ? was : [], onChange: ids => { C.setStartWith(r(), id, ids); }});
    if (!Array.isArray(was)) C.setStartWith(rec, id, []);
    const close = () => {
      const now = (r().start_with || {})[id];
      if (Array.isArray(now) && !now.length) C.setStartWith(r(), id, '');
      dialog.close(); renderForm(); refreshPlan();
    };
    document.getElementById('nb-tasks-done').onclick = close;
    document.getElementById('nb-tasks-close').onclick = close;
    dialog.oncancel = e => { e.preventDefault(); close(); };
    dialog.showModal();
  }
  // the tasks ticked that the plan no longer holds (a lower number, another option): unticked, said once
  function dropStartTasks(rec, errors) {
    let changed = false;
    for (const e of errors || []) {
      const chosen = (rec.start_with || {})[e.dataset];
      if (!e.dropped || !Array.isArray(chosen)) continue;
      const gone = chosen.filter(id => e.dropped.includes(id)), u = (C.standardBench(rec) || {}).units || {noun: 'unit', nouns: 'units'};
      if (!gone.length) continue;
      C.setStartWith(rec, e.dataset, chosen.filter(id => !e.dropped.includes(id)));
      window.nulliusNotify?.(`Unticked ${gone.length} ${gone.length === 1 ? u.noun : u.nouns} no longer in the plan: ${gone.join(', ')}.`);
      changed = true;
    }
    return changed;
  }
  // The bounds the benchmark's upstream has of its own (its steps, its errors: options with ``limit``), in a section
  // of the benchmark's name after the run's scope and its time limits: those the chosen datasets and participants
  // take, each empty at its default, shown greyed - an agent's own under ``by`` (OSWorld's agents' steps).
  function benchLimits(rec, b) {
    const chosen = C.runsOf(rec), yours = chosen.some(k => !['original', 'model'].includes(k) && !(b.controls || []).some(x => x.key === k));
    const theirs = chosen.some(k => ['original', 'model'].includes(k));
    // a default by agent: the chosen own agents' one when they share it
    const own = [...new Set(C.ownChosen(rec).map(a => a.agent))], given = rec.bench_options || {};
    const of = k => k === 'agent' && own.length ? (own.length === 1 ? own[0] : '') : given[k] ?? (b.options[k] || {}).default;
    const rows = Object.entries(b.options || {}).filter(([, o]) => o.limit).sort(([, x], [, y]) => x.label.localeCompare(y.label))
      .filter(([, o]) => !o.datasets.length || C.datasetsOf(rec).some(id => o.datasets.includes(id)))
      .filter(([, o]) => (o.setups || ['yours']).some(s => s === 'yours' ? yours : chosen.includes(s)))
      .map(([n, o]) => {
        const [k, by] = Object.entries(o.by || {})[0] || [];
        // an agent's or a Module's run alone gets the benchmark's value for it (``yours``), the benchmark's own agents theirs
        const def = yours ? (!theirs && o.yours) || o.default : (k && by[of(k)]) || o.default;
        return `<label class="nb-field" title="${esc(o.summary)}">${esc(o.label)}<input class="nb-declared" data-bench-opt-select="${esc(n)}" type="number" min="1" step="1" value="${esc(given[n] ?? '')}" placeholder="${esc(def)}" aria-label="${esc(o.label)}" autocomplete="off"></label>`;
      });
    return rows.length ? `<div class="nb-sectionhead nb-sectionnext"><h2>${esc(b.label)}</h2></div>` + rows.join('') : '';
  }
  // a time limit's row, laid out as every other field of the step: its name and its unit
  const LIMIT_TIPS = {agent: 'A task that declares its own limit keeps it unless one is typed here.', verify: 'Each task\'s own check limit unless one is typed here.'};
  const minutesRow = (k, name, value, [placeholder, declared]) => `<label class="nb-field"${LIMIT_TIPS[k] ? ` title="${esc(LIMIT_TIPS[k])}"` : ''}>${esc(name)} (min)`
    + `<input${declared ? ' class="nb-declared"' : ''} aria-label="${esc(name)}" type="number" min="0.1" step="any" data-std-minutes="${k}" value="${value ?? ''}" placeholder="${esc(placeholder)}" autocomplete="off"></label>`;
  // The agent's limit while its field is empty, as [minutes, declared]: by priority, the benchmark's (a setup's own,
  // as its Original declares it, else its limits.turn_seconds), then the agent's, then Nullius's default. Participants
  // that would get different ones read "per setup"; a check (a control) has its own.
  function agentDefault(rec, b) {
    const d = b.timeouts || {}, m = s => String(+(s / 60).toFixed(2)), benchwide = (d.catalogue || []).includes('agent');
    const ofOne = k => { const s = (b.setups || []).find(x => x.key === k); return s && s.turn_seconds ? [s.turn_seconds, true] : [d.agent, benchwide]; };
    const each = C.runsOf(rec).filter(k => !(b.controls || []).some(x => x.key === k)).map(ofOne);
    const all = each.length ? each : [[d.agent, benchwide]];
    if (all.some(x => x[0] !== all[0][0])) return ['per setup', true];
    return [m(all[0][0]), all[0][1]];
  }
  // A unit's time limit for each phase, in minutes, forced on every participant (recipe.py: run --timeout);
  // empty keeps the default: the task's own when it declares one, else the benchmark's, else Nullius's.
  function standardTimeLimits(rec, b, u) {
    const d = b.timeouts || {}, t = rec.timeouts || {};
    // each field shows, greyed, the value used while it is empty; a task that declares its own keeps it
    const m = s => String(+(s / 60).toFixed(2));
    // [placeholder, declared]: the benchmark's or the agent's own reads as a value, Nullius's default stays grey
    const def = {setup: [m(d.setup), (d.catalogue || []).includes('setup')], image: [m(d.image), false], agent: agentDefault(rec, b), verify: ['per task', true], score: [m(d.score), (d.catalogue || []).includes('score')]};
    const label = (k, l) => k === 'agent' ? 'Execution, whole ' + u.noun : l;
    return '<div class="nb-sectionhead nb-sectionnext"><h2>Time limits</h2></div>'
      + C.STANDARD_PHASES.map(([k, l]) => minutesRow(k, label(k, l), t[k], def[k])).join('');
  }
  function compileRunner() {
    const rec = r(), key = JSON.stringify(rec);
    if (key === runnerKey) return;
    runnerKey = key;
    if (Object.values(rec.start_with || {}).some(Array.isArray)) {
      runnerOut = {errors: [{step: S.dataset, message: 'Checking the tasks ticked.'}], notes: [], review: []};
      if (step === REVIEW) renderForm();
    }
    clearTimeout(runnerTimer);
    runnerTimer = setTimeout(async () => {
      let out;
      try {
        const res = await nulliusFetch('/new-run/runner', {method: 'POST', headers: {'Content-Type': 'application/json', 'X-CSRF-Token': schema.csrf}, body: JSON.stringify({recipe: rec})});
        out = await res.json();
      } catch (e) { out = {errors: [{step: REVIEW, message: 'The recipe could not be compiled here: ' + e}], notes: [], review: []}; }
      const accepted = acceptCompile(r(), runnerServed, out, key, runnerKey);
      runnerServed = accepted.served;
      if (step === S.model) syncServed();
      if (!accepted.current) return;
      const dropped = dropStartTasks(r(), out.errors);
      runnerOut = out; runnerOutKey = key;
      if (step === S.model) syncReasoning();
      if (step === REVIEW || dropped && step === S.dataset) renderForm();
      refreshPlan();
    }, 120);
  }
  // the number of units a run takes, as typed: a number past the most the field takes is that most
  const atMost = (el, value) => el.max !== '' && value !== '' && Number(value) > Number(el.max) ? Number(el.max) : value;
  // after: what sits on the input's line, after it (a model's reasoning)
  const field = (label,key,value,{type='text',hint='',list='',min='',max='',placeholder='',declared=false}={}) => { const input = `<input${declared?' class="nb-declared"':''} aria-label="${esc(label)}" data-field="${key}" type="${type}" value="${esc(value)}" ${list?`list="${list}"`:''} ${min!==''?`min="${min}"`:''} ${max!==''?`max="${max}"`:''} ${type==='number'?'step="any"':''} placeholder="${esc(placeholder)}" autocomplete="off" spellcheck="false">`; return `<label class="nb-field">${label}${input}${hint?`<small>${hint}</small>`:''}</label>`; };
  // placeholder: shown while value is none of the options
  // a select with nothing to choose is disabled, so it never opens an empty menu
  const select = (label,key,value,options,placeholder='') => `<label class="nb-field">${label}<select data-field="${key}"${options.some(([,,off])=>!off)?'':' disabled'}>${placeholder&&!options.some(([v,,off])=>v===value&&!off)?`<option value="" selected hidden data-placeholder>${esc(placeholder)}</option>`:''}${options.map(([v,t,off])=>`<option value="${esc(v)}" ${v===value&&!off?'selected':''}${off?' disabled':''}>${esc(t)}</option>`).join('')}</select></label>`;
  const fixed = (label,value,whose='official') => `<label class="nb-field ui-field-row"><span class="ui-field-copy">${esc(label)}</span><span class="nb-fixed">${esc(value)} (${whose})</span></label>`;
  const note = (title,text) => `<div class="nb-notice"><strong>${title}</strong>${text}</div>`;
  function customRows(agent = '') {
    // '' lists the shared entries (every agent, and the other owners); an id lists that agent's own --ak.
    const rows = r().custom.map((p, i) => [p, i]).filter(([p]) => agent ? p.scope === 'agent' && p.agent === agent : !p.agent);
    return (agent ? '' : `<p class="nb-note">Name the parameter, choose its owner and type. An agent parameter here reaches every selected agent; one agent's own go on its tab. Unknown options remain marked for review.</p>`) + rows.map(([p,i])=>`<div class="nb-custom"><div class="nb-rowhead"><span class="nb-badge">Custom override${p.agent ? ' · ' + esc(agentLabel(p.agent)) : ''}</span>${button('Remove',`data-remove="${i}"`,'nb-remove')}</div><div class="nb-two"><label class="nb-field">Owner<select data-custom="${i}:scope" ${p.agent?'disabled':''}>${C.scopes().map(([v,t])=>`<option value="${v}" ${p.scope===v?'selected':''}>${t}</option>`).join('')}</select></label><label class="nb-field">Parameter name<input data-custom="${i}:key" value="${esc(p.key)}" placeholder="custom_setting" spellcheck="false"></label></div><div class="nb-two"><label class="nb-field">Type<select data-custom="${i}:type">${[['string','Text'],['number','Number'],['boolean','Boolean'],['JSON','JSON'],['flag','Flag without value']].map(([v,t])=>`<option value="${v}" ${p.type===v?'selected':''}>${t}</option>`).join('')}</select></label><label class="nb-field">Value<input data-custom="${i}:value" value="${esc(p.value)}" placeholder="${p.type==='boolean'?'true or false':'Value'}" ${p.type==='flag'?'disabled':''} spellcheck="false"></label></div></div>`).join('')+button('+ Add parameter',`id="nb-add" data-add-agent="${esc(agent)}"`);
  }
  // The parameters the launch vocabulary files under one agent (launch.py: a parameter's group is the agent it is sent to).
  function parameterRows(agent) {
    return C.parameters().filter(p=>p.group===agent).map(p=>{
      const value=r().params[p.key];
      const control=field(p.label,'param:'+p.key,value,{type:['number','integer'].includes(p.type)?'number':'text',min:p.min??'',max:p.max??'',hint:p.help,placeholder:p.default==null?'Use agent default':''});
      return `<div class="nb-parameter">${control}</div>`;
    }).join('');
  }
  function categoryContent(category) {
    const rec=r(); let html='';
    if(category==='Model'){
      html='<div class="nb-categoryhead"><h3>Model</h3><p>The model as the provider lists it, e.g. <code>gpt-5.2</code>.</p></div>';
      if(C.needsCredentials(rec)){
        const controlOnly=!rec.agents.some(id=>!schema.agents.find(a=>a.id===id)?.control);
        const tau3=rec.benchmark==='tau3-bench';
        html+=providerField(rec,C.providersOf(rec));
        if(tau3&&controlOnly)html+=`<div class="nb-two">${field('Model · customer','userModel',rec.userModel,{list:'nb-models',placeholder:'vendor/model, as the provider lists it'})}${field('Model · evaluator','evalModel',rec.evalModel,{list:'nb-models',placeholder:'same as the customer'})}</div>`;
        else if(tau3)html+=field('Main model','model',rec.model,{list:'nb-models',placeholder:'vendor/model, as the provider lists it'})+`<div class="nb-two">${field('Model · customer','userModel',rec.userModel,{list:'nb-models',placeholder:'same as main model'})}${field('Model · evaluator','evalModel',rec.evalModel,{list:'nb-models',placeholder:'same as the customer'})}</div>`;
        else html+=field('Model','model',rec.model,{list:'nb-models',placeholder:'vendor/model, as the provider lists it'});
        html+=keyLine(rec);
      }else html+=rec.agents.length?note('No model needed','A control calls no model, and its run is handed no key at all.'):note('Choose an agent','The model step follows the agent.');
    }
    if(category==='Extra parameters')html='<div class="nb-categoryhead"><h3>Extra parameters</h3><p>Pass additional typed options to the agent, to Harbor, to the environment or to the verifier.</p></div>';
    return html;
  }
  function renderForm() {
    preselectRelease();
    root.dataset.modelProvider = C.choiceOf(r());
    root.dataset.paperModels = JSON.stringify(r().model_choice === 'paper' && C.paperListed(r()) ? ((C.paperModels(r()).sent || {})[r().provider] || {}) : null);
    root.dataset.standardModel = String(C.isStandard(r()));
    const rec=r(), d=C.dataset(rec);
    let html='';
    const own=C.isStandard(rec);
    if(step===S.benchmark)html=benchmarkStep(rec);
    else if(step===S.runner)html=runnerStep(rec);
    else if(own&&step<S.where)html=standardForm(rec);
    if(!own&&step===S.dataset){
      html='<div class="nb-sectionhead"><h2>Where do the tasks come from?</h2></div>';
      const radio=radioOf(C.sources(rec).map(([v])=>v),v=>v===rec.source);
      if(C.sources(rec).length>1)html+=`<div class="nb-pick-grid" role="radiogroup" aria-label="Where the tasks come from">${C.sources(rec).map(([v,t])=>tile({attr:'harbor-source',key:v,on:v===rec.source,radio:radio(v),mark:SOURCE_MARK[v],title:t,tip:SOURCE_HINT[v]||''})).join('')}</div>`;
      if(rec.source==='generate'){
        const g=d?.generate||{};
        html+=field(g.checkout||'Generator checkout','generatorRoot',rec.generatorRoot,{list:'nb-paths',placeholder:g.example||''})+field('Generated task destination','path',rec.path,{list:'nb-paths',placeholder:(d?.local)||''});
      }else if(rec.source==='local')html+=field('Task folder','path',rec.path,{list:'nb-paths',placeholder:(d?.local)||'../harbor-datasets/my-tasks'});
      else html+=field('Dataset reference','dataset',rec.dataset,{list:'nb-registry',placeholder:'name@version or org/name'})+button('Refresh Harbor catalogue','id="nb-refresh"');
    }
    if(!own&&step===S.agent){
      const tabs=[['select','Select agents'],['common','Common settings'],...rec.agents.map(id=>[id,agentLabel(id,rec)]),['extra','Extra parameters'+(rec.custom.filter(p=>!p.agent).length?' · '+rec.custom.filter(p=>!p.agent).length:'')]];
      if(!tabs.some(([t])=>t===tab))tab='select';
      html=`<div class="nb-sectionhead"><h2>Configure your agents.</h2></div>`;
      html+=`<nav class="nb-subtabs nb-categories" aria-label="Agent tabs">${tabs.map(([t,label])=>button(esc(label),`data-tab="${esc(t)}" aria-pressed="${tab===t}"`,'nb-subtab')).join('')}</nav>`;
      if(tab==='select')html+=agentCards(rec);
      else if(tab==='common')html+=commonSettings(rec);
      else if(tab==='extra')html+=categoryContent('Extra parameters')+`<div id="nb-parameters">${customRows()}</div>`;
      else html+=agentTab(rec,tab);
    }
    if(!own&&step===S.model){
      html='<div class="nb-sectionhead"><h2>Choose your model.</h2></div>'+modelChoiceCards(rec)+categoryContent('Model');
    }
    if(!own&&step===S.limits){
      html='<div class="nb-sectionhead"><h2>Scope & execution</h2></div>';
      const allTasks=(()=>{const ds=schema.datasets.find(d=>d.benchmark===rec.benchmark);return ds&&ds.tasks?'all '+ds.tasks:'all';})();
      html+=`<div class="nb-two">${field('Number of tasks','tasks',rec.tasks,{type:'number',min:1,placeholder:allTasks,hint:'Empty: '+allTasks+'.'})}${field('Concurrent trials','concurrency',rec.concurrency,{type:'number',min:1})}</div>`;
      html+=`<div class="nb-two">${field('Retries after an error','retries',rec.retries,{type:'number',min:0,placeholder:'0'})}${field('Include task names · optional glob','include',rec.include,{placeholder:'django*'})}</div>`
        +harborExecutableFields(rec);
      html+=field('Output directory','output',rec.output,{});
    }
    if(step===S.where&&C.isStandard(rec))html=standardWhere(rec);
    else if(step===S.where){
      // Where the recipe runs when Run is pressed: this machine, or a host from Settings.
      const H=schema.hosts||[], rec2=r(), on=v=>rec2.where===v;
      html='<div class="nb-sectionhead"><h2>Where does it run?</h2></div>'
        +`<div class="nb-pick-grid nb-where">${[['local','This machine','Nullius runs the script here, in runs/'+esc(rec2.name)+'.'],...H.map(h=>[h.entry,h.label,own?'Over ssh. uv and a snapshot of this runner are put there if missing; results and proofs come back as it runs.':'Over ssh. The tasks are sent there, and a repository’s Harbor as the wheels built here; uv runs the Harbor the recipe pins; the job comes back as it runs.'])].map(([v,t,sub])=>machineTile('where',v,t,sub,on(v))).join('')}</div>`
        +(H.length?button('Test connection','id="nb-test-host"'+(rec2.where==='local'?' disabled':''))+' <span id="nb-hosttest" class="nb-note"></span>':note('No host yet','Hosts are named in Settings → Hosts; this machine is the only choice until then.'));
    }
    if(step===REVIEW){
      // the standard's review names Where itself (recipe.py): its machines and its backend
      const rows=own?[...((runnerOut&&runnerOut.review)||[]),...(C.isStandard(rec)?[]:[[S.where,'Where',C.whereLabel(rec)]])]:C.review(rec);
      // a step's errors under its last row (refreshPlan); those of a step with no row, after them all
      html='<div class="nb-sectionhead"><h2>Review the experiment.</h2></div>'+rows.map(([i,t,v],k)=>`<div class="nb-reviewrow"><div><small>${t}</small><strong>${esc(v)}</strong></div>${button('Edit',`data-step="${i}"`)}</div>`+(rows.slice(k+1).some(([j])=>j===i)?'':`<div class="nb-errorlist" data-errors-of="${i}" hidden></div>`)).join('')+'<div id="nb-errors" class="nb-errorlist" hidden></div><div id="nb-reviewnotes"></div>'+(schema.local?'<section id="nb-prereq" class="nb-prereq" aria-live="polite"></section>':'')+runPanel();
    }
    // a choice draws its step again: the keyboard stays on that choice
    keepFocus($('#nb-form'),()=>{$('#nb-form').innerHTML=html+'<p id="nb-localerrors" class="nb-error" role="status"></p>';placeGrids();});
    if(step===REVIEW&&schema.local){drawPrereq();checkPrereq();}
    $('#nb-back').hidden=step===S.benchmark;
    $('#nb-next').innerHTML=step===REVIEW?'Export recipe JSON':esc(steps[nextShown(step,1)])+' <svg class="ic" aria-hidden="true"><use href="#i-chevron-right"/></svg>';
    placeThumb();
  }
  // The open step's errors. The Model step says none over a model being typed, nor before one is chosen or its field left.
  let modelActed=false;
  function localErrors() {
    const rec=r(),el=document.activeElement,typing=root.contains(el)&&el.dataset.typing;
    if(step===REVIEW)modelActed=true;
    // nor the last check's while the next is on its way
    const quiet=step===S.model&&(typing||C.isStandard(rec)&&runnerKey!==runnerOutKey);
    $('#nb-localerrors').textContent=fieldErrors($('#nb-form'),quiet?[]:compiled.errors.filter(e=>e.step===step&&!e.shown&&!(e.unset&&!modelActed)),esc).map(e=>e.message).join(' ');
  }
  // A model picked, entered, or left in its field: the recipe takes it at once. What the page shows of it waits for a
  // press to end, so a button pressed to leave the field does not move from under the pointer.
  let pressing=false,afterPress=null;
  document.addEventListener('pointerdown',()=>{pressing=true;},true);
  for(const end of ['pointerup','pointercancel'])document.addEventListener(end,()=>{pressing=false;const show=afterPress;afterPress=null;if(show)setTimeout(show);},true);
  function commitModel(el) {
    if(document.activeElement===el&&!document.hasFocus())return;   // the window lost the focus, not the field: still being typed
    const rec=r(),key=el.dataset.field,value=el.value.trim(),changed=value!==(rec[key]||'');
    modelActed=true;delete el.dataset.typing;
    if(changed){
      if(rec.modelFormat!=='provider-id'){for(const k of ['model','userModel','evalModel'])if(typeof rec[k]==='string')rec[k]=C.bareModel(rec[k]);rec.modelFormat='provider-id';}
      C.setModelOf(rec,key,value);saveDraft();   // the field's pin goes with its model
    }
    const show=()=>{syncServed();syncReasoning();refreshPlan();};      // asks nothing of a recipe already checked
    if(pressing)afterPress=show;
    else queueMicrotask(show);
  }
  function refreshPlan() {
    const rec=r();
    if(C.isStandard(rec)){
      compileRunner();
      const out=runnerOut||{errors:[],notes:[]};
      compiled={errors:out.errors||[],notes:out.notes||[]};
    }else{compiled=C.compile(rec);}
    localErrors();
    const errors=$('#nb-errors');
    if(errors){
      const lists=[...root.querySelectorAll('[data-errors-of]'),errors],at=e=>lists.find(l=>l.dataset.errorsOf===String(e.step))||errors;
      for(const list of lists){
        const mine=compiled.errors.filter(e=>at(e)===list);
        list.hidden=!mine.length;
        list.innerHTML=mine.map(e=>button(esc(e.message),`data-step="${e.step}" ${e.field?`data-error-field="${esc(e.field)}" `:''}${e.step===S.agent&&!C.isStandard(rec)?`data-config-group="${esc(e.group||'')}"`:""}`,'')).join('');
      }
    }
    $('#nb-next').disabled=step===REVIEW&&compiled.errors.length>0;
    if($('#nb-reviewnotes'))$('#nb-reviewnotes').innerHTML=compiled.notes.map(t=>`<p class="nb-note">${esc(t)}</p>`).join('');
    saveDraft();
  }
  // The underline under the active step is one element that slides to it. It follows the nav's own width, not
  // the window's: the Getting started panel narrows the page without a resize event.
  const moveUnderline=()=>{const nav=$('.nb-steps'),on=nav.querySelector('.nb-step[aria-pressed=true]'),bar=nav.querySelector('.nb-stepbar');if(!on||!bar)return;const u=underlineAt(on,[...nav.querySelectorAll('.nb-step')].pop());bar.style.left=u.left+'px';bar.style.bottom=u.bottom+'px';bar.style.width=u.width+'px';};
  new ResizeObserver(moveUnderline).observe($('.nb-steps'));
  // Next and Back skip a step no recipe shows (Setup, its number kept for saved drafts)
  const nextShown=(i,dir)=>{let j=i+dir;while(j>S.benchmark&&j<REVIEW&&!C.stepShown(r(),j))j+=dir;return Math.max(S.benchmark,Math.min(REVIEW,j));};
  // draw again where the reader is: every scrolled box the builder sits in keeps its offset (a pick redraws the step)
  function inPlace(draw){
    const boxes=[];for(let e=root;e;e=e.parentElement)if(e.scrollTop)boxes.push([e,e.scrollTop]);
    const page=document.scrollingElement,y=page?page.scrollTop:0;
    draw();boxes.forEach(([e,t])=>{e.scrollTop=t;});if(page)page.scrollTop=y;
  }
  function render(focus=false,form=true) {
    const nav=$('.nb-steps');
    if(!nav.querySelector('.nb-stepbar'))nav.innerHTML='<span class="nb-stepbar" aria-hidden="true"></span>';
    nav.querySelectorAll('.nb-step').forEach(b=>b.remove());
    if(!C.stepShown(r(),step))step=nextShown(step,step>S.setup?-1:1);
    const shown=steps.map((t,i)=>i).filter(i=>C.stepShown(r(),i));
    nav.insertAdjacentHTML('afterbegin',shown.map((i,n)=>button(`<em>0${n+1}</em>${steps[i]}`,`data-step="${i}" aria-pressed="${step===i}"`,'nb-step')).join(''));
    if(form)renderForm();refreshPlan();moveUnderline();saveDraft();harborFollow();
    if(focus){const heading=$('#nb-form h2');if(heading){heading.tabIndex=-1;heading.focus({preventScroll:true});heading.scrollIntoView({block:'nearest'});}}
  }
  async function loadSaved(){try{saved=await store.list();}catch(e){status('Saved recipes cannot be read: '+e.message);}if($('#nb-saved').open)renderSaved();}
  const recipeSlug = title => title.normalize('NFKD').replace(/[\u0300-\u036f]/g,'').toLowerCase().replace(/[^a-z0-9._-]+/g,'-').replace(/^[^a-z0-9]+|[-.]+$/g,'').slice(0,72) || 'recipe';
  function savedState(recipe){try{return C.validate(C.fromJSON(recipe)).errors.length?' · Draft':'';}catch{return ' · Needs review';}}
  function renderSaved(){
    $('#nb-saved-list').innerHTML=savedList({saved,local:schema.local,why:schema.recipesWhy,esc,button,state:savedState});
  }
  function download(text,filename,type){const url=URL.createObjectURL(new Blob([text],{type})),link=document.createElement('a');link.href=url;link.download=filename;link.click();setTimeout(()=>URL.revokeObjectURL(url),1000);}
  function updateSavePreview(){
    // as the store decides: the recipe this page holds is updated (renamed), else the one of this name; a name another holds is refused
    const title=$('#nb-recipe-title').value.trim(),held=saved.find(s=>s.id===savedId),other=saved.find(s=>s.name===title&&s!==held);
    $('#nb-recipe-title').setCustomValidity(!title?'Enter a name for this recipe.':held&&other?'Another saved recipe has this name.':'');
    $('#nb-save-submit').textContent=held||other?'Update recipe':'Save recipe';
    $('#nb-save-message').textContent=held&&other?'Another saved recipe has this name.':held&&held.name!==title?'Saving renames “'+held.name+'”.':other?'A recipe with this name exists. Saving will update it.':'';
  }
  function openSave(){
    $('#nb-recipe-title').value=r().title||r().name.replace(/-/g,' ');
    updateSavePreview();$('#nb-save-dialog').showModal();$('#nb-recipe-title').focus();$('#nb-recipe-title').select();
  }
  async function save(){
    const title=$('#nb-recipe-title').value.trim();if(!title){$('#nb-recipe-title').focus();return;}
    const candidate={...C.copy(r()),title,name:recipeSlug(title)};
    if(C.validate(candidate).errors.some(e=>/environment variable name|credentials; do not put/.test(e.message))){$('#nb-save-message').textContent='Use environment variable names for credentials before saving. Their values belong in your shell.';return;}
    try{
      const item=await store.save(candidate,savedId);saved=[item,...saved.filter(s=>s.id!==item.id)];savedId=item.id;
      recipe=candidate;dropStartOverAsk();$('#nb-save-dialog').close();render();renderSaved();
      status('Saved “'+title+'”'+(compiled.errors.length?' as a draft.':'.'));
    }catch(e){ $('#nb-save-message').textContent='Not saved: '+e.message; }
  }
  root.addEventListener('submit',event=>{if(event.target.id==='nb-save-form'){event.preventDefault();save();}});
  // Running from here: the runner script is posted with the target; the page follows the log until the run ends.
  const runPanel=()=>{
    const rec=r(), where=C.isStandard(rec)&&rec.backend==='boat'?'Boat sandboxes':C.whereList(rec).map(w=>w==='local'?'this machine':C.machineLabel(w)).join(' + ');
    if(!schema.local)return note('Run from the application host','Runs start from a browser on the machine Nullius runs on.');
    // A provider not set in Settings: Run waits and says why. One that cannot serve a standard recipe its compile has
    // said under Model (recipe.py): not said twice.
    const blocked=C.unsaidBlocker(rec,runnerOut&&runnerOut.errors);
    if(blocked)return `<div class="nb-runbox" id="nb-runbox"><div class="nb-runline">${button('<svg class="ic" aria-hidden="true"><use href="#i-play"/></svg> Run on '+esc(where),'id="nb-run" disabled data-held title="'+esc(blocked)+'"','nb-button nb-primary')}</div><p class="nb-note nb-error">${esc(blocked)} ${button('Model step','data-step="'+S.model+'"','nb-inlinebutton')} · ${button('Settings','data-href="/settings#'+C.needsOf(C.blockedProvider(rec))+'"','nb-inlinebutton')}</p></div>`;
    if(C.isStandard(rec)){
      const out=runnerOut||{errors:[{message:'Compiling the recipe…'}]}, noun=C.isStandard(rec)?unitsOf(rec).noun:'item';
      return `<div class="nb-runbox" id="nb-runbox">${(out.errors||[]).length?(runnerOut?[]:out.errors).map(e=>`<p class="nb-note">${esc(e.message)}</p>`).join(''):`<div class="nb-runline">${button('<svg class="ic" aria-hidden="true"><use href="#i-play"/></svg> Run on '+esc(where),'id="nb-run"','nb-button nb-primary')}<span id="nb-runstate" class="nb-note"></span></div>`+(out.confirm?`<p class="nb-note nb-nolimit">${/^Run /.test(out.confirm)?`No ${esc(noun)} limit: `+esc(out.confirm.replace(/^Run /,'').replace(/\?$/,'')):esc(out.confirm.replace(/\?$/,''))}. Run asks before it starts.</p>`:'')}</div>`;
    }
    const plan=C.runnable(rec), listed=C.compile(rec).errors.map(e=>e.message);   // the red box's, not said twice
    return `<div class="nb-runbox" id="nb-runbox">${plan.errors.length?plan.errors.filter(e=>!listed.includes(e)).map(e=>`<p class="nb-note">${esc(e)}</p>`).join(''):`<div class="nb-runline">${button('<svg class="ic" aria-hidden="true"><use href="#i-play"/></svg> Run on '+esc(where),'id="nb-run"'+(C.validate(rec).errors.length?' disabled data-held':''),'nb-button nb-primary')}<span id="nb-runstate" class="nb-note"></span></div>`+(plan.confirm?`<p class="nb-note nb-nolimit">No task limit: ${esc(plan.confirm.replace(/^Run /,'').replace(/\?$/,''))}. Run asks before it starts.</p>`:'')}</div>`;
  };
  // Prerequisites: what the recipe needs of each machine it runs on, asked when Review opens and on Check again
  // (/new-run/prerequisites, nullius/prerequisites.py). Run waits until every row is ready; the run asks again as it starts.
  let prereq={sig:'',busy:false,out:null};
  const prereqSig=rec=>JSON.stringify({...rec,name:'',title:''});
  async function checkPrereq(force=false){
    const rec=r(), sig=prereqSig(rec);
    if(!force&&prereq.sig===sig)return;
    prereq={sig,busy:true,out:null};drawPrereq();
    let out;
    try{const res=await nulliusFetch('/new-run/prerequisites',{method:'POST',headers:{'Content-Type':'application/json','X-CSRF-Token':schema.csrf},body:JSON.stringify({recipe:rec,provider:C.choiceOf(rec)})});
      out=res.ok?await res.json():{machines:[],ready:false,errors:['The machines could not be checked: HTTP '+res.status]};}
    catch(e){out={machines:[],ready:false,errors:['The machines could not be checked: '+e]};}
    if(prereq.sig!==sig)return;   // the recipe changed while it was asked: the newer check stands
    prereq={sig,busy:false,out};drawPrereq();
  }
  function drawPrereq(){
    const el=$('#nb-prereq'); if(!el)return;
    const out=prereq.out, mark={ok:'<svg class="ic" aria-hidden="true"><use href="#i-check"/></svg>',missing:'<svg class="ic" aria-hidden="true"><use href="#i-x-circle"/></svg>',install:'<svg class="ic" aria-hidden="true"><use href="#i-arrow-down-to-line"/></svg>'};
    const rows=m=>m.rows.map(x=>`<li class="nb-prereq-${x.state}"><span class="nb-prereq-mark" aria-hidden="true">${mark[x.state]}</span><span><strong>${esc(x.label)}</strong>${x.detail?` <small>${esc(x.detail)}</small>`:''}${x.state==='missing'&&x.install.length?`<code class="nb-prereq-fix">${x.install.map(esc).join('<br>')}</code>`:''}</span></li>`).join('');
    const head=prereqHead(out,prereq.busy,$('#nb-run'));
    el.innerHTML=`<div class="nb-prereq-head"><h3>Prerequisites</h3>${head}${button('Check again','id="nb-prereq-again"'+(prereq.busy?' disabled':''),'nb-inlinebutton')}</div>`
      +(out?(out.errors||[]).map(e=>`<p class="nb-note nb-error">${esc(e)}</p>`).join('')+(out.notes||[]).map(n=>`<p class="nb-notice">${esc(n)}</p>`).join('')
        +out.machines.map(m=>`<div class="nb-prereq-machine">${out.machines.length>1?`<small>${esc(m.label)}</small>`:''}<ul>${rows(m)}</ul></div>`).join(''):'');
    // a need some of a suite's members alone have (builder.py: members): each of them fails as it starts, said on its Review row
    root.querySelectorAll('[data-prereq-member]').forEach(x=>x.remove());
    for(const m of out?out.machines:[])for(const x of m.rows)for(const label of x.members||[]){
      const at=[...root.querySelectorAll('.nb-reviewrow small')].find(s=>s.textContent===label);
      if(at)at.parentNode.insertAdjacentHTML('beforeend',`<small class="nb-error" data-prereq-member>Fails as it starts${out.machines.length>1?' on '+esc(m.label):''}: ${esc(x.label)}, ${esc(x.detail)}</small>`);
    }
    // a recipe with errors asks no machine (builder.py): nothing to list, so no heading either
    el.hidden=!prereq.busy&&!(out&&(out.machines.length||(out.errors||[]).length||(out.notes||[]).length));
    const b=$('#nb-run'); if(b&&!b.hasAttribute('data-held'))b.disabled=!(out&&out.ready&&!prereq.busy)||!!memberEdits.pending();
  }
  const say=(t,cls='')=>{const el=$('#nb-runstate');if(el){el.textContent=t;if(cls==='nb-error')el.insertAdjacentHTML('afterbegin','<svg class="ic" aria-hidden="true"><use href="#i-alert-circle"/></svg> ');el.className='nb-note '+cls;}};
  async function testHost(entry){
    if(entry==='local')return;
    const out=$('#nb-hosttest'), st=root.querySelector(`[data-host-state="${CSS.escape(entry)}"]`);
    out.textContent='testing…';
    try{const res=await nulliusFetch('/settings/hosts/test',{method:'POST',headers:{'X-CSRF-Token':schema.csrf},body:new URLSearchParams({entry})});const j=await res.json();
      // only what can stop this recipe there: docker for a Harbor run, docker or podman for the standard's container backend (uv is installed when missing)
      const rec=r(),harbor=rec.harness==='harbor',needsEngine=harbor||(C.isStandard(rec)&&rec.backend==='container');
      const engine=harbor?(j.docker?'docker':null):j.engine,engineOk=engine&&j[engine+'_ok'];
      out.innerHTML=!j.ok?'<svg class="ic" aria-hidden="true"><use href="#i-alert-circle"/></svg> '+esc(j.error||('HTTP '+res.status)):needsEngine&&!engineOk?'<svg class="ic" aria-hidden="true"><use href="#i-check-circle"/></svg> Connected · <svg class="ic" aria-hidden="true"><use href="#i-alert-circle"/></svg> '+esc((engine?engine+' not usable by this user':(harbor?'docker':'docker or podman')+' missing')+': this run needs it'):'<svg class="ic" aria-hidden="true"><use href="#i-check-circle"/></svg> Connected';
      if(st){st.textContent=j.ok?'connected':'unreachable';st.className='nb-state nb-hoststate '+(j.ok?'':'warn');}
      if(j.ok&&C.isStandard(r())&&optionNeeds(r()).host.length)hostReq(entry,'check');   // and what the chosen search needs of it
    }catch(e){out.innerHTML='<svg class="ic" aria-hidden="true"><use href="#i-alert-circle"/></svg> '+esc(e);}
  }
  async function startRun(){
    if(memberEdits.pending()){step=S.agent;render();return;}   // re-read a failed/pending eligibility list before Run
    // Each Run is a new job: the recipe's name plus the second, so a second press does not resume the first (Harbor refuses a job directory whose config differs and resumes one whose config matches).
    const now=new Date(), pad=n=>String(n).padStart(2,'0'), stamp=pad(now.getMonth()+1)+pad(now.getDate())+'-'+pad(now.getHours())+pad(now.getMinutes())+pad(now.getSeconds());
    const rec={...r(),name:r().name+'-'+stamp};
    let body, ask;
    if(C.providerBlocker(rec))return;   // the button is disabled then; /run refuses the same
    if(!(prereq.out&&prereq.out.ready))return;   // Run waits for the prerequisites
    // A runner of its own sends its choices only: /run compiles them again from the definition file.
    if(C.isStandard(rec)){body={name:rec.name,where:rec.where,recipe:rec};ask=runnerOut&&runnerOut.confirm;}
    else{const plan=C.runnable(rec); if(plan.errors.length)return; body={name:rec.name,script:plan.script,where:rec.where,tasks:plan.tasks,model:plan.model,jobs:plan.jobs,parts:plan.parts,recipe:rec}; ask=plan.confirm;}   // the recipe travels with the run
    if(ask&&!window.confirm(ask)){say('Not started.');return;}
    const b=$('#nb-run'); b.disabled=true; say('starting…');
    try{
      const res=await nulliusFetch('/run',{method:'POST',headers:{'Content-Type':'application/json','X-CSRF-Token':schema.csrf},body:JSON.stringify(body)});
      const j=await res.json(); if(!j.ok){say((j.error||('HTTP '+res.status)),'nb-error');b.disabled=false;return;}
      location.href=j.open||'/runs?view=launch';   // the Runs page, by launch: this launch's runs
    }catch(e){say(e,'nb-error');b.disabled=false;}
  }
  // The button says it is reading until the answer's toast replaces it: a toast alone would be gone before a slow answer.
  async function refreshRegistry(){const b=$('#nb-refresh'),label=b.textContent;b.disabled=true;b.classList.add('nb-loading');b.setAttribute('aria-busy','true');b.textContent='Reading Harbor’s catalogue…';try{const response=await nulliusFetch('/new-run/registry');if(!response.ok)throw Error();const data=await response.json(),names=[...new Set([...schema.datasets.map(d=>d.registry),...schema.seenRegistry,...(data.names||[]),...(data.hub||[])])].filter(Boolean);$('#nb-registry').innerHTML=names.map(n=>`<option value="${esc(n)}"></option>`).join('');status(names.length+' catalogue references available. You can also enter one directly.');}catch{status('Catalogue refresh unavailable. Existing references and custom entry still work.');}finally{if(b.isConnected){b.disabled=false;b.classList.remove('nb-loading');b.removeAttribute('aria-busy');b.textContent=label;}}}
  function completeDirectory(value){clearTimeout(pendingDirs);const seq=++dirsSequence;pendingDirs=setTimeout(async()=>{try{const response=await nulliusFetch('/new-run/dirs?path='+encodeURIComponent(value));if(!response.ok)return;const data=await response.json();if(seq===dirsSequence)$('#nb-paths').innerHTML=(data.dirs||[]).map(p=>`<option value="${esc(p)}"></option>`).join('');}catch{}},180);}
  // Start over (startOver): Escape outside a dialog is Keep it; another recipe taking the page's place (a load, an import,
  // the other runner's) drops the question
  const startOverClick=id=>startOver(id,{button:$('#nb-startover'),ask:$('#nb-startover-ask'),keep:$('#nb-startover-keep')},()=>C.atDefaults(r()),()=>{try{localStorage.removeItem(draftKey);}catch{}recipe=C.prefill({});savedId='';runnerOut=null;runnerKey='';modelActed=false;step=S.benchmark;tab='select';status('Started over from the defaults.');render();});
  const dropStartOverAsk=()=>{$('#nb-startover-ask').hidden=true;$('#nb-startover').setAttribute('aria-expanded','false');};
  // A radio group's arrows, a segmented control's or radioOf's tiles': the next radio that can be chosen, around the ends,
  // is chosen, and the keyboard stays on it even where a click hands it on (Repository: to its field)
  root.addEventListener('keydown',event=>{const on=event.target.closest('[role=radio]'),by={ArrowRight:1,ArrowDown:1,ArrowLeft:-1,ArrowUp:-1}[event.key];if(!on||!by||event.altKey||event.ctrlKey||event.metaKey)return;event.preventDefault();const open=[...on.closest('[role=radiogroup]').querySelectorAll('[role=radio]:not(:disabled)')],next=open[(open.indexOf(on)+by+open.length)%open.length];if(next!==on){next.focus();keepFocus($('#nb-form'),()=>next.click());}});
  root.addEventListener('keydown',event=>{if(event.key==='Escape'&&!$('#nb-startover-ask').hidden&&!event.target.closest('dialog')){event.preventDefault();startOverClick('nb-startover-keep');}});
  // Saved recipes and its Delete's question: dialogs that a click on the backdrop closes, as Esc does (a button's click, by key too, is not one)
  for(const dialog of [$('#nb-saved'),$('#nb-ask')])dialog.addEventListener('click',event=>{if(event.target!==event.currentTarget)return;const box=event.currentTarget.getBoundingClientRect();if(event.clientX<box.left||event.clientX>box.right||event.clientY<box.top||event.clientY>box.bottom)event.currentTarget.close();});
  root.addEventListener('click',async event=>{
    const b=event.target.closest('button');if(!b)return;const d=b.dataset;
    if(d.modelChoice){C.setModelChoice(r(),d.modelChoice);renderForm();refreshPlan();return;}
    // a provider taken out of a Served by. Its row's label does not then focus the field (its menu would open); by
    // key, the keyboard goes back to that field
    if(d.servedRemove!==undefined){event.preventDefault();C.removeServed(r(),d.servedRole,d.servedRemove);syncServed();refreshPlan();if(event.detail===0)root.querySelector(`input[data-served-by="${d.servedRole}"]`)?.focus();return;}
    if(d.stdExchanges!==undefined){const rec=r();if(d.stdExchanges==='whole')delete rec.exchanges;else rec.exchanges=d.stdExchanges;renderForm();refreshPlan();return;}
    if(d.benchOpt!==undefined){const rec=r(),o=((C.standardBench(rec)||{}).options||{})[d.benchOpt]||{};rec.bench_options={...(rec.bench_options||{})};if(d.benchVal===o.default)delete rec.bench_options[d.benchOpt];else rec.bench_options[d.benchOpt]=d.benchVal;renderForm();refreshPlan();return;}
    if(d.hostreqCheck!==undefined){hostReq(d.hostreqCheck,'check',d.hostreqName);return;}
    if(d.hostreqInstall!==undefined){hostReq(d.hostreqInstall,'install',d.hostreqName);return;}
    if(d.copyCode!==undefined){const t=b.closest('.std-code').querySelector('code').textContent;try{await navigator.clipboard.writeText(t);b.textContent='Copied';}catch{b.textContent='Select it';}setTimeout(()=>{b.textContent='Copy';},1500);return;}
    if(d.agent){const on=r().agents.includes(d.agent);r().agents=on?r().agents.filter(id=>id!==d.agent):[...r().agents,d.agent];renderForm();refreshPlan();return;}
    else if(d.href){if(!window.nulliusOpenSettings?.(d.href,b))location.href=d.href;return;}
    else if(b.id==='nb-add-custom-agent'){r().customAgents.push('');r().agents.push('custom-'+(r().customAgents.length-1));renderForm();refreshPlan();root.querySelector('[data-custom-agent="'+(r().customAgents.length-1)+'"]')?.focus();return;}
    else if(d.removeCustomAgent!==undefined){const i=Number(d.removeCustomAgent),rec=r(),kept=rec.agents.filter(id=>id.startsWith('custom-')&&id!=='custom-'+i).map(id=>Number(id.slice(7)));rec.customAgents.splice(i,1);rec.agents=rec.agents.filter(id=>!id.startsWith('custom-')).concat(kept.map(k=>'custom-'+(k>i?k-1:k)));renderForm();refreshPlan();$('#nb-add-custom-agent').focus();return;}   // the next one takes its number: not to its Remove
    // The Harbor panel (Runner step): a release or a repository, a ref of it, installed and asked for its agents.
    else if(d.harborKind){const rec=r(),h=rec.harbor||{},k=d.harborKind;if(k===h.kind)return;harbor.kept[h.kind]=h;rec.harbor=harbor.kept[k]||(k==='repo'?{kind:'repo',repo:'',revisionKind:'branch',revision:'',commit:'',extras:[]}:{kind:'release',version:'',extras:[]});applyScan();renderForm();refreshPlan();harborFollow();root.querySelector(k==='repo'?'[data-harbor-repo]':'[data-harbor-kind="release"]')?.focus();return;}
    else if(d.harborRefKind){const h=r().harbor,got=harbor.refs[C.harborRepoUrl(h.repo)]||{},k=d.harborRefKind;if(k===h.revisionKind)return;h.revisionKind=k;const pick=k==='branch'?(got.branches||[]).find(x=>x.name===got.default_branch)||(got.branches||[])[0]:k==='tag'?(got.tags||[])[0]:null;if(pick){h.revision=pick.name;h.commit=pick.commit;}else if(k==='commit')h.revision=h.commit;else{h.revision='';h.commit='';}applyScan();renderForm();refreshPlan();askScan(false);root.querySelector(`[data-harbor-ref-kind="${k}"]`)?.focus();return;}
    else if(d.harborScan!==undefined){askScan(true);return;}
    else if(d.harborRefsFresh!==undefined){loadRefs(C.harborRepoUrl(r().harbor.repo),true);return;}
    else if(d.runner){toRunner(d.runner,C.benchKey(r()));}
    else if(d.stdBench){C.setStandardBenchmark(r(),d.stdBench);}
    else if(d.stdOther){C.toggleParticipant(r(),d.stdOther);}   // a check
    else if(d.stdMembers){const before=C.datasetsOf(r());r().datasets=d.stdMembers==='all'?C.standardBench(r()).datasets.map(x=>x.id):[];delete r().dataset;membersChanged(before);}
    else if(d.stdDataset){const rec=r(),c=C.datasetsOf(rec),b=C.standardBench(rec),mine=c.filter(k=>C.wholeOf(b,k)===d.stdDataset);rec.datasets=mine.length?(b.suite||c.length>mine.length?c.filter(k=>!mine.includes(k)):c):[...c,d.stdDataset];delete rec.dataset;C.keepTaskSets(rec);C.keepStartWith(rec);if(b.suite)membersChanged(c);}
    // the choice's group is drawn again as the chosen list's: so named (data-was), the redraw finds the choice in that group
    else if(d.stdFamily!==undefined){C.swapDataset(r(),d.was,d.stdFamily);d.was=d.stdFamily;}
    else if(d.stdFamilySet!==undefined){C.swapDataset(r(),d.was,d.in);C.setTaskSet(r(),d.in,d.stdFamilySet);d.was=d.in;}
    else if(d.stdTaskset!==undefined){C.setTaskSet(r(),d.of,d.stdTaskset);}
    else if(d.stdStart!==undefined){C.setStartWith(r(),d.of,d.stdStart);}
    else if(d.stdStartPick!==undefined){pickTasks(d.stdStartPick);return;}
    // the standard's machines: each a toggle, one at least; several split the run into shards
    else if(d.stdWhere){const rec=r(),list=C.whereList(rec),on=list.includes(d.stdWhere),next=on?list.filter(w=>w!==d.stdWhere):[...list,d.stdWhere];if(!next.length)return;rec.where=next.length>1?next:next[0];}
    // hosts or Boat sandboxes: a sandbox run starts from this machine alone
    else if(d.stdMachines){const rec=r();if(d.stdMachines==='boat'){rec.backend='boat';rec.where='local';delete rec.network;delete rec.network_allow;delete rec.network_hosts;}else if(rec.backend==='boat')rec.backend='local';}
    else if(d.stdBackend){const rec=r();rec.backend=d.stdBackend;if(d.stdBackend!=='container'){delete rec.network;delete rec.network_allow;delete rec.network_hosts;}}   // a tier is a container's
    else if(d.stdNetwork!==undefined){const rec=r();if(d.stdNetwork)rec.network=d.stdNetwork;else delete rec.network;}   // an allowlist's entries stay for when it is chosen again: another tier takes none (recipe.py)
    else if(d.stdAllow){const rec=r(),on=rec.network_allow||[];rec.network_allow=on.includes(d.stdAllow)?on.filter(k=>k!==d.stdAllow):[...on,d.stdAllow];}
    else if(d.stdBoatSize){r().boat_size=d.stdBoatSize;}
    else if(d.harborSource){r().source=d.harborSource;}
    else if(d.benchmark){C.setBenchmark(r(),d.benchmark);}
    else if(d.where!==undefined){r().where=d.where;}
    else if(b.id==='nb-test-host'){for(const w of C.whereList(r()))if(w!=='local')await testHost(w);return;}
    else if(b.id==='nb-run'){await startRun();return;}
    else if(b.id==='nb-prereq-again'){checkPrereq(true);return;}
    else if(d.step!==undefined){step=Number(d.step);if(d.configGroup!==undefined){const g=d.configGroup;tab=g==='Extra parameters'?'extra':r().agents.includes(g)?g:'select';}}
    else if(d.tab){tab=d.tab;step=S.agent;}
    else if(d.setTab!==undefined){
      setTab=d.setTab;
      // Keep the surrounding form and focused tab in place when changing settings.
      root.querySelectorAll('[data-set-tab]').forEach(t=>t.setAttribute('aria-pressed',t.dataset.setTab===setTab));
      root.querySelectorAll('[data-settings-pane]').forEach(p=>{p.hidden=p.dataset.settingsPane!==setTab;});
      return;
    }
    else if(d.remove!==undefined){r().custom.splice(Number(d.remove),1);render();$('#nb-add').focus();return;}   // the next row takes its number: not to its Remove
    else if(d.load){try{recipe=C.fromJSON(saved.find(s=>s.id===d.load).recipe, loadNotes);savedId=d.load;step=REVIEW;dropStartOverAsk();$('#nb-saved').close();status('Loaded “'+(recipe.title||recipe.name)+'”.');}catch(error){status('This saved recipe cannot be read: '+error.message);return;}}
    else if(d.ask){const q=$('#nb-ask');q.innerHTML=C.deleteAsk(saved.find(s=>s.id===d.ask),'nb-ask-h',esc);q.showModal();return;}
    else if(d.close!==undefined){$('#nb-ask').close();return;}
    else if(d.delete){$('#nb-ask').close();try{await store.remove(d.delete);saved=saved.filter(s=>s.id!==d.delete);if(savedId===d.delete)savedId='';renderSaved();$('#nb-saved-close').focus();status('Saved recipe deleted.');}catch(e){status('Not deleted: '+e.message);}return;}
    else if(b.id==='nb-add'){r().custom.push({scope:'agent',key:'',type:'string',value:'',...(d.addAgent?{agent:d.addAgent}:{})});}
    else if(b.id==='nb-next'){if(step===REVIEW){if(!compiled.errors.length)download(JSON.stringify(r(),null,2)+'\n',r().name+'.json','application/json');return;}step=nextShown(step,1);}
    else if(b.id==='nb-back')step=nextShown(step,-1);
    else if(b.id==='nb-save'){if(schema.local)openSave();return;}
    else if(b.id.startsWith('nb-startover')){startOverClick(b.id);return;}
    else if(b.id==='nb-save-cancel'){$('#nb-save-dialog').close();return;}
    else if(b.id==='nb-saved-toggle'){renderSaved();$('#nb-saved').showModal();loadSaved();return;}
    else if(b.id==='nb-saved-close'){$('#nb-saved').close();return;}
    else if(b.id==='nb-import'){$('#nb-import-file').click();return;}
    else if(b.id==='nb-refresh'){await refreshRegistry();return;}
    else return;
    render(d.step!==undefined||['nb-next','nb-back'].includes(b.id));
    // Review's link to an error a field holds: to that field, not the step's heading
    const f=d.errorField&&$(`#nb-form [data-field="${d.errorField}"]`);if(f){f.focus({preventScroll:true});f.scrollIntoView({block:'center'});}
  });
  // a benchmark chosen on the Benchmark step's grid, or an agent or Module picked or let go on the
  // Setup step's; the page stays where it is and the focus on its card
  root.addEventListener('nullius-pick',event=>{const k=event.detail.value;if(event.target.closest('#nb-bench-grid')){toRunner(C.runnerFor(r(),k),k);}else{C.toggleParticipant(r(),k,participantWays(r(),C.standardOthers(r()).find(o=>o.key===k)||{}));}inPlace(()=>render());event.target.focus({preventScroll:true});});
  root.addEventListener('input',event=>{
    const el=event.target,d=el.dataset,rec=r();
    if(el.id==='nb-recipe-title'){updateSavePreview();return;}
    if(d.servedBy!==undefined)return;   // what is typed in a Served by filters its menu: a pick, or Enter, adds it (nb-pick)
    if(d.stdUnsandboxed!==undefined)return;   // a box's value is no tick: its change sets the recipe
    if(d.providerModel){d.typing='true';syncServed();localErrors();return;}   // what is typed in a model field filters its list: a pick, Enter or leaving the field sets it
    if(d.field){const p=d.field.startsWith('param:')?C.parameters().find(p=>p.key===d.field.slice(6)):null;
      const typed=el.type==='number'?(el.value===''?'':Number(el.value)):el.value,value=d.field==='limit'?atMost(el,typed):typed;
      if(p)rec.params[p.key]=p.type==='optional-boolean'?(value==='__default__'?null:value==='true'):value;
      else if(d.field==='timeoutMultiplier'){rec.timeoutMultiplier=value;rec.agentMinutes='';}
      else if(d.field.startsWith('adapterPath:')){const id=d.field.slice(12);if(String(value).trim())rec.adapterPaths[id]=String(value).trim();else delete rec.adapterPaths[id];}
      else if(!d.providerModel&&['model','userModel','evalModel'].includes(d.field)&&/^(openrouter|openai)\//.test(String(value))){C.setChoice(rec,C.providerOf(rec,value));rec[d.field]=C.bareModel(value);
        renderForm();refreshPlan();const f=root.querySelector(`[data-field="${d.field}"]`);if(f){f.focus();f.setSelectionRange(f.value.length,f.value.length);}return;}   // the provider the prefix named, and whether it is set
      else if(d.field==='provider'){C.setChoice(rec,value);renderForm();refreshPlan();return;}
      else if(d.field==='judge_provider'||d.field==='simulator_provider'){C.setRoleChoice(rec,d.field.split('_')[0],value);renderForm();refreshPlan();return;}   // its models, levels and Served by follow it   // whether it is set in Settings, and the names a runner's models are sent as, follow the provider
      else rec[d.field]=value;
      if(el.list?.id==='nb-paths')completeDirectory(el.value);
    }else if(d.stdMinutes){const t=Object.assign({},rec.timeouts);if(el.value===''||!(Number(el.value)>0))delete t[d.stdMinutes];else t[d.stdMinutes]=Number(el.value);if(Object.keys(t).length)rec.timeouts=t;else delete rec.timeouts;refreshPlan();return;
    }else if(d.minutes){C.setPhaseMinutes(rec,d.minutes,el.value===''?'':Number(el.value));const row=el.closest('tr');if(row){const m=row.querySelector('.nb-mono');const t=C.effectiveTimeouts(rec);const p=t&&t.phases.find(x=>x.key===d.minutes);if(m&&p)m.textContent='×'+p.multiplier;}refreshPlan();return;}
    else if(d.customAgent!==undefined){rec.customAgents[Number(d.customAgent)]=el.value;refreshPlan();return;}
    else if(d.harborRepo!==undefined){const h=rec.harbor;h.repo=el.value;h.commit='';h.revision='';applyScan();}
    else if(d.harborCommit!==undefined){rec.harbor.commit=rec.harbor.revision=el.value.trim();applyScan();}
    else if(d.harborVersion!==undefined){rec.harbor.version=el.value.trim();applyScan();}
    else if(d.custom){const [i,k]=d.custom.split(':');rec.custom[i][k]=el.value;}
    else return;
    refreshPlan();
  });
  // a number field left holding what is no number ("1e", "-") reads as empty to the page: a cap typed that way would be
  // no cap, unsaid. It is said, and the field emptied, so that it shows what the recipe holds
  root.addEventListener('focusout',event=>{
    const el=event.target;
    if(el.dataset.providerModel)commitModel(el);      // a change undone by hand since the focus fires no change event
    if(el.type==='number'&&(el.dataset.field||el.dataset.stdMinutes||el.dataset.benchOptSelect)&&el.validity&&el.validity.badInput){el.value='';window.nulliusNotify?.(`${el.getAttribute('aria-label')}: enter a number.`,{error:true,key:'bad-number'});}
    else if(el.dataset.field==='limit'&&el.value!==''&&atMost(el,Number(el.value))!==Number(el.value)){el.value=el.max;window.nulliusNotify?.(`${el.getAttribute('aria-label')}: at most ${el.max}, all of them.`,{key:'at-most'});}
  });
  // a provider picked in a Served by, or slugs typed there and Enter: they join its list, after the ones there
  root.addEventListener('nb-pick',event=>{const role=event.target.dataset.servedBy;if(!role)return;C.addServed(r(),role,event.detail);syncServed();refreshPlan();});
  root.addEventListener('change',async event=>{
    const el=event.target,d=el.dataset;
    if(d.providerModel)commitModel(el);
    else if(d.custom?.endsWith(':type'))keepFocus($('#nb-parameters'),()=>{$('#nb-parameters').innerHTML=customRows(!['common','extra'].includes(tab)?tab:'');});
    else if(d.stdUnsandboxed!==undefined){r().unsandboxed=el.checked;refreshPlan();}
    else if(d.reasoning!==undefined){C.setReasoning(r(),d.reasoning,el.value===(d.default||'')?'':el.value);refreshPlan();}   // the default is no level: the provider's
    else if(d.stdVersion!==undefined){   // keep the grid's filters while refreshing the version's origin and settings
      C.setStandardBenchmark(r(),el.value);inPlace(()=>render());}
    else if(d.stdTasksetSelect!==undefined){C.setTaskSet(r(),d.stdTasksetSelect,el.value);renderForm();refreshPlan();}
    // an option at its default is left out: the recipe names only what was changed. A select's value can show or hide
    // the options that apply under it (`when`): the step is drawn again; a typed value is left as it is
    else if(d.benchOptSelect!==undefined){const rec=r(),n=d.benchOptSelect,o=((C.standardBench(rec)||{}).options||{})[n]||{};rec.bench_options={...(rec.bench_options||{})};const v=el.value.trim();if(!v||v===o.default)delete rec.bench_options[n];else rec.bench_options[n]=v;
      if(el.tagName==='SELECT')renderForm();refreshPlan();}
    else if(d.stdOption!==undefined){const rec=r(),k=d.stdOptionOf,o=(C.standardOthers(rec).find(x=>x.key===k)||{}).options||{},x=o[d.stdOption]||{},v=el.value.trim();rec.options={...(rec.options||{})};const mine={...(rec.options[k]||{})};if(v===''||v===x.default&&d.stdOption!=='way')delete mine[d.stdOption];else mine[d.stdOption]=v;if(Object.keys(mine).length)rec.options[k]=mine;else delete rec.options[k];refreshPlan();}
    // a release or a ref picked, a commit typed: an explicit choice, so its agents are asked for (built here the first time)
    else if(d.harborVersion!==undefined){r().harbor.version=el.value.trim();applyScan();renderForm();refreshPlan();askScan(true);}
    else if(d.harborRef!==undefined){const h=r().harbor,got=harbor.refs[C.harborRepoUrl(h.repo)]||{},x=((h.revisionKind==='tag'?got.tags:got.branches)||[]).find(y=>y.name===el.value);h.revision=el.value;h.commit=x?x.commit:'';applyScan();renderForm();refreshPlan();askScan(true);}
    else if(d.harborCommit!==undefined){const h=r().harbor;h.commit=h.revision=el.value.trim();applyScan();renderForm();refreshPlan();if(C.harborPin(r()))askScan(true);}
    else if(d.harborRepo!==undefined){renderForm();refreshPlan();loadRefs(C.harborRepoUrl(r().harbor.repo));}
    else if(d.harborChoice!==undefined){const rec=r(),v=el.value;if(v==='path')rec.harborDev='';else if(v==='dev')rec.harborDev=rec.harborDev||'~/harbor-dev/.venv/bin/harbor';renderForm();refreshPlan();if(v==='dev')root.querySelector('[data-field="harborDev"]')?.select();}
    else if(el.id==='nb-import-file'){
      const file=el.files[0];if(!file)return;
      try{if(file.size>100000)throw Error('Recipe file is too large.');recipe=C.fromJSON(await file.text(), loadNotes);savedId='';step=REVIEW;dropStartOverAsk();render(true);status('Imported “'+(recipe.title||recipe.name)+'”. Check it, then Run.');}catch(error){status('Could not import recipe: '+error.message);}el.value='';
    }
  });
  { const dl=document.getElementById('nb-models'); if(dl){const seen=new Set(); for(const o of [...dl.options]){const v=C.bareModel(o.value); if(!v||seen.has(v)){o.remove();continue;} seen.add(v); o.value=v;}} }
  render();
  try { if (sessionStorage.getItem(settingsBack)) { sessionStorage.removeItem(settingsBack); const link = document.querySelector('#side a[href="/settings"]'); (link && !link.closest('[inert]') ? link : document.getElementById('rail-open'))?.focus(); } } catch {}
  status(opened||'');
  (async()=>{if(schema.local)try{const {refused,taken}=await store.move(),n=(k,w)=>k+' old recipe'+(k>1?'s':'')+w;const say=[refused&&n(refused,' could not be moved.'),taken&&n(taken,' not moved: '+(taken>1?'their names are':'its name is')+' already saved.')].filter(Boolean);if(say.length)status(say.join(' '));}catch(e){status('Recipes saved in this browser were not moved to Nullius: '+e.message+'. Trying again next time.');}loadSaved();})();
})();
