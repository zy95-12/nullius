"""Suites: the entry and its frozen task list, the members' task sets, the recipe compiled into an ordinary run per
member and participant, and the command. No key, no network, no run: the fake benchmarks, pinned by hand."""
from __future__ import annotations

import argparse
import base64
import io
import json
import os
import shutil
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

from nullius.runs import cli as runs_cli, parse
from nullius.standard import cli
from nullius.standard.contract import definitions
from nullius.standard.pages import recipe
from nullius.standard.runner import shard, suites

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures", "standard", "catalogue")
PIN, OTHER_PIN = "a" * 40, "b" * 40
TASKS = [{"benchmark": "fakebench", "version": PIN, "dataset": "all", "task": "good", "axes": ["ignored"]},
         {"benchmark": "fakebench", "version": PIN, "dataset": "all", "task": "wrong"},
         {"benchmark": "fakebench", "version": PIN, "dataset": "more", "task": "slow"},
         {"benchmark": "fakememo", "version": OTHER_PIN, "dataset": "all", "task": "m1"}]


class Scratch(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="nullius-suites-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        patch = mock.patch.dict(os.environ, {"NULLIUS_CATALOGUE": str(self.tmp / "catalogue")})
        patch.start(); self.addCleanup(patch.stop)
        bench = dict(definitions.get("benchmark", "fakebench", ROOT), upstream={"tested": PIN},
                     controls={"nop": {"source": "nullius", "from": "nothing said"}},
                     datasets=[{"id": "all", "units": 4}, {"id": "more", "units": 4}])
        memo = dict(definitions.get("benchmark", "fakememo", ROOT), upstream={"tested": OTHER_PIN})
        # a member whose answers a judge model grades: its check pays, and it needs one more port than Lesser proved
        judged = dict(bench, key="fakejudged", _ref="fakejudged", label="Fake judged", datasets=[{"id": "all", "units": 4}],
                      score=dict(bench["score"], judge={"model": "gpt-4.1", "says": "a model grades the answer"}))
        fake = definitions.get("agent", "fake", ROOT)
        other = dict(fake, key="lesser", _ref="lesser", label="Lesser", offers=[], proven={})
        self.defs = {"benchmark": [bench, memo, judged], "agent": [fake, other], "module": []}

    def suite(self, tasks=TASKS, settings=None, key="demo"):
        folder = self.tmp / "catalogue" / "suites" / key
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "2026-12.json").write_text(json.dumps({"tasks": tasks}))
        (folder / "suite.json").write_text(json.dumps({
            "schema": suites.SCHEMA, "key": key, "label": "Demo", "summary": "Two fakes.", "default": "2026-12",
            "versions": {"2026-12": {"tasks": "2026-12.json", **({"settings": settings} if settings else {})}}}))
        return suites.find(key)

    def mine(self):
        """``suites.load()`` with the bundled suites left out: this test's own, whatever the catalogue bundles."""
        found, bad = suites.load()
        return [s for s in found if s["_here"].startswith(str(self.tmp))], bad

    def recipe(self, **kw):
        s = suites.find(kw.get("benchmark", "demo"))                # every member, said: a launch names what it takes
        return dict({"version": 1, "harness": "standard", "name": "demo-run", "benchmark": "demo", "others": ["fake"], "provider": "openai",
                     "model": "gpt-5-mini", "unsandboxed": True, "where": "local", "datasets": [m["id"] for m in s["members"]] if s else []}, **kw)


