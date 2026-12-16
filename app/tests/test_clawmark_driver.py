"""ClawMark's driver: a task its framework could not run is no score, a credential stays out of what a trial
keeps, and a stopped unit leaves neither its runner nor its containers. A fake ``docker`` on PATH stands in."""
from __future__ import annotations

import importlib.util
import asyncio
import base64
import json
import os
import subprocess
import sys
import tempfile
import textwrap
import time
import unittest
from types import SimpleNamespace
from pathlib import Path
from unittest import mock

HERE = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                    "nullius", "catalogue", "benchmarks", "clawmark")
PNG = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+a8V0AAAAASUVORK5CYII=")
IMAGE = "/workspace/chart's $(touch marker).png"


def load(up):
    spec = importlib.util.spec_from_file_location("clawmark_driver", os.path.join(HERE, "driver.py"))
    module = importlib.util.module_from_spec(spec)
    with mock.patch.object(sys, "argv", ["driver.py", os.path.join(HERE, "runner.py")]), \
            mock.patch.object(sys, "path", list(sys.path)), mock.patch.dict(os.environ, NULLIUS_UPSTREAM=up):
        spec.loader.exec_module(module)
    return module


def stage(id, success=True, error="", checks=()):
    v = [{"id": c, "passed": p, "weight": 1.0} for c, p in checks]
    return {"id": id, "success": success, "error": error, "verification": v,
            "verification_score": sum(x["passed"] for x in v) / len(v) if v else -1.0}


