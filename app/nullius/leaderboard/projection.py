"""Each axis scored over the tasks labelled with it. It reads no file.

A task is ``Job.task_id`` with its dataset replaced by the one its list is cut from (``subset_of``), so a cut's
tasks are the whole dataset's, then by its copy's where the labels map it (``labels.Copies``), so one question in two
lists counts once, its own labels and listing aside. Two versions of a benchmark are two sets of tasks: nothing pools across them, and a
cell they both reach keeps its rates per version only.

Per row, the most recent run of each recorded benchmark version and dataset counts, ties by job id; each other
run raises a warning, a merge's sources too. The winners are joined by task, an overlap keeping the most recent
winner's attempts; a trial recording another version than its run is said and left out, of its run's verdict too.
A grade off the 0 to 1 scale, on any trial of its run's version, leaves the run's tasks unmeasured, and in place.

An attempt counts as the adjusted rate counts it (``runs/attempts.py``): infra attempts are left out, and an
attempt nothing passed or failed is a miss once its run has a verdict. The agent's own error is a miss in any run,
as today's board counts it on graded tasks. A task has two numbers, each the mean over
its attempts: **resolved**, 1 only at a pass or a full score, and **mean score**, a pass or fail as 1 or 0 and a
graded attempt at its score. A cell is their mean over its tasks, None with none.

``shared`` reads the tasks every cohort row evaluated; ``every`` a row's own. pass^k is ``attempts.for_tasks``
over the same tasks, those of runs ``attempts.for_job`` reads (``attempts.readable``), each benchmark version
apart as a cell's rates are, a version with no task it reads there left out: beside the cells, per axis under
``evidence``, in no rate.

``suite``, a suite's board alone: the suite's tasks (benchmark, version, dataset, unit), and by row those of the
members its agent does not fit (``unsupported``). Each row then holds ``suite``, over every one of those tasks
whatever its axes or the other rows: both rates with the tasks it did not measure as misses, so every row shares one
denominator, how many it fits (``supported``: every task but the unsupported ones), how many are unsupported, how
many it fits but did not measure (``unmeasured``), and ``adjusted``, both rates over the tasks it fits, an unmeasured
one a miss. A task of the row's own runs wins over a record. The board ranks it (``board``).

Coverage is a row's evaluated tasks of an axis over the tasks the labels give it at the
versions its own runs record, counted from the listings given; ``labelled`` is None, shown "?", when one of them is
missing, lacks a task any row recorded under that list's own id or a listed copy's task, or a run records a dataset
its version does not declare.
"""
from __future__ import annotations

from copy import copy, deepcopy
from dataclasses import dataclass, fields, replace
from datetime import timezone
from operator import attrgetter
from threading import Lock
from typing import Mapping, Sequence

from nullius.runs import attempts, classify
from nullius.standard.contract import definitions
from . import labels as labelling


@dataclass(frozen=True)
class Task:
    id: tuple                                    # (benchmark, version, dataset its list is cut from, unit)
    job_id: str
    trials: tuple                                # its attempts, in order
    resolved: float | None                       # None: nothing measured it
    score: float | None
    axes: frozenset = frozenset()
    repeats: bool = False                        # its run passes or fails tasks, so pass^k reads it


def eligible(job) -> bool:
    return bool(job.finished_at and not job.is_running and not job.is_preparing and not job.is_control)


def _recency(job):
    at = job.finished_at
    return -(at if at.tzinfo else at.replace(tzinfo=timezone.utc)).timestamp(), job.job_id


def select(jobs) -> tuple[list, list]:
    """One row's runs that count, most recent first, and a warning for each one that does not."""
    pools = {}
    for j in jobs:
        if eligible(j) and j.identity.get("benchmark"):
            pools.setdefault((j.identity["benchmark"], j.identity.get("benchmark_version", ""), j.dataset), []).append(j)
    winners, warnings = [], []
    for (benchmark, version, dataset), runs in pools.items():
        if not version:
            warnings += [f"{j.job_id}: benchmark version not recorded" for j in runs]
            continue
        runs.sort(key=_recency)
        winners.append(runs[0])
        warnings += [f"{j.job_id}: set aside, {runs[0].job_id} is the most recent run of {benchmark} {version} {dataset}"
                     for j in runs[1:]]
    return sorted(winners, key=_recency), warnings


