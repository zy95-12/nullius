"""Launching runs: credentials, prerequisites, hosts, recipes, logs and transport."""
from __future__ import annotations

import json
import shlex
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock
from unittest.mock import patch

from nullius import execution, hosts, prices as price_list, settings
from nullius.harbor import source
from nullius import providers

from tests.execution_support import Base, HostBase, LocalHost, gone


class PlanValidation(unittest.TestCase):
    def test_run_names_must_match_in_full(self):
        for name in ("nightly", "run_1.2-3", "a" * 80):
            with self.subTest(name=name):
                self.assertIsNone(execution.Plan(name=name, script="true").check())
        for name in ("nightly\n", "nightly\r\n", "night ly", "", "a" * 81):
            with self.subTest(name=name):
                self.assertEqual(execution.Plan(name=name, script="true").check(),
                                 "the run needs a name: letters, digits, dots, dashes")

    def test_two_parts_that_would_run_one_script_are_refused(self):
        for ids in (("same", "same"), ("a b", "a_b")):                        # the second as a route spells the first
            with self.subTest(ids=ids):
                parts = [{"id": i, "label": i, "script": f"echo {n}"} for n, i in enumerate(ids)]
                self.assertEqual(execution.Plan(name="r", script="", parts=parts).check(),
                                 "two parts run the same script, run-a_b.sh: give each part its own id" if ids[1] == "a_b"
                                 else "two parts run the same script, run-same.sh: give each part its own id")
                root = Path(tempfile.mkdtemp(prefix="nullius-collide-")); self.addCleanup(shutil.rmtree, root, True)
                with self.assertRaisesRegex(ValueError, "two parts run the same script"):     # started directly: no record to restore
                    execution.start(execution.Plan(name="r", script="", parts=parts), root=str(root))
                self.assertEqual((list(root.iterdir()), [e for e in execution.EXECUTIONS.values() if e.root == str(root)]), ([], []))


class RunCatalogue(unittest.TestCase):
    """A host run's own catalogue, prepared by the shell it is sent (execution.run_catalogue_sh), run here."""

    def test_run_again_takes_the_current_definitions_and_keeps_the_runs_proofs(self):
        tmp = Path(tempfile.mkdtemp()); self.addCleanup(shutil.rmtree, tmp)
        snap, run = tmp / "app with space/catalogue", tmp / "run/catalogue"
        write = lambda p, text: (p.parent.mkdir(parents=True, exist_ok=True), p.write_text(text))
        write(snap / "benchmarks/b/standard.json", "old"); write(snap / "benchmarks/gone/standard.json", "x")
        run.parent.mkdir()                                                            # the run's folder, made first
        sh = lambda refresh: subprocess.run(["sh", "-c", execution.run_catalogue_sh(str(snap), str(run), refresh)],
                                            capture_output=True, text=True, timeout=30)
        self.assertEqual(sh(False).returncode, 0)                                     # the first start copies it
        write(run / "benchmarks/b/proofs.json", "this run's"); write(run / "benchmarks/gone/proofs.json", "kept?")
        shutil.rmtree(snap / "benchmarks/gone"); write(snap / "benchmarks/b/standard.json", "new")
        write(snap / "benchmarks/b/proofs.json", "the snapshot's")
        self.assertEqual(sh(False).returncode, 0)                                     # a restart keeps it as it is
        self.assertEqual((run / "benchmarks/b/standard.json").read_text(), "old")
        ran = sh(True)                                                                # Run again
        self.assertEqual(ran.returncode, 0, ran.stderr)
        self.assertEqual([(run / f"benchmarks/b/{n}").read_text() for n in ("standard.json", "proofs.json")], ["new", "this run's"])
        self.assertEqual(sorted(p.name for p in (run / "benchmarks").iterdir()), ["b"])     # no entry raised from its proofs
        self.assertEqual(sorted(p.name for p in run.parent.iterdir()), ["catalogue"])     # nothing staged is left
        bad_bin = tmp / "bin"; bad_bin.mkdir()
        bad_find = bad_bin / "find"; bad_find.write_text("#!/bin/sh\nexit 1\n"); bad_find.chmod(0o755)
        write(run / "benchmarks/b/standard.json", "before")
        failed = subprocess.run(["sh", "-c", execution.run_catalogue_sh(str(snap), str(run), True)],
                                capture_output=True, text=True, timeout=30,
                                env=dict(os.environ, PATH=str(bad_bin) + os.pathsep + os.environ.get("PATH", "")))
        self.assertNotEqual(failed.returncode, 0)                                      # a failed proof scan must not swap
        self.assertEqual([(run / f"benchmarks/b/{n}").read_text() for n in ("standard.json", "proofs.json")], ["before", "this run's"])
        for refresh in (False, True):                                                 # interrupted after the first rename
            write(run / "benchmarks/b/standard.json", "before")
            run.rename(run.with_name("catalogue.old"))
            write(run.with_name("catalogue.part") / "benchmarks/b/standard.json", "partial")
            ran = sh(refresh)
            self.assertEqual(ran.returncode, 0, ran.stderr)
            self.assertEqual((run / "benchmarks/b/proofs.json").read_text(), "this run's")
            self.assertEqual((run / "benchmarks/b/standard.json").read_text(), "new" if refresh else "before")
            self.assertFalse(run.with_name("catalogue.old").exists())
        self.assertEqual(sorted(p.name for p in run.parent.iterdir()), ["catalogue"])


class Here(Base):
    """Local runs are real: bash, setsid, the exit file, the log."""

    def test_the_script_runs_detached_with_the_local_paths_and_the_key_as_environment(self):
        script = 'echo "harbor=$NULLIUS_HARBOR tasks=$NULLIUS_TASKS jobs=$NULLIUS_JOBS model=$API_MODEL_NAME"; echo "key=${#API_TOKEN}/${#LLM_API_KEY} chars url=${API_URL:-none}"; echo "ppid=$PPID"'
        plan = execution.Plan(name="tau3-x3", script=script, tasks=str(self.tmp), model="openai/gpt-5")
        ex = self.wait(execution.Execution(plan, root=str(self.tmp / "runs"), key="sk-verysecretkey12345", url="https://llm.example/v1").start())
        self.assertEqual((ex.state, ex.exit_code, ex.error), ("done", 0, None), ex.lines)
        text = "\n".join(ex.lines)
        self.assertIn(f"harbor=harbor tasks={self.tmp} jobs={self.tmp / 'runs' / 'tau3-x3' / 'jobs'} model=openai/gpt-5", text)   # the harbor on PATH
        self.assertIn("key=21/21 chars url=https://llm.example/v1", text)                                 # the key reached the run
        d = self.tmp / "runs" / "tau3-x3"
        self.assertEqual((d / "run.sh").read_text(), script + "\n"); self.assertEqual((d / "run-run.exit").read_text().strip(), "0")
        self.assertFalse((d / "run-run.sh").exists())                                                        # a run of one part runs run.sh
        self.assertNotIn("sk-verysecretkey12345", (d / "run.sh").read_text()); self.assertNotIn("sk-verysecretkey12345", (d / "run.json").read_text())
        rec = json.loads((d / "run.json").read_text())
        plan = json.loads((d / "plan.json").read_text())
        self.assertEqual((rec["state"], rec["exit_code"], plan["name"], plan["host"]), ("done", 0, "tau3-x3", None))

    def test_missing_setsid_uses_python_and_records_the_real_exit_code(self):
        # Simulate macOS command lookup while retaining the real shell/processes.
        lookup = ('command() { if [ "$1" = -v ] && [ "$2" = setsid ]; then '
                  'return 1; else builtin command "$@"; fi; }; ')
        for code in (0, 7):
            with self.subTest(code=code):
                script = (shlex.quote(execution.sys.executable) +
                          " -c 'import os; print(os.getsid(0))'; exit " + str(code))
                ex = execution.Execution(execution.Plan(name=f"fallback-{code}", script=script), root=str(self.tmp))
                real = ex._sh
                ex._sh = lambda command, timeout=600.0, stdin=None: real(lookup + command, timeout, stdin)
                self.wait(ex.start())
                self.assertEqual(ex.exit_code, code, ex.lines)
                folder = self.tmp / f"fallback-{code}"
                self.assertEqual((folder / "run-run.log").read_text().strip(),
                                 (folder / "run-run.pid").read_text().strip())
                self.assertEqual((folder / "run-run.exit").read_text().strip(), str(code))

    def test_stop_ends_a_part_without_setsid(self):
        ex = execution.Execution(execution.Plan(name="fallback-stop", script="sleep 30; echo late"), root=str(self.tmp))
        real = ex._sh
        lookup = ('command() { if [ "$1" = -v ] && [ "$2" = setsid ]; then '
                  'return 1; else builtin command "$@"; fi; }; ')
        ex._sh = lambda command, timeout=600.0, stdin=None: real(lookup + command, timeout, stdin)
        ex.start(); self.addCleanup(lambda: (ex.stop(), ex.thread.join(10)))
        self.until(ex, "running")
        pid = self.pid_of(self.tmp / "fallback-stop", "run")
        ex.stop(); self.wait(ex)
        self.assertEqual(ex.state, "stopped")
        self.assertTrue(gone(pid), "the fallback process outlived Stop")
        self.assertNotIn("late", "\n".join(ex.lines))

    def test_no_key_on_this_machine_is_said_before_anything_runs(self):
        plan = execution.Plan(name="r", script='"$NULLIUS_HARBOR" run', model="m", key_var="OPENAI_API_KEY", url_var="")
        ex = self.wait(execution.Execution(plan, root=str(self.tmp), key="", env={}).start())
        self.assertEqual((ex.state, ex.step), ("failed", "credentials")); self.assertIn("OPENAI_API_KEY is not set", ex.error)
        self.assertFalse((self.tmp / "r" / "run-run.log").exists())

    def test_a_run_gets_its_own_key_and_no_other_secret(self):
        """``settings.load`` puts every key of app/.env into this process's
        environment; a run's commands get none of them - only what the
        launcher exports from stdin: the key and endpoint of the run's own
        provider."""
        self.assertLessEqual({"MODEL_API_KEY", "MODEL_API_URL", "OPENAI_API_KEY", "OPENROUTER_API_KEY", "TYPESAFE_API_KEY", "GITHUB_TOKEN", "GH_TOKEN"}
                             | set(execution.KEY_NAMES + execution.URL_NAMES), set(execution.withheld()))
        self.assertLessEqual({"API_KEY_TYPESAFE", "API_TOKEN"}, set(execution.withheld()))     # old spellings of a secret
        self.assertEqual({"HOST", "PORT"} & set(execution.withheld()), set())                 # old names of start-up options are no secret
        held = {n: "sk-held-" + n.lower() for n in execution.withheld()}
        plan = execution.Plan(name="own", script="env", model="m", key_var="OPENROUTER_API_KEY", url_var="", base_url=providers.PRESETS["openrouter"]["base"])
        with mock.patch.dict(os.environ, held):
            self.assertEqual([k for k in execution._clean_env() if k in held], [])
            ex = self.wait(execution.Execution(plan, root=str(self.tmp)).start())
        self.assertEqual((ex.state, ex.error), ("done", None), ex.lines)
        env = dict(l.split("=", 1) for l in (self.tmp / "own" / "run-run.log").read_text().splitlines() if "=" in l)
        self.assertEqual({k: v for k, v in env.items() if v.startswith("sk-held-")}, {n: held["OPENROUTER_API_KEY"] for n in execution.KEY_NAMES})
        self.assertEqual({n: env.get(n) for n in execution.URL_NAMES}, {n: providers.PRESETS["openrouter"]["base"] for n in execution.URL_NAMES})

    def test_a_run_on_a_named_endpoint_gets_its_url_and_key_alone(self):
        """Several OpenAI-compatible endpoints in Settings: a run on one is sent
        that one's URL and key, never the default's or another endpoint's; a run
        on one that is gone fails before it starts, and is never sent to another."""
        held = {"MODEL_API_URL": "http://default/v1", "MODEL_API_KEY": "sk-held-default",
                "MODEL_GPU_NAME": "GPU box", "MODEL_GPU_API_URL": "http://old-gpu/v1", "MODEL_GPU_API_KEY": "sk-held-gpu",
                "MODEL_GPU": json.dumps({"base": "http://gpu/v1", "endpoints": {"messages": "/messages"}}),
                "MODEL_LAPTOP_API_URL": "http://laptop/v1", "MODEL_LAPTOP_API_KEY": "sk-held-laptop"}
        url_var, key_var = providers.endpoint_vars("GPU")
        with mock.patch.dict(os.environ, held):
            self.assertLessEqual(set(held), set(execution.withheld()))
            ex = self.wait(execution.Execution(execution.Plan(name="gpu", script="env", model="m", key_var=key_var, url_var=url_var),
                                               root=str(self.tmp)).start())
            url_var, key_var = providers.endpoint_vars("GONE")
            gone = self.wait(execution.Execution(execution.Plan(name="gone", script='"$NULLIUS_HARBOR" run', model="m", key_var=key_var, url_var=url_var),
                                                 root=str(self.tmp)).start())
        self.assertEqual((ex.state, ex.error), ("done", None), ex.lines)
        env = dict(l.split("=", 1) for l in (self.tmp / "gpu" / "run-run.log").read_text().splitlines() if "=" in l)
        self.assertEqual({k: v for k, v in env.items() if v.startswith("sk-held-")}, {n: "sk-held-gpu" for n in execution.KEY_NAMES})
        self.assertEqual({k: v for k, v in env.items() if v.startswith("http://")}, {n: "http://gpu/v1" for n in execution.URL_NAMES})
        from nullius.standard import cli
        from nullius.standard.runner import run
        handed = cli.run_env("custom", env)
        self.assertEqual(run.provider_endpoint("custom", handed), ("http://gpu/v1", "sk-held-gpu"))
        self.assertEqual(run.key_header("custom", {"model": {"apis": ["messages"]}}, handed), "x-api-key")
        self.assertEqual((gone.state, gone.step), ("failed", "credentials"))
        self.assertIn("MODEL_GONE_API_URL is not set in Settings", gone.error)

    def test_a_local_endpoint_without_a_key_is_sent_the_placeholder(self):
        """Many local servers check no key, but an OpenAI-compatible client
        will not start without one: MODEL_API_KEY unset, the run is handed
        the placeholder. The log, which hides a key, leaves that word alone."""
        plan = execution.Plan(name="loc", script='echo "key=$API_TOKEN/$OPENAI_API_KEY/$LLM_API_KEY url=$API_URL"', model="m")
        ex = self.wait(execution.Execution(plan, root=str(self.tmp), env={"MODEL_API_URL": "http://127.0.0.1:8000/v1"}).start())
        self.assertEqual((ex.state, ex.error), ("done", None), ex.lines)
        p = settings.MODEL_KEY_PLACEHOLDER
        self.assertEqual((self.tmp / "loc" / "run-run.log").read_text(), f"key={p}/{p}/{p} url=http://127.0.0.1:8000/v1\n")
        ex.log("uv: ~/.local/bin/uv")
        self.assertEqual(ex.lines[-1], "uv: ~/.local/bin/uv")
        keyed = execution.Execution(execution.Plan(name="k", script="true"), root=str(self.tmp), env={"MODEL_API_KEY": "sk-local-0123456789"})
        self.assertEqual(keyed._key, "sk-local-0123456789")

    def test_a_relative_task_folder_is_the_one_the_check_found(self):
        """The check reads a relative folder from where the server runs; the
        part runs from its run directory, where the same words name nothing."""
        (self.tmp / "here" / "rel-tasks" / "task-1").mkdir(parents=True)
        cwd = os.getcwd()
        os.chdir(self.tmp / "here")
        self.addCleanup(os.chdir, cwd)
        plan = execution.Plan(name="rel", script='ls "$NULLIUS_TASKS"', tasks="rel-tasks", keyless=True)
        ex = self.wait(execution.Execution(plan, root=str(self.tmp / "runs"), env={}).start())
        self.assertEqual((ex.state, ex.error), ("done", None), ex.lines)
        self.assertIn("task-1", "\n".join(ex.lines))

    def test_a_local_endpoint_without_its_url_is_said_before_anything_runs(self):
        """An OpenAI-compatible endpoint has no default URL: MODEL_API_URL
        unset fails the credentials check, for Harbor and for the standard alike."""
        env = {"MODEL_API_KEY": "sk-local-0123456789"}
        for plan in (execution.Plan(name="h", script='"$NULLIUS_HARBOR" run', model="m"),
                     execution.Plan(name="std", script="", parts=[{"id": "run", "label": "run", "script": "true"}], runner="standard")):
            with self.subTest(plan.runner):
                self.assertEqual((plan.key_var, plan.url_var), ("MODEL_API_KEY", "MODEL_API_URL"))
                ex = self.wait(execution.Execution(plan, root=str(self.tmp), env=env).start())
                self.assertEqual((ex.state, ex.step), ("failed", "credentials"))
                self.assertIn("MODEL_API_URL is not set in Settings; an OpenAI-compatible endpoint has no default", ex.error)
                self.assertFalse(any(p.name.startswith("run-") and p.suffix == ".log" for p in (self.tmp / plan.name).iterdir()))
        ex = self.wait(execution.Execution(execution.Plan(name="ok", script='echo "url=$API_URL"', model="m"), root=str(self.tmp),
                                           env=dict(env, MODEL_API_URL="http://127.0.0.1:8000/v1")).start())
        self.assertEqual(ex.state, "done", ex.lines); self.assertIn("url=http://127.0.0.1:8000/v1", "\n".join(ex.lines))

    def test_a_failing_script_is_a_failed_run(self):
        ex = self.wait(execution.Execution(execution.Plan(name="r", script="exit 3"), root=str(self.tmp)).start())
        self.assertEqual((ex.state, ex.exit_code, ex.error), ("failed", 3, "the run exited 3"))

    def test_a_run_that_ends_while_it_is_deleted_leaves_no_folder(self):
        root = self.tmp / "runs"
        ex = execution.Execution(execution.Plan(name="r", script="true"), root=str(root))
        reached, go, real = threading.Event(), threading.Event(), ex._save
        def save(*a, **kw):
            if ex.state == "done" and threading.current_thread() is ex.thread:
                reached.set(); go.wait(10)                                   # ended, its last record not yet written
            return real(*a, **kw)
        ex._save = save
        ex.start(); execution.EXECUTIONS[ex.id] = ex
        self.assertTrue(reached.wait(10), ex.lines)
        deleter = threading.Thread(target=execution.delete, args=(["r"], str(self.tmp / "ws"), str(root)))
        deleter.start(); deleter.join(0.5)                                     # Delete launch, meanwhile
        go.set(); self.wait(ex); deleter.join(10)
        ex._save()                                                             # a later save, a cap's
        self.assertEqual((ex.state, os.path.exists(ex.dir)), ("done", False))

    def test_a_launch_of_the_name_while_delete_ends_keeps_its_run_and_record(self):
        root = self.tmp / "runs"
        old = self.wait(execution.start_all([execution.Execution(execution.Plan(name="r", script="true"), root=str(root))])[0])
        real, new = execution.trash.move, []
        launch = threading.Thread(target=lambda: new.append(self.wait(execution.start_all(
            [execution.Execution(execution.Plan(name="r", script="true"), root=str(root))])[0])))
        def then_launched(*a, **kw):
            moved = real(*a, **kw)                                             # the old folder went; its entry not yet
            launch.start(); launch.join(0.3)                                   # a launch of the name meanwhile waits for the hold
            self.assertEqual(new, [])
            return moved
        with mock.patch.object(execution.trash, "move", then_launched):
            execution.delete(["r"], str(self.tmp / "ws"), str(root))
        launch.join(10)
        self.assertEqual((old.deleted, new[0].deleted, execution.EXECUTIONS.get(new[0].id)), (True, False, new[0]))
        self.assertEqual(execution.recorded(new[0].dir)[0]["state"], "done")
        new[0]._save()
        self.assertTrue(os.path.isfile(os.path.join(new[0].dir, "run.json")))

    def test_a_delete_that_read_a_run_never_takes_a_new_run_of_its_name(self):
        root = self.tmp / "runs"
        self.wait(execution.start_all([execution.Execution(execution.Plan(name="r", script="true"), root=str(root))])[0])
        real, new = execution.deletion, []
        def replaced_meanwhile(*a, **kw):                                      # Delete A read r; Delete B and a new launch of r meanwhile
            found = real(*a, **kw)
            if new:
                return found
            new.append(None)
            execution.delete(["r"], str(self.tmp / "ws"), str(root))
            time.sleep(1.1)                                                    # another id, whatever the clock
            new.append(self.wait(execution.start_all([execution.Execution(execution.Plan(name="r", script="true"), root=str(root))])[0]))
            return found
        with mock.patch.object(execution, "deletion", replaced_meanwhile), \
                self.assertRaisesRegex(ValueError, "^r is another run since Delete read it: nothing was deleted$"):
            execution.delete(["r"], str(self.tmp / "ws"), str(root))
        self.assertEqual((execution.recorded(new[1].dir)[0]["id"], execution.EXECUTIONS.get(new[1].id)), (new[1].id, new[1]))


