"""Starting a run from the builder and following it: the plan posted, the
target checked against Settings, the harbor on the target's PATH named for
the script, the run followed by id, stopped by id; the guards a mutation
takes. The execution's runners are fakes."""
from __future__ import annotations

import errno
import io
import json
import os
import re
import shlex
import shutil
import subprocess
import tempfile
import threading
import time
import unittest
from contextlib import ExitStack, redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from nullius import execution, hosts, workspace, workspace_cli
from nullius.runs import parse
from .test_routes import web

APP = Path(__file__).resolve().parents[1]

# A Harbor τ³ config with defaults omitted.
TAU3_SMOKE = {
    "job_name": "tau3-smoke-tau3-llm-agent", "jobs_dir": "/tmp/runs/tau3-smoke/jobs",
    "agent_timeout_multiplier": 1.0, "n_concurrent_trials": 10, "retry": {"max_retries": 3},
    "agents": [{"name": "tau3_llm_agent:Tau3LLMAgent", "model_name": "openrouter/meta/muse-spark-1.3-contributor",
                "kwargs": {"seed": 300, "tool_timeout_sec": 300}}],
    "datasets": [{"path": "/tmp/tasks/tau3-banking", "task_names": ["*banking*"], "n_tasks": 2}],
}


def like_links(html):
    return re.findall(r'href="([^"]*)"[^>]*>New run like this', html)


def schema_of(html):
    return json.loads(re.search(r'<script id="nb-schema" type="application/json">(.*?)</script>', html, re.S).group(1))


def core(schema, code):
    """Run *code* against the recipe core built on the page's own schema (`schema`, `C`)."""
    node = shutil.which("node")
    if not node:
        raise unittest.SkipTest("Node is required for recipe compilation")
    program = ("const schema=" + json.dumps(schema) + ";const C=require(" + json.dumps(str(APP / "static/builder/command-builder-core.js")) + ")(schema);\n" + code)
    return json.loads(subprocess.run([node, "-"], input=program, check=True, capture_output=True, text=True).stdout)


