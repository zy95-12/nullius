"""The CLIs, driven the way a shell drives them — `docs/cli.md` pinned.

`nullius.runs.cli` and the others are run as
subprocesses (`python -m`, `PYTHONPATH=app`) for what only a real process
shows: the help text, the exit code, what lands on stdout against stderr, and
what the command left behind on disk. The paths that need a fake — a socket
that must never open — call `main()` in-process with the fake patched in.

Fixtures: `fixtures/harbor-jobs` is a small hand-made Harbor job.

Nothing here opens a socket, reads a dotenv file, or writes outside the temp
directory a test hands the command.
"""
from __future__ import annotations

import io
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from nullius import execution, workspace, workspace_cli, paths
from nullius.compare import cli as compare_cli
from nullius.runs import cli as runs_cli
from nullius.runs import parse

APP = Path(__file__).resolve().parents[1]
FIXTURES = APP / "tests" / "fixtures"
JOBS = FIXTURES / "harbor-jobs"

# Credential-shaped, obviously fake, and matched by every pattern the
# redactor has: this is what must never reach a terminal.
SECRET = "sk-test-0000FAKE0000FAKE0000"


def run(module: str, *args, cwd: str, env: dict | None = None) -> subprocess.CompletedProcess:
    """One CLI as a shell runs it: `-m` and the package root on the path."""
    clean = dict(os.environ)
    clean.update(env or {})
    clean["PYTHONPATH"] = str(APP)
    return subprocess.run([sys.executable, "-m", f"nullius.{module}", *map(str, args)],
                          cwd=cwd, env=clean, capture_output=True, text=True)


def snapshot(root) -> list:
    """Every file under *root* with its size and mtime: what "unchanged" means."""
    found = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames.sort()
        for name in sorted(filenames):
            path = os.path.join(dirpath, name)
            st = os.stat(path)
            found.append((os.path.relpath(path, root), st.st_size, st.st_mtime_ns))
    return found


def errored_job(root: str, job_id: str = "errored-job") -> str:
    """A Harbor-shaped job whose one trial died in an API error, the message
    carrying a credential. Synthetic: the shape `parse_trial` reads, no more."""
    job = os.path.join(root, job_id)
    trial = os.path.join(job, "task-a__x1")
    os.makedirs(trial)
    with open(os.path.join(job, "result.json"), "w", encoding="utf-8") as fh:
        json.dump({"started_at": "2026-09-01T00:00:00+00:00", "n_total_trials": 1,
                   "stats": {"n_errored_trials": 1}}, fh)
    with open(os.path.join(job, "config.json"), "w", encoding="utf-8") as fh:
        json.dump({"agents": [{"name": "agent-x", "model_name": "local/m"}],
                   "tasks": [{"name": "some-dataset/task-a"}]}, fh)
    with open(os.path.join(trial, "result.json"), "w", encoding="utf-8") as fh:
        json.dump({"task_name": "some-dataset/task-a", "trial_name": "task-a__x1",
                   "exception_info": {"exception_type": "ApiError",
                                      "exception_message": f"401 for api_key={SECRET}"}}, fh)
    return job


