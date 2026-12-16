"""The runs list, a job's page and its live board, the workspace picker and upload."""
from __future__ import annotations

import hashlib
import json
import os
import re
from itertools import combinations
from dataclasses import replace
from flask import (
    abort,
    flash,
    jsonify,
    redirect,
    render_template,
    render_template_string,
    request,
    url_for,
)
from markupsafe import Markup, escape
from nullius import NO_VALUE, execution, workspace_runs
from nullius.redact import redact
from nullius.runs import attempts, classify, failure_analysis, feasibility, launches, live, parse
from nullius.traces import calls as by_call
from nullius import workspace
from nullius.standard.contract import definitions as standard_definitions
from nullius.standard.runner import sets as task_sets, suites

from .core import app
from . import shared


@app.route("/")
def home():
    """Open the application on Runs, with its current workspace or first steps."""
    return redirect(url_for("index"))


@app.route("/runs")
def index():
    if shared.STATE["workspace"] is None:
        return _start()
    unsearched = parse.unsearched(shared.STATE["job_roots"])
    jobs, have, mine, grouped, runs, twice = here = _grouped()
    # Runs started from the builder whose job Harbor has not written yet.
    preparing = [(jid, e) for e in mine if e.state in execution.ALIVE for jid in e.summary()["job_ids"] if jid not in have]
    # a launch whose runs wrote no job yet (or never will: refused, stopped) is still shown
    if not jobs and not mine:
        return _start(unsearched)
    # A Harbor killed by a Stop (or dead with the run) leaves its result
    # record saying trials are running; the runner's record says otherwise.
    # Each folder by itself: of two folders of one id, the first is its launch's (``workspace_runs.first``), the other
    # its own run's.
    by_id, key = workspace_runs.first(jobs, have), lambda j: (j.job_id, j.dir)
    ended = {key(j): shared.ended_for(j.job_id, j) if by_id[j.job_id] is not j else
             runs[j.job_id].job_state(j.job_id) if j.job_id in runs else None for j in jobs}
    # The header and the chips describe the agents' trials. A
    # control (nop, oracle) is a check on the tasks, not a competitor: it is
    # listed on its own line as behaved or not (`feasibility.summary_of`),
    # and its trials never enter the totals.
    verdicts = {key(j): feasibility.summary_of(j) for j in jobs}
    verdicts = {i: replace(v, running=False) if v and ended[i] else v for i, v in verdicts.items()}
    agents = [j for j in jobs if verdicts[key(j)] is None]
    controls = [(j, verdicts[key(j)]) for j in jobs if verdicts[key(j)] is not None]
    totals = {k: 0 for k in classify.ORDER}
    n_trials = 0
    for j in agents:
        for k, v in j.counts.items():
            totals[k] += v
        n_trials += len(j.trials)

    # Distinct values behind the Filter menu's lists, as (value, label).
    choices = {
        "dataset": sorted(
            {(j.dataset, shared.dataset_title(j.dataset)) for j in jobs}, key=lambda p: p[1]
        ),
        "model": sorted({(j.model_name, j.model_name) for j in jobs}),
        "agent": sorted({(j.agent_label, shared.names().agent(j.agent_label) or NO_VALUE) for j in jobs}),
    }
    first_verdicts, first_ended = ({i: d[key(j)] for i, j in by_id.items()} for d in (verdicts, ended))
    groups = [_launch_view(g, by_id, first_verdicts, first_ended, runs.get, twice) for g in grouped]
    view = request.args.get("view") if request.args.get("view") in ("launch", "all") else "launch"
    # as Workspaces counts them: the launch heads' runs, those that wrote no job too, and a second folder of one id,
    # which only All runs lists
    counted = workspace_runs.counts(here)
    return render_template(
        "runs/index.html", jobs=jobs, totals=totals, n_trials=n_trials,
        n_agent_runs=counted["runs"], controls=controls, verdicts=verdicts, ended=ended,
        choices=choices, pulse=_roots_pulse(), preparing=preparing,
        launches=groups, view=view,
        n_checks=counted["checks"], unsearched=unsearched,
    )


def _start(unsearched=()):
    """The first steps, and the workspaces to open, each with its runs and checks as Workspaces counts them.
    ``unsearched``: the open workspace's roots that cannot be searched."""
    from . import workspaces as workspaces_web
    wss = workspace.list_all(shared.WS_HOME)
    return render_template("runs/start.html", workspaces=wss, readable=workspace.readable, unreadable=workspace.UNREADABLE,
                           counts=workspaces_web.counts_of(wss[:6]), unsearched=unsearched)


def _grouped(ws=None):
    """``workspace_runs.grouped`` of the open workspace's jobs and this
    application's run records. ``ws``: another workspace's, read from its
    cache without opening it."""
    jobs = shared._load_jobs() if ws is None else workspace.load_jobs(ws, workspace.walked(ws), shared.run_ends())
    return workspace_runs.grouped(jobs, execution.EXECUTIONS.values(), _real_roots(None if ws is None else workspace.walked(ws)),
                                  shared.request_memo("real_jobs"))


def _every() -> tuple:
    """Every launch Nullius made, newest first: every run record, grouped as
    the Runs page groups them, each record holding the jobs of its own folder
    (``launches.group``'s ``folders``), read without their trials, and a merge
    of them written beside them. Returns (job folder -> job, launches).
    Kept while the records' states and their folders' heads are unchanged and
    every job had ended (``workspace.heads``)."""
    recs = list(execution.EXECUTIONS.values())
    key = (tuple((e.id, e.state, e.jobs) for e in recs), workspace.heads(dict.fromkeys(e.jobs for e in recs)))
    last = _EVERY.get("last")
    if last and last[0] == key:
        return last[1]
    named = {str(x.get("name")) for e in recs for x in e.plan.jobs}
    jobs = [parse.parse_job(d, trials=False) for d in parse.find_job_dirs([e.jobs for e in recs if os.path.isdir(e.jobs)])]
    jobs = [j for j in jobs if j.job_id in named or named & set(getattr(j, "merged_from", []))]
    every = {j.dir: j for j in jobs}, launches.group(jobs, {e.id: workspace_runs.record(e) for e in recs}, folders={e.id: e.jobs for e in recs})
    if all(j.state == "finished" for j in jobs):
        _EVERY["last"] = (key, every)
    else:
        _EVERY.pop("last", None)
    return every


_EVERY: dict = {}       # "last": (key, _every()) of the last call that found every job ended


def _by_folder(g, by_dir) -> tuple:
    """A launch of ``_every``: its jobs by id (``by_dir``, ``_every``'s), and a
    job id's run, the one that writes that very folder (``Launch.dirs``); a
    merge beside its shards: their run."""
    writers = shared._writers()
    jobs = {i: by_dir[g.dirs[i]] for i in g.job_ids}

    def owner(i):
        ex = execution.writing(writers.get(i, ()), i, g.dirs[i])
        if ex is None and i in jobs:
            ex = next(filter(None, (execution.writing(writers.get(m, ()), m, g.dirs[m])
                                    for m in getattr(jobs[i], "merged_from", []) if m != i and m in g.dirs)), None)
        return ex
    return jobs, owner


