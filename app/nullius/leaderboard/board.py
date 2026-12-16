"""One workspace's Leaderboard: its rows, each axis over its labelled tasks (``projection``), ranks and the selection.

One input contract, for the page, the command, the API and the MCP tool. ``rows``: the keys of the rows compared
on shared tasks; None is every row with an evaluated task, and an unknown key is refused. ``tasks``: the view asked,
``shared`` or ``every``; a row holds both. The selection: ``hide_axes``, ``hide_versions`` as ``benchmark@version``,
``hide_runs``. A hidden run or version is left out before anything is scored, so another run may count; a hidden axis
leaves Overall. ``unchecked``: ``labels.UNCHECKED``. ``never_run``: ``NEVER_RUN``, whether a catalogue agent with no run
here is a row; hidden by default, as the charts draw only agents with runs.
``about``: each shown axis's definition.
A row is an agent, its version and its model, which its name ends with. The provider, options and where its runs ran
never split it: of its runs of one benchmark version, the most recent counts (``projection.select``).

``suite``: one version of a suite (``runner.suites``). The board is then that suite's: the tasks of its list alone,
whichever run evaluated them; every other rule is the board's own. Each row with a run holds
``suite``: its rates over the suite's every task, the members its runs record as unsupported for it (``unsupported``,
those run by their own procedure among them) and the tasks it did not measure counted as misses, beside its
``adjusted`` rates over the tasks it fits (``projection``). Its Suite Resolved ranks the rows in either view (``rank``) and
orders them; the axes and Overall compare as anywhere, unranked.
Benchmark-owned setup rows show their evaluated tasks but have no Suite line or suite rank: they do not record
which other members their procedure supports.

A row is ranked in the shared view alone, by its family's Overall Resolved: asked for ``every``, no row has a rank.
``ranked``: how many rows have a rank, by family. ``field``: each shown axis's average and best over the rows the view
scores (``_field``), and each row's ``against`` it.
Runs set aside are said once per benchmark
version.
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import replace
from math import isfinite
from nullius.standard.contract import definitions
from nullius.standard.runner import suites

from . import labels as labelling, projection, weighting, weights

TASKS = ("shared", "every")
NEVER_RUN = ("hide", "show")
MEASURES = ("resolved", "mean_score")


def _tasks(suite, benchmarks) -> dict:
    """The suite version's task list by member id: (benchmark, version, dataset), the member's pin read as the version
    identity its definition in ``benchmarks`` records, and its units."""
    def at(m):
        b = suites.bench_of(benchmarks, m)
        return (m["benchmark"], definitions.version_identity(b) if b else m["version"], m["dataset"])
    return {m["id"]: (at(m), m["units"]) for m in suite["members"]}


def _of(job, suite) -> bool:
    """Whether the run records itself a member of this version of the suite (``standard.suite``)."""
    return (job.suite.get("key"), job.suite.get("version")) == (suite["key"], suite["version"])


def _ran(job, tasks) -> list:
    """The members whose benchmark, version and dataset are the run's."""
    at = (job.identity.get("benchmark"), job.identity.get("benchmark_version"), job.dataset)
    return [m for m, (where, _) in tasks.items() if where == at]


def scoped(jobs, suite, benchmarks=()) -> list:
    """The runs of a member's benchmark, version and dataset, each with its trials on the version's task list alone,
    whether or not a suite run made them: another task of it counts for nothing here."""
    tasks, out = _tasks(suite, benchmarks), []
    for j in jobs:
        units = {u for m in _ran(j, tasks) for u in tasks[m][1]}
        if units:
            out.append(replace(j, trials=[t for t in j.trials if t.unit in units]))
    return out


def unsupported(suite, benchmarks, rows) -> dict:
    """By row, the tasks (benchmark, version, dataset, unit) of the members its runs of this suite record as
    unsupported for its participant (``Job.suite``); a member one of its runs has (``_ran``) is not, whatever a
    record says."""
    tasks = _tasks(suite, benchmarks)
    out = {}
    for key, runs in rows.items():
        ran = {m for j in runs for m in _ran(j, tasks)}
        said = [x["member"] for j in runs if _of(j, suite) and isinstance(j.suite.get("unsupported"), list) for x in j.suite["unsupported"]
                if isinstance(x, dict) and isinstance(x.get("member"), str)]
        ids = {(*tasks[x][0], u) for x in dict.fromkeys(said) if x in tasks and x not in ran for u in tasks[x][1]}
        if ids:
            out[key] = ids
    return out


