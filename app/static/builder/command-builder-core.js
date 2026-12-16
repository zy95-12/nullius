/* Pure recipe compiler for Harbor recipes. It prints shell; it has no DOM, storage, or execution API.
   This file also creates, loads and saves Nullius standard recipes; the server compiles those
   (POST /new-run/runner, standard/pages/recipe.py). Other harnesses are rejected. */
(function (root, factory) {
  if (typeof module === 'object' && module.exports) module.exports = factory;
  else root.NulliusRecipe = factory;
})(typeof globalThis !== 'undefined' ? globalThis : this, function (schema) {
  'use strict';
  const own = (o, k) => Object.prototype.hasOwnProperty.call(o, k);
  const copy = value => JSON.parse(JSON.stringify(value));
  const q = value => "'" + String(value).replace(/'/g, "'\\''") + "'";
  const path = value => String(value).startsWith('~/') ? '"$HOME"/' + q(String(value).slice(2)) : q(value);
  const env = name => '"${' + name + ':?Set ' + name + ' in your shell}"';
  const join = parts => parts.join(' \\\n  ');
  const textValue = value => typeof value === 'string' ? value : JSON.stringify(value);
  // Keep string literals (e.g. 'false' or '12') distinct from typed values
  // when the harness decodes key=value through JSON/YAML.
  const kwargValue = value => typeof value === 'string' && /^[A-Za-z_][A-Za-z0-9_./-]*$/.test(value) && !/^(?:true|false|null|none|yes|no|on|off)$/i.test(value) ? value : JSON.stringify(value);
  const parameters = () => schema.parameters;
  // Error step numbers match nullius/providers.py.
  // The old Setup position stays reserved in saved drafts; the visible Setup step selects participants.
  // The benchmark first, then what runs it: a runner is only a choice when the benchmark has both.
  const STEPS = ['Benchmark', 'Runner', 'Dataset', 'Setup', 'Setup', 'Model', 'Limits', 'Where', 'Review'];
  const STEP = {benchmark: 0, runner: 1, dataset: 2, setup: 3, agent: 4, model: 5, limits: 6, where: 7, review: 8};
  const runners = () => schema.runners || [{key: 'harbor', label: 'Harbor', builtin: true}];
  // Unsupported runners use the server's rejection message.
  const RUNNER_GONE = schema.runnerGone || 'Only Harbor and Nullius recipes are supported.';
  // The standard's choices and why a pair does not fit come with the schema; the server compiles the recipe.
  const isStandard = r => !!(r && r.harness === 'standard');
  const standard = () => schema.standard || {benchmarks: [], agents: [], modules: [], fits: {}, ports: {}};
  // A recipe names a benchmark by its key (its default version) or key@version, one of the page's versions.
  // The entry is the default version's; another version's own page (its upstream, datasets, proofs, setups) is what a
  // recipe naming it reads. standardBase is the entry itself, with the list of versions.
  const standardBase = r => standard().benchmarks.find(b => b.key === r.benchmark || b.ref === r.benchmark
    || (b.versions || []).some(v => v.ref === r.benchmark)) || null;
  const standardBench = r => {
    const b = standardBase(r);
    const v = b && (b.versions || []).find(x => x.ref === r.benchmark && !x.default && x.page);
    return v ? v.page : b;
  };
  // Every agent (or Module) a benchmark of the standard could take, each with the reasons it does not fit: none, it fits.
  // Then the controls it declares (nop, oracle): no agent, no model, always runnable - each with its source
  // (official, adapter, nullius) and, per dataset, its proof.
  // A benchmark's own agents (recipe.py, _other_page: its `benchmark`), each run by its driver as its Original setup.
  const ownAgentsOf = b => b ? standard().agents.filter(a => a.benchmark === b.key) : [];
  function standardOthers(r) {
    const b = standardBench(r);
    if (!b) return [];
    const why = standard().fits[r.benchmark] || standard().fits[b.key] || {};
    const ways = (standard().ways || {})[r.benchmark] || (standard().ways || {})[b.key] || {};
    const controls = (b.controls || []).map(c => ({key: c.key, label: c.label, summary: c.from, protocol: 'no agent', source: c.source,
      version: '', offers: [], kits: {}, options: {}, control: true, why: []}));
    // its setups (recipe.py, _bench_page): the benchmark as published, run by its own code - beside the agents or Modules;
    // a benchmark with agents of its own runs them in its Original setup instead, first among the agents
    const own = ownAgentsOf(b).map(o => ({...o, why: why[o.key] || [], setup: true, own: true}));
    const setups = own.length ? [] : (b.setups || []).map(x => ({...x, protocol: 'its own code', version: '', offers: [], kits: {}, options: {}, setup: true, why: []}));
    const rest = b.family === 'agent' ? standard().agents.filter(o => o.benchmark !== b.key).concat(b.suite ? standard().modules : []) : standard().modules;
    return own.concat(rest.map(o => ({...o, why: why[o.key] || [], ways: ways[o.key]})), setups, controls);
  }
  // the chosen ones of a benchmark's own agents, and what each choice runs as: its own agent, its Original setup
  const ownChosen = r => ownAgentsOf(standardBench(r)).filter(a => chosenOf(r).includes(a.key));
  const runsOf = r => { const own = ownAgentsOf(standardBench(r)); return [...new Set(chosenOf(r).map(k => own.some(a => a.key === k) ? 'original' : k))]; };
  // A control that calls no model at all - on a benchmark with no judge - needs no key to run.
  // The agents, Modules and controls a standard recipe runs, each its own job of the one run.
  const chosenOf = r => Array.isArray(r.others) ? r.others : (r.other ? [r.other] : []);
  // a ref from before its version was renamed (recipe.py, _other_page: was) still names that version
  const renamed = k => ([...standard().agents, ...standard().modules].find(o => (o.was || []).includes(k)) || {key: k}).key;
  // Every unit of the benchmark needs a container while an agent or Module runs (recipe.py, needs_container): its
  // recipe runs in one, never on local processes, where those units are recorded as not run.
  const containerOnly = r => { const envs = Object.values((standardBench(r) || {}).environments || {});
    return envs.length > 0 && !envs.some(e => e.local_ok) && standardOthers(r).some(o => chosenOf(r).includes(o.key) && !o.control && !o.setup); };
  const keepContainer = r => { if (containerOnly(r) && (r.backend || 'local') === 'local') r.backend = 'container'; return r; };
  // A participant ticked or unticked; the selected version's procedure is one of them, on by default and back when
  // none is left.
  function toggleParticipant(r, key, ways) {
    const current = chosenOf(r), removing = current.includes(key);
    r.others = removing ? current.filter(k => k !== key) : [...current, key];
    const b = standardBench(r);
    if (!r.others.length && !ownAgentsOf(b).length && (b.setups || []).some(s => s.key === 'original')) r.others = ['original'];
    delete r.other;
    if (r.options) delete r.options[key];
    const o = standardOthers(r).find(o => o.key === key), preferred = (ways || o?.ways || [])[0];
    if (!removing && o?.options?.way && preferred) r.options = {...r.options, [key]: {way: preferred}};
    return keepDefaultProvider(keepContainer(r));
  }
  // The datasets a standard recipe runs: each with each choice, a job each; dataset also accepts one key.
  const datasetsOf = r => Array.isArray(r.datasets) ? r.datasets : (r.dataset ? [r.dataset] : []);
  // The run asks a judge: the benchmark's official one, or its experiment judge once a model is named for it.
  const judgesRun = r => { const b = standardBench(r); return !!b && (b.judged || (!!b.experiment_judge && !!String(r.judge_model || '').trim())); };
  const standardKeyless = r => { const b = standardBench(r), c = chosenOf(r); return !!b && !judgesRun(r) && c.length > 0 && c.every(k => (b.controls || []).some(x => x.key === k)); };
  // Where a standard recipe runs: a list of machines, 'local' or a host's entry; one machine is kept as a word.
  const whereList = r => Array.isArray(r.where) ? r.where : [r.where || 'local'];
  const stepShown = (r, i) => i !== STEP.setup;
  // Every participant except an unjudged control uses the one selected model.
  // Like the paper's models: the Original setup's, those of the chosen own agents when the benchmark has agents of its own
  function paperModels(r) {
    const o = ((standardBench(r) || {}).setups || []).find(x => x.key === 'original') || {}, own = ownChosen(r);
    if (!own.length || !o.models) return o;
    const keep = m => own.some(a => a.models.includes(m));
    return {...o, models: o.models.filter(keep), sent: Object.fromEntries(Object.entries(o.sent || {}).map(([p, ms]) => [p, Object.fromEntries(Object.entries(ms).filter(([m]) => keep(m)))]))};
  }
  // The official judge of the chosen datasets: each dataset's own, when they differ.
  const judgeOf = r => { const b = standardBench(r) || {}, ids = datasetsOf(r), own = (b.datasets || []).filter(d => ids.includes(d.id)).map(d => d.judge).filter(Boolean); return [...new Set(own)].join(', ') || b.judge || ''; };
  // Like the paper keeps what the paper fixed: its models when it lists them, its judge and its user simulator.
  const paperListed = r => !!(paperModels(r).models || []).length;
  // none of what the paper ran can run any more (comparable: []): a retired model, judge or user simulator
  const paperGone = r => !!(((standardBench(r) || {}).setups || []).find(x => x.key === 'original') || {}).gone;
  const paperOffered = r => { const b = standardBench(r) || {}; return !paperGone(r) && (paperListed(r) || !!(b.judge || b.simulator)); };
  // Like the leaderboard: what the upstream's leaderboard fixes besides the ranked model, when the benchmark declares it.
  const leaderboard = r => (standardBench(r) || {}).leaderboard || null;
  // Choose how the model is chosen: paper or leaderboard keep their fixed models (the leaderboard also its options and
  // fewest attempts); leaving the leaderboard gives its options back to their defaults.
  function setModelChoice(r, choice) {
    const lb = leaderboard(r), was = r.model_choice;
    r.model_choice = choice;
    if (paperListed(r)) r.model = '';
    if (choice !== 'any') { delete r.judge_model; delete r.simulator_model; }
    if (choice !== was) { delete r.served_by; delete r.reasoning; }     // its models change with it: a pin or a level belongs to the model it was set for
    if (lb && was === 'leaderboard' && choice !== 'leaderboard') {
      r.bench_options = {...(r.bench_options || {})};
      for (const k of Object.keys(lb.bench_options || {})) delete r.bench_options[k];
    }
    if (lb && choice === 'leaderboard') {
      r.bench_options = {...(r.bench_options || {}), ...(lb.bench_options || {})};
      r.repeat = Math.max(Number(r.repeat) || 1, lb.repeat || 1);
    }
    return r;
  }
  // the phases of a unit whose time limit a standard recipe may force (run.py TIMEOUT_PHASES)
  const STANDARD_PHASES = [['setup', 'Environment setup'], ['image', 'Image pull or build'], ['agent', 'Execution'], ['verify', 'Verifier'], ['score', 'Score']];
  // Served by (recipe.py, served_by): on OpenRouter, the serving providers each model field pins, in the order they are
  // tried; a field per model the run calls - the model, the user simulator's and the judge's when the benchmark has them.
  const SERVED_ROLES = ['model', 'simulator', 'judge'];
  function servedRoles(r) {
    return reasoningRoles(r).filter(k => kindOf(roleChoiceOf(r, k)) === 'openrouter');
  }
  // A field's text, "deepinfra, together", as the pin's list, every part kept for the server to check ("a,,b" is
  // refused in sight, as the option refuses it); a field with nothing in it pins nothing.
  const servedList = text => { const parts = String(text || '').split(',').map(s => s.trim()); return parts.some(Boolean) ? parts : []; };
  // A model field's role, and its model changed: the pin set for the model before it goes with it.
  const SERVED_FIELD = {model: 'model', simulator_model: 'simulator', judge_model: 'judge'};
  function setModelOf(r, field, value) {
    if (SERVED_FIELD[field] && r[field] !== value && r.served_by) setServed(r, SERVED_FIELD[field], []);
    if (SERVED_FIELD[field] && r[field] !== value && r.reasoning) setReasoning(r, SERVED_FIELD[field], '');
    r[field] = value;
    return r;
  }
  // The model a field's Served by lists the providers of: the one the run sends, as the server compiled it
  // (recipe.py, served_models: a paper model's served name, an official one's with its maker), else the one shown.
  const servedModelOf = (role, shown, compiled) => ((compiled || {}).served_models || {})[role] || shown || '';
  // What decides the models the run sends: the recipe but its pins. A pin added or taken out changes none of them.
  const servedKey = r => JSON.stringify({...r, served_by: undefined, reasoning: undefined});
  // The models the server last named, and what decided them ({out, key}): a compile that names them (`out`, the
  // compile route's answer for the recipe `recipeKey`, its JSON) replaces them; one that failed keeps the last ones.
  const servedCompiled = (last, out, recipeKey) => out && out.served_models && typeof out.served_models === 'object'
    ? {out, key: servedKey(JSON.parse(recipeKey))} : last;
  // A Served by row as the recipe holds it: the model its providers are listed for, the one the run sends as the
  // server compiled it for this recipe (`compiled`; none while not known, and never the name shown: the list is not
  // asked under a name the run may not send, and the row waits), its slugs in order, and its placeholder. Without a
  // pin it waits for the list too, then hides only for one entry. A failed or empty list still allows a typed slug.
  function servedRow(r, role, shown, compiled, providers) {
    const chosen = (r.served_by || {})[role] || [], model = servedModelOf(role, '', compiled);
    const visible = !!chosen.length || !!providers && (!providers.ok || providers.models.length !== 1);
    return {shown, model, pending: !model && !!shown, chosen, visible, placeholder: chosen.length ? 'Add a provider' : 'any provider'};
  }
  // Reasoning (recipe.py, reasoning): a level for each model field, one its model offers; any provider, the same fields.
  function reasoningRoles(r) {
    const b = standardBench(r);
    if (!b || standardKeyless(r)) return [];
    return SERVED_ROLES.filter(k => k === 'model' || (k === 'simulator' && b.simulator) || (k === 'judge' && (b.judge || judgesRun(r))));
  }
  function setReasoning(r, role, level) {
    r.reasoning = {...(r.reasoning || {})};
    if (level) r.reasoning[role] = level; else delete r.reasoning[role];
    if (!Object.keys(r.reasoning).length) delete r.reasoning;
    return r;
  }
  // a level as the select says it (relay.LEVELS)
  const LEVEL_NAMES = {none: 'None', minimal: 'Minimal', low: 'Low', medium: 'Medium', high: 'High', xhigh: 'Extra high', max: 'Max', off: 'Off', on: 'On'};
  function setServed(r, role, slugs) {
    const list = Array.isArray(slugs) ? slugs : servedList(slugs);
    r.served_by = {...(r.served_by || {})};
    if (list.length) r.served_by[role] = list; else delete r.served_by[role];
    if (!Object.keys(r.served_by).length) delete r.served_by;
    return r;
  }
  // A pick, or slugs typed ("a, b"), join the field's list after the ones there, in order, each once; a removal takes
  // out the one at its place, and the last one gone leaves the field empty: any provider.
  function addServed(r, role, slugs) {
    const list = [...((r.served_by || {})[role] || [])];
    for (const s of (Array.isArray(slugs) ? slugs : servedList(slugs)).map(x => String(x).trim())) if (s && !list.includes(s)) list.push(s);
    return setServed(r, role, list);
  }
  const removeServed = (r, role, at) => setServed(r, role, ((r.served_by || {})[role] || []).filter((_, i) => i !== Number(at)));
  function createStandard(benchmark = '', other = '') {
    const st = standard(), b = (benchmark && standardBase({benchmark})) || st.benchmarks[0];
    const r = {version: 1, harness: 'standard', name: 'standard-experiment', title: 'Standard experiment', benchmark: '', datasets: [], others: [],
      model_choice: 'any', provider: '', model: bareModel(schema.defaultModel || ''), limit: '', concurrency: '', unsandboxed: false, where: 'local',
      backend: 'local', options: {}};
    // a version's ref (key@version) opens that version
    const ref = b && (b.versions || []).some(v => v.ref === benchmark) ? benchmark : b && b.key;
    unpicked.add(r);
    if (b) setStandardBenchmark(r, ref, other);
    if (!r.provider) r.provider = firstAvailable(providersOf({}), 'openai');     // none set serves it
    return r;
  }
  // Keep only options and values the benchmark accepts.
  const ownOptions = (b, opts) => Object.fromEntries(Object.entries(opts || {}).filter(([k, v]) => {
    const o = ((b || {}).options || {})[k]; return o && (o.values ? o.values.includes(v) : new RegExp('^(?:' + o.pattern + ')$').test(v)); }));
  // An allowlist's presets as a recipe is offered them (network_requirements.PRESETS): the licence servers only where
  // an environment of its benchmark declares one for the agent (run.py, agent_servers). null: this page was told none.
  function networkPresets(r) {
    const all = (schema.standardHere || {}).networkPresets, b = standardBench(r);
    const licensed = Object.values((b || {}).environments || {}).some(e => (e.needs_secrets || []).some(s => s.to === 'agent' && s.kind === 'server'));
    return all ? all.filter(p => p.key !== 'licences' || licensed) : null;
  }
  // The presets a recipe keeps: those it is offered. The names of the others, for a note.
  function keepPresets(r) {
    const offered = networkPresets(r), had = r.network_allow || [], all = (schema.standardHere || {}).networkPresets || [];
    if (offered) r.network_allow = had.filter(k => offered.some(p => p.key === k));
    return had.filter(k => !r.network_allow.includes(k)).map(k => (all.find(p => p.key === k) || {}).label || k);
  }
  // key: a benchmark's key, or one of its versions' refs (key@version)
  function setStandardBenchmark(r, key, other = '') {
    const b = standardBench({benchmark: key});
    if (!b) return r;
    const was = standardBench(r), same = !!was && was.key === b.key;     // another version of it keeps the choices
    if (!same) { r.model_choice = 'any'; delete r.served_by; delete r.reasoning; }
    if (was !== b) { delete r.task_sets; delete r.start_with; }
    r.benchmark = key;
    const kept = same ? datasetsOf(r).filter(id => b.datasets.some(d => d.id === id)) : [];
    r.datasets = b.suite ? (same && (Array.isArray(r.datasets) || r.dataset) ? kept : b.datasets.map(d => d.id))
      : kept.length ? kept : [b.datasets[0].id];
    delete r.dataset;
    keepTaskSets(r);
    keepStartWith(r);
    const fitting = standardOthers(r).filter(o => !o.why.length);
    const keys = fitting.map(o => o.key), first = fitting.find(o => o.own) || fitting.find(o => o.setup && o.key === 'original')
      || fitting.find(o => !o.control && !o.setup);
    // Keep explicit choices that still fit; otherwise prefer the benchmark's reference.
    r.others = other && keys.includes(other) ? [other] : chosenOf(r).filter(k => keys.includes(k));
    delete r.other;
    if (!r.others.length && first) r.others = [first.key];
    r.options = Object.fromEntries(Object.entries(r.options || {}).filter(([k, v]) => r.others.includes(k) && v && typeof v === 'object'));   // options are each agent's own
    for (const o of fitting.filter(o => r.others.includes(o.key))) {
      const preferred = (o.ways || [])[0];
      if (o.options?.way && preferred && preferred !== o.options.way.default && r.options[o.key]?.way === undefined)
        r.options[o.key] = {...r.options[o.key], way: preferred};
    }
    if (r.bench_options) r.bench_options = ownOptions(b, r.bench_options);
    if (r.bench_options && ownAgentsOf(b).length) delete r.bench_options.agent;     // each own agent is its own choice
    if (r.network_allow) keepPresets(r);
    if (was !== b || r.name === 'standard-experiment') { r.name = b.key + '-experiment'; r.title = b.label + ' experiment'; }
    return keepDefaultProvider(keepContainer(r));
  }
  // A benchmark whose lists name the list they are cut from (``subset_of``): the dataset a list is drawn under, its
  // own id for one cut from none. A choice of another list of that dataset takes the place of the one chosen, its task
  // set and its start dropped with it.
  const nestedDatasets = b => !!b && (b.datasets || []).some(d => d.subset_of);
  const wholeOf = (b, id) => ((b && b.datasets || []).find(d => d.id === id) || {}).subset_of || id;
  function swapDataset(r, was, now) {
    r.datasets = [...new Set(datasetsOf(r).map(id => id === was ? now : id))];
    delete r.dataset;
    if (was !== now) { if (r.task_sets) delete r.task_sets[was]; if (r.start_with) delete r.start_with[was]; }
    else if (r.task_sets) delete r.task_sets[now];
    keepTaskSets(r);
    return keepStartWith(r);
  }
  // A chosen dataset's task set, NAME, run in place of all its tasks (recipe.py: task_sets, {dataset: NAME});
  // '' for all of them. A set of several datasets is chosen for each of them, those not chosen yet added: each runs
  // its part, a job of its own. A dataset no longer chosen keeps none.
  function setTaskSet(r, dataset, ref) {
    r.task_sets = {...(r.task_sets || {})};
    // tasks ticked to start with were ticked in the plan's list: another plan asks for them again
    const unticked = ids => ids.forEach(id => { if (Array.isArray((r.start_with || {})[id])) setStartWith(r, id, ''); });
    if (!ref) { delete r.task_sets[dataset]; unticked([dataset]); return keepTaskSets(r); }
    const b = standardBench(r), name = ref.split('@')[0];
    const set = b && b.datasets.flatMap(d => d.sets || []).find(s => s.name === name);
    const all = set && (set.datasets || []).length > 1 ? set.datasets.filter(id => b.datasets.some(d => d.id === id)) : [dataset];
    unticked(all);
    r.datasets = [...new Set([...datasetsOf(r), ...all])];
    delete r.dataset;
    for (const id of all) r.task_sets[id] = ref;
    return keepTaskSets(r);
  }
  function keepTaskSets(r) {
    const on = datasetsOf(r), kept = Object.entries(r.task_sets || {}).filter(([k, v]) => on.includes(k) && typeof v === 'string' && v);
    if (kept.length) r.task_sets = Object.fromEntries(kept); else delete r.task_sets;
    return r;
  }
  // A chosen dataset's plan started on some of it (recipe.py: start_with, {dataset: [ID, ...]}): '' for all of it, the ids
  // of the tasks ticked (an empty list while none is), or from a recipe before, N or set:NAME; the rest run later in
  // the job. A dataset no longer chosen keeps none.
  function setStartWith(r, dataset, value) {
    r.start_with = {...(r.start_with || {})};
    if (Array.isArray(value)) r.start_with[dataset] = value.filter(v => typeof v === 'string' && v);
    else if (value) r.start_with[dataset] = String(value); else delete r.start_with[dataset];
    return keepStartWith(r);
  }
  function keepStartWith(r) {
    const on = datasetsOf(r), kept = Object.entries(r.start_with || {}).filter(([k, v]) => on.includes(k)
      && (typeof v === 'string' && v || Array.isArray(v) && v.every(i => typeof i === 'string')));
    if (kept.length) r.start_with = Object.fromEntries(kept); else delete r.start_with;
    return r;
  }
  // A saved standard recipe read back: known fields only, each of its type.
  function standardFromJSON(raw, notes) {
    const r = createStandard(typeof raw.benchmark === 'string' ? raw.benchmark : '');
    unpicked.delete(r);
    for (const key of ['name', 'title', 'model', 'where', 'model_choice']) if (typeof raw[key] === 'string') r[key] = raw[key];
    const sets = Array.isArray(raw.datasets) ? raw.datasets.filter(k => typeof k === 'string') : typeof raw.dataset === 'string' && raw.dataset ? [raw.dataset] : null;
    // The builder chooses one list per dataset family; report any saved choices it drops.
    const b = standardBench(r), seen = new Set();
    if (sets && (sets.length || b?.suite)) r.datasets = [...new Set(sets)].filter(id => { const w = wholeOf(b, id); return !seen.has(w) && seen.add(w); });
    if (notes && sets) {
      const dropped = [...new Set(sets)].filter(id => !r.datasets.includes(id));
      if (dropped.length) notes.push('Removed ' + dropped.map(id => (b.datasets.find(d => d.id === id) || {}).label || id).join(', ') + ': choose one list per dataset.');
    }
    if (raw.task_sets && typeof raw.task_sets === 'object' && !Array.isArray(raw.task_sets)) { r.task_sets = {...raw.task_sets}; keepTaskSets(r); }
    if (raw.start_with && typeof raw.start_with === 'object' && !Array.isArray(raw.start_with)) { r.start_with = {...raw.start_with}; keepStartWith(r); }
    const picked = Array.isArray(raw.others) ? raw.others.filter(k => typeof k === 'string') : typeof raw.other === 'string' && raw.other ? [raw.other] : null;
    if (picked) r.others = [...new Set(picked.map(renamed))];
    if (Array.isArray(raw.where) && raw.where.length && raw.where.every(w => typeof w === 'string')) r.where = raw.where.length > 1 ? [...raw.where] : raw.where[0];
    if (['local', 'container', 'docker', 'boat'].includes(raw.backend)) r.backend = raw.backend === 'docker' ? 'container' : raw.backend;   // docker: its earlier name
    if (['small', 'default', 'large', 'xlarge'].includes(raw.boat_size)) r.boat_size = raw.boat_size;
    // a container run's network tier (recipe.py: network), an allowlist's presets and its hosts as typed
    if (typeof raw.network === 'string' && raw.network) r.network = raw.network;
    if (Array.isArray(raw.network_allow)) {
      r.network_allow = [...new Set(raw.network_allow.filter(v => typeof v === 'string'))];
      const gone = keepPresets(r);                 // one no card shows could never be taken off
      if (notes && gone.length) notes.push('Removed ' + gone.join(', ') + ': not an allowlist preset' + (b ? ' of ' + b.label : '') + '.');
    }
    if (typeof raw.network_hosts === 'string') r.network_hosts = raw.network_hosts;
    if (raw.bench_options && typeof raw.bench_options === 'object' && !Array.isArray(raw.bench_options))   // the benchmark's own options, a word each
      r.bench_options = ownOptions(standardBench(r), Object.fromEntries(Object.entries(raw.bench_options).filter(([, v]) => typeof v === 'string')));
    // a recipe from before a benchmark's own agents were agents (recipe.py, with_own_agents): its Original with the agent
    // option is that agent; without the option the first; a name none has kept, for the server to say
    const own = ownAgentsOf(standardBench(r));
    if (own.length && r.others.includes('original')) {
      const v = typeof (raw.bench_options || {}).agent === 'string' ? raw.bench_options.agent : '', a = v ? own.find(x => x.agent === v) : own[0];
      r.others = [...new Set(r.others.map(k => k === 'original' ? (a ? a.key : standardBench(r).key + ':' + v) : k))];
    }
    if (own.length && r.bench_options) delete r.bench_options.agent;
    // Options per choice, {ref: {name: word}}; a single agent also accepts flat {name: word} options.
    if (raw.options && typeof raw.options === 'object' && !Array.isArray(raw.options)) {
      const words = o => Object.fromEntries(Object.entries(o).filter(([, v]) => typeof v === 'string'));
      const flat = !Object.values(raw.options).some(v => v && typeof v === 'object');
      r.options = flat ? (r.others.length === 1 ? {[r.others[0]]: words(raw.options)} : {})
        : Object.fromEntries(Object.entries(raw.options).map(([k, v]) => [renamed(k), v]).filter(([k, v]) => r.others.includes(k) && v && typeof v === 'object').map(([k, v]) => [k, words(v)]));
    }
    if (PROVIDERS.includes(raw.provider)) r.provider = raw.provider;
    keepEndpoint(r, raw);
    for (const role of ['judge', 'simulator']) if (isChoice(raw[role + '_provider'])) setRoleChoice(r, role, raw[role + '_provider']);
    if ((Number.isInteger(raw.limit) && raw.limit >= 1) || raw.limit === '') r.limit = raw.limit;
    if ((Number.isInteger(raw.concurrency) && raw.concurrency >= 1) || raw.concurrency === '') r.concurrency = raw.concurrency;
    // attempts per unit, retries after an error, and the judge's and user simulator's models: a reopened recipe runs as it was saved
    if (Number.isInteger(raw.repeat) && raw.repeat >= 1) r.repeat = raw.repeat;
    if (Number.isInteger(raw.retries) && raw.retries >= 0 && raw.retries <= 9) r.retries = raw.retries;
    // the run's spending cap in USD, shared by its jobs (recipe.py): an amount above zero, or none
    if (typeof raw.max_usd === 'number' && Number.isFinite(raw.max_usd) && raw.max_usd > 0) r.max_usd = raw.max_usd;
    // and each unit's own: a unit that reaches it is cut off there, the run going on
    if (typeof raw.max_usd_per_unit === 'number' && Number.isFinite(raw.max_usd_per_unit) && raw.max_usd_per_unit > 0) r.max_usd_per_unit = raw.max_usd_per_unit;
    // the time limits it forces, in minutes by phase (recipe.py: run --timeout), and a conversation's most turns
    delete r.timeouts;
    if (raw.timeouts && typeof raw.timeouts === 'object' && !Array.isArray(raw.timeouts)) {
      const t = Object.fromEntries(Object.entries(raw.timeouts).filter(([k, v]) => STANDARD_PHASES.some(([p]) => p === k) && typeof v === 'number' && Number.isFinite(v) && v > 0));
      if (Object.keys(t).length) r.timeouts = t;
    }
    if (Number.isInteger(raw.turns) && raw.turns >= 1) r.turns = raw.turns;
    if (Number.isInteger(raw.max_calls) && raw.max_calls >= 1) r.max_calls = raw.max_calls;   // the most model calls of a unit's agent
    // what each unit's relay keeps of its agent's calls, and its bound in MB (recipe.py: run --exchanges)
    if (['whole', 'text', 'off'].includes(raw.exchanges)) r.exchanges = raw.exchanges;
    if (Number.isInteger(raw.exchanges_max_mb) && raw.exchanges_max_mb >= 1) r.exchanges_max_mb = raw.exchanges_max_mb;
    for (const key of ['judge_model', 'simulator_model']) if (typeof raw[key] === 'string' && raw[key].trim()) r[key] = raw[key].trim();
    // Served by: each field's serving providers, slugs in their order (the server checks them as --served-by)
    if (raw.served_by && typeof raw.served_by === 'object' && !Array.isArray(raw.served_by))
      for (const role of SERVED_ROLES) { const v = raw.served_by[role];
        // kept as saved, a slug the server refuses included: a pin is refused in sight, never dropped in silence
        if (Array.isArray(v) && v.length) setServed(r, role, v.map(s => typeof s === 'string' ? s.trim() : String(s))); }
    // Reasoning: each field's level, kept as saved (the server checks it as --reasoning)
    if (raw.reasoning && typeof raw.reasoning === 'object' && !Array.isArray(raw.reasoning))
      for (const role of SERVED_ROLES) if (typeof raw.reasoning[role] === 'string' && raw.reasoning[role]) setReasoning(r, role, raw.reasoning[role]);
    r.unsandboxed = raw.unsandboxed === true;
    if(raw.modelFormat === 'provider-id')r.modelFormat='provider-id';
    else r.model = bareModel(r.model);
    if (typeof raw.title !== 'string' || !raw.title.trim()) r.title = r.name;
    return r;
  }
  // Custom agents are import paths typed per recipe: `custom-<n>` names the
  // nth entry of r.customAgents, and behaves as an agent under evaluation.
  const customIndex = id => /^custom-\d+$/.test(id) ? Number(id.slice(7)) : -1;
  const agentById = (id, r) => customIndex(id) >= 0
    ? (r && r.customAgents[customIndex(id)] !== undefined ? {id, label: 'Custom · ' + (r.customAgents[customIndex(id)] || 'import path'), arg: r.customAgents[customIndex(id)], control: false, kind: 'evaluated', custom: true} : undefined)
    : agents().find(a => a.id === id);
  // The agents on offer: the vocabulary (launch.py), each marked whether the
  // recipe's Harbor registers it, and - once that Harbor has been scanned
  // (GET/POST /new-run/harbor/agents) - every other name it registers, as a
  // Harbor built-in named as Harbor names it. Without a scan there are no
  // built-ins to offer.
  let scannedAgents = null;
  function mergeAgents(names, source) {
    if (!Array.isArray(names)) return schema.agents.map(a => ({...a, scanned: false}));
    const has = new Set(names), vocab = new Set(schema.agents.map(a => a.arg));
    return [...schema.agents.map(a => ({...a, scanned: has.has(a.arg)})),
      ...[...has].filter(n => !vocab.has(n)).sort().map(n => ({id: n, label: n, arg: n, control: false, kind: 'builtin', scanned: true,
        summary: source ? 'Harbor built-in, as ' + source + ' registers it.' : 'Harbor built-in.'}))];
  }
  function setScanned(names, source) { scannedAgents = Array.isArray(names) ? mergeAgents(names, source) : null; return agents(); }
  const agents = () => scannedAgents || schema.agents;
  const secret = key => /(?:api[-_]?key|token|password|authorization|credential|secret)/i.test(key);
  const defaults = () => Object.fromEntries(parameters().map(p => [p.key, p.default]));
  // The provider is a recipe field and the model a bare name. Each consumer gets
  // the prefix matching its credential bindings; a typed model prefix takes precedence.
  // The providers a run is sent to, from the backend's registry (providers.run_choices): each with its name, the
  // setting that makes it ready, and the protocols it lists (null: a custom provider, which may serve any).
  const PROVIDER_INFO = Object.fromEntries((schema.providers || []).map(p => [p.id, p]));
  const PROVIDERS = Object.keys(PROVIDER_INFO);
  const PROVIDER_PREFIX = /^(openrouter|openai)\//;
  const bareModel = m => String(m || '').replace(PROVIDER_PREFIX, '');
  const providerOf = (r, m) => { if(r.modelFormat === 'provider-id' && PROVIDERS.includes(r.provider))return r.provider; const x = String(m || '').match(PROVIDER_PREFIX); return x ? x[1] : (PROVIDERS.includes(r.provider) ? r.provider : 'openrouter'); };
  // A Harbor recipe's provider and model settled once, the model as its provider names it (modelFormat
  // 'provider-id'): the page then reads the provider /run uses, the recipe's own. A leading openrouter/ or
  // openai/ says the provider only where the recipe names none; on OpenRouter openai/ is the model's own
  // name there (openai/gpt-4o), never another provider.
  function settleModel(provider, model) {
    const m = String(model || ''), x = m.match(PROVIDER_PREFIX), p = PROVIDERS.includes(provider) ? provider : '';
    if (!x) return [p || 'openrouter', m];
    if (x[1] === 'openai' && p === 'openrouter') return [p, m];
    const q = p || x[1], rest = m.slice(x[0].length);
    return [q, q === 'openrouter' ? rest : rest.replace(PROVIDER_PREFIX, '')];
  }
  // Into a recipe: a bare name as before, but an OpenRouter model named openai/... (which a bare name cannot
  // say, its prefix reading as the OpenAI provider) as the provider names it.
  function adoptModel(r, provider, model, key = 'model') {
    const [p, m] = settleModel(provider, model);
    r.provider = p;
    if (r.modelFormat === 'provider-id' || (p === 'openrouter' && PROVIDER_PREFIX.test(m))) {
      if (r.modelFormat !== 'provider-id') for (const k of ['model', 'userModel', 'evalModel']) if (k !== key && typeof r[k] === 'string') r[k] = settleModel(p, r[k])[1];
      r.modelFormat = 'provider-id'; r[key] = m;
    } else r[key] = bareModel(m);
  }
  // Where a run started here can go: the providers whose key - for an OpenAI-compatible endpoint, its URL, the key
  // being optional - is set in Settings (schema.credentials, runners.available), in the order the Model step prefers
  // them. With none, the Model step lists none. A schema that does not say (a test's) is
  // checked by the server alone.
  const PROVIDER_LABEL = Object.fromEntries(PROVIDERS.map(p => [p, PROVIDER_INFO[p].label]));
  const PROVIDER_NEEDS = Object.fromEntries(PROVIDERS.map(p => [p, PROVIDER_INFO[p].needs]));
  // A named OpenAI-compatible endpoint: the recipe keeps provider custom and the endpoint's id, which names its
  // settings (MODEL_<ID>_API_URL); the Model step offers it as the choice custom:<id> (nullius/providers.py).
  const ENDPOINT_ID = /^(?=.{1,32}$)[A-Z0-9]+(?:_[A-Z0-9]+)*$/;
  function keepEndpoint(r, raw) { if (r.provider === 'custom' && ENDPOINT_ID.test(raw.endpoint || '')) r.endpoint = raw.endpoint; else delete r.endpoint; }
  const kindOf = c => String(c).split(':')[0];
  const endpointOf = c => String(c).split(':')[1] || '';
  const labelOf = c => endpointOf(c) ? ((schema.credentials || {}).endpoints || {})[endpointOf(c)] || endpointOf(c) : PROVIDER_LABEL[c] || c;
  const needsOf = c => endpointOf(c) ? 'MODEL_' + endpointOf(c) + '_API_URL' : PROVIDER_NEEDS[c] || PROVIDER_NEEDS.custom;
  const available = () => ((schema.credentials || {}).available || []).filter(p => PROVIDERS.includes(kindOf(p)));
  const firstAvailable = (offered, otherwise) => available().find(p => offered.includes(p)) || otherwise;
  // A new standard recipe's provider until the person chooses one: the first set that serves its benchmark and
  // participants (none set, the first that serves them, whose key Run then asks for), chosen again only when a change
  // leaves it unset or unable to serve them. A choice, or a recipe read back, keeps its own.
  const unpicked = new WeakSet();
  function keepDefaultProvider(r) {
    if (!unpicked.has(r)) return r;
    const offered = providersOf(r), set = available(), have = set.filter(c => offered.includes(kindOf(c)));
    const pool = have.length ? have : set.length || !schema.credentials ? [] : offered;
    if (pool.length && !pool.includes(choiceOf(r))) { setChoice(r, pool[0]); unpicked.add(r); }
    return r;
  }
  // What each part of a run that calls the model speaks: a Harbor run chats, a benchmark's own scripts their setup's
  // apis, an agent of the standard its definition's apis. A provider is offered when it may serve every part. A judge
  // speaks chat too, on its own provider or, Same as main model, on the agent's (blockedRole).
  function consumersOf(r) {
    if (!isStandard(r)) return [['chat']];
    const b = standardBench(r), all = standard().agents.concat(standard().modules);
    const out = chosenOf(r).filter(k => !((b && b.controls) || []).some(c => c.key === k)).map(k => (all.find(o => o.key === k) || ((b && b.setups) || []).find(x => x.key === k) || {}).apis || ['chat']);
    return out.length ? out : [['chat']];
  }
  const serving = (p, apis) => !PROVIDER_INFO[p].protocols || apis.some(a => PROVIDER_INFO[p].protocols.includes(a));
  const providersOf = r => PROVIDERS.filter(p => !r || consumersOf(r).every(apis => serving(p, apis)));
  // What part of a recipe a provider cannot serve, as the Model step names it beside a greyed provider; '' when it serves all.
  function refusedPart(r, p) {
    if (!isStandard(r)) return serving(p, ['chat']) ? '' : 'this recipe';
    const b = standardBench(r) || {}, all = standard().agents.concat(standard().modules);
    const of = k => all.find(o => o.key === k) || (b.setups || []).find(x => x.key === k) || {};
    const k = chosenOf(r).filter(k => !(b.controls || []).some(c => c.key === k)).find(k => !serving(p, of(k).apis || ['chat']));
    return k === undefined ? '' : of(k).label || (b.label || 'the benchmark') + ' as published';
  }
  const recipeProvider = r => isStandard(r) ? r.provider : providerOf(r, r.model || r.userModel);
  const choiceOf = r => recipeProvider(r) === 'custom' && r.endpoint ? 'custom:' + r.endpoint : recipeProvider(r);
  // The Model step's choice into the recipe: its provider, and for a named endpoint its id.
  // a provider that routes no model to several takes no Served by: a pin made for OpenRouter is dropped with it
  function setChoice(r, c) {
    unpicked.delete(r); r.provider = kindOf(c); keepEndpoint(r, {endpoint: endpointOf(c)});
    for (const role of SERVED_ROLES) if (kindOf(roleChoiceOf(r, role)) !== 'openrouter' && r.served_by) setServed(r, role, []);
  }
  // A judge's or user simulator's own provider (recipe.py: judge_provider, simulator_provider), a choice as the Model
  // step offers it; none, or the agent's, is the agent's. Both speak chat. Its pin goes when it leaves OpenRouter.
  const isChoice = c => typeof c === 'string' && PROVIDERS.includes(kindOf(c)) && (c === kindOf(c) || (kindOf(c) === 'custom' && ENDPOINT_ID.test(endpointOf(c))));
  const ownRole = (r, role) => role !== 'model' && !!r[role + '_provider'];
  const roleChoiceOf = (r, role) => ownRole(r, role) ? r[role + '_provider'] : choiceOf(r);
  const roleProvidersOf = () => PROVIDERS.filter(p => serving(p, ['chat']));
  function setRoleChoice(r, role, c) {
    if (!c || c === choiceOf(r) || !isChoice(c)) delete r[role + '_provider']; else r[role + '_provider'] = c;
    if (kindOf(roleChoiceOf(r, role)) !== 'openrouter' && r.served_by) setServed(r, role, []);
    return r;
  }
  // The judge and user simulator a run calls: a control never asks the simulator (recipe.py, roles).
  const rolesRun = r => {
    const b = standardBench(r);
    return [...(judgesRun(r) ? ['judge'] : []), ...(b && b.simulator && chosenOf(r).some(k => !(b.controls || []).some(c => c.key === k)) ? ['simulator'] : [])];
  };
  // Controls alone whose judge runs on its own provider: nothing calls the agent's, and the run is the judge's alone.
  const agentIdle = r => { const b = standardBench(r), c = chosenOf(r); return !!b && judgesRun(r) && ownRole(r, 'judge') && c.length > 0 && c.every(k => (b.controls || []).some(x => x.key === k)); };
  // The role Run waits for, or '': one on the agent's provider that serves no chat, or one on its own provider not
  // set here (recipe.py says the same).
  const unserved = r => PROVIDERS.includes(r.provider) && !serving(r.provider, ['chat']) && rolesRun(r).find(x => !ownRole(r, x)) || '';
  const blockedRole = r => !isStandard(r) || standardKeyless(r) ? '' : unserved(r)
    || schema.credentials && rolesRun(r).find(x => ownRole(r, x) && !available().includes(roleChoiceOf(r, x))) || '';
  // The provider whose key Run waits for: the agent's, else that role's; none when a provider serves no chat.
  const blockedProvider = r => agentBlocker(r) || !blockedRole(r) ? choiceOf(r) : unserved(r) ? '' : roleChoiceOf(r, blockedRole(r));
  // Why Run cannot start this recipe here, or '': one of its providers is not one of those. A recipe naming one keeps
  // it, said, until another is chosen - never switched behind the person's back. The server refuses the same
  // (web/execute.py, providers_problem). `at`: where a provider is chosen, '' on the Model step itself.
  function providerBlocker(r, at = ' on the Model step') {
    const role = agentBlocker(r) ? '' : blockedRole(r), c = role && roleChoiceOf(r, role);
    if (!role) return agentBlocker(r, at);
    const name = role === 'judge' ? 'judge' : 'user simulator';
    if (!ownRole(r, role)) return labelOf(c) + ' does not serve what the ' + name + ' speaks. Choose a provider for the ' + name + at + '.';
    return 'The ' + name + ' runs on ' + labelOf(c) + ', and ' + needsOf(c)
      + ' is not set in Settings. Choose another provider for it' + at + ', or set it in Settings.';
  }
  // The agent's provider p cannot serve a part of the recipe.
  const agentUnserved = (r, p) => PROVIDERS.includes(kindOf(p)) && !providersOf(r).includes(kindOf(p));
  // providerBlocker is a provider that cannot serve the agent or a role, which recipe.py checks too, not a key.
  const unservedBlocker = r => agentBlocker(r) ? agentUnserved(r, choiceOf(r)) : !!(blockedRole(r) && unserved(r));
  // providerBlocker, unless a standard recipe's compile, `errors`, says it under Model: an unservedBlocker. Review and
  // the Recipes page say each problem once.
  const unsaidBlocker = (r, errors) => isStandard(r) && unservedBlocker(r) && (errors || []).some(e => e.step === STEP.model) ? '' : providerBlocker(r);
  function agentBlocker(r, at = ' on the Model step') {
    if (!schema.credentials || (!isStandard(r) && !needsCredentials(r))) return '';
    if (isStandard(r) && standardKeyless(r)) return '';      // a control of an unjudged benchmark is handed no key (execution.Plan.keyless)
    if (isStandard(r) && agentIdle(r)) return '';            // controls whose judge has its own provider: the run's one (recipe.py)
    const offered = providersOf(r), have = available().filter(p => offered.includes(kindOf(p))), p = choiceOf(r);
    const or = xs => xs.slice(0, -1).join(', ') + (xs.length > 1 ? ' or ' : '') + xs[xs.length - 1];
    if (have.includes(p)) return '';
    if (agentUnserved(r, p))
      return labelOf(p) + ' does not serve what this recipe\'s agent speaks. Choose ' + or(offered.map(labelOf)) + at + '.';
    if (!available().length) return 'Add a model provider in Settings to run it.';
    if (!have.length) return 'Run needs a model key, and none is set in Settings: set ' + or(offered.map(x => PROVIDER_NEEDS[x])) + ' there.';
    if (((schema.credentials || {}).broken || []).includes(p))
      return 'This recipe runs on ' + labelOf(p) + ', and its URL in Settings holds a credential or is not an http(s) URL. Put the key in the Key field in Settings.';
    return 'This recipe runs on ' + labelOf(p) + ', and ' + needsOf(p) + ' is not set in Settings. Choose '
      + or(have.map(labelOf)) + at + ' to run it, or set it in Settings.';
  }
  // Harbor's registry agents: routed by prefix; an OpenAI-compatible endpoint is spelled openai/.
  const agentModel = (r, m = r.model) => (providerOf(r, m) === 'openrouter' ? 'openrouter' : 'openai') + '/' + (r.modelFormat === 'provider-id' ? String(m || '') : bareModel(m));
  // The τ² simulated user and judge: litellm with OPENAI_API_KEY + OPENAI_BASE_URL, whatever the provider.
  const tau2Model = (m, r) => 'openai/' + (r.modelFormat === 'provider-id' ? String(m || '') : bareModel(m));
  // The τ³ reference agent: litellm-native, with the provider's own key name bound beside it (credentialBindings).
  // The τ³ runtime container reads that same name too: τ²'s OpenRouter embedder takes OPENROUTER_API_KEY and nothing
  // else, so every part of a τ³ run on OpenRouter carries it, including the reference agent.
  const litellmModel = (r, m = r.model) => agentModel(r, m);
  const benchmarkCallsModel = r => r.benchmark === 'tau3-bench';
  const needsCredentials = r => benchmarkCallsModel(r) || r.agents.some(id => !agentById(id, r)?.control);
  function credentialBindings(r, agentId) {
    if (!needsCredentials(r)) return [];
    const agentCallsModel = agentId ? !agentById(agentId, r)?.control : r.agents.some(id => !agentById(id, r)?.control);
    if (!agentCallsModel && !benchmarkCallsModel(r)) return [];
    const keyTargets = [...(agentCallsModel ? ['LLM_API_KEY'] : []), 'OPENAI_API_KEY', ...((agentId === 'tau3-llm-agent' || benchmarkCallsModel(r)) && providerOf(r, r.model) === 'openrouter' ? ['OPENROUTER_API_KEY'] : [])];
    const urlTargets = [...(agentCallsModel ? ['LLM_BASE_URL'] : []), 'OPENAI_BASE_URL'];
    return [{source: r.keyEnv, targets: keyTargets}, ...(r.urlEnv ? [{source: r.urlEnv, targets: urlTargets}] : [])];
  }
  function benchmarks() {
    return schema.benchmarks.filter(b => b.harness.includes('harbor'));
  }
  // Why a benchmark cannot be launched on Harbor, or '' when it can.
  function routeBlocker(key) {
    if (key === 'custom') return '';
    if (benchmarks().some(b => b.key === key)) return '';
    const b = schema.benchmarks.find(b => b.key === key);
    if (!b) return 'This benchmark has no supported launch adapter.';
    return b.title + ' has no Harbor route; the harness it runs on is not available here.';
  }
  function dataset(r) { return schema.datasets.find(d => d.benchmark === r.benchmark) || null; }
  // How many tasks an unlimited recipe would run: the catalogue's count for the benchmark's dataset, 0 when it has none.
  const taskCount = r => Number(dataset(r)?.tasks) || 0;
  const datasetLabel = r => ['local','generate'].includes(r.source) ? r.path : r.dataset;
  // Where a reference agent's adapter checkout is: the recipe's own path for
  // it, else the vocabulary's default. `~` is the run target's home.
  const adapterPath = (r, id) => (r.adapterPaths && r.adapterPaths[id]) || agentById(id, r)?.pythonpath || '';
  function sources(r) {
    const d = dataset(r), options = [];
    if (d?.hub) options.push(['hub', d.hub.includes('(private)') ? 'Private hub' : 'Harbor hub']);
    else if (d?.registry) options.push(['registry', 'Versioned registry']);
    else if (!d) options.push(['registry', 'Registry or hub']);
    options.push(['local', 'Local folder']);
    if (d && !d.hub && !d.registry) options.push(['registry', 'Registry or hub']);
    if (d?.generate) options.push(['generate', 'Generate tasks']);
    return options;
  }
  function setBenchmark(r, key) {
    r.model_choice = 'any';
    r.benchmark = key;
    const d = dataset(r);
    r.source = sources(r)[0][0];
    r.dataset = d?.registry || '';
    r.path = '';   // a Harbor folder is typed, never pre-filled: the usual one is the placeholder
    return r;
  }
  function create() {
    const r = {version: 1, harness: 'harbor', name: 'harbor-experiment', title: 'Harbor experiment', benchmark: '', source: '', dataset: '', path: '',
      generatorRoot: '', agents: [], harbor: {kind: 'release', version: '', extras: []},
      customAgents: [], model_choice: 'any', provider: firstAvailable(providersOf({}), providerOf({}, schema.defaultModel || '')), model: '', userModel: '', evalModel: '', keyEnv: (schema.credentialVars && schema.credentialVars.key) || 'API_TOKEN', urlEnv: schema.credentialVars ? (schema.credentialVars.url || '') : 'API_URL',
      tasks: '', concurrency: 1, retries: 0,
      timeoutMultiplier: 1, agentMinutes: '', attempts: '', setupTimeoutMultiplier: '', verifierTimeoutMultiplier: '', buildTimeoutMultiplier: '', harborDev: '', include: '', output: 'jobs',
      where: 'local', adapterPaths: {}, params: defaults(), custom: []};
    adoptModel(r, r.provider, schema.defaultModel || '');
    const b = benchmarks().find(b => b.key === 'tau3-bench') || benchmarks()[0];
    return setBenchmark(r, b?.key || 'custom');
  }
  // Harbor's --agent-timeout-multiplier scales every per-phase timeout the
  // selected tasks declare. The catalogue records those declarations where a
  // real run has shown them (phase timeout_sec on the feed ÷ the run's
  // multiplier); a benchmark without a recording gets no numbers, only the rule.
  const PHASES = [['env_setup', 'Environment setup'], ['agent_setup', 'Agent setup'], ['agent_run', 'Execution'], ['verify', 'Verifier']];
  function declaredTimeouts(r) {
    const t = schema.benchmarks.find(b => b.key === r.benchmark)?.timeouts;
    return t && PHASES.every(([k]) => Number.isFinite(Number(t[k])) && Number(t[k]) > 0) ? t : null;
  }
  // Each phase has its own Harbor multiplier; the recipe keeps the multipliers
  // (that is what Harbor takes), and the page shows minutes where the
  // benchmark's declared timeouts are recorded.
  const PHASE_FIELD = {env_setup: 'buildTimeoutMultiplier', agent_setup: 'setupTimeoutMultiplier', agent_run: 'timeoutMultiplier', verify: 'verifierTimeoutMultiplier'};
  const phaseMultiplier = (r, key) => { const v = r[PHASE_FIELD[key]]; return v === '' || v == null ? 1 : Number(v); };
  function effectiveTimeouts(r) {
    const t = declaredTimeouts(r);
    if (!t) return null;
    return {phases: PHASES.map(([key, label]) => {
      const m = phaseMultiplier(r, key), ok = Number.isFinite(m) && m > 0;
      return {key, label, field: PHASE_FIELD[key], declared: Number(t[key]), multiplier: m, effective: ok ? Math.round(Number(t[key]) * m) : null,
              minutes: ok ? Math.round(Number(t[key]) * m / 60 * 100) / 100 : null};
    })};
  }
  // The absolute form of the same knob: minutes a phase may take per trial,
  // turned into that phase's multiplier against its declared timeout. The
  // agent phase keeps `agentMinutes` as typed; the others are derived.
  function setPhaseMinutes(r, key, minutes) {
    const t = declaredTimeouts(r), v = minutes === '' || minutes == null ? '' : Number(minutes);
    if (key === 'agent_run') r.agentMinutes = v;
    if (!t) return r;
    if (v === '') { if (key !== 'agent_run') r[PHASE_FIELD[key]] = ''; return r; }
    if (Number(v) > 0) r[PHASE_FIELD[key]] = Math.round(Number(v) * 60 / Number(t[key]) * 1000) / 1000;
    return r;
  }
  // Which Harbor runs a recipe.
  //
  // A recipe pins its Harbor (`r.harbor`, chosen on the Runner step): a
  // release of the official package on PyPI, `{kind: 'release', version,
  // extras}`, or a repository - a private fork included - at a commit,
  // `{kind: 'repo', repo, revisionKind, revision, commit, extras}`, the
  // commit being the pin a branch or a tag resolved to. Run builds a repository
  // on this machine and runs it here or on a host (nullius/harbor/source.py).
  //
  const HARBOR_VERSION = /^[0-9][0-9A-Za-z.+!-]{0,63}$/, HARBOR_EXTRA = /^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$/, COMMIT = /^[0-9a-f]{40}$/;
  // A repository as git is given it: owner/name is GitHub over https; a URL or user@host:path as typed (nullius/gitrefs.py url_of).
  function harborRepoUrl(text) {
    const t = String(text || '').trim(), m = t.match(/^([A-Za-z0-9_.-]+)\/([A-Za-z0-9_.-]+)$/);
    if (!t || t.startsWith('-') || /[\s\x00-\x1f]/.test(t)) return '';
    if (m && !t.startsWith('.')) return 'https://github.com/' + m[1] + '/' + m[2].replace(/\.git$/, '') + '.git';
    return /^(?:https?|ssh|git|file):\/\/\S+$/.test(t) || /^[A-Za-z0-9_.-]+@[A-Za-z0-9_.-]+:\S+$/.test(t) ? t : '';
  }
  const repoLabel = url => (String(url).match(/^(?:https:\/\/github\.com\/|ssh:\/\/git@github\.com\/|git@github\.com:)([A-Za-z0-9_.-]+\/[A-Za-z0-9_.-]+?)(?:\.git)?\/?$/) || [])[1] || url;
  // The recipe's pin when it names one completely, else null.
  function harborPin(r) {
    const h = r.harbor || {}, extras = [...new Set((Array.isArray(h.extras) ? h.extras : []).filter(x => HARBOR_EXTRA.test(x)))].sort();
    if (h.kind === 'release') return HARBOR_VERSION.test(h.version || '') ? {kind: 'release', version: h.version, extras} : null;
    if (h.kind !== 'repo' || !harborRepoUrl(h.repo) || !COMMIT.test(h.commit || '')) return null;
    const revisionKind = ['branch', 'tag', 'commit'].includes(h.revisionKind) ? h.revisionKind : 'commit';
    return {kind: 'repo', repo: String(h.repo).trim(), url: harborRepoUrl(h.repo), revisionKind, revision: h.revision || h.commit, commit: h.commit, extras};
  }
  // What is wrong with a pin half-chosen; '' for a complete pin and for none chosen at all (a release not picked yet).
  function harborProblem(r) {
    const h = r.harbor || {};
    if (h.kind === 'release') return !h.version || HARBOR_VERSION.test(h.version) ? '' : h.version + ' is not a Harbor release version.';
    if (h.kind !== 'repo') return '';
    if (!harborRepoUrl(h.repo)) return 'Enter the repository that holds the Harbor: owner/name on GitHub, or a git URL.';
    return COMMIT.test(h.commit || '') ? '' : 'Choose a branch, a tag or a full commit of ' + repoLabel(harborRepoUrl(h.repo)) + ': the pin is a commit.';
  }
  // The directory the server keeps a pin in (source.key_of): what its scan is asked by.
  const harborKey = pin => pin.kind === 'release' ? 'release-' + pin.version : 'git-' + pin.commit;
  // What `uvx --from` installs: the release from PyPI, or the repository at the pinned commit (a URL uv clones; scp-like becomes ssh://).
  function harborSpec(pin) {
    const ex = pin.extras.length ? '[' + pin.extras.join(',') + ']' : '';
    if (pin.kind === 'release') return 'harbor' + ex + '==' + pin.version;
    const scp = pin.url.match(/^([A-Za-z0-9_.-]+@[A-Za-z0-9_.-]+):(.*)$/);
    return 'harbor' + ex + ' @ git+' + (scp ? 'ssh://' + scp[1] + '/' + scp[2].replace(/^\//, '') : pin.url) + '@' + pin.commit;
  }
  function harborLabel(pin) {
    const ex = pin.extras.length ? ' · extras ' + pin.extras.join(', ') : '';
    if (pin.kind === 'release') return 'harbor ' + pin.version + ' · PyPI' + ex;
    const at = pin.commit.slice(0, 12);
    return 'harbor from ' + repoLabel(pin.url) + ' · ' + (pin.revisionKind === 'commit' ? 'commit ' + at : pin.revisionKind + ' ' + pin.revision + ' at ' + at) + ex;
  }
  function harborExecutable(r) {
    if (r.harborDev) return {kind: 'development', executable: r.harborDev, command: path(r.harborDev), label: 'development · ' + r.harborDev + ' · not a release'};
    const pin = harborPin(r);
    if (pin) return {kind: pin.kind, executable: 'harbor', command: 'uvx --from ' + q(harborSpec(pin)) + ' harbor', label: harborLabel(pin), pin};
    return {kind: 'path', executable: 'harbor', command: 'harbor', label: 'harbor from PATH'};
  }
  function scopes() {
    return [['agent', 'Agent · --ak'], ['harness', 'Harness option'], ['environment', 'Environment · --ek'], ['verifier', 'Verifier kwarg']];
  }
  // `harbor run` options the named fields already write; a custom one of these would be a duplicate flag.
  const RESERVED = ['agent','a','model','m','dataset','d','path','p','n-tasks','l','n-concurrent','n','max-retries','r','env','e','job-name','jobs-dir','o','agent-timeout-multiplier','include-task-name','i','ak','agent-kwarg','ek','environment-kwarg','verifier-kwarg','agent-env','ae'];
  function validate(r) {
    const errors = [], notes = [];
    const add = (step, message, group, unset) => errors.push({step, message, ...(group ? {group} : {}), ...(unset ? {unset} : {})});
    if (isStandard(r)) return {errors, notes};   // compiled and checked by the server, from its definition files
    if (r.harness !== 'harbor') { add(STEP.runner, RUNNER_GONE); return {errors, notes}; }
    const blocker = routeBlocker(r.benchmark);
    if (blocker) add(STEP.benchmark, blocker);
    if (!sources(r).some(([s]) => s === r.source)) add(STEP.dataset, 'Choose a dataset source supported by this benchmark.');
    const local = r.source === 'local';
    if (local && !r.path.trim()) add(STEP.dataset, 'Enter the local task folder.');
    if (!local && r.source !== 'generate' && !r.dataset.trim()) add(STEP.dataset, 'Enter a dataset reference.');
    if (r.dataset.includes('<') || r.dataset.includes('>')) add(STEP.dataset, 'Replace the placeholder with a real dataset or task.');
    if (r.source === 'generate') {
      if (!r.generatorRoot.trim() || !r.path.trim()) add(STEP.dataset, 'Set the generator checkout and the folder the tasks are written to.');
    }
    if (!Array.isArray(r.agents) || !r.agents.length) add(STEP.agent, 'Choose at least one agent.');
    const hp = harborProblem(r);
    if (hp) add(STEP.runner, hp);
    for (const id of r.agents) if (!agentById(id, r)) add(STEP.agent, customIndex(id) >= 0 ? 'Custom agent ' + id + ' has no import path.' : id + ' is not an agent this builder offers' + (scannedAgents ? '' : ' until the recipe\'s Harbor is scanned (Runner step)') + '; or name it as a custom agent (module:Class) instead.');
    for (const id of r.agents) { const a = agentById(id, r); if (a?.benchmarks && !a.benchmarks.includes(r.benchmark)) add(STEP.agent, a.label + ' runs only on ' + a.benchmarks.join(', ') + '.'); }
    r.customAgents.forEach((p, i) => { if (r.agents.includes('custom-' + i) && !/^[\w.]+:[\w.]+$/.test(p)) add(STEP.agent, 'Custom agent ' + (i + 1) + ' must use module:Class syntax.'); });
    const callsModel = needsCredentials(r);
    // τ³ with control agents only: the customer model is the one that matters, and the form asks for that one.
    const named = r.model.trim() || (benchmarkCallsModel(r) && r.agents.every(id => agentById(id, r)?.control) ? (r.userModel || '').trim() : '');
    if (callsModel && r.model_choice === 'paper') {
      const allowed = Object.values(paperModels(r).sent?.[r.provider] || {});
      if (!allowed.includes(r.model)) add(STEP.model, 'Choose one of the paper models on this provider.', '', !r.model);
    }
    if (callsModel && !named) add(STEP.model, benchmarkCallsModel(r) ? 'Enter a model for the agent and/or simulated user and evaluator.' : 'Enter a model.', '', true);
    if (callsModel && !PROVIDERS.includes(r.provider)) add(STEP.model, 'Choose a provider: OpenRouter, OpenAI, Anthropic, Google or a custom provider.');
    for (const [key,label] of [['keyEnv','API key source variable'],['urlEnv','Endpoint source variable']]) {
      if (callsModel && (key !== 'urlEnv' || r[key]) && !/^[A-Z_][A-Z0-9_]*$/.test(r[key])) add(STEP.model, label + ' must be an environment variable name.');
    }
    if (callsModel && benchmarkCallsModel(r) && providerOf(r, r.model || r.userModel) !== 'openai' && !r.urlEnv) add(STEP.model, 'A non-OpenAI model needs an endpoint source variable.');
    if (!/^[a-zA-Z0-9][a-zA-Z0-9._-]*$/.test(r.name)) add(STEP.limits, 'Recipe name may contain letters, numbers, dots, underscores and hyphens.');
    if (!r.output.trim()) add(STEP.limits, 'Enter the output directory.');
    for (const key of ['tasks','concurrency']) {
      if (key === 'tasks' && r.tasks === '') continue;                    // empty: every task, no limit written
      if (!Number.isInteger(Number(r[key])) || Number(r[key]) < 1) add(STEP.limits, key + ' must be an integer of at least 1, or empty for every task.');
    }
    // empty: none, as the standard's field reads it
    if (r.retries !== '' && r.retries != null && (!Number.isInteger(Number(r.retries)) || Number(r.retries) < 0)) add(STEP.limits, 'Retries after an error must be a whole number of at least 0, or empty.');
    if (!Number.isFinite(Number(r.timeoutMultiplier)) || !(Number(r.timeoutMultiplier) > 0)) add(STEP.agent, 'Timeout multiplier must be positive.', 'Common');
    // Common trial settings (Harbor's own per-trial flags): empty means the flag is not written.
    for (const [key, label] of COMMON) if (r[key] !== '' && (!Number.isFinite(Number(r[key])) || !(Number(r[key]) > 0))) add(STEP.agent, label + ' must be a positive number, or empty.', 'Common');
    if (r.attempts !== '' && (!Number.isInteger(Number(r.attempts)) || Number(r.attempts) < 1)) add(STEP.agent, 'Attempts per task must be a whole number of at least 1, or empty.', 'Common');
    if (r.agentMinutes !== '' && r.agentMinutes != null) {
      if (!Number.isFinite(Number(r.agentMinutes)) || !(Number(r.agentMinutes) > 0)) add(STEP.limits, 'Max agent time per trial must be a positive number of minutes.');
      else if (!declaredTimeouts(r)) add(STEP.limits, 'No run has recorded this benchmark\'s declared timeouts, so minutes cannot be turned into a multiplier here; set the multiplier directly.');
    }
    if (r.harborDev && !/^(\/|~\/|\.{1,2}\/)/.test(r.harborDev)) add(STEP.limits, 'A development Harbor executable must be a path (absolute, ~/ or ./), not a program name.');
    // The shared agent parameters (the MCP call timeout): each a valid value of its type, or left to its default.
    for (const p of parameters()) {
      const v = r.params[p.key];
      if (v == null || v === '') continue;
      if ((p.type === 'integer' || p.type === 'number') && (!Number.isFinite(Number(v)) || (p.type === 'integer' && !Number.isInteger(Number(v))) || (p.min != null && Number(v) < p.min) || (p.max != null && Number(v) > p.max)))
        add(STEP.agent, 'Enter a valid ' + p.label.toLowerCase() + '.', p.group);
    }
    const seen = new Set(), parameterNames = new Set(parameters().map(p => p.key));
    for (const p of r.custom) {
      const customError = message => add(STEP.agent, message, 'Extra parameters');
      if (!scopes().some(([s]) => s === p.scope)) { customError('Choose a valid custom-parameter scope.'); continue; }
      if (!/^[a-zA-Z][a-zA-Z0-9_-]*$/.test(p.key)) customError('Parameter names must contain letters, numbers, underscores or hyphens.');
      if (secret(p.key)) customError('Use environment references for credentials; do not put them in custom parameters.');
      const id = p.scope + ':' + (p.agent || '') + ':' + p.key;
      if (seen.has(id)) customError('Duplicate parameter: ' + p.key);
      seen.add(id);
      if (p.scope === 'agent' && (parameterNames.has(p.key) || ['model','api_key','base_url','agent_timeout_sec','mcp_servers'].includes(p.key))) customError('Use the named field or task definition for ' + p.key + '.');
      if (p.scope === 'harness' && RESERVED.includes(p.key)) customError('Use the named field for ' + p.key + '.');
      if (!['string','number','boolean','JSON','flag'].includes(p.type)) customError('Choose a parameter type.');
      if (p.type === 'number' && (String(p.value).trim() === '' || !Number.isFinite(Number(p.value)))) customError(p.key + ' requires a number.');
      if (p.type === 'boolean' && !['true','false'].includes(String(p.value))) customError(p.key + ' requires true or false.');
      if (p.type === 'flag' && p.scope !== 'harness') customError('Flag without value is only supported for harness CLI options.');
      if (p.type === 'JSON') { try { JSON.parse(p.value); } catch { customError(p.key + ' requires valid JSON.'); } }
      notes.push('Custom ' + p.scope + ' parameter ' + (p.key || '(unnamed)') + ': check support in your installed version.');
    }
    if (harborExecutable(r).kind === 'development') notes.push('Development Harbor executable: ' + r.harborDev + ' is a checkout, not an immutable release; runs from it are development evidence.');
    else if (harborExecutable(r).kind === 'path' && !hp) notes.push('Choose Harbor on the Runner step.');
    // an agent that calls its own vendor (Cursor's CLI agent) needs that vendor's key: Settings, Custom keys
    const held = (schema.credentials || {}).agent_keys || [];
    for (const id of r.agents) {
      const want = (schema.agentNeeds || {})[agentById(id, r)?.arg || id];
      if (want && !want.some(k => held.includes(k))) notes.push((agentById(id, r)?.label || id) + ' needs ' + want.join(' or ') + ' of its own: add it in Settings, Custom keys, or its trials fail at the start.');
    }
    return {errors, notes: [...new Set(notes)]};
  }
  const customValue = p => p.type === 'number' ? Number(p.value) : p.type === 'boolean' ? String(p.value) === 'true' : p.type === 'JSON' ? JSON.parse(p.value) : p.value;
  // Harbor's per-trial settings every selected agent shares; `timeoutMultiplier`
  // (the agent phase), retries, concurrency and the task limit are on Limits.
  const COMMON = [['setupTimeoutMultiplier', 'Agent setup timeout multiplier'], ['verifierTimeoutMultiplier', 'Verifier timeout multiplier'], ['buildTimeoutMultiplier', 'Environment build timeout multiplier']];
  const COMMON_FLAGS = {setupTimeoutMultiplier: '--agent-setup-timeout-multiplier', verifierTimeoutMultiplier: '--verifier-timeout-multiplier', buildTimeoutMultiplier: '--environment-build-timeout-multiplier'};
  const commonFlags = r => [...(r.attempts !== '' ? ['--n-attempts ' + Number(r.attempts)] : []), ...COMMON.filter(([k]) => r[k] !== '').map(([k]) => COMMON_FLAGS[k] + ' ' + Number(r[k]))];
  const agentCustom = (r, id) => r.custom.filter(p => p.scope === 'agent' && (!p.agent || p.agent === id));
  const cliExtras = r => r.custom.filter(p => p.scope === 'harness').map(p => '--' + p.key + (p.type === 'flag' ? '' : '=' + q(textValue(customValue(p)))));
  function compile(r, {runner = false} = {}) {
    const checks = validate(r);
    if (checks.errors.length) return {...checks, artifacts: []};
    const artifacts = [], add = (id, label, filename, language, cwd, text) => artifacts.push({id,label,filename,language,cwd,text});
    let run = '';
    {
      let taskPath = r.path;
      for (const id of r.agents) {
        const a = agentById(id, r), model = !a.control;
        const prefix = credentialBindings(r, id).flatMap(b => b.targets.map(target => target+'='+env(b.source)));
        // A custom module:Class agent is imported from the directory the script runs in.
        if (a.custom) prefix.push('PYTHONPATH=$PWD');
        const adapter = adapterPath(r, id);
        if (adapter) prefix.push('PYTHONPATH='+path(adapter));
        // τ³: the simulated user and the evaluator are model calls too; they follow the agent's model and endpoint.
        if (benchmarkCallsModel(r)) prefix.push('TAU2_USER_MODEL='+q(tau2Model(r.userModel || r.model, r)),'TAU2_NL_ASSERTIONS_MODEL='+q(tau2Model(r.evalModel || r.userModel || r.model, r)),"TAU2_USER_REASONING_EFFORT=''");
        const exe = harborExecutable(r);
        // A runner (Run from the Review step, here or on a host) sets the
        // credentials and the three paths as environment; the script names
        // them and nothing else about where it runs.
        const parts = [...prefix, runner ? '"$NULLIUS_HARBOR" run' : exe.command+' run',
          (['local','generate'].includes(r.source)?'-p '+(runner && r.source === 'local' ? '"$NULLIUS_TASKS"' : path(taskPath)):'-d '+q(r.dataset)),
          '--env docker','--agent '+q(a.arg),'--yes'];   // the tasks' environment variables were reviewed here; the script runs unattended
        if (model) parts.push('--model '+q(id === 'tau3-llm-agent' ? litellmModel(r) : agentModel(r)));
        parts.push(...agentCustom(r, id).map(p=>'--ak '+q(p.key+'='+kwargValue(customValue(p)))));
        // The reference agent's tool timeout follows the shared MCP timeout, so both agents wait the same.
        if (id === 'tau3-llm-agent' && r.params.mcp_timeout_s !== '' && r.params.mcp_timeout_s != null) parts.push('--ak '+q('tool_timeout_sec='+Number(r.params.mcp_timeout_s)));
        parts.push(...(r.tasks === '' ? [] : ['--n-tasks '+r.tasks]),'--n-concurrent '+r.concurrency,'--max-retries '+(r.retries === '' || r.retries == null ? 0 : Number(r.retries)),
          '--agent-timeout-multiplier '+r.timeoutMultiplier,'--job-name '+q(r.name+(r.agents.length>1?'-'+id:'')), '--jobs-dir '+(runner ? '"$NULLIUS_JOBS"' : path(r.output)));
        if (r.include) parts.push('--include-task-name '+q(r.include));
        parts.push(...commonFlags(r));
        for (const p of r.custom.filter(p=>['environment','verifier'].includes(p.scope))) parts.push((p.scope==='environment'?'--ek ':'--verifier-kwarg ')+q(p.key+'='+kwargValue(customValue(p))));
        parts.push(...cliExtras(r));
        run = join(parts);
        // A runner part runs from the run directory on whatever machine was chosen: the
        // adapter directory is checked there before Harbor starts, and a missing one is
        // said by name instead of an import error from inside Harbor.
        if (runner && adapter) run = 'nullius_adapter='+path(adapter)+'\n[ -d "$nullius_adapter" ] || { printf \'%s\\n\' "'+a.label.replace(/"/g, '')+' needs its adapter directory on this machine: $nullius_adapter is missing" >&2; exit 2; }\n'+run;
        add('run-'+id,a.label+' run',r.name+'-'+id+'.sh','shell','Working directory',run);
      }
    }
    return {...checks, artifacts};
  }
  // What Run on the Review step posts: the run commands with the paths as
  // environment names (the harbor on the target's PATH among them) and the
  // task folder they read. Says plainly what cannot run from here yet.
  function runnable(r) {
    const errors = [];
    if (r.source === 'generate') errors.push('Generated tasks: run the generator first, then point the recipe at its output folder.');
    if (r.agents.some(id => agentById(id, r)?.custom)) errors.push('A custom agent is imported from its configured module.');
    if (harborExecutable(r).kind === 'development') errors.push('A development Harbor cannot run here. Choose a release or repository on the Runner step.');
    else if (!harborPin(r)) errors.push('Choose the Harbor that runs this recipe on the Runner step: a release, or a repository at a branch, tag or commit.');
    if (providerBlocker(r)) errors.push(providerBlocker(r));
    if (errors.length) return {errors, script: '', parts: [], tasks: '', model: '', jobs: []};
    const compiled = compile(r, {runner: true});
    if (compiled.errors.length) return {errors: compiled.errors.map(e => e.message), script: '', parts: [], tasks: '', model: '', jobs: []};
    // Controls first - nop, then oracle - so the dataset and the environment are proven before an agent under
    // evaluation spends anything; the runner stops between agents on a failure and asks.
    const rank = id => id === 'nop' ? 0 : id === 'oracle' ? 1 : agentById(id, r)?.control ? 2 : 3;
    const order = [...r.agents].sort((a, b) => rank(a) - rank(b));
    const runs = order.map(id => compiled.artifacts.find(a => a.id === 'run-' + id)).filter(Boolean);
    const script = ['#!/usr/bin/env bash', '# ' + r.name + ': generated by Nullius; NULLIUS_HARBOR, NULLIUS_TASKS, NULLIUS_JOBS and the credentials arrive as environment.',
      'set -uo pipefail', 'status=0', ...runs.map(a => '# ' + a.label + '\n' + a.text + ' || status=1'), 'exit "$status"'].join('\n\n') + '\n';
    const parts = runs.map(a => ({id: a.id.slice(4), label: a.label, script: '#!/usr/bin/env bash\nset -uo pipefail\n' + a.text + '\n'}));
    const jobs = order.map(id => ({name: r.name + (r.agents.length > 1 ? '-' + id : ''), agent: agentById(id, r)?.arg || id, dataset: r.source === 'local' ? r.path.replace(/\/$/, '').split('/').pop() : r.dataset}));
    // No task limit means the whole dataset so Run asks first, with the count when the catalogue knows it.
    // A task-name pattern narrows it to the tasks that match, a number only Harbor knows, so the question names the pattern instead.
    const confirm = r.tasks !== '' ? '' : taskFilter(r)
      ? 'Run the tasks of ' + datasetLabel(r) + ' ' + taskFilter(r) + ' (no limit)?'
      : 'Run every task of ' + datasetLabel(r) + (taskCount(r) ? ' (' + taskCount(r) + ' tasks, no limit)?' : ' (no limit)?');
    return {errors: [], script, parts, tasks: r.source === 'local' ? r.path : '', model: needsCredentials(r) ? agentModel(r, r.model || r.userModel) : '', jobs, confirm};
  }
  // The task-name patterns a run is narrowed by: the Include field, and an exclude written as a custom harness option.
  // Harbor matches them as globs; how many tasks match is known only once it resolves the dataset.
  function taskFilter(r) {
    const exclude = r.custom.filter(p => p.scope === 'harness' && ['exclude-task-name', 'x'].includes(p.key) && p.value).map(p => p.value);
    return [r.include ? 'matching ' + r.include : '', exclude.length ? 'not matching ' + exclude.join(', ') : ''].filter(Boolean).join(' and ');
  }
  function scopeText(r) {
    const filter = taskFilter(r), count = taskCount(r);
    if (r.tasks !== '') return filter ? 'up to ' + r.tasks + ' tasks ' + filter : r.tasks + ' tasks';
    if (filter) return 'tasks ' + filter + (count ? ' (of ' + count + ' in this dataset)' : '');
    return 'every task' + (count ? ' (' + count + ' in this dataset)' : '');
  }
  // What the Review step shows: one row per thing a person is asked to
  // confirm, each with the step that edits it.
  function review(r) {
    const b = benchmarks(r.harness).find(b => b.key === r.benchmark) || {title: 'Custom benchmark', category: 'Custom tasks'};
    const label = id => agentById(id, r)?.label || id;
    const exe = harborExecutable(r);
    return [[STEP.benchmark, 'Benchmark', 'Harbor / ' + b.title],
      [STEP.runner, 'Runner', 'Harbor'],
      [exe.kind === 'development' ? STEP.limits : STEP.runner, 'Harbor', exe.kind === 'path' ? 'not chosen' : exe.label],
      [STEP.dataset, 'Dataset', r.source + ' · ' + (r.source === 'generate' ? r.path : r.source === 'local' ? r.path : r.dataset)],
      [STEP.agent, 'Setup', r.agents.map(label).join(', ')],
      [STEP.model, 'Model', needsCredentials(r) ? (r.benchmark === 'tau3-bench' && r.userModel && r.userModel !== r.model ? (r.model ? agentModel(r) + ' · customer ' : 'customer ') + bareModel(r.userModel) : agentModel(r, r.model || r.userModel)) : 'No model required'],
      [STEP.limits, 'Scope', scopeText(r) + ' · ' + r.concurrency + ' concurrent'],
      [STEP.where, 'Where', whereLabel(r)]];
  }
  const machineLabel = w => w === 'local' ? 'This machine' : (schema.hosts || []).find(x => x.entry === w)?.label || w;
  const whereLabel = r => whereList(r).map(machineLabel).join(' + ');
  function fromJSON(input, notes) {
    const raw = typeof input === 'string' ? JSON.parse(input) : input;
    if (raw && raw.version === 1 && isStandard(raw)) return standardFromJSON(raw, notes);
    if (raw && raw.version === 1 && typeof raw.harness === 'string' && raw.harness && raw.harness !== 'harbor') throw Error(RUNNER_GONE);
    if (!raw || raw.version !== 1 || raw.harness !== 'harbor') throw Error('Unsupported recipe format.');
    const r=create();
    for (const key of Object.keys(r)) {
      if (['params','custom','agents'].includes(key)) continue;
      if (typeof r[key] === 'string' && typeof raw[key] === 'string') r[key]=raw[key];
      if (typeof r[key] === 'number' && typeof raw[key] === 'number') r[key]=raw[key];
      if (['agentMinutes','attempts','setupTimeoutMultiplier','verifierTimeoutMultiplier','buildTimeoutMultiplier'].includes(key) && typeof raw[key] === 'number') r[key]=raw[key];   // '' by default, a number once set
      if (key === 'tasks' && typeof raw[key] === 'number') r[key]=raw[key];                             // '' by default (every task), a number once set
    }
    if (Array.isArray(raw.customAgents)) r.customAgents=raw.customAgents.slice(0,20).map(p=>String(p||''));
    if (raw.adapterPaths && typeof raw.adapterPaths === 'object') for (const [k,v] of Object.entries(raw.adapterPaths)) if (typeof v === 'string' && v) r.adapterPaths[k]=v;
    if (Array.isArray(raw.agents)) r.agents=raw.agents.filter(id=>typeof id==='string');
    // Normalize the single customAgent field into the customAgents list.
    if (r.agents.includes('custom')) { r.customAgents.push(typeof raw.customAgent==='string'?raw.customAgent:''); r.agents=r.agents.map(id=>id==='custom'?'custom-'+(r.customAgents.length-1):id); }
    if (raw.params && typeof raw.params === 'object') for(const key of Object.keys(r.params)) if(own(raw.params,key)) r.params[key]=raw.params[key];
    if (Array.isArray(raw.custom)) r.custom=raw.custom.slice(0,100).map(p=>({scope:String(p.scope||''),key:String(p.key||''),type:String(p.type||'string'),value:String(p.value??''),...(p.agent?{agent:String(p.agent)}:{})}));
    // Infer an omitted provider from the model prefix, then keep the bare model name.
    r.provider = PROVIDERS.includes(raw.provider) ? raw.provider : providerOf({}, raw.model || raw.userModel || '');
    keepEndpoint(r, raw);
    if(raw.modelFormat === 'provider-id')r.modelFormat='provider-id';
    else { const typed = {model: r.model, userModel: r.userModel, evalModel: r.evalModel};
      for (const key of ['model', 'userModel', 'evalModel']) r[key] = bareModel(typed[key]);
      if (typed.model) adoptModel(r, r.provider, typed.model); }
    if (typeof raw.title !== 'string' || !raw.title.trim()) r.title = typeof raw.name === 'string' ? raw.name : r.name;
    // Read pin strings as written; validate checks them. An omitted pin selects no release.
    const h = raw.harbor && typeof raw.harbor === 'object' ? raw.harbor : {}, str = v => typeof v === 'string' ? v : '';
    const extras = Array.isArray(h.extras) ? h.extras.filter(x => typeof x === 'string').slice(0, 40) : [];
    if (h.kind === 'repo') r.harbor = {kind: 'repo', repo: str(h.repo), revisionKind: ['branch', 'tag', 'commit'].includes(h.revisionKind) ? h.revisionKind : 'commit', revision: str(h.revision), commit: str(h.commit), extras};
    else if (h.kind === 'release') r.harbor = {kind: 'release', version: str(h.version), extras};
    return r;
  }
  // "New run like this" for a run that kept no recipe: the recipe its job
  // recorded - parse.launch_of over Harbor's config.json, Harbor's defaults
  // filled in - with the Harbor its lock names. Whatever the record holds that a recipe
  // cannot say comes back as a note naming it; nothing is dropped silently.
  const KWARG_TYPE = v => typeof v === 'number' ? 'number' : typeof v === 'boolean' ? 'boolean' : typeof v === 'string' ? 'string' : 'JSON';
  const NAMED_KWARGS = ['model', 'api_key', 'base_url', 'agent_timeout_sec', 'mcp_servers'];   // validate's "use the named field" list
  function fromJob(like) {
    // a job of the standard: what its own record rebuilds (recipe.py, like), read as a saved recipe is
    if (like && like.recipe) {
      const raw = like.recipe, said = [], gone = [...(like.lost || [])];
      if (!standardBench({benchmark: raw.benchmark})) gone.unshift('benchmark ' + raw.benchmark + ' (not offered here)');
      const made = fromJSON(raw, said);
      if (raw.provider && made.provider !== raw.provider) gone.push('provider ' + raw.provider + ' (not set up here)');
      return {recipe: made, notes: ['Opened from job “' + like.job + '”, as it recorded itself. Run gives it a new name.',
        ...(gone.length ? ['Not carried: ' + gone.join('; ') + '.'] : []), ...said]};
    }
    const L = (like && like.launch) || {}, r = create(), lost = [], notes = [];
    const recorded = (L.agents || []).filter(a => a && a.name);
    if (!recorded.length && like.agent) recorded.push({name: like.agent, model: '', kwargs: {}, env: {}, secret: []});
    // Agents by Harbor's own name for them - the registry name or the import path - never the display label.
    const ran = [];
    r.agents = [];
    for (const a of recorded) {
      const known = agents().find(x => [x.arg, x.id].includes(a.name));
      let id = known && known.id;
      if (!id && a.name.includes(':')) { r.customAgents.push(a.name); id = 'custom-' + (r.customAgents.length - 1); }
      if (!id) { lost.push('agent ' + a.name + ' (not offered here)'); continue; }
      if (!r.agents.includes(id)) r.agents.push(id);
      ran.push([id, a]);
    }
    const m = (recorded.find(a => a.model) || {}).model;
    if (m) adoptModel(r, PROVIDER_PREFIX.test(m) ? '' : r.provider, m);   // the recorded prefix names the provider it ran on
    // The benchmark: the catalogue dataset the job read, else the one its agent exists for.
    const ds = L.dataset || {}, ref = ds.path || (ds.name ? ds.name + (ds.version ? '@' + ds.version : '') : '');
    const match = ref ? schema.datasets.find(d => [d.registry, d.local, d.key].includes(ref) || (ds.name && [d.registry, d.key].includes(ds.name))) : null;
    const offered = key => benchmarks().some(b => b.key === key);
    const declared = [...new Set(r.agents.flatMap(id => agentById(id, r)?.benchmarks || []))].filter(offered);
    setBenchmark(r, match?.benchmark || (declared.length === 1 ? declared[0] : '') || 'custom');
    if (ds.path) { r.source = 'local'; r.path = ds.path; }
    else if (ref) { r.source = match?.hub ? 'hub' : 'registry'; r.dataset = ref; }
    else if (L.tasks) lost.push('its ' + L.tasks + ' tasks named one by one');
    const names = L.task_names || [], excluded = L.exclude_task_names || [];
    if (names.length === 1) r.include = names[0];
    else if (names.length > 1) lost.push('task names ' + names.join(', ') + ' (a recipe takes one include pattern)');
    if (excluded.length === 1) r.custom.push({scope: 'harness', key: 'exclude-task-name', type: 'string', value: excluded[0]});
    else if (excluded.length > 1) lost.push('excluded task names ' + excluded.join(', ') + ' (a recipe takes one)');
    // Limits and timeouts, as Harbor ran them: a key the config left out held Harbor's default, and launch_of filled it in.
    if (Object.keys(L).length) {
      r.tasks = Number(L.n_tasks) > 0 ? Number(L.n_tasks) : '';
      if (Number.isInteger(L.n_concurrent_trials)) r.concurrency = L.n_concurrent_trials;
      if (Number.isInteger(L.max_retries)) r.retries = L.max_retries;
      r.attempts = Number(L.n_attempts) > 1 ? Number(L.n_attempts) : '';
      const all = Number(L.timeout_multiplier ?? 1);
      r.timeoutMultiplier = L.agent_timeout_multiplier ?? all;
      for (const [k, f] of [['agent_setup_timeout_multiplier', 'setupTimeoutMultiplier'], ['verifier_timeout_multiplier', 'verifierTimeoutMultiplier'], ['environment_build_timeout_multiplier', 'buildTimeoutMultiplier']]) if (L[k] != null) r[f] = L[k];
      if (all !== 1) r.custom.push({scope: 'harness', key: 'timeout-multiplier', type: 'number', value: String(all)});
    } else notes.push('This job recorded no config.json: only its agent is carried.');
    // Each agent's parameters: the reference agent's tool timeout, every other one as an extra agent parameter.
    const fields = new Set(parameters().map(p => p.key));
    for (const [id, a] of ran) {
      for (const k of a.secret || []) lost.push(k + ' (a credential; Settings hands the run its key)');
      for (const [k, v] of Object.entries(a.kwargs || {})) {
        if (id === 'tau3-llm-agent' && k === 'tool_timeout_sec') r.params.mcp_timeout_s = v;
        else if (fields.has(k) || NAMED_KWARGS.includes(k) || !/^[a-zA-Z][a-zA-Z0-9_-]*$/.test(k)) lost.push(k + '=' + textValue(v) + ' for ' + a.name);
        else r.custom.push({scope: 'agent', key: k, type: KWARG_TYPE(v), value: typeof v === 'string' ? v : JSON.stringify(v), agent: id});
      }
      for (const [k, v] of Object.entries(a.env || {})) {
        if (r.benchmark === 'tau3-bench' && k === 'TAU2_USER_MODEL') { if (bareModel(v) !== r.model) r.userModel = bareModel(v); }
        else if (r.benchmark === 'tau3-bench' && k === 'TAU2_NL_ASSERTIONS_MODEL') { if (bareModel(v) !== bareModel(r.userModel || r.model)) r.evalModel = bareModel(v); }
        else if (!(r.benchmark === 'tau3-bench' && k === 'TAU2_USER_REASONING_EFFORT')) lost.push('agent environment ' + k);
      }
      if (adapterPath(r, id)) notes.push('A job does not record ' + (agentById(id, r)?.label || id) + '’s adapter directory: ' + adapterPath(r, id) + ' is this builder’s.');
      if (a.model && !agentById(id, r)?.control) {
        const sent = id === 'tau3-llm-agent' ? litellmModel(r) : agentModel(r);
        if (sent !== a.model) notes.push((agentById(id, r)?.label || id) + ' is sent the model as ' + sent + '; the run recorded ' + a.model + '.');
      }
    }
    const env = like.env || L.environment;
    if (env && env !== 'docker') lost.push('environment ' + env + ' (a recipe runs docker)');
    const hv = like.harbor && like.harbor.version;
    // A plain version is what PyPI publishes, so it is pinned as that release and said; a local version (+label) is a fork's build, chosen by its repository.
    const released = hv && !like.harbor.editable && /^\d+(?:\.\d+)*$/.test(hv);
    if (released) { r.harbor = {kind: 'release', version: hv, extras: []}; notes.push('Harbor ' + hv + ' ran this job: this recipe pins harbor ' + hv + ' from PyPI. If that was a fork\'s build, choose its repository on the Runner step.'); }
    else if (hv) notes.push('Harbor ' + hv + ' ran this job, a build PyPI does not publish: choose its repository and commit on the Runner step.');
    if (hv && like.harbor.editable) notes.push('That Harbor was an editable checkout, not a release.');
    lost.push(...(L.unexpressed || []));
    return {recipe: r, notes: ['Opened from job “' + like.job + '”, as it recorded itself. Run gives it a new name.',
      ...(lost.length ? ['Not carried: ' + lost.join('; ') + '.'] : []), ...notes]};
  }
  // ?others=nop,oracle&limit=1 (First steps' free check): those of them the benchmark takes, kept while another one
  // chosen takes them too, and the task limit.
  function withOthers(r, query) {
    const others = String(query.others || '').split(',').filter(Boolean);
    if (others.length) { r.others = [...new Set(others)]; setStandardBenchmark(r, r.benchmark); }
    if (/^[1-9][0-9]*$/.test(query.limit || '')) r.limit = Number(query.limit);
    return r;
  }
  function prefill(query) {
    // ?standard=<benchmark>[&other=<agent or Module>]: the standard's recipe for that pair (the Agents and Modules pages link here).
    if(query.standard) {
      const other = renamed(query.other || ''), r = createStandard(query.standard, other);
      // &way=cli: from the CLI side of an agent's page, its CLI drives it
      if (query.way === 'cli' && r.others.includes(other)) r.options[other] = {...(r.options[other] || {}), way: 'cli'};
      if ((standardBench(r)?.datasets || []).some(d => d.id === query.dataset)) {
        r.datasets = [query.dataset];
        if (query.set) setTaskSet(r, query.dataset, query.set);
      }
      return withOthers(r, query);
    }
    // nothing asked for: the Nullius runner, chosen first; a Harbor recipe comes from its own card
    if(!query.agent&&!query.dataset&&!query.model&&!query.n_tasks&&standard().benchmarks.length)return withOthers(createStandard(), query);
    const r=create(), known=schema.agents.find(a=>[a.id,a.arg,a.label].includes(query.agent))||(query.agent&&schema.agents.find(a=>String(a.arg||'').includes(':')&&String(a.arg).split(':').pop()===query.agent));
    if(query.model)adoptModel(r,PROVIDER_PREFIX.test(query.model)?'':r.provider,query.model);
    if(known)r.agents=[known.id];
    if(query.n_tasks&&Number(query.n_tasks)>0)r.tasks=Number(query.n_tasks);
    if(query.dataset){
      const d=schema.datasets.find(d=>[d.registry,d.local,d.key].includes(query.dataset));
      // a dataset Harbor does not serve (no hub, no registry), of a benchmark the standard runs, opens the standard's recipe
      const b=d&&schema.benchmarks.find(x=>x.key===d.benchmark);
      if(b&&!(d.hub||d.registry)&&standard().benchmarks.some(x=>x.key===b.key))return createStandard(b.key);
      setBenchmark(r,d?.benchmark||'custom');
      if(query.dataset.startsWith('/')||query.dataset.startsWith('.')||query.dataset.startsWith('~')){r.source='local';r.path=query.dataset;}
      // a catalogue dataset named by its key runs under the name Harbor knows it by (its registry), not the key
      else{r.source=d?.hub?'hub':'registry';r.dataset=d&&d.key===query.dataset&&d.registry?d.registry:query.dataset;}
    }
    return r;
  }
  // A link that already names the benchmark (Build a run on its page) opens past it: on the runner when the
  // benchmark runs on both, so the choice is seen, else on its dataset. Anything else starts at the benchmark.
  const openingStep = (query, r) => !(query && (query.standard || query.dataset)) ? STEP.benchmark
    : r && runnersOf(benchKey(r)).length > 1 ? STEP.runner : STEP.dataset;
  // The runners a benchmark has here, Nullius first: its own Harbor folder ('custom') is Harbor's alone.
  const runnersOf = key => [...(standardBench({benchmark: key}) ? ['standard'] : []),
    ...(key === 'custom' || benchmarks().some(b => b.key === key) ? ['harbor'] : [])];
  // The runner a benchmark picked opens: the recipe's own when it has that benchmark, else Nullius before Harbor.
  const runnerFor = (r, key) => { const has = runnersOf(key); return has.includes(r.harness) ? r.harness : has[0] || r.harness; };
  // The benchmark a recipe names, by its key whichever runner it is for (a version of the standard's is its benchmark).
  const benchKey = r => isStandard(r) ? (standardBench(r) || {}).key || r.benchmark : r.benchmark;
  // The page keeps what is on screen as a draft in the browser. Pure halves:
  // the page owns the storage. A draft does not come back when the page was
  // opened for something else - a prefill from a run, or a run's own recipe.
  const OPENED_FOR = ['run','like','saved','dataset','model','agent','n_tasks','standard','other','others','limit'];
  function packDraft(state) {
    return JSON.stringify({version: 1, at: new Date().toISOString(), recipe: state.recipe, step: state.step, steps: STEPS.length, first: 'benchmark', tab: state.tab, saved: state.saved || ''});
  }
  function unpackDraft(text, query, notes) {
    if (!text || Object.keys(query || {}).some(k => OPENED_FOR.includes(k))) return null;
    try {
      const d = JSON.parse(text);
      if (!d || d.version !== 1) return null;
      // Translate saved step indexes using the draft's recorded step count.
      const had = Number.isInteger(d.steps) ? d.steps : STEPS.length - 2;
      let step = Number.isInteger(d.step) ? d.step + (had < STEPS.length - 1 ? 1 : 0) : 0;
      if (Number.isInteger(d.step) && had < STEPS.length && step >= STEP.setup) step += 1;
      if (d.first !== 'benchmark' && (step === 0 || step === 1)) step = 1 - step;   // a draft from when the runner came first
      return {recipe: fromJSON(d.recipe, notes), step: Math.min(step, STEP.review), tab: typeof d.tab === 'string' ? d.tab : 'select',
        at: String(d.at || ''), saved: typeof d.saved === 'string' ? d.saved : ''};
    } catch (e) { return e && e.message === RUNNER_GONE ? {recipe: null, gone: RUNNER_GONE} : null; }
  }
  // What a recipe's Delete asks before anything goes, on the Recipes page and in the builder's Saved recipes; `h` names its dialog.
  const deleteAsk = (item, h, esc) => `<div class="std-how-head"><h2 id="${h}">Delete recipe ${esc(item.name)}</h2></div><div class="launch-delete-acts"><button type="button" class="btn ghost" data-close autofocus>Keep it</button><button type="button" class="btn danger" data-delete="${esc(item.id)}">Delete recipe</button></div>`;
  // A recipe nobody changed: Start over has nothing to ask about. A new one, or that one as a reloaded draft holds it
  // (fromJSON fills in what a new one leaves out). The page's own values are compared as they are: reading would drop the bad ones.
  const atDefaults = r => { const s = JSON.stringify(r); return s === JSON.stringify(prefill({})) || s === JSON.stringify(fromJSON(prefill({}))); };
  return {setTaskSet,keepTaskSets,setStartWith,keepStartWith,networkPresets,nestedDatasets,wholeOf,swapDataset,STANDARD_PHASES,STEPS,STEP,runners,RUNNER_GONE,isStandard,standard,standardBase,standardBench,standardOthers,ownAgentsOf,ownChosen,runsOf,standardKeyless,paperModels,paperListed,paperOffered,leaderboard,setModelChoice,servedRoles,servedList,setServed,reasoningRoles,setReasoning,LEVEL_NAMES,addServed,removeServed,setModelOf,servedModelOf,servedKey,servedCompiled,servedRow,stepShown,refusedPart,chosenOf,toggleParticipant,containerOnly,keepContainer,datasetsOf,judgeOf,whereList,machineLabel,createStandard,setStandardBenchmark,openingStep,runnersOf,runnerFor,benchKey,whereLabel,create,benchmarks,routeBlocker,dataset,sources,setBenchmark,parameters,scopes,validate,compile,runnable,fromJSON,fromJob,prefill,atDefaults,deleteAsk,review,copy,packDraft,unpackDraft,adapterPath,taskCount,PROVIDERS,PROVIDER_LABEL,PROVIDER_NEEDS,available,labelOf,needsOf,choiceOf,setChoice,providersOf,recipeProvider,providerBlocker,unservedBlocker,unsaidBlocker,blockedProvider,roleChoiceOf,setRoleChoice,roleProvidersOf,ownRole,providerOf,bareModel,settleModel,agentModel,quote:q,path,defaults,needsCredentials,credentialBindings,declaredTimeouts,effectiveTimeouts,setPhaseMinutes,PHASES,harborExecutable,harborPin,harborProblem,harborKey,harborRepoUrl,harborLabel,repoLabel,agents,mergeAgents,setScanned,COMMON,agentById};
});
