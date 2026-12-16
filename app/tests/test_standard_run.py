"""A whole run, against the fakes: units set up, driven and scored, and the
job read back by the same parser every page uses - outcomes, tokens,
trajectories. No key, no network: the provider is a local fake endpoint."""
from __future__ import annotations

import json
import re
import os
import shutil
import subprocess
import tempfile
import threading
import time
import types
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from contextlib import contextmanager
from datetime import datetime
from unittest import mock

from nullius import progress
from nullius.runs import classify, live, parse
from nullius.standard.backends import container
from nullius.standard.calls import ledger, relay
from nullius.standard.contract import definitions
from nullius.standard.protocols import acp, cli, jsonl
from nullius.standard.requirements import install
from nullius.standard.runner import pace as pacing, run

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures", "standard", "catalogue")
# A conversation whose user a model plays: it opens, speaks once more, then is done.
CHAT_DRIVER = '''import json, sys, urllib.request
from nullius.standard.protocols.jsonl import serve
ROUTES = []
def ask(sim, text):
    ROUTES.append(sim["model"])
    req = urllib.request.Request(sim["base_url"] + "/chat/completions", headers={"Content-Type": "application/json"},
                                 data=json.dumps({"model": sim["model"], "messages": [{"role": "user", "content": text}]}).encode())
    return json.load(urllib.request.urlopen(req))["choices"][0]["message"]["content"]
def turn(unit, dir, transcript, simulator=None):
    if not transcript:
        return {"message": ask(simulator, "open")}
    if sum(1 for t in transcript if t["role"] == "user") >= 2:
        return {"done": True}
    return {"message": ask(simulator, "more")}
serve({"units": lambda dataset: {"units": ["a", "b"]}, "setup": lambda unit, dir: {"prompt": "intro"}, "turn": turn,
       "score": lambda unit, dir, transcript, answer: {"reward": 1.0, "passed": True,
                 "detail": {"said": [t["text"] for t in transcript if t["role"] == "agent"], "routes": ROUTES}}})
'''

SLOW_CHAT_DRIVER = '''import time
from nullius.standard.protocols.jsonl import serve
def turn(unit, dir, transcript):
    time.sleep(0.6)                          # each reply quick, the user slow: the conversation never ends by itself
    return {"message": "more"}
serve({"units": lambda dataset: {"units": ["a"]}, "setup": lambda unit, dir: {"prompt": "intro"}, "turn": turn,
       "score": lambda unit, dir, transcript, answer: {"reward": 1.0, "passed": True, "detail": {}}})
'''

CALLING_CHAT_DRIVER = '''from nullius.standard.protocols.jsonl import serve
def turn(unit, dir, transcript):
    if sum(1 for t in transcript if t["role"] == "user") >= 4:
        return {"done": True}
    return {"message": "swallow more"}           # each turn, one model call of the agent's
serve({"units": lambda dataset: {"units": ["a", "b"]}, "setup": lambda unit, dir: {"prompt": "swallow hi"}, "turn": turn,
       "score": lambda unit, dir, transcript, answer: {"reward": 1.0, "passed": True, "detail": {}}})
'''

JUDGED_DRIVER = '''import json, urllib.request
from nullius.standard.protocols.jsonl import serve
def score(unit, dir, transcript, answer, judge=None):
    req = urllib.request.Request(judge["base_url"] + "/chat/completions", headers={"Content-Type": "application/json"},
                                 data=json.dumps({"model": judge["model"], "messages": [{"role": "user", "content": answer or "x"}]}).encode())
    urllib.request.urlopen(req)
    return {"reward": 1.0, "passed": True, "detail": {}}
serve({"units": lambda dataset: {"units": ["a"]}, "setup": lambda unit, dir: {"prompt": "hi"}, "score": score})
'''

CWD_DRIVER = '''import os
from nullius.standard.protocols.jsonl import serve
def setup(unit, dir):
    os.makedirs("data", exist_ok=True)
    open(os.path.join("data", ".cache"), "w").write("x")
    return {"prompt": "hi"}
serve({"units": lambda dataset: {"units": ["a"]}, "setup": setup,
       "score": lambda unit, dir, transcript, answer: {"reward": 1.0, "passed": True, "detail": {}}})
'''

CALLING_DRIVER = '''from nullius.standard.protocols.jsonl import serve
serve({"units": lambda dataset: {"units": [f"m{i}" for i in range(8)]}, "setup": lambda unit, dir: {"prompt": "model hi"},
       "score": lambda unit, dir, transcript, answer: {"reward": 1.0, "passed": True, "detail": {}}})
'''


# the same, one unit asking far more than the others: its prompt is three thousand characters
UNEVEN_DRIVER = CALLING_DRIVER.replace('{"prompt": "model hi"}', '{"prompt": "model " + ("x" * 3000 if unit == "m5" else "hi")}')
# the same, m5's agent taking its refused call in its stride and ending its turn; each score leaves a mark in the workspace
SWALLOWING_DRIVER = (UNEVEN_DRIVER.replace('"model " + ("x" * 3000', '("swallow " if unit == "m5" else "model ") + ("x" * 3000')
                     .replace("from nullius.standard.protocols.jsonl import serve", "import os\nfrom nullius.standard.protocols.jsonl import serve")
                     .replace('"score": lambda unit, dir, transcript, answer: {',
                              '"score": lambda unit, dir, transcript, answer: open(os.path.join(dir, "scored"), "w").close() or {'))
# one unit whose agent takes a refused call in its stride and ends its turn, and whose answer fails
GAVE_UP_DRIVER = '''from nullius.standard.protocols.jsonl import serve
serve({"units": lambda dataset: {"units": ["s"]}, "setup": lambda unit, dir: {"prompt": "swallow hi"},
       "score": lambda unit, dir, transcript, answer: {"reward": 0.0, "passed": False, "detail": {}}})
'''
# a unit whose setup keeps a progress file in the trial and names it, and whose agent calls its model once
PROGRESS_DRIVER = '''import json, os
from nullius.standard.protocols.jsonl import serve
def setup(unit, dir):
    work = os.path.join(os.path.dirname(dir), ".work", "count")
    os.makedirs(work, exist_ok=True)
    with open(os.path.join(work, "progress.json"), "w") as f:
        json.dump({"steps": 2, "steps_limit": 9, "ended": "", "open": 0}, f)
    return {"prompt": "model hi", "progress": os.path.join(".work", "count", "progress.json")}
serve({"units": lambda dataset: {"units": ["p"]}, "setup": setup,
       "score": lambda unit, dir, transcript, answer: {"reward": 1.0, "passed": True, "detail": {}}})
'''


class Echo(BaseHTTPRequestHandler):
    """A model that says back the last message, and counts its tokens."""
    status = 200
    refused = None          # a model that gets the rate limit while every other is answered
    limited = 0             # how many calls, from now, get the rate limit before the model answers again
    retry_after = None      # what a refused call says of when to call again (Retry-After), when it says
    listed = None           # the models GET /models lists; None: no list, as a provider without one
    message = "Rate limit reached for requests"     # what a refused call says

    def do_GET(self):
        if Echo.listed is None or not self.path.endswith("/models"):
            self.send_response(404)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        out = json.dumps({"data": [{"id": m} for m in Echo.listed]}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(out)))
        self.end_headers()
        self.wfile.write(out)

    def log_message(self, *a):
        pass

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        limited = Echo.limited > 0
        Echo.limited -= limited
        if Echo.status != 200 or body.get("model") == Echo.refused or limited:
            out = json.dumps({"error": {"message": Echo.message}}).encode()
            self.send_response(Echo.status if Echo.status != 200 else 429)
            if Echo.retry_after is not None:
                self.send_header("Retry-After", Echo.retry_after)
        else:
            said = body["messages"][-1]["content"]
            out = json.dumps({"choices": [{"message": {"role": "assistant", "content": "you said: " + said}}],
                              "usage": {"prompt_tokens": 11, "completion_tokens": 3}}).encode()
            self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(out)))
        self.end_headers()
        self.wfile.write(out)


class RunTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.up = ThreadingHTTPServer(("127.0.0.1", 0), Echo)
        threading.Thread(target=cls.up.serve_forever, daemon=True).start()
        cls.env = {"MODEL_API_URL": f"http://127.0.0.1:{cls.up.server_address[1]}/v1", "MODEL_API_KEY": "sk-real"}

    @classmethod
    def tearDownClass(cls):
        cls.up.shutdown()

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self._home = install.HOME
        install.HOME = os.path.join(self.tmp, "home")
        Echo.status, Echo.refused, Echo.limited, Echo.retry_after, Echo.listed = 200, None, 0, None, None
        self.addCleanup(setattr, pacing, "FIRST", pacing.FIRST)
        pacing.FIRST = 0.5                       # a rate-limited unit's pause, short enough for a test

    def tearDown(self):
        install.HOME = self._home
        shutil.rmtree(self.tmp, ignore_errors=True)

    def go(self, bench, other, **kw):
        b = definitions.get("benchmark", bench, ROOT)
        if kw.get("dataset") == "responding":
            b = dict(b, datasets=[{"id": "responding", "units": 3}])
        o = definitions.get("agent", other, ROOT) or definitions.get("module", other, ROOT)
        return run.run(b, o, model="m-1", provider="custom", jobs_root=self.tmp, concurrency=2, env=self.env,
                       say=lambda s: None, unsandboxed=True, **kw)

    def outcomes(self, job_dir):
        j = parse.parse_job(job_dir)
        return {t.trial_name.split("__")[0]: t for t in j.trials}, j

    def windows(self, job_dir, starts):
        """The phases one trial recorded as (start, end) seconds, its ``result.json`` whole, and what the
        live feed was told of it: the phases in order and its end's durations."""
        trial = [d for d in os.listdir(job_dir) if d.startswith(starts)][0]
        with open(os.path.join(job_dir, trial, "result.json")) as f:
            res = json.load(f)
        at = lambda key: tuple(datetime.fromisoformat(res[key][k]).timestamp() for k in ("started_at", "finished_at")) if res.get(key) else None
        with open(os.path.join(job_dir, "events.jsonl")) as f:
            mine = [e for e in map(json.loads, f) if e.get("trial") == trial]
        return ({k: at(k) for k in ("environment_setup", "agent_setup", "agent_execution", "verifier")}, res,
                [e["phase"] for e in mine if e["event"] == "trial.phase"], next(e for e in mine if e["event"] == "trial.end")["durations"])

    def assert_no_key(self, job_dir):
        for root, _, files in os.walk(job_dir):
            for n in files:
                with open(os.path.join(root, n), errors="replace") as f:
                    self.assertNotIn("sk-real", f.read(), os.path.join(root, n))

    def assert_unit_relays(self, job_dir):
        trials = [d for d in os.listdir(job_dir) if "__u" in d]
        for t in trials:
            tag = t.rsplit("__", 1)[1]
            self.assertEqual([n for n in os.listdir(os.path.join(job_dir, t, ".work", "relay")) if n.endswith(".jsonl")],
                             [tag + ".jsonl"] if t.startswith("model__") else [], t)
        self.assertFalse(os.path.exists(os.path.join(job_dir, ".work", "relay")))      # no relay shared by the run

    def test_a_stopped_run_starts_no_queued_unit_and_still_writes_its_result(self):
        """Stop is a SystemExit in the CLI (cli._exit_on_term): the units not
        begun stay unbegun and Run.start's cleanup writes the job's result."""
        seen = []
        def unit(self_, i, u, r):
            seen.append(u)
            raise SystemExit(143)
        b, o = definitions.get("benchmark", "fakebench", ROOT), definitions.get("agent", "fake", ROOT)
        with mock.patch.object(run.Run, "unit", unit), self.assertRaises(SystemExit):
            run.run(b, o, model="m-1", provider="custom", jobs_root=self.tmp, concurrency=1, env=self.env,
                    say=lambda s: None, unsandboxed=True)
        self.assertEqual(len(seen), 1)
        jobs = [d for d in os.listdir(self.tmp) if os.path.isfile(os.path.join(self.tmp, d, "result.json"))]
        self.assertEqual(len(jobs), 1)

    def test_an_endpoint_that_refuses_the_key_stops_the_run_and_fails_it(self):
        """A wrong key stops at the first refusal, before queued units start."""
        here = os.path.join(self.tmp, "calling")
        os.makedirs(here)
        with open(os.path.join(here, "driver.py"), "w") as f:
            f.write(CALLING_DRIVER)
        b = dict(definitions.get("benchmark", "fakebench", ROOT), _here=here, driver={"command": ["python3", "{here}/driver.py"]})
        o = definitions.get("agent", "fake", ROOT)
        Echo.status = 401
        said = []
        job_dir, failed = run.run_and_report(b, o, model="m-1", provider="custom", jobs_root=self.tmp, concurrency=1,
                                             env=self.env, say=said.append, unsandboxed=True)
        trials = parse.parse_job(job_dir).trials
        self.assertTrue(failed)
        self.assertEqual(len(trials), 1)                                  # of eight units
        self.assertTrue(all(t.exception_type == "AgentAuthenticationError" for t in trials))
        self.assertTrue(any(s.startswith("stopped: u0000: the model endpoint rejected") for s in said), said)
        Echo.status = 200
        job_dir, failed = run.run_and_report(b, o, model="m-1", provider="custom", jobs_root=self.tmp, concurrency=1, env=self.env,
                                             say=lambda s: None, unsandboxed=True, name="answered")
        self.assertFalse(failed)

    def test_a_model_whose_context_the_first_call_overflows_stops_the_run(self):
        """The prompt and tools alone overflow the model's window: every unit ends the same way, as with a wrong key.
        An overflow after an answered call is the unit's own, and the run goes on."""
        here = os.path.join(self.tmp, "calling")
        os.makedirs(here)
        with open(os.path.join(here, "driver.py"), "w") as f:
            f.write(CALLING_DRIVER)
        b = dict(definitions.get("benchmark", "fakebench", ROOT), _here=here, driver={"command": ["python3", "{here}/driver.py"]})
        o = definitions.get("agent", "fake", ROOT)
        Echo.status, Echo.message = 400, "Upstream error from DeepInfra: Requested input length 37271 exceeds maximum input length 32767"
        self.addCleanup(setattr, Echo, "message", Echo.message)
        self.addCleanup(setattr, Echo, "status", 200)
        said = []
        job_dir, failed = run.run_and_report(b, o, model="m-1", provider="custom", jobs_root=self.tmp, concurrency=1,
                                             env=self.env, say=said.append, unsandboxed=True)
        trials = parse.parse_job(job_dir).trials
        self.assertTrue(failed)
        self.assertEqual([t.exception_type for t in trials], [relay.CONTEXT_ERROR] * run.REFUSED_IN_A_ROW)
        self.assertTrue(any(s.startswith("stopped: the agent's first call was longer than the model's context window in 3 units")
                            for s in said), said)
        r = types.SimpleNamespace(_halt=threading.Event(), _said=threading.Lock(), _refused=[], halted=None)
        answered = [{"status": 200, "t0": 1}, {"status": 400, "t0": 2}]
        for _ in range(run.REFUSED_IN_A_ROW):
            run.Run.note_refusal(r, (relay.CONTEXT_ERROR, "x"), answered)
        self.assertIsNone(r.halted)

    def test_an_unexpected_error_in_a_unit_is_that_units_alone(self):
        """A missing agent binary (OSError), a driver reply without its
        prompt (KeyError) or a score whose reward is not a number is written
        as that unit's error; the others run."""
        real, asked = run.Run.drive_agent, jsonl.Proc.request

        def drive(self_, unit, *a, **kw):
            if unit == "good":
                raise FileNotFoundError(2, "No such file or directory", "agent-acp")
            return real(self_, unit, *a, **kw)

        def request(self_, op, *a, **kw):
            said = asked(self_, op, *a, **kw)
            return dict(said, reward="n/a") if op == "score" and kw.get("unit") == "model" else said
        with mock.patch.object(run.Run, "drive_agent", drive), mock.patch.object(jsonl.Proc, "request", request):
            job_dir = self.go("fakebench", "fake", dataset="responding")
        by_unit, j = self.outcomes(job_dir)
        self.assertEqual(sorted(by_unit), ["good", "model", "wrong"])           # every unit written
        self.assertEqual(by_unit["good"].exception_type, "FileNotFoundError")
        self.assertIn("agent-acp", by_unit["good"].exception_message)
        self.assertEqual(by_unit["model"].exception_type, "VerifierError")
        self.assertIn('score: the reward is not a number: "n/a"', by_unit["model"].exception_message)
        self.assertEqual(by_unit["wrong"].exception_type, "")

    def test_internet_is_a_boolean_task_policy_only_in_an_own_image(self):
        b = definitions.get("benchmark", "fakebench", ROOT)
        o = definitions.get("agent", "fake", ROOT)
        for value, own in ((True, False), (False, False), ("true", True), (1, True), (None, True)):
            with self.subTest(value=value, own=own), mock.patch.object(run.Run, "unit_environment", return_value=("task", {"image": "own"} if own else {})), \
                    mock.patch.object(run.Run, "not_run", return_value=None), mock.patch.object(run.Run, "own_box") as box:
                driver = mock.Mock()
                driver.request.side_effect = lambda op, **kw: {"units": ["one"]} if op == "units" else {"internet": value}
                with mock.patch.object(run.Run, "driver", return_value=driver):
                    path = run.run(b, o, model="m", provider="custom", jobs_root=self.tmp, env=self.env,
                                   say=lambda s: None, unsandboxed=True, name=f"internet-{own}-{value}")
                trials, _ = self.outcomes(path)
                self.assertEqual(trials["one"].exception_type, "EnvironmentSetupError")
                self.assertIn("internet", trials["one"].exception_message)
                box.assert_not_called()

    def test_a_unit_still_running_when_the_run_is_stopped_ends_cancelled(self):
        """Stop ends a unit's agent and relay under it, which is no failure of the environment's."""
        import signal
        real = run.Run.drive_agent

        def drive(self_, unit, *a, **kw):
            if unit == "good":
                os.kill(os.getpid(), signal.SIGINT)          # the Stop, while this unit runs
                self_._stopped.wait(10)                      # taken by the main thread, however loaded the machine
                raise container.Unavailable("the unit's relay: no public port published")
            return real(self_, unit, *a, **kw)
        with mock.patch.object(run.Run, "drive_agent", drive), self.assertRaises(KeyboardInterrupt):
            self.go("fakebench", "fake", dataset="responding", name="stopped")
        with open(os.path.join(self.tmp, "stopped", [d for d in os.listdir(os.path.join(self.tmp, "stopped")) if d.startswith("good__")][0], "result.json")) as f:
            info = json.load(f)["exception_info"]
        self.assertEqual(info["exception_type"], "CancelledError")
        self.assertIn("stopped before this unit ended", info["exception_message"])
        self.assertEqual(classify.from_verdict(info["exception_type"], None), classify.CANCELLED)   # charged to no one
        with open(os.path.join(self.tmp, "stopped", run.live_feed.FEED)) as f:
            ends = [e for e in map(json.loads, f) if e.get("event") == "trial.end" and e.get("task") == "good"]
        self.assertEqual([e.get("outcome") for e in ends], ["cancelled"])         # the live board's word for it

    def test_a_completed_score_is_not_relabelled_cancelled_during_cleanup(self):
        real = run.Run.judge
        def judge(self_, *args):
            # Set Stop after the scorer replied, while the unit closes its relay.
            rl = args[0]
            stop = rl.stop
            def finish():
                stop()
                self_._stopped.set()
            rl.stop = finish
            return real(self_, *args)
        with mock.patch.object(run.Run, "judge", judge):
            directory = self.go("fakebench", "fake", dataset="responding")
        trials = parse.parse_job(directory).trials
        self.assertTrue(trials)
        self.assertTrue(all(t.exception_type != "CancelledError" for t in trials if t.reward is not None))
        self.assertTrue(any(t.reward is not None for t in trials))

    def test_a_term_runs_the_cleanup_and_a_second_term_cannot_cut_it(self):
        import subprocess
        import sys
        from tests import APP
        done = os.path.join(self.tmp, "cleaned")
        script = ("import os, signal, time\nfrom nullius.standard import cli\ncli._exit_on_term()\n"
                  "try:\n    os.kill(os.getpid(), signal.SIGTERM); time.sleep(5)\n"
                  f"finally:\n    os.kill(os.getpid(), signal.SIGTERM); time.sleep(0.2); open({done!r}, 'w').write('ok')\n")
        p = subprocess.run([sys.executable, "-c", script], env=dict(os.environ, PYTHONPATH=str(APP)), timeout=30)
        self.assertEqual(p.returncode, 143)
        self.assertTrue(os.path.exists(done))

    def test_local_agent_calls_a_separate_container_relay(self):
        from tests import docker_tier
        why = docker_tier.why_not()
        if why:
            self.skipTest(why)
        directory = self.go("fakebench", "fake", relay_container=True)
        got, _ = self.outcomes(directory)
        self.assertEqual(got["good"].outcome, classify.RESOLVED)
        self.assertEqual(got["model"].outcome, classify.FAILED_VERIFICATION)
        self.assertTrue(self.relay_calls(directory))
        self.assert_no_key(directory)
        self.assert_unit_relays(directory)

    def test_an_agent_run_reads_back_with_its_outcomes(self):
        job_dir = self.go("fakebench", "fake")
        got, j = self.outcomes(job_dir)
        self.assertEqual(got["good"].outcome, classify.RESOLVED)
        self.assertEqual(got["wrong"].outcome, classify.FAILED_VERIFICATION)
        self.assertEqual(got["slow"].outcome, classify.AGENT_ERROR)          # the turn timed out: the agent's
        self.assertEqual(got["model"].outcome, classify.FAILED_VERIFICATION)
        self.assertEqual(j.n_resolved, 1)
        self.assert_no_key(job_dir)
        self.assert_unit_relays(job_dir)

    def relay_calls(self, job_dir):
        out = []
        for root, _, files in os.walk(job_dir):
            for n in files:
                if n.endswith(".jsonl") and os.path.basename(root) == "relay":
                    with open(os.path.join(root, n)) as f:
                        out += [json.loads(line) for line in f if line.strip()]
        return out

    def test_a_run_given_a_price_estimates_its_calls_and_records_the_price(self):
        price = {"input": 1.0, "output": 10.0}
        job_dir = self.go("fakebench", "fake", prices={"m-1": price, "another": {"input": 9.0, "output": 9.0}})
        calls = self.relay_calls(job_dir)
        self.assertTrue(calls)
        for c in calls:
            self.assertAlmostEqual(c["cost_usd"], (11 * 1.0 + 3 * 10.0) / 1e6)
            self.assertEqual(c["cost_from"], "estimate")
        with open(os.path.join(job_dir, "config.json")) as f:
            # the models it calls, no other; the row is this run's, so no list is credited with it
            self.assertEqual(json.load(f)["standard"]["prices"], {"models": {"m-1": {**price, "source": "run"}}})

    def test_the_record_says_whose_each_price_is_and_names_the_list_only_for_its_own(self):
        listed, own = {"input": 1.0, "output": 10.0}, {"input": 2.0, "output": 4.0}
        held = os.path.join(self.tmp, "prices.json")

        def recorded(doc):
            with open(held, "w") as f:
                json.dump({"from": "https://example.invalid/list.json", "on": "2026-11-10", **doc}, f)
            with mock.patch.dict(os.environ, {"NULLIUS_PRICES": held}):
                job_dir = self.go("fakebench", "fake")
            with open(os.path.join(job_dir, "config.json")) as f:
                return json.load(f)["standard"]["prices"]

        self.assertEqual(recorded({"models": {"m-1": listed}}),
                         {"from": "https://example.invalid/list.json", "on": "2026-11-10", "models": {"m-1": {**listed, "source": "list"}}})
        # the user's own row over the list's: the list did not say this price, so it is not named
        self.assertEqual(recorded({"models": {"m-1": listed}, "own": {"m-1": own}}), {"models": {"m-1": {**own, "source": "own"}}})

    def calling(self, driver=CALLING_DRIVER, **kw):
        """Eight units, each one model call (11 tokens in, 3 out), one at a
        time. Input is free here and the model's own output limit is 10
        tokens at 10 USD a million: the first call is booked 0.0001, and once
        its reply is seen each call is booked what a reply is, 0.00003, its cost."""
        here = os.path.join(self.tmp, "calling")
        os.makedirs(here, exist_ok=True)
        with open(os.path.join(here, "driver.py"), "w") as f:
            f.write(driver)
        b = dict(definitions.get("benchmark", "fakebench", ROOT), _here=here, driver={"command": ["python3", "{here}/driver.py"]})
        said = []
        kw = {"prices": {"m-1": {"input": 0.0, "output": 10.0, "max_output": 10}}, **kw}
        job_dir, failed = run.run_and_report(b, definitions.get("agent", "fake", ROOT), model="m-1", provider="custom", jobs_root=self.tmp,
                                             concurrency=1, env=self.env, say=said.append, unsandboxed=True, **kw)
        with open(os.path.join(job_dir, "result.json")) as f:
            return job_dir, failed, json.load(f), said

    def test_a_cap_per_unit_cuts_off_the_unit_that_reaches_it_and_the_run_goes_on(self):
        """Input at 1 USD a million here: seven units book about 0.0001 a call, one a thousand tokens of prompt,
        0.001 - over its cap of 0.0005. It alone is cut off, against its agent; the seven others run."""
        prices = {"m-1": {"input": 1.0, "output": 10.0, "max_output": 10}}
        job_dir, failed, result, said = self.calling(UNEVEN_DRIVER, prices=prices, max_usd_per_unit=0.0005)
        self.assertEqual(result["budget"], {"max_usd": None, "spent_usd": 0.000287, "stopped": False, "cut_off": [], "not_run": [],
                                            "unit_max_usd": 0.0005, "over_unit": ["m5"]})
        self.assertFalse(failed)
        got, _ = self.outcomes(job_dir)
        self.assertEqual(sorted(got), [f"m{i}" for i in range(8)])               # every unit was begun: the run went on
        self.assertEqual((got["m5"].exception_type, got["m5"].outcome), (ledger.UNIT_ERROR, classify.AGENT_ERROR))
        self.assertTrue(all(got[u].outcome == classify.RESOLVED for u in got if u != "m5"))
        calls = self.relay_calls(job_dir)
        self.assertEqual(([c.get("refused") for c in calls].count("unit"), len([c for c in calls if not c.get("refused")])), (1, 7))
        self.assertTrue(any(s.startswith("1 of the tasks reached the cap of 0.0005 USD each") for s in said), said)
        self.assertFalse(any(s.startswith("stopped:") for s in said), said)
        with open(os.path.join(job_dir, "events.jsonl")) as f:
            board = live.fold([live.parse_line(line) for line in f if line.strip()])
        self.assertEqual(board.budget, {"unit_max_usd": 0.0005})
        self.assertEqual({t.trial.split("__")[0]: t.outcome for t in board.trials if t.outcome == "agent_error"}, {"m5": "agent_error"})

    def test_a_unit_cut_off_at_a_cap_is_not_scored_whatever_its_agent_made_of_the_refusal(self):
        """Its verdict would be thrown away, and a judge would be paid for it."""
        prices = {"m-1": {"input": 1.0, "output": 10.0, "max_output": 10}}
        job_dir, failed, result, said = self.calling(SWALLOWING_DRIVER, prices=prices, max_usd_per_unit=0.0005)
        got, _ = self.outcomes(job_dir)
        self.assertEqual((got["m5"].exception_type, got["m5"].outcome), (ledger.UNIT_ERROR, classify.AGENT_ERROR))
        scored = sorted(n.split("__")[0] for n in os.listdir(job_dir) if os.path.exists(os.path.join(job_dir, n, "workspace", "scored")))
        self.assertEqual(scored, ["m0", "m1", "m2", "m3", "m4", "m6", "m7"])

    def test_a_run_its_cap_stopped_before_any_verdict_is_no_failure(self):
        """A launch pauses on a failed run (\"usually the dataset or the environment\"): a cap reached is the
        limit its user set, and the launch's other jobs have shares of their own."""
        prices = {"m-1": {"input": 1.0, "output": 10.0, "max_output": 10}}
        job_dir, failed, result, said = self.calling(prices=prices, max_usd=0.00001)       # under the first request itself
        self.assertEqual((result["budget"]["stopped"], result["budget"]["cut_off"], len(result["budget"]["not_run"])), (True, ["m0"], 7))
        self.assertEqual(result["budget"]["spent_usd"], 0.0)
        self.assertFalse(failed)

    def test_background_responses_stop_the_run_and_reach_trial_call_records(self):
        import urllib.request
        from nullius.standard.runner import job

        def respond(handler):
            if handler.command == "POST":
                handler.rfile.read(int(handler.headers["Content-Length"]))
            completed = handler.command == "GET"
            body = json.dumps({"object": "response", "id": "resp-1",
                               "status": "completed" if completed else "queued", "output": [],
                               "usage": {"input_tokens": 11, "output_tokens": 3} if completed else None}).encode()
            handler.send_response(200)
            handler.send_header("Content-Length", str(len(body)))
            handler.end_headers()
            handler.wfile.write(body)

        def background(runner, unit, ws, home, tag, setup, transcript, rl, *args, **kwargs):
            request = urllib.request.Request(rl.unit_url + "/responses",
                data=json.dumps({"model": "m-1", "background": True, "input": "hi"}).encode(),
                headers={"Content-Type": "application/json"})
            with urllib.request.urlopen(request) as got:
                response = json.load(got)
            for _ in range(2):
                with urllib.request.urlopen(rl.unit_url + "/responses/" + response["id"]) as got:
                    json.load(got)
            return "answer", job.trajectory_from_events([], rl.calls(tag), runner.other, "m-1", unit), {}

        with mock.patch.object(Echo, "do_POST", respond), mock.patch.object(Echo, "do_GET", respond), \
                mock.patch.object(run.Run, "drive_agent", background):
            job_dir, failed, result, _ = self.calling(max_usd=0.00011)
        self.assertFalse(failed)
        self.assertTrue(result["budget"]["stopped"])
        self.assertEqual(result["budget"]["cut_off"], ["m3"])
        self.assertEqual(result["budget"]["not_run"], ["m4", "m5", "m6", "m7"])
        self.assertAlmostEqual(result["budget"]["spent_usd"], 0.00009)
        calls = []
        for trial in parse.parse_job(job_dir).trials:
            with open(os.path.join(job_dir, trial.trial_name, "agent", "calls.jsonl")) as f:
                calls.extend(json.loads(line) for line in f)
        self.assertEqual(len([c for c in calls if "cost_usd" in c]), 3)
        self.assertAlmostEqual(job._usage_total(calls)["cost"], result["budget"]["spent_usd"])
        self.assertEqual(job._usage_total(calls)["output"], 9)

    def test_a_repeated_runs_budget_names_each_attempt(self):
        job_dir, failed, result, said = self.calling(max_usd=0.00011, repeat=2)
        self.assertEqual(result["budget"]["cut_off"], ["m3 (attempt 1)"])
        self.assertEqual(result["budget"]["not_run"], [f"m{i} (attempt 1)" for i in range(4, 8)] + [f"m{i} (attempt 2)" for i in range(8)])
        self.assertEqual((result["n_total_trials"], result["stats"]["n_cancelled_trials"]), (16, 12))     # as many as the trials not run

    def test_each_threads_driver_has_a_route_of_its_own_on_the_benchmarks_relay(self):
        """A cap's refusal of a driver's own call (an option's embeddings) is the unit's that driver served, never one beside it."""
        r = run.Run.__new__(run.Run)
        r.embed_model = "embed-1"
        r.rerank_model = None
        r.bench_relay = relay.Relay("http://127.0.0.1:9/v1", "sk-real", os.path.join(self.tmp, "relay-benchmark")).start()
        self.addCleanup(r.bench_relay.stop)
        route = lambda: (r.embeddings_tag(), r.embeddings_env()["OPENAI_BASE_URL"])
        urls = {"a": route()}
        t = threading.Thread(target=lambda: urls.update(b=route()))      # a second thread while this one lives, as two units side by side
        t.start()
        t.join()
        (tag_a, url_a), (tag_b, url_b) = urls["a"], urls["b"]
        self.assertNotEqual(tag_a, tag_b)
        self.assertTrue(url_a.endswith(f"/{tag_a}/v1") and url_b.endswith(f"/{tag_b}/v1"))
        self.assertEqual({r.bench_relay.models[tag_a], r.bench_relay.models[tag_b]}, {"embed-1"})

    def test_a_spending_cap_stops_the_run_and_its_result_says_where(self):
        # 0.00003 spent by each call and as much booked for the next: with 0.00009 spent the fourth no longer fits 0.00011
        job_dir, failed, result, said = self.calling(max_usd=0.00011)
        self.assertEqual(result["budget"], {"max_usd": 0.00011, "spent_usd": 0.00009, "stopped": True,
                                            "cut_off": ["m3"], "not_run": ["m4", "m5", "m6", "m7"]})
        self.assertEqual((result["n_total_trials"], result["stats"]["n_cancelled_trials"], result["stats"]["n_errored_trials"]), (8, 4, 1))
        self.assertFalse(failed)                                             # three units reached a verdict
        got, _ = self.outcomes(job_dir)
        self.assertEqual(sorted(got), ["m0", "m1", "m2", "m3"])              # the four never begun have no trial
        self.assertEqual(got["m3"].exception_type, ledger.ERROR)
        self.assertEqual(got["m3"].outcome, classify.SPENDING_CAP)           # its own outcome, outside the rate: never a miss
        self.assertTrue(all(got[u].outcome == classify.RESOLVED for u in ("m0", "m1", "m2")))
        calls = self.relay_calls(job_dir)
        self.assertEqual([c.get("refused") for c in calls].count("cap"), 1)
        sent = [c for c in calls if not c.get("refused")]
        self.assertEqual(len(sent), 3)                                       # no call went out past the cap
        self.assertEqual(sorted(round(c["booked_usd"], 8) for c in sent), [0.00003, 0.00003, 0.0001])   # the start once, then what a reply has been
        self.assertLessEqual(sum(c["cost_usd"] for c in sent), 0.00011)
        self.assertTrue(any(s.startswith("stopped: a call did not fit the spending cap of 0.00011 USD (0.00009 spent): 1 cut off, 4 not run")
                            for s in said), said)
        # the live board is told the cap as the units start, and the unit it cut off ends there as budget
        with open(os.path.join(job_dir, "events.jsonl")) as f:
            board = live.fold([live.parse_line(line) for line in f if line.strip()])
        self.assertEqual(board.budget, {"max_usd": 0.00011})
        self.assertEqual({t.trial.split("__")[0]: t.outcome for t in board.trials if t.outcome}, {"m0": "resolved", "m1": "resolved", "m2": "resolved", "m3": "budget"})
        self.assertEqual((board.counts().get("not_run"), board.counts()["pending"]), (len(result["budget"]["not_run"]), 0))   # as the result says
        self.assert_no_key(job_dir)

    def test_a_first_run_names_the_bookings_kept_for_unknown_costs(self):
        settle = ledger.Ledger.settle
        def unknown(led, token, cost, *args, **kw):
            return settle(led, token, None, *args, **kw)
        with mock.patch.object(ledger.Ledger, "settle", unknown):
            _, _, result, said = self.calling(max_usd=1.0)
        self.assertEqual(result["budget"]["spent_usd"], 0.0)
        booked = result["budget"]["unsettled_usd"]
        self.assertGreater(booked, 0)
        self.assertIn(f"{ledger.usd(booked)} USD stays booked for calls whose cost was never reported", said)

    def test_a_spending_cap_the_run_stays_under_changes_nothing_but_the_result(self):
        job_dir, failed, result, said = self.calling(max_usd=1.0)
        self.assertEqual(result["budget"], {"max_usd": 1.0, "spent_usd": 0.00024, "stopped": False, "cut_off": [], "not_run": []})
        self.assertEqual(len(self.outcomes(job_dir)[0]), 8)
        self.assertIn("spent 0.00024 of the 1.00 USD cap", said)
        job_dir, _, result, _ = self.calling(name="uncapped")
        self.assertNotIn("budget", result)
        self.assertFalse(os.path.exists(os.path.join(job_dir, ".work", "ledger")))
        self.assertFalse(any("booked_usd" in c for c in self.relay_calls(job_dir)))

    def test_a_ledger_read_that_fails_is_read_again_and_one_never_read_stops_the_run_and_fails_it(self):
        real, fails = ledger.Ledger._read, [OSError(5, "Input/output error")]      # the first read: the first unit's look

        def read(self_):
            if fails:
                raise fails.pop()
            return real(self_)
        with mock.patch.object(ledger.Ledger, "_read", read):
            job_dir, failed, result, said = self.calling(max_usd=1.0)
        self.assertEqual((failed, result["budget"]["stopped"], len(self.outcomes(job_dir)[0])), (False, False, 8))
        def denied(led):
            raise PermissionError(13, "Permission denied", led.path)
        with mock.patch.object(ledger.Ledger, "_read", denied):
            job_dir, failed, result, said = self.calling(max_usd=1.0, name="unreadable")
        self.assertTrue(failed)                                              # the CLI's exit status is not 0
        self.assertEqual(self.outcomes(job_dir)[0], {})                      # nothing begun
        path = os.path.join(job_dir, ".work", "ledger", "ledger.json")
        self.assertIn(f"stopped: the spending cap's ledger could not be read: PermissionError: [Errno 13] Permission denied: "
                      f"'{path}'; the 8 units not begun were not run", said)                    # its path named once
        # no call was refused: the record does not say the cap stopped the run, nor does a line
        self.assertEqual((result["budget"]["spent_usd"], result["budget"]["stopped"], result["budget"]["not_run"]), (None, False, []))
        self.assertEqual([s for s in said if "spending cap" in s and "ledger" not in s], [])

    UNKNOWN = "what this run spent is unknown: the spending cap's ledger could not be read: OSError: [Errno 5] Input/output error ({})"

    def lost_at_the_end(self, **kw):
        """``calling``, its ledger read in vain from when the run reads it at its end (``Run.budget``)."""
        real, end, lost = ledger.Ledger._read, run.Run.budget, []

        def read(led):
            if lost:
                raise OSError(5, "Input/output error")
            return real(led)
        with mock.patch.object(ledger.Ledger, "_read", read), \
                mock.patch.object(run.Run, "budget", lambda r, not_run: lost.append(1) or end(r, not_run)):
            return self.calling(**kw)

    def test_a_ledger_lost_at_the_end_leaves_the_spend_unknown_and_says_so(self):
        job_dir, failed, result, said = self.lost_at_the_end(max_usd=1.0)
        self.assertIn(self.UNKNOWN.format(os.path.join(job_dir, ".work", "ledger", "ledger.json")), said)
        self.assertEqual((failed, result["budget"]["spent_usd"], result["budget"]["stopped"]), (False, None, False))

    def test_a_cap_that_cut_a_unit_off_stopped_the_run_whatever_its_ledger_says_at_the_end(self):
        job_dir, _, result, said = self.lost_at_the_end(max_usd=0.00011)
        self.assertEqual(result["budget"], {"max_usd": 0.00011, "spent_usd": None, "stopped": True,
                                            "cut_off": ["m3"], "not_run": ["m4", "m5", "m6", "m7"]})
        self.assertIn("stopped: a call did not fit the spending cap of 0.00011 USD: 1 cut off, 4 not run", said)
        self.assertIn(self.UNKNOWN.format(os.path.join(job_dir, ".work", "ledger", "ledger.json")), said)

    def test_a_spending_cap_is_refused_without_a_price_for_each_model_or_an_amount(self):
        with self.assertRaises(run.Refused) as e:
            self.calling(max_usd=1.0, prices={"another": {"input": 1.0, "output": 1.0}})
        self.assertIn("there is none for m-1", str(e.exception))
        for bad in (0, -1, float("inf"), float("nan"), "much"):
            with self.assertRaises(run.Refused, msg=bad):
                self.calling(max_usd=bad)
        self.assertEqual([n for n in os.listdir(self.tmp) if "fakebench" in n], [])       # nothing was begun

    def test_a_run_with_no_price_has_no_cost_and_says_nothing_of_prices(self):
        job_dir = self.go("fakebench", "fake")
        calls = self.relay_calls(job_dir)
        self.assertTrue(calls)
        self.assertFalse(any("cost_usd" in c for c in calls))
        with open(os.path.join(job_dir, "config.json")) as f:
            self.assertNotIn("prices", json.load(f)["standard"])

    def test_a_pass_survives_a_failed_call_after_its_answer(self):
        """An agent's background request once it has answered (jiuwenswarm's image probe), refused by the
        model: a pass stands; a failed unit's last call is the endpoint's. Both keep the call."""
        original = run.relay.Relay.calls
        failure = {"status": 400, "error": "Reasoning is mandatory for this endpoint and cannot be disabled.",
                   "t0": 1, "t1": 2, "model": "m-1", "request": {"last": [{"role": "user", "content": "What color is this image?"}]}}
        def calls(relay, tag):
            return original(relay, tag) + [failure]
        with mock.patch.object(run.relay.Relay, "calls", calls):
            job_dir = self.go("fakebench", "fake", limit=2)
        got, _ = self.outcomes(job_dir)
        self.assertEqual((got["good"].reward, got["good"].exception_type), (1.0, ""))
        self.assertEqual((got["wrong"].exception_type, got["wrong"].outcome), ("ApiError", classify.API_ERROR))
        for name in ("good", "wrong"):
            path = os.path.join(job_dir, got[name].trial_name, "agent", "calls.jsonl")
            with open(path) as f:
                self.assertEqual(json.loads(f.readlines()[-1])["status"], 400)

    def test_a_failed_unit_whose_last_call_got_a_429_is_rate_limited(self):
        """Its agent took the 429 in its stride and ended its turn, and its answer failed: not the agent's miss."""
        here = os.path.join(self.tmp, "gave-up")
        os.makedirs(here)
        with open(os.path.join(here, "driver.py"), "w") as f:
            f.write(GAVE_UP_DRIVER)
        b = dict(definitions.get("benchmark", "fakebench", ROOT), _here=here, driver={"command": ["python3", "{here}/driver.py"]})
        Echo.status = 429
        job_dir = run.run(b, definitions.get("agent", "fake", ROOT), model="m-1", provider="custom", jobs_root=self.tmp,
                          concurrency=1, env=self.env, say=lambda s: None, unsandboxed=True)
        (t,) = parse.parse_job(job_dir).trials
        self.assertEqual((t.exception_type, t.outcome, t.reward), ("RateLimitError", classify.RATE_LIMITED, None))
        self.assertEqual([c["status"] for c in self.relay_calls(job_dir)], [429])     # tried once: no retry by default

    def test_a_cap_refusal_in_a_passed_unit_is_still_the_caps(self):
        """The run's cap and the unit's own end a unit wherever their refusal falls, its last call included."""
        original = run.relay.Relay.calls
        for by, kind, outcome in (("cap", ledger.ERROR, classify.SPENDING_CAP), ("unit", ledger.UNIT_ERROR, classify.AGENT_ERROR)):
            refusal = {"status": 402, "refused": by, "error": "nullius relay: over the cap", "t0": 1, "t1": 1, "model": "m-1"}

            def calls(relay, tag, refusal=refusal):
                return original(relay, tag) + [refusal]
            with self.subTest(refused=by), mock.patch.object(run.relay.Relay, "calls", calls):
                got, _ = self.outcomes(self.go("fakebench", "fake", limit=1, name=f"refused-{by}"))
                self.assertEqual((got["good"].exception_type, got["good"].outcome), (kind, outcome))

    def test_an_agents_trial_writes_its_trajectory_and_its_trace(self):
        job_dir = self.go("fakebench", "fake", limit=1)
        trial = [d for d in os.listdir(job_dir) if d.startswith("good__")][0]
        with open(os.path.join(job_dir, trial, "agent", "trajectory.json")) as f:
            t = json.load(f)
        self.assertEqual(t["steps"][0]["source"], "user")
        self.assertEqual(t["steps"][0]["message"], "write answer.txt 42")
        calls = [s for s in t["steps"] if s.get("tool_calls")]
        self.assertEqual(calls[0]["tool_calls"][0]["function_name"], "write answer.txt")
        self.assertEqual(t["steps"][-1]["message"], "done")
        with open(os.path.join(job_dir, trial, "agent", "trace.json")) as f:
            session = json.load(f)["spans"][0]
        self.assertEqual(session["kind"], "session")
        turn = next(c for c in session["children"] if c["kind"] == "user_message")
        tool = next(c for c in turn["children"] if c["kind"] == "tool")
        self.assertEqual(tool["attributes"]["tool_name"], "write answer.txt")
        self.assertEqual(tool["timing_quality"], "measured")

    def test_an_agents_setup_is_timed_apart_from_its_run_and_the_board_is_told_the_same(self):
        """Over ACP, the agent's start and its session are its setup: the
        environment, the setup, the run and the check follow one another on
        shared stamps, and the live feed carries the same phases and the same
        seconds as the trial's result."""
        w, res, phases, told = self.windows(self.go("fakebench", "fake", limit=1), "good__")
        self.assertEqual(w["environment_setup"][1], w["agent_setup"][0])
        self.assertEqual(w["agent_setup"][1], w["agent_execution"][0])
        self.assertLess(w["agent_setup"][0], w["agent_setup"][1])
        self.assertLessEqual(w["agent_execution"][1], w["verifier"][0])
        self.assertEqual(phases, ["env_setup", "agent_setup", "agent_run", "verify"])
        self.assertEqual(sorted(told), ["agent_run", "agent_setup", "env_setup", "verify"])
        for phase, key in (("env_setup", "environment_setup"), ("agent_setup", "agent_setup"), ("agent_run", "agent_execution"), ("verify", "verifier")):
            # the feed says a phase's seconds to the millisecond: the same rounding of the same two stamps, never a float within 0.5 ms
            said = datetime.fromisoformat(res[key]["finished_at"]) - datetime.fromisoformat(res[key]["started_at"])
            self.assertEqual(told[phase], round(said.total_seconds(), 3), msg=phase)

    def test_a_forced_agent_limit_is_the_runs_never_the_setups(self):
        """``--timeout agent`` bounds the agent's work from its open session, where its clock starts:
        the board is told that limit for the run, and ACP's two start limits for the setup."""
        job_dir = self.go("fakebench", "fake", limit=1, timeouts={"agent": 45})
        with open(os.path.join(job_dir, "events.jsonl")) as f:
            limits = [(e["phase"], e["timeout_sec"]) for e in map(json.loads, f) if e["event"] == "trial.phase"]
        self.assertEqual(limits[1:3], [("agent_setup", acp.INITIALIZE_SECONDS + acp.SESSION_SECONDS), ("agent_run", 45)])

    def test_the_tasks_door_is_the_environments_not_the_agents(self):
        """A task's internet door opens before the agent begins and closes
        after it ended: neither is the agent's setup nor its run."""
        @contextmanager
        def slow_door(self, setup, box, rl, trial):
            threading.Event().wait(0.4)
            try:
                yield
            finally:
                threading.Event().wait(0.4)
        t0 = datetime.now().timestamp()
        with mock.patch.object(run.Run, "agent_internet", slow_door):
            w, res, phases, told = self.windows(self.go("fakebench", "fake", limit=1), "good__")
        self.assertGreaterEqual(w["agent_setup"][0] - w["environment_setup"][0], 0.4)      # the door opening is the environment's
        self.assertGreaterEqual(w["verifier"][0] - w["agent_execution"][1], 0.4)           # its closing is nobody's phase
        self.assertEqual(w["environment_setup"][1], w["agent_setup"][0])
        self.assertGreater(w["environment_setup"][0], t0)

    def test_each_workspace_is_a_repository_of_its_own(self):
        # an agent looking up for its instructions (AGENTS.md) stops there, not at the checkout holding the jobs
        job_dir = self.go("fakebench", "fake", limit=1)
        trial = [d for d in os.listdir(job_dir) if d.startswith("good__")][0]
        self.assertTrue(os.path.isdir(os.path.join(job_dir, trial, "workspace", ".git")))

    def test_unfinished_request_at_shutdown_has_only_a_pending_receipt(self):
        """Simulate a process exiting before its upstream can return a terminal row."""
        from nullius.standard.calls import relay
        original = relay.pending_calls

        def stopped(directory, tag, calls):
            if calls:
                with open(os.path.join(directory, tag + ".orphan.inflight"), "w") as f:
                    json.dump({"call_id": "orphan", "t0": calls[0]["t0"] + 0.01}, f)
            return original(directory, tag, calls)

        with mock.patch.object(relay, "pending_calls", side_effect=stopped):
            job_dir = self.go("fakebench", "fake", dataset="responding")
        unit = next(d for d in os.listdir(job_dir) if d.startswith("model__"))
        agent = os.path.join(job_dir, unit, "agent")
        with open(os.path.join(agent, "pending-calls.jsonl")) as f:
            pending = json.load(f)
        self.assertEqual((pending["call_id"], pending["outcome"]), ("orphan", "unknown"))
        with open(os.path.join(agent, "calls.jsonl")) as f:
            self.assertEqual(len(f.readlines()), 1)
        with open(os.path.join(job_dir, unit, "result.json")) as f:
            self.assertEqual(json.load(f)["agent_result"]["n_input_tokens"], 11)
        self.assert_no_key(job_dir)

    def test_the_agent_gets_the_relay_and_a_placeholder_never_the_key(self):
        job_dir = self.go("fakebench", "fake", dataset="responding")
        trial = [d for d in os.listdir(job_dir) if d.startswith("model__")][0]
        with open(os.path.join(job_dir, trial, "agent", "calls.jsonl")) as f:
            calls = [json.loads(l) for l in f]
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0]["model"], "m-1")                 # the recipe's model, whatever the agent asked
        self.assertEqual(calls[0]["model_asked"], "fake")
        with open(os.path.join(job_dir, trial, "result.json")) as f:
            res = json.load(f)
        self.assertEqual(res["agent_result"]["n_input_tokens"], 11)
        self.assert_no_key(job_dir)
        with open(os.path.join(job_dir, "config.json")) as f:
            std = json.load(f)["standard"]
        self.assertEqual((std["backend"], std["unsandboxed"]), ("local", True))

    def test_an_agent_that_never_answers_its_start_fails_its_units_not_the_run(self):
        real = acp.Client.request

        def slow_start(c, method, params, timeout=600):
            if method == "initialize":
                raise TimeoutError(method)       # as a machine too loaded to start the agent in time
            return real(c, method, params, timeout)
        with mock.patch.object(acp.Client, "request", slow_start):
            got, j = self.outcomes(self.go("fakebench", "fake"))
        self.assertEqual(len(got), 4)            # every unit written, the run ended
        self.assertTrue(all(t.outcome == classify.SETUP_ERROR for t in got.values()), {k: t.outcome for k, t in got.items()})
        # a start with no session is all setup: no run was timed, and the board ended each unit in its agent setup
        self.assertTrue(all(t.dur_agent_setup is not None and t.dur_agent is None for t in got.values()),
                        {k: (t.dur_agent_setup, t.dur_agent) for k, t in got.items()})
        w, res, phases, told = self.windows(j.dir, "good__")
        self.assertEqual(phases, ["env_setup", "agent_setup"])
        self.assertEqual(sorted(told), ["agent_setup", "env_setup"])

    def test_a_rate_limit_is_infrastructure_not_a_miss(self):
        Echo.status = 429
        real_prompt = acp.Client.prompt

        def prompt(client, sid, text, timeout=600):
            try:
                return real_prompt(client, sid, text, timeout=timeout)
            except acp.AgentFailed as e:
                failed_prompts.append(text)
                if agent_timeout:
                    # The full run tests real timeout cleanup; here the 429 must outrank either agent failure.
                    raise acp.Timeout(str(e), client.events) from e
                raise

        for agent_timeout in (False, True):
            failed_prompts = []
            with self.subTest(agent_timeout=agent_timeout), mock.patch.object(acp.Client, "prompt", prompt):
                got, _ = self.outcomes(self.go("fakebench", "fake", dataset="responding",
                                               name=f"rate-limit-{agent_timeout}"))
                self.assertEqual(failed_prompts, ["model hi"])                # tried once: no retry by default
                self.assertEqual(got["model"].outcome, classify.RATE_LIMITED)
                self.assertEqual(got["good"].outcome, classify.RESOLVED)     # made no call: its verdict stands

    def test_a_rate_limited_unit_holds_the_next_back_and_is_retried(self):
        Echo.limited = 1                         # the first call is refused, every later one answered
        b = dict(definitions.get("benchmark", "fakebench", ROOT), datasets=[{"id": "responding", "units": 3}])
        job_dir = run.run(b, definitions.get("agent", "fake", ROOT), model="m-1", provider="custom", jobs_root=self.tmp,
                          concurrency=1, env=self.env, say=lambda s: None, unsandboxed=True, dataset="responding", retries=1)
        got, j = self.outcomes(job_dir)
        self.assertEqual(len(j.trials), 3)       # one trial per unit: the try before its retry is not one of them
        self.assertEqual(got["model"].outcome, classify.FAILED_VERIFICATION)   # its retry counts: a verdict, no error
        self.assertEqual(got["model"].n_retries, 1)
        (kept,) = os.listdir(os.path.join(job_dir, "retried"))
        name, _, number = kept.rpartition(".try-")
        self.assertTrue(name.startswith("model__"))
        self.assertEqual(number, "1")
        with open(os.path.join(job_dir, "retried", kept, "result.json")) as f:
            first = json.load(f)                 # the first try, kept whole beside the job's trials
        self.assertEqual(first["exception_info"]["exception_type"], "RateLimitError")
        with open(os.path.join(job_dir, name, "result.json")) as f:
            second = json.load(f)
        self.assertEqual(second["standard"]["retries"], 1)
        ended, began = (datetime.fromisoformat(x.replace("Z", "+00:00")) for x in (first["finished_at"], second["started_at"]))
        self.assertGreaterEqual((began - ended).total_seconds(), 0.4)       # the pause, before it starts again
        with open(os.path.join(job_dir, "progress.jsonl")) as f:
            said = [json.loads(line) for line in f]
        self.assertTrue(any("rate limited: no unit starts for 0.5 s" in (e.get("detail") or "") for e in said))
        # the retry's end took its try's place: three attempts, none an error, the run's n never grown by the retry
        units = progress.fold(said)["units"]
        self.assertEqual((units["n"], units["done"], units["errors"], units["running"]), (3, 3, 0, 0))
        with open(os.path.join(job_dir, "result.json")) as f:
            self.assertEqual(json.load(f)["stats"]["n_retries"], 1)
        self.assertEqual(j.n_retries, 1)

    def test_an_attempt_is_retried_up_to_its_retries_and_never_by_default(self):
        Echo.status = 429                        # every call refused: each try ends rate-limited
        real_prompt = acp.Client.prompt

        def prompt(client, sid, text, timeout=600):
            if text == "model hi":
                tries.append(text)
            return real_prompt(client, sid, text, timeout=timeout)

        for retries in (2, 0):
            tries = []
            with self.subTest(retries=retries), mock.patch.object(acp.Client, "prompt", prompt):
                job_dir = self.go("fakebench", "fake", dataset="responding", name=f"retries-{retries}", retries=retries)
                got, _ = self.outcomes(job_dir)
                self.assertEqual(len(tries), 1 + retries)
                self.assertEqual((got["model"].outcome, got["model"].n_retries), (classify.RATE_LIMITED, retries))
                kept = sorted(os.listdir(os.path.join(job_dir, "retried"))) if retries else []
                self.assertEqual([k.rpartition(".try-")[2] for k in kept if k.startswith("model__")], [str(n) for n in range(1, retries + 1)])
                self.assertEqual(os.path.exists(os.path.join(job_dir, "retried")), retries > 0)
                with open(os.path.join(job_dir, "config.json")) as f:
                    self.assertEqual(json.load(f)["standard"]["retries"], retries)
                # what each attempt's retries are counted over on the pages
                self.assertEqual(parse.parse_job(job_dir).retries, retries)
                # each try, as the pages number and address it: Try 1 first, the trial last
                name = got["model"].trial_name
                self.assertEqual([(n, t.trial_name, t.outcome, t.n_retries) for n, t in parse.tries(got["model"])],
                                 [(n, name if n > retries else f"{name}.try-{n}", classify.RATE_LIMITED, n - 1)
                                  for n in range(1, retries + 2)] if retries else [])

    def test_an_agent_crash_is_retried_and_a_timeout_is_not(self):
        real_prompt = acp.Client.prompt

        def prompt(client, sid, text, timeout=600):
            if text == "model hi":
                tries.append(text)
                if kind == "timeout":
                    raise acp.Timeout("no answer in time", client.events)
                if len(tries) == 1:
                    raise acp.AgentFailed("the agent's process exited with 1")
            return real_prompt(client, sid, text, timeout=timeout)

        for kind in ("crash", "timeout"):
            tries = []
            with self.subTest(kind=kind), mock.patch.object(acp.Client, "prompt", prompt):
                job_dir = self.go("fakebench", "fake", dataset="responding", name=f"retried-{kind}", retries=1)
                got, _ = self.outcomes(job_dir)
                if kind == "crash":
                    self.assertEqual(len(tries), 2)  # the crash, then the retry that answered
                    self.assertEqual(got["model"].outcome, classify.FAILED_VERIFICATION)
                    (kept,) = os.listdir(os.path.join(job_dir, "retried"))
                    with open(os.path.join(job_dir, "retried", kept, "result.json")) as f:
                        self.assertEqual(json.load(f)["exception_info"]["exception_type"], "NonZeroAgentExitCodeError")
                else:
                    self.assertEqual(len(tries), 1)  # a timeout is the agent's result: never retried
                    self.assertEqual(got["model"].outcome, classify.AGENT_ERROR)
                    self.assertFalse(os.path.exists(os.path.join(job_dir, "retried")))

    def test_retries_run_as_many_at_once_as_the_run(self):
        """Every unit crashes on its first try: their retries share the run's
        concurrency (2 here), so two of them are running at once."""
        real_prompt = acp.Client.prompt
        lock, seen = threading.Lock(), {}

        def prompt(client, sid, text, timeout=600):
            with lock:
                seen[text] = seen.get(text, 0) + 1
                first = seen[text] == 1
            if first:
                raise acp.AgentFailed("the agent's process exited with 1")
            time.sleep(0.6)                      # each retry takes long enough to meet another
            return real_prompt(client, sid, text, timeout=timeout)

        with mock.patch.object(acp.Client, "prompt", prompt):
            job_dir = self.go("fakebench", "fake", dataset="responding", name="retried-together", retries=1)
        spans = []
        for name in os.listdir(job_dir):
            path = os.path.join(job_dir, name, "result.json")
            if os.path.isfile(path):
                with open(path) as f:
                    res = json.load(f)
                if (res.get("standard") or {}).get("retries"):
                    spans.append(tuple(datetime.fromisoformat(res[k].replace("Z", "+00:00")) for k in ("started_at", "finished_at")))
        self.assertGreaterEqual(len(spans), 2, spans)
        self.assertTrue(any(a[0] < b[1] and b[0] < a[1] for i, a in enumerate(spans) for b in spans[i + 1:]), spans)

    def test_preflight_refuses_before_units_and_closes_its_driver(self):
        here = os.path.join(self.tmp, "preflight")
        os.makedirs(here)
        with open(os.path.join(here, "driver.py"), "w") as f:
            f.write("from nullius.standard.protocols.jsonl import serve\n"
                    "serve({'preflight': lambda **kw: {'requests': [{'role': 'agent', 'path': '/v1/messages', "
                    "'body': {'model': 'upstream', 'messages': [{'role': 'user', 'content': 'OK'}], "
                    "'tools': [{'type': 'computer_20251124'}]}}]}})\n")
        b = dict(definitions.get("benchmark", "fakebench", ROOT), _here=here,
                 driver={"command": ["python3", "{here}/driver.py"], "preflight": True})
        o = definitions.get("agent", "fake", ROOT)
        Echo.status, Echo.message = 400, "Unknown server-tool shorthand"
        self.addCleanup(setattr, Echo, "message", "Rate limit reached for requests")
        r = run.Run(b, o, model="m-1", provider="custom", jobs_root=self.tmp, name="before-units",
                    env=self.env, say=lambda s: None, unsandboxed=True)
        with self.assertRaisesRegex(run.Refused, "compatibility check failed.*HTTP 400"):
            r.start()
        self.assertTrue(r.drivers)
        self.assertTrue(all(d.p.poll() is not None for d in r.drivers))
        self.assertFalse(any("__u" in n for n in os.listdir(r.job_dir)))

    def test_permanent_refusal_interrupts_a_retrying_command_and_runs_cleanup(self):
        here = os.path.join(self.tmp, "retry-loop")
        os.makedirs(here)
        with open(os.path.join(here, "driver.py"), "w") as f:
            f.write(CALLING_DRIVER.replace('"score": lambda',
                    '"end": lambda unit, dir: open(dir + "/ended", "w").close() or {}, "score": lambda'))
        with open(os.path.join(here, "agent.py"), "w") as f:
            f.write("import json, os, time, urllib.request, urllib.error\n"
                    "while True:\n"
                    " try:\n"
                    "  urllib.request.urlopen(urllib.request.Request(os.environ['OPENAI_BASE_URL'] + '/chat/completions', "
                    "data=json.dumps({'model':'m-1','messages':[{'role':'user','content':'OK'}]}).encode(), "
                    "headers={'Content-Type':'application/json'})).read()\n"
                    " except urllib.error.HTTPError: pass\n"
                    " time.sleep(.1)\n")
        b = dict(definitions.get("benchmark", "fakebench", ROOT), _here=here,
                 driver={"command": ["python3", "{here}/driver.py"], "unit_end": True}, limits={"turn_seconds": 60})
        o = dict(definitions.get("agent", "fake", ROOT), _here=here,
                 start={"command": ["python3", "{here}/agent.py", "{prompt}"]})
        Echo.status, Echo.message = 400, "Unknown server-tool shorthand"
        self.addCleanup(setattr, Echo, "message", "Rate limit reached for requests")
        began = time.monotonic()
        job_dir, failed = run.run_and_report(b, o, model="m-1", provider="custom", jobs_root=self.tmp, concurrency=1,
                                             env=self.env, say=lambda s: None, unsandboxed=True, retries=2)
        self.assertLess(time.monotonic() - began, 20)
        trials = parse.parse_job(job_dir).trials
        self.assertTrue(failed)
        self.assertEqual(len(trials), 1)
        self.assertEqual(trials[0].exception_type, "ApiError")
        names = [n for n in os.listdir(job_dir) if "__u" in n]
        self.assertTrue(os.path.isfile(os.path.join(job_dir, names[0], "workspace", "ended")))
        with open(os.path.join(job_dir, "events.jsonl")) as f:
            self.assertTrue(any(e.get("failed_requests", 0) > 0 for e in map(json.loads, f)))

    def test_a_command_agent_printing_bytes_that_are_not_utf8_is_still_scored(self):
        here = os.path.join(self.tmp, "bytes")
        os.makedirs(here)
        with open(os.path.join(here, "agent.py"), "w") as f:
            f.write("import sys\nopen('answer.txt', 'w').write('42')\nsys.stdout.buffer.write(b'wrote 42 \\xe2\\x80\\n')\n")
        b = dict(definitions.get("benchmark", "fakebench", ROOT), datasets=[{"id": "responding", "units": 3}])
        o = dict(definitions.get("agent", "fake", ROOT), _here=here, start={"command": ["python3", "{here}/agent.py", "{prompt}"]})
        job_dir = run.run(b, o, model="m-1", provider="custom", jobs_root=self.tmp, concurrency=1, env=self.env,
                          say=lambda s: None, unsandboxed=True, dataset="responding", limit=1)
        t = parse.parse_job(job_dir).trials[0]
        self.assertEqual((t.exception_type, t.reward), ("", 1.0))
        self.assertEqual(parse.read_detail(os.path.join(job_dir, t.trial_name))["answer"], "wrote 42 �")

    def test_an_agents_cli_holds_a_conversation_one_run_a_turn(self):
        """Its first prompt runs start.command, each later one start.resume: a process each, the session
        what it keeps in its home. The conversation kit passes on what the first turn kept."""
        here = os.path.join(self.tmp, "cli")
        os.makedirs(here)
        with open(os.path.join(here, "agent.py"), "w") as f:
            f.write("import os, re, sys\n"
                    "way, prompt = sys.argv[1:]\n"
                    "kept = os.path.join(os.environ['HOME'], 'session.txt')\n"
                    "if way == 'new':\n"
                    "    open(kept, 'w').write(prompt)\n"
                    "    print('noted')\n"
                    "else:\n"
                    "    print(re.search(r'code word: (\\S+)\\.', open(kept).read()).group(1))\n")
        o = dict(definitions.get("agent", "fake", ROOT), _here=here,
                 start={"command": ["python3", "{here}/agent.py", "new", "{prompt}"],
                        "resume": ["python3", "{here}/agent.py", "resume", "{prompt}"]})
        job_dir = run.run(definitions.kit("agent.conversation/v1"), o, model="m-1", provider="custom", jobs_root=self.tmp,
                          concurrency=2, env=self.env, say=lambda s: None, unsandboxed=True)
        trials = parse.parse_job(job_dir).trials
        self.assertEqual(sorted((t.exception_type, t.reward) for t in trials), [("", 1.0), ("", 1.0)])
        # with ACP too: an ACP run is recorded as every one before the CLI's; its CLI's conversation on Boat is
        # refused for its benchmark alone, another benchmark of the launch still runs
        fake = definitions.load("agent", ROOT)[0][0]
        both = definitions.resolve(dict(fake, start=dict(o["start"], acp=fake["start"]["acp"])))
        kw = dict(model="m-1", provider="custom", jobs_root=self.tmp, env=self.env, say=lambda s: None)
        bench = definitions.get("benchmark", "fakebench", ROOT)
        self.assertNotIn("way", run.Run(bench, both, name="acp", unsandboxed=True, **kw).options)
        self.assertEqual(run.Run(bench, both, name="cli", unsandboxed=True, options={"way": "cli"}, **kw).options["way"], "cli")
        with self.assertRaisesRegex(run.BenchmarkRefused, "Boat VM"):
            run.Run(definitions.kit("agent.conversation/v1"), both, backend="boat", options={"way": "cli"}, **kw)
        # only its CLI has passed the kits: a run naming no way still drives it over ACP, the scores choose nothing
        cli_only = dict(both, proven={"cli": dict(fake["proven"])})
        self.assertNotIn("way", run.Run(bench, cli_only, name="auto", unsandboxed=True, **kw).options)
        # its ACP drops a port the benchmark needs (`lacks`): a run naming no way takes its CLI, the job says so; one
        # naming ACP is refused, pointing to its CLI, never switched
        lacking = dict(both, lacks={"acp": ["agent.workspace/v1"]})
        lacking["offers"] = definitions.offers_of(lacking)
        self.assertEqual(run.Run(bench, lacking, name="auto-cli", unsandboxed=True, **kw).options["way"], "cli")
        with self.assertRaisesRegex(run.Refused, r"agent\.workspace/v1.*; its CLI can: --option way=cli$"):
            run.Run(bench, lacking, name="named-acp", unsandboxed=True, options={"way": "acp"}, **kw)

    def test_an_agents_cli_that_fails_keeps_what_it_printed(self):
        """Hermes prints its error on stdout: a run that fails keeps it in the log, and its end is the trial's error."""
        log = os.path.join(self.tmp, "agent.log")
        failed = subprocess.CompletedProcess([], 1, stdout="Starting\nError: home owned by uid 1001\n")
        c = cli.Client(lambda *a: failed, os.path.join(self.tmp, "mcp.json"), log)
        c.new_session(self.tmp)
        with self.assertRaisesRegex(acp.AgentFailed, r"^exit 1 \(Starting \| Error: home owned by uid 1001\)$"):
            c.prompt("cli-1", "hello")
        with open(log) as f:
            self.assertEqual(f.read(), "Starting\nError: home owned by uid 1001\n")
        with self.assertRaisesRegex(acp.AgentFailed, r"^exit 2$"):
            cli.Client(lambda *a: subprocess.CompletedProcess([], 2, stdout=""), c.mcp_file, os.path.join(self.tmp, "none.log")).prompt("cli-1", "hi")

    def test_what_an_agents_cli_started_in_a_session_of_its_own_ends_with_its_run(self):
        """A server it left in a session of its own, which the group kill misses (JiuwenSwarm's gateway), is
        killed once its run ends, as an ACP agent's is."""
        here = os.path.join(self.tmp, "cli-stray")
        os.makedirs(here)
        with open(os.path.join(here, "agent.py"), "w") as f:
            f.write("import os, subprocess, sys\n"
                    "p = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'], start_new_session=True)\n"
                    "open(os.path.join(os.environ['HOME'], 'stray'), 'w').write(str(p.pid))\n"
                    "print('42')\n")
        o = dict(definitions.get("agent", "fake", ROOT), _here=here, start={"command": ["python3", "{here}/agent.py", "{prompt}"]})
        b = dict(definitions.get("benchmark", "fakebench", ROOT), datasets=[{"id": "responding", "units": 3}])
        job_dir = run.run(b, o, model="m-1", provider="custom", jobs_root=self.tmp, concurrency=1, env=self.env,
                          say=lambda s: None, unsandboxed=True, dataset="responding", limit=1)
        (trial,) = [n for n in os.listdir(job_dir) if "__u" in n]
        with open(os.path.join(job_dir, trial, ".home", "stray")) as f:
            pid = int(f.read())

        def alive():
            try:
                with open(f"/proc/{pid}/stat") as f:
                    return f.read().rsplit(")", 1)[1].split()[0] != "Z"     # a zombie is dead, its parent gone
            except OSError:
                return False
        self.addCleanup(lambda: alive() and os.kill(pid, 9))
        deadline = time.monotonic() + 5
        while alive() and time.monotonic() < deadline:
            time.sleep(0.05)
        self.assertFalse(alive())

    def test_an_agents_cli_ended_in_a_container_is_removed_at_once_and_its_prompt_stays_its_own(self):
        """docker run killed past its time leaves the container running: it is removed then, not at the unit's
        end. A "{mcp}" the prompt holds is the prompt's, never the file's path."""
        seen, removed = [], []
        me = types.SimpleNamespace(backend="container", inst=self.tmp, cancellation=None,
                                   place=lambda rl, cmd, env, ws, home, **kw: (cmd, env))
        a = {"_here": self.tmp, "start": {"command": ["agent", "{prompt}", "--mcp-config", "{mcp}"]}}

        def ended(cmd, timeout, **kw):
            seen.append(cmd)
            raise subprocess.TimeoutExpired(cmd, timeout)
        with mock.patch.object(run, "run_group", ended):
            c = run.Run.cli_client(me, a, {}, self.tmp, self.tmp, os.path.join(self.tmp, "agent.log"),
                                   types.SimpleNamespace(remove_agent=lambda: removed.append(1)))
            c.new_session(self.tmp, [])
            with self.assertRaises(acp.Timeout):
                c.prompt("cli-1", "write {mcp} here", timeout=1)
        self.assertEqual(seen, [["agent", "write {mcp} here", "--mcp-config", os.path.join(self.tmp, ".nullius", "mcp.json")]])
        self.assertEqual(removed, [1])

    def test_an_agents_cli_reaches_its_sessions_mcp_servers_through_the_mcp_file(self):
        """{mcp} names a file of the session's MCP servers, in the shape Claude Code's --mcp-config reads: the
        tools kit's server, started from it, logs the call its check looks for."""
        here = os.path.join(self.tmp, "cli-mcp")
        os.makedirs(here)
        with open(os.path.join(here, "agent.py"), "w") as f:
            f.write("import json, os, subprocess, sys\n"
                    "s = json.load(open(sys.argv[1]))['mcpServers']['kit']\n"
                    "p = subprocess.Popen([s['command'], *s['args']], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True,\n"
                    "                     env=dict(os.environ, **s['env']))\n"
                    "def ask(i, method, params):\n"
                    "    p.stdin.write(json.dumps({'jsonrpc': '2.0', 'id': i, 'method': method, 'params': params}) + '\\n')\n"
                    "    p.stdin.flush()\n"
                    "    return json.loads(p.stdout.readline())['result']\n"
                    "ask(1, 'initialize', {'protocolVersion': '2025-06-18', 'capabilities': {}, 'clientInfo': {'name': 'cli', 'version': '1'}})\n"
                    "print(ask(2, 'tools/call', {'name': 'lookup_code', 'arguments': {}})['content'][0]['text'])\n")
        o = dict(definitions.get("agent", "fake", ROOT), _here=here,
                 start={"command": ["python3", "{here}/agent.py", "{mcp}", "{prompt}"]})
        job_dir = run.run(definitions.kit("agent.tools/v1"), o, model="m-1", provider="custom", jobs_root=self.tmp,
                          concurrency=1, env=self.env, say=lambda s: None, unsandboxed=True, limit=1)
        t = parse.parse_job(job_dir).trials[0]
        self.assertEqual((t.task_name.split("/")[-1], t.exception_type, t.reward), ("one-tool", "", 1.0))

    def test_permanent_refusal_interrupts_an_upstream_driver_retry_loop(self):
        here = os.path.join(self.tmp, "upstream-loop")
        os.makedirs(here)
        with open(os.path.join(here, "driver.py"), "w") as f:
            f.write("import json, time, urllib.request, urllib.error\n"
                    "from nullius.standard.protocols.jsonl import serve\n"
                    "def answer(base_url, **kw):\n"
                    " while True:\n"
                    "  try:\n"
                    "   urllib.request.urlopen(urllib.request.Request(base_url + '/messages', "
                    "data=json.dumps({'model':'m-1'}).encode(), headers={'Content-Type':'application/json'})).read()\n"
                    "  except urllib.error.HTTPError: pass\n"
                    "  time.sleep(.1)\n"
                    "serve({'units':lambda **kw:{'units':['a','b','c']}, 'answer':answer})\n")
        b = dict(definitions.get("benchmark", "fakebench", ROOT), _here=here,
                 driver={"command": ["python3", "{here}/driver.py"]}, limits={"turn_seconds": 60},
                 setups={"original": {"models": ["m-1"], "default": "m-1", "providers": {"custom": ""}, "summary": "fixture"}})
        o, why = definitions.setup(b, "original", "m-1", "custom")
        self.assertFalse(why)
        Echo.status, Echo.message = 400, "Unknown server-tool shorthand"
        self.addCleanup(setattr, Echo, "message", "Rate limit reached for requests")
        r = run.Run(b, o, model="m-1", provider="custom", jobs_root=self.tmp, concurrency=1,
                    env=self.env, say=lambda s: None, unsandboxed=True, retries=2)
        began = time.monotonic()
        job_dir = r.start()
        self.assertLess(time.monotonic() - began, 20)
        self.assertTrue(all(d.p.poll() is not None for d in r.drivers))
        trials = parse.parse_job(job_dir).trials
        self.assertEqual(len(trials), 1)
        self.assertEqual(trials[0].exception_type, "ApiError")

    def test_a_model_the_provider_does_not_list_is_refused_before_anything_starts(self):
        """Every call to it would be refused the same way: no install, no unit,
        the job saying why. A :suffix routes the model it follows; a provider
        with no list is not checked."""
        Echo.listed = ["m-1"]
        b, o = definitions.get("benchmark", "fakebench", ROOT), definitions.get("agent", "fake", ROOT)
        kw = dict(provider="custom", jobs_root=self.tmp, concurrency=2, env=self.env, say=lambda s: None, unsandboxed=True)
        with self.assertRaises(run.Refused) as e:
            run.run(b, o, model="m-typo", name="unlisted", **kw)
        self.assertIn("lists no model m-typo: check the name", str(e.exception))
        job_dir = os.path.join(self.tmp, "unlisted")
        self.assertFalse([n for n in os.listdir(job_dir) if "__u" in n])                  # no unit begun
        with open(os.path.join(job_dir, "progress.jsonl")) as f:
            self.assertTrue(any(json.loads(line).get("stage") == "refused" for line in f))
        self.assertTrue(os.path.isfile(os.path.join(run.run(b, o, model="m-1:nitro", name="routed", **kw), "result.json")))
        for name in ("models/m-1", "tunedModels/mine"):        # Google's names: listed without the prefix, a tuned model never
            run.Run(b, o, model=name, **kw).known_models()
        Echo.listed = None
        self.assertTrue(os.path.isfile(os.path.join(run.run(b, o, model="m-typo", name="no-list", **kw), "result.json")))

    def test_a_capped_run_whose_price_list_could_not_be_fetched_runs_uncapped_and_says_so(self):
        said = []
        b, o = definitions.get("benchmark", "fakebench", ROOT), definitions.get("agent", "fake", ROOT)
        kw = dict(model="m-1", provider="custom", jobs_root=self.tmp, concurrency=2, env=self.env, unsandboxed=True, max_usd=0.5)
        job_dir = run.run(b, o, name="uncapped", say=said.append, prices_unreachable="could not fetch the price list: offline", **kw)
        self.assertIn("warning: no spending cap: the price list could not be fetched, and m-1 has no price "
                      "(could not fetch the price list: offline)", said)
        with open(os.path.join(job_dir, "result.json")) as f:
            self.assertNotIn("budget", json.load(f))
        with open(os.path.join(job_dir, "progress.jsonl")) as f:
            units = [e for e in map(json.loads, f) if e.get("stage") == "units" and e.get("state") == "start"]
        self.assertEqual(units[0]["detail"], "no spending cap: the price list could not be fetched, and m-1 has no price")
        with self.assertRaises(run.Refused) as e:                                       # the list reached, the model not in it
            run.run(b, o, name="capped", say=lambda s: None, **kw)
        self.assertIn("a spending cap needs a price for every model the run calls, and there is none for m-1", str(e.exception))

    def test_a_stopped_run_runs_nothing_again(self):
        Echo.status = 429
        b = dict(definitions.get("benchmark", "fakebench", ROOT), datasets=[{"id": "responding", "units": 3}])
        r = run.Run(b, definitions.get("agent", "fake", ROOT), model="m-1", provider="custom", jobs_root=self.tmp,
                    concurrency=1, env=self.env, say=lambda s: None, unsandboxed=True, dataset="responding", retries=1)
        real = r.unit

        def unit(*a):
            res = real(*a)
            if res and res["trial_name"].startswith("model__"):
                r._stopped.set()                 # a Stop as the rate-limited unit ends
            return res
        r.unit = unit
        job_dir = r.start()
        self.assertFalse(os.path.exists(os.path.join(job_dir, "retried")))
        got, _ = self.outcomes(job_dir)
        self.assertEqual(got["model"].outcome, classify.RATE_LIMITED)
        with open(os.path.join(job_dir, "progress.jsonl")) as f:
            self.assertFalse(any("again" in (json.loads(line).get("detail") or "") for line in f))   # no round said that never ran

    def test_a_stop_during_a_retry_leaves_the_try_before_as_the_attempt(self):
        """A retry runs
        on the run's own thread, where a Stop lands: whether the retry was waiting
        or running, the attempt keeps the try it had, counted."""
        Echo.status = 429
        b = dict(definitions.get("benchmark", "fakebench", ROOT), datasets=[{"id": "responding", "units": 3}])
        for where in ("waiting", "running"):
            with self.subTest(where=where):
                r = run.Run(b, definitions.get("agent", "fake", ROOT), model="m-1", provider="custom", jobs_root=self.tmp,
                            concurrency=1, env=self.env, say=lambda s: None, unsandboxed=True, dataset="responding", retries=1,
                            name=f"stopped-{where}")

                def unit(i, u, rr=1, retry=0, real=r.unit, r=r, where=where):
                    if retry:
                        if where == "running":       # broken off as it ran: a folder, no result
                            os.makedirs(os.path.join(r.job_dir, r.trial_name(i, u, rr), "workspace"))
                        raise SystemExit(143)
                    return real(i, u, rr, retry)
                r.unit = unit
                with self.assertRaises(SystemExit):
                    r.start()
                got, j = self.outcomes(r.job_dir)
                self.assertEqual(len(j.trials), 3)
                self.assertEqual((got["model"].outcome, got["model"].n_retries), (classify.RATE_LIMITED, 0))
                self.assertFalse(os.path.exists(os.path.join(r.job_dir, "retried")))   # the try before is back; nothing beside it
                with open(os.path.join(r.job_dir, "result.json")) as f:
                    self.assertEqual(json.load(f)["stats"]["n_errored_trials"], 1)

    def test_an_attempt_that_spent_its_own_cap_is_not_tried_again(self):
        """The cap per unit is the attempt's, all its tries together: one that
        spent it is not run again, one that did not is."""
        real_prompt = acp.Client.prompt

        def prompt(client, sid, text, timeout=600):
            out = real_prompt(client, sid, text, timeout=timeout)
            if text == "model hi":
                tries.append(text)
                if len(tries) == 1:
                    raise acp.AgentFailed("the agent's process exited with 1")    # after its one call, paid for
            return out

        prices = {"m-1": {"input": 1.0, "output": 10.0, "max_output": 10}}            # a call: 11 in, 3 out, 0.000041 USD
        for cap, again in ((0.00004, False), (0.001, True)):
            tries = []
            with self.subTest(cap=cap), mock.patch.object(acp.Client, "prompt", prompt):
                job_dir = self.go("fakebench", "fake", dataset="responding", name=f"capped-{again}", retries=1,
                                  prices=prices, max_usd_per_unit=cap)
                self.assertEqual(len(tries), 2 if again else 1)
                self.assertEqual(os.path.exists(os.path.join(job_dir, "retried")), again)
                got, j = self.outcomes(job_dir)
                self.assertEqual(got["model"].outcome, classify.FAILED_VERIFICATION if again else classify.AGENT_ERROR)
                # the run's cost: the counted try's; of all tries, retried, the try before it too, both paid for
                self.assertAlmostEqual(j.total_cost_usd, 0.000041)
                self.assertAlmostEqual(j.total_cost_all_tries_usd, 0.000041 * (2 if again else 1))

    def test_a_driver_that_did_not_answer_in_its_time_is_not_asked_again(self):
        """A score with no reply in its time is the benchmark's: a retry would run
        the agent again, paid for, to meet the same wait. One that broke is retried."""
        real = jsonl.Proc.request

        def request(proc, op, timeout=600, **kw):
            if op == "score" and kw.get("unit") == "model" and not scored:
                scored.append(op)
                raise (jsonl.NoReply if kind == "no-reply" else jsonl.Failed)(f"score: {kind}")
            return real(proc, op, timeout=timeout, **kw)

        for kind in ("no-reply", "broke"):
            scored = []
            with self.subTest(kind=kind), mock.patch.object(jsonl.Proc, "request", request):
                job_dir = self.go("fakebench", "fake", dataset="responding", name=f"driver-{kind}", retries=1)
                retried = os.path.exists(os.path.join(job_dir, "retried"))
                self.assertEqual(retried, kind == "broke")
                if not retried:
                    got, _ = self.outcomes(job_dir)
                    with open(os.path.join(got["model"].dir, "result.json")) as f:
                        self.assertEqual(json.load(f)["exception_info"]["retryable"], False)

    def test_a_rate_limits_retry_waits_as_long_as_the_provider_said(self):
        Echo.limited, Echo.retry_after = 1, "2"     # the first call refused: call again in 2 s, not the 0.5 s pause
        job_dir = self.go("fakebench", "fake", dataset="responding", name="said-wait", retries=1)
        (kept,) = os.listdir(os.path.join(job_dir, "retried"))
        with open(os.path.join(job_dir, "retried", kept, "result.json")) as f:
            first = json.load(f)
        with open(os.path.join(job_dir, kept.rpartition(".try-")[0], "result.json")) as f:
            second = json.load(f)
        ended, began = (datetime.fromisoformat(x.replace("Z", "+00:00")) for x in (first["finished_at"], second["started_at"]))
        self.assertGreaterEqual((began - ended).total_seconds(), 1.5)

    def test_without_a_retry_the_providers_pause_still_holds_the_next_unit_back(self):
        Echo.limited, Echo.retry_after = 1, "2"
        job_dir = self.go("fakebench", "fake", dataset="responding", name="said-pause")      # no retries: the default
        with open(os.path.join(job_dir, "progress.jsonl")) as f:
            pauses = [float(m[1]) for line in f if (m := re.search(r"no unit starts for ([0-9.]+) s", json.loads(line).get("detail") or ""))]
        self.assertTrue(pauses and pauses[0] >= 1.5, pauses)       # the provider's 2 s, not the 0.5 s pause

    def test_a_unit_a_guard_asked_to_stop_is_not_run_again(self):
        Echo.status = 429
        b = dict(definitions.get("benchmark", "fakebench", ROOT), datasets=[{"id": "responding", "units": 3}])
        r = run.Run(b, definitions.get("agent", "fake", ROOT), model="m-1", provider="custom", jobs_root=self.tmp,
                    concurrency=1, env=self.env, say=lambda s: None, unsandboxed=True, dataset="responding", retries=1)
        real = r.unit

        def unit(*a):
            res = real(*a)
            if res and res["trial_name"].startswith("model__"):
                with open(os.path.join(r.job_dir, res["trial_name"], ".work", "relay", relay.STOP), "w") as f:
                    f.write("batch cap\n")
            return res
        r.unit = unit
        job_dir = r.start()
        self.assertFalse(os.path.exists(os.path.join(job_dir, "retried")))
        got, _ = self.outcomes(job_dir)
        self.assertEqual(got["model"].outcome, classify.RATE_LIMITED)

    def test_a_feature_run_drives_the_feature_through_its_port(self):
        job_dir = self.go("fakememo", "fakemem")
        got, j = self.outcomes(job_dir)
        self.assertEqual(set(got), {"q1", "q2"})
        self.assertTrue(all(t.outcome == classify.SCORED and t.score == 1.0 for t in got.values()))   # a score, no pass
        # a Module has no setup of its own: its process answers nothing until its first request
        self.assertTrue(all(t.dur_agent_setup is None and t.dur_agent is not None for t in got.values()))
        self.assertEqual(self.windows(job_dir, "q1__")[2], ["env_setup", "agent_run", "verify"])
        trial = [d for d in os.listdir(job_dir) if d.startswith("q1__")][0]
        with open(os.path.join(job_dir, trial, "agent", "trajectory.json")) as f:
            t = json.load(f)
        names = [s["tool_calls"][0]["function_name"] for s in t["steps"] if s.get("tool_calls")]
        self.assertEqual(names, ["fakemem.add"] * 3 + ["fakemem.recall"])
        self.assertIn("green", t["steps"][-1]["message"])
        asked = {}
        for unit in ("q1", "q2"):
            trial = [d for d in os.listdir(job_dir) if d.startswith(unit + "__")][0]
            with open(os.path.join(job_dir, trial, "agent", "trajectory.json")) as f:
                asked[unit] = [s["tool_calls"][0]["arguments"] for s in json.load(f)["steps"] if s.get("tool_calls")][-1]
        # the question's own date reaches the memory; a question without one sends none
        self.assertEqual(asked, {"q1": {"question": "What colour is the bike?", "date": "2023/05/30 (Tue) 23:40"},
                                 "q2": {"question": "What was lunch?"}})
        # what a job records and a driver is shown keeps the word version 1 fixed
        with open(os.path.join(job_dir, "config.json")) as f:
            self.assertEqual(json.load(f)["standard"]["kind"], "capability")
        with open(os.path.join(job_dir, trial, "result.json")) as f:
            self.assertEqual(json.load(f)["standard"]["family"], "capability")
        self.assertTrue(os.path.isfile(os.path.join(job_dir, trial, "agent", "capability.log")))
        roles = [os.path.join(d, n) for d, _, names in os.walk(os.path.join(job_dir, trial)) for n in names if n == "roles.json"]
        with open(roles[0]) as f:
            self.assertEqual(json.load(f)[-1], "capability")

    def test_a_modules_agent_limit_bounds_each_add_and_recall_not_the_whole(self):
        """A memory adds a unit's sessions one by one: three adds of 0.6 s each pass an agent limit of
        1 s, which each fits and their sum does not. A cap on model calls is an agent's alone: a
        Module's route carries the benchmark's reader too, so a Module run refuses it."""
        here = os.path.join(self.tmp, "slowmem")
        os.makedirs(here)
        src = definitions.get("module", "fakemem", ROOT)
        with open(os.path.join(src["_here"], "capability.py")) as f:
            code = f.read()
        with open(os.path.join(here, "capability.py"), "w") as f:
            f.write("import time\n" + code.replace('    if req["op"] == "add":\n', '    if req["op"] == "add":\n        time.sleep(0.6)\n'))
        slow = dict(src, _here=here)
        b = definitions.get("benchmark", "fakememo", ROOT)
        jobs = os.path.join(self.tmp, "jobs")
        job_dir = run.run(b, slow, model="m-1", provider="custom", jobs_root=jobs, concurrency=2, env=self.env,
                          say=lambda s: None, unsandboxed=True, timeouts={"agent": 1})
        got, _ = self.outcomes(job_dir)
        self.assertTrue(all(t.outcome == classify.SCORED for t in got.values()), {u: t.outcome for u, t in got.items()})
        with self.assertRaisesRegex(run.Refused, "max-calls"):
            run.run(b, src, model="m-1", provider="custom", jobs_root=jobs, env=self.env, say=lambda s: None,
                    unsandboxed=True, max_calls=5)

    def test_missing_proofs_allow_a_run_without_overriding_reference_limits(self):
        bench = definitions.get("benchmark", "fakebench", ROOT)
        agent = dict(definitions.get("agent", "fake", ROOT), proven={})
        kwargs = dict(model="m-1", provider="custom", jobs_root=self.tmp, env=self.env, unsandboxed=True, limit=1)
        directory = run.run(bench, agent, **kwargs)
        self.assertEqual(agent["proven"], {})
        results, _ = self.outcomes(directory)
        self.assertEqual([t.outcome for t in results.values()], [classify.RESOLVED])
        with self.assertRaisesRegex(run.Refused, "reference agent"):
            run.Run(bench, dict(agent, only_for=["elsewhere"]), **kwargs)

    def test_a_pair_that_does_not_fit_is_refused_before_anything_starts(self):
        with self.assertRaisesRegex(run.Refused, "takes a Module"):
            self.go("fakememo", "fake")
        self.assertEqual(os.listdir(self.tmp), [])

    def test_an_agent_run_needs_an_explicit_yes_to_running_unsandboxed(self):
        b = definitions.get("benchmark", "fakebench", ROOT)
        a = definitions.get("agent", "fake", ROOT)
        with self.assertRaisesRegex(run.Refused, "not a sandbox"):
            run.Run(b, a, model="m", provider="custom", env={"MODEL_API_URL": "http://127.0.0.1:9/v1"})

    def test_selected_auxiliary_files_are_downloaded_and_given_only_to_the_driver(self):
        import hashlib
        from unittest import mock
        from nullius.standard.requirements import install
        b = definitions.get("benchmark", "fakebench", ROOT)
        b["files"] = {"keys": {"url": "https://example.org/keys.json", "sha256": hashlib.sha256(b"{}").hexdigest()}}
        b["options"] = {
            "retrieve": {"summary": "retrieve", "values": ["off", "on"], "default": "off"},
            "expand": {"summary": "expand", "values": ["off", "on"], "default": "on", "when": {"retrieve": ["on"]},
                       "needs": {"on": {"files": ["keys"]}}}}
        a = definitions.get("agent", "fake", ROOT)
        for active in (False, True):
            r = run.Run(b, a, model="m-1", provider="custom", env=self.env, unsandboxed=True,
                        jobs_root=self.tmp, bench_options={"retrieve": "on" if active else "off"})
            with mock.patch.object(install, "packages", return_value=""), \
                    mock.patch.object(install, "download", return_value="/checked/keys.json") as downloaded:
                r.ready()
            self.assertEqual(downloaded.call_count, int(active))
            self.assertEqual(r.file_env, {"NULLIUS_FILE_KEYS": "/checked/keys.json"} if active else {})
            r.image = "check-image"
            engine = {run.container.CHECK_ENGINE: '["podman"]'}
            with mock.patch.object(run.jsonl, "Proc") as proc, mock.patch.object(run.container, "check_env", return_value=engine):
                r.driver()
                self.assertEqual(proc.call_args.args[2].get("NULLIUS_FILE_KEYS"), "/checked/keys.json" if active else None)
                self.assertEqual(proc.call_args.args[2][run.container.CHECK_ENGINE], engine[run.container.CHECK_ENGINE])
                self.assertEqual(proc.call_args.args[2][run.container.CHECK_IMAGE], "check-image")
            if active:
                with mock.patch.object(install, "download", side_effect=install.InstallFailed("sha256 differs")):
                    with self.assertRaisesRegex(run.Refused, "sha256"):
                        r.ready()

    def test_a_driver_that_ended_is_started_again_for_the_next_unit(self):
        """A request with no reply in its time closes the driver (a reader
        that retries without end): the worker's next unit gets a new one."""
        b = definitions.get("benchmark", "fakebench", ROOT)
        o = definitions.get("agent", "fake", ROOT)
        r = run.Run(b, o, model="m-1", provider="custom", env=self.env, unsandboxed=True, jobs_root=self.tmp)
        r.up, r.data = None, None                    # what ready() finds before the first unit
        try:
            first = r.driver()
            self.assertIs(r.driver(), first)
            first.request("units", dataset=b["datasets"][0]["id"])
            first.close()
            again = r.driver()
            self.assertIsNot(again, first)
            self.assertTrue(again.request("units", dataset=b["datasets"][0]["id"])["units"])
        finally:
            for d in r.drivers:
                d.close()

    def test_the_official_judge_and_simulator_are_named_as_the_provider_serves_them(self):
        b = dict(definitions.get("benchmark", "fakebench", ROOT), simulator={"model": "gpt-4.1-2025-04-14", "says": "a customer"})
        b["score"] = dict(b["score"], judge={"model": "gpt-4o-2024-08-06", "says": "a judge"})
        o = definitions.get("agent", "fake", ROOT)
        env = dict(self.env, OPENROUTER_API_KEY="k")
        r = run.Run(b, o, model="openai/gpt-4o-mini", provider="openrouter", env=env, unsandboxed=True, jobs_root=self.tmp)
        self.assertEqual((r.judge_model, r.simulator_model), ("openai/gpt-4o-2024-08-06", "openai/gpt-4.1-2025-04-14"))
        typed = run.Run(b, o, model="m", provider="openrouter", env=env, unsandboxed=True, jobs_root=self.tmp,
                        judge_model="anthropic/claude-x", simulator_model="openai/gpt-5")
        self.assertEqual((typed.judge_model, typed.simulator_model), ("anthropic/claude-x", "openai/gpt-5"))   # what was typed goes as typed
        # a simulator scoped to other datasets: this one's run asks none, and refuses its own provider
        scoped = dict(b, simulator=dict(b["simulator"], datasets=["talk"]), datasets=b["datasets"] + [{"id": "talk", "units": 1}])
        for ds, want in (("all", None), ("talk", "openai/gpt-4.1-2025-04-14")):
            r = run.Run(scoped, o, model="m", provider="openrouter", env=env, unsandboxed=True, jobs_root=self.tmp, dataset=ds)
            self.assertEqual(r.simulator_model, want)
        with self.assertRaisesRegex(run.Refused, "--simulator-provider: .* has no user simulator"):
            run.Run(scoped, o, model="m", provider="openrouter", env=dict(env, OPENAI_API_KEY="k"), unsandboxed=True,
                    jobs_root=self.tmp, dataset="all", simulator_provider="openai")

    def test_an_experiment_judge_runs_only_as_the_model_the_run_names(self):
        b = definitions.get("benchmark", "fakebench", ROOT)
        b["score"] = dict(b["score"], experiment_judge={"label": "A judge", "model": "its-source-model", "says": "a judge"})
        o, env = definitions.get("agent", "fake", ROOT), dict(self.env, OPENROUTER_API_KEY="k")
        none = run.Run(b, o, model="m", provider="openrouter", env=env, unsandboxed=True, jobs_root=self.tmp)
        named = run.Run(b, o, model="m", provider="openrouter", env=env, unsandboxed=True, jobs_root=self.tmp, judge_model="openai/gpt-4o-mini")
        self.assertEqual((none.judge_model, none.judge(None, "u")), (None, {}))          # never its source's model by default
        self.assertEqual(named.judge_model, "openai/gpt-4o-mini")

    def test_a_judge_refused_by_its_provider_is_the_units_infrastructure_not_a_miss(self):
        here = os.path.join(self.tmp, "judged")
        os.makedirs(here)
        with open(os.path.join(here, "driver.py"), "w") as f:
            f.write(JUDGED_DRIVER)
        b = dict(definitions.get("benchmark", "fakebench", ROOT), _here=here, driver={"command": ["python3", "{here}/driver.py"]})
        b["score"] = dict(b["score"], judge={"model": "the-judge", "says": "a judge"})
        Echo.refused = "the-judge"
        job_dir = run.run(b, definitions.get("agent", "fake", ROOT), model="m-1", provider="custom", jobs_root=self.tmp,
                          concurrency=1, env=self.env, say=lambda s: None, unsandboxed=True, limit=1)
        (t,) = parse.parse_job(job_dir).trials
        self.assertEqual(t.exception_type, "RateLimitError")
        self.assertIn(t.outcome, classify.INFRA_OUTCOMES)

    def test_a_driver_writes_beside_the_job_never_into_its_catalogue_folder(self):
        """tau2 writes its embeddings cache relative to its working
        directory: from the catalogue folder that wrote into the package, or
        into the runner snapshot, which then refused every later run."""
        here = os.path.join(self.tmp, "bench")
        os.makedirs(here)
        with open(os.path.join(here, "driver.py"), "w") as f:
            f.write(CWD_DRIVER)
        b = dict(definitions.get("benchmark", "fakebench", ROOT), _here=here, driver={"command": ["python3", "{here}/driver.py"]})
        job_dir = run.run(b, definitions.get("agent", "fake", ROOT), model="m-1", provider="custom", jobs_root=self.tmp,
                          concurrency=1, env=self.env, say=lambda s: None, unsandboxed=True, limit=1)
        self.assertEqual(os.listdir(here), ["driver.py"])
        self.assertTrue(os.path.isfile(os.path.join(job_dir, ".work", "driver", "data", ".cache")))

    def test_the_agents_limit_is_its_whole_conversation_and_a_run_may_force_it(self):
        """``--timeout agent`` bounds the agent's whole work on a unit: every
        turn of a conversation and the user's between them, though no one
        reply comes near it. The config records what the run forced."""
        here = os.path.join(self.tmp, "slow")
        os.makedirs(here)
        with open(os.path.join(here, "driver.py"), "w") as f:
            f.write(SLOW_CHAT_DRIVER)
        b = dict(definitions.get("benchmark", "fakebench", ROOT), _here=here,
                 needs=["agent.task/v1", "agent.conversation/v1"], driver={"command": ["python3", "{here}/driver.py"]})
        t0 = time.time()
        job_dir = run.run(b, definitions.get("agent", "fake", ROOT), model="m-1", provider="custom", jobs_root=self.tmp,
                          concurrency=1, env=self.env, say=lambda s: None, unsandboxed=True, limit=1,
                          timeouts={"agent": 2, "score": 30}, max_turns=50)
        self.assertLess(time.time() - t0, 30)                    # 50 turns of 0.6 s would be 30 s
        by_unit, _ = self.outcomes(job_dir)
        self.assertEqual(by_unit["a"].exception_type, "AgentTimeoutError")
        self.assertIn("did not end its work in 2 s", by_unit["a"].exception_message)
        with open(os.path.join(job_dir, "config.json")) as f:
            std = json.load(f)["standard"]
        self.assertEqual((std["timeouts"], std["max_turns"]), ({"agent": 2.0, "score": 30.0}, 50))
        # its last allowed turn done in time, the user's reply after it is past the agent's limit
        job_dir = run.run(b, definitions.get("agent", "fake", ROOT), model="m-1", provider="custom", jobs_root=self.tmp,
                          concurrency=1, env=self.env, say=lambda s: None, unsandboxed=True, limit=1,
                          timeouts={"agent": 0.5, "score": 30}, max_turns=1)
        by_unit, _ = self.outcomes(job_dir)
        self.assertEqual((by_unit["a"].exception_type, by_unit["a"].reward), ("", 1.0))
        for bad in ({"agent": 0}, {"agent": run.MAX_TIMEOUT_SECONDS + 1}, {"lunch": 5}, {"agent": True}, {"agent": "x"}):
            with self.assertRaises(run.Refused, msg=bad):
                run.forced_timeouts(bad)

    def test_a_units_agent_past_its_cap_on_model_calls_is_the_agents_and_is_not_checked(self):
        """``max_calls`` counts the whole unit: four turns of one call each pass a cap of
        three in the fourth, though no turn alone comes near it. The unit is the agent's
        error, never scored; the next unit has calls of its own."""
        here = os.path.join(self.tmp, "calling")
        os.makedirs(here)
        with open(os.path.join(here, "driver.py"), "w") as f:
            f.write(CALLING_CHAT_DRIVER)
        b = dict(definitions.get("benchmark", "fakebench", ROOT), _here=here,
                 needs=["agent.task/v1", "agent.conversation/v1"], driver={"command": ["python3", "{here}/driver.py"]})
        job_dir = run.run(b, definitions.get("agent", "fake", ROOT), model="m-1", provider="custom", jobs_root=self.tmp,
                          concurrency=1, env=self.env, say=lambda s: None, unsandboxed=True, max_calls=3)
        by_unit, _ = self.outcomes(job_dir)
        for u in ("a", "b"):
            self.assertEqual((by_unit[u].exception_type, by_unit[u].outcome), (relay.CALLS_ERROR, classify.AGENT_ERROR), u)
            self.assertIsNone(by_unit[u].reward, u)
        with open(os.path.join(job_dir, "config.json")) as f:
            self.assertEqual(json.load(f)["standard"]["max_calls"], 3)
        with self.assertRaises(run.Refused):
            run.run(b, definitions.get("agent", "fake", ROOT), model="m-1", provider="custom", jobs_root=self.tmp,
                    env=self.env, say=lambda s: None, unsandboxed=True, max_calls=0)

    def test_a_running_units_steps_and_calls_reach_the_live_feed_before_its_end(self):
        """The progress file setup names and the relay's record of the agent's calls: on the feed as
        ``trial.progress`` before the unit's end, with the run's cap on calls, and folded onto the board."""
        here = os.path.join(self.tmp, "counted")
        os.makedirs(here)
        with open(os.path.join(here, "driver.py"), "w") as f:
            f.write(PROGRESS_DRIVER)
        b = dict(definitions.get("benchmark", "fakebench", ROOT), _here=here, driver={"command": ["python3", "{here}/driver.py"]})
        job_dir = run.run(b, definitions.get("agent", "fake", ROOT), model="m-1", provider="custom", jobs_root=self.tmp,
                          concurrency=1, env=self.env, say=lambda s: None, unsandboxed=True, max_calls=5)
        with open(os.path.join(job_dir, "events.jsonl")) as f:
            events = [json.loads(l) for l in f]
        kinds = [e["event"] for e in events]
        counts = [e for e in events if e["event"] == "trial.progress"]
        self.assertTrue(counts)
        last = counts[-1]
        self.assertEqual({k: last.get(k) for k in ("task", "step", "step_limit", "calls", "calls_limit", "n_input_tokens",
                                                   "n_cache_tokens", "n_output_tokens", "cost_usd")},
                         {"task": "p", "step": 2, "step_limit": 9, "calls": 1, "calls_limit": 5, "n_input_tokens": 11,
                          "n_cache_tokens": 0, "n_output_tokens": 3, "cost_usd": None})
        self.assertLess(events.index(last), kinds.index("trial.end"))
        self.assertEqual(kinds[-1], "job.end")
        t = live.load(os.path.join(job_dir, "events.jsonl")).snapshot()["trials"][0]
        self.assertEqual((t["step"], t["step_limit"], t["calls"], t["calls_limit"], t["outcome"]), (2, 9, 1, 5, "resolved"))

    def test_a_simulated_user_opens_the_conversation_and_speaks_through_its_route(self):
        """A benchmark whose user a model plays (``simulator``): its first
        turn, asked with nothing said, follows setup's prompt; every turn is
        given the simulator's route, recorded beside the unit's calls."""
        here = os.path.join(self.tmp, "chat")
        os.makedirs(here)
        with open(os.path.join(here, "driver.py"), "w") as f:
            f.write(CHAT_DRIVER)
        b = dict(definitions.get("benchmark", "fakebench", ROOT), _here=here,
                 needs=["agent.task/v1", "agent.conversation/v1"], driver={"command": ["python3", "{here}/driver.py"]},
                 simulator={"model": "the-user", "says": "a customer"})
        self.assertEqual(definitions.problems(b, "benchmark"), [])
        o = definitions.get("agent", "fake", ROOT)
        job_dir = run.run(b, o, model="m-1", provider="custom", jobs_root=self.tmp, concurrency=1, env=self.env, say=lambda s: None,
                          unsandboxed=True, limit=1, simulator_model="another-user")
        trial = os.path.join(job_dir, [t for t in os.listdir(job_dir) if "__u" in t][0])
        with open(os.path.join(trial, "verifier", "score.json")) as f:
            detail = json.load(f)["detail"]
        # the fake agent says each prompt back upper-cased: the first is setup's, then the user's opening
        self.assertEqual(detail["said"][0], "INTRO\n\nYOU SAID: OPEN")
        self.assertEqual(detail["routes"], ["another-user"] * 2)
        with open(os.path.join(job_dir, "events.jsonl")) as f:
            clocks = [e for e in map(json.loads, f) if e["event"] == "trial.phase" and e["phase"] == "agent_run"]
        self.assertEqual(len(detail["said"]), 2)
        self.assertEqual(len(clocks), 1)                 # one limit for the whole conversation: one clock, never restarted
        self.assertTrue(all(e["timeout_sec"] for e in clocks))
        with open(os.path.join(trial, ".work", "relay", "u0000-simulator.jsonl")) as f:
            self.assertEqual([json.loads(l)["model"] for l in f], ["another-user"] * 2)
        self.assertFalse(os.path.exists(os.path.join(trial, ".work", "relay", "u0000.jsonl")))   # not the agent's calls
        with open(os.path.join(job_dir, "config.json")) as f:
            self.assertEqual(json.load(f)["standard"]["simulator"], "another-user")
        # a control holds no conversation: no route is asked, no key is needed
        b["controls"] = {"nop": {"source": "nullius", "from": "nothing said"}}
        job_dir = run.run(b, definitions.control(b, "nop"), model="", provider="custom", jobs_root=self.tmp, env={},
                          say=lambda s: None, limit=1, name="nop")
        with open(os.path.join(job_dir, "config.json")) as f:
            self.assertNotIn("simulator", json.load(f)["standard"])

    def test_desktop_contacts_get_a_simulator_route_without_opening_a_conversation(self):
        here = os.path.join(self.tmp, "desktop-contacts")
        os.makedirs(here)
        driver = CHAT_DRIVER.replace('def turn(unit, dir, transcript, simulator=None):',
                                     'def turn(unit, dir, transcript, simulator=None):\n    raise AssertionError("no conversation")')
        driver = driver.replace('"turn": turn,',
                                '"turn": turn, "task_given": lambda unit, dir, simulator: {"reply": ask(simulator, "contact")},')
        with open(os.path.join(here, "driver.py"), "w") as f:
            f.write(driver)
        b = dict(definitions.get("benchmark", "fakebench", ROOT), _here=here, needs=["agent.computer/v1"],
                 driver={"command": ["python3", "{here}/driver.py"], "task_given": True},
                 simulator={"model": "contact-model", "says": "desktop contacts"})
        o = definitions.get("agent", "fake", ROOT)
        job_dir = run.run(b, o, model="m-1", provider="custom", jobs_root=self.tmp, concurrency=1, env=self.env,
                          say=lambda s: None, unsandboxed=True, limit=1)
        trial = os.path.join(job_dir, [t for t in os.listdir(job_dir) if "__u" in t][0])
        with open(os.path.join(trial, "verifier", "score.json")) as f:
            detail = json.load(f)["detail"]
        self.assertEqual(detail["said"], ["INTRO"])
        self.assertEqual(detail["routes"], ["contact-model"])
        with open(os.path.join(trial, ".work", "relay", "u0000-simulator.jsonl")) as f:
            self.assertEqual([json.loads(line)["model"] for line in f], ["contact-model"])

    def test_a_conversation_the_upstream_starts_again_is_a_new_session(self):
        """A driver's ``turn`` may answer ``restart`` (its upstream retried the
        conversation): the agent gets a new session, told setup's prompt again
        with the user's first message."""
        here = os.path.join(self.tmp, "again")
        os.makedirs(here)
        with open(os.path.join(here, "driver.py"), "w") as f:
            f.write(CHAT_DRIVER.replace('''    return {"message": ask(simulator, "more")}''',
                                        '''    return {"message": ask(simulator, "again"), "restart": True}'''))
        b = dict(definitions.get("benchmark", "fakebench", ROOT), _here=here,
                 needs=["agent.task/v1", "agent.conversation/v1"], driver={"command": ["python3", "{here}/driver.py"]},
                 simulator={"model": "the-user", "says": "a customer"})
        o = definitions.get("agent", "fake", ROOT)
        with mock.patch.object(acp.Client, "new_session", autospec=True, side_effect=acp.Client.new_session) as opened:
            job_dir = run.run(b, o, model="m-1", provider="custom", jobs_root=self.tmp, concurrency=1, env=self.env,
                              say=lambda s: None, unsandboxed=True, limit=1)
        trial = os.path.join(job_dir, [t for t in os.listdir(job_dir) if "__u" in t][0])
        with open(os.path.join(trial, "verifier", "score.json")) as f:
            detail = json.load(f)["detail"]
        self.assertEqual(detail["said"], ["INTRO\n\nYOU SAID: OPEN", "INTRO\n\nYOU SAID: AGAIN"])
        self.assertEqual(opened.call_count, 2)
        # its setup ended with its first session: the second is part of its run
        w, res, phases, told = self.windows(job_dir, os.path.basename(trial))
        self.assertEqual(phases.count("agent_setup"), 1)
        self.assertEqual(w["agent_setup"][1], w["agent_execution"][0])
        with open(os.path.join(trial, "agent", "acp.jsonl")) as f:
            self.assertGreaterEqual(json.loads(f.readline())["t"], w["agent_execution"][0])

    def test_a_simulator_needs_a_conversation_or_a_desktop_hook(self):
        b = definitions.get("benchmark", "fakebench", ROOT)
        self.assertIn("simulator: only a benchmark that needs agent.conversation/v1",
                      " ".join(definitions.problems(dict(b, simulator={"model": "u", "says": "x"}), "benchmark")))
        self.assertIn("simulator: {model",
                      " ".join(definitions.problems(dict(b, simulator={"model": "a user"}), "benchmark")))
        desktop = dict(b, needs=["agent.computer/v1"], simulator={"model": "u", "says": "contacts"})
        self.assertIn("simulator: a desktop benchmark needs driver.task_given",
                      " ".join(definitions.problems(desktop, "benchmark")))
        desktop["driver"] = dict(b["driver"], task_given=True)
        self.assertEqual(definitions.problems(desktop, "benchmark"), [])
        for bad in ({"nowhere": "x/y"}, {"openrouter": "a user"}, {}):
            self.assertIn("score.judge.served_as: {provider",
                          " ".join(definitions.problems(dict(b, score=dict(b["score"], judge={"model": "j", "says": "x", "served_as": bad})), "benchmark")))

    def test_a_container_run_holds_its_job_name_on_the_machine_and_clears_what_a_killed_run_left(self):
        """Containers and their networks carry the job's name alone, whichever jobs folder holds the job: while a run
        holds the name another is refused, and the holder first removes what a killed run under it left. A run on
        local processes holds no name."""
        from unittest import mock
        from nullius.standard.backends import container
        b, a = definitions.get("benchmark", "fakebench", ROOT), definitions.get("agent", "fake", ROOT)
        make = lambda folder, **kw: run.Run(b, a, model="m", provider="custom", env={"MODEL_API_URL": "http://127.0.0.1:9/v1"},
                                            jobs_root=os.path.join(self.tmp, folder), name="boxed", **kw)
        with mock.patch.object(container, "unusable", return_value=None), mock.patch.object(container, "sweep") as sweep:
            first, second = make("a", backend="container"), make("b", backend="container")
            with first.name_held():
                sweep.assert_called_once_with("boxed")
                with self.assertRaisesRegex(run.Refused, "another run under the job name boxed is running"):
                    second.start()
                self.assertFalse(os.path.exists(os.path.join(self.tmp, "b")))     # refused before it writes
                with make("c", unsandboxed=True).name_held():
                    pass
            with second.name_held():                                              # let go with the first
                pass
            self.assertEqual(sweep.call_count, 2)
            self.assertFalse(os.path.exists(run.name_lock("boxed")))              # no file kept for it

    def test_the_container_backend_needs_no_yes_but_a_usable_engine(self):
        from unittest import mock
        from nullius.standard.backends import container
        b = definitions.get("benchmark", "fakebench", ROOT)
        a = definitions.get("agent", "fake", ROOT)
        env = {"MODEL_API_URL": "http://127.0.0.1:9/v1"}
        with mock.patch.object(container, "unusable", return_value="docker is not installed on this machine"):
            with self.assertRaisesRegex(run.Refused, "container backend cannot run here: docker is not installed"):
                run.Run(b, a, model="m", provider="custom", env=env, backend="container")
        with mock.patch.object(container, "unusable", return_value=None):
            self.assertEqual(run.Run(b, a, model="m", provider="custom", env=env, backend="container").backend, "container")
            self.assertEqual(run.Run(b, a, model="m", provider="custom", env=env, backend="docker").backend, "container")
        with self.assertRaisesRegex(run.Refused, "backend 'vm'"):
            run.Run(b, a, model="m", provider="custom", env=env, unsandboxed=True, backend="vm")

    def test_docker_verifier_keeps_host_context_when_driver_home_is_isolated(self):
        b = definitions.get("benchmark", "fakebench", ROOT)
        a = definitions.get("agent", "fake", ROOT)
        host = os.path.join(self.tmp, "host-home")
        with mock.patch.object(container, "unusable", return_value=None), \
                mock.patch.dict(os.environ, {"HOME": host}, clear=True), \
                mock.patch.object(container, "_context", return_value={"DOCKER_HOST": "unix:///run/alt.sock"}), \
                mock.patch.object(run.jsonl, "Proc") as proc:
            r = run.Run(b, a, model="m", provider="custom", env=self.env,
                        backend="docker", jobs_root=self.tmp)
            r.image, r.up, r.data = "fixture-image", None, None
            r.driver()
            environment = proc.call_args.args[2]
            self.assertNotEqual(environment["HOME"], host)
            self.assertEqual(environment["DOCKER_HOST"], "unix:///run/alt.sock")
            self.assertNotIn("DOCKER_CONFIG", environment)
            self.assertEqual(environment[container.CHECK_IMAGE], "fixture-image")

    def test_a_docker_original_setups_driver_starts_in_its_setup_container(self):
        b = definitions.get("benchmark", "fakebench", ROOT)
        a = definitions.get("agent", "fake", ROOT)
        started = []

        class Setup:
            image = "nullius/setup:fixture"

            def start(self, env, cwd, log, **kw):
                started.append((env, cwd, log, kw))
                return mock.Mock(p=None)
        with mock.patch.object(container, "unusable", return_value=None):
            r = run.Run(b, a, model="m", provider="custom", env=self.env, backend="docker", jobs_root=self.tmp)
        r.bench = dict(r.bench, environments={"e": {"summary": "s", "needs_secrets": [
            {"name": "TOOL_KEY", "to": "driver"},
            {"name": "TOOL_FILE", "to": "driver", "kind": "file", "path": "/opt/tool.lic", "env": "TOOL_FILE_PATH"},
            {"name": "TOOL_SERVER", "to": "driver", "kind": "server"},
            {"name": "AGENT_ONLY", "to": "agent"}]}})
        r.licences = run.Licences(r.bench, {"TOOL_KEY": {"kind": "value", "value": "fixture-key"},
                                            "TOOL_FILE": {"kind": "file", "path": "/held/tool.lic"},
                                            "TOOL_SERVER": {"kind": "server", "value": "127.0.0.1:27000"},
                                            "AGENT_ONLY": {"kind": "value", "value": "never-the-driver"}})
        r.up, r.data, r.setup_driver = "/upstream", "/data", Setup()
        with mock.patch.object(run.install, "driver_argv", side_effect=AssertionError("started on this machine")):
            d = r.driver()
            self.assertIs(r.driver(), d)                                         # kept for the thread's next unit
        self.assertEqual(len(started), 1)
        env, cwd, log, kw = started[0]
        self.assertEqual((env["NULLIUS_UPSTREAM"], env["NULLIUS_DATASET"], env["TOOL_KEY"], env["TOOL_FILE_PATH"]),
                         ("/upstream", "/data", "fixture-key", "/held/tool.lic"))
        self.assertNotIn("AGENT_ONLY", env)
        self.assertEqual((kw["files"], kw["servers"]), (["/held/tool.lic"], ["TOOL_SERVER"]))
        self.assertTrue(cwd.startswith(r.job_dir) and log.startswith(r.job_dir))
        self.assertEqual(r.drivers, [d])

    def test_on_the_docker_backend_the_agent_is_installed_in_the_base_image_whatever_this_machine(self):
        from unittest import mock
        from nullius.standard.backends import container
        from nullius.standard.requirements import install
        b = definitions.get("benchmark", "fakebench", ROOT)
        a = definitions.get("agent", "fake", ROOT)
        env = {"MODEL_API_URL": "http://127.0.0.1:9/v1"}
        with mock.patch.object(container, "unusable", return_value=None), \
                mock.patch.object(container, "present", return_value=True), \
                mock.patch.object(container, "base_image", return_value="nullius/base:x"):
            for backend, unsandboxed in (("container", False), ("local", True)):
                r = run.Run(b, a, model="m", provider="custom", env=env, backend=backend, unsandboxed=unsandboxed,
                            jobs_root=os.path.join(self.tmp, "jobs"), say=lambda s: None)
                with self.subTest(backend=backend), mock.patch.object(install, "packages", return_value=self.tmp) as pk:
                    r.ready()
                    kw = pk.call_args.kwargs
                    if backend == "container":     # the Linux base image's tools and libc, never this machine's
                        self.assertEqual(kw["image"], "nullius/base:x")
                        self.assertEqual(kw["run_in"](["uv", "venv"], "/w")[-3:], ["nullius/base:x", "uv", "venv"])
                    else:
                        self.assertEqual((kw["image"], kw["run_in"]), (None, None))

    def test_a_model_door_that_fails_to_open_still_writes_the_jobs_result(self):
        from unittest import mock
        from nullius.standard.backends import container
        b = definitions.get("benchmark", "fakebench", ROOT)
        a = definitions.get("agent", "fake", ROOT)
        env = {"MODEL_API_URL": "http://127.0.0.1:9/v1"}
        with mock.patch.object(container, "unusable", return_value=None), mock.patch.object(container, "sweep"), \
                mock.patch.object(container, "present", return_value=True), \
                mock.patch.object(container, "base_image", return_value="img"), \
                mock.patch.object(container.Loopback, "start", side_effect=OSError("cannot bind")):
            with self.assertRaisesRegex(OSError, "cannot bind"):
                run.run(b, a, model="m", provider="custom", env=env, backend="container", jobs_root=os.path.join(self.tmp, "jobs"),
                        say=lambda s: None, limit=1)
        (job,) = os.listdir(os.path.join(self.tmp, "jobs"))
        self.assertTrue(os.path.exists(os.path.join(self.tmp, "jobs", job, "result.json")))

    def test_a_missing_key_is_refused(self):
        b = definitions.get("benchmark", "fakebench", ROOT)
        a = definitions.get("agent", "fake", ROOT)
        with self.assertRaisesRegex(run.Refused, "OPENAI_API_KEY is not set"):
            run.Run(b, a, model="m", provider="openai", env={}, unsandboxed=True)


