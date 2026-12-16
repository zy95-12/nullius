"""Read the runs under a job root from a shell: what /runs and /job/<id> show.

    PYTHONPATH=app python3 -m nullius.runs.cli list <root>...          # job ids, one per line
    PYTHONPATH=app python3 -m nullius.runs.cli list <root> --json      # the runs table
    PYTHONPATH=app python3 -m nullius.runs.cli show <root> <job id>    # the trials and their outcomes
    PYTHONPATH=app python3 -m nullius.runs.cli show <root> <job id> --json
    PYTHONPATH=app python3 -m nullius.runs.cli show <root> <job id> <trial>   # one trial: what /trial/<job>/<trial> shows
    PYTHONPATH=app python3 -m nullius.runs.cli show <root> <job id> <trial> --json
    PYTHONPATH=app python3 -m nullius.runs.cli show <root> <job id> <trial> --call N --request   # call N's request, rebuilt
    PYTHONPATH=app python3 -m nullius.runs.cli show <root> <job id> <trial> --calls   # the conversation by model call

``<root>`` is anything ``app.py`` accepts as a job root: a Harbor job
directory, a parent of several, or a tree the import CLI has already
converted. The same reader the pages use (``parse.load_all``) walks it, so a
job id printed here is the one ``/job/<id>`` opens, and the outcomes are the
ones its table shows — from the files on disk, never from a workspace cache.
With a trial name, ``show`` reads that trial the way the trial page does —
the outcome and checks, the usage and cost, the exception, and the steps of
``agent/trajectory.json`` through ``traces.trajectory``. With ``--call N
--request`` it prints the request the trial's agent sent in its call N, put
back together from the relay's store of its exchanges
(``standard/calls/exchanges.py``) as the bytes sent, unredacted, and says on stderr
whether their sha256 is the one recorded. With ``--calls`` it prints the
trial's model calls as the Conversation tab shows them (``traces.calls``):
what each sent that the call before had not, its answer whole, the steps
under it; redacted, pictures by their hash.

Reading only: nothing is written, anywhere, and no socket is opened. The
exit codes are the contract in ``docs/cli.md``, shared by every CLI here.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from dataclasses import asdict
from datetime import datetime

from nullius import NO_VALUE
from nullius.runs import names as run_names, parse
from nullius.standard.calls import exchanges
from nullius.traces import calls as by_call, trajectory

# Exit codes — docs/cli.md is the contract. 1 is left to Python itself: an uncaught exception is a bug, and
# its traceback is the report.
EXIT_OK = 0
EXIT_NOT_FOUND = 3
EXIT_FAILED = 4

EPILOG = """\
examples:
  nullius runs list jobs
  nullius runs list jobs jobs_imported --json
  nullius runs show jobs 2026-09-12__22-53-55 --json
  nullius runs show jobs 2026-09-12__22-53-55 astropy__astropy-8707__agWFDYq
  nullius runs show jobs 2026-09-12__22-53-55 astropy__astropy-8707__agWFDYq --call 3 --request
  nullius runs show jobs 2026-09-12__22-53-55 astropy__astropy-8707__agWFDYq --calls

exit codes:
  0  done
  1  unexpected error (a traceback: report it)
  2  usage: a bad flag, a missing argument
  3  input not found: no such root, no job under it, no job of that id, no trial of that name, no such call
  4  the operation could not be completed: a request that does not rebuild to its recorded sha256
