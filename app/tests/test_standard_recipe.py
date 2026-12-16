"""The standard in the builder: a recipe compiles to one command of this
repository's, never carrying a key; a pair that does not fit, an agent
without the explicit yes to running unsandboxed, a machine named twice, a missing model are
refused with the step that edits them; the conformance check names its jobs
ahead; and a run started by Nullius reads the key it was handed, not
app/.env."""
from __future__ import annotations

import io
import os
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from nullius import providers
from nullius.standard import cli
from nullius.standard.contract import definitions, match
from nullius.standard.pages import recipe
from nullius.standard.proofs import conform

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures", "standard", "catalogue")


def defs(**extra):
    d = {k: definitions.load(k, ROOT)[0] for k in ("benchmark", "agent", "module")}
    for k, v in extra.items():
        d[k] = d[k] + v
    return d


def a_recipe(**kw):
    r = {"version": 1, "harness": "standard", "name": "fake-0101-120000", "title": "t", "benchmark": "fakebench", "dataset": "all",
         "other": "fake", "provider": "openai", "model": "gpt-5-mini", "limit": 2, "concurrency": 2, "unsandboxed": True, "where": "local"}
    r.update(kw)
    return r


class Compile(unittest.TestCase):
    def test_procedure_settings_in_review_return_to_the_agent_step(self):
        bundled = {k: definitions.load(k)[0] for k in ("benchmark", "agent", "module")}
        b = definitions.find(bundled["benchmark"], "locomo")
        out = recipe.compile(a_recipe(benchmark="locomo", dataset=b["datasets"][0]["id"],
                                      other="original", model_choice="any"), bundled)
        rows = {row[1]: row[0] for row in out["review"]}
        self.assertEqual(rows["Retrieval"], recipe.STEP["agent"])
        self.assertNotIn("Procedure", rows)
        self.assertIn([recipe.STEP["agent"], "Setup", "Benchmark pipeline"], out["review"])   # what runs, named as the Benchmark row

    def test_time_limits_are_forced_in_seconds_on_every_job_and_turns_only_on_a_conversation(self):
        out = recipe.compile(a_recipe(timeouts={"agent": 30, "verify": 1.5, "setup": ""}, turns=40), defs())
        self.assertEqual(out["errors"], [])
        self.assertIn("--timeout agent=1800 --timeout verify=90 ", out["script"])
        self.assertNotIn("--timeout setup", out["script"])
        self.assertNotIn("--max-turns", out["script"])                          # fakebench holds no conversation
        self.assertIn(["Time limits", "agent 30 min · verify 1.5 min"], [row[1:] for row in out["review"]])
        for bad in ({"agent": 0}, {"agent": -1}, {"lunch": 5}, {"agent": True}, {"agent": 24 * 60 + 1}, {"agent": 0.0001}):   # the last rounds to no time
            errors = recipe.compile(a_recipe(timeouts=bad), defs())["errors"]
            self.assertEqual([e["step"] for e in errors], [recipe.STEP["limits"]], bad)
        talk = dict(next(x for x in defs()["benchmark"] if x["key"] == "fakebench"), needs=["agent.task/v1", "agent.conversation/v1"])
        real = recipe.definitions.find
        with patch.object(recipe.definitions, "find", lambda items, key: talk if key == "fakebench" else real(items, key)), \
                patch.object(recipe.match, "fit", lambda b, o: None):
            out = recipe.compile(a_recipe(turns=40), defs())
            self.assertIn("--max-turns 40 ", out["script"])
            self.assertEqual(recipe.compile(a_recipe(turns=0), defs())["errors"][0]["step"], recipe.STEP["limits"])

    def test_a_cap_on_model_calls_reaches_every_job_that_calls_a_model(self):
        out = recipe.compile(a_recipe(max_calls=60), defs())
        self.assertEqual(out["errors"], [])
        self.assertIn("--max-calls 60 ", out["script"])
        self.assertIn(["Model calls per task", "60"], [row[1:] for row in out["review"]])
        for bad in (0, -3, 1.5, True, "x"):
            errors = recipe.compile(a_recipe(max_calls=bad), defs())["errors"]
            self.assertEqual([e["step"] for e in errors], [recipe.STEP["limits"]], bad)

    def test_a_fitting_pair_is_one_command_and_one_job(self):
        out = recipe.compile(a_recipe(), defs())
        self.assertEqual(out["errors"], [])
        self.assertIn("run fakebench fake --model gpt-5-mini --provider openai --dataset all --limit 2 -j 2 "
                      "--name fake-0101-120000 --unsandboxed --from-run", out["script"])
        self.assertIn('export PYTHONPATH="$nullius_app/app"', out["script"])
        self.assertIn("exec nullius standard run ", out["script"])
        self.assertEqual(out["jobs"], [{"name": "fake-0101-120000", "agent": "fake", "dataset": "fakebench"}])
        self.assertEqual([p["id"] for p in out["parts"]], ["fake"])
        for secret in ("sk-", "OPENAI_API_KEY=", "app/.env"):
            self.assertNotIn(secret, out["script"])
        self.assertEqual([row[1] for row in out["review"]], ["Benchmark", "Runner", "Dataset", "Setup", "Model", "Scope", "Where"])
        self.assertNotIn("--shard", out["script"])                                          # one machine: no shard
        self.assertEqual([(sh["where"], sh["name"]) for sh in out["shards"]], [("local", "fake-0101-120000")])

    def test_an_agents_cli_runs_with_kit_scores_of_its_own(self):
        """An agent with ACP and a CLI: the run's way is an option, the pair fits on the ports that way can be given,
        and each way's kit scores are shown, never a reason to refuse it."""
        fake = definitions.load("agent", ROOT)[0][0]
        start = dict(fake["start"], command=["python3", "{here}/cli.py", "{prompt}"], resume=["python3", "{here}/cli.py", "-c", "{prompt}"])
        both = definitions.resolve(dict(fake, start=start, proven=dict(fake["proven"], cli={})))
        d = defs()
        d["agent"] = [dict(both, _here=fake["_here"], _kind="agent", _ref="fake@1.0", _version="1.0", _default="1.0",
                           upstream=dict(both.get("upstream") or {}, version="1.0"))]          # a version: its title names it
        self.assertEqual(recipe.compile(a_recipe(), d)["errors"], [])
        out = recipe.compile(a_recipe(options={"way": "cli"}), d)
        self.assertEqual(out["errors"], [])                                                          # no kit run that way: it runs
        self.assertIn(" · CLI · kits agent.task/v1 not run", dict((r[1], r[2]) for r in out["review"])["Setup"])
        both["proven"]["cli"].update({p: fake["proven"][p] for p in ("agent.task/v1", "agent.workspace/v1")})
        out = recipe.compile(a_recipe(options={"way": "cli"}), d)
        self.assertEqual(out["errors"], [])
        self.assertIn(f" · CLI · kits agent.task/v1 {fake['proven']['agent.task/v1']['passed']}", dict((r[1], r[2]) for r in out["review"])["Setup"])
        self.assertIn("--option way=cli ", out["script"])
        # a conversation in a Boat VM: each turn's start would send its workspace again, as run.Run refuses it
        d["benchmark"] = [dict(x, needs=[*x["needs"], "agent.conversation/v1"]) if x["key"] == "fakebench" else x for x in d["benchmark"]]
        both["proven"]["cli"]["agent.conversation/v1"] = fake["proven"]["agent.task/v1"]
        out = recipe.compile(a_recipe(options={"way": "cli"}, backend="boat"), d)
        self.assertEqual([(e["step"], e["message"]) for e in out["errors"]],
                         [(recipe.STEP["where"], f"{fake['label']} 1.0's CLI cannot hold a conversation in a Boat VM: choose ACP, or Hosts.")])
        self.assertNotIn("Boat VM", str(recipe.compile(a_recipe(options={"way": "acp"}, backend="boat"), d)["errors"]))   # over ACP it can
        # a recipe naming no way runs it over ACP, whichever way's kits passed
        out = recipe.compile(a_recipe(), d)
        self.assertEqual(out["errors"], [])
        self.assertNotIn("--option way=cli", out["script"])
        self.assertIn(" · ACP · kits agent.task/v1 ", dict((r[1], r[2]) for r in out["review"])["Setup"])
        self.assertEqual(match.table(d["benchmark"], d["agent"], [])["fakebench"]["fake@1.0"], [])
        # without its resume, its CLI cannot be given a conversation: the one refusal left, that way alone
        d["agent"][0]["start"] = dict(start); del d["agent"][0]["start"]["resume"]
        self.assertIn("agent.conversation/v1", str(recipe.compile(a_recipe(options={"way": "cli"}), d)["errors"]))
        self.assertEqual(recipe.compile(a_recipe(), d)["errors"], [])
        d["agent"][0]["start"] = start
        bench = next(x for x in d["benchmark"] if x["key"] == "fakebench")
        with patch.object(definitions, "get", lambda kind, key, *a, **k: bench), \
                patch.object(definitions, "load", lambda kind, *a, **k: (d["agent"], [])), \
                patch("sys.stdout", new_callable=io.StringIO) as said:
            cli.main(["fit", "fakebench"])
        self.assertIn("✓ fake@1.0 (kits agent.task/v1 ", said.getvalue())
        self.assertIn("✓ fake@1.0 through its CLI (--option way=cli) (kits agent.task/v1 ", said.getvalue())
        with patch.object(definitions, "load", lambda kind, *a, **k: (d["agent"], [])):
            entry = lambda **k: recipe.entries("agent", benches=[bench], **k)["entries"][0]
            why = lambda **k: entry(**k)["fits"][0]["why"]
            self.assertEqual((why(), why(way="acp"), why(way="cli")), ([], [], []))   # the list the Agents page and the builder share
            state = lambda **k: {r["port"]: r["state"] for r in entry(**k)["ports"]}
            self.assertEqual(state()["agent.conversation/v1"], "proven")                 # its ports: a port either way proves
            self.assertEqual(state(way="acp")["agent.conversation/v1"], "not run")
        # its ACP drops the workspace (`lacks`): a recipe naming no way takes its CLI and says so; one naming ACP is
        # refused, pointing to its CLI, never switched; the page and the entry say which ways can run it
        lacking = dict(d["agent"][0], lacks={"acp": ["agent.workspace/v1"]})
        o = d["agent"][0] = dict(lacking, offers=definitions.offers_of(lacking))
        self.assertEqual((match.ways(bench, o), match.way(bench, o), match.other_way(bench, o, "acp"), match.other_way(bench, o, None),
                          match.other_way(bench, o, "cli")), (["cli"], "cli", "cli", "cli", None))
        self.assertEqual((match.table(d["benchmark"], d["agent"], [])["fakebench"]["fake@1.0"],
                          match.way_table(d["benchmark"], d["agent"])["fakebench"]), ([], {"fake@1.0": ["cli"]}))
        out = recipe.compile(a_recipe(), d)
        self.assertEqual(out["errors"], [])
        self.assertIn("--option way=cli ", out["script"])
        self.assertIn(" · CLI · kits ", dict((r[1], r[2]) for r in out["review"])["Setup"])
        said = [e["message"] for e in recipe.compile(a_recipe(options={"way": "acp"}), d)["errors"]]
        self.assertRegex(" ".join(said), r"cannot run .*agent\.workspace/v1.*\. Its CLI can: set Interface to CLI\.")
        with patch.object(definitions, "load", lambda kind, *a, **k: (d["agent"], [])):
            fit = lambda **k: {x: recipe.entries("agent", benches=[bench], **k)["entries"][0]["fits"][0][x] for x in ("why", "way", "ways")}
            self.assertEqual(fit(), {"why": [], "way": "cli", "ways": ["cli"]})
            self.assertEqual((bool(fit(way="acp")["why"]), fit(way="acp")["way"]), (True, "acp"))

    def test_several_agents_are_one_run_a_job_each(self):
        twin = dict(definitions.load("agent", ROOT)[0][0], key="twin", label="Twin agent")
        out = recipe.compile(a_recipe(others=["fake", "twin"], options={"twin": {}}), defs(agent=[twin]))
        self.assertEqual(out["errors"], [])
        self.assertEqual([j["name"] for j in out["jobs"]], ["fake-0101-120000-fake", "fake-0101-120000-twin"])
        self.assertEqual([p["id"] for p in out["parts"]], ["fake", "twin"])                 # one part each, one after the other
        self.assertEqual([r[1] for r in out["review"]].count("Setup"), 2)
        self.assertFalse(out["keyless"])                                                    # an agent calls a model
        self.assertEqual(recipe.compile(a_recipe(others=["fake", "fake"]), defs())["jobs"][0]["name"], "fake-0101-120000")   # once each
        self.assertEqual(recipe.compile(a_recipe(others=[], other=""), defs())["errors"][0]["step"], recipe.STEP["agent"])   # nothing chosen: who runs it

    def test_several_over_several_machines_keep_a_launch_per_agent(self):
        twin = dict(definitions.load("agent", ROOT)[0][0], key="twin", label="Twin agent")
        out = recipe.compile(a_recipe(others=["fake", "twin"], where=["local", "me@bench"]), defs(agent=[twin]))
        self.assertEqual(out["errors"], [])
        self.assertEqual([[j["name"] for j in sh["jobs"]] for sh in out["shards"]],
                         [["fake-0101-120000-fake-shard-1of2", "fake-0101-120000-twin-shard-1of2"],
                          ["fake-0101-120000-fake-shard-2of2", "fake-0101-120000-twin-shard-2of2"]])
        self.assertIn("--launch fake-0101-120000-twin", out["shards"][1]["parts"][1]["script"])   # cli merge puts each agent's shards together

    def test_several_datasets_with_several_agents_are_a_job_each_pair(self):
        twin = dict(definitions.load("agent", ROOT)[0][0], key="twin", label="Twin agent")
        two = dict(definitions.find(definitions.load("benchmark", ROOT)[0], "fakebench"))
        two["datasets"] = two["datasets"] + [dict(two["datasets"][0], id="more", label="More")]
        d = defs(agent=[twin]); d["benchmark"] = [two if x["key"] == "fakebench" else x for x in d["benchmark"]]
        out = recipe.compile(a_recipe(datasets=["all", "more"], others=["fake", "twin"]), d)
        self.assertEqual(out["errors"], [])
        self.assertEqual([j["name"] for j in out["jobs"]], ["fake-0101-120000-all-fake", "fake-0101-120000-all-twin",
                                                            "fake-0101-120000-more-fake", "fake-0101-120000-more-twin"])
        self.assertIn("--dataset more", out["parts"][2]["script"])
        self.assertEqual(out["review"][2][1], "Datasets")
        one = recipe.compile(a_recipe(datasets=["more"]), d)
        self.assertEqual([j["name"] for j in one["jobs"]], ["fake-0101-120000"])            # one pair: the recipe's name alone
        bad = recipe.compile(a_recipe(datasets=["all", "nope"]), d)
        self.assertEqual(bad["errors"][0]["step"], recipe.STEP["dataset"])

    def test_a_recipe_from_before_with_one_other_and_flat_options_still_reads(self):
        self.assertEqual(recipe.chosen_of({"other": "fake"}), ["fake"])
        self.assertEqual(recipe.options_for({"options": {"effort": "high"}}, "fake", False), {"effort": "high"})
        self.assertEqual(recipe.options_for({"options": {"effort": "high"}}, "fake", True), {})
        self.assertEqual(recipe.options_for({"options": {"fake": {"effort": "low"}}}, "fake", True), {"effort": "low"})

    def test_a_pair_that_does_not_fit_is_refused_with_the_reasons(self):
        half = dict(definitions.load("agent", ROOT)[0][0], key="half", label="Half agent", offers=["agent.task/v1"],
                    proven={"agent.task/v1": {"passed": "3/3"}})
        out = recipe.compile(a_recipe(other="half"), defs(agent=[half]))
        self.assertEqual([e["step"] for e in out["errors"]], [recipe.STEP["agent"]])
        self.assertIn("needs agent.workspace/v1", out["errors"][0]["message"])
        self.assertEqual(out["script"], "")

    def test_an_agent_waits_for_the_yes_and_a_feature_does_not_ask(self):
        out = recipe.compile(a_recipe(unsandboxed=False), defs())
        self.assertIn("not sandboxed", out["errors"][0]["message"])
        mem = recipe.compile(a_recipe(benchmark="fakememo", other="fakemem", unsandboxed=False), defs())
        self.assertEqual(mem["errors"], [])
        self.assertNotIn("--unsandboxed", mem["script"])
        self.assertEqual(mem["review"][3][1], "Setup")

    def test_an_agent_benchmark_does_not_take_a_feature(self):
        out = recipe.compile(a_recipe(other="fakemem"), defs())
        self.assertIn("Choose an agent", out["errors"][0]["message"])

    def test_each_problem_names_its_step(self):
        out = recipe.compile(a_recipe(model="", provider="nowhere", where=["local", "local"], limit=0, concurrency=-1, name="no spaces"), defs())
        steps = {e["step"] for e in out["errors"]}
        self.assertEqual(steps, {recipe.STEP["model"], recipe.STEP["where"], recipe.STEP["limits"]})
        self.assertEqual(recipe.compile(a_recipe(benchmark="nope"), defs())["errors"][0]["step"], recipe.STEP["benchmark"])

    def test_no_limit_is_every_unit_asked_first_and_no_concurrency_is_one_at_a_time(self):
        out = recipe.compile(a_recipe(limit="", concurrency=""), defs())
        self.assertEqual(out["errors"], [])
        self.assertNotIn("--limit", out["script"])
        self.assertEqual(out["confirm"], "Run all 4 tasks of Fake bench with Fake agent?")
        self.assertIn("-j 1", out["script"])
        self.assertIn("1 at a time", [row[2] for row in out["review"] if row[1] == "Scope"][0])

    def test_an_agent_where_every_unit_needs_a_container_is_refused_local_processes(self):
        d = defs()
        boxed = dict(definitions.find(d["benchmark"], "fakebench"), environments={"task": {"summary": "s"}})
        d["benchmark"] = [boxed if b["key"] == "fakebench" else b for b in d["benchmark"]]
        where = lambda **kw: [e["message"] for e in recipe.compile(a_recipe(**kw), d)["errors"] if e["step"] == recipe.STEP["where"]]
        self.assertEqual(where(), ["Every task of Fake bench needs a container: choose Container."])   # said once
        self.assertEqual(where(backend="container"), [])
        said = io.StringIO()
        with patch.object(cli, "_bench", lambda k: boxed), \
                patch.object(cli, "_other", lambda k: definitions.find(d["agent"], "fake")), patch("sys.stdout", said):
            try:
                cli.main(["run", "fakebench", "fake", "--model", "m"])
            except SystemExit:
                pass
        self.assertIn("refused: every task of Fake bench needs a container: run it with --backend container", said.getvalue())

    def test_units_at_a_time_and_attempts_are_what_the_command_takes(self):
        got = []
        with patch.object(cli.settings, "load"), patch.object(recipe, "_all", defs), \
                patch.object(cli, "cmd_run", lambda a: got.append((a.concurrency, a.repeat)) or 0):
            for n in (2, 33, 1000):
                out = recipe.compile(a_recipe(concurrency=n, repeat=n), defs())
                self.assertEqual(out["errors"], [])
                self.assertIn(f"-j {n} ", out["script"]); self.assertIn(f"--attempts {n}", out["script"])
                self.assertEqual(recipe.proving("fakebench", stamp="2026-01-01__12-00-00", concurrency=n)["errors"], [])
                cli.main(["run", "fakebench", "fake", "--model", "m", "--from-run", "-j", str(n), "--attempts", str(n)])
            self.assertEqual(got, [(2, 2), (33, 33), (1000, 1000)])
            for bad in ({"concurrency": -1}, {"repeat": -1}):
                self.assertEqual([e["step"] for e in recipe.compile(a_recipe(**bad), defs())["errors"]], [recipe.STEP["limits"]])
            self.assertTrue(recipe.proving("fakebench", stamp="2026-01-01__12-00-00", concurrency=-1)["errors"])
            for flag in ("-j", "--attempts"):
                with patch("sys.stderr"), self.assertRaises(SystemExit):
                    cli.main(["run", "fakebench", "fake", "--model", "m", "--from-run", flag, "0"])

    def test_a_value_cannot_become_a_shell_word(self):
        out = recipe.compile(a_recipe(model="gpt;rm -rf ~"), defs())
        self.assertEqual(out["script"], "")
        self.assertEqual(out["errors"][0]["step"], recipe.STEP["model"])


