"""A benchmark's own options (a search, a mode) and the machine setup some of
their values need: checked in its definition, scoped to the datasets they
apply to, compiled into each command that runs such a dataset, refused by a
run on a machine without the programs, and told to a person as the commands
that install them."""
from __future__ import annotations

import copy
import os
import subprocess
import unittest
from unittest.mock import patch

from nullius import hosts, prerequisites
from nullius.standard.contract import definitions
from nullius.standard.pages import recipe
from nullius.standard.requirements import hostreq
from nullius.standard.runner import run

TAU = definitions.get("benchmark", "tau3-bench")


def tau(**changes):
    b = copy.deepcopy(TAU)
    b.update(changes)
    return b


class Definition(unittest.TestCase):
    def test_a_value_may_only_need_a_declared_requirement_and_a_known_dataset(self):
        bad = tau(options={"retrieval": dict(TAU["options"]["retrieval"], datasets=["nowhere"],
                                             needs={"alltools": {"host": ["gpu"], "embeddings": "a b"}})})
        problems = " ".join(definitions.problems({k: v for k, v in bad.items() if not k.startswith("_")}, "benchmark"))
        for said in ("options.retrieval.datasets", "needs.alltools.host", "needs.alltools.embeddings"):
            self.assertIn(said, problems)
        # a unit's own VM is a Where option's, and says its memory in GB alone
        for o, vm in ((TAU["options"]["retrieval"], {"memory_gb": 4}), (dict(TAU["options"]["retrieval"], step="where"), {"memory_gb": "4G"}),
                      (dict(TAU["options"]["retrieval"], step="where"), {"memory_gb": 4, "cpus": 4})):
            bad = tau(options={"retrieval": dict(o, needs={"bm25": {"vm": vm}})})
            self.assertIn("needs.bm25.vm", " ".join(definitions.problems({k: v for k, v in bad.items() if not k.startswith("_")}, "benchmark")))
        good = tau(options={"retrieval": dict(TAU["options"]["retrieval"], step="where", needs={"bm25": {"vm": {"memory_gb": 4}}})})
        self.assertNotIn("needs.bm25", " ".join(definitions.problems({k: v for k, v in good.items() if not k.startswith("_")}, "benchmark")))
        self.assertEqual((definitions.vm_memory_gb(good, {"retrieval": "bm25"}), definitions.vm_memory_gb(good, {"retrieval": "terminal_use"})), (4, 0))
        worse = tau(host={"sandbox": {"summary": "x", "check": ["srt; rm"], "install": {"brew": ["x"]}}})
        problems = " ".join(definitions.problems({k: v for k, v in worse.items() if not k.startswith("_")}, "benchmark"))
        self.assertIn("host.sandbox.check", problems)
        self.assertIn("host.sandbox.install", problems)