class FirstSave(Base):
    def test_a_launch_whose_record_cannot_be_saved_leaves_no_folder_behind(self):
        root = self.tmp / "runs"
        plans = [execution.Plan(name="s1", script="true", parts=[{"id": "a", "label": "a", "script": "true"}]), execution.Plan(name="s2", script="true")]
        real = execution.ondisk.write_whole
        def full(path, data, mode=None):
            if path == str(root / "s2" / "run.json"):
                raise OSError(28, "No space left on device")
            return real(path, data, mode)
        runs = [execution.Execution(p, root=str(root)) for p in plans]
        with patch.object(execution.ondisk, "write_whole", full), self.assertRaises(OSError):
            execution.start_all(runs)
        self.assertEqual((list(root.iterdir()), dict(execution.EXECUTIONS)), ([], {}))     # names free again, nothing started
        for ex in execution.start_all(runs):                                               # tried again: each with its plan, read back
            self.wait(ex)
        self.assertEqual([execution.recorded(ex.dir)[1]["name"] for ex in runs], ["s1", "s2"])

    def test_a_launch_killed_before_or_after_its_decision_starts_none_or_all_of_its_runs_after_a_restart(self):
        for kill, at, resumed in (("s2/run.json", "write_whole", []), ("s2/.launching", "unlink", ["s1", "s2"])):
            with self.subTest(kill=kill):
                root = self.tmp / kill.replace("/", "-")
                runs = [execution.Execution(execution.Plan(name=n, script="true"), root=str(root)) for n in ("s1", "s2")]
                write, unlink = execution.ondisk.write_whole, os.unlink
                def killed(real, name):
                    def call(path, *a, **k):
                        if path == str(root / kill) and name == at:
                            raise SystemExit("killed")                            # nothing after it runs, as with a kill
                        return real(path, *a, **k)
                    return call
                with patch.object(execution.ondisk, "write_whole", killed(write, "write_whole")), patch.object(execution.os, "unlink", killed(unlink, "unlink")), \
                        self.assertRaises(SystemExit):
                    execution.start_all(runs)
                for ex in runs:
                    execution._unhold(ex)                                         # the dead process's locks go with it
                self.assertEqual(sorted(self.wait(ex).plan.name for ex in execution.restore(str(root))), resumed)   # never one shard alone
                again = [execution.Execution(execution.Plan(name=n, script="true"), root=str(root)) for n in ("s1", "s2")]
                if resumed:
                    self.assertRaises(execution.NameTaken, execution.start_all, again)
                else:
                    self.assertEqual([self.wait(ex).state for ex in execution.start_all(again)], ["done", "done"])   # both names free again

    def test_an_older_nullius_mark_beside_a_record_is_restored_and_kept_as_it_was(self):
        root = self.tmp / "runs"
        ex = self.wait(execution.start(execution.Plan(name="old", script="true"), root=str(root)))
        (root / "old" / ".reserved").write_text("")                              # its unlink failed, and its run went on
        execution.EXECUTIONS.clear()
        execution.restore(str(root))
        self.assertEqual([e.state for e in execution.EXECUTIONS.values()], ["done"])
        self.assertRaises(execution.NameTaken, execution.start, execution.Plan(name="old", script="true"), root=str(root))

    KILLED = ("import json, os, signal, sys\n"
              "sys.path.insert(0, sys.argv[1]); from nullius import execution\n"
              "runs, op, attr, end, nth, plan = json.loads(sys.argv[2])\n"
              "module = execution.ondisk if attr == 'write_whole' else os\n"
              "real, seen = getattr(module, attr), []\n"
              "def call(path, *a, **k):\n"
              "    out = real(path, *a, **k)\n"
              "    if str(path).endswith(end):\n"
              "        seen.append(path)\n"
              "        if len(seen) > nth: os.kill(os.getpid(), signal.SIGKILL)\n"
              "    return out\n"
              "setattr(module, attr, call)\n"
              "exs = [execution.Execution(execution.Plan(name=n, script='true', **plan), root=r) for n, r in runs]\n"
              "execution.start_all(exs) if op == 'start' else execution.reserve(exs)\n")

    def killed(self, runs, op, attr, end, nth=0, plan=None):
        """*op* of *runs* ([name, root]) in a process of its own, killed just after its call to *attr* past *nth* on a path ending *end*;
        *plan*: more of each run's ``Plan`` fields."""
        app = str(Path(execution.__file__).resolve().parents[1])
        return subprocess.run([sys.executable, "-c", self.KILLED, app, json.dumps([[[n, str(r)] for n, r in runs], op, attr, end, nth, plan or {}])],
                              timeout=60).returncode

    def test_a_takeover_killed_at_any_point_leaves_its_folder_marked(self):
        for nth in range(4):
            with self.subTest(nth=nth):
                root = self.tmp / f"take{nth}"
                self.assertEqual(self.killed([("s1", root), ("s2", root)], "start", "write_whole", "s2/run.json"), -9)    # before its decision
                self.killed([("s1", root)], "reserve", "unlink", "", nth)                 # the takeover of s1, killed after its nth removal
                self.assertEqual(execution.restore(str(root)), [])
                again = [execution.Execution(execution.Plan(name=n, script="true"), root=str(root)) for n in ("s1", "s2")]
                self.assertEqual([self.wait(ex).state for ex in execution.start_all(again)], ["done", "done"])

    def test_a_decided_launch_killed_before_it_started_is_checked_as_a_fresh_one_after_a_restart(self):
        plan = {"runner": "standard", "key_var": "TEST_RUN_KEY", "url_var": "", "base_url": "https://example.invalid"}
        key = "TEST_RUN_KEY is not set in Settings; the producers and the judge would have no model key"
        for case, docker, step, why in (("key removed", None, "credentials", key), ("docker quit", "docker is gone", "docker", "docker is gone")):
            with self.subTest(case=case):
                root = self.tmp / case.replace(" ", "-")
                with patch.dict(os.environ, {"TEST_RUN_KEY": "k" * 20}):
                    self.assertEqual(self.killed([("s1", root)], "start", "unlink", "s1/.launching", plan=dict(plan, docker=True)), -9)
                    if case == "key removed":
                        del os.environ["TEST_RUN_KEY"]                              # removed from Settings while Nullius was gone
                    with patch.object(execution, "docker_here", return_value=docker):
                        ex, = execution.restore(str(root))
                        self.wait(ex)
                self.assertEqual((ex.state, ex.step, ex.error), ("failed", step, why), ex.lines)
                rec, _ = execution.recorded(ex.dir)
                self.assertEqual((rec["state"], rec["error"]), ("failed", why))
                self.assertIn(f"✕ {step}: {why}", (root / "s1" / "nullius.log").read_text())
                self.assertFalse(list((root / "s1").glob("run*.log")))                  # nothing launched

    def test_a_part_that_ran_keeps_its_result_after_a_restart_whatever_progress_was_saved(self):
        real = execution.Execution._save
        for case in ("progress saves refused", "record from before the launch checkpoint"):
            with self.subTest(case=case):
                root, ran = self.tmp / case.replace(" ", "-"), self.tmp / f"{case}.ran"
                plan = execution.Plan(name="r", script=f"echo x >> '{ran}'", runner="standard", key_var="TEST_RUN_KEY", url_var="", base_url="https://example.invalid")
                with patch.dict(os.environ, {"TEST_RUN_KEY": "k" * 20}):
                    if case == "progress saves refused":
                        with patch.object(execution.Execution, "_save", lambda ex, strict=False, inline=False: real(ex, strict, inline) if strict else False):
                            self.wait(execution.start(plan, root=str(root)))
                    else:
                        self.wait(execution.start(plan, root=str(root)))
                        rec = json.loads((root / "r" / "run.json").read_text())
                        rec.update(state="preparing", step="", launched="", pid=None, exit_code=None, finished=None, ends={}, part=0)
                        rec.pop("checked", None)
                        (root / "r" / "run.json").write_text(json.dumps(rec))
                execution.EXECUTIONS.clear()                                          # its key removed meanwhile
                ex, = execution.restore(str(root))
                self.assertEqual((self.wait(ex).state, ex.exit_code), ("done", 0), ex.lines)
                self.assertEqual(ran.read_text(), "x\n")                                # once

    def test_a_launch_saved_before_its_part_reached_this_machine_is_checked_as_a_fresh_one(self):
        root, ran = self.tmp / "runs", self.tmp / "ran"
        plan = execution.Plan(name="r", script=f"echo x >> '{ran}'", runner="standard", key_var="TEST_RUN_KEY", url_var="", base_url="https://example.invalid")
        ex = execution.Execution(plan, root=str(root), key="k" * 20)
        ex.state, ex.launched = "running", "run"                                    # saved, and Nullius gone before the launcher ran
        ex._save()
        execution.EXECUTIONS.clear()
        back, = execution.restore(str(root))                                       # its key removed meanwhile
        self.assertEqual((self.wait(back).state, back.step), ("failed", "credentials"), back.lines)
        self.assertFalse(ran.exists())

    def test_a_decided_launch_whose_decision_is_gone_or_replaced_starts_and_frees_nothing(self):
        for case in ("root moved", "root made again", "decision gone", "decision replaced"):    # made again: its inode may be the old one's
            with self.subTest(case=case):
                first, second = self.tmp / case / "a", self.tmp / case / "b"
                self.assertEqual(self.killed([("s1", first), ("s2", second)], "start", "unlink", "s1/.launching"), -9)   # decided, s2 still marked
                decision, = first.glob(".launch-*")
                if case == "root moved":
                    first.rename(first.with_name("moved"))
                elif case == "root made again":
                    shutil.rmtree(first); first.mkdir()
                elif case == "decision gone":
                    decision.unlink()
                else:
                    decision.unlink(); decision.mkdir()
                self.assertEqual(execution.restore(str(second)), [])
                with self.assertRaises(execution.NameTaken):                             # its record kept
                    execution.reserve([execution.Execution(execution.Plan(name="s2", script="true"), root=str(second))])
                self.assertTrue((second / "s2" / "run.json").is_file())

    def test_a_decided_launch_whose_root_was_copied_back_starts_every_run(self):
        first, second = self.tmp / "a", self.tmp / "b"
        self.assertEqual(self.killed([("s1", first), ("s2", second)], "start", "unlink", "s1/.launching"), -9)
        shutil.copytree(first, self.tmp / "copy"); shutil.rmtree(first); (self.tmp / "copy").rename(first)   # another inode, its decision intact
        back = execution.restore(str(first)) + execution.restore(str(second))
        self.assertEqual(sorted(self.wait(ex).plan.name for ex in back), ["s1", "s2"])

    def test_a_recorded_run_whose_mark_is_of_another_shape_starts_and_frees_nothing(self):
        for n, mark in enumerate(("", "null", "{}", "[]", '{"decision": false, "root": [1, 2]}', '{"decision": "/x/.launch-0", "token": "0"}')):
            with self.subTest(mark=mark):
                root = self.tmp / f"shape{n}"
                self.assertEqual(self.killed([("s1", root), ("s2", root)], "start", "write_whole", "s2/run.json"), -9)    # before its decision
                (root / "s1" / ".launching").write_text(mark)
                self.assertEqual(execution.restore(str(root)), [])
                with self.assertRaises(execution.NameTaken):
                    execution.reserve([execution.Execution(execution.Plan(name="s1", script="true"), root=str(root))])
                self.assertTrue((root / "s1" / "run.json").is_file())

    def test_a_link_or_a_legacy_mark_beside_a_new_one_frees_nothing(self):
        for case in ("decision a link", "legacy beside a malformed mark"):
            with self.subTest(case=case):
                root = self.tmp / case
                self.assertEqual(self.killed([("s1", root), ("s2", root)], "start", "write_whole", "s2/run.json"), -9)    # preparing
                if case == "decision a link":
                    decision, = root.glob(".launch-*")
                    decision.rename(root / "copy"); decision.symlink_to(root / "copy")            # what it says, through a link
                    kept = root / "s1" / "run.json"
                else:
                    (root / "s1" / "run.json").unlink(); (root / "s1" / ".launching").write_text("null"); (root / "s1" / ".reserved").write_text("")
                    kept = root / "s1" / ".launching"
                with self.assertRaises(execution.NameTaken):
                    execution.reserve([execution.Execution(execution.Plan(name="s1", script="true"), root=str(root))])
                self.assertTrue(kept.is_file())

    ROLLBACK = ("import errno, os, signal, sys\n"
                "sys.path.insert(0, sys.argv[1]); from nullius import execution\n"
                "write = execution.ondisk.write_whole\n"
                "def full(path, *a, **k):\n"
                "    if path.endswith('s2/run.json'): raise OSError(errno.ENOSPC, 'No space left on device')\n"
                "    return write(path, *a, **k)\n"
                "execution.ondisk.write_whole = full\n"
                "scandir, unlink = os.scandir, os.unlink\n"
                "class MarkFirst(list):\n"
                "    def __enter__(self): return self\n"
                "    def __exit__(self, *a): pass\n"
                "def ordered(*a):\n"
                "    with scandir(*a) as it: return MarkFirst(sorted(it, key=lambda e: e.name != '.launching'))\n"
                "def killed(*a, **k):\n"
                "    unlink(*a, **k); os.kill(os.getpid(), signal.SIGKILL)\n"
                "os.scandir, os.unlink = ordered, killed\n"
                "execution.start_all([execution.Execution(execution.Plan(name=n, script='true'), root=sys.argv[2]) for n in ('s1', 's2')])\n")

    def test_a_rollback_killed_after_its_first_removal_starts_nothing(self):
        root = self.tmp / "runs"
        app = str(Path(execution.__file__).resolve().parents[1])
        self.assertEqual(subprocess.run([sys.executable, "-c", self.ROLLBACK, app, str(root)], timeout=60).returncode, -9)
        self.assertEqual(execution.restore(str(root)), [])
        again = [execution.Execution(execution.Plan(name=n, script="true"), root=str(root)) for n in ("s1", "s2")]
        self.assertEqual([self.wait(ex).state for ex in execution.start_all(again)], ["done", "done"])

    def test_a_rollback_that_cannot_remove_a_record_keeps_the_launch_preparing(self):
        root = self.tmp / "runs"
        runs = [execution.Execution(execution.Plan(name=n, script="true"), root=str(root)) for n in ("s1", "s2")]
        write, unlink = execution.ondisk.write_whole, os.unlink
        def full(path, data, mode=None):
            if path == str(root / "s2" / "run.json"):
                raise OSError(28, "No space left on device")
            return write(path, data, mode)
        def refused(path, *a, **k):
            if os.path.basename(path) == "run.json":                                 # s1's record cannot go, however it is named
                raise PermissionError(13, "Permission denied")
            return unlink(path, *a, **k)
        with patch.object(execution.ondisk, "write_whole", full), patch.object(execution.os, "unlink", refused), self.assertRaises(OSError):
            execution.start_all(runs)
        self.assertEqual(execution.restore(str(root)), [])
        again = [execution.Execution(execution.Plan(name=n, script="true"), root=str(root)) for n in ("s1", "s2")]
        self.assertEqual([self.wait(ex).state for ex in execution.start_all(again)], ["done", "done"])   # its decision kept: s1 is free

    def test_a_root_through_a_link_and_dotdot_and_an_empty_launch(self):
        (self.tmp / "a" / "b").mkdir(parents=True); (self.tmp / "link").symlink_to(self.tmp / "a" / "b")
        root = str(self.tmp / "link" / ".." / "runs")
        runs = [execution.Execution(execution.Plan(name=n, script="true"), root=root) for n in ("s1", "s2")]
        self.assertEqual([self.wait(ex).state for ex in execution.start_all(runs)], ["done", "done"])
        self.assertEqual(execution.start_all([]), [])


