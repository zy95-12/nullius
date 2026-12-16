"""A benchmark's driver runs the upstream's own code, in an environment of
its own: ``driver.install`` is checked as an agent's ``install`` is, installed
once per digest under ``drivers/``, never handed a secret, and filled into
``{install}`` in the driver's command wherever a driver starts.

Then, for the catalogue's drivers that call their upstream (GSM8K, HumanEval,
LoCoMo, LongMemEval), the driver's verdict is the upstream's own for the same
inputs: the upstream called directly, in the same environment, beside the
driver; and a reader asked by the upstream's own client call sends what that
call sends, retries included, to a fake model on loopback. GPQA's driver is
checked on what it does around its upstream: the question the script never
asks, the vote carried from answer to score, the .env it must not load, and
that no unit is named in its entry. WebArena-Infinity's driver is checked on a
made-up upstream: what its runner is given and the verdict it reads. The other
checks need the upstream and the driver's environment installed under ``STANDARD_DIR``
(``cli prove KEY`` installs both) and are skipped without them; nothing here
reaches the network."""
from __future__ import annotations

import fcntl
import gzip
import http.server
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest import mock
from pathlib import Path

from nullius.standard.backends import container
from nullius.standard.contract import definitions
from nullius.standard.protocols import jsonl
from nullius.standard.requirements import install
from nullius.standard.runner import run
from tests import docker_tier

BENCH = {
    "schema": "nullius.benchmark/v1", "key": "b", "label": "B", "summary": "s", "family": "agent",
    "needs": ["agent.task/v1"], "upstream": {"license": "MIT"},
    "driver": {"command": ["python3", "{here}/driver.py"]},
    "datasets": [{"id": "d", "units": 1}], "units": {"noun": "task", "nouns": "tasks"},
    "score": {"kind": "pass", "says": "s"},
}


def bench(**driver) -> dict:
    return dict(json.loads(json.dumps(BENCH)), driver=dict(BENCH["driver"], **driver))


class Schema(unittest.TestCase):
    def test_preflight_is_an_explicit_driver_capability(self):
        self.assertEqual(definitions.problems(bench(preflight=True), "benchmark"), [])
        self.assertTrue(any("driver.preflight" in e for e in definitions.problems(bench(preflight="yes"), "benchmark")))

    def test_a_driver_install_is_checked_as_an_install_is(self):
        b = bench(command=["{install}/.venv/bin/python", "{here}/driver.py"],
                  install={"python": "3.12", "pip": ["openai==1.35.1"],
                           "indexes": [{"url": "https://download.pytorch.org/whl/cpu", "packages": ["torch==2.5.1"]}]})
        self.assertEqual(definitions.problems(b, "benchmark"), [])
        bad = definitions.problems(bench(install={"pip": ["openai"]}), "benchmark")
        self.assertIn("driver.install.pip: 'openai' is not name==version or name @ git+https://repository@full-commit", bad)
        bad = definitions.problems(bench(install={"project": "."}), "benchmark")
        self.assertTrue(any(p.startswith("driver.install.project: needs upstream.repository") for p in bad), bad)

    def test_install_in_the_command_needs_a_driver_install(self):
        bad = definitions.problems(bench(command=["{install}/.venv/bin/python", "{here}/driver.py"]), "benchmark")
        self.assertIn("driver.command: {install} names driver.install, which is not set", bad)
        bad = definitions.problems(bench(command=["{prompt}"]), "benchmark")
        self.assertTrue(any("{prompt} is not a slot" in p for p in bad), bad)

    def test_a_version_may_change_the_driver_install(self):
        d = json.loads(json.dumps(BENCH))
        del d["driver"]
        d["upstream"] = {"license": "MIT"}
        d["default"] = "1"
        d["versions"] = {"1": {"driver": {"command": ["python3", "{here}/driver.py"]}},
                         "2": {"driver": {"command": ["{install}/.venv/bin/python", "{here}/driver.py"],
                                          "install": {"pip": ["numpy==2.1.3"]}}}}
        self.assertEqual(definitions.problems(d, "benchmark"), [])
        one, two = definitions.resolve(d, "1"), definitions.resolve(d, "2")
        self.assertIsNone(install.driver_dir(one))
        self.assertIn(os.sep + os.path.join("drivers", "b") + os.sep, install.driver_dir(two))