def _launch_in_every(key) -> tuple:
    """The launch *key* of ``_every`` and its runs (``_runs_of``), each job's the one that writes its folder; 404 when
    there is no such launch."""
    by_dir, every = _every()
    g = next((g for g in every if g.key == key), None)
    if g is None:
        abort(404)
    return g, _runs_of(g, _by_folder(g, by_dir)[1])


def _real_roots(roots=None) -> set:
    """``roots`` (the open workspace's when None), links resolved: what ``workspace_runs.launched_here`` matches against."""
    if roots is None:
        roots = list(shared.STATE.get("roots") or []) + list(shared.STATE.get("job_roots") or [])
    return {os.path.realpath(r) for r in roots}


# A launch's runs, in the order the block lists them: finished first, best
# adjusted rate on top; then those still going; then the ones that stopped.
_STATE_ORDER = {"finished": 0, "running": 1, "preparing": 2, "queued": 3, "stopping": 4, "paused": 5, "failed": 6, "refused": 7, "stopped": 8, execution.NOT_RUN: 8.5,
                "not in this workspace": 9}


def _said(state) -> str:
    """A run record's state in the words the pages show."""
    return "finished" if state == "done" else state


def _state_of(job_id, j, ended, owner):
    """What a run is doing now, in the words the block shows. The runner's
    record wins over Harbor's result record, which a Stop leaves saying
    "running"."""
    if j is not None and ended.get(job_id):
        return _said(ended[job_id][0])
    ex = owner(job_id)
    if ex is not None and ex.state in execution.ALIVE:
        return ex.live_state(job_id)
    if j is None:
        # named by a run record and not under this workspace's roots: still to be written while the run lives, refused
        # before it started (its folder says so, or no part was launched), stopped or failed while its folder in the
        # run's job root held no job, or before it made that folder (no look read its feed), else elsewhere
        if ex is not None and ex.state not in execution.ALIVE:
            end, folder = (ex.job_state(job_id) or ("",))[0], os.path.join(ex.jobs, job_id)
            unwritten = end in ("stopped", "failed") and not (parse.looks_like_job_dir(folder) if os.path.isdir(folder) else ex.wrote(job_id))
            return "refused" if ex.refused(job_id) else execution.NOT_RUN if ex.never_ran(job_id) else end if unwritten else "not in this workspace"
        return ex.state if ex is not None else "preparing"
    if j.is_preparing:
        return "preparing"
    if j.is_running:
        return "running"
    return "finished"


# A control in one of these states ended before it checked every task.
_ENDED_SHORT = ("failed", "refused", "stopped", execution.NOT_RUN, "not in this workspace")


def _cut_short(r) -> str:
    """What a control row lacks to check every task, in the words of the
    task-check line: ``nop stopped``, ``oracle ran 2 of 4``; '' when complete."""
    if r["state"] in _ENDED_SHORT:
        return f"{r['control']} {r['state']}"
    j = r["job"]
    if r["state"] == "finished" and j is not None and j.n_planned and len(j.trials) < j.n_planned:
        return f"{r['control']} ran {len(j.trials)} of {j.n_planned}"
    return ""


# A shard's job as a recipe names it (standard/pages/recipe.py): ``<launch>-shard-<I>of<N>``; a suite member's,
# ``<launch>__<member>__shard-<I>of<N>`` (standard/cli.py, _run_suite).
_SHARD = re.compile(r"(?:-|__)shard-(\d+)of\d+$")
# A participant's state is its shards' most telling: one still working, else the one that ended worst.
_TELLING = ("running", "preparing", "stopping", "paused", "queued", "failed", "refused", "stopped", execution.NOT_RUN,
            "not in this workspace", "finished")


def _most_telling(states) -> str:
    """The most telling of several states (``_TELLING``); '' for none."""
    return min(states, default="", key=lambda s: _TELLING.index(s) if s in _TELLING else len(_TELLING))


def _host_of(ex) -> str:
    return "" if ex is None else ex.plan.host.label if ex.plan.host else "this machine"


def _fold(rows, ended, owner, control=False) -> list:
    """A participant's shards as one row, ``shards`` its shards' own rows, when
    it has two or more and ``cli merge`` would put them together: their numbers
    are the merged job's (``launches.fold``). Missing evidence is not a zero:
    ``not_run`` is the units no shard ran, beside the count, never in it."""
    def key(r):
        # a written shard by the launch id its config records, with its benchmark and dataset (a suite's members share
        # one launch); one not written yet by the name its record gives it
        if r["job"] is not None:
            j = r["job"]
            return (r.get("control"), j.launch_id, j.identity.get("benchmark"), j.dataset) if j.launch_id else id(r)
        return (r.get("control"), _SHARD.sub("", r["job_id"])) if _SHARD.search(r["job_id"]) else id(r)
    # a shard not written yet goes with the written ones named as it is
    named = {(r.get("control"), _SHARD.sub("", r["job_id"])): key(r) for r in rows if r["job"] is not None}
    by = {}
    for r in rows:
        by.setdefault(named.get(key(r), key(r)), []).append(r)
    out = []
    for k, group in by.items():
        written = [r["job"] for r in group if r["job"] is not None]
        got = launches.fold(written) if len(group) > 1 and written else None
        if len(group) < 2 or (written and got is None):
            out += group
            continue
        job, check = got or (None, None)
        index = {s["name"]: s["shard"].get("index") for s in check["shards"]} if check else {}
        for r in group:
            m = _SHARD.search(r["job_id"])
            r["shard"] = index.get(r["job_id"]) or (int(m.group(1)) if m else None)
            r["host"] = _host_of(owner(r["job_id"]))
        group.sort(key=lambda r: (r["shard"] is None, r["shard"] or 0, r["job_id"]))
        states = [r["state"] for r in group]
        state = _most_telling(states)
        bad = [s for s in dict.fromkeys(states) if s in _ENDED_SHORT]
        # named as its shards are, less the shard: a suite's members share k[1], their launch
        fold = {"job": job, "job_id": _SHARD.sub("", group[0]["job_id"]) if _SHARD.search(group[0]["job_id"]) else k[1], "state": state, "shards": group, "control": k[0],
                "note": ", ".join(f"{states.count(s)} of {len(group)} shards {s}" for s in bad),
                "notes": check["notes"] if check else []}
        if job is not None:
            total = check["units_total"] or job.n_planned
            fold["total"] = total
            # while a shard still works, its units are to come, not missing
            fold["not_run"] = max(0, total - len(check["by_unit"])) if state in _ENDED_SHORT + ("finished",) else 0
        if control:
            v = feasibility.summary_of(job) if job is not None else None
            fold["verdict"] = v and replace(v, running=any(r["verdict"] and r["verdict"].running for r in group))
        out.append(fold)
    return out