class SpendingCap(unittest.TestCase):
    """*Limits*: one cap for the whole run (``max_usd``), shared in equal parts by its jobs that call a model."""

    def twin(self):
        return dict(definitions.load("agent", ROOT)[0][0], key="twin", label="Twin agent")

    def caps(self, out):
        return [c.split("--max-usd ")[1].split()[0] if "--max-usd " in c else None for sh in out["shards"] for c in sh["command"].split("\n")]

    def test_one_job_takes_the_whole_cap_and_no_cap_adds_nothing(self):
        out = recipe.compile(a_recipe(max_usd=2), defs())
        self.assertEqual(out["errors"], [])
        self.assertIn("-j 2 --max-usd 2 --name fake-0101-120000", out["script"])
        self.assertIn([recipe.STEP["limits"], "Spending cap", "$2.00"], out["review"])
        for none in ({}, {"max_usd": ""}, {"max_usd": None}):
            plain = recipe.compile(a_recipe(**none), defs())
            self.assertEqual((plain["errors"], self.caps(plain)), ([], [None]))
            self.assertNotIn("Spending cap", [row[1] for row in plain["review"]])

    def test_the_jobs_of_a_run_share_the_cap_in_equal_parts_and_never_pass_it(self):
        out = recipe.compile(a_recipe(others=["fake", "twin"], where=["local", "me@bench"], max_usd=1), defs(agent=[self.twin()]))
        self.assertEqual(out["errors"], [])
        self.assertEqual(self.caps(out), ["0.25"] * 4)                                      # two agents on two machines: four jobs
        self.assertIn([recipe.STEP["limits"], "Spending cap", "$1.00 in all · $0.25 for each of 4 jobs"], out["review"])
        three = recipe.compile(a_recipe(where=["local", "me@bench", "gpu-box"], max_usd=2), defs())
        self.assertEqual(self.caps(three), ["0.666666"] * 3)                                # rounded down: the shares never add up to more

    def test_a_job_that_calls_no_model_takes_no_share(self):
        bench = dict(definitions.find(definitions.load("benchmark", ROOT)[0], "fakebench"), key="checked",
                     controls={"nop": {"source": "nullius", "from": "an empty answer"}})
        out = recipe.compile(a_recipe(benchmark="checked", others=["fake", "nop"], max_usd=2), defs(benchmark=[bench]))
        self.assertEqual(out["errors"], [])
        self.assertEqual(self.caps(out), ["2", None])                                       # the control spends nothing
        self.assertIn([recipe.STEP["limits"], "Spending cap", "$2.00"], out["review"])
        alone = recipe.compile(a_recipe(benchmark="checked", others=["nop"], max_usd=2), defs(benchmark=[bench]))
        self.assertEqual((alone["errors"], self.caps(alone)), ([], [None]))
        self.assertNotIn("Spending cap", [row[1] for row in alone["review"]])

    def test_a_cap_per_unit_goes_whole_to_every_job_that_calls_a_model(self):
        out = recipe.compile(a_recipe(others=["fake", "twin"], where=["local", "me@bench"], max_usd=1, max_usd_per_unit=0.05), defs(agent=[self.twin()]))
        self.assertEqual(out["errors"], [])
        self.assertEqual(self.caps(out), ["0.25"] * 4)                                      # the run's is shared
        each = [c.split("--max-usd-per-unit ")[1].split()[0] for sh in out["shards"] for c in sh["command"].split("\n")]
        self.assertEqual(each, ["0.05"] * 4)                                                # a unit's is not: a unit is a unit wherever it runs
        self.assertIn([recipe.STEP["limits"], "Spending cap per task", "$0.05"], out["review"])
        alone = recipe.compile(a_recipe(max_usd_per_unit=0.05), defs(), unpriced=lambda models: list(models))
        self.assertEqual([e["step"] for e in alone["errors"]], [recipe.STEP["limits"]])    # alone it needs prices too
        self.assertIn("gpt-5-mini", alone["errors"][0]["message"])
        plain = recipe.compile(a_recipe(max_usd_per_unit=0.05), defs())
        self.assertEqual((plain["errors"], self.caps(plain)), ([], [None]))
        self.assertIn("-j 2 --max-usd-per-unit 0.05 --name", plain["script"])
        self.assertNotIn("Spending cap", [row[1] for row in plain["review"]])
        tiny = recipe.compile(a_recipe(max_usd_per_unit=1e-7), defs())["errors"]          # less than the command line can say
        self.assertEqual([e["step"] for e in tiny], [recipe.STEP["limits"]])
        self.assertIn("per task is too small", tiny[0]["message"])
        bad = recipe.compile(a_recipe(max_usd_per_unit=0), defs())["errors"]
        self.assertEqual([e["step"] for e in bad], [recipe.STEP["limits"]])
        self.assertIn("per task", bad[0]["message"])                                        # which cap it is about

    def test_the_price_question_names_every_model_the_run_will_call(self):
        """As ``run.Run.models_called`` lists them: an agent's side models too, each as it is sent."""
        base = self.twin()
        memo = dict(base, model={**(base.get("model") or {}), "side_models": ["text-embedding-3-small", "fast=gpt-5-nano"]})
        asked = []
        out = recipe.compile(a_recipe(others=["twin"], max_usd=1), defs(agent=[memo]), unpriced=lambda models: asked.append(list(models)) or [])
        self.assertEqual((out["errors"], asked), ([], [["gpt-5-mini", "text-embedding-3-small", "gpt-5-nano"]]))

    def test_a_cap_that_is_no_amount_names_limits(self):
        for bad in (0, -1, "2", True, float("inf"), float("nan"), [2]):
            with self.subTest(bad):
                errors = recipe.compile(a_recipe(max_usd=bad), defs())["errors"]
                self.assertEqual([e["step"] for e in errors], [recipe.STEP["limits"]])
        small = recipe.compile(a_recipe(where=["local", "me@bench"], max_usd=1e-6), defs())["errors"]
        self.assertEqual([e["step"] for e in small], [recipe.STEP["limits"]])
        self.assertIn("2 jobs", small[0]["message"])

    def test_a_cap_without_a_price_is_said_at_limits_and_only_a_cap_asks(self):
        asked = []
        out = recipe.compile(a_recipe(max_usd=2), defs(), unpriced=lambda models: asked.append(list(models)) or list(models))
        self.assertEqual(asked, [["gpt-5-mini"]])                                           # the model as the run sends it
        self.assertEqual([(e["step"], e["message"]) for e in out["errors"]],
                         [(recipe.STEP["limits"], "A spending cap needs a price for gpt-5-mini: update the price list in Settings, or set a price there.")])
        self.assertEqual(recipe.compile(a_recipe(max_usd=2), defs(), unpriced=lambda models: [])["errors"], [])
        never = lambda models: self.fail("a recipe without a cap asks for no price")
        self.assertEqual(recipe.compile(a_recipe(), defs(), unpriced=never)["errors"], [])


