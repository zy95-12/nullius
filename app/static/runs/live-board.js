/* The live board: the job page's Live view, drawn from the /job/<id>/live snapshot.
 *
 * Two halves, deliberately separable. `render(snapshot, opts)` is a pure
 * function from the snapshot to HTML strings — no DOM, no fetch — so the route
 * suite can execute it under Node against the hand-made fixtures and assert on
 * what a user would read. `mount(document)` is the only part that touches the
 * page: it polls every second while the job runs, keeps the reader's filter,
 * selected trial and tab, and stops when the feed records the end.
 *
 * One board, top to bottom: a header line, one stats strip, the outcome bar
 * with its filter chips (and, for more than one agent, the lanes and a winner
 * per task), every trial as a tile, one table with a row per trial in flight, then, while a job started on some of its plan
 * runs, each of its trials not yet begun (Queued) and, below them, each that ended,
 * and a drawer for one trial, where its phases are drawn on its own clock.
 *
 * Rules the fold already enforces are respected here rather than re-derived:
 * cost, tokens per second and every counter are shown only once reported,
 * never as 0; a column appears only when some trial reported it, and a single
 * missing cell reads "–".
 * The solve rates are the feed's outcomes so far, and say so: Results reads
 * the job's own files.
 */
(function (root, factory) {
  if (typeof module === 'object' && module.exports) module.exports = factory();
  else root.NulliusLiveBoard = factory();
}(typeof self !== 'undefined' ? self : this, function () {
  'use strict';
  const esc = s => String(s == null ? '' : s).replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  const NONE = '–';   // no value, as pages print it (NO_VALUE)
  const PHASES = ['env_setup', 'agent_setup', 'agent_run', 'verify'];
  const PHASE_LABEL = {env_setup: 'env setup', agent_setup: 'preparation', agent_run: 'execution', verify: 'verify'};
  const OUTCOMES = ['resolved', 'unresolved', 'scored', 'agent_error', 'infra_error', 'budget', 'cancelled'];
  const OUTCOME_LABEL = {resolved: 'Resolved', unresolved: 'Failed verification', scored: 'Scored', agent_error: 'Execution error', infra_error: 'Infra error', cancelled: 'Run stopped', timeout: 'Execution error', budget: 'Spending cap'};
  // A scored trial the snapshot gives a band is drawn by it (scored-full, scored-partial, scored-zero); any other trial by its outcome.
  const BANDS = ['full', 'partial', 'zero'];
  const BAND_LABEL = {full: 'Full score', partial: 'Partial score', zero: 'Zero score'};
  const KINDS = OUTCOMES.flatMap(k => k === 'scored' ? BANDS.map(b => 'scored-' + b).concat(k) : [k]);
  // Results groups a timeout under Execution error: one chip, one filter
  const kindOf = t => t.outcome === 'scored' && BANDS.includes(t.band) ? 'scored-' + t.band : t.outcome === 'timeout' ? 'agent_error' : t.outcome;
  const kindClass = k => k.startsWith('scored-') ? 'lbo-scored sb-' + k.slice(7) : 'lbo-' + k;
  const kindLabel = k => k && k.startsWith('scored-') ? BAND_LABEL[k.slice(7)] : OUTCOME_LABEL[k];
  // two decimals, and more for a score between 0 and 1 that two would print as 0.00 or 1.00 (0.996)
  const scoreText = v => {
    const x = Number(v);
    for (let d = 2; d <= 100; d += 1) {
      const text = x.toFixed(d);
      if (!(x > 0 && x < 1) || (Number(text) > 0 && Number(text) < 1)) return text;
    }
    return String(x); // Beyond toFixed's precision limit, keep the round-trip value in scientific notation.
  };
  const STATE_LABEL = {preparing: 'Preparing', starting: 'Starting', running: 'Running', finished: 'Finished', unknown: 'Waiting for the feed'};
  const FLIGHT_SHOWN = 12;      // past this many in flight, the nearest their limit come first and the rest wait behind a button
  const MANY_TILES = 60;        // past this many trials, the tiles are drawn smaller

  // A duration as pages and commands print it (parse.took): "49s", "5m 11s", "1h 02m".
  function clock(sec) {
    if (sec == null || !isFinite(sec)) return NONE;
    const t = Math.max(0, Math.round(sec)), m = Math.floor((t + 30) / 60), two = n => String(n).padStart(2, '0');
    return t < 60 ? `${t}s` : t < 3600 ? `${Math.floor(t / 60)}m ${two(t % 60)}s` : `${Math.floor(m / 60)}h ${two(m % 60)}m`;
  }
  function count(n) {
    if (n == null) return NONE;
    if (n >= 1e6) return (n / 1e6).toFixed(2) + 'M';
    if (n >= 1e3) return (n / 1e3).toFixed(1) + 'k';
    return String(n);
  }
  const hms = iso => iso ? String(iso).slice(11, 19) : NONE;
  const secs = iso => Date.parse(iso) / 1000;
  let NOUN = '';                // what the benchmark calls one item ("task", "question"), for a name that is a bare number
  const shortTask = t => { const n = String(t.task || t.trial || '').replace(/^.*?__/, ''); return NOUN && /^\d+$/.test(n) ? NOUN[0].toUpperCase() + NOUN.slice(1) + ' ' + n : n; };
  const redacted = s => esc(s).replace(/\[REDACTED\]/g, '<span class="lb-red">[REDACTED]</span>');
  function tokensOf(t) {
    if (t.n_input_tokens == null && t.n_output_tokens == null) return null;
    return (t.n_input_tokens || 0) + (t.n_output_tokens || 0);
  }
  const pressure = t => (t.timeout_sec && t.elapsed_sec != null ? t.elapsed_sec / t.timeout_sec : 0);
  // A planned trial outside the run of the plan now under way (the snapshot's `this_run`): not run, not queued.
  const outside = (s, t) => Array.isArray(s.this_run) && t.state === 'queued' && !s.this_run.includes(t.trial);
  // the steps of the limit where the benchmark counts them (a bar while the trial runs), else the bare count
  function stepsCell(t, bar) {
    if (t.step == null) return '<td class="num lb-stepcell na">' + NONE + '</td>';
    if (!(t.step_limit > 0)) return `<td class="num lb-stepcell">${esc(t.step)}</td>`;
    const text = `<b>${esc(t.step)}</b> of ${esc(t.step_limit)}`;
    return bar ? `<td class="num lb-stepcell"><span class="lb-limit lb-steps"><span class="lb-bar"><i style="width:${(100 * Math.min(1, t.step / t.step_limit)).toFixed(1)}%"></i></span><span>${text}</span></span></td>`
      : `<td class="num lb-stepcell">${text}</td>`;
  }
  const callsCell = t => `<td class="num">${t.calls == null ? NONE : esc(t.calls)}${t.calls_limit ? ' of ' + esc(t.calls_limit) : ''}${t.failed_requests ? `<br><span class="muted" title="${esc(t.request_error || '')}">${esc(t.failed_requests)} failed requests</span>` : ''}</td>`;
  const ofLimit = t => `<b>${clock(t.elapsed_sec)}</b>${t.timeout_sec ? ' of ' + clock(t.timeout_sec) : ''}`;
  function stateOf(s) {
    const C = s.counts || {};
    // Infer an omitted state from running and the counts.
    return s.state || (!s.running ? 'finished' : (C.running === 0 && C.completed === 0 && C.total > 0) ? 'starting' : 'running');
  }
  function outcomeCounts(trials) {
    const oc = {}; KINDS.forEach(k => { oc[k] = 0; });
    // by outcome, and a scored trial with a band by its band too: `scored` stays every scored trial
    trials.forEach(t => {
      if (t.state !== 'done' || !t.outcome) return;
      oc[t.outcome] = (oc[t.outcome] || 0) + 1;
      if (kindOf(t) !== t.outcome) oc[kindOf(t)] += 1;
    });
    return oc;
  }
  // a kind's count: Scored beside the bands counts the scored trials that have none
  const kindCount = (oc, k) => k === 'scored' ? oc.scored - BANDS.reduce((n, b) => n + oc['scored-' + b], 0) : oc[k];
  function trialHref(t, opts) {
    if (!(opts && opts.trialBase)) return '';
    const [path, query] = opts.trialBase.split('?');                    // the job's link may carry ?workspace=
    return `${path.replace(/\/job\//, '/trial/')}/${encodeURIComponent(t.trial)}${query ? '?' + query : ''}`;
  }

  function renderHead(s, state) {
    const start = s.started_at || s.launched_at;
    const when = start ? `${s.started_at ? 'started' : 'launched'} ${hms(start)}` : '';
    const elapsed = s.elapsed_sec != null ? `${clock(s.elapsed_sec)} ${state === 'finished' ? 'in all' : 'elapsed'}` : '';
    return [when, elapsed].filter(Boolean).join(', ');
  }
  function renderMeta(s) {
    const T = s.totals || {}, agents = s.agents || [];
    const bits = [];
    if (agents.length) bits.push(`<span>${agents.length > 1 ? 'agents' : 'agent'} <b>${esc(agents.join(', '))}</b></span>`);
    if (s.n_concurrent) bits.push(`<span><b>${esc(s.n_concurrent)}</b> at a time</span>`);
    const tok = tokensOf(T);
    if (tok != null) {
      const parts = [T.n_cache_tokens != null ? `${count(T.n_cache_tokens)} cached` : '', T.n_output_tokens != null ? `${count(T.n_output_tokens)} out` : ''].filter(Boolean);
      bits.push(`<span><b>${count(tok)}</b> tokens${parts.length ? ' (' + parts.join(', ') + ')' : ''}</span>`);
    }
    // not measured or not reported: absent, never 0
    if (s.tokens_per_sec != null) bits.push(`<span><b>${count(Math.round(s.tokens_per_sec))}</b> tokens / s, last 30 s</span>`);
    // as the job page says a cost: to the cent, and under a cent to four decimals ($0.00 beside a cap of $0.004 says nothing)
    if (T.cost_usd != null) bits.push(`<span><b>$${Number(T.cost_usd).toFixed(Number(T.cost_usd) < 0.01 ? 4 : 2)}</b> spent</span>`);
    // a run's spending cap (job.start's budget), said on its own: it counts the judge's and the simulated user's calls
    // too, which the agents' cost beside it does not. As it was given (ledger.usd): cents, and the digits past them it
    // has, to four decimals or to its third figure where that is finer (0.395, 0.00015)
    const capped = v => { v = Number(v); const places = Math.min(12, Math.max(4, 2 - Math.floor(Math.log10(Math.abs(v)))));
      const [whole, part = ''] = v.toFixed(places).replace(/0+$/, '').split('.'); return whole + '.' + part.padEnd(2, '0'); };
    if (s.budget && Number(s.budget.max_usd) > 0) bits.push(`<span>spending cap <b>$${capped(s.budget.max_usd)}</b></span>`);
    if (s.wall_sec) bits.push(`<span>wall <b>${clock(s.wall_sec)}</b> per trial</span>`);
    return bits.join('');
  }
  function stat(k, v, cls, na) {
    return `<div class="lb-stat${cls ? ' ' + cls : ''}"><span class="k">${k}</span><span class="v${na ? ' na' : ''}">${v}</span></div>`;
  }
  const pct = x => `${Math.round(100 * x)}<small>%</small>`;
  function renderStats(s, state, oc) {
    const C = s.counts || {};
    const later = (s.trials || []).filter(t => outside(s, t)).length;
    // while such a run goes on, its trials not begun, as its table lists them: a task run again counts as done and as running
    const queued = Array.isArray(s.this_run) ? (s.trials || []).filter(t => t.state === 'queued' && s.this_run.includes(t.trial)).length
      : C.total != null ? Math.max(0, C.total - C.completed - C.running - later) : null;
    const rate = s.elapsed_sec > 60 && C.completed ? C.completed / (s.elapsed_sec / 60) : null;
    const ran = C.completed - (oc.infra_error || 0) - (oc.budget || 0);
    const when = state === 'finished' ? 'on the feed' : 'so far';   // the feed's outcomes, not the classifier's: Results has those
    // A benchmark that gives a score and no pass or fail has no solve rate: the mean score, over every part scored, stands there.
    const scored = (s.trials || []).filter(t => t.state === 'done' && t.outcome === 'scored' && t.score != null);
    const weight = scored.reduce((n, t) => n + (t.parts || 1), 0);
    const banded = BANDS.some(b => oc['scored-' + b]);
    const rates = scored.length && !oc.resolved && !oc.unresolved
      ? stat(`Mean score <small>${when}</small>`, (scored.reduce((x, t) => x + t.score * (t.parts || 1), 0) / weight).toFixed(2), 'rate')
        + (banded ? stat(`Full score <small>${when}</small>`, `${oc['scored-full']}<small>/${oc.scored}</small>`, 'rate') : '')
      : stat(`Raw solve rate <small>${when}</small>`, C.completed ? pct(oc.resolved / C.completed) : NONE, 'rate', !C.completed)
        + stat(`Adjusted <small>${when}</small>`, ran > 0 ? pct(oc.resolved / ran) : NONE, 'rate', !(ran > 0));
    return stat('Done', `${C.completed}<small>/${C.total == null ? '?' : C.total}</small>`)
      + stat('Running', String(C.running))
      + (C.not_run ? stat('Not run', String(C.not_run)) : stat('Queued', queued == null ? NONE : String(queued), '', queued == null)
        + (later ? stat('Not run', String(later)) : ''))
      + stat('Rate', rate ? `${rate.toFixed(1)}<small>/min</small>` : NONE, '', !rate)
      + rates;
  }
  function renderMix(s, oc, filter) {
    const total = (s.counts && s.counts.total) || (s.trials || []).length || 1;
    const graded = oc.scored && !oc.resolved && !oc.unresolved;       // scores alone: no empty Resolved and Unresolved beside them
    const shown = KINDS.filter(k => kindCount(oc, k) || (!graded && (k === 'resolved' || k === 'unresolved')));
    const bar = shown.map(k => `<span class="${kindClass(k)}" style="flex:0 0 ${(100 * kindCount(oc, k) / total).toFixed(2)}%${filter && filter !== k ? ';opacity:.3' : ''}"></span>`).join('');
    const chips = shown.map(k => `<li><button type="button" class="${kindClass(k)}" data-filter="${k}" aria-pressed="${filter === k}"${kindCount(oc, k) ? '' : ' disabled'}><i></i>${kindLabel(k)} <b>${kindCount(oc, k)}</b></button></li>`).join('')
      + (filter ? '<li><button type="button" class="lb-clear" data-filter="">Show all</button></li>' : '');
    return {bar, chips};
  }
  // Several agents in one job: the fold groups the trials into one lane per
  // agent and names a winner per task; the board only lays them out.
  function renderLanes(lanes, contested) {
    if (!lanes || lanes.length < 2) return '';
    return lanes.map(l => {
      const C = l.counts, T = l.totals || {};
      const facts = [`<b>${C.completed} / ${C.total}</b> completed`,
        C.running ? `<b>${C.running}</b> running` : '',
        `<b>${l.mean_reward == null ? NONE : l.mean_reward.toFixed(2)}</b> mean reward`,
        T.cost_usd != null ? `<b>$${T.cost_usd.toFixed(2)}</b> spent` : '',
        contested ? `<b>${l.wins}</b> won` : ''].filter(Boolean).join(' · ');
      return `<span class="lb-lane" data-lane="${esc(l.agent == null ? '' : l.agent)}"><span class="agent">${esc(l.agent == null ? 'unnamed agent' : l.agent)}</span> ${facts}</span>`;
    }).join('');
  }
  function renderWinners(winners) {
    if (!winners || !winners.length) return '';
    const agents = [];
    winners.forEach(w => w.agents.forEach(a => { if (!agents.includes(a)) agents.push(a); }));
    const rows = winners.map(w => {
      const cells = agents.map(a => {
        if (!(a in w.rewards)) return '<td class="na">did not run</td>';
        const r = w.rewards[a];
        return `<td class="num">${r == null ? '<span class="na">' + NONE + '</span>' : esc(Number(r).toFixed(2))}</td>`;
      }).join('');
      const verdict = w.winner != null ? `<b class="lb-win">${esc(w.winner)}</b>` : (w.decided ? '<span class="na">tie</span>' : '<span class="lb-open">undecided</span>');
      return `<tr data-task="${esc(w.task)}"><td class="task" title="${esc(w.task)}">${esc(w.task)}</td>${cells}<td>${verdict}</td></tr>`;
    }).join('');
    return `<div class="lb-winners" data-winners="${winners.length}"><table><thead><tr><th>Winner per task</th>${agents.map(a => `<th class="num">${esc(a)}</th>`).join('')}<th>winner</th></tr></thead><tbody>${rows}</tbody></table>
      <p class="lb-note">Each agent's best reward on the task so far; a winner is named once every trial of the task ended and one best is strictly higher. A tie names nobody.</p></div>`;
  }
  function renderTiles(trials, opts, agents, ended, s) {
    return trials.map(t => {
      const st = t.state === 'done' ? 'done' : t.state === 'running' ? 'running' : 'queued';
      const k = kindOf(t) || 'cancelled', part = k === 'scored-partial';
      const cls = st === 'done' ? ` ${esc(kindClass(k))}` : st === 'running' ? ` lbp-${esc(t.phase)}` : '';
      // a partial score's tile is cut at its score
      const w = st === 'running' && t.timeout_sec ? ` style="--p:${Math.min(1, pressure(t)).toFixed(3)}"` : st === 'done' && part ? ` style="--fill:${Math.round(100 * t.score)}%"` : '';
      const dim = opts.filter && kindOf(t) !== opts.filter ? ' dim' : '';
      const said = k.startsWith('scored-') ? kindLabel(k) + (part ? ' ' + scoreText(t.score) : '') : OUTCOME_LABEL[t.outcome] || 'ended';
      const label = `${shortTask(t)}${agents.length > 1 ? ' · ' + (t.agent || '') : ''}: ${st === 'done' ? said : st === 'running' ? PHASE_LABEL[t.phase] || t.phase : ended || outside(s, t) ? 'not run' : 'queued'}`;
      return `<button type="button" class="lb-tile ${st}${cls}${dim}" data-trial="${esc(t.trial)}"${w} aria-current="${opts.selected === t.trial}" aria-label="${esc(label)}" title="${esc(label)}"><i></i></button>`;
    }).join('');
  }
  function renderFlight(s, state, opts, oc, agents) {
    const trials = s.trials || [], C = s.counts || {};
    const running = trials.filter(t => t.state === 'running');
    if (state === 'preparing' || (state === 'starting' && !running.length)) {
      const st = s.preparing ? s.preparing.stage : null;
      const head = state === 'preparing'
        ? `Preparing${st ? ' <b>' + esc(st) + '</b>' : ''}${s.preparing ? ' for ' + clock(s.preparing.elapsed_sec) : ''}. Nothing is scheduled yet.`
        : `Starting: ${C.total == null ? 'trials' : C.total + ' trial' + (C.total === 1 ? '' : 's')} queued, none has entered a phase yet.`;
      return `<p class="lb-quiet">${head}</p>`;
    }
    if (state === 'finished') {
      const how = s.ended_by ? s.ended_by : 'finished';
      return `<div class="lb-settle"><div><p><b>${esc(how[0].toUpperCase() + how.slice(1))} at ${hms(s.finished_at)}</b>${s.elapsed_sec != null ? ' after ' + clock(s.elapsed_sec) : ''}. The feed saw ${C.completed} of ${C.total == null ? '?' : C.total} trials end, ${oc.scored && !oc.resolved && !oc.unresolved ? oc.scored + ' scored' : oc.resolved + ' resolved'}.</p>
        <small>The feed's outcomes are provisional. Results reads the job's own files and the judge, and it is where the score lives.</small></div>
        <a class="btn sm" href="${esc(opts.results)}" data-open-results>Open Results</a></div>`;
    }
    const ended = (t) => ((s.timeline || {})[t.trial] || {}).ended || '';
    const done = trials.filter(t => t.state === 'done').sort((a, b) => ended(a).localeCompare(ended(b)));
    // the tasks of the run under way that have not begun: a row each, under the running ones
    const queued = Array.isArray(s.this_run) ? trials.filter(t => t.state === 'queued' && s.this_run.includes(t.trial)) : [];
    if (!running.length && !done.length && !queued.length) return '<p class="lb-quiet">Nothing is running at this poll.</p>';
    const busy = running.length > FLIGHT_SHOWN, many = done.length > FLIGHT_SHOWN, waits = queued.length > FLIGHT_SHOWN;
    const order = busy ? running.slice().sort((a, b) => pressure(b) - pressure(a)) : running;
    const rows = opts.showAll ? order : order.slice(0, FLIGHT_SHOWN);
    const doneRows = opts.showAll ? done : done.slice(-FLIGHT_SHOWN);
    const queuedRows = opts.showAll ? queued : queued.slice(0, FLIGHT_SHOWN);
    // a column appears once some trial reported it; a single missing cell is "–"
    const has = {steps: trials.some(t => t.step != null), calls: trials.some(t => t.calls != null || t.failed_requests != null), tokens: trials.some(t => tokensOf(t) != null), line: trials.some(t => t.activity || t.last_line),
      score: trials.some(t => t.score != null)};
    const scoreCell = t => t.state === 'done' && t.outcome === 'scored' && t.score != null ? `<td class="num">${scoreText(t.score)}</td>` : '<td class="num na">' + NONE + '</td>';
    const body = rows.map(t => {
      const k = PHASES.indexOf(t.phase), p = pressure(t), tok = tokensOf(t), line = t.activity || t.last_line;
      const dim = opts.filter && kindOf(t) !== opts.filter ? ' dim' : '';
      return `<tr class="lb-row lbp-${esc(t.phase)}${dim}" data-trial="${esc(t.trial)}" tabindex="0" aria-current="${opts.selected === t.trial}">
        <td><span class="task" title="${esc(t.task || t.trial)}">${esc(shortTask(t))}</span>${agents.length > 1 ? `<small>${esc(t.agent || '')}</small>` : ''}${t.attempt > 1 ? `<small class="lb-retry" title="Tried again after: ${esc((t.retried || []).join(', '))}">retried ${t.attempt === 2 ? 'once' : (t.attempt - 1) + ' times'}, after ${esc((t.retried || []).slice(-1)[0] || 'an error').replace('_', ' ')}</small>` : ''}</td>
        <td><span class="lb-phase"><span class="lb-ticks">${PHASES.map((_, j) => `<s class="${j < k ? 'done' : j === k ? 'now' : ''}"></s>`).join('')}</span>${esc(PHASE_LABEL[t.phase] || t.phase || NONE)}</span></td>
        ${has.score ? scoreCell(t) : ''}<td><span class="lb-limit"><span class="lb-bar${p > .6 ? ' near' : ''}"><i style="width:${(100 * Math.min(1, p)).toFixed(1)}%"></i></span><span>${ofLimit(t)}</span></span></td>
        ${has.steps ? stepsCell(t, true) : ''}${has.calls ? callsCell(t) : ''}
        ${has.tokens ? `<td class="num${tok == null ? ' na' : ''}">${count(tok)}</td>` : ''}
        ${has.line ? `<td><span class="lb-line${line ? '' : ' na'}" title="${esc(line || '')}">${line ? redacted(line) : NONE}</span></td>` : ''}<td class="lb-go"></td></tr>`;
    }).join('') + queuedRows.map(t => {
      // a trial never begun may have no task named yet: its name less the runner's tag (__u0042, __u0042r2)
      const dim = opts.filter ? ' dim' : '', none = '<td class="num na">' + NONE + '</td>', named = t.task ? t : {trial: String(t.trial).replace(/__u\d{4,}(?:r\d+)?$/, '')};
      return `<tr class="lb-row lb-queued${dim}" data-trial="${esc(t.trial)}" tabindex="0" aria-current="${opts.selected === t.trial}">
        <td><span class="task" title="${esc(t.task || t.trial)}">${esc(shortTask(named))}</span>${agents.length > 1 ? `<small>${esc(t.agent || '')}</small>` : ''}</td>
        <td><span class="lb-phase">Queued</span></td>${has.score ? none : ''}<td class="na">${NONE}</td>
        ${has.steps ? '<td class="num lb-stepcell na">' + NONE + '</td>' : ''}${has.calls ? none : ''}${has.tokens ? none : ''}${has.line ? '<td class="na">' + NONE + '</td>' : ''}<td class="lb-go"></td></tr>`;
    }).join('') + doneRows.map(t => {
      // an ended trial: its outcome, its time in all, its tokens, and its page
      const tok = tokensOf(t), line = t.activity || t.last_line, href = trialHref(t, opts);
      const dim = opts.filter && kindOf(t) !== opts.filter ? ' dim' : '';
      return `<tr class="lb-row lb-ended${dim}" data-trial="${esc(t.trial)}" tabindex="0" aria-current="${opts.selected === t.trial}">
        <td><span class="task" title="${esc(t.task || t.trial)}">${esc(shortTask(t))}</span>${agents.length > 1 ? `<small>${esc(t.agent || '')}</small>` : ''}</td>
        <td><span class="lb-outcome ${esc(kindClass(kindOf(t) || 'cancelled'))}"><i></i>${esc(OUTCOME_LABEL[t.outcome] || 'Ended')}</span></td>
        ${has.score ? scoreCell(t) : ''}<td><span class="lb-took">${t.total_sec != null ? `<b>${clock(t.total_sec)}</b> in all` : NONE}</span></td>
        ${has.steps ? stepsCell(t, false) : ''}${has.calls ? callsCell(t) : ''}
        ${has.tokens ? `<td class="num${tok == null ? ' na' : ''}">${count(tok)}</td>` : ''}
        ${has.line ? `<td><span class="lb-line${line ? '' : ' na'}" title="${esc(line || '')}">${line ? redacted(line) : NONE}</span></td>` : ''}<td class="lb-go">${href ? `<a class="lb-open-row" href="${esc(href)}">Open <svg class="ic" aria-hidden="true"><use href="#i-chevron-right"/></svg></a>` : ''}</td></tr>`;
    }).join('');
    const said = [busy ? (opts.showAll ? `All ${running.length} in flight` : `${rows.length} of ${running.length} in flight`) + ', nearest their limit first' : '',
      waits ? (opts.showAll ? `all ${queued.length} queued` : `the first ${queuedRows.length} of ${queued.length} queued`) : '',
      many ? (opts.showAll ? `all ${done.length} ended` : `the last ${doneRows.length} of ${done.length} ended`) : ''].filter(Boolean).join(' · ');
    const more = busy || many || waits ? `<div class="lb-more"><span>${said}</span><button type="button" class="btn sm ghost" data-show-all>${opts.showAll ? 'Show fewer' : 'Show all'}</button></div>` : '';
    return `<div class="lb-scroll"><table class="lb-table"><thead><tr><th>${busy ? 'Trial, the running nearest their limit first' : 'Trial'}</th><th>Phase, or how it ended</th>${has.score ? '<th class="num">Score</th>' : ''}<th>Time in phase, of its limit</th>${has.steps ? '<th>Steps</th>' : ''}${has.calls ? '<th class="num">Model calls</th>' : ''}${has.tokens ? '<th class="num">Tokens</th>' : ''}${has.line ? '<th>Last line, redacted</th>' : ''}<th class="lb-go" aria-label="Trial page"></th></tr></thead><tbody>${body}</tbody></table></div>${more}`;
  }
  // One trial: its phases on its own clock, from the feed's own phase events
  // (the route carries them as `timeline`), the time left in the phase it is in,
  // the counters it reported, and its latest events.
  function renderDrawer(s, t, opts) {
    const now = secs(s.now);
    const tl = (s.timeline || {})[t.trial] || {starts: {}, ended: null};
    const starts = tl.starts || {}, keys = PHASES.filter(p => starts[p]);
    const t0 = keys.length ? secs(starts[keys[0]]) : null;
    const end = tl.ended ? secs(tl.ended) : now;
    const cur = t.state === 'running' ? t.phase : null;
    const limEnd = cur && t.timeout_sec && starts[cur] ? secs(starts[cur]) + t.timeout_sec : null;
    const span = t0 == null ? 1 : (Math.max(end, limEnd || 0) - t0) || 1;
    const X = v => Math.max(0, Math.min(100, 100 * (v - t0) / span));
    let segs = '';
    keys.forEach((p, k) => {
      const a = secs(starts[p]), b = k + 1 < keys.length ? secs(starts[keys[k + 1]]) : end;
      const isNow = p === cur && k === keys.length - 1;
      segs += `<span class="lb-seg lbp-${p}${isNow ? ' now' : ''}${isNow && pressure(t) > .6 ? ' near' : ''}" style="left:${X(a).toFixed(2)}%;width:${Math.max(.6, X(b) - X(a)).toFixed(2)}%"></span>`;
    });
    if (limEnd) segs += `<span class="lb-left lbp-${cur}" style="left:${X(now).toFixed(2)}%;width:${Math.max(0, X(limEnd) - X(now)).toFixed(2)}%" title="time left in ${esc(PHASE_LABEL[cur])}"></span>`;
    if (tl.ended && t.outcome) segs += `<span class="lb-cap ${esc(kindClass(kindOf(t)))}" style="left:${X(end).toFixed(2)}%"></span>`;
    const dur = p => {
      if (t.durations && t.durations[p] != null) return t.durations[p];
      const k = keys.indexOf(p); if (k < 0) return null;
      return (k + 1 < keys.length ? secs(starts[keys[k + 1]]) : end) - secs(starts[p]);
    };
    const phases = PHASES.map(p => { const d = dur(p); return `<span class="lbp-${p}${d == null ? ' later' : ''}"><i></i>${PHASE_LABEL[p]}<b>${d == null ? NONE : clock(d)}${p === cur ? ' so far' : ''}</b></span>`; }).join('');
    const facts = [['Steps', t.step, v => esc(v) + (t.step_limit > 0 ? ' of ' + esc(t.step_limit) : '')],
      ['Failed requests', t.failed_requests, count], ['Last request error', t.request_error, esc],
      ['Model calls', t.calls, v => esc(v) + (t.calls_limit ? ' of ' + esc(t.calls_limit) : '')], ['Input', t.n_input_tokens, count], ['Cached', t.n_cache_tokens, count], ['Output', t.n_output_tokens, count],
      ['Cost', t.cost_usd, v => '$' + Number(v).toFixed(2)], ['Reward', t.reward, v => Number(v).toFixed(2)], ['Score', t.score, scoreText]].filter(f => f[1] != null);
    const events = (s.tail || []).filter(e => e.trial === t.trial).slice(-6);
    const state = t.state === 'done' ? `${kindLabel(kindOf(t)) || 'Ended'}${t.total_sec != null ? ', ' + clock(t.total_sec) + ' in all' : ''}`
      : t.state === 'running' ? `${PHASE_LABEL[t.phase] || t.phase}, ${clock(t.elapsed_sec)}${t.timeout_sec ? ' of ' + clock(t.timeout_sec) : ''}`
      : stateOf(s) === 'finished' || outside(s, t) ? 'Not run' : `Queued${t.position != null ? ', position ' + (t.position + 1) : ''}`;
    const href = trialHref(t, opts);
    return `<header><h3>${esc(shortTask(t))}<small>${esc(state)}${t.agent ? ' · ' + esc(t.agent) : ''}</small></h3><button class="lb-x" type="button" data-close aria-label="Close trial detail"><svg class="ic" aria-hidden="true"><use href="#i-x"/></svg></button></header>
      <div class="lb-river"><div class="lb-rl"><span>${t0 == null ? 'not started' : hms(starts[keys[0]])}</span><span>${tl.ended ? 'ended ' + hms(tl.ended) : limEnd ? 'limit ' + clock(limEnd - t0) + ' in' : ''}</span></div>
        <div class="lb-track">${segs}</div><div class="lb-pl">${phases}</div></div>
      ${t.state !== 'running' && (t.activity || t.last_line) ? `<p class="lb-last"><span>Last line, redacted</span>${redacted(t.activity || t.last_line)}</p>` : ''}
      ${facts.length ? `<dl class="lb-facts">${facts.map(([k, v, f]) => `<div><dt>${k}</dt><dd>${f(v)}</dd></div>`).join('')}</dl>` : ''}
      <div class="lb-evl"><span>events.jsonl, latest</span><span>${events.length} in the tail</span></div>
      <div class="lb-ev">${events.length ? events.map(e => `<div><span>${hms(e.ts)}</span><span class="e">${esc(e.event)}</span><span title="${esc(e.phase || e.outcome || e.activity || e.line || '')}">${redacted(e.phase || e.outcome || e.activity || e.line || '')}</span></div>`).join('') : '<div><span>' + NONE + '</span></div>'}</div>
      ${href ? `<a class="lb-open-trial" href="${esc(href)}">Open the trial <svg class="ic" aria-hidden="true"><use href="#i-chevron-right"/></svg></a>` : ''}`;
  }

  function render(snapshot, opts) {
    opts = opts || {};
    NOUN = opts.noun || '';
    const s = snapshot, trials = s.trials || [], state = stateOf(s), agents = s.agents || [];
    const oc = outcomeCounts(trials), mix = renderMix(s, oc, opts.filter);
    const lanes = s.lanes || [], winners = s.winners || [];
    const picked = opts.selected ? trials.find(t => t.trial === opts.selected) : null;
    const C = s.counts || {};
    return {
      state,
      stateLabel: state === 'finished' && s.ended_by ? s.ended_by[0].toUpperCase() + s.ended_by.slice(1) : STATE_LABEL[state] || state,
      finished: state === 'finished',
      // The footer says only what the board above does not: the stage a job is preparing, or that nothing has started.
      status: state === 'preparing' ? `preparing${s.preparing && s.preparing.stage ? ': ' + s.preparing.stage : ''}${s.preparing ? ' · ' + clock(s.preparing.elapsed_sec) + ' in this stage' : ''}`
        : state === 'starting' ? `starting: ${C.total == null ? 'trials' : C.total + ' trial' + (C.total === 1 ? '' : 's')} queued, none has entered a phase yet`
        : '',
      head: renderHead(s, state),
      meta: renderMeta(s),
      stats: renderStats(s, state, oc),
      mixbar: mix.bar,
      legend: mix.chips,
      lanes: lanes.length > 1 ? lanes.length : 0,
      lanesLine: renderLanes(lanes, winners.length > 0),
      winners: renderWinners(winners),
      tilesLabel: `All ${trials.length} trial${trials.length === 1 ? '' : 's'}`,
      manyTiles: trials.length > MANY_TILES,
      tiles: renderTiles(trials, opts, agents, state === 'finished', s),
      flight: renderFlight(s, state, opts, oc, agents),
      drawer: picked ? renderDrawer(s, picked, opts) : '',
    };
  }

  function mount(doc) {
    const board = doc.getElementById('live-board');
    if (!board) return;
    const $ = sel => board.querySelector(sel);
    const endpoint = board.dataset.endpoint, trialBase = board.dataset.trialBase;
    const opts = {trialBase, results: board.dataset.results, noun: board.dataset.noun || '', filter: null, selected: null, showAll: false};
    let snap = null, timer = null, misses = 0;
    // opened while the run was going: the Results rendered with the page are older than its end
    const startedLive = board.dataset.state !== 'finished';
    let waiting = board.dataset.state === 'unknown';
    function paint() {
      if (!snap || stateOf(snap) === 'unknown') return;
      if (waiting) {
        waiting = false;
        doc.getElementById('preparing')?.remove();
        const liveTab = doc.getElementById('tab-live');
        if (liveTab) liveTab.disabled = false;
        const resultsTab = doc.getElementById('tab-results');
        if (resultsTab) resultsTab.disabled = false;
        const dot = doc.getElementById('live-dot');
        if (dot) dot.classList.toggle('on', stateOf(snap) !== 'finished');
        doc.dispatchEvent(new Event('live-ready'));
      }
      const out = render(snap, opts);
      board.dataset.state = out.state;
      $('[data-lb-state]').textContent = out.stateLabel;
      $('[data-lb-head]').textContent = out.head;
      $('[data-lb-meta]').innerHTML = out.meta;
      $('[data-lb-stats]').innerHTML = out.stats;
      $('[data-lb-mixbar]').innerHTML = out.mixbar;
      $('[data-lb-legend]').innerHTML = out.legend;
      const lanes = $('[data-lb-lanes]'); lanes.innerHTML = out.lanesLine + out.winners; lanes.hidden = !out.lanes && !out.winners;
      $('[data-lb-tiles-label]').textContent = out.tilesLabel;
      const tiles = $('[data-lb-tiles]'); tiles.innerHTML = out.tiles; tiles.classList.toggle('many', out.manyTiles);
      $('[data-lb-flight]').innerHTML = out.flight;
      const drawer = $('[data-lb-drawer]'); drawer.innerHTML = out.drawer; drawer.hidden = !out.drawer;
      board.classList.toggle('open', !!out.drawer);
      const said = misses ? `feed unavailable (${misses}); showing the last snapshot` : out.status;
      $('[data-lb-status]').textContent = said; $('[data-lb-foot]').hidden = !said;
      // Trials that ended since the page loaded are not in its Results yet: the badge counts them, and the tab reads them again
      const badge = doc.getElementById('results-badge'), shown = Number(badge?.dataset.trials || 0), done = (snap.counts || {}).completed || 0;
      if (badge && !out.finished && done > shown) { badge.textContent = `${done - shown} new`; badge.dataset.stale = '1'; }
      if (out.finished) {
        // The feed recorded the end: stop asking, and say Results is ready. No reload under the reader.
        if (timer) { clearInterval(timer); timer = null; }
        if (badge) { badge.textContent = 'ready'; badge.classList.add('ready'); if (startedLive) badge.dataset.stale = '1'; }
        const dot = doc.getElementById('live-dot'); if (dot) dot.classList.remove('on');
      }
    }
    async function tick() {
      try {
        const r = await nulliusFetch(endpoint, {headers: {'Accept': 'application/json'}, cache: 'no-store'});
        if (!r.ok) {
          if (waiting && doc.getElementById('execution')?.dataset.live === 'no') { clearInterval(timer); timer = null; }
          throw new Error('HTTP ' + r.status);
        }
        const next = await r.json();
        if (waiting && (next.state === 'unknown' || !next.counts)) {
          if (next.state === 'finished' || doc.getElementById('execution')?.dataset.live === 'no') {
            clearInterval(timer); timer = null;
          }
          return;
        }
        misses = 0; snap = next;
      } catch (e) { misses += 1; }
      paint();
    }
    board.addEventListener('click', e => {
      const t = e.target;
      if (t.closest('[data-close]')) { opts.selected = null; return paint(); }
      if (t.closest('[data-show-all]')) { opts.showAll = !opts.showAll; return paint(); }
      const f = t.closest('[data-filter]'); if (f && !f.disabled) { opts.filter = f.dataset.filter && opts.filter !== f.dataset.filter ? f.dataset.filter : null; return paint(); }
      const tr = t.closest('[data-trial]'); if (tr && !t.closest('a')) { opts.selected = opts.selected === tr.dataset.trial ? null : tr.dataset.trial; return paint(); }
    });
    board.addEventListener('keydown', e => {
      const row = e.target.closest && e.target.closest('.lb-row');
      if (row && (e.key === 'Enter' || e.key === ' ')) { e.preventDefault(); row.click(); }
      if (e.key === 'Escape' && opts.selected) { opts.selected = null; paint(); }
    });
    const initial = doc.getElementById('live-board-initial');
    if (initial) { try { snap = JSON.parse(initial.textContent); } catch (e) { /* the first poll paints */ } }
    paint();
    if (!snap || stateOf(snap) !== 'finished') { timer = setInterval(tick, 1000); tick(); }
    // Copy back brought an ended run's job here (runs/_execution.html): its feed is read again
    doc.addEventListener('job-copied', () => { if (!timer) { timer = setInterval(tick, 1000); tick(); } });
  }
  // The views of the job page: switched in place, kept in the address as ?view=.
  function mountTabs(doc) {
    const tabs = Array.from(doc.querySelectorAll('[data-view-tab]'));
    if (!tabs.length) return;
    function show(view) {
      tabs.forEach(t => {
        const on = t.dataset.viewTab === view;
        t.setAttribute('aria-selected', String(on)); t.tabIndex = on ? 0 : -1;
        doc.getElementById(t.getAttribute('aria-controls')).hidden = !on;
      });
      const u = new URL(location.href); u.searchParams.set('view', view);
      // Results rendered at page load may be stale: read them again
      const badge = doc.getElementById('results-badge');
      if (view === 'results' && badge && badge.dataset.stale) { location.assign(u); return; }
      history.replaceState(null, '', u);
    }
    doc.addEventListener('live-ready', () => {
      const requested = new URL(location.href).searchParams.get('view');
      if (requested !== 'logs' && requested !== 'results') show('live');
    });
    tabs.forEach(t => {
      t.addEventListener('click', () => show(t.dataset.viewTab));
      t.addEventListener('keydown', e => {
        const d = e.key === 'ArrowRight' ? 1 : e.key === 'ArrowLeft' ? -1 : 0;
        if (d) { e.preventDefault(); const enabled = tabs.filter(t => !t.disabled); const i = enabled.indexOf(t); const n = enabled[(i + d + enabled.length) % enabled.length]; n.focus(); show(n.dataset.viewTab); }
      });
    });
  }
  if (typeof document !== 'undefined') {
    const go = () => { mountTabs(document); mount(document); };
    if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', go);
    else go();
  }
  return {render, renderHead, renderMeta, renderStats, renderMix, renderLanes, renderWinners, renderTiles, renderFlight, renderDrawer, clock, count, tokensOf, stateOf};
}));