class Scope(unittest.TestCase):
    def test_an_option_applies_only_to_its_datasets(self):
        self.assertEqual(definitions.bench_options_of(TAU, "airline", {"retrieval": "alltools"}),
                         ({"task_split": "base", "user_reasoning_effort": "default", "max_steps": "200", "max_errors": "10"}, []))
        vals, bad = definitions.bench_options_of(TAU, "banking_knowledge", {"retrieval": "alltools"})
        self.assertEqual((vals["retrieval"], "task_split" in vals, bad), ("alltools", False, []))
        self.assertEqual(definitions.bench_options_of(TAU, "banking_knowledge")[0]["retrieval"], "bm25")
        self.assertFalse(definitions.bench_options_of(TAU, "banking_knowledge", {"retrieval": "qwen_embeddings"})[1])
        self.assertTrue(definitions.bench_options_of(TAU, "airline", {"nope": "x"})[1])

    def test_what_a_value_needs(self):
        self.assertEqual(definitions.option_needs(TAU, {"retrieval": "alltools"}), {"embeddings": ["text-embedding-3-large"], "reranker": [], "host": ["sandbox"], "files": []})
        self.assertEqual(definitions.option_needs(TAU, {"retrieval": "terminal_use"}), {"embeddings": [], "reranker": [], "host": ["sandbox"], "files": []})
        self.assertEqual(definitions.option_needs(TAU, {"retrieval": "bm25"}), {"embeddings": [], "reranker": [], "host": [], "files": []})
        self.assertEqual(run.option_env({"retrieval": "bm25"}), {"NULLIUS_OPTION_RETRIEVAL": "bm25"})

    def test_only_active_options_need_files_and_saved_values_reactivate(self):
        b = tau(files={"expansions": {"url": "https://example.org/cache.zip", "sha256": "a" * 64}})
        b["options"]["expansion"] = {"summary": "extra retrieval keys", "values": ["none", "facts"], "default": "none",
                                     "when": {"retrieval": ["alltools"]}, "needs": {"facts": {"files": ["expansions"], "reranker": "gpt-5.2"}}}
        self.assertEqual(definitions.problems(b, "benchmark"), [])
        saved = {"retrieval": "bm25", "expansion": "facts"}
        self.assertEqual(definitions.option_needs(b, saved)["files"], [])
        self.assertEqual(definitions.option_needs(b, saved)["reranker"], [])
        saved["retrieval"] = "alltools"
        self.assertEqual(definitions.option_needs(b, saved),
                         {"embeddings": ["text-embedding-3-large"], "reranker": ["gpt-5.2"], "host": ["sandbox"], "files": ["expansions"]})
        self.assertEqual(saved["expansion"], "facts")
        for files in ([], {"BAD-NAME": {}}, {"expansions": {"url": "http://example.org/x", "sha256": "short"}}):
            self.assertTrue(any(p.startswith("files") for p in definitions.problems(dict(b, files=files), "benchmark")))
        b["options"]["expansion"]["needs"]["facts"]["when"] = {"missing": ["yes"]}
        self.assertTrue(any("needs.facts.when" in p for p in definitions.problems(b, "benchmark")))
        b["options"]["expansion"]["needs"]["facts"]["files"] = ["absent"]
        self.assertTrue(any("needs.facts.files" in p for p in definitions.problems(b, "benchmark")))

    def test_rerankers_need_their_chat_model_and_only_embedding_variants_need_embeddings(self):
        from unittest.mock import Mock
        for method in ("bm25_reranker", "bm25_reranker_grep", "openai_embeddings_reranker", "openai_embeddings_reranker_grep"):
            with self.subTest(method=method):
                vals, bad = definitions.bench_options_of(TAU, "banking_knowledge", {"retrieval": method}, "original")
                self.assertEqual(bad, [])
                embedded = method.startswith("openai")
                self.assertEqual(definitions.option_needs(TAU, vals),
                                 {"embeddings": ["text-embedding-3-large"] if embedded else [], "reranker": ["gpt-5.2"], "host": [], "files": []})
                bench = copy.deepcopy(TAU)
                bench["score"].pop("judge")
                bench.pop("simulator")
                other = definitions.control(bench, "nop")
                r = run.Run(bench, other, model="", provider="openai", dataset="banking_knowledge",
                            bench_options={"retrieval": method}, env={"OPENAI_API_KEY": "fixture"})
                r.bench_relay = Mock()
                r.embeddings_env()
                self.assertEqual(r.bench_relay.url.call_args.kwargs,
                                 {"model": "gpt-5.2", "embeddings": "text-embedding-3-large" if embedded else None})
                self.assertIn("gpt-5.2", r.models_called())
                self.assertEqual("text-embedding-3-large" in r.models_called(), embedded)
                with self.assertRaisesRegex(run.Refused, "OPENAI_API_KEY"):
                    run.Run(bench, other, model="", provider="openai", dataset="banking_knowledge",
                            bench_options={"retrieval": method}, env={})
                if not embedded:
                    routed = run.Run(bench, other, model="", provider="openrouter", dataset="banking_knowledge",
                                     bench_options={"retrieval": method}, env={"OPENROUTER_API_KEY": "fixture"})
                    self.assertEqual(routed.rerank_model, "openai/gpt-5.2")


class Host(unittest.TestCase):
    def test_missing_programs_and_the_commands_that_install_them(self):
        have = {"rg"}
        self.assertEqual(hostreq.missing(TAU, ["sandbox"], which=lambda p: p in have), {"sandbox": ["srt", "bwrap", "socat"]})
        self.assertEqual(hostreq.missing(TAU, ["sandbox"], which=lambda p: True), {})
        self.assertEqual(hostreq.install_lines(TAU, ["sandbox"]),
                         ["sudo apt-get install -y ripgrep bubblewrap socat", "npm install -g @anthropic-ai/sandbox-runtime@0.0.23"])
        self.assertIn("sudo -n apt-get", hostreq.install_script(TAU, ["sandbox"]))   # never a password prompt
        self.assertIsNone(hostreq.install_script(TAU, []))
        self.assertEqual(hostreq.all_of(TAU)["sandbox"]["needed_by"], ["retrieval=alltools", "retrieval=terminal_use", "retrieval=terminal_use_write", "retrieval=alltools-qwen"])

    def test_hardware_has_no_install_and_its_refusal_says_where_to_run(self):
        gpu = {"summary": "A CUDA GPU.", "check": ["nvidia-smi"]}
        self.assertEqual(definitions._host({"host": {"gpu": gpu}}), [])
        self.assertTrue(definitions._host({"host": {"gpu": dict(gpu, install={})}}))     # said, it installs something
        b = {"host": {"gpu": gpu}}
        self.assertEqual(hostreq.missing(b, ["gpu"], which=lambda p: False), {"gpu": ["nvidia-smi"]})
        self.assertEqual((hostreq.install_lines(b, ["gpu"]), hostreq.install_script(b, ["gpu"])), ([], None))

    def test_a_host_test_looks_for_the_programs_named_and_nothing_else(self):
        sent = {}

        def fake(argv, timeout):
            sent["cmd"] = argv[-1]
            return 0, "ok\nuv=yes\nmissing=bwrap\nmissing=rm\nhostname=h\n", ""
        got = hosts.test(hosts.parse("me@example.invalid"), run=fake, programs=["srt", "bwrap", "x; rm -rf ~"])
        self.assertEqual(got["missing"], ["bwrap"])
        self.assertIn("for p in srt bwrap;", sent["cmd"])
        self.assertNotIn("rm -rf", sent["cmd"])
        self.assertNotIn("missing", hosts.test(hosts.parse("me@example.invalid"), run=fake))