class ExecutionScripts(unittest.TestCase):
    """Execution scripts dispatch only to stubs, with no installed package
    visible to the shell's python3 and no developer settings or credentials."""

    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="nullius-standard-recipe-")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.cwd = self.root / "working directory 'quote'"
        self.cwd.mkdir()
        self.bin = self.root / "bin"
        self.bin.mkdir()
        self.log = self.root / "calls.jsonl"
        self.env = {"PATH": str(self.bin) + os.pathsep + os.defpath,
                    "HOME": str(self.root / "home"), "NULLIUS_HOME": str(self.root / "storage"),
                    "NULLIUS_TEST_LOG": str(self.log), "OPENAI_API_KEY": "fixture-token",
                    "OPENAI_BASE_URL": "https://fixture.invalid/v1"}
        # An absolute interpreter prevents the python3 stub recursing. Neither
        # stub imports Nullius or starts a benchmark, viewer or network call.
        stub = f"#!{sys.executable}\n" + '''import json, os, pathlib, sys
with open(os.environ["NULLIUS_TEST_LOG"], "a") as handle:
    handle.write(json.dumps({"command": pathlib.Path(__file__).name,
        "args": sys.argv[1:], "cwd": os.getcwd(),
        "env": {k: os.environ[k] for k in ("PYTHONPATH", "NULLIUS_CATALOGUE",
                "OPENAI_API_KEY", "OPENAI_BASE_URL") if k in os.environ}}) + "\\n")
sys.exit(int(os.environ.get("NULLIUS_TEST_EXIT", "0")))
'''
        for name in ("nullius", "python3"):
            path = self.bin / name
            path.write_text(stub)
            path.chmod(0o700)

    def scripts(self):
        fake = definitions.load("agent", ROOT)[0][0]
        with patch.object(recipe, "_all", defs), patch.object(definitions, "get", return_value=fake):
            return {"run": recipe.compile(a_recipe(), defs())["script"],
                    "conform": recipe.conformance("agent", "fake", model="m", provider="openai",
                                                  unsandboxed=True, stamp="2026-10-10__12-00-00")["script"],
                    "prove": recipe.proving("fakebench", stamp="2026-10-10__12-00-00")["script"]}

    def run_script(self, text, *args, env=None):
        path = self.root / "execution.sh"
        path.write_text(text)
        return subprocess.run(["bash", str(path), *args], cwd=self.cwd, env=env or self.env,
                              capture_output=True, text=True)

    def calls(self):
        return [json.loads(line) for line in self.log.read_text().splitlines()] if self.log.exists() else []

    def source_tree(self):
        root = self.cwd / "source 'quote'\n$(touch injected)"
        path = root / "app/nullius/standard/cli.py"
        path.parent.mkdir(parents=True)
        path.write_text("# source/payload fixture; never executed\n")
        return root

    def test_installed_run_conform_and_prove_need_no_checkout_or_system_python_import(self):
        for kind, script in self.scripts().items():
            with self.subTest(kind=kind):
                result = self.run_script(script)
                self.assertEqual(result.returncode, 0, result.stderr)
                call = self.calls()[-1]
                self.assertEqual(call["command"], "nullius")
                self.assertEqual(call["args"][:2], ["standard", kind])
                self.assertIn("--from-run", call["args"])
                self.assertEqual(call["args"][-2:], ["--jobs", "jobs_standard"])
                self.assertEqual(call["cwd"], str(self.cwd))
                self.assertNotIn("PYTHONPATH", call["env"])
                self.assertEqual(call["env"]["OPENAI_API_KEY"], "fixture-token")
                self.assertEqual(call["env"]["OPENAI_BASE_URL"], self.env["OPENAI_BASE_URL"])
                self.assertNotIn("fixture-token", script + result.stdout + result.stderr)
                self.assertNotIn(str(Path(__file__).resolve().parents[2]), script)
        self.assertEqual(len(self.calls()), 3)

    def test_explicit_source_and_execution_payload_override_the_installed_command(self):
        source = self.source_tree()
        for kind, script in self.scripts().items():
            for mode in ("app", "payload"):
                with self.subTest(kind=kind, mode=mode):
                    env = dict(self.env, NULLIUS_CATALOGUE=str(source / "app/nullius/catalogue"),
                               NULLIUS_JOBS="relative jobs 'quote'\n$(touch injected)")
                    args = ["--app", source.name] if mode == "app" else []
                    if mode == "payload":
                        env["NULLIUS_STANDARD"] = str(source)
                    result = self.run_script(script, *args, env=env)
                    self.assertEqual(result.returncode, 0, result.stderr)
                    call = self.calls()[-1]
                    self.assertEqual(call["command"], "python3")
                    self.assertEqual(call["args"][:4], ["-I", "-S", "-B", "-c"])
                    self.assertIn('runpy.run_module("nullius.standard.cli"', call["args"][4])
                    self.assertEqual(call["args"][5:7], [str(source / "app"), kind])
                    self.assertEqual(call["args"][-2:], ["--jobs", env["NULLIUS_JOBS"]])
                    self.assertEqual(call["env"]["PYTHONPATH"], str(source / "app"))
                    self.assertEqual(call["env"]["NULLIUS_CATALOGUE"], env["NULLIUS_CATALOGUE"])
                    self.assertEqual(call["cwd"], str(self.cwd))
                    self.assertFalse((self.cwd / "injected").exists())

    def test_installed_absolute_jobs_and_failure_status_are_preserved(self):
        jobs = str(self.root / "absolute jobs 'quote'")
        result = self.run_script(self.scripts()["run"],
                                 env=dict(self.env, NULLIUS_JOBS=jobs, NULLIUS_TEST_EXIT="23"))
        self.assertEqual(result.returncode, 23)
        self.assertEqual(self.calls()[0]["args"][-2:], ["--jobs", jobs])

    def test_execution_can_select_its_python_without_changing_installed_dispatch(self):
        source = self.source_tree()
        python = self.bin / "runtime python 'quote'"
        python.write_text((self.bin / "python3").read_text())
        python.chmod(0o700)
        env = dict(self.env, NULLIUS_STANDARD=str(source), NULLIUS_PYTHON=str(python))
        result = self.run_script(self.scripts()["run"], env=env)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.calls()[-1]["command"], python.name)
        del env["NULLIUS_STANDARD"]
        result = self.run_script(self.scripts()["run"], env=env)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.calls()[-1]["command"], "nullius")

    def test_invalid_explicit_source_never_falls_back_to_an_installed_command(self):
        for args in (("--app", "missing"), ("--app", ""), ("--app", "."), ("--app",)):
            with self.subTest(args=args):
                result = self.run_script(self.scripts()["run"], *args)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("Nullius:", result.stderr)
                self.assertEqual(self.calls(), [])

    def test_help_needs_no_application_or_credentials(self):
        result = self.run_script(self.scripts()["run"], "--help",
                                 env={"PATH": os.defpath, "HOME": self.env["HOME"],
                                      "NULLIUS_HOME": self.env["NULLIUS_HOME"]})
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("--app", result.stdout)
        self.assertEqual(self.calls(), [])


