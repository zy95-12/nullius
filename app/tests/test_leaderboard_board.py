"""The board over labelled tasks: the cohort is applied before scoring, only shared tasks rank, a hidden axis leaves
Overall, a hidden run lets another count, and runs set aside are said once per benchmark version."""
import io
import tempfile
import unittest
from contextlib import redirect_stdout
from dataclasses import replace
from datetime import timedelta
from unittest.mock import patch

from tests.test_leaderboard_labels import BENCH, GOOD, run
from nullius.leaderboard import board, cli, labels, projection, weights
from nullius.runs import parse
from nullius.standard.runner import job as records

AGENTS = [{"key": key, "label": key.capitalize(), "company": "Maker", "_version": "1", "_default": "1"} for key in ("codex", "goose", "idle")]
BENCHMARKS = [dict(b, label="Shop") for b in BENCH]


def of(agent, name, outcomes, **options):
    """A finished run of ``shop`` by a catalogue agent."""
    got = run(name, outcomes, **options)
    got.identity = dict(got.identity, agent=agent, model="m")
    return got


def build(jobs, **asked):
    got = board.build(jobs, AGENTS, BENCHMARKS, {"shop": GOOD}, **asked)
    return got, {r["agent"]: r for r in got["rows"]}


def procedure(job, kind, label, reference=""):
    """Use the runner's setup record and the result reader's identity, including a reference-agent choice."""
    other = {"key": "original", "_kind": "upstream", "answerer": kind, "label": label, "agent": reference}
    identity = parse.identity_of({"standard": {**job.identity, "plugged": "original", **records._setup(other)},
                                  "agents": [{"model_name": job.model_name}]}, {})
    return replace(job, agent_name=records.agent_name(other), identity=identity)


