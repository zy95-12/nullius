"""Recorded runs through the command, the profile's labels and what is left of its saved Scoring weights, and deferred metrics."""
import json
from pathlib import Path
import shutil
import tempfile
import os
import subprocess
import sys
import unittest
from unittest.mock import patch

from tests.test_comparison import job, trial
from nullius.runs import parse
from nullius.standard.contract import definitions
from nullius.standard.runner import job as recorded_job
from nullius import paths
from nullius.leaderboard import service


class RecordedIdentity(unittest.TestCase):
    def test_a_judge_on_its_own_provider_is_recorded_and_its_run_keeps_its_agent_s_row(self):
        from types import SimpleNamespace
        from nullius.leaderboard import board
        cfg = lambda **own: {"standard": {"benchmark": "b", "provider": "openai", "kind": "agent", **own}, "agents": [{"model_name": "m"}]}
        own, plain = parse.identity_of(cfg(judge_provider="openrouter"), {}), parse.identity_of(cfg(), {})
        self.assertEqual((own["role_providers"], "role_providers" in plain), ({"judge": "openrouter"}, False))
        row = lambda identity: board.row_identity(SimpleNamespace(identity=identity, agent_name="a", agent_version="", model_name="m",
                                                                  reasoning_effort=None, launch={}))
        self.assertEqual(board.key_for(row(own)), board.key_for(row(plain)))

    def test_new_standard_runs_record_the_resolved_source_pin(self):
        for key in ("gaia", "osworld1"):
            bench = definitions.get("benchmark", key)
            expected = bench.get("_version") or bench["upstream"]["tested"]
            recorded = recorded_job._version(bench)
            self.assertEqual(recorded["benchmark_version"], expected)
            identity = parse.identity_of({"standard": {"benchmark": key, **recorded}}, {}, "")
            self.assertEqual(identity["benchmark_version"], expected)


def _write_run(root, name, benchmark, dataset, agent="codex", backend="local", outcomes=("pass",), cost=None):
    """A finished run whose config is the standard runner's own."""
    path = Path(root) / name
    path.mkdir(parents=True)
    recorded_job.write_config(str(path), job=name, bench=definitions.get("benchmark", benchmark), other=definitions.get("agent", agent),
                              model="model", provider="openrouter", dataset=dataset, units=[str(i) for i in range(len(outcomes))],
                              concurrency=1, granted=True, backend=backend)
    (path / "result.json").write_text(json.dumps({"started_at": "2026-11-01T10:00:00Z", "finished_at": "2026-11-01T11:00:00Z"}))
    for i, outcome in enumerate(outcomes):
        folder = path / str(i)
        folder.mkdir()
        value = {"task_name": str(i), "trial_name": str(i), "source": benchmark, "agent_info": {"name": agent, "version": "adapter 9.9"},
                 "standard": {"unit": str(i), "benchmark": benchmark, **recorded_job._version(definitions.get("benchmark", benchmark))}}
        if cost is not None:
            value["agent_result"] = {"cost_usd": cost}
        if outcome == "pass":
            value["verifier_result"] = {"rewards": {"reward": 1}}
            (folder / "verifier").mkdir()
            (folder / "verifier" / "reward.txt").write_text("1")
        else:
            value["exception_info"] = {"exception_type": "AgentTimeoutError", "exception_message": "fixture"}
        (folder / "result.json").write_text(json.dumps(value))


def _label(profile, benchmark, rules):
    """The profile's own copy of a bundled benchmark, with these labels."""
    here = Path(paths.catalogue_dir({"NULLIUS_HOME": str(profile)})) / "benchmarks" / benchmark
    shutil.copytree(definitions.get("benchmark", benchmark)["_here"], here)
    (here / "labels.json").write_text(json.dumps({"schema": 1, "labels": rules}))