class DockerHere(Base):
    """A Harbor run here asks docker first, as a run on a host does - and
    so does the standard on its container backend - and starts nothing when it
    is missing or does not answer: with Docker Desktop quit, /usr/bin/docker
    is still on the PATH. The standard's local backend asks nothing of docker,
    and a restored run is not asked again."""

    def setUp(self):
        super().setUp()
        mock.patch.stopall()                                       # the real check, against a docker of the test's own
        self.bin = self.tmp / "bin"; self.bin.mkdir()
        path = mock.patch.dict(os.environ, {"PATH": f"{self.bin}{os.pathsep}/usr/bin{os.pathsep}/bin", "HOME": str(self.tmp)})
        path.start(); self.addCleanup(path.stop)
        self.enterContext(mock.patch.object(execution.container, "DOCKER", "docker"))     # the docker of the test's own, wherever podman is

    def docker(self, body):
        (self.bin / "docker").write_text("#!/bin/sh\n" + body + "\n"); (self.bin / "docker").chmod(0o755)

    def start(self, plan):
        return self.wait(execution.Execution(plan, root=str(self.tmp / "runs"), key="k" * 20, url="").start())

    def test_no_docker_here_stops_a_harbor_run_before_it_starts(self):
        only = self.tmp / "only"; only.mkdir(); (only / "bash").symlink_to(shutil.which("bash"))
        with mock.patch.dict(os.environ, {"PATH": str(only)}):                     # bash and nothing else: the check is all that runs
            ex = self.start(execution.Plan(name="r", script='"$NULLIUS_HARBOR" run'))
        self.assertEqual((ex.state, ex.step, ex.error), ("failed", "docker", "docker is not on this machine; a Harbor run needs it"))
        self.assertFalse((self.tmp / "runs" / "r" / "run-run.sh").exists())          # no part written, none started

    def test_the_standards_docker_backend_asks_its_own_engine(self):
        asked = []
        sh = lambda cmd, timeout: asked.append(cmd) or (0, "@down\nError: no storage\n")
        why = execution.docker_here(sh, "this recipe runs its units in containers", "podman")
        self.assertIn("podman ps", asked[0])
        self.assertEqual(why, "podman is on this machine but does not answer (podman ps failed): Error: no storage")

    def test_a_docker_that_does_not_answer_stops_it_too_and_says_why(self):
        self.docker('echo "The command \'docker\' could not be found in this WSL 2 distro." >&2; exit 1')
        ex = self.start(execution.Plan(name="r", script='"$NULLIUS_HARBOR" run'))
        self.assertEqual((ex.state, ex.step), ("failed", "docker"))
        self.assertIn("docker ps failed", ex.error); self.assertIn("could not be found in this WSL 2 distro", ex.error)
        self.assertFalse((self.tmp / "runs" / "r" / "run-run.sh").exists())

    def test_a_docker_that_answers_lets_the_run_go(self):
        self.docker("exit 0")
        ex = self.start(execution.Plan(name="r", script="echo ran"))
        self.assertEqual((ex.state, ex.error), ("done", None), ex.lines)

    def test_the_standard_on_its_docker_backend_asks_too_and_off_it_does_not(self):
        self.docker("echo asked >> " + shlex.quote(str(self.tmp / "asked")) + "; exit 1")
        parts = [{"id": "run", "label": "run", "script": "true"}]
        ex = self.start(execution.Plan(name="std", script="", parts=parts, runner="standard", docker=True, keyless=True))
        self.assertEqual((ex.state, ex.step), ("failed", "docker"))
        self.assertTrue(ex.error.startswith("docker is on this machine but does not answer"), ex.error)
        self.assertFalse((self.tmp / "runs" / "std" / "run-run.launch").exists())
        (self.tmp / "asked").unlink()
        ex = self.start(execution.Plan(name="std-local", script="", parts=parts, runner="standard", keyless=True))   # the local backend: no containers
        self.assertNotEqual(ex.step, "docker", ex.lines)
        self.assertFalse((self.tmp / "asked").exists())