class Board(unittest.TestCase):
    def setUp(self):
        # a and c are Shopping and Execution; a and b are Safety; b is no Execution
        self.jobs = [of("codex", "one", {"a": "resolved", "b": "resolved", "c": "agent_error"}),
                     of("goose", "two", {"a": "agent_error", "c": "resolved"})]

    def test_model_only_and_pipeline_runs_are_named_and_kept_apart_from_agents(self):
        jobs = []
        for kind, label in (("model", "Model only"), ("pipeline", "Benchmark pipeline"), ("agent", "Reference agent")):
            jobs.append(procedure(of("original", kind, {"a": "resolved"}), kind, label,
                                  reference="reference" if kind == "agent" else ""))
        # A reference agent and a pipeline at different versions remain distinct rows.
        jobs[-1].identity["benchmark_version"] = "v2"
        got, _ = build(jobs + self.jobs, unchecked="include")
        self.assertEqual({r["name"] for r in got["rows"]},
                         {"Model only · model", "Shop · Benchmark pipeline · model", "Shop · Reference agent · model", "Codex · m", "Goose · m"})
        self.assertTrue(all(r["has_runs"] for r in got["rows"]))
        reference = next(r for r in got["rows"] if r["name"] == "Shop · Reference agent · model")
        self.assertEqual((reference["agent"], reference["version"]), ("setup:agent:shop:reference", "v2"))
        # Two named reference agents, and the same one at another benchmark version, never pool.
        second = procedure(of("original", "second", {"a": "resolved"}), "agent", "Second reference", "second")
        older = procedure(of("original", "older", {"a": "resolved"}), "agent", "Reference agent", "reference")
        expanded, _ = build(jobs + [second, older] + self.jobs, unchecked="include")
        self.assertEqual(len(expanded["rows"]), 7)

    def test_a_model_only_row_is_its_model_whatever_its_benchmark_or_options(self):
        a = procedure(of("original", "one", {"a": "resolved"}), "model", "Model only")
        b = replace(a, identity=dict(a.identity, benchmark="another", benchmark_options={"context": "long"}))
        self.assertEqual(board.row_identity(a), board.row_identity(b))
        self.assertNotEqual(board.row_identity(a), board.row_identity(replace(a, identity=dict(a.identity, model="other"))))

    def test_procedure_rows_name_their_benchmark_and_shorten_unknown_pins(self):
        jobs = [procedure(of("original", k, {"a": "resolved"}), "pipeline", "Benchmark pipeline") for k in ("one", "two")]
        jobs[0].identity["benchmark_version"] = "a" * 40
        jobs[1].identity.update(benchmark="another", benchmark_version="b" * 40)
        got, _ = build(jobs, unchecked="include", tasks="every")
        self.assertEqual({(r["name"], r["version_label"]) for r in got["rows"]},
                         {("Shop · Benchmark pipeline · model", "aaaaaaa"), ("another · Benchmark pipeline · model", "bbbbbbb")})

    def test_named_pipeline_methods_never_pool_their_results(self):
        a = procedure(of("original", "one", {"a": "resolved"}), "pipeline", "Full context", "full-context")
        b = procedure(of("original", "two", {"a": "agent_error"}), "pipeline", "RAG", "rag")
        _, rows = build([a, b])
        self.assertEqual(set(rows), {"setup:pipeline:shop:full-context", "setup:pipeline:shop:rag"})

    def test_a_legacy_procedure_without_answerer_adds_no_row_on_upgrade(self):
        baseline, _ = build(self.jobs)
        for reference in ("", "reference"):
            legacy = procedure(of("original", "legacy", {"a": "resolved"}), "agent", "Reference agent", reference)
            del legacy.identity["setup"]["answerer"]
            got, _ = build(self.jobs + [legacy])
            self.assertEqual(got, baseline)

    def test_rows_rank_on_the_tasks_they_share_and_never_on_their_own(self):
        got, rows = build(self.jobs)
        self.assertEqual((got["tasks"], got["n"]["Safety"], got["n_overall"], len(got["cohort"])), ("shared", 1, {"capabilities": 2, "domains": 2}, 2))
        self.assertEqual((got["never_run"], [(r["agent"], r["rank"]["capabilities"]) for r in got["rows"]]), ("hide", [("codex", 1), ("goose", 1)]))
        self.assertEqual((rows["codex"]["shared"]["axes"]["Safety"]["resolved"], rows["codex"]["every"]["axes"]["Safety"]["n"]), (1, 2))
        # a catalogue agent never run is a row only when asked, and never ranked
        shown, rows = build(self.jobs, never_run="show")
        self.assertEqual([(r["agent"], r["rank"]["capabilities"]) for r in shown["rows"]], [("codex", 1), ("goose", 1), ("idle", None)])
        self.assertEqual((rows["idle"]["shared"], rows["idle"]["has_runs"], rows["idle"]["evaluated"]), (None, False, 0))
        # the field: each axis's average and best over the rows the view scores, the ranked rows, each row against it
        self.assertEqual((shown["ranked"], shown["field"]["Safety"]["resolved"], shown["field"]["Memory"]["mean_score"]),
                         ({"capabilities": 2, "domains": 2}, {"average": .5, "best": 1}, {"average": None, "best": None}))
        self.assertEqual(rows["codex"]["against"]["capabilities"]["resolved"],
                         {"best": {"axis": "Safety", "difference": .5}, "weakest": {"axis": "Execution", "difference": 0}})
        self.assertEqual(rows["idle"]["against"]["capabilities"]["resolved"], {"best": None, "weakest": None})
        said = list(cli._lines(shown, rows["codex"]))
        for line in ("  Capabilities overall: 50% · mean score 50% · 2 shared · rank 1 of 2",
                     "  Capabilities best against the field: Safety +50.0 · mean score Safety +50.0",
                     "  Capabilities weakest against the field: Execution 0.0 · mean score Execution 0.0"):
            self.assertIn(line, said)
        out = io.StringIO()
        with tempfile.TemporaryDirectory() as root, patch.object(cli.parse, "load_all", return_value=[]), patch.object(cli.service, "weigh"), \
                patch.object(cli.service, "document", return_value=dict(shown, notice="", suites=[])), redirect_stdout(out):
            self.assertEqual(cli.main([root]), 0)
        # an axis no row scores has no field
        self.assertIn("  Field average: 50% · mean score 50%\n  Field best: 100% · mean score 100%\n", out.getvalue())
        self.assertIn("Memory: Uses what it was told earlier and kept, and only where it applies\nSafety: ", out.getvalue())
        self.assertRaises(ValueError, build, self.jobs, never_run="all")
        self.assertRaises(ValueError, board.check, self.jobs, AGENTS, never_run="all")
        # an axis no shared task holds has no rate: 0 tasks, never 0%
        self.assertEqual(rows["codex"]["shared"]["axes"]["Memory"], {"n": 0, "resolved": None, "mean_score": None, "benchmarks": []})
        self.assertEqual(build(self.jobs, tasks="every")[0]["tasks"], "every")
        self.assertRaises(ValueError, build, self.jobs, tasks="all")

    def test_the_every_task_view_gives_no_rank_and_orders_evaluated_rows_first_then_by_name(self):
        jobs = [of("codex", "one", {"a": "agent_error"}), of("goose", "two", {"a": "resolved"})]
        self.assertEqual([(r["agent"], r["rank"]["capabilities"]) for r in build(jobs, never_run="show")[0]["rows"]], [("goose", 1), ("codex", 2), ("idle", None)])
        every = build(jobs, tasks="every", never_run="show")[0]
        self.assertEqual([(r["agent"], r["rank"]) for r in every["rows"]],
                         [(agent, {"capabilities": None, "domains": None}) for agent in ("codex", "goose", "idle")])
        self.assertEqual(every["rows"][1]["shared"]["overall"]["capabilities"]["resolved"], 1)      # the shared view is still held

    def test_a_row_is_an_agent_its_version_and_its_model_whatever_its_runs_provider_or_options(self):
        one, two = (of("codex", name, {"a": "resolved", "c": "agent_error"}) for name in ("one", "two"))
        one.identity = dict(one.identity, model="gpt-a", provider="openrouter", backend="container")
        two.identity = dict(two.identity, model="gpt-a", provider="openai", agent_options={"web_tools": "off"}, limits={"timeout": 2.0})
        got = board.build([one, two, *self.jobs[1:]], AGENTS, BENCHMARKS, {"shop": GOOD})
        codex = [r for r in got["rows"] if r["agent"] == "codex"]
        # one row; of its two runs of one benchmark version the most recent counts
        self.assertEqual((len(codex), codex[0]["runs"]), (1, ["one"]))
        self.assertEqual(sorted(r["id"] for r in got["runs"] if r["row"] == codex[0]["key"]), ["one", "two"])
        # another model is another row, which never borrows the first's runs
        newer = replace(two, identity=dict(two.identity, model="gpt-b"))
        split = board.build([one, newer, *self.jobs[1:]], AGENTS, BENCHMARKS, {"shop": GOOD})
        self.assertEqual(sorted((r["name"], tuple(r["runs"])) for r in split["rows"] if r["agent"] == "codex"),
                         [("Codex · gpt-a", ("one",)), ("Codex · gpt-b", ("two",))])
        out = io.StringIO()
        with tempfile.TemporaryDirectory() as root, patch.object(cli.parse, "load_all", return_value=[]), patch.object(cli.service, "weigh"), \
                patch.object(cli.service, "document", return_value=dict(got, notice="")), redirect_stdout(out):
            self.assertEqual(cli.main([root]), 0)
        self.assertEqual(sorted(line.split("\t")[1] for line in out.getvalue().splitlines() if "\t" in line), ["Codex · gpt-a", "Goose · m"])
        # Overall's benchmarks, as each axis's
        self.assertIn("  Capabilities overall: 50% · mean score 50% · 2 shared · rank 1 of 2\n    Shop v1: 50% · mean score 50% · 2 tasks · runs one\n", out.getvalue())

    def test_the_cohort_is_applied_before_anything_is_scored(self):
        alone, rows = build(self.jobs, rows=[next(r["key"] for r in build(self.jobs)[0]["rows"] if r["agent"] == "codex")])
        self.assertEqual((alone["n"]["Safety"], rows["codex"]["shared"]["axes"]["Safety"]["n"], rows["goose"]["shared"]), (2, 2, None))
        self.assertEqual((rows["codex"]["rank"], rows["goose"]["rank"]), ({"capabilities": 1, "domains": 1}, {"capabilities": None, "domains": None}))
        # a row with nothing evaluated leaves no shared task, and no rank
        none, rows = build(self.jobs, rows=[r["key"] for r in build(self.jobs, never_run="show")[0]["rows"]], never_run="show")
        self.assertEqual((none["n_overall"], rows["codex"]["rank"]["capabilities"], rows["codex"]["shared"]["overall"]["capabilities"]["resolved"]),
                         ({"capabilities": 0, "domains": 0}, None, None))
        self.assertRaises(ValueError, build, self.jobs, rows=["nobody"])

    def test_a_run_of_a_version_renamed_since_is_that_versions_row(self):
        agents = [dict(AGENTS[0], was=["0.9"]), *AGENTS[1:]]
        jobs = [of("codex@0.9", "old", {"a": "resolved"}), of("codex@1", "new", {"a": "resolved"})]
        got = board.build(jobs, agents, BENCHMARKS, {"shop": GOOD})
        self.assertEqual([r["version"] for r in got["rows"] if r["agent"] == "codex"], ["1"])

    def test_a_hidden_axis_leaves_overall_and_every_axis_is_shown_by_default(self):
        got, rows = build(self.jobs)
        self.assertEqual((got["hidden"], got["domains"][-1], rows["codex"]["shared"]["axes"]["Software engineering"]["n"]), ([], "Software engineering", 2))
        overall = lambda rows: rows["codex"]["shared"]["overall"]["capabilities"]
        self.assertEqual((overall(rows)["n"], overall(rows)["resolved"]), (2, .5))
        less, rows = build(self.jobs, hide_axes=["Execution"])
        self.assertEqual((overall(rows)["n"], overall(rows)["resolved"], "Execution" in less["axes"]), (1, 1, False))
        # with nothing asked, a row no shown axis can score stays out of the cohort
        self.assertEqual([len(build(self.jobs, hide_axes=["Execution", "Shopping", "Safety", *more])[0]["cohort"]) for more in (["Software engineering"], [])], [0, 2])
        self.assertRaises(ValueError, build, self.jobs, hide_axes=["Speed"])

    def test_a_hidden_run_lets_another_count_and_runs_set_aside_are_said_once_a_version(self):
        jobs = self.jobs + [of("codex", "older", {"a": "agent_error"}, later=-5), of("codex", "oldest", {"a": "agent_error"}, later=-9),
                            of("codex", "next", {"a": "resolved"}, version="v2")]
        got, rows = build(jobs, rows=None)
        self.assertEqual((got["warnings"][-1], got["set_aside"]), ("Shop v1: 2 runs set aside. Hide a run to count another.",
                                                                    [{"benchmark": "shop", "version": "v1", "runs": ["older", "oldest"]}]))
        self.assertEqual((rows["codex"]["runs"], rows["codex"]["warnings"]), (["next", "one"], []))
        self.assertEqual([(r["id"], r["counts"], r["hidden"]) for r in got["runs"] if r["version"] == "shop@v1" and r["row"] == rows["codex"]["key"]],
                         [("older", False, False), ("oldest", False, False), ("one", True, False)])
        hidden, rows = build(jobs, hide_runs=["one"], hide_versions=["shop@v2"])
        self.assertEqual((rows["codex"]["runs"], rows["codex"]["every"]["axes"]["Safety"]["resolved"]), (["older"], 0))
        self.assertEqual(([v["hidden"] for v in hidden["versions"]], hidden["set_aside"][0]["runs"]), ([False, True], ["oldest"]))

    def test_pass3_is_over_the_tasks_or_each_version_that_recorded_three_attempts(self):
        thrice = of("codex", "thrice", {"a": "resolved resolved agent_error", "b": "resolved resolved resolved"})
        view = build([thrice])[1]["codex"]["every"]
        self.assertEqual((view["pass3"], view["evidence"]["pass3"]["Memory"]), ([{"name": "", "value": .5, "n": 2}], []))
        mixed = build([thrice, of("codex", "once", {"a": "resolved"}, version="v2")], unchecked="include")[1]["codex"]["every"]
        self.assertEqual(mixed["pass3"], [{"name": "Shop v1", "value": .5, "n": 2}])

    def test_each_shown_axis_says_what_it_is(self):
        got = build(self.jobs, hide_axes=["Safety"])[0]
        self.assertEqual(got["about"], {a: {"definition": labels.DEFINITIONS[a]} for a in got["axes"]})
        self.assertEqual(("Software engineering" in got["about"], "Safety" in got["about"]), (True, False))

    def test_time_and_cost_are_read_from_each_view_and_familys_own_trials(self):
        sources = {}
        got = board.build(self.jobs, AGENTS, BENCHMARKS, {"shop": GOOD}, metric_sources=sources)
        row = next(r for r in got["rows"] if r["agent"] == "codex")
        self.assertEqual({v: {f: row[v]["metrics"][f]["cost"]["count"] for f in labels.FAMILIES} for v in board.TASKS},
                         {"shared": {"capabilities": 2, "domains": 2}, "every": {"capabilities": 3, "domains": 3}})
        self.assertEqual({v: sorted(sources[row["key"]][v]) for v in sources[row["key"]]}, {"shared": ["capabilities", "domains"], "every": ["capabilities", "domains"]})
        self.assertEqual(got["empty"], "")
        self.assertEqual(board.build(self.jobs, AGENTS, BENCHMARKS, {})["empty"], "No labelled task in the runs shown")

    def test_a_scoring_change_reads_the_tasks_again_only_when_the_jobs_change(self):
        def fresh(jobs, **asked):
            projection._LAST.clear()
            return build(jobs, **asked)[0]
        weighed = {"function": "matrix", "saved": {"shop": {"Safety": 3}}}
        build(self.jobs)
        with patch.object(projection, "_tasks", wraps=projection._tasks) as read:
            for asked in (weighed, {"function": "vector", "vector": {"Safety": 2}}, {}):
                self.assertEqual(build(self.jobs, **asked)[0], fresh(self.jobs, **asked), asked)
                build(self.jobs, **asked)
            self.assertEqual(read.call_count, 3 * len(build(self.jobs)[0]["rows"]))     # each fresh build alone
            read.reset_mock()
            changed = [self.jobs[0], of("goose", "two", {"a": "resolved", "c": "resolved"})]
            got = build(changed, **weighed)[0]
            self.assertEqual(read.call_count, len(got["rows"]))
            self.assertEqual(got, fresh(changed, **weighed))
            self.assertNotEqual(got["rows"], build(self.jobs, **weighed)[0]["rows"])

    def test_a_reused_build_follows_a_trial_changed_in_place_and_the_order_of_the_rows(self):
        def fresh(jobs, **asked):
            projection._LAST.clear()
            return build(jobs, **asked)[0]
        ran = {}
        projection.project({"codex": self.jobs[:1]}, BENCHMARKS, {"shop": GOOD}, trials=ran)
        ran["codex"]["every"]["capabilities"][0].outcome = "agent_error"         # an attempt handed out, changed
        self.assertEqual(build(self.jobs)[0], fresh(self.jobs))
        self.jobs[1].trials.clear()
        self.assertEqual(build(self.jobs)[0], fresh(self.jobs))
        self.jobs[1].identity["benchmark_version"] = "v2"
        self.assertEqual(build(self.jobs)[0], fresh(self.jobs))
        jobs = [of("codex", "one", {"a": "resolved"}), of("goose", "two", {"a": "resolved"})]
        build(jobs)
        self.assertEqual(build(jobs[::-1])[0], fresh(jobs[::-1]))                 # the cohort in the rows' order

    def test_a_reuse_owns_what_it_read_and_lends_none_of_it(self):
        make = lambda: {"r": [of("codex", "one", {"a": "resolved", "b": "resolved"}, c=1)]}
        project = lambda rows, **asked: (projection.project(rows, BENCHMARKS, {"shop": GOOD}, trials=asked.setdefault("ran", {})), asked["ran"])
        def fresh(rows):
            projection._LAST.clear()
            return project(rows)
        lent = project(make())[1]["r"]["every"]["capabilities"][0]               # a trial handed out, then changed
        lent.cost_usd, lent.dir, lent.outcome = 99.0, "/elsewhere", "agent_error"
        self.assertEqual(project(make()), fresh(make()))
        rows, real = make(), projection._base
        def changed_meanwhile(*inputs):                                        # a change after the reuse was missed
            rows["r"][0].trials[0].outcome = "agent_error"
            return real(*inputs)
        projection._LAST.clear()
        with patch.object(projection, "_base", side_effect=changed_meanwhile):
            project(rows)
        self.assertEqual(project(make()), fresh(make()))
        # the caller's list changed during the call: its trials are those it had when the call began
        for probe in (lambda ts: ts.insert(0, replace(ts[0], outcome="infra_error", cost_usd=99.0, dir="/infra")), list.clear):
            rows = make()
            def edited_meanwhile(*inputs, rows=rows, probe=probe):
                probe(rows["r"][0].trials)
                return real(*inputs)
            projection._LAST.clear()
            with patch.object(projection, "_base", side_effect=edited_meanwhile):
                self.assertEqual(project(rows), fresh(make()))
        # a score that is no number is never one that is
        self.assertEqual(project(make()), fresh(make()))
        flag = make()
        next(t for t in flag["r"][0].trials if t.unit == "c").score = True
        self.assertEqual(project(flag), fresh(flag))
        self.assertIn("one: Unsupported score scale", project(flag)[0]["rows"]["r"]["warnings"])

    def test_check_refuses_what_build_does_and_groups_the_runs_once(self):
        keys = [r["key"] for r in build(self.jobs)[0]["rows"]]
        with patch.object(board, "_rows", wraps=board._rows) as grouped:
            board.check(self.jobs, AGENTS, rows=keys)
            build(self.jobs, rows=keys)
            board.check(self.jobs, AGENTS, function="vector")
        self.assertEqual(grouped.call_count, 2)                                 # no row asked: nothing to group
        for asked in ({"function": "other"}, {"tasks": "all"}, {"hide_axes": ["Speed"]}, {"unchecked": "sometimes"}, {"rows": ["nobody"]}):
            with self.assertRaises(ValueError) as built:
                build(self.jobs, **asked)
            with self.assertRaises(ValueError) as checked:
                board.check(self.jobs, AGENTS, **asked)
            self.assertEqual(str(built.exception), str(checked.exception), asked)