class Choices(unittest.TestCase):
    def test_the_page_sees_choices_and_reasons_never_a_command(self):
        d = defs()
        d["agent"][0]["options"] = {"feature_flag": {"label": "Readable option name", "default": "off", "values": ["off", "on"], "names": {"off": "Disabled", "on": "Enabled"}},
                                    "plain_option": {"default": "default", "values": ["default"]}}
        with patch.object(recipe, "_all", lambda: d), patch.object(recipe.suites, "load", return_value=([], [])):   # a bundled suite is no benchmark of these
            c = recipe.choices()
        self.assertEqual([b["key"] for b in c["benchmarks"]], ["fakebench", "fakememo"])
        self.assertEqual(c["fits"], {"fakebench": {"fake": []}, "fakememo": {"fakemem": []}})
        self.assertEqual(c["benchmarks"][1]["kind"], "memory")
        self.assertEqual(c["agents"][0]["options"]["feature_flag"]["label"], "Readable option name")
        self.assertEqual(c["agents"][0]["options"]["feature_flag"]["names"], {"off": "Disabled", "on": "Enabled"})
        self.assertEqual(c["agents"][0]["options"]["plain_option"]["label"], "Plain option")
        self.assertNotIn("command", repr(c))
        self.assertNotIn("acp", repr(c["agents"]).replace("ACP", ""))

    def test_an_example_is_never_offered(self):
        # A fitting synthetic example is still not offered.
        mem = definitions.load("module", ROOT)[0][0]
        example = dict(mem, key="example-mem", _ref="example-mem", example=True)
        d = defs()
        d["module"] = [example] + d["module"]
        with patch.object(recipe, "_all", lambda: d):
            c = recipe.choices()
        self.assertNotIn("example-mem", [o["key"] for o in c["modules"]])

    def test_an_entrys_versions_keep_its_files_order(self):
        """The Agents page and the builder list versions as the entry's page does: sorted as text, 0.2.10 would come first."""
        fake = definitions.load("agent", ROOT)[0][0]
        versions = [dict(fake, _ref=f"fake@{v}", _version=v, upstream=dict(fake.get("upstream") or {}, version=v))
                    for v in ("0.2.10", "0.2.9", "0.2.7")]
        bench = next(x for x in defs()["benchmark"] if x["key"] == "fakebench")
        with patch.object(definitions, "load", lambda kind, *a, **k: (versions, [])):
            listed = recipe.entries("agent", benches=[bench], every=True)["entries"]
        self.assertEqual([e["d"]["_version"] for e in listed], ["0.2.10", "0.2.9", "0.2.7"])

    def test_another_version_carries_its_whole_page_so_choosing_it_changes_every_step(self):
        b = next(x for x in recipe.choices()["benchmarks"] if x["key"] == "osworld1")
        self.assertEqual((b["version"], [d["units"] for d in b["datasets"]][:2]), ("desktop-env-v1.0.3", [360, 368]))
        other = next(v for v in b["versions"] if not v["default"])
        self.assertEqual((other["ref"], other["label"]), ("osworld1@044bc33", "main (044bc33)"))
        page = other["page"]
        self.assertEqual([d["units"] for d in page["datasets"]][:2], [361, 369])            # its own datasets, not the default's
        self.assertEqual((page["upstream"]["branch"], page["upstream"]["tested"][:7], page["ref"]), ("main", "044bc33", "osworld1@044bc33"))
        self.assertEqual(page["versions"], [])
        self.assertNotEqual(page["setups"][0]["comparable"], b["setups"][0]["comparable"])  # the release's scores are its own


