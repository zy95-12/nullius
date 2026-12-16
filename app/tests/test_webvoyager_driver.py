"""WebVoyager's driver: a stopped or timed-out runner leaves no process of its group, run.py gets no key of this
machine, a Chrome that starts only without its sandbox is started so, a judge out of time is the judge's failure,
and a run.py that never reached its first step is no score.
A fake upstream (run.py, prompts.py, evaluation/auto_eval.py) stands in for MinorJerry/WebVoyager."""
from __future__ import annotations

import importlib.util
import json
import os
import signal
import subprocess
import sys
import tempfile
import textwrap
import threading
import time
import unittest
from unittest import mock

from tests.execution_support import gone

HERE = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                    "nullius", "catalogue", "benchmarks", "webvoyager")
TASK = {"web_name": "ArXiv", "id": "ArXiv--0", "ques": "Find the latest preprint.", "web": "https://arxiv.org/"}
# a child that outlives its parent unless its process group is killed: its pid goes to CHILD
SPAWN = "import subprocess, sys, time; c = subprocess.Popen(['sleep', '60']); open(sys.argv[1], 'w').write(str(c.pid)); time.sleep(60)"


def load(up, dataset, selenium):
    spec = importlib.util.spec_from_file_location("webvoyager_driver", os.path.join(HERE, "driver.py"))
    module = importlib.util.module_from_spec(spec)
    with mock.patch.object(sys, "argv", ["driver.py", selenium]), \
            mock.patch.dict(os.environ, NULLIUS_UPSTREAM=up, NULLIUS_DATASET=dataset):
        spec.loader.exec_module(module)
    return module