class Parts(Base):
    """Agents run one after another (the builder orders them, controls first);
    a failure with more to come pauses for a decision; trials that end are
    said as the feed says them."""
    PARTS = [{"id": "nop", "label": "nop run", "script": "echo nop"}, {"id": "oracle", "label": "oracle run", "script": "echo oracle; exit 3"},
             {"id": "custom-0", "label": "my_agent run", "script": "echo custom"}]

    def test_a_failure_pauses_and_continue_goes_on(self):
        ex = execution.Execution(execution.Plan(name="r", script="", parts=self.PARTS), root=str(self.tmp)).start()
        self.until_recorded(ex, "paused"); self.assertEqual(ex.state, "paused")
        self.assertIn("oracle run exited 3", ex.question); self.assertIn("my_agent run", ex.question)
        self.assertFalse((self.tmp / "r" / "run-custom-0.log").exists())                                   # the third waits
        ex.continue_(); self.wait(ex)
        self.assertEqual((ex.state, ex.exit_code), ("done", 0)); self.assertIn("custom", (self.tmp / "r" / "run-custom-0.log").read_text())
        self.assertIn("— continuing with my_agent run", ex.lines)

    def test_stop_while_paused_ends_the_run(self):
        ex = execution.Execution(execution.Plan(name="r", script="", parts=self.PARTS), root=str(self.tmp)).start()
        self.until(ex, "paused"); ex.stop(); self.wait(ex)
        self.assertEqual(ex.state, "stopped"); self.assertFalse((self.tmp / "r" / "run-custom-0.log").exists())

    def test_a_last_part_failing_is_a_failed_run_with_no_question(self):
        parts = [dict(self.PARTS[0]), {"id": "last", "label": "last", "script": "exit 4"}]
        ex = self.wait(execution.Execution(execution.Plan(name="r", script="", parts=parts), root=str(self.tmp)).start())
        self.assertEqual((ex.state, ex.exit_code, ex.question), ("failed", 4, None))

    def test_job_stages_count_only_its_units_and_install_after_restart(self):
        from nullius import progress
        names = ["nop", "oracle", "codex", "goose"]
        plan = execution.Plan(name="four", script="", runner="standard",
                              parts=[{"id": n, "label": n, "script": "true"} for n in names],
                              jobs=[{"name": "four-" + n, "agent": n} for n in names])
        ex = execution.Execution(plan, root=str(self.tmp))
        ex.log(progress.line("plan", stages="connect,app"))
        ex.log(progress.line("connect", "done", seconds=1))
        ex.log(progress.line("app", "cached"))
        # A queued job has only shared preparation, not the current part's units.
        for name in names:
            with self.subTest(name=name):
                self.assertIsNone(ex.stages("four-" + name)["units"])
                reporter = progress.Reporter(os.path.join(ex.jobs, "four-" + name))
                events = [("plan", None, {"stages": "image,install,units"}), ("image", "cached", {})]
                if name in ("codex", "goose"):
                    events.append(("install", "cached", {"agent": name}))
                events += [("units", "start", {"n": 8, "noun": "tasks"})]
                events += [("unit", "done", {"outcome": "passed"}) for _ in range(8)]
                for stage, state, fields in events:
                    reporter.emit(stage, state, **fields)
                    ex.log(progress.line(stage, state, **fields))
                ex.ends[name] = {"rc": 0, "at": time.time(), "label": name}
        ex.state, ex.part, ex.launched = "failed", 4, "goose"
        ex._save()
        back = execution.Execution(plan, root=str(self.tmp), record=json.loads(Path(ex.dir, "run.json").read_text()))
        self.assertEqual(back.stages()["units"]["n"], 32)
        for name in names:
            got = back.stages("four-" + name)
            self.assertEqual((got["units"]["n"], got["units"]["done"]), (8, 8))
            self.assertEqual([s["label"] for s in got["stages"] if s["stage"] == "install"],
                             ["Install " + name] if name in ("codex", "goose") else [])
            self.assertEqual(got["stages"][-1]["state"], "done")  # another part's failure does not fail this job
            self.assertEqual([s["key"] for s in got["stages"]][:2], ["connect", "app"])
        self.assertIsNone(back.stages("../outside")["units"])

    def test_each_agent_s_job_ends_as_its_own_part_did(self):
        """An agent that finished is done though a later one failed: its page
        and its row say its own result, and the run's error names the part."""
        parts = [dict(self.PARTS[0]), {"id": "last", "label": "last run", "script": "exit 3"}]
        jobs = [{"name": "r-nop", "agent": "nop"}, {"name": "r-last", "agent": "last"}, {"name": "r-never", "agent": "never"}]
        ex = execution.Execution(execution.Plan(name="r", script="", parts=parts, jobs=jobs), root=str(self.tmp))
        execution.EXECUTIONS[ex.id] = ex
        self.wait(ex.start())
        self.assertEqual((ex.state, ex.error), ("failed", "last run exited 3"))
        self.assertEqual(ex.job_state("r-nop")[0], "done"); self.assertEqual(ex.job_state("r-last")[0], "failed")
        self.assertEqual(ex.job_state("r-never")[0], "failed")                                           # no part of its own ran: the run's
        back = execution.Execution(execution.Plan(name="r", script="", parts=parts, jobs=jobs), root=str(self.tmp),
                                   record=json.loads((self.tmp / "r" / "run.json").read_text()))
        self.assertEqual(back.job_state("r-nop")[0], "done")                                              # a restart reads it back
        harbor = execution.Execution(execution.Plan(name="h", script="", parts=parts, jobs=[{"name": "h-nop", "agent": "nop-arg"}]), root=str(self.tmp))
        self.assertEqual(harbor.part_for("h-nop"), "nop")                                                 # a Harbor job: by its name

    def test_trials_are_said_as_the_feed_says_them(self):
        job = self.tmp / "r" / "jobs" / "r-nop"; job.mkdir(parents=True)
        (job / "events.jsonl").write_text('{"event":"job.start","job":"r-nop"}\n{"event":"trial.end","trial":"t1__abc","task":"tau3-bench__tau3-airline-0","agent":"nop","outcome":"unresolved","reward":0.0,"durations":{"env_setup":7.8,"agent_run":3.3,"verify":80.5}}\n{"event":"trial.end","trial":"t2__def","task":"tau3-bench__tau3-retail-0","agent":"nop","outcome":"resolved","reward":1.0,"durations":{"agent_run":3}}\n')
        ex = self.wait(execution.Execution(execution.Plan(name="r", script="true"), root=str(self.tmp)).start())
        said = [l for l in ex.lines if "tau3-bench__" in l]
        self.assertEqual(said, ["  ✕ r-nop · tau3-bench__tau3-airline-0 · unresolved · reward 0.0 · 1m 32s", "  ✓ r-nop · tau3-bench__tau3-retail-0 · resolved · reward 1.0 · 3s"])
        ex._trial_lines(); self.assertEqual(len([l for l in ex.lines if "tau3-bench__" in l]), 2)                 # said once


class Transport(unittest.TestCase):
    def test_bytes_that_are_not_utf_8_never_end_a_run(self):
        """What a target prints is read as UTF-8, a byte that is not one read
        as U+FFFD: a run is never failed by how its output was spelt."""
        rc, out = execution.subprocess_run(["bash", "-c", "printf 'a\\x81b\\xe2\\x94'"])
        self.assertEqual((rc, out), (0, "a\ufffdb\ufffd"))

    def test_input_past_the_pipes_buffer_lands_whole_while_a_stop_is_watched(self):
        rc, out = execution.subprocess_run(["bash", "-c", "sleep 1; wc -c"], 20, stdin="x" * 500_000, stop=threading.Event())
        self.assertEqual((rc, out.strip()), (0, "500000"))

    def test_a_stop_ends_a_command_still_reading_its_input(self):
        stop = threading.Event()
        threading.Timer(0.5, stop.set).start()
        started = time.monotonic()
        rc, out = execution.subprocess_run(["bash", "-c", "sleep 30"], 60, stdin="x" * 500_000, stop=stop)
        self.assertEqual((rc, out), (130, "stopped"))
        self.assertLess(time.monotonic() - started, 10)

    def test_a_command_that_never_answers_times_out(self):
        rc, out = execution.subprocess_run(["bash", "-c", "sleep 30"], 1, stdin="x" * 500_000, stop=threading.Event())
        self.assertEqual((rc, out), (124, "no answer within 1 s"))


class SshWarnsAtEveryConnection(LocalHost):
    """OpenSSH 10 warns on stderr at every connection to a host without a
    post-quantum key exchange: three lines, 222 bytes with their \\r\\n,
    ahead of whatever the command prints. A part's log is read on from where
    the last look ended, by the log's own bytes: the warning is no part of
    it, so it moves nothing, and a look never starts inside a character.
    """
    TABLE = "━" * 40
    LINES = ["Downloading litellm (35.1MiB)", " Downloaded botocore", f"  20/20 Mean: 0.000 {TABLE} 0:00:08", "┃ Trials ┃ Exceptions ┃", "done"]

    def setUp(self):
        super().setUp()
        (self.home / "pq").write_text("")

    def script(self, gate=None):
        said = [f"echo {shlex.quote(l)}; sleep 0.2" for l in self.LINES[:-1]]
        wait = [f"while [ ! -e {gate} ]; do sleep 0.02; done"] if gate else []
        return "; ".join(said + wait + [f"echo {self.LINES[-1]}"])

    def part_lines(self, ex):
        """The part's own lines, in order: what Nullius says between them (a Stop asked for, the part's end) left out."""
        i = ex.lines.index(self.LINES[0])
        return [l for l in ex.lines[i:] if not l.startswith(("— ", "✓ ", "✕ ", "× "))]

    def test_a_followed_part_s_log_arrives_whole(self):
        ex = self.wait(execution.Execution(self.plan([{"id": "a", "label": "a run", "script": self.script()}]), root=str(self.tmp)).start(), 30)
        self.assertEqual((ex.state, ex.exit_code), ("done", 0), ex.lines)
        self.assertEqual(self.part_lines(ex), self.LINES)
        self.assertNotIn("post-quantum", "\n".join(ex.lines))

    def test_the_rest_of_the_log_a_stop_reads_arrives_whole(self):
        execution.SYNC_EVERY = 60                          # one look while it runs, then the Stop reads the rest
        gate = self.tmp / "gate"; self.addCleanup(lambda: gate.exists() or gate.write_text(""))
        ex = execution.Execution(self.plan([{"id": "a", "label": "a", "script": self.script(gate)}, {"id": "b", "label": "b", "script": "true"}]),
                                 root=str(self.tmp), key="k" * 20)
        looked, real = threading.Event(), ex._sh
        def sh(command, timeout=600.0, stdin=None):
            out = real(command, timeout, stdin)
            if "__nullius__" in command and out[0] == 0:
                looked.set()                                # the run has looked at the part while it ran
            return out
        ex._sh = sh
        execution.EXECUTIONS[ex.id] = ex
        ex.start()
        self.assertTrue(looked.wait(20), ex.lines)
        gate.write_text("")
        for _ in range(500):                               # a ends by itself, before the run looks again
            if (self.on_host() / "run-a.exit").exists() and (self.on_host() / "run-a.exit").read_text().strip():
                break
            time.sleep(0.02)
        self.assertEqual((self.on_host() / "run-a.exit").read_text().strip(), "0")
        ex.stop(); self.wait(ex, 20)
        self.assertEqual((ex.state, ex.exit_code), ("stopped", 0), ex.lines)
        self.assertEqual(self.part_lines(ex), self.LINES)