def _value(trial, verified):
    """An attempt that ran, as (fully passed, score); None when nothing measured it."""
    if trial.outcome == classify.RESOLVED:
        return 1, 1
    if trial.outcome == classify.AGENT_ERROR:
        return 0, 0
    if trial.outcome == classify.SCORED and trial.score is not None:
        s = trial.score
        if isinstance(s, bool) or not isinstance(s, (int, float)) or not 0 <= s <= 1:    # neither is NaN
            raise ValueError("Unsupported score scale")
        return int(s >= 1), s
    return (0, 0) if verified else None


def _tasks(jobs, task_of, axes_of) -> tuple[dict, list, list]:
    """One row's tasks by id, the runs they come from and its warnings."""
    winners, warnings = select(jobs)
    tasks = {}
    for job in winners:
        version = job.identity["benchmark_version"]
        same = [t for t in job.trials if (t.benchmark_version or version) == version]
        other = len(job.trials) - len(same)
        verified = attempts.has_verdict(same)
        groups = {}
        for t in same:
            tid = job.task_id(t)
            if tid:
                groups.setdefault(task_of(*tid), []).append(t)
        unresolved = sum(job.task_id(t) is None for t in same)
        if unresolved:
            warnings.append(f"{job.job_id}: {unresolved} trials match no task: the task's identity could not be established")
        if other:
            warnings.append(f"{job.job_id}: {other} trials record another benchmark version: not joined")
        try:
            for t in attempts.ran(same):         # one with no task too
                _value(t, verified)
            values = {tid: [v for t in attempts.ran(ts) if (v := _value(t, verified)) is not None] for tid, ts in groups.items()}
        except ValueError as error:              # its tasks stay, unavailable: an older run's never stand in
            warnings.append(f"{job.job_id}: {error}")
            values = None
        repeats = bool(values) and not replace(job, trials=same).scored_only and bool(attempts.readable(groups.values()))
        mean = lambda vs, i: sum(v[i] for v in vs) / len(vs) if vs else None
        own = {tid: Task(tid, job.job_id, tuple(attempts.ordered(ts)), mean((values or {}).get(tid), 0),
                         mean((values or {}).get(tid), 1), axes_of(tid), repeats) for tid, ts in groups.items()}
        if values is not None and (own or not job.trials) and not any(t.resolved is not None for t in own.values()):
            warnings.append(f"{job.job_id}: no verdict")
        for tid, task in own.items():
            tasks.setdefault(tid, task)
    return tasks, winners, warnings


def _rates(tasks):
    """Both rates over the tasks, each counted once."""
    n = len(tasks)
    return {"n": n, "resolved": sum(t.resolved for t in tasks) / n if n else None,
            "mean_score": sum(t.score for t in tasks) / n if n else None}


def _pass_k(tasks):
    """pass^k over the tasks (``all``), and each benchmark version apart: ``all`` is None where two versions of one
    benchmark contribute, as a cell's rates are. A version contributes the tasks ``attempts.readable`` reads here."""
    by = {}
    for t in tasks:
        if t.repeats:
            by.setdefault(t.id[:2], []).append(t.trials)
    by = {at: ts for at, ts in by.items() if attempts.readable(ts)}
    apart = len({b for b, _ in by}) < len(by)
    return {"all": None if apart else attempts.for_tasks([ts for group in by.values() for ts in group]),
            "benchmarks": [dict(benchmark=b, version=v, pass_k=attempts.for_tasks(ts)) for (b, v), ts in by.items()]}