def offered(ws=None) -> list:
    """The runs Compare offers from the open workspace (or ``ws``): (launch, run, the job ids it stands for, its
    shards' rows as Runs lists them), newest launch first, checks included, a participant's shards one run as
    the Runs page folds them."""
    jobs, have, _, grouped, runs, _ = _grouped(ws)
    by_id = workspace_runs.first(jobs, have)
    out = []
    for g in grouped:
        rows = [{"job": by_id[i], "job_id": i, "state": "finished", "control": feasibility.control_of(by_id[i])} for i in g.job_ids]
        for r in _fold(rows, {}, runs.get):
            out.append((g, r["job"], [s["job_id"] for s in r.get("shards", [r])] + list(r["job"].merged_from), r.get("shards", [])))
    return out


def _launch_view(g, by_id, verdicts, ended, owner, twice=()) -> dict:
    """One launch as its block draws it: the task checks, the agents ranked on
    one scale, the runs its record named that Harbor has not written yet.
    ``owner``, ``twice``: as ``_runs_of``'s."""
    jobs = [by_id[i] for i in g.job_ids]
    checks = [(j, verdicts[j.job_id]) for j in jobs if verdicts[j.job_id] is not None]
    rows = [{"job": j, "job_id": j.job_id, "state": _state_of(j.job_id, j, ended, owner)} for j in jobs if verdicts[j.job_id] is None]
    waiting = [(i, c) for i, c in ((i, workspace_runs.control_planned(i, owner)) for i in g.pending) if c]
    rows += [{"job": None, "job_id": i, "state": _state_of(i, None, ended, owner), "twice": i in twice} for i in g.pending if i not in dict(waiting)]
    for r in rows:
        if r["state"] == "refused":
            r["why"] = owner(r["job_id"]).refused(r["job_id"])
    rows = _fold(rows, ended, owner)
    rate = lambda r: r["job"].adjusted_solve_rate if r["job"] is not None and r["job"].adjusted_solve_rate is not None else -1.0
    rows.sort(key=lambda r: (_STATE_ORDER.get(r["state"], 9), -rate(r), r["job_id"]))
    # The controls are rows of their own at the top of the table, written or still to come, nop before oracle,
    # kept once they end.
    controls = [{"job": j, "job_id": j.job_id, "state": _state_of(j.job_id, j, ended, owner), "control": v.control, "verdict": v} for j, v in checks]
    controls += [{"job": None, "job_id": i, "state": _state_of(i, None, ended, owner), "control": c, "verdict": None, "twice": i in twice} for i, c in waiting]
    controls = _fold(controls, ended, owner, control=True)
    controls.sort(key=lambda r: (feasibility.CONTROLS.index(r["control"]) if r["control"] in feasibility.CONTROLS else 9, r["job_id"]))
    # judged over every shard: a folded control's verdict is over all its trials, and what one shard lacks is said of that shard
    checks = [(r["job"], r["verdict"]) for r in controls if r["verdict"] is not None]
    ok = {v.control for _, v in checks if v.state == "ok"}
    lacks = lambda r: [f"{c} on shard {s['shard']}" for s in r["shards"] for c in [_cut_short(s)] if c] if "shards" in r else [_cut_short(r)]
    short = list(dict.fromkeys(filter(None, (x for r in controls for x in lacks(r)))))
    if any(r["state"] != "finished" and r["state"] not in _ENDED_SHORT for r in controls):
        verdict, checked = "Not checked yet: a control has not finished.", False
    elif not checks and not short:
        verdict, checked = None, False
    elif any(v.state == "warn" for _, v in checks):
        verdict, checked = "A control did not behave: some tasks may be broken. See Feasibility.", False
    elif short:
        verdict, checked = f"Task checks incomplete: {', '.join(short)}.", False
    elif any(v.state == "pending" for _, v in checks):
        verdict, checked = "Not checked yet: a control has not finished.", False
    elif {"nop", "oracle"} <= ok:
        verdict, checked = "Every task is feasible: an empty answer fails and the reference passes.", True
    elif "nop" in ok:
        verdict, checked = "An empty answer fails every task; no oracle ran to show each can pass.", True
    else:
        verdict, checked = "The reference passes every task; no nop ran to show an empty answer fails.", True
    size = lambda r: r.get("total") or r["job"].n_planned or len(r["job"].trials)
    n_tasks = max([size(r) for r in controls + rows if r["job"] is not None] + [0]) or None
    # a suite's launch is headed by the suite, its tasks each member's, counted once over its participants
    suite, suite_title = {(j.suite.get("key"), j.suite.get("version")) for j in jobs}, None
    if len(suite) == 1 and all(min(suite)):
        [(key, version)] = suite
        found = suites.find(f"{key}@{version}")
        suite_title = f"{found['label'] if found else key} {version}"
        per_member = {}
        for r in controls + rows:
            if r["job"] is not None:
                m = r["job"].suite.get("member")
                per_member[m] = max(per_member.get(m, 0), size(r))
        n_tasks = sum(per_member.values()) or None
    # each shard is a run of its own: it is counted, offered to Compare and opened as one
    leaves = lambda rs: [s for r in rs for s in r.get("shards", [r])]
    finished = [r["job_id"] for r in leaves(rows) if r["state"] == "finished" and r["job"] is not None and r["job"].has_verdict]
    counts = {}
    for r in leaves(controls + rows):
        counts[r["state"]] = counts.get(r["state"], 0) + 1
    ex = owner((g.job_ids + g.pending)[0])
    known = not set(twice) & set(g.job_ids + g.pending)         # else the links that open a run would open another
    bench = {j.identity.get("benchmark", "") for j in jobs}      # the standard's, when its jobs agree on one
    return {"gone": _deletion(_runs_of(g, owner, twice)), "again": [n for _, p in _rest(g, owner, twice) for n in p["jobs"]],
            "launch": g, "checks": checks, "verdict": verdict,
            "controls": controls, "checked": checked, "agents": rows,
            "n_tasks": n_tasks, "suite_title": suite_title, "compare": finished,
            **workspace_runs.tally(g, by_id, owner),
            "paused": next((i for i in g.job_ids + g.pending if known and owner(i) is not None and owner(i).state == "paused"), None),
            "summary": " · ".join(f"{n} {s}" for s, n in sorted(counts.items(), key=lambda kv: _STATE_ORDER.get(kv[0], 9))),
            "recipe": (g.job_ids + g.pending)[0] if known and g.source == "record" and ex is not None and ex.plan.recipe else None,
            "feasibility": checks[0][0].job_id if checks else None,
            "dataset_title": shared.dataset_title(g.dataset, bench.pop() if len(bench) == 1 else "") if g.dataset else NO_VALUE}


