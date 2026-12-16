"""A benchmark's setups: the schema of ``setups``, the original that takes only
the paper's models and the model setup that puts another in their place, a
run of each through the relay against a local fake endpoint, the job's record
of which setup ran, and the builder's recipe. No key, no network."""
from __future__ import annotations

import json
import io
import os
import shutil
import tempfile
import threading
import unittest
from unittest.mock import patch
from contextlib import redirect_stdout
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from nullius import ondisk
from nullius.standard.contract import definitions, match
from nullius.standard.pages import recipe
from nullius.standard.requirements import hostreq, install
from nullius.standard.runner import rerun, run

# A paper's benchmark in miniature: two conversations, each answered by the upstream's own code (``answer``) in one
# call to the model it is asked as, and scored by whether the reply came back.
DRIVER = '''import json, os, sys, urllib.request
from nullius.standard.protocols.jsonl import serve
def units(dataset, setup=None):
    return {"units": ["c1", "c2"] if setup else ["c1:0", "c1:1", "c2:0"]}
def answer(unit, dir, setup, model, base_url, key):
    req = urllib.request.Request(base_url + "/chat/completions", headers={"Content-Type": "application/json", "Authorization": "Bearer " + key},
                                 data=json.dumps({"model": model, "messages": [{"role": "user", "content": unit}]}).encode())
    text = json.load(urllib.request.urlopen(req))["choices"][0]["message"]["content"]
    if not text:
        raise RuntimeError("the reply had no text")
    return {"answer": text}
def score(unit, dir, transcript, answer, setup=None):
    return {"reward": 1.0 if answer and unit in answer else 0.0, "detail": {"setup": setup, "asked": [t.get("asked") for t in transcript]}}
serve({"units": units, "setup": lambda unit, dir: {"prompt": unit}, "answer": answer, "score": score})
'''
# A driver sent each request's deadline (driver.deadline) that bounds its answerer as one bounds a long upstream: 3 s
# before that deadline, else before the benchmark's limits.turn_seconds (20), ending it with a reason of its own.
BOUNDED = '''import time
from nullius.standard.protocols.jsonl import serve
class AgentTimeoutError(Exception):
    pass
def answer(unit, dir, setup, model, base_url, key, deadline=None):
    time.sleep(max(0.0, (deadline or time.time() + 20) - 3 - time.time()))
    raise AgentTimeoutError("the upstream did not end 3 s before its deadline")
serve({"units": lambda dataset, setup=None, deadline=None: {"units": ["c1", "c2"]}, "answer": answer,
       "score": lambda unit, dir, transcript, answer, setup=None, deadline=None: {"reward": 0.0, "detail": {}}})
'''
SETUPS = {"original": {"summary": "The paper's own reader on a whole conversation.", "models": ["paper-1", "paper-1-16k"],
                       "default": "paper-1", "served_as": {"paper-1-16k": "paper-1"}, "providers": {"custom": "", "openrouter": "vendor/"},
                       "units": {"noun": "conversation", "nouns": "conversations"}},
          "model": {"summary": "The same reader, another model.", "runs_as": "paper-1"}}


class Echo(BaseHTTPRequestHandler):
    """A model that says back the last message; silent when told to be."""
    silent = False

    def log_message(self, *a):
        pass

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        text = "" if Echo.silent else "you said: " + body["messages"][-1]["content"]
        out = json.dumps({"choices": [{"message": {"role": "assistant", "content": text}}],
                          "usage": {"prompt_tokens": 11, "completion_tokens": 3,
                                    "completion_tokens_details": {"reasoning_tokens": 3 if Echo.silent else 0}}}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(out)))
        self.end_headers()
        self.wfile.write(out)


def bench(root: str, setups=SETUPS) -> dict:
    here = os.path.join(root, "paperbench")
    os.makedirs(here, exist_ok=True)
    with open(os.path.join(here, "driver.py"), "w") as f:
        f.write(DRIVER)
    d = {"schema": "nullius.benchmark/v1", "key": "paperbench", "label": "Paper bench",
         "summary": "Each question is a unit for a memory; the paper answers a conversation at a time.",
         "family": "module", "needs": ["cap.memory/v1"], "driver": {"command": ["python3", "{here}/driver.py"]},
         "datasets": [{"id": "all", "units": 3}], "units": {"noun": "question", "nouns": "questions"},
         "score": {"kind": "score", "says": "the reply names the unit"}, "limits": {"turn_seconds": 20}}
    if setups is not None:
        d["setups"] = setups
    with open(os.path.join(here, "standard.json"), "w") as f:
        json.dump(d, f)
    b, bad = definitions._read(os.path.join(here, "standard.json"), "benchmark", "paperbench")
    assert not bad, bad
    return b


