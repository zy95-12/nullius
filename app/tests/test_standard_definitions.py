"""The standard's definitions are refused for what they get wrong, and pairs
fit on the ports Nullius can give, whatever their kits scored."""
from __future__ import annotations

import argparse
import contextlib
import copy
import io
import json
import os
import shutil
import sys
import tempfile
import unittest
from unittest import mock

from nullius.standard import cli
from nullius.standard.contract import definitions, match, ports
from nullius.standard.protocols import jsonl
from tests import APP

BENCH = {
    "schema": "nullius.benchmark/v1", "key": "toy", "label": "Toy", "summary": "A toy.",
    "family": "agent", "needs": ["agent.task/v1", "agent.workspace/v1"],
    "driver": {"command": ["python3", "{here}/driver.py"]},
    "datasets": [{"id": "all", "units": 3}],
    "units": {"noun": "task", "nouns": "tasks"},
    "score": {"kind": "pass", "says": "the file is right"},
}
AGENT = {
    "schema": "nullius.agent/v1", "key": "bot", "label": "Bot", "summary": "A bot.",
    "start": {"acp": ["python3", "{here}/agent.py"]},
    "model": {"apis": ["chat"], "env": {"OPENAI_BASE_URL": "{base_url}", "OPENAI_API_KEY": "{key}"}},
    "offers": ["agent.task/v1", "agent.workspace/v1"],
    "proven": {"agent.task/v1": {"on": "2026-10-10", "passed": "1/1"},
               "agent.workspace/v1": {"on": "2026-10-10", "passed": "1/1"}},
}
MODULE = {
    "schema": "nullius.capability/v1", "key": "mem", "label": "Mem", "summary": "A memory.",
    "kind": "memory", "start": {"command": ["python3", "{here}/capability.py"]},
    "offers": ["cap.memory/v1"], "proven": {"cap.memory/v1": {"on": "2026-10-10", "passed": "1/1"}},
}


def loaded(d, kind):
    """As a load gives it: resolved, its ``offers`` from how Nullius talks to it."""
    return definitions.resolve(dict(d, _kind=kind, _here="/nowhere"))