class Unsupported(unittest.TestCase):
    """A suite's board: each row's Suite line counts every task of the suite, the members its runs record as
    unsupported for its agent and the tasks it did not measure as misses, apart; outside the suite they count nowhere."""
    SUITE = {"key": "demo", "version": "2026-12", "members": [
        {"id": "shop.retail", "benchmark": "shop", "version": "v1", "dataset": "retail", "units": ["a", "b", "c"]},
        {"id": "desk.all", "benchmark": "desk", "version": "d1", "dataset": "all", "units": ["x", "y"]}]}
    BENCHMARKS = BENCHMARKS + [{"key": "desk", "_version": "d1", "label": "Desk", "datasets": [{"id": "all"}]}]
    LABELS = {"shop": GOOD, "desk": labels.check({"schema": 1, "labels": [{"axes": ["Execution"]}]}, BENCHMARKS)}

    def desk(self, outcomes, agent="codex", name="desk", **identity):
        desk = of(agent, name, {})
        desk.trials = [replace(t, task_name=f"desk/{t.unit}", benchmark="desk", benchmark_version="d1") for t in of(agent, name, outcomes).trials]
        return replace(desk, dataset="all", identity=dict(desk.identity, benchmark="desk", benchmark_version="d1", **identity),
                       suite=self.mark("desk.all", participant=agent))

    def mark(self, member, **more):
        """The record a suite run writes in each member's job (``standard.suite``)."""
        return dict({k: self.SUITE[k] for k in ("key", "version")}, member=member, **more)

    def setUp(self):
        self.jobs = [replace(of("codex", "one", {"a": "resolved", "b": "resolved", "c": "agent_error"}), suite=self.mark("shop.retail", participant="codex")),
                     self.desk({"x": "resolved", "y": "agent_error"}),
                     replace(of("goose", "two", {"a": "resolved", "b": "resolved", "c": "resolved"}),
                             suite=self.mark("shop.retail", participant="goose", unsupported=[{"member": "desk.all", "why": "needs a desktop"}]))]

    def build(self, labels_=None, **asked):
        got = board.build(self.jobs, AGENTS, self.BENCHMARKS, labels_ or self.LABELS, **asked)
        return got, {r["agent"]: r for r in got["rows"] if r["has_runs"]}

    GOOSE = {"n": 5, "resolved": .6, "mean_score": .6, "supported": 3, "unsupported": 2, "unmeasured": 0,
             "adjusted": {"n": 3, "resolved": 1, "mean_score": 1}, "benchmarks": [{"benchmark": "desk", "version": "d1", "name": "Desk d1", "why": "needs a desktop"}]}

    def test_the_suite_line_counts_every_task_with_the_unsupported_ones_apart_and_the_adjusted_rates(self):
        got, rows = self.build(suite=self.SUITE)
        self.assertEqual(rows["goose"]["suite"], self.GOOSE)
        self.assertEqual({k: rows["codex"]["suite"][k] for k in ("n", "resolved", "supported", "unsupported", "unmeasured")},
                         {"n": 5, "resolved": .6, "supported": 5, "unsupported": 0, "unmeasured": 0})
        # the axes compare the measured tasks, as anywhere: Goose's own three, never ranked on the record
        self.assertEqual((rows["goose"]["every"]["overall"]["capabilities"]["n"], rows["goose"]["evaluated"]), (3, 3))
        lines = list(cli._lines(got, rows["goose"]))
        self.assertIn("  Suite: 60% · mean score 60% · 5 tasks · 3 supported · 2 unsupported: Desk d1 (needs a desktop) · 0 unmeasured · rank 1 of 2", lines)
        self.assertIn("  Suite adjusted: 100% · mean score 100% · 3 supported", lines)
        self.assertFalse(any("Suite adjusted" in line for line in cli._lines(got, rows["codex"])))

    def test_an_unsupported_member_whose_pin_is_gone_is_named_by_its_benchmark(self):
        gone = dict(self.SUITE, members=[self.SUITE["members"][0], dict(self.SUITE["members"][1], version="d9")])
        _, rows = self.build(suite=gone)
        self.assertEqual(rows["goose"]["suite"]["benchmarks"], [{"benchmark": "desk", "version": "d9", "name": "Desk d9", "why": "needs a desktop"}])

    def test_hiding_a_version_or_a_run_never_shrinks_the_suite_its_tasks_read_unmeasured(self):
        for hidden in ({"hide_versions": ["desk@d1"]}, {"hide_runs": ["desk"]}):
            got, rows = self.build(suite=self.SUITE, **hidden)
            self.assertEqual({k: rows["codex"]["suite"][k] for k in ("n", "resolved", "supported", "unmeasured")},
                             {"n": 5, "resolved": .4, "supported": 5, "unmeasured": 2}, hidden)
            self.assertEqual(rows["goose"]["suite"], self.GOOSE, hidden)
        # only the versions a run recorded are offered to hide, as on any board
        del self.jobs[1]
        self.assertEqual([v["id"] for v in self.build(suite=self.SUITE)[0]["versions"]], ["shop@v1"])

    def test_the_suite_line_is_the_rows_own_whatever_the_others_measured_the_view_or_the_axes(self):
        self.jobs[1] = self.desk({"x": "setup_error", "y": "setup_error"})             # Codex measured no Desk task
        got, rows = self.build(suite=self.SUITE)
        self.assertEqual(rows["goose"]["suite"], self.GOOSE)
        # Codex fits Desk: its failed setups are misses, of the Suite and of Suite adjusted alike, and still said
        self.assertEqual({k: rows["codex"]["suite"][k] for k in ("resolved", "supported", "unsupported", "unmeasured", "adjusted")},
                         {"resolved": .4, "supported": 5, "unsupported": 0, "unmeasured": 2, "adjusted": {"n": 5, "resolved": .4, "mean_score": .4}})
        self.assertIn("  Suite: 40% · mean score 40% · 5 tasks · 5 supported · 0 unsupported · 2 unmeasured · rank 2 of 2", list(cli._lines(got, rows["codex"])))
        # Desk with no axis, or Execution hidden: the line still counts it
        bare = dict(self.LABELS, desk=labels.check({"schema": 1, "labels": []}, self.BENCHMARKS))
        for asked in ({"labels_": bare, "tasks": "every"}, {"hide_axes": ["Execution"]}):
            got, rows = self.build(suite=self.SUITE, **asked)
            self.assertEqual(rows["goose"]["suite"], self.GOOSE, asked)

    def test_a_suite_s_board_has_one_rank_the_suite_line_s_in_either_view(self):
        self.jobs[1] = self.desk({"x": "resolved", "y": "resolved"})               # Codex: 4 of 5, Goose: 3 of 5
        for view in board.TASKS:
            got, rows = self.build(suite=self.SUITE, tasks=view)
            self.assertEqual([(r["agent"], r["rank"]) for r in got["rows"] if r["has_runs"]],
                             [("codex", {"capabilities": 1, "domains": 1}), ("goose", {"capabilities": 2, "domains": 2})], view)
            self.assertNotIn("heads", got)
        # Overall is the board's own, unranked there: on shared tasks Goose leads it
        got, rows = self.build(suite=self.SUITE)
        self.assertIn("  Capabilities overall: 66.7% · mean score 66.7% · 3 shared", list(cli._lines(got, rows["codex"])))
        # an agent never run is a row only when asked, as on any board
        self.assertEqual((got["never_run"], [r["agent"] for r in got["rows"]]), ("hide", ["codex", "goose"]))
        got, rows = self.build(suite=self.SUITE, never_run="show")
        out = io.StringIO()
        with tempfile.TemporaryDirectory() as root, patch.object(cli.parse, "load_all", return_value=[]), patch.object(cli.service, "weigh"), \
                patch.object(cli.service, "document", return_value=dict(got, notice="", suites=[{"id": got["suite"], "name": "Demo"}])), redirect_stdout(out):
            self.assertEqual(cli.main([root, "--suite", got["suite"], "--never-run", "show"]), 0)
        heads = [line.split("\t") for line in out.getvalue().splitlines() if "\t" in line]
        # the row's figure is the Suite score its rank is of; an agent never run, shown, has neither
        self.assertEqual([(h[0], h[1], h[-1]) for h in heads], [("1", "Codex · m", "80.0%"), ("2", "Goose · m", "60.0%"), ("", "Idle", "–")])
        self.assertEqual([(r["agent"], r["suite"], r["rank"]["capabilities"]) for r in got["rows"] if not r["has_runs"]], [("idle", None, None)])

    def test_a_run_of_the_member_wins_over_a_record_and_a_change_of_the_record_is_read_again(self):
        self.jobs[2] = replace(self.jobs[2], suite=dict(self.jobs[2].suite, unsupported=[]))        # the same runs, another record
        _, rows = self.build(suite=self.SUITE)
        self.assertEqual({k: rows["goose"]["suite"][k] for k in ("resolved", "unsupported", "unmeasured")}, {"resolved": .6, "unsupported": 0, "unmeasured": 2})
        self.jobs[0] = replace(self.jobs[0], suite=dict(self.jobs[0].suite, unsupported=[{"member": "desk.all", "why": "once"}]))
        _, rows = self.build(suite=self.SUITE)                                 # codex ran Desk: its run counts, not the record
        self.assertEqual((rows["codex"]["suite"]["unsupported"], rows["codex"]["suite"]["resolved"]), (0, .6))

    def test_the_suite_is_its_task_list_a_run_of_those_tasks_outside_it_counts_and_no_other_task_does(self):
        # Goose's suite run failed c; a later run of Shop outside the suite, on the suite's tasks and one more, resolved all
        self.jobs[2] = replace(self.jobs[2], trials=of("goose", "two", {"a": "resolved", "b": "resolved", "c": "agent_error", "d": "agent_error"}).trials)
        _, rows = self.build(suite=self.SUITE)
        self.assertEqual((rows["goose"]["suite"]["resolved"], rows["goose"]["evaluated"]), (.4, 3))      # d is no task of the suite
        loose = of("goose", "loose", {"a": "resolved", "b": "resolved", "c": "resolved", "d": "resolved"})
        self.jobs.append(replace(loose, finished_at=self.jobs[2].finished_at + timedelta(hours=1)))
        got, rows = self.build(suite=self.SUITE)
        self.assertEqual((rows["goose"]["suite"], rows["goose"]["runs"]), (self.GOOSE, ["loose"]))
        # another dataset or version of the benchmark is no member: left out whole
        self.jobs.append(replace(of("goose", "three", {"a": "agent_error"}), dataset="other"))
        self.assertEqual(self.build(suite=self.SUITE)[1]["goose"]["suite"], self.GOOSE)
        self.assertNotIn("three", [r["id"] for r in self.build(suite=self.SUITE)[0]["runs"]])

    def test_a_member_run_by_its_own_procedure_is_unsupported_for_the_agent_and_its_run_in_no_row(self):
        # Goose's suite run: Shop by Goose, Desk by Desk's own procedure, recorded unsupported for Goose
        own = self.desk({"x": "resolved", "y": "agent_error"}, agent="original", name="own")
        record = self.mark("desk.all", participant="goose", unsupported=[{"member": "desk.all", "why": "run by its own procedure"}])
        self.jobs[2] = replace(self.jobs[2], launch_id="L", suite=dict(record, member="shop.retail"))
        self.jobs.append(replace(own, launch_id="L", suite=record))
        got, rows = self.build(suite=self.SUITE)
        self.assertEqual(sorted(r["agent"] for r in got["rows"] if r["has_runs"]), ["codex", "goose"])
        said = dict(self.GOOSE, benchmarks=[dict(self.GOOSE["benchmarks"][0], why="run by its own procedure")])
        self.assertEqual((rows["goose"]["runs"], rows["goose"]["suite"]), (["two"], said))
        # alone in the workspace, it is nobody's row, on a suite's board or any
        self.jobs = [self.jobs[-1]]
        self.assertEqual(self.build(suite=self.SUITE)[1], {})
        self.assertEqual(self.build()[1], {})

    def test_declared_procedures_have_rows_without_a_suite_rank_or_unmeasured_misses(self):
        original_jobs = self.jobs
        for kind, label, reference in (("model", "Model only", ""), ("pipeline", "Benchmark pipeline", ""),
                                       ("agent", "Desk reference", "desktop")):
            with self.subTest(kind=kind):
                self.jobs = list(original_jobs)
                own = procedure(self.desk({"x": "resolved", "y": "agent_error"}, agent="original", name="own"),
                                kind, label, reference)
                record = self.mark("desk.all", participant="goose", unsupported=[{"member": "desk.all", "why": "run by its own procedure"}])
                self.jobs[2] = replace(self.jobs[2], suite=dict(record, member="shop.retail"))
                # Another participant's earlier launch ran the same procedure: one row, latest evidence.
                self.jobs.append(replace(own, job_id="previous-own", finished_at=own.finished_at - timedelta(seconds=1),
                                         suite=dict(record, participant="codex")))
                self.jobs.append(replace(own, suite=record))
                for view in ("shared", "every"):
                    got, rows = self.build(suite=self.SUITE, tasks=view)
                    setup = next(r for r in got["rows"] if r["agent"].startswith("setup:"))
                    self.assertEqual(len([r for r in got["rows"] if r["agent"].startswith("setup:")]), 1)
                    self.assertEqual((setup["suite"], setup["rank"], setup["runs"], setup["evaluated"]),
                                     (None, {"capabilities": None, "domains": None}, ["own"], 2))
                    self.assertEqual(setup["every"]["overall"]["capabilities"]["resolved"], .5)
                    self.assertFalse(any(line.startswith("  Suite:") for line in cli._lines(got, setup)))
                    self.assertEqual(rows["goose"]["suite"]["unsupported"], 2)
                    self.assertEqual(rows["goose"]["suite"]["adjusted"]["resolved"], 1)
                    self.assertEqual(rows["codex"]["suite"]["unsupported"], 0)
                # The setup stands on its own outside a suite and is ranked on its evaluated tasks.
                self.jobs = [self.jobs[-1]]
                standalone = self.build()[0]["rows"][0]
                self.assertEqual((standalone["name"], standalone["rank"]["capabilities"]), (setup["name"], 1))

    def test_under_a_suite_a_judge_on_its_own_provider_or_another_backend_is_no_other_row(self):
        # a suite run hands the judge's provider to the members that call a judge alone
        self.jobs[1] = self.desk({"x": "resolved", "y": "agent_error"}, role_providers={"judge": "other"})
        got, rows = self.build(suite=self.SUITE)
        self.assertEqual((sorted(r["agent"] for r in got["rows"] if r["has_runs"]), rows["codex"]["runs"]), (["codex", "goose"], ["desk", "one"]))
        board.check(self.jobs, AGENTS, suite=self.SUITE, benchmarks=self.BENCHMARKS, rows=[rows["codex"]["key"]])       # the key the board gave is one it knows
        self.jobs[1] = self.desk({"x": "resolved", "y": "agent_error"}, backend="container")
        self.assertEqual(sorted(r["agent"] for r in self.build(suite=self.SUITE)[0]["rows"] if r["has_runs"]), ["codex", "goose"])

    def test_outside_a_suite_unsupported_counts_nowhere(self):
        got, _ = self.build()
        rows = [r for r in got["rows"] if r["has_runs"]]
        goose = next(r for r in rows if r["agent"] == "goose")
        self.assertEqual((goose["every"]["overall"]["capabilities"]["n"], goose["suite"]), (3, None))
        self.assertNotIn("unsupported", str(got))


