"""What the pages share: the open workspace, its jobs, the catalogue cache, path resolution, the query helpers, the form-token guard."""
from __future__ import annotations

import glob
import gzip
import hashlib
import ipaddress
import secrets
import os
from urllib.parse import urlencode, urlsplit
from flask import abort, g, has_request_context, redirect, request, session, url_for
from werkzeug.exceptions import Forbidden
from nullius.runs import names as run_names, parse
from nullius import execution
from nullius.catalogue import catalog
from nullius import workspace
from nullius import identity, settings, paths
from nullius.redact import redact

from .core import app


_APP_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))   # app/, one up from this package
# User settings, loaded at start and read again before any request once it has
# changed on disk (settings.sync), so a key written by hand while the app
# runs counts from the next request, without a restart; existing environment
# variables win.
ENV_FILE = paths.settings_file()
settings.load(ENV_FILE)


def _host_name(host: str) -> str:
    """A Host header's name without its port: "[::1]:5057" is "::1"."""
    if host.startswith("["):
        return host[1:host.find("]")] if "]" in host else host
    return host.rsplit(":", 1)[0] if host.count(":") == 1 else host


def _served_name(name: str) -> bool:
    """A name this server answers to. A page on a name that resolves here
    (DNS rebinding) would otherwise be same-origin with the app and pass the
    loopback, Origin and form-token guards alike; an address literal or
    localhost cannot be such a page's origin. The --host name it was started
    with is accepted as well."""
    name = name.lower().rstrip(".")
    if name == "localhost" or name.endswith(".localhost") or name == str(app.config.get("SERVED_HOST", "")).lower():
        return True
    try:
        ipaddress.ip_address(name)
        return True
    except ValueError:
        return False


@app.before_request
def _refuse_foreign_host():
    # the API's routes take a token no page can send (web/api.py): a client names the server as it reaches it
    if not _served_name(_host_name(request.host)) and not request.path.startswith("/api/v1"):
        abort(421, description="This server answers on its own address only (localhost, an IP address or its --host name).")


@app.before_request
def _sync_env_file():
    """The file as it is now. A file that cannot be read leaves the settings as loaded."""
    try:
        settings.sync(ENV_FILE)
    except (OSError, ValueError, UnicodeDecodeError) as e:
        app.logger.warning("%s not read: %s", os.path.basename(ENV_FILE), getattr(e, "strerror", None) or e)


def names() -> run_names.Names:
    """The catalogue's names for a job's keys (``runs.names``), read once per request."""
    if not has_request_context():
        return run_names.Names()
    if "names" not in g:
        g.names = run_names.Names()
    return g.names


def dataset_title(name, benchmark=""):
    """A recorded dataset's name (``Names.dataset``), falling back to the slug itself."""
    return names().dataset(name, benchmark)


# The runs table's columns, in render order, as _tables.html defines a column: its headers and Columns menu.
COLUMNS = [
    dict(key="run", label="Run", sticky=True), dict(key="agent", label="Setup"),
    dict(key="version", label="Version", title="The agent's version as the run recorded it, or the runner and its commit"),
    dict(key="start", label="Start", type="num", align="left"), dict(key="end", label="End", type="num", align="left", off=True),
    dict(key="time", label="Time", type="num"), dict(key="model", label="Model", off=True),
    dict(key="dataset", label="Dataset", off=True), dict(key="mix", label="Mix", type="num", align="left"),
    dict(key="trials", label="Trials", type="num"), dict(key="solved", label="Solved", type="num"),
    dict(key="raw", label="Raw", type="num", title="Solved ÷ all trials", off=True),
    dict(key="adjusted", label="Adjusted", type="num", title="Solved ÷ trials that actually ran (excludes infra failures)"),
    dict(key="infra", label="Infra errors", type="num",
         title="Trials that never got a fair attempt: rate limits and setup failures. Excluded from Adjusted."),
    dict(key="broke", label="Broke tests", type="num", title="Trials whose patch broke previously-passing tests"),
    dict(key="tokens", label="Tokens", type="num", title="Input + output tokens across the run"),
    dict(key="cost", label="Cost", type="num", title="Only recorded by agents that report it"),
]