class RecordedRuns(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        _label(self.folder / "profile", "gaia", [{"axes": ["Retrieval"]}])
        _label(self.folder / "profile", "tau3-bench", [{"dataset": "banking_knowledge", "axes": ["Retrieval", "Finance"]}])

    def command(self, *words):
        env = dict(os.environ, NULLIUS_HOME=str(self.folder / "profile"), PYTHONPATH=str(Path(__file__).resolve().parents[1]))
        env.pop("LEADERBOARD_UNCHECKED_LABELS", None)
        return subprocess.run([sys.executable, "-m", "nullius", "leaderboard", *map(str, words)], env=env, text=True, capture_output=True)

    def document(self, *words):
        result = self.command("--json", *words)
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def rows(self, *words):
        return [r for r in self.document(*words)["rows"] if r["has_runs"]]

    def test_a_run_naming_its_agent_s_version_counts_for_that_agent_and_version(self):
        codex = definitions.get("agent", "codex")
        self.assertIn("@", codex["_ref"])
        _write_run(self.folder / "jobs", "run", "gaia", "gaia-validation", outcomes=("pass", "crash"))
        _write_run(self.folder / "jobs", "bank", "tau3-bench", "banking_knowledge")
        row, = self.rows(self.folder / "jobs")
        self.assertEqual((row["agent"], row["version"], row["version_label"], row["company"]),
                         ("codex", codex["_version"], definitions.version_label(codex), "OpenAI"))
        self.assertEqual({a: (row["shared"]["axes"][a]["n"], row["shared"]["axes"][a]["resolved"]) for a in ("Retrieval", "Finance")},
                         {"Retrieval": (3, 2 / 3), "Finance": (1, 1)})

    def test_runs_on_two_backends_are_one_row_and_its_most_recent_run_counts(self):
        _write_run(self.folder / "jobs", "a", "gaia", "gaia-validation", "goose", "local", ("pass", "pass"))
        _write_run(self.folder / "jobs", "b", "gaia", "gaia-validation", "goose", "docker", ("crash",))
        row, = self.rows(self.folder / "jobs")
        self.assertEqual(len(row["runs"]), 1)
        # the command's cohort is applied before scoring: alone, a row shares every task it ran
        alone = self.document(self.folder / "jobs", "--row", row["key"])
        self.assertEqual((alone["n"]["Retrieval"], alone["cohort"]), (row["every"]["axes"]["Retrieval"]["n"], [row["key"]]))
        refused = self.command(self.folder / "jobs", "--row", "nobody")
        self.assertEqual((refused.returncode, refused.stderr.strip()), (2, "unknown row nobody"))

    def test_runs_of_one_name_under_two_roots_stay_apart(self):
        _write_run(self.folder / "one", "same", "gaia", "gaia-validation", cost=1)
        _write_run(self.folder / "two", "same", "tau3-bench", "banking_knowledge", cost=3)
        row, = self.rows(self.folder / "one", self.folder / "two")
        self.assertEqual(len(row["runs"]), 2)
        self.assertEqual(sorted(os.path.basename(r) for r in row["runs"]), ["same", "same"])
        self.assertEqual(row["shared"]["metrics"]["capabilities"]["cost"], {"value": 2, "count": 2})

    def test_saved_scoring_weights_are_said_once_and_the_file_is_left_as_it_was(self):
        _write_run(self.folder / "jobs", "run", "gaia", "gaia-validation")
        self.assertEqual(self.document(self.folder / "jobs")["notice"], "")
        saved = Path(paths.config_dir({"NULLIUS_HOME": str(self.folder / "profile")})) / "scoring.json"
        saved.parent.mkdir(parents=True, exist_ok=True)
        saved.write_text('{"version": 1, "axes": {"Retrieval": {"entries": []}}}')
        before = (saved.read_bytes(), saved.stat().st_mtime_ns)
        self.assertEqual(self.document(self.folder / "jobs")["notice"], service.NOTICE)
        text = self.command(self.folder / "jobs").stdout
        self.assertEqual((text.count(service.NOTICE), text.splitlines()[0]), (1, service.NOTICE))
        # the weights change no number, and nothing converts or removes the file
        self.assertEqual(self.rows(self.folder / "jobs")[0]["shared"]["axes"]["Retrieval"]["resolved"], 1)
        self.assertEqual((saved.read_bytes(), saved.stat().st_mtime_ns, sorted(p.name for p in saved.parent.iterdir())), (*before, ["scoring.json"]))

    def test_unchecked_labels_follow_the_setting_until_the_command_says(self):
        _write_run(self.folder / "jobs", "run", "gaia", "gaia-validation")
        self.assertEqual(self.document(self.folder / "jobs")["unchecked"], "omit")
        self.assertEqual(self.document(self.folder / "jobs", "--unchecked-labels", "include")["unchecked"], "include")
        with patch.dict(os.environ, LEADERBOARD_UNCHECKED_LABELS="include"):
            self.assertEqual(service.unchecked_default(), "include")
        with patch.dict(os.environ, LEADERBOARD_UNCHECKED_LABELS="sometimes"):
            self.assertEqual(service.unchecked_default(), "omit")

    def test_a_merged_run_still_replaces_its_own_shards_when_names_repeat(self):
        from dataclasses import replace
        here, there = (replace(job([trial("a")], job_id=n), dir=f"/{root}/{n}", merged_from=m)
                       for root, n, m in (("one", "shard", []), ("two", "shard", [])))
        whole = replace(job([trial("a")], job_id="whole"), dir="/one/whole", merged_from=["shard"])
        got = service.qualified([here, there, whole])
        self.assertEqual([j.job_id for j in got], ["/one/shard", "/two/shard", "whole"])
        self.assertEqual(got[2].merged_from, ["/one/shard"])


class DeferredMetrics(unittest.TestCase):
    def test_one_completion_reads_a_trajectory_once_whatever_views_and_families_hold_it(self):
        from nullius.leaderboard import metrics
        cache, names = metrics.Cache(), [(view, family) for view in ("shared", "every") for family in ("capabilities", "domains")]
        row = {"key": "row", "shared": {"metrics": {"capabilities": {}, "domains": {}}}, "every": {"metrics": {"capabilities": {}, "domains": {}}}}
        sources = {"row": {view: {family: ("/a.json", "/b.json")[:1 + (family == "domains")] for family in ("capabilities", "domains")} for view in ("shared", "every")}}
        with patch.object(cache, "read", return_value={"steps": 4, "calls": 2}) as read:
            cache.complete({"rows": [row]}, sources)
        self.assertEqual(sorted(call.args[0] for call in read.call_args_list), ["/a.json", "/b.json"])
        self.assertEqual([row[view]["metrics"][family]["steps"]["count"] for view, family in names], [1, 2, 1, 2])

    def test_content_cache_reparses_only_changed_files_and_isolates_failures(self):
        from nullius.leaderboard import metrics
        from nullius.traces import trajectory
        with tempfile.TemporaryDirectory() as folder:
            first = Path(folder) / "first.json"
            second = Path(folder) / "second.json"
            doc = {"steps": [{"step_id": i, "source": "agent", "message": "hello",
                               "tool_calls": [{"tool_call_id": str(i), "function_name": "test", "arguments": {}}] if i < 2 else []}
                              for i in range(3)]}
            first.write_text(json.dumps(doc))
            second.write_text("{")
            cache = metrics.Cache()
            for shape in ("[]", json.dumps({"steps": [{"step_id": 1, "source": "agent", "timestamp": 1764100000}]})):
                odd = Path(folder) / "odd.json"                        # valid JSON, not a trajectory
                odd.write_text(shape)
                self.assertEqual(cache.read(str(odd)), {"steps": None, "calls": None})
            with patch.object(trajectory, "load", wraps=trajectory.load) as load:
                self.assertEqual(cache.read(str(first)), {"steps": 3, "calls": 2})
                self.assertEqual(cache.read(str(first)), {"steps": 3, "calls": 2})
                self.assertEqual(load.call_count, 1)
                self.assertEqual(cache.read(str(second)), {"steps": None, "calls": None})
                first.write_text(json.dumps({"steps": doc["steps"][:2]}))
                self.assertEqual(cache.read(str(first)), {"steps": 2, "calls": 2})
                self.assertEqual(load.call_count, 3)
                self.assertEqual(cache.read(str(second)), {"steps": None, "calls": None})
                self.assertEqual(load.call_count, 3)


class SuiteScope(unittest.TestCase):
    def test_a_trial_counts_on_the_suite_version_s_task_list_alone(self):
        from dataclasses import replace
        from nullius.leaderboard import board
        suite = {"key": "s", "version": "2026-12", "members": [
            {"id": "shop.retail", "benchmark": "shop", "version": "c0ffee", "dataset": "retail", "units": ["a"]}]}
        record = {"key": "s", "version": "2026-12", "member": "shop.retail"}
        run = lambda name, version, dataset, suite=record: replace(
            job([trial("a", unit="a"), trial("b", unit="b")], dataset=dataset, job_id=name),
            identity={"benchmark": "shop", "benchmark_version": version}, suite=suite)
        jobs = [run("own", "v1", "retail"), run("other", "v1", "other"), run("v2", "v2", "retail"),
                run("later", "v1", "retail", dict(record, version="2027-01")), run("none", "v1", "retail", {})]
        # the member's pin, a tested commit, is recorded as its definition's version identity; a run of the member's
        # tasks counts whichever suite run made it, or none: another dataset or version is no run of the suite
        kept = board.scoped(jobs, suite, [{"key": "shop", "_version": "v1", "upstream": {"tested": "c0ffee"}}])
        self.assertEqual({j.job_id: [t.unit for t in j.trials] for j in kept}, {"own": ["a"], "later": ["a"], "none": ["a"]})

    def test_a_damaged_suite_entry_leaves_the_board_whole(self):
        from dataclasses import replace
        from nullius.standard.runner import suites
        with tempfile.TemporaryDirectory() as root, patch.dict(os.environ, {"NULLIUS_HOME": f"{root}/profile", "NULLIUS_CATALOGUE": f"{root}/catalogue"}):
            folder = Path(root, "catalogue", "suites", "broken")
            folder.mkdir(parents=True)
            (folder / "suite.json").write_text(json.dumps({"schema": suites.SCHEMA, "key": "broken", "label": "Broken", "summary": "S",
                                                           "default": ["2026-12"], "versions": {"2026-12": {"tasks": "t.json"}}}))
            # a recorded suite whose definition is gone is not offered
            self.assertEqual(service.document([replace(job([]), suite={"key": "gone", "version": "2026-12"})])["suites"], [])
            with self.assertRaisesRegex(ValueError, "unknown suite broken; suite broken: versions, and the default among them"):
                service.document([], suite="broken")

    def test_nothing_asked_is_the_suite_version_the_runs_ran_last(self):
        from dataclasses import replace
        from datetime import datetime
        from nullius.standard.runner import suites
        with tempfile.TemporaryDirectory() as root, patch.dict(os.environ, {"NULLIUS_HOME": f"{root}/profile", "NULLIUS_CATALOGUE": f"{root}/catalogue"}):
            for key in ("s", "none"):
                folder = Path(root, "catalogue", "suites", key)
                folder.mkdir(parents=True)
                (folder / "t.json").write_text(json.dumps({"tasks": [{"benchmark": "b", "version": "1", "dataset": "d", "task": "x"}]}))
                (folder / "suite.json").write_text(json.dumps({"schema": suites.SCHEMA, "key": key, "label": "S", "summary": "S", "default": "2026-12",
                                                               "versions": {v: {"tasks": "t.json"} for v in ("2026-11", "2026-12")}}))
            self.assertIn("suite none: this key means no suite: give the suite another", suites.load()[1])
            ran = lambda version, day: replace(job([]), suite={"key": "s", "version": version}, started_at=datetime(2026, 12, day))
            for jobs, want in (([ran("2026-12", 1), ran("2026-11", 2)], "s@2026-11"), ([ran("2026-12", 3), ran("2026-11", 2)], "s@2026-12"), ([job([])], "")):
                self.assertEqual(service.document(jobs)["suite"], want)
                self.assertEqual(service.document(jobs, suite="none")["suite"], "")


def suite_runs(root):
    """A two-agent suite that runs on the fixture catalogue, under ``root``, the caller's ``NULLIUS_CATALOGUE`` being
    its ``catalogue``: Demo, two tasks of Fake bench and one of Ghost, which no run has, run by the Fake agent and by a
    second, for which Ghost is unsupported, and a third agent's run
    of the same tasks outside the suite, and the Fake agent's again outside it, in ``jobs``. Returns the suite."""
    from http.server import ThreadingHTTPServer
    import threading
    from tests import test_standard_run as standard
    from nullius.standard.runner import run, suites
    fixture, catalogue, pin = Path(standard.ROOT), Path(root) / "catalogue", "a" * 40
    bench = json.loads((fixture / "benchmarks" / "fakebench" / "standard.json").read_text())
    shutil.copytree(fixture / "benchmarks" / "fakebench", catalogue / "benchmarks" / "fakebench")
    (catalogue / "benchmarks" / "fakebench" / "standard.json").write_text(json.dumps(dict(bench, upstream={"tested": pin, "license": "unknown"})))
    (catalogue / "benchmarks" / "fakebench" / "labels.json").write_text(json.dumps({"schema": 1, "labels": [{"axes": ["Execution"]}]}))
    agent = json.loads((fixture / "agents" / "fake" / "agent.json").read_text())
    for key, label in (("fake", "Fake agent"), ("second", "Second fake"), ("third", "Third fake")):
        (catalogue / "agents" / key).mkdir(parents=True)
        (catalogue / "agents" / key / "agent.json").write_text(json.dumps(dict(
            agent, key=key, label=label, start={"acp": ["python3", str(fixture.parent / "fake_acp_agent.py")]})))
    (catalogue / "suites" / "demo").mkdir(parents=True)
    (catalogue / "suites" / "demo" / "2026-12.json").write_text(json.dumps({"tasks": [
        {"benchmark": "fakebench", "version": pin, "dataset": "all", "task": task} for task in ("good", "wrong")]
        + [{"benchmark": "ghost", "version": "g1", "dataset": "all", "task": "x"}]}))
    (catalogue / "suites" / "demo" / "suite.json").write_text(json.dumps({
        "schema": suites.SCHEMA, "key": "demo", "label": "Demo", "summary": "Two tasks.", "default": "2026-12",
        "versions": {"2026-12": {"tasks": "2026-12.json"}}}))
    suite = suites.find("demo")
    recorded = {"key": "demo", "version": "2026-12", "member": "fakebench.all", "unsupported": []}
    apart = dict(recorded, unsupported=[{"member": "ghost.all", "why": "a desktop"}])
    up = ThreadingHTTPServer(("127.0.0.1", 0), standard.Echo)
    threading.Thread(target=up.serve_forever, daemon=True).start()
    try:
        with patch.object(standard.install, "HOME", str(Path(root) / "installs")):
            for who, name, record in (("fake", "run-fake", recorded), ("second", "run-second", apart), ("third", "run-third", None),
                                      ("fake", "loose-fake", None)):
                run.run(definitions.get("benchmark", "fakebench"), definitions.get("agent", who), model="m-1", provider="custom",
                        jobs_root=str(Path(root) / "jobs"), name=name, limit=2, concurrency=2, say=lambda s: None, unsandboxed=True,
                        env={"MODEL_API_URL": f"http://127.0.0.1:{up.server_address[1]}/v1", "MODEL_API_KEY": "sk-real"}, suite=record)
    finally:
        up.shutdown()
        up.server_close()
    return suite


class SuiteBoard(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        env = patch.dict(os.environ, {"NULLIUS_HOME": str(self.folder / "profile"), "NULLIUS_CATALOGUE": str(self.folder / "catalogue")})
        env.start(); self.addCleanup(env.stop)
        self.suite = suite_runs(self.folder)

    def board(self, *words, code=0):
        from contextlib import redirect_stderr, redirect_stdout
        from nullius.leaderboard import cli
        import io
        out = io.StringIO()
        with redirect_stdout(out), redirect_stderr(out):
            self.assertEqual(cli.main([str(self.folder / "jobs"), *words]), code, out.getvalue())
        return out.getvalue()

    def test_a_suite_s_board_is_the_agents_that_ran_it_over_its_tasks_alone(self):
        whole = json.loads(self.board("--suite", "none", "--json"))                 # none: the whole board
        self.assertEqual((whole["suite"], whole["suites"], sorted(r["agent"] for r in whole["rows"] if r["has_runs"])),
                         ("", [{"id": "demo@2026-12", "name": "Demo 2026-12"}], ["fake", "second", "third"]))
        self.assertEqual(json.loads(self.board("--json"))["suite"], "demo@2026-12")   # nothing asked: the suite the runs ran
        for ref in ("demo@2026-12", "demo"):                             # the key alone is its default version
            scoped = json.loads(self.board("--suite", ref, "--json"))
            # the suite is its task list: the third agent ran those tasks outside the suite, and is a row
            self.assertEqual((scoped["suite"], [(r["agent"], r["rank"]["capabilities"]) for r in scoped["rows"] if r["has_runs"]]),
                             ("demo@2026-12", [("fake", 1), ("second", 1), ("third", 1)]))
            # an agent never run is a row only when asked, as on any board, with no Suite line and no rank
            self.assertEqual({r["has_runs"] for r in scoped["rows"]}, {True})
            shown = json.loads(self.board("--suite", ref, "--never-run", "show", "--json"))
            self.assertEqual({(r["suite"], r["rank"]["capabilities"]) for r in shown["rows"] if not r["has_runs"]}, {(None, None)})
            cell = scoped["rows"][0]["shared"]["axes"]["Execution"]
            self.assertEqual((scoped["n"]["Execution"], cell["n"], cell["resolved"]), (2, 2, .5))
            # the Fake agent's two runs of those tasks: one counts, as on any board. Ghost is a miss of every row,
            # unmeasured by the Fake agent, unsupported for the second, whose adjusted score leaves it out
            self.assertIn([s["runs"] for s in scoped["set_aside"]], ([["run-fake"]], [["loose-fake"]]))
            self.assertEqual([{k: r["suite"][k] for k in ("n", "resolved", "supported", "unsupported", "unmeasured", "adjusted")} for r in scoped["rows"][:2]],
                             [{"n": 3, "resolved": 1 / 3, "supported": 3, "unsupported": 0, "unmeasured": 1, "adjusted": {"n": 3, "resolved": 1 / 3, "mean_score": 1 / 3}},
                              {"n": 3, "resolved": 1 / 3, "supported": 2, "unsupported": 1, "unmeasured": 0, "adjusted": {"n": 2, "resolved": .5, "mean_score": .5}}])
        printed = self.board("--suite", "demo")
        self.assertIn("  Suite: 33.3% · mean score 33.3% · 3 tasks · 2 supported · 1 unsupported: ghost g1 (a desktop) · 0 unmeasured · rank 1 of 3\n"
                      "  Suite adjusted: 50% · mean score 50% · 2 supported", printed)
        # outside the suite's scope nothing is unsupported: the second agent's row is its run's tasks alone
        second = next(r for r in whole["rows"] if r["agent"] == "second")
        self.assertEqual((second["suite"], second["every"]["overall"]["capabilities"]["n"], second["every"]["overall"]["capabilities"]["resolved"]), (None, 2, .5))
        self.assertIn([s["runs"] for s in whole["set_aside"]], ([["run-fake"]], [["loose-fake"]]))      # the whole board counts one of the two
        self.assertIn("Suite: Demo 2026-12\nShared tasks", self.board("--suite", "demo@2026-12"))
        self.assertIn("unknown suite demo@2027-01", self.board("--suite", "demo@2027-01", code=2))

if __name__ == "__main__":
    unittest.main()