class Scratch(unittest.TestCase):
    """A fresh cwd per test, so "left nothing behind" is a real assertion."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="nullius-cli-")
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.cwd = os.path.join(self.tmp, "cwd")
        os.makedirs(self.cwd)

    def sh(self, module, *args, env=None):
        return run(module, *args, cwd=self.cwd, env=env)

    def assertCwdUntouched(self):
        self.assertEqual(os.listdir(self.cwd), [], "the command wrote into the cwd")


class Help(Scratch):
    def test_each_cli_has_help_with_examples_and_the_exit_codes(self):
        for module, args in (("runs.cli", []), ("runs.cli", ["show"]),
                             ("compare.cli", []), ("workspace_cli", []), ("workspace_cli", ["list"])):
            with self.subTest(module=module, args=args):
                out = self.sh(module, *args, "--help")
                self.assertEqual(out.returncode, 0, out.stderr)
                self.assertIn("usage:", out.stdout)
                self.assertIn("examples:", out.stdout)
                self.assertIn("exit codes:", out.stdout)
                self.assertIn("--json", out.stdout)
                for code in ("0  done", "2  usage", "3  input not found", "4  the"):
                    self.assertIn(code, out.stdout)
                self.assertEqual(out.stderr, "")
        self.assertIn("TRIAL", self.sh("runs.cli", "show", "--help").stdout)
        self.assertIn("--matched", self.sh("compare.cli", "--help").stdout)
        self.assertCwdUntouched()


class ExitCodes(Scratch):
    """docs/cli.md's table, one line at a time. The modules must agree on the
    numbers, and each documented case must produce its code."""

    def test_usage_errors_are_2_and_say_so_on_stderr(self):
        cases = [
            ("runs.cli", []),                                       # no command
            ("runs.cli", ["list"]),                                 # no root
            ("runs.cli", ["list", "--bogus", str(JOBS)]),
            ("runs.cli", ["show", str(JOBS)]),               # no job id
            ("runs.cli", ["show", str(JOBS), "1", TRIAL_1, "extra"]),
            ("compare.cli", []),                                       # no root
            ("compare.cli", [str(JOBS)]),                       # no job
            ("compare.cli", [str(JOBS), "1"]),                  # one job
            ("compare.cli", [str(JOBS), "1", "1"]),             # the same job twice
            ("compare.cli", [str(JOBS), "1", "2", "--bogus"]),
            ("workspace_cli", []),                                     # no command
            ("workspace_cli", ["list", "--bogus"]),
            ("workspace_cli", ["delete", "x"]),                        # not a command here
        ]
        for module, args in cases:
            with self.subTest(module=module, args=args):
                out = self.sh(module, *args)
                self.assertEqual(out.returncode, 2, out.stderr)
                self.assertIn("usage:", out.stderr)
                self.assertEqual(out.stdout, "")
        self.assertCwdUntouched()


class JobShow(Scratch):
    """`runs.cli show <root> <job>`: the job from the shell."""

    def test_a_standard_job_s_document_holds_what_identifies_it_and_both_means_and_the_rest_as_before(self):
        from dataclasses import asdict
        from tests.test_parse import IDENTITY, SCORED, SECRET as OPTION_SECRET, standard_job
        standard_job(self.tmp, "scored", [1.0, 0.5, 0.0, None], bench=SCORED)
        for folder, firsts in (("t-0__u0000", (0.1, 0.2, 0.3)), ("t-1__u0001", (1.0,))):      # the calls two of its trials kept
            os.makedirs(os.path.join(self.tmp, "scored", folder, "agent"), exist_ok=True)
            with open(os.path.join(self.tmp, "scored", folder, "agent", "calls.jsonl"), "w") as f:
                f.writelines(json.dumps({"status": 200, "t0": 5.0, "t1": 7.0, "ttft": first, "tpot": None}) + "\n" for first in firsts)
        out = self.sh("runs.cli", "show", self.tmp, "scored", "--json")
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertNotIn(OPTION_SECRET, out.stdout + out.stderr)              # the option filed under a credential's name
        doc = json.loads(out.stdout)
        self.assertEqual(doc["identity"], dict(IDENTITY, served={"calls": {"DeepInfra": 4}, "unnamed": 0, "held": {"m-1": True}}))
        self.assertEqual((doc["mean_score"], doc["mean_score_planned"], doc["complement"], doc["narrowed"], doc["by_role"]),
                         (0.5, 0.375, {}, {}, []))
        # its latency is over every call of its trials (the middle of the four), never a mean of each trial's own
        self.assertEqual(doc["latency"], {"ttft": {"n": 4, "mean": 0.4, "p50": 0.25, "p99": 0.979},
                                          "duration": {"n": 4, "mean": 2.0, "p50": 2.0, "p99": 2.0}, "unmeasured": 0})
        # Every earlier field keeps the parsed value, including each trial's details.
        job = parse.load_all([self.tmp])[0]
        self.assertEqual(doc["score_summary"], job.score_summary)
        before = asdict(job)
        del before["identity"]
        before.update(runs_cli.job_row(job), harbor_label=job.harbor_label)
        for trial, raw in zip(job.trials, before["trials"]):
            raw.update(outcome_label=trial.outcome_label, ended_label=trial.ended_label, is_infra=trial.is_infra,
                       is_regression=trial.is_regression, has_trace=trial.has_trace, by_role=[])
        before = json.loads(json.dumps(before, default=lambda value: value.isoformat()))
        apart = {"identity", "mean_score", "mean_score_planned", "score_summary", "complement", "latency", "narrowed", "by_role"}  # each checked above
        self.assertEqual({k: v for k, v in doc.items() if k not in apart}, {k: v for k, v in before.items() if k not in apart})
        text = self.sh("runs.cli", "show", self.tmp, "scored").stdout
        self.assertIn("  mean score 0.50 over the trials scored · 0.38 over the 4 planned\n", text)
        self.assertIn("  latency:\n    Duration: 4 calls · mean 2.00s · p50 2.00s · p99 2.00s\n"          # the whole call, then what it holds
                      "      TTFT: 4 calls · mean 400.00ms · p50 250.00ms · p99 979.00ms\n", text)
        self.assertNotIn("network:", text)                                    # a run with no tier says none
        self.assertNotIn("wheel:", text)                                      # nor a wheel it was not installed with
        self.assertNotIn("by role:", text)                                    # its agent alone called
        # a run held to a network tier: what it narrowed and what a trial's proxy refused, as its pages say them
        narrow = standard_job(self.tmp, "narrow", [1.0, 0.0], backend="container", network={"tier": "model"},
                              narrowed={"tier": "model", "narrowed": ["web"]},
                              wheels=[{"path": "dist/fake-1.2-py3-none-any.whl", "sha256": "ab" * 32}])
        os.makedirs(os.path.join(narrow, "t-0__u0000", ".work", "relay"))
        with open(os.path.join(narrow, "t-0__u0000", ".work", "relay", "egress.log"), "w") as f:
            f.write(json.dumps({"event": "refused", "host": "example.com", "port": 443, "why": "not listed"}) + "\n"
                    + json.dumps({"event": "quiet", "refused": 2000}) + "\n")          # its proxy said no later refusal
        doc = json.loads(self.sh("runs.cli", "show", self.tmp, "narrow", "--json").stdout)
        self.assertEqual((doc["identity"]["network"], doc["narrowed"]), ({"tier": "model"}, {"web": 2}))
        self.assertIn("  wheel: fake-1.2-py3-none-any.whl abababababab\n"       # the wheel it was installed with, as the page's Wheel row
                      "  network: Model only · narrowed: Public web (2 trials)\n", self.sh("runs.cli", "show", self.tmp, "narrow").stdout)
        self.assertIn("  network: Model only · narrowed: Public web\n    Execution example.com:443: refused 1\n    Later refusals were not recorded\n",
                      self.sh("runs.cli", "show", self.tmp, "narrow", "t-0__u0000").stdout)
        trial = json.loads(self.sh("runs.cli", "show", self.tmp, "narrow", "t-0__u0000", "--json").stdout)
        self.assertEqual(trial["traffic"], {"rows": [{"phase": "Execution", "host": "example.com", "port": 443, "allowed": 0, "refused": 1, "unreachable": 0}],
                                            "notes": ["Later refusals were not recorded"]})
        self.assertNotIn("traffic", doc["trials"][0])                     # a trial's own, read when it is shown
        # with no tier the record still has its heading: a job whose trials alone say what was narrowed, a trial's proxy rows
        loose = standard_job(self.tmp, "loose", [1.0], backend="container", narrowed={"tier": "model", "narrowed": ["web"]})
        os.makedirs(os.path.join(loose, "t-0__u0000", "agent"), exist_ok=True)
        with open(os.path.join(loose, "t-0__u0000", "agent", "egress.log"), "w") as f:
            f.write(json.dumps({"event": "allowed", "host": "pypi.org", "port": 443}) + "\n")
        self.assertIn("  network: narrowed: Public web (1 trial)\n", self.sh("runs.cli", "show", self.tmp, "loose").stdout)
        with open(os.path.join(loose, "t-0__u0000", "result.json")) as f:
            result = json.load(f)
        del result["standard"]["network"]
        with open(os.path.join(loose, "t-0__u0000", "result.json"), "w") as f:
            json.dump(result, f)
        self.assertIn("\n  network:\n    Execution pypi.org:443: allowed 1\n", self.sh("runs.cli", "show", self.tmp, "loose", "t-0__u0000").stdout)
        # a judged run: what its judge's calls came to beside its agent's, as its pages' By role table says them
        judge = [{"status": 200, "model": "j-1", "path": "/chat/completions", "t0": 5.0, "t1": 8.0, "ttft": None, "cost_usd": 0.25,
                  "cost_from": "provider", "reply": {"usage": {"input": 40, "output": 5}}}]
        standard_job(self.tmp, "judged", [1.0, 0.0], cost=0.01, role_calls={"judge": judge})
        doc = json.loads(self.sh("runs.cli", "show", self.tmp, "judged", "--json").stdout)
        self.assertEqual([(r["label"], r["calls"], r["input"], r["output"], r["cost_usd"], r["ttft"], r["duration"]) for r in doc["by_role"]],
                         [("Answering", 2, 20, 4, 0.02, None, None), ("Judge", 2, 80, 10, 0.5, None, 3.0)])
        self.assertEqual(doc["trials"][0]["roles"]["judge"]["cost_usd"], 0.25)
        lines = ("  by role:\n    Answering: {n} call{s} · input {i} · output {o} · cost ${a} · mean TTFT – · mean duration –\n"
                 "    Judge: {n} call{s} · input {j} · output {p} · cost ${c} · mean TTFT – · mean duration 3.00s\n")
        self.assertIn(lines.format(n=2, s="s", i=20, o=4, a="0.0200", j=80, p=10, c="0.5000"), self.sh("runs.cli", "show", self.tmp, "judged").stdout)
        self.assertIn(lines.format(n=1, s="", i=10, o=2, a="0.0100", j=40, p=5, c="0.2500"),
                      self.sh("runs.cli", "show", self.tmp, "judged", "t-0__u0000").stdout)

    def test_a_job_folder_of_several_agents_gives_its_views_as_its_page_does(self):
        job = os.path.join(self.tmp, "pair")
        for path, doc in [("config.json", {"agents": [{"name": "a", "model_name": "m/1"}, {"name": "b", "model_name": "m/2"}]}),
                          ("result.json", {})] + [
                         (f"t__{x}/result.json", {"task_name": "t", "trial_name": f"t__{x}", "agent_info": {"name": x}}) for x in "ab"]:
            os.makedirs(os.path.dirname(os.path.join(job, path)), exist_ok=True)
            with open(os.path.join(job, path), "w", encoding="utf-8") as fh:
                json.dump(doc, fh)
        out = self.sh("runs.cli", "show", self.tmp, "pair")
        self.assertEqual((out.returncode, out.stdout), (0, "pair~a-m-1\npair~b-m-2\n"), out.stderr)
        out = self.sh("runs.cli", "show", self.tmp, "pair", "t__b")
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertTrue(out.stdout.startswith("pair~b-m-2/t__b\n"), out.stdout)
        # the folder as the root, however spelled: the same ids, and the same identity
        for root in (job, job + os.sep, os.path.join(job, ".")):
            self.assertEqual(self.sh("runs.cli", "list", root).stdout, "pair~a-m-1\npair~b-m-2\n", root)
            out = self.sh("runs.cli", "show", root, "pair~a-m-1")
            self.assertEqual(out.returncode, 0, out.stderr)
            self.assertTrue(out.stdout.startswith("pair~a-m-1\n"), out.stdout)
        self.assertEqual({j.uid for root in (job, job + os.sep) for j in parse.load_all([root])},
                         {j.uid for j in parse.load_all([job])})
        self.assertGreaterEqual(int(parse.SCHEMA), 35)                  # a job cached with the empty id is read again
        # a trial of an agent its config does not list: the folder's own job, beside its agents' runs
        os.makedirs(os.path.join(job, "t__z"))
        with open(os.path.join(job, "t__z", "result.json"), "w", encoding="utf-8") as fh:
            json.dump({"task_name": "t", "trial_name": "t__z", "agent_info": {"name": "z"}}, fh)
        out = self.sh("runs.cli", "show", self.tmp, "pair")
        self.assertTrue(out.stdout.startswith("pair\n  runs of its setups: pair~a-m-1, pair~b-m-2\n"), out.stdout)
        self.assertTrue(self.sh("runs.cli", "show", self.tmp, "pair", "t__z").stdout.startswith("pair/t__z\n"))
        self.assertTrue(self.sh("runs.cli", "show", self.tmp, "pair", "t__a").stdout.startswith("pair~a-m-1/t__a\n"))

    def _harbor(self, name, agents, trials, started):
        for path, doc in [("config.json", {"agents": [{"name": a, "model_name": m} for a, m in agents]}),
                          ("result.json", {"started_at": started})] + [
                         (f"{t}/result.json", {"task_name": "t", "trial_name": t, "agent_info": {"name": a}}) for t, a in trials]:
            os.makedirs(os.path.dirname(os.path.join(self.tmp, name, path)), exist_ok=True)
            with open(os.path.join(self.tmp, name, path), "w", encoding="utf-8") as fh:
                json.dump(doc, fh)

    def test_a_root_through_a_link_then_up_lists_the_job_it_reaches(self):
        # `empty/via` links to `real/pair/child`: `empty/via/../nested` is `real/pair/nested`, not `empty/nested`
        self._harbor("real/pair/nested", [("a", "m/1")], [("a__t", "a")], "2026-01-01T00:00:00+00:00")
        os.makedirs(os.path.join(self.tmp, "real", "pair", "child"))
        os.makedirs(os.path.join(self.tmp, "empty"))
        os.symlink(os.path.join(self.tmp, "real", "pair", "child"), os.path.join(self.tmp, "empty", "via"))
        for root in ("empty/via/../nested", "empty/via/.."):
            out = self.sh("runs.cli", "list", os.path.join(self.tmp, root))
            self.assertEqual((out.returncode, out.stdout), (0, "nested\n"), (root, out.stderr))

    def test_a_job_root_through_a_link_then_up_is_the_job_it_reaches_under_that_job_s_name(self):
        # `local/via` links to `pair/child`, both jobs: `local/via/..` is `pair`; `local/via/../link` keeps `link`'s name
        self._harbor("local", [("x", "m/9")], [("x__t", "x")], "2026-01-01T00:00:00+00:00")
        self._harbor("pair", [("a", "m/1"), ("b", "m/2")], [("a__t", "a"), ("b__t", "b")], "2026-01-01T00:00:00+00:00")
        self._harbor("realjob", [("c", "m/3")], [("c__t", "c")], "2026-01-01T00:00:00+00:00")
        os.makedirs(os.path.join(self.tmp, "pair", "child"))
        os.symlink(os.path.join(self.tmp, "pair", "child"), os.path.join(self.tmp, "local", "via"))
        uids = lambda root: [(j.job_id, j.uid) for j in parse.load_all([root])]
        for root in ("local/via/..", "local/via/../"):
            root = os.path.join(self.tmp, root)
            self.assertEqual(self.sh("runs.cli", "list", root).stdout, "pair~a-m-1\npair~b-m-2\n")
            out = self.sh("runs.cli", "show", root, "pair~a-m-1")
            self.assertEqual(out.returncode, 0, out.stderr)
            self.assertTrue(out.stdout.startswith("pair~a-m-1\n"), out.stdout)
            self.assertEqual(uids(root), uids(os.path.join(self.tmp, "pair")))
        os.symlink(os.path.join(self.tmp, "realjob"), os.path.join(self.tmp, "pair", "link"))
        os.makedirs(os.path.join(self.tmp, "realjob", "child"))
        for root in ("local/via/../link", "local/via/../link/child/.."):          # a `..` that reaches its lexical parent keeps `link`
            self.assertEqual(uids(os.path.join(self.tmp, root)), uids(os.path.join(self.tmp, "pair", "link")), root)
        self.assertEqual(uids(os.path.join(self.tmp, "local", "via", "..", "missing", "..", "link")), [])   # no `missing`: no job

    def test_a_view_id_a_newer_folder_also_holds_opens_what_the_page_opens(self):
        # the page takes the first job of an id in the order the folders are found, not the newest
        self._harbor("duo", [("a", "m/1"), ("b", "m/2")], [("a__t", "a"), ("b__t", "b")], "2026-01-01T00:00:00+00:00")
        self._harbor("duo~a-m-1", [("x", "m/9")], [("x__t", "x")], "2026-02-01T00:00:00+00:00")
        out = self.sh("runs.cli", "show", self.tmp, "duo")
        self.assertEqual((out.returncode, out.stdout), (0, "duo~a-m-1\nduo~b-m-2\n"), out.stderr)
        out = self.sh("runs.cli", "show", self.tmp, "duo", "a__t")
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertTrue(out.stdout.startswith("duo~a-m-1/a__t\n"), out.stdout)
        self.assertEqual(self.sh("runs.cli", "list", self.tmp).stdout.split(), ["duo~a-m-1", "duo~a-m-1", "duo~b-m-2"])

    def test_a_trial_no_run_of_the_folder_opens_is_named_with_the_folder(self):
        self._harbor("duo", [("a", "m/1"), ("b", "m/2")], [("a__t", "a"), ("b__t", "b")], "2026-01-01T00:00:00+00:00")
        out = self.sh("runs.cli", "show", self.tmp, "duo", "nope")
        self.assertEqual(out.returncode, 3)
        self.assertTrue(out.stderr.startswith("cannot resolve trial 'nope' in job folder 'duo' under "), out.stderr)


# The trial view, the comparison and the workspace list. Same table, same rules:
# help with the exit codes, --json on stdout alone, 3 for what is not
# there, no credential on either stream, and nothing written by a read.

TRIAL_1 = "some-trial"                                # any name: a usage error comes first


def workspace_home(root: str, roots, label: str = "Failed jobs") -> tuple:
    """A workspaces home holding one workspace opened over *roots*, its
    parse cache filled the way the app fills it. (home, workspace)."""
    home = os.path.join(root, "workspaces")
    ws = workspace.create(home, [str(r) for r in roots], label)
    workspace.load_jobs(ws, ws.roots)
    return home, ws


class TrialShow(Scratch):
    """`runs.cli show <root> <job> <trial>`: the trial page from the shell."""

    def test_a_trial_without_a_trajectory_shows_its_exception_and_never_the_credential(self):
        errored_job(self.tmp)
        with open(os.path.join(self.tmp, "errored-job", "task-a__x1", "result.json")) as fh:
            self.assertIn(SECRET, fh.read())
        out = self.sh("runs.cli", "show", self.tmp, "errored-job", "task-a__x1")
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertNotIn(SECRET, out.stdout + out.stderr)
        self.assertIn("exception: ApiError: 401 for api_key=[REDACTED]", out.stdout)
        self.assertIn("evidence: trajectory absent · trace absent · reward absent", out.stdout)
        self.assertNotIn("steps:", out.stdout)
        out = self.sh("runs.cli", "show", self.tmp, "errored-job", "task-a__x1", "--json")
        self.assertNotIn(SECRET, out.stdout + out.stderr)
        doc = json.loads(out.stdout)
        self.assertEqual(doc["trial"]["exception_message"], "401 for api_key=[REDACTED]")
        self.assertIsNone(doc["trajectory"])
        self.assertEqual(doc["steps"], [])

    def test_the_usage_line_says_the_reasoning_tokens_its_trajectory_counts_among_the_output(self):
        agent = os.path.join(errored_job(self.tmp), "task-a__x1", "agent")
        os.makedirs(agent)
        with open(os.path.join(agent, "trajectory.json"), "w", encoding="utf-8") as fh:
            json.dump({"schema_version": "ATIF-v1.6", "steps": [{"step_id": 1, "source": "agent", "message": "ok"}],
                       "final_metrics": {"extra": {"total_reasoning_tokens": 7}}}, fh)
        out = self.sh("runs.cli", "show", self.tmp, "errored-job", "task-a__x1")
        self.assertIn(" (reasoning 7) · cost", out.stdout)

    def test_a_credential_in_the_trajectory_is_redacted_on_the_way_out(self):
        # a synthetic trajectory whose message, tool name, target and
        # observation each carry the credential: the reader redacts every
        # string it keeps, and the document keeps no other
        job = errored_job(self.tmp)
        agent = os.path.join(job, "task-a__x1", "agent")
        os.makedirs(agent)
        with open(os.path.join(agent, "trajectory.json"), "w", encoding="utf-8") as fh:
            json.dump({"schema_version": "ATIF-v1.5", "steps": [
                {"step_id": 1, "source": "user", "message": f"use {SECRET}"},
                {"step_id": 2, "source": "agent", "message": "(tool use)",
                 "tool_calls": [{"tool_call_id": "c1", "function_name": f"Bash {SECRET}",
                                 "arguments": {"command": f"curl -H 'x: {SECRET}'"}}],
                 "observation": {"results": [{"source_call_id": "c1", "content": f"leaked {SECRET}"}]}},
            ]}, fh)
        for args in (["show", self.tmp, "errored-job", "task-a__x1"],
                     ["show", self.tmp, "errored-job", "task-a__x1", "--json"]):
            with self.subTest(args=args):
                out = self.sh("runs.cli", *args)
                self.assertEqual(out.returncode, 0, out.stderr)
                self.assertNotIn(SECRET, out.stdout + out.stderr)
                self.assertIn("[REDACTED]", out.stdout)


class Workspaces(Scratch):
    """`workspace_cli list`: the workspaces table, from the shell."""

    def test_the_home_is_workspaces_dir_when_not_named(self):
        home, ws = workspace_home(self.tmp, [JOBS])
        out = self.sh("workspace_cli", "list", env={"WORKSPACES_DIR": home})
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertIn(ws.name, out.stdout)
        kept = os.path.join(ws.imports_dir, "kept"); os.makedirs(kept)
        ws.job_roots = [kept]; workspace.save(ws)                  # a conversion kept from before: listed with the roots
        self.assertIn(f"root {kept}", self.sh("workspace_cli", "list", env={"WORKSPACES_DIR": home}).stdout)
        # The per-user location is independent of cwd; use an empty profile.
        profile = os.path.join(self.tmp, "empty-profile")
        out = self.sh("workspace_cli", "list", env={"WORKSPACES_DIR": "", "NULLIUS_HOME": profile})
        self.assertEqual(out.returncode, 3)
        self.assertIn("no such directory: " + paths.workspaces_dir({"NULLIUS_HOME": profile}), out.stderr)
        self.assertCwdUntouched()

    def test_listing_opens_nothing_writes_nothing_and_prints_no_credential(self):
        # a workspace whose cached job carries the credential in its exception:
        # the cache holds the redacted message (parse redacts on the way in),
        # and the listing prints ids and counts, never a record
        errored_job(self.tmp)
        home, ws = workspace_home(self.tmp, [self.tmp], "Errored")
        errored_job(self.tmp, "errored-since")                         # one its cache does not hold: read, not kept
        with open(os.path.join(errored_job(self.tmp, "two-agents"), "config.json"), "w", encoding="utf-8") as fh:
            json.dump({"agents": [{"name": a, "model_name": "local/m"} for a in ("agent-x", "agent-y")]}, fh)   # and a trial of neither: 3 runs
        runs = tempfile.mkdtemp(prefix="nullius-runs-"); self.addCleanup(shutil.rmtree, runs, True)
        left = execution.Execution(execution.Plan(name="left", script="true", jobs=[{"name": "left-a"}]), root=runs)
        left._pending = {"job": "left-a", "from": 0, "said": [["  ✓ left-a · task-1 · resolved", 40]]}
        left._save()                                    # lines a Nullius gone meanwhile left: the next one settles them
        before = snapshot(home), snapshot(runs)
        no_socket = patch.object(socket, "socket", side_effect=AssertionError("socket opened"))
        here = os.getcwd()
        os.chdir(self.cwd)
        try:
            with no_socket, patch.dict(os.environ, {"RUNS_DIR": runs}), \
                    patch.object(execution.Execution, "_credentials", side_effect=AssertionError("a key read")), \
                    patch.object(workspace, "touch", side_effect=AssertionError("opened")), \
                    patch.object(workspace, "save", side_effect=AssertionError("saved")):
                for argv in (["list", "--home", home], ["list", "--home", home, "--json"]):
                    with redirect_stdout(io.StringIO()) as so, redirect_stderr(io.StringIO()) as se:
                        self.assertEqual(workspace_cli.main(argv), 0)
                    self.assertNotIn(SECRET, so.getvalue() + se.getvalue())
                    self.assertIn("errored-job", so.getvalue())
                listed = json.loads(so.getvalue())[0]
                self.assertEqual((listed["runs"], listed["checks"]), (5, 0))             # the ones not cached counted too
        finally:
            os.chdir(here)
        self.assertEqual((snapshot(home), snapshot(runs)), before)
        self.assertEqual(ws.opened, workspace.load(home, ws.name).opened)
        self.assertCwdUntouched()


class CompareScoredRuns(unittest.TestCase):
    """A benchmark that scores (an F1) and gives no pass or fail: the CLI
    carries the mean score, over the planned trials too for whole runs, its
    breakdown and each task's score, as the page's rows do, and counts
    nothing as solved."""

    def runs(self, cohort="whole"):
        from datetime import datetime, timedelta
        from nullius.compare import comparison

        def scored(task, groups):
            n = sum(c for _, c in groups.values())
            return parse.Trial(
                job_id="run", dir="/unused", task_name=task, trial_name=task, task_base=task,
                source="locomo10", model_name="model", outcome="scored", reward=None,
                exception_type="", exception_message="", patch_exists=None, patch_applied=None,
                f2p_pass=0, f2p_fail=0, p2p_pass=0, p2p_fail=0, n_input_tokens=100,
                n_output_tokens=10, n_cache_tokens=0, cost_usd=None, dur_total=60, dur_env=0,
                dur_agent_setup=0, dur_agent=60, dur_verifier=0,
                score=sum(s for s, _ in groups.values()) / n, n_parts=n,
                part_groups={g: list(v) for g, v in groups.items()}, parts_by="category")

        def job(job_id, groups):
            start = datetime(2026, 9, 1)
            return parse.Job(job_id=job_id, dir="/unused", model_name="model", dataset="locomo10",
                             n_tasks=2, started_at=start, finished_at=start + timedelta(minutes=10),
                             trials=[scored("conv-26", groups)], agent_name="reader")

        a, b = job("a", {"1": (3.0, 4), "2": (1.0, 4)}), job("b", {"1": (2.0, 4), "2": (3.0, 4)})
        return comparison.build(tuple(comparison.SelectedRun(comparison.RunRef("ws", j.job_id), j, "ws")
                                      for j in (a, b)), cohort)

    def test_the_document_carries_the_scores(self):
        from nullius.compare import cli as compare_cli
        doc = compare_cli.document(self.runs())
        totals = [c["totals"] for c in doc["runs"]]
        self.assertEqual([t["mean_score"] for t in totals], [0.5, 0.625])
        self.assertEqual([[(g["group"], g["mean"]) for g in t["score_by_group"]] for t in totals],
                         [[("1", 0.75), ("2", 0.25)], [("1", 0.5), ("2", 0.75)]])
        self.assertTrue(all(t["scored_only"] for t in totals))
        self.assertEqual(doc["tasks"][0]["scores"], [0.5, 0.625])
        self.assertEqual([t["mean_score_planned"] for t in totals], [0.25, 0.3125])     # two planned, one ran
        self.assertNotIn("mean_score_planned", compare_cli.document(self.runs("matched"))["runs"][0]["totals"])

    def test_the_table_prints_the_score_rows_and_nothing_solved(self):
        from nullius.compare import cli as compare_cli
        out = io.StringIO()
        with redirect_stdout(out):
            compare_cli._print(self.runs())
        text = out.getvalue()
        self.assertRegex(text, r"(?m)^  Mean score\s+0\.50\s+0\.62\n  Mean over planned\s+0\.25\s+0\.31\n  Category 1\s")
        self.assertRegex(text, r"(?m)^  Category 1\s+0\.75\s+0\.50$")
        self.assertRegex(text, r"(?m)^  Category 2\s+0\.25\s+0\.75$")
        self.assertRegex(text, r"(?m)^  Solved\s+–\s+–$")
        self.assertIn("scored 0.50", text)
        self.assertNotIn("Wheel", text)                                       # no run installed one
        view = self.runs()
        view.jobs[0].identity["wheels"] = [{"path": "dist/bot-1-py3-none-any.whl", "sha256": "ab" * 32}]
        self.assertEqual([c["wheels"] for c in compare_cli.document(view)["runs"]], [view.jobs[0].identity["wheels"], []])
        out = io.StringIO()
        with redirect_stdout(out):
            compare_cli._print(view)
        self.assertRegex(out.getvalue(), r"(?m)^  Model\s.*\n  Wheel\s+abababababab\s+–$")      # each run's build, as the page's row


class CompareCounts(unittest.TestCase):
    """Broke tests counts, 0 included, only where the benchmark reads held tests; Infra errors always: the page's rows."""

    def test_broke_tests_and_infra_errors_read_as_the_page_reads_them(self):
        from nullius.compare import comparison
        from tests.test_comparison import job, selected, trial
        view = comparison.build(selected(job([trial("a", p2p_pass=3)], job_id="reads"), job([trial("a")], job_id="silent")))
        self.assertEqual([(c["totals"]["n_infra"], c["totals"]["n_regressions"]) for c in compare_cli.document(view)["runs"]],
                         [(0, 0), (0, None)])
        out = io.StringIO()
        with redirect_stdout(out):
            compare_cli._print(view)
        self.assertRegex(out.getvalue(), r"(?m)^  Infra errors\s+0\s+0$")
        self.assertRegex(out.getvalue(), r"(?m)^  Broke tests\s+0\s+–$")

    def test_the_latency_rows_are_over_the_calls_of_the_trials_compared(self):
        from nullius.compare import comparison
        from tests.test_comparison import job, selected, timed, trial
        tmp = tempfile.mkdtemp(prefix="nullius-compare-latency-")
        self.addCleanup(shutil.rmtree, tmp, True)
        kept = lambda name, firsts: timed(os.path.join(tmp, name), firsts)
        slow = job([trial("a", dir=kept("slow-a", (0.2, 0.4))), trial("b", dir=kept("slow-b", (3.0,)))], job_id="slow")
        fast = job([trial("a", dir=kept("fast-a", (0.1,)))], job_id="fast")
        whole, matched = (comparison.build(selected(slow, fast), cohort) for cohort in ("whole", "matched"))
        p50 = lambda view: [c["totals"]["ttft_p50"] for c in compare_cli.document(view)["runs"]]
        self.assertEqual((p50(whole), p50(matched)), ([0.4, 0.1], [0.3, 0.1]))      # task b's call leaves with its trial
        out = io.StringIO()
        with redirect_stdout(out):
            compare_cli._print(matched)
        self.assertRegex(out.getvalue(), r"(?m)^  TTFT p50\s+300\.00ms\s+100\.00ms$")
        self.assertRegex(out.getvalue(), r"(?m)^  Duration p99\s+2\.00s\s+2\.00s$")
        self.assertNotIn("TPOT", out.getvalue())                                      # no call measured it: no row


if __name__ == "__main__":
    unittest.main()