With --json, stdout is exactly one JSON document; everything else goes to stderr.
"""


def _stamp(value):
    return value.isoformat() if isinstance(value, datetime) else value


def job_row(job: parse.Job) -> dict:
    """One job as the runs table shows it: identity, state, the outcome mix
    and the two solve rates. Derived properties are included by name because
    ``asdict`` cannot see them, and they are what the page renders."""
    return {
        "job_id": job.job_id,
        "dir": job.dir,
        "dataset": job.dataset,
        "model": job.model_name, "model_label": job.model_label,
        "configuration": job.configuration_name, "reasoning_effort": job.reasoning_effort,
        "agent": job.agent_label, "setup": job.agent_label,
        "kind": job.kind,
        "state": job.state,
        "n_trials": len(job.trials),
        "n_planned": job.n_planned,
        # a job started on some of its plan: how the start was named, and how many of the planned tasks have run
        "start_with": job.start_with,
        "n_tasks": job.n_tasks,
        "n_tasks_run": job.n_tasks_run,
        "counts": job.counts,
        "n_resolved": job.n_resolved,
        "n_infra": job.n_infra,
        "raw_solve_rate": job.raw_solve_rate,
        "adjusted_solve_rate": job.adjusted_solve_rate,
        # the mean graded score, over the trials run: a benchmark scored, not solved, has it and no rate
        "mean_score": job.mean_score,
        # the scored trials at the full score, between and at zero; None when one is off the 0 to 1 scale
        "score_bands": job.score_bands,
        "started_at": _stamp(job.started_at),
        "finished_at": _stamp(job.finished_at),
    }


def job_detail(job: parse.Job) -> dict:
    """The whole parsed job — every field the workspace cache keeps, plus the
    derived ones the job page renders, per trial too. ``exception_message``
    was redacted on the way in (``parse.parse_trial``), so this is as safe to
    print as the page is to render."""
    data = asdict(job)
    data.update(job_row(job))
    data["harbor_label"] = job.harbor_label
    data["mean_score"] = job.mean_score
    data["mean_score_planned"] = job.mean_score_planned
    data["score_summary"] = job.score_summary
    data["complement"] = job.complement
    data["latency"] = by_call.latency(t.dir for t in job.trials)      # over every call of its trials, as its page's Latency
    data["by_role"] = job.by_role                                     # its trials' model usage by who called, as its page's By role
    data["narrowed"] = parse.narrowed_in(job.trials)                  # by grant its network tier narrowed, in how many trials
    for trial, raw in zip(job.trials, data["trials"]):
        raw["outcome_label"] = trial.outcome_label
        raw["ended_label"] = trial.ended_label
        raw["is_infra"] = trial.is_infra
        raw["is_regression"] = trial.is_regression
        raw["has_trace"] = trial.has_trace
        raw["by_role"] = trial.by_role
        raw["started_at"] = _stamp(trial.started_at)
        raw["finished_at"] = _stamp(trial.finished_at)
        raw["phases"] = {k: [_stamp(a), _stamp(b)] for k, (a, b) in trial.phases.items()}
    return data


def _trial_record(trial: parse.Trial) -> dict:
    """One trial as ``job_detail`` carries it: every parsed field plus the
    derived ones the pages render, timestamps as ISO strings."""
    raw = asdict(trial)
    raw["outcome_label"] = trial.outcome_label
    raw["ended_label"] = trial.ended_label
    raw["is_infra"] = trial.is_infra
    raw["is_regression"] = trial.is_regression
    raw["has_trace"] = trial.has_trace
    raw["by_role"] = trial.by_role
    raw["started_at"] = _stamp(trial.started_at)
    raw["finished_at"] = _stamp(trial.finished_at)
    raw["phases"] = {k: [_stamp(a), _stamp(b)] for k, (a, b) in trial.phases.items()}
    return raw


def trial_detail(job: parse.Job, trial: parse.Trial) -> dict:
    """What the trial page shows: the trial's record, the check vocabulary
    the dataset names its cards with, and the trajectory as ``trajectory.load``
    reads it — steps with their tool calls by name, category, target and
    failure, and the totals — or the reason it could not be read. Every
    string came through ``redact`` in the reader; nothing is added here.
    Arguments and observations are left out: they are the conversation
    browser's, paged and bounded there, and can be the whole patch."""
    vocab = trial.vocab
    doc = {"job_id": job.job_id, "trial": _trial_record(trial),
           "vocab": {"gained": vocab.gained, "held": vocab.held, "has_patch": vocab.has_patch},
           "traffic": parse.traffic(job, trial), "trajectory": None, "steps": []}
    if not trial.has_trajectory:
        return doc
    traj = trajectory.load(trial.trajectory_path)
    doc["trajectory"] = {
        "error": traj.error, "n_steps": traj.n_steps, "n_tool_calls": traj.n_tool_calls,
        "n_failed_calls": traj.n_failed_calls, "category_freq": dict(traj.category_freq),
        "files_touched": list(traj.files_touched), "final_metrics": traj.final_metrics,
        "setup": traj.setup, "has_step_clock": traj.has_step_clock, "last_agent_message": traj.last_agent_message,
        "total_reasoning_tokens": traj.total_reasoning_tokens,
    }
    doc["steps"] = [{
        "step_id": s.step_id, "source": s.source, "source_label": s.source_label, "timestamp": s.timestamp, "dur": s.dur,
        "message": s.message,
        "tool_calls": [{"name": c["name"], "category": c["category"], "target": c["target"],
                        "failure": c["failure"], "obs_bytes": c["obs_bytes"]} for c in s.tool_calls],
    } for s in traj.steps]
    return doc


