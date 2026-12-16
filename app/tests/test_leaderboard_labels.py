"""Task labels and the projection over them: a bad rule is left out alone, rule order changes nothing, an
unchecked ``tasks`` rule counts only when asked, the most recent run wins, versions never pool, and a graded
task below full score is not resolved."""
import json
import os
import unittest
from unittest import mock
from dataclasses import replace
from datetime import timedelta

from tests.test_comparison import job, trial
from nullius.leaderboard import labels, projection
from nullius.runs import attempts

BENCH = [{"key": "shop", "_version": v, "datasets": [{"id": "retail"}, {"id": "small", "subset_of": "retail"}],
          "units": {"noun": "task", "nouns": "tasks"}} for v in ("v1", "v2")]
RULES = [{"axes": ["Execution"]},
         {"dataset": "retail", "axes": ["Shopping", "Software engineering"]},
         {"dataset": "retail", "checked": ["v1"], "tasks": ["a", "b"], "axes": ["Safety"]},
         {"dataset": "retail", "checked": ["v1"], "tasks": ["b"], "not": ["Execution"]}]
GOOD = labels.check({"schema": 1, "labels": RULES}, BENCH)
# two whole lists holding one question: lite's 1 is full's 7
LISTS = [{"key": "shop", "_version": v, "datasets": [{"id": "full"}, {"id": "lite"}, {"id": "mini", "subset_of": "lite"}, {"id": "other"}],
          "units": {"noun": "task", "nouns": "tasks"}} for v in ("v1", "v2")]
COPY = {"dataset": "lite", "of": "full", "checked": ["v1"], "tasks": [["1", "7"], ["2", "8"]]}


def run(name, outcomes, dataset="retail", version="v1", later=0, **scores):
    """A finished run of ``shop``: a trial per unit and outcome, ``scores`` graded units."""
    own = {"benchmark": "shop", "benchmark_version": version}
    trials = [trial(f"shop/{u}", o, trial_name=f"{name}-{u}-{i}", unit=u, **own) for u, os_ in outcomes.items()
              for i, o in enumerate(os_.split())]
    trials += [trial(f"shop/{u}", "scored", trial_name=f"{name}-{u}", unit=u, score=s, reward=None, **own) for u, s in scores.items()]
    got = job(trials, dataset=dataset, job_id=name)
    got.identity = own
    return replace(got, finished_at=got.finished_at + timedelta(seconds=later))