class KeyCutShort(LocalHost):
    """The launcher reads the key and the endpoint from its stdin, and an end
    line after them. A stdin cut short - Nullius killed as it sent them, an
    ssh dropped - is never taken for an empty key or endpoint: the launcher
    starts nothing and says so, and the run fails at that part. Here and on
    a host alike."""
    KEY, URL = "sk-cut-0123456789abcdef", "http://127.0.0.1:8000/v1"

    def wait(self, ex, seconds=60):                                   # a host run packs and copies the backend first: slow under load
        return super().wait(ex, seconds)

    def shm_name(self, base):
        """A run name of its own: the licence folder is /dev/shm/nullius-<name>, shared by every process on the machine."""
        name = f"{base}-{self.tmp.name.rsplit('-', 1)[-1]}"
        self.addCleanup(shutil.rmtree, f"/dev/shm/nullius-{name}", True)
        return name

    def cut_to(self, keep):
        """The command runner, the launcher's stdin cut to what ``keep`` leaves of it."""
        def run(argv, timeout=600.0, stdin=None):
            if "setsid nohup" in argv[-1]:
                stdin = keep(stdin)
            return execution.subprocess_run(argv, timeout, stdin)
        return run

    def test_a_launcher_whose_stdin_was_cut_short_starts_nothing(self):
        cuts = {"nothing": lambda s: "", "part of the key": lambda s: s[:5], "the key alone": lambda s: s.split("\n")[0] + "\n",
                "the key and endpoint, no end line": lambda s: "\n".join(s.split("\n")[:2]) + "\n"}
        for target in ("here", "host"):
            for n, (case, keep) in enumerate(cuts.items()):
                with self.subTest(target, cut=case):
                    name = f"{target}-{n}"; root = self.tmp / name; marker = root / "ran"
                    parts = [{"id": "a", "label": "a", "script": f"echo ran > {marker}"}]
                    plan = (execution.Plan(name=name, script="", parts=parts) if target == "here" else self.plan(parts, name))
                    ex = self.wait(execution.Execution(plan, root=str(root), run=self.cut_to(keep), key=self.KEY, url=self.URL).start())
                    self.assertEqual((ex.state, ex.step), ("failed", "run"), ex.lines)
                    self.assertIn("the key and endpoint reached its launcher cut short; nothing was started", ex.error)
                    d = root / name if target == "here" else self.on_host(name)
                    self.assertEqual(sorted(p.name for p in d.iterdir() if p.name.startswith("run-a.")), ["run-a.sh"])   # not claimed, not started
                    self.assertFalse(marker.exists())
                    for f in [*root.rglob("*"), *self.home.rglob("*")]:
                        if f.is_file():
                            self.assertNotIn(self.KEY, f.read_text(errors="replace"), f)
                    self.assertNotIn(self.KEY, "\n".join(ex.lines))

    def test_a_harbor_run_gets_the_agent_keys_and_the_standard_none(self):
        # an agent key reaches the part's environment over the launcher's stdin, here and on a host; it is never
        # inherited, never in a log, and the standard's part gets none
        secret = "cur-0123456789abcdef"
        for target, runners in (("here", ("harbor", "standard")), ("host", ("harbor",))):
            for runner in runners:
                with self.subTest(target, runner=runner):
                    name = f"keys-{target}-{runner}"; root = self.tmp / name; marker = root / "seen"
                    parts = [{"id": "a", "label": "a", "script": f'echo "cursor=${{CURSOR_API_KEY:-none}}" > {marker}; echo "$CURSOR_API_KEY"'}]
                    plan = execution.Plan(name=name, script="", parts=parts) if target == "here" else self.plan(parts, name)
                    plan.runner = runner
                    with patch.dict(os.environ, {"AGENT_KEYS": "CURSOR_API_KEY", "CURSOR_API_KEY": secret}):
                        ex = self.wait(execution.Execution(plan, root=str(root), key=self.KEY, url=self.URL).start())
                    self.assertEqual(ex.state, "done", ex.lines)
                    self.assertEqual(marker.read_text().strip(), f"cursor={secret}" if runner == "harbor" else "cursor=none")
                    self.assertNotIn(secret, "\n".join(ex.lines))

    def test_only_a_standard_run_on_boat_is_handed_the_boat_key(self):
        # the Boat key starts VMs: over stdin to the standard run that uses it, never inherited by any other
        secret = "boat_0123456789abcdef"
        for target, runner, backend in (("here", "standard", "boat"), ("host", "standard", "boat"),
                                        ("here", "standard", "container"), ("here", "harbor", "")):
            with self.subTest(target, runner=runner, backend=backend):
                name = f"boat-{target}-{runner}-{backend or 'none'}"; root = self.tmp / name; marker = root / "seen"
                parts = [{"id": "a", "label": "a", "script": f'echo "boat=${{BOAT_API_KEY:-none}}" > {marker}; echo "$BOAT_API_KEY"'}]
                plan = execution.Plan(name=name, script="", parts=parts) if target == "here" else self.plan(parts, name)
                plan.runner, plan.recipe = runner, ({"backend": backend} if backend else {})
                with patch.dict(os.environ, {"BOAT_API_KEY": secret}):
                    ex = self.wait(execution.Execution(plan, root=str(root), key=self.KEY, url=self.URL).start())
                self.assertEqual(ex.state, "done", ex.lines)
                self.assertEqual(marker.read_text().strip(), f"boat={secret}" if backend == "boat" else "boat=none")
                self.assertNotIn(secret, "\n".join(ex.lines))

    def test_a_judge_on_its_own_provider_is_handed_that_key_alone_and_never_inherits_it(self):
        secret, other = "sk-judge-0123456789abcdef", "sk-other-0123456789abcdef"
        for target in ("here", "host"):
            with self.subTest(target):
                name = f"roles-{target}"; root = self.tmp / name; marker = root / "seen"
                parts = [{"id": "a", "label": "a", "script": f'echo "judge=${{NULLIUS_JUDGE_API_KEY:-none}} ${{NULLIUS_JUDGE_BASE_URL:-none}} '
                                                              f'sim=${{NULLIUS_SIMULATOR_API_KEY:-none}} or=${{OPENROUTER_API_KEY:-none}}" > {marker}; echo "$NULLIUS_JUDGE_API_KEY"'}]
                plan = execution.Plan(name=name, script="", parts=parts) if target == "here" else self.plan(parts, name)
                plan.runner, plan.roles = "standard", {"judge": {"key_var": "OPENROUTER_API_KEY", "url_var": "", "base_url": "https://openrouter.ai/api/v1"}}
                with patch.dict(os.environ, {"OPENROUTER_API_KEY": secret, "NULLIUS_SIMULATOR_API_KEY": other}):
                    ex = self.wait(execution.Execution(plan, root=str(root), key=self.KEY, url=self.URL).start())
                self.assertEqual(ex.state, "done", ex.lines)
                self.assertEqual(marker.read_text().strip(), f"judge={secret} https://openrouter.ai/api/v1 sim=none or=none")
                self.assertNotIn(secret, "\n".join(ex.lines))

    def test_a_standard_run_on_a_host_is_handed_its_benchmarks_licences_and_here_none(self):
        # on a host: the declared names that are set, one stdin line, in the part's environment and never on disk
        # but for the in-memory folder a licence file is written to, which the part's shell removes when it ends;
        # on this machine nothing is sent - the run reads the benchmark's store itself
        from nullius import secrets
        value, blob = "lic-0123456789abcdef", b"FAKE-LICENCE-FILE\n\x00bytes"
        for target in ("here", "host"):
            with self.subTest(target):
                name = self.shm_name(f"lic-{target}"); root = self.tmp / name; seen = root / "seen"
                script = (f'echo "line=${{#NULLIUS_LICENCES}} dir=${{NULLIUS_LICENCE_DIR:-none}}" > {seen}; '
                          f'[ -n "$NULLIUS_LICENCE_DIR" ] && mkdir -p "$NULLIUS_LICENCE_DIR" && echo x > "$NULLIUS_LICENCE_DIR/F"; '
                          f'echo "$NULLIUS_LICENCES" > {root}/line; echo "{value}"')
                parts = [{"id": "a", "label": "a", "script": script}]
                plan = execution.Plan(name=name, script="", parts=parts) if target == "here" else self.plan(parts, name)
                plan.runner = execution.STANDARD
                plan.licences = {"benchmark": "envbench", "names": ["A", "F", "UNSET"]}
                ex = self.wait(execution.Execution(plan, root=str(root), key=self.KEY, url=self.URL,
                                                   licences={"A": value.encode(), "F": blob, "NOT_DECLARED": b"no"}).start())
                self.assertEqual(ex.state, "done", ex.lines)
                said = seen.read_text().strip()
                if target == "here":
                    self.assertEqual(said, "line=0 dir=none")
                    continue
                shm = f"/dev/shm/nullius-{name}"
                self.assertTrue(said.startswith("line=") and said.endswith(f"dir={shm}"), said)
                self.assertEqual(secrets.unpack((root / "line").read_text().strip()), {"A": value.encode(), "F": blob})
                self.assertFalse(os.path.exists(shm))                                   # removed when the part ended
                self.assertNotIn(value, "\n".join(ex.lines))                            # redacted from the log the page shows
                self.assertNotIn(value, (root / name / "nullius.log").read_text())
                self.assertNotIn(blob.decode(errors="replace"), (root / name / "run.json").read_text())

    def test_a_stopped_run_on_a_host_leaves_no_licence_file_behind(self):
        name = self.shm_name("lic-stop"); root = self.tmp / name; ready = root / "ready"
        script = f'mkdir -p "$NULLIUS_LICENCE_DIR" && echo x > "$NULLIUS_LICENCE_DIR/F"; touch {ready}; sleep 30'
        plan = self.plan([{"id": "a", "label": "a", "script": script}], name)
        plan.runner, plan.licences = execution.STANDARD, {"benchmark": "envbench", "names": ["F"]}
        ex = execution.Execution(plan, root=str(root), key=self.KEY, url=self.URL, licences={"F": b"FAKE-LICENCE-FILE"}).start()
        for _ in range(3000):                                              # 60 s: the part starts after the backend is copied
            if ready.exists():
                break
            time.sleep(0.02)
        self.assertTrue(ready.exists(), "the part never started")
        self.assertTrue(os.path.exists(f"/dev/shm/nullius-{name}/F"))
        ex.stop()
        self.wait(ex)
        self.assertEqual((ex.state, ex.exit_code), ("stopped", 130), ex.lines)   # killed, not a part that ran out its sleep
        self.assertFalse(os.path.exists(f"/dev/shm/nullius-{name}"))

    def test_a_launch_the_host_never_answered_is_asked_once_more_and_starts_once(self):
        # the first launcher is lost on the way (an ssh that stalls); the second finds no claim and starts the part.
        # A launcher that did run before its answer was lost leaves the claim: the second says @claimed instead.
        for first_ran in (False, True):
            with self.subTest(first_ran=first_ran):
                name = f"stall-{int(first_ran)}"; root = self.tmp / name; marker = root / "ran"
                launches = []
                def run(argv, timeout=600.0, stdin=None):
                    if "setsid nohup" in argv[-1]:
                        launches.append(1)
                        if len(launches) == 1:
                            if first_ran:
                                execution.subprocess_run(argv, timeout, stdin)
                            return 124, f"no answer within {int(timeout)} s"
                    return execution.subprocess_run(argv, timeout, stdin)
                parts = [{"id": "a", "label": "a", "script": f"echo ran >> {marker}"}]
                ex = self.wait(execution.Execution(self.plan(parts, name), root=str(root), run=run, key=self.KEY, url=self.URL).start())
                self.assertEqual(ex.state, "done", ex.lines)
                self.assertEqual(len(launches), 2)
                self.assertTrue(any("did not answer the launch within 60 s; asking once more" in l for l in ex.lines))
                self.assertEqual(marker.read_text(), "ran\n")                                     # started once, whoever started it

    def test_a_launch_never_answered_twice_fails_saying_so(self):
        def run(argv, timeout=600.0, stdin=None):
            if "setsid nohup" in argv[-1]:
                return 124, f"no answer within {int(timeout)} s"
            return execution.subprocess_run(argv, timeout, stdin)
        ex = self.wait(execution.Execution(self.plan([{"id": "a", "label": "a", "script": "true"}], "stall-twice"),
                                           root=str(self.tmp / "stall-twice"), run=run, key=self.KEY, url=self.URL).start())
        self.assertEqual((ex.state, ex.step), ("failed", "run"))
        self.assertIn("did not answer the launch, twice, within 60 s each; nothing is known to have started there", ex.error)

    def test_a_key_or_endpoint_with_a_line_break_is_refused_for_what_it_is(self):
        """A line break the launcher's lines cannot carry - possible only from
        the process environment, since the Settings file refuses one - is
        refused before anything is sent, naming the variable and never the
        value; a restored run refuses it before it launches a part. Never
        taken for a stdin cut short."""
        secret = "0123456789secret"
        for target in ("here", "host"):
            for which, var in (("key", "MODEL_API_KEY"), ("url", "MODEL_API_URL")):
                for brk in ("\n", "\r", "\r\n"):
                    for start in ("fresh", "restored"):
                        with self.subTest(target, var=var, brk=repr(brk), start=start):
                            name = f"{target}-{which}-{len(brk)}{brk == chr(13)}-{start}"; root = self.tmp / name; marker = root / "ran"
                            key, url = (f"sk-{brk}{secret}", self.URL) if which == "key" else (self.KEY, f"http://127.0.0.1:8000{brk}/v1{secret}")
                            parts = [{"id": "a", "label": "a", "script": f"echo ran > {marker}"}]
                            plan = (execution.Plan(name=name, script="", parts=parts) if target == "here" else self.plan(parts, name))
                            sent = []
                            def run(argv, timeout=600.0, stdin=None, sent=sent):
                                sent.append(argv[-1])
                                return execution.subprocess_run(argv, timeout, stdin)
                            if start == "fresh":
                                ex = self.wait(execution.Execution(plan, root=str(root), run=run, key=key, url=url).start())
                                self.assertEqual(sent, [])                                          # nothing sent, nothing asked
                            else:
                                # a record of a part about to be launched, restored with that key or endpoint
                                execution.Execution(plan, root=str(root), key=self.KEY, url=self.URL, record={"state": "running", "part": 0})._save()
                                execution.EXECUTIONS.clear()
                                back = execution.restore(str(root), run=run, key=key, url=url)
                                self.assertEqual(len(back), 1); ex = self.wait(back[0])
                                self.assertFalse(any("setsid nohup" in c for c in sent))             # the launcher never asked
                            self.assertEqual((ex.state, ex.step), ("failed", "credentials"), ex.lines)
                            self.assertTrue(ex.error.startswith(f"{var} holds a line break; "), ex.error)
                            self.assertNotIn("cut short", ex.error)
                            d = root / name if target == "here" else self.on_host(name)
                            self.assertFalse(d.exists() and any(p.name.startswith("run-a.") and p.name != "run-a.sh" for p in d.iterdir()))   # not claimed, not started
                            self.assertFalse(marker.exists())
                            self.assertNotIn(secret, "\n".join(ex.lines))
                            for f in root.rglob("*"):
                                if f.is_file():
                                    self.assertNotIn(secret, f.read_text(errors="replace"), f)

    def test_the_whole_message_starts_the_part_with_its_key_and_endpoint(self):
        for target in ("here", "host"):
            with self.subTest(target):
                parts = [{"id": "a", "label": "a", "script": 'echo "key=${#API_TOKEN} url=$API_URL"'}]
                plan = execution.Plan(name=target, script="", parts=parts) if target == "here" else self.plan(parts, target)
                ex = self.wait(execution.Execution(plan, root=str(self.tmp / "runs"), key=self.KEY, url=self.URL).start())
                self.assertEqual((ex.state, ex.error), ("done", None), ex.lines)
                self.assertIn(f"key={len(self.KEY)} url={self.URL}", ex.lines)

    def test_nullius_gone_as_it_sent_the_key_leaves_the_part_to_the_restart(self):
        """Nullius killed before the key reached the launcher: the launcher
        starts nothing, so the restart finds nothing there and starts the
        part itself, once, with the key."""
        marker = self.tmp / "ran"
        parts = [{"id": "a", "label": "a", "script": f'echo "key=${{#API_TOKEN}}" >> {marker}'}]
        ex = execution.Execution(execution.Plan(name="r", script="", parts=parts), root=str(self.tmp / "runs"), key=self.KEY, url=self.URL)
        real = ex._sh
        def sh(command, timeout=600.0, stdin=None):
            if "setsid nohup" not in command:
                return real(command, timeout, stdin)
            real(command, timeout, "")                                     # what reached the launcher before Nullius went
            ex._save = lambda: None; ex.log = lambda line: None
            raise RuntimeError("Nullius is gone")
        ex._sh = sh
        self.wait(ex.start())
        execution.EXECUTIONS.clear()
        back = execution.restore(str(self.tmp / "runs"), key=self.KEY, url=self.URL)
        self.assertEqual(len(back), 1); again = self.wait(back[0])
        self.assertEqual((again.state, again.error), ("done", None), again.lines)
        self.assertEqual(marker.read_text(), f"key={len(self.KEY)}\n")                  # ran once, with its key