def _why(suite, benchmarks, runs, bench) -> str:
    """Why the row's suite runs record this unsupported benchmark version, as the record says it."""
    tasks = _tasks(suite, benchmarks)
    return next((x["why"] for j in runs if _of(j, suite) and isinstance(j.suite.get("unsupported"), list) for x in j.suite["unsupported"]
                 if isinstance(x, dict) and isinstance(x.get("why"), str) and x.get("member") in tasks
                 and tasks[x["member"]][0][:2] == (bench["benchmark"], bench["version"])), "")


def row_identity(job):
    """A run's row: its agent, version and model. A procedure is its benchmark's setup, and Model only is its model."""
    identity = job.identity
    model = identity.get("model", job.model_name)
    # a run names its agent as the user chose it: "codex", or "codex@0.160.1" for a version of it
    agent, version = definitions.split(identity.get("agent", job.agent_name))
    setup = identity.get("setup") or {}
    # Older records do not say what answered; they stay outside the board rather than becoming pipelines on upgrade.
    if setup.get("answerer") == "model" and agent in ("original", "model"):
        return {"agent": "setup:model", "version": "", "model": model}
    if setup.get("answerer") in ("agent", "pipeline") and agent in ("original", "model"):
        agent = "setup:" + setup["answerer"] + ":" + identity.get("benchmark", "unknown") + (":" + setup["agent"] if setup.get("agent") else "")
        return {"agent": agent, "version": identity.get("benchmark_version", ""), "model": model}
    return {"agent": agent, "version": version or identity.get("agent_version", job.agent_version), "model": model}


