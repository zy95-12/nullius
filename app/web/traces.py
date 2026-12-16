"""A trial: its trace, trajectory, conversation and artifacts."""
from __future__ import annotations

import json
import os
import re
import threading
import unicodedata
from collections import OrderedDict
from urllib.parse import quote
from flask import abort, flash, g, jsonify, redirect, render_template, request, url_for
from werkzeug.http import quote_header_value
from nullius.traces import behavior, calls, charts, conversation, perfetto, trace, trajectory
from nullius.runs import artifacts, attempts as task_attempts, evidence, parse

from .core import app
from . import shared


def _dataset_dirs(job):
    """Candidate dataset checkouts for a job's tasks, best lead first.

    The job config's dataset path (absolute, or relative to wherever harbor
    ran), then DATASET_ROOTS. Registry-fetched runs carry no path, so
    the env var is the only way to point those at a local checkout.
    """
    candidates = [job.dataset_path] + os.environ.get(
        "DATASET_ROOTS", ""
    ).split(os.pathsep)
    dirs = []
    for c in candidates:
        if not c:
            continue
        p = os.path.abspath(os.path.expanduser(c))
        if os.path.isdir(p) and p not in dirs:
            dirs.append(p)
    return dirs


def _gold_localization(job, trial, traj):
    """Agent-edited files vs the task's gold patch, or None when no local
    dataset checkout (or no parsable gold diff) can be found."""
    if traj is None:
        return None
    for root in _dataset_dirs(job):
        solve = os.path.join(root, trial.task_base, "solution", "solve.sh")
        if not os.path.isfile(solve):
            continue
        try:
            with open(solve, encoding="utf-8") as fh:
                gold = behavior.gold_files(fh.read())
        except OSError:
            return None
        if gold:
            return behavior.localization(traj.files_touched, gold)
    return None


# An attempt's try before its last, as a page addresses it (parse.tries)
_TRY_RE = re.compile(r"^(?P<trial>.+)\.try-(?P<n>[1-9][0-9]?)$")


def _find_trial(job, trial_name):
    return next((x for x in job.trials if x.trial_name == trial_name), None)


def _tries(attempt):
    """``parse.tries`` of an attempt, read once a request: a try's page finds
    its try in the same list its tabs show."""
    seen = g.setdefault("tries", {})
    key = (attempt.job_id, attempt.trial_name)
    if key not in seen:
        seen[key] = parse.tries(attempt)
    return seen[key]


def _find_try(job, name):
    m = _TRY_RE.match(name)
    kept = _find_trial(job, m["trial"]) if m else None
    return next((t for _, t in _tries(kept) if t.trial_name == name), None) if kept else None


def _attempt_of(job, trial):
    """The trial a try is one of: the attempt's last, the one the job counts.
    A trial of the job is its own."""
    if any(t is trial for t in job.trials):
        return trial
    m = _TRY_RE.match(trial.trial_name)
    return (_find_trial(job, m["trial"]) if m else None) or trial


def _trial_evidence(job_id, trial_name, tries=False, views=False):
    """Resolve URL identifiers through parsed runs, never as filesystem paths.
    ``tries``: an attempt's earlier try too, ``<trial>.try-N``: evidence to
    read, never a trial to judge. ``views``: a job folder of several agents
    redirects to the view that holds the trial (``parse.views_of``)."""
    one = shared._one_folder(job_id) if views else None
    mine = parse.views_of(one, job_id) if one else []        # job_id names that one folder of several agents
    job = shared._find_job(one, job_id) if mine else shared._job_for_request(job_id)
    trial = job and (_find_trial(job, trial_name) or (_find_try(job, trial_name) if tries else None))
    # a redirect is possible, or folders compete: whose each id is, over the whole workspace
    if views and trial is None and (one is None or any(_find_trial(v, trial_name) for v, _ in mine)):
        view = parse.view_of_trial(parse.views_of(shared._jobs_for_request(), job_id), trial_name)
        if view is not None:        # the route's own path, the query as it came
            target = url_for(request.endpoint, **dict(request.view_args, job_id=view.job_id), workspace=None)
            abort(redirect(target + ("?" + request.query_string.decode() if request.query_string else "")))
    if trial is None and job is None and views:
        moved = shared.held_elsewhere(job_id)
        if moved is not None:
            abort(moved)
    if trial is None:
        abort(404)
    return job, trial