class NameOnHost(LocalHost):
    """A run's name is its directory on the target. Here the route refuses a
    name already taken; on a host the run itself asks, before it sends
    anything - a leftover directory of the same name would otherwise read as
    this run's parts, started already."""

    def leftover(self):
        d = self.on_host(); d.mkdir(parents=True)
        for name, text in (("run-a.sh", "echo old\n"), ("run-a.launch", ""), ("run-a.pid", "999999\n"), ("run-a.log", "old\n"), ("run-a.exit", "0\n")):
            (d / name).write_text(text)
        return d, sorted(p.name for p in d.iterdir())

    def test_a_new_run_whose_directory_is_on_the_host_already_is_refused_before_anything_is_sent(self):
        d, was = self.leftover()
        ex = self.wait(execution.Execution(self.plan([{"id": "a", "label": "a", "script": f"echo new > {self.tmp / 'ran'}"}]),
                                           root=str(self.tmp / "runs"), key="k" * 20).start())
        self.assertEqual((ex.state, ex.error), ("failed", "a run named r exists already on bench; press Run again for a new name"), ex.lines)
        self.assertEqual(sorted(p.name for p in d.iterdir()), was)                 # nothing sent, nothing started
        self.assertFalse((self.tmp / "ran").exists())
        self.assertEqual(execution.name_taken("r"), "a run named r exists already; press Run again for a new name")   # the route's words

    def restored(self, ran, folder, state="preparing", checked=True, **env):
        """A run of one part recorded as Nullius left it before sending the part, restored: its record
        ``checked`` (None: from before the field), its host folder made or not, the key ``env`` holds."""
        plan = self.plan([{"id": "a", "label": "a", "script": f': "$NULLIUS_HARBOR"; echo a-out; echo ran >> {ran}'}])
        plan.key_var, plan.url_var, plan.model = "TEST_RUN_KEY", "", "m"
        ex = execution.Execution(plan, root=str(self.tmp / "runs"), key="k" * 20)
        ex.state, ex.checked, ex.launched = state, checked, "a" if state == "running" else ""
        ex._save()
        if checked is None:
            rec = json.loads((Path(ex.dir) / "run.json").read_text()); del rec["checked"]
            (Path(ex.dir) / "run.json").write_text(json.dumps(rec))
        if folder:
            self.on_host().mkdir(parents=True)
            (self.on_host() / "run.sh").write_text("echo other\n"); (self.on_host() / "run-other.log").write_text("other\n")
        execution.EXECUTIONS.clear()
        with patch.dict(os.environ, env):
            back, = execution.restore(str(self.tmp / "runs"))
            return self.wait(back)

    def test_a_restored_run_never_writes_into_a_host_folder_it_cannot_prove_its_own(self):
        for state, checked in (("preparing", True), ("preparing", None), ("preparing", False), ("running", True)):
            with self.subTest(state=state, checked=checked):
                self.setUp()
                ran = self.tmp / "ran"
                back = self.restored(ran, True, state, checked, TEST_RUN_KEY="k" * 20)
                self.assertEqual((back.state, back.step, back.error),
                                 ("failed", "name", "cannot confirm the host folder belongs to this run; delete it and launch again"), back.lines)
                self.assertEqual(sorted(p.name for p in self.on_host().iterdir()), ["run-other.log", "run.sh"])
                self.assertEqual((self.on_host() / "run.sh").read_text(), "echo other\n")
                self.assertFalse(ran.exists())
                self.assertEqual(execution.deletion(["r"], str(self.tmp / "ws"), str(self.tmp / "runs"))["hosts"], {})   # nor removes it

    def test_a_restored_run_that_sent_no_part_is_checked_as_a_fresh_one(self):
        for state, checked in (("preparing", True), ("preparing", None), ("running", True)):
            with self.subTest(state=state, checked=checked):
                self.setUp()
                ran = self.tmp / "ran"
                back = self.restored(ran, False, state, checked)                     # its key removed meanwhile
                self.assertEqual((back.state, back.step), ("failed", "credentials"), back.lines)
                self.assertFalse(ran.exists())
                back = self.restored(ran, False, state, checked, TEST_RUN_KEY="k" * 20)
                self.assertEqual((back.state, back.error), ("done", None), back.lines)
                self.assertEqual(ran.read_text(), "ran\n")

    def test_a_run_gone_before_its_name_was_checked_is_refused_a_leftover_directory(self):
        d, was = self.leftover()
        ex = execution.Execution(self.plan([{"id": "a", "label": "a", "script": f"echo new > {self.tmp / 'ran'}"}]), root=str(self.tmp / "runs"), key="k" * 20)
        ex.step = "connect"                                                        # saved, and Nullius gone before the host was asked
        ex._save()
        execution.EXECUTIONS.clear()
        back, = execution.restore(str(self.tmp / "runs"), key="k" * 20)
        self.assertEqual((self.wait(back).state, back.step), ("failed", "name"), back.lines)
        self.assertEqual(sorted(p.name for p in d.iterdir()), was)                 # the leftover's part neither adopted nor overwritten
        self.assertFalse((self.tmp / "ran").exists())


class Recipe(Base):
    def test_the_recipe_is_part_of_the_record_and_survives_a_restart(self):
        """What the builder posted, kept beside the script so the run can be
        opened again as a recipe; a plan from before has none."""
        recipe = {"version": 1, "harness": "harbor", "tasks": "", "customAgents": ["my_agent:MyAgent"], "agents": ["custom-0", "tau3-llm-agent"]}
        ex = self.wait(execution.Execution(execution.Plan(name="fin", script="true", recipe=recipe), root=str(self.tmp)).start())
        execution.EXECUTIONS.clear()
        execution.restore(str(self.tmp))
        self.assertEqual(execution.EXECUTIONS[ex.id].plan.recipe, recipe)
        self.assertEqual(execution.Plan.from_dict({"name": "old", "script": "true"}).recipe, {})
        # a record from when a plan could name an installed Harbor release still loads
        old = execution.Plan.from_dict({"name": "old", "script": "true", "harbor_version": "0.22.0", "wheels": ["/w.whl"], "requires_python": ">=3.12"})
        self.assertEqual((old.name, old.runner), ("old", "harbor"))
        pin = {"kind": "release", "version": "0.24.0", "extras": []}
        back = execution.Plan.from_dict(execution.Plan(name="p", script="true", harbor_pin=pin).to_dict())
        self.assertEqual(back.harbor_pin, pin)
        self.assertEqual(execution.Plan.from_dict({"name": "old", "script": "true", "host": None}).harbor_pin, {})   # from before the pin: harbor on PATH


class Refused(Base):
    """A run refused before it starts leaves a job that was never written:
    the run names why - from the job's folder, where the standard's cli says
    so, or from its own failure before any part was launched - and the runs
    page reads it as refused, never as a job elsewhere."""

    def plan(self):
        return execution.Plan(name="std-r", script="", runner="standard", jobs=[{"name": "std-r"}],
                              parts=[{"id": "ref", "label": "Reference", "script": "true"}])

    def test_the_cli_s_refusal_in_the_job_folder_is_the_reason(self):
        from nullius import progress
        ex = execution.Execution(self.plan(), root=str(self.tmp / "runs"), record={"id": "r", "state": "failed", "launched": "ref",
                                                                                  "ends": {"ref": {"rc": 2, "at": 1.0, "label": "Reference"}}})
        self.assertIsNone(ex.refused("std-r"))                                       # it ran, and its job is not here: not a refusal
        progress.Reporter(os.path.join(ex.jobs, "std-r")).emit("refused", detail="the container backend: no Node build pinned")
        self.assertEqual(ex.refused("std-r"), "the container backend: no Node build pinned")
        self.assertEqual(sorted(os.listdir(os.path.join(ex.jobs, "std-r"))), ["progress.jsonl"])   # kept, and nothing reads it as a job

    def test_a_run_that_failed_before_any_part_was_refused(self):
        ex = execution.Execution(self.plan(), root=str(self.tmp / "runs"), key="", env={})
        ex.plan.key_var = "OPENAI_API_KEY"
        ex._main()
        self.assertEqual((ex.state, ex.step), ("failed", "credentials"))
        self.assertIn("is not set in Settings", ex.refused("std-r"))
        alive = execution.Execution(self.plan(), root=str(self.tmp / "runs2"), record={"id": "a", "state": "running"})
        self.assertIsNone(alive.refused("std-r"))                                    # still going: nothing to say yet


class RetriedOnHost(unittest.TestCase):
    """A host's retry moved a trial into retried/ and wrote it again; the copy
    here, taken without deleting, keeps the earlier try's files under the trial."""

    def test_the_earlier_trys_files_leave_the_trials_copy(self):
        import tempfile
        jobs = tempfile.mkdtemp(prefix="nullius-settle-")
        self.addCleanup(shutil.rmtree, jobs, True)
        trial, kept = Path(jobs, "job", "t__u0001"), Path(jobs, "job", "retried", "t__u0001.try-1")
        for d in (trial / "agent", kept / "agent"):
            d.mkdir(parents=True)
        def put(path, text, at):
            path.write_text(text)
            os.utime(path, (at, at))
        put(kept / "agent" / "trace.json", "try 1's spans", 1_700_000_000)     # the try, copied whole
        put(trial / "agent" / "trace.json", "try 1's spans", 1_700_000_000)    # its copy under the trial: stale
        put(kept / "result.json", '{"try": 1}', 1_700_000_000)
        put(trial / "result.json", '{"try": 2}', 1_700_000_900)               # the retry's own, written again
        put(trial / "agent" / "view.json", "a view saved here", 1_700_000_500)  # never on the host
        seen = set()
        execution.settle_retried(jobs, seen)
        self.assertFalse((trial / "agent" / "trace.json").exists())
        self.assertEqual((trial / "result.json").read_text(), '{"try": 2}')
        self.assertTrue((trial / "agent" / "view.json").exists())
        self.assertEqual((kept / "agent" / "trace.json").read_text(), "try 1's spans")   # the kept try itself is untouched
        self.assertEqual(seen, {str(kept)})
        put(trial / "agent" / "trace.json", "try 1's spans", 1_700_000_000)
        execution.settle_retried(jobs, seen)                                   # settled once: its copy was whole then
        self.assertTrue((trial / "agent" / "trace.json").exists())


class FollowCadence(unittest.TestCase):
    def test_remote_updates_are_read_again_within_one_second_of_a_copy(self):
        import tempfile
        with tempfile.TemporaryDirectory() as root:
            ex = execution.Execution(execution.Plan(name="follow", script="true", host=hosts.parse("bench")),
                                     root=root, env={})
            with patch.object(ex, "_sh", side_effect=[(0, "\n__nullius__ alive"), (0, "\n__nullius__ 0")]), \
                    patch.object(ex, "_mirror") as mirror, patch.object(ex._stop, "wait", return_value=False) as wait:
                self.assertEqual(ex._follow({"id": "run", "label": "run"}), 0)
            self.assertEqual(mirror.call_count, 2)
            self.assertEqual(wait.call_count, 1)
            self.assertLessEqual(wait.call_args.args[0], 1.0)


class TasksOnHost(unittest.TestCase):
    def test_two_folders_of_one_name_never_share_a_copy_and_one_folder_keeps_its_own(self):
        a, b = execution._tasks_place("/data/projA/tasks", "r1"), execution._tasks_place("/data/projB/tasks", "r2")
        self.assertNotEqual(a, b)
        self.assertEqual((a[-1], b[-1]), ("tasks", "tasks"))              # the dataset still reads as the folder's name
        self.assertEqual(a, execution._tasks_place("/data/projA/tasks/", "r3"))


class OnHost(HostBase):
    def test_the_part_runs_detached_with_the_host_s_harbor_and_the_job_mirrored_back(self):
        ex = self.wait(execution.Execution(self.plan, root=str(self.tmp / "runs"), run=self.answer, key="sk-verysecretkey12345", url="").start())
        self.assertEqual((ex.state, ex.exit_code, ex.error), ("done", 0, None), ex.lines)
        self.assertIn("  ecs-bench: docker yes · harbor 0.22.0", ex.lines)                                       # the harbor the host has, said
        cmds = self.ssh_commands()
        self.assertFalse(any("astral.sh" in c or "uv venv" in c for c in cmds))                                  # nothing installed for Harbor, uv or not
        rsyncs = [c for c, _ in self.calls if c[0] == "rsync"]
        place = "/".join(execution._tasks_place(str(self.tmp / "tasks"), "x"))
        self.assertEqual(rsyncs[0][-2:], [str(self.tmp / "tasks") + "/", f"bench:~/.nullius/{place}"])             # the tasks went over, under the folder's own name
        self.assertRegex(place, r"^tasks/[0-9a-f]{10}/tasks$")
        self.assertTrue(all(c[-2].startswith("bench:~/.nullius/runs/tau3-x3/jobs/") for c in rsyncs[1:]))           # the job came back
        self.assertGreaterEqual(len(rsyncs), 2)
        landed = [s for c, s in self.calls if c[0] == "ssh" and "cat > " in c[-1] and ".sh" in c[-1]]
        self.assertEqual(landed, [self.plan.script + "\n"])                                                          # the run's script, over stdin, once
        launch = next((c, s) for c, s in self.calls if c[0] == "ssh" and "setsid nohup" in c[-1])
        self.assertIn("bash run.sh <", launch[0][-1])                                                                # as run.sh, the one script of a run of one part
        self.assertIn("BatchMode=yes", launch[0]); self.assertIn("read -r K", launch[0][-1])
        self.assertIn("NULLIUS_HARBOR=harbor ", launch[0][-1]); self.assertIn(f'NULLIUS_TASKS="$HOME/.nullius/{place}"', launch[0][-1])
        self.assertIn('export PATH="$HOME/.local/bin:$PATH"', launch[0][-1])                                     # where a uv-installed harbor lives
        self.assertIn('NULLIUS_JOBS="$HOME/.nullius/runs/tau3-x3/jobs"', launch[0][-1]); self.assertIn("API_MODEL_NAME=openai/gpt-5", launch[0][-1])
        self.assertNotIn("sk-verysecretkey12345", launch[0][-1]); self.assertEqual(launch[1], "sk-verysecretkey12345\n\n@end\n")   # stdin: the key, the endpoint, the end line
        self.assertIn("harbor: starting", ex.lines); self.assertNotIn("sk-verysecretkey12345", "\n".join(ex.lines))
        self.assertEqual(json.loads((self.tmp / "runs" / "tau3-x3" / "plan.json").read_text())["host"], "bench")

    def test_a_host_s_run_is_sent_this_machine_s_hugging_face_endpoint(self):
        with mock.patch.dict(os.environ, {"HF_ENDPOINT": "https://hf-mirror.com/"}):
            ex = self.wait(execution.Execution(self.plan, root=str(self.tmp / "runs"), run=self.answer, key="k" * 20).start())
        self.assertEqual(ex.state, "done", ex.lines)
        launch = next(c for c, _ in self.calls if c[0] == "ssh" and "setsid nohup" in c[-1])
        self.assertIn("HF_ENDPOINT=https://hf-mirror.com;", launch[-1])

    def test_the_copy_back_after_the_part_ended_is_made_again_and_a_job_left_on_the_host_is_said(self):
        """The look that reads the part's exit code (the host's second) also copies the job back. One that fails is
        made again at the next look; three in a row fail the run, and a Stop said meanwhile keeps it stopped: each
        run says the job did not come back."""
        said = "rsync: connection unexpectedly closed (0 bytes received so far) [Receiver]"
        gone = f"the job did not come back from bench: {said}"
        for fails, stop, made, end in ((2, False, [12, 12, 0], ("done", 0, None)), (9, False, [12, 12, 12], ("failed", 0, gone)),
                                       (9, True, [12, 12], ("stopped", 130, gone))):
            with self.subTest(fails=fails, stop=stop):
                self.polls, after = 0, []
                def answer(argv, timeout=0, stdin=None, fails=fails, stop=stop, after=after):
                    if argv[0] == "rsync" and argv[-2].startswith("bench:") and self.polls >= 2:     # a copy back, the part ended
                        after.append(12 if len(after) < fails else 0)
                        if stop and len(after) == 1:
                            ex.stop()
                        if after[-1]:
                            return 12, said + "\n"
                    return self.answer(argv, timeout, stdin)
                ex = execution.Execution(self.plan, root=str(self.tmp / f"runs-{fails}-{stop}"), run=answer, key="k" * 20)
                self.wait(ex.start())
                self.assertEqual(after, made, ex.lines)
                self.assertEqual((ex.state, ex.exit_code, ex.error), end, ex.lines)
                self.assertEqual(ex.lines[-1][0], "✓" if end[0] == "done" else "✕", ex.lines)
                if end[2]:                  # Copy back, after a restart: its record keeps why the job is still on the host
                    rec, plan = execution.recorded(ex.dir)
                    back = execution.Execution(execution.Plan.from_dict(plan), root=ex.root, run=self.answer, key="k" * 20, record=rec)
                    back.copy_back()._copying.join(10)
                    self.assertEqual((back.state, back.exit_code, back.error, back.unsynced), (end[0] if stop else "done", end[1], None, None), back.lines)
                    self.assertEqual((back.lines[-1], "unsynced" in execution.recorded(ex.dir)[0]), ("✓ the job came back from bench", False))
                    self.assertRaisesRegex(ValueError, "left no job on a host", back.copy_back)

    def test_while_copy_back_copies_nothing_else_runs_in_its_folder(self):
        """A second Copy back, one more part and a Delete wait for the copy to be over: each is refused meanwhile."""
        failing, go = [True], threading.Event()
        def answer(argv, timeout=0, stdin=None):
            if argv[0] == "rsync" and argv[-2].startswith("bench:") and self.polls >= 2:
                if failing[0]:
                    return 12, "rsync: connection unexpectedly closed (0 bytes received so far) [Receiver]\n"
                go.wait(10)
            return self.answer(argv, timeout, stdin)
        ex = self.wait(execution.Execution(self.plan, root=str(self.tmp / "runs"), run=answer, key="k" * 20).start())
        execution.EXECUTIONS[ex.id] = ex
        self.assertEqual((ex.state, ex.exit_code), ("failed", 0), ex.lines)
        failing[0] = False
        ex.copy_back()
        for refused in (ex.copy_back, lambda: ex.again({"id": "again-1", "label": "again", "script": "true"}),
                        lambda: execution.deletable([ex.plan.name], ex.root), lambda: execution.delete([ex.plan.name], str(self.tmp / "ws"), ex.root)):
            self.assertRaisesRegex(ValueError, "copying its job back", refused)
        go.set(); ex._copying.join(10)
        self.assertEqual((ex.state, ex.error, ex.copying), ("done", None, False), ex.lines)

    def test_no_tasks_nothing_sent(self):
        self.plan.tasks = ""
        ex = self.wait(execution.Execution(self.plan, root=str(self.tmp / "runs"), run=self.answer, key="k" * 20).start())
        self.assertEqual(ex.state, "done")
        self.assertFalse(any("tasks" in c[-1] for c, _ in self.calls if c[0] == "rsync"))

    def test_no_docker_no_run(self):
        def answer(argv, timeout=0, stdin=None):
            return 0, "ok\nuv=yes\ndocker=no\nharbor=no\nhostname=x\n"
        ex = self.wait(execution.Execution(self.plan, root=str(self.tmp / "runs"), run=answer, key="k" * 20).start())
        self.assertEqual((ex.state, ex.step), ("failed", "connect")); self.assertIn("docker is not on the host", ex.error)

    def test_no_harbor_on_the_host_no_run_and_nothing_sent(self):
        self.have_harbor = False
        ex = self.wait(execution.Execution(self.plan, root=str(self.tmp / "runs"), run=self.answer, key="k" * 20).start())
        self.assertEqual((ex.state, ex.step), ("failed", "connect")); self.assertIn("harbor is not on the host's PATH", ex.error)
        self.assertFalse(any(c[0] == "rsync" for c, _ in self.calls))                                         # the tasks never left
        self.assertFalse(any("astral.sh" in c for c in self.ssh_commands()))

    def test_a_run_of_a_runner_no_longer_offered_is_refused_on_a_host_and_nothing_sent(self):
        self.plan.runner, self.plan.tasks = "longmemeval", ""          # A run record with an unsupported runner.
        ex = self.wait(execution.Execution(self.plan, root=str(self.tmp / "runs"), run=self.answer, key="k" * 20).start())
        self.assertEqual((ex.state, ex.step), ("failed", "connect"))
        self.assertIn("is no longer offered", ex.error)
        self.assertFalse(any("setsid nohup" in c for c in self.ssh_commands()))


