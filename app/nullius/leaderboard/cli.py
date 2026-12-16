"""Read a workspace's Leaderboard without launching evaluations: each axis over its labelled tasks."""
from __future__ import annotations

import argparse
import json
import os
import sys

from nullius import NO_VALUE
from nullius.runs import parse
from . import board, labels as labelling, service, weighting, weights


def options(parser):
    """The Leaderboard's input contract as options, the page's query string by other names."""
    parser.add_argument("--suite", metavar="KEY@VERSION", help="the board of one suite: its tasks alone, each row's Suite line over all of them; KEY is its default version. "
                        "Default: the suite the runs ran last; none: the whole board")
    parser.add_argument("--row", dest="rows", action="append", metavar="KEY", help="compare only these rows on shared tasks; default: every row with an evaluated task")
    parser.add_argument("--every-task", dest="tasks", action="store_const", const="every", default="shared", help="each row over every task it evaluated: not comparable, never ranked; under --suite the Suite line still ranks the rows")
    parser.add_argument("--hide-axis", dest="hide_axes", action="append", default=[], metavar="AXIS", help="leave an axis out, of Overall too")
    parser.add_argument("--hide-version", dest="hide_versions", action="append", default=[], metavar="BENCHMARK@VERSION", help="leave a benchmark version's runs out")
    parser.add_argument("--hide-run", dest="hide_runs", action="append", default=[], metavar="ID", help="leave a run out, so another may count")
    parser.add_argument("--never-run", dest="never_run", choices=board.NEVER_RUN, default="hide", help="a catalogue agent with no run here as a row; default: hide")
    parser.add_argument("--unchecked-labels", dest="unchecked", choices=labelling.UNCHECKED, help=f"task labels not checked at a run's benchmark version; default: LEADERBOARD_UNCHECKED_LABELS, else omit")


def weight(text):
    """``BENCHMARK:AXIS=NUMBER`` as (benchmark, axis, weight); no number is 1 again."""
    cell, _, value = text.rpartition("=")
    benchmark, _, axis = cell.rpartition(":")
    try:
        return benchmark, axis, float(value) if value else None
    except ValueError:
        raise argparse.ArgumentTypeError(f"{text}: BENCHMARK:AXIS=NUMBER") from None


def axis_weight(text):
    """``AXIS=NUMBER`` as (axis, weight); no number is 1 again."""
    axis, _, value = text.rpartition("=")
    try:
        return axis, float(value) if value else None
    except ValueError:
        raise argparse.ArgumentTypeError(f"{text}: AXIS=NUMBER") from None


def chosen(args) -> dict:
    return {name: getattr(args, name) for name in ("suite", *service.QUERY.values(), "tasks", "unchecked", "never_run")}


def _rates(cell):
    return f"{weights.percent(cell['resolved'])} · mean score {weights.percent(cell['mean_score'])}"


def _pass3(parts):
    return " · ".join(f"{p['name'] + ' ' if p['name'] else ''}{weights.percent(p['value'])} of {parse.count(p['n'])} tasks" for p in parts) or "too few attempts"


def _signed(value):
    """A difference as the page says it: one decimal of a percentage point, 0.0 when it rounds to nothing."""
    said = f"{abs(value) * 100:.1f}"
    return said if float(said) == 0 else ("−" if value < 0 else "+") + said


def _against(ends):
    return f"{ends['axis']} {_signed(ends['difference'])}" if ends else NO_VALUE


def _benchmarks(result, cell):
    for part in cell["benchmarks"]:
        name = next(v["name"] for v in result["versions"] if v["id"] == f"{part['benchmark']}@{part['version']}")
        yield f"    {name}: {_rates(part)} · {parse.count(part['n'])} tasks · runs {', '.join(part['runs'])}"


def _lines(result, row):
    view, shared = row[result["tasks"]], result["tasks"] == "shared"
    yield f"  key {row['key']}"
    # a row outside the view still says why: a run that cannot score has its warning
    for warning in row["warnings"]:
        yield f"  Warning: {warning}"
    own = row["suite"]
    if own:                                      # a suite's board: every task of the suite, whatever the view or the axes
        yield (f"  Suite: {_rates(own) + ' · ' if own['n'] else ''}{parse.count(own['n'])} tasks · {parse.count(own['supported'])} supported"
               f" · {parse.count(own['unsupported'])} unsupported" + (f": {', '.join(b['name'] + (f" ({b['why']})" if b.get('why') else '') for b in own['benchmarks'])}" if own["benchmarks"] else "")
               + f" · {parse.count(own['unmeasured'])} unmeasured" + (f" · rank {row['rank']['capabilities']} of {result['ranked']['capabilities']}" if row["rank"]["capabilities"] else ""))
        if own["supported"] < own["n"]:
            yield f"  Suite adjusted: {_rates(own['adjusted']) + ' · ' if own['supported'] else ''}{parse.count(own['supported'])} supported"
    if not view:
        return
    counted = lambda cell: f"{parse.count(cell['n'])} shared" if shared else f"{parse.count(cell['n'])} tasks, not comparable"
    for family in labelling.FAMILIES:
        cell, rank = view["overall"][family], None if result["suite"] else row["rank"][family]       # a suite's board ranks by its Suite line
        yield f"  {family.capitalize()} overall: {_rates(cell) + ' · ' if cell['n'] else ''}{counted(cell)}" + (f" · rank {rank} of {result['ranked'][family]}" if rank else "")
        yield from _benchmarks(result, cell)
    yield f"  pass^3: {_pass3(view['pass3'])}"
    for family in labelling.FAMILIES if shared else ():
        ends = row["against"][family]
        for end in ("best", "weakest"):
            yield (f"  {family.capitalize()} {end} against the field: {_against(ends['resolved'][end])}"
                   f" · mean score {_against(ends['mean_score'][end])}")
    for axis in result["axes"]:
        cell, coverage = view["axes"][axis], row["coverage"][axis]
        labelled = "?" if coverage["labelled"] is None else parse.count(coverage["labelled"])
        yield (f"  {axis}: {_rates(cell) + ' · ' if cell['n'] else ''}{counted(cell)} · coverage {parse.count(coverage['evaluated'])} of {labelled}"
               f" · pass^3 {_pass3(view['evidence']['pass3'][axis])}")
        yield from _benchmarks(result, cell)
    for family in labelling.FAMILIES:
        measures = view["metrics"][family]
        yield f"  {family.capitalize()} per attempt: " + " · ".join(
            f"{label} {weights.amount(field, measures[field]['value'])} ({parse.count(measures[field]['count'])} observed)" for field, label in weights.MEASURES)