class Case(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = tmp.name
        self.up = os.path.join(self.tmp, "up")
        os.makedirs(os.path.join(self.up, "evaluation"))
        self.write("prompts.py", "SYSTEM_PROMPT = 'You browse.'\n")
        self.dataset = os.path.join(self.tmp, "tasks.jsonl")
        with open(self.dataset, "w") as f:
            f.write(json.dumps(TASK) + "\n")
        self.selenium = os.path.join(self.tmp, "selenium")
        os.makedirs(self.selenium)
        self.dir = os.path.join(self.tmp, "unit")
        os.makedirs(self.dir)
        self.driver = load(self.up, self.dataset, self.selenium)

    def write(self, name, text):
        with open(os.path.join(self.up, name), "w") as f:
            f.write(textwrap.dedent(text))

    def answer(self, seconds=600):
        with mock.patch.dict(os.environ, NULLIUS_DATASET=self.dataset):
            return self.driver.answer(unit="ArXiv--0", dir=self.dir, setup="model", model="any",
                                      base_url="http://127.0.0.1:9/u1/v1", key="relay-word", deadline=time.time() + seconds)


class Answer(Case):
    def run_py(self, messages, log="INFO - Iter: 0\n"):
        """A run.py that writes what the real one writes for its task, its own environment beside it."""
        self.write("run.py", f"""
            import json, os, sys
            a = sys.argv
            out = os.path.join(a[a.index('--output_dir') + 1], '20260101_00_00_00', 'task' + json.loads(open(a[a.index('--test_file') + 1]).readline())['id'])
            os.makedirs(out)
            json.dump({messages!r}, open(os.path.join(out, 'interact_messages.json'), 'w'))
            open(os.path.join(out, 'agent.log'), 'w').write({log!r})
            json.dump({{'env': dict(os.environ), 'argv': a}}, open(os.path.join({self.tmp!r}, 'seen.json'), 'w'))
            """)

    def test_run_py_gets_the_relay_and_no_key_of_this_machine(self):
        self.run_py([{"role": "system", "content": "s"}, {"role": "user", "content": "u"},
                     {"role": "assistant", "content": "Thought: done.\nAction: ANSWER; 42"}])
        keys = {"OPENAI_API_KEY": "made-up-openai", "OPENROUTER_API_KEY": "made-up-openrouter",
                "ANTHROPIC_API_KEY": "made-up-anthropic", "HF_TOKEN": "made-up-hf"}
        with mock.patch.dict(os.environ, keys):
            got = self.answer()
        self.assertEqual(got["answer"], "Thought: done.\nAction: ANSWER; 42")
        with open(os.path.join(self.tmp, "seen.json")) as f:
            seen = json.load(f)
        self.assertEqual(seen["env"]["OPENAI_BASE_URL"], "http://127.0.0.1:9/u1/v1")
        self.assertEqual(seen["argv"][seen["argv"].index("--api_key") + 1], "relay-word")
        for name, value in keys.items():
            self.assertNotIn(name, seen["env"])
            self.assertNotIn(value, json.dumps(seen))

    def test_a_chrome_that_starts_only_without_its_sandbox_is_started_so(self):
        # Ubuntu 23.10+ gives a Chrome in a user's folder no sandbox: it stops at once, saying to use --no-sandbox
        chrome = os.path.join(self.selenium, "chrome", "linux64", "119.0.6045.105", "chrome")
        os.makedirs(os.path.dirname(chrome))
        said = os.path.join(self.tmp, "chrome-args")
        self.run_py([{"role": "system", "content": "s"}, {"role": "user", "content": "u"},
                     {"role": "assistant", "content": "Action: ANSWER; 42"}])
        for blocked in (True, False):
            with open(chrome, "w") as f:
                f.write(f'#!/bin/sh\necho "$@" >> {said}\n'
                        + ('case " $* " in *" --no-sandbox "*) exit 0;; esac\n'
                           'echo "No usable sandbox! ... you can try using --no-sandbox." >&2\nexit 134\n' if blocked else ""))
            os.chmod(chrome, 0o755)
            self.driver._sandboxless.cache_clear()
            self.answer()
            with open(os.path.join(self.tmp, "seen.json")) as f:
                env = json.load(f)["env"]
            if blocked:
                subprocess.run([env["SE_BROWSER_PATH"], "--version"], check=True)
                with open(said) as f:
                    self.assertEqual(f.read().splitlines()[-1], "--no-sandbox --version")
            else:
                self.assertNotIn("SE_BROWSER_PATH", env)

    def test_a_run_py_that_never_reached_its_first_step_is_no_score(self):
        self.run_py([{"role": "system", "content": "s"}],
                    log="INFO - Iter: 0\nERROR - Driver error when adding set-of-mark.\nERROR - net::ERR_NAME_NOT_RESOLVED\n")
        with self.assertRaisesRegex(self.driver.EnvironmentSetupError, "ERR_NAME_NOT_RESOLVED"):
            self.answer()

    def test_a_model_call_that_failed_at_the_first_step_is_left_to_the_relays_record(self):
        # run.py breaks on a failed call with the user message written: the relay's record says why, not the driver
        self.run_py([{"role": "system", "content": "s"}, {"role": "user", "content": "u"}],
                    log="INFO - Error occurred, retrying. Error type: AuthenticationError\n")
        self.assertEqual(self.answer()["answer"], "")

    def test_a_run_py_past_its_deadline_is_the_agents_time_out(self):
        self.write("run.py", "import time\ntime.sleep(60)\n")
        with self.assertRaisesRegex(self.driver.AgentTimeoutError, "time ran out"):   # a kind Nullius never retries
            self.answer(self.driver.MARGIN_SECONDS + 2)


class Judge(Case):
    def test_a_judge_out_of_time_is_the_judges_failure_with_its_log(self):
        self.write("evaluation/auto_eval.py", """
            import time
            from types import SimpleNamespace
            OpenAI = lambda **k: SimpleNamespace()
            def auto_eval_by_gpt4v(process_dir, openai_client, api_model, img_num):
                print('Calling gpt4v API to get the auto evaluation......', flush=True)
                print('Error code: 429 - rate limited', flush=True)
                time.sleep(60)
            """)
        task_dir = os.path.join(self.dir, "results", "t", "taskArXiv--0")
        os.makedirs(task_dir)
        with open(os.path.join(task_dir, "interact_messages.json"), "w") as f:
            json.dump([{"role": "system", "content": "s"}, {"role": "assistant", "content": "Action: ANSWER; 42"}], f)
        judge = {"model": "j", "base_url": "http://127.0.0.1:9/u1-judge/v1", "key": "relay-word"}
        t0 = time.monotonic()
        with mock.patch.dict(os.environ, NULLIUS_DATASET=self.dataset):
            with self.assertRaisesRegex(self.driver.VerifierTimeoutError, "429 - rate limited"):
                self.driver.score(unit="ArXiv--0", dir=self.dir, setup="original", judge=judge,
                                  deadline=time.time() + self.driver.MARGIN_SECONDS + 2)
        self.assertLess(time.monotonic() - t0, 45)


class ExternalAgent(Case):
    def run_py(self, *, child=None):
        self.write("run.py", f"""
            import json, os, re, subprocess, sys
            OpenAI = None
            def main():
                a = sys.argv
                out = os.path.join(a[a.index('--output_dir') + 1], 't', 'taskArXiv--0')
                os.makedirs(out)
                if {child!r}:
                    p = subprocess.Popen(['sleep', '60'])
                    open({child!r}, 'w').write(str(p.pid))
                messages = [{{'role': 'system', 'content': 'The upstream instructions.'}}]
                client = OpenAI(api_key='unused')
                for step in range(15):
                    open(os.path.join(out, 'screenshot' + str(step) + '.png'), 'wb').write(b'image')
                    messages.append({{'role': 'user', 'content': [{{'type': 'text', 'text': 'page ' + str(step)}},
                                      {{'type': 'image_url', 'image_url': {{'url': 'data:image/png;base64,aW1hZ2U='}}}}]}})
                    try:
                        response = client.chat.completions.create(messages=messages, timeout=30)
                    except RuntimeError:
                        break
                    text = response.choices[0].message.content
                    messages.append({{'role': 'assistant', 'content': text}})
                    parts = re.split(r'Thought:|Action:|Observation:', text)
                    if len(parts) > 2 and parts[2].strip().startswith('ANSWER; ') and parts[2].strip() != 'ANSWER;':
                        break
                json.dump(messages, open(os.path.join(out, 'interact_messages.json'), 'w'))
            """)

    def setup_agent(self, given=True):
        with mock.patch.dict(os.environ, NULLIUS_DATASET=self.dataset), \
                mock.patch.object(sys, "path", [HERE, *sys.path]):
            got = self.driver.setup("ArXiv--0", self.dir, participant="agent", deadline=time.time() + 30)
        self.addCleanup(self.driver.end, "ArXiv--0", self.dir)
        if given:
            self.driver.task_given("ArXiv--0")
        return got

    def mcp(self, setup):
        p = subprocess.Popen([sys.executable, os.path.join(HERE, "webvoyager_agent.py"), "mcp"],
                             env=dict(os.environ, **setup["mcp"][0]["env"]),
                             stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)

        def cleanup():
            p.stdin.close()
            p.wait(5)
            p.stdout.close()
        self.addCleanup(cleanup)

        def call(method, params=None):
            p.stdin.write(json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, "params": params or {}}) + "\n")
            p.stdin.flush()
            return json.loads(p.stdout.readline())["result"]
        return call

    def test_external_actions_run_upstream_and_its_judge_reads_the_actual_browser_evidence(self):
        self.run_py()
        setup = self.setup_agent(given=False)
        self.assertNotIn("The upstream instructions.", setup["prompt"])
        call = self.mcp(setup)
        self.assertIn("tools", call("initialize")["capabilities"])
        self.assertEqual([t["name"] for t in call("tools/list")["tools"]], ["observe", "act"])
        seen = call("tools/call", {"name": "observe"})
        self.assertFalse(seen["isError"])
        self.assertIn({"type": "text", "text": "The upstream instructions."}, seen["content"])
        self.assertIn({"type": "image", "mimeType": "image/png", "data": "aW1hZ2U="}, seen["content"])
        routing = seen["content"][-1]
        for protocol_name in ("act", "response", "ANSWER"):
            self.assertIn(protocol_name, setup["prompt"])
            self.assertIn(protocol_name, routing["text"])
        action = "Thought: read.\nAction: Click [4]"
        early = call("tools/call", {"name": "act", "arguments": {"response": action}})
        self.assertTrue(early["isError"])
        self.driver.task_given("ArXiv--0")
        got = call("tools/call", {"name": "act", "arguments": {"response": action}})
        self.assertIn({"type": "text", "text": "page 1"}, got["content"])
        self.assertEqual(got["content"][-1], routing)
        self.write("evaluation/auto_eval.py", """
            import json, os
            OpenAI = lambda **_: object()
            def auto_eval_by_gpt4v(process_dir, openai_client, api_model, img_num):
                messages = json.load(open(os.path.join(process_dir, 'interact_messages.json')))
                assert os.path.exists(os.path.join(process_dir, 'screenshot1.png'))
                assert messages[2]['content'] == 'Thought: read.\\nAction: Click [4]'
                return int(messages[-1]['content'] == 'Thought: Finished.\\nAction: ANSWER; 42')
            """)
        with mock.patch.dict(os.environ, NULLIUS_DATASET=self.dataset):
            scored = self.driver.score("ArXiv--0", self.dir, answer="42", deadline=time.time() + 300,
                                       judge={"model": "j", "base_url": "http://127.0.0.1:9", "key": "relay-word"})
        self.assertEqual((scored["reward"], scored["detail"]["steps"]), (1.0, 2))
        self.assertFalse(os.path.exists(os.path.join(self.dir, "control")))
        ended = call("tools/call", {"name": "act", "arguments": {"response": action}})
        self.assertIn("task has ended", ended["content"][0]["text"])

    def test_a_formatted_final_answer_is_kept_and_an_unfinished_final_still_writes_evidence(self):
        for answer in ("Thought: done.\nAction: ANSWER; 42", "Thought: act.\nAction: Click [4]"):
            with self.subTest(answer=answer):
                self.run_py()
                self.setup_agent()
                session = self.driver.SESSIONS["ArXiv--0"]
                self.assertTrue(session.finish(answer, time.time() + 10)["done"])
                with open(os.path.join(self.dir, "results", "t", "taskArXiv--0", "interact_messages.json")) as f:
                    messages = json.load(f)
                self.assertEqual(next(m["content"] for m in messages if m["role"] == "assistant"), answer)
                self.driver.end("ArXiv--0", self.dir)

    def test_ending_an_agent_unit_stops_its_browser_process_group(self):
        child = os.path.join(self.tmp, "browser-child")
        self.run_py(child=child)
        setup = self.setup_agent()
        with open(child) as f:
            pid = int(f.read())
        self.driver.end("ArXiv--0", self.dir)
        self.assertTrue(gone(pid))
        self.assertFalse(os.path.exists(setup["mcp"][0]["env"]["WEBVOYAGER_AT"]))


