"""The scoring functions: Counts is each task once whatever is saved; the weight vector moves Overall and the ranks
and no axis value; the weight matrix gives each benchmark its weight's share of an axis, equal at first, and Overall
is then the mean of the shown axes. A change saves one cell, each function keeps its numbers, Normalize keeps every
share, and a weight gives no task an axis."""
import json
import os
import tempfile
import threading
import unittest
from unittest.mock import patch

from tests.test_comparison import job, trial
from nullius.leaderboard import board, labels, weighting, weights

KEYS = ("one", "two", "three", "four")
AGENTS = [{"key": key, "label": key.capitalize(), "_version": "1", "_default": "1"} for key in ("codex", "goose")]
BENCHMARKS = [{"key": key, "label": key.capitalize(), "_version": "v1", "datasets": [{"id": "d"}]} for key in KEYS]
# every task is Memory; those of ``one`` are Safety too, and no other benchmark's
LABELS = {key: labels.check({"schema": 1, "labels": [{"axes": ["Memory", "Safety"] if key == "one" else ["Memory"]}]}, [b])
          for key, b in zip(KEYS, BENCHMARKS)}


def run(agent, benchmark, outcomes):
    own = {"benchmark": benchmark, "benchmark_version": "v1"}
    got = job([trial(f"{benchmark}/{i}", o, trial_name=f"{agent}-{benchmark}-{i}", unit=str(i), **own) for i, o in enumerate(outcomes.split())],
              dataset="d", job_id=f"{agent}-{benchmark}")
    got.identity = dict(own, agent=agent, model="m")
    return got


# codex resolves 1/4, 2/2, 0/1 and 1/1; goose ran one more task of ``four``, so its own tasks are not the shared ones
JOBS = [run("codex", "one", "resolved agent_error agent_error agent_error"), run("codex", "two", "resolved resolved"),
        run("codex", "three", "agent_error"), run("codex", "four", "resolved"),
        run("goose", "one", "resolved resolved agent_error agent_error"), run("goose", "two", "agent_error resolved"),
        run("goose", "three", "resolved"), run("goose", "four", "agent_error resolved")]


def build(saved=None, function="matrix", **asked):
    got = board.build(JOBS, AGENTS, BENCHMARKS, LABELS, saved=saved, function=function, **asked)
    return got, {r["agent"]: r for r in got["rows"]}


def memory(saved, view="shared"):
    return build(saved)[1]["codex"][view]["axes"]["Memory"]["resolved"]


def column(*values, axis="Memory"):
    return {key: {axis: value} for key, value in zip(KEYS, values)}


def values(rows, rate="resolved"):
    """Every axis value of every row, in both views."""
    return {(agent, view, axis): cell[rate] for agent, row in rows.items() for view in board.TASKS if row[view] for axis, cell in row[view]["axes"].items()}


def overall(rows, agent="codex", view="shared", family="capabilities"):
    return rows[agent][view]["overall"][family]["resolved"]