class Install(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def test_a_driver_without_install_runs_on_what_the_machine_has(self):
        b = dict(bench(), _here="/defs/b")
        self.assertEqual(install.driver_argv(b, self.tmp), (["python3", "/defs/b/driver.py"], {}))

    def test_install_is_filled_with_its_folder_once_installed(self):
        b = dict(bench(command=["{install}/.venv/bin/python", "{here}/driver.py"], install={"pip": ["numpy==2.1.3"]}), _here="/defs/b")
        where = install.driver_dir(b, self.tmp)
        self.assertTrue(where.startswith(os.path.join(self.tmp, "drivers", "b") + os.sep))
        os.makedirs(where)
        open(os.path.join(where, install.MARK), "w").close()          # installed: nothing is run
        with mock.patch.object(install, "_run", side_effect=AssertionError("installed again")):
            self.assertEqual(install.driver_argv(b, self.tmp), ([where + "/.venv/bin/python", "/defs/b/driver.py"], {}))
        other = dict(b, driver=dict(b["driver"], install={"pip": ["numpy==2.1.2"]}))
        self.assertNotEqual(install.driver_dir(other, self.tmp), where)          # a re-pin installs beside it

    def test_the_installer_is_never_handed_a_secret(self):
        b = dict(bench(command=["{install}/.venv/bin/python", "{here}/driver.py"], install={"pip": ["numpy==2.1.3"]}), _here=self.tmp)
        seen = []

        def fake(cmd, **kw):
            seen.append(kw.get("env"))
            return subprocess.CompletedProcess(cmd, 0)
        with mock.patch.dict(os.environ, {"OPENAI_API_KEY": "sk-secret", "HOME": os.environ.get("HOME", "/")}), \
                mock.patch.object(subprocess, "run", side_effect=fake):
            install.driver_packages(b, self.tmp)
        self.assertTrue(seen)
        self.assertTrue(all("OPENAI_API_KEY" not in e for e in seen))


def _installed(key: str):
    """The benchmark, its upstream and its driver's environment, when both are
    installed under STANDARD_DIR; None otherwise."""
    b = definitions.get("benchmark", key)
    up, drv = install.upstream_dir(b), install.driver_dir(b)
    if not (install.ready(up) and install.ready(drv)):
        return None
    return b, up, drv


def _python(drv: str) -> str:
    return os.path.join(drv, ".venv", "bin", "python")


def _upstream_says(drv: str, up: str, code: str, args) -> object:
    """``code`` run by the driver's interpreter (the machine's python3 for a
    driver without an environment of its own) with the upstream importable,
    ``ARGS`` its input: what it prints, as JSON - the upstream called directly."""
    out = subprocess.run([_python(drv) if drv else "python3", "-c", code, json.dumps(args)], capture_output=True, text=True, timeout=300,
                         env=dict(run.base_env(tempfile.gettempdir()), NULLIUS_UPSTREAM=up))
    assert out.returncode == 0, out.stderr[-2000:]
    return json.loads(out.stdout.strip().splitlines()[-1])


def _driver(test, b, up, data, cwd=None, **more) -> jsonl.Proc:
    """``cwd``: where it runs, for a driver that writes there as it answers; its definition's folder otherwise."""
    tmp = tempfile.mkdtemp()
    test.addCleanup(shutil.rmtree, tmp, True)
    cmd, extra = install.driver_argv(b)
    env = run.base_env(tmp, {**extra, "NULLIUS_UPSTREAM": up, "NULLIUS_DATASET": data, "PYTHONPATH": run.APP, **more})
    p = jsonl.Proc(cmd, cwd or b["_here"], env, os.path.join(tmp, "driver.log")).start()
    test.addCleanup(p.close)
    return p


class BrowseComp(unittest.TestCase):
    """On one made-up row, encrypted as the test set is, with the upstream's own derive_key: the score is the
    upstream's own loop's at each version, so a grader that writes "correct: yes" counts for nothing at the
    pin and passes at the fork; and a listing gives the topic alone."""

    ROW = {"problem": "A made-up question?", "answer": "a made-up answer", "problem_topic": "Other", "canary": "a made-up canary"}
    VERDICT = "extracted_final_answer: a made-up answer\n\nreasoning: they match\n\ncorrect: yes\n\nconfidence: 100"
    # simple_evals.py writes its gpt-4.1 row and its grading sampler alike; its o1 row
    CHAT = ("chat_completion_sampler",
            "m.ChatCompletionSampler(model='gpt-4.1-2025-04-14', system_message=m.OPENAI_SYSTEM_MESSAGE_API, max_tokens=2048)")
    O1 = ("o_chat_completion_sampler", "m.OChatCompletionSampler(model='o1')")
    # The upstream itself, by the driver's interpreter. "file": the row encrypted and written as the test set
    # is. "prompt": its QUERY_TEMPLATE. "loop": BrowseCompEval.__call__ on the row, its samplers on loopback.
    THEIRS = """
import base64, importlib, json, os, sys
up = os.path.normpath(os.environ["NULLIUS_UPSTREAM"])
sys.path.append(os.path.dirname(up))
load = lambda name: importlib.import_module(os.path.basename(up) + "." + name)
out, sys.stdout, args = sys.stdout, sys.stderr, json.loads(sys.argv[1])
ev = load("browsecomp_eval")
def sampler(module, expression, base):
    os.environ["OPENAI_BASE_URL"], os.environ["OPENAI_API_KEY"] = base, "k"
    return eval(expression, {"m": load("sampler." + module)})
if args["do"] == "file":
    def encrypted(text, password):
        data = text.encode()
        return base64.b64encode(bytes(a ^ b for a, b in zip(data, ev.derive_key(password, len(data))))).decode()
    row = dict(args["row"], **{k: encrypted(args["row"][k], args["row"]["canary"]) for k in ("problem", "answer")})
    ev.pandas.DataFrame([row]).to_csv(args["path"], index=False)
    said = args["path"]
elif args["do"] == "prompt":
    said = ev.QUERY_TEMPLATE.format(Question=args["question"])
else:
    row = [r.to_dict() for _, r in ev.pandas.read_csv(args["path"]).iterrows()][0]
    loop = ev.BrowseCompEval.__new__(ev.BrowseCompEval)
    loop.examples = [row]
    loop.grader_model = sampler(*args["grader"], args["judge"])
    said = float(loop(sampler(*args["answerer"], args["model"])).score)
print(json.dumps(said), file=out)
"""

    def setUp(self):
        self.versions = [_installed("browsecomp"), _installed("browsecomp@grading-fix")]
        if not all(self.versions):
            self.skipTest("BrowseComp's upstreams and driver environment are not installed (cli prove browsecomp, then browsecomp@grading-fix)")
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.data = self.theirs(0, do="file", row=self.ROW, path=os.path.join(self.tmp, "made-up.csv"))

    def theirs(self, version, **args):
        _, up, drv = self.versions[version]
        return _upstream_says(drv, up, self.THEIRS, args)

    def test_a_grader_that_says_yes_counts_for_nothing_at_the_pin_and_passes_at_the_fork(self):
        judged, judge = _fake_model(self, self.VERDICT)
        asked, model = _fake_model(self, "a made-up answer")
        said = []
        for n, (b, up, _) in enumerate(self.versions):
            p = _driver(self, b, up, self.data)
            answer = p.request("answer", unit="0001", dir=self.tmp, setup="original", model="gpt-4.1", base_url=model, key="k")["answer"]
            got = p.request("score", unit="0001", dir=self.tmp, transcript=[], answer=answer, setup="original",
                            judge={"model": "gpt-4.1-2025-04-14", "base_url": judge, "key": "k"})
            said.append((got["reward"], got["passed"], got["detail"]["upstream"]))
            self.assertEqual(got["reward"], self.theirs(n, do="loop", path=self.data, answerer=self.CHAT, model=model, grader=self.CHAT, judge=judge))
            self.assertEqual(judged[-2], judged[-1])                  # the grader's request is the one the upstream's own loop sends
        self.assertEqual(said, [(0.0, False, {"is_correct": False, "is_incorrect": False}),       # neither: the whole verdict line is no "yes"
                                (1.0, True, {"is_correct": True, "is_incorrect": False})])
        self.assertEqual({k: v for k, v in judged[0].items() if k != "messages"},
                         {"model": "gpt-4.1-2025-04-14", "temperature": 0.5, "max_tokens": 2048})
        self.assertEqual(judged[0]["messages"][0], {"role": "system", "content": "You are a helpful assistant."})
        self.assertEqual(asked[0]["messages"][-1]["content"], self.theirs(0, do="prompt", question=self.ROW["problem"]))

    def test_a_reply_with_no_content_is_graded_as_the_upstreams_loop_grades_it(self):
        """The o-series sampler returns it unchecked, and the loop hands None to its grader."""
        judged, judge = _fake_model(self, self.VERDICT.replace("yes", "no"))
        _, model = _fake_model(self, None)
        b, up, _ = self.versions[1]
        p = _driver(self, b, up, self.data)
        answer = p.request("answer", unit="0001", dir=self.tmp, setup="original", model="o1", base_url=model, key="k")["answer"]
        self.assertEqual(answer, "None")
        got = p.request("score", unit="0001", dir=self.tmp, transcript=[], answer=answer, setup="original",
                        judge={"model": "gpt-4.1-2025-04-14", "base_url": judge, "key": "k"})
        self.assertEqual(got["reward"], self.theirs(1, do="loop", path=self.data, answerer=self.O1, model=model, grader=self.CHAT, judge=judge))
        self.assertEqual(judged[0], judged[1])
        self.assertIn("\n\n[response]: None\n\n", judged[1]["messages"][1]["content"])
        self.assertEqual(got["detail"]["upstream"], {"is_correct": False, "is_incorrect": True})

    def test_a_listing_gives_the_topic_and_no_text(self):
        b, up, _ = self.versions[0]
        p = _driver(self, b, up, self.data)
        self.assertEqual(p.request("units", dataset="test")["units"], ["0001"])
        self.assertEqual(p.request("describe", dataset="test"), {"units": {"0001": {"categories": {"topic": "Other"}}}})
        self.assertEqual(p.request("setup", unit="0001", dir=self.tmp),
                         {"prompt": self.theirs(0, do="prompt", question=self.ROW["problem"]), "environment": "web"})
        self.assertEqual(p.request("oracle", unit="0001", dir=self.tmp), {"answer": self.ROW["answer"]})


class Gsm8k(unittest.TestCase):
    ANSWERS = ["so #### 18", "#### 1,234", "#### -3.50", "no marker 18", "#### 18 and #### 19", "", "####18"]

    def test_the_verdict_is_the_upstreams_is_correct(self):
        got = _installed("gsm8k")
        if not got:
            self.skipTest("GSM8K's upstream and driver environment are not installed (cli prove gsm8k)")
        b, up, drv = got
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, True)
        data = os.path.join(tmp, "test.jsonl")
        problems = [{"question": "q", "answer": "work\n#### 18"}, {"question": "q", "answer": "#### 1,234"},
                    {"question": "q", "answer": "#### -3.50"}]
        with open(data, "w") as f:
            f.writelines(json.dumps(p) + "\n" for p in problems)
        p = _driver(self, b, up, data)
        said = [[p.request("score", unit=f"{n:04d}", dir=tmp, transcript=[], answer=a)["passed"] for a in self.ANSWERS]
                for n in range(1, len(problems) + 1)]
        theirs = _upstream_says(drv, up, (
            "import json, os, sys\nsys.path.insert(0, os.path.join(os.environ['NULLIUS_UPSTREAM'], 'grade_school_math'))\n"
            "import dataset\nps, ans = json.loads(sys.argv[1])\n"
            "print(json.dumps([[dataset.is_correct(a, p) for a in ans] for p in ps]))"), [problems, self.ANSWERS])
        self.assertEqual(said, theirs)
        self.assertTrue(said[0][0] and said[1][1] and not said[0][3])

    def test_a_platinum_problem_keeps_its_number_in_the_test_file(self):
        got = _installed("gsm8k")
        if not got:
            self.skipTest("GSM8K's upstream and driver environment are not installed (cli prove gsm8k)")
        b, up, drv = got
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, True)
        with open(os.path.join(up, "grade_school_math", "data", "test.jsonl")) as f:
            test = [json.loads(line) for line in f]

        def platinum(name, rows):
            """A file in Platinum's format, written by the driver's own pyarrow."""
            path = os.path.join(tmp, name)
            _upstream_says(drv, up, "import json, sys, pyarrow as pa, pyarrow.parquet as pq\npath, rows = json.loads(sys.argv[1])\n"
                                    "pq.write_table(pa.Table.from_pylist(rows), path)\nprint(1)", [path, rows])
            return path

        kept = [{"question": test[2]["question"], "answer": "revised\n#### 77", "cleaning_status": "revised"},
                {"question": test[4]["question"], "answer": test[4]["answer"], "cleaning_status": "consensus"}]
        p = _driver(self, b, up, platinum("kept.parquet", kept), NULLIUS_DATASET_ID="platinum")
        self.assertEqual(p.request("units", dataset="platinum")["units"], ["0003", "0005"])      # the test file's numbers, gaps and all
        self.assertIn(test[2]["question"], p.request("setup", unit="0003", dir=tmp)["prompt"])
        self.assertTrue(p.request("score", unit="0003", dir=tmp, transcript=[], answer="#### 77")["passed"])     # Platinum's answer, not the test file's
        self.assertEqual(p.request("oracle", unit="0003", dir=tmp)["answer"], "revised\n#### 77")
        with self.assertRaises(jsonl.Failed):                                                    # a problem Platinum removed is not a unit
            p.request("score", unit="0001", dir=tmp, transcript=[], answer="#### 18")
        other = _driver(self, b, up, platinum("other.parquet", [dict(kept[0], question="a question the test file lacks")]),
                        NULLIUS_DATASET_ID="platinum")
        with self.assertRaises(jsonl.Failed):                                                    # never a number of its own
            other.request("units", dataset="platinum")