class Relay(unittest.TestCase):
    def test_an_embeddings_reply_is_recorded_by_its_usage_never_its_vectors(self):
        import json
        from nullius.standard.calls import relay
        body = json.dumps({"object": "list", "data": [{"embedding": [0.1, 0.2]}] * 3, "usage": {"prompt_tokens": 1000, "total_tokens": 1000}}).encode()
        got = relay.read_reply("/embeddings", body, False)
        self.assertEqual((got["embeddings"], got["usage"]["input"]), (3, 1000))
        self.assertNotIn("0.1", json.dumps(got))


class Refused(unittest.TestCase):
    def test_a_run_whose_search_needs_what_the_machine_lacks_is_refused_with_the_commands(self):
        nop = definitions.control(TAU, "nop")
        with self.assertRaises(run.Refused) as e:
            run.Run(TAU, nop, model="", provider="openai", dataset="banking_knowledge", bench_options={"retrieval": "terminal_use"},
                    env={"OPENAI_API_KEY": "k"}, which=lambda p: None, jobs_root="/nonexistent-never-written")
        self.assertIn("sandbox (srt, rg, bwrap, socat not on PATH)", str(e.exception))
        self.assertIn("npm install -g @anthropic-ai/sandbox-runtime@0.0.23", str(e.exception))


class Recipe(unittest.TestCase):
    def a_recipe(self, **kw):
        r = {"version": 1, "harness": "standard", "name": "tau-x", "title": "t", "benchmark": "tau3-bench", "datasets": ["airline", "banking_knowledge"],
             "others": ["nop"], "provider": "openai", "model": "", "limit": 1, "concurrency": 1, "where": "local"}
        r.update(kw)
        return r

    def test_the_option_is_given_to_the_datasets_it_applies_to_only(self):
        out = recipe.compile(self.a_recipe(bench_options={"retrieval": "openai_embeddings"}))
        self.assertEqual(out["errors"], [])
        airline, banking = (p["script"] for p in out["parts"])
        self.assertNotIn("--bench-option retrieval", airline)
        self.assertIn("--bench-option retrieval=openai_embeddings", banking)
        self.assertFalse(out["keyless"])                                  # the embeddings call a model, with the key
        self.assertIn("openai_embeddings · Banking knowledge", [r[2] for r in out["review"]])   # the dataset by its label
        self.assertEqual(out["host"]["needs"], [])

    def test_a_shell_search_says_its_machine_setup_and_embeddings_want_openai(self):
        out = recipe.compile(self.a_recipe(bench_options={"retrieval": "alltools"}))
        self.assertEqual([n["name"] for n in out["host"]["needs"]], ["sandbox"])
        self.assertEqual(out["host"]["check"], ["srt", "rg", "bwrap", "socat"])
        self.assertTrue(out["host"]["install"])
        other = recipe.compile(self.a_recipe(bench_options={"retrieval": "openai_embeddings"}, provider="custom"))
        self.assertIn("OpenAI or OpenRouter provider", " ".join(e["message"] for e in other["errors"]))
        bad = recipe.compile(self.a_recipe(bench_options={"retrieval": "nope"}))
        self.assertEqual(bad["errors"][0]["step"], recipe.STEP["dataset"])

    def test_reranker_price_is_required_by_review_without_charging_for_unused_embeddings(self):
        for method in ("bm25_reranker", "bm25_reranker_grep", "openai_embeddings_reranker", "openai_embeddings_reranker_grep"):
            called = []
            def prices(models):
                called.extend(models)
                return [m for m in models if m == "gpt-5.2"]
            out = recipe.compile(self.a_recipe(bench_options={"retrieval": method}, max_usd=1), unpriced=prices)
            self.assertIn("gpt-5.2", called)
            self.assertEqual("text-embedding-3-large" in called, method.startswith("openai"))
            self.assertTrue(any("price for gpt-5.2" in e["message"] for e in out["errors"]))
            routed = recipe.compile(self.a_recipe(bench_options={"retrieval": method}, provider="openrouter"))
            self.assertEqual(routed["errors"], [])

    @patch.object(hostreq, "missing", return_value={})
    def test_qwen_requires_openrouter_and_all_search_prices_use_sent_names(self, _missing):
        for method in ("qwen_embeddings", "qwen_embeddings_grep", "qwen_embeddings_reranker",
                       "qwen_embeddings_reranker_grep", "alltools-qwen", "openai_embeddings_reranker"):
            embed = "text-embedding-3-large" if method.startswith("openai") else "qwen/qwen3-embedding-8b"
            sent = "openai/" + embed if method.startswith("openai") else embed
            called = []
            out = recipe.compile(self.a_recipe(bench_options={"retrieval": method}, provider="openrouter", max_usd=1),
                                 unpriced=lambda models: called.extend(models) or [])
            self.assertEqual(out["errors"], [])
            self.assertIn(sent, called)
            self.assertEqual("openai/gpt-5.2" in called, "reranker" in method)
            self.assertEqual(bool(out["host"]["needs"]), method == "alltools-qwen")
            other = definitions.control(TAU, "nop")
            r = run.Run(TAU, other, model="", provider="openrouter", dataset="banking_knowledge",
                        bench_options={"retrieval": method}, env={"OPENROUTER_API_KEY": "fixture"})
            self.assertEqual(r.embed_model, sent)
            self.assertIn(sent, r.models_called())
            with self.assertRaisesRegex(run.Refused, "OPENROUTER_API_KEY"):
                run.Run(TAU, other, model="", provider="openrouter", dataset="banking_knowledge",
                        bench_options={"retrieval": method}, env={})
            for provider in (("custom",) if method.startswith("openai") else ("openai", "custom")):
                bad = recipe.compile(self.a_recipe(bench_options={"retrieval": method}, provider=provider))
                self.assertTrue(any("provider for this search" in e["message"] for e in bad["errors"]))
                with self.assertRaisesRegex(run.Refused, "provider for this search"):
                    run.Run(TAU, other, model="", provider=provider, dataset="banking_knowledge",
                            bench_options={"retrieval": method}, env={})