class Weights(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        patcher = patch.dict(os.environ, NULLIUS_HOME=folder.name)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_percent_uses_the_same_tie_rounding_as_the_page(self):
        for value, shown in ((1 / 16, "6.3%"), (5 / 16, "31.3%"), (3 / 16, "18.8%"),
                             (0.0015, "0.1%"), (1, "100%"), (0, "0%"), (None, "–")):
            with self.subTest(value=value):
                self.assertEqual(weights.percent(value), shown)

    def test_counts_matrix_and_vector_on_one_board(self):
        # codex shares 8 Memory tasks, 4 resolved: 1/4, 2/2, 0/1 and 1/1; the 4 of ``one`` are Safety's too
        (plain, counts), (_, matrix), (_, vector) = build(function="counts"), build(), build(function="vector")
        self.assertEqual((plain["function"], plain["weights"]["note"]), ("counts", ""))
        axes = lambda rows: (rows["codex"]["shared"]["axes"]["Memory"]["resolved"], rows["codex"]["shared"]["axes"]["Safety"]["resolved"])
        # counts: each task once, Overall over the 8 tasks. vector: the same axes, Overall their mean.
        # matrix: Memory is the mean of its four benchmarks' rates, Overall the mean of the two axes
        self.assertEqual((axes(counts), overall(counts)), ((.5, .25), .5))
        self.assertEqual((axes(vector), overall(vector)), ((.5, .25), .375))
        self.assertEqual((axes(matrix), overall(matrix)), ((.5625, .25), .40625))
        self.assertAlmostEqual(overall(build(function="vector", vector={"Memory": 3})[1]), (3 * .5 + .25) / 4)
        for rows in (matrix, vector):
            self.assertEqual((rows["codex"]["shared"]["overall"]["capabilities"]["n"], overall(rows, family="domains")), (8, None))
        # an axis with no value is left out of the mean: Safety's only benchmark weighted 0
        self.assertEqual(overall(build({"one": {"Safety": 0}})[1]), .5625)
        # what is saved for the other functions changes nothing under counts
        saved = {"saved": {"one": {"Memory": 0}}, "vector": {"Memory": 0}}
        self.assertEqual(build(function="counts", **saved)[0]["rows"], plain["rows"])
        self.assertEqual(build(function="counts", **saved)[0]["rows"], board.build(JOBS, AGENTS, BENCHMARKS, LABELS)["rows"])
        self.assertRaises(ValueError, build, function="other")

    def test_the_vector_changes_ranks_and_no_axis_value(self):
        # codex is ahead on Memory, goose on Safety
        jobs = [run("codex", "one", "resolved agent_error agent_error agent_error"), run("codex", "two", "resolved resolved resolved resolved"),
                run("goose", "one", "resolved resolved resolved agent_error"), run("goose", "two", "resolved resolved agent_error agent_error")]
        def read(**asked):
            got = board.build(jobs, AGENTS, BENCHMARKS, LABELS, **asked)
            rows = {r["agent"]: r for r in got["rows"]}
            return values(rows), {agent: (r["rank"]["capabilities"], overall(rows, agent)) for agent, r in rows.items()}
        counts, ones = read(), read(function="vector")
        self.assertEqual(ones[1], {"codex": (2, (5 / 8 + 1 / 4) / 2), "goose": (1, (5 / 8 + 3 / 4) / 2)})
        memory, safety = read(function="vector", vector={"Safety": 0}), read(function="vector", vector={"Memory": 0, "Safety": 2})
        self.assertEqual(memory[1], {"codex": (1, 5 / 8), "goose": (1, 5 / 8)})
        self.assertEqual(safety[1], {"codex": (2, 1 / 4), "goose": (1, 3 / 4)})
        self.assertEqual(read(function="vector", vector={"Memory": 9, "Safety": 1})[1]["codex"][0], 2)
        for got in (ones, memory, safety, read(function="vector", vector={"Memory": 1e308, "Safety": 1e308})):
            self.assertEqual(got[0], counts[0])
        # every weight at 0: no Overall, no rank, and the board names it
        got = board.build(jobs, AGENTS, BENCHMARKS, LABELS, function="vector", vector={"Memory": 0, "Safety": 0})
        self.assertEqual((got["weights"]["zero"], {r["rank"]["capabilities"] for r in got["rows"]}), (["Capabilities overall"], {None}))

    def test_the_matrix_ranks_by_the_mean_of_the_weighted_axes(self):
        # two benchmarks, Memory alone shown: codex 3 of 4 and 0 of 2, goose 1 of 4 and 1 of 2
        jobs = [run("codex", "one", "resolved resolved resolved agent_error"), run("codex", "two", "agent_error agent_error"),
                run("goose", "one", "resolved agent_error agent_error agent_error"), run("goose", "two", "resolved agent_error")]
        def ranks(**asked):
            rows = board.build(jobs, AGENTS, BENCHMARKS, LABELS, hide_axes=("Safety",), **asked)["rows"]
            return [(r["agent"], r["rank"]["capabilities"], r["shared"]["overall"]["capabilities"]["resolved"]) for r in rows]
        self.assertEqual(ranks(), [("codex", 1, .5), ("goose", 2, 2 / 6)])
        self.assertEqual(ranks(function="matrix"), [("codex", 1, .375), ("goose", 1, .375)])        # each benchmark a half
        self.assertEqual(ranks(saved={"one": {"Memory": 0}}, function="matrix"), [("goose", 1, .5), ("codex", 2, 0)])
        self.assertEqual(ranks(saved={"one": {"Memory": 0}}), [("codex", 1, .5), ("goose", 2, 2 / 6)])  # saved, under counts

    def test_a_weight_is_relative_within_its_axis(self):
        self.assertEqual(memory(column(.4, .25, .25, .4)), memory(column(1.6, 1, 1, 1.6)))
        # each benchmark's rate by its weight over the column's total: 1/4, 2/2, 0/1 and 1/1
        self.assertAlmostEqual(memory(column(.4, .25, .25, .4)), (.4 * .25 + .25 * 1 + .25 * 0 + .4 * 1) / 1.3)
        self.assertAlmostEqual(memory(column(3)), (3 * .25 + 1 + 0 + 1) / 6)           # none saved weighs 1
        # a column of zeros has no rate
        self.assertEqual((memory(column(0, 0, 0, 9)), memory(column(0, 0, 0, 0))), (1, None))

    def test_every_weight_at_1_is_an_equal_share_for_each_benchmark_in_both_views_for_every_row(self):
        # codex resolves 9 of 9 of ``two`` and 0 of 1 of ``three``; goose 1 of 1 and 0 of 1, both shared
        jobs = [run("codex", "two", " ".join(["resolved"] * 9)), run("codex", "three", "agent_error"),
                run("goose", "two", "resolved"), run("goose", "three", "agent_error")]
        def rates(saved=None, **asked):
            got = board.build(jobs, AGENTS, BENCHMARKS, LABELS, saved=saved, **asked)
            return got, {(r["agent"], view): r[view]["axes"]["Memory"]["resolved"] for r in got["rows"] for view in board.TASKS}
        halves = dict.fromkeys(((agent, view) for agent in ("codex", "goose") for view in board.TASKS), .5)
        for tasks in board.TASKS:
            # nothing saved, or the 1 each cell shows saved as it is: the same for either row, in either view
            got, shown = rates(function="matrix", tasks=tasks)
            self.assertEqual(shown, halves, tasks)
            self.assertEqual({c["weight"] for b in got["weights"]["benchmarks"] for c in b["cells"].values()}, {1})
            self.assertEqual(rates({"two": {"Memory": 1}, "three": {"Memory": 1}}, function="matrix", tasks=tasks)[1], halves, tasks)
            # counts stays each task once, a row's own in the every-task view
            self.assertEqual(rates(tasks=tasks)[1], {**halves, ("codex", "every"): .9}, tasks)
        # a benchmark only codex ran is in the every-task matrix, and its weight counts there
        got = board.build(jobs + [run("codex", "four", "agent_error")], AGENTS, BENCHMARKS, LABELS, saved={"four": {"Memory": 8}}, function="matrix", tasks="every")
        self.assertEqual((got["weights"]["unused"], [b["key"] for b in got["weights"]["benchmarks"]]), ([], ["four", "three", "two"]))
        self.assertEqual(next(r for r in got["rows"] if r["agent"] == "codex")["every"]["axes"]["Memory"]["resolved"], .1)

    def test_no_shared_task_gives_the_shared_view_no_cell_and_every_task_keeps_them(self):
        jobs = [run("codex", "two", "resolved"), run("goose", "three", "resolved")]
        cells = lambda **asked: [b["key"] for b in board.build(jobs, AGENTS, BENCHMARKS, LABELS, function="matrix", **asked)["weights"]["benchmarks"]]
        self.assertEqual((cells(), cells(rows=[]), cells(tasks="every"), cells(rows=[], tasks="every")), ([], [], ["three", "two"], ["three", "two"]))

    def test_editing_one_cell_leaves_every_other_cell_and_the_other_function_unchanged(self):
        weighting.change(function="matrix", cells=[("one", "Memory", .4), ("two", "Memory", .25)])
        weighting.change(cells=[("three", "Memory", 3)], axes=[("Safety", 2)])
        saved = weighting.load()
        self.assertEqual((saved["function"], saved["weights"], saved["vector"]),
                         ("matrix", {"one": {"Memory": .4}, "two": {"Memory": .25}, "three": {"Memory": 3}}, {"Safety": 2}))
        # no number is 1 again; what is no weight is refused, and nothing is saved
        weighting.change(cells=[("three", "Memory", None)], axes=[("Safety", None)])
        kept = {"one": {"Memory": .4}, "two": {"Memory": .25}}
        self.assertEqual((weighting.load()["weights"], weighting.load()["vector"]), (kept, {}))
        self.assertEqual(build(kept)[0]["weights"]["benchmarks"][2]["cells"], {"Memory": {"weight": 1}})
        for cell in (("one", "Speed", 1), ("one", "Memory", -1), ("one", "Memory", float("nan")), ("one", "Memory", True), ("", "Memory", 1)):
            self.assertRaises(ValueError, weighting.change, cells=[cell])
            if cell[0]:
                self.assertRaises(ValueError, weighting.change, axes=[cell[1:]])
        self.assertRaises(ValueError, weighting.change, function="other")
        self.assertEqual((weighting.load()["weights"], weighting.load()["vector"]), (kept, {}))

    def test_each_function_keeps_its_numbers_and_reset_is_the_active_ones(self):
        weighting.change(function="matrix", cells=[("one", "Memory", 3)])
        weighting.change(function="vector", axes=[("Safety", 2)])
        both = {"weights": {"one": {"Memory": 3}}, "vector": {"Safety": 2}}
        for function in ("counts", "matrix", "vector"):
            weighting.change(function=function)
            saved = weighting.load()
            self.assertEqual((saved["function"], {part: saved[part] for part in both}), (function, both))
        weighting.change(reset=True)                     # the vector's
        self.assertEqual({part: weighting.load()[part] for part in both}, dict(both, vector={}))
        weighting.change(function="matrix", axes=[("Safety", 2)], reset=True)
        self.assertEqual({part: weighting.load()[part] for part in both}, {"weights": {}, "vector": {"Safety": 2}})
        # a file this branch wrote before the functions: on is the matrix, off counts
        for on, function in ((True, "matrix"), (False, "counts")):
            weighting.path().write_text(json.dumps({"schema": 1, "on": on, "weights": {"one": {"Memory": 2}}}))
            saved = weighting.load()
            self.assertEqual((saved["function"], saved["weights"], saved["problems"]), (function, {"one": {"Memory": 2}}, []))

    def test_reset_and_normalize_are_refused_under_another_function_than_the_one_shown_and_reset_under_counts(self):
        weighting.change(function="matrix", cells=[("one", "Memory", 7)], axes=[("Memory", 3)])
        weighting.change(function="vector")
        kept = weighting.path().read_text()
        for asked in ({"reset": True}, {"normalize": build({"one": {"Memory": 7}})[0]["weights"]}):
            with self.assertRaisesRegex(ValueError, "now Weight vector"):
                weighting.change(shown="matrix", **asked)
        with self.assertRaisesRegex(ValueError, "Counts has no weights to reset"):
            weighting.change(function="counts", reset=True)
        self.assertEqual(weighting.path().read_text(), kept)
        weighting.change(shown="vector", reset=True)
        self.assertEqual((weighting.load()["weights"], weighting.load()["vector"]), ({"one": {"Memory": 7}}, {}))

    def test_normalize_makes_each_column_sum_to_1_and_changes_no_value_on_any_board(self):
        # goose's run of ``four`` hidden: ``four`` leaves the shared tasks, with a saved weight; ``three`` has none saved
        weighting.change(function="matrix", cells=[("one", "Memory", 3), ("two", "Memory", 1), ("four", "Memory", 2)])
        def read(**asked):
            saved = weighting.load()
            return build(saved["weights"], **asked)
        hidden = {"hide_runs": ("goose-four",)}
        before = [values(read(**asked)[1]) for asked in (hidden, {}, {"tasks": "every"})]
        weighting.change(normalize=read(**hidden)[0]["weights"])
        saved = weighting.load()
        # one, two and three are on the board: 3 + 1 + 1, ``three`` now saved; Safety's one cell is 1 already
        self.assertAlmostEqual(sum(b["cells"]["Memory"]["weight"] for b in read(**hidden)[0]["weights"]["benchmarks"]), 1)
        self.assertAlmostEqual(saved["weights"]["three"]["Memory"], .2)
        self.assertAlmostEqual(saved["weights"]["one"]["Memory"], .6)
        self.assertAlmostEqual(saved["weights"]["four"]["Memory"], .4)
        for was, asked in zip(before, (hidden, {}, {"tasks": "every"})):
            now = values(read(**asked)[1])
            for at in was:
                self.assertAlmostEqual(now[at], was[at], msg=at)
        # emptied after Normalize, a cell is 1
        weighting.change(cells=[("one", "Memory", None)])
        self.assertEqual(read()[0]["weights"]["benchmarks"][1]["cells"]["Memory"], {"weight": 1})
        # a column of zeros cannot sum to 1: left as it is, and named
        weighting.change(cells=[(key, "Memory", 0) for key in KEYS])
        zeros = json.loads(weighting.path().read_text())["weights"]
        matrix = read()[0]["weights"]
        weighting.change(normalize=matrix)
        self.assertEqual((matrix["zero"], json.loads(weighting.path().read_text())["weights"]), (["Memory"], zeros))

    def test_a_benchmark_that_comes_after_normalize_starts_at_1_and_emptying_its_cell_changes_nothing(self):
        weighting.change(function="matrix")
        two = board.build([j for j in JOBS if j.job_id.endswith(("-one", "-two"))], AGENTS, BENCHMARKS, LABELS, function="matrix")
        weighting.change(normalize=two["weights"])
        self.assertEqual(weighting.load()["weights"], {"one": {"Memory": .5, "Safety": 1}, "two": {"Memory": .5}})
        weights = lambda: {b["key"]: b["cells"]["Memory"]["weight"] for b in build(weighting.load()["weights"])[0]["weights"]["benchmarks"]}
        self.assertEqual(weights(), {"four": 1, "one": .5, "three": 1, "two": .5})
        was = memory(weighting.load()["weights"])
        weighting.change(cells=[("three", "Memory", None)])
        self.assertEqual((weights()["three"], memory(weighting.load()["weights"])), (1, was))

    def test_normalize_makes_each_family_of_the_vector_sum_to_1_and_changes_no_overall(self):
        weighting.change(function="vector", axes=[("Memory", 3)])
        def read(**asked):
            return build(function="vector", vector=weighting.load()["vector"], **asked)
        before = [overall(read(**asked)[1]) for asked in ({}, {"hide_axes": ("Safety",)})]
        got = read()[0]
        weighting.change(normalize=got["weights"])
        vector = weighting.load()["vector"]
        self.assertAlmostEqual(sum(vector[a] for a in got["capabilities"]), 1)
        self.assertAlmostEqual(vector["Memory"] / vector["Safety"], 3)
        self.assertEqual(sorted(vector), sorted(labels.AXES))               # the hidden axes too: no share moves when one is shown
        self.assertEqual(weighting.load()["weights"], {})
        for was, asked in zip(before, ({}, {"hide_axes": ("Safety",)})):
            self.assertAlmostEqual(overall(read(**asked)[1]), was)

    def test_normalize_that_cannot_write_its_numbers_keeps_the_file_and_says_so(self):
        # a weight above 0 is never written 0: its benchmark would leave the axis
        weighting.change(function="matrix", cells=[(key, "Memory", value) for key, value in zip(KEYS, (1e308, 1e-310, 1e-310, 0))])
        kept = weighting.path().read_text()
        with self.assertRaisesRegex(ValueError, "too small or too large"):
            weighting.change(normalize=build(weighting.load()["weights"])[0]["weights"])
        self.assertEqual(weighting.path().read_text(), kept)
        weighting.change(cells=[("one", "Safety", 2)])                      # and the next change is still taken
        self.assertEqual(weighting.load()["problems"], [])

    def test_a_weight_with_no_labelled_task_on_its_axis_is_said_and_not_applied(self):
        got, rows = build({"two": {"Safety": 5}, "gone": {"Memory": 2}})
        self.assertEqual(got["weights"]["unused"], [{"benchmark": "gone", "name": "gone", "axis": "Memory", "weight": 2},
                                                    {"benchmark": "two", "name": "Two", "axis": "Safety", "weight": 5}])
        self.assertEqual(got["rows"], build({})[0]["rows"])
        self.assertNotIn("Safety", next(b for b in got["weights"]["benchmarks"] if b["key"] == "two")["cells"])

    def test_weights_change_no_label_and_give_no_task_an_axis(self):
        plain, unweighted = build(function="counts")
        got, rows = build({"two": {"Safety": 5, "Memory": 7}, "one": {"Memory": 0}})
        self.assertEqual((got["n"], got["n_overall"], got["axes"]), (plain["n"], plain["n_overall"], plain["axes"]))
        for agent in ("codex", "goose"):
            self.assertEqual(rows[agent]["coverage"], unweighted[agent]["coverage"])
            for view in board.TASKS:
                for axis in got["axes"]:
                    cell, was = rows[agent][view]["axes"][axis], unweighted[agent][view]["axes"][axis]
                    self.assertEqual((cell["n"], cell["benchmarks"]), (was["n"], was["benchmarks"]), (agent, view, axis))

    def test_a_file_that_does_not_read_is_counts_and_an_entry_that_does_not_is_left_out_alone(self):
        nothing = {"function": "counts", "weights": {}, "vector": {}, "problems": []}
        self.assertEqual(weighting.load(), nothing)
        os.makedirs(weighting.path().parent, exist_ok=True)
        # v0.3.0's scoring.json is another file with another shape: its entries assign axes, and none is read as a weight
        weighting.path().write_text(json.dumps({"schema_version": 2, "axes": {"Memory": [{"benchmark": "one", "weight": 1}]}}))
        self.assertEqual((weighting.load()["function"], weighting.load()["weights"], len(weighting.load()["problems"])), ("counts", {}, 1))
        weighting.path().write_text(json.dumps({"schema": 1, "function": "vector", "weights": {"one": {"Memory": 2, "Speed": 1, "Safety": "3"}, "two": 4},
                                                "vector": {"Memory": 2, "Speed": 1, "Safety": -1}}))
        got = weighting.load()
        self.assertEqual((got["function"], got["weights"], got["vector"], len(got["problems"])), ("vector", {"one": {"Memory": 2}}, {"Memory": 2}, 5))

        # a file with a problem is kept as it is, whatever is asked, until Reset, which names its command and clears both
        damaged = weighting.path().read_text()
        for asked in ({"function": "counts"}, {"cells": [("two", "Memory", 1)]}, {"axes": [("Memory", 1)]}, {"normalize": build({})[0]["weights"]}):
            with self.assertRaisesRegex(ValueError, "nullius leaderboard --reset-weights"):
                weighting.change(**asked)
            self.assertEqual(weighting.path().read_text(), damaged)
        weighting.change(reset=True)
        self.assertEqual(weighting.load(), dict(nothing, function="vector"))
        # a function that is no name is a file that does not read, and Reset recovers it
        weighting.path().write_text('{"schema": 1, "function": []}')
        self.assertEqual((weighting.load()["function"], len(weighting.load()["problems"])), ("counts", 1))
        weighting.change(reset=True)
        self.assertEqual(weighting.load(), nothing)

    def test_changes_made_together_are_all_saved(self):
        writers = [threading.Thread(target=weighting.change, kwargs={"cells": [(f"b{i}", "Memory", i)]}) for i in range(16)]
        for w in writers:
            w.start()
        for w in writers:
            w.join()
        self.assertEqual(weighting.load()["weights"], {f"b{i}": {"Memory": i} for i in range(16)})

    def test_a_benchmark_weighted_0_keeps_its_versions_out_and_huge_weights_give_a_rate(self):
        # ``one`` at two versions would leave Memory with no rate: weighted 0, it counts for nothing, and stays in evidence
        other = run("codex", "one", "agent_error")
        other.identity["benchmark_version"] = "v2"
        other.trials = [trial("one/9", "agent_error", trial_name="codex-one-v2", unit="9", benchmark="one", benchmark_version="v2")]
        other.job_id = "codex-one-v2"
        labelled = dict(LABELS, one=labels.check({"schema": 1, "labels": [{"axes": ["Memory"]}]}, [BENCHMARKS[0], dict(BENCHMARKS[0], _version="v2")]))
        def cell(saved):
            rows = board.build(JOBS + [other], AGENTS, BENCHMARKS + [dict(BENCHMARKS[0], _version="v2")], labelled, saved=saved, function="matrix", tasks="every")["rows"]
            return next(r for r in rows if r["agent"] == "codex")["every"]["axes"]["Memory"]
        self.assertEqual((cell({})["resolved"], len(cell({})["benchmarks"])), (None, 5))
        got = cell({"one": {"Memory": 0}, "two": {"Memory": 1}, "three": {"Memory": 0}, "four": {"Memory": 0}})
        self.assertEqual((got["resolved"], len(got["benchmarks"])), (1, 5))
        self.assertEqual(memory(column(1e308, 1e308, 0, 0)), memory(column(1, 1, 0, 0)))
        weighting.change(function="matrix", cells=[("one", "Memory", 1e308), ("two", "Memory", 1e308), ("three", "Memory", 0), ("four", "Memory", 0)])
        weighting.change(normalize=build(weighting.load()["weights"])[0]["weights"])
        self.assertEqual(weighting.load()["weights"], {"one": {"Memory": .5, "Safety": 1}, "two": {"Memory": .5}, "three": {"Memory": 0}, "four": {"Memory": 0}})


if __name__ == "__main__":
    unittest.main()