def _first_line(text: str, width: int = 96) -> str:
    line = (text or "").strip().splitlines()[0] if (text or "").strip() else ""
    return line if len(line) <= width else line[:width - 1] + "…"


def _latency_lines(latency: dict) -> list:
    """A trial's or a job's latency as the pages' Latency table says it, under its name: a line a measure, indented
    as its row is; none when no call was timed."""
    rows = [f"    {'  ' * depth}{label}: {parse.count(x['n'])} call{'' if x['n'] == 1 else 's'} · mean {parse.lasted(x['mean'])} · "
            f"p50 {parse.lasted(x['p50'])} · p99 {parse.lasted(x['p99'])}" for key, label, depth in parse.LATENCY if (x := latency.get(key))]
    return ["  latency:", *rows] if rows else []


def _role_lines(rows: list) -> list:
    """A trial's or a job's model usage by role as the pages' By role table says it: a line a role, indented as its
    row is; none when the agent alone called."""
    out = ["  by role:"] if rows else []
    for r in rows:
        timed = "".join(f" · mean {name} {NO_VALUE if r[key] is None else parse.lasted(r[key])}"        # no call took it: its cell's dash
                        for key, name in (("ttft", "TTFT"), ("duration", "duration")))
        out.append(f"    {'  ' * r['depth']}{r['label']}: {parse.count(r['calls'])} call{'' if r['calls'] == 1 else 's'} · input {r['input']} · "
                   f"output {r['output']} · cost {NO_VALUE if r['cost_usd'] is None else '$%.4f' % r['cost_usd']}{timed}")
    return out


def _wheel_lines(wheels: list) -> list:
    """Each wheel of its definition's folder a job's agent or Module was installed with, as the page's Wheel rows
    say it: the file's name, then the start of its sha256."""
    return [f"  wheel: {w['path'].rpartition('/')[2]} {w['sha256'][:12]}" for w in wheels]


def _network_lines(tier: str, narrowed: list, traffic: dict = None) -> list:
    """A job's or a trial's network tier and what it narrowed, then what a trial's proxies let through and refused
    (``parse.traffic``), as the pages' Network rows and table say them; none with nothing to say."""
    said = " · ".join(filter(None, [tier, "narrowed: " + ", ".join(narrowed) if narrowed else ""]))
    rows = [f"    {r['phase']} {r['host']}:{r['port']}: "
            + " · ".join(f"{name} {r[name]}" for name in ("allowed", "refused", "unreachable") if r[name])
            for r in (traffic or {}).get("rows", [])] + [f"    {note}" for note in (traffic or {}).get("notes", [])]
    return ["  network:" + (f" {said}" if said else ""), *rows] if said or rows else []