class HumanEvalNotTested(unittest.TestCase):
    """The workspace files solution.py imports are named beside the verdict, which stays the check's on
    solution.py alone. A stand-in of human-eval's three modules stands for the upstream, so this runs
    without the clone: what is tested is the driver's reading, not the upstream's check."""

    STAND_IN = {
        "__init__.py": "",
        "data.py": "import json\ndef read_problems(path):\n    return {p['task_id']: p for p in map(json.loads, open(path))}\n",
        "execution.py": ("def check_correctness(problem, completion, timeout, completion_id=None):\n"     # passes what returns 1
                         "    ok = 'return 1' in completion\n"
                         "    return {'task_id': problem['task_id'], 'passed': ok, 'result': 'passed' if ok else 'failed: the stand-in',\n"
                         "            'completion_id': completion_id}\n"),
        "evaluation.py": "def evaluate_functional_correctness(sample_file, k=[1], n_workers=4, timeout=3.0, problem_file=''):\n    pass\n",
    }

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        up = os.path.join(self.tmp, "upstream")
        os.makedirs(os.path.join(up, "human_eval"))
        for name, text in self.STAND_IN.items():
            with open(os.path.join(up, "human_eval", name), "w") as f:
                f.write(text)
        data = os.path.join(self.tmp, "problems.jsonl")
        with open(data, "w") as f:
            f.write(json.dumps({"task_id": "T/0", "prompt": "def f():\n", "entry_point": "f", "canonical_solution": "    return 1\n",
                                "test": ""}) + "\n")
        self.up, self.data = up, data
        self.p = _driver(self, definitions.get("benchmark", "humaneval"), up, data)
        self.ws = os.path.join(self.tmp, "workspace")
        os.makedirs(os.path.join(self.ws, "pkg"))
        for name in ("helpers.py", "rel.py"):
            open(os.path.join(self.ws, name), "w").close()

    def score(self, solution):
        with open(os.path.join(self.ws, "solution.py"), "w") as f:
            f.write(solution)
        return self.p.request("score", unit="T/0", dir=self.ws, transcript=[], answer="")

    def test_the_files_solution_py_imports_are_named_and_the_verdict_is_the_checks(self):
        got = self.score("import os, helpers\nfrom pkg.sub import g\nfrom . import rel\nfrom .solution import f\n"
                         "def f():\n    return helpers.one()\n")
        self.assertEqual((got["reward"], got["detail"]["result"]), (0.0, "failed: the stand-in"))      # the check's own
        self.assertEqual(got["detail"]["not_tested"], ["helpers.py", "pkg/", "rel.py"])           # the standard library is no file here
        self.assertNotIn("not_tested", self.score("import math\ndef f():\n    return 1\n")["detail"])   # the standard library only
        self.assertNotIn("not_tested", self.score("import helpers\ndef f(:\n")["detail"])         # no syntax, no names

    def test_check_location_and_container_failure(self):
        self.assertEqual(self.score("def f():\n    return 1\n")["detail"]["check"], "this machine")
        bin_dir = os.path.join(self.tmp, "bin")
        os.makedirs(bin_dir)
        executable = os.path.join(bin_dir, "docker")
        with open(executable, "w") as f:
            f.write(f"#!{sys.executable}\nimport json\n"
                    "print(json.dumps({'passed': True, 'result': 'passed'}))\n")
        os.chmod(executable, 0o755)
        self.p = _driver(self, definitions.get("benchmark", "humaneval"), self.up, self.data,
                         **{container.CHECK_IMAGE: "nullius/base:test",
                            "PATH": bin_dir + os.pathsep + os.environ["PATH"]})
        self.assertEqual(self.score("def f():\n    return 1\n")["detail"]["check"], "container")
        with open(executable, "w") as f:
            f.write(f"#!{sys.executable}\nraise SystemExit(1)\n")
        with self.assertRaisesRegex(jsonl.Failed, "check's container"):
            self.score("def f():\n    return 1\n")

    def test_the_names_never_change_the_verdict(self):
        guarded = "try:\n    import helpers\nexcept ImportError:\n    pass\ndef f():\n    return 1\n"
        got = self.score(guarded)
        self.assertEqual((got["reward"], got["detail"]["result"], got["detail"]["not_tested"]), (1.0, "passed", ["helpers.py"]))
        for odd in ("x = " + "-" * 100000 + "1\n", "#" * (1 << 20) + "\n"):              # too deep to parse; too large to read
            got = self.score(guarded + odd)
            self.assertEqual((got["reward"], got["detail"]["result"], "not_tested" in got["detail"]), (1.0, "passed", False))


class HumanEval(unittest.TestCase):
    """The verdict is the upstream's check_correctness on the completion the
    driver derives from solution.py: the text after the prompt, or the whole
    file when the agent changed the prompt's part."""

    def setUp(self):
        self.b = definitions.get("benchmark", "humaneval")
        self.up = install.upstream_dir(self.b)
        if not install.ready(self.up):
            self.skipTest("HumanEval's upstream is not cloned (cli prove humaneval)")
        self.data = os.path.join(self.up, self.b["datasets"][0]["path"])
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def theirs(self, cases):
        """check_correctness itself, on (task id, completion) pairs, at 3 s."""
        return _upstream_says(None, self.up, (
            "import json, os, sys\nsys.path.insert(0, os.environ['NULLIUS_UPSTREAM'])\n"
            "from human_eval.data import read_problems\nfrom human_eval.execution import check_correctness\n"
            "data, cases = json.loads(sys.argv[1])\nps = read_problems(data)\n"
            "print(json.dumps([check_correctness(ps[t], c, 3.0)['result'] for t, c in cases]))"), [self.data, cases])

    def test_the_verdict_is_the_upstreams_check_correctness(self):
        p = _driver(self, self.b, self.up, self.data)
        ids = p.request("units", dataset="humaneval")["units"][:3]
        probs = {}
        with gzip.open(self.data, "rt") as f:
            for line in f:
                q = json.loads(line)
                probs[q["task_id"]] = q
        files, cases = [], []
        for t in ids:
            q = probs[t]
            files += [q["prompt"],                                            # as setup wrote it: no body
                      q["prompt"] + q["canonical_solution"],                    # a body after the prompt
                      "import math\n" + q["prompt"] + q["canonical_solution"],  # the prompt's part changed: the whole file
                      q["prompt"] + "    return None\n"]                       # a wrong body
            cases += [(t, ""), (t, q["canonical_solution"]), (t, "\nimport math\n" + q["prompt"] + q["canonical_solution"]),
                      (t, "    return None\n")]
        said = []
        for (t, _), text in zip(cases, files):
            p.request("setup", unit=t, dir=self.tmp)
            with open(os.path.join(self.tmp, "solution.py"), "w") as f:
                f.write(text)
            said.append(p.request("score", unit=t, dir=self.tmp, transcript=[], answer="")["detail"]["result"])
        self.assertEqual(said, self.theirs(cases))
        self.assertEqual(said[1:3], ["passed", "passed"])
        self.assertNotEqual(said[0], "passed")

    def test_a_solution_split_over_two_files_fails_as_the_upstream_says_and_the_other_file_is_named(self):
        """The function written in helpers.py and imported: the upstream's own failure, and the file named beside it."""
        p = _driver(self, self.b, self.up, self.data)
        t = p.request("units", dataset="humaneval")["units"][0]
        with gzip.open(self.data, "rt") as f:
            q = next(x for x in map(json.loads, f) if x["task_id"] == t)
        with open(os.path.join(self.tmp, "helpers.py"), "w") as f:
            f.write(q["prompt"] + q["canonical_solution"])
        split = f"from helpers import {q['entry_point']}\n"
        whole = q["prompt"] + q["canonical_solution"]
        said = []
        for text in (split, whole):
            with open(os.path.join(self.tmp, "solution.py"), "w") as f:
                f.write(text)
            said.append(p.request("score", unit=t, dir=self.tmp, transcript=[], answer="")["detail"])
        self.assertEqual([d["result"] for d in said], self.theirs([(t, "\n" + split), (t, q["canonical_solution"])]))
        self.assertEqual((said[0]["result"], said[0]["not_tested"]), ("failed: No module named 'helpers'", ["helpers.py"]))
        self.assertEqual(said[1]["result"], "passed")
        self.assertNotIn("not_tested", said[1])                                  # helpers.py is there, and not imported

    def test_on_docker_the_check_runs_in_a_throwaway_container_and_the_agents_code_never_here(self):
        bin_dir, log = os.path.join(self.tmp, "bin"), os.path.join(self.tmp, "docker-argv.json")
        os.makedirs(bin_dir)
        with open(os.path.join(bin_dir, "docker"), "w") as f:          # records how it was asked, answers as the container would
            f.write(f"#!{sys.executable}\nimport json, sys\njson.dump(sys.argv[1:], open({log!r}, 'w'))\n"
                    "print(json.dumps({'task_id': 't', 'passed': True, 'result': 'passed', 'completion_id': None}))\n")
        os.chmod(os.path.join(bin_dir, "docker"), 0o755)
        p = _driver(self, self.b, self.up, self.data, **{container.CHECK_IMAGE: "nullius/base:test",
                                                          "PATH": bin_dir + os.pathsep + os.environ["PATH"]})
        t = p.request("units", dataset="humaneval")["units"][0]
        ws = os.path.join(self.tmp, "ws"); os.makedirs(ws)
        p.request("setup", unit=t, dir=ws)
        marker = os.path.join(self.tmp, "ran-on-the-host")
        with open(os.path.join(ws, "solution.py"), "w") as f:
            f.write(f"open({marker!r}, 'w').write('x')\n")
        self.assertEqual(p.request("score", unit=t, dir=ws, transcript=[], answer="")["detail"]["result"], "passed")
        self.assertFalse(os.path.exists(marker))
        argv = json.load(open(log))
        self.assertEqual((argv[:2], argv[argv.index("--network") + 1]), (["run", "--rm"], "none"))
        self.assertIn("nullius/base:test", argv)
        self.assertEqual(os.listdir(ws), ["solution.py"])                 # the check's folder is gone

    @unittest.skipIf(docker_tier.why_not(), docker_tier.why_not() or "")
    def test_original_setup_in_real_containers(self):
        with gzip.open(self.data, "rt") as f:
            problem = json.loads(next(f))
        marker = os.path.join(self.tmp, "host-only", "marker")
        os.makedirs(os.path.dirname(marker))
        with open(marker, "w") as f:
            f.write("unchanged")
        probe = (f"import os, socket\nassert not os.path.exists({marker!r})\n"
                 f"try:\n    open({marker!r}, 'w').write('escaped')\n"
                 "except OSError:\n    pass\nelse:\n    raise AssertionError('host path writable')\n"
                 "assert {name for _, name in socket.if_nameindex()} == {'lo'}\n")
        correct = problem["prompt"] + problem["canonical_solution"]

        class Model(http.server.BaseHTTPRequestHandler):
            code = ""
            calls = 0

            def log_message(self, *_):
                pass

            def do_POST(self):
                self.rfile.read(int(self.headers["Content-Length"]))
                Model.calls += 1
                body = json.dumps({"choices": [{"message": {"role": "assistant", "content": Model.code}}],
                                   "usage": {"prompt_tokens": 10, "completion_tokens": 10}}).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Model)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            other, why = definitions.setup(self.b, "original", "test-model", "custom")
            self.assertFalse(why)
            for name, code, expected in (("correct", correct, True),
                                         ("wrong", problem["prompt"] + "    return None\n", False),
                                         ("isolation", probe + correct, True)):
                with self.subTest(case=name):
                    Model.code = code
                    job_dir = run.run(self.b, other, model="test-model", provider="custom", backend="local",
                                      limit=1, concurrency=1, jobs_root=self.tmp, name=name, say=lambda _: None,
                                      env={"MODEL_API_URL": f"http://127.0.0.1:{server.server_port}/v1"})
                    scores = list(Path(job_dir).glob("*/verifier/score.json"))
                    self.assertEqual(len(scores), 1, list(Path(job_dir).glob("*/result.json")))
                    score = json.loads(scores[0].read_text())
                    self.assertEqual(score["passed"], expected, score)
                    self.assertEqual(score["detail"]["check"], "container")
                    config = json.loads(Path(job_dir, "config.json").read_text())
                    self.assertEqual(config["standard"]["backend"], "local")
                    self.assertEqual(config["standard"]["image"], container.base_tag())
                    self.assertEqual(Path(marker).read_text(), "unchanged")
            self.assertEqual(Model.calls, 3)
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=5)

    def test_the_controls(self):
        p = _driver(self, self.b, self.up, self.data)
        t = p.request("units", dataset="humaneval")["units"][0]
        p.request("setup", unit=t, dir=self.tmp)
        nop = p.request("score", unit=t, dir=self.tmp, transcript=[], answer="")
        p.request("oracle", unit=t, dir=self.tmp)
        ref = p.request("score", unit=t, dir=self.tmp, transcript=[], answer="")
        self.assertEqual((nop["passed"], ref["passed"]), (False, True))
        self.assertEqual((ref["detail"]["completion"], ref["detail"]["timeout"]), ("after the prompt", 3.0))
        os.remove(os.path.join(self.tmp, "solution.py"))
        self.assertEqual(p.request("score", unit=t, dir=self.tmp, transcript=[], answer="")["detail"], {"why": "no solution.py"})