class Problems(unittest.TestCase):
    def bad(self, d, kind, edit, says):
        d = copy.deepcopy(d)
        edit(d)
        got = definitions.problems(d, kind)
        self.assertTrue(any(says in p for p in got), got)

    def test_caches_stay_inside_the_home(self):
        self.assertEqual(definitions.problems(dict(AGENT, caches=["{home}/.codex/.tmp", "{home}/.npm"]), "agent"), [])
        self.assertEqual(definitions.problems(dict(MODULE, caches=["{home}/.cache/x"]), "module"), [])
        for c in (["{home}"], ["{home}/"], ["{home}/../out"], ["{home}/a/../../b"], ["/tmp/x"], ["{install}/x"], "{home}/.npm"):
            self.bad(dict(AGENT, caches=c), "agent", lambda d: None, "caches: a list of paths under {home}/")

    def test_a_project_install_needs_its_upstream_and_a_pinned_shape(self):
        up = {"repository": "https://example.org/x/y", "tested": "a" * 40, "license": "MIT"}
        ok = dict(MODULE, upstream=up, env={"HF_HUB_OFFLINE": "1", "WHERE": "{install}/x"},
                  install={"python": "3.12", "project": "services/a", "extras": ["search"],
                           "indexes": [{"url": "https://download.pytorch.org/whl/cpu", "packages": ["torch"]}], "prefetch": ["BAAI/bge-small-en-v1.5"]})
        self.assertEqual(definitions.problems(ok, "module"), [])
        self.bad(ok, "module", lambda d: d.pop("upstream"), "install.project: needs upstream")
        self.bad(ok, "module", lambda d: d["install"].update(project="../out"), "install.project: a folder")
        self.bad(ok, "module", lambda d: d["install"].update(prefetch=["not a model"]), "install.prefetch")
        self.bad(ok, "module", lambda d: d["install"].update(indexes=[{"url": "http://x"}]), "install.indexes[0]")
        self.bad(ok, "module", lambda d: d["install"].pop("project"), "install.extras: extras of install.project")
        self.bad(ok, "module", lambda d: d["env"].update(X="{key}"), "env.X: {key} is not a slot")
        self.bad(ok, "module", lambda d: d["env"].update(X="$(rm -rf ~)"), "env.X: a variable name and a plain template")

    def test_install_commands_are_plain_words_naming_only_the_install(self):
        cmds = [["uv", "pip", "install", "--python", "{install}/.venv/bin/python", "{install}/src/svc[geo,web]"],
                ["{install}/runtime/bin/python", "{install}/src/install.py"],
                ["/usr/lib/apt/apt-helper", "download-file", "https://example.org/lib_1.0~24.04.1_amd64.deb",
                 "{install}/lib.deb", "SHA256:" + "a" * 64]]
        ok = dict(AGENT, install={"pip": ["agent==1.0"], "commands": cmds})
        self.assertEqual(definitions.problems(ok, "agent"), [])
        self.bad(ok, "agent", lambda d: d["install"].update(commands=[]), "install.commands: a list of commands")
        self.bad(ok, "agent", lambda d: d["install"].update(commands=["uv pip install x"]), "install.commands[0]: a list of words")
        self.bad(ok, "agent", lambda d: d["install"]["commands"][1].append("{home}/x"), "install.commands[1]: {home} is not a slot")
        self.bad(ok, "agent", lambda d: d["install"]["commands"][1].append("$(curl x)"), "is not a plain word")

    def test_a_wheel_by_url_is_pinned_by_its_digest(self):
        wheel = {"url": "https://example.org/r/model-1.0-py3-none-any.whl", "sha256": "a" * 64}
        ok = dict(MODULE, install={"pip": ["lib==1.0"], "wheels": [wheel]})
        self.assertEqual(definitions.problems(ok, "module"), [])
        for bad in ({"url": wheel["url"]}, dict(wheel, sha256="abc"), dict(wheel, url="http://example.org/r/m.whl"),
                    dict(wheel, url="https://example.org/r/model.tar.gz"), "model==1.0"):
            self.bad(ok, "module", lambda d, bad=bad: d["install"].update(wheels=[bad]), "install.wheels[0]")

    def test_a_wheel_of_the_definitions_folder_is_named_by_its_path_alone(self):
        here = tempfile.mkdtemp(prefix="nullius-wheel-")
        self.addCleanup(shutil.rmtree, here, True)
        os.makedirs(os.path.join(here, "dist"))
        open(os.path.join(here, "dist", "bot-0.1.0-py3-none-any.whl"), "wb").close()
        ok = dict(AGENT, _here=here, install={"wheels": [{"path": "dist/bot-0.1.0-py3-none-any.whl"}]})
        self.assertEqual(definitions.problems(ok, "agent"), [])
        for bad in ({"path": "../bot-0.1.0-py3-none-any.whl"}, {"path": "/tmp/bot-0.1.0-py3-none-any.whl"}, {"path": "dist/bot.tar.gz"},
                    {"path": "dist/bot-0.1.0-py3-none-any.whl\n"},
                    {"path": "dist/bot-0.1.0-py3-none-any.whl", "sha256": "a" * 64},
                    {"path": "dist/bot-0.1.0-py3-none-any.whl", "url": "https://example.org/r/bot-0.1.0-py3-none-any.whl", "sha256": "a" * 64}):
            self.bad(ok, "agent", lambda d, bad=bad: d["install"].update(wheels=[bad]), "install.wheels[0]: {url")
        self.bad(ok, "agent", lambda d: d["install"].update(wheels=[{"path": "dist/gone-0.1.0-py3-none-any.whl"}]),
                 "install.wheels[0]: dist/gone-0.1.0-py3-none-any.whl is not in the definition's folder")
        # a build off a checkout names its commit after a + (a local version)
        local = "dist/bot-0.1.dev3+g1a2b3c4-py3-none-any.whl"
        open(os.path.join(here, local), "wb").close()
        self.assertEqual(definitions.problems(dict(ok, install={"wheels": [{"path": local}]}), "agent"), [])
        # a link is not the file: a run on a host carries the folder's own files, so a link is refused here too
        os.symlink(os.path.join(here, "dist"), os.path.join(here, "built"))
        os.symlink("bot-0.1.0-py3-none-any.whl", os.path.join(here, "dist", "latest-0.1.0-py3-none-any.whl"))
        for linked in ("built/bot-0.1.0-py3-none-any.whl", "dist/latest-0.1.0-py3-none-any.whl"):
            self.bad(ok, "agent", lambda d, linked=linked: d["install"].update(wheels=[{"path": linked}]),
                     f"install.wheels[0]: {linked} is a link: put the file itself in the definition's folder")
        # two of one file name would be one file in the install
        os.makedirs(os.path.join(here, "old"))
        open(os.path.join(here, "old", "bot-0.1.0-py3-none-any.whl"), "wb").close()
        self.bad(ok, "agent", lambda d: d["install"]["wheels"].append({"path": "old/bot-0.1.0-py3-none-any.whl"}),
                 "install.wheels: bot-0.1.0-py3-none-any.whl twice: the install keeps one file a name")
        # a benchmark's driver is pinned, never a candidate: its wheels are by URL and sha256 alone
        self.bad(dict(BENCH, _here=here), "benchmark",
                 lambda d: d["driver"].update(install={"wheels": [{"path": "dist/bot-0.1.0-py3-none-any.whl"}]}),
                 "driver.install.wheels[0]: {url: https, a .whl, sha256: the file's}")

    def test_a_python_git_dependency_requires_https_and_a_full_commit(self):
        base = "sdk @ git+https://example.org/team/sdk.git@"
        pin = base + "a" * 40
        self.assertEqual(definitions.problems(dict(AGENT, install={"pip": ["agent==1.0", pin]}), "agent"), [])
        for invalid in (base + "main", base + "v1.0", base + "a" * 7,
                        pin.replace("https://", "http://"), pin.replace("https://", "ssh://"),
                        pin.replace("example.org", "user:password@example.org"),
                        pin + "#subdirectory=other", pin + "\n", "sdk>=1.0"):
            with self.subTest(pin=invalid):
                self.bad(AGENT, "agent", lambda d: d.update(install={"pip": [invalid]}), "install.pip")

    def test_a_dataset_is_in_the_upstream_or_downloaded_with_its_digest(self):
        url = "https://huggingface.co/datasets/x/y/resolve/" + "a" * 40 + "/d.json"
        self.assertEqual(definitions.problems(dict(BENCH, datasets=[{"id": "d", "url": url, "sha256": "b" * 64, "units": 2}]), "benchmark"), [])
        self.bad(BENCH, "benchmark", lambda d: d.update(datasets=[{"id": "d", "url": url, "units": 2}]), "sha256")
        self.bad(BENCH, "benchmark", lambda d: d.update(datasets=[{"id": "d", "url": url, "path": "d.json", "sha256": "b" * 64, "units": 2}]), "not both")
        self.bad(BENCH, "benchmark", lambda d: d["datasets"][0].update(path="data/x.json", sha256="abc"), "sha256")

    def test_a_judge_is_named_and_said(self):
        self.assertEqual(definitions.problems(dict(BENCH, score={"kind": "pass", "says": "s", "judge": {"model": "gpt-4o", "says": "the paper's"}}), "benchmark"), [])
        self.bad(BENCH, "benchmark", lambda d: d.update(score={"kind": "pass", "says": "s", "judge": {"model": "gpt 4o"}}), "score.judge")

    def test_a_dataset_may_name_its_own_judge(self):
        score = {"kind": "pass", "says": "s", "judge": {"model": "gpt-4o", "says": "the paper's"}}
        own = {"model": "claude-opus-4.6", "says": "this split's"}
        d = dict(BENCH, score=score, datasets=[dict(BENCH["datasets"][0], judge=own), {"id": "rest", "units": 1}])
        self.assertEqual(definitions.problems(d, "benchmark"), [])
        self.assertEqual([definitions.judge_of(d, x)["model"] for x in d["datasets"]], ["claude-opus-4.6", "gpt-4o"])
        self.bad(BENCH, "benchmark", lambda d: d["datasets"][0].update(judge=own), "datasets[0].judge")

    def test_a_simulator_may_play_the_user_of_some_datasets_alone(self):
        sim = {"model": "claude-opus-4.6", "says": "a customer"}
        d = dict(BENCH, needs=["agent.conversation/v1"], datasets=[BENCH["datasets"][0], {"id": "talk", "units": 1}])
        for scope, want in ((None, ["claude-opus-4.6", "claude-opus-4.6"]), (["talk"], [None, "claude-opus-4.6"])):
            x = dict(d, simulator=dict(sim, **({"datasets": scope} if scope else {})))
            self.assertEqual(definitions.problems(x, "benchmark"), [])
            self.assertEqual([(definitions.simulator_of(x, ds) or {}).get("model") for ds in x["datasets"]], want)
            self.assertEqual(definitions.simulator_of(x, "talk"), definitions.simulator_of(x), "by id; none given, the benchmark's")
        for scope in ([], ["gone"], ["talk", "talk"], "talk", [1]):
            with self.subTest(scope=scope):
                self.bad(d, "benchmark", lambda y: y.update(simulator=dict(sim, datasets=scope)), "simulator.datasets")

    def test_an_example_is_marked_true_or_false_on_an_agent_or_a_feature(self):
        self.assertEqual(definitions.problems(dict(AGENT, example=True), "agent"), [])
        self.bad(AGENT, "agent", lambda d: d.update(example="yes"), "example: true or false")
        self.bad(BENCH, "benchmark", lambda d: d.update(example=True), "example: true or false")

    def test_agent_company_is_optional_nonempty_text(self):
        self.assertEqual(definitions.problems(dict(AGENT, company="Maker"), "agent"), [])
        for value in (None, "", "   ", 7):
            self.bad(AGENT, "agent", lambda d: d.update(company=value), "company:")

    def test_unknown_port_is_named_and_one_of_the_other_family_refused(self):
        self.bad(BENCH, "benchmark", lambda d: d["needs"].append("agent.telepathy/v1"), "'agent.telepathy/v1' is not a port")
        self.bad(BENCH, "benchmark", lambda d: d["needs"].append("cap.memory/v1"), "not the agent")
        self.bad(BENCH, "benchmark", lambda d: d.update(needs=[]), "needs: at least one port, or an original setup")
        alone = dict(BENCH, needs=[], setups={"original": {"summary": "Its own agent.", "providers": {"openrouter": ""}}})
        self.assertEqual(definitions.problems(alone, "benchmark"), [])
        self.assertEqual(match.fit(alone, loaded(AGENT, "agent")), ["Toy runs only as its Original setup"])
        self.assertEqual(match.fit(alone, {"_kind": "upstream", "key": "original"}), [])

    def test_an_original_setup_says_what_it_speaks(self):
        from nullius.standard.runner import run
        bench = dict(BENCH, setups={"original": {"summary": "Its own agent.", "providers": {"anthropic": ""}}})
        orig, _ = definitions.setup(bench, "original", "m", "anthropic")
        with self.assertRaises(run.Refused):                    # chat by default, which Anthropic does not serve
            run.key_header("anthropic", orig, {})
        bench["setups"]["original"]["apis"] = ["messages", "chat"]
        self.assertEqual(definitions.problems(bench, "benchmark"), [])
        orig, _ = definitions.setup(bench, "original", "m", "anthropic")
        self.assertEqual(run.key_header("anthropic", orig, {}), "x-api-key")
        self.bad(BENCH, "benchmark", lambda d: d.update(setups={"original": {"summary": "x", "providers": {"openrouter": ""}, "apis": ["fax"]}}),
                 "setups.original.apis: some of")

    def test_shell_in_a_command_is_refused(self):
        self.bad(BENCH, "benchmark", lambda d: d["driver"].update(command=["sh", "-c", "rm -rf ~"]), "is not a plain word")

    def test_upstream_at_a_full_commit(self):
        self.bad(BENCH, "benchmark", lambda d: d.update(upstream={"repository": "https://github.com/a/b", "tested": "main", "license": "MIT"}),
                 "upstream.tested")

    def test_an_agents_cli_offers_only_what_its_commands_take(self):
        """Tools need the {mcp} file in each of its commands, a conversation a resume; ACP carries every port; either
        way, less what its ``lacks`` names. What it offers is never read from a file, its proofs or a claim."""
        offers = lambda start, **kw: definitions.resolve(dict(AGENT, start=start, **kw))["offers"]
        self.assertEqual(offers({"command": ["bot", "{prompt}"]}), ["agent.task/v1", "agent.workspace/v1", "agent.search/v1"])
        self.assertNotIn("agent.tools/v1", offers({"command": ["bot", "{mcp}", "{prompt}"], "resume": ["bot", "-c", "{prompt}"]}))
        every = [p for p in ports.PORTS if ports.family(p) == "agent"]
        self.assertEqual(offers({"command": ["bot", "{mcp}", "{prompt}"], "resume": ["bot", "-c", "{mcp}", "{prompt}"]}), every)
        self.assertEqual(offers({"acp": ["bot"]}, offers=["agent.task/v1"], proven={}), every)
        # what a way's own code drops (an adapter that never passes MCP servers on), that way alone
        both = {"acp": ["bot"], "command": ["bot", "{mcp}", "{prompt}"], "resume": ["bot", "-c", "{mcp}", "{prompt}"]}
        mcp = ["agent.tools/v1", "agent.browser/v1", "agent.computer/v1"]
        got = definitions.resolve(dict(AGENT, start=both, lacks={"acp": mcp, "cli": ["agent.computer/v1"]}))
        self.assertEqual(got["offers"], [p for p in every if p not in mcp])
        self.assertEqual(definitions.by_way(got)["offers"], got["offers"])
        self.assertEqual(definitions.by_way(got, "cli")["offers"], [p for p in every if p != "agent.computer/v1"])
        self.bad(AGENT, "agent", lambda d: d.update(lacks={"cli": ["agent.tools/v1"]}), "lacks:")          # it has no CLI
        self.bad(AGENT, "agent", lambda d: d.update(lacks={"acp": ["cap.memory/v1"]}), "lacks:")
        self.bad(AGENT, "agent", lambda d: d.update(start={"command": ["bot", "{prompt}"], "resume": ["bot", "-c"]}), "start.resume: carries {prompt}")
        self.assertEqual(definitions.problems(dict(AGENT, start={"command": ["bot", "{mcp}", "{prompt}"]}, offers=["agent.conversation/v1"]), "agent"), [])

    def test_model_templates_use_known_slots_and_stay_in_home(self):
        self.bad(AGENT, "agent", lambda d: d["model"]["env"].update(X="{password}"), "is not a slot")
        self.bad(AGENT, "agent", lambda d: d["model"].update(files={"/etc/passwd": "t.toml"}), "is a path under {home}/")
        self.bad(AGENT, "agent", lambda d: d.update(model={"apis": ["chat"]}), "env or files")
        self.assertEqual(definitions.problems(dict(MODULE, model={"apis": ["chat"], "env": {"API_BASE": "{base_url}"}}), "module"), [])
        self.bad(MODULE, "module", lambda d: d.update(model={"apis": ["chat"], "env": {"API_BASE": "{secret}"}}), "is not a slot")

    def test_side_models_are_model_names_each_once(self):
        ok = json.loads(json.dumps(AGENT))
        ok["model"].update(apis=["chat", "messages"], side_models=["a-reviewer", "vendor/summary-1"])
        self.assertEqual(definitions.problems(ok, "agent"), [])
        for side in ("a-reviewer", ["x", "x"], ["bad name"], [3]):
            self.bad(AGENT, "agent", lambda d, s=side: d["model"].update(side_models=s), "model.side_models")

    def test_feature_offers_ports_of_its_kind(self):
        self.assertEqual(definitions.resolve(MODULE)["offers"], ["cap.memory/v1"])
        self.assertEqual(definitions.resolve(dict(MODULE, kind="retriever"))["offers"], [])

    def test_every_port_name_is_well_formed_and_every_kit_exists(self):
        names = {k["key"] for k in definitions.kits()}
        for p, spec in ports.PORTS.items():
            self.assertRegex(p, ports.NAME)
            if spec["kit"]:
                self.assertIn(spec["kit"], names, p)
        for k in definitions.kits():
            self.assertEqual(len(k["needs"]), 1, k["key"])        # a kit proves one port

    def test_every_kit_stays_at_version_1_and_bundled_proofs_claim_no_more_than_their_kit(self):
        for k in definitions.kits():
            self.assertEqual(definitions.kit_version(k), 1, k["key"])
        for kind in ("agent", "module"):
            for d in definitions.load(kind, every=True)[0]:
                for way in definitions.WAYS:                                        # each way's scores, failed ones too
                    for k in definitions.kits():
                        p = k["needs"][0]
                        r = definitions.kit_result(definitions.by_way(d, way), p)
                        if r:
                            with self.subTest(entry=d["_ref"], way=way, port=p):
                                self.assertLessEqual(definitions.proof_kit(r), definitions.kit_version(k))
                                self.assertLessEqual(set(r.get("skills") or {}), set(definitions.port_skills(p)))

    def test_a_save_applies_its_change_to_the_file_as_it_is_now(self):
        """Two proofs of one benchmark overlap, or the user edits it while a
        conformance check runs: both writes must survive."""
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "standard.json")
            with open(path, "w") as f:
                json.dump(dict(BENCH, proven={}), f)
            first, second = (dict(BENCH, proven={}, _here=tmp, _kind="benchmark") for _ in range(2))
            definitions.save(first, lambda cur: cur.update(proven=dict(cur.get("proven") or {}, a={"nop": {"on": "1"}})))
            with open(path) as f:
                edited = json.load(f)
            edited["summary"] = "Edited meanwhile."
            with open(path, "w") as f:
                json.dump(edited, f)
            definitions.save(second, lambda cur: cur.update(proven=dict(cur.get("proven") or {}, b={"nop": {"on": "2"}})))
            with open(path) as f:
                self.assertEqual(json.load(f), edited)
            saved = definitions.read_document(path, "benchmark")
        self.assertEqual(sorted(saved["proven"]), ["a", "b"])
        self.assertEqual(saved["summary"], "Edited meanwhile.")
        self.assertEqual(sorted(second["proven"]), ["a", "b"])           # the caller sees what was written

    def test_a_field_of_the_wrong_type_leaves_the_definition_out_and_says_so(self):
        """agent.json with "model": "gpt-4o", standard.json with "score": "pass":
        the checks say so and the pages answer. A start that is not an object, an agent's
        (versioned, with lacks) or a Module's, is said as start's own problem."""
        with tempfile.TemporaryDirectory() as tmp:
            for kind, wrong, says in (("agent", {"model": "gpt-4o"}, "wrong type"), ("benchmark", {"score": "pass"}, "wrong type"),
                                      ("agent", {"start": 12, "lacks": {}, "default": "1", "versions": {"1": {}}}, "start: acp, command"),
                                      ("module", {"start": 12}, "start.command: a list of words")):
                path = os.path.join(tmp, definitions.KINDS[kind]["file"])
                with open(path, "w") as f:
                    json.dump({"schema": f"nullius.{kind}/v1", "key": "x", "label": "X", "summary": "x", **wrong}, f)
                d, bad = definitions._read(path, kind, "x")
                self.assertIsNone(d)
                self.assertTrue(any(says in b for b in bad), bad)

    def test_catalogue_check_details_cover_the_driver_units(self):
        with tempfile.TemporaryDirectory() as tmp:
            for kit in definitions.kits():
                with self.subTest(kit=kit["key"]):
                    driver = jsonl.Proc([sys.executable, os.path.join(definitions.KITS, kit["key"], "driver.py")],
                                       cwd=tmp, env=dict(os.environ, PYTHONPATH=str(APP)),
                                       log=os.path.join(tmp, "driver.log"))
                    try:
                        units = driver.request("units", dataset="kit", timeout=10)["units"]
                    finally:
                        driver.close()
                    details = kit["check_details"]
                    self.assertEqual(list(details), units)
                    self.assertEqual(len(details), sum(d["units"] for d in kit["datasets"]))
                    for detail in details.values():
                        for field in ("label", "task", "passes"):
                            self.assertTrue(detail[field].strip())