def _print_trial(job: parse.Job, trial: parse.Trial) -> None:
    doc = trial_detail(job, trial)
    t, vocab = trial, doc["vocab"]
    print(f"{job.job_id}/{t.trial_name}")
    print(f"  task {t.task_base} · {t.outcome_label} ({t.outcome}) · "
          f"model {t.model_name or job.model_name or NO_VALUE} · reward "
          f"{NO_VALUE if t.reward is None else t.reward}")
    checks = []
    if vocab["gained"]:
        checks.append(f"{vocab['gained']} {t.f2p_pass} of {t.f2p_pass + t.f2p_fail}")
    if vocab["held"]:
        checks.append(f"{vocab['held']} {t.p2p_pass} of {t.p2p_pass + t.p2p_fail}")
    if vocab["has_patch"]:
        checks.append("patch " + (NO_VALUE if t.patch_exists is None else
                                  ("applied" if t.patch_applied else "not applied")))
    if checks:
        print("  checks: " + " · ".join(checks))
    cost = NO_VALUE if t.cost_usd is None else f"${t.cost_usd:.4f}"
    thought = (doc["trajectory"] or {}).get("total_reasoning_tokens")
    print(f"  usage: input {parse.count(t.n_input_tokens)} · cached {parse.count(t.n_cache_tokens)} · "
          f"output {parse.count(t.n_output_tokens)}{'' if thought is None else f' (reasoning {parse.count(thought)})'} · cost {cost} (estimated)")
    print(f"  time: total {parse.secs(t.dur_total)} · env {parse.secs(t.dur_env)} · "
          f"setup {parse.secs(t.dur_agent_setup)} · execution {parse.secs(t.dur_agent)} · "
          f"verifier {parse.secs(t.dur_verifier)}")
    for line in _latency_lines(t.latency) + _role_lines(t.by_role) + _network_lines(t.network_tier, t.narrowed, doc["traffic"]):
        print(line)
    print(f"  evidence: trajectory {'recorded' if t.has_trajectory else 'absent'} · "
          f"trace {'recorded' if t.has_trace else 'absent'} · "
          f"reward {'recorded' if t.reward is not None else 'absent'}")
    if t.ended_by:
        print(f"  ended by: {t.ended_label} ({t.ended_by})")
    if t.exception_type:
        print(f"  exception: {t.exception_type}: {_first_line(t.exception_message)}")
    for name in t.p2p_failures:
        print(f"  broke: {name}")
    traj = doc["trajectory"]
    if traj is None:
        return
    if traj["error"]:
        print(f"  trajectory unreadable: {_first_line(traj['error'])}")
        return
    mix = " · ".join(f"{k} {v}" for k, v in sorted(traj["category_freq"].items()))
    print(f"  steps: {traj['n_steps']} · tool calls {traj['n_tool_calls']} · "
          f"failed {traj['n_failed_calls']}" + (f" · {mix}" if mix else ""))
    width = len(str(max((s["step_id"] for s in doc["steps"]), default=0)))
    for s in doc["steps"]:
        calls = ", ".join(c["name"] + (f" ✗ {c['failure']}" if c["failure"] else "")
                          for c in s["tool_calls"])
        text = _first_line(s["message"]) if s["message"] and s["message"] != "(tool use)" else ""
        body = " · ".join(x for x in (text, calls) if x)
        dur = "" if s["dur"] is None else f"  {s['dur']:.2f}s"
        print(f"    {s['step_id']:>{width}} {s['source_label']:<9} {body}{dur}")


def _request(trial: parse.Trial, n: int) -> int:
    """Call ``n`` of the trial's agent route rebuilt from its store: the bytes on stdout, the verdict on stderr."""
    folder = os.path.join(trial.dir, ".work", "relay", exchanges.FOLDER)
    routes = exchanges.tags(folder)
    tag = by_call.route_tag(trial.dir, routes)
    if tag not in routes:
        print(f"{trial.trial_name} kept no exchanges (a run before them, or --exchanges off)" if not routes
              else f"{trial.trial_name} holds the exchanges of several routes: {', '.join(routes)}", file=sys.stderr)
        return EXIT_NOT_FOUND
    try:
        got = exchanges.check(folder, tag, n)
    except exchanges.Missing as e:
        print(str(e), file=sys.stderr)
        return EXIT_NOT_FOUND
    if got["request"] is not None:
        sys.stdout.buffer.write(got["request"] + b"\n")
        sys.stdout.flush()
    if got["same"]:
        print(f"call {n}: sha256 {got['sha256']}, the recorded sent_sha256", file=sys.stderr)
        return EXIT_OK
    print(f"call {n}: " + (f"sha256 {got['sha256']}, not the recorded sent_sha256 {got['sent_sha256']}: " if got["sha256"] else "")
          + got["why"], file=sys.stderr)
    return EXIT_FAILED


def _emit(doc) -> None:
    json.dump(doc, sys.stdout, ensure_ascii=False, indent=1, default=_stamp)
    sys.stdout.write("\n")


def _load(roots, newest_first=True) -> list | None:
    """The jobs under *roots*, or None (said on stderr) when a root is missing;
    one that cannot be searched is said and passed over, as Runs does.
    ``newest_first``: ``parse.load_all``'s."""
    missing = [r for r in roots if not os.path.isdir(r)]
    if missing:
        for r in missing:
            print(f"no such directory: {r}", file=sys.stderr)
        return None
    for r in parse.unsearched(roots):
        print(f"cannot search {r}: its runs are not listed", file=sys.stderr)
    return parse.load_all(roots, newest_first)