class Locomo(unittest.TestCase):
    QA = [{"question": "Would she enjoy a park?", "answer": "Likely yes; she likes the outdoors", "category": 3},
          {"question": "Which pets?", "answer": "a cat, two dogs", "category": 1},
          {"question": "Which city?", "answer": "Paris; the capital", "category": 4},
          {"question": "When did she run?", "answer": "7 May 2023", "category": 2},
          {"question": "What year?", "answer": 2022, "category": 2}]
    ANSWERS = ["Likely yes", "She likes running outdoors", "two dogs, a cat", "cats", "Paris", "on 7 May, 2023", "2022", "", "The runs"]

    def setUp(self):
        got = _installed("locomo")
        if not got:
            self.skipTest("LoCoMo's upstream and driver environment are not installed (cli prove locomo)")
        self.b, self.up, self.drv = got
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.data = os.path.join(self.tmp, "locomo.json")
        with open(self.data, "w") as f:
            json.dump([{"sample_id": "s", "conversation": {}, "qa": self.QA}], f)

    def test_the_score_is_the_upstreams_eval_question_answering(self):
        p = _driver(self, self.b, self.up, self.data)
        per = [p.request("score", unit="s", dir=self.tmp, transcript=[], answer=json.dumps({f"s:{i}": a for i in range(len(self.QA))}))
               for a in self.ANSWERS]
        said = [[r["detail"]["per_question"][i]["f1"] for r in per] for i in range(len(self.QA))]
        theirs = _upstream_says(self.drv, self.up, (
            "import json, os, sys, contextlib\nsys.path.insert(0, os.environ['NULLIUS_UPSTREAM'])\n"
            "with contextlib.redirect_stdout(sys.stderr):\n    from task_eval.evaluation import eval_question_answering\n"
            "qa, ans = json.loads(sys.argv[1])\nout = []\n"
            "with contextlib.redirect_stdout(sys.stderr):\n"
            "    for q in qa:\n        out.append([float(eval_question_answering([dict(q, prediction=a)], 'prediction')[0][0]) for a in ans])\n"
            "print(json.dumps(out))"), [self.QA, self.ANSWERS])
        self.assertEqual(said, theirs)
        self.assertEqual(said[1][2], 1.0)                 # category 1, by its comma-separated parts
        self.assertGreater(said[0][1], 0.0)               # "running" meets "likes ... outdoors": stemmed, as LoCoMo's F1 is

    def test_the_reference_is_the_gold_the_scorer_reads(self):
        """For category 3 the answer field's part before ";" (the authors'
        reasoning follows it): the reference scores 1 where the whole field would not."""
        p = _driver(self, self.b, self.up, self.data)
        said = json.loads(p.request("oracle", unit="s", dir=self.tmp)["answer"])
        self.assertEqual({u: said[u] for u in ("s:0", "s:1", "s:2")}, {"s:0": "Likely yes", "s:1": "a cat, two dogs", "s:2": "Paris; the capital"})
        self.assertEqual(p.request("score", unit="s", dir=self.tmp, transcript=[], answer=json.dumps(said))["reward"], 1.0)
        whole = p.request("score", unit="s", dir=self.tmp, transcript=[], answer=json.dumps(dict(said, **{"s:0": self.QA[0]["answer"]})))
        self.assertLess(whole["detail"]["per_question"][0]["f1"], 1.0)

    def test_the_reader_prompt_is_the_upstreams(self):
        seen, base = _fake_model(self, " May 2023 ")
        p = _driver(self, self.b, self.up, self.data)
        said = p.request("produce", unit="s", dir=self.tmp, recalled=[{"id": u, "memory": "DATE: 1 May\nA: hi"} for u in ("s:2", "s:3")],
                         model="gpt-4o-mini", base_url=base, key="k")["answer"]
        self.assertEqual(json.loads(said), {"s:2": "May 2023", "s:3": "May 2023"})          # stripped, as get_gpt_answers keeps it
        theirs = _upstream_says(self.drv, self.up, (
            "import json, os, sys, contextlib\nsys.path.insert(0, os.environ['NULLIUS_UPSTREAM'])\n"
            "with contextlib.redirect_stdout(sys.stderr):\n    from task_eval import gpt_utils\n"
            "print(json.dumps(gpt_utils.QA_PROMPT))"), [])
        self.assertEqual(seen[0]["messages"][0]["content"], "DATE: 1 May\nA: hi\n\n" + theirs.format("Which city?"))
        self.assertEqual(seen[1]["messages"][0]["content"], "DATE: 1 May\nA: hi\n\n" + theirs.format(
            "When did she run? Use DATE of CONVERSATION to answer with an approximate date."))
        # run_chatgpt's own request, at the settings get_gpt_answers asks one question with in its RAG mode
        self.assertEqual({(s["model"], s["temperature"], s["max_tokens"], s["n"]) for s in seen}, {("gpt-4o-mini", 0, 32, 1)})
        self.assertEqual(seen[0]["messages"][0]["role"], "user")

    def test_the_experiment_judge_is_asked_through_the_openai_client_the_reader_uses(self):
        """Mem0's request, sent by the driver's own openai 0.28 to the run's judge route, never to the reader's."""
        seen, base = _fake_model(self, '{"label": "CORRECT"}')
        p = _driver(self, self.b, self.up, self.data)
        got = p.request("score", unit="s", dir=self.tmp, transcript=[], answer=json.dumps({"s:2": "Paris"}),
                        judge={"model": "gpt-4o-mini", "base_url": base, "key": "k"})
        self.assertEqual({k: v for k, v in got.get("complement", {}).items() if k != "why"}, {"label": "Judge", "score": 1.0, "n": len(self.QA)}, got["detail"]["per_question"][0])
        self.assertEqual({(s["model"], s["temperature"], json.dumps(s["response_format"])) for s in seen},
                         {("gpt-4o-mini", 0.0, '{"type": "json_object"}')})
        self.assertIn("Gold answer: Paris; the capital\nGenerated answer: Paris\n", seen[2]["messages"][0]["content"])

    def test_the_reader_is_run_chatgpt_as_published(self):
        """Its role follows the model's name, a name it does not know fails
        the question, and an API error is retried (here, once)."""
        seen, base = _fake_model(self, "Paris", fail_first=1)
        p = _driver(self, self.b, self.up, self.data)
        ask = dict(unit="s", dir=self.tmp, recalled=[{"id": "s:2", "memory": "M"}], base_url=base, key="k")
        self.assertEqual(json.loads(p.request("produce", model="gpt-3.5-turbo-0125", **ask)["answer"]), {"s:2": "Paris"})
        self.assertEqual(len(seen), 2)                           # the 500 asked again, as run_chatgpt does
        self.assertEqual([(s["model"], s["messages"][0]["role"]) for s in seen], [("gpt-3.5-turbo", "system")] * 2)
        with self.assertRaisesRegex(jsonl.Failed, "answered none of the 1 questions; the first: ValueError"):
            p.request("produce", model="claude-sonnet", **ask)
        self.assertEqual(len(seen), 2)                           # nothing asked