class DecimalBenchmarkOptions(unittest.TestCase):
    def test_temperature_accepts_decimals_and_rejects_invalid_values(self):
        for key in ("gsm8k", "humaneval"):
            bench = definitions.get("benchmark", key)
            for value in ("default", "0", "0.5", "0.2", "0.8", "1.25"):
                with self.subTest(key=key, value=value):
                    values, errors = definitions.bench_options_of(bench, bench["datasets"][0]["id"],
                                                                 {"temperature": value}, setup="original")
                    self.assertEqual(errors, [])
                    self.assertEqual(values["temperature"], value)
            for value in ("-1", "nan", "inf", "abc", "0.5;echo"):
                with self.subTest(key=key, invalid=value):
                    self.assertTrue(definitions.option_problem(bench["options"]["temperature"], value))

class Fit(unittest.TestCase):
    def test_fits_when_every_need_is_offered(self):
        self.assertEqual(match.fit(BENCH, loaded(AGENT, "agent")), [])

    def test_missing_port_is_named(self):
        """A port it cannot be given: a CLI without a resume holds no conversation."""
        b = dict(BENCH, needs=BENCH["needs"] + ["agent.conversation/v1"])
        why = match.fit(b, loaded(dict(AGENT, start={"command": ["bot", "{prompt}"]}), "agent"))
        self.assertEqual(len(why), 1)
        self.assertIn("agent.conversation/v1", why[0])
        self.assertIn("does not offer", why[0])

    def test_a_kit_score_never_refuses_a_pair(self):
        """Not run, failed, or made on another version: a score shown beside it, and the pair still fits."""
        for proven in ({}, {"failed": {"agent.task/v1": {"passed": "0/3"}}}, {"agent.task/v1": {"passed": "3/3", "version": "0.9"}}):
            with self.subTest(proven=proven):
                self.assertEqual(match.fit(BENCH, loaded(dict(AGENT, proven=proven), "agent")), [])

    def test_a_reference_agent_fits_its_own_benchmarks_alone(self):
        a = loaded(dict(AGENT, only_for=["toy"]), "agent")
        self.assertEqual(match.fit(BENCH, a), [])
        why = match.fit(dict(BENCH, key="other"), a)
        self.assertEqual(why, ["Bot is the reference agent of toy, and runs no other benchmark"])
        for bad in ([], "toy", ["toy", "toy"], ["Not A Key"]):
            with self.subTest(only_for=bad):
                self.assertIn("only_for: the keys of the benchmarks it is the reference agent of, each once",
                              definitions.problems(dict(AGENT, only_for=bad), "agent"))
        self.assertEqual(definitions.problems(dict(AGENT, only_for=["toy"]), "agent"), [])

    def test_feature_never_runs_an_agent_benchmark(self):
        self.assertIn("takes an agent", match.fit(BENCH, loaded(MODULE, "module"))[0])

    def test_table_offers_each_family_its_own(self):
        fb = dict(BENCH, key="fb", family="module", needs=["cap.memory/v1"])
        t = match.table([BENCH, fb], [loaded(AGENT, "agent")], [loaded(MODULE, "module")])
        self.assertEqual(t, {"toy": {"bot": []}, "fb": {"mem": []}})