class Reader(unittest.TestCase):
    def test_a_bad_rule_is_left_out_alone_and_said(self):
        bad = [{"axes": ["Speed"]}, {"dataset": "nowhere", "axes": ["Safety"]}, {"dataset": "small", "axes": ["Safety"]},
               {"axes": ["Safety"], "prefix": "a"}, {"dataset": "retail", "checked": ["v1"], "tasks": [], "axes": ["Safety"]},
               {"dataset": "retail"}, {"dataset": "retail", "tasks": ["a"], "axes": ["Safety"]},
               {"dataset": "retail", "checked": ["v9"], "tasks": ["a"], "axes": ["Safety"]},
               {"checked": ["v1"], "tasks": ["a"], "axes": ["Safety"]}, {"checked": ["v1"], "axes": ["Safety"]}, "Safety"]
        got = labels.check({"schema": 1, "labels": bad + RULES}, BENCH)
        self.assertEqual(got.rules, GOOD.rules)
        self.assertEqual([p.split(":")[0] for p in got.problems], [f"labels[{i}]" for i in range(len(bad))])
        self.assertEqual((labels.check({"schema": 2, "labels": RULES}, BENCH).rules, len(labels.check([], BENCH).problems)), ((), 1))

    def test_a_dataset_that_is_no_name_is_one_bad_rule(self):
        got = labels.check({"schema": 1, "labels": [{"dataset": [], "axes": ["Safety"]}, {"dataset": {}, "axes": ["Safety"]}] + RULES}, BENCH)
        self.assertEqual((got.rules, len(got.problems)), (GOOD.rules, 2))

    def test_a_task_rule_is_read_against_each_version_it_was_checked_at(self):
        moved = [dict(BENCH[0], datasets=[{"id": "retail"}]),
                 dict(BENCH[1], datasets=[{"id": "all"}, {"id": "retail", "subset_of": "all"}])]
        gone = [moved[0], dict(BENCH[1], datasets=[{"id": "all"}])]
        at = lambda bench, v: labels.check({"schema": 1, "labels": [dict(RULES[2], checked=[v])]}, bench)
        self.assertEqual((len(at(moved, "v1").rules), at(moved, "v1").problems), (1, ()))
        self.assertEqual(at(moved, "v2").problems, ("labels[0]: dataset: retail is cut from all; name all, at v2",))
        self.assertEqual(at(gone, "v2").problems, ("labels[0]: dataset: unknown dataset 'retail', at v2",))

    def test_rule_order_changes_no_label(self):
        back = labels.check({"schema": 1, "labels": RULES[::-1]}, BENCH)
        for unit in "abc":
            self.assertEqual(back.axes("v1", "retail", unit), GOOD.axes("v1", "retail", unit))
        self.assertEqual(GOOD.axes("v1", "retail", "b"), {"Shopping", "Software engineering", "Safety"})

    def test_ids_that_may_not_ship_get_dataset_rules_only(self):
        closed = [dict(b, units=dict(b["units"], redistribute=False)) for b in BENCH]
        got = labels.check({"schema": 1, "labels": RULES}, closed)
        self.assertEqual((got.rules, len(got.problems)), (GOOD.rules[:2], 2))
        public = [dict(b, units=dict(b["units"], public_ids="tasks")) for b in closed]
        self.assertEqual(labels.check({"schema": 1, "labels": RULES}, public), GOOD)
        one = [public[0], closed[1]]             # a version without it still names none
        self.assertEqual(len(labels.check({"schema": 1, "labels": RULES}, one).problems), 2)

    def test_the_label_skill_names_only_ids_listed_and_published(self):
        """``public_ids.py``'s verdict, the fetch aside: every named id listed and published, or a refusal that
        names none of them."""
        import importlib.util
        path = os.path.join(os.path.dirname(__file__), "..", "..", ".agents", "skills", "label-benchmark", "scripts", "public_ids.py")
        if not os.path.isfile(path):
            self.skipTest("no label skill in this checkout")
        spec = importlib.util.spec_from_file_location("public_ids", path)
        script = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(script)
        public = [dict(b, units=dict(b["units"], redistribute=False, public_ids="tasks")) for b in BENCH]
        doc = {"schema": 1, "labels": RULES}
        listed, seen = {("v1", "retail"): ["a", "b", "c"]}, {"v1": {"a", "b", "README.md"}}
        self.assertEqual(script.refusals(doc, public, listed, seen), [])
        self.assertEqual(script.refusals(doc, BENCH, {}, {}), [])            # ids that may ship need nothing
        refused = [script.refusals(doc, public, listed, {"v1": {"a"}}),        # b unpublished
                   script.refusals(doc, public, {("v1", "retail"): ["a"]}, seen),  # b unlisted
                   script.refusals(doc, public, {("v1", "retail"): None}, seen),
                   script.refusals(doc, [dict(b, units=dict(b["units"], redistribute=False)) for b in BENCH], listed, seen),
                   script.refusals({"schema": 1, "labels": [dict(RULES[2], tasks="ab")]}, public, listed, seen),
                   script.refusals(doc, [], listed, seen)]
        for got in refused:
            self.assertTrue(got)
            self.assertFalse(any(f"'{t}'" in g or f" {t} " in g for g in got for t in "ab"), got)
        # a map names the ids of both its lists
        closed = [dict(b, units=dict(b["units"], redistribute=False, public_ids="tasks")) for b in LISTS]
        copies, seen = {"schema": 1, "labels": [], "copies": [COPY]}, {"v1": {"1", "2", "7", "8"}}
        both = {("v1", "lite"): ["1", "2"], ("v1", "full"): ["7", "8"]}
        self.assertEqual(script.refusals(copies, closed, both, seen), [])
        self.assertEqual(script.refusals(copies, closed, {**both, ("v1", "full"): ["7"]}, seen), ["v1 full: 1 of 2 ids not listed"])
        self.assertEqual(script.refusals(copies, closed, both, {"v1": {"1", "2", "7"}}), ["v1 full: 1 of 2 ids not published under tasks"])

    def test_a_map_that_does_not_read_is_left_out_alone_and_said(self):
        bad = [dict(COPY, of="lite"), dict(COPY, of="nowhere"), dict(COPY, dataset="mini"), dict(COPY, checked=["v9"]),
               dict(COPY, tasks=[["1", "7"], ["1", "9"]]), dict(COPY, tasks=[["1", "7"], ["3", "7"]]), dict(COPY, tasks=[]),
               dict(COPY, tasks={"1": "7"}), dict(COPY, more=1), dict(COPY, of="other"),
               dict(COPY, dataset="full", of="other"), dict(COPY, dataset="other", of="lite"), "lite"]
        both = dict(COPY, dataset="other", tasks=[["1", "7"]])                 # two lists onto one: no chain
        got = labels.check({"schema": 1, "labels": [], "copies": [COPY, both] + bad + [dict(COPY, checked=["v2"], tasks=[["1", "1"]])]}, LISTS)
        self.assertEqual([(c.dataset, sorted(c.checked)) for c in got.copies], [("lite", ["v1"]), ("other", ["v1"]), ("lite", ["v2"])])
        self.assertEqual([p.split(": ", 1)[1] for p in got.problems], [
            "of: a map onto itself", "dataset: unknown dataset 'nowhere', at v1", "dataset: mini is cut from lite; name lite, at v1",
            "checked: unknown version 'v9'; one of v1, v2", "tasks: a unit of lite mapped twice", "tasks: a unit of full mapped twice",
            "tasks: [unit, its copy's unit] pairs, never empty", "tasks: [unit, its copy's unit] pairs, never empty",
            "checked, dataset, of, tasks, and nothing else", "dataset: lite already has a map at a version",
            "of: a chain of maps; map each onto the last", "of: a chain of maps; map each onto the last", "an object"])
        self.assertEqual([p.split(":")[0] for p in got.problems], [f"copies[{i}]" for i in range(2, len(bad) + 2)])
        closed = [dict(b, units=dict(b["units"], redistribute=False)) for b in LISTS]
        self.assertEqual((labels.check({"schema": 1, "labels": [], "copies": [COPY]}, closed).copies,
                          labels.check({"schema": 1, "labels": [], "copies": [COPY]}, [dict(b, units=dict(b["units"], public_ids="t")) for b in closed]).problems),
                         ((), ()))
        self.assertEqual(labels.check({"schema": 1, "labels": [], "copies": {}}, LISTS).problems,
                         ("{schema: 1, labels: [...], copies?: [...]} and nothing else",))

    def test_a_file_that_does_not_read_labels_nothing(self):
        import tempfile
        with tempfile.TemporaryDirectory() as here:
            with open(os.path.join(here, labels.FILE), "w") as f:
                f.write("{")
            got = labels.load([dict(BENCH[0], _here=here)])["shop"]
            self.assertEqual((got.rules, len(got.problems)), ((), 1))
            with open(os.path.join(here, labels.FILE), "w") as f:
                json.dump({"schema": 1, "labels": RULES}, f)
            self.assertEqual(labels.load([dict(b, _here=here) for b in BENCH])["shop"], GOOD)
            self.assertEqual(labels.load([dict(BENCH[0], _here=here + "/none")])["shop"], labels.Labels())

    def test_the_field_guide_defines_each_axis_in_the_label_skills_words(self):
        root = os.path.join(os.path.dirname(__file__), "..", "..")
        with open(os.path.join(root, "docs", "field-guide.md"), encoding="utf-8") as f:
            section = f.read().split("## Leaderboard axes", 1)[1].split("\n## ", 1)[0]
        rows = {cells[0]: cells for line in section.splitlines() if line.startswith("| ")
                for cells in [[c.strip() for c in line.strip("|").split("|")]]}
        self.assertEqual([a for a in rows if a in labels.AXES], list(labels.AXES))
        with open(os.path.join(root, "app", "nullius", "leaderboard", "definitions.json"), encoding="utf-8") as f:
            said = json.load(f)["axes"]
        self.assertEqual({a: rows[a][2] for a in labels.AXES}, {a: said[a]["definition"] for a in labels.AXES})


