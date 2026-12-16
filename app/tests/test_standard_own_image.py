"""An environment that is each task's own image: its schema, the setup's
image and steps, the tag from what is built, where an agent's start command
finds its runtime, the ``docker exec`` that carries no secret - read without
docker - and a run of the fixture (``fixtures/standard/ownbench``: one task
in its own image, checked there), which needs a usable docker, the base image
and ``ubuntu:24.04`` already here, and is skipped otherwise."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
import threading
import unittest
from unittest import mock

from nullius.runs import classify
from tests import docker_tier
from nullius.standard.backends import container
from nullius.standard.contract import definitions
from nullius.standard.requirements import install
from nullius.standard.runner import run

HERE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures", "standard", "ownbench")


def bench() -> dict:
    d, bad = definitions._read(os.path.join(HERE, "standard.json"), "benchmark", "ownbench")
    assert not bad, bad
    return definitions.resolve(d)


def worker() -> dict:
    with open(os.path.join(HERE, "agent", "agent.json")) as f:
        return dict(json.load(f), _here=os.path.join(HERE, "agent"), _kind="agent")


class Schema(unittest.TestCase):
    def problems(self, envs, family="agent"):
        d = dict(bench(), environments=envs, family=family)
        return definitions.problems(d, "benchmark")

    def test_the_fixture_is_valid_and_its_environment_is_an_own_image(self):
        self.assertEqual(self.problems(bench()["environments"]), [])
        self.assertTrue(definitions.own_image(bench()["environments"]["task"]))
        self.assertFalse(definitions.own_image({"summary": "s", "dockerfile": "x"}))

    def test_an_own_image_has_no_dockerfile_here_and_no_local_run(self):
        own = {"summary": "s", "image": "own"}
        self.assertTrue(any(".dockerfile: not with an own image" in p for p in self.problems({"task": dict(own, dockerfile="D")})))
        self.assertTrue(any(".local_ok: an own image runs only in a container" in p for p in self.problems({"task": dict(own, local_ok=True)})))
        self.assertTrue(any(".image: 'own'" in p for p in self.problems({"task": dict(own, image="theirs")})))
        self.assertTrue(any("a Module benchmark has none" in p for p in self.problems({"task": own}, family="module")))

    def test_its_image_is_the_units_to_name(self):
        with self.assertRaises(ValueError):
            container.image_for(bench(), {"environment": "task"})


class Setup(unittest.TestCase):
    def test_an_image_is_built_from_a_folder_or_pulled_by_digest(self):
        self.assertEqual(container.spec_problems({"build": "tasks/one/environment", "memory_mb": 2048, "cpus": 1}), [])
        self.assertEqual(container.spec_problems({"pull": "docker.io/x/y@sha256:" + "a" * 64}), [])
        self.assertTrue(any("not pinned by digest" in p for p in container.spec_problems({"pull": "x/y:latest"})))
        self.assertTrue(any("one of build" in p for p in container.spec_problems({})))
        self.assertTrue(any("one of build" in p for p in container.spec_problems({"build": "a", "pull": "b"})))
        self.assertTrue(any("memory_mb" in p for p in container.spec_problems({"build": "a", "memory_mb": "lots"})))

    def test_entrypoint_preservation_is_opt_in_and_boolean(self):
        for value in (True, False):
            self.assertEqual(container.spec_problems({"build": "task/environment", "keep_entrypoint": value}), [])
        self.assertTrue(container.spec_problems({"build": "task/environment", "keep_entrypoint": "yes"}))

    def test_a_step_names_its_files_command_and_results(self):
        step = {"copy": {"t": "/tests"}, "run": ["sh", "/tests/x.sh"], "collect": "/logs", "seconds": 5, "network": True}
        self.assertEqual(container.step_problems(step, collect=True), [])
        self.assertTrue(any("collect: not a field" in p for p in container.step_problems(step, collect=False)))
        self.assertTrue(any("run: the command" in p for p in container.step_problems(dict(step, run="sh x"), collect=True)))
        self.assertTrue(any("copy:" in p for p in container.step_problems(dict(step, copy={"t": "tests"}), collect=True)))
        # a file the driver has by its text (an eval script, a patch the dataset carries): written in before run
        self.assertEqual(container.step_problems(dict(step, write={"/eval.sh": "#!/bin/bash\n"}), collect=True), [])
        self.assertTrue(any("write:" in p for p in container.step_problems(dict(step, write={"eval.sh": "x"}), collect=True)))
        self.assertTrue(any("write:" in p for p in container.step_problems(dict(step, write={"/eval.sh": 3}), collect=True)))

    def test_task_variables_are_validated_before_starting_a_container(self):
        self.assertEqual(container.task_env_problems({"PATH": "/opt/test/bin:/usr/bin",
                                                      "CONDA_DEFAULT_ENV": "testbed", "_CE_M": ""}), [])
        for env in (None, [], {"a-b": "x"}, {"lower": "x"}, {"X": 1}, {"X": "a\0b"},
                    {"PATH": ""}, {"PATH": "relative"}, {"PATH": "/bin:"},
                    {"OPENAI_BASE_URL": "x"}, {"ANTHROPIC_API_KEY": "x"}, {"API_TOKEN": "x"},
                    {"AWS_SECRET_ACCESS_KEY": "x"}, {"NULLIUS_RELAY_KEY": "x"}, {"DOCKER_HOST": "x"}):
            with self.subTest(env=env):
                self.assertTrue(container.task_env_problems(env))
        self.assertTrue(container.task_env_problems({"CUSTOM_ADDRESS": "x"}, ["CUSTOM_ADDRESS"]))
        r = run.Run.__new__(run.Run)
        r.other = {}
        with mock.patch.object(container, "unusable") as probe:
            with self.assertRaisesRegex(run._Ended, "env.PATH"):
                r.own_box("unit", {"image": {"pull": "x/y@sha256:" + "a" * 64},
                                   "env": {"PATH": "relative"}}, None, "/home")
        probe.assert_not_called()

    def test_task_environment_reaches_agent_and_runner_variables_win(self):
        self.enterContext(mock.patch.object(container, "DOCKER", "docker"))     # podman takes HOME by value
        r = run.Run.__new__(run.Run)
        r.inst = ""
        b = container.Box("job", "unit", "image", workdir="/testbed", path="/image/bin",
                          env={"PATH": "/task/bin", "CONDA_DEFAULT_ENV": "testbed", "HOME": "/task/home"})
        b.agent_proxy = {"HTTPS_PROXY": "http://egress:3128", "NO_PROXY": "localhost,relay"}
        rl = type("Relay", (), {"unit_secrets": {"LICENCE": "run-licence"}})()
        argv, env = r.place(rl, ["sh", "-c", "python -V"],
                            {"PATH": "/host/bin", "HOME": "/run/home", "OPENAI_BASE_URL": "http://relay/v1"},
                            "/testbed", "/run/home", box=b)
        self.assertIn("PATH=/task/bin:/image/bin", argv)
        self.assertEqual(env["NULLIUS_TASK_PATH"], "/task/bin:/image/bin")
        self.assertEqual(env["IS_SANDBOX"], "1")
        self.assertEqual(env["CONDA_DEFAULT_ENV"], "testbed")
        self.assertEqual(env["HOME"], "/run/home")
        self.assertEqual(env["OPENAI_BASE_URL"], "http://relay/v1")
        self.assertEqual(env["LICENCE"], "run-licence")
        self.assertEqual(env["HTTPS_PROXY"], "http://egress:3128")
        self.assertEqual(env["NO_PROXY"], "localhost,relay")
        self.assertNotIn("testbed", argv)  # values travel in the process environment, not arguments

    def test_a_mount_names_upstream_folders_each_at_its_own_path_inside(self):
        self.assertEqual(container.mount_problems({"tasks/one/data": "/data", "assets/x": "/workspace/x:ro"}), [])
        for bad in ({}, [], {"tasks/one/data": "data"}, {"/etc": "/data"}, {"a": "/"}, {"a": "/d", "b": "/d:ro"}, {"": "/d"},
                    {"a": "/d:rw"}, {"a": "/:ro"}):
            with self.subTest(mount=bad):
                self.assertTrue(any(p.startswith("mount:") for p in container.mount_problems(bad)))

    def test_a_driver_names_the_tasks_files_and_nothing_else(self):
        self.assertTrue(container.within(HERE, "tasks/one/tests").endswith("tasks/one/tests"))
        for bad in ("../ownbench/../../..", "/etc", "tasks/../../envbench", "tasks/none"):
            with self.assertRaises(ValueError):
                container.within(HERE, bad)

    def test_the_tag_is_the_hash_of_the_folder_built(self):
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, True)
        ctx = os.path.join(tmp, "task-a", "environment")
        shutil.copytree(os.path.join(HERE, "tasks", "one", "environment"), ctx)
        b = bench()
        a = container.own_tag(b, "task-a/environment", ctx)
        self.assertRegex(a, r"^nullius/own-ownbench-task-a-environment:[0-9a-f]{12}$")
        self.assertEqual(a, container.own_tag(b, "task-a/environment", ctx))
        with open(os.path.join(ctx, "extra.txt"), "w") as f:
            f.write("x")
        self.assertNotEqual(a, container.own_tag(b, "task-a/environment", ctx))


class Runtime(unittest.TestCase):
    RT = {"node": ("/host/node", "/opt/nullius/node"), "python": ("/host/py", "/opt/nullius/python")}

    def test_entrypoint_gets_the_keep_alive_as_command_and_startup_is_bounded(self):
        box = container.Box("job", "unit", "img", workdir="/", network="net", keep_entrypoint=True)
        with mock.patch.object(container, "_docker") as docker, \
                mock.patch.object(box, "keeper", return_value="7"), \
                mock.patch.object(box, "run", return_value={"exit": 0, "output": "1 7 9"}):
            box.start()
        argv = docker.call_args.args[0]
        self.assertNotIn("--entrypoint", argv)
        self.assertEqual(argv[argv.index("img") + 1:][:2], ["sh", "-c"])
        self.assertEqual(box.initial_pids, "1 7 9")
        with mock.patch.object(box, "run", return_value={"exit": 0, "output": ""}), \
                mock.patch.object(container.time, "sleep"):
            with self.assertRaisesRegex(container.Unavailable, "keep-alive was not found"):
                box.keeper(timeout=0)

    def test_a_fresh_box_has_the_image_limits_and_no_agent_or_writable_mounts(self):
        box = container.Box("job", "unit", "img", workdir="/app", task={"cpus": 2}, keep_entrypoint=True,
                            mounted=[("/agent-home", False)], volumes={"/staged": "/data"}, network="agent-net")
        with mock.patch.object(container.Box, "start", autospec=True, side_effect=lambda b: b):
            fresh = box.fresh()
        self.assertEqual((fresh.image, fresh.workdir, fresh.task), ("img", "/app", {"cpus": 2}))
        self.assertTrue(fresh.keep_entrypoint)
        self.assertNotEqual(fresh.net, box.net)
        self.assertEqual((fresh.mounted, fresh.volumes, fresh.runtimes), ([], {}, {}))

    def test_the_agent_runs_on_its_runtime_and_the_task_keeps_its_own(self):
        self.assertEqual(container.in_runtime(["python3", "/x/agent.py"], self.RT), ["/opt/nullius/python/bin/python3", "/x/agent.py"])
        self.assertEqual(container.in_runtime(["sh", "/x/run.sh"], self.RT), ["sh", "/x/run.sh"])
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, True)
        script = os.path.join(tmp, "agent-acp")
        with open(script, "w") as f:
            f.write("#!/usr/bin/env node\nconsole.log(1)\n")
        self.assertEqual(container.in_runtime([script, "--flag"], self.RT), ["/opt/nullius/node/bin/node", script, "--flag"])
        self.assertEqual(container.in_runtime([script], {}), [script])        # no runtime asked for: as it is
        venv_py = "/inst/mini-swe-agent/.venv/bin/python"                     # an environment's interpreter is never swapped
        self.assertEqual(container.in_runtime([venv_py, "/x/run.py"], self.RT), [venv_py, "/x/run.py"])

    def test_what_an_agent_needs_follows_its_install(self):
        r = run.Run.__new__(run.Run)
        r.inst = ""
        r.other = {"install": {"npm": ["a@1"]}, "start": {"acp": ["{install}/node_modules/.bin/a"]}}
        self.assertEqual(r.runtimes_needed(), ["node"])
        r.other = {"start": {"acp": ["python3", "{here}/agent.py"]}}
        self.assertEqual(r.runtimes_needed(), ["python"])
        r.other = {"start": {"command": ["sh", "{here}/x.sh", "{prompt}"]}}
        self.assertEqual(r.runtimes_needed(), [])
        # mini-swe-agent, terminus-2: their environment's own interpreter, whatever it links to
        r.other = {"start": {"command": ["{install}/.venv/bin/python", "{here}/run.py", "{prompt}"]}}
        self.assertEqual(r.runtimes_needed(), [])
        # python3 beside an environment made in the base image: its interpreter is in the install, mounted with it
        r.inst = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, r.inst, True)
        os.makedirs(os.path.join(r.inst, ".venv"))
        with open(os.path.join(r.inst, ".venv", "pyvenv.cfg"), "w") as f:
            f.write(f"home = {r.inst}/.python/cpython-3.12-linux-x86_64-gnu/bin\n")
        r.other = {"start": {"acp": ["python3", "{here}/agent.py"]}}
        self.assertEqual(r.runtimes_needed(), [])

    def test_the_box_runs_in_the_machines_user_namespace_on_a_docker_with_userns_remap_alone(self):
        self.enterContext(mock.patch.object(container, "DOCKER", "docker"))     # podman's box always runs so
        for remap in (True, False):
            calls = []
            b = container.Box("job", "u0001", "img", workdir="/app", network="net")
            with self.subTest(remap=remap), mock.patch.object(container, "userns_remap", return_value=remap), \
                    mock.patch.object(container, "_docker", lambda a, **kw: calls.append(a)), \
                    mock.patch.object(b, "keeper", return_value="7"):
                b.start()
                self.assertEqual("--userns=host" in calls[0], remap)

    def test_a_tasks_mount_keeps_its_mode_at_its_own_path_and_is_never_this_applications_folder(self):
        self.enterContext(mock.patch.object(container, "DOCKER", "docker"))
        self.enterContext(mock.patch.object(container, "userns_remap", return_value=False))
        calls = []
        b = container.Box("job", "u0001", "img", workdir="/app", network="net",
                          volumes={"/up/.nullius/s/volumes/data": "/workspace/data", "/up/.nullius/s/volumes/mri": "/workspace/mri:ro"})
        with mock.patch.object(container, "_docker", lambda a, **kw: calls.append(a)), mock.patch.object(b, "keeper", return_value="7"):
            b.start()
        self.assertIn("/up/.nullius/s/volumes/data:/workspace/data:rw", calls[0])
        self.assertIn("/up/.nullius/s/volumes/mri:/workspace/mri:ro", calls[0])
        app = os.path.dirname(os.path.dirname(os.path.abspath(container.__file__)))
        with mock.patch.object(container, "_docker", lambda a, **kw: None), self.assertRaises(ValueError):
            container.Box("job", "u0002", "img", workdir="/app", network="net", app=app, volumes={os.path.dirname(app): "/x"}).start()

    def test_exec_passes_variables_by_name_and_the_runtimes_read_only(self):
        b = container.Box("job", "u0001", "img", workdir="/app", runtimes=self.RT)
        argv = b.exec_argv(["node", "x"], {"HOME": "/h", "NULLIUS_RELAY_KEY": "placeholder", "PATH": "/p"}, "/usr/bin:/opt/nullius/node/bin")
        self.assertEqual(argv[:6], [container.DOCKER, "exec", "-i", "-w", "/app", "-e"])
        self.assertIn("PATH=/usr/bin:/opt/nullius/node/bin", argv)
        self.assertIn("NULLIUS_RELAY_KEY", argv)
        self.assertNotIn("placeholder", " ".join(argv))
        self.assertEqual(argv[-3:], [b.name, "node", "x"])


    def test_on_podman_the_agent_in_its_own_image_gets_its_home_by_value(self):
        self.enterContext(mock.patch.object(container, "DOCKER", "podman"))
        r = run.Run.__new__(run.Run)
        r.inst = ""
        b = container.Box("job", "u0001", "img", workdir="/app", runtimes={})
        argv, env = r.place(None, ["sh", "x"], {"HOME": "/h", "NULLIUS_RELAY_KEY": "placeholder", "PATH": "/p"}, "/app", "/h", box=b)
        self.assertEqual(argv[:2], ["podman", "exec"])
        self.assertEqual([argv[i + 1] for i, w in enumerate(argv) if w == "-e"][1:], ["HOME=/h", "IS_SANDBOX", "NULLIUS_RELAY_KEY", "NULLIUS_TASK_PATH"])
        self.assertEqual((env.get("HOME"), env["NULLIUS_RELAY_KEY"]), (os.environ.get("HOME"), "placeholder"))

def _docker_ready() -> str:
    return docker_tier.why_not("docker.io/library/ubuntu:24.04")


class LocalRun(unittest.TestCase):
    def test_a_check_without_an_own_image_is_refused_and_an_agent_needs_docker(self):
        tmp = tempfile.mkdtemp(dir=os.environ.get("TMPDIR"))
        self.addCleanup(shutil.rmtree, tmp, True)
        self.addCleanup(setattr, install, "HOME", install.HOME)
        install.HOME = os.path.join(tmp, "home")
        env = {"PATH": os.environ.get("PATH", os.defpath), "MODEL_API_URL": "http://127.0.0.1:9/v1", "MODEL_API_KEY": "sk-test-not-real"}
        job_dir = run.run(bench(), worker(), model="m", provider="custom", jobs_root=tmp, env=env, say=lambda s: None,
                          unsandboxed=True, backend="local")
        got = {}
        for name in os.listdir(job_dir):
            p = os.path.join(job_dir, name, "result.json")
            if os.path.isfile(p):
                with open(p) as f:
                    r = json.load(f)
                got[r["standard"]["unit"]] = r["exception_info"]
        self.assertIn("needs the container backend", got["one"]["exception_message"])
        self.assertIn("verify runs in an own image", got["base"]["exception_message"])
        self.assertEqual(classify.from_verdict(got["base"]["exception_type"], None), classify.SETUP_ERROR)


@unittest.skipIf(_docker_ready(), _docker_ready() or "")
class DockerRun(unittest.TestCase):
    """The fixture's task in its own image: the agent works in the image's
    working directory without the check, which then finds its work there; the
    controls run in it too, the reference solution passing and nothing failing."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(dir=os.environ.get("TMPDIR"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.addCleanup(setattr, install, "HOME", install.HOME)
        install.HOME = os.path.join(self.tmp, "home")
        self.env ={"PATH": os.environ.get("PATH", os.defpath), "MODEL_API_URL": "http://127.0.0.1:9/v1",
                    "MODEL_API_KEY": "sk-test-not-real"}

    def trial(self, other, backend):
        job_dir = run.run(bench(), other, model="m", provider="custom", jobs_root=self.tmp, env=self.env, say=lambda s: None,
                          backend=backend, limit=1)
        name = next(n for n in os.listdir(job_dir) if n.startswith("one__"))
        with open(os.path.join(job_dir, name, "result.json")) as f:
            return os.path.join(job_dir, name), json.load(f)

    @classmethod
    def tearDownClass(cls):
        # the fixture's image goes, and so does this process's memory of having built it
        for line in subprocess.run([container.DOCKER, "images", "-q", "--filter", "label=nullius.own=ownbench"],
                                   stdout=subprocess.PIPE, text=True).stdout.split():
            subprocess.run([container.DOCKER, "rmi", "-f", line], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        for tag in [t for t in container._built if t.startswith("nullius/own-ownbench-")]:
            container._built.pop(tag)
            container._fetched.discard(tag)

    def test_the_agent_works_in_the_tasks_container_and_is_checked_there(self):
        where, r = self.trial(worker(), "container")
        self.assertEqual(r["verifier_result"]["rewards"]["reward"], 1.0, r.get("exception_info"))
        self.assertRegex(r["standard"]["image"], r"^nullius/own-ownbench-tasks-one-environment:[0-9a-f]{12}$")
        with open(os.path.join(where, "verifier", "test-stdout.txt")) as f:
            said = f.read()
        self.assertIn("checked in /work", said)
        self.assertIn("proxy=http://egress:3128", said)          # its way out is the proxy, named to it alone
        with open(os.path.join(where, "verifier", "stopped.txt")) as f:   # the agent's loop, stopped before the check
            self.assertIn("sh", f.read())
        with open(os.path.join(where, "agent", "container-changes.txt")) as f:
            changes = f.read()
        self.assertIn("A /work/done.txt", changes)
        self.assertNotIn("/tests", changes)                    # taken before the check is copied in
        with open(os.path.join(where, ".home", "where.txt")) as f:       # its home, written as the image's user, is the user's again
            self.assertTrue(f.read().startswith("home="))
        self.assertEqual(os.stat(os.path.join(where, ".home", "where.txt")).st_uid, os.getuid())

    def test_the_controls_run_in_it_without_a_model(self):
        b = bench()
        _, r = self.trial(definitions.control(b, "oracle"), "local")
        self.assertEqual(r["verifier_result"]["rewards"]["reward"], 1.0, r.get("exception_info"))
        _, r = self.trial(definitions.control(b, "nop"), "local")
        self.assertEqual(r["verifier_result"]["rewards"]["reward"], 0.0, r.get("exception_info"))


if __name__ == "__main__":
    unittest.main()


class ImagesKept(unittest.TestCase):
    """A run's images stay for the next run (another agent on the same tasks);
    removed only when asked (SWE-bench Verified: about 4 GB per unit)."""

    def run_of(self, remove=True, repeat=1):
        r = run.Run.__new__(run.Run)
        r._said, r._image_users, r.keep_images = threading.Lock(), {}, not remove or repeat > 1
        return r

    def test_an_image_this_run_fetched_goes_when_its_last_unit_ends_if_asked(self):
        dropped = []
        r = self.run_of()
        r._image_users = {"img:1": 2, "theirs:1": 1}
        with mock.patch.object(container, "fetched", lambda image: image == "img:1"), \
                mock.patch.object(container, "drop_image", dropped.append):
            r.release_image("img:1")
            self.assertEqual(dropped, [])                         # another unit is still in it
            r.release_image("img:1")
            r.release_image("theirs:1")                           # there before the run: the user's
        self.assertEqual(dropped, ["img:1"])

    def test_an_image_found_present_is_never_counted_as_fetched(self):
        """present() remembers every image it finds; fetched() read that, so
        a task image already on the machine was removed after its last unit."""
        calls, have = [], {"theirs@sha256:1"}

        def docker(args, **kw):
            calls.append(args[:2])
            if args[:2] == ["image", "inspect"]:
                return mock.Mock(returncode=0 if args[2] in have else 1, stdout="", stderr="")
            if args[0] == "pull":
                have.add(args[1])
            return mock.Mock(returncode=0, stdout="", stderr="")
        self.addCleanup(container._fetched.difference_update, {"theirs@sha256:1", "pulled@sha256:2"})
        self.addCleanup(lambda: [container._built.pop(t, None) for t in ("theirs@sha256:1", "pulled@sha256:2")])
        with mock.patch.object(container, "_docker", docker), mock.patch.object(container, "_security", None):
            self.assertEqual(container.own_image({"key": "b"}, {"pull": "theirs@sha256:1"}, "/r"), "theirs@sha256:1")
            self.assertEqual(container.own_image({"key": "b"}, {"pull": "pulled@sha256:2"}, "/r"), "pulled@sha256:2")
            self.assertFalse(container.fetched("theirs@sha256:1"))
            self.assertTrue(container.fetched("pulled@sha256:2"))
            container.drop_image("theirs@sha256:1")
            container.drop_image("pulled@sha256:2")
        self.assertEqual([c for c in calls if c[0] == "rmi"], [["rmi", "pulled@sha256:2"]])

    def test_a_unit_whose_box_never_started_is_not_left_counted(self):
        """A unit counts itself a user of its image before the pull. One whose
        pull failed is no user; one whose box did not start has no box to
        release the image by, so its end carries it (held for a retry, then
        released). Before, both stayed counted and the image was never removed."""
        import contextlib
        import types
        dropped, image = [], "img@sha256:" + "a" * 64
        r = self.run_of()
        r.other, r.up, r.bench, r.job_dir, r.name = {"_kind": "control"}, None, {"_here": "/b", "key": "b"}, "/j", "job"
        r._envs = set()
        r.progress = types.SimpleNamespace(stage=lambda *a, **k: contextlib.nullcontext())
        box = mock.Mock(image=image)
        box.start.return_value = box
        tries, pulled = [container.Unavailable("pull timed out"), image, image], set()

        def pull(*a, **k):
            got = tries.pop(0)
            if isinstance(got, Exception):
                raise got
            pulled.add(got)
            return got
        with mock.patch.object(container, "own_image", pull), mock.patch.object(container, "unusable", return_value=None), \
                mock.patch.object(container, "present", return_value=False), \
                mock.patch.object(container, "image_config", return_value={"workdir": "/", "path": "/bin"}), \
                mock.patch.object(container, "Box", side_effect=[container.Unavailable("no start"), box]), \
                mock.patch.object(container, "fetched", pulled.__contains__), \
                mock.patch.object(container, "drop_image", dropped.append):
            with self.assertRaises(run._Ended) as pull_failed:
                r.own_box("u", {"image": {"pull": image}}, None, "/h")
            self.assertEqual((pull_failed.exception.image, r._image_users), (None, {}))
            with self.assertRaises(run._Ended) as not_started:
                r.own_box("u", {"image": {"pull": image}}, None, "/h")
            self.assertEqual((not_started.exception.image, r._image_users, dropped), (image, {image: 1}, []))
            r.release_image(not_started.exception.image)       # no try follows (``let_go``)
            self.assertEqual(dropped, [image])
            r.release_image(r.own_box("u", {"image": {"pull": image}}, None, "/h").image)
        self.assertEqual(dropped, [image, image])

    def test_a_run_keeps_its_images_unless_asked_and_always_with_a_repeat(self):
        for r in (self.run_of(remove=False), self.run_of(repeat=3)):
            r._image_users = {"img:1": 1}
            with mock.patch.object(container, "fetched", lambda image: True), \
                    mock.patch.object(container, "drop_image", lambda image: self.fail("dropped")):
                r.release_image("img:1")


@unittest.skipIf(docker_tier.why_not(), docker_tier.why_not() or "")
class FidelityInDocker(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = self.tmp.name
        self.r = run.Run.__new__(run.Run)
        self.r.up, self.r.bench, self.r.turn_seconds = self.root, {"_here": self.root}, 30

    def test_only_captured_files_reach_fresh_grading_for_agents_and_controls(self):
        for control in ("agent", "nop", "oracle"):
            with self.subTest(control=control):
                box = container.Box("nullius-test-fidelity", control, container.base_tag(), workdir="/").start()
                try:
                    box.run(["sh", "-c", "echo dirty > /tmp/agent-only; mkdir -p /capture; echo patch > /capture/model.patch"], 10)
                    check = {"run": ["sh", "-c", "test ! -e /tmp/agent-only && test -f /capture/model.patch"], "seconds": 10}
                    result = self.r.verify({**check, "capture": {"run": ["true"], "collect": "/capture"},
                                            "in_place": check}, box, os.path.join(self.root, control))
                    self.assertEqual(result["exit"], 0)
                    self.assertEqual(result["in_place"]["exit"], 1)
                    self.assertTrue(os.path.isfile(os.path.join(result["capture"]["dir"], "model.patch")))
                finally:
                    box.stop()

    def test_entrypoint_service_survives_preparation_and_check_and_bad_entrypoint_fails(self):
        image = "nullius/test-entrypoint:" + os.path.basename(self.root).lower()
        with open(os.path.join(self.root, "Dockerfile"), "w") as f:
            f.write(f'FROM {container.base_tag()}\nCOPY entry.sh /entry.sh\nENTRYPOINT ["sh", "/entry.sh"]\n')
        with open(os.path.join(self.root, "entry.sh"), "w") as f:
            f.write('sleep 3600 &\necho $! > /service.pid\nexec "$@"\n')
        container._docker(["build", "-t", image, self.root], timeout=120)
        self.addCleanup(container._docker, ["rmi", image], check=False)
        box = container.Box("nullius-test-fidelity", "entry", image, workdir="/", keep_entrypoint=True).start()
        try:
            self.r.prepare({"run": ["true"]}, box, self.root)
            result = self.r.verify({"run": ["sh", "-c", 'kill -0 "$(cat /service.pid)"']}, box, self.root)
            self.assertEqual(result["exit"], 0)
        finally:
            box.stop()
        with open(os.path.join(self.root, "entry.sh"), "w") as f:
            f.write('exec sleep 3600\n')
        container._docker(["build", "-t", image, self.root], timeout=120)
        box = container.Box("nullius-test-fidelity", "bad-entry", image, workdir="/", keep_entrypoint=True)
        keeper = box.keeper
        with mock.patch.object(box, "keeper", side_effect=lambda: keeper(timeout=0.5)):
            with self.assertRaisesRegex(container.Unavailable, "keep-alive was not found"):
                box.start()
        self.assertFalse(box.up)