class RunRoutes(unittest.TestCase):
    def setUp(self):
        self.stack = ExitStack(); self.addCleanup(self.stack.close)
        self.tmp = Path(tempfile.mkdtemp(prefix="nullius-run-")); self.addCleanup(shutil.rmtree, self.tmp, True)
        self.stack.enter_context(patch.dict(os.environ, {"HOSTS": "bench, ubuntu@10.0.0.4", "RUNS_DIR": str(self.tmp / "runs"), "MODEL_API_KEY": "sk-testkey-0123456789"}))
        self.stack.enter_context(patch.dict(web.app.config, TESTING=True))
        self.stack.enter_context(patch.dict(execution.EXECUTIONS, clear=True))
        self.stack.enter_context(patch.object(execution, "SYNC_EVERY", 0.05))
        self.stack.enter_context(patch.dict(os.environ, {"OPENROUTER_API_KEY": "sk-testkey-0123456789"}))   # a plan naming no provider is OpenRouter's
        # local commands run for real (bash, a detached part, its exit file); ssh and rsync are answered here
        self.calls, self.polls = [], 0
        real = execution.subprocess_run
        def run(argv, timeout=600, stdin=None, stop=None):
            if argv[0] == "bash":
                return real(argv, timeout, stdin, stop=stop)
            self.calls.append(argv)
            cmd = argv[-1]
            if argv[0] == "rsync":
                return 0, ""
            if "printf 'ok" in cmd:
                return 0, "ok\nuv=yes\ndocker=yes\nharbor=yes\ndocker_ok=yes\nhostname=ecs-bench\n"
            if "setsid nohup" in cmd:
                return 0, "4242\n"
            if "__nullius__" in cmd:
                self.polls += 1; return 0, f"\n{execution.LOG_FROM}\none\ntwo\n\n{execution.LOG_TO} 8\n\n__nullius__ 0"   # the log, as the target prints it
            return 0, ""
        self.stack.enter_context(patch.object(execution, "subprocess_run", run))
        self.stack.enter_context(patch.object(execution, "docker_here", lambda sh, needs="": None))           # docker answers here, as the probe says it does there
        self.stack.enter_context(patch.object(web.shared, "adopt_runs", lambda runs, into="", **kw: self.adopted.extend(ex.jobs for ex in runs)))
        self.adopted = []
        self.client = web.app.test_client()
        r = self.client.get("/new-run"); self.addCleanup(r.close)
        with self.client.session_transaction() as s:
            self.csrf = s["csrf"]

    def post(self, body, **kw):
        headers = kw.pop("headers", {"Origin": "http://localhost", "X-CSRF-Token": self.csrf})
        r = self.client.post("/run", data=json.dumps(body), content_type="application/json", headers=headers, **kw); self.addCleanup(r.close)
        return r

    def wait(self):
        for ex in execution.EXECUTIONS.values():
            ex.thread.join(5)

    def test_the_builder_page_names_the_hosts_and_the_form_token(self):
        r = self.client.get("/new-run"); self.addCleanup(r.close)
        html = r.get_data(as_text=True)
        self.assertIn('"hosts": [{"entry": "bench", "label": "bench"}, {"entry": "ubuntu@10.0.0.4", "label": "ubuntu@10.0.0.4"}]', html)
        self.assertIn('"csrf": "', html); self.assertIn('"local": true', html)

    def test_a_run_here_starts_and_is_followed_by_id(self):
        r = self.post({"name": "tau3-x3", "script": 'echo "harbor=$NULLIUS_HARBOR key=${#API_TOKEN}"', "where": "local", "model": "openai/x"})
        self.assertEqual(r.status_code, 200, r.get_data(as_text=True)); self.assertTrue(r.json["ok"])
        run_id = r.json["id"]; self.wait()
        self.assertEqual(self.adopted, [str(self.tmp / "runs" / "tau3-x3" / "jobs")])                      # the workspace reads the job from now on
        s = self.client.get(f"/run/{run_id}?since=0"); self.addCleanup(s.close)
        self.assertEqual((s.json["state"], s.json["host"], s.json["exit_code"]), ("done", "this machine", 0), s.json["log"])
        self.assertIn("harbor=harbor key=21", "\n".join(s.json["log"]))                                       # the harbor on PATH
        self.assertNotIn("sk-testkey-0123456789", json.dumps(s.json))
        later = self.client.get(f"/run/{run_id}?since={s.json['lines']}"); self.addCleanup(later.close)
        self.assertEqual(later.json["log"], [])
        self.assertEqual(self.client.get("/run/nope").status_code, 404)

    def test_a_run_on_a_named_endpoint_gets_that_endpoint_and_no_other_key(self):
        """A recipe names its endpoint by id: the run is sent that endpoint's
        URL and key; ``custom`` alone is the one at MODEL_API_URL; an endpoint
        that is gone is refused before anything runs, never sent to another."""
        self.stack.enter_context(patch.dict(os.environ, {"MODEL_API_URL": "http://default:1/v1", "MODEL_GPU_NAME": "GPU box",
                                                         "MODEL_GPU_API_URL": "http://gpu:2/v1", "MODEL_GPU_API_KEY": "sk-gpu-0123456789abcdef",
                                                         "MODEL_LAPTOP_API_URL": "http://laptop:3/v1", "MODEL_LAPTOP_API_KEY": "sk-laptop-0123456789"}))
        script = 'echo "url=$API_URL key=${#API_TOKEN} other=${MODEL_LAPTOP_API_KEY:-none}${MODEL_API_KEY:-none}"'
        for name, recipe, url, key in (("on-gpu", {"harness": "harbor", "provider": "custom", "endpoint": "GPU"}, "http://gpu:2/v1", 23),
                                       ("on-default", {"harness": "harbor", "provider": "custom"}, "http://default:1/v1", 21)):
            r = self.post({"name": name, "script": script, "where": "local", "model": "m", "recipe": recipe})
            self.assertEqual(r.status_code, 200, r.get_data(as_text=True)); self.wait()
            s = self.client.get(f"/run/{r.json['id']}?since=0"); self.addCleanup(s.close)
            self.assertIn(f"url={url} key={key} other=nonenone", "\n".join(s.json["log"]), name)
        r = self.post({"name": "on-gone", "script": script, "where": "local", "model": "m", "recipe": {"harness": "harbor", "provider": "custom", "endpoint": "GONE"}})
        self.assertEqual(r.status_code, 400)
        self.assertEqual(r.json["error"], "GONE cannot run here: MODEL_GONE_API_URL is not set in Settings. "
                                          "Choose OpenRouter or OpenAI-compatible or GPU box or LAPTOP on the Model step, or set it in Settings.")
        self.assertEqual(self.post({"name": "on-odd", "script": script, "where": "local", "model": "m",
                                    "recipe": {"harness": "harbor", "provider": "custom", "endpoint": "../x"}}).status_code, 400)
        self.assertFalse((self.tmp / "runs" / "on-gone").exists())
        with patch.dict(os.environ, {"MODEL_GPU_API_URL": "http://me:pw@gpu:2/v1"}):                         # a credential in its URL: fixed first
            r = self.post({"name": "on-bad", "script": script, "where": "local", "model": "m", "recipe": {"harness": "harbor", "provider": "custom", "endpoint": "GPU"}})
        self.assertEqual(r.status_code, 400)
        self.assertTrue(r.json["error"].startswith("GPU box cannot run here: its URL, MODEL_GPU_API_URL, holds a credential"), r.json["error"])
        self.assertNotIn("pw@", r.json["error"])

    def test_a_run_on_a_host_runs_the_host_s_harbor(self):
        # a posted version is not read
        r = self.post({"name": "tau3-x3", "script": '"$NULLIUS_HARBOR" run', "where": "bench", "harbor_version": "0.22.1", "model": "openai/x"})
        self.assertEqual(r.status_code, 200, r.get_data(as_text=True)); self.wait()
        s = self.client.get(f"/run/{r.json['id']}"); self.addCleanup(s.close)
        self.assertEqual((s.json["state"], s.json["host"]), ("done", "bench"), s.json["log"])
        self.assertFalse(any("uv venv" in a[-1] or "envs" in a[-1] for a in self.calls if a[0] == "ssh"))       # nothing built on the host
        launch = next(a[-1] for a in self.calls if a[0] == "ssh" and "setsid nohup" in a[-1])
        self.assertIn("NULLIUS_HARBOR=harbor ", launch); self.assertIn("two", s.json["log"])

    def test_a_job_left_on_its_host_is_copied_back_from_its_page(self):
        """Every copy back after the part's end failed: the job page offers Copy back, which copies the job again."""
        failing, answer = [True], execution.subprocess_run
        def run(argv, timeout=600, stdin=None, stop=None):
            if argv[0] == "rsync" and argv[-2].startswith("bench:") and self.polls and failing[0]:
                return 12, "rsync: connection unexpectedly closed\n"
            return answer(argv, timeout, stdin, stop=stop)
        self.stack.enter_context(patch.object(execution, "subprocess_run", run))
        r = self.post({"name": "tau3-x3", "script": '"$NULLIUS_HARBOR" run', "where": "bench", "model": "openai/x", "jobs": [{"name": "tau3-x3"}]}); self.wait()
        ex, headers = execution.EXECUTIONS[r.json["id"]], {"Origin": "http://localhost", "X-CSRF-Token": self.csrf}
        self.assertEqual((ex.state, ex.unsynced), ("failed", "rsync: connection unexpectedly closed"), ex.lines)
        page = self.client.get("/job/tau3-x3"); self.addCleanup(page.close)
        self.assertIn('<button type="button" class="btn sm" id="execution-copy-back">Copy back</button>', page.get_data(as_text=True))
        failing[0] = False
        self.assertEqual(self.client.post(f"/run/{ex.id}/copy-back", headers={**headers, "X-CSRF-Token": ""}).status_code, 403)
        c = self.client.post(f"/run/{ex.id}/copy-back", headers=headers); self.addCleanup(c.close)
        self.assertEqual(c.status_code, 200)
        ex._copying.join(10)
        s = self.client.get(f"/run/{ex.id}"); self.addCleanup(s.close)
        self.assertEqual((s.json["state"], s.json["error"], s.json["unsynced"], s.json["copying"]), ("done", None, None, False), s.json["log"])
        page = self.client.get("/job/tau3-x3"); self.addCleanup(page.close)
        self.assertIn('id="execution-copy-back" hidden>', page.get_data(as_text=True))
        refused = self.client.post(f"/run/{ex.id}/copy-back", headers=headers); self.addCleanup(refused.close)
        self.assertEqual((refused.status_code, refused.json["error"]), (409, "tau3-x3 left no job on a host: nothing to copy back"))
        self.assertEqual(self.client.post("/run/nope/copy-back", headers=headers).status_code, 404)

    def test_what_is_refused(self):
        self.assertEqual(self.post({"name": "x", "script": "true", "where": "nobody@10.9.9.9"}).status_code, 400)          # not in Settings
        self.assertEqual(self.post({"name": "bad name", "script": "true", "where": "local"}).status_code, 400)
        self.assertEqual(self.post({"name": "x", "script": "true"}, headers={"Origin": "http://localhost"}).status_code, 403)          # no token
        self.assertEqual(self.post({"name": "x", "script": "true"}, environ_base={"REMOTE_ADDR": "10.0.0.7"}).status_code, 403)       # not loopback
        self.assertFalse((self.tmp / "runs" / "x").exists())

    def test_a_name_still_running_or_used_before_is_refused_and_nothing_starts(self):
        """``execute.begin``, which every route that starts a run asks first."""
        body = {"name": "twice", "script": "true", "where": "local"}
        going = SimpleNamespace(plan=SimpleNamespace(name="twice"), state="running")
        with patch.dict(execution.EXECUTIONS, {"going": going}):
            r = self.post(body)
        self.assertEqual((r.status_code, r.json["error"]), (409, "twice is running already"))
        (self.tmp / "runs" / "twice").mkdir(parents=True); (self.tmp / "runs" / "twice" / "run.json").write_text("{}")
        r = self.post(body)
        self.assertEqual((r.status_code, r.json["error"]), (409, execution.name_taken("twice")))
        plans = [execution.Plan(name="fresh", script="true"), execution.Plan(name="twice", script="true")]
        self.assertEqual(web.execute.begin(plans), ([], execution.name_taken("twice"), 409))
        self.assertEqual((dict(execution.EXECUTIONS), self.adopted), ({}, []))                   # nothing started, the free name included
        self.assertFalse((self.tmp / "runs" / "fresh").exists())

    def test_a_name_another_launch_takes_after_the_check_is_refused_and_its_folder_left_alone(self):
        late = self.tmp / "runs" / "late"
        real = execution.reserve
        def another(runs):                                                    # the other launch lands between the check and the start, still before its record
            other = execution.Execution(execution.Plan(name="late", script="true")); real([other]); self.addCleanup(execution._unhold, other)
            (late / "plan.json").write_text("theirs")
            return real(runs)
        plans = [execution.Plan(name="fresh", script="true"), execution.Plan(name="late", script="true")]
        with patch.object(execution, "reserve", another):
            self.assertEqual(web.execute.begin(plans), ([], execution.name_taken("late"), 409))
        self.assertEqual((dict(execution.EXECUTIONS), self.adopted), ({}, []))   # no workspace was given the other launch's jobs
        self.assertEqual(sorted(p.name for p in late.iterdir()), [".launching", "plan.json"]); self.assertEqual((late / "plan.json").read_text(), "theirs")
        self.assertFalse((self.tmp / "runs" / "fresh").exists())                                  # this launch's own folder, plan and script included, gone

    def test_a_folder_a_killed_launch_left_without_its_record_frees_its_name_and_no_other_is_touched(self):
        runs = self.tmp / "runs"
        crash = ("import os, signal, sys; sys.path.insert(0, sys.argv[1]); from nullius import execution\n"
                 "ex = execution.Execution(execution.Plan(name='crashed', script='true'), root=sys.argv[2])\n"
                 "execution.reserve([ex]); ex._save_plan(); os.kill(os.getpid(), signal.SIGKILL)")
        self.assertEqual(subprocess.run([shutil.which("python3"), "-c", crash, str(APP), str(runs)]).returncode, -9)
        self.assertEqual(sorted(p.name for p in (runs / "crashed").iterdir()), [".launching", "plan.json", "run.sh"])
        started, problem, status = web.execute.begin([execution.Plan(name="crashed", script="true")])
        self.assertEqual((problem, status), ("", 200)); self.wait()
        self.assertEqual(execution.recorded(str(runs / "crashed"))[0]["id"], started[0].id)
        (runs / "kept").mkdir(); (runs / "kept" / ".reserved").write_text(""); (runs / "kept" / "notes.txt").write_text("mine")
        self.assertEqual(web.execute.begin([execution.Plan(name="kept", script="true")]), ([], execution.name_taken("kept"), 409))
        self.assertEqual(sorted(p.name for p in (runs / "kept").iterdir()), [".reserved", "notes.txt"])        # not only a launch's files: left as it is

    def reserving(self, name="taken", **plan):
        """A launch of *name* whose reservation the test keeps, and lets go of after."""
        ex = execution.Execution(execution.Plan(name=name, script="true", **plan), root=str(self.tmp / "runs"))
        self.addCleanup(execution._unhold, ex)
        return ex

    def test_a_launch_paused_after_making_its_folder_is_never_taken_over(self):
        mine, theirs, made, go, won = self.reserving(), self.reserving(), threading.Event(), threading.Event(), []
        real = os.mkdir
        def mkdir(path, *a, **k):
            real(path, *a, **k)
            if threading.current_thread().name == "mine" and os.fspath(path) == mine.dir:
                made.set(); go.wait(5)                                       # paused between making the folder and holding it
        def launch(ex, publish):
            try:
                execution.reserve([ex])
                if publish:
                    execution._unhold(ex); ex._save(strict=True)            # its first record, published
                won.append(ex)
            except execution.NameTaken:
                pass
        with patch.object(execution.os, "mkdir", mkdir):
            a = threading.Thread(target=launch, args=(mine, False), name="mine"); a.start(); made.wait(5)
            b = threading.Thread(target=launch, args=(theirs, True)); b.start(); b.join(0.5)
            go.set(); a.join(5); b.join(5)
        self.assertEqual(len(won), 1)

    def test_a_folder_that_cannot_be_locked_is_a_storage_error(self):
        real, calls = execution.fcntl.flock, []
        def flock(fd, op):
            calls.append(op)
            if len(calls) == 1:
                raise OSError(errno.ENOLCK, "No locks available")
            return real(fd, op)
        with patch.object(execution.fcntl, "flock", flock):
            runs, problem, status = web.execute.begin([execution.Plan(name="unlocked", script="true")])
        self.assertEqual((runs, status), ([], 503))
        self.assertFalse((self.tmp / "runs" / "unlocked").exists())

    def test_a_folder_an_older_nullius_is_still_preparing_is_left_alone(self):
        older = self.tmp / "runs" / "older"
        older.mkdir(parents=True); (older / "plan.json").write_text("theirs"); (older / "run.sh").write_text("true\n")   # no lock, no mark
        self.assertEqual(web.execute.begin([execution.Plan(name="older", script="true")]), ([], execution.name_taken("older"), 409))
        self.assertEqual(sorted(p.name for p in older.iterdir()), ["plan.json", "run.sh"])

    def test_a_second_reserve_of_one_launch_keeps_its_first(self):
        first = self.reserving()
        execution.reserve([first])
        with self.assertRaises(execution.NameTaken):
            execution.reserve([first])
        with self.assertRaises(execution.NameTaken):
            execution.reserve([self.reserving()])

    def test_a_killed_launch_of_a_part_without_an_id_frees_its_name(self):
        dead = self.reserving(parts=[{"id": "", "label": "the part", "script": "true"}])
        execution.reserve([dead]); dead._save_plan(); execution._unhold(dead)            # what its end lets go of
        self.assertIn("run-.sh", os.listdir(dead.dir))
        execution.reserve([self.reserving()])

    def test_an_unmarked_folder_is_never_taken_held_or_not(self):
        runs = self.tmp / "runs"
        crash = ("import os, signal, sys; sys.path.insert(0, sys.argv[1]); from nullius import execution\n"
                 "ex = execution.Execution(execution.Plan(name='bare', script='true'), root=sys.argv[2])\n"
                 "real = os.mkdir\n"
                 "def mkdir(path, *a, **k):\n"
                 "    real(path, *a, **k)\n"
                 "    if path == ex.dir: os.kill(os.getpid(), signal.SIGKILL)\n"
                 "os.mkdir = mkdir; execution.reserve([ex])")
        self.assertEqual(subprocess.run([shutil.which("python3"), "-c", crash, str(APP), str(runs)]).returncode, -9)   # killed before its mark
        (runs / "older").mkdir()                                                  # an older Nullius's launch, live: it takes no lock
        (runs / "held").mkdir(); fd = execution._lock(str(runs / "held")); self.addCleanup(os.close, fd)   # a live launch, before its mark
        for name in ("bare", "older", "held"):
            self.assertEqual(web.execute.begin([execution.Plan(name=name, script="true")]), ([], execution.name_taken(name), 409))
            self.assertEqual(list((runs / name).iterdir()), [])

    def test_a_file_or_a_link_at_the_name_takes_it(self):
        runs = self.tmp / "runs"; runs.mkdir()
        (runs / "file").write_text("mine"); (runs / "link").symlink_to(self.tmp)
        for name in ("file", "link"):
            self.assertEqual(web.execute.begin([execution.Plan(name=name, script="true")]), ([], execution.name_taken(name), 409))
        self.assertEqual(((runs / "file").read_text(), os.readlink(runs / "link")), ("mine", str(self.tmp)))

    def test_a_runs_folder_that_cannot_hold_runs_is_a_storage_error_not_a_name(self):
        (self.tmp / "runs").write_text("")
        runs, problem, status = web.execute.begin([execution.Plan(name="free", script="true")])
        self.assertEqual((runs, status), ([], 503))
        self.assertIn("could not be saved", problem)

    def test_a_launch_refuses_a_linked_workspace_before_starting(self):
        home = self.tmp / "workspaces"
        home.mkdir()
        outside = self.tmp / "outside"
        outside.mkdir()
        inside = home / "inside"
        inside.mkdir()
        linked = home / "trials"
        run = SimpleNamespace(jobs=str(self.tmp / "runs" / "launch" / "jobs"), summary=lambda: {"id": "launch"})
        with patch.object(web.shared, "WS_HOME", str(home)), patch.object(execution, "start", return_value=run) as start:
            for target in (outside, inside, self.tmp / "absent"):
                with self.subTest(target=target):
                    linked.symlink_to(target, target_is_directory=True)
                    try:
                        r = self.post({"name": "launch", "script": "true", "workspace": "trials"})
                        self.assertEqual(r.status_code, 400)
                        self.assertIn("symbolic link", r.json["error"])
                        start.assert_not_called()
                        self.assertFalse((target / "workspace.json").exists())
                    finally:
                        linked.unlink()
            runs, problem, status = web.execute.begin([], "../outside")
            self.assertEqual((runs, status), ([], 400))
            self.assertIn("inside the workspaces folder", problem)
            start.assert_not_called()

    def test_a_single_run_opens_its_job_page_before_harbor_writes_the_job(self):
        r = self.post({"name": "tau3-x3", "script": "true", "where": "local", "jobs": [{"name": "tau3-x3", "agent": "oracle", "dataset": "tau3-x3"}]})
        self.assertEqual(r.status_code, 200, r.get_data(as_text=True)); self.assertEqual(r.json["open"], "/job/tau3-x3")
        from nullius import workspace                                                              # the run's root, adopted into a workspace
        self.stack.enter_context(patch.dict(web.shared.STATE, {"workspace": None, "roots": [], "label": "", "job_roots": []}))
        web.shared.open_workspace(workspace.create(str(self.tmp / "ws"), list(self.adopted), label="here"))
        runs = self.client.get("/runs?view=launch"); self.addCleanup(runs.close)                      # its launch, before any job is written
        self.assertIn('data-launch="run:', runs.get_data(as_text=True)); self.assertIn("tau3-x3", runs.get_data(as_text=True))
        page = self.client.get(r.json["open"]); self.addCleanup(page.close)                       # no job dir yet: the run's own page
        html = page.get_data(as_text=True)
        self.assertEqual(page.status_code, 200); self.assertIn('id="execution"', html); self.assertIn('data-waiting="yes"', html); self.assertIn("this machine", html)
        self.assertEqual(self.client.head("/job/tau3-x3").status_code, 404)                          # HEAD says whether Harbor's job is there yet
        self.wait()
        lst = self.client.get("/runs"); self.addCleanup(lst.close)
        self.assertEqual(self.client.get("/job/nothing-like-it").status_code, 404)

    def test_a_launch_without_one_job_opens_the_launches_list(self):
        for jobs in ([], [{"name": "first"}, {"name": "second"}]):
            with self.subTest(jobs=jobs):
                ex = unittest.mock.Mock()
                ex.summary.return_value = {"job_ids": [j["name"] for j in jobs]}
                with patch.object(web.execute, "begin", return_value=([ex], "", 200)):
                    response = self.post({"name": "several", "script": "true", "jobs": jobs})
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.json["open"], "/runs?view=launch")

    def test_the_run_s_page_shows_its_stages_and_its_units(self):
        """What the run said in stages (nullius/progress.py) - done with its
        seconds, cached, running, waiting - and its units so far, on the page
        that follows it and in what the page polls."""
        from nullius import progress
        warned = "OpenAI refused to list its models with its key: check OPENAI_API_KEY in Settings"
        lines = [progress.line("plan", stages="models,image,install,units"), progress.line("models", "start"),
                 progress.line("models", detail=warned, warning=True), progress.line("models", "done", seconds=0), progress.line("image", "done", seconds=41),
                 progress.line("install", "cached", agent="goose"), progress.line("units", "start", n=10, noun="problems"),
                 progress.line("unit", "done", i=1, of=10, unit="p/1", outcome="passed", reward=1.0),
                 progress.line("unit", "done", i=2, of=10, unit="p/2", outcome="failed", reward=0.0)]
        script = "".join(f"printf '%s\\n' {shlex.quote(l)}\n" for l in lines) + "sleep 30\n"
        r = self.post({"name": "std-x", "script": script, "where": "local", "jobs": [{"name": "std-x"}]})
        self.assertEqual(r.status_code, 200, r.get_data(as_text=True))
        ex = execution.EXECUTIONS[r.json["id"]]
        self.addCleanup(lambda: (ex.stop(), ex.thread.join(10)))
        for _ in range(250):
            if (ex.stages()["units"] or {}).get("done") == 2: break    # both units logged, not only their stage
            time.sleep(0.02)
        s = self.client.get(f"/run/{r.json['id']}"); self.addCleanup(s.close)
        got = s.json["stages"]
        self.assertEqual([(st["key"], st["state"]) for st in got["stages"]],
                         [("models", "done"), ("image", "done"), ("install:goose", "cached"), ("units", "running")])
        self.assertEqual((got["stages"][0]["warning"], got["stages"][0]["detail"]), (True, warned))      # what the page's script draws from
        self.assertEqual((got["units"]["done"], got["units"]["n"], got["units"]["passed"], got["units"]["failed"]), (2, 10, 1, 1))
        page = self.client.get("/job/std-x"); self.addCleanup(page.close)
        html = page.get_data(as_text=True)
        self.assertIn('<li class="xs done"', html); self.assertIn('<span class="xs-label">Base image</span><span class="xs-time">41.00s</span>', html)
        self.assertIn('<li class="xs cached"', html); self.assertIn("Install goose", html)
        self.assertIn('<li class="xs running"', html)
        # a step that warned says so under its name though it is done; a done step's other detail stays a tooltip
        self.assertIn(f'<span class="xs-label">Check models</span><span class="xs-time">0.00s</span><span class="xs-detail">{warned}</span></li>', html)
        self.assertEqual(html.count('class="xs-detail"'), 1)
        self.assertIn('aria-current="step"><i aria-hidden="true">', html)   # the running step, numbered
        self.assertRegex(html, r"<b>2 / 10</b> problems · 1 passed · 1 failed")

    def test_job_strip_and_poll_are_scoped_to_the_job(self):
        from nullius import progress
        from tests.test_comparison import job
        plan = execution.Plan(name="multi", script="", runner="standard",
                              parts=[{"id": n, "label": n, "script": "true"} for n in ("nop", "goose")],
                              jobs=[{"name": "multi-" + n, "agent": n} for n in ("nop", "goose")])
        ex = execution.Execution(plan, root=str(self.tmp))
        execution.EXECUTIONS[ex.id] = ex
        for name in ("nop", "goose"):
            reporter = progress.Reporter(os.path.join(ex.jobs, "multi-" + name))
            reporter.emit("plan", stages="install,units")
            if name == "goose":
                reporter.emit("install", "cached", agent="goose")
            reporter.emit("units", "start", n=8, noun="tasks")
            reporter.emit("environment", "start", name="task-image")
            for i in range(8):
                reporter.emit("unit", "done", outcome="passed")
            ex.events += progress.read(reporter.job_dir)
        ex.state, ex.launched = "running", "goose"
        ex.ends["nop"] = {"rc": 0, "at": time.time(), "label": "nop"}
        self.assertEqual(self.client.get(f"/run/{ex.id}").json["stages"]["units"]["n"], 16)
        for name in ("nop", "goose"):
            jid = "multi-" + name
            got = self.client.get(f"/run/{ex.id}?job={jid}").json["stages"]
            self.assertEqual((got["units"]["n"], got["units"]["done"]), (8, 8))
            self.assertNotIn("environment", [r["stage"] for r in got["stages"]])
            for written in (False, True):
                parsed = job([], job_id=jid, agent=name) if written else None
                with patch.object(web.shared, "_jobs_for_request", return_value=[parsed] if parsed else []), \
                     patch.object(web.shared, "run_on_page", return_value=ex):
                    page = self.client.get("/job/" + jid)
                self.assertEqual(page.status_code, 200)
                html = page.get_data(as_text=True)
                self.assertIn(f'data-job="{jid}"', html)
                self.assertIn('<b>8 / 8</b> tasks', html)
                self.assertEqual('Install goose' in html, name == "goose")
                self.assertIn('Environments within Units', html)
                self.assertNotIn('<span class="xs-label">Environment', html)
        self.assertEqual(self.client.get(f"/run/{ex.id}?job=unknown").status_code, 404)

    def test_continue_answers_a_pause(self):
        r = self.post({"name": "x", "script": "true", "where": "local"}); self.wait()
        with patch.object(execution.Execution, "continue_") as go:
            s = self.client.post(f"/run/{r.json['id']}/continue", headers={"Origin": "http://localhost", "X-CSRF-Token": self.csrf}); self.addCleanup(s.close)
        self.assertEqual(s.status_code, 200); go.assert_called_once()
        self.assertEqual(self.client.post(f"/run/{r.json['id']}/continue", headers={"Origin": "http://localhost"}).status_code, 403)

    def test_parts_run_in_the_order_posted(self):
        parts = [{"id": "nop", "label": "nop run", "script": "echo nop"}, {"id": "custom-0", "label": "my_agent run", "script": "echo custom"}]
        jobs = [{"name": "p-nop", "agent": "nop"}, {"name": "p-custom-0", "agent": "custom-0"}]
        r = self.post({"name": "p", "script": "", "where": "local", "parts": parts, "jobs": jobs}); self.assertEqual(r.status_code, 200, r.get_data(as_text=True)); self.wait()
        d = self.tmp / "runs" / "p"
        self.assertEqual((d / "run-nop.log").read_text(), "nop\n"); self.assertEqual((d / "run-custom-0.log").read_text(), "custom\n")
        self.assertLess((d / "run-nop.exit").stat().st_mtime_ns, (d / "run-custom-0.exit").stat().st_mtime_ns)
        # each job's log is its own part's, after what the launch said before its first part; the launch's has both
        whole = self.client.get(f"/run/{r.json['id']}").json
        self.assertIn("nop", whole["log"]); self.assertIn("custom", whole["log"])
        for job, mine, theirs in (("p-nop", "nop", "custom"), ("p-custom-0", "custom", "nop")):
            got = self.client.get(f"/run/{r.json['id']}?job={job}").json
            self.assertIn(mine, got["log"]); self.assertNotIn(theirs, got["log"])
            self.assertEqual(got["lines"], len(got["log"]))
            self.assertEqual(self.client.get(f"/run/{r.json['id']}?job={job}&since={got['lines']}").json["log"], [])

    def test_the_recipe_travels_with_the_run_and_comes_back_to_the_builder(self):
        """A run keeps the recipe it was built from: the job page's one
        "New run like this" opens exactly that, by ?run= or by ?like=."""
        recipe = {"version": 1, "harness": "harbor", "name": "tau3-x3", "title": "tau3 both agents", "customAgents": ["my_agent:MyAgent"], "agents": ["custom-0", "tau3-llm-agent"], "concurrency": 10, "retries": 0, "tasks": ""}
        r = self.post({"name": "tau3-x3", "script": "true", "where": "local", "jobs": [{"name": "tau3-x3"}], "recipe": recipe})
        self.assertEqual(r.status_code, 200, r.get_data(as_text=True)); self.wait()
        page = self.client.get("/new-run?run=tau3-x3"); self.addCleanup(page.close)
        html = page.get_data(as_text=True)
        self.assertEqual(page.status_code, 200); self.assertIn('"loadRecipe": {', html); self.assertIn('"concurrency": 10', html); self.assertIn('"title": "tau3 both agents"', html)
        job_dir = self.tmp / "runs" / "tau3-x3" / "jobs" / "tau3-x3"; job_dir.mkdir(parents=True)
        (job_dir / "config.json").write_text(json.dumps({"agents": [{"name": "my_agent:MyAgent"}], "datasets": [{"name": "sierra-research/tau3-bench"}]}))
        with patch.object(web.shared, "_jobs_for_request", return_value=[parse.parse_job(str(job_dir))]):
            page = self.client.get("/job/tau3-x3"); self.addCleanup(page.close)
        html = page.get_data(as_text=True)
        self.assertEqual(like_links(html), ["/new-run?run=tau3-x3"]); self.assertNotIn("Open this run's recipe", html)
        kept = self.client.get("/new-run?like=tau3-x3"); self.addCleanup(kept.close)
        self.assertEqual(schema_of(kept.get_data(as_text=True))["loadRecipe"]["title"], "tau3 both agents")   # the recipe outranks the record
        self.assertEqual(self.client.get("/new-run?run=nothing-like-it").status_code, 404)
        # a run posted without one: nothing to open, the job's record instead
        r2 = self.post({"name": "plain", "script": "true", "where": "local", "jobs": [{"name": "plain"}]}); self.assertEqual(r2.status_code, 200); self.wait()
        self.assertEqual(self.client.get("/new-run?run=plain").status_code, 404)
        plain = self.tmp / "runs" / "plain" / "jobs" / "plain"; plain.mkdir(parents=True)
        (plain / "config.json").write_text(json.dumps({"agents": [{"name": "oracle"}], "datasets": [{"name": "d"}]}))
        with patch.object(web.shared, "_jobs_for_request", return_value=[parse.parse_job(str(plain))]):
            self.assertEqual(like_links(self.client.get("/job/plain").get_data(as_text=True)), ["/new-run?like=plain"])

    def test_new_run_like_this_carries_a_recorded_limit_only(self):
        """`n_planned` is how many trials Harbor set out to do and is not a limit.
        Only a limit the config recorded travels."""
        d = self.tmp / "jobs"
        for name, dataset in (("whole", {"name": "sierra-research/tau3-bench"}), ("limited", {"name": "sierra-research/tau3-bench", "n_tasks": 30})):
            (d / name).mkdir(parents=True)
            (d / name / "config.json").write_text(json.dumps({"agents": [{"name": "my_agent:MyAgent", "model_name": "m"}], "datasets": [dataset]}))
            (d / name / "result.json").write_text(json.dumps({"n_total_trials": 375, "stats": {}}))
        jobs = [parse.parse_job(str(d / n)) for n in ("whole", "limited")]
        with patch.object(web.shared, "_jobs_for_request", return_value=jobs):
            self.assertIn("375 planned", self.client.get("/job/whole").get_data(as_text=True))
            tasks = [core(schema_of(self.client.get(f"/new-run?like={n}").get_data(as_text=True)),
                          "process.stdout.write(JSON.stringify(C.fromJob(schema.loadLike).recipe.tasks))") for n in ("whole", "limited")]
        self.assertEqual(tasks, ["", 30])

    def write_job(self, name, cfg, harbor="0.22.1"):
        job_dir = self.tmp / "jobs" / name; job_dir.mkdir(parents=True)
        (job_dir / "config.json").write_text(json.dumps(cfg))
        (job_dir / "lock.json").write_text(json.dumps({"harbor": {"version": harbor, "is_editable": False}}))
        (job_dir / "result.json").write_text(json.dumps({"n_total_trials": 2, "stats": {}}))
        return parse.parse_job(str(job_dir))

    def like(self, job, url=None):
        """The job page's link, the builder it opens, and the recipe core's rebuild of the job there."""
        with patch.object(web.shared, "_jobs_for_request", return_value=[job]):
            (link,) = like_links(self.client.get(f"/job/{job.job_id}").get_data(as_text=True))
            schema = schema_of(self.client.get(url or link).get_data(as_text=True))
        out = core(schema, "const o=C.fromJob(schema.loadLike),c=C.compile(o.recipe);"
                           "process.stdout.write(JSON.stringify({recipe:o.recipe,notes:o.notes,errors:c.errors,run:c.artifacts.find(a=>a.id.startsWith('run-')).text}))")
        return link, schema, out

    def test_new_run_like_this_rebuilds_the_launch_a_job_recorded(self):
        """A job without a saved recipe reconstructs its agent by Harbor's name,
        preserving the recorded flags, task filter and Harbor pin."""
        link, schema, out = self.like(self.write_job("tau3-smoke", TAU3_SMOKE))
        self.assertEqual(link, "/new-run?like=tau3-smoke")
        self.assertEqual(schema["loadLike"]["launch"], parse.launch_of(TAU3_SMOKE))
        self.assertEqual(out["errors"], [])
        r = out["recipe"]
        self.assertEqual((r["agents"], r["benchmark"], r["provider"], r["model"]),
                         (["tau3-llm-agent"], "tau3-bench", "openrouter", "meta/muse-spark-1.3-contributor"))
        self.assertEqual(r["harbor"], {"kind": "release", "version": "0.22.1", "extras": []})   # a version PyPI publishes is pinned as that release, and said
        self.assertIn("Harbor 0.22.1 ran this job: this recipe pins harbor 0.22.1 from PyPI. If that was a fork's build, choose its repository on the Runner step.", out["notes"])
        built = shlex.split(out["run"].replace("\\\n", " "))
        recorded = shlex.split(parse.harbor_command(TAU3_SMOKE, "docker"))
        pairs = set(zip(built, built[1:]))
        for flag, value in zip(recorded[2::2], recorded[3::2]):          # every flag the job's own command records
            self.assertIn((flag, value), pairs, flag)
        self.assertIn(("--include-task-name", "*banking*"), pairs); self.assertIn(("--agent-timeout-multiplier", "1"), pairs)
        self.assertEqual([n for n in out["notes"] if n.startswith("Not carried")], [])
        self.assertTrue(any("adapter directory" in n for n in out["notes"]))     # a job does not record it

    def test_new_run_like_this_rebuilds_a_job_of_the_standard_as_its_recipe(self):
        """A job of the standard that kept no recipe opens as the standard's recipe of what it recorded, never as a
        Harbor one: the same command, what a recipe is not given named, a key in it redacted."""
        from nullius.standard.pages import recipe as standard_recipe
        std = {"benchmark": "gsm8k", "plugged": "codex", "kind": "agent", "provider": "openai", "backend": "container", "unsandboxed": False,
               "options": {"reasoning_effort": "high"}, "retries": 2, "repeat": 3, "max_calls": 7, "timeouts": {"agent": 90}}
        cfg = {"runner": "standard", "runner_label": "Nullius", "standard": std, "n_concurrent_trials": 2,
               "agents": [{"name": "codex", "model_name": "gpt-5-mini"}], "datasets": [{"name": "gsm8k/platinum", "n_tasks": 3}]}
        def opened(job):
            with patch.object(web.shared, "_jobs_for_request", return_value=[job]):
                (link,) = like_links(self.client.get(f"/job/{job.job_id}").get_data(as_text=True))
                schema = schema_of(self.client.get(link).get_data(as_text=True))
            return schema, core(schema, "const o=C.fromJob(schema.loadLike);process.stdout.write(JSON.stringify({recipe:o.recipe,notes:o.notes}))")
        self.write_job("std-cli", cfg)
        (self.tmp / "jobs" / "std-cli" / "result.json").write_text(json.dumps({"stats": {}, "budget": {"max_usd": 1.5}}))
        _, out = opened(parse.parse_job(str(self.tmp / "jobs" / "std-cli")))
        self.assertEqual(out["notes"], ["Opened from job “std-cli”, as it recorded itself. Run gives it a new name."])
        compiled = standard_recipe.compile(out["recipe"])
        self.assertEqual(compiled["errors"], [])
        (command,) = [line for line in compiled["parts"][0]["script"].splitlines() if "nullius standard run" in line]
        ran = shlex.split(command.replace('"${NULLIUS_JOBS:-jobs_standard}"', "jobs"))
        pairs = set(zip(ran, ran[1:]))
        self.assertEqual([w.partition("@")[0] for w in ran[ran.index("run") + 1:ran.index("run") + 3]], ["gsm8k", "codex"])
        for flag, value in (("--model", "gpt-5-mini"), ("--provider", "openai"), ("--dataset", "platinum"), ("--limit", "3"), ("-j", "2"),
                            ("--option", "reasoning_effort=high"), ("--backend", "container"), ("--retries", "2"), ("--attempts", "3"),
                            ("--max-calls", "7"), ("--timeout", "agent=90"), ("--max-usd", "1.5")):
            self.assertIn((flag, value), pairs, flag)
        # a list of tasks is not the first N: named, and no limit carried; a pin of a model no field names, too
        listed = dict(cfg, standard=dict(std, plugged="sk-abcdefgh12345678", task_set={"name": "hard", "units": ["a"]},
                                         served_by={"gpt-5-mini": ["a/b"], "other-model": ["c"]}))
        schema, out = opened(self.write_job("std-set", listed))
        self.assertNotIn("sk-abcdefgh", json.dumps(schema))
        self.assertEqual((out["recipe"]["limit"], out["recipe"]["served_by"]), ("", {"model": ["a/b"]}))
        self.assertIn("Not carried: its task set; the serving providers of other-model.", out["notes"])

    def test_what_the_job_ran_with_that_a_recipe_cannot_say_is_named(self):
        cfg = dict(TAU3_SMOKE, verifier={"disable": True},
                   agents=[dict(TAU3_SMOKE["agents"][0], kwargs={"seed": 300, "api_key": "sk-abcdefgh12345678"})],
                   datasets=[dict(TAU3_SMOKE["datasets"][0], task_names=["*banking*", "*retail*"])])
        _, schema, out = self.like(self.write_job("tau3-odd", cfg, harbor="0.22.0+jw.0.1.11"))
        self.assertNotIn("sk-abcdefgh", json.dumps(schema))
        (lost,) = [n for n in out["notes"] if n.startswith("Not carried")]
        for named in ("api_key (a credential", "task names *banking*, *retail*", "verifier"):
            self.assertIn(named, lost)
        self.assertIn("Harbor 0.22.0+jw.0.1.11 ran this job, a build PyPI does not publish: choose its repository and commit on the Runner step.", out["notes"])
        self.assertEqual(out["recipe"]["harbor"]["version"], "")                                       # a fork's build: nothing pinned for it

    def test_a_flag_the_config_left_out_is_harbors_default(self):
        _, _, out = self.like(self.write_job("defaults", {"agents": [{"name": "my_agent:MyAgent", "model_name": "openai/m"}], "datasets": [{"path": "/tmp/tasks/x"}]}))
        r = out["recipe"]
        self.assertEqual((r["concurrency"], r["retries"], r["tasks"], r["agents"], r["source"], r["path"]), (4, 0, "", ["custom-0"], "local", "/tmp/tasks/x"))

    def test_an_old_link_still_finds_the_agent_by_its_class(self):
        page = self.client.get("/new-run?agent=Tau3LLMAgent&model=openrouter/m"); self.addCleanup(page.close)
        schema = schema_of(page.get_data(as_text=True))
        self.assertEqual(core(schema, "process.stdout.write(JSON.stringify(C.prefill({agent:'Tau3LLMAgent'}).agents))"), ["tau3-llm-agent"])
        self.assertEqual(self.client.get("/new-run?like=no-such-job").status_code, 404)
        # a like visit never brings a draft back; a plain New run does
        self.assertEqual(core(schema, "const d=C.packDraft({recipe:C.create(),step:1,tab:'select'});"
                                      "process.stdout.write(JSON.stringify([C.unpackDraft(d,{like:'x'}),!!C.unpackDraft(d,{})]))"), [None, True])

    def test_the_page_carries_the_token_the_stop_button_sends(self):
        """The strip's `data-csrf` is what the page's Stop and Continue post
        back; imported macros need the token passed explicitly. Pinned on both
        pages the strip is on, with the token the session holds, and the
        button's own request going through and ending the run."""
        r = self.post({"name": "tau3-x3", "script": "sleep 30", "where": "local", "jobs": [{"name": "tau3-x3"}]})
        self.assertEqual(r.status_code, 200, r.get_data(as_text=True))
        page = self.client.get("/job/tau3-x3"); self.addCleanup(page.close)                       # before Harbor writes the job
        self.assertIn(f'data-csrf="{self.csrf}"', page.get_data(as_text=True))
        (self.tmp / "runs" / "tau3-x3" / "jobs" / "tau3-x3").mkdir(parents=True)                  # the job appears: the job page, strip beside it
        (self.tmp / "runs" / "tau3-x3" / "jobs" / "tau3-x3" / "config.json").write_text(json.dumps({"agents": [{"name": "oracle"}], "datasets": [{"name": "d"}]}))
        with patch.object(web.shared, "_jobs_for_request", return_value=[parse.parse_job(str(self.tmp / "runs" / "tau3-x3" / "jobs" / "tau3-x3"))]):
            page = self.client.get("/job/tau3-x3"); self.addCleanup(page.close)
        html = page.get_data(as_text=True)
        self.assertEqual(page.status_code, 200); self.assertIn('id="execution-stop"', html); self.assertIn(f'data-csrf="{self.csrf}"', html)
        for view in ("live", "results", "logs"):                                                   # one Stop, in the head: seen from every tab
            with self.subTest(view=view), patch.object(web.shared, "_jobs_for_request", return_value=[parse.parse_job(str(self.tmp / "runs" / "tau3-x3" / "jobs" / "tau3-x3"))]), \
                    patch.object(web.runs, "_view_of", return_value=view):
                page = self.client.get(f"/job/tau3-x3?view={view}"); self.addCleanup(page.close)
                html = page.get_data(as_text=True)
                self.assertEqual(html.count('id="execution-stop"'), 1)
                self.assertLess(html.index('id="execution-stop"'), html.index('id="view-logs"'))
        ex = execution.EXECUTIONS[r.json["id"]]
        for _ in range(200):
            if ex.pid: break
            time.sleep(0.02)
        s = self.client.post(f"/run/{r.json['id']}/stop", headers={"Origin": "http://localhost", "X-CSRF-Token": self.csrf}); self.addCleanup(s.close)
        self.assertEqual(s.status_code, 200); self.assertEqual(s.json["state"], "stopping")       # said at once
        ex.thread.join(10); self.assertEqual((ex.state, ex.exit_code), ("stopped", 130))
        with patch.object(web.shared, "_jobs_for_request", return_value=[parse.parse_job(str(self.tmp / "runs" / "tau3-x3" / "jobs" / "tau3-x3"))]):
            page = self.client.get("/job/tau3-x3?view=results"); self.addCleanup(page.close)
        self.assertNotIn('id="execution-stop"', page.get_data(as_text=True))                       # ended: no Stop on any tab
        self.assertEqual(self.client.post(f"/run/{r.json['id']}/stop", headers={"Origin": "http://localhost", "X-CSRF-Token": ""}).status_code, 403)