class Conformance(unittest.TestCase):
    def test_the_check_names_its_jobs_before_they_exist(self):
        fake = definitions.load("agent", ROOT)[0][0]
        with patch.object(definitions, "get", lambda kind, key, root=None: fake if key == "fake" else None):
            got = recipe.conformance("agent", "fake", model="gpt-5-mini", provider="openai", unsandboxed=True, stamp="2026-10-10__12-00-00")
        self.assertEqual(got["errors"], [])
        self.assertEqual([j["name"] for j in got["jobs"]],
                         [conform.job_name("2026-10-10__12-00-00", k, "fake") for k in ("agent-task-v1", "agent-workspace-v1", "agent-tools-v1", "agent-conversation-v1", "agent-search-v1",
                                                                        "agent-computer-v1")])   # an ACP agent takes every kit
        self.assertIn("conform fake --model gpt-5-mini --provider openai --stamp 2026-10-10__12-00-00 --unsandboxed --from-run", got["script"])

    def test_container_conformance_does_not_grant_local_permissions(self):
        for kind in ("agent", "module"):
            definition = definitions.load(kind, ROOT)[0][0]
            with patch.object(definitions, "get", return_value=definition):
                got = recipe.conformance(kind, definition["key"], model="m", provider="openai", unsandboxed=False,
                                         stamp="2026-10-10__12-00-00", backend="container")
                self.assertEqual(got["errors"], [])
                self.assertIn("--backend container", got["script"])
                self.assertEqual(recipe.conformance(kind, definition["key"], model="m", provider="openai", unsandboxed=False,
                                                    stamp="2026-10-10__12-00-00", backend="docker"), got)     # its earlier name
                self.assertNotIn("--unsandboxed", got["script"])
                bad = recipe.conformance(kind, definition["key"], model="m", provider="openai", unsandboxed=True,
                                         stamp="2026-10-10__12-00-00", backend="unknown")
                self.assertTrue(bad["errors"])
                self.assertEqual(bad["script"], "")

    def test_a_provider_that_cannot_serve_what_it_speaks_is_refused_before_its_kits(self):
        chat = definitions.load("agent", ROOT)[0][0]
        messages = dict(chat, model=dict(chat["model"], apis=["messages"]))
        for agent, refused, kept in ((chat, "anthropic", "openai"), (messages, "openai", "anthropic")):
            with self.subTest(apis=agent["model"]["apis"]), patch.object(definitions, "get", lambda kind, key, root=None: agent):
                got = recipe.conformance("agent", "fake", model="m", provider=refused, unsandboxed=True, stamp="2026-10-10__12-00-00")
                self.assertEqual((got["errors"], got["jobs"]),
                                 ([f"{providers.label(refused)} does not serve what Fake agent speaks: choose another provider."], []))
                self.assertEqual(recipe.conformance("agent", "fake", model="m", provider=kept, unsandboxed=True, stamp="2026-10-10__12-00-00")["errors"], [])

    def test_an_agent_check_waits_for_the_yes(self):
        fake = definitions.load("agent", ROOT)[0][0]
        with patch.object(definitions, "get", lambda kind, key, root=None: fake):
            got = recipe.conformance("agent", "fake", model="m", provider="openai", unsandboxed=False, stamp="2026-10-10__12-00-00")
        self.assertIn("not a sandbox", got["errors"][0])