class TheEntry(Scratch):
    def test_member_labels_use_only_included_tasks_at_the_pin_with_cuts_copies_and_exclusions(self):
        folder = self.tmp / "labels"
        folder.mkdir()
        b = dict(self.defs["benchmark"][0], _here=str(folder), _version="v1", _ref="fakebench@v1",
                 datasets=[{"id": "all", "units": 4}, {"id": "more", "units": 4}, {"id": "cut", "subset_of": "all", "units": 1}])
        newer = dict(b, _version="v2", _ref="fakebench@v2", upstream={"tested": OTHER_PIN})
        benches = [newer, b]                   # the default comes first; the suite pins the older version by commit
        (folder / "labels.json").write_text(json.dumps({"schema": 1, "labels": [
            {"axes": ["Reasoning", "Health"]},
            {"dataset": "all", "axes": ["Memory"]},
            {"dataset": "more", "axes": ["Execution"]},
            {"dataset": "all", "tasks": ["good"], "checked": ["v1"], "axes": ["Mathematics"], "not": ["Health", "Memory"]},
            {"dataset": "all", "tasks": ["wrong"], "checked": ["v1"], "axes": ["Safety"]},
            {"dataset": "all", "tasks": ["good"], "checked": ["v2"], "axes": ["Travel"]}],
            "copies": [{"dataset": "more", "of": "all", "tasks": [["slow", "good"]], "checked": ["v1"]}]}))
        s = self.suite([TASKS[0], TASKS[2], dict(TASKS[0], dataset="cut")])
        expected = {"capabilities": ["Reasoning"], "domains": ["Mathematics"], "notes": ["Labels not checked at this version"]}
        labelled = suites.member_labels(s, benches)
        self.assertEqual(labelled, {m["id"]: expected for m in s["members"]})
        self.assertEqual({d["id"]: d["labels"] for d in recipe.suite_page(s, benches)["datasets"]}, labelled)
        out = io.StringIO()
        with mock.patch.object(cli, "_all", return_value=({**self.defs, "benchmark": benches}, [])), \
                mock.patch.object(suites, "load", return_value=([s], [])), redirect_stdout(out):
            self.assertEqual(cli.cmd_list(None), 0)
        for m in s["members"]:
            self.assertIn(f"{m['id']} @ {PIN}: 1 task · Capabilities: Reasoning · Domains: Mathematics · {expected['notes'][0]}", out.getvalue())
        # A newer pin has different checked task labels, and its unchecked copy must not borrow the source's labels.
        newer_suite = dict(s, members=[dict(m, version="v2") for m in s["members"]])
        changed = suites.member_labels(newer_suite, benches)
        self.assertEqual(set(changed["fakebench.all"]["domains"]), {"Health", "Travel"})
        self.assertEqual(set(changed["fakebench.more"]["capabilities"]), {"Execution", "Reasoning"})
        self.assertIn("Task copies not checked at this version", changed["fakebench.more"]["notes"])

    def test_missing_unreadable_or_unchecked_member_labels_do_not_fabricate_axes(self):
        folder = self.tmp / "labels"
        folder.mkdir()
        b = dict(self.defs["benchmark"][0], _here=str(folder))
        s = self.suite([TASKS[0]])
        def shown(benches=None):
            return suites.member_labels(s, [b] if benches is None else benches)["fakebench.all"]
        self.assertEqual(shown(), {"capabilities": [], "domains": [], "notes": ["No labels"]})
        path = folder / "labels.json"
        path.write_text("{")
        self.assertEqual(shown(), {"capabilities": [], "domains": [], "notes": ["Some labels could not be read"]})
        path.write_text(json.dumps({"schema": 1, "labels": [{"dataset": "all", "axes": ["Mathematics"]}]}))
        self.assertEqual(shown(), {"capabilities": [], "domains": ["Mathematics"], "notes": []})
        self.assertEqual(shown([dict(b, upstream={"tested": OTHER_PIN})]),
                         {"capabilities": [], "domains": [], "notes": ["Labels unavailable: its pin is gone"]})
        self.assertEqual(shown([dict(b, datasets=[{"id": "more", "units": 4}])])["notes"], ["Labels unavailable: dataset gone"])

    def test_a_selection_file_is_its_members(self):
        s = self.suite()
        self.assertEqual([(m["id"], m["version"], m["units"]) for m in s["members"]],
                         [("fakebench.all", PIN, ["good", "wrong"]), ("fakebench.more", PIN, ["slow"]), ("fakememo.all", OTHER_PIN, ["m1"])])
        self.assertEqual((suites.tasks(s), s["ref"]), (4, "demo"))

    def test_a_bad_entry_is_left_out_and_said(self):
        self.suite([dict(TASKS[0]), dict(TASKS[1], version=OTHER_PIN)])
        self.assertEqual(suites.load(str(self.tmp / "catalogue")), ([], ["suite demo: version 2026-12: 2026-12.json: fakebench is pinned twice"]))
        self.suite(TASKS + [dict(TASKS[3], task=None)])                   # a task has an id
        self.assertEqual(suites.load(str(self.tmp / "catalogue")),
                         ([], ["suite demo: version 2026-12: 2026-12.json: a task names its benchmark, version, dataset and id"]))

    def test_a_task_file_that_is_no_object_is_left_out_and_said(self):
        self.suite()
        for text in ("[]", '"tasks"', "3"):
            (self.tmp / "catalogue" / "suites" / "demo" / "2026-12.json").write_text(text)
            self.assertEqual(suites.load(str(self.tmp / "catalogue")), ([], ["suite demo: version 2026-12: 2026-12.json: no tasks"]), text)

    def test_a_version_is_any_key_a_benchmark_s_version_may_be(self):
        self.suite()
        entry = self.tmp / "catalogue" / "suites" / "demo" / "suite.json"
        for key, bad in (("v2-rc.1", []), ("a@b", ["suite demo: version a@b: a version's key, as a benchmark's"])):
            d = json.loads(entry.read_text())
            entry.write_text(json.dumps(dict(d, default=key, versions={key: next(iter(d["versions"].values()))})))
            self.assertEqual(([x["version"] for x in self.mine()[0]], self.mine()[1]), ([] if bad else [key], bad))

    def test_a_suite_named_as_a_benchmark_is_left_out_and_said(self):
        (self.tmp / "catalogue" / "benchmarks" / "demo").mkdir(parents=True)
        self.assertIsNone(self.suite())
        self.assertEqual(self.mine(), ([], ["suite demo: a benchmark has this key: give the suite another"]))
        self.suite(key="gsm8k")                                           # a bundled benchmark's key
        self.assertIn("suite gsm8k: a benchmark has this key: give the suite another", suites.load()[1])
        self.assertIsNone(suites.find("gsm8k"))

MEMBERS = TASKS[:3] + [{"benchmark": "fakejudged", "version": PIN, "dataset": "all", "task": "good"}]