class StandardOnHost(HostBase):
    """A standard recipe's part on a host: python3 and git there, docker when
    its units run in containers - checked before anything is sent - then this
    runtime's payload sent as a task folder is, and the part run
    from it with the key over stdin."""
    COMMIT = "c0ffee" * 6 + "c0ff"

    def setUp(self):
        super().setUp()
        self.plan = execution.Plan(name="std-shard-2of2", script="", host=hosts.parse("bench"), runner="standard", model="gpt-5-mini",
                                   parts=[{"id": "fake", "label": "Fake agent · shard 2/2",
                                           "script": 'cd "${NULLIUS_STANDARD:-/repo}"\nexec python3 -m nullius.standard.cli run fakebench fake --shard 2/2 --from-run\n'}],
                                   jobs=[{"name": "std-shard-2of2", "agent": "fake", "dataset": "fakebench"}])
        self.plan.key_var, self.plan.url_var = "OPENAI_API_KEY", ""
        (self.tmp / "standard-app" / self.COMMIT / "app").mkdir(parents=True)        # unpacked here already, once for this commit
        payload = patch.object(execution.standard_payload, "build", return_value=(self.COMMIT, str(self.tmp / "standard-app" / self.COMMIT)))
        payload.start(); self.addCleanup(payload.stop)
        self.have_docker, self.missing, self.podman = True, "", ""

    def answer(self, argv, timeout=0, stdin=None):
        if argv[0] == "git":
            self.calls.append((argv, stdin))
            return 0, (self.COMMIT + "\n") if "rev-parse" in argv else ""
        if argv[0] != "rsync" and "printf 'ok" in argv[-1]:
            self.calls.append((argv, stdin))
            return 0, f"ok\nuv=yes\ndocker={'yes' if self.have_docker else 'no'}\n{self.podman}harbor=no\nhostname=gpu-1\n"
        if argv[0] != "rsync" and "@missing" in argv[-1]:
            self.calls.append((argv, stdin))
            return 0, "".join(f"@missing {m}\n" for m in self.missing.split())
        return super().answer(argv, timeout, stdin)

    def run_it(self):
        return self.wait(execution.Execution(self.plan, root=str(self.tmp / "runs"), run=self.answer, key="sk-verysecretkey12345", url="").start())

    def test_app_is_sent_at_its_content_address_and_the_part_runs_from_it(self):
        ex = self.run_it()
        self.assertEqual((ex.state, ex.exit_code), ("done", 0), ex.lines)
        rsyncs = [c for c, _ in self.calls if c[0] == "rsync"]
        self.assertEqual(rsyncs[0][-2:], [str(self.tmp / "standard-app" / self.COMMIT) + "/", f"bench:~/.nullius/app/{self.COMMIT}"])
        self.assertEqual({c[-2] for c in rsyncs[1:]}, {"bench:~/.nullius/runs/std-shard-2of2/jobs/",
                                                    "bench:~/.nullius/runs/std-shard-2of2/catalogue/"})
        launch = next((c, s) for c, s in self.calls if c[0] == "ssh" and "setsid nohup" in c[-1])
        self.assertIn(f'NULLIUS_STANDARD="$HOME/.nullius/app/{self.COMMIT}"', launch[0][-1])
        self.assertIn('NULLIUS_CATALOGUE="$HOME/.nullius/runs/std-shard-2of2/catalogue"', launch[0][-1])
        self.assertTrue(any("cp -R" in c and f"app/{self.COMMIT}/app/nullius/catalogue" in c
                            and "catalogue.part" in c for c in self.ssh_commands()))
        self.assertNotIn("sk-verysecretkey12345", launch[0][-1]); self.assertEqual(launch[1], "sk-verysecretkey12345\n\n@end\n")
        self.assertFalse(any("astral.sh" in c for c in self.ssh_commands()))                        # uv was there
        self.assertEqual(json.loads((self.tmp / "runs" / "std-shard-2of2" / "run.json").read_text())["app_on_target"],
                         f"~/.nullius/app/{self.COMMIT}")
        self.assertEqual(json.loads((self.tmp / "runs" / "std-shard-2of2" / "run.json").read_text())["catalogue_on_target"],
                         "~/.nullius/runs/std-shard-2of2/catalogue")

    def test_the_snapshot_a_host_is_sent_carries_the_recipes_task_sets(self):
        self.plan.recipe = {"harness": "standard", "benchmark": "fakebench@1", "task_sets": {"all": "dev@2", "more": "other"}}
        ex = self.run_it()
        self.assertEqual((ex.state, ex.exit_code), ("done", 0), ex.lines)
        self.assertEqual(execution.standard_payload.build.call_args.kwargs["sets"], [("fakebench", "dev"), ("fakebench", "other")])
        # tasks of its job run again name their own units: a set deleted or renamed since never stops them
        self.polls = 0
        first = len(self.ssh_commands())
        self.wait(ex.again({"id": "again-1", "label": "1 task again", "again": "std-shard-2of2", "trials": ["t1"],
                            "script": "echo rerun"}, env={"OPENAI_API_KEY": "sk-again-key-00003"}))
        self.assertEqual((ex.state, execution.standard_payload.build.call_args.kwargs["sets"]), ("done", []), ex.lines)
        self.assertEqual([("proofs.json" in c) for c in self.ssh_commands() if "catalogue.part" in c],
                         [False] * sum("catalogue.part" in c for c in self.ssh_commands()[:first]) + [True])   # again refreshes it
        self.plan.recipe = {}
        self.plan.name = "std-plain"
        self.run_it()
        self.assertEqual(execution.standard_payload.build.call_args.kwargs["sets"], [])

    def test_gaias_hugging_face_token_is_handed_from_data_providers_alone(self):
        # over the launcher's stdin as a licence is, read from Settings → Data providers; a value GAIA's own folder
        # holds under that name is never sent
        from nullius import secrets
        from nullius.standard.contract import definitions
        from nullius.standard.pages import recipe
        gaia = definitions.get("benchmark", "gaia")
        out = recipe.compile({"version": 1, "harness": "standard", "name": "gaia-nop", "title": "t", "benchmark": "gaia",
                              "dataset": "gaia-validation", "other": "nop", "provider": "openai", "model": "", "limit": 1,
                              "concurrency": 1, "unsandboxed": False, "where": "local"}, {"benchmark": [gaia], "agent": [], "module": []})
        self.assertEqual(out["licences"], {"benchmark": "gaia", "names": ["HF_TOKEN"], "providers": {"HF_TOKEN": "huggingface"}})
        secrets.set("gaia", "HF_TOKEN", "hf-stale-not-real")
        secrets.set(secrets.HUGGINGFACE, "HF_TOKEN", "hf-synthetic-not-real")
        self.plan.licences = out["licences"]
        ex = self.run_it()
        self.assertEqual((ex.state, ex.exit_code), ("done", 0), ex.lines)
        stdin = next(s for c, s in self.calls if c[0] == "ssh" and "setsid nohup" in c[-1])
        line = next(l for l in stdin.splitlines() if l.startswith(secrets.HANDED + "="))
        self.assertEqual(secrets.unpack(line.split("=", 1)[1]), {"HF_TOKEN": b"hf-synthetic-not-real"})
        self.assertNotIn("hf-synthetic-not-real", "\n".join(ex.lines))

    def test_a_suite_on_a_host_is_handed_every_member_s_licences(self):
        # a run of the suite command runs each member, so the one line holds each member's, read from its own store
        from nullius import secrets
        from nullius.standard.contract import definitions
        from nullius.standard.pages import recipe
        benches = [definitions.get("benchmark", k) for k in ("pi-bench", "claw-eval")]
        folder = self.tmp / "catalogue" / "suites" / "duo"; folder.mkdir(parents=True)
        (folder / "2026-12.json").write_text(json.dumps({"tasks": [
            {"benchmark": b["key"], "version": b["upstream"]["tested"], "dataset": b["datasets"][0]["id"], "task": "t1"} for b in benches]}))
        (folder / "suite.json").write_text(json.dumps({"schema": "nullius.suite/v1", "key": "duo", "label": "Duo", "summary": "Two.",
                                                       "default": "2026-12", "versions": {"2026-12": {"tasks": "2026-12.json"}}}))
        with mock.patch.dict(os.environ, {"NULLIUS_CATALOGUE": str(self.tmp / "catalogue")}):
            out = recipe.compile({"version": 1, "harness": "standard", "name": "duo-nop", "benchmark": "duo", "others": ["nop"],
                                  "provider": "openai", "model": "", "where": "local",
                                  "datasets": [f"{b['key']}.{b['datasets'][0]['id']}" for b in benches]},
                                 {"benchmark": benches, "agent": [], "module": []})
        self.assertEqual(out["errors"], [])
        self.assertEqual([(x["benchmark"], x["names"]) for x in out["licences"]], [("pi-bench", ["BRAVE_SEARCH_API_KEY"]), ("claw-eval", ["SERP_DEV_KEY"])])
        secrets.set("pi-bench", "BRAVE_SEARCH_API_KEY", "brave-synthetic-not-real")
        secrets.set("claw-eval", "SERP_DEV_KEY", "serp-synthetic-not-real")
        self.plan.licences = out["licences"]
        ex = self.run_it()
        self.assertEqual((ex.state, ex.exit_code), ("done", 0), ex.lines)
        stdin = next(s for c, s in self.calls if c[0] == "ssh" and "setsid nohup" in c[-1])
        line = next(l for l in stdin.splitlines() if l.startswith(secrets.HANDED + "="))
        self.assertEqual(secrets.unpack(line.split("=", 1)[1]),
                         {"BRAVE_SEARCH_API_KEY": b"brave-synthetic-not-real", "SERP_DEV_KEY": b"serp-synthetic-not-real"})

    def test_the_price_list_goes_with_the_run_even_empty_so_the_host_s_own_is_never_read(self):
        ex = self.run_it()
        sent = next(s for c, s in self.calls if c[0] == "ssh" and "cat > " in c[-1] and "/prices.json" in c[-1])
        self.assertEqual((json.loads(sent)["models"], json.loads(sent)["own"]), ({}, {}))  # no list here: an empty one
        launch = next(c for c, _ in self.calls if c[0] == "ssh" and "setsid nohup" in c[-1])
        self.assertIn("NULLIUS_PRICES=", launch[-1])
        self.calls.clear(); self.polls = 0
        price_list.set_own("gpt-5-mini", price_list.row(1, 2))
        price_list.update(fetch=lambda source: json.dumps({"model-a": {"input_cost_per_token": 2.5e-06, "output_cost_per_token": 1e-05}}).encode())
        self.plan.name = "std-priced"
        ex = self.run_it()
        self.assertEqual((ex.state, ex.exit_code), ("done", 0), ex.lines)
        sent = next(s for c, s in self.calls if c[0] == "ssh" and "cat > " in c[-1] and "/prices.json" in c[-1])
        self.assertEqual(json.loads(sent)["own"], {"gpt-5-mini": {"input": 1.0, "output": 2.0}})     # the list and the user's rows, both
        self.assertEqual(json.loads(sent)["models"], {"model-a": {"input": 2.5, "output": 10.0}})
        with mock.patch.dict(os.environ, {"NULLIUS_PRICES": os.path.join(self.tmp, "on-host", "prices.json")}):   # read there as a list of before
            os.makedirs(os.path.join(self.tmp, "on-host"))
            with open(price_list.path(), "w") as f:
                f.write(sent)
            self.assertEqual(price_list.table(), {"model-a": {"input": 2.5, "output": 10.0}, "gpt-5-mini": {"input": 1.0, "output": 2.0}})
        launch = next(c for c, _ in self.calls if c[0] == "ssh" and "setsid nohup" in c[-1])
        self.assertIn('NULLIUS_PRICES="$HOME/.nullius/runs/std-priced/prices.json"', launch[-1])

    def test_what_it_does_is_said_in_stages_its_own_and_the_cli_s(self):
        """Getting the host ready is said stage by stage in the run's log, and
        the cli's own stages come through the part's log: the page folds them."""
        from nullius import progress
        self.plan.docker = True
        self.part_log = "".join(progress.line(*a, **kw) + "\n" for a, kw in [
            (("plan",), {"stages": "image,install,units"}), (("image", "start"), {"detail": "building nullius/base:abc (first time on this machine)"}),
            (("image", "done"), {"seconds": 95}), (("install", "cached"), {"agent": "goose"}),
            (("units", "start"), {"n": 2, "noun": "problems"}), (("unit", "done"), {"i": 1, "of": 2, "unit": "p/1", "outcome": "passed", "reward": 1.0})])
        ex = self.run_it()
        self.assertEqual(ex.state, "done", ex.lines)
        said = [progress.parse(l) for l in ex.lines if progress.parse(l)]
        self.assertEqual([(e["stage"], e.get("state")) for e in said][:6],
                         [("plan", None), ("connect", "start"), ("connect", "done"), ("uv", "cached"), ("app", "start"), ("app", "done")])
        got = ex.summary()["stages"]
        self.assertEqual([(s["key"], s["state"]) for s in got["stages"]],
                         [("connect", "done"), ("uv", "cached"), ("app", "done"), ("image", "done"), ("install:goose", "cached"), ("units", "done")])
        self.assertIsNone(got["current"])
        self.assertEqual((got["units"]["n"], got["units"]["done"], got["units"]["passed"]), (2, 1, 1))
        back = execution.Execution(self.plan, root=str(self.tmp / "runs"), run=self.answer,
                                   record=json.loads((self.tmp / "runs" / "std-shard-2of2" / "run.json").read_text()))
        self.assertEqual(back.summary()["stages"], got)                                  # read back from the log on a restart

    def test_a_docker_recipe_on_a_host_without_docker_sends_nothing(self):
        self.plan.docker, self.have_docker = True, False
        ex = self.run_it()
        self.assertEqual((ex.state, ex.step), ("failed", "connect")); self.assertIn("runs its units in containers", ex.error)
        self.assertEqual(ex.summary()["stages"]["stages"][0]["state"], "failed")                  # the stage it failed at, said so
        self.assertFalse(any(c[0] == "rsync" for c, _ in self.calls))
        self.assertFalse(any("cat > " in c for c in self.ssh_commands()))

    def test_a_docker_recipe_on_a_host_with_podman_alone_runs_when_podman_answers(self):
        self.plan.docker, self.have_docker, self.podman = True, False, "podman=yes\npodman_ok=no\n"
        ex = self.run_it()
        self.assertEqual((ex.state, ex.step, ex.error), ("failed", "connect", "podman is on the host but this user cannot use it (podman ps failed)"))
        self.calls.clear(); execution.EXECUTIONS.clear(); self.podman = "podman=yes\npodman_ok=yes\n"
        self.plan.name = "std-podman"
        self.assertEqual(self.run_it().state, "done")

    def test_a_docker_recipe_here_asks_the_backends_own_engine(self):
        self.plan.host, self.plan.docker = None, True
        with patch.object(execution.container, "DOCKER", "podman"), patch.object(execution, "docker_here", return_value=None) as asked:
            self.assertEqual(self.run_it().state, "done")
        self.assertEqual(asked.call_args.args[1:], ("this recipe runs its units in containers", "podman"))

    def test_a_local_recipe_needs_no_docker_but_python3_and_git(self):
        self.have_docker = False
        self.assertEqual(self.run_it().state, "done")
        self.calls.clear(); execution.EXECUTIONS.clear(); self.missing = "python3"
        self.plan.name = "std-again"
        ex = self.run_it()
        self.assertEqual((ex.state, ex.step), ("failed", "connect")); self.assertIn("python3 not on the host", ex.error)
        self.assertFalse(any(c[0] == "rsync" for c, _ in self.calls))

    def test_on_this_machine_it_runs_from_this_repository_and_nothing_is_packed(self):
        self.plan.host = None
        ex = self.run_it()
        self.assertEqual(ex.state, "done", ex.lines)
        launch = next(c for c, _ in self.calls if "setsid nohup" in c[-1])
        self.assertIn("NULLIUS_STANDARD=" + shlex.quote(execution.REPO), launch[-1])
        self.assertFalse(any(c[0] in ("git", "rsync") for c, _ in self.calls))

    def test_an_installed_local_runner_uses_a_snapshot_and_its_catalogue(self):
        self.plan.host = None
        with patch.object(execution, "REPO", str(self.tmp / "site-packages")):
            ex = self.run_it()
        self.assertEqual(ex.state, "done", ex.lines)
        launch = next(c for c, _ in self.calls if "setsid nohup" in c[-1])
        here = self.tmp / "standard-app" / self.COMMIT
        self.assertIn("NULLIUS_STANDARD=" + shlex.quote(str(here)), launch[-1])
        self.assertIn("NULLIUS_CATALOGUE=" + shlex.quote(str(self.tmp / "catalogue")), launch[-1])
        self.assertFalse(any(c[0] in ("git", "rsync") for c, _ in self.calls))

    def test_an_unsafe_payload_stops_before_any_copy_or_launch(self):
        with patch.object(execution.standard_payload, "build", side_effect=ValueError("runner resources cannot be symlinks")):
            ex = self.run_it()
        self.assertEqual((ex.state, ex.step), ("failed", "app"))
        self.assertFalse(any(c[0] == "rsync" or "setsid nohup" in c[-1] for c, _ in self.calls))

    def test_job_evidence_and_remote_proofs_are_mirrored_beside_the_run(self):
        remote = self.tmp / "remote-run"
        (remote / "jobs/proof").mkdir(parents=True)
        (remote / "jobs/proof/result.json").write_text('{"fixture": "job evidence"}')
        (remote / "catalogue/agents/example").mkdir(parents=True)
        (remote / "catalogue/agents/example/agent.json").write_text('{"proven": {"fixture-proof": {"job": "proof"}}}')
        ex = execution.Execution(self.plan, root=str(self.tmp / "runs"), key="fixture")
        ex.catalogue_on_target = "~/.nullius/runs/std-shard-2of2/catalogue"
        def copy(argv, timeout):
            group = "catalogue" if argv[-2].endswith("/catalogue/") else "jobs"
            shutil.copytree(remote / group, argv[-1], dirs_exist_ok=True)
            return 0, ""
        self.assertEqual(ex._copy_back(run=copy), (0, ""))
        self.assertEqual(json.loads((Path(ex.jobs) / "proof/result.json").read_text()), {"fixture": "job evidence"})
        self.assertEqual(json.loads((Path(ex.dir) / "catalogue/agents/example/agent.json").read_text())["proven"]["fixture-proof"],
                         {"job": "proof"})
        self.assertFalse((self.tmp / "catalogue").exists())
        ex._save()
        recovered = execution.Execution(self.plan, root=str(self.tmp / "runs"),
                                        record=json.loads((Path(ex.dir) / "run.json").read_text()))
        self.assertEqual(recovered.catalogue_on_target, ex.catalogue_on_target)


