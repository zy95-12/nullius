"""Deleting a launch Nullius made, one run or a shard per machine: per run its
folder, its roots and parsed jobs in every workspace, the judgements of its
jobs - unless a copy of a job is still found, or a root cannot be read - and
its host copy when asked; never a launch with a run still going, nor a folder
that is not a run's. A run goes by one rename into ``.deleting``; a Delete killed
at any point leaves it whole, or there, finished at the next start (``sweep``)."""
from __future__ import annotations

import contextlib
import fcntl
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from nullius import execution, hosts, identity, trash, workspace
from nullius.judge import store
from nullius.runs import parse

from tests.test_workspace import _job_dir, _write_json


class RunDelete(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="nullius-rundel-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.root, self.home = os.path.join(self.tmp, "runs"), os.path.join(self.tmp, "ws")
        patcher = patch.dict(execution.EXECUTIONS, clear=True); patcher.start(); self.addCleanup(patcher.stop)
        self.data = os.path.join(self.tmp, "data")
        patcher = patch.object(store, "home", return_value=self.data); patcher.start(); self.addCleanup(patcher.stop)
        self.jobs = self.run_("r1")
        other = os.path.join(self.tmp, "elsewhere"); _job_dir(other, "job-b")
        self.a = workspace.create(self.home, [self.jobs, other], label="a")
        self.b = workspace.create(self.home, [self.jobs], label="b")
        self.c = workspace.create(self.home, [other], label="c")
        for ws in (self.a, self.b, self.c):
            workspace.load_jobs(ws, ws.roots)                                        # parsed, as a page leaves them
            for job in ("job-a", "job-b"):
                store.save(ws.dir, job, "t0", {"questions": "v", "answers": {"q": 1}})
                store.save(ws.dir, job, "t0", {"questions": "v", "answers": {"q": 1}}, lane="llm")

    def run_(self, name, state="done", host=None, step="run", job="job-a"):
        plan = execution.Plan(name=name, script="true", host=hosts.parse(host) if host else None)
        _write_json(os.path.join(self.root, name, execution.RECORD), {"plan": plan.to_dict(), "state": state, "step": step})
        jobs = os.path.join(self.root, name, "jobs"); _job_dir(jobs, job)
        return jobs

    def test_it_asks_what_goes(self):
        gone = execution.deletion(["r1"], self.home, self.root)
        self.assertEqual((gone["bytes"], gone["judgements"], gone["workspaces"], gone["hosts"]), (gone["runs"][0]["bytes"], 2, ["a", "b"], {}))
        gone = gone["runs"][0]
        self.assertEqual(gone["dir"], os.path.realpath(os.path.join(self.root, "r1")))
        self.assertGreater(gone["bytes"], 0)
        self.assertEqual(sorted(w["ws"].name for w in gone["workspaces"]), ["a", "b"])
        self.assertEqual(gone["judgements"], 2)                                      # job-a's, in both lanes, once however many workspaces held it
        self.assertIsNone(gone["host"])

    def test_it_deletes_the_folder_its_roots_and_its_judgements_only(self):
        uid = self.uid("job-a")
        execution.delete(["r1"], self.home, self.root)
        self.assertFalse(os.path.exists(os.path.join(self.root, "r1")))
        a, b, c = (workspace.load(self.home, n) for n in "abc")
        self.assertEqual(a.roots, [os.path.join(self.tmp, "elsewhere")]); self.assertEqual(b.roots, [])
        self.assertEqual(c.roots, self.c.roots)
        for ws in (a, b):
            self.assertEqual(store.job_dirs(ws.dir, ["job-a"]), [])
            self.assertNotIn(os.path.join(self.jobs, "job-a"), workspace.job_index(ws))
            self.assertEqual([j.job_id for j in workspace.load_jobs(ws, ws.roots)], ["job-b"] if ws is a else [])
        for ws in (a, c):
            self.assertEqual(len(store.job_dirs(ws.dir, ["job-b"])), 2)                # another root's judgements stay
        self.assertEqual(len(store.job_dirs(c.dir, ["job-a"])), 2)                     # c never held the run
        self.assertEqual(store.job_dirs(self.data, [uid]), [])

    def uid(self, name, root=None):
        return parse.parse_job(os.path.join(root or self.jobs, name), trials=False).uid

    def judged(self, root, name):
        """A judgement of the job *name* under *root* in the user's store, as the pages make it."""
        job = parse.parse_job(os.path.join(root, name))
        store.save(self.data, job.uid, "t0", {"questions": "v", "answers": {"q": 1}})
        return job.uid

    def test_a_copy_elsewhere_or_a_root_that_cannot_be_read_keeps_the_judgements(self):
        uid = self.judged(self.jobs, "job-a")
        twin = os.path.join(self.tmp, "twin"); shutil.copytree(os.path.join(self.jobs, "job-a"), os.path.join(twin, "job-a"))
        d = workspace.create(self.home, [twin], label="d")
        self.assertEqual(execution.deletion(["r1"], self.home, self.root)["judgements"], 2)     # asked: its jobs' all, nothing checked
        execution.delete(["r1"], self.home, self.root)
        self.assertTrue(store.job_dirs(self.data, [uid]))                                       # a copy is in d
        shutil.rmtree(twin)                                                          # d's root is gone: who owns them is unknown
        self.run_("r2")
        self.assertEqual(self.uid("job-a", os.path.join(self.root, "r2", "jobs")), uid)
        execution.delete(["r2"], self.home, self.root)
        self.assertTrue(store.job_dirs(self.data, [uid]))
        workspace.delete(self.home, d.name)
        self.run_("r3")
        execution.delete(["r3"], self.home, self.root)
        self.assertEqual(store.job_dirs(self.data, [uid]), [])

    def test_a_workspace_this_nullius_cannot_read_keeps_the_judgements(self):
        uid = self.judged(self.jobs, "job-a")
        twin = os.path.join(self.tmp, "twin"); shutil.copytree(os.path.join(self.jobs, "job-a"), os.path.join(twin, "job-a"))
        d = workspace.create(self.home, [twin], label="d")
        path = os.path.join(d.dir, "workspace.json")
        _write_json(path, dict(json.load(open(path)), version=workspace.RECORD_VERSION + 1))     # its roots unknown here
        execution.delete(["r1"], self.home, self.root)
        self.assertTrue(store.job_dirs(self.data, [uid]))

    def unknown(self, **patches):
        """Delete r1 with job-a judged: its judgements stay, and the result says why."""
        uid = self.judged(self.jobs, "job-a")
        with contextlib.ExitStack() as stack:
            for name, fake in patches.items():
                stack.enter_context(patch(name, fake))
            got = execution.delete(["r1"], self.home, self.root)
        self.assertTrue(store.job_dirs(self.data, [uid]))
        return got["kept"]

    def roots_of(self, roots, **fields):
        d = workspace.create(self.home, [self.tmp], label="d")
        path = os.path.join(d.dir, "workspace.json")
        _write_json(path, dict(json.load(open(path)), roots=roots, **fields))
        return d

    def test_a_workspace_whose_manifest_cannot_be_read_keeps_the_judgements_and_says_so(self):
        d = workspace.create(self.home, [self.tmp], label="d")
        manifest, real_open, real_lstat = os.path.join(d.dir, "workspace.json"), open, os.lstat

        def denied(real):                               # injected: a privileged user reads a 0600 file all the same
            def call(path, *a, **k):
                if isinstance(path, (str, os.PathLike)) and os.fspath(path) == manifest:
                    raise PermissionError(13, "Permission denied", path)
                return real(path, *a, **k)
            return call
        self.assertEqual(self.unknown(**{"builtins.open": denied(real_open), "os.lstat": denied(real_lstat)}),
                         ["Judgements kept because workspace d cannot be read"])

    def test_a_workspace_whose_roots_are_null_keeps_the_judgements_and_says_so(self):
        self.roots_of(None)
        self.assertEqual(self.unknown(), ["Judgements kept because workspace d cannot be read"])

    def test_a_workspace_whose_roots_hold_no_path_keeps_the_judgements_and_says_so(self):
        self.roots_of([self.tmp, 1])
        self.assertEqual(self.unknown(), ["Judgements kept because workspace d cannot be read"])

    def test_a_workspace_whose_roots_hold_a_nul_keeps_the_judgements_and_says_so(self):
        self.roots_of([self.tmp + "\0x"])
        self.assertEqual(self.unknown(), ["Judgements kept because workspace d cannot be read"])

    def job_roots_unread(self, job_roots):
        """r1 in d by its roots, d's job roots *job_roots*, its job judged in d alone: r1 leaves d, d's job roots
        and its records from before stay, and the result says why."""
        d = self.roots_of([self.jobs], job_roots=job_roots)
        for ws in (self.a, self.b):                     # d alone holds r1: none of its records reach the user's store
            workspace.forget(ws, [self.jobs], [])
        for lane in ("", "llm"):
            store.save(d.dir, "job-a", "t0", {"questions": "v", "answers": {"q": 1}}, **({"lane": lane} if lane else {}))
        got = execution.delete(["r1"], self.home, self.root)
        self.assertEqual(got["kept"], ["Judgements kept because workspace d cannot be read"])
        record = json.load(open(os.path.join(d.dir, "workspace.json")))
        self.assertEqual((record["roots"], record["job_roots"]), ([], job_roots))
        self.assertEqual(len(store.job_dirs(d.dir, ["job-a"])), 2)

    def test_a_run_in_a_workspace_whose_job_roots_are_an_object_leaves_it_and_its_records_stay(self):
        self.job_roots_unread({})

    def test_a_run_in_a_workspace_whose_job_roots_are_a_string_leaves_it_and_its_records_stay(self):
        self.job_roots_unread(os.path.join(self.tmp, "imported"))

    def test_a_run_in_a_workspace_whose_job_roots_are_null_leaves_it_and_its_records_stay(self):
        self.job_roots_unread(None)

    def test_a_run_in_a_workspace_whose_job_roots_hold_no_path_leaves_it_and_its_records_stay(self):
        self.job_roots_unread([1])

    def test_a_preview_that_ends_after_the_delete_leaves_no_row_for_the_deleted_job(self):
        d = self.roots_of([self.jobs], job_roots=os.path.join(self.tmp, "imported"))
        real, paused, resume = workspace._write_cache, threading.Event(), threading.Event()

        def late(*a, **k):                              # the preview's parse is written once the delete is done
            if threading.current_thread() is preview:
                paused.set(); resume.wait(10)
            return real(*a, **k)
        def asked():
            with contextlib.suppress(OSError):          # the run gone by the end of its look
                execution.deletion(["r1"], self.home, self.root)
        preview = threading.Thread(target=asked)
        with patch.object(workspace, "_write_cache", late):
            preview.start()
            self.assertTrue(paused.wait(10))
            execution.delete(["r1"], self.home, self.root)
            resume.set(); preview.join(10)
        self.assertEqual(workspace.job_index(workspace.load(self.home, d.name)), {})

    def test_a_refused_delete_of_several_runs_writes_nothing(self):
        r2 = self.run_("r2")
        self.roots_of([r2, 1])
        with self.assertRaisesRegex(ValueError, "r2 is in workspace d"):
            execution.delete(["r1", "r2"], self.home, self.root)
        self.assertFalse(os.path.exists(self.data))                                  # a's records of r1 not copied in
        self.assertTrue(os.path.isdir(self.jobs))

    def test_a_run_among_roots_that_are_not_all_paths_is_not_deleted(self):
        self.roots_of([self.jobs, 1])
        with self.assertRaisesRegex(ValueError, "workspace d.*repair its workspace.json"):
            execution.delete(["r1"], self.home, self.root)
        self.assertTrue(os.path.isdir(self.jobs))

    def test_a_registered_root_gone_keeps_the_judgements_and_says_so(self):
        gone = os.path.join(self.tmp, "gone"); _job_dir(gone, "job-z")
        workspace.create(self.home, [gone], label="d")
        shutil.rmtree(gone)
        self.assertEqual(self.unknown(), [f"Judgements kept because {gone}, a root of workspace d, cannot be found"])

    def test_a_copy_keeps_the_judgements_and_says_nothing(self):
        twin = os.path.join(self.tmp, "twin"); shutil.copytree(os.path.join(self.jobs, "job-a"), os.path.join(twin, "job-a"))
        workspace.create(self.home, [twin], label="d")
        self.assertEqual(self.unknown(), [])

    def test_a_copy_whose_config_cannot_be_read_keeps_the_judgements(self):
        cfg = os.path.join(self.jobs, "job-a", "config.json")
        _write_json(cfg, dict(json.load(open(cfg)), standard={"uuid": "11111111-2222-3333-4444-555555555555"}))
        uid = self.judged(self.jobs, "job-a")
        twin = os.path.join(self.tmp, "twin"); shutil.copytree(os.path.join(self.jobs, "job-a"), os.path.join(twin, "job-a"))
        workspace.create(self.home, [twin], label="d")
        with open(os.path.join(twin, "job-a", "config.json"), "w") as fh:
            fh.write('{"job_name": "job-a", "standard": {"uu')                          # cut short: whose it is, unknown
        self.assertNotEqual(self.uid("job-a", twin), uid)                              # the display parse derives another
        execution.delete(["r1"], self.home, self.root)
        self.assertTrue(store.job_dirs(self.data, [uid]))

    def test_a_copy_whose_folder_cannot_be_searched_keeps_the_judgements(self):
        uid = self.judged(self.jobs, "job-a")
        twin = os.path.join(self.tmp, "twin"); shutil.copytree(os.path.join(self.jobs, "job-a"), os.path.join(twin, "job-a"))
        workspace.create(self.home, [twin], label="d")
        inside = os.path.join(twin, "job-a", "")

        def denied(real):                               # its root listed, the folder without search permission
            def call(path, *a, **k):
                if isinstance(path, (str, os.PathLike)) and os.fspath(path).startswith(inside):
                    raise PermissionError(13, "Permission denied", path)
                return real(path, *a, **k)
            return call
        with patch.object(os, "stat", denied(os.stat)), patch("builtins.open", denied(open)):
            execution.delete(["r1"], self.home, self.root)
        self.assertTrue(store.job_dirs(self.data, [uid]))

    def test_another_job_of_the_same_name_does_not_keep_them(self):
        uid = self.judged(self.jobs, "job-a")
        other = os.path.join(self.tmp, "other"); _job_dir(other, "job-a")
        _write_json(os.path.join(other, "job-a", "result.json"), {"id": "j2", "started_at": "2026-09-05T00:00:00Z", "stats": {}})
        workspace.create(self.home, [other], label="d")
        self.assertNotEqual(self.uid("job-a", other), uid)
        execution.delete(["r1"], self.home, self.root)
        self.assertEqual(store.job_dirs(self.data, [uid]), [])

    def test_runs_of_one_launch_deleted_together_are_no_copy_of_each_other(self):
        uid = self.judged(self.jobs, "job-a")
        self.run_("r2")
        execution.delete(["r1", "r2"], self.home, self.root)
        self.assertEqual(store.job_dirs(self.data, [uid]), [])

    def test_a_run_that_stays_keeps_the_judgements_of_its_jobs(self):
        uid = self.judged(self.jobs, "job-a")
        r2 = os.path.dirname(self.run_("r2"))                                          # a copy of job-a, deleted with r1
        with patch.object(trash.os, "rename", self.refusing(r2, 13, "Permission denied")):
            got = execution.delete(["r1", "r2"], self.home, self.root)
        self.assertEqual((got["stays"], got["kept"]), (["r2"], [f"r2 stays in {os.path.realpath(r2)}: Permission denied, its owner or root can remove it"]))
        self.assertTrue(store.job_dirs(self.data, [uid]))
        with self.subTest("a root that cannot be listed when they are decided"), \
                patch.object(execution, "_copies", side_effect=PermissionError(13, "Permission denied")):
            _job_dir(os.path.join(r2, "jobs"), "job-a")                                 # whole again: job-a's last folder
            execution.delete(["r2"], self.home, self.root)
            self.assertTrue(store.job_dirs(self.data, [uid]))

    def test_a_copy_is_told_from_its_files_not_from_a_cached_parse(self):
        start = lambda d, at: _write_json(os.path.join(d, "result.json"), {"id": "j1", "started_at": at, "stats": {}})
        start(os.path.join(self.jobs, "job-a"), "2026-09-04T00:00:00Z")
        uid = self.judged(self.jobs, "job-a")
        twin = os.path.join(self.tmp, "twin"); _job_dir(twin, "job-a"); start(os.path.join(twin, "job-a"), "2026-09-05T00:00:00Z")
        d = workspace.create(self.home, [twin], label="d")
        workspace.load_jobs(d, d.roots)                                              # cached as another job
        res = os.path.join(twin, "job-a", "result.json"); st = os.stat(res)
        start(os.path.join(twin, "job-a"), "2026-09-04T00:00:00Z")                    # now a copy: same size, same time
        os.utime(res, ns=(st.st_atime_ns, st.st_mtime_ns))
        self.assertEqual(self.uid("job-a", twin), uid)
        execution.delete(["r1"], self.home, self.root)
        self.assertTrue(store.job_dirs(self.data, [uid]))

    def test_a_job_of_the_same_id_under_a_root_that_cannot_be_read_keeps_the_old_records(self):
        twin = os.path.join(self.tmp, "twin"); _job_dir(twin, "job-a")
        self.a.roots.append(twin); workspace.save(self.a); workspace.load_jobs(self.a, self.a.roots)
        os.rename(twin, twin + ".unmounted")
        workspace.load_jobs(self.a, [self.jobs])                                     # a page of the run's root alone
        self.assertEqual(sorted(e.get("job_id") for e in workspace.job_index(self.a).values()), ["job-a", "job-a", "job-b"])
        execution.delete(["r1"], self.home, self.root)
        self.assertEqual(len(store.job_dirs(self.a.dir, ["job-a"])), 2)

    def test_a_job_of_the_same_id_in_another_root_keeps_its_judgements(self):
        twin = os.path.join(self.tmp, "twin"); _job_dir(twin, "job-a")
        self.a.roots.append(twin); workspace.save(self.a); workspace.load_jobs(self.a, self.a.roots)
        execution.delete(["r1"], self.home, self.root)
        self.assertEqual(len(store.job_dirs(self.data, [self.uid("job-a", twin)])), 2)   # a copy: its records follow it
        self.assertEqual(store.job_dirs(self.b.dir, ["job-a"]), [])

    def test_a_job_of_the_same_id_deleted_from_another_root_keeps_none(self):
        twin = os.path.join(self.tmp, "twin"); _job_dir(twin, "job-a")
        self.a.roots.append(twin); workspace.save(self.a); workspace.load_jobs(self.a, self.a.roots)
        shutil.rmtree(os.path.join(twin, "job-a"))                                   # the older copy deleted by hand
        self.assertEqual(execution.deletion(["r1"], self.home, self.root)["judgements"], 2)
        execution.delete(["r1"], self.home, self.root)
        self.assertEqual(store.job_dirs(self.a.dir, ["job-a"]), [])

    def going(self, name, state="running", **kw):
        """The run *name*, recorded, and going in this process: live only for what a process holds."""
        self.run_(name, state=state, **kw)
        ex = next(e for e in execution.recorded_runs(self.root, look=True) if e.plan.name == name)
        execution.EXECUTIONS[ex.id] = ex
        return ex

    def test_a_run_still_going_is_refused(self):
        for state in execution.ALIVE:
            with self.subTest(state=state):
                ex = self.going("live", state)
                try:
                    with self.assertRaisesRegex(ValueError, f"live is {state}: stop it"):
                        execution.delete(["r1", "live"], self.home, self.root)
                    self.assertTrue(os.path.isdir(os.path.join(self.root, "live")))
                    self.assertTrue(os.path.isdir(os.path.join(self.root, "r1")))            # nothing of the launch goes
                finally:
                    del execution.EXECUTIONS[ex.id]       # its id holds the second: the next state's may be another
        self.run_("s1", host="ubuntu@10.0.0.4"); self.going("s2", host="ubuntu@10.0.0.5")
        calls = []
        with self.assertRaisesRegex(ValueError, "^s2 is running: stop it before you delete it$"):
            execution.delete(["s1", "s2"], self.home, self.root, copies={"ubuntu@10.0.0.4"}, run=lambda argv, timeout: calls.append(argv))
        self.assertEqual(calls, [])                                                          # nor a host's copy
        self.assertTrue(all(os.path.isdir(os.path.join(self.root, n)) for n in ("s1", "s2")))

    def test_the_registry_s_state_wins_over_the_record_s(self):
        ex = execution.Execution(execution.Plan(name="r1", script="true"), root=self.root, record={"state": "done"})
        ex.state = "running"; execution.EXECUTIONS[ex.id] = ex
        with self.assertRaisesRegex(ValueError, "is running"):
            execution.delete(["r1"], self.home, self.root)
        ex.state = "done"
        execution.delete(["r1"], self.home, self.root)
        self.assertNotIn(ex.id, execution.EXECUTIONS)

    def test_a_run_of_the_same_job_name_in_another_folder_leaves_the_job_read_by_its_head(self):
        """A run changes how a job is read only when its jobs folder holds it:
        r2 writes a job-a of its own. r1's, ended, is read by its head alone, by
        a page and by the deletion's read; r2's trial by trial at every load."""
        r2 = execution.Execution(execution.Plan(name="r2", script="true", jobs=[{"name": "job-a"}]), root=self.root)
        mine, its = os.path.join(self.jobs, "job-a"), _job_dir(r2.jobs, "job-a")
        for job in (mine, its):
            _write_json(os.path.join(job, "result.json"), {"id": "j1", "started_at": "2026-09-04T01:00:00Z", "finished_at": "2026-09-04T01:05:00Z",
                                                           "stats": {"n_running_trials": 0, "n_pending_trials": 0}})
        d = workspace.create(self.home, [r2.jobs], label="d")
        for ws in (self.a, self.b, d):
            workspace.load_jobs(ws, ws.roots)                                        # read once, as a page leaves them
        execution.EXECUTIONS[r2.id] = r2
        for state, finished, its_scans in (("running", None, 2), ("stopped", 1789773420.0, 1)):    # once ended, its end read once
            r2.state, r2.finished = state, finished
            with self.subTest(state), patch.object(workspace, "_signatures", wraps=workspace._signatures) as stated:
                for ws in (self.a, d, self.a, d):
                    workspace.load_jobs(ws, ws.roots, execution.run_ends())
                execution.deletion(["r1"], self.home, self.root)
                scans = [c.args[0] for c in stated.call_args_list]
                self.assertEqual((scans.count(mine), scans.count(its)), (0, its_scans))
        self.assertNotIn("run=", workspace.job_index(self.a)[mine]["head"])

    def test_only_a_run_folder_in_the_runs_root_is_deleted(self):
        outside = os.path.join(self.tmp, "outside"); _write_json(os.path.join(outside, execution.RECORD), {"plan": {}, "state": "done"})
        os.symlink(outside, os.path.join(self.root, "link"))
        os.makedirs(os.path.join(self.root, "bare"))                                # no record: not a run
        for name in ("../outside", "link", "bare", "", ".", "r1/jobs", os.path.join(self.tmp, "outside")):
            with self.subTest(name=name), self.assertRaisesRegex(ValueError, "is not a run Nullius made"):
                execution.delete([name], self.home, self.root)
        self.assertTrue(os.path.isfile(os.path.join(outside, execution.RECORD)))

    def test_a_root_is_a_run_s_own_folder_only_inside_the_runs_root(self):
        outside = os.path.join(self.tmp, "outside"); _write_json(os.path.join(outside, execution.RECORD), {"plan": {}, "state": "done"})
        os.symlink(outside, os.path.join(self.root, "link"))                        # a link out of the runs root
        os.symlink(self.jobs, os.path.join(self.tmp, "alias"))                      # a link into it: the run it resolves to
        os.makedirs(os.path.join(self.jobs, "job-a", "deeper"), exist_ok=True)
        for path, name in ((self.jobs, "r1"), (os.path.dirname(self.jobs), "r1"), (os.path.join(self.tmp, "alias"), "r1"),
                           (self.root, None), (os.path.join(self.root, "link"), None), (outside, None),
                           (os.path.join(self.jobs, "job-a"), None), (os.path.join(self.tmp, "elsewhere"), None)):
            with self.subTest(path=path):
                self.assertEqual(execution.run_of(path, self.root), name)

    def test_the_host_copy_goes_when_asked(self):
        self.run_("far", host="ubuntu@10.0.0.4")
        calls = []
        execution.delete(["far"], self.home, self.root, copies={"ubuntu@10.0.0.4"}, run=lambda argv, timeout: calls.append(argv) or (0, ""))
        self.assertEqual(calls[0][-2:], ["ubuntu@10.0.0.4", 'rm -rf "$HOME/.nullius/runs/far"'])
        self.run_("far", host="ubuntu@10.0.0.4"); calls.clear()
        execution.delete(["far"], self.home, self.root, run=lambda argv, timeout: calls.append(argv) or (0, ""))
        self.assertEqual(calls, [])

    def test_a_host_that_does_not_answer_keeps_its_copy_and_says_so(self):
        self.run_("far", host="ubuntu@10.0.0.4")
        gone = execution.delete(["far"], self.home, self.root, copies={"ubuntu@10.0.0.4"},
                                run=lambda argv, timeout: (255, "ssh: connect to host 10.0.0.4: No route"))
        self.assertEqual(gone["kept"], ["the copy of far on ubuntu@10.0.0.4 stays: ssh: connect to host 10.0.0.4: No route"])
        self.assertFalse(os.path.exists(os.path.join(self.root, "far")))

    def test_a_run_refused_at_the_name_check_leaves_the_host_s_folder(self):
        self.run_("far", state="failed", host="ubuntu@10.0.0.4", step="name")          # that folder on the host is another run's
        self.assertEqual(execution.deletion(["far"], self.home, self.root)["hosts"], {})

    def test_a_run_that_never_had_the_host_s_folder_leaves_it(self):
        for name, fields in (("new", {"checked": False}), ("old", {})):              # failed before its name was checked there
            self.run_(name, state="failed", host="ubuntu@10.0.0.4", step="credentials")
            path = os.path.join(self.root, name, execution.RECORD)
            with open(path) as fh:
                rec = json.load(fh)
            _write_json(path, {**rec, **fields})
        self.assertEqual(execution.deletion(["new", "old"], self.home, self.root)["hosts"], {})

    def test_a_sharded_launch_goes_whole_each_copy_from_its_own_host(self):
        roots = [self.run_(f"s{i}", host=f"ubuntu@10.0.0.{3 + i}", job=f"L-shard-{i}of2") for i in (1, 2)]
        ws = workspace.create(self.home, roots, label="d"); workspace.load_jobs(ws, ws.roots)
        for i in (1, 2):
            store.save(ws.dir, f"L-shard-{i}of2", "t0", {"questions": "v", "answers": {"q": 1}})
        asked = execution.deletion(["s1", "s2"], self.home, self.root)
        self.assertEqual((asked["hosts"], asked["workspaces"]), ({"ubuntu@10.0.0.4": 1, "ubuntu@10.0.0.5": 1}, ["d"]))
        calls = []
        gone = execution.delete(["s1", "s2"], self.home, self.root, copies={"ubuntu@10.0.0.4", "ubuntu@10.0.0.5"},
                                run=lambda argv, timeout: calls.append(argv[-2:]) or (0, ""))
        self.assertEqual(calls, [["ubuntu@10.0.0.4", 'rm -rf "$HOME/.nullius/runs/s1"'], ["ubuntu@10.0.0.5", 'rm -rf "$HOME/.nullius/runs/s2"']])
        self.assertEqual((gone["stays"], gone["kept"]), ([], []))
        for name in ("s1", "s2"):
            self.assertFalse(os.path.exists(os.path.join(self.root, name)))
        self.assertEqual(workspace.load(self.home, "d").roots, [])                     # both runs left it, neither wrote it back
        self.assertEqual(store.job_dirs(ws.dir, ["L-shard-1of2", "L-shard-2of2"]), [])

    @staticmethod
    def refusing(folder, code, why):
        """``os.rename`` refusing to move *folder*, as the kernel does: nothing moved."""
        real = os.rename
        def rename(src, dst, *a, **k):
            if os.path.realpath(src) == os.path.realpath(folder):
                raise OSError(code, why, src)
            return real(src, dst, *a, **k)
        return rename

    def test_a_folder_that_cannot_go_is_said_and_its_run_kept_whole(self):
        self.run_("s1", host="ubuntu@10.0.0.4"); self.run_("s2", host="ubuntu@10.0.0.5")
        s2 = os.path.realpath(os.path.join(self.root, "s2"))
        calls = []
        with patch.object(trash.os, "rename", self.refusing(s2, 13, "Permission denied")):
            gone = execution.delete(["s1", "s2"], self.home, self.root, copies={"ubuntu@10.0.0.4", "ubuntu@10.0.0.5"},
                                    run=lambda argv, timeout: calls.append(argv[-2]) or (0, ""))
        self.assertEqual((gone["stays"], gone["kept"]), (["s2"], [f"s2 stays in {s2}: Permission denied, its owner or root can remove it"]))
        self.assertEqual(calls, ["ubuntu@10.0.0.4"])                                     # s2's host copy stays with it
        self.assertFalse(os.path.exists(os.path.join(self.root, "s1"))); self.assertTrue(os.path.isdir(s2))

    def test_a_rename_refused_keeps_the_run_whole_and_deletes_again(self):
        folder = os.path.realpath(os.path.join(self.root, "r1"))
        whole = sorted(os.path.relpath(os.path.join(d, f), folder) for d, _, fs in os.walk(folder) for f in fs)
        for code, why in ((18, "Invalid cross-device link"), (16, "Device or resource busy"), (1, "Operation not permitted")):
            with self.subTest(why=why):
                with patch.object(trash.os, "rename", self.refusing(folder, code, why)):
                    self.assertEqual(execution.delete(["r1"], self.home, self.root)["stays"], ["r1"])
                self.assertEqual(sorted(os.path.relpath(os.path.join(d, f), folder) for d, _, fs in os.walk(folder) for f in fs), whole)
                self.assertEqual(sorted(w.name for w, _ in workspace.holding(self.home, folder)), ["a", "b"])   # its roots too
                self.assertEqual(trash.entries("run", execution._env(os.path.realpath(self.root), self.home)), [])
        self.assertEqual(execution.delete(["r1"], self.home, self.root)["stays"], [])
        self.assertFalse(os.path.exists(folder))

    @unittest.skipIf(os.geteuid() == 0, "root removes a read-only folder's files")
    def test_files_that_cannot_go_wait_in_deleting_and_go_at_the_next_start(self):
        jobs = os.path.realpath(self.jobs)
        os.chmod(jobs, 0o555)                                                            # as a root-owned container's output
        got = execution.delete(["r1"], self.home, self.root)
        env = execution._env(os.path.realpath(self.root), self.home)
        [entry] = trash.entries("run", env)
        os.chmod(os.path.join(entry, "jobs"), 0o755)
        self.assertEqual((got["stays"], got["kept"]), ([], [f"the files of r1 stay in {entry}: Permission denied; Nullius removes them at its next start"]))
        self.assertEqual([e.plan.name for e in execution.recorded_runs(self.root)], [])        # deleted: listed nowhere
        self.assertEqual(execution.sweep(self.root, self.home), [])
        self.assertEqual(trash.entries("run", env), [])

    @unittest.skipIf(os.geteuid() == 0, "root removes a read-only folder's files")
    def test_a_workspace_s_files_that_cannot_go_wait_in_deleting_and_go_at_the_next_start(self):
        os.chmod(self.b.jobs_dir, 0o555)
        kept = []
        self.assertTrue(workspace.delete(self.home, "b", kept))
        [entry] = trash.entries("workspace", execution._env(os.path.realpath(self.root), self.home))
        os.chmod(os.path.join(entry, "jobs"), 0o755)
        self.assertEqual(kept, [f"the files of b stay in {entry}: Permission denied; Nullius removes them at its next start"])
        self.assertFalse(os.path.exists(os.path.join(entry, "workspace.json")))          # gone with what could go
        self.assertEqual(execution.sweep(self.root, self.home), [])
        self.assertFalse(os.path.exists(entry))

    def test_a_run_a_workspace_still_lists_waits_in_deleting_and_is_taken_out_at_the_next_start(self):
        r1 = os.path.realpath(os.path.join(self.root, "r1"))
        with patch.object(workspace, "forget", side_effect=PermissionError(13, "Permission denied")):
            got = execution.delete(["r1"], self.home, self.root)
        self.assertEqual(got["kept"][:2], [f"workspace {n} still lists {r1}: Permission denied; Nullius takes it out at its next start" for n in "ab"])
        [entry] = trash.entries("run", execution._env(os.path.realpath(self.root), self.home))
        self.assertTrue(os.path.isfile(os.path.join(entry, execution.RECORD)))            # what the next start finds it by
        self.assertEqual(execution.sweep(self.root, self.home), [])
        self.assertEqual((workspace.holding(self.home, r1), os.path.exists(entry)), ([], False))


class Live(unittest.TestCase):
    """Delete refused while anything it covers is live, from what a process holds alone."""
    setUp, run_, going = RunDelete.setUp, RunDelete.run_, RunDelete.going

    def test_a_job_being_rerun_refuses_the_delete_until_its_lock_goes(self):
        lock = os.path.join(self.jobs, "job-a", ".work", "rerun.lock")
        os.makedirs(os.path.dirname(lock))
        with open(lock, "a") as held:
            fcntl.flock(held, fcntl.LOCK_EX)                                             # `nullius standard rerun` on it
            with self.assertRaisesRegex(ValueError, "^r1 has a job being rerun: delete it once that is done$"):
                execution.delete(["r1"], self.home, self.root)
            self.assertTrue(os.path.isfile(os.path.join(self.root, "r1", execution.RECORD)))
        self.assertEqual(execution.delete(["r1"], self.home, self.root)["stays"], [])     # its process ended: not live

    def test_a_run_copying_its_job_back_refuses_the_delete(self):
        ex = self.going("r2", state="done")
        go = threading.Event()
        ex._copying = threading.Thread(target=go.wait, args=(10,)); ex._copying.start()
        self.addCleanup(go.set)
        with self.assertRaisesRegex(ValueError, "^r2 is copying its job back: delete it once that is done$"):
            execution.delete(["r2"], self.home, self.root)
        go.set(); ex._copying.join(10)
        self.assertEqual(execution.delete(["r2"], self.home, self.root)["stays"], [])

    def test_a_record_left_running_by_a_process_that_ended_is_not_live(self):
        self.run_("r2", state="running")                                                 # no process follows it here
        self.assertEqual(execution.delete(["r2"], self.home, self.root)["stays"], [])

    def test_a_workspace_with_a_run_going_is_not_deleted(self):
        ex = self.going("r2")
        ex.workspace = "c"
        with self.assertRaisesRegex(ValueError, "^c stays: its run r2 is running. Delete it once that has ended.$"):
            workspace.delete(self.home, "c")
        self.assertIsNotNone(workspace.load(self.home, "c"))
        ex.state = "done"
        self.assertTrue(workspace.delete(self.home, "c"))

    def test_deleting_is_hidden_from_every_listing(self):
        env = execution._env(os.path.realpath(self.root), self.home)
        with patch.object(trash, "remove", side_effect=OSError(13, "Permission denied")):       # left in .deleting
            execution.delete(["r1"], self.home, self.root)
        self.assertEqual(len(trash.entries("run", env)), 1)
        self.assertEqual([e.plan.name for e in execution.recorded_runs(self.root)], [])
        self.run_("r2")
        self.assertEqual(execution._scanned(self.home, os.path.realpath(self.root)), [*workspace.walked(workspace.load(self.home, "a")),
                         *workspace.walked(workspace.load(self.home, "c")), os.path.join(os.path.realpath(self.root), "r2", "jobs")])
        with patch.object(trash, "remove", side_effect=OSError(13, "Permission denied")):
            workspace.delete(self.home, "b")
        self.assertEqual(len(trash.entries("workspace", env)), 1)
        self.assertEqual(sorted(w.name for w in workspace.list_all(self.home)), ["a", "c"])
        self.assertEqual(sorted(w.name for w in workspace.every(self.home)), ["a", "c"])


# A Delete killed at one point, in a process of its own: os._exit, as a kill leaves it.
KILLED = """
import os, shutil, sys
sys.path.insert(0, sys.argv[1])
from unittest.mock import patch
from nullius import execution, trash, workspace
from nullius.judge import store
kind, root, home, data, point = sys.argv[2:7]
die = lambda *a, **k: os._exit(9)
def after(real, n=1):
    calls = []
    def call(*a, **k):
        real(*a, **k); calls.append(1)
        if len(calls) >= n:
            os._exit(9)
    return call
points = {
    "intent": (os, "rename", die),                                      # its intent written, not moved
    "moved": (execution, "_detach", die),                               # in .deleting, still in its workspaces
    "detached": (execution, "_forget_judgements", die),                 # out of them, its judgements still there
    "judged": (store, "remove", after(store.remove)),                   # one judgement folder of two gone
    "files": (trash.shutil, "rmtree", after(shutil.rmtree)),            # its jobs gone, its records still there
    "ws-moved": (workspace, "finish", die),                             # a workspace in .deleting, its judgements in it
    "ws-kept": (workspace.shutil, "move", after(shutil.move)),          # one of its two judgement folders archived
    "ws-files": (os, "unlink", lambda p, *a, unlink=os.unlink, **k:     # its files gone, workspace.json too, its intent left
                 os._exit(9) if os.path.basename(str(p)) == trash.INTENT else unlink(p, *a, **k)),
}
with patch.object(store, "home", return_value=data), patch.object(*points[point]):
    if kind == "run":
        execution.delete(["r1"], home, root)
    else:
        workspace.delete(home, "b")
sys.exit(0)
"""


class KilledDelete(unittest.TestCase):
    """A kill at each point of a Delete leaves the run whole under its name, or in
    ``.deleting`` and finished at the next start, as an uninterrupted Delete leaves it;
    each cleanup step, run again on what a kill left, ends the same."""
    setUp, run_, judged, uid = RunDelete.setUp, RunDelete.run_, RunDelete.judged, RunDelete.uid

    def kill(self, kind, point):
        app = os.path.dirname(os.path.dirname(os.path.abspath(execution.__file__)))
        done = subprocess.run([sys.executable, "-c", KILLED, app, kind, self.root, self.home, self.data, point],
                              capture_output=True, text=True, timeout=120)
        self.assertEqual(done.returncode, 9, done.stderr)

    def entries(self, kind):
        return trash.entries(kind, execution._env(os.path.realpath(self.root), self.home))

    def test_a_run_killed_at_each_step_is_whole_or_finished_at_the_next_start(self):
        r1 = os.path.realpath(os.path.join(self.root, "r1"))
        for point in ("intent", "moved", "detached", "judged", "files"):
            with self.subTest(point=point):
                if not os.path.isdir(r1):
                    self.jobs = self.run_("r1")
                    for ws in (self.a, self.b):
                        workspace.add_roots(workspace.load(self.home, ws.name), [self.jobs])
                uid = self.judged(self.jobs, "job-a")
                store.save(self.data, uid, "t0", {"questions": "v", "answers": {"q": 1}}, lane="llm")   # two folders
                self.kill("run", point)
                if point == "intent":                                                   # whole under its name, listed
                    self.assertEqual(self.entries("run"), [])
                    self.assertIn("r1", [e.plan.name for e in execution.recorded_runs(self.root)])
                    self.assertEqual(sorted(w.name for w, _ in workspace.holding(self.home, r1)), ["a", "b"])
                    self.assertEqual(execution.sweep(self.root, self.home), [])
                    execution.delete(["r1"], self.home, self.root)
                else:                                                                   # in .deleting, listed nowhere
                    self.assertEqual(len(self.entries("run")), 1)
                    self.assertFalse(os.path.exists(r1))
                    self.assertEqual([e.plan.name for e in execution.recorded_runs(self.root)], [])
                    self.assertEqual(execution.sweep(self.root, self.home), [])         # the next start
                self.assertEqual(self.entries("run"), [])
                self.assertEqual(workspace.holding(self.home, r1), [])
                self.assertEqual(store.job_dirs(self.data, [uid]), [])
                self.assertEqual(execution.sweep(self.root, self.home), [])             # again: nothing left to do

    def test_a_run_killed_before_its_judgements_keeps_those_a_copy_needs(self):
        uid = self.judged(self.jobs, "job-a")
        twin = os.path.join(self.tmp, "twin"); shutil.copytree(os.path.join(self.jobs, "job-a"), os.path.join(twin, "job-a"))
        workspace.create(self.home, [twin], label="d")
        self.kill("run", "detached")
        self.assertEqual(execution.sweep(self.root, self.home), [])
        self.assertTrue(store.job_dirs(self.data, [uid]))                                 # a copy is in d
        self.assertEqual(self.entries("run"), [])

    def test_a_run_killed_before_its_judgements_goes_though_a_workspace_root_is_missing(self):
        uid = self.judged(self.jobs, "job-a")
        away = os.path.join(self.tmp, "unplugged"); os.makedirs(away)
        workspace.create(self.home, [away], label="d"); os.rmdir(away)
        self.kill("run", "detached")
        self.assertEqual(execution.sweep(self.root, self.home), [f"Judgements of r1 kept because {away}, a root of workspace d, cannot be found"])
        self.assertTrue(store.job_dirs(self.data, [uid]))
        self.assertEqual(self.entries("run"), [])                                         # its files do not wait for the root
        self.assertEqual(execution.sweep(self.root, self.home), [])

    def archived(self):
        kept = os.path.join(self.data, "judgements-of-deleted-workspaces")
        return sorted(os.path.relpath(os.path.join(d, f), os.path.join(kept, os.path.relpath(d, kept).split(os.sep)[0]))
                      for d, _, fs in os.walk(kept) for f in fs if f.endswith(".json")) if os.path.isdir(kept) else []

    def test_a_workspace_killed_at_each_step_keeps_every_judgement(self):
        whole = sorted(os.path.relpath(os.path.join(d, f), self.b.dir) for r in store.ROOTS.values()
                       for d, _, fs in os.walk(os.path.join(self.b.dir, r)) for f in fs if f.endswith(".json"))
        for point in ("ws-moved", "ws-kept", "ws-files"):
            with self.subTest(point=point):
                if os.path.isdir(os.path.join(self.data, "judgements-of-deleted-workspaces")):
                    shutil.rmtree(os.path.join(self.data, "judgements-of-deleted-workspaces"))
                if workspace.load(self.home, "b") is None:
                    self.b = workspace.create(self.home, [self.jobs], label="b")
                    for job in ("job-a", "job-b"):
                        store.save(self.b.dir, job, "t0", {"questions": "v", "answers": {"q": 1}})
                        store.save(self.b.dir, job, "t0", {"questions": "v", "answers": {"q": 1}}, lane="llm")
                self.kill("workspace", point)
                self.assertIsNone(workspace.load(self.home, "b"))
                self.assertEqual(len(self.entries("workspace")), 1)
                self.assertEqual(execution.sweep(self.root, self.home), [])
                self.assertEqual(self.entries("workspace"), [])
                self.assertEqual(self.archived(), whole)                                  # none lost, none twice
                self.assertEqual(execution.sweep(self.root, self.home), [])

    def test_an_entry_whose_intent_cannot_be_read_is_left_whole_and_said(self):
        self.kill("run", "moved")
        [entry] = self.entries("run")
        os.remove(os.path.join(entry, trash.INTENT))
        self.assertEqual(execution.sweep(self.root, self.home), [f"{entry} is left as it is: what it was cannot be read"])
        self.assertTrue(os.path.isfile(os.path.join(entry, execution.RECORD)))
        self.assertEqual(sorted(w.name for w, _ in workspace.holding(self.home, os.path.join(os.path.realpath(self.root), "r1"))), ["a", "b"])


class Copies(unittest.TestCase):
    """Judgements are never dropped while a copy of their job may still need them (#824)."""
    setUp, run_, judged = RunDelete.setUp, RunDelete.run_, RunDelete.judged

    def twin(self):
        twin = os.path.join(self.tmp, "twin"); shutil.copytree(os.path.join(self.jobs, "job-a"), os.path.join(twin, "job-a"))
        return twin

    def test_a_root_that_goes_and_comes_back_during_the_scan_keeps_them_and_says_why(self):
        uid = self.judged(self.jobs, "job-a")
        twin = self.twin(); workspace.create(self.home, [twin], label="d")
        real = parse.find_job_dirs
        def moved_meanwhile(roots, *a, **k):                                             # listed, then gone at the parser's look
            os.rename(twin, twin + ".away")
            try:
                return real(roots, *a, **k)
            finally:
                os.rename(twin + ".away", twin)
        with patch.object(execution.parse, "find_job_dirs", moved_meanwhile):
            got = execution.delete(["r1"], self.home, self.root)
        self.assertTrue(store.job_dirs(self.data, [uid]))
        self.assertEqual([k for k in got["kept"] if k.startswith("Judgements kept")], [f"Judgements kept because {twin} cannot be read: No such file or directory"])

    def test_a_copy_registered_during_the_scan_is_found_before_they_go(self):
        uid = self.judged(self.jobs, "job-a")
        twin, real = self.twin(), execution._copies
        def registered_meanwhile(*a, **k):
            found = real(*a, **k)
            if not workspace.load(self.home, "d"):
                workspace.create(self.home, [twin], label="d")                            # outside the lock: the scan missed it
            return found
        with patch.object(execution, "_copies", registered_meanwhile):
            got = execution.delete(["r1"], self.home, self.root)
        self.assertTrue(store.job_dirs(self.data, [uid]))
        self.assertEqual([k for k in got["kept"] if k.startswith("Judgements kept")], [])

    def test_a_profile_held_longer_than_a_deadline_is_waited_for_and_they_go(self):
        uid = self.judged(self.jobs, "job-a")
        env, real, taken = execution._env(os.path.realpath(self.root), self.home), execution._copies, threading.Event()
        def hold():                                                                      # as `nullius migrate --apply` does
            with identity.held(env=env):
                taken.set(); time.sleep(0.3)
        def held_meanwhile(*a, **k):
            found = real(*a, **k)
            threading.Thread(target=hold).start(); self.assertTrue(taken.wait(10))
            return found
        with patch.object(execution, "_copies", held_meanwhile), patch.object(execution.ondisk, "deadline", lambda: time.monotonic() + 0.05):
            got = execution.delete(["r1"], self.home, self.root)
        self.assertEqual(([k for k in got["kept"] if k.startswith("Judgements kept")], store.job_dirs(self.data, [uid])), ([], []))


class Leftovers(unittest.TestCase):
    """What a launch killed after its decision leaves in the runs folder (#809)."""
    setUp, run_ = RunDelete.setUp, RunDelete.run_

    def test_a_decision_no_mark_names_goes_at_the_next_start(self):
        root = os.path.realpath(self.root)
        stray, named = os.path.join(root, ".launch-" + "a" * 32), os.path.join(root, ".launch-" + "c" * 32)
        half = os.path.join(root, "." + "b" * 32 + ".part")
        _write_json(stray, {"token": "a" * 32, "state": "committed"}); _write_json(half, {})
        _write_json(named, {"token": "c" * 32, "state": "committed"})
        _write_json(os.path.join(root, "r2", execution.RESERVED), {"decision": named, "token": "c" * 32})
        self.assertEqual(execution.sweep(self.root, self.home), [])
        self.assertEqual([os.path.exists(p) for p in (stray, half, named)], [False, False, True])

    def test_every_decision_stays_while_a_mark_cannot_be_read(self):
        root = os.path.realpath(self.root)
        stray = os.path.join(root, ".launch-" + "a" * 32); _write_json(stray, {"token": "a" * 32, "state": "committed"})
        os.makedirs(os.path.join(root, "r2", execution.RESERVED))                        # not a file: what it names is unknown
        self.assertEqual(execution.sweep(self.root, self.home), [])
        self.assertTrue(os.path.exists(stray))


class RunSize(unittest.TestCase):
    setUp, run_ = RunDelete.setUp, RunDelete.run_

    def _grow(self):
        with open(os.path.join(self.jobs, "job-a", "tau3-bench__t0__abc", "result.json"), "a") as fh:
            fh.write(" " * 1000)

    def test_a_run_going_is_walked_at_each_ask_an_ended_one_once_it_moves_and_delete_always_afresh(self):
        ex = execution.Execution(execution.Plan(name="r1", script="true"), root=self.root, record={"state": "done"})
        first = execution.run_size(ex)
        self.assertEqual(first, execution.size_of(ex.dir))
        self._grow()                                            # deep in a trial: the listing keeps what it read
        self.assertEqual(execution.run_size(ex), first)
        self.assertEqual(execution.deletion(["r1"], self.home, self.root)["bytes"], first + 1000)
        _write_json(os.path.join(ex.dir, "nullius.log"), {})    # its folder moves: walked again
        self.assertEqual(execution.run_size(ex), execution.size_of(ex.dir))
        ex = execution.Execution(execution.Plan(name="r1", script="true"), root=self.root, record={"state": "running"})
        first = execution.run_size(ex)
        self._grow()                                            # still going: walked at each ask
        self.assertEqual(execution.run_size(ex), first + 1000)


class Owners(unittest.TestCase):
    def test_several_records_naming_a_job_give_it_the_newest_and_the_first_listed_of_a_tie(self):
        def rec(name, started, *jobs):
            plan = execution.Plan(name=name, script="true", jobs=[{"name": j} for j in jobs])
            return execution.Execution(plan, root=tempfile.gettempdir(), record={"id": name, "state": "done", "started": started})
        recs = [rec("old", 1, "a", "b"), rec("tie-1", 5, "b", "c"), rec("tie-2", 5, "b", "c"), rec("new", 9, "a"), rec("older", 3, "a", "c")]
        with patch.dict(execution.EXECUTIONS, {e.id: e for e in recs}, clear=True):
            owner = execution.owners()
            for job in "abcd":
                found = [e for e in recs if any(j["name"] == job for j in e.plan.jobs)]
                before = max(found, key=lambda e: e.started) if found else None     # Reference scan: once per job.
                self.assertIs(owner.get(job), before)
                self.assertIs(execution.writing(execution.writers().get(job, ()), job), before)
        self.assertEqual({j: e.id for j, e in owner.items()}, {"a": "new", "b": "tie-1", "c": "tie-1"})


class SizeOf(unittest.TestCase):
    def test_a_file_gone_since_the_walk_counts_nothing(self):
        d = tempfile.mkdtemp(); self.addCleanup(shutil.rmtree, d)
        for name, data in (("run.json", b"{}"), ("run.json.tmp", b"12345")):
            with open(os.path.join(d, name), "wb") as fh:
                fh.write(data)
        real = os.walk
        def walk(path):                                         # the run replaces its record between the listing and the stat
            for entry in real(path):
                os.remove(os.path.join(d, "run.json.tmp"))
                yield entry
        with patch.object(execution.os, "walk", walk):
            self.assertEqual(execution.size_of(d), 2)


if __name__ == "__main__":
    unittest.main()