# Active roots, mutable at runtime via the workspace picker. Seeded at
# startup from CLI args / env; roots may be empty, in which case the UI asks.
# `label` is what the header shows — roots can be an internal detail.
# The open workspace, and what it resolved to. `roots` and `label` are what
# the user pointed at; `job_roots` the directories parse walks: those roots and
# the conversions the workspace kept (`workspace.walked`), set when it is opened.
STATE: dict = {"roots": [], "label": "", "workspace": None, "job_roots": []}
WS_HOME = workspace.home()


# A path containing any of these is treated as a glob, so one entry can name
# several run directories: jobs_*, current/jobs_*/2026-08-*, **/jobs.
GLOB_CHARS = "*?["


def is_pattern(value) -> bool:
    return any(ch in (value or "") for ch in GLOB_CHARS)


def resolve_submitted_paths(values):
    """Split submitted paths into (existing dirs, unusable), preserving order.

    Globs expand to every matching directory. Non-matching
    patterns are reported like a missing directory rather than silently
    resolving to nothing.
    """
    good, bad = [], []
    for raw in values:
        raw = (raw or "").strip()
        if not raw:
            continue
        expanded = os.path.expanduser(raw)
        resolved = os.path.abspath(expanded)
        if is_pattern(raw) and os.pardir in expanded.split(os.sep):   # each match, `..` intact, then as reached
            matches = [os.path.abspath(parse.through_links(p)) for p in sorted(glob.glob(os.path.join(os.getcwd(), expanded), recursive=True))
                       if os.path.isdir(p)]
        elif is_pattern(raw):
            matches = sorted(p for p in glob.glob(resolved, recursive=True) if os.path.isdir(p))
        else:
            resolved = os.path.abspath(parse.through_links(expanded))
        if is_pattern(raw):
            if not matches:
                bad.append(raw)
            for p in matches:
                if p not in good:
                    good.append(p)
        elif os.path.isdir(resolved):
            if resolved not in good:
                good.append(resolved)
        else:
            bad.append(raw)
    return good, bad


def set_source(roots, label=None) -> None:
    """Point the app at *roots*, with *label* as the human-facing name."""
    STATE["roots"] = roots
    if label:
        STATE["label"] = label
    elif len(roots) == 1:
        STATE["label"] = roots[0]
    else:
        STATE["label"] = f"{roots[0]} +{len(roots) - 1}" if roots else ""


def open_workspace(ws, refresh=False):
    """Make *ws* the one the app reads; requests read its jobs from the parse cache."""
    STATE["workspace"] = ws
    set_source(ws.roots, ws.label)
    if refresh:
        workspace.clear_cache(ws)
    STATE["job_roots"] = workspace.walked(ws)
    workspace.touch(ws)


def close_workspace(save=True):
    ws = STATE["workspace"]
    if ws is not None and save:
        workspace.close(ws)
    STATE.update({"workspace": None, "roots": [], "label": "", "job_roots": []})


def adopt_roots(roots, label="", new=False, into="", added=None):
    """Roots the user just pointed at: into the open workspace, or a new one.

    Without a label, roots that already have a workspace reopen it — so a
    restart with the same argv lands in the same place, cache and all.
    ``into``: the workspace to add them to while it exists, left closed
    unless it is open already; once it is gone, never the open one.
    ``added``: a list given (workspace, the roots it took) as its record is
    saved, before it is opened.
    """
    ws = STATE["workspace"]
    if into and not (ws and ws.name == into):
        ws = workspace.load(WS_HOME, into)
    if ws and not new:
        took = workspace.add_roots(ws, roots)
        if added is not None and took:
            added.append((ws, took))
        if STATE["workspace"] is ws:
            open_workspace(ws)
        return ws
    ws = None if label else workspace.find_by_roots(WS_HOME, roots, besides=execution.runs_root())
    if ws is None:
        ws = workspace.create(WS_HOME, roots, label)
        if added is not None:
            added.append((ws, list(roots)))
    if new or not into or STATE["workspace"] is None:   # a gone ``into`` leaves the open workspace open
        open_workspace(ws)
    return ws