class FromRun(unittest.TestCase):
    def test_the_handed_key_is_named_as_the_providers_own_and_nothing_else_is_kept(self):
        env = {"OPENAI_API_KEY": "sk-handed", "OPENAI_BASE_URL": "http://127.0.0.1:9/v1", "PATH": "/bin", "OPENROUTER_API_KEY": "sk-other"}
        self.assertEqual(cli.run_env("openrouter", env), {"OPENROUTER_API_KEY": "sk-handed", "PATH": "/bin"})
        self.assertEqual(cli.run_env("custom", env), {"MODEL_API_KEY": "sk-handed", "MODEL_API_URL": "http://127.0.0.1:9/v1", "PATH": "/bin"})
        self.assertEqual(cli.run_env("openai", env), {"OPENAI_API_KEY": "sk-handed", "PATH": "/bin"})
        # a role's own provider, handed under its own names: never the agent's key
        env.update(NULLIUS_JUDGE_API_KEY="sk-judge", NULLIUS_JUDGE_BASE_URL="http://127.0.0.1:8/v1")
        self.assertEqual(cli.run_env("custom", env, "judge"), {"MODEL_API_KEY": "sk-judge", "MODEL_API_URL": "http://127.0.0.1:8/v1", "PATH": "/bin"})
        self.assertEqual(cli.role_env({"judge": "openai", "simulator": None}, True, env), {"judge": {"OPENAI_API_KEY": "sk-judge", "PATH": "/bin"}})
        self.assertEqual(cli.role_env({"judge": "openai"}, False, env), {})

    def test_the_boat_key_handed_to_a_run_on_boat_is_kept(self):
        # on a host, the key handed over stdin is the run's only one: no store there holds it
        env = {"OPENAI_API_KEY": "sk-handed", "BOAT_API_KEY": "boat_handed", "PATH": "/bin"}
        self.assertEqual(cli.run_env("openai", env), {"OPENAI_API_KEY": "sk-handed", "BOAT_API_KEY": "boat_handed", "PATH": "/bin"})
        from nullius.standard.backends import boat
        with patch.object(boat.secrets, "value", return_value=None):
            self.assertEqual(boat.key(cli.run_env("openai", env)), "boat_handed")

    def test_a_run_started_by_nullius_does_not_read_app_env(self):
        loaded = []
        with patch.object(cli.settings, "load", lambda path: loaded.append(path)), patch.object(cli, "cmd_run", lambda a: 0):
            cli.main(["run", "fakebench", "fake", "--model", "m", "--from-run"])
            self.assertEqual(loaded, [])
            cli.main(["run", "fakebench", "fake", "--model", "m"])
            self.assertEqual(loaded, [cli.ENV_FILE])