class ReopenAtStart(unittest.TestCase):
    """A start with no job path given reopens the workspace left open."""
    def setUp(self):
        self.stack = ExitStack(); self.addCleanup(self.stack.close)
        self.tmp = Path(tempfile.mkdtemp(prefix="nullius-reopen-")); self.addCleanup(shutil.rmtree, self.tmp, True)
        self.home = str(self.tmp / "ws")
        self.stack.enter_context(patch.dict(os.environ, {"RUNS_DIR": str(self.tmp / "runs"), "JOB_ROOTS": ""}))
        self.stack.enter_context(patch.object(web.shared, "WS_HOME", self.home))
        self.stack.enter_context(patch.dict(web.shared.STATE, {"workspace": None, "roots": [], "label": "", "job_roots": []}))
        self.stack.enter_context(patch.object(web.app, "run", lambda **kw: None))
        self.root = self.tmp / "a"
        self.root.mkdir()

    def restart(self, argv=()):
        web.shared.STATE.update({"workspace": None, "roots": [], "label": "", "job_roots": []})
        web.main(list(argv))
        return web.shared.STATE["workspace"]

    def test_no_workspace_shows_the_first_steps(self):
        self.assertIsNone(self.restart())
        self.assertEqual(workspace.list_all(self.home), [])

    def test_the_workspace_left_open_opens_again(self):
        ws = workspace.create(self.home, [str(self.root)], label="witty pelican")
        web.shared.open_workspace(ws)
        self.assertEqual(self.restart().name, ws.name)
        self.root.rmdir()                                      # roots gone: it opens as the open action does
        self.assertEqual(self.restart().roots, [str(self.root)])

    def test_workspace_failure_starts_no_worker_and_writes_no_run_record(self):
        for failing in ("lock", "save"):
            with self.subTest(failing=failing), patch.dict(execution.EXECUTIONS, clear=True), \
                    patch.object(execution.Plan, "check", return_value=""), \
                    patch.object(execution.Execution, "start") as start:
                target = web.shared.identity if failing == "lock" else workspace
                method = "held" if failing == "lock" else "save"
                with patch.object(target, method, side_effect=OSError("disk failure")):
                    runs, problem, status = web.execute.begin([
                        execution.Plan(name="first", script="true"), execution.Plan(name="second", script="true")], "trials")
                self.assertEqual((runs, status), ([], 503), problem)
                start.assert_not_called()
                self.assertEqual(execution.EXECUTIONS, {})
                self.assertEqual(list((self.tmp / "runs").glob("*/run.json")), [])

    def test_a_run_record_failure_starts_no_worker_and_leaves_no_run_record(self):
        started, write = [], execution.ondisk.write_whole

        def fail_second(path, data, mode=None):            # the first run's record saved, the second's refused
            if Path(path).parent.name == "second":
                raise OSError(28, "No space left on device")
            return write(path, data, mode)

        with patch.dict(execution.EXECUTIONS, clear=True), \
                patch.object(execution.Plan, "check", return_value=""), \
                patch.object(execution.Execution, "_main", lambda ex: started.append(ex.plan.name)), \
                patch.object(execution.ondisk, "write_whole", fail_second):
            runs, problem, status = web.execute.begin([
                execution.Plan(name="first", script="true"), execution.Plan(name="second", script="true")], "trials")
            self.assertEqual((runs, status), ([], 503), problem)
            self.assertIn(str(self.tmp / "runs"), problem)
            self.assertEqual((started, execution.EXECUTIONS), ([], {}))
            self.assertEqual(list((self.tmp / "runs").glob("*/run.json")), [])

    def test_a_refused_launch_leaves_no_root_it_added(self):
        write, touch, release, retried = execution.ondisk.write_whole, workspace.touch, execution.release, []

        def full(path, data, mode=None):                   # every first record refused
            if Path(path).name == "run.json":
                raise OSError(28, "No space left on device")
            return write(path, data, mode)

        def refused(ws):
            raise OSError("disk failure")

        def retry_once_released(runs, *kept):                # the same name launched again as soon as it is free
            release(runs, *kept)
            if not retried:
                with patch.object(workspace, "touch", touch):
                    retried.append(web.execute.begin([execution.Plan(name=runs[0].plan.name, script="true")], "trials"))

        kept = str(self.tmp / "runs" / "kept" / "jobs")
        ws = workspace.create(self.home, [str(self.root), kept], "trials")
        web.shared.open_workspace(ws)
        cases = {"record": [(execution.ondisk, "write_whole", full)], "state": [(workspace, "touch", refused)],
                 "retry": [(workspace, "touch", refused), (execution, "release", retry_once_released)]}
        for case, patches in cases.items():
            for name in ("launch", "kept"):                    # a root it added; one held before
                with self.subTest(case=case, name=name), patch.dict(execution.EXECUTIONS, clear=True), \
                        patch.object(execution.Plan, "check", return_value=""), \
                        patch.object(execution.Execution, "_main", lambda ex: None), ExitStack() as stack:
                    for target, method, effect in patches:
                        stack.enter_context(patch.object(target, method, effect))
                    runs, problem, status = web.execute.begin([execution.Plan(name=name, script="true")], "trials")
                    self.assertEqual((runs, status), ([], 503), problem)
                    self.assertNotIn("could not be removed", problem)      # a retry's folder is its own
                    roots = [str(self.root), kept] + [ex.jobs for r in retried for ex in r[0]]
                    self.assertEqual(workspace.load(self.home, "trials").roots, roots)
                    self.assertEqual((ws.roots, web.shared.STATE["roots"]), (roots, roots))
        self.assertEqual([status for _, _, status in retried], [200])

    def test_a_refused_launch_takes_back_only_what_it_added_and_frees_its_name(self):
        write = execution.ondisk.write_whole
        jobs = str(self.tmp / "runs" / "launch" / "jobs")
        trials = workspace.create(self.home, [str(self.root)], "trials")
        workspace.create(self.home, [jobs], "other", opened=False)
        web.shared.open_workspace(trials)

        def launch(*patches):
            with patch.dict(execution.EXECUTIONS, clear=True), patch.object(execution.Plan, "check", return_value=""), \
                    patch.object(execution.Execution, "_main", lambda ex: None), ExitStack() as stack:
                for target, method, effect in patches:
                    stack.enter_context(patch.object(target, method, effect))
                return web.execute.begin([execution.Plan(name="launch", script="true")], "trials")

        def full(path, data, mode=None):                       # no write goes through
            raise OSError(28, "No space left on device")

        def refused(ws):
            raise OSError("disk failure")

        def renamed_then_refused(ws):                          # another workspace with the same root renamed meanwhile
            if workspace.load(self.home, "other"):
                workspace.rename(self.home, workspace.load(self.home, "other"), "renamed")
            refused(ws)

        with self.subTest("a disk that stays full"):
            runs, problem, status = launch((execution.ondisk, "write_whole", full))
            self.assertEqual((runs, status), ([], 503), problem)
            self.assertEqual(workspace.load(self.home, "trials").roots, [str(self.root)])
        with self.subTest("another workspace holding the root, renamed"):
            runs, problem, status = launch((workspace, "touch", renamed_then_refused))
            self.assertEqual((runs, status), ([], 503), problem)
            self.assertEqual(workspace.load(self.home, "renamed").roots, [jobs])
            self.assertEqual(workspace.load(self.home, "trials").roots, [str(self.root)])
        with self.subTest("a take-back the disk refuses is said"):
            def touch_then_full(ws):
                execution.ondisk.write_whole = full
                refused(ws)
            try:
                runs, problem, status = launch((workspace, "touch", touch_then_full))
            finally:
                execution.ondisk.write_whole = write
            self.assertEqual((runs, status), ([], 503), problem)
            self.assertIn(f"Workspace {trials.label} could not drop {jobs}", problem)
            workspace.forget(trials, [jobs], [])
        with self.subTest("another workspace damaged"):
            (Path(self.home) / "damaged").mkdir()
            (Path(self.home) / "damaged" / "workspace.json").write_text(json.dumps(
                dict(name="damaged", label="Damaged", roots=None, created="", opened="")))
            runs, problem, status = launch((workspace, "touch", refused))
            self.assertEqual((runs, status), ([], 503), problem)
            runs, problem, status = launch()                    # the name is free again
            self.assertEqual(status, 200, problem)

    def test_a_refused_launch_never_starts_files_where_it_ran_and_says_what_stays(self):
        write, touch = execution.ondisk.write_whole, workspace.touch
        jobs = str(self.tmp / "runs" / "launch" / "jobs")

        def launch(into, *patches):
            with patch.dict(execution.EXECUTIONS, clear=True), patch.object(execution.Plan, "check", return_value=""), \
                    patch.object(execution.Execution, "_main", lambda ex: None), ExitStack() as stack:
                for target, method, effect in patches:
                    stack.enter_context(patch.object(target, method, effect))
                return web.execute.begin([execution.Plan(name="launch", script="true")], into)

        def full(path, data, mode=None):
            raise OSError(28, "No space left on device")

        def refused(ws):
            raise OSError("disk failure")

        def fresh(name="trials", open_=True):                # no run folder, one workspace
            shutil.rmtree(self.tmp / "runs" / "launch", ignore_errors=True)
            for decision in (self.tmp / "runs").glob(".launch-*"):
                decision.unlink()
            shutil.rmtree(self.home, ignore_errors=True)
            ws = workspace.create(self.home, [str(self.root)], name)
            web.shared.close_workspace(save=False)
            if open_:
                web.shared.open_workspace(ws)
            return ws

        with self.subTest("a failure once it is decided leaves it to the restart"):
            fresh()
            held = []

            def unhold_once(ex):
                if not held:
                    held.append(ex)
                    raise OSError("busy")
                unhold(ex)
            unhold = execution._unhold
            self.addCleanup(lambda: [unhold(ex) for ex in held])
            with self.assertRaises(OSError):
                launch("trials", (execution, "_unhold", unhold_once))
            self.assertTrue((self.tmp / "runs" / "launch" / "run.json").exists())
            self.assertIn(jobs, workspace.load(self.home, "trials").roots)
        with self.subTest("nothing open: a record that cannot name its workspace refuses the launch"):
            fresh(open_=False)
            saves = []

            def first_record_only(path, data, mode=None):
                if Path(path).name == "run.json":
                    saves.append(path)
                    if len(saves) > 1:
                        raise OSError(28, "No space left on device")
                return write(path, data, mode)
            runs, problem, status = launch("", (execution.ondisk, "write_whole", first_record_only))
            self.assertEqual((runs, status), ([], 503), problem)
            self.assertEqual([ws.roots for ws in workspace.list_all(self.home) if jobs in ws.roots], [])
        with self.subTest("its workspace moved, another made under its name"):
            ws = fresh()

            def moved_then_refused(handle):
                if workspace.load(self.home, "trials").uid == ws.uid:
                    workspace.rename(self.home, workspace.load(self.home, "trials"), "moved")
                    workspace.create(self.home, [jobs], "trials", opened=False)
                raise OSError("disk failure")
            runs, problem, status = launch("trials", (workspace, "touch", moved_then_refused))
            self.assertEqual(status, 503, problem)
            self.assertNotIn("Workspace", problem)
            self.assertEqual((workspace.load(self.home, "moved").roots, workspace.load(self.home, "trials").roots),
                             ([str(self.root)], [jobs]))
        with self.subTest("its workspace opened again meanwhile"):
            fresh()

            def reopened_then_refused(handle):
                web.shared.STATE["workspace"] = workspace.load(self.home, "trials")
                raise OSError("disk failure")
            runs, problem, status = launch("trials", (workspace, "touch", reopened_then_refused))
            self.assertEqual(status, 503, problem)
            self.assertEqual((web.shared.STATE["workspace"].roots, web.shared.STATE["roots"]), ([str(self.root)], [str(self.root)]))
            self.assertEqual(list((self.tmp / "runs").glob(".launch-*")), [])                # every folder went: its decision too
        with self.subTest("its workspace, saved without a uid, moved"):
            ws = fresh()
            record = Path(ws.dir) / "workspace.json"
            record.write_text(json.dumps({k: v for k, v in json.loads(record.read_text()).items() if k != "uid"}))
            web.shared.open_workspace(workspace.load(self.home, "trials"))

            def moved_then_refused(handle):
                if workspace.load(self.home, "trials"):
                    workspace.rename(self.home, workspace.load(self.home, "trials"), "moved")
                raise OSError("disk failure")
            runs, problem, status = launch("trials", (workspace, "touch", moved_then_refused))
            self.assertEqual(status, 503, problem)
            self.assertNotIn("list", problem)
            self.assertEqual(workspace.load(self.home, "moved").roots, [str(self.root)])
        with self.subTest("its workspace moved as it is changed"):
            fresh()
            change, moved = workspace._change, []

            def moved_first(ws, how):
                if not moved and ws.name == "trials" and getattr(how, "__name__", "") == "drop":
                    moved.append(workspace.rename(self.home, workspace.load(self.home, "trials"), "moved"))
                return change(ws, how)
            runs, problem, status = launch("trials", (workspace, "touch", refused), (workspace, "_change", moved_first))
            self.assertEqual(status, 503, problem)
            self.assertNotIn("list", problem)
            self.assertEqual(workspace.load(self.home, "moved").roots, [str(self.root)])
        with self.subTest("its workspace unreadable: said, with the reason of the refusal"):
            fresh()

            def unreadable_then_refused(handle):
                (Path(self.home) / "trials" / "workspace.json").write_text("{broken")
                raise OSError("disk failure")
            runs, problem, status = launch("trials", (workspace, "touch", unreadable_then_refused))
            self.assertEqual(status, 503, problem)
            self.assertIn("disk failure", problem)
            self.assertIn(f"Workspace trials may still list {jobs}.", problem)
        with self.subTest("its workspace moved, then the disk full: the one that lists it is named"):
            fresh()

            def moved_then_full(handle):
                if not workspace.load(self.home, "moved"):
                    workspace.rename(self.home, workspace.load(self.home, "trials"), "moved")
                    workspace.create(self.home, [jobs], "trials", opened=False)
                execution.ondisk.write_whole = full
                refused(handle)
            try:
                runs, problem, status = launch("trials", (workspace, "touch", moved_then_full))
            finally:
                execution.ondisk.write_whole = write
            self.assertEqual(status, 503, problem)
            self.assertIn(f"Workspace moved could not drop {jobs}", problem)
            self.assertNotIn("Workspace trials", problem)
        with self.subTest("an error once its decision is written: it starts"):
            fresh()
            close, replace, published = execution.ondisk.os.close, execution.ondisk.os.replace, []

            def replaced(src, dst):
                replace(src, dst)
                published.append(os.path.basename(dst).startswith(".launch-") and "committed" in Path(dst).read_text())

            def closed(fd):
                close(fd)
                if published and published[-1]:
                    published.append(False)
                    raise OSError(errno.EIO, "Input/output error")
            runs, problem, status = launch("trials", (execution.ondisk.os, "replace", replaced), (execution.ondisk.os, "close", closed))
            self.assertEqual(status, 200, problem)
            self.assertTrue((self.tmp / "runs" / "launch" / "run.json").exists())
            self.assertIn(jobs, workspace.load(self.home, "trials").roots)
        with self.subTest("its workspace moved as the lock is taken, another made under its name"):
            fresh()
            real_held, armed = workspace.identity.held, []

            def armed_then_refused(handle):
                armed.append(True)
                refused(handle)

            def moved_at_lock(*a, **k):
                if armed:
                    armed.clear()
                    workspace.rename(self.home, workspace.load(self.home, "trials"), "moved")
                    workspace.create(self.home, [jobs], "trials", opened=False)
                    raise FileNotFoundError(errno.ENOENT, "No such file or directory")
                return real_held(*a, **k)
            runs, problem, status = launch("trials", (workspace, "touch", armed_then_refused), (workspace.identity, "held", moved_at_lock))
            self.assertEqual(status, 503, problem)
            self.assertNotIn("Workspace", problem)
            self.assertEqual((workspace.load(self.home, "moved").roots, workspace.load(self.home, "trials").roots),
                             ([str(self.root)], [jobs]))
        with self.subTest("a folder busy once: no advice to remove what a retry now holds"):
            fresh()
            rename = execution.os.rename

            def busy_once(src, dst):
                if ".released-" in os.fspath(dst) and not busy:
                    busy.append(True)
                    raise OSError(errno.EBUSY, "Device or resource busy")
                return rename(src, dst)
            busy = []
            runs, problem, status = launch("trials", (workspace, "touch", refused), (execution.os, "rename", busy_once))
            self.assertEqual(status, 503, problem)
            self.assertIn("could not be removed: retry the launch.", problem)
            self.assertNotIn("remove it", problem)
            runs, problem, status = launch("trials")
            self.assertEqual(status, 200, problem)
        with self.subTest("a root it did not add: nothing said of it"):
            ws = fresh()
            workspace.add_roots(ws, [jobs])

            def full_then_refused(handle):
                execution.ondisk.write_whole = full
                refused(handle)
            try:
                runs, problem, status = launch("trials", (workspace, "touch", full_then_refused))
            finally:
                execution.ondisk.write_whole = write
            self.assertEqual(status, 503, problem)
            self.assertNotIn("Workspace", problem)
        with self.subTest("a refusal keeps its reason and says what it could not undo"):
            ws = fresh()

            def refused_and_full(handle):
                execution.ondisk.write_whole = full
                raise ValueError("Refused.")
            try:
                with patch.object(execution.os, "rename", side_effect=OSError("busy")):
                    runs, problem, status = launch("trials", (workspace, "touch", refused_and_full))
            finally:
                execution.ondisk.write_whole = write
            self.assertEqual(status, 400, problem)
            for said in ("Refused.", f"Workspace {ws.label} could not drop {jobs}", f"{self.tmp / 'runs' / 'launch'} could not be removed"):
                self.assertIn(said, problem)
            self.assertEqual(len(list((self.tmp / "runs").glob(".launch-*"))), 1)    # its mark still names it

    def test_a_launch_killed_while_taking_back_its_workspace_never_starts_and_frees_its_name(self):
        runs = self.tmp / "runs"
        workspace.create(self.home, [str(self.root)], "trials")
        killed = ("import os, signal, sys; sys.path.insert(0, sys.argv[1])\n"
                  "from unittest.mock import patch\nimport web, web.execute\nfrom nullius import execution, ondisk\n"
                  "web.shared.WS_HOME = sys.argv[2]; write = ondisk.write_whole\n"
                  "def undecided(path, data, mode=None):\n"
                  "    if os.path.basename(path).startswith('.launch-') and 'committed' in str(data):\n"
                  "        raise OSError(28, 'No space left on device')\n"
                  "    return write(path, data, mode)\n"
                  "with patch.object(execution.Plan, 'check', return_value=''), patch.object(ondisk, 'write_whole', undecided), \\\n"
                  "        patch.object(web.execute, '_unadopt', lambda added: os.kill(os.getpid(), signal.SIGKILL)):\n"
                  "    web.execute.begin([execution.Plan(name='launch', script='true')], 'trials')\n")
        env = dict(os.environ, RUNS_DIR=str(runs), JOB_ROOTS="")
        self.assertEqual(subprocess.run([shutil.which("python3"), "-c", killed, str(APP), self.home], env=env).returncode, -9)
        resumed = []
        with patch.dict(execution.EXECUTIONS, clear=True), patch.object(execution, "_follow", lambda root: None), \
                patch.object(execution.Execution, "resume", lambda ex: resumed.append(ex) or ex):
            execution.restore(str(runs))
        self.assertEqual(resumed, [])
        with patch.dict(execution.EXECUTIONS, clear=True), patch.object(execution.Plan, "check", return_value=""), \
                patch.object(execution.Execution, "_main", lambda ex: None):
            started, problem, status = web.execute.begin([execution.Plan(name="launch", script="true")], "trials")
        self.assertEqual(status, 200, problem)

    def test_a_launch_interrupted_once_decided_is_left_to_the_restart(self):
        runs = self.tmp / "runs"
        workspace.create(self.home, [str(self.root)], "trials")
        interrupted = ("import os, signal, sys; sys.path.insert(0, sys.argv[1])\n"
                       "from unittest.mock import patch\nimport web, web.execute\nfrom nullius import execution, ondisk\n"
                       "web.shared.WS_HOME = sys.argv[2]; replace = os.replace\n"
                       "def then_interrupted(src, dst):\n"
                       "    replace(src, dst)\n"
                       "    if os.path.basename(dst).startswith('.launch-') and 'committed' in open(dst).read():\n"
                       "        os.kill(os.getpid(), signal.SIGINT)\n"
                       "with patch.object(execution.Plan, 'check', return_value=''), patch.object(ondisk.os, 'replace', then_interrupted):\n"
                       "    web.execute.begin([execution.Plan(name='launch', script='true')], 'trials')\n")
        env = dict(os.environ, RUNS_DIR=str(runs), JOB_ROOTS="")
        self.assertNotEqual(subprocess.run([shutil.which("python3"), "-c", interrupted, str(APP), self.home], env=env,
                                           capture_output=True).returncode, 0)
        self.assertIn(str(runs / "launch" / "jobs"), workspace.load(self.home, "trials").roots)
        resumed = []
        with patch.dict(execution.EXECUTIONS, clear=True), patch.object(execution, "_follow", lambda root: None), \
                patch.object(execution.Execution, "resume", lambda ex: resumed.append(ex) or ex):
            execution.restore(str(runs))
        self.assertEqual([ex.plan.name for ex in resumed], ["launch"])

    def test_a_failed_workspace_save_does_not_add_roots_in_memory(self):
        ws = workspace.create(self.home, [str(self.root)], "trials")
        web.shared.open_workspace(ws)
        before = (Path(ws.dir) / "workspace.json").read_bytes()
        with patch.dict(execution.EXECUTIONS, clear=True), \
                patch.object(execution.Plan, "check", return_value=""), \
                patch.object(execution.Execution, "start") as start, \
                patch.object(workspace, "_write", side_effect=OSError("disk failure")):
            runs, problem, status = web.execute.begin([execution.Plan(name="launch", script="true")], "trials")
            self.assertEqual((runs, status), ([], 503), problem)
            start.assert_not_called()
        self.assertEqual(ws.roots, [str(self.root)])
        self.assertEqual((Path(ws.dir) / "workspace.json").read_bytes(), before)

    def test_a_damaged_destination_is_preserved_and_starts_nothing(self):
        dest = Path(self.home) / "trials"
        dest.mkdir(parents=True)
        manifest = dest / "workspace.json"
        valid = dict(name="trials", label="Trials", roots=["/kept"], created="", opened="")
        for contents in (None, "{broken", "[]", '{"name":"trials"}',
                         json.dumps(dict(valid, name="other")), json.dumps(dict(valid, roots="/kept")),
                         json.dumps(dict(valid, closed="false")), json.dumps(dict(valid, job_roots=[3]))):
            with self.subTest(contents=contents), patch.dict(execution.EXECUTIONS, clear=True), \
                    patch.object(execution.Plan, "check", return_value=""), \
                    patch.object(execution.Execution, "start") as start:
                if contents is not None:
                    manifest.write_text(contents)
                runs, problem, status = web.execute.begin([execution.Plan(name="launch", script="true")], "trials")
                self.assertEqual((runs, status), ([], 400), problem)
                start.assert_not_called()
                self.assertEqual(execution.EXECUTIONS, {})
                self.assertEqual(list((self.tmp / "runs").glob("*/run.json")), [])
                if contents is None:
                    self.assertFalse(manifest.exists())
                else:
                    self.assertEqual(manifest.read_text(), contents)

    def test_workspace_is_saved_and_recorded_before_worker_starts(self):
        seen = []

        def worker(ex):
            record = json.loads((Path(ex.dir) / "run.json").read_text())
            ws = workspace.load(self.home, "trials")
            seen.append((record["workspace"], ex.jobs in ws.roots))

        with patch.dict(execution.EXECUTIONS, clear=True), \
                patch.object(execution.Plan, "check", return_value=""), \
                patch.object(execution.Execution, "_main", worker):
            runs, problem, status = web.execute.begin([execution.Plan(name="launch", script="true")], "trials")
            for ex in runs:
                ex.thread.join(5)
            self.assertEqual(status, 200, problem)
            self.assertEqual(seen, [("trials", True)])

    def test_a_launch_destination_does_not_replace_the_workspace_reopened(self):
        with patch.object(workspace, "_now", return_value="2000-01-01T00:00:00+00:00"):
            ws = workspace.create(self.home, [str(self.root)], label="existing")
            web.shared.open_workspace(ws)
        filed = []
        run = SimpleNamespace(jobs=str(self.tmp / "runs" / "launch" / "jobs"), file_under=filed.append)
        web.shared.adopt_runs([run], "destination")
        destination = workspace.load(self.home, "destination")
        self.assertEqual((destination.opened, destination.closed), ("", True))
        self.assertEqual((destination.roots, filed), ([run.jobs], ["destination"]))
        self.assertIs(web.shared.STATE["workspace"], ws)
        mine = SimpleNamespace(jobs=str(self.tmp / "runs" / "mine" / "jobs"), file_under=filed.append)
        web.shared.adopt_runs([mine], ws.name)                 # the open one named: the object every start adds to
        self.assertIs(web.shared.STATE["workspace"], ws)
        self.assertEqual((ws.roots, filed[-1]), ([str(self.root), mine.jobs], ws.name))
        self.assertEqual(self.restart().name, ws.name)
        web.shared.open_workspace(destination)
        self.assertTrue(workspace.load(self.home, destination.name).opened)
        self.assertEqual(self.restart().name, destination.name)

    def test_concurrent_starts_keep_both_jobs_without_using_a_suffixed_link(self):
        for delayed in ("save", "create"):
            with self.subTest(delayed=delayed):
                home = self.tmp / delayed
                home.mkdir()
                outside = self.tmp / (delayed + "-outside")
                outside.mkdir()
                (home / "trials-2").symlink_to(outside, target_is_directory=True)
                waiting, second_done = threading.Event(), threading.Event()
                outcomes, errors = [], []
                real = getattr(workspace, delayed)

                def delay(*args, **kwargs):
                    if threading.current_thread().name == "first" and not waiting.is_set():
                        waiting.set()
                        second_done.wait(1)
                    return real(*args, **kwargs)

                def start(name):
                    try:
                        outcomes.append(web.execute.begin([execution.Plan(name=name, script="true")], "trials"))
                    except BaseException as error:
                        errors.append(error)
                    finally:
                        if name == "second":
                            second_done.set()

                with patch.object(web.shared, "WS_HOME", str(home)), patch.dict(execution.EXECUTIONS, clear=True), \
                        patch.dict(os.environ, {"RUNS_DIR": str(self.tmp / (delayed + "-runs"))}), \
                        patch.object(execution.Plan, "check", return_value=""), \
                        patch.object(execution.Execution, "_main", lambda ex: None), patch.object(workspace, delayed, delay):
                    first = threading.Thread(target=start, args=("first",), name="first")
                    second = threading.Thread(target=start, args=("second",), name="second")
                    first.start()
                    try:
                        self.assertTrue(waiting.wait(5))
                        second.start()
                    finally:
                        first.join(5)
                        if second.ident is not None:
                            second.join(5)
                        for ex in list(execution.EXECUTIONS.values()):
                            ex.thread.join(5)
                    self.assertFalse(first.is_alive() or second.is_alive())
                    self.assertEqual(errors, [])
                    self.assertEqual([outcome[2] for outcome in outcomes], [200, 200])
                    self.assertFalse((outside / "workspace.json").exists())
                    runs = list(execution.EXECUTIONS.values())
                    self.assertEqual(len(runs), 2)
                    self.assertEqual({ex.workspace for ex in runs}, {"trials"})
                    self.assertEqual(set(workspace.load(str(home), "trials").roots), {ex.jobs for ex in runs})
                    self.assertIsNone(web.shared.STATE["workspace"])

    def test_a_linked_workspace_manifest_is_refused_before_it_is_read(self):
        outside = workspace.create(str(self.tmp / "outside"), ["/r/kept"], "kept")
        inside = workspace.create(self.home, [str(self.root)], "inside")
        destination = Path(self.home) / "trials"
        destination.mkdir()
        manifest = destination / "workspace.json"
        plan = SimpleNamespace(name="launch", check=lambda: "")
        run = SimpleNamespace(jobs=str(self.tmp / "runs" / "launch" / "jobs"), file_under=lambda name: None)
        for target in (Path(outside.dir) / "workspace.json", Path(inside.dir) / "workspace.json", self.tmp / "absent.json"):
            with self.subTest(target=target.relative_to(self.tmp)):
                manifest.symlink_to(target)
                try:
                    with patch("builtins.open", wraps=open) as read, patch.dict(execution.EXECUTIONS, clear=True), \
                            patch.object(execution, "start", return_value=run) as start:
                        runs, problem, status = web.execute.begin([plan], "trials")
                    self.assertEqual((status, read.call_count, start.call_count), (400, 0, 0))
                    self.assertEqual(runs, [])
                    self.assertEqual(problem, "A launch workspace must be inside the workspaces folder and cannot be a symbolic link.")
                    self.assertTrue(manifest.is_symlink())
                finally:
                    manifest.unlink()

    def test_workspace_path_conflicts_leave_no_execution_or_run_record(self):
        home = Path(self.home)
        home.mkdir()
        (home / "occupied-file").write_text("keep")
        (home / "occupied-manifest" / "workspace.json").mkdir(parents=True)
        for name in ("occupied-file", "occupied-manifest"):
            with self.subTest(name=name), patch.dict(execution.EXECUTIONS, clear=True), \
                    patch.object(execution.Plan, "check", return_value=""), \
                    patch.object(execution.Execution, "_main", lambda ex: None):
                try:
                    runs, problem, status = web.execute.begin([execution.Plan(name=name, script="true")], name)
                finally:
                    for ex in list(execution.EXECUTIONS.values()):
                        ex.thread.join(5)
                self.assertEqual((runs, status), ([], 400), problem)
                self.assertEqual(execution.EXECUTIONS, {})
                self.assertEqual(list((self.tmp / "runs").glob("*/run.json")), [])
        self.assertEqual((home / "occupied-file").read_text(), "keep")
        self.assertTrue((home / "occupied-manifest" / "workspace.json").is_dir())

    def test_an_absent_or_null_workspace_keeps_the_default_destination(self):
        for opened in (False, True):
            with self.subTest(opened=opened), patch.dict(execution.EXECUTIONS, clear=True), \
                    patch.object(execution.Plan, "check", return_value=""), \
                    patch.object(execution.Execution, "_main", lambda ex: None):
                web.shared.close_workspace()
                ws = workspace.create(self.home, [str(self.root)], "existing") if opened else None
                if ws:
                    web.shared.open_workspace(ws)
                for i, extra in enumerate(({}, {"workspace": None})):
                    body = {"name": f"default-{opened}-{i}", "script": "true", **extra}
                    with web.app.test_request_context():
                        response = web.execute.start(body)
                    try:
                        self.assertEqual(response.status_code, 200)
                        ws = ws or web.shared.STATE["workspace"]
                        self.assertIs(web.shared.STATE["workspace"], ws)
                        run = execution.EXECUTIONS[response.json["id"]]
                        self.assertEqual(run.workspace, ws.name)
                        self.assertIn(run.jobs, workspace.load(self.home, ws.name).roots)
                    finally:
                        response.close()
                        for ex in list(execution.EXECUTIONS.values()):
                            ex.thread.join(5)

    def test_a_second_server_on_the_runs_folder_stops_with_one_line(self):
        refused = execution.Followed("another Nullius follows the runs in /r: stop it before starting this one")
        with patch.object(execution, "restore", side_effect=refused), self.assertRaises(SystemExit) as end:
            self.restart()
        self.assertEqual(end.exception.code, f"nullius: {refused}")
        with patch.object(execution, "restore") as restore:
            self.restart(["--debug"])                          # the reloader's watcher: the server it starts follows the runs
        restore.assert_not_called()

    def test_job_paths_given_win(self):
        workspace.create(self.home, ["/elsewhere"], label="witty pelican")
        self.assertEqual(self.restart([str(self.root)]).roots, [str(self.root)])

    def _job(self, folder, agent):
        (folder / f"{agent}__t").mkdir(parents=True)
        (folder / "config.json").write_text(json.dumps({"agents": [{"name": agent, "model_name": "m/1"}]}))
        (folder / "result.json").write_text(json.dumps({"started_at": "2026-01-01T00:00:00+00:00"}))
        (folder / f"{agent}__t" / "result.json").write_text(json.dumps(
            {"task_name": "t", "trial_name": f"{agent}__t", "agent_info": {"name": agent}}))

    def test_a_job_root_through_a_link_then_up_opens_the_job_it_reaches_as_the_command_does(self):
        # `local/via` links to `pair/child`, both jobs: `local/via/..` is `pair`, as `nullius runs list` reads it
        self._job(self.tmp / "local", "x"); self._job(self.tmp / "pair", "a")
        (self.tmp / "pair" / "child").mkdir()
        (self.tmp / "local" / "via").symlink_to(self.tmp / "pair" / "child")
        for root in ("local/via/..", "local/v*/.."):
            with self.subTest(root=root):
                ws = self.restart([os.path.join(self.tmp, root)])
                self.assertEqual([(j.job_id, j.uid) for j in parse.load_all(ws.roots)],
                                 [(j.job_id, j.uid) for j in parse.load_all([os.path.join(self.tmp, "local", "via", "..")])])
                client = web.app.test_client()
                self.assertIn("a__t", client.get("/job/pair").get_data(as_text=True))
                self.assertEqual(client.get("/job/local").status_code, 404)
        missing = os.path.join(self.tmp, "local", "via", "..", "missing", "..", "child")   # no `missing`: unusable
        self.assertEqual(web.shared.resolve_submitted_paths([missing]), ([], [missing]))

    def test_a_glob_through_a_link_then_up_matches_what_the_system_reaches(self):
        # `local/special` links to `files/[a]/child`: `local/special/../*` is `[a]`'s folders, never `a`'s
        self._job(self.tmp / "files" / "[a]" / "one", "o"); self._job(self.tmp / "files" / "a" / "wrong", "w")
        (self.tmp / "files" / "[a]" / "child").mkdir(); (self.tmp / "local").mkdir()
        (self.tmp / "local" / "special").symlink_to(self.tmp / "files" / "[a]" / "child")
        good, _ = web.shared.resolve_submitted_paths([os.path.join(self.tmp, "local", "special", "..", "*")])
        self.assertEqual(sorted(os.path.basename(p) for p in good), ["child", "one"])