class Load(unittest.TestCase):
    def test_folder_name_is_the_key_and_bad_files_are_reported(self):
        with tempfile.TemporaryDirectory() as root:
            for key, body in (("toy", BENCH), ("other", dict(BENCH, key="toy")), ("broken", None)):
                os.makedirs(os.path.join(root, "benchmarks", key))
                with open(os.path.join(root, "benchmarks", key, "standard.json"), "w") as f:
                    f.write(json.dumps(body) if body else "{")
            got, bad = definitions.load("benchmark", root)
            self.assertEqual([d["key"] for d in got], ["toy"])
            self.assertTrue(any("not its folder's name" in b for b in bad), bad)
            self.assertTrue(any("broken" in b for b in bad), bad)

    def test_a_definition_that_still_says_task_parts_loads_with_one_warning(self):
        parts = [{"id": "office", "label": "Office tasks", "prefixes": ["writer__"]}]
        versioned = dict(BENCH, upstream={"license": "unknown"}, default="1", versions={"1": {"task_parts": parts}, "2": {"task_parts": parts}}, task_parts=parts)
        with tempfile.TemporaryDirectory() as root:
            for key, body in (("toy", dict(BENCH, task_parts=parts)), ("two", dict(versioned, key="two"))):
                os.makedirs(os.path.join(root, "benchmarks", key))
                with open(os.path.join(root, "benchmarks", key, "standard.json"), "w") as f:
                    json.dump(body, f)
            got, bad = definitions.load("benchmark", root, every=True)
        self.assertEqual((bad, [d["_ref"] for d in got]), ([], ["toy", "two@1", "two@2"]))
        self.assertEqual([d["_warnings"] for d in got], [["benchmark toy: task_parts: no longer has an effect; remove it"]] * 1
                         + [["benchmark two: task_parts: no longer has an effect; remove it"]] * 2)
        self.assertEqual(definitions.warnings(BENCH, "benchmark"), [])

    def test_the_bundle_passes_nullius_standard_check(self):
        """Every definition, kit, settings inventory and catalogue entry, under an empty profile."""
        out = io.StringIO()
        with tempfile.TemporaryDirectory() as home, mock.patch.dict(os.environ, {"NULLIUS_HOME": home}), \
                contextlib.redirect_stdout(out):
            os.environ.pop("NULLIUS_CATALOGUE", None)
            code = cli.cmd_check(argparse.Namespace(path=None))
        self.assertEqual(out.getvalue(), "ok\n")
        self.assertEqual(code, 0)


if __name__ == "__main__":
    unittest.main()
