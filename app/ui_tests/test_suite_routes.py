"""A suite on its pages and from the builder: a group of the Benchmarks page, its own page, Review of its members, and a
Run that starts one run of the suite command for each participant, a shard of it on each machine.
The suite is the fixture's (tests/fixtures/suites), a user entry here."""
from __future__ import annotations

import argparse
import json
import os
import re
import shlex
import shutil
import subprocess
import tempfile
import unittest
from contextlib import ExitStack
from html import unescape
from pathlib import Path
from unittest.mock import patch

from nullius import execution, prerequisites, workspace
from nullius.recipes import store
from nullius.standard import cli
from nullius.standard.contract import definitions
from nullius.standard.pages import recipe as recipe_
from nullius.standard.runner import suites
from .test_rerun_page import standard_job
from .test_routes import web
from .builder_support import CompilerCase


FIXTURE = Path(__file__).resolve().parents[1] / "tests" / "fixtures" / "suites"
CHECKS = {"version": 1, "harness": "standard", "name": "smoke-checks", "benchmark": "smoke", "others": ["nop"], "provider": "openai",
          "model": "", "where": "local"}
AGENT = dict(CHECKS, name="smoke-agent", others=["opencode"], model="gpt-5-mini", unsandboxed=True, max_usd=1)


class SuiteRoutes(unittest.TestCase):
    def setUp(self):
        self.stack = ExitStack(); self.addCleanup(self.stack.close)
        self.tmp = Path(tempfile.mkdtemp(prefix="nullius-suite-")); self.addCleanup(shutil.rmtree, self.tmp, True)
        shutil.copytree(FIXTURE, self.tmp / "catalogue" / "suites")
        self.stack.enter_context(patch.dict(os.environ, {"HOSTS": "", "RUNS_DIR": str(self.tmp / "runs"), "OPENAI_API_KEY": "sk-0123456789abcdef",
                                                         "NULLIUS_CATALOGUE": str(self.tmp / "catalogue")}))
        self.stack.enter_context(patch.dict(web.app.config, TESTING=True))
        self.stack.enter_context(patch.dict(execution.EXECUTIONS, clear=True))
        self.stack.enter_context(patch.object(prerequisites, "docker_here", lambda fresh=False: None))
        self.stack.enter_context(patch.object(web.execute, "unpriced", lambda models: []))
        self.stack.enter_context(patch.object(web.shared, "WS_HOME", str(self.tmp / "workspaces")))
        self.stack.enter_context(patch.dict(web.shared.STATE, {"workspace": None, "roots": [], "job_roots": []}))
        self.started = []
        # started, and left waiting: no thread runs anything
        self.stack.enter_context(patch.object(execution.Execution, "start", lambda ex: self.started.append(ex) or ex))
        self.client = web.app.test_client()
        r = self.client.get("/new-run"); self.addCleanup(r.close)
        with self.client.session_transaction() as s:
            self.headers = {"Origin": "http://localhost", "X-CSRF-Token": s["csrf"]}

    def get(self, url):
        r = self.client.get(url); self.addCleanup(r.close)
        return r

    def post(self, url, body):
        r = self.client.post(url, data=json.dumps(body), content_type="application/json", headers=self.headers)
        self.addCleanup(r.close); return r

    def review(self, recipe):
        return {row[1]: row[2] for row in self.post("/new-run/runner", {"recipe": recipe}).get_json()["review"]}

    def test_review_lists_every_member_who_runs_it_and_the_unsupported_ones(self):
        out = self.post("/new-run/runner", {"recipe": AGENT}).get_json()
        self.assertEqual(out["errors"], [])
        rows = {row[1]: row[2] for row in out["review"]}
        self.assertEqual(rows["Suite"], "Suite smoke test 2026-12 · 6 benchmarks · 7 tasks")
        self.assertEqual(rows["GSM8K · GSM8K test"], "2 tasks · OpenCode")
        self.assertEqual(rows["LongMemEval · LongMemEval · evidence sessions only"], "1 task · its own procedure")
        self.assertEqual(rows["OSWorld1 · All tasks"], "1 task · OpenCode")             # over ACP: every port, whatever its kits scored
        self.assertEqual(rows["Scope"], "7 tasks · 6 runs, one after the other · 1 at a time")
        # a port it cannot be given: a CLI without the session's MCP servers has no desktop
        rows = self.review(dict(AGENT, others=["digitalmate"]))
        self.assertRegex(rows["OSWorld1 · All tasks"], r"^1 task · unsupported: needs agent.computer/v1 \(.*\), which DigitalMate 0.1.13 does not offer$")
        rows = self.review(AGENT)
        self.assertEqual(rows["Spending cap"], "$1.00 for each member")              # as the command takes --max-usd
        # several machines: the cap is split between them first, as any run's
        rows = self.review(dict(AGENT, where=["local", "me@far"]))
        self.assertEqual(rows["Spending cap"], "$1.00 for each member · $0.50 on each of 2 machines")
        # what one member's run would refuse is refused here
        errors = self.post("/new-run/runner", {"recipe": dict(AGENT, unsandboxed=False)}).get_json()["errors"]
        self.assertIn("OpenCode would run as you, not sandboxed", " ".join(e["message"] for e in errors))
        errors = self.post("/new-run/runner", {"recipe": dict(AGENT, others=[])}).get_json()["errors"]
        self.assertEqual([e["message"] for e in errors], ["Choose who runs Suite smoke test: an agent, a Module or a check."])

    def test_a_need_some_members_alone_have_is_said_of_them_and_run_still_goes_for_the_others(self):
        # the null control runs OSWorld1, whose VMs need docker; what every member needs still holds Run
        real = shutil.which
        with patch.object(prerequisites.shutil, "which", lambda n, *a, **k: None if n == "docker" else real(n, *a, **k)):
            out = self.post("/new-run/prerequisites", {"recipe": dict(AGENT, others=["opencode", "nop"])}).get_json()
        rows = {r["name"]: r for m in out["machines"] for r in m["rows"] if r["state"] == "missing"}
        self.assertEqual((rows["setup:docker"]["members"], out["ready"]), (["OSWorld1 · All tasks"], True))
        self.assertTrue(all(r.get("members") for r in rows.values()), rows)
        self.assertFalse(prerequisites.ready([{"rows": [prerequisites.row("python3", "missing")]}]))

    def test_run_with_two_agents_and_a_module_starts_the_suite_command_for_each_and_each_runs_the_members_it_fits(self):
        recipe = dict(AGENT, name="trio", others=["opencode", "digitalmate", "mem0@2.2.1"])
        rows = self.review(recipe)
        self.assertEqual(rows["GSM8K · GSM8K test"], "2 tasks · OpenCode · DigitalMate 0.1.13 · Mem0 2.2.1 unsupported: GSM8K takes an agent, and Mem0 is a Module")
        self.assertEqual(rows["LongMemEval · LongMemEval · evidence sessions only"], "1 task · its own procedure")   # whoever runs the suite
        self.assertRegex(rows["τ³-bench · Banking knowledge"], r"^1 task · OpenCode · DigitalMate 0.1.13 unsupported: needs agent.tools/v1 .* · Mem0 2.2.1 unsupported: ")
        r = self.post("/run", {"recipe": recipe})
        self.assertTrue(r.get_json()["ok"], r.get_json())
        [ex] = self.started                                                           # one run: a part each, one after the other
        self.assertEqual([p["id"] for p in ex.plan.parts], ["opencode", "digitalmate-0.1.13", "mem0-2.2.1"])
        for part, who, word in zip(ex.plan.parts, recipe["others"], ("opencode", "digitalmate-0.1.13", "mem0-2.2.1")):
            self.assertIn(f"exec nullius standard run smoke@2026-12 {who} --model gpt-5-mini --provider openai -j 1 --max-usd 1 --name trio-{word} ", part["script"])
        agents = ["gsm8k.test", "humaneval.humaneval", "simpleqa.simpleqa", "longmemeval.longmemeval_oracle"]
        ran = {"opencode": agents + ["osworld1.test_all", "tau3-bench.banking_knowledge"],
               "digitalmate-0.1.13": [m for m in agents if m != "humaneval.humaneval"],   # its CLI lacks agent.workspace/v1
               "mem0-2.2.1": ["longmemeval.longmemeval_oracle"]}
        self.assertEqual([(j["name"], j["launch"]) for j in ex.plan.jobs], [(f"trio-{w}__{m}", f"trio-{w}") for w, members in ran.items() for m in members])
        # what each does not run is its plan's, which its command records in each of its jobs
        every, d = [m["id"] for m in suites.find("smoke")["members"]], recipe_._all()
        for who, word in zip(recipe["others"], ran):
            p = suites.plan(suites.find("smoke"), d, who, model="gpt-5-mini", provider="openai")
            self.assertEqual(([x["member"] for x in p["unsupported"]], p["word"]), ([m for m in every if m not in ran[word]], word))

    def test_what_the_command_refuses_of_a_recipe_is_refused_at_review_a_field_each(self):
        out = self.post("/new-run/runner", {"recipe": dict(AGENT, start_with={"gsm8k.test": {"count": 1}}, task_sets={"gsm8k.test": "first"},
                                                           bench_options={"mode": "x"}, datasets=["gsm8k.test"])}).get_json()
        self.assertEqual([e["message"] for e in out["errors"]], [f"{flag}: a suite fixes each member's tasks and options."
                                                                  for flag in ("--start-with", "--set", "--bench-option")])
        every = [m["id"] for m in suites.find("smoke")["members"]]                    # as the builder writes them
        out = self.post("/new-run/runner", {"recipe": dict(AGENT, limit="", start_with={}, task_sets={}, bench_options={}, datasets=every)}).get_json()
        self.assertEqual(out["errors"], [])

    def test_selected_members_alone_reach_review_prerequisites_commands_and_saved_runs(self):
        selected = dict(AGENT, datasets=["gsm8k.test"], where=["local", "me@far"])
        out = self.post("/new-run/runner", {"recipe": selected}).get_json()
        self.assertEqual(out["errors"], [])
        compiled = recipe_.compile(selected)
        self.assertEqual(out["review"], compiled["review"])
        rows = {r[1]: r[2] for r in out["review"]}
        self.assertEqual(rows["Suite"], "Suite smoke test 2026-12 · 1 benchmark · 2 tasks")
        self.assertEqual(rows["Scope"], "2 tasks · 1 run, one after the other · 1 at a time")
        self.assertEqual([h["member"] for h in compiled["hosts"]], ["GSM8K · GSM8K test"])
        self.assertEqual(compiled["roles"], {})
        self.assertNotIn("OSWorld1 · All tasks", rows)
        for shard in compiled["shards"]:
            words = shlex.split(shard["command"])[2:]
            self.assertIn("--max-usd 0.5", shard["command"])
            with patch.object(cli, "_run_suite", return_value=0) as dispatched, patch.object(cli, "_exit_on_term"):
                self.assertEqual(cli.main(words), 0)
            args, suite = dispatched.call_args.args
            self.assertEqual(args.member, selected["datasets"])
            planned = suites.plan(suites.select(suite, args.member), recipe_._all(), args.other)
            self.assertEqual(planned["unsupported"], [])
            self.assertEqual([r["member"] for r in planned["runs"]], selected["datasets"])
            self.assertEqual(len(shard["jobs"]), 1)
        with patch.object(store, "root", return_value=str(self.tmp / "recipes")):
            for ids in (["gsm8k.test"], []):
                store.save(dict(selected, datasets=ids))
                self.assertEqual(store.listing()[0]["recipe"]["datasets"], ids)
        with patch.dict(os.environ, {"HOSTS": "me@far"}), patch.object(prerequisites, "check_host", lambda *a, **k: []):
            started = self.post("/run", {"recipe": selected}).get_json()
        self.assertTrue(started["ok"], started)
        self.assertTrue(all(ex.plan.recipe["datasets"] == selected["datasets"] for ex in self.started))
        self.assertTrue(all("--member gsm8k.test" in ex.plan.parts[0]["script"] for ex in self.started))

    def test_empty_unknown_and_legacy_member_selections(self):
        legacy = self.post("/new-run/runner", {"recipe": AGENT}).get_json()
        every = [m["id"] for m in suites.find("smoke")["members"]]
        explicit = self.post("/new-run/runner", {"recipe": dict(AGENT, datasets=every)}).get_json()
        self.assertEqual(explicit, legacy)
        for ids, why in (([], "Choose at least one suite member."), (["gone"], "Unknown suite members: gone.")):
            out = self.post("/new-run/runner", {"recipe": dict(AGENT, datasets=ids)}).get_json()
            self.assertEqual(out["errors"], [{"step": 2, "message": why}])
            self.assertEqual(out["jobs"], [])
            compiled = recipe_.compile(dict(AGENT, datasets=ids))
            self.assertEqual((compiled["parts"], compiled["script"]), ([], ""))
            self.assertFalse(self.post("/run", {"recipe": dict(AGENT, datasets=ids)}).get_json()["ok"])
        self.assertEqual(self.started, [])

    def test_agent_cards_match_only_selected_members(self):
        url = "/new-run/agents?benchmark=smoke&members=" + json.dumps(["gsm8k.test"])
        page = self.get(url).get_data(as_text=True)
        card = re.search(r'<article[^>]*id="pick-digitalmate.*?</article>', page, re.S).group(0)
        self.assertNotIn("Cannot run", card)
        self.assertNotIn("disabled", card)
        self.assertNotIn("OSWorld1", page)

    def test_member_edits_reconcile_choices_only_from_a_successful_current_grid(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("Node is required for the member interaction")
        page = self.get("/new-run").get_data(as_text=True)
        schema = json.loads(re.search(r'<script id="nb-schema" type="application/json">(.*?)</script>', page, re.S)[1])
        grid = lambda ids: self.get("/new-run/agents?benchmark=smoke&members=" + json.dumps(ids)).get_data(as_text=True)
        every = [m["id"] for m in suites.find("smoke")["members"]]
        folder = Path(__file__).resolve().parents[1] / "static" / "builder"
        source = (folder / "command-builder.js").read_text()
        cut = lambda start, end: source[source.index(start):source.index(end, source.index(start))]
        handlers = [next(line.strip()[5:] for line in source.splitlines() if f"else if(d.{name})" in line)
                    for name in ("stdMembers", "stdDataset")]
        program = (f"const C=require({json.dumps(str(folder / 'command-builder-core.js'))})({json.dumps(schema)});"
                   f"const {{memberChoices}}=require({json.dumps(str(folder / 'command-builder.js'))});"
                   f"const full={json.dumps(grid(every))}, narrow={json.dumps(grid(['gsm8k.test']))};" + r'''
let current; const r=()=>current, memberEdits=memberChoices({C,r}), grids=[{}, {slot:'nb-agent-grid',view:'cards',url:rec=>JSON.stringify(rec.datasets)}];
const requests=[], nulliusFetch=()=>new Promise(resolve=>requests.push(resolve)), slot={removeAttribute(){}};
const $=()=>slot, placeGrid=()=>{}, renderForm=()=>{}, refreshPlan=()=>{}, status=()=>{};
const document={createElement:()=>({querySelectorAll(){return [...this.innerHTML.matchAll(/data-pick="([^"]+)"/g)].map(m=>{
  const tag=this.innerHTML.slice(this.innerHTML.lastIndexOf('<article',m.index),m.index).split('>')[0];
  const ways=tag.match(/data-ways="([^"]+)"/);
  return {dataset:{pick:m[1]},closest:()=>ways?{dataset:{ways:ways[1].replace(/&#34;|&quot;/g,'"')}}:null};
});}})};
''' + cut("  const gridChoices =", "  grids.forEach(") + cut("  async function loadGrid(", "  function modelChoiceCards(")
                   + "const handlers=" + json.dumps(handlers) + ";"
                   + r'''
const click=d=>new Function('C','r','d','membersChanged',handlers[d.stdMembers?0:1])(C,r,d,membersChanged);
const fresh=()=>{current=C.createStandard('smoke');current.datasets=['gsm8k.test'];current.others=['digitalmate@0.1.13','opencode','nop','pi'];current.options={'digitalmate@0.1.13':{keep:'no'},opencode:{keep:'yes'},pi:{way:'acp'}};};
const answer=async(index,html,ok=true)=>{requests[index]({ok,text:async()=>html});await new Promise(setImmediate);};
const picks=()=>[...current.others], out={};
(async()=>{
  fresh();click({stdMembers:'all'});click({stdMembers:'none'});click({stdDataset:'gsm8k.test'});
  await answer(0,full);out.stale=picks();await answer(1,narrow);out.current=picks();
  fresh();click({stdMembers:'all'});await answer(2,full,false);out.failed=picks();
  const g=grids[1];g.ref=g.url(current);loadGrid(g,g.ref);await answer(3,full);
  out.repaired=picks();out.options=current.options;
  click({stdMembers:'none'});out.none=[current.datasets,picks(),requests.length];
  click({stdMembers:'all'});await answer(4,full);out.all=picks();
  fresh();click({stdMembers:'all'});current=C.fromJSON(JSON.stringify(current));await answer(5,full);out.loaded=picks();
  g.ref=g.url(current);loadGrid(g,g.ref);await answer(6,full);out.rendered=picks();
  fresh();current.options.pi.way='cli';click({stdMembers:'all'});await answer(7,full);out.cli=picks();out.cliOptions=current.options;
  process.stdout.write(JSON.stringify(out));
})();
''')
        got = json.loads(subprocess.run([node, "-"], input=program, check=True, capture_output=True, text=True, timeout=15).stdout)
        original = ["digitalmate@0.1.13", "opencode", "nop", "pi"]
        for state in ("stale", "current", "failed", "loaded", "rendered"):
            self.assertEqual(got[state], original, state)
        self.assertEqual(got["repaired"], ["opencode", "nop"])
        self.assertEqual(got["options"], {"opencode": {"keep": "yes"}})
        self.assertEqual(got["none"], [[], ["opencode", "nop"], 4])
        self.assertEqual(got["all"], ["opencode", "nop"])
        self.assertEqual(got["cli"], ["opencode", "nop", "pi"])
        self.assertEqual(got["cliOptions"], {"opencode": {"keep": "yes"}, "pi": {"way": "cli"}})

    def test_each_model_is_sent_as_the_provider_serves_it_and_one_it_cannot_list_is_refused_at_review(self):
        recipe = dict(AGENT, provider="openrouter", model="gpt-5-mini")
        out = recipe_.compile(recipe)
        self.assertEqual(out["errors"], [])
        self.assertIn("run smoke@2026-12 opencode --model openai/gpt-5-mini --provider openrouter ", out["shards"][0]["command"])
        self.assertEqual(self.review(recipe)["Model"], "OpenRouter · openai/gpt-5-mini")
        errors = self.post("/new-run/runner", {"recipe": dict(recipe, model="mystery-1")}).get_json()["errors"]
        self.assertIn("OpenRouter lists no model mystery-1: enter it as OpenRouter lists it, maker/model.", [e["message"] for e in errors])
        # the judge's model likewise
        self.assertIn(" --judge-model openai/gpt-4.1-mini ", recipe_.compile(dict(recipe, judge_model="gpt-4.1-mini"))["shards"][0]["command"])
        errors = self.post("/new-run/runner", {"recipe": dict(recipe, judge_model="mystery-1")}).get_json()["errors"]
        self.assertIn("OpenRouter lists no model mystery-1: enter it as OpenRouter lists it, maker/model.", [e["message"] for e in errors])

    def test_a_task_limit_is_each_member_s(self):
        self.assertEqual(self.review(dict(AGENT, limit=1))["Scope"], "6 tasks, the first 1 of each member · 6 runs, one after the other · 1 at a time")
        self.assertIn(" --provider openai --limit 1 -j 1 ", recipe_.compile(dict(AGENT, limit=1))["shards"][0]["command"])
        # a bad one is said once, at its field, in the suite's noun, never once per member in each member's
        for bad in (-3, 0, "x", 2.5):
            with self.subTest(bad=bad):
                errors = recipe_.compile(dict(AGENT, limit=bad))["errors"]
                self.assertEqual([(e["message"], e.get("field")) for e in errors if "whole number" in e["message"]],
                                 [("Number of tasks: a whole number of at least 1, or empty for all.", "limit")])

    def test_a_reasoning_level_on_the_judge_s_model_is_in_the_command_which_keeps_it_from_the_members_without_a_judge(self):
        recipe = dict(AGENT, judge_model="gpt-4.1-mini", reasoning={"judge": "high"})
        self.assertEqual(self.post("/new-run/runner", {"recipe": recipe}).get_json()["errors"], [])
        out = recipe_.compile(recipe)
        self.assertIn("--judge-model gpt-4.1-mini --name smoke-agent --unsandboxed --reasoning gpt-4.1-mini=high --from-run", out["shards"][0]["command"])
        a = argparse.Namespace(model="gpt-5-mini", judge_model="gpt-4.1-mini", simulator_model=None)
        self.assertEqual([cli._for_member(["gpt-4.1-mini=high"], a, roles) for roles in ([], ["judge"])], [None, ["gpt-4.1-mini=high"]])

    def test_the_command_s_options_are_the_recipe_s_as_a_benchmark_s_are_written(self):
        out = recipe_.compile(AGENT)
        self.assertEqual(out["confirm"], "Run 7 tasks of Suite smoke test 2026-12 with OpenCode?")
        self.assertIn("run smoke@2026-12 opencode --model gpt-5-mini --provider openai -j 1 --max-usd 1 --name smoke-agent --unsandboxed --from-run",
                      out["shards"][0]["command"])
        out = recipe_.compile(dict(AGENT, where=["local", "me@far"], repeat=2, retries=1, max_usd_per_unit=0.5, timeouts={"score": 1.5}, max_calls=9,
                                   exchanges="text", options={"opencode": {"reasoning_effort": "low"}}))
        self.assertEqual(out["errors"], [])
        self.assertIn("-j 1 --attempts 2 --retries 1 --max-usd 0.5 --max-usd-per-unit 0.5 --timeout score=90 --max-calls 9 --exchanges text "
                      "--name smoke-agent --option reasoning_effort=low --unsandboxed --shard 2/2 --from-run", out["shards"][1]["command"])

    def test_the_builder_offers_the_suite_its_members_as_datasets_and_its_agents_and_checks_to_run_it(self):
        got = recipe_.choices()
        page = next(b for b in got["benchmarks"] if b["key"] == "smoke")
        self.assertEqual(([x["id"] for x in page["datasets"]], [v["version"] for v in page["versions"]]),
                         ([m["id"] for m in suites.find("smoke")["members"]], ["2026-12"]))
        # its judged members' official judges: the Model step offers a judge, as a judged benchmark's does
        self.assertEqual((page["judged"], page["judge"], page["judge_retired"]), (True, "gpt-4.1-2025-04-14, gpt-4o-2024-08-06", False))
        fits = got["fits"]["smoke"]
        self.assertEqual((fits["opencode"], fits["nop"], fits["oracle"]), ([], [], []))
        self.assertEqual([fits[m["_ref"]] for m in definitions.load("module")[0]], [[]])       # a Module too: the suite command fits it
        # the saved recipes' benchmarks alone
        self.assertNotIn("smoke", recipe_.choices(benchmark_keys={"gsm8k"})["fits"])
        self.assertIn("smoke", [b["key"] for b in recipe_.choices(benchmark_keys={"smoke"})["benchmarks"]])

    def test_the_agent_step_hides_any_selected_mismatch_but_explicit_partial_runs_still_work(self):
        for view in ("cards", "table"):
            html = self.get("/new-run/agents?benchmark=smoke&view=" + view).get_data(as_text=True)
            self.assertIn('data-pick="opencode"', html)
            for who in ("digitalmate@0.1.13", "mem0@2.2.1", "swe-agent"):
                self.assertNotIn(f'data-pick="{who}"', html)
        # Explicit saved/CLI partial plans retain their unsupported records and independent Original members.
        rows = self.review(dict(AGENT, others=["mem0@2.2.1"]))
        self.assertEqual(rows["LongMemEval · LongMemEval · evidence sessions only"], "1 task · its own procedure")
        for member in ("GSM8K · GSM8K test", "HumanEval", "SimpleQA", "OSWorld1 · All tasks", "τ³-bench · Banking knowledge"):
            self.assertRegex(rows[member], r"^\d tasks? · unsupported: .* takes an agent, and Mem0 is a Module$")
        # Only a fixed procedure selected: it demands no unused ports from the launch's participant.
        url = "/new-run/agents?benchmark=smoke&members=" + json.dumps(["longmemeval.longmemeval_oracle"])
        html = self.get(url).get_data(as_text=True)
        self.assertIn('data-pick="mem0@2.2.1"', html)
        self.assertIn('data-pick="swe-agent"', html)
        own = self.tmp / "catalogue" / "suites" / "smoke" / "suite.json"
        own.write_text(own.read_text().replace('"longmemeval": {"setup": "model"},', ""))
        html = self.get(url).get_data(as_text=True)
        self.assertIn('data-pick="mem0@2.2.1"', html)
        self.assertNotIn('data-pick="swe-agent"', html)

    def test_a_gone_member_pin_hides_candidates_but_stays_named_in_explicit_partial_review(self):
        tasks = self.tmp / "catalogue" / "suites" / "smoke" / "2026-12.json"
        tasks.write_text(tasks.read_text().replace("3101c7d5072418e28b9008a6636bde82a006892c", "c" * 40))      # GSM8K's
        html = self.get("/new-run/agents?benchmark=smoke").get_data(as_text=True)
        self.assertNotIn('data-pick="opencode"', html)
        self.assertEqual(self.review(AGENT)["GSM8K"], "2 tasks · unsupported: its pin is gone")       # as Review says it

    def test_run_starts_one_run_of_the_suite_command_and_on_several_machines_the_same_command_with_its_shard(self):
        members = [m["id"] for m in suites.find("smoke")["members"]]
        r = self.post("/run", {"recipe": CHECKS})
        self.assertTrue(r.get_json()["ok"], r.get_json())
        [ex] = self.started
        self.assertEqual([p["id"] for p in ex.plan.parts], ["nop"])
        self.assertIn("exec nullius standard run smoke@2026-12 nop --provider openai -j 1 --name smoke-checks --from-run", ex.plan.parts[0]["script"])
        self.assertEqual([(j["name"], j["launch"]) for j in ex.plan.jobs], [(f"smoke-checks__{m}", "smoke-checks") for m in members])
        self.started.clear(); execution.EXECUTIONS.clear()
        with patch.dict(os.environ, {"HOSTS": "me@far"}), patch.object(prerequisites, "check_host", lambda host, needs, setups=None, **kw: []):
            r = self.post("/run", {"recipe": dict(CHECKS, where=["local", "me@far"])})
        self.assertTrue(r.get_json()["ok"], r.get_json())
        self.assertEqual([(ex.plan.name, ex.plan.host and ex.plan.host.entry) for ex in self.started],
                         [("smoke-checks-shard-1of2", None), ("smoke-checks-shard-2of2", "me@far")])
        for i, ex in enumerate(self.started, 1):
            self.assertIn(f"--name smoke-checks --shard {i}/2 --from-run", ex.plan.parts[0]["script"])
            self.assertEqual([j["name"] for j in ex.plan.jobs], [f"smoke-checks__{m}__shard-{i}of2" for m in members])

    def test_a_judge_s_own_provider_runs_and_reaches_only_the_members_judged(self):
        recipe = dict(AGENT, judge_provider="openrouter", judge_model="openai/gpt-4.1-mini")
        with patch.dict(os.environ, {"OPENROUTER_API_KEY": "sk-or-0123456789abcdef"}):
            r = self.post("/run", {"recipe": recipe})
        self.assertTrue(r.get_json()["ok"], r.get_json())
        [ex] = self.started
        self.assertIn("--judge-model openai/gpt-4.1-mini --judge-provider openrouter", ex.plan.parts[0]["script"])
        # the command hands them to the member with a judge alone (suites.roles), as Review compiled each member
        p = suites.plan(suites.find("smoke@2026-12"), recipe_._all(), "opencode", model="gpt-5-mini", provider="openai", judge_model="openai/gpt-4.1-mini")
        self.assertEqual({r_["member"]: r_["roles"] for r_ in p["runs"] if r_["roles"]},
                         {"simpleqa.simpleqa": ["judge"], "longmemeval.longmemeval_oracle": ["judge"],
                          "tau3-bench.banking_knowledge": ["judge", "simulator"]})

    def test_what_a_member_needs_of_a_machine_is_asked_at_review_of_every_machine(self):
        recipe = dict(AGENT, where=["local", "me@far"])
        probe = {"ok": True, "missing": ["srt", "bwrap"], "engine": "docker", "docker": True, "docker_ok": True, "hostname": "far", "uv": True}
        with patch.dict(os.environ, {"HOSTS": "me@far"}), patch("shutil.which", lambda p: "/x/" + p), \
                patch.object(prerequisites.hosts, "test", lambda host, programs=(): probe):
            got = self.post("/new-run/prerequisites", {"recipe": recipe}).get_json()
        self.assertTrue(got["ready"])                                    # one member's need: that member fails as it starts
        far = {row["label"]: (row["state"], row["detail"], row.get("members")) for row in got["machines"][1]["rows"]}
        self.assertEqual(far["Sandbox runtime"], ("missing", "srt, bwrap not on PATH", ["τ³-bench · Banking knowledge"]))

    def test_the_pages_list_the_suite_apart_and_its_members(self):
        page = self.get("/benchmarks").get_data(as_text=True)
        self.assertLess(page.index('<h3 aria-level="2">Suites</h3>'), page.index('href="/suites/smoke"'))
        self.assertLess(page.index('<h3 aria-level="2">Benchmarks</h3>'), page.index('<h3 aria-level="2">Suites</h3>'))
        for url in ("/benchmarks", "/new-run/benchmarks"):
            cards = self.get(url).get_data(as_text=True)
            suite = next(c for c in re.findall(r'<article\b.*?</article>', cards, re.S) if 'href="/suites/smoke"' in c or 'data-pick="smoke"' in c)
            self.assertIn('data-f-category="Coding&#10;', suite)
            self.assertNotIn('class="cat-tag"', suite)
        for url in ("/benchmarks?view=table", "/new-run/benchmarks?view=table"):    # a table too, by heading rows
            table = self.get(url).get_data(as_text=True)
            self.assertLess(table.index('data-sort-group="0"><td'), table.index("smoke"))
            self.assertLess(table.index('data-sort-group="0"><td'), table.index('data-sort-group="1"><td'))
            self.assertIn("smoke", table[table.index('data-sort-group="1"><td'):])
            # its category is its members', which the Category filter matches; no category "Suite"
            self.assertRegex(table, r'<tr[^>]*smoke[^>]*data-f-category="Coding&#10;Computer use&#10;Customer service&#10;Factuality&#10;Math&#10;Memory&#10;"')
            self.assertNotIn('"Suite"', table)
            self.assertNotIn(">Suite<", table)
        own = self.get("/suites/smoke")
        self.assertEqual(own.status_code, 200)
        self.assertIn('href="/benchmarks/longmemeval"', own.get_data(as_text=True))
        self.assertIn("Its own procedure", own.get_data(as_text=True))
        self.assertEqual(self.get("/suites/nope").status_code, 404)
        # a member is found by its name
        text = own.get_data(as_text=True)
        self.assertRegex(text, r'data-search="[^"]*gsm8k')
        self.assertIn('href="/benchmarks/gsm8k"', text)                     # no version of its own: its page

    def test_a_member_whose_pin_is_gone_is_said_on_the_suite_s_page_beside_the_others(self):
        tasks = self.tmp / "catalogue" / "suites" / "smoke" / "2026-12.json"
        tasks.write_text(tasks.read_text().replace("3101c7d5072418e28b9008a6636bde82a006892c", "c" * 40)      # GSM8K's
                         .replace('"humaneval"', '"nosuchbench"', 1))                                     # one the catalogue lacks
        text = self.get("/suites/smoke").get_data(as_text=True)
        self.assertIn("test (its pin is gone)", text)
        self.assertRegex(text, r'>GSM8K<')                                      # its benchmark's name, not its key
        self.assertNotRegex(text, r'>gsm8k<')
        self.assertIn(">desktop-env-v1.0.3<", text)                            # a version whole, a commit short
        self.assertIn(">ccccccc<", text)
        self.assertIn('href="/benchmarks/longmemeval"', text)
        self.assertIn("humaneval (not a standard benchmark)", text)
        self.assertNotIn('href="/benchmarks/nosuchbench"', text)                # no page to link to
        self.assertNotIn('href="None"', text)
        self.assertIn("The participant", text)

    def test_a_suite_named_as_a_benchmark_never_takes_its_place(self):
        shutil.copytree(self.tmp / "catalogue" / "suites" / "smoke", self.tmp / "catalogue" / "suites" / "gsm8k")
        out = self.post("/new-run/runner", {"recipe": dict(CHECKS, benchmark="gsm8k", datasets=["test"])}).get_json()
        self.assertEqual((out["errors"], "suite" in out, out["review"][0][1]), ([], False, "Benchmark"))
        self.assertNotIn('href="/suites/gsm8k"', self.get("/benchmarks").get_data(as_text=True))
    def test_a_member_s_job_page_says_the_tasks_its_benchmark_no_longer_has(self):
        line = "smoke@2026-12 lists 1 task that GSM8K's dataset test does not hold: 9999"
        standard_job(self.tmp / "jobs" / "m1", "m1", suite={"key": "smoke", "version": "2026-12", "member": "gsm8k.test", "participant": "nop",
                                                            "unsupported": [], "missing": ["9999"], "missing_line": line})
        web.shared.open_workspace(workspace.create(str(self.tmp / "workspaces"), [str(self.tmp / "jobs")], label="suite"))
        self.assertIn(f'<div class="alert" id="suite-missing">{line}</div>', unescape(self.get("/job/m1").get_data(as_text=True)))

class SuiteSelections(CompilerCase):
    def test_member_choices_survive_normalization_json_and_drafts_including_none(self):
        schema = dict(self.schema, standard=dict(self.schema["standard"]))
        suite = dict(schema["standard"]["benchmarks"][0], key="selection", ref="selection", suite=True, versions=[],
                     datasets=[{"id": "first.all"}, {"id": "second.all"}])
        schema["standard"]["benchmarks"] = schema["standard"]["benchmarks"] + [suite]
        out = self.js('const r=C.createStandard("selection"), initial=r.datasets;'
                      'const choices=[initial,["second.all"],[]].map(ids=>{r.datasets=ids;C.setStandardBenchmark(r,"selection");'
                      'const json=C.fromJSON(JSON.stringify(r));const draft=C.unpackDraft(C.packDraft({recipe:r,step:2,tab:"select"}));'
                      'return [r.datasets,json.datasets,draft.recipe.datasets];});'
                      'delete r.datasets;const old=C.fromJSON(r);process.stdout.write(JSON.stringify({initial,choices,old:old.datasets}));', schema=schema)
        self.assertEqual(out["initial"], ["first.all", "second.all"])
        self.assertEqual(out["old"], out["initial"])
        self.assertEqual(out["choices"], [[ids, ids, ids] for ids in (out["initial"], ["second.all"], [])])


if __name__ == "__main__":
    unittest.main()