class ResumeIntoWorkspace(unittest.TestCase):
    """A restart while a run started from the builder goes on: the run's job goes back into the workspace it started in."""
    def setUp(self):
        self.stack = ExitStack(); self.addCleanup(self.stack.close)
        self.tmp = Path(tempfile.mkdtemp(prefix="nullius-resume-")); self.addCleanup(shutil.rmtree, self.tmp, True)
        self.home = str(self.tmp / "ws")
        self.stack.enter_context(patch.dict(os.environ, {"RUNS_DIR": str(self.tmp / "runs"), "JOB_ROOTS": ""}))
        self.stack.enter_context(patch.dict(web.app.config, TESTING=True))
        self.stack.enter_context(patch.dict(execution.EXECUTIONS, clear=True))
        self.stack.enter_context(patch.object(web.shared, "WS_HOME", self.home))
        self.stack.enter_context(patch.dict(web.shared.STATE, {"workspace": None, "roots": [], "label": "", "job_roots": []}))
        self.stack.enter_context(patch.object(web.app, "run", lambda **kw: None))       # main() serves nothing
        roots = [self.tmp / "a", self.tmp / "b"]
        for r in roots:
            r.mkdir()
        self.held = [str(r) for r in roots]
        self.ws = workspace.create(self.home, self.held, label="witty pelican")
        web.shared.open_workspace(self.ws)
        self.client = web.app.test_client()
        r = self.client.get("/new-run"); self.addCleanup(r.close)
        with self.client.session_transaction() as s:
            self.csrf = s["csrf"]
        # a run that pauses after its first part, so it is still alive when the app stops
        parts = [{"id": "a", "label": "a", "script": "exit 2"}, {"id": "b", "label": "b", "script": "echo b"}]
        r = self.client.post("/run", data=json.dumps({"name": "p", "script": "", "where": "local", "parts": parts}), content_type="application/json",
                             headers={"Origin": "http://localhost", "X-CSRF-Token": self.csrf}); self.addCleanup(r.close)
        self.assertEqual(r.status_code, 200, r.get_data(as_text=True))
        self.jobs = str(self.tmp / "runs" / "p" / "jobs")
        self.record = self.tmp / "runs" / "p" / "run.json"
        for _ in range(250):
            if json.loads(self.record.read_text())["state"] == "paused":
                break
            time.sleep(0.02)
        ex = execution.EXECUTIONS[r.json["id"]]
        ex._save = lambda: None                                # the app stops: the old thread writes no record again
        execution.EXECUTIONS.clear()

    def restart(self):
        web.shared.STATE.update({"workspace": None, "roots": [], "label": "", "job_roots": []})   # the app stops
        web.main([])
        back = list(execution.EXECUTIONS.values())
        self.addCleanup(lambda: [e.stop() for e in back])
        return web.shared.STATE["workspace"]

    def test_a_restart_reopens_the_open_workspace_and_puts_the_run_back_into_its_own(self):
        self.ws.opened = "2000-01-01T00:00:00+00:00"
        workspace.save(self.ws)
        other = workspace.create(self.home, [str(self.tmp / "a")], label="quiet otter")
        web.shared.open_workspace(other)
        self.assertEqual(self.restart().name, other.name)                                  # the run does not open its workspace
        self.assertEqual(len(workspace.list_all(self.home)), 2)                                # no new workspace
        self.assertIn(self.jobs, workspace.load(self.home, self.ws.name).roots)
        self.assertNotIn(self.jobs, workspace.load(self.home, other.name).roots)
        self.assertEqual(json.loads(self.record.read_text())["workspace"], self.ws.name)

    def test_a_rename_refiles_the_run_and_a_restart_puts_it_back_in_the_renamed_workspace(self):
        rec, plan = execution.recorded(str(self.record.parent))
        ex = execution.Execution(execution.Plan.from_dict(plan), root=str(self.tmp / "runs"), record=rec)
        execution.EXECUTIONS[ex.id] = ex                                                     # the run as the page holds it
        r = self.client.post("/workspaces/rename", data={"name": self.ws.name, "label": "sharp lemur", "csrf": self.csrf},
                             headers={"Origin": "http://localhost"}); self.addCleanup(r.close)
        self.assertEqual(r.status_code, 302)
        self.assertEqual(json.loads(self.record.read_text())["workspace"], "sharp-lemur")
        execution.EXECUTIONS.clear()
        renamed = workspace.load(self.home, "sharp-lemur"); renamed.opened = "2000-01-01T00:00:00+00:00"; workspace.save(renamed)
        other = workspace.create(self.home, [str(self.tmp / "a")], label="quiet otter")
        web.shared.open_workspace(other)
        self.assertEqual(self.restart().name, other.name)
        self.assertIn(self.jobs, workspace.load(self.home, "sharp-lemur").roots)
        self.assertNotIn(self.jobs, workspace.load(self.home, other.name).roots)

    def test_a_run_filed_under_a_name_no_workspace_has_stays_out_of_the_open_one(self):
        workspace.rename(self.home, self.ws, "sharp lemur")                                    # its record not refiled: the name is gone
        self.ws.opened = "2000-01-01T00:00:00+00:00"; workspace.save(self.ws)
        other = workspace.create(self.home, [str(self.tmp / "a")], label="quiet otter")
        web.shared.open_workspace(other)
        self.assertEqual(self.restart().name, other.name)                                  # the open one stays open
        self.assertEqual(workspace.load(self.home, other.name).roots, [str(self.tmp / "a")])
        self.assertIn(self.jobs, workspace.load(self.home, "sharp-lemur").roots)

    def test_a_restart_leaves_a_closed_workspace_closed(self):
        r = self.client.post("/change-source", data={"csrf": self.csrf}); self.addCleanup(r.close)
        self.assertEqual(r.status_code, 302)
        self.assertIsNone(self.restart())
        self.assertIn(self.jobs, workspace.load(self.home, self.ws.name).roots)

    def test_an_old_record_goes_into_the_reopened_workspace(self):
        rec = json.loads(self.record.read_text()); rec.pop("workspace", None); self.record.write_text(json.dumps(rec))
        self.assertEqual(self.restart().name, self.ws.name)
        self.assertEqual(len(workspace.list_all(self.home)), 1)

    def test_a_run_whose_workspace_is_gone_gets_one_as_before(self):
        workspace.delete(self.home, self.ws.name)
        again = self.restart()
        self.assertEqual(again.roots, [self.jobs])

    def test_an_old_record_with_no_workspace_open_gets_one_as_before(self):
        rec = json.loads(self.record.read_text()); rec.pop("workspace", None); self.record.write_text(json.dumps(rec))
        web.shared.close_workspace()
        again = self.restart()
        self.assertNotEqual(again.name, self.ws.name)
        self.assertEqual(again.roots, [self.jobs])
        self.assertEqual(workspace.load(self.home, self.ws.name).roots, self.held + [self.jobs])   # added when it started, left as it is


