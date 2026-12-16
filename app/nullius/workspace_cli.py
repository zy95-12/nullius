"""List the workspaces from a shell: what /workspaces shows.

    PYTHONPATH=app python3 -m nullius.workspace_cli list            # under WORKSPACES_DIR, or workspaces/
    PYTHONPATH=app python3 -m nullius.workspace_cli list --home DIR
    PYTHONPATH=app python3 -m nullius.workspace_cli list --json

``list`` reads each ``workspace.json`` under the
home directory the way the page does (``workspace.list_all``: most recently
opened first) and prints, per workspace, its name, its label, its roots, its
runs and its checks as the page counts them (``workspace_runs.counts``: its
jobs through its parse cache, the run records under ``RUNS_DIR``, else the profile's), the job
ids of the cache's index, and when it was last opened. It opens nothing and
writes nothing: a job the cache does not hold is parsed and not kept.

The home is ``--home``, else ``WORKSPACES_DIR``, else ``workspaces/`` in the
working directory — the app's own rule (``workspace.home``).

The exit codes are the contract in ``docs/cli.md``.
"""
from __future__ import annotations

import argparse
import json
import os
import sys

from nullius import NO_VALUE, execution, workspace, workspace_runs
from nullius.runs import parse

EXIT_OK = 0
EXIT_NOT_FOUND = 3

EPILOG = """\
examples:
  nullius workspace list
  WORKSPACES_DIR=/srv/nullius/workspaces RUNS_DIR=/srv/nullius/runs nullius workspace list --json
  nullius workspace list --home /tmp/ws

exit codes:
  0  done
  1  unexpected error (a traceback: report it)
  2  usage: a bad flag, a missing argument
  3  input not found: no such home directory, no workspace under it
  4  the operation could not be completed
With --json, stdout is exactly one JSON document; everything else goes to stderr.
"""


def row(ws: workspace.Workspace, counts: dict | None) -> dict:
    """One workspace as the page's table shows it, *counts* its runs and checks
    (None when its roots cannot be read, or one searched), plus the job ids its cache index names."""
    index, readable = workspace.job_index(ws), workspace.readable(ws)
    return {
        "name": ws.name,
        "label": ws.label,
        "dir": ws.dir,
        "readable": readable,                       # else its roots are as its manifest holds them
        "roots": list(ws.roots) if readable else ws.roots,
        "job_roots": list(ws.job_roots) if readable else ws.job_roots,
        "runs": (counts or {}).get("runs"),
        "checks": (counts or {}).get("checks"),
        "jobs": [{"dir": job_dir, "job_id": entry.get("job_id"), "n_trials": entry.get("n_trials"),
                  "dataset": entry.get("dataset"), "agent": entry.get("agent")}
                 for job_dir, entry in index.items()],
        "created": ws.created,
        "opened": ws.opened,
    }


def _counts(ws: workspace.Workspace, recs: list) -> dict | None:
    """*ws*'s runs and checks as /workspaces counts them, from *recs*, the run
    records; None when its roots cannot be read, or one searched. Nothing written."""
    if not workspace.readable(ws):
        return None
    walked = workspace.walked(ws)
    if parse.unsearched(walked):
        return None
    try:
        jobs = workspace.load_jobs(ws, walked, execution.run_ends(execution.writers(recs)), keep=False)
    except OSError:
        return None
    return workspace_runs.counts(workspace_runs.grouped(jobs, recs, {os.path.realpath(r) for r in walked}))


def _emit(doc) -> None:
    json.dump(doc, sys.stdout, ensure_ascii=False, indent=1)
    sys.stdout.write("\n")


def _list(args) -> int:
    home = args.home or workspace.home()
    if not os.path.isdir(home):
        print(f"no such directory: {home}", file=sys.stderr)
        return EXIT_NOT_FOUND
    found = workspace.list_all(home)
    if not found:
        print(f"no workspace found under {home}", file=sys.stderr)
        return EXIT_NOT_FOUND
    recs = list(execution.recorded_runs(look=True))
    rows = [row(ws, _counts(ws, recs)) for ws in found]
    if args.json:
        _emit(rows)
        return EXIT_OK
    width = max(len(ws.name) for ws in found)
    for ws, r in zip(found, rows):
        opened = parse.when(ws.opened)
        print(f"{ws.name:<{width}}  {ws.label}")
        said = f"runs {r['runs']} · checks {r['checks']} · " if r["runs"] is not None else ""
        print(f"{'':<{width}}  {said}opened {opened or NO_VALUE}")
        if not r["readable"]:
            print(f"{'':<{width}}  {workspace.UNREADABLE}")
        for root in workspace.walked(ws) if r["readable"] else ():
            print(f"{'':<{width}}  root {root}")
        for job in r["jobs"]:
            print(f"{'':<{width}}  job {job['job_id']} ({job['n_trials']} trial(s))")
    return EXIT_OK


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(
        prog="nullius workspace", description=__doc__.splitlines()[0],
        epilog=EPILOG, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="command", metavar="COMMAND")
    ls = sub.add_parser("list", help="the workspaces under the home directory, most recently opened first",
                        epilog=EPILOG, formatter_class=argparse.RawDescriptionHelpFormatter)
    ls.add_argument("--home", metavar="DIR", default="",
                    help="the workspaces directory (default: WORKSPACES_DIR, else workspaces/)")
    ls.add_argument("--json", action="store_true",
                    help="one JSON array, a row per workspace, instead of the listing")
    ls.set_defaults(run=_list)
    args = ap.parse_args(argv)
    if not args.command:
        ap.error("a command is required: list")
    return args.run(args)


if __name__ == "__main__":  # pragma: no cover - entry point
    raise SystemExit(main())