class ThePlan(Scratch):
    def test_selected_members_keep_their_order_pins_and_tasks_and_do_not_make_others_unsupported(self):
        s = self.suite()
        self.assertIs(suites.select(s), s)
        selected = suites.select(s, ["fakebench.more", "fakebench.all", "fakebench.more"])
        self.assertEqual(selected["members"], s["members"][:2])
        self.assertEqual(suites.tasks(selected), 3)
        p = suites.plan(selected, self.defs, "fake")
        self.assertEqual([r["member"] for r in p["runs"]], ["fakebench.all", "fakebench.more"])
        self.assertEqual(p["unsupported"], [])
        self.assertEqual(len(s["members"]), 3)
        for ids, why in (([], "Choose at least one suite member"), (["gone"], "Unknown suite members: gone"),
                         ("fakebench.all", "Choose suite members by"), ([{}], "Choose suite members by")):
            with self.subTest(ids=ids), self.assertRaisesRegex(suites.Refused, why):
                suites.select(s, ids)

    def test_a_participant_runs_the_members_it_fits_and_the_others_are_unsupported_with_why(self):
        p = suites.plan(self.suite(TASKS), self.defs, "fake")                # a member that takes a Module is unsupported for an agent
        self.assertEqual(([(r["member"], r["benchmark"], r["who"]) for r in p["runs"]], p["word"], p["participant"]),
                         ([("fakebench.all", "fakebench", "fake"), ("fakebench.more", "fakebench", "fake")], "fake", "fake"))
        self.assertEqual(p["unsupported"], [{"member": "fakememo.all", "why": "Fake memory bench takes a Module, and Fake agent is an agent"}])

    def both(self, **lacks):
        """``fake`` with a CLI beside its ACP that takes no MCP server, ``lacks`` as given; the judged member needs MCP
        tools and no workspace."""
        fake = self.defs["agent"][0]
        both = definitions.resolve(dict(fake, start=dict(fake["start"], command=["x", "{prompt}"]), **lacks))
        self.defs["agent"].append({**both, **{k: v for k, v in fake.items() if k.startswith("_")}, "key": "both", "_ref": "both", "label": "Both"})
        self.defs["benchmark"][2] = dict(self.defs["benchmark"][2], needs=["agent.task/v1", "agent.tools/v1"])

    def test_an_agent_with_acp_and_a_cli_takes_one_way_for_the_suite_the_one_named_else_one_that_loses_no_member(self):
        self.both()
        s = self.suite(MEMBERS)
        ran = lambda p: (p["way"], p["ways"], [r["member"] for r in p["runs"]])
        every = ["fakebench.all", "fakebench.more", "fakejudged.all"]
        self.assertEqual(ran(suites.plan(s, self.defs, "both")), ("acp", ["acp"], every))
        p = suites.plan(s, self.defs, "both", way="cli")                     # a way named stays: its members alone
        self.assertEqual(ran(p), ("cli", ["acp"], every[:2]))
        self.assertIn("agent.tools/v1", p["unsupported"][0]["why"])
        self.assertNotIn("way", suites.plan(s, self.defs, "fake"))            # an agent of one way has none to say
        # its ACP drops the workspace: each way runs a member the other does not, the one that runs more is taken
        self.defs["agent"].pop()
        self.both(lacks={"acp": ["agent.workspace/v1"]})
        self.assertEqual(ran(suites.plan(s, self.defs, "both")), ("cli", [], every[:2]))
        self.assertEqual(ran(suites.plan(s, self.defs, "both", way="acp")), ("acp", [], every[2:]))
        # every member runs its own procedure: either way runs them all, ACP first
        own = {k: {"setup": "model"} for k in ("fakebench", "fakejudged")}
        self.defs["benchmark"] = [dict(b, setups={"model": {}}) for b in self.defs["benchmark"]]
        self.assertEqual(ran(suites.plan(self.suite(MEMBERS, settings=own), self.defs, "both")), ("acp", ["acp", "cli"], every))

    def test_a_check_runs_the_members_that_declare_it(self):
        p = suites.plan(self.suite(MEMBERS + [TASKS[3]]), self.defs, "nop")
        self.assertEqual([(r["member"], r["who"]) for r in p["runs"]], [("fakebench.all", "nop"), ("fakebench.more", "nop"), ("fakejudged.all", "nop")])
        self.assertEqual(p["unsupported"], [{"member": "fakememo.all", "why": "Fake memory bench declares no nop control"}])

    def test_a_run_calls_a_judge_or_a_simulator_only_where_its_benchmark_has_one(self):
        bench, judged = self.defs["benchmark"][0], self.defs["benchmark"][2]
        talks = dict(bench, simulator={"model": "gpt-4.1"})
        retired = dict(judged, score=dict(judged["score"], judge=dict(judged["score"]["judge"], retired=True)))
        trial = dict(bench, score=dict(bench["score"], experiment_judge=True))
        for b, who, judge, want in ((bench, "fake", "", []), (judged, "fake", "", ["judge"]), (talks, "fake", "", ["simulator"]),
                                    (talks, "nop", "", []), (retired, "nop", "", []), (retired, "nop", "m", ["judge"]),
                                    (retired, "fake", "", ["judge"]), (trial, "fake", "", []), (trial, "fake", "m", ["judge"])):
            with self.subTest(b=b["key"], who=who, judge=judge):
                self.assertEqual(suites.roles(b, "all", who, judge), want)
        self.assertEqual([r["roles"] for r in suites.plan(self.suite(MEMBERS), self.defs, "fake")["runs"]], [[], [], ["judge"]])
        scoped = dict(bench, simulator={"model": "gpt-4.1", "datasets": ["more"]})   # its user is played on one dataset
        self.assertEqual([suites.roles(scoped, ds, "fake") for ds in ("all", "more")], [[], ["simulator"]])

    def test_a_member_that_takes_no_agent_runs_its_own_procedure_or_is_unsupported_when_it_cannot(self):
        s = self.suite(MEMBERS, settings={"fakejudged": {"setup": "model", "bench_options": {"mode": "x"}}})
        self.defs["benchmark"][2] = dict(self.defs["benchmark"][2], setups={"original": {"providers": ["openai"]}, "model": {}})
        with mock.patch.object(definitions, "setup", lambda b, which, *a: ({"key": which}, "")):
            p = suites.plan(s, self.defs, "fake", model="m")
        self.assertEqual([(r["member"], r["who"], r["bench_options"]) for r in p["runs"]],
                         [("fakebench.all", "fake", {}), ("fakebench.more", "fake", {}), ("fakejudged.all", "model", {"mode": "x"})])
        with mock.patch.object(definitions, "setup", lambda b, which, *a: (None, "no such model")):
            p = suites.plan(s, self.defs, "fake", model="m")                 # as a member the agent does not fit: no refusal
            self.assertEqual(suites.plan(s, self.defs, "fake")["unsupported"], [])   # no model yet: never a reason, the model is asked later
        self.assertEqual(([r["member"] for r in p["runs"]], p["unsupported"]),
                         (["fakebench.all", "fakebench.more"], [{"member": "fakejudged.all", "why": "Fake judged cannot run its own procedure: no such model"}]))

    def test_a_member_s_original_takes_the_paper_s_model_as_the_provider_serves_it_and_runs_it_by_its_paper_name(self):
        s = self.suite(MEMBERS, settings={"fakejudged": {"setup": "original"}})
        self.defs["benchmark"][2] = dict(self.defs["benchmark"][2], setups={"original": {
            "summary": "As published.", "models": ["gpt-4.1-mini"], "default": "gpt-4.1-mini", "providers": {"openai": "", "openrouter": "openai/"}}})
        p = suites.plan(s, self.defs, "fake", model="openai/gpt-4.1-mini", provider="openrouter")
        self.assertEqual([(r["member"], r["who"], r.get("model")) for r in p["runs"]],
                         [("fakebench.all", "fake", None), ("fakebench.more", "fake", None), ("fakejudged.all", "original", "gpt-4.1-mini")])

    def test_on_boat_a_member_whose_tasks_boot_vms_is_unsupported_with_why(self):
        s = self.suite(MEMBERS)
        self.defs["benchmark"][2] = dict(self.defs["benchmark"][2], options={"provider": {"step": "where", "needs": {"vm": {"vm": {"memory_gb": 4}}}}})
        p = suites.plan(s, self.defs, "fake", backend="boat")                # a Boat run of it takes its whole dataset
        self.assertEqual([r["member"] for r in p["runs"]], ["fakebench.all", "fakebench.more"])
        self.assertEqual(p["unsupported"], [{"member": "fakejudged.all", "why": "Fake judged boots a VM for each task: on the boat backend "
                                             "it runs a whole dataset, never a suite's tasks alone"}])
        self.assertEqual(suites.plan(s, self.defs, "fake")["unsupported"], [])

    def test_a_member_the_suite_gives_its_own_procedure_runs_it_whoever_the_agent_or_module_fit_or_not(self):
        self.defs["module"] = [definitions.get("module", "fakemem", ROOT)]
        s = self.suite(TASKS, settings={"fakebench": {"setup": "model"}, "fakememo": {"setup": "original"}})
        with mock.patch.object(definitions, "setup", lambda b, which, *a: ({"key": which}, "")):
            ran = {who: [(r["member"], r["who"]) for r in suites.plan(s, self.defs, who, model="m")["runs"]] for who in ("fake", "fakemem")}
        every = [("fakebench.all", "model"), ("fakebench.more", "model"), ("fakememo.all", "original")]
        self.assertEqual(ran, {"fake": every, "fakemem": every})

    def test_a_member_whose_pin_or_dataset_is_gone_is_unsupported_and_the_rest_run(self):
        s = self.suite(MEMBERS + [TASKS[3]])
        self.defs["benchmark"][0] = dict(self.defs["benchmark"][0], datasets=[{"id": "all", "units": 4}])
        self.defs["benchmark"][1] = dict(self.defs["benchmark"][1], upstream={"tested": "c" * 40})
        del self.defs["benchmark"][2]
        p = suites.plan(s, self.defs, "fake")
        self.assertEqual([r["member"] for r in p["runs"]], ["fakebench.all"])
        self.assertEqual(p["unsupported"], [{"member": "fakebench.more", "why": "dataset gone"}, {"member": "fakejudged.all", "why": "not a standard benchmark"},
                                            {"member": "fakememo.all", "why": "its pin is gone"}])

    def test_an_unknown_participant_a_procedure_and_one_that_runs_no_member_are_refused(self):
        s = self.suite(MEMBERS)
        for who, why in (("nobody", "no agent or Module 'nobody'"), ("model", "runs its own procedure"),
                         ("lesser", "lesser runs no member: fakebench.all: needs agent.task/v1 .*, which Lesser does not offer")):
            with self.subTest(who=who), self.assertRaisesRegex(suites.Refused, why):
                suites.plan(s, self.defs, who)