class Credentials(unittest.TestCase):
    def test_a_run_on_openai_is_given_openais_endpoint(self):
        """A Harbor part's script binds its clients' endpoint from API_URL and
        refuses to start without it."""
        from web import execute as execute_web
        with tempfile.TemporaryDirectory() as tmp:
            plan = execution.Plan(name="oa", script='echo "url=${API_URL:?Set API_URL in your shell}"', model="m",
                                  **execute_web.credentials_for("openai"))
            ex = execution.Execution(plan, root=tmp, env={"OPENAI_API_KEY": "sk-oa-0123456789abcdef"}).start()
            for _ in range(200):
                if ex.state in ("done", "failed"):
                    break
                time.sleep(0.05)
        self.assertEqual((ex.state, ex.error), ("done", None), ex.lines)
        self.assertIn("url=https://api.openai.com/v1", "\n".join(ex.lines))


class WorkspaceDelete(unittest.TestCase):
    """Delete on the Workspaces page: the workspace goes, its roots stay, the open one closes; a form token is needed."""
    def setUp(self):
        from nullius import workspace
        self.stack = ExitStack(); self.addCleanup(self.stack.close)
        self.tmp = Path(tempfile.mkdtemp(prefix="nullius-wsdel-")); self.addCleanup(shutil.rmtree, self.tmp, True)
        self.stack.enter_context(patch.object(web.shared, "WS_HOME", str(self.tmp / "ws")))
        self.stack.enter_context(patch.object(web.judge.store, "home", return_value=str(self.tmp / "data")))
        self.stack.enter_context(patch.dict(web.app.config, TESTING=True))
        self.stack.enter_context(patch.dict(web.shared.STATE, {"workspace": None, "roots": [], "label": "", "job_roots": []}))
        root = self.tmp / "jobs"; root.mkdir()
        self.ws = workspace.create(str(self.tmp / "ws"), [str(root)], label="gone soon")
        self.client = web.app.test_client()
        r = self.client.get("/workspaces"); self.addCleanup(r.close)
        self.assertIn('aria-label="Delete workspace gone soon" title="Delete workspace"', r.get_data(as_text=True))
        with self.client.session_transaction() as s:
            self.csrf = s["csrf"]

    def page(self, url):
        r = self.client.get(url); self.addCleanup(r.close)
        self.assertEqual(r.status_code, 200)
        return r.get_data(as_text=True)

    def test_a_restart_with_the_same_paths_reopens_the_workspace_its_runs_went_into(self):
        runs = self.tmp / "runs"
        self.stack.enter_context(patch.dict(os.environ, {"RUNS_DIR": str(runs)}))
        web.shared.open_workspace(self.ws)
        web.shared.adopt_roots([str(runs / "smoke" / "jobs")])               # a run started from the page
        web.shared.STATE["workspace"] = None                                 # the server stops
        again = web.shared.adopt_roots([str(self.tmp / "jobs")])             # and starts with the same path
        self.assertEqual(again.name, self.ws.name)
        self.assertIn(str(runs / "smoke" / "jobs"), again.roots)

    def test_rename_renames_the_open_workspace_and_its_name(self):
        from nullius import workspace
        web.shared.open_workspace(self.ws)
        r = self.client.post("/workspaces/rename", data={"name": self.ws.name, "label": "tau3 test", "csrf": self.csrf}, headers={"Origin": "http://localhost"}); self.addCleanup(r.close)
        self.assertEqual(r.status_code, 302)
        ws = web.shared.STATE["workspace"]
        self.assertEqual((ws.name, ws.label), ("tau3-test", "tau3 test"))
        self.assertIsNone(workspace.load(str(self.tmp / "ws"), "gone-soon"))
        self.assertTrue(all(not p.startswith(str(self.tmp / "ws" / "gone-soon")) for p in web.shared.STATE["job_roots"]))   # read from where it is now
        page = self.client.get("/workspaces"); self.addCleanup(page.close)
        self.assertNotIn("gone-soon", page.get_data(as_text=True))

    def test_any_workspace_renames_from_its_row_open_or_not(self):
        """Nothing open and every row still has its
        name field; the one renamed is the one the row names. A form token is
        needed, as for the ×: a rename moves a directory."""
        from nullius import workspace
        home = str(self.tmp / "ws")
        other = workspace.create(home, [str(self.tmp / "jobs")], label="sharp lemur")
        page = self.client.get("/workspaces"); self.addCleanup(page.close)
        html = page.get_data(as_text=True)
        self.assertEqual(html.count('class="ws-rename" hidden>'), 2)                                         # a field on every row, none open
        for ws in (self.ws, other):
            self.assertIn(f'<input type="hidden" name="name" value="{ws.name}">', html)
        self.assertEqual(self.client.post("/workspaces/rename", data={"name": other.name, "label": "x"}, headers={"Origin": "http://localhost"}).status_code, 403)   # no token
        r = self.client.post("/workspaces/rename", data={"name": other.name, "label": "tau3 test", "csrf": self.csrf}, headers={"Origin": "http://localhost"}); self.addCleanup(r.close)
        self.assertEqual(r.status_code, 302); self.assertTrue(r.location.endswith("/workspaces"))
        self.assertEqual(workspace.load(home, "tau3-test").label, "tau3 test"); self.assertIsNone(workspace.load(home, "sharp-lemur"))
        r = self.client.post("/workspaces/rename", data={"name": "tau3-test", "label": "tau3 cards", "view": "cards", "csrf": self.csrf}, headers={"Origin": "http://localhost"}); self.addCleanup(r.close)
        self.assertTrue(r.location.endswith("/workspaces?view=cards"))                                      # back to the cards it was renamed from
        self.assertEqual(workspace.load(home, "tau3-cards").label, "tau3 cards")
        self.assertEqual(workspace.load(home, self.ws.name).label, "gone soon")                               # the other one untouched
        self.assertIsNone(web.shared.STATE["workspace"])                                                      # renaming opens nothing

    def test_a_rename_the_disk_refuses_says_so_on_the_page(self):
        from unittest.mock import patch
        from nullius import workspace
        with patch.object(workspace, "rename", side_effect=OSError(39, "Directory not empty")):
            r = self.client.post("/workspaces/rename", data={"name": self.ws.name, "label": "tau3 test", "csrf": self.csrf},
                                 headers={"Origin": "http://localhost"}, follow_redirects=True)
        self.addCleanup(r.close)
        self.assertEqual(r.status_code, 200)
        self.assertIn("could not be renamed", r.get_data(as_text=True))

    def test_delete(self):
        from nullius import workspace
        web.shared.STATE["workspace"] = self.ws
        self.assertEqual(self.client.post(f"/workspaces/delete/{self.ws.name}", data={}, headers={"Origin": "http://localhost"}).status_code, 403)   # no token
        r = self.client.post(f"/workspaces/delete/{self.ws.name}", data={"csrf": self.csrf}, headers={"Origin": "http://localhost"}); self.addCleanup(r.close)
        self.assertEqual(r.status_code, 302)
        self.assertIsNone(workspace.load(str(self.tmp / "ws"), self.ws.name)); self.assertTrue((self.tmp / "jobs").exists())
        self.assertIsNone(web.shared.STATE["workspace"])                                                       # the open one closed
        again = self.client.post(f"/workspaces/delete/{self.ws.name}", data={"csrf": self.csrf}, headers={"Origin": "http://localhost"}, follow_redirects=True); self.addCleanup(again.close)
        self.assertIn("No workspace called", again.get_data(as_text=True))