def adopt_runs(runs, into="", *, persist=True, added=None):
    """Runs just started: their jobs into a workspace as ``adopt_roots`` puts
    them - ``into``, made under that name when there is none, the open one
    left as it is. With ``persist=False``, the runs have not started: their
    records, which name the workspace, are left to the launch to save.
    ``added``: as ``adopt_roots``."""
    roots = [ex.jobs for ex in runs]
    if into:
        os.makedirs(WS_HOME, exist_ok=True)
        with identity.held():
            if workspace.load(WS_HOME, into, strict=True) is None:
                workspace.create(WS_HOME, [], into, opened=False, exact=True)
            ws = adopt_roots(roots, into=into, added=added)
    else:
        ws = adopt_roots(roots, added=added)
    for ex in runs:
        if persist:
            ex.file_under(ws.name)
        else:
            ex.file_under(ws.name, persist=False)


def _load_jobs():
    ws = STATE["workspace"]
    if ws is None:
        return []
    return workspace.load_jobs(ws, STATE["job_roots"], run_ends())


def request_memo(name: str) -> dict:
    """A dict kept for the rest of this request under *name*; a new one outside a request."""
    return g.setdefault(f"_memo_{name}", {}) if has_request_context() else {}


def _writers() -> dict:
    """``execution.writers``, once per request: a page asks it of every job it lists."""
    memo = request_memo("writers")
    if "writers" not in memo:
        memo["writers"] = execution.writers()
    return memo["writers"]


def run_for(job_id, job=None, roots=None):
    """``execution.writing`` over this request's ``_writers``; ``job``: the one read from disk, when there is one."""
    return execution.writing(_writers().get(job_id, ()), job_id, job and job.dir, roots)


def run_on_page(job_id, job, here=False):
    """``run_for`` for a page of one job. Of a job on disk: the run that
    writes its folder; none when two do, which one it is cannot be told. Of a
    job not on disk, with a workspace asked for by name, or the open one when
    ``here``: a run that writes it under that workspace's roots. No workspace
    open: by name."""
    ws = _record_workspace() if here or request.args.get("workspace") else None
    if job is not None:
        runs = [e for e in _writers().get(job_id, ()) if execution.writing([e], job_id, job.dir)]
        return runs[0] if len(runs) == 1 else None
    if ws is None:
        return run_for(job_id)
    return run_for(job_id, roots={os.path.realpath(r) for r in workspace.walked(ws)})


def ended_for(job_id, job=None):
    """``(state, finished_at)`` once ``run_for``'s run ended this job
    (``Execution.job_state``), else None. A Harbor killed by a Stop leaves its
    feed without ``job.end`` and its result record with trials "running":
    this is the fact that says the job does not go on."""
    ex = run_for(job_id, job)
    return ex.job_state(job_id) if ex is not None else None


def run_ends():
    """``execution.run_ends`` over this request's ``_writers``."""
    return execution.run_ends(_writers())


def _jobs_for_workspace(name=None):
    """Read an indexed workspace without making it active or converting sources.
    Once per request and workspace: a page that asks for the jobs several
    times walks them once."""
    memo = request_memo("jobs")
    key = name if name and not (STATE["workspace"] and name == STATE["workspace"].name) else ""
    if key in memo:
        return memo[key]
    if not key:
        jobs = _load_jobs()
    else:
        ws = workspace.load(WS_HOME, name)
        if ws is None:
            abort(404)
        jobs = workspace.load_jobs(ws, workspace.walked(ws), run_ends())
    memo[key] = jobs
    return jobs