class Where(unittest.TestCase):
    """*Where*: one machine is one run; several split the units, one shard
    per machine, each its own run and job under one launch - the recipe's
    name."""

    def test_a_host_is_one_run_there(self):
        out = recipe.compile(a_recipe(where="me@bench"), defs())
        self.assertEqual(out["errors"], [])
        (sh,) = out["shards"]
        self.assertEqual((sh["where"], sh["index"], sh["of"], sh["name"]), ("me@bench", 1, 1, "fake-0101-120000"))
        self.assertIn('nullius_app=${NULLIUS_STANDARD:-}', sh["script"])                 # execution's explicit source or payload
        self.assertNotIn("--shard", sh["script"])
        self.assertIn("as you on me@bench", " ".join(out["notes"]))

    def test_several_machines_are_one_shard_each_under_one_launch(self):
        out = recipe.compile(a_recipe(where=["local", "me@bench", "gpu-box"]), defs())
        self.assertEqual(out["errors"], [])
        self.assertEqual([(sh["where"], sh["name"]) for sh in out["shards"]],
                         [("local", "fake-0101-120000-shard-1of3"), ("me@bench", "fake-0101-120000-shard-2of3"),
                          ("gpu-box", "fake-0101-120000-shard-3of3")])
        for i, sh in enumerate(out["shards"], 1):
            self.assertIn(f"--name fake-0101-120000-shard-{i}of3", sh["script"])
            self.assertIn(f"--shard {i}/3 --launch fake-0101-120000 --from-run", sh["script"])
            self.assertEqual(sh["jobs"], [{"name": sh["name"], "agent": "fake", "dataset": "fakebench", "launch": "fake-0101-120000"}])
        self.assertEqual([j["name"] for j in out["jobs"]], [sh["name"] for sh in out["shards"]])
        self.assertEqual(len(out["parts"]), 3)
        self.assertIn("3 shards, one per machine", out["review"][-1][2])
        self.assertIn("of each shard", out["review"][-2][2])                                 # a shard's limit is its own

    def test_the_container_backend_needs_no_yes_and_says_it_needs_docker(self):
        out = recipe.compile(a_recipe(where="me@bench", backend="container", unsandboxed=False), defs())
        self.assertEqual(out["errors"], [])
        self.assertTrue(out["docker"])
        self.assertIn("--backend container", out["script"]); self.assertNotIn("--unsandboxed", out["script"])
        self.assertEqual(recipe.compile(a_recipe(where="me@bench", backend="docker", unsandboxed=False), defs()), out)   # its earlier name
        self.assertFalse(recipe.compile(a_recipe(), defs())["docker"])
        self.assertEqual(recipe.compile(a_recipe(backend="vm"), defs())["errors"][0]["step"], recipe.STEP["where"])

    def test_a_machine_that_is_not_one_is_refused(self):
        for where in ([], ["local", "local"], "not a host!"):
            out = recipe.compile(a_recipe(where=where), defs())
            self.assertEqual([e["step"] for e in out["errors"]], [recipe.STEP["where"]], where)


if __name__ == "__main__":
    unittest.main()