class RunDelete(unittest.TestCase):
    """Delete on a launch in Runs: asked in a dialog, with every run of the launch
    and what else goes, its shards with it; the job page only links to it; a
    form token and runs that have ended are needed; the launch leaves every page."""
    def setUp(self):
        from nullius.judge import store
        from tests.test_workspace import _job_dir, _write_json
        self._job_dir, self._write_json = _job_dir, _write_json
        self.stack = ExitStack(); self.addCleanup(self.stack.close)
        self.tmp = Path(tempfile.mkdtemp(prefix="nullius-rundel-")); self.addCleanup(shutil.rmtree, self.tmp, True)
        self.home = str(self.tmp / "ws")
        self.stack.enter_context(patch.object(store, "home", return_value=str(self.tmp / "data")))
        self.stack.enter_context(patch.dict(os.environ, {"RUNS_DIR": str(self.tmp / "runs")}))
        self.stack.enter_context(patch.dict(web.app.config, TESTING=True))
        self.stack.enter_context(patch.dict(execution.EXECUTIONS, clear=True))
        self.stack.enter_context(patch.object(web.shared, "WS_HOME", self.home))
        self.stack.enter_context(patch.dict(web.shared.STATE, {"workspace": None, "roots": [], "label": "", "job_roots": []}))
        self.run_dir = self.tmp / "runs" / "r1"
        _write_json(str(self.run_dir / "run.json"), {"plan": execution.Plan(name="r1", script="true", jobs=[{"name": "r1-a"}, {"name": "r1-b"}]).to_dict(), "state": "done", "step": "run"})
        _job_dir(str(self.run_dir / "jobs"), "r1-a"); _job_dir(str(self.run_dir / "jobs"), "r1-b")
        execution.restore()
        self.ex = next(iter(execution.EXECUTIONS.values()))
        self.ws = workspace.create(self.home, [str(self.run_dir / "jobs")], label="witty pelican")
        workspace.create(self.home, [str(self.run_dir / "jobs")], label="sharp lemur")
        store.save(self.ws.dir, "r1-a", "t0", {"questions": "v", "answers": {}})
        web.shared.open_workspace(self.ws)
        self.client = web.app.test_client()
        r = self.client.get("/workspaces"); self.addCleanup(r.close)
        with self.client.session_transaction() as s:
            self.csrf = s["csrf"]

    def delete(self, key=None, csrf=None, hosts=()):
        r = self.client.post(f"/launch/{key or 'run:' + self.ex.id}/delete", data={"csrf": self.csrf if csrf is None else csrf, "host": list(hosts)},
                             headers={"Origin": "http://localhost"})
        self.addCleanup(r.close)
        return r

    def get(self, path):
        r = self.client.get(path); self.addCleanup(r.close)
        return r

    def sharded(self, foreign=False):
        """A launch of two shards, each a run of its own on a host of its own; with *foreign*, a third shard from elsewhere."""
        from tests.test_standard_shard import write_shard
        roots = []
        for i in (1, 2):
            d = self.tmp / "runs" / f"s{i}"
            plan = execution.Plan(name=f"s{i}", script="true", host=hosts.parse(f"ubuntu@10.0.0.{3 + i}"), jobs=[{"name": f"L1-shard-{i}of3"}])
            self._write_json(str(d / "run.json"), {"plan": plan.to_dict(), "state": "done", "step": "run"})
            write_shard(str(d / "jobs"), f"L1-shard-{i}of3", [f"u-{i}"], i, 3, total=3)
            roots.append(str(d / "jobs"))
        if foreign:
            write_shard(str(self.tmp / "elsewhere"), "L1-shard-3of3", ["u-3"], 3, 3, total=3)
            roots.append(str(self.tmp / "elsewhere"))
        execution.restore()
        key = "run:" + next(e.id for e in execution.EXECUTIONS.values() if e.plan.name == "s1")
        web.shared.open_workspace(workspace.create(self.home, roots, label="calm otter"))
        return key

    def test_the_launch_asks_what_goes(self):
        html = self.get("/runs?view=launch").get_data(as_text=True)
        self.assertIn(f'action="/launch/run:{self.ex.id}/delete"', html)
        self.assertIn(f'<input type="hidden" name="csrf" value="{self.csrf}">', html)
        self.assertIn('<button type="button" class="btn sm ghost danger launch-delete-btn" aria-haspopup="dialog">Delete launch</button>', html)
        self.assertEqual(html.count('<dialog class="std-how launch-delete" id="launch-delete" aria-labelledby="launch-delete-h"></dialog>'), 1)
        said = re.sub(r"<[^>]+>", " ", re.search(r'<template class="launch-ask">(.*?)</template>', html, re.S).group(1))
        self.assertRegex(" ".join(said.split()), r"^Delete launch r1-\* \S+ \S+ 1 folder · \d+(\.\d)? (Bytes|kB) · up to 1 judgement · "
                                                 r"workspaces (witty pelican, sharp lemur|sharp lemur, witty pelican) Keep it Delete launch$")
        self.assertIn('<button type="submit" formmethod="dialog" class="btn ghost" autofocus>Keep it</button><button type="submit" class="btn danger">Delete launch</button>', html)
        self.assertNotIn('name="host"', html)                                              # ran here: no host copy
        self.assertNotIn("Delete launch", self.get("/runs?view=all").get_data(as_text=True).split('id="view-all"')[1])   # rows there are jobs

    def test_the_job_page_links_to_its_launch_and_the_link_opens_the_question(self):
        html = self.get("/job/r1-a").get_data(as_text=True)
        link = f"/runs?view=launch&amp;delete=run:{self.ex.id}"                            # no #anchor: its scroll would take focus from the dialog
        self.assertIn(f'href="{link}">Delete its launch…</a>', html)
        self.assertNotIn("/delete\"", html)                                                # never this job alone
        runs = self.get(link.replace("&amp;", "&")).get_data(as_text=True)
        self.assertIn(f'id="run-{self.ex.id}"', runs)
        self.assertIn("launch-delete-btn", runs.split(f'id="run-{self.ex.id}"')[1].split("</section>")[0])   # the button ?delete= opens the dialog from

    def test_a_sharded_launch_goes_whole_each_copy_from_its_own_host(self):
        key = self.sharded()
        html = self.get("/runs?view=launch").get_data(as_text=True)
        self.assertEqual(html.count('class="launch"'), 1)
        said = re.sub(r"<[^>]+>", " ", re.search(r'<template class="launch-ask">(.*?)</template>', html, re.S).group(1))
        self.assertRegex(" ".join(said.split()), r"^Delete launch L1 \S+ \(2 shards\) 2 folders · [^·]+ · workspace calm otter Its copy on")
        for h in ("ubuntu@10.0.0.4", "ubuntu@10.0.0.5"):
            self.assertIn(f'<input type="checkbox" name="host" value="{h}" checked> Its copy on <b>{h}</b>', html)
        self.assertIn(f"delete={key}", self.get("/job/L1-shard-2of3").get_data(as_text=True))
        calls = []
        with patch.object(execution, "subprocess_run", lambda argv, timeout: calls.append(argv[-2]) or (0, "")):
            r = self.delete(key, hosts=["ubuntu@10.0.0.4", "ubuntu@10.0.0.5"])
        self.assertEqual(sorted(calls), ["ubuntu@10.0.0.4", "ubuntu@10.0.0.5"])
        self.assertFalse((self.tmp / "runs" / "s1").exists()); self.assertFalse((self.tmp / "runs" / "s2").exists())
        self.assertIn('Deleted launch <span class="mono">L1</span>.', self.get(r.headers["Location"]).get_data(as_text=True))

    def test_a_host_that_does_not_answer_is_said_in_the_notice(self):
        key = self.sharded()
        with patch.object(execution, "subprocess_run", lambda argv, timeout: (255, "ssh: connect to host: No route") if argv[-2].endswith(".5") else (0, "")):
            r = self.delete(key, hosts=["ubuntu@10.0.0.4", "ubuntu@10.0.0.5"])
        self.assertIn('Deleted launch <span class="mono">L1</span>; the copy of s2 on ubuntu@10.0.0.5 stays: ssh: connect to host: No route.',
                      self.get(r.headers["Location"]).get_data(as_text=True))

    def test_a_folder_that_cannot_go_is_said_in_the_notice(self):
        real = execution.trash.os.rename
        def rename(src, dst, *a, **k):
            if os.path.basename(src) in ("r1", "s2"):
                raise PermissionError(1, "Operation not permitted", src)                # as under a sticky runs root
            return real(src, dst, *a, **k)
        stays = lambda name: f"; {name} stays in {os.path.realpath(self.tmp / 'runs' / name)}: Operation not permitted, its owner or root can remove it."
        with patch.object(execution.trash.os, "rename", rename):
            r = self.delete()                                                              # its one run kept whole: nothing went
            self.assertIn('Could not delete launch <span class="mono">r1-*</span>' + stays("r1"), self.get(r.headers["Location"]).get_data(as_text=True))
            r = self.delete(self.sharded())                                                # one of its two runs went
            self.assertIn('Deleted part of launch <span class="mono">L1</span>' + stays("s2"), self.get(r.headers["Location"]).get_data(as_text=True))
        self.assertTrue(self.run_dir.is_dir())

    def test_a_launch_with_a_job_from_elsewhere_has_no_delete(self):
        key = self.sharded(foreign=True)
        html = self.get("/runs?view=launch").get_data(as_text=True)
        self.assertEqual(html.count('class="launch"'), 1)
        self.assertNotIn("Delete launch", html)
        self.assertNotIn("Delete its launch", self.get("/job/L1-shard-1of3").get_data(as_text=True))
        r = self.delete(key)
        self.assertIn("L1 has runs that Nullius did not start: it cannot be deleted here.", self.get(r.headers["Location"]).get_data(as_text=True))
        self.assertTrue((self.tmp / "runs" / "s1").is_dir())

    def test_a_launch_with_a_run_still_going_has_no_delete_and_is_refused(self):
        key = self.sharded()
        next(e for e in execution.EXECUTIONS.values() if e.plan.name == "s2").state = "running"
        self.assertNotIn("Delete launch", self.get("/runs?view=launch").get_data(as_text=True))
        self.assertNotIn("Delete its launch", self.get("/job/L1-shard-1of3").get_data(as_text=True))
        r = self.delete(key)
        self.assertEqual(r.status_code, 302)
        self.assertIn("s2 is running: stop it before you delete it", self.get(r.headers["Location"]).get_data(as_text=True))
        self.assertTrue((self.tmp / "runs" / "s1").is_dir())

    def test_a_run_whose_host_has_not_answered_the_stop_goes_from_here_alone(self):
        key = self.sharded()
        s2 = next(e for e in execution.EXECUTIONS.values() if e.plan.name == "s2")
        s2.state, s2.unanswered = "stopping", True
        html = self.get("/runs?view=launch").get_data(as_text=True)
        self.assertIn("<p><b>ubuntu@10.0.0.5</b> has not answered the Stop: s2 may still be running there, and its copy stays.</p>", html)
        self.assertIn('value="ubuntu@10.0.0.4"', html); self.assertNotIn('value="ubuntu@10.0.0.5"', html)
        self.assertIn(f"delete={key}", self.get("/job/L1-shard-2of3").get_data(as_text=True))
        calls = []
        with patch.object(execution, "subprocess_run", lambda argv, timeout: calls.append(argv[-2]) or (0, "")):
            r = self.delete(key, hosts=["ubuntu@10.0.0.4", "ubuntu@10.0.0.5"])                # a stale form names it: still kept
        self.assertEqual(calls, ["ubuntu@10.0.0.4"])
        self.assertFalse((self.tmp / "runs" / "s2").exists()); self.assertTrue(s2.deleted)
        self.assertIn('Deleted launch <span class="mono">L1</span>; ubuntu@10.0.0.5 has not answered the Stop: s2 may still be running there, and its copy stays.',
                      self.get(r.headers["Location"]).get_data(as_text=True))

    def test_a_form_token_is_needed(self):
        self.assertEqual(self.delete(csrf="").status_code, 403)
        self.assertEqual(self.delete(csrf="stale").status_code, 403)
        self.assertTrue(self.run_dir.is_dir())

    def test_delete_removes_the_launch_from_every_page(self):
        r = self.delete()
        self.assertEqual((r.status_code, r.headers["Location"]), (302, "/runs?view=launch"))
        notice = self.client.get(r.headers["Location"], follow_redirects=True); self.addCleanup(notice.close)
        self.assertIn('Deleted launch <span class="mono">r1-*</span>.', notice.get_data(as_text=True))
        self.assertFalse(self.run_dir.exists())
        self.assertEqual(web.shared.STATE["workspace"].roots, []); self.assertEqual(web.shared.STATE["job_roots"], [])
        self.assertTrue(all(w.roots == [] for w in workspace.list_all(self.home)))
        self.assertFalse((Path(self.ws.dir) / "judgements" / "r1-a").exists())
        self.assertEqual(self.get("/job/r1-a").status_code, 404)
        self.assertEqual(self.delete().status_code, 404)                                    # gone from every launch too
        runs = self.client.get("/runs?view=launch", follow_redirects=True); self.addCleanup(runs.close)
        self.assertEqual(runs.status_code, 200); self.assertNotIn("r1-a", runs.get_data(as_text=True))


class LaunchAgain(unittest.TestCase):
    """Run again on a suite's launch that ended with members not begun: its command once more, in its run, which
    starts the members without a job (``Execution.rest``); asked in a dialog that lists them; a form token needed."""
    def setUp(self):
        from tests.test_workspace import _job_dir, _write_json
        self.stack = ExitStack(); self.addCleanup(self.stack.close)
        self.tmp = Path(tempfile.mkdtemp(prefix="nullius-again-")); self.addCleanup(shutil.rmtree, self.tmp, True)
        self.stack.enter_context(patch.dict(os.environ, {"RUNS_DIR": str(self.tmp / "runs")}))
        self.stack.enter_context(patch.dict(web.app.config, TESTING=True))
        self.stack.enter_context(patch.dict(execution.EXECUTIONS, clear=True))
        self.stack.enter_context(patch.object(web.shared, "WS_HOME", str(self.tmp / "ws")))
        self.stack.enter_context(patch.dict(web.shared.STATE, {"workspace": None, "roots": [], "label": "", "job_roots": []}))
        jobs = [{"name": f"s__{m}", "agent": "fake", "part": "fake", "launch": "s"} for m in ("a.all", "b.all")]
        plan = execution.Plan(name="s", script="", runner="standard", keyless=True, jobs=jobs,
                              parts=[{"id": "fake", "label": "Demo 2026-12", "script": "nullius standard run demo fake --name s"}])
        _write_json(str(self.tmp / "runs" / "s" / "run.json"), {"plan": plan.to_dict(), "state": "stopped", "step": "run",
                                                                 "launched": "fake", "ends": {"fake": {"rc": 130, "at": 1}}})
        _job_dir(str(self.tmp / "runs" / "s" / "jobs"), "s__a.all")
        execution.restore()
        self.ex = next(iter(execution.EXECUTIONS.values()))
        web.shared.open_workspace(workspace.create(str(self.tmp / "ws"), [str(self.tmp / "runs" / "s" / "jobs")], label="calm otter"))
        self.client = web.app.test_client()
        r = self.client.get("/workspaces"); self.addCleanup(r.close)
        with self.client.session_transaction() as s:
            self.csrf = s["csrf"]

    def page(self):
        r = self.client.get("/runs?view=launch"); self.addCleanup(r.close)
        return r.get_data(as_text=True)

    def again(self, csrf=None):
        r = self.client.post(f"/launch/run:{self.ex.id}/again", data={"csrf": self.csrf if csrf is None else csrf}, headers={"Origin": "http://localhost"})
        self.addCleanup(r.close)
        return r

    def test_the_launch_asks_and_its_run_runs_its_command_again_for_the_members_not_begun(self):
        html = self.page()
        self.assertIn('<button type="button" class="btn ghost sm launch-again-btn" aria-haspopup="dialog">Run again</button>', html)
        asked = re.search(r'<template class="launch-again">(.*?)</template>', html, re.S).group(1)
        self.assertIn(f'action="/launch/run:{self.ex.id}/again"', asked)
        self.assertEqual(re.findall(r'<li class="mono">([^<]+)</li>', asked), ["s__b.all"])          # s__a.all has its job: skipped
        with patch.object(execution.Execution, "again") as again:
            self.assertEqual(self.again(csrf="").status_code, 403)
            again.assert_not_called()
            self.assertEqual(self.again().status_code, 302)
        again.assert_called_once_with({"id": "again-1", "label": "Demo 2026-12 again", "again": "fake", "jobs": ["s__b.all"],
                                       "script": "nullius standard run demo fake --name s"})

    def test_no_run_again_while_its_run_goes_or_once_every_member_has_its_job(self):
        self.ex.state = "running"
        self.assertNotIn("<template class=\"launch-again\">", self.page())
        with patch.object(execution.Execution, "again") as again:
            self.assertEqual(self.again().status_code, 302)
        again.assert_not_called()
        self.ex.state = "stopped"
        os.makedirs(os.path.join(self.ex.jobs, "s__b.all"))
        with open(os.path.join(self.ex.jobs, "s__b.all", "config.json"), "w") as f:
            f.write("{}")
        self.assertNotIn("<template class=\"launch-again\">", self.page())


