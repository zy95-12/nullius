"""A task's attempts in one job: grouped by task, numbered by start."""

from datetime import datetime, timedelta, timezone
import contextlib
import io
import json
import os
import shutil
import tempfile
import unittest
import unittest.mock

from nullius.compare import cli as compare_cli, comparison
from nullius.runs import attempts, failure_analysis as fa, feasibility, flags_cli, parse
from nullius.standard.runner import job as runner, merge
from tests.test_comparison import job, selected, trial

T0 = datetime(2026, 9, 1, tzinfo=timezone.utc)


# the exception each outcome below is recorded with, as Harbor writes it
EXCEPTION = {"agent_error": "AgentTimeoutError", "rate_limited": "ApiRateLimitError", "setup_error": "EnvironmentSetupError"}


def at(task, name, outcome="resolved", minutes=None, **overrides):
    return trial(task, outcome, trial_name=name, task_name=f"bench/{task}",
                 started_at=None if minutes is None else T0 + timedelta(minutes=minutes),
                 **({"exception_type": EXCEPTION[outcome]} if outcome in EXCEPTION else {}) | overrides)


def tries(task, *outcomes):
    return [at(task, f"{task}__{i}", o, minutes=i) for i, o in enumerate(outcomes)]


class Attempts(unittest.TestCase):
    def test_attempts_are_numbered_by_start_then_name_with_no_start_last(self):
        run = job([at("a", "a__z", minutes=5), at("a", "a__y"), at("a", "a__x", "agent_error", minutes=1),
                   at("a", "a__w")])
        got = attempts.of(run, run.trials[0])
        self.assertEqual([t.trial_name for t in got.trials], ["a__x", "a__z", "a__w", "a__y"])
        self.assertEqual(got.number(run.trials[0]), 2)
        self.assertEqual((got.n, got.n_passed), (4, 3))

    def test_spread_is_the_mean_low_and_high_over_attempts_that_recorded_it(self):
        group = attempts.Attempts((at("a", "a__1", n_input_tokens=100, n_output_tokens=None, dur_total=4.0, dur_agent=None),
                                   at("a", "a__2", n_input_tokens=None, n_output_tokens=None, dur_total=2.0, dur_agent=None),
                                   at("a", "a__3", n_input_tokens=300, n_output_tokens=None, dur_total=None, dur_agent=None)))
        self.assertEqual(group.spread("tokens"), {"mean": 200, "lo": 100, "hi": 300, "n": 2})
        self.assertEqual(group.spread("dur_total"), {"mean": 3.0, "lo": 2.0, "hi": 4.0, "n": 2})
        self.assertIsNone(group.spread("dur_agent"))
        self.assertEqual(set(group.means()), set(attempts.MEANS))

    def test_an_agents_zero_tokens_is_not_captured_and_a_controls_is_real(self):
        group = attempts.Attempts((at("a", "a__1", n_input_tokens=200, n_output_tokens=0),
                                   at("a", "a__2", n_input_tokens=0, n_output_tokens=0),
                                   at("a", "a__3", n_input_tokens=300, n_output_tokens=0)))
        self.assertEqual(group.spread("tokens")["mean"], 250)
        self.assertAlmostEqual(group.spread("tokens", "control")["mean"], 500 / 3)

    def test_an_infra_attempt_is_counted_apart_and_left_out_of_the_means(self):
        group = attempts.Attempts(tuple(tries("a", "resolved", "rate_limited", "failed_verification")))
        self.assertEqual((group.n, group.n_ran, group.n_infra, group.n_passed), (3, 2, 1, 1))
        self.assertEqual(group.rate, .5)
        self.assertEqual(group.spread("dur_total")["n"], 2)
        never = attempts.Attempts(tuple(tries("a", "rate_limited", "setup_error")))
        self.assertEqual((never.n_ran, never.n_infra, never.has_verdicts, never.rate), (0, 2, False, None))
        self.assertIsNone(never.spread("dur_total"))

    def test_an_unknown_outcome_has_no_verdict_but_stays_in_the_count(self):
        self.assertFalse(attempts.Attempts(tuple(tries("a", "unknown", "unknown"))).has_verdicts)
        some = attempts.Attempts(tuple(tries("a", "resolved", "unknown")))
        self.assertEqual((some.has_verdicts, some.n_ran, some.rate), (True, 2, .5))

    def test_a_runs_own_numbers_order_its_attempts_whatever_their_start(self):
        # attempt 2 was rate-limited and retried after attempt 3: it keeps its number
        run = job([at("a", "0001__u0000r1", minutes=0), at("a", "0001__u0000r3", "failed_verification", minutes=1),
                   at("a", "0001__u0000r2", minutes=2)])
        self.assertEqual([t.trial_name for t in attempts.of(run, run.trials[0]).trials],
                         ["0001__u0000r1", "0001__u0000r2", "0001__u0000r3"])
        # names without the run's number (Harbor's), or with one missing: by start
        mixed = job([at("a", "a__zz", minutes=2), at("a", "0001__u0000r1", minutes=1), at("a", "a__aa", minutes=0)])
        self.assertEqual([t.trial_name for t in attempts.of(mixed, mixed.trials[0]).trials], ["a__aa", "0001__u0000r1", "a__zz"])

    def test_a_task_attempted_once_has_no_attempts(self):
        run = job([at("a", "a__1"), at("a", "a__2", "patch_failed_tests"), at("b", "b__1")])
        self.assertIsNone(attempts.of(run, run.trials[2]))
        self.assertEqual(list(attempts.by_task(run)), ["bench/a"])
        self.assertEqual([(t.trial_name, g and g.n) for t, g in attempts.grouped(run)],
                         [("a__1", 2), ("a__2", 2), ("b__1", None)])

    def test_grouped_keeps_each_task_together_where_it_first_appears(self):
        run = job([at("b", "b__2", minutes=4), at("a", "a__1"), at("b", "b__1", minutes=2), at("c", "c__1")])
        self.assertEqual([t.trial_name for t, _ in attempts.grouped(run)], ["b__1", "b__2", "a__1", "c__1"])

    def test_the_same_short_name_in_two_datasets_is_two_tasks(self):
        one = trial("a", trial_name="x", task_name="d1/a")
        two = trial("a", trial_name="y", task_name="d2/a")
        self.assertEqual([g for _, g in attempts.grouped(job([one, two]))], [None, None])

    def test_a_scored_only_task_has_no_pass_count(self):
        run = job([at("a", "a__1", "scored", score=.2), at("a", "a__2", "scored", score=.6), at("a", "a__3", "scored", score=None)])
        group = attempts.of(run, run.trials[0])
        self.assertFalse(group.has_verdicts)
        self.assertEqual((group.n_scored, round(group.mean_score, 3), round(group.rate, 3)), (2, .4, .4))
        crashed = job([at("a", "a__1", "scored", score=1.0), at("a", "a__2", "agent_error")])
        group = attempts.of(crashed, crashed.trials[0])                                          # its score, never 0 passed of 2
        self.assertEqual((group.has_verdicts, group.rate, group.n_scored), (False, 1.0, 1))
        self.assertFalse(attempts.Attempts(tuple(tries("a", "agent_error", "agent_error")), scored_only=True).has_verdicts)
        verified = attempts.Attempts((at("a", "a__1", "resolved"), at("a", "a__2", "failed_verification"), at("a", "a__3", "scored", score=.2)))
        self.assertEqual((verified.has_verdicts, round(verified.rate, 3)), (True, .333))
        mixed = job([at("a", "a__1", "scored"), at("a", "a__2", "patch_failed_tests")])
        self.assertTrue(attempts.of(mixed, mixed.trials[0]).has_verdicts)

    def test_naive_and_aware_starts_order_together(self):
        naive = trial("a", trial_name="n", task_name="t", started_at=datetime(2026, 9, 1, 0, 2))
        aware = trial("a", trial_name="w", task_name="t", started_at=T0 + timedelta(minutes=1))
        self.assertEqual([t.trial_name for t in attempts.ordered([naive, aware])], ["w", "n"])