class Score(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = tmp.name
        self.driver = load(tmp.name)

    def scored(self, *stages, score=0.5, log=""):
        out = os.path.join(self.dir, "results", "m", "t")
        os.makedirs(out)
        rubric = [v for s in stages for v in s["verification"]]
        with open(os.path.join(out, "result.json"), "w") as f:
            json.dump({"task_id": "t", "score": score, "stages": list(stages), "rubric": rubric}, f)
        with open(os.path.join(self.dir, "clawmark.log"), "w") as f:
            f.write(log)
        return self.driver.score(unit="eda__task1", dir=self.dir, setup="original")

    def test_the_upstreams_score_with_its_checks(self):
        got = self.scored(stage("stage0", checks=[("A", True), ("B", False)]),
                          log="12:00:00 ERROR clawmark: Checker 'B' raised: no sheet\n")
        self.assertEqual(got["reward"], 0.5)
        self.assertEqual((got["detail"]["checks_passed"], got["detail"]["checks_failed"], got["detail"]["checks_raised"]),
                         ("1 of 2", ["B"], ["B"]))

    def test_an_agents_failed_stage_is_scored(self):
        got = self.scored(stage("stage0", success=False, error="the agent exited 1", checks=[("A", False)]), score=0.0)
        self.assertEqual(got["reward"], 0.0)

    def test_a_stage_the_framework_could_not_run_is_no_score(self):
        with self.assertRaisesRegex(Exception, "could not run stage1: Notion API"):
            self.scored(stage("stage0", checks=[("A", True)]), stage("stage1", success=False, error="Notion API error 401"), score=1.0)

    def test_no_result_is_no_score(self):
        with self.assertRaisesRegex(Exception, "no result.json"):
            self.driver.score(unit="eda__task1", dir=self.dir, setup="original")

    def test_a_credential_the_agent_repeated_is_not_kept(self):
        google = os.path.join(self.dir, "google.json")
        with open(google, "w") as f:
            json.dump({"refresh_token": "made-up-refresh"}, f)
        kept = os.path.join(self.dir, "results")
        os.makedirs(kept)
        with open(os.path.join(kept, "messages.jsonl"), "w") as f:
            f.write("made-up-notion made-up-refresh words")
        self.driver._redact(kept, self.driver._hidden({"NOTION_AGENT_KEY": "made-up-notion", "GOOGLE_CREDENTIALS_PATH": google}))
        with open(os.path.join(kept, "messages.jsonl")) as f:
            self.assertEqual(f.read(), "[redacted] [redacted] words")

    def test_a_run_past_its_deadline_is_the_agents_time_out_or_its_checks(self):
        d, runner, unit = self.driver, os.path.join(self.dir, "runner.py"), os.path.join(self.dir, "unit")
        with open(runner, "w") as f:
            f.write("import sys\nsys.stdin.read()\n")                     # ends once its stdin closes, as runner.py does
        with mock.patch.object(d, "RUNNER", runner), mock.patch.object(d, "_image"), \
                mock.patch.object(d, "_compose", return_value="compose.yaml"), \
                mock.patch.object(d, "_task", return_value=mock.Mock(environments=[])):
            for kind, ask in (("AgentTimeoutError", lambda: d.answer("eda__task1", unit, "original", "m", "u", "k", deadline=0)),
                              ("VerifierTimeoutError", lambda: d.score("eda__task1", unit, deadline=0))):   # the null control
                with self.subTest(kind=kind):
                    with self.assertRaisesRegex(RuntimeError, "the unit's time ran out") as e:
                        ask()
                    self.assertEqual(type(e.exception).__name__, kind)       # a kind Nullius never retries


class Stop(unittest.TestCase):
    def test_the_runner_ends_once_its_driver_is_gone_and_removes_the_units_containers(self):
        with tempfile.TemporaryDirectory() as d:
            os.makedirs(os.path.join(d, "clawmark", "sandbox"))
            open(os.path.join(d, "clawmark", "__init__.py"), "w").close()
            with open(os.path.join(d, "clawmark", "main.py"), "w") as f:
                f.write("import asyncio, sys\n"
                        "async def run():\n"
                        "    try:\n        print('started', flush=True)\n        await asyncio.sleep(60)\n"
                        "    finally:\n        print('cleaned up', flush=True)\n"
                        "def main():\n    asyncio.run(run())\n")
            fake = os.path.join(d, "docker")
            with open(fake, "w") as f:
                f.write(f'#!/bin/sh\necho "$*" >> {d}/asked\n[ "$1" = ps ] && echo cid1\n[ "$1" = inspect ] && echo proj\nexit 0\n')
            os.chmod(fake, 0o755)
            env = dict(os.environ, PATH=d + os.pathsep + os.environ["PATH"], PYTHONPATH=d, ANTHROPIC_API_BASE="https://example.org")
            p = subprocess.Popen([sys.executable, os.path.join(HERE, "runner.py"), "/unit/compose.yaml"], env=env,
                                 stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, start_new_session=True)
            self.addCleanup(p.kill)
            self.assertEqual(p.stdout.readline(), "started\n")
            t0 = time.time()
            p.stdin.close()
            self.assertEqual(p.stdout.read(), "cleaned up\n")
            self.assertEqual(p.wait(30), 130)
            p.stdout.close()
            self.assertLess(time.time() - t0, 30)
            with open(os.path.join(d, "asked")) as f:
                asked = f.read()
            self.assertIn("label=com.docker.compose.project.config_files=/unit/compose.yaml", asked)
            self.assertIn("rm -f -v cid1", asked)


class ExternalAgent(unittest.TestCase):
    """The real driver, runner, socket and MCP transport around a two-day upstream fixture."""
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = tmp.name
        package = os.path.join(self.root, "src", "clawmark")
        os.makedirs(os.path.join(package, "sandbox"))
        open(os.path.join(package, "__init__.py"), "w").close()
        with open(os.path.join(package, "sandbox", "base.py"), "w") as f:
            f.write("from dataclasses import dataclass\n@dataclass\nclass ExecResult:\n"
                    "    stdout: str\n    stderr: str\n    return_code: int\n")
        with open(os.path.join(package, "main.py"), "w") as f:
            f.write(textwrap.dedent('''\
                import asyncio, json, os, shlex, shutil, stat
                from pathlib import Path
                from .sandbox.base import ExecResult
                class Sandbox:
                    def __init__(self):
                        self.commands = []
                    async def exec(self, command, timeout_sec=300):
                        self.commands.append(command)
                        if command.startswith("python3 -c "):
                            image = Path("images") / Path(shlex.split(command)[-1]).name
                            info = image.lstat()
                            return ExecResult(stdout=str(info.st_size if stat.S_ISREG(info.st_mode) else -1), stderr="", return_code=0)
                        return ExecResult(stdout="ran " + command, stderr="", return_code=0)
                    async def download_file(self, remote_path, local_path):
                        remote_path = shlex.split(remote_path)[0]
                        with open("downloaded.jsonl", "a") as f:
                            f.write(json.dumps(remote_path) + "\\n")
                        shutil.copyfile(Path("images") / Path(remote_path).name, local_path)
                class Orchestrator:
                    def __init__(self):
                        self.sandbox = Sandbox()
                    async def _send_to_agent(self, **kw):
                        raise AssertionError("the bundled agent must not run")
                async def run():
                    runner = Orchestrator()
                    stages = []
                    try:
                        for day in (1, 2):
                            result = await runner._send_to_agent(message=f"Day {day}: upstream instructions", timeout_sec=30)
                            passed = f"day{day}" in runner.sandbox.commands and result.stdout == f"finished {day}"
                            stages.append({"id": f"stage{day}", "success": True, "error": "",
                                           "verification": [{"id": f"check{day}", "passed": passed}],
                                           "verification_score": float(passed)})
                        path = Path("results/external-agent/task/result.json")
                        path.parent.mkdir(parents=True)
                        rubric = [c for s in stages for c in s["verification"]]
                        path.write_text(json.dumps({"score": sum(c["passed"] for c in rubric) / 2,
                                                    "stages": stages, "rubric": rubric}))
                    finally:
                        Path("cleaned").touch()
                def main():
                    asyncio.run(run())
                '''))
        docker = os.path.join(self.root, "docker")
        with open(docker, "w") as f:
            f.write("#!/bin/sh\nexit 0\n")
        os.chmod(docker, 0o755)
        self.driver = load(self.root)
        self.unit = "eda__task1"
        self.directory = os.path.join(self.root, "trial", "workspace")
        self.images = Path(self.directory, "images")
        self.images.mkdir(parents=True)
        (self.images / Path(IMAGE).name).write_bytes(PNG)
        for patch in (mock.patch.dict(os.environ, PATH=self.root + os.pathsep + os.environ["PATH"]),
                      mock.patch.object(self.driver, "_image", return_value="image"),
                      mock.patch.object(self.driver, "_compose", return_value="compose.yaml"),
                      mock.patch.object(self.driver, "_account_env", return_value={"NOTION_AGENT_KEY": "made-up-notion"}),
                      mock.patch.object(self.driver, "_task", return_value=mock.Mock(environments=[], prompt="task"))):
            patch.start()
            self.addCleanup(patch.stop)
        self.addCleanup(self.driver.end, self.unit, self.directory)

    def start(self):
        setup = self.driver.setup(self.unit, self.directory, participant="agent", deadline=time.time() + 10)
        self.assertIn("Day 1: upstream instructions", setup["prompt"])
        self.assertEqual(setup["mcp"][0]["server"], "sandbox")
        self.driver.task_given(self.unit, self.directory, deadline=time.time() + 10)
        proc = subprocess.Popen([sys.executable, os.path.join(HERE, "clawmark_bridge.py")],
                                env=dict(os.environ, **setup["mcp"][0]["env"]),
                                stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
        def stop():
            proc.stdin.close()
            proc.wait(5)
            proc.stdout.close()
        self.addCleanup(stop)
        self.mcp = proc

    def call(self, method, params=None):
        self.mcp.stdin.write(json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, "params": params or {}}) + "\n")
        self.mcp.stdin.flush()
        return json.loads(self.mcp.stdout.readline())["result"]

    def test_external_agent_commands_and_replies_reach_each_days_checks(self):
        self.start()
        self.assertEqual(self.call("initialize")["serverInfo"]["name"], "clawmark")
        self.assertEqual([t["name"] for t in self.call("tools/list")["tools"]], ["exec", "read_image"])
        image = self.call("tools/call", {"name": "read_image", "arguments": {"path": IMAGE}})
        self.assertFalse(image["isError"])
        self.assertEqual(image["content"], [{"type": "image", "mimeType": "image/png", "data": base64.b64encode(PNG).decode()}])
        with open(os.path.join(self.directory, "downloaded.jsonl")) as f:
            self.assertEqual(json.loads(f.read()), IMAGE)
        stale = self.driver.STATE[self.unit].stage
        for day in (1, 2):
            result = self.call("tools/call", {"name": "exec", "arguments": {"command": f"day{day}"}})
            self.assertFalse(result["isError"])
            self.assertIn(f"ran day{day}", result["content"][0]["text"])
            turn = self.driver.turn(self.unit, self.directory, [{"role": "agent", "text": f"finished {day}"}],
                                    deadline=time.time() + 10)
            if day == 1:
                self.assertEqual(turn, {"message": "Day 2: upstream instructions"})
                for op, args in (("exec", {"command": "stale"}), ("read_image", {"path": IMAGE})):
                    with self.subTest(op=op), self.assertRaisesRegex(RuntimeError, "this day has ended"):
                        self.driver.request(self.driver.STATE[self.unit].socket, {"op": op, "stage": stale, **args}, 5)
            else:
                self.assertEqual(turn, {"done": True})
        score = self.driver.score(self.unit, self.directory, deadline=time.time() + 10)
        self.assertEqual(score["reward"], 1.0)
        self.assertEqual(score["detail"]["checks_passed"], "2 of 2")
        evidence = os.path.join(self.root, "trial", "agent")
        os.makedirs(evidence)
        with open(os.path.join(evidence, "acp.jsonl"), "w") as f:
            f.write("made-up-notion")
        outside = os.path.join(self.root, "outside")
        os.makedirs(outside)
        with open(os.path.join(outside, "keep"), "w") as f:
            f.write("made-up-notion")
        os.symlink(outside, os.path.join(self.directory, "outside"))
        self.driver.end(self.unit, self.directory)
        self.assertFalse(self.driver.STATE)
        with open(os.path.join(evidence, "acp.jsonl")) as f:
            self.assertEqual(f.read(), "[redacted]")
        with open(os.path.join(outside, "keep")) as f:
            self.assertEqual(f.read(), "made-up-notion")

    def test_image_reads_reject_links_oversized_files_and_non_images(self):
        self.start()
        (self.images / "text.png").write_text("not an image")
        (self.images / "link.png").symlink_to(self.images / Path(IMAGE).name)
        with (self.images / "large.png").open("wb") as f:
            f.truncate(12 * 1024 * 1024 + 1)
        for path, error in (("/workspace/link.png", "regular file"), ("/workspace/large.png", "12 MiB"),
                            ("/workspace/text.png", "supports PNG")):
            with self.subTest(path=path):
                result = self.call("tools/call", {"name": "read_image", "arguments": {"path": path}})
                self.assertTrue(result["isError"])
                self.assertIn(error, result["content"][0]["text"])
        with open(os.path.join(self.directory, "downloaded.jsonl")) as f:
            self.assertEqual([json.loads(line) for line in f], ["/workspace/text.png"])

    def test_ending_an_agent_unit_stops_its_waiting_stage_and_cleans_up(self):
        self.start()
        state = self.driver.STATE[self.unit]
        self.driver.end(self.unit, self.directory)
        self.assertFalse(state.thread.is_alive())
        self.assertTrue(os.path.isfile(os.path.join(self.directory, "cleaned")))
        self.assertFalse(os.path.exists(state.tmp))