def _requested_trace(trial):
    """One trace/filter resolution for the page and its read-only detail API.

    `zoom` is parsed beside `hide`/`hide_span` because it is part of the same
    URL-defined view — but it re-bases the waterfall's axis on one subtree and
    hides nothing (`trace.Filter`).
    """
    filt = trace.Filter.of(request.args.getlist("hide"), request.args.getlist("hide_span"),
                           request.args.get("zoom"), request.args.get("window"))
    return _parsed_trace(trial.trace_path, filt) if trial.has_trace else None

# Traces parsed for a view: the fold, prune, redaction and breakdowns take about a second at 6k spans. Kept by file (path, size, mtime) and view, a few at a time; a Trace
# is not changed once parsed.
_PARSED: "OrderedDict" = OrderedDict()
_PARSED_MAX = 8
_PARSED_LOCK = threading.Lock()


def _parsed_trace(path, filt):
    try:
        st = os.stat(path)
    except OSError:
        return trace.load(path, filt)
    key = (os.path.realpath(path), st.st_size, st.st_mtime_ns, filt)
    with _PARSED_LOCK:
        if key in _PARSED:
            _PARSED.move_to_end(key)
            return _PARSED[key]
    tr = trace.load(path, filt)
    with _PARSED_LOCK:
        _PARSED[key] = tr
        while len(_PARSED) > _PARSED_MAX:
            _PARSED.popitem(last=False)
    return tr


# A trial's calls read for a view (``calls.view``): every page of them, every picture asked for, would
# parse its store again. Kept by the files read (size, mtime), a few trials at a time; a view is not
# changed once read.
_CALLS: "OrderedDict" = OrderedDict()
_CALLS_MAX = 8


def _calls_view(trial, traj=None):
    path = trial.trajectory_path if trial.has_trajectory else ""
    key = (os.path.realpath(trial.dir), calls.signature(trial.dir, path))
    with _PARSED_LOCK:
        if key in _CALLS:
            _CALLS.move_to_end(key)
            return _CALLS[key]
    if traj is None and path:
        traj = trajectory.load(path)
    got = calls.view(trial.dir, traj)
    with _PARSED_LOCK:
        _CALLS[key] = got
        while len(_CALLS) > _CALLS_MAX:
            _CALLS.popitem(last=False)
    return got


@app.route("/trial/<job_id>/<trial_name>/picture/<sha256>")
def trial_picture(job_id, trial_name, sha256):
    """A picture the trial's agent sent its model, by its sha256: only one its own store lists, of an
    image type. Its content is its hash's, so the browser may keep it for good."""
    _, t = _trial_evidence(job_id, trial_name, tries=True)
    try:
        data, kind = calls.picture(_calls_view(t), sha256)
    except LookupError:
        abort(404)
    response = app.response_class(data, mimetype=kind)
    response.headers["Cache-Control"] = "private, max-age=31536000, immutable"
    response.headers["X-Content-Type-Options"] = "nosniff"
    return response


@app.route("/trial/<job_id>/<trial_name>/artifact/<key>")
def artifact_page(job_id, trial_name, key):
    job, trial = _trial_evidence(job_id, trial_name, tries=True)
    try:
        record = artifacts.read(trial.dir, key, request.args.get("page", 1), artifacts.declared(trial.source))
    except (LookupError, OSError):
        abort(404)
    response = app.make_response(render_template("traces/artifact.html", job=job, trial=trial,
                                                 artifact=record))
    response.headers["Cache-Control"] = "no-store"
    return response


@app.route("/trial/<job_id>/<trial_name>/artifact/<key>/download")
def artifact_download(job_id, trial_name, key):
    """The record whole, redacted as the reader shows it: what Download saves
    and Copy puts on the clipboard. One past the reader's limit is cut there,
    as its page says, and saved under a name that says so."""
    _, trial = _trial_evidence(job_id, trial_name, tries=True)
    declared = artifacts.declared(trial.source)
    try:
        text, truncated = artifacts.whole(trial.dir, key, declared)
    except (LookupError, OSError):
        abort(404)
    name = re.sub(r"[\x00-\x1f\x7f-\x9f]", "", os.path.basename(artifacts.describe(key, declared)[1]))
    if truncated:
        stem, ext = os.path.splitext(name)
        name = f"{stem}.partial{ext}"
    response = app.response_class(text, mimetype="application/json" if name.endswith(".json") else "text/plain")
    if not request.args.get("inline"):
        fallback = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode("ascii")
        disposition = f'attachment; filename={quote_header_value(fallback, allow_token=False)}'
        if not name.isascii():
            disposition += "; filename*=UTF-8''" + quote(name, safe="")
        response.headers["Content-Disposition"] = disposition
    response.headers["Cache-Control"] = "no-store"
    response.headers["X-Content-Type-Options"] = "nosniff"      # a run's own text, shown as text whatever it holds
    return response