class OtherBenchmarks(unittest.TestCase):
    """The options the other benchmarks' upstreams offer, each on the version that brought it."""

    def test_bundled_benchmarks_do_not_expose_integration_revisions(self):
        from pathlib import Path
        import json
        root = Path(definitions.get("benchmark", "longmemeval")["_here"]).parent
        for path in root.glob("*/standard.json"):
            with self.subTest(benchmark=path.parent.name):
                data = json.loads(path.read_text())
                shared = (data.get("upstream") or {}).get("repository")
                for name, block in (data.get("versions") or {}).items():
                    if name == data.get("default"):
                        continue
                    up = definitions.resolve(data, name)["upstream"]
                    # a version beside the default is an upstream release (its tag), a commit of a branch (an untagged
                    # earlier pin, named by its branch) or a fork (another repository) - never an integration revision
                    self.assertTrue(up.get("tag") or up.get("branch") or up.get("repository") != shared, name)
                    self.assertEqual(len(up.get("tested") or ""), 40, name)


class UpstreamBranch(unittest.TestCase):
    def test_an_untagged_pin_names_its_branch_and_reads_by_it(self):
        ok = {"repository": "https://github.com/o/r", "tested": "a" * 40, "license": "MIT"}
        self.assertEqual(definitions._upstream(dict(ok, branch="main")), [])
        for bad in (dict(ok, branch="main", tag="v1"), {"branch": "main", "license": "MIT"}, dict(ok, branch="no spaces")):
            with self.subTest(bad=bad):
                self.assertTrue(any("upstream.branch" in p for p in definitions._upstream(bad)))
        self.assertEqual(definitions.version_label({"upstream": dict(ok, branch="main"), "_version": "aaaaaaa"}), "main (aaaaaaa)")
        self.assertEqual(definitions.version_label({"upstream": dict(ok, tag="v1.0"), "_version": "v1.0"}), "v1.0")
        self.assertEqual(definitions.version_label({"upstream": ok, "_version": "x"}), "x")

    def test_display_labels_distinguish_pins_without_changing_their_refs(self):
        up = {"repository": "https://github.com/o/r", "branch": "main", "license": "MIT"}
        d = {"key": "bench", "schema": "nullius.benchmark/v1", "upstream": up,
             "default": "current", "versions": {
                 "current": {"upstream": {"label": "Current", "tested": "a" * 40}},
                 "paper": {"upstream": {"label": "Paper release", "tested": "b" * 40}}}}
        current, paper = definitions.resolve(d), definitions.resolve(d, "paper")
        self.assertEqual(current["_labels"], {"current": "Current (aaaaaaa)", "paper": "Paper release (bbbbbbb)"})
        self.assertEqual(paper["_ref"], "bench@paper")
        self.assertEqual(paper["upstream"]["branch"], "main")
        self.assertEqual(recipe.procedure_label(dict(current, label="Bench")), "Benchmark pipeline")
        self.assertEqual(recipe.procedure_label(dict(paper, label="Bench")), "Benchmark pipeline")
        self.assertEqual(definitions._upstream(paper["upstream"]), [])
        for label in ("", "  ", 3):
            self.assertIn("upstream.label: a non-empty display label",
                          definitions._upstream(dict(paper["upstream"], label=label)))
            self.assertEqual(definitions.version_label(dict(paper, upstream=dict(paper["upstream"], label=label))), "main (bbbbbbb)")