class Group(Case):
    def spawn(self):
        child = os.path.join(self.tmp, "child")
        argv = [sys.executable, "-c", SPAWN, child]
        return argv, child

    def child_pid(self, child):
        for _ in range(200):
            if os.path.exists(child):
                with open(child) as f:
                    pid = f.read()
                if pid:
                    return int(pid)
            time.sleep(0.05)
        self.fail("the runner started no child")

    def test_a_stopped_run_leaves_no_process_of_its_group(self):
        argv, child = self.spawn()
        pids = []
        stopper = threading.Thread(target=lambda: (pids.append(self.child_pid(child)), self.driver.CLOSED.set()))
        stopper.start()
        with self.assertRaises(self.driver.CancelledError):
            self.driver._run(argv, self.dir, dict(os.environ), time.monotonic() + 60, os.path.join(self.dir, "run.log"))
        stopper.join()
        self.assertTrue(gone(pids[0]))

    def test_a_run_out_of_time_leaves_no_process_of_its_group(self):
        argv, child = self.spawn()
        pids = []
        watcher = threading.Thread(target=lambda: pids.append(self.child_pid(child)))
        watcher.start()
        with self.assertRaisesRegex(self.driver.EnvironmentSetupError, "time ran out"):
            self.driver._run(argv, self.dir, dict(os.environ), time.monotonic() + 3, os.path.join(self.dir, "run.log"))
        watcher.join()
        self.assertTrue(gone(pids[0]))


if __name__ == "__main__":
    unittest.main()