@app.route("/trial/<job_id>/<trial_name>/conversation")
def conversation_data(job_id, trial_name):
    _, t = _trial_evidence(job_id, trial_name, tries=True)
    traj = trajectory.load(t.trajectory_path) if t.has_trajectory else None
    view = _calls_view(t, traj) if request.args.get("kind") == "calls" else None
    if view is not None and (view["calls"] or view.get("notice")):
        payload = calls.page(view, query=request.args.get("q", ""), page=request.args.get("page", 1),
                             position=request.args.get("position"), step=request.args.get("step"),
                             section=request.args.get("section"), chunk=request.args.get("chunk", 0))
        for item in ((payload["selected"] or {}).get("sent") or {}).get("items") or []:
            for pic in item["pictures"]:
                if pic["stored"]:
                    pic["url"] = url_for("trial_picture", job_id=job_id, trial_name=trial_name, sha256=pic["sha256"],
                                         workspace=request.args.get("workspace"))
        response = jsonify(payload)
        response.headers["Cache-Control"] = "no-store"
        return response
    payload = conversation.page(
        traj, query=request.args.get("q", ""), kind=request.args.get("kind", "all"),
        page=request.args.get("page", 1), position=request.args.get("position"),
        step=request.args.get("step"), section=request.args.get("section"),
        chunk=request.args.get("chunk", 0),
    )
    response = jsonify(payload)
    response.headers["Cache-Control"] = "no-store"
    return response


@app.route("/trial/<job_id>/<trial_name>/trace-span")
def trace_span_data(job_id, trial_name):
    _, t = _trial_evidence(job_id, trial_name, tries=True)
    tr = _requested_trace(t)
    try:
        payload = conversation.span_detail(
            tr, request.args.get("span", ""), section=request.args.get("section"),
            chunk=request.args.get("chunk", 0),
        )
    except LookupError:
        abort(404)
    response = jsonify(payload)
    response.headers["Cache-Control"] = "no-store"
    return response