def _record_workspace(name=None):
    """The workspace that holds the record on screen: `name` ("" the open
    one), else this request's `?workspace=`, else the open one."""
    if name is None:
        name = request.args.get("workspace") if has_request_context() else None
    if not name:
        return STATE["workspace"]
    ws = workspace.load(WS_HOME, name)
    if ws is None:
        abort(404)
    return ws


def _jobs_for_request():
    return _jobs_for_workspace(request.args.get("workspace"))


@app.url_defaults
def _preserve_record_workspace(endpoint, values):
    """Carry evidence provenance through links, forms, and lazy detail requests:
    every route of a job's record takes its `job_id`."""
    if has_request_context() and "job_id" in values and "workspace" not in values:
        name = request.args.get("workspace")
        if name:
            values["workspace"] = name


def _find_job(jobs, job_id):
    return next((j for j in jobs if j.job_id == job_id), None)


def held_elsewhere(job_id):
    """A pasted link to a job's page without its workspace: this page in the workspace that
    holds the job (``workspace.holding_job``), as a redirect. None when the workspace this
    request reads holds it, or none does."""
    held = workspace.holding_job(WS_HOME, job_id)
    here = _record_workspace()
    if not held or here is not None and any(ws.name == here.name for ws in held):
        return None
    args = [(k, v) for k, v in request.args.items(multi=True) if k != "workspace"] + [("workspace", held[0].name)]
    return redirect(url_for(request.endpoint, **request.view_args, workspace=None) + "?" + urlencode(args))


def _one_folder(job_id):
    """The jobs ``split_agents`` makes of the open workspace's one folder that
    can hold ``job_id`` (of that name, or of the name before its ``~``), read
    alone, once a request. None on any doubt: another workspace asked for, the
    whole workspace read already, no such folder, or several."""
    ws = STATE["workspace"]
    if ws is None or request.args.get("workspace", "") not in ("", ws.name) or "" in request_memo("jobs"):
        return None
    memo = request_memo("one_folder")
    if job_id not in memo:
        names = {job_id, job_id.rsplit("~", 1)[0]}
        dirs = [d for d in parse.find_job_dirs(STATE["job_roots"]) if os.path.basename(d) in names]
        memo[job_id] = parse.split_agents([workspace.load_job(ws, dirs[0], runs=run_ends())[0]]) if len(dirs) == 1 else None
    return memo[job_id]


def _job_for_request(job_id):
    """``_find_job(_jobs_for_request(), job_id)``, reading only the job's own
    folder when the open workspace has exactly one of that name (a view of one
    of a job's agents is ``<folder>~<agent>``, ``_one_folder``). The whole
    workspace on any doubt."""
    one = _one_folder(job_id)
    job = _find_job(one, job_id) if one else None
    return job if job is not None else _find_job(_jobs_for_request(), job_id)


@app.template_global()
def view_query(filt, chart_filt):
    """Every argument a trial view is defined by, as one set of `url_for` kwargs.

    The two filters answer different questions — `trace.Filter` prunes spans out
    of the whole view, `charts.ChartFilter` only says which kinds one chart
    draws — but a link has to carry both, or clicking either control silently
    discards the other. Each still owns the naming of its own query keys.
    """
    return {**filt.query, **chart_filt.query}


@app.template_global()
def task_labels_for(job):
    """Compact labels for this run only; IDs and ambiguous names stay intact."""
    dataset = os.path.basename((job.dataset or "").rstrip("/")).split("@", 1)[0]
    prefix = f"{dataset}__" if dataset and dataset != "mixed" else ""
    labels, originals = {}, {}
    for trial in job.trials:
        full = trial.task_base
        short = full[len(prefix):] if prefix and full.startswith(prefix) else full
        short = short or full
        labels[trial.trial_name] = short
        originals.setdefault(short, set()).add(full)
    return {trial.trial_name: (trial.task_base if len(originals[labels[trial.trial_name]]) > 1
                               else labels[trial.trial_name])
            for trial in job.trials}


_CATALOG_CACHE: dict = {"signature": None, "cat": None}