class LaunchesPage(unittest.TestCase):
    """The Launches page: every launch Nullius made, one row each, in a
    workspace or not; added to a workspace, or deleted, from its row."""
    setUp, get, sharded = RunDelete.setUp, RunDelete.get, RunDelete.sharded

    def record(self, name, state="done"):
        d = self.tmp / "runs" / name
        rec = {"id": name, "plan": execution.Plan(name=name, script="true", jobs=[{"name": f"{name}-a"}, {"name": f"{name}-nop", "agent": "nop"}]).to_dict(),
               "state": state, "step": "run"}
        self._write_json(str(d / "run.json"), rec)
        self._job_dir(str(d / "jobs"), f"{name}-a")
        ex = execution.EXECUTIONS[name] = execution.Execution(execution.Plan.from_dict(rec["plan"]), root=str(self.tmp / "runs"), record=rec)
        return ex

    def post(self, path, **data):
        r = self.client.post(path, data={"csrf": self.csrf, **data}, headers={"Origin": "http://localhost"}); self.addCleanup(r.close)
        return r

    def rows(self):
        html = self.get("/launches").get_data(as_text=True)
        return {m.group(1): m.group(2) for m in re.finditer(r'<tr data-launch="([^"]+)"(.*?)</tr>', html, re.S)}

    def cells(self, row):
        """A launch row's cells by column, as text."""
        return {c: " ".join(re.sub(r"<[^>]+>", " ", v).split()) for c, v in re.findall(r'<td data-col="(\w+)"[^>]*>(.*?)</td>', row, re.S)}

    def test_every_launch_is_a_row_in_a_workspace_or_not(self):
        key = self.sharded()
        orphan = self.record("r3")
        rows = self.rows()
        self.assertEqual(set(rows), {f"run:{self.ex.id}", key, f"run:{orphan.id}"})
        text = {k: " ".join(re.sub(r"<[^>]+>", " ", v).split()) for k, v in rows.items()}
        orphaned, sharded, whole = (self.cells(rows[k]) for k in (f"run:{orphan.id}", key, f"run:{self.ex.id}"))
        self.assertEqual([orphaned[c] for c in ("runs", "checks", "shards", "ws")], ["1", "1", "1", "none"])
        self.assertEqual(orphaned["launch"], "r3-*")                                         # the title alone, no second line
        self.assertIn("nop", re.search(r'data-search="([^"]*)"', rows[f"run:{orphan.id}"]).group(1).split())   # an agent whose job is not written yet
        self.assertEqual([sharded[c] for c in ("runs", "shards", "machines")], ["2", "2", "ubuntu@10.0.0.4, ubuntu@10.0.0.5"])   # a run per shard, as on the Runs page
        self.assertIn("calm otter", text[key])
        self.assertEqual([whole[c] for c in ("runs", "checks", "shards")], ["2", "0", "1"])
        self.assertTrue({"witty pelican", "sharp lemur"} <= set(re.findall(r'<button class="linkish" type="submit">([^<]+)</button>', rows[f"run:{self.ex.id}"])))
        self.assertEqual(rows[key].count("launch-delete-btn"), 1)

    def test_benchmark_and_dataset_link_to_the_catalogue(self):
        listed, foreign, bare, std = self.record("r5"), self.record("r6"), self.record("r7"), self.record("r8")
        std.plan.recipe = {"benchmark": "longmemeval", "datasets": ["longmemeval_s"]}
        listed.plan.recipe = {"benchmark": "gsm8k", "datasets": ["test", "gone"]}
        foreign.plan.recipe = {"benchmark": "removed-bench", "dataset": "x"}
        rows = self.rows()
        cells = lambda key: dict(re.findall(r'<td data-col="(bench|dataset)">(.*?)</td>', rows[key], re.S))
        self.assertEqual(cells(f"run:{listed.id}"), {"bench": '<a href="/benchmarks/gsm8k">GSM8K</a>',
                                                      "dataset": '<a href="/benchmarks/gsm8k#test">GSM8K test</a><br>gone'})
        self.assertEqual(cells(f"run:{std.id}"), {"bench": '<a href="/benchmarks/longmemeval">LongMemEval</a>',      # the standard's own dataset id
                                                   "dataset": '<a href="/benchmarks/longmemeval#standard">LongMemEval-S · cleaned</a>'})
        self.assertEqual(cells(f"run:{foreign.id}"), {"bench": "removed-bench", "dataset": "x"})     # not in the catalogue: as written
        self.assertEqual(cells(f"run:{bare.id}"), {"bench": "", "dataset": "τ³-bench"})     # no recipe: the dataset its job recorded, by its catalogue name
        html = self.get("/launches").get_data(as_text=True)
        self.assertRegex(html, r'<th data-col="launch" data-type="text" class="sticky-col sticky-edge">Launch</th>\s*<th data-col="bench" data-type="text">Benchmark</th>\s*<th data-col="dataset" data-type="text">Dataset</th>')
        self.assertEqual(re.findall(r'<input type="checkbox" data-col="(\w+)"( disabled)?( data-off)?>', html),
                         [("state", " disabled", "")] + [(c, "", " data-off" if c in ("checks", "machines", "size") else "")
                                                         for c in ("bench", "dataset", "started", "runs", "checks", "shards", "machines", "size", "ws")])   # the launch, its state and its actions always show

    def test_shards_that_wrote_no_job_yet_are_one_launch(self):
        from tests.test_standard_shard import write_shard
        for i in (1, 2, 3):
            d = self.tmp / "runs" / f"p{i}"
            plan = execution.Plan(name=f"p{i}", script="true", jobs=[{"name": f"P-shard-{i}of3", "launch": "P"}])
            self._write_json(str(d / "run.json"), {"plan": plan.to_dict(), "state": "running", "step": "run"})
            if i == 1:
                write_shard(str(d / "jobs"), "P-shard-1of3", ["u-1"], 1, 3, total=3, launch="P")
        with patch.object(execution.Execution, "resume", lambda ex: ex):
            execution.restore()
        rows = self.rows()
        (mine,) = [v for k, v in rows.items() if k != f"run:{self.ex.id}"]
        self.assertEqual([self.cells(mine)[c] for c in ("launch", "shards")], ["P", "3"])

    def test_a_sharded_launch_still_going_is_one_row_in_every_state(self):
        for i, (state, host) in enumerate((("preparing", None), ("running", "ubuntu@10.0.0.6"), ("stopping", "gpu-box")), 1):
            d = self.tmp / "runs" / f"q{i}"
            plan = execution.Plan(name=f"q{i}", script="true", host=hosts.parse(host) if host else None, jobs=[{"name": f"Q-shard-{i}of3", "launch": "Q"}])
            self._write_json(str(d / "run.json"), {"plan": plan.to_dict(), "state": state, "step": "run"})   # no shard wrote its job yet
        with patch.object(execution.Execution, "resume", lambda ex: ex):
            execution.restore()
        rows = self.rows()
        (mine,) = [v for k, v in rows.items() if k != f"run:{self.ex.id}"]
        self.assertEqual([self.cells(mine)[c] for c in ("state", "launch", "shards", "machines")],
                         ["running", "Q", "3", "this machine, ubuntu@10.0.0.6, gpu-box"])           # the most telling shard
        self.assertIn('title="Delete launch: not while it runs"', mine)

    def test_a_title_opens_its_workspace_at_the_launch(self):
        web.shared.close_workspace()
        r = self.post(f"/workspaces/open/{self.ws.name}", launch=f"run:{self.ex.id}")
        self.assertEqual(r.headers["Location"], f"/launch/run:{self.ex.id}/open")
        self.assertEqual(self.get(r.headers["Location"]).headers["Location"], f"/runs?view=launch#run-{self.ex.id}")

    def test_a_title_opens_its_workspace_at_the_key_its_runs_page_gives(self):
        key = self.sharded()                                                                # s1's key: the first record of the launch
        s2 = next(e for e in execution.EXECUTIONS.values() if e.plan.name == "s2")
        only = workspace.create(self.home, [s2.jobs], label="half moon")                    # holds shard 2 alone: its block is s2's
        web.shared.close_workspace()
        r = self.post(f"/workspaces/open/{only.name}", launch=key)
        self.assertEqual(self.get(r.headers["Location"]).headers["Location"], f"/runs?view=launch#run-{s2.id}")
        self.assertIn(f'id="run-{s2.id}"', self.get("/runs?view=launch").get_data(as_text=True))
        self.assertIn(f'<a href="/launch/{key}/open">', self.rows()[key])                  # the open workspace: a link, the same way

    def test_add_to_workspace(self):
        orphan = self.record("r3")
        other = workspace.load(self.home, next(w.name for w in workspace.list_all(self.home) if w.label == "sharp lemur"))
        self.assertEqual(self.client.post(f"/launch/run:{orphan.id}/add", data={"workspace": other.name}, headers={"Origin": "http://localhost"}).status_code, 403)
        self.assertEqual(self.post(f"/launch/run:{orphan.id}/add", workspace="nowhere").status_code, 404)
        r = self.post(f"/launch/run:{orphan.id}/add", workspace=other.name)
        self.assertEqual((r.status_code, r.headers["Location"]), (302, "/launches"))
        self.assertIn(f'Added launch <span class="mono">r3-*</span> to <b>sharp lemur</b>.', self.get("/launches").get_data(as_text=True))
        self.assertIn(orphan.jobs, workspace.load(self.home, other.name).roots)
        self.assertIn("sharp lemur", self.rows()[f"run:{orphan.id}"])

    def test_add_to_a_new_workspace(self):
        orphan = self.record("r3")
        before = {w.name for w in workspace.list_all(self.home)}
        self.assertEqual(self.client.post(f"/launch/run:{orphan.id}/add", data={"workspace": "", "label": "fresh trial"}, headers={"Origin": "http://localhost"}).status_code, 403)
        self.assertEqual(self.post(f"/launch/run:{orphan.id}/add", csrf="", workspace="", label="fresh trial").status_code, 403)
        self.assertEqual({w.name for w in workspace.list_all(self.home)}, before)            # refused: nothing made
        r = self.post(f"/launch/run:{orphan.id}/add", workspace="", label="fresh trial")
        self.assertEqual((r.status_code, r.headers["Location"]), (302, "/launches"))
        (new,) = [w for w in workspace.list_all(self.home) if w.name not in before]
        self.assertEqual((new.label, new.roots, web.shared.STATE["workspace"].name), ("fresh trial", [orphan.jobs], new.name))   # opened
        self.assertIn('Added launch <span class="mono">r3-*</span> to <b>fresh trial</b>.', self.get("/launches").get_data(as_text=True))

    def test_a_blank_name_is_a_new_random_workspace_though_one_holds_the_launch(self):
        before = {w.name for w in workspace.list_all(self.home)}
        row = self.rows()[f"run:{self.ex.id}"]                                              # every workspace holds it
        self.assertIn(f'class="icon-btn launch-add-btn" aria-haspopup="dialog" aria-label="Add launch r1-* to a workspace" title="Add to workspace" data-add="/launch/run:{self.ex.id}/add" data-title="r1-*"><svg class="ic"><use href="#i-ws-add"/>', row)
        self.post(f"/launch/run:{self.ex.id}/add", workspace="", label=" ")
        (new,) = [w for w in workspace.list_all(self.home) if w.name not in before]
        self.assertEqual((new.label, new.roots), (new.name, [self.ex.jobs]))
        self.assertRegex(new.name, r"^[a-z]+-[a-z]+$")

    def test_add_with_no_workspace_at_all(self):
        web.shared.close_workspace()
        for w in workspace.list_all(self.home):
            workspace.delete(self.home, w.name)
        self.assertIn('<select name="workspace"><option value="">New workspace…</option></select>', self.get("/launches").get_data(as_text=True))
        self.post(f"/launch/run:{self.ex.id}/add", workspace="")
        (new,) = workspace.list_all(self.home)
        self.assertEqual((new.roots, web.shared.STATE["workspace"].name), ([self.ex.jobs], new.name))

    def test_delete_from_the_page_with_no_workspace_open(self):
        orphan = self.record("r3")
        web.shared.close_workspace()
        row = self.rows()[f"run:{orphan.id}"]
        self.assertNotIn('<template class="launch-ask"', row)                              # what goes is worked out when Delete opens, not with the page
        self.assertIn(f'class="icon-btn danger launch-delete-btn" aria-haspopup="dialog" aria-label="Delete launch r3-*" title="Delete launch" data-ask="/launch/run:{orphan.id}/ask"><svg class="ic"><use href="#i-trash"/>', row)
        ask = self.get(f"/launch/run:{orphan.id}/ask").get_data(as_text=True)
        self.assertIn(f'action="/launch/run:{orphan.id}/delete"', ask)
        self.assertIn('<input type="hidden" name="back" value="launches">', ask)
        self.assertIn("<li>r3-a</li><li>nop</li>", ask)
        self.assertRegex(" ".join(re.sub(r"<[^>]+>", " ", ask).split()), r"^Delete launch r3-\* r3-a nop 1 folder · \d+(\.\d)? (Bytes|kB) Keep it Delete launch$")
        orphan.plan.jobs[0]["agent"] = "kilo-code@1.2"                                         # an agent by its catalogue name
        self.assertIn("<li>Kilo Code 1.2</li><li>nop</li>", self.get(f"/launch/run:{orphan.id}/ask").get_data(as_text=True))
        r = self.post(f"/launch/run:{orphan.id}/delete", back="launches")
        self.assertEqual((r.status_code, r.headers["Location"]), (302, "/launches"))
        self.assertFalse((self.tmp / "runs" / "r3").exists())
        self.assertNotIn(f"run:{orphan.id}", self.rows())

    def test_two_runs_of_one_job_name_are_a_row_each_whose_delete_takes_its_own_folder(self):
        """Two ended runs write a job ``job-x``, each into its own folder: listed first or not, newer or not, the
        folders in a workspace each or both in one, a row each, whose Ask names its own size and workspace and
        whose Delete removes its own run alone."""
        from itertools import product
        for n, (first, newer, split) in enumerate(product("ab", "ab", (True, False))):
            with self.subTest(first=first, newer=newer, split=split):
                made = {}
                for x, trials in sorted((("a", 1), ("b", 6)), key=lambda p: p[0] != first):
                    rec = {"id": f"{x}{n}", "plan": execution.Plan(name=f"{x}{n}", script="true", jobs=[{"name": "job-x"}]).to_dict(),
                           "state": "done", "step": "run", "started": 2.0 if x == newer else 1.0}
                    self._write_json(str(self.tmp / "runs" / rec["id"] / "run.json"), rec)
                    self._job_dir(str(self.tmp / "runs" / rec["id"] / "jobs"), "job-x", trials)
                    made[x] = execution.EXECUTIONS[rec["id"]] = execution.Execution(execution.Plan.from_dict(rec["plan"]),
                                                                                   root=str(self.tmp / "runs"), record=rec)
                held = ({x: workspace.create(self.home, [e.jobs], label=f"{x}{n}") for x, e in made.items()} if split else
                        dict.fromkeys(made, workspace.create(self.home, [e.jobs for e in made.values()], label=f"both{n}")))
                rows = self.rows()
                for x, e in made.items():
                    size = parse.size(execution.size_of(e.dir))
                    self.assertEqual([self.cells(rows[f"run:{e.id}"])[c] for c in ("size", "ws")], [size, held[x].label])
                    self.assertIn(f"1 folder · {size} · workspace {held[x].label}</p>", self.get(f"/launch/run:{e.id}/ask").get_data(as_text=True))
                if not split:                    # both folders open in one workspace: each row's Open its own place on Runs
                    with patch.dict(web.shared.STATE):
                        web.shared.open_workspace(held["a"])
                        to = {x: self.get(f"/launch/run:{e.id}/open").headers["Location"].rsplit("#", 1)[-1] for x, e in made.items()}
                    self.assertEqual(len(set(to.values())), 2, to)
                older, newest = made["b" if newer == "a" else "a"], made[newer]
                for e, left in ((older, newest), (newest, None)):
                    self.assertEqual(self.post(f"/launch/run:{e.id}/delete", back="launches").status_code, 302)
                    self.assertEqual((os.path.exists(e.dir), e.id in execution.EXECUTIONS), (False, False))
                    if left is not None:
                        self.assertEqual((os.path.isdir(left.dir), left.id in execution.EXECUTIONS), (True, True))
                        self.assertIn(f"run:{left.id}", self.rows())

    def test_a_launch_still_going_has_no_delete(self):
        running = self.record("r4")
        running.state = "running"
        row = self.rows()[f"run:{running.id}"]
        self.assertIn(">running<", row)
        self.assertNotIn("launch-delete-btn", row)
        self.assertIn(f'<button type="button" class="icon-btn danger" aria-disabled="true" aria-label="Delete launch r4-*" aria-describedby="why-run:{running.id}" title="Delete launch: not while it runs">', row)   # greyed, in its place, focusable
        self.assertIn(f'<span class="sr" id="why-run:{running.id}">not while it runs</span>', row)
        self.assertEqual(self.get(f"/launch/run:{running.id}/ask").status_code, 409)
        self.assertEqual(self.post(f"/launch/run:{running.id}/delete", back="launches").status_code, 302)
        self.assertTrue((self.tmp / "runs" / "r4").is_dir())

    def test_a_delete_it_cannot_do_says_why(self):
        unread = self.record("r5")
        (self.tmp / "runs" / "r5" / "run.json").write_text("{not json")                    # its record went bad on disk
        row = self.rows()[f"run:{unread.id}"]
        self.assertIn('title="Delete launch: its run record cannot be read"', row)
        self.assertIn(f'<span class="sr" id="why-run:{unread.id}">its run record cannot be read</span>', row)
        self.assertEqual(self.get(f"/launch/run:{unread.id}/ask").get_data(as_text=True), "Delete launch: its run record cannot be read")
        self.assertEqual(web.runs._undeletable([]), "no run record")                        # a launch with a job no run of Nullius names
        self.assertEqual(web.runs._undeletable([self.ex]), "")

    def test_runs_and_checks_are_counted_alike_on_both_pages(self):
        from nullius.standard.runner import merge
        from tests.test_standard_shard import write_shard
        key = self.sharded()
        s1 = next(e for e in execution.EXECUTIONS.values() if e.plan.name == "s1")
        merge.merge([str(self.tmp / "runs" / f"s{i}" / "jobs" / f"L1-shard-{i}of3") for i in (1, 2)], os.path.join(s1.jobs, "L1-merged"), force=True)
        refused = self.record("r8", "failed")                                               # its two jobs refused before they started
        shutil.rmtree(refused.jobs); os.makedirs(refused.jobs)
        web.shared.open_workspace(workspace.create(self.home, [str(self.tmp / "runs" / f"s{i}" / "jobs") for i in (1, 2)] + [refused.jobs], label="both"))
        page = self.get("/runs?view=launch").get_data(as_text=True)
        said = lambda k: re.search(rf'data-launch="{k}".*?<span class="launch-when">(?:<time [^>]*>[^<]*</time>|[^<])*?(\d+) runs?(?: · (\d+) checks?)?</span>', page, re.S).groups()
        rows = self.rows()
        # the Runs page keys the merged launch by the merge, its shards' records standing for nothing more there
        for k, here in ((key, "inferred:L1-merged"), (f"run:{refused.id}", f"run:{refused.id}")):
            self.assertEqual(said(here), (self.cells(rows[k])["runs"], self.cells(rows[k])["checks"] if self.cells(rows[k])["checks"] != "0" else None), k)
        self.assertEqual([self.cells(rows[key])[c] for c in ("runs", "checks")], ["1", "0"])      # the merge stands for its two shards
        self.assertEqual([self.cells(rows[f"run:{refused.id}"])[c] for c in ("runs", "checks", "state")], ["1", "1", "refused"])

    def test_launches_kept_between_loads_follow_the_disk(self):
        from tests.test_feasibility import write_job
        rec = self.record("r3", "running")
        said = lambda: [self.cells(self.rows()[f"run:{rec.id}"])[c] for c in ("runs", "checks", "state")]
        self.assertEqual(said(), ["1", "1", "running"])
        rec.state = "done"                                                                    # a run ending
        self.assertEqual(said(), ["1", "1", "finished"])
        self.assertIn("last", web.runs._EVERY)                                                # kept: every job has ended
        write_job(rec.jobs, "r3-nop", "my-agent", {"a": 1})                                   # a job added: no check after all
        self.assertEqual(said(), ["2", "0", "finished"])
        shutil.rmtree(os.path.join(rec.jobs, "r3-nop"))                                       # and removed: named, not written
        self.assertEqual(said(), ["1", "1", "finished"])
        cfg = os.path.join(rec.jobs, "r3-a", "config.json")                                   # a job rewritten in place
        self._write_json(cfg, {**json.loads(Path(cfg).read_text()), "agents": [{"name": "oracle"}]})
        self.assertEqual(said(), ["0", "2", "finished"])


if __name__ == "__main__":
    unittest.main()