def _roots_pulse() -> str:
    """A short signature of what the job roots hold right now: each job
    directory's name, whether it has a result record and a feed, and the
    feed's size. It changes when a run is launched (a directory appears),
    while it runs (the feed grows) and when it ends (the result lands) — and
    at no other time, so a page that polls it reloads only for a reason.
    Nothing is parsed; this is a handful of stats per job."""
    dirs = parse.find_job_dirs(shared.STATE["job_roots"] or [])
    have = {os.path.basename(d): d for d in reversed(dirs)}        # of two of one name the first, as ``_grouped``
    # the other folders of a name: All runs lists each with its own run's end
    others = [(os.path.basename(d), d) for d in dirs if have[os.path.basename(d)] != d]
    names = lambda e: {str(x.get("name")) for x in e.plan.jobs}
    marks = [(f"run:{e.id}", e.state, 0) for e in execution.EXECUTIONS.values()
             if workspace_runs.launched_here(e, have, _real_roots(), shared.request_memo("real_jobs"))
             or any(n in names(e) and workspace_runs.writes(e, n, {n: d}) for n, d in others)]
    for d in dirs:
        feed = os.path.join(d, "events.jsonl")
        marks.append((os.path.basename(d), os.path.isfile(os.path.join(d, "result.json")),
                      os.path.getsize(feed) if os.path.isfile(feed) else -1))
    return hashlib.sha1(json.dumps(sorted(marks)).encode()).hexdigest()[:16]


@app.route("/runs/pulse")
def runs_pulse():
    """What the runs list polls. ``signature`` is :func:`_roots_pulse`; a
    change means the list is stale."""
    response = jsonify({"signature": _roots_pulse()})
    response.headers["Cache-Control"] = "no-store"
    return response


@app.route("/workspaces/create", methods=["POST"])
def workspace_create():
    """Create and open an empty workspace."""
    shared._require_csrf()
    label = (request.form.get("name") or "").strip()
    shared.open_workspace(workspace.create(shared.WS_HOME, [], label))
    return redirect(url_for("index"))


@app.route("/change-source", methods=["POST"])
def change_source():
    """Close the workspace and return to the Runs page's first steps."""
    shared._require_csrf()
    shared.close_workspace()
    return redirect(url_for("index"))


@app.route("/job/<job_id>", methods=["GET", "HEAD"])
def job(job_id):
    # every job, not the one alone: its Delete (_deletable) walks the workspace anyway, and one folder first costs more
    jobs = shared._jobs_for_request()
    j, views = shared._find_job(jobs, job_id), parse.views_of(jobs, job_id)
    if j is None and views:         # a job folder of several agents: its views, before any run planning that name
        return render_template("runs/folder.html", folder=job_id, views=views)
    # not written yet here, and no run of this workspace to write it: a link to it in another
    moved = shared.held_elsewhere(job_id) if j is None and shared.run_on_page(job_id, None, here=True) is None else None
    if moved is not None:
        return moved
    ex = shared.run_on_page(job_id, j)
    if j is None and ex is None and request.args.get("workspace"):
        # not to be written under that workspace's roots: a run a written sibling brought there, as its Runs page
        # lists it, unless two of its runs name the job
        runs, twice = _grouped(shared._record_workspace())[4:]
        ex = None if job_id in twice else runs.get(job_id)
    ended = ex.job_state(job_id) if ex is not None else None
    # this job's own state beside the run's: ended, or a part still to come while another runs
    own = ((execution.NOT_RUN, None) if ex is not None and ex.state not in execution.ALIVE and ex.never_ran(job_id)
           else ended or ((ex.live_state(job_id), None)
                if ex is not None and ex.live_state(job_id) in ("queued", execution.NOT_RUN) else None))
    if not j:
        # Started from the builder and not written by Harbor yet: the run's
        # own page, which becomes this one when the job appears. One its run
        # refused never does, and reads refused as on Runs (_state_of).
        if ex is not None and request.method == "GET":
            return render_template("runs/preparing.html", job_id=job_id, ex=ex, csrf=shared._csrf_token(), own=own,
                                   refused=ex.refused(job_id), deletable=_deletable(job_id, ex))
        abort(404)
    from . import judge
    from . import execute
    board = _live_board_state(j)
    again = ex.again_of(job_id) if ex is not None else None
    j, running_again = _until_again(j, (again or {}).get("trials") or [])
    waiting = waiting_of(j, (again or {}).get("trials") or [])
    analysis, versions = _analysis_of(j)
    return render_template("runs/job.html", job=j, live_board=board, view=_view_of(board, j, ex),
                           execution=ex, csrf=shared._csrf_token(), views=parse.views_of(jobs, job_id, within=j.dir), set_link=_set_link(j), set_saving=_set_saving(j),
                           judgement=judge.job_summary(j) if j.trials else None,
                           control=feasibility.summary_of(j), ended=ended, own=own, deletable=_deletable(job_id, ex),
                           trial_rows=attempts.grouped(j), pass_k=attempts.for_job(j),
                           filtered=_filtered_of(j, analysis, versions), marks=_marks_of(analysis, versions),
                           again=execute.again_offer(j, ex), running_again=running_again, rerunning=again is not None,
                           waiting=waiting, plan_sets=plan_sets(j, waiting), job_cap=execute.job_cap(j, ex),
                           names=dict(_identity_names(j.identity), dataset=shared.names().parts(j.dataset, j.identity.get("benchmark", ""))), latency=by_call.latency(t.dir for t in j.trials))


def _analysis_of(j):
    """The job's failure analysis and the current version of each flagged task; (None, {}) when its file cannot
    be read."""
    try:
        analysis = failure_analysis.for_job(j, failure_analysis.load(j.dir))    # its flags by the job's tasks
    except failure_analysis.FailureAnalysisError:
        return None, {}
    return analysis, failure_analysis.flag_versions(j, analysis.flags)    # read for flagged tasks only


def _marks_of(analysis, versions):
    """What the trial table marks: each flagged task (its kind, category, whether it is pending, or names another
    version of the task), each labelled trial, `covered`: how many of the trials given, attempts of one task, its
    flag covers (`failure_analysis.applies`), and `left_out`: the kind of the counting flag that covers them all."""
    if analysis is None:
        return {"flags": {}, "labels": {}, "task_of": failure_analysis.task_of, "left_out": lambda trials: None,
                "covered": lambda trials: 0}
    flags = {}
    for task, f in analysis.flags.items():
        other = f.task_version is not None and versions.get(task) != f.task_version
        flags[task] = {"kind": f.kind, "category": f.category, "pending": f.status != "accepted", "other": other}

    def covered(trials):
        f = analysis.flags.get(failure_analysis.task_of(trials[0]))
        return sum(failure_analysis.applies(f, t) for t in trials) if f else 0

    def left_out(trials):
        f = analysis.flags.get(failure_analysis.task_of(trials[0]))
        return f.kind if f and f.status == "accepted" and covered(trials) == len(trials) else None
    return {"flags": flags, "labels": analysis.labels, "task_of": failure_analysis.task_of, "left_out": left_out,
            "covered": covered}