class Projection(unittest.TestCase):
    def project(self, rows, **options):
        return projection.project(rows, BENCH, {"shop": GOOD}, **options)

    def test_the_most_recent_run_wins_and_each_other_warns(self):
        old, new = run("old", {"a": "resolved"}), run("new", {"a": "agent_error"}, later=5)
        row = self.project({"r": [old, new, replace(new, job_id="tie")]})["rows"]["r"]
        self.assertEqual((row["runs"], row["every"]["axes"]["Safety"]["resolved"]), (["new"], 0))
        self.assertEqual([w.split(":")[0] for w in row["warnings"]], ["tie", "old"])

    def test_a_cut_joins_its_dataset_and_versions_never_pool(self):
        rows = {"r": [run("whole", {"a": "resolved", "c": "agent_error"}), run("cut", {"a": "agent_error"}, dataset="small", later=5),
                      run("next", {"a": "resolved"}, version="v2")]}
        got = self.project(rows)
        cell = got["rows"]["r"]["every"]["axes"]["Shopping"]
        self.assertEqual([(b["version"], b["n"], b["resolved"]) for b in cell["benchmarks"]], [("v1", 2, 0), ("v2", 1, 1)])
        self.assertEqual(got["rows"]["r"]["warnings"], [])
        # the ids of v1's task rules were not checked at v2: said, and counted only when asked
        self.assertEqual(got["warnings"], ["shop v2: 2 task labels not checked at this version"])
        # a label a rule checked at v2 also gives is not one the board leaves out
        also = labels.check({"schema": 1, "labels": RULES + [{"dataset": "retail", "checked": ["v2"], "tasks": ["a"], "axes": ["Safety"]}]}, BENCH)
        self.assertEqual(projection.project(rows, BENCH, {"shop": also})["warnings"], ["shop v2: 1 task labels not checked at this version"])
        self.assertEqual(got["rows"]["r"]["every"]["axes"]["Safety"]["n"], 1)
        self.assertEqual(self.project(rows, unchecked="include")["rows"]["r"]["every"]["axes"]["Safety"]["n"], 2)

    def test_a_graded_task_below_full_score_is_not_resolved(self):
        cell = self.project({"r": [run("g", {}, a=1.0, b=.5)]})["rows"]["r"]["every"]["axes"]["Shopping"]
        self.assertEqual((cell["n"], cell["resolved"], cell["mean_score"]), (2, .5, .75))
        crashed = self.project({"r": [run("g", {"a": "agent_error"}, a=.8)]})["rows"]["r"]["every"]["axes"]["Shopping"]
        self.assertEqual((crashed["resolved"], crashed["mean_score"]), (0, .4))
        odd = self.project({"r": [run("g", {}, a=7)]})["rows"]["r"]
        self.assertEqual((odd["runs"], odd["warnings"]), (["g"], ["g: Unsupported score scale"]))
        # too large for a float, and a recent cut's bad grade: unavailable, the older run's score never stands in
        rows = {"r": [run("whole", {}, a=1.0), run("cut", {}, dataset="small", later=5, a=10**400)]}
        row = self.project(rows)["rows"]["r"]
        self.assertEqual((row["runs"], row["warnings"], row["every"]["axes"]["Shopping"]["n"]),
                         (["cut", "whole"], ["cut: Unsupported score scale"], 0))

    def test_rows_are_compared_on_the_tasks_they_all_evaluated(self):
        rows = {"one": [run("one", {"a": "resolved", "b": "resolved", "c": "api_error"})],
                "two": [run("two", {"a": "agent_error", "c": "resolved"})], "idle": []}
        got = self.project(rows, listings={("shop", "v1", "retail"): ["a", "b", "c", "d"]})
        self.assertEqual((got["cohort"], got["n"]["Shopping"], got["n"]["Execution"], got["rows"]["idle"]["shared"]), (["one", "two"], 1, 1, None))
        self.assertEqual([got["rows"][k]["shared"]["axes"]["Safety"]["resolved"] for k in ("one", "two")], [1, 0])
        self.assertEqual(got["rows"]["one"]["coverage"]["Execution"], {"evaluated": 1, "labelled": 3})
        self.assertEqual(got["rows"]["one"]["shared"]["overall"]["domains"]["n"], 1)
        unlisted = self.project(rows)["rows"]["one"]["coverage"]
        self.assertEqual((unlisted["Shopping"]["labelled"], unlisted["Memory"]["labelled"]), (None, 0))
        self.assertEqual(self.project(rows, cohort=[])["n"]["Shopping"], 0)
        self.assertRaises(ValueError, self.project, rows, cohort=["nobody"])
        # an axis not shown leaves Overall
        self.assertEqual(self.project(rows, axes=["Safety"])["rows"]["one"]["every"]["overall"]["domains"]["n"], 0)

    def test_pass_k_is_attempts_own_and_in_no_axis(self):
        again = run("again", {"a": "resolved resolved agent_error", "b": "resolved resolved resolved"})
        view = self.project({"r": [again]})["rows"]["r"]["every"]
        self.assertEqual(view["pass_k"], {"all": attempts.for_job(again), "benchmarks": [
            {"benchmark": "shop", "version": "v1", "pass_k": attempts.for_job(again)}]})
        self.assertEqual((view["evidence"]["pass_k"]["Safety"]["all"]["hat"][3], "pass_k" in view["axes"]["Safety"]), (.5, False))
        self.assertAlmostEqual(view["axes"]["Safety"]["resolved"], 5 / 6)

    def test_pass_k_reads_only_the_tasks_their_own_run_scores_for_it(self):
        graded = run("g", {"b": "agent_error agent_error"}, a=.5)
        graded.trials = [replace(t, reward=None) for t in graded.trials]
        self.assertEqual((self.project({"r": [graded]})["rows"]["r"]["every"]["pass_k"], attempts.for_job(graded)),
                         ({"all": None, "benchmarks": []}, None))
        rows = {"r": [run("whole", {"a": "resolved resolved"}), run("cut", {"c": "unknown unknown"}, dataset="small", later=5)]}
        self.assertEqual(self.project(rows)["rows"]["r"]["every"]["pass_k"]["all"]["hat"][2], 1)

    def test_two_versions_in_one_cell_leave_it_no_rate_of_its_own(self):
        rows = {"r": [run("one", {"a": "resolved resolved"}), run("two", {"a": "agent_error resolved"}, version="v2")]}
        got = self.project(rows, unchecked="include")
        for view in ("every", "shared"):
            cell = got["rows"]["r"][view]["axes"]["Safety"]
            self.assertEqual((cell["n"], cell["resolved"], cell["mean_score"], [b["resolved"] for b in cell["benchmarks"]]), (2, None, None, [1, .5]))
            for pass_k in (got["rows"]["r"][view]["pass_k"], got["rows"]["r"][view]["evidence"]["pass_k"]["Safety"]):
                self.assertEqual((pass_k["all"], [(b["version"], b["pass_k"]["hat"][2]) for b in pass_k["benchmarks"]]), (None, [("v1", 1), ("v2", 0)]))

    def test_a_merge_and_its_sources_compete_by_recency(self):
        source = run("source", {"a": "resolved"})
        merge = replace(run("merge", {"a": "agent_error"}, later=5), merged_from=["source"])
        row = self.project({"r": [source, merge]})["rows"]["r"]
        self.assertEqual((row["runs"], [w.split(":")[0] for w in row["warnings"]]), (["merge"], ["source"]))
        self.assertEqual(self.project({"r": [source, replace(merge, finished_at=None)]})["rows"]["r"]["runs"], ["source"])

    def test_a_trial_of_another_version_than_its_run_is_not_joined(self):
        odd = run("odd", {"a": "resolved"}, later=5)
        odd.trials = [replace(t, benchmark_version="v2") for t in odd.trials]
        row = self.project({"r": [odd, run("next", {"a": "agent_error"}, version="v2")]})["rows"]["r"]
        self.assertEqual([(b["version"], b["resolved"]) for b in row["every"]["axes"]["Shopping"]["benchmarks"]], [("v2", 0)])
        self.assertEqual(row["warnings"], ["odd: 1 trials record another benchmark version: not joined"])

    def test_coverage_counts_the_selected_runs_versions_whatever_their_trials_record(self):
        legacy = run("legacy", {"a": "resolved"})
        legacy.trials = [replace(t, unit=None) for t in legacy.trials]
        listed = self.project({"r": [legacy]}, listings={("shop", "v1", "retail"): "abcd"})["rows"]["r"]
        self.assertEqual(listed["coverage"]["Shopping"], {"evaluated": 0, "labelled": 4})
        self.assertEqual([w.split(": ")[1] for w in listed["warnings"]], ["1 trials match no task"])
        self.assertEqual(self.project({"r": [legacy]})["rows"]["r"]["coverage"]["Shopping"], {"evaluated": 0, "labelled": None})

    def test_a_recorded_task_its_listing_lacks_leaves_labelled_unknown(self):
        got = self.project({"r": [run("one", {"a": "resolved"})]}, listings={("shop", "v1", "retail"): ["new"]})
        self.assertEqual(got["rows"]["r"]["coverage"]["Safety"], {"evaluated": 1, "labelled": None})
        self.assertEqual(got["warnings"], ["shop v1 retail: 1 recorded tasks are not in its listing"])

    def test_a_missing_listing_leaves_unknown_only_what_its_version_can_label(self):
        rows = {"r": [run("next", {"a": "resolved"}, version="v2")]}
        coverage = lambda **options: self.project(rows, **options)["rows"]["r"]["coverage"]
        self.assertEqual((coverage()["Safety"]["labelled"], coverage()["Shopping"]["labelled"]), (0, None))
        self.assertEqual(coverage(unchecked="include")["Safety"]["labelled"], None)

    def test_a_listing_is_labelled_in_one_pass(self):
        units = [str(i) for i in range(50)] + ["a"]
        with mock.patch.object(labels.Labels, "axes", autospec=True, side_effect=labels.Labels.axes) as axes:
            got = self.project({"r": [run("one", {"a": "resolved"})]}, listings={("shop", "v1", "retail"): units})
        self.assertEqual((axes.call_count, got["rows"]["r"]["coverage"]["Shopping"]["labelled"]), (len(units), 51))

    def test_a_trial_of_another_version_gives_its_run_no_verdict(self):
        foreign = lambda job, unit: [replace(t, benchmark_version="v2") if t.unit == unit else t for t in job.trials]
        odd = run("odd", {"a": "unknown unknown", "b": "resolved"})
        odd.trials = foreign(odd, "b")
        row = self.project({"r": [odd]})["rows"]["r"]
        self.assertEqual((row["every"]["axes"]["Shopping"]["n"], [w.split(": ")[1] for w in row["warnings"]]),
                         (0, ["1 trials record another benchmark version", "no verdict"]))
        graded = run("g", {"b": "agent_error agent_error", "c": "resolved"}, a=.5)
        graded.trials = [replace(t, reward=None if t.unit != "c" else 1) for t in foreign(graded, "c")]
        self.assertEqual(self.project({"r": [graded]})["rows"]["r"]["every"]["pass_k"], {"all": None, "benchmarks": []})

    def test_a_recorded_dataset_its_version_does_not_declare_leaves_labelled_unknown(self):
        got = self.project({"r": [run("old", {"a": "resolved", "b": "resolved"}, dataset="retired")]},
                           listings={("shop", "v1", "retail"): ["x"], ("shop", "v1", "retired"): ["a", "b"]})
        coverage = got["rows"]["r"]["coverage"]
        self.assertEqual((coverage["Execution"], coverage["Shopping"]["labelled"]), ({"evaluated": 2, "labelled": None}, 1))
        self.assertEqual(got["warnings"], ["shop v1 retired: recorded dataset is not in the definition at this version"])

    def test_a_run_with_no_completed_trial_still_records_its_dataset(self):
        listings = {("shop", "v1", "retail"): ["a"]}
        got = self.project({"r": [run("gone", {}, dataset="retired")]}, listings=listings)
        self.assertEqual(got["rows"]["r"]["coverage"]["Execution"], {"evaluated": 0, "labelled": None})
        self.assertEqual(got["warnings"], ["shop v1 retired: recorded dataset is not in the definition at this version"])
        cut = self.project({"r": [run("cancelled", {}, dataset="small")]}, listings=listings)
        self.assertEqual((cut["rows"]["r"]["coverage"]["Execution"], cut["warnings"]), ({"evaluated": 0, "labelled": 1}, []))

    def test_a_version_with_only_infra_attempts_hides_no_pass_k(self):
        rows = {"r": [run("one", {"a": "resolved resolved"}),
                      run("two", {"a": "api_error api_error", "z": "resolved resolved"}, version="v2")]}
        safety = self.project(rows, unchecked="include")["rows"]["r"]["every"]["evidence"]["pass_k"]["Safety"]
        self.assertEqual((safety["all"]["hat"][2], [b["version"] for b in safety["benchmarks"]]), (1, ["v1"]))

    def test_a_bad_grade_on_a_trial_with_no_task_leaves_its_run_unmeasured(self):
        bad = run("bad", {"a": "resolved resolved"}, z=10**400)
        bad.trials = [replace(t, unit=None) if t.unit == "z" else t for t in bad.trials]
        row = self.project({"r": [bad]})["rows"]["r"]
        self.assertEqual((row["every"]["axes"]["Shopping"]["n"], row["every"]["pass_k"]["all"], [w.split(": ")[1] for w in row["warnings"]]),
                         (0, None, ["1 trials match no task", "Unsupported score scale"]))

    def test_a_copy_counts_once_with_its_copys_labels_across_lists_and_rows(self):
        mapped = labels.check({"schema": 1, "copies": [COPY], "labels": [
            {"axes": ["Shopping"]}, {"dataset": "full", "checked": ["v1", "v2"], "tasks": ["7"], "axes": ["Safety"]}]}, LISTS)
        rows = {"both": [run("full", {"7": "agent_error", "9": "resolved"}, dataset="full"), run("lite", {"1": "resolved"}, dataset="mini", later=5)],
                "lite": [run("only", {"1": "agent_error", "3": "resolved"}, dataset="lite")]}
        listings = {("shop", "v1", d): units for d, units in (("full", ["7", "8", "9"]), ("lite", ["1", "2", "3"]), ("other", []))}
        project = lambda labelled: projection.project(rows, LISTS, {"shop": labelled}, listings=listings)
        got = project(mapped)
        both, lite = got["rows"]["both"], got["rows"]["lite"]
        # lite's 1 is full's 7: once, the most recent run's attempt, with 7's labels, and shared with a row that ran lite alone
        self.assertEqual([(c["n"], c["resolved"]) for c in (both["every"]["axes"]["Shopping"], both["every"]["axes"]["Safety"])], [(2, 1), (1, 1)])
        self.assertEqual((got["n"]["Shopping"], [r["shared"]["axes"]["Safety"]["resolved"] for r in (both, lite)]), (1, [1, 0]))
        self.assertEqual([r["coverage"]["Shopping"] for r in (both, lite)], [{"evaluated": 2, "labelled": 4}, {"evaluated": 2, "labelled": 4}])
        self.assertEqual(got["warnings"], [])
        apart = project(labels.check({"schema": 1, "labels": [{"axes": ["Shopping"]}]}, LISTS))["rows"]["both"]
        self.assertEqual((apart["every"]["axes"]["Shopping"]["n"], apart["coverage"]["Shopping"]["labelled"]), (3, 6))
        # at a version no map was checked at, the lists count apart, and that is said
        later = projection.project({"r": [run("next", {"1": "resolved"}, dataset="lite", version="v2"), run("whole", {"7": "resolved"}, dataset="full", version="v2")]},
                                   LISTS, {"shop": mapped})
        self.assertEqual((later["rows"]["r"]["every"]["axes"]["Shopping"]["n"], later["warnings"]),
                         (2, ["shop v2: 2 task copies not checked at this version, counted apart"]))

    def test_a_listing_a_map_disagrees_with_leaves_coverage_unknown(self):
        mapped = labels.check({"schema": 1, "copies": [COPY], "labels": [{"axes": ["Shopping"]}]}, LISTS)
        rows = {"r": [run("lite", {"1": "resolved"}, dataset="lite")]}
        listings = {("shop", "v1", "full"): ["7", "8", "9"], ("shop", "v1", "lite"): ["1", "2", "3"], ("shop", "v1", "other"): []}
        coverage = lambda **changed: projection.project(rows, LISTS, {"shop": mapped}, listings={
            **listings, **{("shop", "v1", d): u for d, u in changed.items()}})
        self.assertEqual((coverage()["rows"]["r"]["coverage"]["Shopping"], coverage()["warnings"]), ({"evaluated": 1, "labelled": 4}, []))
        # lite's own listing lacks the 1 a run recorded: as without a map
        got = coverage(lite=["2", "3"])
        self.assertEqual((got["rows"]["r"]["coverage"]["Shopping"]["labelled"], got["warnings"]),
                         (None, ["shop v1 lite: 1 recorded tasks are not in its listing"]))
        # full's listing lacks 8, the copy of a listed 2
        got = coverage(full=["7", "9"])
        self.assertEqual((got["rows"]["r"]["coverage"]["Shopping"]["labelled"], got["warnings"]),
                         (None, ["shop v1 lite: 1 copies are not in full's listing"]))

    def test_a_copy_its_copys_listing_lacks_leaves_the_copys_axes_unknown_whatever_its_own_listing(self):
        # only full is labelled: lite's own axes are none, so only the copy's can say a listing is wrong
        mapped = labels.check({"schema": 1, "copies": [COPY], "labels": [{"dataset": "full", "axes": ["Shopping"]}]}, LISTS)
        rows = {"r": [run("lite", {"1": "resolved", "2": "resolved"}, dataset="lite")]}

        def project(**listed):
            got = projection.project(rows, LISTS, {"shop": mapped}, listings={
                ("shop", "v1", d): u for d, u in dict({"full": ["7", "8", "9"], "lite": ["1", "2", "3"], "other": []}, **listed).items() if u is not None})
            return got["rows"]["r"]["coverage"]["Shopping"], got["warnings"]
        self.assertEqual(project(), ({"evaluated": 2, "labelled": 3}, []))
        lost = "shop v1 lite: 1 copies are not in full's listing"
        for listed, said in (({"lite": ["2"], "full": ["7"]}, ["shop v1 lite: 1 recorded tasks are not in its listing", lost]),
                             ({"lite": None, "full": ["7"]}, [lost]),
                             ({"full": ["7", "9"]}, [lost])):
            self.assertEqual(project(**listed), ({"evaluated": 2, "labelled": None}, sorted(said)), listed)

    def test_a_map_checked_at_each_version_never_says_its_tasks_count_apart(self):
        each = labels.check({"schema": 1, "labels": [{"axes": ["Shopping"]}], "copies": [COPY, dict(COPY, checked=["v2"])]}, LISTS)
        for version in ("v1", "v2"):
            got = projection.project({"r": [run("lite", {"1": "resolved"}, dataset="lite", version=version),
                                            run("full", {"7": "resolved"}, dataset="full", version=version)]}, LISTS, {"shop": each})
            self.assertEqual((got["rows"]["r"]["every"]["axes"]["Shopping"]["n"], got["warnings"]), (1, []), version)

    def test_a_map_reaches_a_reused_projection_as_a_fresh_one(self):
        rows = {"r": [run("full", {"7": "resolved"}, dataset="full"), run("lite", {"1": "agent_error"}, dataset="lite", later=5)]}
        plain, mapped = (labels.check({"schema": 1, "labels": [{"axes": ["Shopping"]}], **more}, LISTS) for more in ({}, {"copies": [COPY]}))

        listings = {("shop", "v1", "full"): ["9"], ("shop", "v1", "lite"): ["1"], ("shop", "v1", "other"): []}

        def fresh(labelled):
            projection._LAST.clear()
            return projection.project(rows, LISTS, {"shop": labelled}, listings=listings)
        for first, then in ((plain, mapped), (mapped, plain)):
            projection.project(rows, LISTS, {"shop": first}, listings=listings)
            self.assertEqual(projection.project(rows, LISTS, {"shop": then}, listings=listings), fresh(then))
        self.assertEqual(fresh(mapped)["warnings"], ["shop v1 full: 1 recorded tasks are not in its listing",
                                                     "shop v1 lite: 1 copies are not in full's listing"])
        self.assertEqual([fresh(l)["rows"]["r"]["every"]["axes"]["Shopping"]["n"] for l in (plain, mapped)], [2, 1])

    def test_another_rows_version_changes_no_rows_coverage(self):
        rows = {"A": [run("one", {"a": "resolved"})], "B": [run("two", {"a": "resolved"}, version="v2")]}
        got = self.project(rows, cohort=["A"], listings={("shop", "v1", "retail"): ["a"]})["rows"]
        self.assertEqual((got["A"]["coverage"]["Shopping"], got["B"]["coverage"]["Shopping"]["labelled"]), ({"evaluated": 1, "labelled": 1}, None))