def _list(args) -> int:
    jobs = _load(args.roots)
    if jobs is None:
        return EXIT_NOT_FOUND
    if not jobs:
        print(f"no job directory found under {', '.join(args.roots)}", file=sys.stderr)
        return EXIT_NOT_FOUND
    if args.json:
        _emit([job_row(j) for j in jobs])
    else:
        for j in jobs:
            print(j.job_id)
    return EXIT_OK


def _show(args) -> int:
    jobs = _load([args.root], newest_first=False)     # an id's job is the first found, as on the pages
    if jobs is None:
        return EXIT_NOT_FOUND
    job = next((j for j in jobs if j.job_id == args.job_id), None)
    views = parse.views_of(jobs, args.job_id)     # a job folder of several agents, as its pages resolve it
    if args.trial_name and views and not (job and any(t.trial_name == args.trial_name for t in job.trials)):
        job = parse.view_of_trial(views, args.trial_name) or (job if args.call is not None or args.calls else None)
        if job is None:
            print(f"cannot resolve trial {args.trial_name!r} in job folder {args.job_id!r} under {args.root}",
                  file=sys.stderr)
            return EXIT_NOT_FOUND
    elif views and job is None:
        if args.json:
            _emit([dict(job_row(v), opens=opens) for v, opens in views])
        else:
            for v, opens in views:
                print(v.job_id if opens else f"{v.job_id}  (another job has this id)")
        return EXIT_OK
    if job is None:
        known = ", ".join(j.job_id for j in parse.newest(list(jobs))) or "none"
        print(f"no job named {args.job_id!r} under {args.root} (jobs there: {known})",
              file=sys.stderr)
        return EXIT_NOT_FOUND
    if args.trial_name:
        trial = next((t for t in job.trials if t.trial_name == args.trial_name), None)
        if trial is None and (args.call is not None or args.calls):
            trial = next((t for current in job.trials for _, t in parse.tries(current)
                          if t.trial_name == args.trial_name), None)
        if trial is None:
            known = ", ".join(t.trial_name for t in job.trials) or "none"
            print(f"no trial named {args.trial_name!r} in {job.job_id} (trials there: {known})",
                  file=sys.stderr)
            return EXIT_NOT_FOUND
        if args.call is not None:
            return _request(trial, args.call)
        if args.calls:
            traj = trajectory.load(trial.trajectory_path) if trial.has_trajectory else None
            _emit(by_call.document(by_call.view(trial.dir, traj)))
            return EXIT_OK
        if args.json:
            _emit(trial_detail(job, trial))
        else:
            _print_trial(job, trial)
        return EXIT_OK
    # beside a job of its unassigned trials, its own folder's runs, as its page links them
    agents = [v.job_id for v, opens in parse.views_of(jobs, job.job_id, within=job.dir) if opens]
    if args.json:
        _emit(dict(job_detail(job), views=agents) if agents else job_detail(job))
        return EXIT_OK
    row = job_row(job)
    rate = lambda v: NO_VALUE if v is None else f"{100 * v:.0f}%"
    print(f"{job.job_id}")
    if agents:
        print(f"  runs of its setups: {', '.join(agents)}")
    names = run_names.Names()
    print(f"  dataset {names.dataset(row['dataset'], job.identity.get('benchmark', '')) or NO_VALUE} · model {row['model_label'] or NO_VALUE} · "
          f"setup {names.agent(row['setup']) or NO_VALUE} · {row['state']}")
    print(f"  {parse.count(row['n_trials'])} trial(s) of {parse.count(row['n_planned'])} planned: "
          f"resolved {parse.count(row['n_resolved'])} · infra {parse.count(row['n_infra'])} · "
          f"raw {rate(row['raw_solve_rate'])} · adjusted {rate(row['adjusted_solve_rate'])}")
    if job.start_with:
        words = (job.runner_items or ["task", "tasks"])[1]
        print(f"  started on some of its plan: {parse.count(row['n_tasks_run'])} of {parse.count(row['n_tasks'])} planned {words} run; "
              f"the rates are over those run")
    if job.suite_missing:
        print(f"  {job.suite_missing}")
    mix = " · ".join(f"{k} {parse.count(v)}" for k, v in row["counts"].items() if v)
    if mix:
        print(f"  outcomes: {mix}")
    bands = row["score_bands"]
    if bands:
        print(f"  scored: {parse.count(bands['full'])} full score · {parse.count(bands['partial'])} partial · {parse.count(bands['zero'])} zero")
    for line in (_latency_lines(by_call.latency(t.dir for t in job.trials)) + _role_lines(job.by_role)
                 + _wheel_lines(job.identity.get("wheels") or []) + _network_lines(job.network_tier, job.narrowed)):
        print(line)
    summary = job.score_summary
    if summary:
        print(f"  score over {summary['units']} complete units: mean {summary['mean']:.4f}, best of {summary['attempts']} {summary['best']:.4f}"
              f" ({summary['excluded_units']} units excluded)")
        if summary.get("groups"):
            print(f"  mean over {summary['groups']} driver groups: mean {summary['grouped_mean']:.4f}, best of {summary['attempts']} {summary['grouped_best']:.4f}"
                  f" ({summary['excluded_groups']} groups excluded)")
    if job.mean_score is not None:
        planned = job.mean_score_planned
        print(f"  mean score {job.mean_score:.2f} over the trials scored"
              + ("" if planned is None else f" · {planned:.2f} over the {max(job.n_planned, len(job.trials))} planned"))
    if job.complement:
        print(f"  {job.complement['label']} {job.complement['score']:.2f} over {job.complement['n']} answers (experiment, not the benchmark's score)")
        if job.complement.get("why"):
            print(f"    {job.complement['why']}.")
    width = max((len(t.trial_name) for t in job.trials), default=0)
    for t in job.trials:
        line = f"  {t.trial_name:<{width}}  {t.outcome}"
        if t.ended_by:
            line += f"  ended by {t.ended_by}"
        if t.exception_type:
            line += f"  {t.exception_type}"
        print(line)
    return EXIT_OK


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(
        prog="nullius runs", description=__doc__.splitlines()[0],
        epilog=EPILOG, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="command", metavar="COMMAND")
    ls = sub.add_parser("list", help="the job ids under one or more roots, newest first",
                        epilog=EPILOG, formatter_class=argparse.RawDescriptionHelpFormatter)
    ls.add_argument("roots", nargs="+", metavar="ROOT",
                    help="a job directory, a parent of job directories, or an imported root")
    ls.add_argument("--json", action="store_true",
                    help="one JSON array of job rows (what the runs table shows) instead of ids")
    ls.set_defaults(run=_list)
    sh = sub.add_parser("show", help="one job: its trials and their outcomes; or one trial",
                        epilog=EPILOG, formatter_class=argparse.RawDescriptionHelpFormatter)
    sh.add_argument("root", metavar="ROOT", help="the root the job is under")
    sh.add_argument("job_id", metavar="JOB_ID", help="a job id, as `list` prints it; a job folder of several agents prints its ids")
    sh.add_argument("trial_name", metavar="TRIAL", nargs="?", default="",
                    help="a trial name, as `show` on the job prints it: that trial's outcome, "
                         "checks, usage, exception and steps, as /trial/<job>/<trial> shows them")
    sh.add_argument("--json", action="store_true",
                    help="the whole parsed job (or the one trial, with its steps) as one JSON document")
    sh.add_argument("--call", type=int, metavar="N",
                    help="with --request and a trial: its agent's call N, as the call record numbers it (n)")
    sh.add_argument("--request", action="store_true",
                    help="with --call: print the request that call sent, rebuilt from the trial's exchanges, and say "
                         "on stderr whether its sha256 is the recorded one")
    sh.add_argument("--calls", action="store_true",
                    help="with a trial: its model calls as one JSON document, as the Conversation tab shows them")
    sh.set_defaults(run=_show)
    args = ap.parse_args(argv)
    if not args.command:
        ap.error("a command is required: list or show")
    if args.command == "show" and (args.call is not None or args.request) and not (args.call is not None and args.request
                                                                                   and args.trial_name and not args.json):
        sh.error("--call N and --request go together, with a trial, without --json")
    if args.command == "show" and args.calls and (not args.trial_name or args.call is not None):
        sh.error("--calls goes with a trial, without --call")
    return args.run(args)


if __name__ == "__main__":  # pragma: no cover - entry point
    # A module, not a
    # script, like its two siblings: without this guard `-m` imports the
    # module, runs nothing and exits 0, which reads exactly like success.
    raise SystemExit(main())