class Schema(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.b = bench(self.tmp, None)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def problems(self, setups):
        return definitions.problems(dict(self.b, setups=setups), "benchmark")

    def test_each_wrong_field_is_named(self):
        o = SETUPS["original"]
        self.assertIn("setups.gold: a setup is one of ('original', 'model')", self.problems({"gold": o}))
        self.assertTrue(any("setups.original.default" in p for p in self.problems({"original": dict(o, default="other")})))
        self.assertTrue(any("setups.original.providers" in p for p in self.problems({"original": dict(o, providers={"azure": ""})})))
        self.assertTrue(any("setups.original.served_as" in p for p in self.problems({"original": dict(o, served_as={"x": "y"})})))
        self.assertIn("setups.model: needs original, whose pipeline it runs", self.problems({"model": SETUPS["model"]}))
        self.assertTrue(any("setups.model.runs_as" in p for p in self.problems(dict(SETUPS, model={"summary": "x", "runs_as": "nope"}))))
        self.assertTrue(any("is not a field" in p for p in self.problems({"original": dict(o, temperature=0)})))
        for value in ("", "qa", [], None):
            self.assertIn("setups.original.answerer: model, agent or pipeline",
                          self.problems({"original": dict(o, answerer=value)}))
        self.assertIn("setups.original.answerer: a reference_agent requires agent",
                      self.problems({"original": dict(o, answerer="model", reference_agent="Reader")}))

    def test_setup_names_are_explicit_and_independent_of_model_choice(self):
        for fields, label in (({}, "Benchmark pipeline"), ({"answerer": "model"}, "Model only"),
                              ({"answerer": "pipeline"}, "Benchmark pipeline"),
                              ({"reference_agent": "Reader"}, "Reader"),
                              ({"answerer": "agent", "reference_agent": "Reader"}, "Reader")):
            b = dict(self.b, setups={**SETUPS, "original": dict(SETUPS["original"], **fields)})
            self.assertEqual(self.problems(b["setups"]), [])
            for method, model in (("original", "paper-1"), ("model", "another")):
                participant, why = definitions.setup(b, method, model, "custom")
                self.assertEqual(why, "")
                self.assertEqual(participant["label"], label)
                self.assertEqual(definitions.setup_label(b, method), label)

    def test_primary_subject_in_the_cli_keeps_agent_compatibility(self):
        from nullius.standard import cli
        b = dict(self.b, family="agent", needs=["agent.task/v1"],
                 setups={"original": dict(SETUPS["original"], answerer="model")})
        agent = {"key": "reader", "label": "Reader", "_kind": "agent", "offers": ["agent.task/v1"]}
        for answerer, expected in (("model", "Models"), ("agent", "Agents"), ("pipeline", "Agents")):
            b["setups"]["original"]["answerer"] = answerer
            self.assertEqual(definitions.EVALUATES[definitions.evaluation_kind(b)], expected)
            self.assertEqual(match.fit(b, agent), [])
            got = {"benchmark": [b], "agent": [agent], "module": []}
            out = io.StringIO()
            with patch.object(cli, "_all", return_value=(got, [])), patch.object(cli.suites, "load", return_value=([], [])), redirect_stdout(out):
                self.assertEqual(cli.cmd_list(None), 0)
            self.assertIn(f"evaluates {expected} · setup", out.getvalue())
            self.assertNotIn("evaluates Models, Agents", out.getvalue())
            self.assertIn("reader fits", out.getvalue())
        self.assertEqual(definitions.evaluation_kind(self.b), "module")
        self.assertEqual(definitions.evaluation_kind({}), "agent")

    def test_provider_specific_names_validate_and_preserve_legacy_prefixes(self):
        orig = dict(SETUPS["original"], served_as={"paper-1": {"openrouter": "maker/paper"}})
        self.assertEqual(self.problems({"original": orig}), [])
        self.assertEqual(definitions.setup_model(orig, "paper-1", "openrouter"), "maker/paper")
        self.assertEqual(definitions.setup_model(orig, "paper-1", "custom"), "paper-1")
        self.assertEqual(definitions.setup_model(SETUPS["original"], "paper-1-16k", "openrouter"), "vendor/paper-1")
        for value in ({}, {"unknown": "m"}, {"openrouter": 1}, {"openrouter": ""}):
            with self.subTest(value=value):
                bad = dict(orig, served_as={"paper-1": value})
                self.assertTrue(any("served_as" in p for p in self.problems({"original": bad})))

    def test_shared_served_id_keeps_first_configuration_and_explicit_names(self):
        orig = dict(SETUPS["original"], served_as={"paper-1": "served", "paper-1-16k": "served"})
        self.assertEqual(definitions.upstream_name(orig, "vendor/served", "openrouter"), "paper-1")
        self.assertEqual(definitions.upstream_name(orig, "paper-1-16k", "openrouter"), "paper-1-16k")
        self.assertEqual(definitions.upstream_name(orig, "unknown", "openrouter"), "unknown")

    def test_an_agent_cannot_take_a_setups_name(self):
        a = {"schema": "nullius.agent/v1", "key": "original"}
        self.assertIn("key: original is the word for a benchmark's setup", definitions.problems(a, "agent"))

class Choosing(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.b = bench(self.tmp)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_the_original_takes_only_the_papers_models_each_as_the_provider_spells_it(self):
        o, _ = definitions.setup(self.b, "original", "", "openrouter")
        self.assertEqual((o["asked"], o["sent"], o["comparable"]), ("paper-1", "vendor/paper-1", True))
        o, _ = definitions.setup(self.b, "original", "paper-1-16k", "custom")
        self.assertEqual((o["asked"], o["sent"]), ("paper-1-16k", "paper-1"))
        o, why = definitions.setup(self.b, "original", "their-model", "custom")
        self.assertIsNone(o)
        self.assertIn("only the paper's models", why)
        o, why = definitions.setup(self.b, "original", "paper-1", "openai")
        self.assertIsNone(o)
        self.assertIn("not served by openai", why)

        orig = dict(SETUPS["original"], providers={"openai": "", "openrouter": "", "custom": ""},
                    served_as={"paper-1-16k": "openai/gpt-4o"})
        b = dict(self.b, setups=dict(SETUPS, original=orig))
        for provider, sent in (("openai", "gpt-4o"), ("openrouter", "openai/gpt-4o"), ("custom", "openai/gpt-4o")):
            with self.subTest(provider=provider):
                o, why = definitions.setup(b, "original", "paper-1-16k", provider)
                self.assertEqual((o["asked"], o["sent"], why), ("paper-1-16k", sent, ""))
                self.assertEqual(definitions.upstream_name(orig, sent, provider), "paper-1-16k")
                self.assertEqual(recipe._bench_page(b)["setups"][0]["sent"][provider]["paper-1-16k"], sent)

    def test_the_originals_side_models_go_as_the_provider_serves_them_and_never_as_the_reader(self):
        b = dict(self.b, setups=dict(SETUPS, original=dict(SETUPS["original"], side_models=["extractor"])))
        o, _ = definitions.setup(b, "original", "paper-1", "openrouter")
        self.assertEqual(o["model"]["side_models"], ["extractor=vendor/extractor"])
        b["setups"]["original"]["side_models"] = ["paper-1"]                # the reader's own name: its calls are the reader's
        self.assertEqual(definitions.setup(b, "original", "paper-1", "openrouter")[0]["model"]["side_models"], [])
        self.assertEqual(definitions.setup(b, "model", "their-model", "openai")[0]["model"]["side_models"], [])  # all yours
        self.assertTrue(any("side_models" in p for p in definitions.problems(
            dict(self.b, setups={"original": dict(SETUPS["original"], side_models=["x", "x"])}), "benchmark")))

    def test_paper_models_none_of_which_can_run_refuse_the_original_and_leave_the_model_setup(self):
        b = dict(self.b, setups=dict(SETUPS, original=dict(SETUPS["original"], comparable=[])))
        for model in ("", "paper-1"):
            self.assertEqual(definitions.setup(b, "original", model, "openrouter"), (None, "Paper models unavailable: choose the model setup for another"))
        self.assertEqual(definitions.setup(b, "model", "their-model", "openai")[0]["asked"], "paper-1")

    def test_the_model_setup_asks_as_the_papers_model_and_sends_yours(self):
        o, _ = definitions.setup(self.b, "model", "their-model", "openai")
        self.assertEqual((o["asked"], o["sent"], o["comparable"]), ("paper-1", "their-model", False))
        self.assertIsNone(definitions.setup(self.b, "model", "", "openai")[0])

    def test_a_setup_fits_the_benchmark_that_declares_it(self):
        o, _ = definitions.setup(self.b, "original")
        self.assertEqual(match.fit(self.b, o), [])
        self.assertTrue(match.fit(dict(self.b, setups={"original": SETUPS["original"]}), dict(o, key="model")))


class SetupRun(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.up = ThreadingHTTPServer(("127.0.0.1", 0), Echo)
        threading.Thread(target=cls.up.serve_forever, daemon=True).start()
        cls.env = {"MODEL_API_URL": f"http://127.0.0.1:{cls.up.server_address[1]}/v1", "MODEL_API_KEY": "sk-real"}

    @classmethod
    def tearDownClass(cls):
        cls.up.shutdown()
        cls.up.server_close()

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self._home = install.HOME
        install.HOME = os.path.join(self.tmp, "home")
        self.enterContext(patch.dict(os.environ, {"NULLIUS_HOME": os.path.join(self.tmp, "profile")}))   # a unit's relay writes its key file there
        Echo.silent = False
        self.b = bench(self.tmp)

    def tearDown(self):
        install.HOME = self._home
        shutil.rmtree(self.tmp, ignore_errors=True)

    def go(self, which, model, **kwargs):
        o, why = definitions.setup(self.b, which, model, "custom")
        assert o, why
        return run.run(self.b, o, model=model, provider="custom", jobs_root=os.path.join(self.tmp, "jobs"),
                       concurrency=2, env=self.env, say=lambda s: None, **kwargs)

    def trials(self, job_dir):
        out = {}
        for t in sorted(os.listdir(job_dir)):
            p = os.path.join(job_dir, t, "result.json")
            if os.path.isfile(p):
                with open(p) as f:
                    out[t.split("__")[0]] = json.load(f)
        return out

    def calls(self, job_dir):
        got = []
        for t in os.listdir(job_dir):
            d = os.path.join(job_dir, t, ".work", "relay")
            for n in os.listdir(d) if os.path.isdir(d) else []:
                if not n.endswith(".jsonl"):
                    continue
                with open(os.path.join(d, n)) as f:
                    got += [json.loads(x) for x in f if x.strip()]
        return got

    def test_the_original_runs_the_papers_units_asked_as_its_model(self):
        job_dir = self.go("original", "paper-1-16k")
        got = self.trials(job_dir)
        self.assertEqual(set(got), {"c1", "c2"})                          # its own units: conversations, not questions
        self.assertTrue(all(r["verifier_result"]["rewards"]["score"] == 1.0 for r in got.values()))
        self.assertEqual(got["c1"]["standard"]["setup"], {"name": "original", "answerer": "pipeline", "label": "Benchmark pipeline", "asked": "paper-1-16k", "sent": "paper-1",
                                                          "comparable_with_paper": True})
        calls = self.calls(job_dir)
        self.assertEqual({(c["model_asked"], c["model"]) for c in calls}, {("paper-1-16k", "paper-1")})
        with open(os.path.join(job_dir, "config.json")) as f:
            c = json.load(f)
        self.assertEqual(c["runner_items"], ["conversation", "conversations"])
        self.assertEqual(c["standard"]["kind"], "upstream")
        self.assertNotIn("benchmark_options", c["standard"])
        from nullius.runs import parse
        self.assertEqual(parse.parse_job(job_dir).model_label, "paper-1-16k (paper-1)")

    def test_configuration_and_override_survive_recording_and_parsing(self):
        from nullius.runs import parse, cli
        from nullius.compare.cli import column
        job_dir = self.go("original", "paper-1-16k", reasoning={"paper-1": "high"})
        config_path = os.path.join(job_dir, "config.json")
        with open(config_path) as f:
            config = json.load(f)
        self.assertEqual(config["agents"][0]["kwargs"]["reasoning_effort"], "high")
        self.assertEqual(config["standard"]["reasoning"], {"paper-1": "high"})
        for legacy in (False, True):
            if legacy:
                config["agents"][0].pop("kwargs")
                with open(config_path, "w") as f:
                    json.dump(config, f)
            job = parse.parse_job(job_dir)
            self.assertEqual(job.agent_label, "Benchmark pipeline")
            self.assertEqual(job.identity["setup"]["answerer"], "pipeline")
            self.assertEqual(job.model_name, "paper-1")
            self.assertEqual(job.configuration_name, "paper-1-16k")
            self.assertEqual(job.model_label, "paper-1-16k (paper-1) · effort high")
            for row in (cli.job_row(job), column(job, "whole")):
                self.assertEqual(row["setup"], "Benchmark pipeline")
                self.assertEqual(row["model"], "paper-1")
                self.assertEqual(row["configuration"], "paper-1-16k")
                self.assertEqual(row["model_label"], job.model_label)
                self.assertEqual(row["reasoning_effort"], "high")

    def test_the_model_setup_sends_yours_in_the_papers_place(self):
        job_dir = self.go("model", "their-model")
        self.assertEqual({(c["model_asked"], c["model"]) for c in self.calls(job_dir)}, {("paper-1", "their-model")})
        r = self.trials(job_dir)["c1"]
        self.assertFalse(r["standard"]["setup"]["comparable_with_paper"])

    def test_continuing_and_rerunning_keep_the_selected_model_and_the_upstreams_alias(self):
        root = os.path.join(self.tmp, "catalogue")
        self.b = bench(os.path.join(root, "benchmarks"))
        task_set = {"task_set": {"name": "last", "units": ["c2"]}, "dataset": "all"}
        for which, selected, asked, sent in (("original", "paper-1-16k", "paper-1-16k", "paper-1"),
                                            ("model", "vendor/their-model", "paper-1", "vendor/their-model")):
            for how, ids, options in (("next", [], {"count": 1}), ("unfinished", [], {"every_unfinished": True}),
                                      ("set", [], {"task_set": task_set}), ("unit", ["c1"], {})):
                with self.subTest(setup=which, selector=how):
                    job_dir = self.go(which, selected, name=f"{which}-{how}", start_with={"count": 1})
                    with open(os.path.join(job_dir, "config.json")) as f:
                        config = f.read()
                    rerun.rerun(job_dir, ids, root=root, env=self.env, say=lambda s: None, **options)
                    trials = self.trials(job_dir)
                    self.assertEqual(set(trials), {"c1"} if how == "unit" else {"c1", "c2"})
                    self.assertTrue(all(r["verifier_result"]["rewards"]["score"] == 1.0 for r in trials.values()))
                    self.assertEqual({(c["model_asked"], c["model"]) for c in self.calls(job_dir)}, {(asked, sent)})
                    self.assertTrue(all((r["standard"]["setup"]["asked"], r["standard"]["setup"]["sent"]) == (asked, sent)
                                        for r in trials.values()))
                    with open(os.path.join(job_dir, "config.json")) as f:
                        self.assertEqual(f.read(), config)

    def test_a_driver_told_the_units_deadline_ends_its_upstream_with_its_own_reason(self):
        with open(os.path.join(self.tmp, "paperbench", "driver.py"), "w") as f:
            f.write(BOUNDED)
        self.b = dict(self.b, driver=dict(self.b["driver"], deadline=True))
        job_dir = self.go("original", "paper-1", timeouts={"agent": 4}, retries=1)     # below limits.turn_seconds
        e = self.trials(job_dir)["c1"]["exception_info"]
        self.assertEqual(e["exception_type"], "AgentTimeoutError")
        self.assertIn("the upstream did not end 3 s before its deadline", e["exception_message"])
        self.assertFalse(os.path.exists(os.path.join(job_dir, "retried")))            # a time run out: never tried again

    def test_a_reply_with_no_text_is_said_as_the_models(self):
        Echo.silent = True
        r = self.trials(self.go("model", "thinker"))["c1"]
        self.assertEqual(r["exception_info"]["exception_type"], "OutputLengthExceededError")
        self.assertIn("thinker returned no text (3 of its 3 tokens were reasoning)", r["exception_info"]["exception_message"])

    def test_docker_setup_runs_driver_and_linux_dependencies_with_scoped_credentials(self):
        from tests import docker_tier
        from nullius.standard.backends import container
        why = docker_tier.why_not()
        if why:
            self.skipTest(why)
        here = self.b["_here"]
        with open(os.path.join(here, "driver.py"), "w") as f:
            f.write("import os, packaging\nassert os.path.isfile('/.dockerenv')\n"
                    "assert packaging.__version__ == '24.2'\n"
                    "assert os.environ['HF_TOKEN'] == 'fixture-gated-token'\n"
                    "assert open(os.environ['TOOL_FILE']).read() == 'fixture licence'\n"
                    "assert open(os.environ['NULLIUS_DATASET']).read() == 'fixture data'\n"
                    "assert 'MODEL_API_KEY' not in os.environ\n" + DRIVER)
        self.b["driver"] = {"command": ["{install}/.venv/bin/python", "{here}/driver.py"],
                            "install": {"python": "3.12", "pip": ["packaging==24.2"]}}
        data = os.path.join(here, "data.txt")
        with open(data, "w") as f:
            f.write("fixture data")
        self.b["datasets"][0].update(path="data.txt", sha256=ondisk.sha256_of(data), environment="data")
        credential = os.path.join(self.tmp, "tool.lic")
        with open(credential, "w") as f:
            f.write("fixture licence")
        self.b["environments"] = {"data": {"local_ok": True, "needs_secrets": [
            {"name": "HF_TOKEN", "kind": "value", "to": "driver"},
            {"name": "TOOL_LICENSE", "kind": "file", "to": "driver", "env": "TOOL_FILE"}]}}
        held = run.Licences(self.b, {"HF_TOKEN": {"kind": "value", "value": "fixture-gated-token"},
                                    "TOOL_LICENSE": {"kind": "file", "path": credential}})
        job_dir = self.go("original", "paper-1", backend="container", licences=held)
        trials = self.trials(job_dir)
        self.assertEqual(set(trials), {"c1", "c2"})
        self.assertTrue(all(t.get("verifier_result", {}).get("rewards", {}).get("score") == 1 for t in trials.values()), trials)
        self.assertEqual({c["model"] for c in self.calls(job_dir)}, {"paper-1"})
        with open(os.path.join(job_dir, "config.json")) as f:
            self.assertEqual(json.load(f)["standard"]["backend"], "container")
        left = container._docker(["ps", "-aq", "--filter", "label=nullius.job=" + os.path.basename(job_dir)])
        self.assertFalse(left.stdout.strip())
        Echo.silent = True
        failed = self.go("model", "thinker", backend="container", licences=held)
        self.assertTrue(all(t["exception_info"]["exception_type"] == "OutputLengthExceededError"
                            for t in self.trials(failed).values()))
        left = container._docker(["ps", "-aq", "--filter", "label=nullius.job=" + os.path.basename(failed)])
        self.assertFalse(left.stdout.strip())
        # A driver that exits before listing units must also leave no container.
        with open(os.path.join(here, "driver.py"), "w") as f:
            f.write("raise RuntimeError('fixture startup failure')\n")
        other, _ = definitions.setup(self.b, "original", "paper-1", "custom")
        broken = run.Run(self.b, other, model="paper-1", provider="custom", jobs_root=self.tmp,
                         env=self.env, backend="container", licences=held, say=lambda s: None)
        with self.assertRaisesRegex(Exception, "fixture startup failure"):
            broken.start()
        left = container._docker(["ps", "-aq", "--filter", "label=nullius.job=" + broken.name])
        self.assertFalse(left.stdout.strip())


class Recipe(unittest.TestCase):
    """The builder's recipe, on LoCoMo's catalogued setups."""

    def compiled(self, **kw):
        r = {"version": 1, "harness": recipe.HARNESS, "name": "locomo-experiment", "title": "LoCoMo experiment", "benchmark": "locomo",
             "datasets": ["locomo10"], "others": [], "model_choice": "any", "provider": "openrouter", "model": "", "limit": 1,
             "concurrency": 2, "unsandboxed": False, "where": "local", "options": {}}
        r.update(**kw)
        return recipe.compile(r)

    def test_a_setup_and_a_judge_need_a_provider_that_serves_what_they_speak(self):
        said = [e["message"] for e in self.compiled(others=["original"], benchmark="locomo@full", provider="anthropic", model="claude-x")["errors"]]
        self.assertIn("Anthropic does not serve what LoCoMo full · Benchmark pipeline speaks: choose another provider.", said)
        said = [e["message"] for e in self.compiled(others=["original"], benchmark="clawmark", datasets=["no_accounts"],
                                                    provider="anthropic", model="claude-x")["errors"]]    # its setup speaks messages
        self.assertFalse([m for m in said if "does not serve" in m], said)
        said = [e["message"] for e in self.compiled(others=["nop"], benchmark="longmemeval", datasets=["longmemeval_s"], provider="anthropic")["errors"]]
        self.assertIn("Anthropic does not serve what LongMemEval's judge speaks: choose another provider.", said)

    def test_one_original_participant_uses_the_selected_model_scope(self):
        paper = self.compiled(benchmark="longmemeval", datasets=["longmemeval_s"], others=["original"], model_choice="paper", model="gpt-4o")
        custom = self.compiled(others=["original"], model_choice="any", model="vendor/their-model")
        for out in (paper, custom):
            self.assertEqual(out["errors"], [])
        self.assertIn("--bench-option retrieval=none", custom["script"])
        self.assertIn("run longmemeval original --model gpt-4o --provider openrouter", paper["script"])
        self.assertTrue(self.compiled(others=["original"], model_choice="paper", model="gpt-4-turbo")["errors"])   # none is the paper's now
        self.assertIn("run locomo model --model vendor/their-model", custom["script"])
        self.assertTrue(self.compiled(others=["original"], model="")["errors"])

    def test_a_recipe_with_an_error_lists_each_step_chosen_and_runs_nothing(self):
        out = self.compiled(others=["original", "nop"], model="")
        self.assertEqual([e["message"] for e in out["errors"]], ["Choose a model."])
        self.assertEqual({step for step, _, _ in out["review"]}, {recipe.STEP[s] for s in ("benchmark", "runner", "dataset", "agent", "model", "limits", "where")})
        rows = {title: value for _, title, value in out["review"]}
        self.assertEqual(rows["Setup"], "Benchmark pipeline")      # waiting for its model
        self.assertIn("Check", rows)
        self.assertEqual(rows["Model"], "OpenRouter · not chosen")
        self.assertEqual((out["script"], out["jobs"], out["parts"], "shards" in out), ("", [], [], False))
        # a procedure the benchmark lacks is no row; a Where in error shows no fallback; a container error runs nothing
        rows = {title: value for _, title, value in self.compiled(benchmark="terminal-bench", datasets=["small"], others=["original"])["review"]}
        self.assertNotIn("Setup", rows)
        self.assertNotIn("Where", {title for _, title, _ in self.compiled(others=["nop"], where="bad host")["review"]})
        out = self.compiled(benchmark="medagentbench", datasets=["v2"], others=["original"], model="openai/gpt-4o", backend="container")
        self.assertIn("cannot be provided in a container", " ".join(e["message"] for e in out["errors"]))
        self.assertEqual((out["script"], out["jobs"], "shards" in out), ("", [], False))

    def test_locomo_dataset_counts_conversations_when_only_its_original_runs(self):
        out = recipe.compile({"version": 1, "harness": "standard", "name": "locomo-experiment", "title": "LoCoMo",
                              "benchmark": "locomo", "datasets": ["locomo10"], "others": ["original"],
                              "model_choice": "any", "provider": "openai", "model": "gpt-4-turbo", "limit": "",
                              "concurrency": "", "unsandboxed": False, "where": "local", "backend": "local", "options": {}})
        self.assertEqual(out["errors"], [])
        rows = {r[1]: r[2] for r in out["review"]}
        self.assertEqual(rows["Dataset"], "LoCoMo-10 · 10 conversations")
        self.assertEqual(rows["Scope"].split()[:2], ["all", "conversations"])   # the setup's own unit, with no count of its own

    def test_locomos_experiment_judge_runs_only_when_its_model_is_named(self):
        rows = lambda out: {r[1]: r[2] for r in out["review"]}
        plain = self.compiled(others=["mem0", "nop"], model="vendor/m")
        judged = self.compiled(others=["mem0", "nop"], model="vendor/m", judge_model="gpt-4o-mini")
        self.assertEqual((plain["errors"], judged["errors"]), ([], []))
        self.assertNotIn("--judge-model", plain["script"])
        self.assertNotIn("judge", rows(plain)["Model"])
        self.assertIn("--judge-model openai/gpt-4o-mini", judged["script"])         # as OpenRouter serves it
        self.assertTrue(rows(judged)["Model"].endswith(" · Judge openai/gpt-4o-mini (experiment)"))
        self.assertEqual((self.compiled(others=["nop"])["keyless"], self.compiled(others=["nop"], judge_model="gpt-4o-mini")["keyless"]),
                         (True, False))                          # a control judged needs the key its judge asks with
        self.assertEqual(recipe.page_of("locomo")["experiment_judge"], {"label": "Judge", "model": "gpt-4o-mini"})

    def test_paper_filter_also_applies_to_a_memory_module(self):
        longmem = dict(benchmark="longmemeval", datasets=["longmemeval_s"], others=["mem0"], model_choice="paper")
        out = self.compiled(**longmem, model="gpt-4o")
        self.assertEqual(out["errors"], [])
        self.assertIn("--model openai/gpt-4o-2024-08-06", out["script"])
        self.assertTrue(self.compiled(**longmem, model="vendor/custom")["errors"])

    def test_like_the_paper_without_paper_models_leaves_the_model_free_and_keeps_the_official_judge_and_user(self):
        tau = dict(benchmark="tau3-bench", datasets=["airline"], others=["original"], provider="openai", model="their-model")
        out = self.compiled(**tau, model_choice="paper")
        self.assertEqual(out["errors"], [])
        self.assertIn("--model their-model", out["script"])
        self.assertNotIn("--judge-model", out["script"])
        self.assertNotIn("--simulator-model", out["script"])
        for side in ("judge_model", "simulator_model"):
            errors = self.compiled(**tau, model_choice="paper", **{side: "other-model"})["errors"]
            self.assertIn("Like the paper uses", " ".join(e["message"] for e in errors))
            self.assertEqual(self.compiled(**tau, model_choice="paper", **{side: "gpt-4.1-2025-04-14"})["errors"], [])
        gsm = self.compiled(benchmark="gsm8k", datasets=["test"], others=["original"], provider="openai", model="m", model_choice="paper")
        self.assertTrue(gsm["errors"])

    def test_a_retired_judge_refuses_like_the_paper_and_leaves_any_model(self):
        vita = dict(benchmark="vitabench", datasets=["cross"], others=["original"], provider="openrouter", model="vendor/m")
        said = " ".join(e["message"] for e in self.compiled(**vita, model_choice="paper")["errors"])
        self.assertIn("Paper models unavailable", said)
        said = " ".join(e["message"] for e in self.compiled(**vita, model_choice="any")["errors"])
        self.assertIn("claude-3.7-sonnet, is retired: enter a model for the judge", said)
        out = self.compiled(**vita, model_choice="any", judge_model="vendor/judge")
        self.assertEqual(out["errors"], [])
        self.assertIn("run vitabench original --model vendor/m", out["script"])
        o, _ = definitions.setup(definitions.get("benchmark", "vitabench"), "original", "vendor/m", "openrouter")
        self.assertEqual((o["sent"], o["comparable"]), ("vendor/m", False))

    def test_a_benchmarks_own_retries_are_the_default_and_the_command_names_another(self):
        vita = dict(benchmark="vitabench", datasets=["cross"], others=["original"], provider="openrouter", model="vendor/m",
                    judge_model="vendor/judge")
        out = self.compiled(**vita)
        self.assertNotIn("--retries", out["script"])                     # the run takes limits.retries itself
        self.assertIn("up to 3 retries an attempt", json.dumps(out))
        self.assertIn("--retries 0", self.compiled(**vita, retries=0)["script"])

    def test_like_the_leaderboard_runs_its_user_simulator_options_and_attempts(self):
        tau = dict(benchmark="tau3-bench", datasets=["airline"], others=["original"], provider="openai", model="their-model",
                   model_choice="leaderboard")
        out = self.compiled(**tau)
        self.assertEqual(out["errors"], [])
        for words in ("--model their-model", "--simulator-model gpt-5.2", "--bench-option user_reasoning_effort=low", "--attempts 4"):
            self.assertIn(words, out["script"])
        self.assertNotIn("--judge-model", out["script"])
        self.assertIn("--simulator-model openai/gpt-5.2", self.compiled(**{**tau, "provider": "openrouter", "model": "vendor/their-model"})["script"])
        for bad, step in (({"repeat": 2}, "Limits"), ({"bench_options": {"user_reasoning_effort": "high"}}, "Dataset"),
                          ({"simulator_model": "gpt-4.1-2025-04-14"}, "Model"), ({"judge_model": "other-model"}, "Model")):
            errors = self.compiled(**tau, **bad)["errors"]
            self.assertTrue(errors, bad)
            self.assertIn("Like the leaderboard", errors[0]["message"])
        self.assertEqual(self.compiled(**tau, repeat=8)["errors"], [])
        self.assertTrue(self.compiled(benchmark="gsm8k", datasets=["test"], others=["original"], provider="openai", model="m",
                                      model_choice="leaderboard")["errors"])

    def test_a_leaderboard_block_is_checked_against_the_benchmark_it_sits_in(self):
        b = {"options": {"effort": {"values": ["default", "low"]}}}               # no simulator: a leaderboard cannot set one
        b["leaderboard"] = {"says": "a board", "simulator": "m", "bench_options": {"nope": "x"}, "repeat": 0, "extra": 1}
        bad = definitions._leaderboard(b)
        for word in ("leaderboard.extra", "leaderboard.simulator", "leaderboard.bench_options.nope", "leaderboard.repeat"):
            self.assertTrue(any(x.startswith(word) for x in bad), (word, bad))
        b["leaderboard"] = {"says": "a board", "bench_options": {"effort": "low"}, "repeat": 4}
        self.assertEqual(definitions._leaderboard(b), [])

    def test_the_original_plays_its_user_with_the_simulator_chosen(self):
        out = self.compiled(benchmark="tau3-bench", datasets=["airline"], others=["original"], provider="openai", model="m",
                            model_choice="any", simulator_model="their-user")
        self.assertEqual(out["errors"], [])
        self.assertIn("--simulator-model their-user", out["script"])

    def test_a_gpu_option_is_refused_for_a_container_setup_and_asked_of_the_host_locally(self):
        boxed = self.compiled(others=["original"], model="vendor/model", backend="container", bench_options={"retrieval": "dialog"})
        self.assertIn("NVIDIA GPU cannot be provided in a container: choose local processes.", [e["message"] for e in boxed["errors"]])
        self.assertEqual(boxed["host"]["needs"], [])
        here = self.compiled(others=["original"], model="vendor/model", bench_options={"retrieval": "dialog"})
        self.assertEqual([n["name"] for n in here["host"]["needs"]], ["cuda_gpu"])

    def test_one_retrieval_for_the_original_and_a_memory_each_at_its_own_default(self):
        both = self.compiled(others=["original", "mem0"], model="vendor/model")
        self.assertEqual((both["errors"], both["host"]["needs"]), ([], []))     # the memory's dialog loads no retriever
        self.assertIn("--bench-option retrieval=none", both["script"])
        self.assertIn("--bench-option retrieval=dialog", both["script"])
        rows = [r[2] for r in both["review"] if r[1] == "Retrieval"]
        self.assertEqual(rows, ["none (its default) · its own procedure", "dialog (its default) · Mem0 2.2.1"])
        said = [e["message"] for e in self.compiled(others=["original", "mem0"], model="vendor/model", bench_options={"retrieval": "none"})["errors"]]
        self.assertIn("Option retrieval: none is for original and model alone, never an agent or a Module.", said)
        summary = self.compiled(others=["original", "mem0"], model="vendor/model", bench_options={"retrieval": "summary"})
        self.assertEqual([n["name"] for n in summary["host"]["needs"]], ["cuda_gpu"])
        self.assertEqual([w for w in ("retrieval=none", "retrieval=dialog", "retrieval=summary") if w in summary["script"]], ["retrieval=summary"])

    def test_a_container_setups_image_installs_what_has_an_install(self):
        tau = definitions.get("benchmark", "tau3-bench")
        self.assertEqual(hostreq.in_image(tau, ["sandbox"]), ["sandbox"])
        self.assertEqual(hostreq.in_image(definitions.get("benchmark", "locomo"), ["cuda_gpu"]), [])

    def test_a_setup_compiles_for_a_container_without_local_agent_consent(self):
        out = self.compiled(others=["original"], model="vendor/model", backend="container")
        self.assertEqual(out["errors"], [])
        self.assertIn("--backend container", out["script"])
        self.assertNotIn("--unsandboxed", out["script"])


class Attempts(unittest.TestCase):
    """A unit tried several times: pass^k, and an option where it applies."""

    def trial(self, unit, reward=None, error=False):
        r = {"standard": {"unit": unit}}
        if error:
            r["exception_info"] = {"exception_type": "AgentTimeoutError"}
        else:
            r["verifier_result"] = {"rewards": {"reward": reward}}
        return r

    def test_pass_hat_k_as_tau_bench_counts_it(self):
        from nullius.standard.runner import job
        rs = [self.trial("a", 1.0), self.trial("a", 1.0), self.trial("b", 1.0), self.trial("b", 0.0)]
        self.assertEqual(job.pass_hat(rs), {"units": 2, "attempts": 2, "1": 0.75, "2": 0.5, "at": {"1": 0.75, "2": 1.0}})
        self.assertIsNone(job.pass_hat(rs[:1] + rs[2:3]))                         # one attempt each: no pass^k
        self.assertEqual(job.pass_hat(rs + [self.trial("c", error=True), self.trial("c", 1.0)])["units"], 2)   # an error leaves its unit out

    def test_an_option_applies_where_its_setups_say(self):
        tmp = tempfile.mkdtemp()
        try:
            b = bench(tmp)
            b = dict(b, options={"top_k": {"summary": "how many", "values": ["5", "10"], "default": "5", "setups": ["original"]},
                                 "feed": {"summary": "what a memory is fed", "values": ["a", "b"], "default": "a"}})
            self.assertEqual([p for p in definitions.problems(b, "benchmark") if "options" in p], [])
            self.assertEqual(definitions.bench_options_of(b, "all", {"top_k": "10"}, "original")[0], {"top_k": "10"})
            self.assertEqual(definitions.bench_options_of(b, "all", {"top_k": "10"})[0], {"feed": "a"})      # yours: the port's
            bad = dict(b, options={"x": {"summary": "s", "values": ["a"], "default": "a", "setups": ["elsewhere"]}})
            self.assertTrue(any("options.x.setups" in p for p in definitions.problems(bad, "benchmark")))
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_attempts_reach_a_driver_only_when_it_says_its_upstream_tells_them_apart(self):
        b = {"limits": {"attempts": "a seed per trial"}}
        r = run.Run.__new__(run.Run)
        r.local, r.bench = threading.local(), b
        r.local.attempt = 2
        self.assertEqual(r.attempt_kw(), {"attempt": 2})
        r.bench = {}
        self.assertEqual(r.attempt_kw(), {})

if __name__ == "__main__":
    unittest.main()
