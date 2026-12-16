"""Catalogue and profile inputs shared by the Leaderboard page, command and API."""
from __future__ import annotations

import hashlib
import json
import os
from collections import Counter
from dataclasses import replace
from pathlib import Path
from urllib.parse import quote

from nullius import paths
from nullius.standard.contract import definitions
from nullius.standard.runner import suites, units
from . import board, labels as labelling, metrics, weighting

# a query string's names for ``board.build``'s lists, each repeated
QUERY = {"row": "rows", "hide_axis": "hide_axes", "hide_version": "hide_versions", "hide_run": "hide_runs"}
NOTICE = "Saved Scoring weights are no longer used. scoring.json is kept where it is."


def catalogue():
    return definitions.load("agent", every=True)[0], definitions.load("benchmark", every=True)[0]


NO_SUITE = "none"      # ``suite=none``: the whole board, not the suite chosen by default


def selection(args) -> dict:
    """``board.build``'s inputs from a query string, the page's and the API's: ``?suite=KEY@VERSION&row=KEY&tasks=every&hide_axis=A&
    hide_version=BENCHMARK@VERSION&hide_run=ID&unchecked=include&never_run=show``. No ``row`` is every row; an empty
    ``row=`` alone is none."""
    chosen = {name: [v for v in dict.fromkeys(args.getlist(key)) if v] for key, name in QUERY.items()}
    return dict(chosen, suite=args.get("suite") or None, rows=chosen["rows"] if "row" in args else None, tasks=args.get("tasks") or "shared",
                unchecked=args.get("unchecked") or None, never_run=args.get("never_run") or "hide")


def unchecked_default() -> str:
    """Whether labels not checked at a run's version count when nothing says: the setting, else omit."""
    value = os.environ.get("LEADERBOARD_UNCHECKED_LABELS", "")
    return value if value in labelling.UNCHECKED else labelling.UNCHECKED[0]


def qualified(jobs):
    """The jobs of several roots, those that share a name told apart by the folder that holds each."""
    names = Counter(j.job_id for j in jobs)
    def under(job, name):
        return os.path.join(os.path.dirname(os.path.abspath(job.dir)), name) if names[name] > 1 else name
    return [replace(j, job_id=under(j, j.job_id), merged_from=[under(j, s) for s in j.merged_from]) for j in jobs]


def listings(benchmarks, jobs) -> dict:
    """The task ids of each whole dataset of the versions these runs record, from the listings already made
    (``units.cache_path``). Nothing is listed here: a dataset never listed has no entry."""
    seen = {(j.identity.get("benchmark"), j.identity.get("benchmark_version")) for j in jobs}
    out = {}
    for b in benchmarks:
        version = (b["key"], definitions.version_identity(b))
        for d in b.get("datasets") or [] if version in seen else []:
            if d.get("subset_of"):
                continue
            try:
                with open(units.cache_path(b, d, units.option_values(b, d["id"])), encoding="utf-8") as f:
                    out[(*version, d["id"])] = [t["id"] for t in json.load(f)["tasks"]]
            except (OSError, ValueError, KeyError, TypeError, units.Refused):
                pass
    return out


def weigh(read, *steps, **one) -> None:
    """Changes of the saved weights, the page's and the command's: each of ``steps`` in order, else ``one``, as
    ``weighting.change`` takes them; Normalize is over the axes and benchmarks of the board ``read()`` gives.
    ``read(check=True)`` refuses a selection it does not know before anything is saved, building no board."""
    steps = [s for s in steps or (one,) if s.get("function") is not None or any(s.get(k) for k in ("cells", "axes", "reset", "normalize"))]
    if steps:
        # a check alone answers None: nothing is normalized then
        matrix = read()["weights"] if any(s.get("normalize") for s in steps) else read(check=True)
        weighting.change(*(dict(s, normalize=matrix if s.get("normalize") else None) for s in steps))


def document(jobs, *, workspace="", workspace_open=False, deferred=False, context=None, check=False, unchecked=None, suite=None, **chosen):
    """The Leaderboard's document under ``board.build``'s input contract; ``unchecked`` None is the setting's.
    ``suite``: ``KEY@VERSION``, or ``KEY`` for its default version; one the catalogue does not have is refused.
    None: the suite version the workspace's runs ran last, if they record one the catalogue has; ``none``: no suite.
    ``suites``: those the workspace's runs record and the catalogue still has, to choose from, each ``{id, name}``;
    a damaged entry is left out, and said when asked for.
    ``deferred``: with the counts read late, only when the document's context is ``context``, given. ``check``:
    ``board.check`` of the selection alone, None."""
    agents, benchmarks = catalogue()
    loaded, damaged = suites.load()
    known = {f"{s['key']}@{s['version']}": s for s in loaded}
    if suite is None:
        ran = {}
        for j in jobs:
            ref = f"{j.suite.get('key')}@{j.suite.get('version')}" if j.suite else ""
            if ref in known:
                ran[ref] = max(ran.get(ref, 0.0), j.started_at.timestamp() if j.started_at else 0.0)
        suite = max(sorted(ran), key=ran.get) if ran else None
    if suite == NO_SUITE:
        suite = None
    if suite:
        chosen["suite"] = known.get(suite) or next((s for s in loaded if s["ref"] == suite), None)
        if chosen["suite"] is None:
            raise ValueError("; ".join([f"unknown suite {suite}", *(p for p in damaged if p.startswith(f"suite {suite.split('@')[0]}:"))]))
    if check:
        return board.check(jobs, agents, unchecked=unchecked or unchecked_default(), benchmarks=benchmarks, **chosen)
    sources, saved = {}, weighting.load()
    result = board.build(jobs, agents, benchmarks, labelling.load(benchmarks), listings=listings(benchmarks, jobs), workspace_open=workspace_open,
                         metric_sources=sources, unchecked=unchecked or unchecked_default(), function=saved["function"], saved=saved["weights"], vector=saved["vector"], **chosen)
    recorded = {f"{j.suite.get('key')}@{j.suite.get('version')}" for j in jobs if j.suite} | {result["suite"]} - {""}
    result["suites"] = [{"id": id, "name": f"{known[id]['label']} {known[id]['version']}"} for id in sorted(recorded) if id in known]
    result["warnings"] += [f"{weighting.FILE}: {p}. To reset it: {weighting.RESET}" for p in saved["problems"]]
    # what a late answer is checked against: everything asked and everything read, before the deferred counts
    result["context"] = hashlib.sha256(json.dumps([workspace, result], sort_keys=True, default=str).encode()).hexdigest()
    # v0.3.0 saved its weights here: nothing reads the file, converts it or removes it
    result["notice"] = NOTICE if (Path(paths.config_dir()) / "scoring.json").exists() else ""
    for run in result["runs"]:
        # a run told apart by its folder (qualified) has no page of its own: its name opens the first of that name
        run["url"] = "" if os.path.isabs(run["id"]) else ("/job/" + quote(run["id"], safe="")
                                                          + ("?workspace=" + quote(workspace, safe="") if workspace else ""))
    if deferred and context in (None, result["context"]):
        metrics.CACHE.complete(result, sources)
    return result
