// First steps. On a first open the page asks whether to be guided; yes runs a short tour of the rail's groups
// and of where a model key goes, then opens the checklist docked on the right. A section or a sub-task opens
// the page that does it and points at the thing to do there. What is done comes from /onboarding (facts this
// machine can check) and from the pages this browser has been on; an optional sub-task counts for nothing.
(() => {
  const me = document.currentScript, STATE_URL = me.dataset.state, TOUR = JSON.parse(me.dataset.tour || '[]');
  const KEY = 'nullius-onboarding';
  const read = (store, k, fallback) => { try { return JSON.parse(store.getItem(k)) ?? fallback; } catch { return fallback; } };
  const write = (store, k, v) => { try { v == null ? store.removeItem(k) : store.setItem(k, JSON.stringify(v)); } catch {} };
  const S = Object.assign({asked: false, open: false, dismissed: false, visits: {}}, read(localStorage, KEY, {}));
  const save = () => write(localStorage, KEY, S);
  const esc = s => String(s).replace(/[&<>"']/g, c => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[c]));
  let sections = [];

  const isDone = x => x.done === true || (x.done === null && !!S.visits[x.id]);
  const required = s => s.subs.filter(x => !x.optional);
  const sectionDone = s => required(s).every(isDone);
  const current = () => sections.find(s => !sectionDone(s));

  const railItem = document.getElementById('onb-open'), rail = document.getElementById('onb-rail'), restore = document.getElementById('onb-restore');
  let panel = null;
  function renderPanel() {
    const all = sections.flatMap(required), n = all.filter(isDone).length;
    if (restore) restore.hidden = !S.dismissed;
    const said = document.getElementById('onb-state');
    if (said) said.textContent = S.dismissed ? 'Removed from the rail.' : !S.asked ? 'Not started yet.' : S.open ? 'Open on the right.' : 'In the rail.';
    if (rail) rail.hidden = S.dismissed || !S.asked;
    if (S.dismissed) { S.open = false; unpoint(); }
    if (railItem) {
      railItem.querySelector('.onb-count').textContent = sections.length ? `${n}/${all.length}` : '';
      railItem.setAttribute('aria-expanded', String(S.open));
    }
    document.body.classList.toggle('onb-open', S.open);
    if (!S.open) { panel?.remove(); panel = null; return; }
    if (!panel) { panel = document.createElement('aside'); panel.className = 'onb-panel'; panel.id = 'onb-panel'; panel.setAttribute('aria-label', 'First steps'); document.body.append(panel); }
    const cur = current();
    panel.innerHTML = `<header><h2>First steps</h2><button class="onb-hide" type="button" data-onb="hide">Hide</button></header>
      <div class="onb-prog"><span class="onb-bar"><i style="width:${all.length ? 100 * n / all.length : 0}%"></i></span>${n}/${all.length}</div>
      ${cur || !sections.length ? '' : '<div class="onb-done">All done: you have read and compared runs.</div>'}
      ${sections.map((s, i) => {
        const subs = s.subs, done = sectionDone(s), next = required(s).find(x => !isDone(x)) || subs.find(x => !isDone(x)), open = s === cur || location.pathname === new URL(s.url, location).pathname;
        return `<div class="onb-cat${done ? ' done' : ''}${s === cur ? ' now' : ''}">
          <button type="button" data-onb-cat="${s.id}"><span class="onb-ring">${done ? '<svg class="ic" aria-hidden="true"><use href="#i-check"/></svg>' : i + 1}</span><span><span class="onb-name">${esc(s.name)}</span><span class="onb-where">${esc(s.where)} <svg class="ic" aria-hidden="true"><use href="#i-chevron-right"/></svg></span></span><span class="onb-cnt">${required(s).filter(isDone).length}/${required(s).length}</span></button>
          ${open ? `<ul class="onb-subs">${subs.map(x => `<li class="${isDone(x) ? 'done' : ''}${x === next ? ' next' : ''}"><button type="button" data-onb-sub="${s.id}:${x.id}"><span class="onb-tick" aria-hidden="true">${isDone(x) ? '<svg class="ic" aria-hidden="true"><use href="#i-check"/></svg>' : ''}</span><span>${esc(x.text)}${x.optional ? ' <span class="onb-opt">optional</span>' : ''}</span></button></li>`).join('')}</ul>` : ''}
        </div>`;
      }).join('')}
      <button class="onb-restart" type="button" data-onb="tour">Replay the tour</button>`;
  }

  // ---- pointing at what to do: the first target on this page, else its page opened and pointed at there
  let pointed = null, label = null;
  // The label sits on the element's top edge, so a tall element (a whole form) keeps it in view, and it
  // follows the element as the page around it grows or shrinks.
  const watch = new ResizeObserver(() => place());
  function unpoint() { pointed?.classList.remove('onb-todo'); label?.remove(); watch.disconnect(); pointed = label = null; }
  function place() {
    if (!pointed || !label) return;
    if (!pointed.isConnected) return unpoint();
    const r = pointed.getBoundingClientRect(), h = label.offsetHeight;
    label.style.left = Math.max(8, Math.min(r.left + scrollX, scrollX + innerWidth - label.offsetWidth - 16)) + 'px';
    label.style.top = (r.top + scrollY - h - 8 >= 8 ? r.top + scrollY - h - 8 : r.bottom + scrollY + 8) + 'px';
  }
  function point(sub, navigate = true) {
    unpoint();
    if (!sub) return;
    // Settings opens as a dialog over this page, at the section the sub-task names
    if (window.nulliusOpenSettings?.(sub.url, document.activeElement)) return;
    // a sub-task whose page opens with arguments (the free check's builder) is pointed at on that address alone
    const there = new URL(sub.url, location), away = sub.exact && there.pathname + there.search !== location.pathname + location.search;
    if (!away) for (const [sel, text] of sub.target) {
      const el = [...document.querySelectorAll(sel)].find(e => e.getClientRects().length);
      if (!el) continue;
      // where the panel covers the page, it steps aside for what it points at
      if (S.open && matchMedia('(max-width: 1100px)').matches) { S.open = false; save(); renderPanel(); }
      pointed = el; el.classList.add('onb-todo');
      label = document.createElement('div'); label.className = 'onb-label'; label.textContent = text; document.body.append(label);
      place(); watch.observe(el); watch.observe(document.body); el.scrollIntoView({block: 'center', behavior: matchMedia('(prefers-reduced-motion: reduce)').matches ? 'auto' : 'smooth'});
      write(sessionStorage, 'onb-point', null);
      return;
    }
    if (navigate && (away || there.pathname !== location.pathname)) { write(sessionStorage, 'onb-point', sub.id); location.href = sub.url; }
  }
  addEventListener('resize', place);
  const firstToDo = s => required(s).find(x => !isDone(x)) || s.subs.find(x => !isDone(x)) || s.subs[0];

  // Tab and Shift+Tab go round a box's buttons instead of leaving for the page or the browser's own controls
  const wrap = (box, e) => {
    const b = [...box.querySelectorAll('button')], j = b.indexOf(document.activeElement) + (e.shiftKey ? -1 : 1);
    e.preventDefault(); b[(j + b.length) % b.length].focus();
  };

  // ---- the first-open question
  function welcome() {
    // a native modal: it keeps the focus, makes the page behind it inert and closes on Escape
    const d = document.createElement('dialog');
    d.className = 'onb-dialog';
    d.setAttribute('aria-labelledby', 'onb-w-h');
    d.innerHTML = `<span class="brand-mark onb-mark" aria-hidden="true"></span>
      <h2 id="onb-w-h">Welcome to Nullius. Want a guided start?</h2>
      <p>A quick tour of the app, then a short checklist.</p>
      <div class="onb-actions"><button class="btn ghost" type="button" data-a="no">No, I'll explore</button><button class="btn" type="button" data-a="yes">Yes, guide me</button></div>`;
    const back = document.activeElement;
    document.body.append(d);
    d.showModal();
    d.querySelector('[data-a=yes]').focus();
    d.addEventListener('click', e => { const a = e.target.closest('[data-a]')?.dataset.a; if (a) d.close(a); });
    d.addEventListener('keydown', e => { if (e.key === 'Tab') wrap(d, e); });
    // Escape leaves returnValue empty: the same answer as No. The checklist opens where the tour ends.
    d.addEventListener('close', () => {
      const yes = d.returnValue === 'yes';
      S.asked = true; S.open = false; save(); d.remove(); back?.focus();
      if (yes) startTour(); else renderPanel();
    });
  }

  // ---- the tour: one stop per rail group, then where a key goes, each page opened by the tour itself. At its end the
  // checklist points only on this page: opening another for it would count as the person's visit.
  const wait = {};
  // A builder step the tour opens is saved in the builder's draft: past the steps, the builder goes back to the one it was on.
  function stepBack() {
    const was = read(sessionStorage, 'onb-step', null);
    write(sessionStorage, 'onb-step', null);
    if (was != null) document.querySelector(`.nb-step[data-step="${was}"]`)?.click();
  }
  function startTour() { for (const k in wait) delete wait[k]; write(sessionStorage, 'onb-tour', 0); stop(0); }
  function stop(i) {
    const s = TOUR[i];
    document.querySelectorAll('.onb-spot, .onb-pop').forEach(e => e.remove());
    if (!s?.open) stepBack();
    if (!s) { write(sessionStorage, 'onb-tour', null); S.open = true; save(); renderPanel(); const c = current(); if (c) point(firstToDo(c), false); return; }
    write(sessionStorage, 'onb-tour', i);
    if (s.url && new URL(s.url, location).pathname !== location.pathname) { location.href = s.url; return; }
    if (s.sel === '#onb-panel') { S.open = true; save(); renderPanel(); }
    let el = document.querySelector(s.sel);
    // what the page's script draws (the builder's steps) may not be there yet: a moment's wait, then the page stands in
    if (!el && (wait[i] = (wait[i] || 0) + 1) <= 10) return setTimeout(() => stop(i), 150);
    // a builder step is shown open: its own choices are what the stop is about
    if (s.open && el && el.getAttribute('aria-pressed') !== 'true' && (wait['open' + i] = (wait['open' + i] || 0) + 1) <= 3) {
      if (read(sessionStorage, 'onb-step', null) == null) write(sessionStorage, 'onb-step', document.querySelector('.nb-step[aria-pressed="true"]')?.dataset.step ?? null);
      el.click();
      return setTimeout(() => stop(i), 150);
    }
    // a narrow window keeps the rail in a drawer: a stop on one of its groups opens it, as the menu button does
    const side = el?.closest('#side'), menu = document.getElementById('rail-open');
    if (side && menu?.getClientRects().length && !side.classList.contains('drawer-open')) { menu.click(); return setTimeout(() => stop(i), 200); }
    el?.scrollIntoView({block: 'nearest'});   // a rail taller than the window scrolls to its link
    // the page stands in for a link with no box or a box off the window;
    // where the panel covers the page, it steps aside until its own stop
    const b = el?.getBoundingClientRect();
    if (!b || b.right <= 0 || b.left >= innerWidth || b.bottom <= 0 || b.top >= innerHeight) {
      el = document.getElementById('main-content') || document.body;
      if (S.open && matchMedia('(max-width: 1100px)').matches) { S.open = false; save(); renderPanel(); }
    }
    const r = el.getBoundingClientRect(), pad = 6;
    // inside the window, the page's own spot included
    const x0 = Math.max(0, r.left - pad), x1 = Math.min(innerWidth, r.right + pad), y0 = Math.max(0, r.top - pad);
    const spot = document.createElement('div'); spot.className = 'onb-spot';
    Object.assign(spot.style, {top: y0 + 'px', left: x0 + 'px', width: x1 - x0 + 'px', height: r.top + Math.min(r.height, innerHeight - r.top - 16) + pad - y0 + 'px'});
    const pop = document.createElement('div'); pop.className = 'onb-pop'; pop.setAttribute('role', 'dialog'); pop.setAttribute('aria-label', s.k);
    pop.innerHTML = `<span class="onb-k">${i + 1} of ${TOUR.length} · ${esc(s.k)}</span><h3>${esc(s.h)}</h3>${s.p ? `<p>${esc(s.p)}</p>` : ''}
      <div class="onb-actions"><span class="onb-dots">${TOUR.map((_, j) => `<i class="${j === i ? 'on' : ''}"></i>`).join('')}</span>
      <span class="onb-actions"><button class="btn ghost sm" type="button" data-t="skip">Skip tour</button><button class="btn sm" type="button" data-t="next">${i === TOUR.length - 1 ? 'Start the checklist' : 'Next'}</button></span></div>`;
    document.body.append(spot, pop);
    const pw = pop.offsetWidth, ph = pop.offsetHeight;
    let left = s.sel === '#onb-panel' ? r.left - pw - 16 : r.right + 16, top = Math.max(16, Math.min(r.top, innerHeight - ph - 16));
    // no room beside it, as on a phone: below it, else above it, else at the foot of the window
    if (left + pw > innerWidth - 16 || left < 16) {
      const below = r.bottom + 16, above = r.top - ph - 16;
      left = Math.max(16, Math.min(r.left, innerWidth - pw - 16));
      top = below + ph <= innerHeight - 16 ? below : above >= 16 ? above : Math.max(16, innerHeight - ph - 16);
    }
    pop.style.left = left + 'px'; pop.style.top = top + 'px';
    pop.querySelector('[data-t=next]').focus();
    pop.addEventListener('click', e => {
      const t = e.target.closest('[data-t]')?.dataset.t;
      if (t === 'next') stop(i + 1); else if (t === 'skip') stop(TOUR.length);
    });
  }

  document.addEventListener('click', e => {
    const cat = e.target.closest('[data-onb-cat]'), sub = e.target.closest('[data-onb-sub]'), act = e.target.closest('[data-onb]')?.dataset.onb;
    if (cat) { const s = sections.find(x => x.id === cat.dataset.onbCat); return point(firstToDo(s)); }
    if (sub) { const [c, id] = sub.dataset.onbSub.split(':'); return point(sections.find(x => x.id === c).subs.find(x => x.id === id)); }
    if (act === 'dismiss') { S.dismissed = true; save(); return renderPanel(); }
    if (act === 'restore') { S.dismissed = false; S.open = true; save(); return renderPanel(); }
    if (act === 'hide') { S.open = false; save(); unpoint(); return renderPanel(); }
    if (act === 'replay') { S.asked = false; S.dismissed = false; save(); renderPanel(); return welcome(); }
    if (act === 'tour') { S.dismissed = false; save(); return startTour(); }
    if (e.target.closest('#onb-open')) { S.open = !S.open; save(); return renderPanel(); }
    if (pointed && pointed.contains(e.target)) unpoint();
  });
  // Escape on the checklist or its toggle closes it, and the focus goes back to the toggle
  document.addEventListener('keydown', e => {
    if (e.key !== 'Escape' || !S.open || !(railItem?.contains(document.activeElement) || panel?.contains(document.activeElement))) return;
    S.open = false; save(); unpoint(); renderPanel(); railItem?.focus();
  });
  // During a stop the keyboard is the stop's while the focus is in it, or nowhere: Tab stays on its two buttons, Escape
  // skips the tour. What the page opened since (a dialog, a menu) keeps its keys.
  document.addEventListener('keydown', e => {
    const pop = document.querySelector('.onb-pop');
    if (!pop || !(pop.contains(e.target) || (e.target === document.body && !e.defaultPrevented))) return;
    if (e.key === 'Tab') wrap(pop, e);
    else if (e.key === 'Escape') { e.preventDefault(); stop(TOUR.length); }
  });

  // ---- on load: the checklist read, this page's visit kept, then whatever was under way carried on
  nulliusFetch(STATE_URL, {headers: {Accept: 'application/json'}}).then(r => r.ok ? r.json() : {sections: []}).catch(() => ({sections: []})).then(j => {
    sections = j.sections || [];
    const here = location.pathname + location.search, tour = read(sessionStorage, 'onb-tour', null);
    // a page the tour opened was shown, not used: it counts as no visit
    if (tour == null) for (const x of sections.flatMap(s => s.subs)) if (x.visit && new RegExp(x.visit).test(here)) S.visits[x.id] = 1;
    save();
    renderPanel();
    if (!S.asked) return welcome();
    if (tour != null) return stop(tour);
    const want = read(sessionStorage, 'onb-point', null), sub = want && sections.flatMap(s => s.subs).find(x => x.id === want);
    if (sub) point(sub, false);
  });
})();
