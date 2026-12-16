// The Model prices section: the price list's state, its Update, and the user's own prices.
// The server sends the state with the page and again after each change; this draws it.
(() => {
  const section = document.getElementById('prices');
  if (!section) return;
  const $ = sel => section.querySelector(sel);
  const csrf = section.dataset.csrf;
  const tell = (message, error = false) => window.nulliusNotify ? window.nulliusNotify(message, {error}) : null;
  const post = async (url, fields) => {
    try {
      const r = await nulliusFetch(url, {method: 'POST', headers: {'X-CSRF-Token': csrf}, body: new URLSearchParams(fields)});
      const j = await r.json();
      return j.ok ? j : {ok: false, error: j.error || 'HTTP ' + r.status};
    } catch (err) { return {ok: false, error: String(err)}; }
  };
  const rate = v => String(Number(v));
  const fields = [['input', 'Input'], ['output', 'Output'], ['cached', 'Cached input'],
    ['cache_write', 'Cache write'], ['cache_write_1h', 'Cache write · 1 hour']];
  const form = $('[data-own-add]');
  let tierId = 0;
  const addTier = (tier = {}) => {
    const group = document.createElement('fieldset'); group.className = 'st-card';
    group.dataset.priceTier = '';
    const legend = document.createElement('legend'); legend.textContent = 'Prompt-size tier'; group.append(legend);
    for (const [key, label] of [['tokens', 'Above prompt tokens'], ...fields]) {
      const row = document.createElement('div'); row.className = 'st-row';
      const name = document.createElement('label'); name.className = 'st-row-label'; name.textContent = label;
      const value = document.createElement('div'); value.className = 'st-row-value';
      const input = document.createElement('input'); input.className = 'st-input'; input.type = 'number';
      input.id = 'price-tier-' + (++tierId); name.htmlFor = input.id; input.dataset.rate = key;
      input.min = key === 'tokens' ? '1' : '0'; input.step = key === 'tokens' ? '1' : 'any';
      input.required = ['tokens', 'input', 'output'].includes(key);
      input.value = tier[key] ?? '';
      value.append(input); row.append(name, value); group.append(row);
    }
    const remove = document.createElement('button'); remove.type = 'button'; remove.className = 'btn sm ghost danger';
    remove.textContent = 'Remove tier'; remove.addEventListener('click', () => group.remove()); group.append(remove);
    $('[data-price-tiers]').append(group);
  };
  if (form) $('[data-tier-add]').addEventListener('click', () => addTier());

  const show = state => {
    $('[data-prices-state]').textContent = state.n
      ? `${state.n.toLocaleString('en-US').replace(/,/g, '\u202f')} models · ${state.on}` : 'No price list yet';
    const own = Object.entries(state.own || {}).sort(([a], [b]) => a.localeCompare(b));
    $('[data-own-rows]').replaceChildren(...own.map(([model, r]) => {
      const row = document.createElement('div'); row.className = 'st-row';
      const name = document.createElement('span'); name.className = 'st-row-label mono'; name.textContent = model;
      const value = document.createElement('span'); value.className = 'st-row-value st-value';
      value.append(`input ${rate(r.input)} · output ${rate(r.output)}` + (r.cached === undefined ? '' : ` · cached ${rate(r.cached)}`));
      for (const [key, label] of [['cache_write', 'cache write'], ['cache_write_1h', 'cache write 1h']]) {
        if (r[key] !== undefined) value.append(` · ${label} ${rate(r[key])}`);
      }
      for (const tier of r.above || []) {
        const line = document.createElement('span');
        line.textContent = ' · over ' + tier.tokens + ' tokens: ' + fields
          .filter(([key]) => tier[key] !== undefined).map(([key, label]) => label + ' ' + rate(tier[key])).join(' · ');
        value.append(line);
      }
      if (csrf) {
        const edit = document.createElement('button'); edit.type = 'button'; edit.className = 'btn sm ghost';
        edit.textContent = 'Edit'; edit.setAttribute('aria-label', 'Edit the price of ' + model);
        edit.addEventListener('click', () => {
          form.elements.model.value = model;
          for (const [key] of fields) form.elements[key].value = r[key] ?? '';
          $('[data-price-tiers]').replaceChildren();
          let previous = r;
          for (const tier of [...(r.above || [])].sort((a, b) => a.tokens - b.tokens)) {
            // Required input/output fields show inherited values; optional fields keep their inheritance.
            addTier({...tier, input: tier.input ?? previous.input, output: tier.output ?? previous.output});
            previous = {...previous, ...tier};
          }
          form.elements.model.focus();
        });
        value.append(' ', edit);
        const button = document.createElement('button'); button.type = 'button'; button.className = 'btn sm ghost'; button.textContent = 'Remove';
        button.setAttribute('aria-label', `Remove the price of ${model}`);
        button.addEventListener('click', async () => {
          button.disabled = true;
          const got = await post(section.dataset.remove, {model});
          if (got.ok) show(got); else { button.disabled = false; tell(got.error, true); }
        });
        value.append(' ', button);
      }
      row.append(name, value);
      return row;
    }));
    $('[data-own-none]').hidden = own.length > 0;
    // a row of the user's that cannot price is kept in their file and said, never dropped
    $('[data-own-problems]').replaceChildren(...(state.problems || []).map(line => {
      const p = document.createElement('p'); p.className = 'st-note st-warn'; p.textContent = line;
      return p;
    }));
  };

  const update = $('[data-prices-update]');
  if (update) update.addEventListener('click', async () => {
    const label = update.querySelector('span');
    update.disabled = true; update.classList.add('busy'); label.textContent = 'Updating…';
    const got = await post(section.dataset.update, {});
    update.disabled = false; update.classList.remove('busy'); label.textContent = 'Update';
    tell(got.ok ? `${got.n.toLocaleString('en-US').replace(/,/g, '\u202f')} models priced` : got.error, !got.ok);
    if (got.ok) show(got);
  });

  if (form) form.addEventListener('submit', async e => {
    e.preventDefault();
    const f = new FormData(form), button = form.querySelector('[type=submit]');
    button.disabled = true;
    const payload = new URLSearchParams(f);
    payload.set('above_present', '1');
    for (const tier of form.querySelectorAll('[data-price-tier]')) {
      const get = key => tier.querySelector('[data-rate="' + key + '"]').value;
      payload.append('above', get('tokens') + '=' + fields.map(([key]) => get(key)).join(','));
    }
    const got = await post(section.dataset.set, payload);
    button.disabled = false;
    if (got.ok) { form.reset(); $('[data-price-tiers]').replaceChildren(); show(got); } else tell(got.error, true);
  });

  try { show(JSON.parse(section.dataset.state)); } catch (err) { show({n: 0, own: {}}); }
})();
