/* Source evidence is always inserted as text, never interpreted as markup. */
(() => {
  'use strict';
  const el = (tag, className, text) => {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined && text !== null) node.textContent = text;
    return node;
  };
  const button = (label, action, disabled = false, className = 'btn sm') => {
    const node = el('button', className, label);
    node.type = 'button'; node.disabled = disabled;
    if (label === 'Previous') node.insertAdjacentHTML('afterbegin', '<svg class="ic" aria-hidden="true"><use href="#i-chevron-left"/></svg> ');
    if (label === 'Next') node.insertAdjacentHTML('beforeend', ' <svg class="ic" aria-hidden="true"><use href="#i-chevron-right"/></svg>');
    node.addEventListener('click', action);
    return node;
  };
  // a control of a pane drawn again on each answer, found again by its key
  const keyed = (node, key) => { node.dataset.key = key; return node; };
  const number = value => Number(value).toLocaleString('en-US').replace(/,/g, '\u202f');
  // A picture of the conversation over the page: one dialog, made at the first, closed by Close, Esc or a click
  // outside the picture (on the backdrop, which is the dialog itself)
  let viewer = null;
  const viewPicture = (url, alt) => {
    if (!viewer) {
      viewer = el('dialog', 'picture-view'); viewer.setAttribute('aria-label', 'Picture');
      const box = el('div', 'picture-view-box');
      box.append(button('Close', () => viewer.close(), false, 'btn sm picture-view-close'), el('img', 'picture-view-img'));
      viewer.append(box);
      viewer.addEventListener('click', event => { if (event.target === viewer) viewer.close(); });
      document.body.append(viewer);
    }
    const img = viewer.querySelector('img'); img.src = url; img.alt = alt;
    viewer.showModal();
  };
  const readJSON = async (url, signal) => {
    const response = await nulliusFetch(url, {signal, headers: {'Accept': 'application/json'}, cache: 'no-store'});
    if (!response.ok) throw new Error(response.status === 404 ? 'This evidence is no longer in the current workspace or trace view.' : 'Could not load this evidence. Try again.');
    return response.json();
  };
  // A tool call's sections are keyed call-<n>-arguments / call-<n>-observation.
  const callOf = key => { const m = /^call-(\d+)-/.exec(key || ''); return m ? Number(m[1]) : null; };
  const one = text => String(text || '').split(/\s+/).filter(Boolean).join(' ');
  function renderContent(host, data, change) {
    const sections = el('div', 'reader-sections');
    sections.setAttribute('role', 'group'); sections.setAttribute('aria-label', 'Recorded content');
    // Each call is a block: the command it ran, whole, then its tabs at a fixed size.
    const calls = el('div', 'reader-calls');
    const blocks = new Map();
    const callCount = new Set(data.sections.map(s => callOf(s.key)).filter(n => n !== null)).size;
    const tab = section => {
      const item = keyed(button(section.label, () => change(section.key, 0), false, 'reader-section'), section.key);
      item.setAttribute('aria-pressed', String(data.content?.key === section.key));
      return item;
    };
    data.sections.forEach(section => {
      const call = callOf(section.key);
      if (call === null) { sections.append(tab(section)); return; }
      if (!blocks.has(call)) {
        const block = el('div', 'reader-call');
        const tabs = el('div', 'reader-call-tabs');
        const name = callCount > 1 ? `Call ${call + 1}` : 'Call';
        tabs.setAttribute('role', 'group'); tabs.setAttribute('aria-label', name);
        if (section.tool_call_id) block.title = `Tool call ${section.tool_call_id}`;
        const foot = el('div', 'reader-call-foot');
        foot.append(el('span', 'reader-call-name', name + (section.failure ? ' · failed' : '')), tabs);
        block.append(el('p', 'reader-call-command mono', section.tool), foot);
        calls.append(block); blocks.set(call, {block, tabs});
      }
      const {block, tabs} = blocks.get(call);
      const item = tab(section);
      item.setAttribute('aria-label', `${callCount > 1 ? `Call ${call + 1} ` : ''}${section.label}`);
      if (section.failure && section.key.endsWith('-observation')) item.classList.add('bad');
      if (data.content?.key === section.key) block.classList.add('selected');
      tabs.append(item);
    });
    if (sections.childElementCount) host.append(sections);
    if (calls.childElementCount) host.append(calls);
    const content = data.content;
    if (!content) { host.append(el('p', 'muted', 'No content recorded for this selection.')); return; }
    const call = callOf(content.key);
    const block = el('div', 'reader-content');
    const heading = el('div', 'reader-content-head');
    heading.append(el('h4', '', call !== null && callCount > 1 ? `Call ${call + 1} · ${content.label}` : content.label), el('span', 'mono', `${number(content.characters)} characters`));
    block.append(heading);
    if (content.tool_call_id !== undefined && content.tool_call_id !== null) block.append(el('p', 'reader-call-id mono', `Tool call ID · ${content.tool_call_id}`));
    // The target is left out when it only repeats the command shown above.
    const target = one(content.target).replace(/…$/, '');
    if (call !== null) block.append(el('p', 'reader-call-id', [content.category, target && !one(content.tool).startsWith(target) ? content.target : '', `${number(content.observation_characters)} result characters`].filter(Boolean).join(' · ')));
    if (content.failure) block.append(el('p', 'small bad', `Recorded failure signal · ${content.failure}`));
    if (content.text) {
      const pre = el('pre', '', content.text); pre.tabIndex = 0; pre.setAttribute('aria-label', content.label);
      block.append(pre);
    } else block.append(el('p', 'muted', content.label === 'Result' ? 'No result recorded for this call.' : 'No content recorded.'));
    const nav = el('nav', 'reader-content-nav'); nav.setAttribute('aria-label', 'Content pages');
    nav.append(keyed(button('Previous', () => change(content.key, content.chunk - 1), content.chunk === 0), 'part-previous'),
      el('span', '', `Part ${number(content.chunk + 1)} / ${number(content.chunks)} · ${number(content.start + (content.characters ? 1 : 0))}–${number(content.end)}`),
      keyed(button('Next', () => change(content.key, content.chunk + 1), content.chunk + 1 >= content.chunks), 'part-next'));
    block.append(nav); host.append(block);
  }

  const reader = document.getElementById('conversation-reader');
  let conversationStarted = false;
  let loadConversation = () => {};
  if (reader?.querySelector('.reader-layout')) {
    const urlState = new URL(location.href).searchParams;
    let state = {q: urlState.get('c_q') || '', kind: urlState.get('c_kind') || reader.dataset.defaultKind || 'all',
      page: urlState.get('c_page') || 1, position: urlState.get('c_position'),
      section: urlState.get('c_section'), chunk: urlState.get('c_chunk') || 0};
    let controller, latest;
    const search = reader.querySelector('.reader-search');
    const searchInput = search.querySelector('input'); searchInput.value = state.q;
    const status = reader.querySelector('.reader-status');
    const selectedHost = reader.querySelector('.reader-selected');
    const indexHost = reader.querySelector('.reader-rows');
    const pages = reader.querySelector('.reader-pages');
    const change = patch => { state = {...state, ...patch}; loadConversation(); };
    // The view by model call: one row a call, then what it sent, its answer and the steps under it.
    const clock = iso => { const at = new Date(iso); return Number.isNaN(at.getTime()) ? '' : at.toLocaleTimeString(); };
    // bytes as parse.size prints them: "640 B", "213.4 kB", "1.3 MB"
    const size = value => { for (const [unit, scale] of [['GB', 1e9], ['MB', 1e6], ['kB', 1e3]]) if (value * 20000 >= 19999 * scale) return `${(value / scale).toFixed(1)} ${unit}`; return `${value} B`; };
    const said = value => typeof value === 'string' ? value : JSON.stringify(value);
    const part = (title, children) => { const box = el('div', 'call-part'); box.append(el('h4', '', title), ...children); return box; };
    const picture = p => {
      if (!p.url) return el('span', 'call-picture-kept', [p.type, p.bytes ? size(p.bytes) : '', 'not kept'].filter(Boolean).join(' · '));
      const link = el('a', 'call-picture-link'); link.href = p.url; link.target = '_blank'; link.rel = 'noopener';
      const img = el('img', 'call-picture'); img.src = p.url; img.alt = `Picture ${p.sha256.slice(0, 12)}, ${p.type}`;
      img.loading = 'lazy'; img.decoding = 'async'; link.title = `sha256 ${p.sha256}`;
      // a click opens it over the page; a click with a key held still opens it in a tab of its own
      link.addEventListener('click', event => {
        if (event.button || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
        event.preventDefault(); viewPicture(p.url, img.alt);
      });
      link.append(img); return link;
    };
    const item = (entry, selected) => {
      const node = keyed(button('', () => change({section: entry.key, chunk: 0}), false, 'call-item'), entry.key);
      node.setAttribute('aria-pressed', String(selected === entry.key));
      node.append(el('span', 'call-item-kind', entry.label), el('span', 'call-item-preview', entry.preview));
      if (entry.characters) node.append(el('span', 'call-item-size mono', number(entry.characters)));
      return node;
    };
    const step = entry => {
      const node = button('', () => { searchInput.value = ''; change({kind: 'all', q: '', step: String(entry.step_id), position: null, page: 1, section: null, chunk: 0}); }, false, 'call-item');
      node.append(el('span', 'call-item-kind mono', `#${entry.step_id} ${entry.source_label || entry.source || ''}`), el('span', 'call-item-preview', entry.preview));
      return node;
    };
    const textWindow = content => {
      const block = el('div', 'reader-content'), head = el('div', 'reader-content-head');
      head.append(el('h4', '', content.label), el('span', 'mono', `${number(content.characters)} characters`));
      block.append(head);
      if (content.text) { const pre = el('pre', '', content.text); pre.tabIndex = 0; pre.setAttribute('aria-label', content.label); block.append(pre); }
      else block.append(el('p', 'muted', 'No content recorded.'));
      const nav = el('nav', 'reader-content-nav'); nav.setAttribute('aria-label', 'Content pages');
      nav.append(keyed(button('Previous', () => change({section: content.key, chunk: content.chunk - 1}), content.chunk === 0), 'part-previous'),
        el('span', '', `Part ${number(content.chunk + 1)} / ${number(content.chunks)} · ${number(content.start + (content.characters ? 1 : 0))}–${number(content.end)}`),
        keyed(button('Next', () => change({section: content.key, chunk: content.chunk + 1}), content.chunk + 1 >= content.chunks), 'part-next'));
      block.append(nav); return block;
    };
    const renderCalls = data => {
      status.textContent = `${number(data.matches)} of ${number(data.total)} calls${data.query ? ` match “${data.query}”` : ''}. ${data.notice || 'Select a call to see what it sent and answered.'}`;
      indexHost.replaceChildren();
      data.rows.forEach(row => {
        const node = button('', () => change({position: row.position, section: null, chunk: 0}), false, 'reader-row');
        node.dataset.position = row.position;
        node.setAttribute('aria-current', String(row.position === data.selected?.position));
        const meta = el('span', 'reader-row-meta');
        meta.append(el('span', 'mono', row.label));
        if (row.time) meta.append(el('span', '', clock(row.time)));
        if (row.tokens && row.tokens.input !== undefined) meta.append(el('span', '', `${number(row.tokens.input)} in · ${number(row.tokens.output || 0)} out`));
        if (row.pictures) meta.append(el('span', '', `${row.pictures} picture${row.pictures === 1 ? '' : 's'}`));
        if (row.unreadable || row.status !== 200) meta.append(el('span', 'reader-error', '!'));
        node.append(meta, el('span', 'reader-row-preview', row.preview)); indexHost.append(node);
      });
      pages.querySelector('span').textContent = `${data.page} / ${data.pages}`;
      pages.querySelector('[data-page=previous]').disabled = data.page <= 1;
      pages.querySelector('[data-page=next]').disabled = data.page >= data.pages;
      selectedHost.replaceChildren();
      const chosen = data.selected;
      if (!chosen) { selectedHost.append(el('p', 'muted', data.notice || 'No calls match.')); return; }
      const header = el('div', 'reader-step-nav'), info = el('div');
      info.append(el('h3', '', [chosen.label, chosen.model, chosen.side ? 'side call' : ''].filter(Boolean).join(' · ')));
      const facts = [`${chosen.match_number} of ${data.matches} calls`];
      if (chosen.time) facts.push(nulliusWhen(chosen.time));
      if (chosen.seconds !== null) facts.push(`${chosen.seconds.toFixed(2)}s`);
      const t = chosen.tokens || {};
      if (t.input !== undefined) facts.push(`input ${number(t.input)}${t.cached ? ` (cached ${number(t.cached)})` : ''} · output ${number(t.output || 0)}${t.reasoning ? ` (reasoning ${number(t.reasoning)})` : ''}`);
      if (chosen.cost_usd !== null) facts.push(`$${chosen.cost_usd.toFixed(4)}${chosen.cost_from === 'estimate' ? ' estimated' : ''}`);
      info.append(el('p', '', facts.join(' · ')));
      // how fast the reply came, in the Latency table's words and order: a measure inside the one before it goes in
      // brackets after it, as cached input and reasoning output do above
      const timed = [];
      let at = null;                  // how deep the last measure written on its own sits
      for (const [name, , depth, lasted] of chosen.latency) {
        const said = `${name} ${lasted}`;
        if (at !== null && depth > at) timed[timed.length - 1] += ` (${said})`;
        else { timed.push(said); at = depth; }
      }
      if (chosen.pieces != null) timed.push(`${number(chosen.pieces)} piece${chosen.pieces === 1 ? '' : 's'}`);
      if (timed.length) info.append(el('p', '', timed.join(' · ')));
      const actions = el('div', 'reader-step-actions');
      actions.append(keyed(button('Previous', () => change({position: chosen.previous, section: null, chunk: 0}), chosen.previous === null), 'previous'), keyed(button('Next', () => change({position: chosen.next, section: null, chunk: 0}), chosen.next === null), 'next'));
      header.append(info, actions); selectedHost.append(header);
      const selected = chosen.content?.key, sent = [], answer = [];
      if (!chosen.sent.recorded) sent.push(el('p', chosen.sent.unreadable ? 'small bad' : 'muted', chosen.sent.note));
      else {
        if (!chosen.sent.items.length && !chosen.sent.folded) sent.push(el('p', 'muted', 'Nothing the call before did not send.'));
        chosen.sent.items.forEach(entry => {
          sent.push(item(entry, selected));
          if (entry.pictures.length) { const row = el('div', 'call-pictures'); entry.pictures.forEach(p => row.append(picture(p))); sent.push(row); }
        });
        const folded = chosen.sent.folded;
        if (folded) sent.push(item({key: folded.key, label: 'Rewritten or dropped', preview: [folded.rewritten ? `${folded.rewritten} rewritten` : '', folded.dropped ? `${folded.dropped} dropped` : ''].filter(Boolean).join(' · ')}, selected));
      }
      selectedHost.append(part('Sent', sent));
      const a = chosen.answer;
      const ended = [a.end ? `ended ${said(a.end)}` : '', a.served_by ? `served by ${a.served_by}` : '',
        a.timing.length ? `server ${a.timing.map(([name, , lasted]) => `${name} ${lasted}`).join(', ')}` : '',
        a.abridged ? 'abridged in the call record' : ''].filter(Boolean);
      // the provider's names for the call, to find it in its logs
      const ids = [['id', a.id], ['request id', chosen.request_id]].filter(([, id]) => id);
      if (ended.length || ids.length) {
        const facts = el('p', 'call-facts', ended.join(' · '));
        ids.forEach(([name, id], i) => facts.append(`${ended.length || i ? ' · ' : ''}${name} `, el('span', 'mono', id)));
        answer.push(facts);
      }
      if (a.error) answer.push(el('p', 'small bad', `Error in the reply · ${a.error.message || said(a.error)}`));
      a.items.forEach(entry => answer.push(item(entry, selected)));
      if (!a.items.length) answer.push(el('p', 'muted', chosen.refused ? 'Refused: nothing was sent.' : 'No answer recorded.'));
      selectedHost.append(part('Answer', answer));
      if (chosen.content) selectedHost.append(textWindow(chosen.content));
      if (chosen.before.length) selectedHost.append(part('Before the first call', chosen.before.map(step)));
      if (chosen.steps.length) selectedHost.append(part('Steps under it', [...chosen.steps.map(step), ...(chosen.more_steps ? [el('p', 'muted small', `and ${number(chosen.more_steps)} more`)] : [])]));
    };
    loadConversation = async () => {
      conversationStarted = true;
      controller?.abort(); controller = new AbortController();
      const signal = controller.signal;
      let row = null, key = null;
      const from = document.activeElement;
      reader.setAttribute('aria-busy', 'true'); status.textContent = 'Loading recorded evidence…';
      const url = new URL(reader.dataset.endpoint, location.href);
      Object.entries(state).forEach(([key, value]) => { if (value !== null && value !== undefined && value !== '') url.searchParams.set(key, value); });
      try {
        const data = await readJSON(url, signal);
        if (signal.aborted) return;
        latest = data;
        // the rows are drawn again: the keyboard stays on the row it is on, by its position, and goes to the open row from
        // a row no longer listed, or from the filter or page button that asked for them, while it still has the focus
        const on = document.activeElement;
        if (reader.contains(on) && (on.matches('.reader-row') || on === from && on.matches('[data-kind], [data-page]'))) row = `[data-position="${on.dataset.position}"]`;
        // so is the open step's pane: the keyboard stays on the control it is on, by its key, or on the other of Previous
        // and Next once that one is disabled, and goes to the open row from a control the pane no longer has
        if (selectedHost.contains(on)) key = on.dataset.key || '';
        state.q = data.query; state.kind = data.kind;
        state.page = data.page; state.position = data.selected?.position ?? null;
        state.section = data.selected?.content?.key ?? null; state.chunk = data.selected?.content?.chunk ?? 0;
        state.step = null;
        const current = new URL(location.href);
        Object.entries(state).forEach(([key, value]) => {
          if (key === 'step') return;
          if (value !== null && value !== undefined && value !== '') current.searchParams.set(`c_${key}`, value);
          else current.searchParams.delete(`c_${key}`);
        });
        history.replaceState(null, '', current);
        reader.querySelectorAll('[data-kind]').forEach(node => node.setAttribute('aria-pressed', String(node.dataset.kind === data.kind)));
        if (data.view === 'calls') { renderCalls(data); return; }
        status.textContent = `${number(data.matches)} of ${number(data.total)} steps${data.query ? ` match “${data.query}”` : ''}. ${data.notice || 'Select a row to keep its message and tools together.'}`;
        reader.querySelectorAll('[data-kind]').forEach(node => node.setAttribute('aria-pressed', String(node.dataset.kind === data.kind)));
        indexHost.replaceChildren();
        data.rows.forEach(row => {
          const item = button('', () => change({position: row.position, section: null, chunk: 0}), false, 'reader-row');
          item.dataset.position = row.position;
          item.setAttribute('aria-current', String(row.position === data.selected?.position));
          const meta = el('span', 'reader-row-meta');
          meta.append(el('span', 'mono', `#${row.step_id}`), el('span', '', row.source_label || row.source || 'Unspecified'));
          if (row.tools) meta.append(el('span', '', `${row.tools} tool${row.tools === 1 ? '' : 's'}`));
          if (row.errors) meta.append(el('span', 'reader-error', `${row.errors} !`));
          item.append(meta, el('span', 'reader-row-preview', row.preview)); indexHost.append(item);
        });
        pages.querySelector('span').textContent = `${data.page} / ${data.pages}`;
        pages.querySelector('[data-page=previous]').disabled = data.page <= 1;
        pages.querySelector('[data-page=next]').disabled = data.page >= data.pages;
        selectedHost.replaceChildren();
        const chosen = data.selected;
        if (!chosen) { selectedHost.append(el('p', 'muted', data.notice || 'No steps match.')); return; }
        const header = el('div', 'reader-step-nav');
        const info = el('div'); info.append(el('h3', '', `Step ${chosen.step_id} · ${chosen.source_label || chosen.source || 'Unspecified source'}`));
        const facts = [`${chosen.match_number} of ${data.matches} matching steps`];
        if (chosen.timestamp) facts.push(nulliusWhen(chosen.timestamp));
        if (chosen.duration !== null) facts.push(`${chosen.duration.toFixed(2)}s until the next source step`);
        info.append(el('p', '', facts.join(' · ')));
        const actions = el('div', 'reader-step-actions');
        actions.append(keyed(button('Previous', () => change({position: chosen.previous, section: null, chunk: 0}), chosen.previous === null), 'previous'), keyed(button('Next', () => change({position: chosen.next, section: null, chunk: 0}), chosen.next === null), 'next'));
        header.append(info, actions); selectedHost.append(header);
        renderContent(selectedHost, chosen, (section, chunk) => change({section, chunk}));
      } catch (error) {
        if (error.name !== 'AbortError') {
          status.textContent = error.message; selectedHost.replaceChildren(el('p', 'muted', error.message), button('Retry', () => loadConversation()));
        }
      } finally {
        if (!signal.aborted) reader.removeAttribute('aria-busy');
        // the same row stays where it is on the page; the pane's control and the open row are brought into view
        let again = key && selectedHost.querySelector(`[data-key="${key}"]`);
        if (again?.disabled) again = again.parentElement.querySelector('button:enabled');
        const same = row && indexHost.querySelector(row);
        if (again) again.focus();
        else if (row || key !== null) (same || indexHost.querySelector('[aria-current=true]'))?.focus({preventScroll: !!same});
      }
    };
    search.addEventListener('submit', event => { event.preventDefault(); change({q: searchInput.value.trim(), position: null, page: 1, section: null, chunk: 0}); });
    reader.querySelector('[data-clear-search]').addEventListener('click', () => { searchInput.value = ''; change({q: '', position: null, page: 1, section: null, chunk: 0}); });
    reader.querySelectorAll('[data-kind]').forEach(node => node.addEventListener('click', () => change({kind: node.dataset.kind, position: null, page: 1, section: null, chunk: 0})));
    reader.querySelector('.reader-jump').addEventListener('submit', event => { event.preventDefault(); const value = event.currentTarget.querySelector('input').value.trim(); if (value) change({step: value, position: null, section: null, chunk: 0}); });
    pages.querySelectorAll('[data-page]').forEach(node => node.addEventListener('click', () => { if (latest) change({page: latest.page + (node.dataset.page === 'next' ? 1 : -1), position: null, section: null, chunk: 0}); }));
  }

  const tabs = Array.from(document.querySelectorAll('.trial-tabs [role=tab]'));
  function openTab(name, update = true) {
    if (!tabs.some(tab => tab.dataset.tab === name)) name = 'overview';
    tabs.forEach(tab => { const active = tab.dataset.tab === name; tab.setAttribute('aria-selected', String(active)); tab.tabIndex = active ? 0 : -1; });
    document.querySelectorAll('.trial-tab').forEach(panel => { panel.hidden = panel.id !== `trial-${name}`; });
    if (update) { const url = new URL(location.href); url.searchParams.set('tab', name); if (name !== 'trace') url.hash = ''; history.replaceState(null, '', url); }
    // another attempt opens on the same evidence tab
    document.querySelectorAll('a[data-keep-tab]').forEach(link => { const url = new URL(link.href, location.href); if (name === 'overview') url.searchParams.delete('tab'); else url.searchParams.set('tab', name); link.href = url; });
    if (name === 'conversation' && !conversationStarted) loadConversation();
  }
  tabs.forEach((tab, index) => {
    tab.addEventListener('click', () => openTab(tab.dataset.tab));
    tab.addEventListener('keydown', event => {
      let next;
      if (event.key === 'ArrowRight') next = (index + 1) % tabs.length;
      if (event.key === 'ArrowLeft') next = (index + tabs.length - 1) % tabs.length;
      if (event.key === 'Home') next = 0;
      if (event.key === 'End') next = tabs.length - 1;
      if (next !== undefined) { event.preventDefault(); tabs[next].focus(); openTab(tabs[next].dataset.tab); }
    });
  });
  // a link of the Artifacts tab to another tab of this page opens it in place
  document.getElementById('trial-artifacts')?.addEventListener('click', event => {
    const link = event.target.closest('a[data-open-tab]');
    if (!link || !tabs.some(tab => tab.dataset.tab === link.dataset.openTab)) return;
    event.preventDefault(); openTab(link.dataset.openTab); document.getElementById('tab-' + link.dataset.openTab)?.focus();
  });
  openTab(location.hash.startsWith('#span=') ? 'trace' : new URL(location.href).searchParams.get('tab') || 'overview', false);

  let spanController;
  window.NulliusEvidence = {
    selectSpan: async (host, id, section = null, chunk = 0) => {
      spanController?.abort(); spanController = new AbortController();
      const signal = spanController.signal;
      host.hidden = false; host.setAttribute('aria-busy', 'true'); host.replaceChildren(el('p', 'muted', 'Loading selected span…'));
      const url = new URL(host.dataset.endpoint, location.href);
      new URL(location.href).searchParams.forEach((value, key) => { if (['trace', 'hide', 'hide_span'].includes(key)) url.searchParams.append(key, value); });
      url.searchParams.set('span', id); if (section) url.searchParams.set('section', section); url.searchParams.set('chunk', chunk);
      const reload = (part, page) => window.NulliusEvidence.selectSpan(host, id, part, page);
      try {
        const data = await readJSON(url, signal); if (signal.aborted) return;
        host.replaceChildren();
        const badges = el('div', 'wf-badges');
        [data.kind, data.timing_quality, data.source, ...(data.merged ? ['merged'] : [])].filter(Boolean).forEach(text => badges.append(el('span', 'chip', text)));
        host.append(badges, el('div', 'wf-title mono', data.label));
        const facts = el('div', 'wf-facts');
        facts.append(el('span', '', `At ${(data.offset_ns / 1e9).toFixed(3)}s`), el('span', '', data.duration_ns === null ? 'Duration not recorded' : `Duration ${(data.duration_ns / 1e9).toFixed(3)}s`), el('span', 'mono', `Span id ${data.span_id}`));
        if (data.name !== data.label) facts.append(el('span', 'mono', `Instrumented as ${data.name}`));
        host.append(facts);
        const row = Array.from(document.querySelectorAll('.wf-row')).find(row => row.dataset.span === id);
        if (row) {
          const actions = el('div', 'wf-actions');
          const one = el('a', 'linkish', 'Leave this span out'); one.href = row.querySelector('.wf-hide').href;
          const label = el('a', 'linkish', 'Leave out every span with this label'); label.href = row.dataset.labelFilter;
          actions.append(one, label); host.append(actions);
        }
        renderContent(host, data, reload);
      } catch (error) { if (error.name !== 'AbortError') host.replaceChildren(el('p', 'muted', error.message), button('Retry', () => reload(section, chunk))); }
      finally { if (!signal.aborted) host.removeAttribute('aria-busy'); }
    }
  };
})();