def _filtered_of(j, analysis, versions):
    """The Filtered score block: None when the job has no accepted flag, or its file cannot be read. Every
    combination of the switches is computed here, so the page switches between them without a reload."""
    if analysis is None:
        return None
    on = [k for k in failure_analysis.KINDS if request.args.get(k) == "1"]
    f = failure_analysis.filtered(j, analysis, on, versions)
    if not any(f.flagged.values()) and not f.other_version:
        return None
    offered = [k for k in failure_analysis.KINDS if f.flagged[k]]
    if any(k not in offered for k in on):                 # a switch the page does not offer is off
        on = [k for k in on if k in offered]
        f = failure_analysis.filtered(j, analysis, on, versions)
    views = [failure_analysis.filtered(j, analysis, combo, versions)
             for n in range(1, len(offered) + 1) for combo in combinations(offered, n)]
    return {"view": f, "views": views}


def _identity_names(identity: dict) -> dict:
    """The names the job page gives what identifies a run (``Job.identity``):
    its benchmark's title and each option's label, from the definitions the
    catalogue holds now; where it holds none, the key, its underscores as spaces."""
    if not identity:
        return {}
    key, version = identity.get("benchmark", ""), identity.get("benchmark_version", "")
    bench = standard_definitions.get("benchmark", f"{key}@{version}" if version else key) if key else None
    ref = identity.get("agent", "")
    other = next((d for d in (standard_definitions.get(kind, ref) for kind in ("agent", "module")) if d), None) if ref else None

    def labels(d, given):
        declared = (d or {}).get("options") or {}
        return {k: (declared.get(k) or {}).get("label") or k.replace("_", " ").capitalize() for k in given}
    return {"benchmark": standard_definitions.title(bench) if bench else " ".join(w for w in (shared.names().benchmark(key), version) if w),
            "benchmark_options": labels(bench, identity.get("benchmark_options") or {}),
            "agent_options": labels(other, identity.get("agent_options") or {})}


def waiting_of(j, running=()) -> list:
    """The tasks a standard job planned that have no result (``rerun.unfinished``), each {trial, trials, unit, folder,
    running, outcome}: one row per unit, with its planned attempts in ``trials`` and its first in ``trial``.
    Never begun, or begun and ended with none (``folder``); ``running``, one of the trials
    ``running`` names, those a re-run under way runs. ``outcome``: ``not_run`` for a task never begun of a job
    started on some of its plan (``start_with``), ``no_result`` otherwise. Its feed is read only for a job with
    fewer trials than it planned: [] for every other job."""
    if not j.standard or len(j.trials) >= j.n_planned:
        return []
    from nullius.standard.runner import rerun
    waiting = {}
    for name, x in rerun.unfinished(j.dir).items():
        row = waiting.setdefault(x["unit"], dict(x, trial=name, trials=[], running=False,
                                               outcome="not_run" if j.start_with else "no_result"))
        row["trials"].append(name)
        row["running"] |= name in running
        if x["folder"]:
            row.update(folder=x["folder"], outcome="no_result")
    return list(waiting.values())


def plan_sets(j, waiting: list) -> list:
    """The task sets of the job's benchmark and dataset (of a set of several, its list of that dataset) that name
    planned tasks with no result: [{name, trials, tasks}], ``name`` the set's label, ``trials`` those of ``waiting``
    (:func:`waiting_of`) the set names and no re-run is running. What the job page's "Run a set" offers; [] when
    no set names one."""
    if not waiting:
        return []
    try:
        with open(os.path.join(j.dir, "config.json"), encoding="utf-8") as f:
            cfg = json.load(f)
        bench = (cfg.get("standard") or {}).get("benchmark")
        dataset = str(((cfg.get("datasets") or [{}])[0] or {}).get("name") or "").partition("/")[2]
    except (OSError, ValueError, AttributeError):
        return []
    if not isinstance(bench, str) or not bench:
        return []
    try:
        entries, _ = task_sets.entries(bench)
    except task_sets.Refused:
        return []
    out = []
    for e in entries:
        if dataset not in task_sets.datasets_of(e):
            continue
        wanted = set(task_sets.parts(e)[dataset])
        trials = [w["trial"] for w in waiting if w["unit"] in wanted and not w["running"]]
        if trials:
            out.append({"name": task_sets.label_of(e), "trials": trials,
                        "tasks": len({w["unit"] for w in waiting if w["trial"] in trials})})
    return out


def _set_link(j) -> dict:
    """The task set a job ran as its page names it: {name, link}, ``name`` its label. Found by its id, under the name
    it has now (a set renamed since), its link the set's page; when the catalogue here holds no set of that id, the
    label the job recorded and no link."""
    ts = j.task_set
    if not ts:
        return {}
    entry = task_sets.by_id(ts["benchmark"], ts.get("id"), ts["name"]) if ts.get("benchmark") else None
    if entry is None:
        return {"name": ts.get("label") or ts["name"], "link": ""}
    held = task_sets.datasets_of(entry)            # of a set of several datasets, the one the job ran
    shown = j.dataset.rpartition("/")[2] if j.dataset.rpartition("/")[2] in held else held[0]
    return {"name": task_sets.label_of(entry), "link": url_for("benchmark_tasks", key=ts["benchmark"], dataset=shown,
                                                               set=entry["name"])}


def _set_saving(j) -> bool:
    """Whether the job page offers "Save as task set": a standard job of a benchmark in the catalogue, whose trials
    record their units, on a browser of this machine."""
    if not j.standard or not shared._local_client():
        return False
    try:
        with open(os.path.join(j.dir, "config.json"), encoding="utf-8") as f:
            bench = (json.load(f).get("standard") or {}).get("benchmark")
    except (OSError, ValueError, AttributeError):
        return False
    return bool(isinstance(bench, str) and standard_definitions.get("benchmark", bench))