class MachineDocker(unittest.TestCase):
    """OSWorld1's VMs run in Docker on the machine its driver runs on: whoever runs its tasks, a setup or the
    null control, that machine is asked for Docker before Run and again as the run starts."""

    def a_recipe(self, others, **kw):
        r = {"version": 1, "harness": "standard", "name": "osw", "title": "t", "benchmark": "osworld1", "datasets": ["test_small"],
             "others": others, "model_choice": "paper", "provider": "openrouter", "model": "MiniMax-M3", "limit": 1,
             "concurrency": 1, "where": "local"}
        r.update(kw)
        return r

    def test_review_asks_for_docker_for_every_setup_and_the_null_control(self):
        for others, kw in ((["nop"], {}), (["original"], {}), (["original"], {"model_choice": "any", "model": "vendor/their-model"}),
                           (["original", "nop"], {})):
            with self.subTest(others=others, **kw):
                out = recipe.compile(self.a_recipe(others, **kw))
                self.assertEqual(out["errors"], [])
                self.assertEqual([n["name"] for n in out["host"]["needs"]], ["docker"])
                setups = {n["name"]: n for n in out["host"]["needs"]}
                rows = prerequisites.check_here([], setups, which=lambda p: None)
                self.assertEqual([(x["name"], x["state"]) for x in rows], [("setup:docker", "missing")])
                self.assertEqual(rows[0]["label"], "Docker for the tasks' VMs")
                self.assertFalse(prerequisites.ready([{"rows": rows}]))
                self.assertTrue(prerequisites.ready([{"rows": prerequisites.check_here([], setups, which=lambda p: "/usr/bin/" + p)}]))

    def test_an_agents_run_is_asked_the_tick_alone_since_no_container_starts_the_vms(self):
        out = recipe.compile(self.a_recipe(["codex@0.160.1"], model_choice="any", model="vendor/m", unsandboxed=False))
        said = [e for e in out["errors"] if "not sandboxed" in e["message"]]
        self.assertEqual(len(said), 1, out["errors"])
        self.assertNotIn("choose Docker", said[0]["message"])
        self.assertEqual(said[0].get("field"), "unsandboxed")        # said under the box that resolves it
        self.assertEqual(recipe.compile(self.a_recipe(["codex@0.160.1"], model_choice="any", model="vendor/m", unsandboxed=True))["errors"], [])

    def test_the_null_control_is_refused_as_it_starts_on_a_machine_without_docker(self):
        b = definitions.get("benchmark", "osworld1")
        with self.assertRaises(run.Refused) as e:
            run.Run(b, definitions.control(b, "nop"), model="", provider="openrouter", dataset="test_small", env={},
                    which=lambda p: None, jobs_root="/nonexistent-never-written")
        self.assertIn("vm_provider=docker needs on this machine docker (docker not on PATH)", str(e.exception))