class StageTiming(unittest.IsolatedAsyncioTestCase):
    async def test_days_wait_for_delivery_and_command_cleanup_precedes_their_checks(self):
        module = load("/tmp")
        bridge_module = sys.modules[module.request.__module__]
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(sys.modules, {
                "clawmark.sandbox.base": SimpleNamespace(ExecResult=SimpleNamespace)}):
            bridge = bridge_module.Bridge(os.path.join(tmp, "socket"))
            self.addCleanup(bridge.close)
            cleaned = asyncio.Event()

            class Sandbox:
                async def exec(self, command, timeout_sec):
                    await asyncio.sleep(timeout_sec + 0.03)
                    cleaned.set()
                    return SimpleNamespace(stdout="", stderr="timed out", return_code=-1)

            sent = asyncio.create_task(bridge.send(Sandbox(), "Day 1", 0.04))
            await asyncio.sleep(0.06)
            self.assertFalse(sent.done(), "an undelivered day has no running timer")
            await bridge.give(1)
            await asyncio.sleep(0)
            command = asyncio.create_task(bridge.execute(1, "work", 300))
            result = await sent
            self.assertTrue(cleaned.is_set(), "checkers must wait for sandbox.exec to finish")
            self.assertEqual(result.return_code, -1)
            await command

    async def test_image_download_cleanup_precedes_the_expired_days_checks(self):
        module = load("/tmp")
        bridge_module = sys.modules[module.request.__module__]
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(sys.modules, {
                "clawmark.sandbox.base": SimpleNamespace(ExecResult=SimpleNamespace)}):
            bridge = bridge_module.Bridge(os.path.join(tmp, "socket"))
            self.addCleanup(bridge.close)
            cleaned = asyncio.Event()

            class Sandbox:
                async def exec(self, command, timeout_sec):
                    return SimpleNamespace(stdout=str(len(PNG)), stderr="", return_code=0)

                async def download_file(self, remote_path, local_path):
                    await asyncio.sleep(0.07)
                    local_path.write_bytes(PNG)
                    cleaned.set()

            sent = asyncio.create_task(bridge.send(Sandbox(), "Day 1", 0.04))
            await asyncio.sleep(0)
            await bridge.give(1)
            await asyncio.sleep(0)
            reading = asyncio.create_task(bridge.read_image(1, "/workspace/picture.png"))
            result = await sent
            self.assertTrue(cleaned.is_set(), "checkers must wait for sandbox.download_file to finish")
            self.assertEqual(result.return_code, -1)
            with self.assertRaisesRegex(RuntimeError, "this day has ended"):
                await reading


if __name__ == "__main__":
    unittest.main()
