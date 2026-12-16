/* Shared row selection; filters affect the table alone. Text is always inserted as text. */
(() => {
  let data = JSON.parse(document.getElementById('lb-data').textContent);
  const marks = JSON.parse(document.getElementById('lb-marks').textContent), table = document.getElementById('leaderboard-table');
  /* the view asked, in the address: rows compared on the tasks they share, or each over its own, never compared */
  const mode = data.tasks, shared = mode === 'shared';
  let selected = data.selected, versus = shared ? 'average' : 'none', family = new URLSearchParams(location.search).get('family') === 'domains' ? 'domains' : 'capabilities', measure = new URLSearchParams(location.search).get('measure') === 'mean_score' ? 'mean_score' : 'resolved', metric = 'time', generation = 0, focusBefore = null, returningFocus = false, tableMotion = null;
  const motion=window.LeaderboardMotion;
  /* each number as the command prints it: app/nullius/leaderboard/weights.py states the same rules */
  const NONE = '–';   // no value, as pages print it (NO_VALUE)
  const percent = v => v == null ? NONE : `${Number((v * 100).toFixed(1))}%`;
  /* a time is rounded to the second before it is split, so 119.6 s reads 2m 00s: parse.took */
  const minutes = s => { const t=Math.round(s), m=Math.floor((t+30)/60), two=n=>String(n).padStart(2,'0'); return t<60 ? `${t}s` : t<3600 ? `${Math.floor(t/60)}m ${two(t%60)}s` : `${Math.floor(m/60)}h ${two(m%60)}m`; };
  /* a cost keeps two figures below ten cents, so $0.0042 and $0.0078 read apart */
  const cost = v => v >= .1 || v === 0 ? `$${v.toFixed(2)}` : v < .0001 ? '<$0.0001' : `$${v.toPrecision(2)}`;
  const amount = (field,v) => v == null ? NONE : field==='cost' ? cost(v) : field==='time' ? minutes(v) : String(Math.round(v));
  /* a score as a column sorts it: two means that differ only in their last bits are the same score */
  const level = v => v == null ? '' : Number(v.toFixed(12));
  const element = (tag, text, attrs = {}) => { const e = document.createElement(tag); if (text != null) e.textContent = text; Object.entries(attrs).forEach(([k,v]) => e.setAttribute(k,v)); return e; };
  const svg = (tag, attrs = {}, text) => { const e = document.createElementNS('http://www.w3.org/2000/svg',tag); Object.entries(attrs).forEach(([k,v]) => e.setAttribute(k,v)); if (text != null) e.textContent = text; return e; };
  const row = key => data.rows.find(r => r.key === key);
  /* a row's view, none outside the cohort; its cell of an axis or of the shown family's Overall; the cell's shown measure */
  const view = r => r?.[mode] || null;
  const cell = (r, axis) => axis === 'Overall' ? view(r)?.overall[family] : view(r)?.axes[axis];
  const value = (r, axis) => cell(r, axis)?.[measure] ?? null;
  const overall = r => value(r, 'Overall');
  /* a suite's board ranks by its Suite line in either view: the server's rank is then that one */
  const rankOf = r => shared || r.suite ? r.rank[family] : null;
  const measures = r => view(r)?.metrics[family] || {};
  /* a count as parse.count prints it: 1\u202f366 */
  const count = n => n.toLocaleString('en-US').replace(/,/g, '\u202f');
  const counted = c => shared ? `${count(c.n)} shared` : `${count(c.n)} tasks`;
  /* pass^3 over the tasks, or each benchmark version that recorded three attempts, by name */
  const pass3 = parts => parts.length ? parts.map(p => `${p.name ? p.name + ' ' : ''}${percent(p.value)} of ${count(p.n)} tasks`).join(' · ') : 'too few attempts';
  /* every address made here says the unchecked-labels mode, whatever its reader's default */
  const address = (extra = {}) => { const q = new URLSearchParams(location.search); q.set('unchecked', data.unchecked); Object.entries(extra).forEach(([k,v]) => q.set(k,v)); return q; };
  /* the charts, the card and the pickers show who is on the board: an agent filtered out of the table leaves them too */
  let onTable = null;
  const shown = r => !onTable || onTable.has(r.key);
  /* the field's average and best, axis by axis, are the server's: a search or a filter leaves them as they are */
  const fieldOf = (axis, what) => data.field[axis]?.[measure][what] ?? null;
  const scored = () => data.rows.filter(r => overall(r) != null && shown(r));
  /* the score a row is ranked by: on a suite's board its Suite line, in the shown measure */
  const headline = r => data.suite ? r.suite?.[measure] ?? null : overall(r);
  /* a row is an agent, its version and its model: its name says the version when the agent has several */
  const label = r => [r.name, new Set(data.rows.filter(v=>v.agent===r.agent).map(v=>v.version)).size>1 ? r.version_label : ''].filter(Boolean).join(' ');
  const compared = axis => versus === 'average' ? fieldOf(axis,'average') : versus === 'best' ? fieldOf(axis,'best') : value(row(versus), axis);
  const comparedName = () => row(versus) ? label(row(versus)) : versus === 'best' ? 'Best' : null;
  /* who holds the best of an axis, ties joined */
  const bestBy = axis => { const top=fieldOf(axis,'best'); return data.rows.filter(r=>value(r,axis)===top).map(label).join(', '); };
  /* a difference that rounds to nothing is 0.0, neither up nor down */
  const signed = v => { const n=Math.abs(v*100).toFixed(1); return Number(n) ? `${v < 0 ? '−' : '+'}${n}` : '0.0'; };
  const pop = document.getElementById('lb-evidence');
  let shownFor = null;
  function dismiss() { pop.hidden = true; }
  /* an open card stays true to the page: its score may have been drawn again, changed or hidden */
  function settle() {
    if (pop.hidden) return;
    let target=focusBefore;
    if (!target?.isConnected && shownFor?.row) target=table.querySelector(`tr[data-key="${CSS.escape(shownFor.row)}"] [data-axis="${CSS.escape(shownFor.axis)}"]`);
    if (!target?.isConnected || !target.getClientRects().length) { pinned=false; dismiss(); return; }
    if (pop.contains(document.activeElement)) { focusBefore=target; place(target); }   // a link in use keeps the focus
    else evidence(target);
  }
  function evidence(target) {
    if (target.dataset.axisName) { about(target); return; }
    const axisName = target.dataset.axis; if (!axisName) return;
    const compare = target.dataset.versus != null;
    if (compare && !row(versus)) { versusCard(target, axisName); return; }
    const current = row(compare ? versus : target.closest('tr')?.dataset.key || selected); if (!current) return;
    shownFor = {row: target.closest('tr')?.dataset.key || '', axis: axisName};
    /* a score's evidence: its tasks by benchmark version, each with both rates and its runs, then coverage and pass^3 */
    const c = cell(current, axisName);
    pop.replaceChildren(element('strong', `${axisName} · ${label(current)}`));
    if (!c) { dismiss(); return; }
    pop.append(element('p', shared ? `${count(c.n)} shared tasks` : `${count(c.n)} tasks, not comparable`));
    const table=element('table',null,{class:'lb-ev-table'}), head=element('tr'), body=element('tbody');
    ['Benchmark','Tasks','Resolved','Mean score'].forEach(t=>head.append(element('th',t)));
    const thead=element('thead');thead.append(head);table.append(thead,body);
    const scoreCell=score=>{const td=element('td',null,{class:'lb-ev-score'}),box=element('span',null,{class:'lb-ev-scorebox'});td.append(box);if(score==null){box.append(element('span',NONE,{class:'muted'}));return td;}const bar=element('span',null,{class:'lb-ev-bar'}),fill=element('i');fill.style.width=`${score*100}%`;bar.append(fill);box.append(bar,element('span',percent(score),{class:'lb-ev-pct'}));return td;};
    c.benchmarks.forEach(b => {
      const id=`${b.benchmark}@${b.version}`, tr=element('tr'), name=element('td',data.versions.find(v=>v.id===id)?.name||id), small=element('small');
      data.runs.filter(x=>b.runs.includes(x.id)).forEach((run,i,all)=>small.append(i?' · ':'',run.url?element('a',all.length>1?`Open run ${i+1}`:'Open run',{href:run.url,title:run.id}):element('span',run.id,{class:'mono'})));
      if(small.childNodes.length)name.append(small);
      tr.append(name,element('td',String(b.n),{class:'lb-ev-num'}),scoreCell(b.resolved),element('td',percent(b.mean_score),{class:'lb-ev-num'}));body.append(tr);
    });
    if(body.children.length){
      const foot=element('tfoot'),tr=element('tr');tr.append(element('td',axisName),element('td',String(c.n),{class:'lb-ev-num'}),element('td',percent(c.resolved),{class:'lb-ev-num'}),element('td',percent(c.mean_score),{class:'lb-ev-num'}));foot.append(tr);table.append(foot);
      pop.append(table);
    }
    const covered=current.coverage[axisName];
    if(covered)pop.append(element('p',`Coverage ${count(covered.evaluated)} of ${covered.labelled==null?'?':count(covered.labelled)} labelled tasks`));
    pop.append(element('p',`pass^3 ${pass3(axisName==='Overall'?view(current).pass3:view(current).evidence.pass3[axisName])}`));
    /* on a radar the agent's point can hide the compared one: its card names the comparison too */
    if (!compare && shared && target.closest('[data-chart^="radars-"]') && compared(axisName)!=null) pop.append(element('p',versusLine(axisName)));
    focusBefore = target; pop.hidden = false; place(target);
  }
  /* an axis's name says what the axis is, whoever is chosen */
  function about(target) {
    const name=target.dataset.axisName, axis=data.about[name];
    if (!axis) { dismiss(); return; }
    shownFor = {row: '', axis: name};
    pop.replaceChildren(element('strong', name), element('p', axis.definition));
    focusBefore = target; pop.hidden = false; place(target);
  }
  const versusLine = axis => `${comparedName()||'Average'} ${percent(compared(axis))}${versus==='best'?`: ${bestBy(axis)}`:''}`;
  /* Best and Average have no runs of their own: their card is the value and who holds it */
  function versusCard(target, axisName) {
    if (compared(axisName)==null) { dismiss(); return; }
    shownFor = {row: '', axis: axisName};
    pop.replaceChildren(element('strong', `${axisName} · ${comparedName()||'Average'}`), element('p', versusLine(axisName)));
    focusBefore = target; pop.hidden = false; place(target);
  }
  /* the card opens next to what it explains: below it, else above, else beside it; only a window too small for any
     overlaps */
  function place(target) {
    pop.style.maxHeight='';
    const box = target.getBoundingClientRect(), w=pop.offsetWidth, h=pop.offsetHeight, gap=8, edge=12;
    const clamp=(v,lo,hi)=>Math.max(lo,Math.min(v,hi));
    let left=clamp(box.left,edge,innerWidth-w-edge), top;
    if (innerHeight-box.bottom-gap-edge>=h) top=box.bottom+gap;
    else if (box.top-gap-edge>=h) top=box.top-gap-h;
    else {
      top=clamp(box.top+box.height/2-h/2,edge,innerHeight-h-edge);
      if (innerWidth-box.right-gap-edge>=w) left=box.right+gap;
      else if (box.left-gap-edge>=w) left=box.left-gap-w;
      else {
        /* no room beside either: the larger of the room below and above, the card scrolling inside it */
        const below=innerHeight-box.bottom-gap-edge, above=box.top-gap-edge, room=Math.max(below,above);
        if (room>=140) { pop.style.maxHeight=`${room}px`; top=below>=above ? box.bottom+gap : box.top-gap-room; }
        else top=clamp(box.bottom+gap,edge,innerHeight-h-edge);
      }
    }
    pop.style.left=`${left}px`;pop.style.top=`${top}px`;
  }
  const back = () => { returningFocus=true; focusBefore?.focus(); returningFocus=false; };
  /* Escape closes an open card; focus returns to its score only when it was inside the card */
  document.addEventListener('keydown', e => { if (e.key !== 'Escape' || pop.hidden) return; const inside=pop.contains(document.activeElement); pinned=false; dismiss(); if (inside) back(); });
  /* Enter on a score goes into its card's links, and so does Tab on a radar's point, the card being after both radars;
     Tab past the last link goes on to what follows the score, Shift+Tab before the first back to the score */
  document.addEventListener('keydown', e => {
    if (pop.hidden || !focusBefore?.isConnected) return;
    const links=[...pop.querySelectorAll('a[href]')], at=document.activeElement; if (!links.length) return;
    if (((e.key==='Enter' || e.key===' ') || (e.key==='Tab' && !e.shiftKey && at.closest('[data-chart^="radars-"]'))) && at===focusBefore) { e.preventDefault(); pinned=true; links[0].focus(); }
    else if (e.key==='Tab' && e.shiftKey && at===links[0]) { e.preventDefault(); back(); }
    /* not prevented: the browser's own Tab then leaves the score, past the card it closed */
    else if (e.key==='Tab' && !e.shiftKey && at===links.at(-1)) { back(); pinned=false; dismiss(); }
  });
  /* a strip's dot is a button: Enter and Space choose its agent, as a click does */
  document.addEventListener('keydown', e => { const dot=e.target.closest?.('.lb-track [data-select]'); if (dot && (e.key==='Enter' || e.key===' ')) { e.preventDefault(); choose(dot.dataset.select); if (dot.isConnected) dot.focus({preventScroll:true}); } });
  /* the card follows its score as the page scrolls or resizes, and closes once the score is out of sight */
  const track = e => {
    if (pop.hidden || (e.target instanceof Node && pop.contains(e.target))) return;
    const box=focusBefore?.isConnected ? focusBefore.getBoundingClientRect() : null, clip=focusBefore?.closest('.table-wrap')?.getBoundingClientRect();
    /* in the table a score is out of sight past the table's box, or behind the columns that stay pinned */
    const held=[...(focusBefore?.closest('tr')?.querySelectorAll('.sticky-col') || [])].filter(c=>!c.contains(focusBefore) && getComputedStyle(c).position==='sticky').map(c=>c.getBoundingClientRect().right);
    const from=Math.max(clip ? clip.left : -Infinity, ...held);
    if (!box || !box.width || box.bottom<0 || box.top>innerHeight || box.right<0 || box.left>innerWidth || box.left+box.width/2<from || (clip && box.left>clip.right)) { pinned=false; dismiss(); }
    else place(focusBefore);
  };
  document.addEventListener('scroll', track, true); addEventListener('resize', track);
  /* hovering shows a score's evidence while the pointer is on it or on the card; a click or keyboard focus keeps it open */
  let pinned=false;
  /* what opens a card: a score, or an axis's name, in a chart or heading the table */
  const scores='[data-axis],[data-axis-name]';
  data.axes.forEach(axis => table.tHead.querySelector(`th[data-col="${CSS.escape(axis)}"]`)?.setAttribute('data-axis-name', axis));
  document.addEventListener('pointerdown', e => { if (!pop.contains(e.target) && !e.target.closest(scores)) { pinned=false; dismiss(); } });
  /* the card closes once focus is on something that is neither a score nor the card */
  document.addEventListener('focusin', e => { const target=e.target.closest(scores); if(target&&!returningFocus) { pinned=target.matches(':focus-visible'); evidence(target); } else if(!target&&!pop.hidden&&!pop.contains(e.target)) { pinned=false; dismiss(); } });
  let leaving=0;
  document.addEventListener('pointerover', e => { const target=e.target.closest(scores); if(target||pop.contains(e.target))clearTimeout(leaving); if(target&&!pinned) evidence(target); });
  document.addEventListener('pointerout', e => { if(pinned||pop.hidden)return; if(!e.target.closest(scores)&&!pop.contains(e.target))return; clearTimeout(leaving); leaving=setTimeout(()=>{if(!pinned)dismiss();},180); });
  document.addEventListener('click', e => { const target=e.target.closest(scores); if(target) { pinned=true; evidence(target); } });
  function medal(rank) {
    if (!rank) return document.createTextNode('');
    if (rank > 4) return document.createTextNode(String(rank));
    const names=['gold','silver','bronze','chocolate'];
    const span=element('span',null,{class:`lb-medal lb-medal-${rank}`,role:'img','aria-label':`Rank ${rank}, ${names[rank-1]}`});
    span.append(laurel(rank));return span;
  }
  /* a laurel medal: the rank on a struck disc inside a wreath of eight leaves; the 4th, chocolate, has a bite out of
     its upper right and two crumbs. Its colours are its metal's own, the same in both themes. */
  const METAL={1:['#fff1b8','#e8c24a','#9a6b12','#4a3205'],2:['#ffffff','#dde3ea','#8f9aa6','#232a31'],3:['#ffd9b5','#d68a4c','#8a4a1c','#3a1d08'],4:['#a8714c','#6e4027','#3e2112','#f4dcc6']};
  let medals=0;
  function laurel(rank) {
    const [light,mid,dark,ink]=METAL[rank], id=`lb-medal-${++medals}`, plot=svg('svg',{'aria-hidden':'true',viewBox:'0 0 40 48'}), defs=svg('defs');
    const shade=svg('radialGradient',{id:id+'-disc',cx:'35%',cy:'30%',r:'80%'});
    [[0,light],[.55,mid],[1,dark]].forEach(([at,color])=>shade.append(svg('stop',{offset:at,'stop-color':color})));defs.append(shade);
    const body=svg('g');
    if(rank===4){const mask=svg('mask',{id:id+'-bite'});mask.append(svg('rect',{x:-10,y:-10,width:60,height:68,fill:'#fff'}),svg('circle',{cx:31,cy:15,r:4}),svg('circle',{cx:34.6,cy:20,r:3.7}),svg('circle',{cx:26.8,cy:12,r:2.4}));defs.append(mask);body.setAttribute('mask',`url(#${id}-bite)`);}
    for(const side of [-1,1])for(let i=0;i<4;i++){
      const deg=124+i*30,a=deg*Math.PI/180,x=20+Math.cos(a)*15.6,y=25+Math.sin(a)*15.6;
      const leaf=svg('g',{transform:`translate(${(side<0?x:40-x).toFixed(1)} ${y.toFixed(1)}) rotate(${side<0?deg+110:-(deg+110)})`});
      const blade=svg('ellipse',{class:'lb-leaf',cx:0,cy:0,rx:2.9,ry:5.2,fill:i%2?mid:dark});blade.style.setProperty('--i',i);leaf.append(blade);body.append(leaf);
    }
    body.append(svg('circle',{class:'lb-disc',cx:20,cy:25,r:12,'stroke-width':1.4,fill:`url(#${id}-disc)`,stroke:dark}));
    plot.append(defs,body,svg('path',{d:'M14 41l6-3 6 3',fill:'none',stroke:dark,'stroke-width':1.6,'stroke-linecap':'round'}),svg('text',{x:20,y:30.6,'text-anchor':'middle','font-size':16,'font-weight':800,fill:ink},rank));
    if(rank===4)plot.append(svg('circle',{cx:36,cy:26,r:1,fill:mid}),svg('circle',{cx:33.8,cy:29.4,r:.75,fill:mid}));
    return plot;
  }
  /* a score's chip: one blue whose perceived lightness moves in even steps from 50% to 100%, so every point of
     score is the same step of shade; at or below 50% it is the darkest */
  /* one colour per rate: below 60% a navy that deepens with the rate, from 60% one strong colour */
  const heat = v => Math.max(0,Math.min(1,v/.6));
  /* a cell with no task says so, never a rate: none shared, or none of the row's own */
  const none = (td, c) => { td.replaceChildren(element('span', c && shared && !c.n ? '0 shared' : NONE, {class:'lb-none'})); };
  const own = (td, c) => { if (!shared) td.append(element('span', counted(c), {class:'lb-n muted small'})); };
  function chip(td, r, axis) {
    const c = cell(r, axis), v = value(r, axis);
    if (!c?.n) { none(td, c); return; }
    td.replaceChildren();
    /* two versions of one benchmark keep their rates apart: the cell has none of its own, its evidence has each */
    if (v == null) { td.append(element('span',NONE,{class:'lb-none',tabindex:'0','data-axis':axis})); return; }
    /* lightness runs .30 to .80 in the dark theme and .90 to .42 in the light one; past .62 dark text reads best */
    const t=heat(v), ink=v>=.6?' lb-top':'';
    const span=element('span',percent(v),{class:`lb-chip${ink}`,tabindex:'0',role:'button','aria-label':`${label(r)}, ${axis} ${percent(v)}`,'data-axis':axis});
    span.style.setProperty('--lb-t',t.toFixed(3));span.style.setProperty('--lb-t2',Math.max(0,(v-.6)/.4).toFixed(3));td.append(span);own(td,c);
  }
  /* Overall is always Resolved, the rank's key; Mean score has its own column. A suite's board ranks by its Suite
     line: that cell has the bar, and Overall reads as a plain score */
  const fixed1 = v => v==null?NONE:`${(v*100).toFixed(1)}%`;
  const lead = (td, v, attrs) => { td.replaceChildren(element('span',fixed1(v),{class:'lb-overall',...attrs}));
    const bar=element('span',null,{class:'lb-bar'}),fill=element('i');fill.style.width=`${(v||0)*100}%`;bar.append(fill);td.append(bar); };
  function drawOverall(td, r) {
    const c = cell(r, 'Overall');
    if (!c?.n) { none(td, c); return; }
    if (data.suite) td.replaceChildren(element('span',fixed1(c.resolved),{class:'lb-m',tabindex:'0','data-axis':'Overall'}));
    else lead(td, c.resolved, {tabindex:'0','data-axis':'Overall'});
    own(td,c);
  }
  /* shared tasks: each score column says how many under its name */
  function counts() {
    heads().forEach(th => {
      const n = th.dataset.col === 'overall' ? data.n_overall[family] : data.n[th.dataset.col];
      if (!shared || n == null) return;
      th.dataset.label ??= th.textContent.trim();
      th.replaceChildren(th.dataset.label, element('span', `${count(n)} shared`, {class:'lb-n muted small'}));
    });
  }
  /* the rank is the server's, over the cohort the address names (Scoring's Agents): a search or a filter only shows
     and hides rows, and never renumbers */
  table.addEventListener('table:drawn',e=>{
    const keys=new Set(e.detail.rows.map(tr=>tr.dataset.key));
    const moved=!onTable||keys.size!==onTable.size||[...keys].some(k=>!onTable.has(k));onTable=keys;
    if(moved)follow();
  });
  function follow() {
    const first=scored().sort((a,b)=>(rankOf(a)??1e9)-(rankOf(b)??1e9))[0]||data.rows.find(shown);
    if(row(versus)&&!shown(row(versus))){versus='average';document.querySelectorAll('[data-vs-select]').forEach(v=>setSelect(v,versus));}
    /* no row matches: the chosen agent's detail goes with them, and comes back with a row */
    const none=!data.rows.some(shown);['lb-card','leaderboard-strips','leaderboard-radars'].forEach(id=>{const at=document.getElementById(id);if(at)at.hidden=none;});
    if(row(selected)&&!shown(row(selected))&&first)choose(first.key);else draw();
  }
  /* the chosen row is pressed: a class shows it, aria-pressed says it */
  const pick = (tr, on) => { tr.classList.toggle('lb-sel', on); tr.querySelector('.lb-agent')?.setAttribute('aria-pressed', String(on)); };
  function updateTable() {
    tableMotion?.capture();
    const focused=document.activeElement, focusAxis=focused?.dataset?.axis, focusRow=focused?.closest?.('tr')?.dataset.key;
    data.rows.forEach(r => {
      const tr = [...table.tBodies[0].rows].find(t => t.dataset.key === r.key); if (!tr) return;
      tr.dataset.sortTie = r.name + ' ' + r.version_label + ' ' + r.key;
      tr.dataset.sortGroup = rankOf(r) ? 0 : overall(r) != null ? 1 : 2;
      tr.dataset.fStatus = `${rankOf(r) ? 'ranked' : 'not-ranked'}${!r.has_runs?'\nno-run':''}`;
      pick(tr, r.key === selected);
      tr.querySelector('[data-col="rank"]').replaceChildren(medal(rankOf(r)));
      tr.querySelector('[data-col="rank"]').dataset.sort=rankOf(r) || '';
      tr.querySelector('[data-name]').textContent = r.name;
      tr.dataset.search = [r.name,r.company,r.version_label].filter(Boolean).join(' ');
      const total=cell(r,'Overall'), o=tr.querySelector('[data-col="overall"]');drawOverall(o,r);o.dataset.sort=level(total?.resolved);
      /* a suite's board: the Suite score its rank is of, and beside it the same over the tasks the row fits */
      const led=tr.querySelector('[data-col="suite"]');if(led){if(r.suite)lead(led,r.suite.resolved,{});else none(led,null);led.dataset.sort=level(r.suite?.resolved);}
      const fit=tr.querySelector('[data-col="adjusted"]');if(fit){fit.replaceChildren(element('span',r.suite?.supported?fixed1(r.suite.adjusted.resolved):NONE,{class:'lb-m'}));fit.dataset.sort=level(r.suite?.adjusted.resolved);}
      const mean=tr.querySelector('[data-col="mean"]');mean.replaceChildren(element('span',total?.mean_score==null?NONE:percent(total.mean_score),{class:'lb-m'}));mean.dataset.sort=level(total?.mean_score);
      const again=tr.querySelector('[data-col="pass3"]');again.replaceChildren(element('span',view(r)?pass3(view(r).pass3):NONE,{class:'lb-m'}));again.dataset.sort=level(view(r)?.pass3[0]?.value);
      data.axes.forEach(name=>{const td=tr.querySelector(`[data-col="${name}"]`);chip(td,r,name);td.dataset.sort=level(value(r,name));});
      for(const field of ['steps','time','calls','cost']) { const m=measures(r)[field]||{value:null,count:0}, td=tr.querySelector(`[data-col="${field}"]`);td.replaceChildren(element('span',amount(field,m.value),{class:'lb-m'}));td.dataset.sort=m.value??'';td.title=`${count(m.count)} observed`; }
      table.tBodies[0].append(tr);
    });
    counts();
    table.dispatchEvent(new Event('table:update'));
    applyFamily();
    const again=focusAxis&&focusRow?table.querySelector(`tr[data-key="${CSS.escape(focusRow)}"] [data-axis="${CSS.escape(focusAxis)}"]`):focused;
    if(again?.isConnected&&document.activeElement!==again)again.focus({preventScroll:true});
    settle();
  }
  const tools=document.getElementById(`${table.id}-tools`);
  function applyFamily() {
    document.querySelectorAll('[data-family]').forEach(b=>b.setAttribute('aria-pressed',String(b.dataset.family===family)));
    table.querySelectorAll('[data-col]').forEach(cell=> { if(data.axes.includes(cell.dataset.col)) cell.hidden=!data[family].includes(cell.dataset.col); });
    size();
  }
  /* Sort by lists the columns the table shows: a sort by a column that leaves, with its family or unticked, goes with it */
  function menus() {
    const showing=new Set(shownHeads().map(th=>th.dataset.col));
    tools?.querySelectorAll('input[data-sort-col]').forEach(box=>{if(box.value)box.closest('label').hidden=!showing.has(box.value);});
    /* Columns lists the shown family's axes, never the other's */
    tools?.querySelectorAll('[data-tools="columns"] input[data-col]').forEach(box=>{if(data.axes.includes(box.dataset.col))box.closest('label').hidden=!data[family].includes(box.dataset.col);});
    const sorted=table.tHead.querySelector('th[data-sorted]')?.dataset.col;
    if(sorted&&!showing.has(sorted))unsort();
  }
  /* rows in the shown family's ranking: the order Sort by's Default means */
  const ranking=()=>data.rows.forEach(r=>{const tr=[...table.tBodies[0].rows].find(t=>t.dataset.key===r.key);if(tr)table.tBodies[0].append(tr);});
  const unsort=()=>{const none=tools?.querySelector('input[data-sort-col][value=""]');if(none){none.checked=true;none.dispatchEvent(new Event('change',{bubbles:true}));}};
  tools?.addEventListener('change',e=>{if(e.target.matches('input[data-sort-col]')&&!e.target.value){ranking();table.dispatchEvent(new Event('table:update'));}});
  /* each shown column keeps room for its name; past the card's width the table scrolls */
  const heads=()=>[...table.tHead.rows[0].cells];
  const shownHeads=()=>heads().filter(th=>!th.hidden&&th.style.display!=='none');
  const ruler=document.createElement('canvas').getContext('2d');
  function columnWidth(th) {
    /* on a phone #, Agent and Overall fill the card's width exactly: Agent takes what the two leave, tighter on a narrow
       one, so Overall is whole at any width */
    const phone=innerWidth<=700, room=wrap?.clientWidth||296, tight=phone&&room<290, rank=phone?(tight?36:44):48, overall=phone?(tight?78:84):104;
    const fixed={rank,agent:phone?Math.max(112,Math.min(168,room-rank-overall)):238,suite:overall,adjusted:overall,overall,mean:104,pass3:132,steps:66,time:84,calls:92,cost:88};
    if(fixed[th.dataset.col])return fixed[th.dataset.col];
    /* a score column is as wide as its name, measured in the header's own font */
    const style=getComputedStyle(th);ruler.font=`${style.fontWeight} ${style.fontSize} ${style.fontFamily}`;
    const name=th.dataset.label||th.textContent.trim(), spacing=parseFloat(style.letterSpacing)||0, text=ruler.measureText(name).width+spacing*name.length;
    /* beside the centred name, room for the sort arrow the stylesheet draws after it: 1.05rem, .25rem away */
    const rem=parseFloat(getComputedStyle(document.documentElement).fontSize);ruler.font=`500 ${1.05*rem}px ${style.fontFamily}`;
    const side=Math.max(parseFloat(style.paddingLeft),parseFloat(style.paddingRight),ruler.measureText('↓').width+.25*rem);
    return Math.max(88,Math.ceil(text+2*side)+2);
  }
  /* the columns fill the card exactly: room to spare goes to the score columns alone, so #, Agent, Overall and the
     measures keep their width whatever is shown */
  const wrap=table.closest('.table-wrap');
  function size(except=null) {
    const shown=shownHeads().filter(th=>th.dataset.col!==except), axes=shown.filter(th=>data.axes.includes(th.dataset.col));
    const base=new Map(shown.map(th=>[th,columnWidth(th)])), total=[...base.values()].reduce((a,b)=>a+b,0);
    const spare=Math.max(0,(wrap?.clientWidth||0)-total), each=axes.length?Math.floor(spare/axes.length):0;
    shown.forEach(th=>{th.style.width=`${base.get(th)+(axes.includes(th)?each:0)}px`;});
    if(except)heads().find(th=>th.dataset.col===except).style.width='0px';
    table.style.minWidth=`${total+each*axes.length}px`;
    if(!except)menus();
  }
  if(wrap){let seen=wrap.clientWidth;new ResizeObserver(()=>{if(wrap.clientWidth&&Math.abs(wrap.clientWidth-seen)>1){seen=wrap.clientWidth;size();}}).observe(wrap);}
  /* a column chosen in Columns grows from nothing and fades in; one taken away fades and narrows to nothing first */
  const cellsOf=col=>[...table.querySelectorAll(`td[data-col="${CSS.escape(col)}"]`)];
  let passing=false;
  function grow(col) {
    const th=heads().find(h=>h.dataset.col===col);if(!th||th.hidden)return size();
    const cells=[th,...cellsOf(col)];
    cells.forEach(c=>c.classList.add('lb-instant','lb-closing'));th.style.width='0px';table.classList.add('lb-instant');table.offsetWidth;
    cells.forEach(c=>c.classList.remove('lb-instant','lb-closing'));table.classList.remove('lb-instant');size();
    cellsOf(col).forEach(c=>motion.contents(c,true,280));
  }
  function shrink(box) {
    const col=box.dataset.col,th=heads().find(h=>h.dataset.col===col);
    const pass=()=>{passing=true;box.dispatchEvent(new Event('change',{bubbles:true}));passing=false;size();};
    if(!th||th.hidden||motion.reduced.matches){pass();return;}
    const cells=[th,...cellsOf(col)];
    const fades=cells.flatMap(c=>{c.classList.add('lb-closing');return motion.contents(c,false,200);});
    size(col);
    setTimeout(()=>{pass();cells.forEach(c=>c.classList.remove('lb-closing'));fades.forEach(a=>a.cancel());},290);
  }
  /* a select changed from here: its selected attribute moves too, which the page's own select button watches */
  function setSelect(s,value) { if(![...s.options].some(o=>o.value===value))return; [...s.options].forEach(o=>o.toggleAttribute('selected',o.value===value)); s.value=value; }
  function choose(key) {
    if(!row(key)) return;
    /* a new choice is said in one line; the card itself is redrawn too often to be a live region */
    if(key!==selected)document.getElementById('lb-said').textContent=label(row(key));
    selected=key;
    document.querySelectorAll('[data-agent-select]').forEach(s=>setSelect(s,key));
    table.querySelectorAll('tbody tr').forEach(tr=>pick(tr,tr.dataset.key===selected));
    /* chosen in a chart or a picker, an agent's row may be on another page: the table turns to it */
    const chosen=[...table.tBodies[0].rows].find(tr=>tr.dataset.key===key);
    if(chosen?.hidden)table.dispatchEvent(new CustomEvent('table:show',{detail:{row:chosen}}));
    draw();
  }
  document.addEventListener('click',e=>{const target=e.target.closest('[data-select]');if(target){choose(target.dataset.select);return;}const tr=e.target.closest('#leaderboard-table tbody tr');if(tr&&!e.target.closest('a'))choose(tr.dataset.key);});
  function selectable(node,key,x,y) { node.setAttribute('tabindex','0');node.setAttribute('role','button');node.dataset.select=key;node.dataset.cx=x;node.dataset.cy=y;node.classList.add('lb-point');node.setAttribute('aria-label',label(row(key)));node.setAttribute('aria-pressed',String(key===selected));node.addEventListener('keydown',e=>{if(e.key==='Enter'||e.key===' '){e.preventDefault();choose(key);}});return node; }

  /* the efficiency scatter, on the mockup's 640 by 426 grid: Overall up, time or cost per attempt across */
  const PL={l:46,r:618,t:30,b:380};
  /* the scatter is drawn at its box's own width, so its text keeps its size at any width and only the plot grows */
  const scatterBox=document.getElementById('lb-scatter').parentElement;
  const plotWidth=()=>Math.max(520,Math.round(scatterBox.clientWidth||640));
  function fit(values,steps,n,floor) {
    let a=Math.min(...values),b=Math.max(...values);const pad=Math.max((b-a)*.12,steps[0]);a=Math.max(floor,a-pad);b=b+pad;
    const q=steps.find(q=>(b-a)/q<=n)||steps.at(-1);return {step:q,lo:Math.max(floor,Math.floor(a/q+1e-9)*q),hi:Math.ceil(b/q-1e-9)*q};
  }
  /* a name's width in the page's own font, the one the plot's text is drawn in */
  const textWidth=(t,weight=600)=>{ruler.font=`${weight} 12px ${getComputedStyle(document.body).fontFamily}`;return Math.ceil(ruler.measureText(t).width);};
  function drawScatter() {
    const live=document.getElementById('lb-scatter'),plot=svg('svg'),W=plotWidth();
    PL.r=W-22;live.setAttribute('viewBox',`0 0 ${W} 426`);
    const time=metric==='time', spent=r=>measures(r)[metric]?.value, x=r=>time?spent(r)/60:spent(r);
    const points=data.rows.filter(r=>headline(r)!=null&&shown(r)&&spent(r)!=null);
    const defs=svg('defs');
    const better=svg('linearGradient',{id:'lb-better',x1:0,y1:0,x2:1,y2:1}),worse=svg('linearGradient',{id:'lb-worse',x1:1,y1:1,x2:0,y2:0});
    better.append(svg('stop',{offset:0,'stop-color':'var(--lb-good)','stop-opacity':.26}),svg('stop',{offset:.5,'stop-color':'var(--lb-good)','stop-opacity':0}));
    worse.append(svg('stop',{offset:0,'stop-color':'var(--bad)','stop-opacity':.17}),svg('stop',{offset:.5,'stop-color':'var(--bad)','stop-opacity':0}));
    const clip=svg('clipPath',{id:'lb-logo-clip',clipPathUnits:'objectBoundingBox'});clip.append(svg('rect',{width:1,height:1,rx:.26}));
    defs.append(better,worse,clip);plot.append(defs);
    const frame={x:PL.l,y:PL.t,width:PL.r-PL.l,height:PL.b-PL.t,rx:6};
    /* better and worse are a comparison: each row over its own tasks has none */
    if(shared)plot.append(svg('rect',{...frame,fill:'url(#lb-better)','data-node':'tint-a'}),svg('rect',{...frame,fill:'url(#lb-worse)','data-node':'tint-b'}));
    if(!points.length){plot.append(svg('text',{x:(PL.l+PL.r)/2,y:(PL.t+PL.b)/2,'text-anchor':'middle'},`No ${time?'time':'cost'} recorded yet`));motion.morph(live,plot);return;}
    const fx=fit(points.map(x),time?[.1,.2,.5,1,2,5,10,20,30,60]:[.001,.002,.005,.01,.02,.05,.1,.2,.5,1,2,5],7,0), fy=fit(points.map(r=>headline(r)*100),[1,2,5,10,20],6,0);
    fy.hi=Math.min(100,fy.hi);
    /* the axes end a logo's half short of the frame, so a point at 0% or 100%, or at no time, stays whole inside it */
    const IN=17, X=v=>PL.l+IN+(v-fx.lo)/((fx.hi-fx.lo)||1)*(PL.r-PL.l-2*IN), Y=v=>PL.b-IN-(v*100-fy.lo)/((fy.hi-fy.lo)||1)*(PL.b-PL.t-2*IN);
    const places=q=>q<.01?3:q<.1?2:q<1?1:0;
    for(let i=0,v;(v=fy.lo+i*fy.step)<=fy.hi+1e-6;i++)plot.append(svg('line',{x1:PL.l,x2:PL.r,y1:Y(v/100),y2:Y(v/100),class:'lb-grid','data-node':'gy'+i}),svg('text',{x:PL.l-8,y:Y(v/100)+4,'text-anchor':'end','data-node':'ty'+i},`${v}%`));
    for(let i=0,v;(v=fx.lo+i*fx.step)<=fx.hi+1e-6;i++)plot.append(svg('line',{x1:X(v),x2:X(v),y1:PL.t,y2:PL.b,class:'lb-grid','data-node':'gx'+i}),svg('text',{x:X(v),y:PL.b+18,'text-anchor':'middle','data-node':'tx'+i},time?v.toFixed(places(fx.step)):'$'+v.toFixed(Math.max(1,places(fx.step)))));
    if(shared)plot.append(svg('text',{x:PL.l+10,y:PL.t+20,class:'lb-better','data-node':'better'},'BETTER'));
    plot.append(svg('text',{x:PL.l-34,y:PL.t-14,'data-node':'ylabel'},`${data.suite?'Suite':'Overall'}, ${measureName()}`),svg('text',{x:(PL.l+PL.r)/2,y:PL.b+36,'text-anchor':'middle','data-node':'xlabel'},`${time?'Minutes':'Cost'} per attempt`));
    /* each name sits beside its own logo, on whichever side is free of other logos and names; with none free it is shown only on hover and focus */
    const under=r=>r.version_label;
    const R=13, H=27, spots=points.map(r=>({r,x:X(x(r)),y:Y(headline(r))})), taken=spots.map(s=>({x:s.x-R,y:s.y-R,w:2*R,h:2*R}));
    const clash=(a,b)=>a.x<b.x+b.w+4&&b.x<a.x+a.w+4&&a.y<b.y+b.h+2&&b.y<a.y+a.h+2;
    const ordered=[...spots].sort((a,b)=>(a.r.key===selected)-(b.r.key===selected));
    const placed=new Map();
    [...spots].sort((a,b)=>(b.r.key===selected)-(a.r.key===selected)||a.y-b.y).forEach(s=>{
      const w=Math.max(textWidth(s.r.name),textWidth(under(s.r),400))+3;
      const options=[{x:s.x+R+5,y:s.y-H/2,anchor:'start'},{x:s.x-R-5-w,y:s.y-H/2,anchor:'end'},{x:s.x-w/2,y:s.y-R-2-H,anchor:'middle'},{x:s.x-w/2,y:s.y+R+2,anchor:'middle'},{x:s.x+R+5,y:s.y-H,anchor:'start'},{x:s.x+R+5,y:s.y,anchor:'start'},{x:s.x-R-5-w,y:s.y-H,anchor:'end'},{x:s.x-R-5-w,y:s.y,anchor:'end'}]
        .map(o=>({...o,w,h:H})).filter(o=>o.x>=PL.l+3&&o.x+w<=PL.r-3&&o.y>=PL.t+2&&o.y+H<=PL.b-2&&!(o.x<PL.l+74&&o.y<PL.t+28));
      const own=taken.find(t=>Math.abs(t.x+R-s.x)<.01&&Math.abs(t.y+R-s.y)<.01);
      const free=options.find(o=>!taken.some(t=>t!==own&&clash(o,t)));
      if(free)taken.push(free);placed.set(s.r.key,free||{...(options[0]||{x:s.x+R+5,y:s.y-H/2,anchor:'start',w,h:H}),spare:true});
    });
    for(const s of ordered){
      const r=s.r,me=r.key===selected,box=placed.get(r.key),tx=box.anchor==='start'?box.x:box.anchor==='end'?box.x+box.w:box.x+box.w/2;
      const group=selectable(svg('g',{'data-node':'point:'+r.key,class:`lb-dot${me?' lb-current':''}${box.spare?' lb-spare':''}`}),r.key,s.x,s.y);
      group.append(svg('title',{},`${label(r)} · ${percent(headline(r))} · ${amount(metric,spent(r))} per attempt`));
      const logo=svg('g',{class:'lb-logo','data-node':'logo'});
      logo.append(svg('rect',{class:'lb-tile',x:s.x-R,y:s.y-R,width:2*R,height:2*R,rx:7,'data-node':'tile'}));
      const mark=marks[r.key];
      if(mark?.includes('#')){const icon=svg('svg',{x:s.x-R+3,y:s.y-R+3,width:2*R-6,height:2*R-6,viewBox:'0 0 24 24','data-node':'icon'});icon.append(svg('use',{href:mark}));logo.append(icon);}
      else if(mark)logo.append(svg('image',{href:mark,x:s.x-R,y:s.y-R,width:2*R,height:2*R,'clip-path':'url(#lb-logo-clip)','data-node':'image'}));
      else logo.append(svg('text',{x:s.x,y:s.y+4,'text-anchor':'middle','data-node':'initial'},r.name.slice(0,1)));
      logo.append(svg('rect',{class:'lb-edge',x:s.x-R,y:s.y-R,width:2*R,height:2*R,rx:7,'data-node':'edge'}));
      group.append(logo,svg('text',{x:tx,y:box.y+12,'text-anchor':box.anchor,class:`lb-name${me?' lb-me':''}`,'data-node':'name'},r.name),svg('text',{x:tx,y:box.y+24.5,'text-anchor':box.anchor,class:'lb-version','data-node':'version'},under(r)));
      plot.append(group);
    }
    motion.morph(live,plot);
  }
  function nearest(plot) { plot.addEventListener('click',e=>{if(e.target.closest('[data-select]'))return;const pt=plot.createSVGPoint();pt.x=e.clientX;pt.y=e.clientY;const p=pt.matrixTransform(plot.getScreenCTM().inverse());const points=[...plot.querySelectorAll('[data-cx]')].map(n=>({n,d:Math.hypot(p.x-Number(n.dataset.cx),p.y-Number(n.dataset.cy))})).sort((a,b)=>a.d-b.d||a.n.dataset.select.localeCompare(b.n.dataset.select));if(points[0]&&points[0].d<30){e.stopPropagation();choose(points[0].n.dataset.select);}},true); }
  nearest(document.getElementById('lb-scatter'));
  let drawnWidth=0;new ResizeObserver(()=>{const W=plotWidth();if(W!==drawnWidth&&drawnWidth){drawnWidth=W;drawScatter();}else drawnWidth=W;}).observe(scatterBox);

  /* strips: every agent's dot on one line per axis; the chosen one larger, the compared one a diamond */
  function strips(group) {
    const container=document.querySelector(`[data-chart="strips-${group}"]`), current=row(selected); if(!current) return;
    const other=shared||!!row(versus);
    data[group].forEach((name,i)=>{
      let line=container.children[i];
      if(!line){line=element('div',null,{class:'lb-srow','data-roving-row':''});line.append(element('span',name,{class:'lb-axis-name',tabindex:'0','data-axis-name':name}),element('span',null,{class:'lb-track'}),element('span',null,{class:'lb-sval',tabindex:'0','data-axis':name}));container.append(line);}
      const track=line.children[1], keep=new Map([...track.children].map(n=>[n.dataset.node,n])), want=[];
      const put=(id,tag,cls,left,attrs={})=>{let n=keep.get(id);if(!n||n.tagName.toLowerCase()!==tag){n=element(tag,null,{'data-node':id});n.style.left=`${left}%`;}keep.delete(id);n.className=cls;Object.entries(attrs).forEach(([k,v])=>n.setAttribute(k,v));requestAnimationFrame(()=>{n.style.left=`${left}%`;});want.push(n);};
      /* each over its own tasks, the others are no comparison: the chosen agent stands alone */
      const mine=value(current,name);
      if(shared)data.rows.filter(r=>value(r,name)!=null&&r.key!==selected&&shown(r)).forEach(r=>put('r:'+r.key,'i','',value(r,name)*100,{role:'button',tabindex:'0','aria-pressed':'false','data-select':r.key,'aria-label':`${label(r)} ${percent(value(r,name))}`,title:`${label(r)} ${percent(value(r,name))}`}));
      if(mine!=null)put('r:'+selected,'i','lb-me',mine*100,{role:'button',tabindex:'0','aria-pressed':'true','data-select':selected,'aria-label':`${label(current)} ${percent(mine)}`,title:`${label(current)} ${percent(mine)}`});
      const versusScore=compared(name);
      if(other&&versusScore!=null)put('versus','em','',versusScore*100,{title:`${comparedName()||'Average'} ${percent(versusScore)}`});
      keep.forEach(n=>n.remove());want.forEach(n=>track.append(n));
      const said=line.children[2];said.replaceChildren(document.createTextNode(percent(mine)));
      if(other&&versusScore!=null)said.append(element('small',percent(versusScore)));
    });
  }
  /* radars: rings at half and whole, a spoke per axis, the chosen agent filled, the comparison dashed */
  function radar(group) {
    const container=document.querySelector(`[data-chart="radars-${group}"]`), names=data[group], current=row(selected);if(!current)return;
    const cx=200, cy=178, R=126, n=names.length, at=(i,v)=>{const a=-Math.PI/2+i*2*Math.PI/n;return [cx+Math.cos(a)*v*R,cy+Math.sin(a)*v*R];};
    const points=list=>list.map(p=>p.map(v=>v.toFixed(1)).join(',')).join(' ');
    const plot=svg('svg',{viewBox:'-90 -34 552 424',role:'group','aria-label':`${group} profile`,'data-cx':cx,'data-cy':cy});
    for(const v of [.5,1])plot.append(svg('polygon',{points:points(names.map((_,i)=>at(i,v))),class:'lb-ring','data-node':'ring'+v}));
    names.forEach((name,i)=>{
      /* a label's nearest edge sits the same gap from its corner whichever way it faces: above a corner it ends there,
         below it starts there, beside it it is centred on it */
      const [ex,ey]=at(i,1),ux=(ex-cx)/R,uy=(ey-cy)/R,lx=ex+ux*30,anchor=ux<-.2?'end':ux>.2?'start':'middle';
      const block=36, top=ey+uy*30-(uy<-.3?block:uy>.3?0:block/2), ly=top+14+4;
      plot.append(svg('line',{x1:cx,y1:cy,x2:ex,y2:ey,class:'lb-ring','data-node':'spoke'+i}));
      const text=svg('text',{x:lx,y:ly-4,'text-anchor':anchor,tabindex:0,'data-axis-name':name,'data-node':'label:'+name,class:'lb-axis-label'});
      text.append(document.createTextNode(name),svg('tspan',{x:lx,dy:19,class:'lb-me'},percent(value(current,name))));
      const v=compared(name);if((shared||row(versus))&&v!=null)text.append(svg('tspan',{dx:5,class:'lb-versus'},percent(v)));
      const label=svg('g',{class:'lb-label','data-node':'pill:'+name});label.append(svg('rect',{class:'lb-pill',rx:8,'data-axis-name':name}),text);plot.append(label);
    });
    const series=(value,comparison)=>names.forEach((name,i)=>{
      const a=value(name),j=(i+1)%n,b=value(names[j]);
      if(a!=null&&b!=null){const p=at(i,a),q=at(j,b);
        if(!comparison)plot.append(svg('polygon',{points:points([[cx,cy],p,q]),class:'lb-wedge','data-node':'wedge:'+name,'data-reveal':i}));
        plot.append(svg('line',{x1:p[0],y1:p[1],x2:q[0],y2:q[1],class:'lb-radar-line'+(comparison?' lb-comparison':''),'data-node':`segment:${comparison}:${name}`,'data-reveal':i}));}
      if(a!=null){const [x,y]=at(i,a),point=svg('circle',{cx:x,cy:y,r:5,tabindex:comparison?-1:0,'data-node':`point:${comparison}:${name}`,'data-reveal':i,'data-axis':name,'data-versus':comparison?'':null,'aria-label':comparison?`${name}: ${versusLine(name)}`:`${name}: ${percent(a)}`,class:'lb-point'+(comparison?' lb-comparison':'')});if(!comparison)point.removeAttribute('data-versus');plot.append(point);}
    });
    if(shared)series(name=>compared(name),true);
    series(name=>value(current,name),false);
    plot.querySelectorAll('text[data-axis-name]').forEach(label=>{
      const grow=on=>plot.querySelectorAll(`circle[data-axis="${label.dataset.axisName}"]`).forEach(point=>point.classList.toggle('lb-hover',on));
      /* the whole box answers the pointer, not only the letters */
      const box=label.parentNode;box.addEventListener('pointerenter',()=>grow(true));box.addEventListener('pointerleave',()=>grow(false));
      label.addEventListener('focus',()=>grow(true));label.addEventListener('blur',()=>grow(false));
    });
    const live=container.querySelector('svg');
    if(live)motion.morph(live,plot);
    else {container.append(plot);motion.reveal(plot,'radars');}
    pills(container.querySelector('svg'));
  }
  /* a label's hover pill is sized on the drawn text; a hidden board has none to measure, so it is sized again once shown */
  function pills(plot) {
    plot?.querySelectorAll('.lb-label').forEach(g=>{
      const b=g.querySelector('text').getBBox(), r=g.querySelector('rect');if(!b.width)return;
      Object.entries({x:b.x-11,y:b.y-7,width:b.width+22,height:b.height+14}).forEach(([k,v])=>r.setAttribute(k,v.toFixed(1)));
    });
  }
  function swatches() {
    document.querySelectorAll('.lb-swatch').forEach(s=>{
      const second=s.dataset.swatch==='1', line=s.closest('#leaderboard-radars'), color=second?'var(--series-2)':'var(--accent)';
      s.replaceChildren();
      if(line){s.append(svg('line',{x1:1,x2:21,y1:7,y2:7,stroke:color,'stroke-width':2,'stroke-dasharray':second?'4 3':''}));if(!second)s.append(svg('circle',{cx:11,cy:7,r:4,fill:color}));}
      else if(!second)s.append(svg('circle',{cx:11,cy:7,r:6,fill:color}));
      else s.append(svg('path',{d:'M11 0l7 7-7 7-7-7z',fill:color}));
    });
  }
  function card() {
    const current=row(selected), box=document.getElementById('lb-card');if(!current)return;
    const who=element('div',null,{class:'lb-who-big'}), mark=element('span',null,{class:'lb-mark lb-mark-big'}), name=element('span');
    const url=marks[current.key];
    if(url&&!url.includes('#'))mark.append(element('img',null,{src:url,alt:''}));
    else if(url){const icon=svg('svg',{viewBox:'0 0 24 24','aria-hidden':'true'});icon.append(svg('use',{href:url}));mark.append(icon);}
    name.append(element('h2',current.name,{id:'lb-card-name'}),element('small',[current.company,current.version_label].filter(Boolean).join(' · ')));who.append(mark,name);
    /* the server's rank, of the ranked rows of the cohort it scored; a suite's board leads with the Suite line, which its rank is of */
    const suiteOf=current.suite, rank=rankOf(current), ranked=data.ranked[family];
    const total=cell(current,'Overall'), figure=element('div',null,{class:'lb-figure'});
    const lead=suiteOf?suiteOf.resolved:total?.resolved;
    figure.append(element('span',lead==null?NONE:`${(lead*100).toFixed(1)}%`,{class:'lb-fig'}),element('span',!shared&&!data.suite?'not comparable':rank?`rank ${rank} of ${ranked}`:'not ranked',{class:'muted'}));
    const bar=element('span',null,{class:'lb-bar lb-bar-wide'}),fill=element('i');fill.style.width=`${(lead||0)*100}%`;bar.append(fill);
    const against=comparedName()||'the field';
    /* against the average, the server's; against the best or another agent, the same difference to that one */
    const differences=data[family].map(axis=>({axis,difference:value(current,axis)!=null&&compared(axis)!=null?value(current,axis)-compared(axis):null})).filter(v=>v.difference!=null).sort((a,b)=>b.difference-a.difference);
    const ends=versus==='average'?current.against[family][measure]:{best:differences[0],weakest:differences.at(-1)};
    const baseline=row(versus)?overall(row(versus)):null;
    const lines=[];
    /* a difference reads green above the reference and red below it */
    const change=d=>{const text=signed(d);return element('span',text,{class:text==='0.0'?'':d>0?'lb-up':'lb-down'});};
    const named=v=>v?[`${v.axis} `,change(v.difference)]:[NONE];
    /* a suite's board: every task of the suite, the unsupported and unmeasured ones as misses, whatever the view or the axes */
    if(suiteOf)lines.push(['Suite',[`${percent(suiteOf.resolved)} · mean score ${percent(suiteOf.mean_score)} · ${count(suiteOf.n)} tasks · ${count(suiteOf.supported)} supported · ${count(suiteOf.unsupported)} unsupported${suiteOf.benchmarks.length?`: ${suiteOf.benchmarks.map(b=>b.why?`${b.name} (${b.why})`:b.name).join(', ')}`:''} · ${count(suiteOf.unmeasured)} unmeasured`]]);
    if(suiteOf&&suiteOf.supported<suiteOf.n)lines.push(['Suite adjusted',[`${percent(suiteOf.adjusted.resolved)} · mean score ${percent(suiteOf.adjusted.mean_score)} · ${suiteOf.supported} supported`]]);
    if(suiteOf)lines.push(['Overall',[percent(total?.resolved)]]);
    if(total)lines.push(['Tasks',[counted(total)]],['Mean score',[total.mean_score==null?NONE:percent(total.mean_score)]],['pass^3',[pass3(view(current).pass3)]]);
    if(baseline!=null&&overall(current)!=null)lines.push([`Overall against ${against}`,[change(overall(current)-baseline)]]);
    if(shared)lines.push([`Best against ${against}`,named(ends.best)],[`Weakest against ${against}`,named(ends.weakest)]);
    lines.push(['Time per attempt',[amount('time',measures(current).time?.value)]],['Cost per attempt',[amount('cost',measures(current).cost?.value)]]);
    box.replaceChildren(who,figure,bar,...lines.map(([k,v])=>{const line=element('div',null,{class:'lb-kv'});const said=element('b');said.append(...v);line.append(element('span',k),said);return line;}),
      ...current.warnings.map(w=>element('p',w,{class:'muted small'})));
  }
  /* the pickers list who is on the board with an Overall in the shown family, each named apart from its twins; the
     chosen agent is always among them, and a comparison that is gone falls back to the average */
  function pickers() {
    const rows=scored(), current=row(selected), agents=current&&!rows.includes(current)?[current,...rows]:rows;
    const option=r=>element('option',label(r),{value:r.key});
    const others=rows.filter(r=>r.key!==selected);
    if(shared&&versus!=='average'&&versus!=='best'&&!others.some(r=>r.key===versus))versus='average';
    document.querySelectorAll('[data-versus]').forEach(e=>{e.hidden=!shared;});
    document.querySelectorAll('[data-agent-select]').forEach(s=>{s.replaceChildren(...agents.map(option));setSelect(s,selected);});
    document.querySelectorAll('[data-vs-select]').forEach(s=>{s.replaceChildren(element('option','Average',{value:'average'}),element('option','Best',{value:'best'}),...others.map(option));setSelect(s,versus);});
  }
  function draw() {
    if(!row(selected))return;
    pickers();swatches();card();drawScatter();for(const group of ['domains','capabilities']){strips(group);radar(group);}
    settle();
  }
  function press(group,attr,value){document.querySelectorAll(`#${group} [${attr}]`).forEach(b=>b.setAttribute('aria-pressed',String(b.getAttribute(attr)===value)));}
  /* switching families fades what the changing columns hold, never the cells, so a row's colour and Overall stay put */
  let swapping=0;
  document.querySelectorAll('[data-family]').forEach(b=>b.onclick=()=>{
    if(b.dataset.family===family)return; family=b.dataset.family;
    document.querySelectorAll('[data-family]').forEach(x=>x.setAttribute('aria-pressed',String(x.dataset.family===family)));
    clearTimeout(swapping);
    useFamily();addressed();
    /* a sort by a column of the family that leaves would order the rows by a column nobody sees: it goes with it */
    const sorted=table.tHead.querySelector('th[data-sorted]')?.dataset.col, stale=data.axes.includes(sorted)&&!data[family].includes(sorted);
    if(motion.reduced.matches){if(stale)unsort();updateTable();draw();return;}
    table.classList.add('lb-swap');
    /* the columns that come in take their widths at once, behind the faded contents: widths easing while the table's
       own width has already changed would hand the difference to Agent and Overall */
    swapping=setTimeout(()=>{table.classList.add('lb-instant');if(stale)unsort();updateTable();table.offsetWidth;table.classList.remove('lb-instant','lb-swap');draw();},150);
  });
  document.querySelectorAll('[data-agent-select]').forEach(s=>s.onchange=()=>choose(s.value));
  document.querySelectorAll('[data-vs-select]').forEach(s=>{s.onchange=()=>{versus=s.value;document.querySelectorAll('[data-vs-select]').forEach(v=>setSelect(v,versus));draw();};});
  /* the table's score columns and every chart show one measure, and each chart's title says which */
  const measureName=()=>measure==='resolved'?'Resolved':'Mean score';
  const showMeasure=()=>{press('lb-measure','data-measure',measure);document.querySelectorAll('[data-measure-name]').forEach(e=>{e.textContent=measureName();});};
  /* the measure, the family and the unchecked-labels mode are in the address, like the rest of the view */
  const addressed=()=>{const q=address();if(measure==='resolved')q.delete('measure');else q.set('measure',measure);if(family==='capabilities')q.delete('family');else q.set('family',family);history.replaceState(null,'','?'+q);};
  showMeasure();addressed();
  /* Measure is Scoring's too, a draft until Apply; the board already holds both numbers, so it reads nothing */
  let chosen=measure;
  const useMeasure=()=>{measure=chosen;showMeasure();addressed();updateTable();draw();};
  document.querySelectorAll('[data-measure]').forEach(b=>b.onclick=()=>{chosen=b.dataset.measure;press('lb-measure','data-measure',chosen);refresh();});
  const scoring=document.getElementById('lb-scoring');
  /* Selection: a tab per kind, arrows moving between them as a tablist's do */
  const tabs=[...scoring.querySelectorAll('[data-selection] [role=tab]')];
  const tab=t=>tabs.forEach(x=>{const on=x===t;x.setAttribute('aria-selected',on);x.tabIndex=on?0:-1;document.getElementById(x.getAttribute('aria-controls')).hidden=!on;});
  tabs.forEach((t,i)=>{t.addEventListener('click',()=>tab(t));t.addEventListener('keydown',e=>{if(e.key!=='ArrowRight'&&e.key!=='ArrowLeft')return;const n=tabs[(i+(e.key==='ArrowRight'?1:tabs.length-1))%tabs.length];tab(n);n.focus();e.preventDefault();});});
  /* Runs names each agent as the charts do: as much as tells it from the others */
  scoring.querySelectorAll('[data-filter-menu="agent"] input[data-value]').forEach(b=>{const r=row(b.dataset.value);if(r&&b.nextSibling)b.nextSibling.textContent=' '+label(r);});
  document.querySelectorAll('[data-metric]').forEach(b=>b.onclick=()=>{metric=b.dataset.metric;press('lb-metric','data-metric',metric);drawScatter();});
  /* the measures answer for the board they were asked about; when it changed meanwhile (a run that wrote a trial), the
     board is read again, once; an answer for another board is dropped */
  let reread=false;
  async function deferred(turn) { const response=await nulliusFetch(`/api/leaderboard/metrics?${address({context:data.context})}`);
    if(response.status===409&&!reread){reread=true;const got=await fetchBoard();if(got)apply(got);return;}
    if(!response.ok)return;const result=await response.json();if(turn!==generation||result.context!==data.context)return;
    result.rows.forEach(r=>{const existing=row(r.key);for(const v of ['shared','every'])if(existing?.[v]&&r[v])existing[v].metrics=r[v];});updateTable();card();drawScatter(); }
  async function fetchBoard(){const turn=++generation;const response=await nulliusFetch(`/api/leaderboard?${address()}`);if(!response.ok)return null;const next=await response.json();return turn===generation?{next,turn}:null;}
  /* each family has its own Overall and ranks: the shown family's ranking orders the rows */
  function useFamily(){data.rows.sort((a,b)=>(rankOf(a)??1e9)-(rankOf(b)??1e9)||!a.evaluated-!b.evaluated||a.name.localeCompare(b.name)||a.key.localeCompare(b.key));}
  function apply({next,turn}){if(turn!==generation)return;data=next;useFamily();if(!row(selected))selected=data.selected;updateTable();draw();
    const says=document.getElementById('lb-weights-on');says.hidden=!data.weights.note;says.textContent=data.weights.note;if(!scoring.open){draft=fresh();weights();}deferred(turn).catch(()=>{});}
  /* Scoring, a dialog, is a draft: nothing is saved or read until Apply, which saves its weights in one request, in
     the order changed, and opens the board its view and selection name. Cancel, Escape and the backdrop drop it */
  const weightsBox=document.getElementById('lb-weights'), applyButton=document.getElementById('lb-scoring-apply'), boxes=()=>[...scoring.querySelectorAll('[data-choose]')], suite=scoring.querySelector('[data-suite]');
  const fresh=()=>{const w=data.weights;return {function:data.function,changes:[],vector:{...w.vector},unused:w.unused.map(u=>({...u})),
    cells:Object.fromEntries(w.benchmarks.map(b=>[b.key,Object.fromEntries(Object.entries(b.cells).map(([a,c])=>[a,c.weight]))]))};};
  const state=d=>JSON.stringify([d.function,d.cells,d.vector,d.unused.map(u=>u.weight)]);
  let draft=fresh();
  /* the board the draft names: only the groups of boxes changed are rewritten, so the agents counted stay unnamed
     until Agents itself is changed. An axis, version or run is named when not ticked; the
     agents counted are named when not all of them, an empty `row=` when none */
  function asked(){
    const q=address();
    scoring.querySelectorAll('[data-set][aria-pressed="true"]').forEach(b=>{if(b.value!==data[b.dataset.set])q.set(b.dataset.set,b.value);});
    new Set(boxes().filter(b=>b.checked!==b.defaultChecked).map(b=>b.dataset.choose)).forEach(name=>{
      const all=boxes().filter(b=>b.dataset.choose===name), on=all.filter(b=>b.checked);
      q.delete(name);
      if(name==='row'){if(on.length<all.length)(on.length?on.map(b=>b.value):['']).forEach(k=>q.append('row',k));}
      else all.filter(b=>!b.checked).forEach(b=>q.append(name,b.value));
    });
    /* another suite is other rows: the agents named are left */
    if(suite&&suite.value!==(data.suite||'none')){q.delete('row');q.set('suite',suite.value);}
    return q;
  }
  /* each tab counts its ticked boxes; Apply waits for a draft that differs from the board, and for every weight to be a number */
  function refresh(){
    tabs.forEach(t=>{const all=[...document.getElementById(t.getAttribute('aria-controls')).querySelectorAll('[data-choose]')];t.querySelector('.muted').textContent=`${all.filter(b=>b.checked).length} of ${all.length}`;});
    applyButton.disabled=state(draft)===state(fresh())&&String(asked())===String(address())&&chosen===measure||!weightsBox.hidden&&!!weightsBox.querySelector('input:invalid');
  }
  /* the notes of the draft, as board.build says them of the board */
  function notes(){
    const w=data.weights, fn=draft.function, note=name=>weightsBox.querySelector(`[data-note="${name}"]`), held=a=>w.benchmarks.some(b=>a in b.cells);
    const unused=fn==='matrix'?draft.unused:[];
    const zero=fn==='matrix'?w.axes.filter(a=>held(a)&&!w.benchmarks.some(b=>draft.cells[b.key][a]))
      :fn==='vector'?['capabilities','domains'].filter(f=>data[f].some(held)&&!data[f].some(a=>held(a)&&draft.vector[a])).map(f=>`${f[0].toUpperCase()}${f.slice(1)} overall`):[];
    note('unused').hidden=!unused.length;note('unused').textContent=`Not applied: ${unused.map(u=>`${u.name} ${u.axis} ${Number(u.weight.toPrecision(3))}`).join(' · ')}. No compared task of the benchmark has the label.`;
    note('zero').hidden=!zero.length;note('zero').textContent=`Not scored: ${zero.join(', ')}. The weights sum to 0.`;
    refresh();
  }
  /* a change of the draft, as weighting.change will make it; another of the same cell, axis or function replaces it */
  function amend(c){const key=c=>JSON.stringify(c.cell?[c.cell.benchmark,c.cell.axis]:c.axis?[c.axis.axis]:'function' in c?'function':null), last=draft.changes.at(-1);
    if(last&&key(last)!=='null'&&key(last)===key(c))draft.changes.pop();draft.changes.push(c);}
  const reshape={
    reset:()=>{if(draft.function==='matrix'){Object.values(draft.cells).forEach(own=>Object.keys(own).forEach(a=>{own[a]=1;}));draft.unused=[];}else Object.keys(draft.vector).forEach(a=>{draft.vector[a]=1;});},
    /* each matrix column, or each family of the vector, by its total: what the board does not show by the same */
    normalize:()=>{const w=data.weights;
      if(draft.function==='matrix')w.axes.forEach(a=>{const held=w.benchmarks.filter(b=>a in b.cells), sum=held.reduce((s,b)=>s+draft.cells[b.key][a],0);
        if(sum){held.forEach(b=>{draft.cells[b.key][a]/=sum;});draft.unused.forEach(u=>{if(u.axis===a)u.weight/=sum;});}});
      else ['capabilities','domains'].forEach(f=>{const sum=data[f].reduce((s,a)=>s+draft.vector[a],0);if(sum)data[f].forEach(a=>{draft.vector[a]/=sum;});});},
  };
  document.getElementById('lb-scoring-open').onclick=()=>scoring.showModal();
  scoring.querySelectorAll('[data-scoring-close]').forEach(b=>b.onclick=()=>scoring.close());
  /* Escape in an open menu of the selection's tables closes the menu alone */
  scoring.addEventListener('keydown',e=>{if(e.key==='Escape'&&scoring.querySelector('.menu:not([hidden])'))e.preventDefault();});
  scoring.addEventListener('click',e=>{   // the backdrop, not the dialog's own padding
    const r=scoring.getBoundingClientRect();
    if(e.target===scoring&&(e.clientX<r.left||e.clientX>r.right||e.clientY<r.top||e.clientY>r.bottom))scoring.close();
  });
  scoring.addEventListener('close',()=>{
    boxes().forEach(b=>{b.checked=b.defaultChecked;});scoring.querySelectorAll('[data-selection] table').forEach(t=>t.dispatchEvent(new Event('table:update')));
    scoring.querySelectorAll('[data-set]').forEach(b=>b.setAttribute('aria-pressed',String(b.value===data[b.dataset.set])));
    if(suite)setSelect(suite,data.suite);
    chosen=measure;press('lb-measure','data-measure',measure);draft=fresh();weights();
  });
  if(suite)suite.onchange=refresh;
  /* the header's box changes every row shown (tables.js `checks`, before this) */
  scoring.addEventListener('change',e=>{if(e.target.matches('[data-selection] :is([data-choose], [data-check-all])'))refresh();});
  scoring.querySelectorAll('[data-set]').forEach(b=>b.onclick=()=>{scoring.querySelectorAll(`[data-set="${b.dataset.set}"]`).forEach(x=>x.setAttribute('aria-pressed',String(x===b)));refresh();});
  /* the board shows it is loading from Apply until it is drawn; a save refused opens nothing and saves nothing */
  applyButton.onclick=async()=>{
    if(chosen!==measure)useMeasure();
    const q=String(asked()), here=String(address()), body=state(draft)!==state(fresh())?draft.changes:null;
    scoring.close();if(!body&&q===here)return;window.nulliusLoading?.(true);
    if(body){
      let response=null;
      try{response=await nulliusFetch(`/leaderboard/weights?${here}`,{method:'POST',headers:{'Content-Type':'application/json','X-CSRF-Token':scoring.dataset.csrf},body:JSON.stringify(body)});}catch(_){}
      const next=await response?.json().catch(()=>null);
      if(!response?.ok||!next){window.nulliusLoading?.(false);window.nulliusNotify?.(next?.error||'Weights not saved.',{error:true,key:'weights'});return;}
      if(q===here){apply({next,turn:++generation});window.nulliusLoading?.(false);return;}
    }
    location.assign('?'+q);
  };
  function weights(){
    const w=data.weights, fn=draft.function, grid=weightsBox.querySelector('table');
    document.querySelectorAll('[data-function]').forEach(b=>b.setAttribute('aria-pressed',String(b.dataset.function===fn)));
    weightsBox.hidden=fn==='counts';
    /* what is no number is said by the field and changes nothing; emptied, a cell is 1 again */
    const cell=(name,id,weight,set)=>{const td=element('td'),input=element('input',null,{type:'number',min:'0',step:'any','aria-label':name,'data-cell':id});input.value=Number(weight.toPrecision(3));
      input.oninput=()=>{if(input.validity.valid)set(input.value.trim()===''?null:Number(input.value));notes();};
      input.onchange=()=>{if(!input.validity.valid)input.reportValidity();else if(input.value.trim()==='')input.value='1';};td.append(input);return td;};
    const head=element('tr'),thead=element('thead'),body=element('tbody');
    if(fn==='vector'){
      /* one row, an axis a cell, each family under its name */
      const groups=element('tr'),tr=element('tr');
      [['capabilities','Capabilities'],['domains','Domains']].forEach(([family,title])=>{if(!data[family].length)return;groups.append(element('th',title,{colspan:String(data[family].length)}));
        data[family].forEach(a=>{head.append(element('th',a));tr.append(cell(a,a,draft.vector[a],weight=>{draft.vector[a]=weight??1;amend({axis:{axis:a,weight}});}));});});
      thead.append(groups,head);body.append(tr);
    }else{
      const axes=w.axes.filter(a=>w.benchmarks.some(b=>b.cells[a]));
      head.append(element('th','Benchmark'));axes.forEach(a=>head.append(element('th',a)));thead.append(head);
      w.benchmarks.forEach(b=>{const tr=element('tr');tr.append(element('td',b.name));
        axes.forEach(a=>tr.append(b.cells[a]?cell(`${b.name} ${a}`,`${b.key} ${a}`,draft.cells[b.key][a],weight=>{draft.cells[b.key][a]=weight??1;amend({cell:{benchmark:b.key,axis:a,weight}});}):element('td')));body.append(tr);});
    }
    grid.replaceChildren(thead,body);
    notes();
  }
  document.querySelectorAll('[data-function]').forEach(b=>b.onclick=()=>{draft.function=b.dataset.function;amend({function:draft.function});weights();});
  scoring.querySelectorAll('[data-weights-do]').forEach(b=>b.onclick=()=>{reshape[b.dataset.weightsDo]();amend({[b.dataset.weightsDo]:draft.function});weights();});
  weights();
  tools?.addEventListener('change',e=>{
    const box=e.target;if(!box.matches('input[data-col]')||passing)return;
    if(!box.checked){e.stopPropagation();shrink(box);}
    else requestAnimationFrame(()=>motion.reduced.matches?size():grow(box.dataset.col));
  },true);
  useFamily();updateTable();choose(selected);tableMotion=motion.table(table);deferred(generation).catch(()=>{});
  /* what was measured before the interface's own font had loaded is measured again with it */
  const remeasure=()=>{size();drawScatter();document.querySelectorAll('[data-chart^="radars-"] svg').forEach(pills);};
  document.fonts?.ready.then(remeasure);document.fonts?.addEventListener?.('loadingdone',remeasure);
  if(document.readyState==='loading')document.addEventListener('DOMContentLoaded',applyFamily);
  /* weights saved by an earlier release are said once: the file stays, nothing reads it */
  try{if(data.notice&&!localStorage.getItem('leaderboard.scoring-notice')){localStorage.setItem('leaderboard.scoring-notice','1');window.nulliusNotify?.(data.notice,{key:'scoring-notice'});}}catch{}
})();