class TaskIdentity(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = tmp.name

    def written(self, name, units, key="b", version="1", dataset="set", config=True, control=""):
        """A job the runner wrote: one trial per (unit, reward). ``control``: the control it ran, nop or oracle."""
        bench = {"key": key, "family": "agent", "needs": [], "score": {"kind": "pass", "says": "passed"}, "_version": version, "_ref": f"{key}@{version}"}
        where = os.path.join(self.tmp, name)
        os.makedirs(where)
        if config:
            with open(os.path.join(where, "config.json"), "w") as f:
                json.dump({"job_name": name, "runner": "standard", "standard": {"benchmark": key, "benchmark_version": version, "plugged": control or "original", **({"control": {"name": control}} if control else {})},
                           "datasets": [{"name": f"{key}/{dataset}"}]}, f)
        for i, (unit, reward) in enumerate(units):
            runner.write_trial(os.path.join(where, f"{name}-u{i}"), job=name, bench=bench,
                               other={"key": control, "_kind": "control"} if control else {"key": "original", "_kind": "upstream"},
                               model="m", unit=unit, t0=0, t1=1, produce=(0, 1), score={"reward": reward, "detail": {}},
                               exception=None, calls=[], trajectory=None)
        return where

    def test_units_whose_names_collide_stay_two_tasks(self):
        run = parse.parse_job(self.written("job", [("group/1", 1.0), ("group-1", 0.0)]))
        one, two = sorted(run.trials, key=lambda t: t.trial_name)
        self.assertEqual((one.task_name, two.task_name), ("b/group-1", "b/group-1"))      # the display name collides
        self.assertEqual((one.unit, two.unit), ("group/1", "group-1"))
        self.assertNotEqual(one.outcome, two.outcome)
        self.assertEqual([g for _, g in attempts.grouped(run)], [None, None])
        self.assertEqual(parse.shared_tasks([run, run]), {("b", "1", "set", "group/1"), ("b", "1", "set", "group-1")})

    def test_a_merge_forced_over_two_datasets_is_unresolved_and_still_groups_by_unit(self):
        made = merge.merge([self.written("one", [("group/1", 1.0)]), self.written("two", [("group-1", 0.0)], version="2", dataset="other")],
                           os.path.join(self.tmp, "merged"), force=True)
        run, alone = parse.parse_job(made["out"]), parse.parse_job(self.written("alone", [("group-1", 1.0)]))
        self.assertEqual({t.benchmark_version for t in run.trials}, {"1", "2"})          # each trial keeps its own
        self.assertEqual([run.task_id(t) for t in run.trials], [None, None])
        self.assertEqual(parse.shared_tasks([run, alone]), set())                         # not v1/set's group-1
        self.assertEqual([g for _, g in attempts.grouped(run)], [None, None])

    def test_a_forced_merge_is_unresolved_whatever_differed_and_an_ordinary_one_keeps_its_matches(self):
        def shard(name, units, i, **kw):
            where = self.written(name, units, **kw)
            with open(os.path.join(where, "config.json"), "r+") as f:
                cfg = json.load(f)
                cfg["standard"]["shard"] = {"index": i, "of": 2}
                f.seek(0), json.dump(cfg, f), f.truncate()
            return where
        alone = parse.parse_job(self.written("alone", [("0", 1.0), ("6", 1.0)]))
        plain = parse.parse_job(merge.merge([shard("s1", [("0", 1.0)], 1), shard("s2", [("6", 0.0)], 2)], os.path.join(self.tmp, "plain"))["out"])
        self.assertEqual(parse.shared_tasks([plain, alone]), {("b", "1", "set", "0"), ("b", "1", "set", "6")})
        # a trial of another dataset's job, copied in: its record names the benchmark and version, never the dataset
        host, other = shard("h1", [("0", 1.0)], 1), self.written("other", [("6", 1.0)], dataset="other")
        os.rename(os.path.join(other, "other-u0"), os.path.join(host, "other-u0"))
        forced = parse.parse_job(merge.merge([host, shard("h2", [("1", 0.0)], 2)], os.path.join(self.tmp, "forced"), force=True)["out"])
        self.assertEqual(len(forced.trials), 3)
        self.assertEqual(parse.shared_tasks([forced, alone]), set())

    def test_an_empty_unit_or_a_redacted_version_is_unresolved(self):
        empty = [parse.parse_job(self.written(n, [("", 1.0)])) for n in ("e1", "e2")]
        self.assertIsNone(empty[0].trials[0].unit)
        self.assertEqual(parse.shared_tasks(empty), set())
        keyed = [parse.parse_job(self.written(n, [("0", 1.0)], version=v)) for n, v in (("r1", "sk-release01"), ("r2", "sk-release02"))]
        self.assertEqual([run.task_id(run.trials[0]) for run in keyed], [None, None])   # both would read [REDACTED]

    def test_a_tree_with_no_config_is_unresolved(self):
        runs = [parse.parse_job(self.written(key, [("0", 1.0)], key=key, config=False)) for key in ("alpha", "beta")]
        self.assertEqual([run.task_id(run.trials[0]) for run in runs], [None, None])
        self.assertEqual(parse.shared_tasks(runs), set())

    def test_the_same_unit_in_two_datasets_is_two_tasks(self):
        first, second, again = (parse.parse_job(self.written(n, [("0", 1.0)], dataset=d)) for n, d in (("x", "a"), ("y", "b"), ("z", "a")))
        self.assertNotEqual(first.task_id(first.trials[0]), second.task_id(second.trials[0]))
        self.assertEqual(parse.shared_tasks([first, second]), set())
        self.assertEqual(parse.shared_tasks([first, again]), {("b", "1", "a", "0")})

    def test_compare_matches_exact_tasks_and_leaves_an_unresolved_trial_in_its_column(self):
        left = parse.parse_job(self.written("left", [("group/1", 1.0), ("same", 1.0)]))
        right = parse.parse_job(self.written("right", [("group-1", 0.0), ("same", 0.0)]))
        matched = comparison.build(selected(left, right), "matched")
        self.assertEqual((matched.shared_tasks, matched.excluded_trials, [r.task for r in matched.tasks]), (1, (1, 1), ["same"]))
        self.assertEqual(matched.shared_tasks, len(parse.shared_tasks([left, right])))
        whole = compare_cli.document(comparison.build(selected(left, right)))          # what the command and the API print
        self.assertEqual({(r["task"], tuple(r["outcomes"])) for r in whole["tasks"]},
                         {("group/1", ("resolved", None)), ("group-1", (None, "failed_verification")),
                          ("same", ("resolved", "failed_verification"))})
        bare = parse.parse_job(self.written("bare", [("same", 1.0)], config=False))    # unresolved: no config
        alone = comparison.build(selected(left, bare), "matched")
        self.assertEqual((alone.shared_tasks, alone.excluded_trials, alone.tasks), (0, (2, 1), ()))
        rows = comparison.build(selected(bare, bare.__class__(**{**vars(bare), "job_id": "twin"}))).tasks
        self.assertEqual([r.shared for r in rows], [False, False])                     # each in its own column
        flagged = comparison.build(selected(left, right), set_aside=(frozenset(), frozenset({right.trials[0].trial_name})))
        self.assertEqual((flagged.set_aside_trials, len(flagged.jobs[0].trials)), ((0, 1), 2))

    def test_feasibility_never_pairs_two_units_under_one_name(self):
        nop = parse.parse_job(self.written("run-nop", [("group-1", 0.0), ("same", 0.0)], control="nop"))
        oracle = parse.parse_job(self.written("run-oracle", [("group/1", 1.0), ("same", 1.0)], control="oracle"))
        report = feasibility.report(nop, [nop, oracle])
        self.assertEqual([(r.task_base, r.verdict, r.nop.present, r.oracle.present) for r in report.rows],
                         [("group-1", feasibility.MISSING, True, False), ("group/1", feasibility.MISSING, False, True),
                          ("same", feasibility.FEASIBLE, True, True)])

    def test_a_flag_sets_aside_its_unit_alone_and_a_saved_name_applies_to_a_single_unit(self):
        where = self.written("job", [("group/1", 1.0), ("group/1", 1.0), ("group-1", 0.0), ("group-1", 0.0), ("deep/2", 0.0)])
        run = parse.parse_job(where)

        def cli(action, name, task, *argv):
            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()) as err:
                return flags_cli.main([action, self.tmp, name, task, *argv]), err.getvalue()
        self.assertEqual(cli("set", "job", "group-1", "--kind", "flawed", "--category", "c")[0], 0)   # the raw unit, exactly
        view = fa.filtered(run, fa.load(where), ["flawed"])
        self.assertEqual((view.ran, view.solved, view.set_aside), (3, 2, {"flawed": 1}))      # group/1's passes stay
        # a flag saved under a display name: deep/2 alone is shown as deep-2
        fa.update(where, lambda a: a.set_flag("deep-2", "flawed", "c", by="ann"))
        view = fa.filtered(run, fa.load(where), ["flawed"])
        self.assertEqual((view.ran, view.filtered_score, view.set_aside), (2, 1.0, {"flawed": 2}))
        self.assertEqual(fa.slots(run, fa.load(where).flags)[("deep/2",)][0], "deep-2")        # and stays where it is saved
        self.assertEqual(cli("remove", "job", "deep/2")[0], 0)
        self.assertEqual(set(fa.load(where).flags), {"group-1"})
        # a name two units share names neither
        both = parse.parse_job(self.written("both", [("a/b/c", 1.0), ("a-b/c", 0.0)]))
        saved = fa.Analysis()
        saved.set_flag("a-b-c", "flawed", "c", by="ann")
        self.assertEqual((fa.for_job(both, saved).flags, fa.filtered(both, saved, ["flawed"]).ran), ({}, 2))
        self.assertEqual(cli("set", "both", "a-b-c", "--kind", "flawed", "--category", "c"),
                         (flags_cli.EXIT_NOT_FOUND, "'a-b-c' names 2 tasks in both: a-b/c, a/b/c\n"))

    def edit(self, where, name, change):
        """Rewrite one JSON file of a written job."""
        with open(os.path.join(where, name), "r+") as f:
            body = json.load(f)
            change(body)
            f.seek(0), json.dump(body, f), f.truncate()
        return where

    def cli(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            return flags_cli.main([argv[0], self.tmp, *argv[1:]]), out.getvalue(), err.getvalue()

    def test_units_of_a_job_with_an_incomplete_header_stay_apart_and_in_their_job(self):
        left, right = (parse.parse_job(self.edit(self.written(name, units), "config.json", lambda cfg: cfg.pop("standard")))
                       for name, units in (("left", [("group/1", 1.0)]), ("right", [("group-1", 0.0)])))
        self.assertFalse(left.standard)
        matched = comparison.build(selected(left, right), "matched")
        self.assertEqual((matched.shared_tasks, matched.tasks), (len(parse.shared_tasks([left, right])), ()))
        self.assertEqual(sorted(r.task for r in comparison.build(selected(left, right)).tasks), ["group-1", "group/1"])
        bare = parse.parse_job(self.written("bare", [("group/1", 1.0), ("group-1", 0.0)], config=False))
        self.assertEqual([(r.task, r.attempts) for r in comparison.build(selected(bare)).tasks], [("group-1", (1,)), ("group/1", (1,))])
        self.assertEqual(parse.task_ref(left, left.trials[0]).key[:3], (None, left.dir, "left"))   # its own job's key

    def test_one_run_shares_no_unresolved_task_with_itself(self):
        forced = parse.parse_job(self.edit(self.written("forced", [("0", 1.0)]), "config.json",
                                           lambda cfg: cfg["standard"].update(merged_despite=["other"])))
        matched = comparison.build(selected(forced), "matched")
        self.assertEqual((matched.shared_tasks, matched.tasks, matched.excluded_trials), (len(parse.shared_tasks([forced])), (), (1,)))
        self.assertEqual(len(comparison.build(selected(forced)).tasks), 1)           # the whole run keeps its row
        twice = tuple(comparison.SelectedRun(comparison.RunRef(ws, "forced"), forced, ws) for ws in ("one", "two"))
        whole, matched = (comparison.build(twice, cohort) for cohort in ("whole", "matched"))   # through two workspaces
        self.assertEqual(([r.shared for r in whole.tasks], matched.shared_tasks, matched.tasks), ([False, False], 0, ()))
        self.assertEqual(comparison.build(selected(job([trial("a")])), "matched").shared_tasks, 1)   # Harbor: as before
        # a resolved row keeps the key its links were made from
        run = parse.parse_job(self.written("plain", [("0", 1.0)]))
        row = comparison.build(selected(run)).tasks[0]
        self.assertEqual((row.key, row.selector), (("set", "0", (("b", "1", "set", "0"), True)), "78bb4922830cabd5"))

    def test_two_rows_of_one_name_have_two_selectors(self):
        first, second = (parse.parse_job(self.written(n, [("same", 1.0)], version=v)) for n, v in (("v1", "1"), ("v2", "2")))
        rows = comparison.build(selected(first, second)).tasks
        self.assertEqual(([r.task for r in rows], len({r.selector for r in rows})), (["same", "same"], 2))
        self.assertRegex(rows[0].selector, r"^[0-9a-f]{16}$")
        slash = comparison.build(selected(parse.parse_job(self.written("slash", [("/sample", 1.0)])))).tasks[0]
        self.assertEqual((slash.task, "/" in slash.base), ("/sample", False))            # a path takes its base

    def test_an_unmarked_flag_under_a_name_two_units_share_sets_neither_aside(self):
        where = self.written("job", [("group/1", 1.0), ("group-1", 0.0)])
        run = parse.parse_job(where)
        fa.update(where, lambda a: a.set_flag("group-1", "flawed", "c", by="ann"))        # saved before units were told apart
        view = fa.filtered(run, fa.load(where), ["flawed"])
        self.assertEqual((view.ran, view.flagged["flawed"], view.filtered_score), (2, 0, 0.5))
        self.assertEqual(self.cli("set", "job", "group-1", "--kind", "flawed", "--category", "c")[0], 0)
        with open(fa.path(where)) as f:
            self.assertIs(json.load(f)["flags"]["group-1"]["unit"], True)                 # written as a raw unit, and marked
        view = fa.filtered(run, fa.load(where), ["flawed"])
        self.assertEqual((view.ran, view.filtered_score), (1, 1.0))

    def test_a_flag_on_a_unit_whose_name_is_its_own_is_saved_as_a_release_without_marks_reads_it(self):
        where = self.written("job", [("deep/2", 0.0), ("plain", 1.0)])
        run = parse.parse_job(where)
        for unit in ("deep/2", "plain"):
            self.assertEqual(self.cli("set", "job", unit, "--kind", "flawed", "--category", "c")[0], 0)
        records = os.path.join(self.tmp, "flags.json")
        with open(records, "w") as f:
            json.dump([{"task": "deep/2", "kind": "ambiguous", "category": "c"}], f)
        self.assertEqual(self.cli("import", "job", "--from", records)[0], 0)      # kept: a person accepted it
        with open(fa.path(where)) as f:
            flags = json.load(f)["flags"]
        # its display name, and the fields that release's Flag has: one more and it refuses the whole file
        self.assertEqual({k: list(v) for k, v in flags.items()}, dict.fromkeys(("deep-2", "plain"), [
            "kind", "category", "evidence", "task_version", "status", "source", "by", "at", "accepted_by", "accepted_at"]))
        self.assertEqual(fa.filtered(run, fa.load(where), ["flawed"]).set_aside, {"flawed": 2})

    def test_a_units_flag_leaves_a_trial_of_its_name_that_records_no_unit(self):
        where = self.written("job", [("x", 1.0), ("x", 0.0)])
        self.edit(where, "job-u1/result.json", lambda res: res["standard"].pop("unit"))
        run = parse.parse_job(where)
        unit, bare = run.trials
        self.assertEqual((unit.unit, bare.unit, bare.task_base), ("x", None, "x"))
        self.assertNotEqual(parse.task_ref(run, unit).key, parse.task_ref(run, bare).key)
        fa.update(where, lambda a: fa.put_flag(a, run, fa.task_of(unit), "flawed", "c", by="ann"))
        self.assertEqual(set(fa.for_job(run, fa.load(where)).flags), {("x",)})
        view = fa.filtered(run, fa.load(where), ["flawed"])
        self.assertEqual((view.ran, view.solved), (1, 0))                                 # the other trial stays
        with self.assertRaises(fa.FailureAnalysisError):
            fa.put_flag(fa.Analysis(), run, fa.task_of(bare), "flawed", "c", by="ann")

    def test_a_flag_saved_under_a_display_name_keeps_its_version_through_the_command(self):
        where = self.edit(self.written("job", [("deep/2", 0.0)]), "job-u0/result.json", lambda res: res.update(task_checksum="V"))
        fa.update(where, lambda a: a.set_flag("deep-2", "flawed", "c", by="ann", task_version="V"))
        self.assertNotIn("another version", self.cli("list", "job")[1])
        self.assertEqual(self.cli("set", "job", "deep/2", "--kind", "ambiguous", "--category", "c")[0], 0)
        self.assertEqual({k: (f.kind, f.task_version) for k, f in fa.load(where).flags.items()}, {"deep-2": ("ambiguous", "V")})
        fa.update(where, lambda a: a.remove_flag("deep-2"))
        records = os.path.join(self.tmp, "flags.json")
        with open(records, "w") as f:
            json.dump([{"task": "deep-2", "kind": "flawed", "category": "c"}], f)
        self.assertEqual(self.cli("import", "job", "--from", records)[0], 0)
        self.assertEqual({k: (f.task_version, f.unit) for k, f in fa.load(where).flags.items()}, {"deep-2": ("V", False)})

    def test_a_proposal_under_a_shared_name_waits_and_is_removed_by_its_saved_name(self):
        where = self.written("both", [("a/b/c", 1.0), ("a-b/c", 0.0)])
        fa.update(where, lambda a: a.set_flag("a-b-c", "flawed", "c", by="ann", source="import:old"))
        self.assertEqual(self.cli("accept", "both", "--all-pending")[:2], (0, "accepted 0\n"))
        self.assertEqual(fa.load(where).flags["a-b-c"].status, "pending")
        self.assertEqual(self.cli("accept", "both", "a/b/c")[0], flags_cli.EXIT_NOT_FOUND)
        self.assertEqual(self.cli("remove", "both", "a/b/c")[::2], (flags_cli.EXIT_NOT_FOUND, "no flag on a/b/c\n"))
        self.assertEqual(self.cli("remove", "both", "a-b-c")[0], 0)
        self.assertEqual(fa.load(where).flags, {})

    def test_a_copied_flag_goes_to_the_same_unit_never_to_one_of_its_name(self):
        source, target = self.written("source", [("group/1", 0.0)]), self.written("target", [("group/1", 0.0), ("group-1", 0.0)])
        fa.update(source, lambda a: a.set_flag("group-1", "flawed", "c", by="ann"))       # saved under the display name
        self.assertEqual(self.cli("copy", "source", "target")[:2], (0, "copied to target, pending: 1\n"))
        self.assertEqual({k: f.unit for k, f in fa.load(target).flags.items()}, {"group/1": True})
        raw, alias = self.written("raw", [("group-1", 0.0)]), self.written("alias", [("group/1", 0.0)])
        self.assertEqual(self.cli("set", "raw", "group-1", "--kind", "flawed", "--category", "c")[0], 0)
        self.assertEqual(self.cli("copy", "raw", "alias")[1:], ("copied to alias, pending: 0\n", "not in the job: group-1\n"))
        self.assertEqual(fa.load(alias).flags, {})

    def mixed(self, name, checksums=("A", "B")):
        """A job that ran unit x at versions 1 and 2, as a merge leaves it, each trial with its task checksum."""
        where = self.written(name, [("x", 0.0), ("x", 0.0)])
        for i, checksum in enumerate(checksums):
            self.edit(where, f"{name}-u{i}/result.json",
                      lambda res: (res["standard"].update(benchmark_version=str(i + 1)), res.update(task_checksum=checksum)))
        return where

    def checked(self, name, checksum, units=(("x", 0.0),), **kw):
        """A written job whose first trial recorded *checksum*."""
        return self.edit(self.written(name, list(units), **kw), f"{name}-u0/result.json", lambda res: res.update(task_checksum=checksum))

    def test_a_flag_for_one_version_never_reaches_the_other_in_a_job_that_ran_both(self):
        self.checked("source", "A")
        self.assertEqual(self.cli("set", "source", "x", "--kind", "flawed", "--category", "c")[0], 0)
        target = self.mixed("run-agent")
        self.checked("run-nop", "A", [("x", 1.0)], control="nop")
        run = parse.parse_job(target)
        self.assertEqual(len({parse.task_ref(run, t).key for t in run.trials}), 2)       # one unit, one flag, two tasks
        for bring in (("copy", "source", "run-agent"), ("feasibility", "run-agent")):
            self.assertEqual(self.cli(*bring)[1][-11:], "pending: 1\n", bring)
            self.assertEqual(self.cli("accept", "run-agent", "x")[0], 0)
            flags = fa.for_job(run, fa.load(target)).flags
            view = fa.filtered(run, fa.load(target), ["flawed"], fa.flag_versions(run, flags))
            self.assertEqual((flags[("x",)].task_version, view.ran, view.set_aside), ("A", 1, {"flawed": 1}), bring)
            self.assertEqual(self.cli("remove", "run-agent", "x")[0], 0)
        # the later trial's version: still its trial alone, whichever came first
        fa.update(target, lambda a: a.set_flag("x", "flawed", "c", by="ann", task_version="B"))
        flags = fa.for_job(run, fa.load(target)).flags
        view = fa.filtered(run, fa.load(target), ["flawed"], fa.flag_versions(run, flags))
        self.assertEqual((view.ran, view.other_version, self.cli("list", "run-agent")[1].count("another version")), (1, 0, 0))
        # no checksum tells the two apart: the flag would cover both, so it is not brought
        bare = self.mixed("bare-agent", (None, None))
        self.written("bare-nop", [("x", 1.0)], control="nop")
        self.written("loose", [("x", 0.0)])
        self.assertEqual(self.cli("set", "loose", "x", "--kind", "flawed", "--category", "c")[0], 0)
        for bring in (("copy", "loose", "bare-agent"), ("feasibility", "bare-agent")):
            self.assertEqual(self.cli(*bring)[1:], (bring[0] == "copy" and "copied to bare-agent, pending: 0\n" or "imported, pending: 0\n",
                                                   "would also cover another version: x\n"), bring)
        self.assertEqual(fa.load(bare).flags, {})

    def test_a_flag_brought_in_is_on_the_version_its_evidence_ran(self):
        agent = self.written("run-agent", [("x", 0.0), ("x", 0.0)])                       # two attempts at one exact task
        for i, checksum in enumerate("AB"):
            self.edit(agent, f"run-agent-u{i}/result.json", lambda res: res.update(task_checksum=checksum))
        self.checked("run-nop", "B", [("x", 1.0)], control="nop")                         # passed with no work, on B
        self.assertEqual(self.cli("feasibility", "run-agent")[1:], ("imported, pending: 1\n", ""))
        self.assertEqual(fa.load(agent).flags["x"].task_version, "B")
        self.assertEqual(self.cli("remove", "run-agent", "x")[0], 0)
        self.checked("run-oracle", "A", [("x", 0.0)], control="oracle")                   # the two controls: two versions
        self.assertEqual(self.cli("feasibility", "run-agent")[1:], ("imported, pending: 0\n", "controls ran different versions: x\n"))
        # a record made from a trial at A never becomes a flag on B, nor one on both where it names none
        record = {"task": "x", "identity": ["b", "1", "set", "x"], "kind": "flawed", "category": "c"}
        run, later = parse.parse_job(agent), parse.parse_job(self.checked("later", "B"))
        took = lambda job, **more: fa.import_flags(fa.Analysis(), job, [dict(record, **more)], source="import:f", by="ann")
        self.assertEqual((took(later, task_version="A"), took(run), took(run, task_version="A")[0]),
                         (([], ["x"], [], []), ([], [], [], ["x"]), ["x"]))

    def test_a_copied_flag_reaches_only_the_versions_it_covered_in_its_own_job(self):
        source = self.mixed("source")                                                     # v1 at A, v2 at B
        fa.update(source, lambda a: a.set_flag("x", "flawed", "c", by="ann", task_version="A"))
        target = self.checked("target", "A", version="2")                                 # v2, with v1's checksum
        self.assertEqual(self.cli("copy", "source", "target")[1:], ("copied to target, pending: 0\n", "not in the job: x\n"))
        self.assertEqual(fa.load(target).flags, {})
        # a flag that covers no trial of its job any more, its records refreshed to v2 at B: it names nothing
        stale = self.checked("stale", "B", version="2")
        fa.update(stale, lambda a: a.set_flag("x", "flawed", "c", by="ann", task_version="A"))
        self.assertEqual(self.cli("copy", "stale", "target")[1:], ("copied to target, pending: 0\n", "not in the job: x\n"))
        self.assertEqual(fa.load(target).flags, {})

    def test_accept_all_pending_leaves_a_unit_flag_whose_trials_are_gone(self):
        where = self.written("job", [("a", 0.0)])
        fa.update(where, lambda a: a.set_flag("gone/1", "flawed", "c", by="bot", source="import:f", unit=True))
        self.assertEqual(self.cli("accept", "job", "--all-pending")[1], "accepted 0\n")
        self.assertEqual(fa.load(where).flags["gone/1"].status, "pending")

    def test_a_control_on_another_version_leaves_a_proposal_its_own_control_made(self):
        agent = self.checked("run-agent", "A")
        self.checked("run-nop", "A", [("x", 1.0)], control="nop")                         # passed with no work, on v1
        self.checked("run-oracle", "B", [("x", 1.0)], version="2", control="oracle")
        self.assertEqual(self.cli("feasibility", "run-agent")[1:], ("imported, pending: 1\n", ""))
        self.assertEqual({k: f.task_version for k, f in fa.load(agent).flags.items()}, {"x": "A"})

    def test_a_controls_version_is_kept_for_a_job_that_recorded_none(self):
        agent = self.written("run-agent", [("x", 0.0)])                                   # no checksum
        self.checked("run-nop", "A", [("x", 1.0)], control="nop")                         # passed with no work, on A
        self.assertEqual(self.cli("feasibility", "run-agent")[1:], ("imported, pending: 0\n", "not in the job: x\n"))
        self.checked("run-oracle", "B", [("x", 0.0)], control="oracle")                   # the two controls: two versions
        self.assertEqual(self.cli("feasibility", "run-agent")[1:], ("imported, pending: 0\n", "controls ran different versions: x\n"))
        self.assertEqual(fa.load(agent).flags, {})

    def test_a_flag_on_no_single_unit_of_a_standard_job_is_not_copied(self):
        source = self.written("source", [("group/1", 0.0), ("group-1", 0.0)])
        fa.update(source, lambda a: a.set_flag("group-1", "flawed", "c", by="ann"))      # saved before units were told apart
        harbor, target = job([trial("group-1")], dataset="b/set"), fa.Analysis()
        self.assertEqual(fa.copy_flags(fa.load(source), target, parse.parse_job(source), harbor, by="ann"), ([], ["group-1"], [], []))
        self.assertEqual(target.flags, {})
        # a flag whose trial is gone, in a job only its trials tell is standard
        orphan = self.written("orphan", [("x", 0.0), ("y", 0.0)])
        fa.update(orphan, lambda a: a.set_flag("x", "flawed", "c", by="ann"))
        shutil.rmtree(os.path.join(orphan, "orphan-u0"))
        self.edit(orphan, "config.json", lambda cfg: cfg.pop("standard"))
        harbor = job([trial("x")], dataset="b/set")
        self.assertEqual(fa.copy_flags(fa.load(orphan), target, parse.parse_job(orphan), harbor, by="ann"), ([], ["x"], [], []))

    def test_a_record_under_a_name_two_units_share_is_removed_by_that_name(self):
        where = self.written("job", [("group/1", 1.0), ("group-1", 0.0)])
        fa.update(where, lambda a: a.set_flag("group-1", "flawed", "c", by="ann"))       # also the name of a unit
        self.assertEqual(self.cli("remove", "job", "group/1")[0], flags_cli.EXIT_NOT_FOUND)
        self.assertEqual(self.cli("remove", "job", "group-1")[:2], (0, "removed group-1\n"))
        self.assertEqual(fa.load(where).flags, {})

    def test_feasibility_flags_only_the_task_its_control_ran(self):
        agent = self.written("run-agent", [("x", 0.0), ("a/b", 0.0)])
        self.written("run-nop", [("x", 1.0), ("a-b", 1.0)], version="2", control="nop")    # another version, another unit
        self.assertEqual(self.cli("feasibility", "run-agent")[1], "imported, pending: 0\n")
        self.assertEqual(fa.load(agent).flags, {})
        same = self.written("ok-agent", [("a/b", 0.0)])
        self.written("ok-nop", [("a/b", 1.0)], control="nop")
        self.assertEqual(self.cli("feasibility", "ok-agent")[1], "imported, pending: 1\n")
        self.assertEqual({k: (f.unit, f.category) for k, f in fa.load(same).flags.items()}, {"a-b": (False, "unexpected reward")})

    def test_a_report_reads_each_controls_tasks_once(self):
        nop = parse.parse_job(self.written("run-nop", [(str(i), 0.0) for i in range(5)], control="nop"))
        oracle = parse.parse_job(self.written("run-oracle", [(str(i), 1.0) for i in range(5)], control="oracle"))
        with unittest.mock.patch.object(feasibility, "_last_by_task", wraps=feasibility._last_by_task) as read:
            report = feasibility.report(nop, [nop, oracle])
        self.assertEqual((read.call_count, [r.verdict for r in report.rows]), (2, [feasibility.FEASIBLE] * 5))

    def test_a_job_without_units_is_unresolved_and_matches_nothing(self):
        run = job([trial("0")])
        self.assertIsNone(run.task_id(run.trials[0]))
        self.assertEqual(parse.shared_tasks([run, run]), set())


class PassAtK(unittest.TestCase):
    def test_a_timeout_is_a_failure_so_pass_hat_one_is_the_adjusted_rate(self):
        run = job(tries("a", "resolved", "resolved", "resolved") + tries("b", "resolved", "resolved", "agent_error")
                  + tries("c", "agent_error", "agent_error", "agent_error") + tries("d", "unknown", "resolved", "failed_verification"))
        got = attempts.for_job(run)
        self.assertEqual((got["units"], got["attempts"]), (4, 3))
        self.assertAlmostEqual(got["hat"][1], run.adjusted_solve_rate)
        self.assertAlmostEqual(got["hat"][1], (3 + 2 + 0 + 1) / 12)
        self.assertAlmostEqual(got["hat"][3], (1 + 0 + 0 + 0) / 4)
        self.assertAlmostEqual(got["at"][3], (1 + 1 + 0 + 1) / 4)

    def test_nothing_passed_or_failed_has_no_pass_at_k(self):
        self.assertIsNone(attempts.for_job(job(tries("a", "unknown", "unknown"))))
        self.assertIsNone(attempts.for_job(job([at("a", "a__1", "scored", score=.5), at("a", "a__2", "scored", score=.7)])))
        self.assertIsNone(attempts.for_job(job(tries("a", "rate_limited", "rate_limited"))))
        self.assertIsNone(attempts.for_job(job(tries("a", "resolved"))), "one attempt each")


if __name__ == "__main__":
    unittest.main()