class UpstreamBounds(unittest.TestCase):
    """The bounds a benchmark's upstream has of its own - τ³-bench's steps and tool errors per conversation,
    OSWorld's agents' steps - are options with ``limit``: a run sets them as any option, the builder shows
    them with the limits, and an OSWorld agent's own steps are its default (``by``)."""

    def osworld_driver(self):
        import importlib.util
        b = definitions.get("benchmark", "osworld1")
        with patch.dict(os.environ, {"NULLIUS_UPSTREAM": "/nonexistent"}), patch("sys.argv", ["driver.py"]):
            spec = importlib.util.spec_from_file_location("osworld1_driver", os.path.join(b["_here"], "driver.py"))
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
        return b, mod

    def test_an_option_bound_is_a_number_and_its_default_by_another_option_names_each_value(self):
        for key in ("tau3-bench", "osworld1"):
            self.assertEqual(definitions.problems(definitions.get("benchmark", key), "benchmark"), [], key)
        b = copy.deepcopy(definitions.get("benchmark", "osworld1"))
        b["options"]["max_steps"]["by"]["agent"].pop("m3")
        self.assertTrue(any("max_steps.by" in p for p in definitions.problems(b, "benchmark")))
        b = copy.deepcopy(definitions.get("benchmark", "osworld1"))
        del b["options"]["max_steps"]["pattern"]
        b["options"]["max_steps"]["values"] = ["default"]
        self.assertTrue(any("max_steps.limit" in p for p in definitions.problems(b, "benchmark")))
        # the value an agent's run gets for a default by another option: beside by, not the default, a value it takes
        for bad in ("default", "0", "many"):
            with self.subTest(yours=bad):
                b = copy.deepcopy(definitions.get("benchmark", "osworld1"))
                b["options"]["max_steps"]["yours"] = bad
                self.assertTrue(any("max_steps.yours" in p for p in definitions.problems(b, "benchmark")))
        # without by: an agent's or a Module's own default, so only where they take the option
        b = copy.deepcopy(definitions.get("benchmark", "osworld1"))
        del b["options"]["max_steps"]["by"]
        self.assertFalse(any("max_steps.yours" in p for p in definitions.problems(b, "benchmark")))
        b["options"]["max_steps"]["setups"] = ["original", "model"]
        self.assertTrue(any("max_steps.yours" in p for p in definitions.problems(b, "benchmark")))

    def test_a_value_some_setups_alone_take_is_never_the_default_of_another(self):
        self.assertEqual(definitions.problems(definitions.get("benchmark", "locomo"), "benchmark"), [])
        for only, yours in (({"none": ["yours"]}, "dialog"), ({"none": ["nope"]}, "dialog"), ({"never": ["original"]}, "dialog"),
                            ({"dialog": ["original"]}, "dialog"), ({"none": ["original"]}, None), ([], "dialog")):
            with self.subTest(only=only, yours=yours):
                b = copy.deepcopy(definitions.get("benchmark", "locomo"))
                o = b["options"]["retrieval"]
                o["only"] = only
                if yours is None:
                    del o["yours"]
                self.assertTrue(any("retrieval.only" in p for p in definitions.problems(b, "benchmark")))

    def test_review_names_the_steps_an_agents_run_gets_and_each_own_agents_under_by(self):
        o = definitions.get("benchmark", "osworld1")["options"]["max_steps"]
        self.assertEqual(recipe._shown(o, "default", {}), "100")
        self.assertEqual(recipe._shown(o, "default", {"agent": "prompt"}), "15")
        self.assertEqual(recipe._shown(o, "default", {"agent": None}), "default")    # several own agents: each one's
        self.assertEqual(recipe._shown(o, "30", {}), "30")

    def test_each_osworld_agents_own_steps_are_its_default_and_a_run_forces_another(self):
        b, mod = self.osworld_driver()
        own = b["options"]["max_steps"]["by"]["agent"]
        for name, spec in mod.AGENTS["agents"].items():
            if "--max_steps" in spec["argv"]:
                self.assertEqual(spec["argv"][spec["argv"].index("--max_steps") + 1], own[name], name)
        argv = ["x.py", "--max_steps", "100", "--model", "m"]
        self.assertEqual(mod.with_steps(argv, "default"), argv)
        self.assertEqual(mod.with_steps(argv, "30"), ["x.py", "--max_steps", "30", "--model", "m"])
        self.assertEqual(mod.with_steps(["x.py"], "30"), ["x.py", "--max_steps", "30"])

    def test_a_recipe_sets_a_bound_on_the_participants_it_applies_to(self):
        r = {"version": 1, "harness": "standard", "name": "t", "title": "t", "benchmark": "tau3-bench", "datasets": ["airline"],
             "others": ["original"], "model_choice": "any", "provider": "openrouter", "model": "vendor/m", "limit": 1,
             "concurrency": 1, "where": "local", "bench_options": {"max_steps": "60", "max_errors": "4"}}
        out = recipe.compile(r)
        self.assertEqual(out["errors"], [])
        self.assertIn("--bench-option max_steps=60", out["script"])
        self.assertIn("--bench-option max_errors=4", out["script"])
        for over in ("0", "201"):        # above the upstream's 200, limits.turns would end it first
            bad = recipe.compile(dict(r, bench_options={"max_steps": over}))["errors"]
            self.assertTrue(bad, over)


class TurnLimit(unittest.TestCase):
    def test_a_units_own_agent_limit_wins_within_bounds(self):
        r = run.Run.__new__(run.Run)
        r.turn_seconds = 900
        self.assertEqual(r.agent_limit({"agent_seconds": 3600}), 3600)
        self.assertEqual(r.agent_limit({}), 900)
        for bad in (0, -5, True, "3600", run.MAX_AGENT_SECONDS + 1):
            self.assertEqual(r.agent_limit({"agent_seconds": bad}), 900, bad)

    def test_a_runs_own_limits_are_forced_over_the_task_and_the_step(self):
        r = run.Run.__new__(run.Run)
        r.turn_seconds = 900
        self.assertEqual((r.phase_limit("setup", 600), r.step_limit("verify", {"seconds": 120}), r.step_limit("verify", {})), (600, 120, 900))
        r.timeouts = {"agent": 60.0, "setup": 30.0, "verify": 45.0}
        self.assertEqual(r.agent_limit({"agent_seconds": 3600}), 60)            # the run's, over the task's own
        self.assertEqual((r.phase_limit("setup", 600), r.phase_limit("score", 600)), (30, 600))
        self.assertEqual((r.step_limit("verify", {"seconds": 120}), r.step_limit("setup", {"seconds": 900})), (45, 30))