def _catalog_cached():
    # read again when any of its files changes, or a benchmark folder comes or goes
    signature = catalog.signature()
    if all(mtime is None for _, mtime in signature):
        return None
    if _CATALOG_CACHE["signature"] != signature:
        _CATALOG_CACHE.update(signature=signature, cat=catalog.load())
    return _CATALOG_CACHE["cat"]


def _csrf_token() -> str:
    token = session.get("csrf")
    if not token:
        token = secrets.token_urlsafe(32)
        session["csrf"] = token
    return token


def _origin_of(url: str) -> str:
    """scheme://host[:port] of an Origin or Referer, compared whole: a prefix
    test would let http://127.0.0.1:50570 pass for :5057."""
    parts = urlsplit(url)
    return f"{parts.scheme}://{parts.netloc}".lower()


# Every page's forms send it: the workspace menu in base.html posts from anywhere.
app.jinja_env.globals["csrf_token"] = lambda: _csrf_token()


def _interface_id() -> str:
    """A digest of the templates, static files and web routes a page is made of
    and reads. A page rendered under another digest runs code this process no
    longer serves."""
    digest = hashlib.sha256()
    for root in (os.path.join(app.root_path, app.template_folder), app.static_folder, os.path.join(app.root_path, "web")):
        for folder, subfolders, names in os.walk(root):
            subfolders[:] = sorted(d for d in subfolders if d != "__pycache__")   # written at import, not code
            for name in sorted(names):
                path = os.path.join(folder, name)
                digest.update(os.path.relpath(path, root).encode() + b"\0")
                with open(path, "rb") as f:
                    digest.update(f.read())
    return digest.hexdigest()[:16]


INTERFACE = _interface_id()
app.jinja_env.globals["interface_id"] = lambda: INTERFACE


@app.after_request
def _send_interface(response):
    response.headers["X-Nullius-Interface"] = INTERFACE
    return response


# Text a page or a fragment fetch sends, gzipped when the browser takes it: a trial
# page is ~400 KB of markup and ~40 KB compressed, which is most of a filter click
# over a network. Files and streams pass through as they are.
_COMPRESSED = {"text/html", "text/css", "text/plain", "text/csv", "text/javascript",
               "application/javascript", "application/json", "image/svg+xml"}


@app.after_request
def _compress(response):
    if (response.direct_passthrough or response.is_streamed or response.status_code != 200
            or response.mimetype not in _COMPRESSED or "Content-Encoding" in response.headers
            or "gzip" not in request.headers.get("Accept-Encoding", "")):
        return response
    body = response.get_data()
    if len(body) < 1024:
        return response
    response.set_data(gzip.compress(body, compresslevel=5))
    response.headers["Content-Encoding"] = "gzip"
    response.vary.add("Accept-Encoding")
    return response


class StaleFormToken(Forbidden):
    """A token the session does not hold, as from a page loaded before a restart.
    Its header tells the page to ask for a reload instead of showing the error."""
    description = "Stale form token; reload the page and try again."

    def get_headers(self, environ=None, scope=None):
        return [*super().get_headers(environ, scope), ("X-Nullius-Reason", "stale-form-token")]


def _local_client() -> bool:
    """Only a browser on this machine may write settings or start a run: the request comes
    from a loopback address and nothing says it was forwarded."""
    forwarded = any(h in request.headers for h in ("X-Forwarded-For", "X-Real-Ip", "Forwarded"))
    return request.remote_addr in ("127.0.0.1", "::1") and not forwarded


def _require_csrf():
    """The one guard every mutation of the environments takes: the session's
    token, sent back by the form, and a same-origin request."""
    sent = request.form.get("csrf") or request.headers.get("X-CSRF-Token")
    if not sent:
        abort(403, description="Missing form token; reload the page and try again.")
    if not secrets.compare_digest(sent, session.get("csrf", "")):
        raise StaleFormToken()
    origin = request.headers.get("Origin") or request.headers.get("Referer")
    if origin and _origin_of(origin) != request.host_url.rstrip("/").lower():
        abort(403, description="Cross-origin requests cannot change environments.")