def key_for(identity):
    return hashlib.sha256(json.dumps(identity, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def _metrics(trials):
    """Time and cost per attempt over these trials, each with how many recorded it; steps and calls are read later."""
    out = {name: {"value": None, "count": 0} for name in ("time", "cost", "steps", "calls")}
    for metric, field in (("time", "dur_agent"), ("cost", "cost_usd")):
        values = [v for v in (getattr(t, field) for t in trials) if v is not None and isfinite(v) and v >= 0]
        mean = sum(values) / len(values) if values else None
        out[metric] = {"value": mean if mean is None or isfinite(mean) else None, "count": len(values)}
    return out


def _pass3(estimate, name):
    """pass^3 as a row or an axis shows it, ``[{name, value, n}]``: over all the tasks when they recorded three attempts
    (``name`` ""), else each benchmark version that did, apart; none is too few attempts."""
    reads = lambda e: bool(e) and 3 in e["hat"]
    if reads(estimate["all"]):
        return [{"name": "", "value": estimate["all"]["hat"][3], "n": estimate["all"]["units"]}]
    return [{"name": name(b["benchmark"], b["version"]), "value": b["pass_k"]["hat"][3], "n": b["pass_k"]["units"]}
            for b in estimate["benchmarks"] if reads(b["pass_k"])]


def _field(rows, tasks, shown_by) -> dict:
    """Each shown axis's average and best over the rows the view scores, in either measure; a search or a filter
    leaves them. Each row's ``against``: by family and measure, its best and weakest axis against that average, the
    first of a tie for the best and the last for the weakest, in the family's order; None without a score."""
    measured = lambda r, axis, m: ((r[tasks] or {}).get("axes", {}).get(axis) or {}).get(m)
    field = {}
    for axis in (a for names in shown_by.values() for a in names):
        values = {m: [v for v in (measured(r, axis, m) for r in rows) if v is not None] for m in MEASURES}
        field[axis] = {m: {"average": sum(v) / len(v) if v else None, "best": max(v, default=None)} for m, v in values.items()}
    for r in rows:
        r["against"] = {}
        for family, names in shown_by.items():
            r["against"][family] = {}
            for m in MEASURES:
                d = sorted(({"axis": a, "difference": measured(r, a, m) - field[a][m]["average"]} for a in names if measured(r, a, m) is not None),
                           key=lambda x: -x["difference"])
                r["against"][family][m] = {"best": d[0] if d else None, "weakest": d[-1] if d else None}
    return field


def _rows(jobs, agents, suite=None, never_run="hide"):
    """The agents ranked, and each row's runs and identity by its key: a catalogue agent never run is a row too when
    ``never_run`` is ``show``. ``suite``: its board's rows (the module's docstring)."""
    agents = [a for a in agents if not a.get("example") and a["key"] not in ("nop", "oracle")]
    agents_by = {a["key"]: a for a in agents}
    # a name a version had before (its ``was``) is that version: one row
    renamed = {(a["key"], w): a.get("_version", "") for a in agents for w in a.get("was") or []}
    grouped, identities = {}, {}
    for job in jobs:
        identity = row_identity(job)
        identity["version"] = renamed.get((identity["agent"], identity["version"]), identity["version"])
        if not projection.eligible(job) or (identity["agent"] not in agents_by and not identity["agent"].startswith("setup:")):
            continue
        key = key_for(identity)
        grouped.setdefault(key, []).append(job)
        identities[key] = identity
    measured_agents = {identity["agent"] for identity in identities.values()}
    for agent in agents if never_run == "show" else ():
        if agent.get("_version", "") != agent.get("_default", agent.get("_version", "")):
            continue
        if agent["key"] in measured_agents:
            continue
        identity = {"agent": agent["key"], "version": agent.get("_version", ""), "catalogue_only": True}
        key = key_for(identity)
        grouped[key], identities[key] = [], identity
    return agents, grouped, identities


def _refuse(grouped, *, rows, tasks, hide_axes, unchecked, function, never_run):
    if never_run not in NEVER_RUN:
        raise ValueError(f"never run: {' or '.join(NEVER_RUN)}")
    if function not in weighting.FUNCTIONS:
        raise ValueError(f"function: {' or '.join(weighting.FUNCTIONS)}")
    if tasks not in TASKS:
        raise ValueError(f"tasks: {' or '.join(TASKS)}")
    unknown = [a for a in hide_axes if a not in labelling.AXES]
    if unknown:
        raise ValueError(f"unknown axis {unknown[0]}")
    if unchecked not in labelling.UNCHECKED:
        raise ValueError(f"unchecked labels: {' or '.join(labelling.UNCHECKED)}")
    unknown = [k for k in rows or () if k not in grouped]
    if unknown:
        raise ValueError(f"unknown row {unknown[0]}")


def check(jobs, agents, *, rows=None, tasks="shared", hide_axes=(), unchecked="omit", function="counts", never_run="hide", suite=None, benchmarks=(), **_):
    """What ``build`` refuses, scoring nothing: an unknown function, view, axis, mode or row."""
    _refuse(_rows(scoped(jobs, suite, benchmarks) if suite else jobs, agents, suite, never_run)[1] if rows else {}, rows=rows, tasks=tasks,
            hide_axes=hide_axes, unchecked=unchecked, function=function, never_run=never_run)


def build(jobs, agents, benchmarks, labels, *, rows=None, tasks="shared", hide_axes=(), hide_versions=(),
          hide_runs=(), unchecked="omit", never_run="hide", listings=None, workspace_open=True, metric_sources=None, function="counts", saved=None, vector=None,
          suite=None):
    """Pure board projection. Inputs belong to a single workspace and profile. ``function``: the scoring function
    (``weighting.FUNCTIONS``), over ``saved``, the matrix, or ``vector``:
    Overall, and so the ranks, follow it."""
    jobs = scoped(jobs, suite, benchmarks) if suite else jobs
    agents, grouped, identities = _rows(jobs, agents, suite, never_run)
    _refuse(grouped, rows=rows, tasks=tasks, hide_axes=hide_axes, unchecked=unchecked, function=function, never_run=never_run)
    shown = [a for a in labelling.AXES if a not in hide_axes]
    agents_by = {a["key"]: a for a in agents}
    at = lambda j: (j.identity.get("benchmark") or "", j.identity.get("benchmark_version") or "")
    kept = lambda j: j.job_id not in hide_runs and "@".join(at(j)) not in hide_versions
    trials = {}
    shown_runs = {key: [j for j in runs if kept(j)] for key, runs in grouped.items()}
    # the Suite line is over the suite's every task, whatever is hidden: a hidden run's tasks read unmeasured
    every = [(*at, u) for at, units in _tasks(suite, benchmarks).values() for u in units] if suite else None
    got = projection.project(shown_runs, benchmarks, labels, suite=every,
                             unsupported=unsupported(suite, benchmarks, shown_runs) if suite else None,
                             cohort=rows, axes=shown, unchecked=unchecked, listings=listings, trials=trials,
                             weights=(saved or {}) if function == "matrix" else None,
                             vector=(vector or {}) if function == "vector" else None)
    names = {(b["key"], definitions.version_identity(b)): (b["label"], definitions.version_label(b)) for b in benchmarks}
    titles = {b["key"]: b["label"] for b in benchmarks}

    def name(benchmark, version):
        # a reader names a version by its release or short commit, never the whole pin; a gone pin by its benchmark's name
        label, said = names.get((benchmark, version), (titles.get(benchmark, benchmark), ""))
        return " ".join(filter(None, (label, said or version[:7])))

    # the matrix: a cell only where the view's tasks give the benchmark the axis; the vector: a weight per shown axis
    saved, vector, held, labels_of = saved or {}, vector or {}, got["held"][tasks], {b["key"]: b["label"] for b in benchmarks}
    cells = sorted(({"key": b, "name": labels_of.get(b, b), "cells": {a: {"weight": saved.get(b, {}).get(a, 1)} for a in shown if b in held[a]}}
                    for b in {b for own in held.values() for b in own}), key=lambda b: (b["name"], b["key"]))
    shown_by = {family: [a for a in names if a in shown] for family, names in labelling.FAMILIES.items()}
    matrix = {"name": weighting.FUNCTIONS[function], "note": weighting.NOTES[function],
              "axes": shown, "benchmarks": cells, "vector": {a: vector.get(a, 1) for a in shown},
              # weights that sum to 0 have no share to give: the matrix's axis, the vector's Overall, is not
              # scored, and Normalize leaves it
              "zero": [a for a in shown if held[a] and not any(b["cells"][a]["weight"] for b in cells if a in b["cells"])] if function == "matrix"
                      else [f"{family.capitalize()} overall" for family, names in shown_by.items() if any(held[a] for a in names) and not any(vector.get(a, 1) for a in names if held[a])] if function == "vector" else [],
              "unused": [{"benchmark": b, "name": labels_of.get(b, b), "axis": a, "weight": own[a]}
                         for b, own in sorted(saved.items()) for a in shown if a in own and b not in held[a]]}
    out, aside = [], {}
    for key, runs in grouped.items():
        identity, projected = identities[key], got["rows"][key]
        agent = agents_by.get(identity["agent"]) or {"label": runs[0].agent_label}
        matching = next((a for a in agents if a["key"] == identity["agent"] and a.get("_version", "") == identity["version"]), None)
        title = agent["label"]
        version_label = definitions.version_label(matching) if matching else identity["version"]
        if identity["agent"].startswith("setup:") and identity["agent"] != "setup:model":
            benchmark = runs[0].identity.get("benchmark", "unknown")
            title = f"{titles.get(benchmark, benchmark)} · {title}"
            version_label = names.get((benchmark, identity["version"]), ("", ""))[1] or identity["version"][:7]
        title = " · ".join(filter(None, (title, identity.get("model"))))
        row = {"key": key, "agent": identity["agent"], "name": title, "company": agent.get("company", ""),
               "version": identity["version"], "version_label": version_label,
               "identity": identity, "has_runs": bool(runs), "runs": projected["runs"], "evaluated": projected["evaluated"], "rank": {},
               # a run set aside is said once for its benchmark version, below
               "warnings": [w for w in projected["warnings"] if ": set aside, " not in w],
               "coverage": projected["coverage"], "shared": projected["shared"], "every": projected["every"],
               # A procedure has no suite-wide support record; only its evaluated tasks are scored.
               # A catalogue agent never run has no Suite line either.
               "suite": dict(projected["suite"], benchmarks=[dict(b, name=name(b["benchmark"], b["version"]), why=_why(suite, benchmarks, runs, b))
                                                             for b in projected["suite"]["benchmarks"]])
                        if projected["suite"] and runs and not identity["agent"].startswith("setup:") else None}
        if suite and identity["agent"].startswith("setup:"):
            row["warnings"].append("This setup is shown on its evaluated tasks and is not ranked over the suite.")
        for view in TASKS:
            if row[view]:
                row[view]["metrics"] = {family: _metrics(ts) for family, ts in trials[key][view].items()}
                row[view]["pass3"] = _pass3(row[view]["pass_k"], name)
                row[view]["evidence"]["pass3"] = {a: _pass3(e, name) for a, e in row[view]["evidence"]["pass_k"].items()}
        if metric_sources is not None:
            metric_sources[key] = {view: {family: tuple(dict.fromkeys(t.trajectory_path for t in ts)) for family, ts in families.items()}
                                   for view, families in trials[key].items() if row[view]}
        for j in runs:
            if kept(j) and all(at(j)) and j.job_id not in projected["runs"]:
                aside.setdefault(at(j), []).append(j.job_id)
        out.append(row)
    for family in labelling.FAMILIES:
        # the every-task view is never ranked: its rows come evaluated first, then by name
        ranks = weights.competition([r for r in out if r["shared"]], lambda r: r["shared"]["overall"][family]["resolved"]) if tasks == "shared" else {}
        for row in out:
            row["rank"][family] = ranks.get(row["key"])
    # a suite's board has one rank, the Suite line's: every row over one denominator, so ranked in either view
    if suite:
        ranks = weights.competition([r for r in out if r["suite"]], lambda r: r["suite"]["resolved"])
        for row in out:
            row["rank"] = dict.fromkeys(labelling.FAMILIES, ranks.get(row["key"]))
    field = _field(out, tasks, shown_by)
    out.sort(key=lambda r: (r["rank"]["capabilities"] is None, r["rank"]["capabilities"] or 0, not r["evaluated"], r["name"], r["key"]))
    compared = next((r["shared"] for r in out if r["shared"]), None)
    recorded = sorted({(at(j), j.job_id, key, j.dataset, j.identity.get("model", j.model_name) or "") for key, runs in grouped.items() for j in runs if all(at(j))})
    counted = {id for r in out for id in r["runs"]}
    ref = f"{suite['key']}@{suite['version']}" if suite else ""
    return {"rows": out, "tasks": tasks, "suite": ref, "never_run": never_run, "unchecked": got["unchecked"], "cohort": got["cohort"],
            "axes": shown, "hidden": [a for a in labelling.AXES if a not in shown], "function": function, "weights": matrix,
            "about": {a: {"definition": labelling.DEFINITIONS[a]} for a in shown},
            **shown_by, "field": field, "ranked": {family: sum(r["rank"][family] is not None for r in out) for family in labelling.FAMILIES},
            "n": got["n"], "n_overall": {family: compared["overall"][family]["n"] if compared else 0 for family in labelling.FAMILIES},
            "warnings": got["warnings"] + [f"{name(*version)}: {len(ids)} {'run' if len(ids) == 1 else 'runs'} set aside. Hide a run to count another."
                                           for version, ids in sorted(aside.items())],
            "set_aside": [{"benchmark": b, "version": v, "runs": sorted(ids)} for (b, v), ids in sorted(aside.items())],
            "versions": [{"id": "@".join(version), "name": name(*version), "hidden": "@".join(version) in hide_versions}
                         for version in sorted({version for version, *_ in recorded})],
            "runs": [{"id": id, "row": key, "benchmark": name(*version), "version": "@".join(version), "dataset": dataset, "model": model,
                      "hidden": id in hide_runs, "counts": id in counted} for version, id, key, dataset, model in recorded],
            "selected": out[0]["key"] if out else None,
            "empty": "No workspace open" if not workspace_open else f"No scored runs{' of ' + ref if ref else ''} in this workspace" if not any(r["has_runs"] for r in out)
                     else "" if any(r["every"]["overall"][family]["n"] for r in out for family in labelling.FAMILIES) else "No labelled task in the runs shown"}