def main(argv=None):
    parser = argparse.ArgumentParser(prog="nullius leaderboard", description=__doc__,
        epilog="Exit 0: read; 2: usage, an unknown suite, row or axis; 3: missing root. Rows are compared on the tasks they all evaluated; --json holds both views.")
    parser.add_argument("roots", nargs="*", help="result roots in one workspace; omit for none, or catalogue rows alone with --never-run show")
    options(parser)
    parser.add_argument("--function", choices=tuple(weighting.FUNCTIONS), help="the scoring function, saved in the profile, counts at first. counts: each task once; "
                        "vector: Overall weighs each axis; matrix: an axis weighs each benchmark, and Overall is the average of the axes")
    parser.add_argument("--weight", dest="cells", action="append", default=[], type=weight, metavar="BENCHMARK:AXIS=NUMBER",
                        help="save one weight of the matrix, relative within its axis; no number is 1 again")
    parser.add_argument("--axis-weight", dest="axis_weights", action="append", default=[], type=axis_weight, metavar="AXIS=NUMBER",
                        help="save one weight of the vector, relative within its family; no number is 1 again")
    parser.add_argument("--normalize-weights", action="store_true", help="rewrite the function's weights so each axis of the matrix, or each family of the vector, sums to 1; one that sums to 0 is left")
    parser.add_argument("--reset-weights", action="store_true", help="every weight of the function back to 1")
    parser.add_argument("--json", action="store_true", help="full precision: rows and their keys, both views, N, ranks, each axis's definition, coverage, pass^k, runs, weights, warnings and observed metric counts")
    args = parser.parse_args(argv)
    if any(not os.path.isdir(root) for root in args.roots):
        print("A result root does not exist or is not a directory.", file=sys.stderr)
        return 3
    try:
        jobs = service.qualified(parse.load_all(args.roots))
        read = lambda deferred=False, check=False: service.document(jobs, workspace_open=bool(args.roots), deferred=deferred, check=check, **chosen(args))
        service.weigh(read, function=args.function, cells=args.cells, axes=args.axis_weights, normalize=args.normalize_weights, reset=args.reset_weights)
        result = read(deferred=True)
    except ValueError as error:
        print(error, file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps(result, ensure_ascii=False, allow_nan=False))
        return 0
    for line in filter(None, (result["notice"], *result["warnings"], result["empty"])):
        print(line)
    shared = result["tasks"] == "shared"
    if result["suite"]:
        print("Suite: " + next(s["name"] for s in result["suites"] if s["id"] == result["suite"]))
    print(("Shared tasks" if shared else "Every task (not comparable)") + f" · unchecked labels: {result['unchecked']}")
    matrix = result["weights"]
    print(" · ".join(filter(None, (f"Function: {matrix['name']}", matrix["note"]))))
    if result["function"] == "vector":
        for family in labelling.FAMILIES:
            if result[family]:
                print(f"  {family.capitalize()}: " + " · ".join(f"{axis} {weights.weight(matrix['vector'][axis])}" for axis in result[family]))
    if result["function"] == "matrix":
        for axis in result["axes"]:
            column = [f"{b['name']} {weights.weight(b['cells'][axis]['weight'])}" for b in matrix["benchmarks"] if axis in b["cells"]]
            if column:
                print(f"  {axis}: {' · '.join(column)}")
        unused = " · ".join(f"{u['name']} {u['axis']} {weights.weight(u['weight'])}" for u in matrix["unused"])
        if unused:
            print(f"  Not applied: {unused}. No compared task of the benchmark has the label.")
    if matrix["zero"]:
        print(f"  Not scored: {', '.join(matrix['zero'])}. The weights sum to 0.")
    for axis in result["axes"]:
        print(f"{axis}: {result['about'][axis]['definition']}")
        field = result["field"][axis]
        if shared and field["resolved"]["average"] is not None:            # an axis no row scores has no field
            for what in ("average", "best"):
                print(f"  Field {what}: {_rates({m: field[m][what] for m in board.MEASURES})}")
    for row in result["rows"]:
        overall = row[result["tasks"]]["overall"]["capabilities"]["resolved"] if row[result["tasks"]] else None
        # a suite's board leads with the Suite line: its rank is the row's, and its Resolved
        lead = row["suite"]["resolved"] if row["suite"] else None if result["suite"] else overall
        # the page's Agent cell: the name, then what tells the row from its twins
        print(f"{row['rank']['capabilities'] or ''}\t{row['name']}\t{row['company']}\t{row['version_label']}\t{weights.headline(lead)}")
        for line in _lines(result, row):
            print(line)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