@app.route("/job/<job_id>/task-set", methods=["POST"])
def job_task_set(job_id):
    """Keep the units of the trials the outcome filter shows (every trial without one) as a new task set: each by
    the full unit id its trial records (standard/runner/sets.py, ``from_job``); then the set's page."""
    shared._require_csrf()
    if not shared._local_client():
        abort(403, description="Task sets are saved from a browser on the application host only.")
    j = shared._find_job(shared._jobs_for_request(), job_id)
    if j is None or not _set_saving(j):
        abort(404)
    with open(os.path.join(j.dir, "config.json"), encoding="utf-8") as f:
        std = json.load(f)["standard"]
    # the set is made at the version the job ran, when the catalogue still knows it
    bench = standard_definitions.get("benchmark", str(std.get("benchmark_ref") or "")) or standard_definitions.get("benchmark", std["benchmark"])
    name, outcome = (request.form.get("name") or "").strip(), (request.form.get("outcome") or "").strip()
    from . import catalogue
    problem = catalogue._set_problem(bench["key"], name)
    back = url_for("job", job_id=job_id, **({"outcome": outcome} if outcome else {}))
    if problem:
        flash(problem, "error")
        return redirect(back)
    try:
        got = task_sets.from_job(bench, j.dir, outcomes=[outcome] if outcome else None)
        entry = task_sets.create(bench, name, dataset=got["dataset"], units=got["units"], questions=got.get("questions"),
                                 description=(request.form.get("description") or "").strip(), note=got["note"])
    except task_sets.Refused as e:
        flash(str(e), "error")
        return redirect(back)
    flash(f"Saved the task set {entry['label']}: {len(got['units'])} {'task' if len(got['units']) == 1 else 'tasks'}.", "ok")
    return redirect(url_for("benchmark_tasks", key=bench["key"], dataset=entry["dataset"], set=entry["name"]))


def _until_again(j, names):
    """The job as its page shows it while the trials ``names`` run again: a trial whose new try has not ended
    has no result in its folder yet, and its last try kept in ``retried/`` stands in its place until it has.
    (the job, the names of the trials shown by an earlier try)."""
    have = {t.trial_name for t in j.trials}
    earlier = []
    for name in names:
        if name in have:
            continue
        kept = os.path.join(j.dir, "retried")
        tries = [int(k.rpartition(".try-")[2]) for k in (os.listdir(kept) if os.path.isdir(kept) else ())
                 if k.startswith(name + ".try-") and k.rpartition(".try-")[2].isdigit()]
        t = parse.parse_trial(j.job_id, os.path.join(kept, f"{name}.try-{max(tries)}")) if tries else None
        if t is not None:
            earlier.append(replace(t, trial_name=name))
    if not earlier:
        return j, set()
    return replace(j, trials=sorted(j.trials + earlier, key=lambda t: t.trial_name)), {t.trial_name for t in earlier}


def _runs_of(g, owner=None, twice=()) -> list:
    """The runs Nullius made that hold every row of the launch *g*, and no job
    outside it; [] when a row is not one of theirs. ``owner``: a job's run.
    ``twice``: the jobs whose run is not known (``_grouped``): []."""
    owner = owner or shared.run_for
    ids = g.job_ids + g.pending
    runs = list({id(e): e for e in map(owner, ids)}.values())
    if None in runs or set(twice) & set(ids) or any(not {str(x.get("name")) for x in e.plan.jobs} <= set(ids) for e in runs):
        return []
    return runs


def _rest(g, owner, twice=()) -> list:
    """Run again on a suite's launch *g*: (run, part) for each run of it with members not begun (``Execution.rest``);
    [] while one of its runs goes or copies its job back, when a row is not one of theirs, or nothing is left."""
    ids = g.job_ids + g.pending
    runs = list({id(e): e for e in map(owner, ids)}.values())
    if None in runs or set(twice) & set(ids) or any(e.state in execution.ALIVE or e.copying or e.deleted for e in runs):
        return []
    return [(e, p) for e in runs for p in [e.rest(ids)] if p]


def _undeletable(runs) -> str:
    """Why Delete cannot take these runs, in a few words; '' when it can."""
    if not runs:
        return "no run record"
    if any(e.state in execution.ALIVE and not e.unanswered for e in runs):
        return "not while it runs"
    try:
        execution.deletable([e.plan.name for e in runs], runs[0].root)
    except (OSError, ValueError):
        return "its run record cannot be read"
    return ""


def _deletion(runs, held=None):
    """What deleting these runs removes, for the question Delete asks; None while they cannot all be deleted."""
    if _undeletable(runs):
        return None
    try:
        return execution.deletion([e.plan.name for e in runs], shared.WS_HOME, runs[0].root, held)
    except (OSError, ValueError):
        return None


def _deletable(job_id, ex):
    """The key of this job's launch when the Runs page offers its Delete, else None."""
    if ex is None or (ex.state in execution.ALIVE and not ex.unanswered):
        return None
    grouped, runs, twice = _grouped()[3:]
    g = next((g for g in grouped if job_id in g.job_ids + g.pending), None)
    # a job shown from another workspace is not the open one's of that name
    return g.key if g is not None and runs.get(job_id) is ex and _deletion(_runs_of(g, runs.get, twice)) else None


def _run_state(e) -> str:
    """A run record's state in the Runs page's words: ``refused`` when it failed with every job refused before it started."""
    jobs = [str(x.get("name")) for x in e.plan.jobs]
    return "refused" if e.state == "failed" and jobs and all(map(e.refused, jobs)) else _said(e.state)


def _catalogued(recipe, recorded, std) -> tuple:
    """A launch's benchmark and datasets, each a (title, link) pair, from the recipe its runs were compiled
    from: by the catalogue's names, linked to the benchmark's page (a dataset of the standard, ``std``, to its
    Proofs); what the catalogue does not list stays as written, unlinked. A launch with no recipe has only
    the dataset its jobs recorded."""
    cat = shared._catalog_cached()
    ref = str(recipe.get("benchmark") or "")
    b = next((x for x in cat.listed_benchmarks if x.key == ref.split("@")[0]), None)
    bench = (b.title, url_for("benchmark_page", key=b.key)) if b else (ref, None) if ref else None
    ours = {x["id"]: x["label"] for x in (standard_definitions.find(std, ref) or {}).get("datasets", [])} if b else {}
    datasets = []
    wanted = recipe.get("datasets") if isinstance(recipe.get("datasets"), list) else [recipe.get("dataset")]   # as recipe.compile reads them
    for w in (str(w) for w in wanted if w):
        d = next((d for d in cat.datasets_of(b) if w in (d.key, d.registry, d.hub)), None) if b else None
        datasets.append((d.title, url_for("benchmark_page", key=b.key, _anchor=d.key)) if d else
                        (ours[w], url_for("benchmark_page", key=b.key, _anchor="standard")) if w in ours else (w, None))
    if not datasets and recorded and recorded != "mixed":
        datasets.append((shared.dataset_title(recorded), None))
    return bench, datasets


def _held_launches() -> tuple:
    """Every launch Nullius made (``_every``) as the Launches page lists it:
    [(launch, its runs, the workspaces with a root in their folders)];
    ``held``: a record's real folder -> ``workspace.holding`` of it; and
    ``_every``'s job folder -> job. The Workspaces page counts each workspace's
    launches from it."""
    recs = sorted(execution.EXECUTIONS.values(), key=lambda e: e.started)
    held = workspace.holding_all(shared.WS_HOME, {os.path.realpath(e.dir) for e in recs})
    by_dir, every = _every()
    rows = [(g, runs, list({w.name: w for e in runs for w, _ in held.get(os.path.realpath(e.dir), [])}.values()))
            for g in every for runs in [_runs_of(g, _by_folder(g, by_dir)[1])]]
    return rows, held, by_dir