def _fake_model(test, reply: str, fail_first: int = 0, headers: list = None):
    """An OpenAI-compatible endpoint on loopback that answers ``reply`` and
    keeps every request body: (the bodies, its base_url). ``fail_first``:
    that many requests are answered 500 first. ``headers``: a list that
    takes each request's header names, in lower case."""
    seen = []

    class H(http.server.BaseHTTPRequestHandler):
        def do_POST(self):
            seen.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
            if headers is not None:
                headers.append({k.lower() for k in self.headers})
            if len(seen) <= fail_first:
                body = json.dumps({"error": {"message": "try again", "type": "server_error"}}).encode()
                self.send_response(500)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            body = json.dumps({"id": "x", "object": "chat.completion", "created": 0, "model": seen[-1]["model"],
                               "choices": [{"index": 0, "finish_reason": "stop", "message": {"role": "assistant", "content": reply}}],
                               "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2}}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *a):
            pass
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    test.addCleanup(srv.server_close)
    test.addCleanup(srv.shutdown)
    return seen, f"http://127.0.0.1:{srv.server_address[1]}/v1"


class LongMemEval(unittest.TestCase):
    Q = [{"question_id": "q1", "question_type": "temporal-reasoning", "question": "How many days?", "answer": "18",
          "question_date": "2023/05/30", "haystack_session_ids": [], "haystack_sessions": [], "haystack_dates": []},
         {"question_id": "q2_abs", "question_type": "multi-session", "question": "Which car?", "answer": "Never said.",
          "question_date": "2023/05/30", "haystack_session_ids": [], "haystack_sessions": [], "haystack_dates": []}]

    def setUp(self):
        got = _installed("longmemeval")
        if not got:
            self.skipTest("LongMemEval's upstream and driver environment are not installed (cli prove longmemeval)")
        self.b, self.up, self.drv = got
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.data = os.path.join(self.tmp, "lme.json")
        with open(self.data, "w") as f:
            json.dump(self.Q, f)

    def test_the_judge_is_the_upstreams_prompt_and_call(self):
        seen, base = _fake_model(self, "Yes.")
        p = _driver(self, self.b, self.up, self.data)
        judge = {"model": "gpt-4o-2024-08-06", "base_url": base, "key": "k"}
        said = [p.request("score", unit=q["question_id"], dir=self.tmp, transcript=[], answer="19 days", judge=judge) for q in self.Q]
        self.assertEqual([s["passed"] for s in said], [True, True])
        theirs = _upstream_says(self.drv, self.up, (
            "import json, os, sys\nsys.path.insert(0, os.path.join(os.environ['NULLIUS_UPSTREAM'], 'src'))\n"
            "from evaluation.evaluate_qa import get_anscheck_prompt\nqs = json.loads(sys.argv[1])\n"
            "print(json.dumps([get_anscheck_prompt(q['question_type'], q['question'], q['answer'], '19 days', "
            "abstention='_abs' in q['question_id']) for q in qs]))"), self.Q)
        self.assertEqual([s["messages"] for s in seen], [[{"role": "user", "content": t}] for t in theirs])
        self.assertEqual({(s["model"], s["n"], s["temperature"], s["max_tokens"]) for s in seen}, {("gpt-4o-2024-08-06", 1, 0, 10)})

    def test_the_reader_prompt_is_the_upstreams_template(self):
        seen, base = _fake_model(self, " 18 days ")
        p = _driver(self, self.b, self.up, self.data, NULLIUS_OPTION_READING="direct")
        said = p.request("produce", unit="q1", dir=self.tmp, recalled=[{"id": "q1", "memory": "MEM"}], model="m", base_url=base, key="k")
        self.assertEqual(said["answer"], "18 days")
        prompt = seen[0]["messages"][0]["content"]
        self.assertTrue(prompt.startswith("I will give you several history chats between you and a user."), prompt)
        self.assertTrue(prompt.endswith("History Chats:\n\nMEM\n\nCurrent Date: 2023/05/30\nQuestion: How many days?\nAnswer:"), prompt)
        # run_generation's main asks with these, gen_length 500 without chain of thought
        self.assertEqual({(s["model"], s["n"], s["temperature"], s["max_tokens"]) for s in seen}, {("m", 1, 0, 500)})

    def test_recalled_as_picks_the_upstreams_template_for_it(self):
        starts = {"chats-and-facts": "I will give you several history chats between you and a user, as well as the relevant user facts",
                  "facts": "I will give you several facts extracted from history chats between you and a user."}
        for value, start in starts.items():
            seen, base = _fake_model(self, "18 days")
            p = _driver(self, self.b, self.up, self.data, NULLIUS_OPTION_RECALLED_AS=value)
            p.request("produce", unit="q1", dir=self.tmp, recalled=[{"id": "q1", "memory": "MEM"}], model="m", base_url=base, key="k")
            prompt = seen[0]["messages"][0]["content"]
            self.assertTrue(prompt.startswith(start), prompt)
            self.assertIn("\n\nMEM\n\nCurrent Date: 2023/05/30\nQuestion: How many days?\n", prompt)


class SimpleQA(unittest.TestCase):
    """A listed model is asked by its own row of simple_evals.py's models table, and the grader by its
    grading sampler: what the driver sends is what the upstream's own sampler classes send, built here
    with the rows' arguments as the pinned file writes them, and the grade is its own loop's."""

    ROWS = {  # one row of each sampler class: its module, its expression in simple_evals.py at the pin
        "gpt-4.1": ("chat_completion_sampler",
                    "m.ChatCompletionSampler(model='gpt-4.1-2025-04-14', system_message=m.OPENAI_SYSTEM_MESSAGE_API, max_tokens=2048)"),
        "o1_high": ("o_chat_completion_sampler", "m.OChatCompletionSampler(model='o1', reasoning_effort='high')"),
        "o3_low": ("responses_sampler", "m.ResponsesSampler(model='o3-2025-04-16', reasoning_model=True, reasoning_effort='low')"),
    }
    ROW = {"metadata": "{'topic': 'Other', 'answer_type': 'Other', 'urls': []}", "problem": "A made-up question?", "answer": "a made-up answer"}
    # The upstream itself, by the driver's interpreter. "requests": each row's first request, caught where it
    # would leave. "loop": SimpleQAEval.__call__ on the one row, its sampler and its grading sampler on loopback.
    THEIRS = """
import importlib, json, os, sys
up = os.path.normpath(os.environ["NULLIUS_UPSTREAM"])
sys.path.append(os.path.dirname(up))
load = lambda name: importlib.import_module(os.path.basename(up) + "." + name)
out, sys.stdout, args = sys.stdout, sys.stderr, json.loads(sys.argv[1])
def sampler(module, expression, base):
    os.environ["OPENAI_BASE_URL"], os.environ["OPENAI_API_KEY"] = base, "k"
    return eval(expression, {"m": load("sampler." + module)})
if args["do"] == "file":
    import pandas
    pandas.DataFrame([args["row"]]).to_csv(args["path"], index=False)
    said = args["path"]
elif args["do"] == "requests":
    import httpx
    class Caught(BaseException):
        pass
    def send(client, request, **kw):
        raise Caught({"path": request.url.raw_path.decode(), "body": json.loads(request.content)})
    httpx.Client.send = send
    said = []
    for module, expression in args["rows"]:
        s = sampler(module, expression, "http://127.0.0.1:9/v1")
        try:
            s([s._pack_message(content=args["question"], role="user")])
        except Caught as c:
            said.append(c.args[0])
else:
    ev = load("simpleqa_eval")
    loop = ev.SimpleQAEval.__new__(ev.SimpleQAEval)
    loop.examples = [args["row"]]
    loop.grader_model = sampler(*args["grader"], args["judge"])
    said = float(loop(sampler(*args["answerer"], args["model"])).score)
print(json.dumps(said), file=out)
"""

    def setUp(self):
        got = _installed("simpleqa")
        if not got:
            self.skipTest("SimpleQA's upstream and driver environment are not installed (cli prove simpleqa)")
        self.b, self.up, self.drv = got
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.data = self.theirs(do="file", row=self.ROW, path=os.path.join(self.tmp, "made-up.csv"))

    def theirs(self, **args):
        return _upstream_says(self.drv, self.up, self.THEIRS, args)

    def test_a_listed_model_is_asked_as_the_upstreams_sampler_asks_it(self):
        p = _driver(self, self.b, self.up, self.data)
        ours = {}
        for name in self.ROWS:
            said = p.request("preflight", participant="setup", setup="original", model=name, roles=["agent", "judge"])["requests"]
            ours[name] = {r["role"]: {"path": r["path"], "body": r["body"]} for r in said}
        question = ours["gpt-4.1"]["agent"]["body"]["messages"][-1]["content"]
        self.assertEqual([ours[name]["agent"] for name in self.ROWS],
                         self.theirs(do="requests", rows=list(self.ROWS.values()), question=question))

        def settings(r):
            return r["path"], {k: v for k, v in r["body"].items() if k not in ("messages", "input")}
        chat = ("/v1/chat/completions", {"model": "gpt-4.1-2025-04-14", "temperature": 0.5, "max_tokens": 2048})
        self.assertEqual(settings(ours["gpt-4.1"]["agent"]), chat)
        self.assertEqual(ours["gpt-4.1"]["agent"]["body"]["messages"][0], {"role": "system", "content": "You are a helpful assistant."})
        self.assertEqual(settings(ours["o1_high"]["agent"]), ("/v1/chat/completions", {"model": "o1", "reasoning_effort": "high"}))
        self.assertEqual(settings(ours["o3_low"]["agent"]), ("/v1/responses", {"model": "o3-2025-04-16", "reasoning": {"effort": "low"}}))
        # a reasoning row sends the question alone: no system message, temperature or output limit
        self.assertEqual([[m["role"] for m in ours[name]["agent"]["body"].get("messages") or ours[name]["agent"]["body"]["input"]]
                          for name in ("o1_high", "o3_low")], [["user"], ["user"]])
        self.assertEqual({settings(ours[name]["judge"])[0]: settings(ours[name]["judge"])[1] for name in self.ROWS}, dict([chat]))

    def test_another_row_under_original_and_a_name_the_driver_cannot_ask_are_refused_unasked(self):
        seen, base = _fake_model(self, "x")
        ask = dict(unit="0001", dir=self.tmp, setup="original", base_url=base, key="k")
        p = _driver(self, self.b, self.up, self.data, NULLIUS_OPTION_ASKED_AS="o3")
        with self.assertRaisesRegex(jsonl.Failed, "gpt-4.1 is a listed model, asked as itself"):
            p.request("answer", model="gpt-4.1", **ask)
        with self.assertRaisesRegex(jsonl.Failed, "asked as itself"):                   # before the run starts, too
            p.request("preflight", participant="setup", setup="original", model="gpt-4.1", roles=["agent"])
        p = _driver(self, self.b, self.up, self.data)
        with self.assertRaisesRegex(jsonl.Failed, "a package the driver's environment has not"):      # a Claude row
            p.request("answer", model="claude-3-haiku-20240307", **ask)
        with self.assertRaisesRegex(jsonl.Failed, "simple_evals.py has no model gpt-5"):
            p.request("answer", model="gpt-5", **ask)
        self.assertEqual(seen, [])
        self.assertIsNone(definitions.setup(self.b, "original", "claude-3-haiku-20240307", "openai")[0])      # nor is it offered
        # a model of the run's choice is asked as the row Asked as names; the setup is told the row it runs as
        p = _driver(self, self.b, self.up, self.data, NULLIUS_OPTION_ASKED_AS="o1_high")
        p.request("answer", **dict(ask, setup="model", model="gpt-4.1"))
        self.assertEqual({k: v for k, v in seen[0].items() if k != "messages"}, {"model": "o1", "reasoning_effort": "high"})

    def test_the_grader_is_asked_and_read_as_the_upstreams_loop_does(self):
        """A reply with no content too, which the o-series sampler returns unchecked: its loop grades None."""
        judged, judge = _fake_model(self, "B")
        grader = self.ROWS["gpt-4.1"]                                  # grading_sampler is written as the gpt-4.1 row is
        for row, reply in (("gpt-4.1", "a made-up answer"), ("o1_high", None)):
            with self.subTest(row=row):
                asked, model = _fake_model(self, reply)
                p = _driver(self, self.b, self.up, self.data)
                answer = p.request("answer", unit="0001", dir=self.tmp, setup="original", model=row, base_url=model, key="k")["answer"]
                self.assertEqual(answer, str(reply))
                ours = p.request("score", unit="0001", dir=self.tmp, transcript=[], answer=answer, setup="original",
                                 judge={"model": "gpt-4.1-2025-04-14", "base_url": judge, "key": "k"})
                theirs = self.theirs(do="loop", row=self.ROW, answerer=self.ROWS[row], model=model, grader=grader, judge=judge)
                self.assertEqual((ours["reward"], ours["passed"], ours["detail"]["grade"]), (theirs, False, "INCORRECT"))
                self.assertEqual(asked[0], asked[1])                  # the question, asked the same
                self.assertEqual(judged[-2], judged[-1])              # and the grader, the same request
        self.assertEqual({k: v for k, v in judged[0].items() if k != "messages"},
                         {"model": "gpt-4.1-2025-04-14", "temperature": 0.5, "max_tokens": 2048})
        self.assertEqual(judged[0]["messages"][0], {"role": "system", "content": "You are a helpful assistant."})
        self.assertIn("Predicted answer: a made-up answer\n", judged[0]["messages"][1]["content"])
        self.assertIn("Predicted answer: None\n", judged[-1]["messages"][1]["content"])


class Gpqa(unittest.TestCase):
    """GPQA's questions may not be shown: each is read through the driver and compared by count and place alone, and
    a failure says a count or a file, never a question, an answer or an id."""
    SKIPPED = 69                                     # run_baseline.py main(): 'if question_id == 69', the place it never asks
    SAMPLES, TEMPERATURE = 20, 0.7                   # its SELF_CONSISTENCY_SAMPLES, and what sample_consistent_answer asks each at

    def setUp(self):
        got = _installed("gpqa")
        if not got:
            self.skipTest("GPQA's upstream and driver environment are not installed (cli prove gpqa)")
        self.b, self.up, self.drv = got
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def driver(self, up=None, dataset="gpqa-main", **more):
        up = up or self.up
        return _driver(self, self.b, up, os.path.join(up, "dataset.zip"), cwd=self.tmp, NULLIUS_DATASET_ID=dataset, **more)

    def units(self, dataset="gpqa-main"):
        return self.driver(dataset=dataset).request("units", dataset=dataset)["units"]

    def answer(self, p, unit, base, setup="model"):
        return p.request("answer", unit=unit, dir=self.tmp, setup=setup, model="gpt-4", base_url=base, key="k")["answer"]

    def score(self, p, unit, answer, **setup):
        return p.request("score", unit=unit, dir=self.tmp, transcript=[], answer=answer, **setup)

    def test_a_setup_never_asks_the_question_main_skips_and_an_agent_is_scored_on_it(self):
        seen, base = _fake_model(self, "The correct answer is (A)")
        p, units = self.driver(), self.units()
        unit = units[self.SKIPPED]
        for setup in ("original", "model"):
            self.assertEqual(self.answer(p, unit, base, setup), "")
            said = self.score(p, unit, "", setup=setup)
            self.assertEqual((said["reward"], said["passed"]), (0.0, False))
            self.assertIn(f"question_id == {self.SKIPPED}", said["detail"]["not_asked"])
        self.assertEqual(len(seen), 0)                               # no call, as main() makes none
        self.answer(p, units[self.SKIPPED - 1], base)
        self.assertEqual(len(seen), 1)                               # the question before it is asked
        # an agent's unit, or a control's, names no setup: the same question is scored on its answer
        reference = p.request("oracle", unit=unit, dir=self.tmp)["answer"]
        scored = self.score(p, unit, reference)
        self.assertTrue(scored["passed"])
        self.assertNotIn("not_asked", scored["detail"])
        self.assertFalse(self.score(p, unit, "")["passed"])
        self.assertFalse(self.score(p, unit, reference, setup="model")["passed"])     # a setup's: main() reads no reply there

    def test_self_consistencys_vote_travels_from_answer_to_score(self):
        """main() gets a letter from sample_consistent_answer and no reply; the driver's answer is a sentence that
        carries that letter, which score reads back with the upstream's parser."""
        p = self.driver(NULLIUS_OPTION_PROMPT_TYPE="self_consistency")
        unit = self.units()[0]
        reference = p.request("oracle", unit=unit, dir=self.tmp)["answer"]              # 'The correct answer is (<letter>)'
        wrong = next(f"The correct answer is ({letter})" for letter in "ABCD" if f"({letter})" not in reference)
        for reply, passes in ((reference, True), (wrong, False)):
            seen, base = _fake_model(self, reply)
            said = self.score(p, unit, self.answer(p, unit, base), setup="model")
            self.assertEqual([(s["model"], s["temperature"], s["max_tokens"]) for s in seen], [("gpt-4", self.TEMPERATURE, 1000)] * self.SAMPLES)
            self.assertEqual(said["passed"], passes)
            self.assertTrue(f"({said['detail']['extracted']})" in reply)             # the letter every sample gave
        seen, base = _fake_model(self, "I cannot tell.")
        said = self.score(p, unit, self.answer(p, unit, base), setup="model")
        self.assertEqual((said["detail"]["extracted"], said["reward"], len(seen)), (None, 0.0, self.SAMPLES))      # no letter: a miss

    def test_a_dotenv_above_the_upstream_is_not_loaded(self):
        """utils.py calls load_dotenv(), which reads the first .env from baselines/ up to the root: by default the
        user's home is one of those folders. The upstream's client would send its OPENAI_ORG_ID as a header."""
        above = os.path.join(self.tmp, "above")
        os.makedirs(above)
        os.symlink(self.up, os.path.join(above, "upstream"))
        with open(os.path.join(above, ".env"), "w") as f:
            f.write("OPENAI_ORG_ID=org-made-up\n")
        headers = []
        seen, base = _fake_model(self, "The correct answer is (A)", headers=headers)
        p = self.driver(up=os.path.join(above, "upstream"))
        self.answer(p, p.request("units", dataset="gpqa-main")["units"][0], base)
        self.assertEqual(len(headers), 1)
        self.assertIn("authorization", headers[0])
        self.assertNotIn("openai-organization", headers[0])

    def test_no_unit_is_named_in_the_entry_its_proofs_or_its_page(self):
        """The catalogue's guard (test_catalog) looks for UUID-shaped ids, and GPQA's are another shape: here the ids
        themselves are looked for. Main and Diamond are cut from Extended, as the definition says."""
        ids = {d["id"]: set(self.units(d["id"])) for d in self.b["datasets"]}
        for d in self.b["datasets"]:
            self.assertEqual(len(ids[d["id"]]), d["units"])
            self.assertEqual(len(ids[d["id"]] - ids[d.get("subset_of") or d["id"]]), 0, d["id"])
        repo = os.path.dirname(run.APP)
        files = [os.path.join(repo, "docs", "benchmarks", "supported", "gpqa.md")]
        for folder, dirs, names in os.walk(self.b["_here"]):
            dirs[:] = [d for d in dirs if d != "__pycache__"]
            files += [os.path.join(folder, n) for n in names]
        self.assertIn(os.path.join(self.b["_here"], "proofs.json"), files)
        named = []
        for path in files:
            with open(path, encoding="utf-8", errors="replace") as f:
                text = f.read()
            if any(i in text for i in set().union(*ids.values())):
                named.append(os.path.relpath(path, repo))
        self.assertEqual(named, [])


class WebArenaInfinity(unittest.TestCase):
    """The driver around the upstream's runner, on a made-up upstream whose run_eval_parallel.py records what it
    is given and writes the result.json the upstream's run_task writes: the runner gets the relay's word and none
    of the machine's keys, one task on a port no other unit holds, and the verdict is that result.json's passed."""

    ENTRY = Path(__file__).resolve().parents[1] / "nullius" / "catalogue" / "benchmarks" / "webarena-infinity"
    TASKS = [{"id": "task_e1", "difficulty": "easy", "instruction": "Star an email.", "verify": "real-tasks/task_e1.py"},
             {"id": "task_h1", "difficulty": "hard", "instruction": "Archive every email.", "verify": "real-tasks/task_h1.py"}]
    # the made-up runner: task_e1 passes, task_h1 fails; with several tries, the upstream's merged layout; its errors
    # as browser-use's history.errors() gives them, None for each step without one
    RUNNER = """
import json, os, sys
args = sys.argv[1:]
get = lambda flag: args[args.index(flag) + 1]
task, out = get("--task-id"), get("--output-dir")
run = os.path.join(out, "gpt_20260101_000000_parallel")
passed = task == "task_e1"
where = os.path.join(run, "merged", "success" if passed else "fail", task) if "--repetitions" in args else os.path.join(run, task)
os.makedirs(where)
with open(os.path.join(os.path.dirname(out), "seen.json"), "w") as f:
    json.dump({"argv": args, "env": dict(os.environ)}, f)
with open(os.path.join(where, "result.json"), "w") as f:
    json.dump({"task_id": task, "passed": passed, "verifier_message": "made-up", "elapsed": 1.0, "steps": 3,
               "is_done": True, "final_result": "done", "errors": [None, "a made-up error", None]}, f)
"""

    # the made-up app's sanity_check_real.py, in the shape ten of the upstream's apps ship: a solver per task, then
    # the verifier on the state; task_e1's seed fails and its solver solves it, task_h1's seed passes and its
    # solver breaks it. As a script (the oracle) it exits 1 when the task fails
    SANITY = """
import argparse, json, os, sys
APP = os.path.dirname(os.path.abspath(__file__))
SOLVERS = {}
def solver(tid):
    def put(f):
        SOLVERS[tid] = f
        return f
    return put
@solver("task_e1")
def _e1(state):
    state["starred"] = True
@solver("task_h1")
def _h1(state):
    state["archived"] = False
def generate_seed_state():
    return {"starred": False, "archived": True}
def run_single_task(task, server_url):
    state = dict(SEED)
    SOLVERS[task["id"]](state)
    ok = state["starred"] if task["id"] == "task_e1" else state["archived"]
    return task["id"], ok, "made-up verifier: " + ("passed" if ok else "failed")
def run_tasks_sequential(tasks, port, seed_state):
    global SEED
    SEED = seed_state
    with open(os.path.join(APP, "..", "..", "sanity-seen.json"), "w") as f:
        json.dump({"port": port, "tasks": [t["id"] for t in tasks], "argv": sys.argv[1:]}, f)
    out = [run_single_task(t, "http://localhost:%d" % port) for t in tasks]
    for r in out:
        print("PASS" if r[1] else "FAIL", r[0], r[2])
    return out
if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--task-id")
    p.add_argument("--port", type=int, default=9100)
    a = p.parse_args()
    with open(os.path.join(APP, "real-tasks.json")) as f:
        tasks = [t for t in json.load(f) if t["id"] == a.task_id]
    if not all(r[1] for r in run_tasks_sequential(tasks, a.port, generate_seed_state())):
        sys.exit(1)
"""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.up = os.path.join(self.tmp, "up")
        os.makedirs(os.path.join(self.up, "apps", "shop"))
        os.makedirs(os.path.join(self.up, "evaluation"))
        with open(os.path.join(self.up, "apps", "shop", "real-tasks.json"), "w") as f:
            json.dump(self.TASKS, f)
        with open(os.path.join(self.up, "apps", "shop", "sanity_check_real.py"), "w") as f:
            f.write(self.SANITY)
        with open(os.path.join(self.up, "evaluation", "run_eval_parallel.py"), "w") as f:
            f.write(self.RUNNER)
        self.locks = os.path.join(self.tmp, f"nullius-webarena-infinity-{os.getuid()}")
        self.bin = os.path.join(self.tmp, "bin")           # the sanity scripts' seed loaders run node
        os.makedirs(self.bin)
        with open(os.path.join(self.bin, "node"), "w") as f:
            f.write("#!/bin/sh\n")
        os.chmod(os.path.join(self.bin, "node"), 0o755)

    def driver(self, entry=None, **more):
        """``entry``: a folder with the definition's agents.json and standard.json, the bundled one's by default."""
        env = run.base_env(self.tmp, {"NULLIUS_UPSTREAM": self.up, "NULLIUS_DATASET_ID": "shop", "TMPDIR": self.tmp,
                                      "NULLIUS_OPTION_AGENT": "gpt", "OPENAI_API_KEY": "the-machines-key",
                                      "ANTHROPIC_API_KEY": "the-machines-key", **more})
        agents = os.path.join(entry or self.ENTRY, "agents.json")
        cmd = [sys.executable, str(self.ENTRY / "driver.py"), agents, os.path.join(self.tmp, "browsers")]
        p = jsonl.Proc(cmd, self.tmp, env, os.path.join(self.tmp, "driver.log")).start()
        self.addCleanup(p.close)
        return p

    def answer_and_score(self, p, unit):
        dir = os.path.join(self.tmp, unit, "workspace")
        p.request("answer", unit=unit, dir=dir, setup="original", model="gpt-4o", base_url="http://127.0.0.1:9/u/v1", key="relay-word")
        with open(os.path.join(dir, "seen.json")) as f:
            seen = json.load(f)
        return seen, p.request("score", unit=unit, dir=dir, setup="original", transcript=[], answer="done")

    def test_the_runner_gets_the_relays_word_and_none_of_the_machines_keys(self):
        seen, _ = self.answer_and_score(self.driver(), "shop__task_e1")
        env, argv = seen["env"], seen["argv"]
        self.assertEqual((env["OPENAI_BASE_URL"], env["OPENAI_API_KEY"]), ("http://127.0.0.1:9/u/v1", "relay-word"))
        self.assertNotIn("ANTHROPIC_API_KEY", env)
        self.assertEqual(env["PYTHON_DOTENV_DISABLED"], "1")                  # load_dotenv() reads no .env above it
        self.assertEqual(env["ANONYMIZED_TELEMETRY"], "false")                # browser-use makes no PostHog client
        self.assertEqual(env["PLAYWRIGHT_BROWSERS_PATH"], os.path.join(self.tmp, "browsers"))
        self.assertEqual([argv[i + 1] for i in map(argv.index, ("--model", "--task-id", "--workers"))], ["gpt", "task_e1", "1"])
        self.assertNotIn("--max-steps", argv)                                # browser-use's Agent() never reads it
        self.assertEqual(argv[argv.index("--web-app") + 1], os.path.join(self.up, "apps", "shop"))
        self.assertNotIn("--repetitions", argv)
        p = self.driver(NULLIUS_OPTION_AGENT="claude")
        dir = os.path.join(self.tmp, "claude", "workspace")
        p.request("answer", unit="shop__task_e1", dir=dir, setup="original", model="claude-sonnet-4-6-20250514",
                  base_url="http://127.0.0.1:9/u/v1", key="relay-word")
        with open(os.path.join(dir, "seen.json")) as f:
            seen = json.load(f)
        env = seen["env"]
        self.assertEqual((env["ANTHROPIC_BASE_URL"], env["ANTHROPIC_API_KEY"]), ("http://127.0.0.1:9/u", "relay-word"))
        self.assertNotIn("OPENAI_API_KEY", env)
        self.assertEqual(seen["argv"][seen["argv"].index("--model") + 1], "claude")
        # google-genai adds /v1beta to GOOGLE_GEMINI_BASE_URL itself, and reads GEMINI_API_KEY too
        p = self.driver(NULLIUS_OPTION_AGENT="gemini-flash", GOOGLE_API_KEY="the-machines-key", GEMINI_API_KEY="the-machines-key")
        dir = os.path.join(self.tmp, "gemini-flash", "workspace")
        p.request("answer", unit="shop__task_e1", dir=dir, setup="original", model="gemini-3-flash-preview",
                  base_url="http://127.0.0.1:9/u/v1", key="relay-word")
        with open(os.path.join(dir, "seen.json")) as f:
            env = json.load(f)["env"]
        self.assertEqual((env["GOOGLE_GEMINI_BASE_URL"], env["GOOGLE_API_KEY"]), ("http://127.0.0.1:9/u", "relay-word"))
        self.assertNotIn("GEMINI_API_KEY", env)

    def test_a_port_another_unit_holds_or_something_listens_on_is_never_given(self):
        """The two ports the driver would give first on this machine: one locked by another unit, one listened on."""
        free = []
        for port in range(18001, 19000):
            s = socket.socket()
            try:
                s.bind(("", port))
            except OSError:
                s.close()
                continue
            self.addCleanup(s.close)
            free.append((port, s))
            if len(free) == 2:
                break
        (held_port, first), (busy_port, busy) = free
        first.close()
        os.makedirs(self.locks, mode=0o700)
        held = open(os.path.join(self.locks, f"{held_port}.lck"), "a")
        self.addCleanup(held.close)
        fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
        busy.listen()
        seen, _ = self.answer_and_score(self.driver(), "shop__task_e1")
        given = int(seen["argv"][seen["argv"].index("--base-port") + 1])
        self.assertNotIn(given, (held_port, busy_port))
        self.assertGreater(given, busy_port)

    def test_the_verdict_is_the_result_jsons_passed_with_one_try_and_with_three(self):
        p = self.driver()
        self.assertEqual([self.answer_and_score(p, u)[1]["passed"] for u in ("shop__task_e1", "shop__task_h1")], [True, False])
        p = self.driver(NULLIUS_OPTION_REPETITIONS="3")
        seen, said = self.answer_and_score(p, "shop__task_e1")
        self.assertEqual(seen["argv"][seen["argv"].index("--repetitions"):][:3], ["--repetitions", "3", "--failed-only"])
        self.assertEqual((said["passed"], said["reward"]), (True, 1.0))
        self.assertEqual(said["detail"]["agent_errors"], ["a made-up error"])
        self.assertFalse(self.answer_and_score(p, "shop__task_h1")[1]["passed"])

    def control(self, p, unit, name):
        """A control's unit as the core runs it: setup, the oracle's answer or "", then score with no setup."""
        dir = os.path.join(self.tmp, name, unit, "workspace")
        said = p.request("setup", unit=unit, dir=dir)
        answer = p.request("oracle", unit=unit, dir=dir)["answer"] if name == "oracle" else ""
        return said, p.request("score", unit=unit, dir=dir, transcript=[], answer=answer)

    def sanity_seen(self):
        with open(os.path.join(self.up, "sanity-seen.json")) as f:
            return json.load(f)

    def test_the_oracle_is_the_apps_own_sanity_script_on_the_task_its_exit_the_verdict(self):
        p = self.driver(PATH=self.bin + os.pathsep + os.defpath)
        said, e1 = self.control(p, "shop__task_e1", "oracle")
        self.assertEqual(said["prompt"], "Star an email.")
        seen = self.sanity_seen()
        self.assertEqual((seen["tasks"], seen["argv"][:2]), (["task_e1"], ["--task-id", "task_e1"]))
        self.assertIn(seen["port"], range(18001, 19000))
        self.assertEqual((e1["passed"], e1["reward"]), (True, 1.0))
        self.assertIn("made-up verifier: passed", e1["detail"]["verifier"])
        self.assertFalse(self.control(p, "shop__task_h1", "oracle")[1]["passed"])

    def test_nop_is_the_apps_own_loop_on_the_seed_state_with_no_solver_applied(self):
        p = self.driver(PATH=self.bin + os.pathsep + os.defpath)
        _, e1 = self.control(p, "shop__task_e1", "nop")
        self.assertEqual((e1["passed"], e1["reward"]), (False, 0.0))          # the oracle passes it: no solver ran
        self.assertEqual(self.sanity_seen()["tasks"], ["task_e1"])
        self.assertTrue(self.control(p, "shop__task_h1", "nop")[1]["passed"])  # its seed state already passes
        with self.assertRaisesRegex(jsonl.Failed, "node"):
            self.control(self.driver(PATH=os.path.join(self.tmp, "no-node")), "shop__task_e1", "nop")

    def external_upstream(self):
        """The upstream interfaces the external adapter uses, with a browser whose click changes task state."""
        files = {
            "agents.py": '''
from dataclasses import dataclass
@dataclass
class AgentResult:
    elapsed: float
    steps: int
    is_done: bool
    final_result: str
    errors: list
class BrowserUseAgent:
    def __init__(self, llm, timeout, **kwargs):
        self.timeout = timeout
    async def setup(self, server_url):
        self._session = {"starred": False}
    async def teardown(self):
        pass
''',
            "tasks.py": '''
import json
from pathlib import Path
def load_tasks(app, suite):
    return json.loads(Path(app, suite + ".json").read_text())
''',
            "run_eval_parallel.py": '''
import json, subprocess, sys
async def worker(worker_id, task_queue, results, results_lock, *, agent_factory, web_app_dir,
                 run_dir, env_host, port, use_vision, max_steps):
    agent = agent_factory(timeout=30, use_vision=use_vision, max_steps=max_steps, headless=True)
    await agent.setup("http://127.0.0.1:%s" % port)
    task = await task_queue.get()
    where = run_dir / task["id"]
    where.mkdir(parents=True)
    try:
        answer = await agent.run(task["instruction"], "http://127.0.0.1:%s" % port, where)
        result = {"task_id": task["id"], "passed": agent._session["starred"],
                  "verifier_message": "the verifier read the browser's state", "steps": answer.steps,
                  "is_done": answer.is_done, "final_result": answer.final_result, "errors": answer.errors}
        (where / "result.json").write_text(json.dumps(result))
        results.append(result)
        child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
        (run_dir / "child.pid").write_text(str(child.pid))
    finally:
        await agent.teardown()
        (run_dir / "closed").write_text("closed")
''',
            "mcp/__init__.py": "",
            "mcp/types.py": '''
class ListToolsRequest:
    def __init__(self, **kwargs):
        pass
''',
            "browser_use/__init__.py": "",
            "browser_use/mcp/__init__.py": "",
            "browser_use/mcp/server.py": '''
import json
from types import SimpleNamespace
from mcp.types import ListToolsRequest
class Tool:
    def __init__(self, name):
        self.name = name
    def model_dump(self, **kwargs):
        return {"name": self.name, "description": "upstream's own description", "inputSchema": {"type": "object"}}
class BrowserUseServer:
    def __init__(self):
        self.server = SimpleNamespace(request_handlers={ListToolsRequest:self.list})
    async def list(self, req):
        names = ["browser_click", "browser_get_state", "browser_extract_content", "retry_with_browser_use_agent", "browser_close_all"]
        return SimpleNamespace(root=SimpleNamespace(tools=[Tool(n) for n in names]))
    async def _execute_tool(self, name, arguments):
        if name == "browser_click":
            self.browser_session["starred"] = True
            return "clicked"
        return json.dumps({"title": "Mailbox", "screenshot": "cG5n"})
''',
        }
        for name, text in files.items():
            path = Path(self.up, "evaluation", name)
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text)

    def browser_session(self, p):
        self.external_upstream()
        workspace = os.path.join(self.tmp, "agent", "workspace")
        got = p.request("setup", unit="shop__task_e1", dir=workspace, participant="agent")
        conn = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        conn.connect(got["mcp"][0]["args"][1])
        self.addCleanup(conn.close)
        stream = conn.makefile("rwb")
        self.addCleanup(stream.close)
        def request(method, **params):
            stream.write((json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, "params": params}) + "\n").encode())
            stream.flush()
            return json.loads(stream.readline())
        self.assertIn("result", request("tools/list"))
        before = request("tools/call", name="browser_get_state")
        self.assertIn("the task is not running", before["error"]["message"])
        p.request("task_given", unit="shop__task_e1", dir=workspace)
        return workspace, got, request

    def test_external_agent_uses_upstream_browser_tools_then_the_verifier_reads_its_state(self):
        p = self.driver(PYTHONPATH=str(self.ENTRY.parents[3]))
        workspace, got, request = self.browser_session(p)
        self.assertIn("Star an email.", got["prompt"])
        self.assertEqual(got["agent_seconds"], 30)
        tools = request("tools/list")["result"]["tools"]
        self.assertEqual([t["name"] for t in tools], ["browser_click", "browser_get_state"])
        self.assertEqual(tools[0]["description"], "upstream's own description")
        self.assertIn("error", request("tools/call", name="retry_with_browser_use_agent"))
        state = request("tools/call", name="browser_get_state")["result"]["content"]
        self.assertEqual(state[1], {"type": "image", "data": "cG5n", "mimeType": "image/png"})
        self.assertNotIn("screenshot", json.loads(state[0]["text"]))
        request("tools/call", name="browser_click", arguments={"index": 7})
        result = p.request("score", unit="shop__task_e1", dir=workspace, answer="Done", transcript=[])
        self.assertTrue(result["passed"])
        self.assertEqual(result["detail"]["verifier"], "the verifier read the browser's state")
        self.assertEqual(result["detail"]["steps"], 2)
        evidence = Path(workspace).parent / "verifier/webarena-infinity/external"
        self.assertTrue((evidence / "task_e1/result.json").exists())
        child = int((evidence / "child.pid").read_text())
        state = Path(f"/proc/{child}/stat")
        for _ in range(50):
            if not state.exists() or state.read_text().split()[2] == "Z":
                break
            threading.Event().wait(0.01)
        else:
            os.kill(child, 9)
            self.fail("the worker's child survived its cleanup")
        self.assertFalse(Path(got["mcp"][0]["args"][1]).exists())
        self.assertFalse(Path(self.up, "sanity-seen.json").exists())       # not the nop control

    def test_external_agent_final_text_does_not_replace_the_browser_verdict_and_end_closes_it(self):
        p = self.driver(PYTHONPATH=str(self.ENTRY.parents[3]))
        workspace, got, _ = self.browser_session(p)
        result = p.request("score", unit="shop__task_e1", dir=workspace, answer="I starred the email", transcript=[])
        self.assertFalse(result["passed"])
        workspace, got, _ = self.browser_session(p)
        p.request("end", unit="shop__task_e1", dir=workspace)
        self.assertFalse(Path(got["mcp"][0]["args"][1]).exists())
        self.assertTrue(Path(workspace).parent.joinpath(".work/webarena-infinity/results/external/closed").exists())

    def test_a_runner_that_never_ends_is_stopped_with_the_drivers_reason_before_the_cores_limit(self):
        """The core waits for answer on its monotonic clock; the driver's bound fires first, its reason said,
        even when this machine's wall clock runs slower than the monotonic one (WSL's did, by 130 s in 33 min)."""
        with open(os.path.join(self.up, "evaluation", "run_eval_parallel.py"), "w") as f:
            f.write("import time\ntime.sleep(3600)\n")
        entry = os.path.join(self.tmp, "entry")
        os.makedirs(entry)
        shutil.copy(self.ENTRY / "agents.json", entry)
        with open(self.ENTRY / "standard.json") as f:
            std = json.load(f)
        std["setups"]["original"]["turn_seconds"] = limit = 130
        with open(os.path.join(entry, "standard.json"), "w") as f:
            json.dump(std, f)
        slow = os.path.join(self.tmp, "slow")
        os.makedirs(slow)
        with open(os.path.join(slow, "sitecustomize.py"), "w") as f:      # the driver's wall clock at a quarter speed
            f.write("import time\n_real, _t0 = time.time, time.time()\ntime.time = lambda: _t0 + (_real() - _t0) / 4\n")
        p = self.driver(entry=entry, PYTHONPATH=slow)
        dir = os.path.join(self.tmp, "shop__task_e1", "workspace")
        with self.assertRaisesRegex(jsonl.Failed, "the unit's time ran out"):
            p.request("answer", unit="shop__task_e1", dir=dir, setup="original", model="gpt-4o",
                      base_url="http://127.0.0.1:9/u/v1", key="relay-word", timeout=limit)


if __name__ == "__main__":
    unittest.main()