def _cell(tasks, saved=None):
    """One cell over evaluated tasks: both rates, and each benchmark version apart, with the runs its tasks come
    from. Two versions of one benchmark are two data points: the cell then has no rate of its own. ``saved``, a
    weight per benchmark, weights the cell's own rates alone: each benchmark's rate counts by its weight over
    their total, 1 with none saved; None counts each task once.
    A benchmark weighted 0 counts for nothing, its versions neither; all at 0, the cell has no rate."""
    by = {}
    for t in tasks:
        by.setdefault(t.id[:2], []).append(t)
    parts = {at: _rates(ts) for at, ts in by.items()}
    own = _rates(tasks)
    counted = {at: 1 for at in by}
    if saved is not None:
        top = max((saved.get(b, 1) for b, _ in by), default=0)    # largest first: no total overflows
        counted = {at: saved.get(at[0], 1) / top for at in by if saved.get(at[0], 1)} if top else {}
        own.update({rate: _mean([(parts[at][rate], w) for at, w in counted.items()]) for rate in ("resolved", "mean_score")})
    if len({b for b, _ in counted}) < len(counted):
        own.update(resolved=None, mean_score=None)
    return dict(own, benchmarks=[dict(benchmark=b, version=v, runs=sorted({t.job_id for t in ts}), **parts[b, v]) for (b, v), ts in by.items()])


def _mean(pairs):
    """(value, weight) pairs as one value, a pair with no value left out; None when nothing weighs."""
    pairs = [(v, w) for v, w in pairs if v is not None]
    top = max((w for _, w in pairs), default=0)
    total = sum(w / top for _, w in pairs) if top else 0
    return sum(v * (w / top) for v, w in pairs) / total if total else None


def _view(tasks, fixed, shown, weights=None, vector=None):
    """One view's cells under the function, beside its pass^k (``fixed``, as ``_base`` gives it)."""
    evaluated = [t for t in tasks if t.resolved is not None]
    column = lambda a: None if weights is None else {b: own[a] for b, own in weights.items() if a in own}
    axes = {a: _cell([t for t in evaluated if a in t.axes], column(a)) for a in shown}
    overall = {family: _cell([t for t in evaluated if t.axes & (set(names) & set(shown))]) for family, names in labelling.FAMILIES.items()}
    for family, rate in ((f, r) for f in overall for r in ("resolved", "mean_score") if weights is not None or vector is not None):
        # a function with weights: the family's shown axes, each by the vector's weight or once
        overall[family][rate] = _mean([(axes[a][rate], (vector or {}).get(a, 1)) for a in labelling.FAMILIES[family] if a in axes])
    return {"axes": axes, "overall": overall, **deepcopy(fixed)}


# The last ``_base`` alone, and what it was made of: a change of the function or its weights reuses it; another job,
# label, listing, selection or order of the rows makes it again.
_LAST = {}
_LAST_LOCK = Lock()


# what the board reads of a job and of a trial: here, in ``board``, ``attempts`` and ``Job.task_id``
_JOB = attrgetter("job_id", "dir", "dataset", "finished_at", "kind", "n_running_trials", "n_pending_trials", "preparing",
                  "forced_merge", "agent_name", "agent_version", "model_name", "reasoning_effort")
# a score's type too: True equals 1, and only 1 is on the scale
_TRIAL = attrgetter("outcome", "score", "score.__class__", "reward", "benchmark", "benchmark_version", "unit", "trial_name",
                    "started_at", "dir", "dur_agent", "cost_usd")


def _snapshot(job, trials):
    """A job and its ``trials`` by value, as the board reads them: one changed in place, or a trial of it, is another job."""
    return _JOB(job), repr((job.identity, job.launch.get("environment"), job.merged_from)), tuple(map(_TRIAL, trials))


def _private(job, trials):
    """A copy of a job with its ``trials``, as ``_snapshot`` reads it, sharing nothing it reads with the caller."""
    own = copy(job)
    own.identity, own.launch, own.merged_from = deepcopy(job.identity), deepcopy(job.launch), list(job.merged_from)
    own.trials = list(map(copy, trials))
    return own