GPU = {"summary": "A CUDA GPU with enough memory.", "check": ["nvidia-smi"], "gpu_memory_mb": 12000}
BENCH = {"host": {"gpu": GPU}}
TOO_SMALL = "needs at least 12000 MiB of GPU memory; largest GPU has 11264 MiB"


class GPURequirements(unittest.TestCase):
    def test_only_positive_integer_memory_is_valid(self):
        for value in (None, True, False, 0, -1, 12000.0, "12000", [], {}):
            with self.subTest(value=value):
                self.assertIn("host.gpu.gpu_memory_mb: a positive whole number of MiB",
                              definitions._host({"host": {"gpu": dict(GPU, gpu_memory_mb=value)}}))
        for value in (1, 12000):
            self.assertEqual(definitions._host({"host": {"gpu": dict(GPU, gpu_memory_mb=value)}}), [])

    def test_largest_card_is_used_not_the_sum_and_boundary_is_inclusive(self):
        for output, expected in (("0, 8192\n1, 11264\n", TOO_SMALL), ("0, 8192\n1, 12000\n", None),
                                 ("0, 24576\n1, 8192\n", None)):
            with self.subTest(output=output), patch.object(hostreq.subprocess, "run", return_value=
                    subprocess.CompletedProcess([], 0, output, "")) as query:
                got = hostreq.problems(BENCH, ["gpu"], which=lambda p: True)
                self.assertEqual(got, {"gpu": expected} if expected else {})
                query.assert_called_once_with(
                    ["nvidia-smi", "--query-gpu=index,memory.total", "--format=csv,noheader,nounits"],
                    capture_output=True, text=True, timeout=5)

    def test_unreadable_memory_is_not_reported_as_too_small(self):
        for output, code in (("", 0), ("0, [N/A]\n", 0), ("0, 8192\n1, N/A\n", 0), ("0, 0\n", 0),
                             ("0, -1\n", 0), ("0, 12000 MiB\n", 0), ("0, 24576\n", 1), ("12000\n", 0)):
            with self.subTest(output=output, code=code), patch.object(hostreq.subprocess, "run",
                    return_value=subprocess.CompletedProcess([], code, output, "driver unavailable")):
                self.assertEqual(hostreq.problems(BENCH, ["gpu"], which=lambda p: True),
                                 {"gpu": "nvidia-smi could not report GPU memory"})
        for error in (OSError("unavailable"), subprocess.TimeoutExpired("nvidia-smi", 5)):
            with self.subTest(error=error), patch.object(hostreq.subprocess, "run", side_effect=error):
                self.assertIsNone(hostreq.gpu_memory_mb())

    def test_absent_program_is_reported_without_querying_memory(self):
        with patch.object(hostreq, "gpu_memory_mb") as query:
            self.assertEqual(hostreq.problems(BENCH, ["gpu"], which=lambda p: False),
                             {"gpu": "nvidia-smi not on PATH"})
            query.assert_not_called()

    def test_only_selected_memory_requirements_query_the_gpu_once(self):
        bench = {"host": {**BENCH["host"], "larger": dict(GPU, gpu_memory_mb=24000),
                          "program_only": {"check": ["nvidia-smi"]}}}
        with patch.object(hostreq, "gpu_memory_mb", return_value=12000) as query:
            self.assertEqual(hostreq.problems(bench, ["program_only"], which=lambda p: True), {})
            self.assertEqual(hostreq.problems(bench, [], which=lambda p: True), {})
            query.assert_not_called()
            self.assertEqual(hostreq.problems(bench, ["gpu", "larger"], which=lambda p: True),
                             {"larger": "needs at least 24000 MiB of GPU memory; largest GPU has 12000 MiB"})
            query.assert_called_once_with(None)

    def test_only_the_gpus_the_machine_allows_count(self):
        """gpu_ids (the machine's constraint): the largest of the GPUs allowed,
        none allowed refuses, every GPU when it is not set."""
        cards = subprocess.CompletedProcess([], 0, "0, 24576\n1, 8192\n", "")
        with patch.object(hostreq.subprocess, "run", return_value=cards):
            self.assertEqual(hostreq.gpu_memory_mb(), 24576)
            self.assertEqual(hostreq.gpu_memory_mb([1]), 8192)
            self.assertIsNone(hostreq.gpu_memory_mb([5]))
            self.assertEqual(hostreq.problems(BENCH, ["gpu"], which=lambda p: True), {})
            self.assertEqual(hostreq.problems(BENCH, ["gpu"], which=lambda p: True, gpu_ids=[1]),
                             {"gpu": "needs at least 12000 MiB of GPU memory; largest GPU Nullius may use has 8192 MiB"})
            self.assertEqual(hostreq.problems(BENCH, ["gpu"], which=lambda p: True, gpu_ids=[5]),
                             {"gpu": "no GPU Nullius may use here could report its memory"})
        with patch.object(hostreq, "gpu_memory_mb") as query:
            self.assertEqual(hostreq.problems(BENCH, ["gpu"], which=lambda p: True, gpu_ids=[]),
                             {"gpu": "this machine allows Nullius no GPU"})
            query.assert_not_called()
        # this machine's constraint reaches Review's check, and a run's
        bench = definitions.get("benchmark", "longmemeval")
        other, _ = definitions.setup(bench, "original", "gpt-4o", "openai")
        with patch.object(hostreq.subprocess, "run", return_value=cards), \
                patch.dict(os.environ, {"HOST_CONSTRAINTS": '{"local": {"gpu_ids": [1]}}'}):
            rows = prerequisites.check_here([], {"stella_gpu": bench["host"]["stella_gpu"]}, which=lambda p: True)
            self.assertEqual(rows[0]["state"], "missing"); self.assertIn("Nullius may use has 8192 MiB", rows[0]["detail"])
            with self.assertRaisesRegex(run.Refused, "Nullius may use has 8192 MiB"):
                run.Run(bench, other, model="gpt-4o", provider="openai", dataset="longmemeval_s",
                        bench_options={"retriever": "flat-stella-session"}, env={}, which=lambda p: True,
                        jobs_root="/nonexistent-never-written", constraints={"gpu_ids": [1]})

    def test_builder_and_run_refuse_stella_with_the_same_explanation(self):
        bench = definitions.get("benchmark", "longmemeval")
        other, why = definitions.setup(bench, "original", "gpt-4o", "openai")
        self.assertFalse(why)
        with patch.object(hostreq, "gpu_memory_mb", return_value=11264):
            for retriever in ("flat-stella-session", "flat-stella-turn"):
                with self.subTest(retriever=retriever), self.assertRaises(run.Refused) as raised:
                    run.Run(bench, other, model="gpt-4o", provider="openai", dataset="longmemeval_s",
                            bench_options={"retriever": retriever}, env={}, which=lambda p: True,
                            jobs_root="/nonexistent-never-written")
                rows = prerequisites.check_here([], {"stella_gpu": bench["host"]["stella_gpu"]}, which=lambda p: True)
                self.assertEqual(rows[0]["detail"], TOO_SMALL)
                self.assertEqual(rows[0]["state"], "missing")
                self.assertIn(rows[0]["detail"], str(raised.exception))
                self.assertFalse(prerequisites.ready([{"rows": rows}]))

    def test_stella_can_start_at_the_minimum_and_contriever_does_not_probe_memory(self):
        bench = definitions.get("benchmark", "longmemeval")
        other, _ = definitions.setup(bench, "original", "gpt-4o", "openai")
        with patch.object(hostreq, "gpu_memory_mb", return_value=12000) as query:
            for retriever in ("flat-contriever-session", "flat-contriever-turn", "flat-stella-session"):
                run.Run(bench, other, model="gpt-4o", provider="openai", dataset="longmemeval_s",
                        bench_options={"retriever": retriever}, env={"OPENAI_API_KEY": "fixture"}, which=lambda p: True,
                        jobs_root="/nonexistent-never-written")
            query.assert_called_once_with(None)
            rows = prerequisites.check_here([], {"gpu": GPU}, which=lambda p: True)
            self.assertTrue(prerequisites.ready([{"rows": rows}]))