def _inventory(g, runs, wss, by_dir) -> dict:
    """One launch as a row of the Launches page (``_held_launches``' row); what
    its Delete would take is asked only when it opens (``launch_ask``)."""
    by_id, owner = _by_folder(g, by_dir)
    return {"launch": g, "runs": runs, "why": _undeletable(runs), "shards": len(runs), "state": _most_telling(map(_run_state, runs)),
            **workspace_runs.tally(g, by_id, owner), "machines": list(dict.fromkeys(e.plan.host.label if e.plan.host else "this machine" for e in runs)),
            "bytes": sum(map(execution.run_size, runs)), "workspaces": wss,
            # the agents its jobs recorded, and those its records name for jobs not written yet
            "agents": sorted({by_id[i].agent_label for i in g.job_ids if by_id[i].agent_label} | {str(x["agent"]) for e in runs for x in e.plan.jobs if x.get("agent")})}


@app.route("/launches")
def launches_page():
    """Every launch Nullius made, in a workspace or not. ``?ws=<name>``: the
    Workspaces filter starts on that workspace alone."""
    wss = workspace.list_all(shared.WS_HOME)
    held_rows, _, by_dir = _held_launches()
    rows = [_inventory(g, runs, holders, by_dir) for g, runs, holders in held_rows]
    std = standard_definitions.load("benchmark")[0]
    for r in rows:
        r["bench"], r["datasets"] = _catalogued(r["runs"][0].plan.recipe if r["runs"] else {}, r["launch"].dataset, std)
    choices = {"bench": [("", "none")] + sorted({(r["bench"][0], r["bench"][0]) for r in rows if r["bench"]}),
               "dataset": [("", "none")] + sorted({(d, d) for r in rows for d, _ in r["datasets"]}),
               "state": [(s, s) for s in _TELLING if any(r["state"] == s for r in rows)],
               "machines": sorted({(m, m) for r in rows for m in r["machines"]}),
               "ws": [("", "none")] + [(w.name, w.label) for w in wss]}
    only = {"ws": request.args["ws"]} if request.args.get("ws") in {w.name for w in wss} else {}
    return render_template("runs/launches.html", rows=rows, workspaces=wss, choices=choices, telling=_TELLING, only=only)


@app.route("/launch/<key>/ask")
def launch_ask(key):
    """What the Launches page's Delete asks of a launch, in the dialog: the
    Runs page's question, worked out only now; 409 when it cannot be deleted."""
    g, runs = _launch_in_every(key)
    gone = _deletion(runs)
    if gone is None:
        return f"Delete launch: {_undeletable(runs) or 'its run record cannot be read'}", 409
    named = lambda key, version: " ".join(filter(None, (shared.names().agent(key), version)))
    items = [(named(*str(x["agent"]).partition("@")[::2]) if x.get("agent") else str(x.get("name")))
             + (f" ({len(runs)} shards)" if len(runs) > 1 else "") for x in runs[0].plan.jobs]
    return render_template_string("{% from 'runs/_launch_ask.html' import ask %}{% call ask(L, gone, 'launches') %}"
                                  "{% for i in items %}<li>{{ i }}</li>{% endfor %}{% endcall %}", L=g, gone=gone, items=items)


def _key_here(key) -> str:
    """The key the open workspace's Runs page gives the launch *key* of the
    Launches page: its own record's block, else the block holding its jobs in
    their own folders (a job of that name in another folder is another run's),
    else *key*."""
    g = next((g for g in _every()[1] if g.key == key), None)
    if g is None or shared.STATE["workspace"] is None:
        return key
    _, have, _, grouped, _, _ = _grouped()
    if any(h.key == key for h in grouped):
        return key
    real = {os.path.realpath(d) for d in g.dirs.values()}
    ids = {i for i in g.job_ids + g.pending if i in have and os.path.realpath(have[i]) in real}
    return next((h.key for h in grouped if ids & set(h.job_ids + h.pending)), key)


@app.route("/launch/<key>/open")
def launch_open(key):
    """The open workspace's Runs page at the launch *key*."""
    return redirect(url_for("index", view="launch", _anchor=_key_here(key).replace(":", "-")))


@app.route("/launch/<key>/add", methods=["POST"])
def launch_add(key):
    """Add a launch's job roots to the workspace the form names, or, when it
    names none, to a new workspace called the form's ``label`` and opened."""
    shared._require_csrf()
    if not shared._local_client():
        abort(403)
    g, runs = _launch_in_every(key)
    name = request.form.get("workspace", "")
    ws = workspace.load(shared.WS_HOME, name) if name else None
    if name and ws is None:
        abort(404)
    roots = [e.jobs for e in runs if os.path.isdir(e.jobs)]
    if roots:
        if ws:
            shared.adopt_roots(roots, into=ws.name)
        else:   # adopt_roots(new=True) without a label reopens a workspace that holds these roots; the user asked for a new one
            shared.open_workspace(ws := workspace.create(shared.WS_HOME, roots, request.form.get("label", "").strip()))
        flash(Markup('Added launch <span class="mono">{}</span> to <b>{}</b>.').format(g.title, ws.label), "")
    else:
        flash(Markup('Launch <span class="mono">{}</span> has no runs on this machine.').format(g.title), "error")
    return redirect(url_for("launches_page"))


@app.route("/launch/<key>/delete", methods=["POST"])
def launch_delete(key):
    """Delete a launch that has ended: every run of it (``execution.delete``),
    each shard's copy on its own host when ticked. A launch with a run still
    going - not one stopping on a host that has not answered the Stop -
    or with a job from elsewhere, is refused. ``back=launches`` returns to the Launches page."""
    shared._require_csrf()
    if not shared._local_client():
        abort(403)
    every = request.form.get("back") == "launches"
    if shared.STATE["workspace"] is None and not every:
        abort(404)
    back = url_for("launches_page") if every else url_for("index", view="launch")
    if every:
        g, runs = _launch_in_every(key)
    else:
        grouped, here, twice = _grouped()[3:]
        g = next((g for g in grouped if g.key == key), None)
        if g is None:
            abort(404)
        runs = _runs_of(g, here.get, twice)
    if not runs:
        flash(f"{g.title} has runs that Nullius did not start: it cannot be deleted here.", "error")
        return redirect(back)
    try:
        gone = execution.delete([e.plan.name for e in runs], shared.WS_HOME, runs[0].root, copies=set(request.form.getlist("host")))
    except (OSError, ValueError) as e:
        flash(str(e), "error")
        return redirect(back)
    ws = shared.STATE["workspace"]
    if ws is not None and any(w["ws"].name == ws.name for r in gone["runs"] for w in r["workspaces"]):
        shared.open_workspace(workspace.load(shared.WS_HOME, ws.name))      # read without the runs' roots from now on
    said = Markup('{} launch <span class="mono">{}</span>').format(
        "Could not delete" if len(gone["stays"]) == len(gone["runs"]) else "Deleted part of" if gone["stays"] else "Deleted", g.title)
    flash(said + "".join(f"; {k}" for k in gone["kept"]) + ".", "error" if gone["stays"] else "")
    return redirect(back)