def project(rows: Mapping[str, Sequence], benchmarks: Sequence[dict], labels: Mapping[str, labelling.Labels], *,
            cohort: Sequence[str] | None = None, axes: Sequence[str] = labelling.AXES, unchecked: str = "omit",
            listings: Mapping[tuple, Sequence[str]] | None = None, trials: dict | None = None,
            weights: Mapping[str, Mapping[str, float]] | None = None,
            vector: Mapping[str, float] | None = None, suite: Sequence[tuple] | None = None,
            unsupported: Mapping[str, Sequence[tuple]] | None = None) -> dict:
    """``rows``: each row's runs by its key. ``benchmarks``: every version, resolved. ``labels``: ``labels.load``'s.
    ``cohort``: the rows compared on shared tasks; None is every row with an evaluated task of a shown axis, and an
    unknown key is refused. ``axes``: those shown; another leaves Overall. ``listings``: the unit ids of
    (benchmark, version, dataset), for coverage. ``trials``, when given, takes each row's attempts that ran of the
    evaluated tasks a shown axis of each family holds, by view: what its time and cost are read from.
    ``weights``: the matrix, a number per benchmark and axis (``weighting``), None for each task counted once. On
    an axis, a row's value in a view is then its benchmarks' rates over that view's tasks, each by its weight over
    their total (``_cell``), so equal weights are equal shares whatever each benchmark's count of tasks. A benchmark
    with no weight counts by 1. Overall is then the mean of its family's shown axes'
    values, each axis once, one with no value left out. ``vector``: a number per axis, None for no vector; an axis's
    value stays the tasks', and Overall is its family's shown axes' values, each by its weight, 1 with none, over
    their total. pass^k and coverage count each task once. ``suite`` and ``unsupported``: the module's docstring.
    ``held``, per view, is the benchmarks that give each axis a task: of the shared ones, of every row's evaluated
    tasks under ``every``."""
    if unchecked not in labelling.UNCHECKED:
        raise ValueError(f"unchecked labels: {' or '.join(labelling.UNCHECKED)}")
    unknown = [k for k in cohort or () if k not in rows]
    if unknown:
        raise ValueError(f"unknown row {unknown[0]}")
    # what a benchmark gives here: its datasets, and the one each is cut from
    defined = {(b["key"], definitions.version_identity(b)): tuple((d["id"], d.get("subset_of")) for d in b.get("datasets") or [])
               for b in benchmarks}
    inputs = (unchecked, tuple(axes), None if cohort is None else tuple(cohort), defined,
              {k: tuple(v) for k, v in (listings or {}).items()}, dict(labels),
              None if suite is None else tuple(sorted(set(suite))), {k: tuple(sorted(set(v))) for k, v in (unsupported or {}).items() if v})
    # each job's trials as the call found them: the key, the copies and the trials handed back all read these
    held = {k: tuple((j, tuple(j.trials)) for j in v) for k, v in rows.items()}
    key = (*inputs, tuple((k, tuple(_snapshot(j, ts) for j, ts in v)) for k, v in held.items()))
    with _LAST_LOCK:
        base = _LAST["base"] if _LAST.get("key") == key else None
    if base is None:
        # read from copies of its own, its key too: what the caller changes later never reaches the reuse
        own = {k: tuple(_private(j, ts) for j, ts in v) for k, v in held.items()}
        key, base = (*inputs, tuple((k, tuple(_snapshot(j, j.trials) for j in v)) for k, v in own.items())), _base(*inputs, own)
        with _LAST_LOCK:
            _LAST.update(key=key, base=base)
    out = {}
    for name, row in base["rows"].items():
        out[name] = {"runs": list(row["runs"]), "warnings": list(row["warnings"]), "evaluated": row["evaluated"],
                     "every": _view(row["tasks"], row["every"], axes, weights, vector),
                     "shared": _view(row["shared_tasks"], row["shared"], axes, weights, vector) if row["shared"] is not None else None,
                     "coverage": deepcopy(row["coverage"]), "suite": deepcopy(row["suite"])}
        if trials is not None:
            # the caller's own trials, never the reuse's: each where it is among this row's runs
            trials[name] = {view: {family: [held[name][j][1][t] for j, t in at] for family, at in families.items()}
                            for view, families in row["trials"].items()}
    return {"unchecked": unchecked, "axes": list(axes), "cohort": list(base["cohort"]), "warnings": list(base["warnings"]), "rows": out,
            "held": deepcopy(base["held"]), "n": dict(base["n"])}