class TheSuiteRun(Scratch):
    """``run SUITE PARTICIPANT``: an ordinary ``run`` of each member, here, one after the other."""

    def setUp(self):
        super().setUp()
        for p in (mock.patch.object(cli, "_all", lambda: (self.defs, [])),
                  mock.patch.object(cli, "_bench", lambda ref: definitions.find(self.defs["benchmark"], ref)),
                  mock.patch.object(cli, "_other", lambda ref: definitions.find(self.defs["agent"] + self.defs["module"], ref)),
                  mock.patch.object(cli.price_list, "update"), mock.patch.object(cli, "_exit_on_term"), mock.patch.object(cli.settings, "load")):
            p.start(); self.addCleanup(p.stop)
        self.jobs = self.tmp / "jobs"

    def go(self, *words, suite="demo"):
        out = io.StringIO()
        with redirect_stdout(out), mock.patch("sys.stderr", io.StringIO()):
            code = cli.main(["run", suite, *words, "--name", "nightly", "--jobs", str(self.jobs), "--from-run"])
        return code, out.getvalue().splitlines()

    def faked(self, *returns):
        """``run_and_report`` answering each run in turn, and the keywords each was given."""
        seen = []

        def one(bench, other, **kw):
            seen.append(dict(kw, bench=bench["key"], ref=bench["_ref"], other=other["key"]))
            got = returns[len(seen) - 1]
            if isinstance(got, BaseException):
                raise got
            return str(self.jobs / kw["name"]), got
        patch = mock.patch.object(cli.run, "run_and_report", one)
        patch.start(); self.addCleanup(patch.stop)
        return seen

    def config(self, name):
        with open(self.jobs / name / "config.json") as fh:
            return json.load(fh)["standard"]

    def test_member_selection_and_resumption_run_only_the_selected_members(self):
        self.suite()
        self.assertEqual(self.go("nop", "--member", "fakebench.all")[0], 0)
        self.assertEqual([p.name for p in self.jobs.iterdir()], ["nightly__fakebench.all"])
        cfg = self.config("nightly__fakebench.all")
        self.assertEqual(cfg["units_file"]["units"], ["good", "wrong"])
        self.assertEqual(cfg["suite"]["unsupported"], [])
        seen = self.faked(False)
        code, said = self.go("nop", "--member", "fakebench.all")
        self.assertEqual((code, seen), (0, []))
        self.assertIn("its job is there, skipped", said[0])
        code, said = self.go("nop", "--member", "fakebench.more", "--member", "fakebench.all")
        self.assertEqual((code, [x["dataset"] for x in seen]), (0, ["more"]), said)

    def test_invalid_member_selection_is_refused_before_any_run(self):
        self.suite()
        seen = self.faked(False)
        for member in ("", "gone"):
            code, said = self.go("nop", "--member", member)
            self.assertEqual((code, seen), (2, []))
            self.assertIn("Unknown suite members", said[0])
        code, said = self.go("nop", "--member", "fakebench.all", suite="fakebench")
        self.assertEqual((code, seen), (2, []))
        self.assertIn("--member selects members of a suite", said[0])

    def test_each_member_runs_in_turn_a_failed_one_never_stops_the_next_and_the_exit_says_so(self):
        self.suite(MEMBERS)
        seen = self.faked(cli.run.Refused("the endpoint refused"), True, False)
        code, said = self.go("nop")
        self.assertEqual(code, 3, said)
        self.assertEqual([(x["bench"], x["dataset"], x["name"], x["units_file"]["units"]) for x in seen],
                         [("fakebench", "all", "nightly__fakebench.all", ["good", "wrong"]), ("fakebench", "more", "nightly__fakebench.more", ["slow"]),
                          ("fakejudged", "all", "nightly__fakejudged.all", ["good"])])
        self.assertEqual([x for x in said if x.startswith("run ")], ["run 1 of 3: nightly__fakebench.all", "run 2 of 3: nightly__fakebench.more",
                                                                     "run 3 of 3: nightly__fakejudged.all"])
        self.assertEqual(said[-1], "failed: nightly__fakebench.all, nightly__fakebench.more")
        self.faked(False, False, False)
        self.assertEqual(self.go("nop")[0], 0)

    def test_an_interrupt_starts_nothing_more(self):
        self.suite(MEMBERS)
        seen = self.faked(KeyboardInterrupt(), False, False)
        with self.assertRaises(KeyboardInterrupt):
            self.go("nop")
        self.assertEqual(len(seen), 1)

    def test_what_would_change_the_suite_s_tasks_is_refused_before_any_member(self):
        self.suite(MEMBERS)
        seen = self.faked()
        fixes = "a suite fixes each member's tasks and options"
        for words, said in ((["nop", "--set", "first"], f"refused: --set: {fixes}"), (["nop", "--units", "ids.txt"], f"refused: --units: {fixes}"),
                            (["nop", "--bench-option", "mode=x"], f"refused: --bench-option: {fixes}"),
                            (["nop", "--dataset", "fakebench.all"], f"refused: --dataset: {fixes}"),
                            (["model", "--model", "m"], "refused: model: a member runs its own procedure when the suite gives it one: "
                                                        "name an agent, a Module or a check"),
                            (["fake"], "refused: --model: the model the agent or the Module is run with"),
                            (["lesser", "--model", "m"], None)):
            with self.subTest(words=words):
                code, out = self.go(*words)
                self.assertEqual(code, 2, out)
                if said:
                    self.assertEqual(out, [said])
        self.assertEqual(seen, [])
        self.assertFalse(self.jobs.exists())

    def test_an_option_a_run_refuses_is_refused_by_each_member_s_run_in_its_own_words(self):
        self.suite(TASKS[:3])
        code, said = self.go("nop", "--timeout", "score=0")
        self.assertEqual((code, said[-1]), (3, "failed: nightly__fakebench.all, nightly__fakebench.more"), said)
        self.assertEqual(said.count("refused: --timeout score=0: seconds above zero, at most 86400"), 2, said)

    def test_a_limit_and_a_start_are_each_member_s_within_its_tasks(self):
        self.suite(TASKS[:3])
        seen = self.faked(False, False, False, False)
        self.assertEqual(self.go("nop", "--limit", "1")[0], 0)
        self.assertEqual([(x["dataset"], x["limit"], x["units_file"]["units"]) for x in seen], [("all", 1, ["good", "wrong"]), ("more", 1, ["slow"])])
        self.assertEqual(self.go("nop", "--start-with", "1", "--name", "begun")[0], 0)
        self.assertEqual([x["start_with"] for x in seen[2:]], [{"count": 1}] * 2)

    def test_a_task_its_benchmark_no_longer_has_is_said_and_recorded_and_the_member_s_others_run(self):
        self.suite([TASKS[0], dict(TASKS[1], task="gone-task"), dict(TASKS[2], task="wrong")])
        code, said = self.go("nop")
        self.assertEqual(code, 0, said)
        self.assertIn("demo@2026-12 lists 1 task that Fake bench's dataset all does not hold: gone-task", said)
        std = self.config("nightly__fakebench.all")
        self.assertEqual((std["suite"]["missing"], std["units_file"]["units"]), (["gone-task"], ["good", "gone-task"]))
        self.assertEqual([json.loads(p.read_text())["standard"]["unit"] for p in (self.jobs / "nightly__fakebench.all").glob("*/result.json")], ["good"])
        self.assertNotIn("missing", self.config("nightly__fakebench.more")["suite"])
        # its job says it in the same words, on its page (Job.suite_missing) and in runs show
        line = "demo@2026-12 lists 1 task that Fake bench's dataset all does not hold: gone-task"
        self.assertEqual(parse.parse_job(str(self.jobs / "nightly__fakebench.all")).suite_missing, line)
        out = io.StringIO()
        with redirect_stdout(out):
            self.assertEqual(runs_cli.main(["show", str(self.jobs), "nightly__fakebench.all"]), 0)
        self.assertIn(f"  {line}", out.getvalue().splitlines())

    def test_a_member_pinned_at_another_version_than_the_default_runs_that_version(self):
        old = dict(self.defs["benchmark"][0], _ref="fakebench@old", _version="old", upstream={"tested": OTHER_PIN})
        self.defs["benchmark"].append(old)
        self.suite([dict(TASKS[0], version=OTHER_PIN)])
        seen = self.faked(False)
        self.assertEqual(self.go("nop")[0], 0)
        self.assertEqual([(x["ref"], x["dataset"]) for x in seen], [("fakebench@old", "all")])

    def test_every_member_takes_one_launch_id_the_one_given_else_the_name_else_the_day_s(self):
        self.suite(MEMBERS)
        run_it = lambda *words: cli.main(["run", "demo", "fake", "--model", "gpt-5-mini", "--unsandboxed", "--jobs", str(self.jobs), "--from-run", *words])
        for words, launch in (([], shard.launch_id("demo@2026-12", "fake", "gpt-5-mini")), (["--name", "nightly"], "nightly"),
                              (["--name", "nightly", "--launch", "night"], "night")):
            seen = self.faked(False, False, False)
            with self.subTest(words=words), redirect_stdout(io.StringIO()):
                self.assertEqual(run_it(*words), 0)
                self.assertEqual([(x["launch"], x["name"]) for x in seen], [(launch, f"{launch}__{m}") for m in ("fakebench.all", "fakebench.more", "fakejudged.all")])
        self.assertIn("demo_2026-12__fake__gpt-5-mini", shard.launch_id("demo@2026-12", "fake", "gpt-5-mini"))

    def test_shards_the_cap_and_the_command_s_options_reach_each_member_as_typed(self):
        self.suite(MEMBERS)
        seen = self.faked(False, False, False)
        code, said = self.go("nop", "--shard", "2/3", "--shard-by", "position", "--provider", "openrouter", "--judge-provider", "openai", "--max-usd", "3",
                             "--timeout", "score=0.16", "-j", "33", "--attempts", "33", "--retries", "2", "--judge-model", "gpt-4.1-mini")
        self.assertEqual(code, 0, said)
        self.assertEqual([(x["name"], x["shard"], x["shard_by"]) for x in seen],
                         [(f"nightly__{m}__shard-2of3", (2, 3), "position") for m in ("fakebench.all", "fakebench.more", "fakejudged.all")])
        self.assertEqual({(x["provider"], json.dumps(x["timeouts"]), x["concurrency"], x["repeat"], x["retries"], x["max_usd"]) for x in seen},
                         {("openrouter", '{"score": "0.16"}', 33, 33, 2, 3.0)})       # the cap is each member's, as each shard's
        # the judge's options reach the member that has one alone: run refuses a judge provider of a benchmark without a judge
        self.assertEqual([(x["bench"], x["judge_provider"], x["judge_model"]) for x in seen],
                         [("fakebench", None, None), ("fakebench", None, None), ("fakejudged", "openai", "gpt-4.1-mini")])
        # and so do the reasoning and the serving providers of its model: run refuses those of a model it does not call
        seen = self.faked(False, False, False)
        code, said = self.go("fake", "--model", "m-1", "--unsandboxed", "--judge-model", "j-1", "--reasoning", "j-1=high", "--reasoning", "low",
                             "--served-by", "j-1=deepinfra")
        self.assertEqual(code, 0, said)
        self.assertEqual([(x["bench"], x.get("reasoning"), x.get("served_by")) for x in seen],
                         [("fakebench", {"m-1": "low"}, None)] * 2 + [("fakejudged", {"j-1": "high", "m-1": "low"}, {"j-1": ["deepinfra"]})])

    def test_the_way_the_plan_takes_reaches_each_member_and_the_builder_s_command_and_page_say_it(self):
        ThePlan.both(self, lacks={"acp": ["agent.workspace/v1"]})
        s = self.suite(MEMBERS)
        seen = self.faked(False, False)
        code, said = self.go("both", "--model", "m-1", "--unsandboxed")
        self.assertEqual(code, 0, said)
        self.assertEqual([(x["bench"], x["options"]) for x in seen], [("fakebench", {"way": "cli"})] * 2)
        seen = self.faked(False)
        code, said = self.go("both", "--model", "m-1", "--unsandboxed", "--option", "way=acp")    # named: never switched
        self.assertEqual(code, 0, said)
        self.assertEqual([(x["bench"], x["options"]) for x in seen], [("fakejudged", {"way": "acp"})])
        out = recipe.compile(self.recipe(others=["both"]), self.defs)
        self.assertEqual(out["errors"], [])
        self.assertIn(" --option way=cli ", out["script"])
        self.assertEqual(dict((r[1], r[2]) for r in out["review"])["Setup"], "Both · CLI")
        self.assertEqual(recipe.suite_ways(self.defs, [s["ref"]]), {s["ref"]: {"both": []}})
        # a member run by its own procedure has no interface: the way reaches the participant's members alone
        self.suite(MEMBERS, settings={"fakejudged": {"setup": "model"}})
        self.defs["benchmark"][2] = dict(self.defs["benchmark"][2], setups={"model": {}})
        with mock.patch.object(definitions, "setup", lambda b, which, *a: ({"key": which}, "")):
            for named in ([], ["--option", "way=cli"]):                     # as the builder's command names it, or not
                seen = self.faked(False, False, False)
                code, said = self.go("both", "--model", "m-1", "--unsandboxed", *named)
                self.assertEqual(code, 0, said)
                self.assertEqual([(x["other"], x["options"] or {}) for x in seen],
                                 [("both", {"way": "cli"})] * 2 + [("model", {})])

    def test_on_a_host_each_member_takes_its_own_of_the_licences_handed_to_the_suite(self):
        from nullius import secrets
        for i, name in ((0, "KEY_A"), (2, "KEY_B")):                                   # Fake bench and Fake judged, a licence each
            self.defs["benchmark"][i] = dict(self.defs["benchmark"][i], environments={"base": {"needs_secrets": [{"name": name, "to": "agent"}]}})
        self.suite(MEMBERS)
        seen = self.faked(False, False, False)
        line = base64.b64encode(json.dumps({"KEY_A": base64.b64encode(b"a-value").decode(),            # as execution sends it
                                            "KEY_B": base64.b64encode(b"b-value").decode()}).encode()).decode()
        with mock.patch.dict(os.environ, {secrets.HANDED: line, "NULLIUS_LICENCE_DIR": str(self.tmp / "shm")}):
            self.assertEqual(self.go("nop")[0], 0)
            self.assertNotIn(secrets.HANDED, os.environ)                                # never left to what runs next
        self.assertEqual([(x["bench"], {n: (x["licences"].get(n) or {}).get("value") for n in ("KEY_A", "KEY_B")}) for x in seen],
                         [("fakebench", {"KEY_A": "a-value", "KEY_B": None}), ("fakebench", {"KEY_A": "a-value", "KEY_B": None}),
                          ("fakejudged", {"KEY_A": None, "KEY_B": "b-value"})])

    def test_the_members_a_participant_does_not_run_are_said_first_and_recorded_in_each_of_its_runs(self):
        self.suite(TASKS)
        seen = self.faked(False, False)
        code, said = self.go("fake", "--model", "gpt-5-mini", "--unsandboxed")
        why = "Fake memory bench takes a Module, and Fake agent is an agent"
        self.assertEqual((code, said[:2]), (0, [f"unsupported: fakememo.all: {why}", "run 1 of 2: nightly__fakebench.all"]))
        self.assertEqual([x["suite"] for x in seen],
                         [{"key": "demo", "version": "2026-12", "member": m, "participant": "fake", "model": "gpt-5-mini",
                           "unsupported": [{"member": "fakememo.all", "why": why}]} for m in ("fakebench.all", "fakebench.more")])

    def test_a_member_run_by_its_own_procedure_runs_and_is_recorded_unsupported_for_the_participant(self):
        self.suite(MEMBERS, settings={"fakejudged": {"setup": "model"}})
        self.defs["benchmark"][2] = dict(self.defs["benchmark"][2], setups={"model": {}})
        seen = self.faked(False, False, False)
        with mock.patch.object(definitions, "setup", lambda b, which, *a: ({"key": which}, "")):
            code, said = self.go("fake", "--model", "m", "--unsandboxed")
        self.assertEqual(code, 0, said)
        self.assertIn("run 3 of 3: nightly__fakejudged.all", said)
        self.assertNotIn("unsupported", "\n".join(said))                # said as run, not as unsupported
        self.assertEqual([(x["other"], x["suite"]["unsupported"]) for x in seen],
                         [(o, [{"member": "fakejudged.all", "why": "run by its own procedure"}]) for o in ("fake", "fake", "model")])

    def test_a_module_runs_the_members_it_fits_and_the_others_are_unsupported_for_it(self):
        self.defs["module"] = [definitions.get("module", "fakemem", ROOT)]
        self.suite(TASKS)
        seen = self.faked(False)
        code, said = self.go("fakemem", "--model", "m-1")
        why = "Fake bench takes an agent, and Fake memory is a Module"
        self.assertEqual((code, said[:3]), (0, [f"unsupported: fakebench.all: {why}", f"unsupported: fakebench.more: {why}", "run 1 of 1: nightly__fakememo.all"]))
        self.assertEqual([(x["bench"], x["other"], x["suite"]["participant"]) for x in seen], [("fakememo", "fakemem", "fakemem")])

    def test_a_member_whose_job_folder_cannot_be_made_fails_alone(self):
        self.suite(TASKS[:3])
        self.jobs.mkdir()
        (self.jobs / "nightly__fakebench.all").write_text("a file in the way")
        code, said = self.go("nop")
        self.assertEqual(code, 3, said)
        self.assertTrue(any(x.startswith("refused: nightly__fakebench.all: ") for x in said), said)
        self.assertEqual(said[-1], "failed: nightly__fakebench.all")
        self.assertEqual((self.jobs / "nightly__fakebench.all").read_text(), "a file in the way")
        self.assertEqual(self.config("nightly__fakebench.more")["suite"]["member"], "fakebench.more")

    def test_run_again_a_member_whose_job_is_there_is_skipped_and_said_and_the_rest_start(self):
        self.suite(TASKS[:3])
        self.assertEqual(self.go("nop")[0], 0)
        there = self.jobs / "nightly__fakebench.all"
        next(there.glob("*/result.json")).unlink()                                    # whatever its state: rerun finishes it
        shutil.rmtree(self.jobs / "nightly__fakebench.more")
        seen = self.faked(False)
        code, said = self.go("nop")
        self.assertEqual((code, [x["dataset"] for x in seen]), (0, ["more"]), said)
        self.assertEqual(said[0], f"run 1 of 2: nightly__fakebench.all: its job is there, skipped (nullius standard rerun {there} --unfinished finishes one)")

    def test_run_again_by_another_participant_or_model_under_the_same_name_no_member_is_skipped(self):
        self.suite(TASKS[:3])
        self.assertEqual(self.go("nop")[0], 0)
        seen = self.faked()
        for words, by in ((["fake", "--model", "m-1", "--unsandboxed"], "fake with m-1"), (["nop", "--model", "m-1"], "nop with m-1")):
            with self.subTest(by=by):
                code, said = self.go(*words)
                self.assertEqual((code, said[-1]), (3, "failed: nightly__fakebench.all, nightly__fakebench.more"), said)
                self.assertEqual(said[0], f"run 1 of 2: refused: {self.jobs / 'nightly__fakebench.all'} holds another run than fakebench.all of demo@2026-12 by {by}: give another --name")
        self.assertEqual(seen, [])

    def test_run_again_a_member_whose_config_cannot_be_read_fails_and_says_so_the_rest_run(self):
        self.suite(TASKS[:3])
        self.assertEqual(self.go("nop")[0], 0)
        there = self.jobs / "nightly__fakebench.all"
        (there / "config.json").write_text("{truncated")
        shutil.rmtree(self.jobs / "nightly__fakebench.more")
        seen = self.faked(False)
        code, said = self.go("nop")
        self.assertEqual((code, [x["dataset"] for x in seen]), (3, ["more"]), said)
        self.assertEqual(said[0], f"run 1 of 2: refused: {there}: its config.json cannot be read: move the folder aside or give another --name")

    def test_end_to_end_each_member_job_records_the_suite_run_its_tasks_and_its_launch(self):
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
        import threading

        class NoList(BaseHTTPRequestHandler):            # a provider without a model list; the fake agent calls no model
            def do_GET(self):
                self.send_response(404); self.send_header("Content-Length", "0"); self.end_headers()

            def log_message(self, *a):
                pass
        up = ThreadingHTTPServer(("127.0.0.1", 0), NoList)
        threading.Thread(target=up.serve_forever, daemon=True).start()
        self.addCleanup(up.shutdown)
        self.suite([TASKS[0], dict(TASKS[1], dataset="more"), TASKS[3]])              # no unit that hangs
        env = {"OPENAI_API_KEY": "sk-fake", "OPENAI_BASE_URL": f"http://127.0.0.1:{up.server_address[1]}/v1"}
        with mock.patch.dict(os.environ, env):
            code, said = self.go("fake", "--model", "m-1", "--provider", "custom", "--unsandboxed")
        self.assertEqual(code, 0, said)
        self.assertEqual(said[0], "unsupported: fakememo.all: Fake memory bench takes a Module, and Fake agent is an agent")
        self.assertEqual(sorted(os.listdir(self.jobs)), ["nightly__fakebench.all", "nightly__fakebench.more"])
        for member, units in (("fakebench.all", ["good"]), ("fakebench.more", ["wrong"])):
            std = self.config(f"nightly__{member}")
            self.assertEqual(std["suite"], {"key": "demo", "version": "2026-12", "member": member, "participant": "fake", "model": "m-1", "unsupported": [
                {"member": "fakememo.all", "why": "Fake memory bench takes a Module, and Fake agent is an agent"}]})
            self.assertEqual((std["units_file"]["name"], std["units_file"]["units"], std["launch"]), ("demo@2026-12", units, "nightly"))
            ran = sorted(json.loads(p.read_text())["standard"]["unit"] for p in (self.jobs / f"nightly__{member}").glob("*/result.json"))
            self.assertEqual(ran, units)
        self.assertFalse((self.tmp / "catalogue" / "sets").exists())                  # nothing written into the catalogue


if __name__ == "__main__":
    unittest.main()