class WorkspacesPage(unittest.TestCase):
    """The Workspaces page manages workspaces: one name, renamed in place; its
    roots in a dialog, each unlinked from it or its folder deleted, only a run
    Nullius made and has ended; no Open."""
    setUp, get = RunDelete.setUp, RunDelete.get
    post = LaunchesPage.post

    def row(self, ws, html=None):
        html = html or self.get("/workspaces").get_data(as_text=True)
        return html.split(f'data-ws="{ws.name}"', 1)[1].split("</tr>", 1)[0]

    def roots(self, ws, name=None):
        """The Roots dialog of *ws*, as it is fetched when it opens."""
        r = self.get(f"/workspaces/{name or ws.name}/roots")
        self.assertEqual(r.status_code, 200)
        return r.get_data(as_text=True)

    def greyed(self, root, why):
        """A greyed trash, its reason its description and its tooltip."""
        return (rf'<button type="button" class="icon-btn danger" aria-disabled="true" aria-label="Delete folder {re.escape(str(root))}" aria-describedby="(why-[^"]+)" '
                rf'title="Delete folder: {re.escape(why)}">.*?</button><span class="sr" id="\1">{re.escape(why)}</span>')

    def other(self):
        return next(w for w in workspace.list_all(self.home) if w.label == "sharp lemur")

    def test_two_labels_alike_show_their_names(self):
        twin = workspace.create(self.home, [], label="witty pelican")
        html = self.get("/workspaces").get_data(as_text=True)
        for ws in (self.ws, twin):
            self.assertIn(f'<small class="mono faint">{ws.name}</small>', self.row(ws, html))
            self.assertIn(f'<h2 id="ws-dialog-h" title="{ws.name}">Roots of witty pelican</h2>', self.roots(ws))

    def test_rename_by_pencil(self):
        row = self.row(self.ws)
        self.assertIn('aria-label="Rename workspace witty pelican" title="Rename"><svg class="ic"><use href="#i-pencil"/>', row)
        self.assertIn('<button class="btn sm ghost ws-cancel" type="button">Cancel</button>', row)    # Cancel sends nothing
        self.assertEqual(self.post("/workspaces/rename", name=self.ws.name, label="  ").status_code, 302)   # empty: kept as it was
        self.assertEqual(workspace.load(self.home, self.ws.name).label, "witty pelican")
        self.post("/workspaces/rename", name=self.other().name, label="Witty Pelican")              # a name taken: suffixed on disk
        renamed = next(w for w in workspace.list_all(self.home) if w.label == "Witty Pelican")
        self.assertEqual(renamed.name, "witty-pelican-2")

    def test_the_roots_dialog(self):
        outside = self.tmp / "elsewhere"; self._job_dir(str(outside), "x-a")
        web.shared.adopt_roots([str(outside)])
        html = self.get("/workspaces").get_data(as_text=True)
        self.assertIn('data-ask="/workspaces/witty-pelican/roots" aria-haspopup="dialog" aria-label="Roots of witty pelican: 2" title="Roots"><svg class="ic" aria-hidden="true"><use href="#i-folder"/></svg>2</button>', self.row(self.ws, html))
        self.assertNotIn("ws-root-list", html)                                                              # each workspace's roots fetched when its dialog opens
        self.assertEqual(self.get("/workspaces/nowhere/roots").status_code, 404)
        dialog = self.roots(self.ws)
        self.assertEqual(dialog.count(f'<input type="hidden" name="csrf" value="{self.csrf}">'), 2)         # each Unlink sends the form token
        self.assertIn('<h2 id="ws-dialog-h">Unlink a root of witty pelican</h2>', dialog)                # the confirms name it too
        self.assertEqual(dialog.count('data-ask="ask-unlink"'), 2)
        root = self.run_dir / "jobs"
        self.assertNotIn('class="ask-delete"', dialog)                                                     # what Delete takes is asked when it opens
        self.assertIn(f'data-ask="/workspaces/witty-pelican/roots/ask?root={root}" aria-haspopup="dialog" aria-label="Delete folder {root}" title="Delete folder">', dialog)
        self.assertRegex(dialog, self.greyed(outside, "Outside Nullius&#39;s storage"))
        ask = self.get(f"/workspaces/witty-pelican/roots/ask?root={root}").get_data(as_text=True)
        self.assertIn('<h2 id="ws-dialog-h">Delete a root of witty pelican from disk</h2>', ask)
        self.assertIn(f'<p class="mono">{self.run_dir}</p>', ask)
        self.assertIn("2 runs", ask); self.assertIn("1 judgement", ask)
        self.assertIn("Also removed from sharp lemur.", ask)                                              # the other workspace that loses it
        self.assertEqual(self.get("/workspaces").get_data(as_text=True).count('<dialog class="std-how launch-delete" id="ws-dialog"'), 1)


    def test_unlink_takes_the_root_out_of_that_workspace_only(self):
        root = str(self.run_dir / "jobs")
        self.assertEqual(self.client.post(f"/workspaces/{self.ws.name}/roots/unlink", data={"root": root}).status_code, 403)   # no token
        self.assertEqual(self.post(f"/workspaces/{self.ws.name}/roots/unlink", root="/nowhere").status_code, 404)
        self.assertEqual(self.post(f"/workspaces/{self.ws.name}/roots/unlink", root=root).status_code, 302)
        self.assertEqual(workspace.load(self.home, self.ws.name).roots, [])
        self.assertEqual(web.shared.STATE["workspace"].roots, []); self.assertEqual(web.shared.STATE["job_roots"], [])   # read again
        self.assertEqual(workspace.job_index(workspace.load(self.home, self.ws.name)), {})
        self.assertIn(root, self.other().roots)
        self.assertTrue((self.run_dir / "jobs").is_dir())                                           # its files stay

    def test_a_kept_conversion_is_listed_and_unlinked(self):
        """A conversion kept from before, read through ``job_roots`` alone, is one of the
        dialog's roots: unlinked, it leaves the workspace and its files stay."""
        kept = self._job_dir(self.ws.imports_dir, "kept")
        held = workspace.load(self.home, self.ws.name); held.job_roots = [kept]; workspace.save(held)
        self.assertIn('aria-label="Roots of witty pelican: 2"', self.row(self.ws))
        dialog = self.roots(self.ws)
        self.assertIn(f'aria-label="Unlink {kept}"', dialog)
        self.assertRegex(dialog, self.greyed(kept, "A kept conversion: unlink it instead"))
        ask = self.get(f"/workspaces/{self.ws.name}/roots/ask?root={kept}")
        self.assertEqual((ask.status_code, ask.get_data(as_text=True)), (409, "Delete folder: A kept conversion: unlink it instead"))
        r = self.client.post(f"/workspaces/{self.ws.name}/roots/delete", data={"csrf": self.csrf, "root": kept},
                             headers={"Origin": "http://localhost"}); self.addCleanup(r.close)
        self.assertEqual((r.status_code, workspace.load(self.home, self.ws.name).job_roots), (302, [kept]))
        self.assertEqual(self.post(f"/workspaces/{self.ws.name}/roots/unlink", root=kept).status_code, 302)
        self.assertEqual(workspace.load(self.home, self.ws.name).job_roots, [])
        self.assertEqual(web.shared.STATE["job_roots"], [str(self.run_dir / "jobs")])
        self.assertTrue(os.path.isdir(kept))                                                         # its files stay

    def test_delete_refuses_a_folder_outside_storage(self):
        outside = self.tmp / "elsewhere"; self._job_dir(str(outside), "x-a")
        link = self.tmp / "runs" / "link"; link.symlink_to(outside, target_is_directory=True)       # a link out of the runs root
        web.shared.adopt_roots([str(outside), str(link)])
        for root in (outside, link):
            with self.subTest(root=root):
                r = self.client.post(f"/workspaces/{self.ws.name}/roots/delete", data={"csrf": self.csrf, "root": str(root)},
                                     headers={"Origin": "http://localhost"}, follow_redirects=True); self.addCleanup(r.close)
                self.assertIn("outside nullius&#39;s storage", r.get_data(as_text=True))
        self.assertTrue((outside / "x-a").is_dir())
        self.assertIn(str(outside), workspace.load(self.home, self.ws.name).roots)

    def test_delete_refuses_while_its_run_is_going(self):
        root = str(self.run_dir / "jobs")
        for state in execution.ALIVE:
            with self.subTest(state=state):
                self.ex.state = state
                self.assertRegex(self.roots(self.ws), self.greyed(root, "Not while its launch is going"))
                self.assertEqual(self.get(f"/workspaces/{self.ws.name}/roots/ask?root={root}").status_code, 409)
                self.post(f"/workspaces/{self.ws.name}/roots/delete", root=root)
                self.assertTrue(self.run_dir.is_dir())

    def test_delete_inside_storage(self):
        root = str(self.run_dir / "jobs")
        self.assertEqual(self.client.post(f"/workspaces/{self.ws.name}/roots/delete", data={"root": root}, headers={"Origin": "http://localhost"}).status_code, 403)
        r = self.post(f"/workspaces/{self.ws.name}/roots/delete", root=root)
        self.assertEqual(r.headers["Location"], "/workspaces")
        self.assertFalse(self.run_dir.exists())
        self.assertNotIn(self.ex.id, execution.EXECUTIONS)
        for ws in (workspace.load(self.home, self.ws.name), self.other()):
            self.assertEqual(ws.roots, [])                                                          # gone from both
        self.assertEqual(web.shared.STATE["job_roots"], [])
        self.assertIn(f"Deleted <span class=\"mono\">{self.run_dir}</span>.", self.get("/workspaces").get_data(as_text=True))

    def cell(self, ws, i):
        """A row's i-th cell, as text."""
        cells = re.findall(r"<td[^>]*>(.*?)</td>", re.sub(r"<template.*?</template>", "", self.row(ws), flags=re.S), re.S)
        return " ".join(re.sub(r"<[^>]+>", " ", cells[i]).split())

    def test_runs_and_checks_count_as_the_runs_and_launches_pages_count_them(self):
        from tests.test_feasibility import write_job
        d = self.tmp / "runs" / "r5"                                                # a launch of two agents, r5-b with no job, and two checks
        plan = execution.Plan(name="r5", script="true", jobs=[{"name": "r5-a", "agent": "my-agent"}, {"name": "r5-b", "agent": "my-agent"},
                                                              {"name": "r5-nop", "agent": "nop"}, {"name": "r5-oracle", "agent": "oracle"}])
        self._write_json(str(d / "run.json"), {"plan": plan.to_dict(), "state": "done", "step": "run"})
        for job, agent, reward in (("r5-a", "my-agent", 1), ("r5-nop", "nop", 0), ("r5-oracle", "oracle", 1)):
            write_job(str(d / "jobs"), job, agent, {"a": reward})
        execution.restore()
        web.shared.adopt_roots([str(d / "jobs")])
        listed = self.cell(self.ws, 2), self.cell(self.ws, 3)
        page = self.get("/runs").get_data(as_text=True)
        header = re.search(r'data-runs="(\d+)"', page).group(1), re.search(r"(\d+) checks\s*</span>", page).group(1)
        rows = [LaunchesPage.cells(self, r) for r in re.findall(r'<tr data-launch="[^"]+"(.*?)</tr>', self.get("/launches").get_data(as_text=True), re.S)
                if self.ws.name in re.search(r'data-f-ws="([^"]*)"', r).group(1).split("\n")]
        launched = str(sum(int(r["runs"]) for r in rows)), str(sum(int(r["checks"]) for r in rows))
        self.assertEqual((listed, header, launched), (("4", "2"),) * 3)
        with redirect_stdout(io.StringIO()) as out:                                                # the shell, the records read from disk
            self.assertEqual(workspace_cli.main(["list", "--home", self.home, "--json"]), 0)
        self.assertEqual([(r["runs"], r["checks"]) for r in json.loads(out.getvalue()) if r["name"] == self.ws.name], [(4, 2)])
        with patch.dict(web.shared.STATE, {"workspace": None}):                                    # and the start page
            self.assertIn("4 runs · 2 checks · ", re.sub(r"<[^>]+>", "", self.get("/runs").get_data(as_text=True)))
        table = page.split('<table class="grid sortable" id="runs">', 1)[1]                        # All runs: compare boxes of the toolkit's check column
        self.assertIn('<th data-col="pick" scope="col" class="pick-col sticky-col"><input type="checkbox" data-check-all aria-label="Select all runs for comparison"', table)
        self.assertIn('<td class="pick-col"><input type="checkbox" data-check value="r5-a" aria-label="Compare r5-a"></td>', table)
        ask = self.get(f"/workspaces/{self.ws.name}/roots/ask?root={d / 'jobs'}").get_data(as_text=True)
        self.assertIn("<p>2 runs · 2 checks · ", ask)                                               # the folder's Delete counts its run alike

    def test_counts_kept_between_loads_follow_the_disk(self):
        from tests.test_feasibility import write_job
        other, jobs = self.other(), str(self.run_dir / "jobs")
        counts = lambda: (self.cell(other, 2), self.cell(other, 3), self.cell(other, 5))
        self.assertEqual(counts(), ("2", "0", "1"))
        self.assertIn(other.name, web.workspaces._COUNTS)                                   # kept: its jobs have ended
        self.assertEqual(counts(), ("2", "0", "1"))
        write_job(jobs, "r1-c", "nop", {"a": 0})                                              # a job added
        self.assertEqual(counts(), ("2", "1", "1"))
        shutil.rmtree(os.path.join(jobs, "r1-c"))                                             # and removed
        self.assertEqual(counts(), ("2", "0", "1"))
        cfg = os.path.join(jobs, "r1-b", "config.json")                                       # a job rewritten in place
        self._write_json(cfg, {**json.loads(Path(cfg).read_text()), "agents": [{"name": "oracle"}]})
        self.assertEqual(counts(), ("1", "1", "1"))
        rec = LaunchesPage.record(self, "r9")                                                 # a launch added to it: its roots change
        other.roots.append(rec.jobs); workspace.save(other)
        self.assertEqual(counts(), ("2", "2", "2"))
        del execution.EXECUTIONS["r9"]                                                        # the run records change
        self.assertEqual(counts(), ("2", "1", "1"))

    def test_counts_after_a_restart_come_from_the_disk(self):
        from tests.test_feasibility import write_job
        jobs, stored = str(self.run_dir / "jobs"), os.path.join(self.other().jobs_dir, "counts.json")
        counts = lambda: (self.cell(self.other(), 2), self.cell(self.other(), 3))

        def restart():                                       # what a new process has: no counts, no decoded job of it
            web.workspaces._COUNTS.clear()
            with workspace._DECODED_LOCK:
                for p in [p for p in workspace._DECODED if os.path.dirname(p) == self.other().jobs_dir]:
                    del workspace._DECODED[p]

        def counted_again():                                 # (the counts, whether its jobs were read for them)
            restart()
            with patch.object(web.runs, "_grouped", wraps=web.runs._grouped) as grouped:
                got = counts()
            return got, any(c.args and c.args[0] is not None and c.args[0].name == self.other().name for c in grouped.call_args_list)

        self.assertEqual(counts(), ("2", "0"))
        self.assertEqual(json.loads(Path(stored).read_text())["counts"], {"runs": 2, "checks": 0})
        self.assertFalse(os.path.exists(os.path.join(self.ws.jobs_dir, "counts.json")))          # the open one: never stored
        restart()
        with patch.object(workspace, "job_from_dict", side_effect=AssertionError("decoded")), \
                patch.object(parse, "parse_job", side_effect=AssertionError("parsed")):
            self.assertEqual(counts(), ("2", "0"))                                                # no trial read
        self.assertEqual(counted_again(), (("2", "0"), False))
        write_job(jobs, "r1-c", "nop", {"a": 0})                                                  # a moved head
        self.assertEqual(counted_again(), (("2", "1"), True))
        rec = LaunchesPage.record(self, "r9")                                                     # a changed root
        other = self.other(); other.roots.append(rec.jobs); workspace.save(other)
        self.assertEqual(counted_again(), (("3", "2"), True))
        del execution.EXECUTIONS["r9"]                                                            # a changed run record
        self.assertEqual(counted_again(), (("3", "1"), True))
        with patch.object(workspace, "COUNTS_VERSION", workspace.COUNTS_VERSION + 1):             # another shape on disk
            self.assertEqual(counted_again(), (("3", "1"), True))
        with patch.object(web.workspaces.catalog, "signature", return_value=(("elsewhere", None),)):   # a changed catalogue
            self.assertEqual(counted_again(), (("3", "1"), True))
        self.assertEqual(counted_again(), (("3", "1"), True))                                     # and back
        self.assertEqual(counted_again(), (("3", "1"), False))
        self._write_json(os.path.join(jobs, "r1-c", "result.json"), {"stats": {"n_running_trials": 1}})   # a job still running
        self.assertEqual(counted_again(), (("3", "1"), True))
        self.assertFalse(os.path.exists(stored))
        self.assertNotIn(self.other().name, web.workspaces._COUNTS)
        self.assertEqual(counted_again()[1], True)                                                # counted each time

    def test_a_count_whose_workspace_moves_meanwhile_makes_no_old_folder(self):
        for how, change in (("rename", lambda ws: workspace.rename(self.home, ws, "moved")), ("delete", lambda ws: workspace.delete(self.home, ws.name))):
            with self.subTest(how):
                other = workspace.create(self.home, [str(self.run_dir / "jobs")], label=how, opened=False)
                write, done = workspace._write_cache, []

                def moved(ws, *rest):                                       # another request, before the parse is kept
                    if ws.name == other.name and not done:
                        done.append(change(workspace.load(self.home, other.name)))
                    return write(ws, *rest)
                with patch.object(workspace, "_write_cache", side_effect=moved):
                    self.assertEqual(self.get("/workspaces").status_code, 200)
                self.assertTrue(done)
                self.assertFalse(os.path.exists(other.dir), os.listdir(other.dir) if os.path.isdir(other.dir) else "")
                self.assertIsNone(workspace.load(self.home, other.name, strict=True))     # the old name is free for a launch

    def test_counts_from_the_disk_are_todays_for_every_workspace(self):
        from tests.test_feasibility import write_job
        live = str(self.tmp / "live"); write_job(live, "l-a", "my-agent", {"a": 1}); write_job(live, "l-nop", "nop", {"a": 0})
        self._write_json(os.path.join(live, "l-a", "result.json"), {"stats": {"n_running_trials": 1}})
        running = workspace.create(self.home, [live], label="running")
        table = lambda: {ws.name: (self.cell(ws, 2), self.cell(ws, 3)) for ws in (self.ws, self.other(), running)}
        first = table()
        web.workspaces._COUNTS.clear()                                                            # a restart
        self.assertEqual(table(), first)
        web.workspaces._COUNTS.clear()
        with patch.object(workspace, "stored_counts", return_value=None):                       # as today: counted from the jobs
            self.assertEqual(table(), first)
        self.assertEqual(first[running.name], ("1", "1"))

    def test_launches_count_as_the_filtered_launches_page(self):
        bare = workspace.create(self.home, [str(self.tmp / "none")], label="bare")
        rows = re.findall(r'<tr data-launch="[^"]+".*?data-f-ws="([^"]*)"', self.get("/launches").get_data(as_text=True))
        for ws in (self.ws, self.other()):
            with self.subTest(ws=ws.label):
                n = sum(ws.name in r.split("\n") for r in rows)
                self.assertEqual(n, 1)
                self.assertIn(f'<a class="btn ghost sm count-btn" href="/launches?ws={ws.name}" aria-label="Launches of {ws.label}: 1" title="Launches of {ws.label}">'
                              '<svg class="ic" aria-hidden="true"><use href="#i-launches"/></svg>1</a>', self.row(ws))   # the sidebar's icon, as Roots' button
        self.assertIn(f'<button type="button" class="btn ghost sm count-btn" aria-disabled="true" aria-label="Launches of bare: 0" aria-describedby="none-{bare.name}" '
                      f'title="No launches in bare"><svg class="ic"><use href="#i-launches"/></svg>0</button><span class="sr" id="none-{bare.name}">No launches in bare</span>',
                      self.row(bare))                                                             # none: greyed, its reason reachable
        self.assertNotIn("/launches?ws=", self.row(bare))

    def test_ws_presets_the_launches_filter(self):
        boxes = lambda html: dict(re.findall(r'<input type="checkbox" data-value="([^"]*)"( checked)?>', html.split('data-filter-menu="ws"', 1)[1].split("</fieldset>", 1)[0]))
        other = self.other()
        self.assertEqual(boxes(self.get(f"/launches?ws={other.name}").get_data(as_text=True)), {"": "", self.ws.name: "", other.name: " checked"})
        for q in ("?ws=nowhere", "?ws=", ""):                                                      # unknown: every box ticked
            with self.subTest(q=q):
                self.assertEqual(set(boxes(self.get(f"/launches{q}").get_data(as_text=True)).values()), {" checked"})

    def test_a_shard_s_folder_stays_while_another_shard_of_its_launch_runs(self):
        for i, state in ((1, "done"), (2, "running")):
            d = self.tmp / "runs" / f"q{i}"
            plan = execution.Plan(name=f"q{i}", script="true", jobs=[{"name": f"Q-shard-{i}of2", "launch": "Q"}])
            self._write_json(str(d / "run.json"), {"plan": plan.to_dict(), "state": state, "step": "run"})
            self._job_dir(str(d / "jobs"), f"Q-shard-{i}of2")
        with patch.object(execution.Execution, "resume", lambda ex: ex):
            execution.restore()
        root = str(self.tmp / "runs" / "q1" / "jobs")
        web.shared.adopt_roots([root])                                                               # the shard that ended
        self.assertRegex(self.roots(self.ws), self.greyed(root, "Not while its launch is going"))
        r = self.post(f"/workspaces/{self.ws.name}/roots/delete", root=root); self.addCleanup(r.close)
        self.assertTrue((self.tmp / "runs" / "q1" / "run.json").is_file())
        self.assertIn(root, workspace.load(self.home, self.ws.name).roots)

    def test_each_folder_that_stays_says_why(self):
        bad = self.tmp / "runs" / "broken"; bad.mkdir(parents=True); (bad / "run.json").write_text("{not json")
        roots = {str(bad): "Cannot read its run record", str(self.run_dir / "jobs" / "r1-a"): "Inside a run, not a run folder",
                 str(self.tmp / "runs"): "Not a run folder", str(self.tmp): "Outside Nullius&#39;s storage"}
        web.shared.adopt_roots(list(roots))
        row = self.roots(self.ws)
        for root, why in roots.items():
            with self.subTest(root=root):
                self.assertRegex(row, self.greyed(root, why))

    def test_a_name_from_a_hand_edited_record_stays_text(self):
        twin = workspace.create(self.home, [], label="witty pelican")                                  # labels alike: the name is shown
        record = Path(twin.dir) / "workspace.json"
        record.write_text(json.dumps({**json.loads(record.read_text()), "name": 'x"><b>y'}))
        html = self.get("/workspaces").get_data(as_text=True)
        self.assertNotIn("<b>y", html)
        dialog = self.roots(twin, os.path.basename(twin.dir))
        self.assertNotIn("<b>y", dialog)
        self.assertIn('title="x&#34;&gt;&lt;b&gt;y">Roots of witty pelican</h2>', dialog)



class ExecutionPolling(unittest.TestCase):
    def test_terminal_runs_stop_polling_even_without_a_job(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("Node is required for execution polling")
        source = (APP / "templates/runs/_execution.html").read_text().split("<script>", 1)[1].split("</script>", 1)[0]
        program = r"""
const vm = require('vm');
const source = JSON.parse(process.argv[1]);
(async () => {
  const results = [];
  for (const state of ['preparing', 'running', 'paused', 'stopping', 'done', 'failed', 'stopped']) {
    for (const fetchFails of [false, true]) {
      const timers = [], requests = [];
      const elements = {};
      const element = id => elements[id] ||= {dataset: {run:'/run/test', live:'yes', waiting:'yes'},
        textContent:'', remove(){}, after(){}, addEventListener(){}};
      vm.runInNewContext(source, {
        document: {getElementById:element, createElement:element},
        location: {pathname:'/job/test', reload(){ throw Error('unexpected navigation'); }},
        setTimeout: (fn, delay) => timers.push(delay),
        nulliusFetch: async (url, options) => {
          requests.push(options.method || 'GET');
          if (fetchFails) throw Error('network');
          return {ok:true, json:async () => ({state, log:[], lines:0, error:state==='failed'?'failed':null})};
        }
      });
      await new Promise(setImmediate);
      results.push({state, fetchFails, requests, timers});
    }
  }
  console.log(JSON.stringify(results));
})();
"""
        result = subprocess.run([node, "-e", program, json.dumps(source)], check=True, capture_output=True, text=True)
        for row in json.loads(result.stdout):
            with self.subTest(**row):
                self.assertEqual(row["requests"], ["GET"])
                self.assertEqual(row["timers"], [5000] if row["fetchFails"] else [] if row["state"] in ("done", "failed", "stopped") else [1000])