@app.route("/launch/<key>/again", methods=["POST"])
def launch_again(key):
    """Run again on a suite's launch that has ended: in each of its runs, where it ran, the suite's command once more
    (``Execution.rest``), as ``nullius standard run SUITE PARTICIPANT --name LAUNCH`` run again is: a member whose job
    is there is skipped, the rest start. A job's Run selected again's guards, asked of every run before any starts."""
    shared._require_csrf()
    if not shared._local_client():
        abort(403)
    if shared.STATE["workspace"] is None:
        abort(404)
    grouped, here, twice = _grouped()[3:]
    g = next((g for g in grouped if g.key == key), None)
    if g is None:
        abort(404)
    from . import execute
    back = url_for("index", view="launch", _anchor=key.replace(":", "-"))
    rest, known = _rest(g, here.get, twice), {h.entry for h in execute._hosts()}
    why = "" if rest else f"{g.title}: no member is left to start, or a run of it still goes."
    for ex, _ in rest:
        recipe = ex.plan.recipe or {}
        if ex.plan.host is not None and ex.plan.host.entry not in known:
            why = why or f"Its host, {ex.plan.host.label}, is no longer in Settings."
        elif not ex.plan.keyless:
            why = why or execute.providers_problem(dict(recipe, provider=recipe.get("provider") or "openai"), execute.standard_recipe.compile(recipe))
    if why:
        flash(why, "error")
        return redirect(back)
    for ex, part in rest:
        try:
            ex.again(part)
        except (ValueError, OSError) as e:
            flash(f"{ex.plan.name}: {e}", "error")
            return redirect(back)
    flash(Markup('Launch <span class="mono">{}</span>: starting {}.').format(g.title, ", ".join(n for _, p in rest for n in p["jobs"])), "")
    return redirect(back)


def _view_of(board, j=None, ex=None) -> str | None:
    """Explicit tabs win; launch logs precede a usable live feed."""
    ready = board and board.get("initial") and board["initial"]["state"] != "unknown"
    asked = request.args.get("view")
    if asked == "logs" and ex is not None:
        return "logs"
    if not ready:
        if ex is None:
            return "results" if j is not None and j.is_preparing and not shared.ended_for(j.job_id, j) else None
        return "results" if asked == "results" else "logs"
    if asked in ("live", "results"):
        return asked
    return "live" if board["running"] or (j is not None and j.is_preparing) else "results"


def _live_board_state(j):
    """Whether the job page has a live board, and from what.
    """
    if not live.has_feed(j.dir):
        return None
    try:
        snap = live.snapshot(j.dir, ended=shared.ended_for(j.job_id, j), with_timeline=True, held=_held(j))
    except live.FeedError as e:
        # A malformed line in the middle of the feed is a broken writer, not a
        # race. The page must still render — the settled sections read
        # result.json, not the feed — so the board steps aside and says why.
        return {"running": False, "initial": None, "error": str(e)}
    # "running" here means "show the board and keep polling": the preparation
    # window and the starting state are on the board too, so it is every
    # state but finished — and unknown, an empty feed, which has nothing to show.
    return {"running": snap["state"] in ("preparing", "starting", "running"), "initial": _with_this_run(j, snap)}


def _held(j):
    """What the board asks of a standard job no run of this application writes while its feed is open: whether a
    runner still holds the job's lock, as one does from its feed's first line to its end. None for a run of this
    application's: its record says when it ended (``shared.ended_for``), and its runner may be on another machine."""
    if not j.standard or shared.run_for(j.job_id, j) is not None:
        return None
    from nullius.standard.runner import rerun

    def held():
        try:
            return rerun.running(j.dir)
        except OSError:                          # a lock this server cannot open: as the feed says
            return True
    return held


def _with_this_run(j, snap: dict) -> dict:
    """The board's snapshot, with ``this_run`` while a standard job started on some of its plan runs: the trials
    of that run, the units its config began with or those the latest later start names, or the trial IDs chosen
    for that later start where this application started it. The board counts the planned trials outside it as not
    run, not queued. The snapshot as it was otherwise."""
    if not j.standard or snap.get("state") not in ("starting", "running"):
        return snap
    from nullius.standard.runner import rerun
    try:
        starts = [e.data for e in live.read_events(live.feed_path(j.dir)).events if e.event == "job.start"]
        with open(os.path.join(j.dir, "config.json"), encoding="utf-8") as f:
            began = ((json.load(f).get("standard") or {}).get("start_with") or {}).get("units")
    except (OSError, ValueError, AttributeError):
        return snap
    units = starts[-1].get("tasks") if len(starts) > 1 else began
    plan = rerun.planned(j.dir) if isinstance(units, list) else None
    if not plan:
        return snap
    ex = shared.run_for(j.job_id, j) if len(starts) > 1 else None
    chosen = ex.again_of(j.job_id) if ex is not None else None
    if chosen is not None:                   # the attempts chosen, not every attempt of their tasks
        return dict(snap, this_run=list(dict.fromkeys(chosen["trials"])))
    wanted = set(units)
    return dict(snap, this_run=[name for name, unit in plan if unit in wanted])


@app.route("/job/<job_id>/live")
def job_live(job_id):
    """The board's snapshot, folded fresh from the feed on every call.

    Deliberately not through the workspace cache: the cache is keyed by the
    files parse reads, and a feed that grows every second would either miss
    the cache on every request or, worse, hit it and show a board that stopped.
    Folding a few thousand lines is cheap enough to do every second.
    """
    j = shared._job_for_request(job_id)
    if not j or not live.has_feed(j.dir):
        ex = shared.run_on_page(job_id, j)
        ended = ex.job_state(job_id) if ex is not None else None
        if not ended and ex is not None and ex.state not in execution.ALIVE:
            ended = (ex.state, ex.finished)
        if ended:
            # The preparing page must settle even if the runner never wrote a feed.
            pending = {"state": "finished", "running": False, "ended_by": ended[0]}
        elif ex is not None or (j is not None and j.is_preparing):
            # A known launch may still be fetching its source, before any job files exist.
            pending = {"state": "preparing", "running": False}
        else:
            abort(404)
        response = jsonify(pending)
        response.headers["Cache-Control"] = "no-store"
        return response
    try:
        snap = live.snapshot(j.dir, ended=shared.ended_for(j.job_id, j), with_timeline=True, held=_held(j))
    except live.FeedError as e:
        response = jsonify({"error": f"events.jsonl is not a feed: {e}"})
        response.status_code = 422
        response.headers["Cache-Control"] = "no-store"
        return response
    response = jsonify(_with_this_run(j, snap))
    response.headers["Cache-Control"] = "no-store"
    return response