def _base(unchecked, axes, cohort, defined, listings, labels, suite, unsupported, rows) -> dict:
    """What ``project`` gives that no function or weight changes: each row's tasks, its pass^k and coverage, the
    cohort and the warnings."""
    none = labelling.Labels()

    def whole(benchmark, version, dataset):
        return next((cut for d, cut in defined.get((benchmark, version), ()) if d == dataset), None) or dataset

    copied, observed = {}, {}

    def same(benchmark, version, dataset, unit, recorded=True):
        """The task's id: its whole dataset's, then its copy's. The unit is kept as its own list recorded it, which its
        listing is checked against; ``recorded`` False for one no run recorded."""
        dataset = whole(benchmark, version, dataset)
        if recorded:
            observed.setdefault((benchmark, version), {}).setdefault(dataset, set()).add(unit)
        if (benchmark, version, dataset) not in copied:
            copied[benchmark, version, dataset] = labels.get(benchmark, none).same(version, dataset)
        return (benchmark, version, *copied[benchmark, version, dataset].get(unit, (dataset, unit)))

    cache = {}

    def axes_of(tid):
        if tid not in cache:
            cache[tid] = labels.get(tid[0], none).axes(*tid[1:], unchecked)
        return cache[tid]

    per_row = {key: _tasks(jobs, same, axes_of) for key, jobs in rows.items()}
    every = {same(*raw, recorded=False) for raw in suite or ()}

    def summary(tasks, key):
        """The row over the suite's every task (the module's docstring); None outside a suite."""
        if suite is None:
            return None
        got = [tasks[tid] for tid in every if tid in tasks and tasks[tid].resolved is not None]
        no = {same(*raw, recorded=False) for raw in unsupported.get(key, ())} & every - {t.id for t in got}
        over = lambda n: {"n": n, "resolved": sum(t.resolved for t in got) / n if n else None,
                          "mean_score": sum(t.score for t in got) / n if n else None}
        n, fit = len(every), len(every) - len(no)
        return {**over(n), "supported": fit, "unsupported": len(no), "unmeasured": fit - len(got), "adjusted": over(fit),
                "benchmarks": [dict(benchmark=b, version=v) for b, v in sorted({tid[:2] for tid in no})]}
    evaluated = {key: {tid for tid, t in tasks.items() if t.resolved is not None} for key, (tasks, _, _) in per_row.items()}
    # nothing asked: the rows a shown axis can score; one with other tasks only would leave no task shared
    cohort = (list(dict.fromkeys(cohort)) if cohort is not None else
              [k for k in rows if any(per_row[k][0][tid].axes & set(axes) for tid in evaluated[k])])
    shared = set.intersection(*(evaluated[k] for k in cohort)) if cohort else set()
    def holders(tids):
        return {a: sorted({tid[0] for tid in tids if a in axes_of(tid)}) for a in axes}

    held = {"shared": holders(shared), "every": holders(set().union(*evaluated.values()))}
    seen = sorted({(j.identity["benchmark"], j.identity["benchmark_version"]) for _, runs, _ in per_row.values() for j in runs})
    warnings = []
    for benchmark, version in seen:
        own = labels.get(benchmark, none)
        warnings += [f"{benchmark} {labelling.FILE}: {p}" for p in own.problems]
        n = len(own.unchecked(version))
        if n:
            warnings.append(f"{benchmark} {version}: {n} task labels not checked at this version")
        n = own.unchecked_copies(version)
        if n:
            warnings.append(f"{benchmark} {version}: {n} task copies not checked at this version, counted apart")

    recorded = observed
    for _, runs, _ in per_row.values():
        for j in runs:                           # a run with no task still records its dataset
            at = (j.identity["benchmark"], j.identity["benchmark_version"])
            if j.dataset:
                recorded.setdefault(at, {}).setdefault(whole(*at, j.dataset), set())

    def labelled(benchmark, version):
        """How many tasks of one benchmark version the labels give each axis; None where a listing is missing or wrong."""
        own, counts = labels.get(benchmark, none), {}
        if (benchmark, version) not in defined:
            return dict.fromkeys(own.may(version, None, unchecked))
        declared = [d for d, cut in defined[benchmark, version] if not cut]
        for dataset in sorted(set(recorded.get((benchmark, version), {})) - set(declared)):
            warnings.append(f"{benchmark} {version} {dataset}: recorded dataset is not in the definition at this version")
            counts.update(dict.fromkeys(own.may(version, dataset, unchecked)))
        for dataset in declared:
            units = listings.get((benchmark, version, dataset))
            seen_here = recorded.get((benchmark, version), {}).get(dataset, set())
            copies = own.same(version, dataset)
            lost = {}                            # a listed or recorded copy its copy's listing lacks
            for unit in (set(units or ()) | seen_here) & set(copies):
                there = listings.get((benchmark, version, copies[unit][0]))
                if there is not None and copies[unit][1] not in there:
                    lost.setdefault(copies[unit][0], set()).add(unit)
            for of, missing in sorted(lost.items()):
                warnings.append(f"{benchmark} {version} {dataset}: {len(missing)} copies are not in {of}'s listing")
                counts.update(dict.fromkeys(own.may(version, dataset, unchecked) | own.may(version, of, unchecked)))
            stray = seen_here - set(units or ())
            if units is not None and stray:
                warnings.append(f"{benchmark} {version} {dataset}: {len(stray)} recorded tasks are not in its listing")
            if units is None or stray or lost:
                counts.update(dict.fromkeys(own.may(version, dataset, unchecked)))
                continue
            for unit in set(units) - set(copies):    # a copy counts where its copy is listed
                for a in axes_of((benchmark, version, dataset, unit)):
                    if counts.get(a, 0) is not None:
                        counts[a] = counts.get(a, 0) + 1
        return counts

    counts = {at: labelled(*at) for at in seen}

    def total(runs, axis):
        """One row's denominator: over the versions its own runs record."""
        own = [counts[at].get(axis, 0) for at in {(j.identity["benchmark"], j.identity["benchmark_version"]) for j in runs}]
        return None if None in own else sum(own)

    out = {}
    for key, (tasks, runs, said) in per_row.items():
        own = [t for tid, t in tasks.items() if tid in shared]
        where = {id(t): (j, i) for j, job in enumerate(rows[key]) for i, t in enumerate(job.trials)}
        ran = lambda view: {family: tuple(where[id(t)] for task in view if task.resolved is not None and task.axes & set(names) & set(axes)
                                          for t in attempts.ran(task.trials)) for family, names in labelling.FAMILIES.items()}
        fixed = lambda view: {"pass_k": _pass_k(view), "evidence": {"pass_k": {a: _pass_k([t for t in view if a in t.axes]) for a in axes}}}
        out[key] = {"runs": [j.job_id for j in runs], "warnings": said, "evaluated": len(evaluated[key]),
                    "tasks": list(tasks.values()), "every": fixed(list(tasks.values())),
                    "shared_tasks": own, "shared": fixed(own) if key in cohort else None,
                    "coverage": {a: {"evaluated": sum(a in tasks[tid].axes for tid in evaluated[key]), "labelled": total(runs, a)}
                                 for a in axes},
                    "trials": {"every": ran(tasks.values()), "shared": ran(own)}, "suite": summary(tasks, key)}
    return {"cohort": cohort, "warnings": warnings, "rows": out, "held": held,
            "n": {a: sum(a in axes_of(tid) for tid in shared) for a in axes}}