class PinnedHarbor(HostBase):
    """A plan that carries the Harbor its recipe pins (harbor/source.py):
    here it runs through a ``harbor`` script in the run directory that calls
    uvx; on a host the same, with a repository's wheels built here sent over
    first and uv provisioned - and harbor need not be on any PATH."""
    COMMIT = "c" * 40

    def setUp(self):
        super().setUp()
        self.pins = self.tmp / "pins"
        self.env = {"HARBOR_PINS": str(self.pins)}

    def seed(self, pin, record):
        d = self.pins / source.key_of(pin)
        (d / "wheels").mkdir(parents=True)
        for name in [record.get("wheel")] + [p["wheel"] for p in record.get("private", [])]:
            if name:
                (d / "wheels" / name).write_text("a wheel")
        (d / "pin.json").write_text(json.dumps(record))

    def test_a_release_pin_runs_through_uvx_here(self):
        pin = {"kind": "release", "version": "0.24.0", "extras": ["dspy"]}
        self.seed(pin, {"kind": "release", "version": "0.24.0", "requires_python": ">=3.12", "extras": ["dspy"], "wheels": [], "private": []})
        bin_ = self.tmp / "bin"; bin_.mkdir()
        (bin_ / "uvx").write_text('#!/bin/sh\necho "uvx $*"\n'); (bin_ / "uvx").chmod(0o755)
        plan = execution.Plan(name="pinned", script='"$NULLIUS_HARBOR" run --agent nop; echo "harbor=$NULLIUS_HARBOR"', harbor_pin=pin)
        # a home of its own: the run puts ~/.local/bin first on its PATH, where a real uvx may live
        with patch.dict(os.environ, {"PATH": f"{bin_}{os.pathsep}{os.environ['PATH']}", "HOME": str(self.tmp)}):
            ex = self.wait(execution.Execution(plan, root=str(self.tmp / "runs"), key="k" * 20, url="", env=self.env).start())
        self.assertEqual((ex.state, ex.error), ("done", None), ex.lines)
        text = "\n".join(ex.lines)
        run_dir = self.tmp / "runs" / "pinned"
        self.assertIn(f"uvx --isolated --python >=3.12 --from harbor[dspy]==0.24.0 python {run_dir / 'harbor'}-feed.py run --agent nop", text)   # the pin, with its extras and the live feed
        self.assertIn("def install(Job", (run_dir / "harbor-feed.py").read_text())
        self.assertIn(f"harbor={self.tmp / 'runs' / 'pinned' / 'harbor'}", text)
        self.assertTrue(any(l.startswith('[nullius] stage=harbor state=start detail="harbor 0.24.0 [dspy] from PyPI"') for l in ex.lines))

    def test_a_repository_pin_on_a_host_sends_its_wheels_and_needs_no_harbor_there(self):
        self.have_harbor = False
        pin, _ = source.pin_of({"kind": "repo", "repo": "file:///srv/git/harbor.git", "revisionKind": "tag", "revision": "v1", "commit": self.COMMIT})
        self.seed(pin, {"kind": "repo", "url": pin["url"], "repo": pin["repo"], "commit": self.COMMIT, "version": "0.22.0+fork.1", "requires_python": ">=3.12",
                        "wheel": "harbor-0.22.0+fork.1-py3-none-any.whl", "private": [{"name": "priv-core", "wheel": "priv_core-0.1.9-py3-none-any.whl", "direct": False}], "extras": []})
        self.plan.harbor_pin = pin
        ex = self.wait(execution.Execution(self.plan, root=str(self.tmp / "runs"), run=self.answer, key="k" * 20, env=self.env).start())
        self.assertEqual((ex.state, ex.error), ("done", None), ex.lines)
        self.assertIn("  ecs-bench: docker yes · uv no", ex.lines)                                       # no harbor asked of the host
        self.assertTrue(any("astral.sh/uv/install.sh" in c for c in self.ssh_commands()))               # uv, which runs the pin
        wheels = [c for c, _ in self.calls if c[0] == "rsync" and c[-1].endswith("/wheels")]
        self.assertEqual(wheels[0][-2:], [str(self.pins / ("git-" + self.COMMIT) / "wheels") + "/", f"bench:~/.nullius/harbor/git-{self.COMMIT}/wheels"])
        script = next(s for c, s in self.calls if c[0] == "ssh" and 'cat > "$HOME/.nullius/runs/tau3-x3/harbor"' in c[-1])
        self.assertIn(f'w="$HOME/.nullius/harbor/git-{self.COMMIT}"/wheels', script)
        self.assertIn('uvx --isolated --python \'>=3.12\' --find-links "$w" --from "harbor @ $w/"harbor-0.22.0+fork.1-py3-none-any.whl python "$0-feed.py" "$@"', script)
        sent = next(s for c, s in self.calls if c[0] == "ssh" and 'cat > "$HOME/.nullius/runs/tau3-x3/harbor-feed.py"' in c[-1])
        self.assertIn("def install(Job", sent)                                                         # the live feed, beside it
        launch = next(c[-1] for c, _ in self.calls if c[0] == "ssh" and "setsid nohup" in c[-1])
        self.assertIn('NULLIUS_HARBOR="$HOME/.nullius/runs/tau3-x3/harbor"', launch)

    def test_a_pin_that_cannot_be_built_stops_the_run_before_the_host(self):
        pin, _ = source.pin_of({"kind": "repo", "repo": "owner/harbor", "commit": self.COMMIT})
        self.plan.harbor_pin = pin
        with patch.object(source, "ensure", side_effect=source.BuildError("fetching owner/harbor failed: Repository not found")):
            ex = self.wait(execution.Execution(self.plan, root=str(self.tmp / "runs"), run=self.answer, key="k" * 20, env=self.env).start())
        self.assertEqual((ex.state, ex.step), ("failed", "harbor")); self.assertIn("Repository not found", ex.error)
        self.assertTrue(any('detail="harbor from owner/harbor, commit cccccccccccc: building it here, once for this commit"' in l for l in ex.lines))
        self.assertEqual(self.calls, [])                                                                 # nothing asked of the host


if __name__ == "__main__":
    unittest.main()