GSM8K = {"version": 1, "harness": "standard", "name": "gsm8k-experiment", "title": "GSM8K experiment",
         "benchmark": "gsm8k", "datasets": ["platinum"], "others": ["original", "codex@0.160.1"],
         "model_choice": "any", "provider": "openai", "model": "gpt-5-mini", "limit": "", "concurrency": "",
         "unsandboxed": True, "where": "local", "backend": "local", "options": {"original": {}}}


class ReviewRows(unittest.TestCase):
    def rows(self, **kw):
        out = recipe.compile(dict(GSM8K, **kw))
        self.assertEqual(out["errors"], [])
        return {r[1]: r[2] for r in out["review"]}

    def test_a_setting_every_dataset_shares_names_no_dataset(self):
        self.assertEqual(self.rows(datasets=["test", "platinum"])["Temperature"], "default (its default)")

    def test_an_agent_option_reads_by_its_label_not_its_key(self):
        self.assertNotIn("reasoning_effort", self.rows()["Options of Codex 0.160.1"])
        self.assertEqual(self.rows()["Options of Codex 0.160.1"], "Reasoning effort medium (its default), Web tools default (its default)")   # as the Setup step words it

    def test_a_module_option_reads_by_its_label_not_its_key(self):
        out = recipe.compile(dict(GSM8K, benchmark="locomo", datasets=["locomo10"], others=["mem0"], options={}))
        self.assertEqual(out["errors"], [])
        options = {r[1]: r[2] for r in out["review"]}["Options"]
        self.assertTrue(options.startswith("Reasoning effort default (its default), Infer on (its default)"), options)
        self.assertNotIn("_", options)


if __name__ == "__main__":
    unittest.main()