class Feed:
    """The live feed's writer, as the ticker sees it: what it was told, in order."""

    def __init__(self, hold: float = 0):
        self.lines, self.hold = [], hold

    def emit(self, event, trial=None, **data):
        time.sleep(self.hold)
        self.lines.append((event, trial, {k: v for k, v in data.items() if v is not None}))


class TickerTest(unittest.TestCase):
    """The job's ticker against a fake unit: a trial folder with a progress file and a relay's record."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.trial = os.path.join(self.tmp, "trial")
        self.relay = os.path.join(self.trial, ".work", "relay")
        os.makedirs(self.relay)
        self.record = os.path.join(self.relay, "u0000.jsonl")
        self.progress = os.path.join(self.trial, ".work", "progress.json")
        self.feed = Feed()
        self.ticker = run.Ticker(self.feed, every=3600)          # ticked by hand

    def write(self, text, path=None):
        with open(path or self.progress, "w") as f:
            f.write(text if isinstance(text, str) else json.dumps(text))

    def call(self, status=200, usage=None, cost=None, path="/chat/completions", end="\n"):
        rec = {"t0": 1.0, "t1": 2.0, "path": path, "model": "m", "status": status}
        if status == 200:
            rec["reply"] = {"usage": usage or {"input": 10, "output": 2, "cached": 4}}
        if cost is not None:
            rec["cost_usd"] = cost
        with open(self.record, "a") as f:
            f.write(json.dumps(rec) + end)

    def told(self):
        return [d for e, _, d in self.feed.lines if e == "trial.progress"]

    def test_a_count_is_sent_when_it_changes_and_never_when_it_does_not(self):
        self.ticker.watch("x", task="u", agent="a", trial=self.trial, record=self.record, progress=".work/progress.json")
        self.ticker.tick()
        self.assertEqual(self.told(), [])                         # nothing to read yet: nothing said, no zero made up
        self.write({"steps": 0, "steps_limit": 100, "ended": "", "open": 1})
        self.ticker.tick()
        self.ticker.tick()
        self.assertEqual(self.told(), [{"task": "u", "agent": "a", "step": 0, "step_limit": 100}])
        self.call(cost=0.002)
        self.ticker.tick()
        self.call(status=429)                                     # no success, but the rejected request is visible
        self.write({"steps": 0, "steps_limit": 100, "ended": "", "open": 0})   # what the board does not show changed
        self.ticker.tick()
        self.write({"steps": 1, "steps_limit": 100, "ended": "", "open": 0})
        self.ticker.tick()
        said = self.told()
        self.assertEqual(len(said), 4)
        self.assertEqual((said[2]["failed_requests"], said[2]["request_error"]), (1, "agent: HTTP 429"))
        self.assertEqual(said[1], {"task": "u", "agent": "a", "step": 0, "step_limit": 100, "calls": 1, "n_input_tokens": 10,
                                   "n_cache_tokens": 4, "n_output_tokens": 2, "cost_usd": 0.002})
        self.assertEqual((said[3]["step"], said[3]["calls"]), (1, 1))

    def test_a_missing_half_written_or_unreadable_progress_file_gives_no_event_and_no_error(self):
        self.ticker.watch("x", task="u", agent="a", trial=self.trial, progress=".work/progress.json")
        outside = os.path.join(self.tmp, "outside.json")
        self.write({"steps": 3, "steps_limit": 5}, outside)
        for case, make in (("missing", lambda: None),
                           ("half written", lambda: self.write('{"steps": 3, "steps_li')),
                           ("not an object", lambda: self.write("[3, 5]")),
                           ("steps not a number", lambda: self.write({"steps": "3", "steps_limit": 5})),
                           ("steps a boolean", lambda: self.write({"steps": True, "steps_limit": 5})),
                           ("too long", lambda: self.write({"steps": 3, "steps_limit": 5, "pad": "x" * run.PROGRESS_BYTES})),
                           ("a folder", lambda: os.mkdir(self.progress)),
                           ("a pipe", lambda: os.mkfifo(self.progress)),
                           ("a link out of the trial", lambda: os.symlink(outside, self.progress)),
                           ("a link inside it", lambda: (self.write({"steps": 3, "steps_limit": 5}, self.progress + ".real"),
                                                         os.symlink(self.progress + ".real", self.progress)))):
            with self.subTest(case):
                if os.path.isdir(self.progress) and not os.path.islink(self.progress):
                    os.rmdir(self.progress)
                elif os.path.lexists(self.progress):
                    os.remove(self.progress)
                make()
                self.ticker.tick()                                # returns at once, and raises nothing
                self.assertEqual(self.told(), [])
        os.remove(self.progress)
        self.write({"steps": 3, "steps_limit": 5})
        if os.geteuid() != 0:                                     # root reads a file whatever its mode
            os.chmod(self.progress, 0)
            self.ticker.tick()
            self.assertEqual(self.told(), [])
            os.chmod(self.progress, 0o600)
        self.ticker.tick()
        self.assertEqual(self.told(), [{"task": "u", "agent": "a", "step": 3, "step_limit": 5}])
        self.write('{"steps": 4')                                 # half written again: the last value stands, nothing sent
        self.ticker.tick()
        self.assertEqual(len(self.told()), 1)
        for given in (self.progress, "../outside.json", "..", 3, ""):   # only a path inside the trial is read
            with self.subTest(given=given):
                self.ticker.watch("y", task="v", agent="a", trial=self.trial, progress=given)
                self.ticker.tick()
                self.assertEqual([d for e, t, d in self.feed.lines if t == "y"], [])

    def test_progress_parent_links_are_refused(self):
        outside = os.path.join(self.tmp, "outside")
        os.mkdir(outside)
        self.write({"steps": 93, "steps_limit": 100}, os.path.join(outside, "progress.json"))
        self.write({"steps": 1, "steps_limit": 5})
        parent = os.path.join(self.trial, "linked")
        for target in (os.path.dirname(self.progress), outside):
            with self.subTest(target=os.path.basename(target)):
                self.feed.lines.clear()
                os.symlink(target, parent)
                try:
                    self.ticker.watch("x", task="u", agent="a", trial=self.trial, progress="linked/progress.json")
                    self.ticker.tick()
                    self.assertEqual(self.told(), [])
                finally:
                    os.unlink(parent)

    def test_progress_parent_replaced_after_first_read_cannot_escape(self):
        self.ticker.watch("x", task="u", agent="a", trial=self.trial, progress=".work/progress.json")
        self.write({"steps": 1, "steps_limit": 5})
        self.ticker.tick()
        self.assertEqual(self.told()[0]["step"], 1)
        self.write({"steps": 2, "steps_limit": 5})
        outside = os.path.join(self.tmp, "outside")
        os.mkdir(outside)
        self.write({"steps": 93, "steps_limit": 100}, os.path.join(outside, "progress.json"))
        opened = os.open
        swapped = []

        def replace_parent(path, flags, *args, **kwargs):
            if os.path.basename(path) == "progress.json" and not swapped:
                parent = os.path.dirname(self.progress)
                os.rename(parent, parent + ".saved")
                os.symlink(outside, parent)
                swapped.append(True)
            return opened(path, flags, *args, **kwargs)

        with mock.patch.object(run.os, "open", side_effect=replace_parent):
            self.ticker.tick()
        self.assertEqual(swapped, [True])
        self.assertTrue(all(d["step"] in (1, 2) and d["step_limit"] == 5 for d in self.told()))
        said = list(self.told())
        self.ticker.tick()
        self.assertEqual(self.told(), said)

    def test_a_unit_with_no_progress_file_sends_its_calls_alone(self):
        self.ticker.watch("x", task="u", agent="a", trial=self.trial, record=self.record, calls_limit=50)
        self.call(cost=0.001)
        self.call(path="/messages/count_tokens", usage={"input": 7})   # a token count: no call of the cap's
        with open(self.record, "a") as f:
            f.write('{"status": 200, "model": "m", "path": "/chat/completions"')   # the relay still writing it
        self.ticker.tick()
        self.assertEqual(self.told(), [{"task": "u", "agent": "a", "calls": 1, "calls_limit": 50, "n_input_tokens": 17,
                                        "n_cache_tokens": 4, "n_output_tokens": 2, "cost_usd": 0.001}])
        with open(self.record, "a") as f:
            f.write("}\n")
        self.ticker.tick()
        self.assertEqual(self.told()[-1]["calls"], 2)             # read once its line ended, and only once
        self.ticker.tick()
        self.assertEqual(len(self.told()), 2)

    def test_the_thread_ends_with_the_job_and_the_end_waits_one_tick_at_most(self):
        ticker = run.Ticker(self.feed, every=0.2).start()
        ticker.watch("x", task="u", agent="a", trial=self.trial, progress=".work/progress.json")
        self.write({"steps": 1, "steps_limit": 4})
        deadline = time.time() + 10
        while not self.told() and time.time() < deadline:
            time.sleep(0.05)
        self.assertEqual(self.told(), [{"task": "u", "agent": "a", "step": 1, "step_limit": 4}])   # ticked by itself
        t0 = time.time()
        ticker.close()
        self.assertLess(time.time() - t0, 0.2 + 0.5)
        self.assertFalse(ticker.thread.is_alive())
        self.write({"steps": 2, "steps_limit": 4})
        time.sleep(0.5)
        self.assertEqual(len(self.told()), 1)                     # ended: nothing more is read
        stuck = run.Ticker(Feed(hold=3), every=0.2).start()       # a tick that does not return: the end waits one tick
        stuck.watch("x", task="u", agent="a", trial=self.trial, progress=".work/progress.json")
        time.sleep(0.5)
        t0 = time.time()
        stuck.close()
        self.assertLess(time.time() - t0, 0.2 + 0.5)

    def test_a_unit_that_ends_between_two_ticks_has_its_last_count_sent(self):
        self.ticker.start()
        self.addCleanup(self.ticker.close)
        self.ticker.watch("x", task="u", agent="a", trial=self.trial, record=self.record, progress=".work/progress.json")
        self.write({"steps": 7, "steps_limit": 7, "ended": "steps", "open": 0})
        self.call()
        self.ticker.drop("x")
        self.assertEqual(self.told(), [{"task": "u", "agent": "a", "step": 7, "step_limit": 7, "calls": 1, "n_input_tokens": 10,
                                        "n_cache_tokens": 4, "n_output_tokens": 2}])
        self.call()
        self.ticker.tick()
        self.ticker.drop("x")                                     # dropped: read no more, and no error
        self.assertEqual(len(self.told()), 1)

    def test_run_ends_while_a_ticker_read_is_held(self):
        entered, release, scored, ended = (threading.Event() for _ in range(4))
        errors = []
        steps = run.Ticker._steps

        def held_steps(unit):
            entered.set()
            if not release.wait(5):
                raise AssertionError("the read was not released")
            steps(unit)

        def request(op, **kwargs):
            if op == "units":
                return {"units": ["one"]}
            if op == "setup":
                self.write({"steps": 1, "steps_limit": 5},
                           os.path.join(os.path.dirname(kwargs["dir"]), "progress.json"))
                return {"prompt": "hello", "progress": "progress.json"}
            if op == "score":
                if not entered.wait(3):
                    raise AssertionError("the ticker did not read")
                scored.set()
                return {"reward": 1.0, "passed": True, "detail": {}}
            raise AssertionError(op)

        bench = dict(definitions.get("benchmark", "fakebench", ROOT),
                     controls={"nop": {"source": "fixture", "from": "nothing"}})
        owner = run.Run(bench, definitions.control(bench, "nop"), model="", provider="custom",
                        jobs_root=self.tmp, env={}, say=lambda s: None, concurrency=1)

        def start():
            try:
                owner.start()
            except BaseException as error:
                errors.append(error)
            finally:
                ended.set()

        with mock.patch.object(owner, "driver", return_value=mock.Mock(request=request)), \
                mock.patch.object(run, "TICK_SECONDS", 0.05), \
                mock.patch.object(run.Ticker, "_steps", staticmethod(held_steps)):
            worker = threading.Thread(target=start)
            worker.start()
            try:
                self.assertTrue(scored.wait(3), errors)
                self.assertTrue(ended.wait(0.3), "the job waited on the ticker read")
                self.assertFalse(release.is_set())
                self.assertEqual(errors, [])
                with open(os.path.join(owner.job_dir, "result.json")) as f:
                    self.assertEqual(json.load(f)["stats"]["n_completed_trials"], 1)
            finally:
                release.set()
                worker.join(5)
                if getattr(owner, "ticker", None) is not None:
                    owner.ticker.close()
                    owner.ticker.thread.join(5)
                    self.assertFalse(owner.ticker.thread.is_alive())
                self.assertFalse(worker.is_alive())

    def test_the_container_and_boat_backends_give_the_same_record_and_nothing_raises(self):
        """A container's relay writes its record into the trial as this machine's user; a boat VM's relay runs
        here. Either is read as the local backend's; a record that cannot be read gives nothing."""
        from types import SimpleNamespace
        owner = SimpleNamespace(ticker=self.ticker, other={"key": "a"}, max_calls=None)
        sidecar = container.Unit("job", "u0000", self.relay, image="img", app="/app", base="http://127.0.0.1:9/v1", key="k")
        here = relay.Relay("http://127.0.0.1:9/v1", "k", os.path.join(self.tmp, "boat-relay"))
        self.call()
        with open(os.path.join(here.dir, "u0001.jsonl"), "w") as f:
            f.write(json.dumps({"status": 200, "model": "m", "path": "/chat/completions", "reply": {"usage": {"input": 1}}}) + "\n")
        os.mkdir(os.path.join(here.dir, "u0002.jsonl"))          # not a file: unreadable
        for name, rl, tag in (("container", sidecar, "u0000"), ("boat", here, "u0001"), ("unreadable", here, "u0002"),
                              ("no relay", None, "u0003")):
            run.Run.watch(owner, name, "u", self.trial, {}, rl, tag)
        self.ticker.tick()
        self.assertEqual({t: d["calls"] for e, t, d in self.feed.lines}, {"container": 1, "boat": 1})


if __name__ == "__main__":
    unittest.main()