@app.route("/trial/<job_id>/<trial_name>")
def trial(job_id, trial_name):
    j, t = _trial_evidence(job_id, trial_name, tries=True, views=True)
    attempt = _attempt_of(j, t)            # t itself, or the attempt's last try when t is an earlier one
    traj = trajectory.load(t.trajectory_path) if t.has_trajectory else None
    ok = traj is not None and not traj.error
    bench_parts = None
    if j.runner:
        try:                                       # an item scored part by part: each part's text, answer and score
            with open(os.path.join(t.dir, "verifier", "parts.json"), encoding="utf-8") as fh:
                got = json.load(fh)
            if isinstance(got, dict) and isinstance(got.get("parts"), list):
                bench_parts = {"says": str(got.get("says") or ""), "nouns": str(got.get("nouns") or "parts"),
                               "parts": [x for x in got["parts"] if isinstance(x, dict)]}
                # what the definition chose to show of a part, under its own words, in its order
                bench_parts["shows"] = list(dict.fromkeys(k for x in bench_parts["parts"] if isinstance(x.get("shows"), dict) for k in x["shows"]))
        except (OSError, ValueError):
            pass
    steps_of = None
    if j.runner:
        # the benchmark's own count of the trial's steps and its limit, as its score said them
        counted = parse.read_detail(t.dir) or {}
        whole = lambda v, least: isinstance(v, int) and not isinstance(v, bool) and v >= least
        if whole(counted.get("steps"), 0) and whole(counted.get("steps_limit"), 1):
            steps_of = {"steps": counted["steps"], "limit": counted["steps_limit"]}
    # What the benchmark recorded of a trial that fell short: the rows its entry names, else its whole detail,
    # excluding execution metadata and numbers already shown above.
    short = bool(j.runner) and t.outcome != "resolved" and not (t.score is not None and t.score >= 1)
    named = evidence.declared(t.source)
    # its end is left out where the page says it already
    said_end = (parse.read_detail(t.dir) or {}).get("ended") in ("done", "fail", "steps", "turn", t.ended_by) if j.runner else False
    head = [x for x in (t.reward, t.score) if x is not None]
    shown = {"result": head, "score": head, "reward_info.reward": head, "steps": [traj.n_steps] if ok else []}
    detail = parse.score_detail(t.dir, leave_out=("by", "tool_calls", "max_steps", "max_errors",
                                               "seed", "trial", "split", "attempts", "agent", "judge", "evaluation",
                                               *(("ended",) if said_end else ()), *(("steps", "steps_limit") if steps_of else ())),
                                shown=shown) if short and named is None else None
    reply = next((s.message for s in reversed(traj.steps) if s.source == "agent" and s.message), "") if ok else ""
    rows = evidence.rows(t.dir, named, reply) if short and named else []
    loc = _gold_localization(j, t, traj) if ok else None

    # A second, narrower query key: which kinds each chart is drawing. It changes no span in the view.
    cfilt = charts.ChartFilter.of(request.args.getlist("chart_off"))
    tr = _requested_trace(t)
    # Over `tr.roots`, which `parse` has already pruned — the charts describe the
    # filtered view by construction, so there is one definition of "which spans
    # are in this view" and it is still the query string.
    ch = charts.charts_for(tr.roots, cfilt) if tr and tr.visible else None
    # a record never written has no row; the benchmark's own declared records after Nullius's
    records = [r for r in artifacts.listing(t.dir, artifacts.declared(t.source)) if r["exists"]]
    for record in records:
        record["url"] = url_for("artifact_page", job_id=job_id, trial_name=trial_name,
                                key=record["key"], workspace=request.args.get("workspace"))
        record["download"] = url_for("artifact_download", job_id=job_id, trial_name=trial_name,
                                     key=record["key"], workspace=request.args.get("workspace"))
    pictures = calls.pictures_kept(t.dir)        # the pictures sent to the model, a row of their own
    n_calls = calls.recorded(t.dir)
    if not n_calls and os.path.isdir(calls.store_folder(t.dir)):
        notice = _calls_view(t, traj).get("notice")
        if notice:
            flash(notice, "error")
    return render_template(
        "traces/trial.html", job=j, trial=t, traj=traj, traffic=parse.traffic(j, t),
        prompt_series=traj.token_series if ok and traj.token_series else calls.prompt_series(t.dir), loc=loc, bench_parts=bench_parts, detail=detail, evidence=rows, steps_of=steps_of,
        stop_reason=t.stop_reason if short else "",
        trace=tr, charts=ch, chart_filter=cfilt,
        artifacts=records, pictures=pictures, attempt=attempt, attempts=task_attempts.of(j, attempt), tries=_tries(attempt),
        n_calls=n_calls,
        # an earlier try is evidence only: the job counts its last, and only that is judged
        judgement=_judgement_panel(j, t) if attempt is t else None,
        llm_judgement=_judgement_panel(j, t, "llm") if attempt is t else None, csrf=shared._csrf_token(),
        # an earlier try is evidence only: labels and flags belong to the trials the job counts
        failure=_failure_panel(j, t) if attempt is t else None,
    )


def _failure_panel(j, t):
    from . import failure          # here: failure imports this module
    return failure.panel(j, t)


@app.route("/trial/<job_id>/<trial_name>/attempts")
def trial_attempts(job_id, trial_name):
    """Every attempt at this trial's task, one line each, and a line for each
    earlier try its runner kept."""
    j, t = _trial_evidence(job_id, trial_name, tries=True)
    t = _attempt_of(j, t)
    # a task tried once has no tab that leads here; its one line still answers
    attempts = task_attempts.of(j, t) or task_attempts.Attempts((t,), j.scored_only)
    tries = {a.trial_name: _tries(a) for a in attempts.trials if a.n_retries}
    return render_template("traces/attempts.html", job=j, trial=t, attempts=attempts, tries=tries)


def _judgement_panel(job, trial, lane="decision"):
    from . import judge
    return judge.panel(job, trial, lane)


@app.route("/trial/<job_id>/<trial_name>/trace.perfetto")
def trace_perfetto(job_id, trial_name):
    """The trace this view shows, filter and zoom applied, in Perfetto's own format."""
    _, t = _trial_evidence(job_id, trial_name, tries=True)
    tr = _requested_trace(t)
    if tr is None or tr.error or not tr.rows:
        abort(404)
    response = app.response_class(perfetto.trace_bytes(tr), mimetype="application/octet-stream")
    response.headers["Cache-Control"] = "no-store"
    if request.args.get("download"):
        name = f"{trial_name}.perfetto-trace"
        response.headers["Content-Disposition"] = f"attachment; filename={quote_header_value(name)}"
    return response