class Formats(unittest.TestCase):
    """The command's numbers are what ``board.js`` prints for the same values."""
    def test_no_value_is_an_en_dash(self):
        self.assertEqual((weights.percent(None), weights.headline(None), weights.amount("cost", None)), ("–", "–", "–"))

    def test_a_headline_always_has_one_decimal(self):
        self.assertEqual((weights.headline(.5), weights.headline(.508), weights.percent(.5)), ("50.0%", "50.8%", "50%"))
        self.assertEqual(weights.headline(1 / 16), "6.3%")                     # a tie up, as toFixed

    def test_a_time_is_minutes_and_seconds_rounded_first(self):
        self.assertEqual([weights.amount("time", v) for v in (311.0788793103448, 119.6, 0)], ["5m 11s", "2m 00s", "0s"])

    def test_a_cost_keeps_two_figures_below_ten_cents(self):
        self.assertEqual([weights.amount("cost", v) for v in (0.05023074137931034, 0.0995, 0.125, 1.234, 0, 0.0042, 0.00004)],
                         ["$0.050", "$0.10", "$0.13", "$1.23", "$0.00", "$0.0042", "<$0.0001"])

    def test_a_count_is_whole_and_a_half_rounds_up(self):
        self.assertEqual([weights.amount(f, v) for f, v in (("steps", 9.666666666666666), ("calls", 10.5), ("steps", 2))], ["10", "11", "2"])

    def test_a_weight_has_three_significant_figures(self):
        self.assertEqual([weights.weight(v) for v in (0.123456, 1, 2.5, 0, 1234, 0.9996)], ["0.123", "1", "2.5", "0", "1230", "1"])


if __name__ == "__main__":
    unittest.main()
