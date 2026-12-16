"""Judgements kept in a workspace before they were kept by job
(``<workspace>/judgements{,-llm}/<job id>/``) are still read: copied into the
user's store under the job's identity, the old files left as they are; a
trial judged in two workspaces keeps both records, the newer shown."""
from __future__ import annotations

import json
import os
import shutil
import tempfile
import unittest
import uuid
from types import SimpleNamespace as NS
from unittest.mock import patch

from nullius import workspace
from nullius.judge import questions as Q, store
from nullius.runs import parse, uid as job_uid

from tests.test_workspace import _job_dir

FIXTURE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures", "judge", "workspace-store")


def rec(asked_at, choice="x"):
    return {"questions": Q.VERSION, "answers": {"q": {"choice": choice}}, "asked_at": asked_at}


def job(job_id, uid, trials=("t0",)):
    return NS(job_id=job_id, uid=uid, dataset="", dataset_path="", trials=[NS(trial_name=t, key=t, n_retries=0) for t in trials])


class Adopt(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="nullius-judge-adopt-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.home = os.path.join(self.tmp, "data")
        patcher = patch.object(store, "home", return_value=self.home); patcher.start(); self.addCleanup(patcher.stop)
        self.a, self.b = (os.path.join(self.tmp, n) for n in "ab")

    def test_a_record_kept_in_a_workspace_is_read_under_the_job_and_its_file_stays(self):
        shutil.copytree(FIXTURE, self.a)                                            # a workspace's store as it was kept before
        before = open(os.path.join(self.a, "judgements", "job-x", "t0.json")).read()
        for _ in range(2):                                                          # twice: nothing added the second time
            store.adopt(self.a, job("job-x", "uid-1"))
        self.assertEqual(store.load(self.home, "uid-1", "t0")["answers"]["failure_cause"]["choice"], "agent_error")
        self.assertEqual(store.load(self.home, "uid-1", "t0", lane="llm")["answers"]["failure_cause"]["choice"], "environment_error")
        with open(os.path.join(self.home, "judgements", "uid-1", "t0.json")) as f:
            self.assertEqual(list(json.load(f)), ["judgement.questions.v2", store.ADOPTED])
        self.assertEqual(open(os.path.join(self.a, "judgements", "job-x", "t0.json")).read(), before)

    def test_a_trial_judged_in_two_workspaces_shows_the_newer_and_keeps_the_other(self):
        store.save(self.a, "job-x", "t0", rec("2026-01-02T00:00:00Z", "newer"))
        store.save(self.b, "job-x", "t0", rec("2026-01-01T00:00:00Z", "older"))
        for ws in (self.b, self.a, self.b):
            store.adopt(ws, job("job-x", "uid-1"))
        self.assertEqual(store.load(self.home, "uid-1", "t0")["answers"]["q"]["choice"], "newer")
        kept = [r["answers"]["q"]["choice"] for _, _, _, r in store.all_records(self.home, "uid-1")]
        self.assertEqual(sorted(kept), ["newer", "older"])

    def test_two_jobs_of_one_id_in_a_workspace_each_get_its_record(self):
        store.save(self.a, "job-x", "t0", rec("2026-01-01T00:00:00Z"))
        for uid in ("uid-1", "uid-2"):
            store.adopt(self.a, job("job-x", uid))
        self.assertEqual([bool(store.load(self.home, u, "t0")) for u in ("uid-1", "uid-2")], [True, True])

    def test_a_task_score_kept_as_a_job_is_read_by_its_dataset(self):
        store.save(self.a, "task:/ds/bench", "fix@abc", rec("2026-01-01T00:00:00Z"))
        run = job("run-1", "uid-1"); run.dataset, run.dataset_path = "bench", "/ds/bench"
        store.adopt(self.a, run)
        self.assertTrue(store.load(self.home, "/ds/bench", "fix@abc", lane=store.TASKS))

    def test_deleting_a_workspace_keeps_its_judgements(self):
        root = os.path.join(self.tmp, "jobs"); _job_dir(root, "job-a")
        ws = workspace.create(os.path.join(self.tmp, "ws"), [root], label="w")
        [j] = workspace.load_jobs(ws, ws.roots)
        store.save(ws.dir, "job-a", j.trials[0].trial_name, rec("2026-01-01T00:00:00Z"))
        store.save(ws.dir, "job-gone", "t0", rec("2026-01-01T00:00:00Z"))          # a job its roots no longer reach
        workspace.delete(os.path.dirname(ws.dir), ws.name)
        self.assertFalse(os.path.exists(ws.dir))
        self.assertTrue(store.load(self.home, j.uid, j.trials[0].trial_name))
        [kept] = os.listdir(os.path.join(self.home, "judgements-of-deleted-workspaces"))
        self.assertTrue(os.path.isfile(os.path.join(self.home, "judgements-of-deleted-workspaces", kept, "judgements", "job-gone", "t0.json")))

    def test_an_earlier_try_is_read_under_its_own_name(self):
        store.save(self.a, "job-x", "t0.try-1", rec("2026-01-01T00:30:00Z", "first try"))        # judged before starts were kept
        store.save(self.a, "job-x", "t0", rec("2026-01-01T01:30:00Z", "last try"))
        run = job("job-x", "uid-1"); run.trials[0].n_retries = 1
        old = store.overlay(self.a, run)
        for name, read in (("read", lambda t, **k: store.load(self.home, "uid-1", t, old=old, **k)),
                           ("copied", lambda t, **k: store.load(self.home, "uid-1", t, **k))):
            with self.subTest(name):
                if name == "copied":
                    store.adopt(self.a, run)
                self.assertEqual(read("t0.try-1", started="S1")["answers"]["q"]["choice"], "first try")
                self.assertEqual(read("t0", started="S2")["answers"]["q"]["choice"], "last try")

    def test_a_pair_kept_under_the_older_spelling_is_read_before_the_move(self):
        name = store.pair_key("t0", "t1")
        d = os.path.join(self.a, "judgements", "job-x"); os.makedirs(d)
        with open(os.path.join(d, store._SAFE.sub("_", name) + ".json"), "w") as f:
            json.dump({Q.VERSION: rec("2026-01-01T00:00:00Z", "pair")}, f)
        run = job("job-x", "uid-1")
        self.assertEqual(store.load(self.home, "uid-1", name, old=store.overlay(self.a, run))["answers"]["q"]["choice"], "pair")

    def test_a_record_copied_once_is_not_copied_again_after_a_save_changed_it(self):
        store.save(self.a, "job-x", "t0", rec("2026-01-01T00:00:00Z"))
        run = job("job-x", "uid-1")
        store.adopt(self.a, run)
        store.save(self.home, "uid-1", "t0", dict(rec("2026-01-02T00:00:00Z"), answers={"other": {"choice": "y"}}))
        store.adopt(self.a, run)
        shown = store.load(self.home, "uid-1", "t0", old=store.overlay(self.a, run))
        self.assertEqual(set(shown["answers"]), {"q", "other"})
        with open(os.path.join(self.home, "judgements", "uid-1", "t0.json")) as f:
            self.assertEqual(sorted(json.load(f)), [Q.VERSION, store.ADOPTED])           # no second slot of the same record

    def test_an_old_file_that_holds_no_object_is_skipped(self):
        d = os.path.join(self.a, "judgements", "job-x"); os.makedirs(d)
        for name, body in (("t0", [1, 2]), ("t1", {Q.VERSION: [1]})):
            with open(os.path.join(d, name + ".json"), "w") as f:
                json.dump(body, f)
        run = job("job-x", "uid-1", trials=("t0", "t1"))
        self.assertIsNone(store.load(self.home, "uid-1", "t0", old=store.overlay(self.a, run)))
        store.adopt(self.a, run)
        self.assertEqual(list(store.all_records(self.home, "uid-1")), [])

    def test_a_store_file_that_cannot_be_read_is_never_written_over(self):
        store.save(self.a, "job-x", "t0", rec("2026-01-01T00:00:00Z"))
        path = os.path.join(self.home, "judgements", "uid-1", "t0.json"); os.makedirs(os.path.dirname(path))
        with open(path, "w") as f:
            f.write('{"judgement.questions.v2": {"questi')                                  # cut short
        for name, write in (("a save", lambda: store.save(self.home, "uid-1", "t0", rec("2026-01-02T00:00:00Z"))),
                            ("a copy", lambda: store.adopt(self.a, job("job-x", "uid-1")))):
            with self.subTest(name), self.assertRaises(store.Unreadable):
                write()
            self.assertEqual(open(path).read(), '{"judgement.questions.v2": {"questi')

    def test_the_move_waits_for_a_root_that_cannot_be_read(self):
        root = os.path.join(self.tmp, "jobs"); _job_dir(root, "job-a")
        home_dir = os.path.join(self.tmp, "ws")
        ws = workspace.create(home_dir, [root], label="w")
        [j] = workspace.load_jobs(ws, ws.roots)
        store.save(ws.dir, "job-a", j.trials[0].trial_name, rec("2026-01-01T00:00:00Z"))
        os.rename(root, root + ".away")
        self.assertEqual(store.move(home_dir), ["w (a root cannot be read)"])
        self.assertFalse(store.moved(ws.dir))
        with self.assertRaisesRegex(ValueError, "cannot be read"):
            workspace.delete(home_dir, ws.name)
        self.assertTrue(os.path.isdir(ws.dir))
        os.rename(root + ".away", root)
        real = os.scandir
        def unlisted(p="."):                       # a root without permission: there, but its jobs cannot be listed
            if isinstance(p, str) and os.path.realpath(p) == os.path.realpath(root):
                raise PermissionError(13, "Permission denied", p)
            return real(p)
        with patch("os.scandir", unlisted), self.assertRaisesRegex(ValueError, "cannot be read"):
            workspace.delete(home_dir, ws.name)
        self.assertTrue(os.path.isdir(ws.dir))
        self.assertEqual(store.move(home_dir), [])
        self.assertTrue(store.moved(ws.dir))
        self.assertEqual(store.old_stores(home_dir, exact=True), [])
        self.assertTrue(store.load(self.home, j.uid, j.trials[0].trial_name))

    def test_a_workspace_is_moved_only_once_every_old_file_was_read_and_found_its_job(self):
        root = os.path.join(self.tmp, "jobs"); _job_dir(root, "job-a")
        home_dir = os.path.join(self.tmp, "ws")
        ws = workspace.create(home_dir, [root], label="w")
        [j] = workspace.load_jobs(ws, ws.roots)
        t0, t1 = (t.trial_name for t in j.trials)
        store.save(ws.dir, "job-a", t0, rec("2026-01-01T00:00:00Z", "here"))
        store.save(ws.dir, "job-gone", "t0", rec("2026-01-01T00:00:00Z", "gone"))   # its folder away for now
        with open(os.path.join(ws.dir, "judgements", "job-a", t1 + ".json"), "w") as f:
            f.write('{"v2": {')                                                          # cut short
        self.assertEqual(store.move(home_dir), ["w (1 file cannot be read, 1 record of no job found)"])
        self.assertFalse(store.moved(ws.dir))
        self.assertEqual(store.old_stores(home_dir, exact=True), [(ws, 3)])
        self.assertTrue(store.load(self.home, j.uid, t0))                                # what could go, went
        _job_dir(root, "job-gone")
        [gone] = [g for g in workspace.load_jobs(ws, ws.roots) if g.job_id == "job-gone"]
        self.assertEqual(store.load(self.home, gone.uid, "t0", old=store.overlay(ws.dir, gone))["answers"]["q"]["choice"], "gone")
        os.remove(os.path.join(ws.dir, "judgements", "job-a", t1 + ".json"))              # repaired by hand
        store.save(ws.dir, "job-a", t1, rec("2026-01-01T00:00:00Z", "repaired"))
        self.assertEqual(store.move(home_dir), [])
        self.assertTrue(store.moved(ws.dir))
        self.assertEqual(store.overlay(ws.dir, gone), {})
        store.save(ws.dir, "job-a", "restored", rec("2026-01-01T00:00:00Z"))            # a store brought back later
        self.assertFalse(store.moved(ws.dir))
        self.assertEqual([n for _, n in store.old_stores(home_dir, exact=True)], [4])

    def test_a_moved_workspace_is_read_again_once_a_file_changes_or_a_folder_cannot_be_listed(self):
        root = os.path.join(self.tmp, "jobs"); _job_dir(root, "job-a")
        home_dir = os.path.join(self.tmp, "ws")
        ws = workspace.create(home_dir, [root], label="w")
        [j] = workspace.load_jobs(ws, ws.roots)
        t0 = j.trials[0].trial_name
        store.save(ws.dir, "job-a", t0, rec("2026-01-01T00:00:00Z", "first"))
        self.assertEqual(store.move(home_dir), [])
        self.assertTrue(store.moved(ws.dir))
        store.save(ws.dir, "job-a", t0, dict(rec("2026-01-02T00:00:00Z"), answers={"later": {"choice": "y"}}))   # an older Nullius, in place
        self.assertFalse(store.moved(ws.dir))
        self.assertIn("later", store.load(self.home, j.uid, t0, old=store.overlay(ws.dir, j))["answers"])
        self.assertEqual(store.move(home_dir), [])
        real = os.scandir
        def unlisted(p="."):
            if isinstance(p, str) and os.path.basename(p) == "job-a":
                raise PermissionError(13, "Permission denied", p)
            return real(p)
        with patch("os.scandir", unlisted):
            self.assertFalse(store.moved(ws.dir))
            self.assertEqual(store.move(home_dir), ["w (a folder cannot be read)"])
        old = os.path.join(ws.dir, "judgements", "job-a", t0 + ".json"); kept = open(old, "rb").read()

        def made_again():                                                            # its records alike, byte for byte
            w = workspace.create(home_dir, [root], label="w")
            os.makedirs(os.path.dirname(old)); open(old, "wb").write(kept)
            return w
        with self.subTest("renamed, then another made under its name"):
            self.assertEqual(store.move(home_dir), [])
            workspace.rename(home_dir, ws, "w2")
            self.assertTrue(store.moved(ws.dir))
            again = made_again()
            self.assertFalse(store.moved(again.dir))
        with self.subTest("deleted, then another made under its name"):
            self.assertEqual(store.move(home_dir), [])
            workspace.delete(home_dir, again.name)
            self.assertFalse(store.moved(made_again().dir))
        with self.subTest("a job's older folder forgotten"):
            self.assertEqual(store.move(home_dir), [])
            store.forget(ws.dir, [os.path.join(ws.dir, "judgements-llm")])
            self.assertFalse(store.moved(ws.dir))
        with self.subTest("a version that holds no record"):
            open(os.path.join(ws.dir, "judgements", "job-a", t0 + ".json"), "w").write(json.dumps({Q.VERSION: [1]}))
            self.assertIn("w2 (1 file cannot be read)", store.move(home_dir))
            self.assertFalse(store.moved(ws.dir))

    def test_a_record_two_jobs_of_one_id_share_is_moved_to_neither_and_still_shown_on_both(self):
        r1, r2 = (os.path.join(self.tmp, r) for r in ("r1", "r2"))
        _job_dir(r1, "job-x"); _job_dir(r2, "job-x")
        with open(os.path.join(r2, "job-x", "result.json"), "w") as f:
            json.dump({"id": "j2", "started_at": "2026-09-05T00:00:00Z", "stats": {}}, f)
        home_dir = os.path.join(self.tmp, "ws")
        ws = workspace.create(home_dir, [r1, r2], label="w")
        jobs = workspace.load_jobs(ws, ws.roots)
        self.assertEqual(len({j.uid for j in jobs}), 2)
        t0 = jobs[0].trials[0].trial_name
        store.save(ws.dir, "job-x", t0, rec("2026-01-01T00:00:00Z"))
        self.assertEqual(store.move(home_dir), ["w (1 record two jobs share)"])
        self.assertFalse(os.path.isdir(os.path.join(self.home, "judgements")) and
                         [d for d in os.listdir(os.path.join(self.home, "judgements")) if not d.startswith(".")])
        self.assertEqual([bool(store.load(self.home, j.uid, t0, old=store.overlay(ws.dir, j))) for j in jobs], [True, True])
        workspace.delete(home_dir, ws.name)                                         # nor by a delete: kept whole beside
        self.assertFalse(os.path.isdir(os.path.join(self.home, "judgements")))
        [kept] = os.listdir(os.path.join(self.home, "judgements-of-deleted-workspaces"))
        self.assertTrue(os.path.isfile(os.path.join(self.home, "judgements-of-deleted-workspaces", kept, "judgements", "job-x", t0 + ".json")))

    def test_a_job_of_the_same_name_still_starting_may_own_them_too(self):
        r1, r2 = (os.path.join(self.tmp, r) for r in ("r1", "r2"))
        _job_dir(r1, "job-x")
        home_dir = os.path.join(self.tmp, "ws")
        ws = workspace.create(home_dir, [r1, r2], label="w")
        [j] = workspace.load_jobs(ws, ws.roots)                                     # parsed before the other came
        os.makedirs(os.path.join(r2, "job-x"))
        with open(os.path.join(r2, "job-x", "config.json"), "w") as f:
            json.dump({"job_name": "job-x", "agents": [{"name": "oracle"}]}, f)
        t0 = j.trials[0].trial_name
        store.save(ws.dir, "job-x", t0, rec("2026-01-01T00:00:00Z"))
        self.assertEqual(store.move(home_dir), ["w (1 record of a job still starting)"])
        self.assertFalse(os.path.isdir(os.path.join(self.home, "judgements", j.uid)))
        self.assertEqual(store.single(store.owners(ws, names={"job-x"})), {})

    def test_a_finished_job_whose_config_cannot_be_read_owns_none_of_them(self):
        r1 = os.path.join(self.tmp, "r1")
        d = _job_dir(r1, "job-x")
        home_dir = os.path.join(self.tmp, "ws")
        ws = workspace.create(home_dir, [r1], label="w")
        t0 = workspace.load_jobs(ws, ws.roots)[0].trials[0].trial_name
        store.save(ws.dir, "job-x", t0, rec("2026-01-01T00:00:00Z"))
        with open(os.path.join(d, "config.json"), "w") as f:
            f.write('{"job_name": "job-x", "agents"')                              # the display parse still derives one
        self.assertTrue(parse.parse_job(d).uid)
        self.assertEqual(store.move(home_dir), ["w (1 record of a job that cannot be read)"])
        self.assertFalse(os.path.isdir(os.path.join(self.home, "judgements")) and
                         [n for n in os.listdir(os.path.join(self.home, "judgements")) if not n.startswith(".")])
        self.assertEqual(store.adopt_owned(ws), set())

    def test_deleting_a_workspace_keeps_the_failure_analyses_of_its_imports(self):
        from nullius.runs import failure_analysis as fa
        home_dir = os.path.join(self.tmp, "ws")
        root = os.path.join(self.tmp, "atif")                                       # not there: unmounted
        ws = workspace.create(home_dir, [root], label="w")
        j = _job_dir(ws.imports_dir, "atif__x")
        fa.update(j, lambda a: a.set_label("t0", "agent", by="me"))
        for check in (workspace.check_deletable, workspace.delete):
            with self.assertRaisesRegex(ValueError, "cannot be read"):
                check(home_dir, ws.name)
        os.makedirs(root)
        workspace.delete(home_dir, ws.name)
        [kept] = os.listdir(os.path.join(self.home, "judgements-of-deleted-workspaces"))
        self.assertTrue(os.path.isfile(os.path.join(self.home, "judgements-of-deleted-workspaces", kept, "imported", "atif__x", fa.FILE)))

    def test_a_moved_workspace_is_not_deleted_while_a_root_cannot_be_read(self):
        root = os.path.join(self.tmp, "r1")
        _job_dir(root, "job-x")
        home_dir = os.path.join(self.tmp, "ws")
        ws = workspace.create(home_dir, [root], label="w")
        store.save(ws.dir, "job-x", workspace.load_jobs(ws, ws.roots)[0].trials[0].trial_name, rec("2026-01-01T00:00:00Z"))
        self.assertEqual(store.move(home_dir), [])
        os.rename(root, root + "-away")
        with self.assertRaisesRegex(ValueError, "cannot be read"):
            workspace.delete(home_dir, ws.name)
        self.assertTrue(os.path.isdir(ws.dir))

    def test_a_workspace_whose_imports_cannot_all_be_listed_is_not_deleted(self):
        from nullius.runs import failure_analysis as fa
        home_dir = os.path.join(self.tmp, "ws")
        ws = workspace.create(home_dir, [], label="w")
        j = _job_dir(ws.imports_dir, "atif__x")
        fa.update(j, lambda a: a.set_label("t0", "agent", by="me"))
        real = os.scandir
        def unlisted(p="."):
            if isinstance(p, str) and os.path.realpath(p) == os.path.realpath(j):
                raise PermissionError(13, "Permission denied", p)
            return real(p)
        with patch("os.scandir", unlisted), self.assertRaisesRegex(ValueError, "cannot be read"):
            workspace.delete(home_dir, ws.name)
        self.assertTrue(os.path.isfile(os.path.join(j, fa.FILE)))

    def test_a_save_or_a_copy_for_a_job_deleted_meanwhile_writes_nothing(self):
        gone = os.path.join(self.tmp, "deleted-job")
        store.save(self.a, "job-x", "t0", rec("2026-01-01T00:00:00Z"))
        run = job("job-x", "uid-1"); run.dir = gone
        for name, write in (("a save", lambda: store.save(self.home, "uid-1", "t0", rec("2026-01-02T00:00:00Z"), job_dir=gone)),
                            ("a copy", lambda: store.adopt(self.a, run))):
            with self.subTest(name), self.assertRaises(store.Gone):
                write()
            self.assertFalse(os.path.exists(os.path.join(self.home, "judgements", "uid-1")))

    def _saved_before_793(self, root_is_job=True, lane="decision"):
        """A workspace of the job `pair` (its root `pair/`, or the folder holding it), and a record saved
        under the identity it derived before #793 from the folder "": a copy of it renamed derives it too."""
        root, home_dir = os.path.join(self.tmp, "jobs"), os.path.join(self.tmp, "ws")
        pair = _job_dir(root, "pair")
        ws = workspace.create(home_dir, [pair + os.sep if root_is_job else root], label="w")
        [j] = workspace.load_jobs(ws, ws.roots)
        files = []
        for n in ("config.json", "result.json"):
            with open(os.path.join(pair, n), encoding="utf-8") as fh:
                files.append(json.load(fh))
        f = dict(job_uid.facts(pair, *files), folder="")
        old = str(uuid.uuid5(job_uid.NS_JOB, json.dumps(f, sort_keys=True, separators=(",", ":"))))
        name = "job:" + old if lane == store.TASKS else old
        self.t0 = j.trials[0].task_base + "@3a826e8bb00afa4e" if lane == store.TASKS else j.trials[0].trial_name   # its slot
        self._before(name, self.t0, "before", lane)
        return home_dir, pair, j, old

    def _before(self, name, trial, choice, lane="decision", **more):
        """A record as the version before #793 wrote it: no start, no `store.STORED`, and no list."""
        path = store._paths(self.home, name, trial, lane)[0]
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as fh:
            json.dump({Q.VERSION: dict(rec("2026-01-01T00:00:00Z", choice), **more)}, fh, indent=1)
        return path

    def _copy(self, pair, home_dir, folder="copy"):
        shutil.copytree(pair, os.path.join(self.tmp, "other", folder))
        return workspace.create(home_dir, [os.path.join(self.tmp, "other")], label="v")

    def test_a_record_under_an_identity_from_before_793_moves_when_asked_to_its_one_owner(self):
        for root_is_job, lane in ((True, "decision"), (False, "decision"), (True, "llm"), (True, store.TASKS)):
            with self.subTest(root_is_job=root_is_job, lane=lane):
                self.tmp = tempfile.mkdtemp(prefix="nullius-judge-adopt-"); self.addCleanup(shutil.rmtree, self.tmp, True)
                self.home = os.path.join(self.tmp, "data")
                patcher = patch.object(store, "home", return_value=self.home); patcher.start(); self.addCleanup(patcher.stop)
                home_dir, _, j, old = self._saved_before_793(root_is_job, lane)
                name, t0 = ("job:" if lane == store.TASKS else "") + j.uid, self.t0
                self.assertIsNone(store.load(self.home, name, t0, lane=lane))           # never merged on its own
                self.assertEqual([(w.label, n) for w, n in store.old_stores(home_dir, hint=True)], [("Earlier job identities", 0)])
                self.assertEqual([(w.label, n) for w, n in store.old_stores(home_dir, exact=True)], [("Earlier job identities", 1)])
                self.assertEqual(store.move(home_dir), [])
                self.assertEqual(store.load(self.home, name, t0, lane=lane)["answers"]["q"]["choice"], "before")
                self.assertTrue(store.load(self.home, ("job:" if lane == store.TASKS else "") + old, t0, lane=lane))  # kept
                self.assertEqual(store.old_stores(home_dir, exact=True), [])
                self.assertEqual(store.old_stores(home_dir, hint=True), [])              # the first-load prompt: settled
                self.assertEqual(len(store.old_stores(home_dir)), 1)                     # Settings: Move still there

    def test_a_record_under_an_identity_from_before_793_two_jobs_derive_is_named_never_moved(self):
        home_dir, pair, j, old = self._saved_before_793()
        self._copy(pair, home_dir)
        line = f"Earlier job identity {old}, which several jobs may own: {pair}, {os.path.join(self.tmp, 'other', 'copy')}"
        for _ in range(2):
            self.assertEqual(store.move(home_dir), [line + " (1 record)"])
        self.assertEqual([(w.label, n) for w, n in store.old_stores(home_dir, exact=True)], [(line, 1)])
        self.assertIsNone(store.load(self.home, j.uid, j.trials[0].trial_name))

    def test_a_record_under_an_identity_from_before_793_stays_while_another_owner_cannot_be_ruled_out(self):
        home_dir, pair, j, old = self._saved_before_793()
        t0 = j.trials[0].trial_name
        real_open, real_lstat = open, os.lstat
        for how in ("damaged", "roots that are no list", "denied"):
            with self.subTest("a workspace cannot be read", how=how):           # the copy in it would be a second owner
                other = self._copy(pair, home_dir)
                manifest = os.path.join(other.dir, "workspace.json")
                with open(manifest, encoding="utf-8") as fh:
                    data = json.load(fh)
                with open(manifest, "w", encoding="utf-8") as fh:
                    fh.write("{" if how == "damaged" else json.dumps(dict(data, roots=None) if how != "denied" else data))
                def denied(f, *a, real=None, **k):                               # its folder cannot be searched
                    if how == "denied" and isinstance(f, str) and f.startswith(other.dir + os.sep):
                        raise PermissionError(13, "Permission denied", f)
                    return real(f, *a, **k)
                with patch("builtins.open", lambda *a, **k: denied(*a, real=real_open, **k)), \
                        patch("os.lstat", lambda *a, **k: denied(*a, real=real_lstat, **k)):
                    self.assertEqual(store.move(home_dir), [f"Earlier job identities (workspace {other.name} cannot be read)"])
                    self.assertEqual([w.label for w, _ in store.old_stores(home_dir, exact=True)],
                                     [f"Earlier job identities (workspace {other.name} cannot be read)"])
                self.assertIsNone(store.load(self.home, j.uid, t0))
                shutil.rmtree(other.dir); shutil.rmtree(os.path.join(self.tmp, "other"))
        def denied_ws(f, real, d, *a, **k):
            if isinstance(f, str) and f.startswith(d + os.sep):
                raise PermissionError(13, "Permission denied", f)
            return real(f, *a, **k)
        with self.subTest("a root is away, then back"):
            away = pair + ".away"
            os.rename(pair, away)                                                    # its only owner unseen: unfinished
            self.assertEqual([(w.label, n) for w, n in store.old_stores(home_dir, exact=True)],
                             [("Earlier job identities (a root or a job cannot be read)", 0)])
            self.assertEqual(store.move(home_dir), ["Earlier job identities (a root or a job cannot be read)"])
            os.rename(away, pair)
            [ws] = workspace.list_all(home_dir)
            with patch("builtins.open", lambda f, *a, **k: denied_ws(f, real_open, ws.dir, *a, **k)), \
                    patch("os.lstat", lambda f, *a, **k: denied_ws(f, real_lstat, ws.dir, *a, **k)):
                self.assertEqual(store.move(home_dir), [f"Earlier job identities (workspace {ws.name} cannot be read)"])
            self.assertEqual([w.label for w, _ in store.old_stores(home_dir, exact=True)], ["Earlier job identities"])
        with self.subTest("a folder of judgements cannot be listed"):
            real, lane = os.listdir, os.path.join(self.home, "judgements-llm")
            def denied(p="."):
                if isinstance(p, str) and os.path.realpath(p) == os.path.realpath(lane):
                    raise PermissionError(13, "Permission denied", p)
                return real(p)
            os.makedirs(lane, exist_ok=True)
            with patch("os.listdir", denied):
                self.assertEqual([w.label for w, _ in store.old_stores(home_dir, exact=True)],
                                 ["Earlier job identities (a folder of judgements cannot be listed)"])
                self.assertEqual(store.move(home_dir), ["Earlier job identities (a folder of judgements cannot be listed)"])
            self._before(old, t0, "llm", lane="llm")                                    # saved before #793
            lane = os.path.join(self.home, "judgements-llm", old)                   # its own folder this time
            with patch("os.listdir", denied):
                self.assertEqual(store.move(home_dir), ["Earlier job identities (1 folder cannot be listed)"])
            self.assertTrue(store.load(self.home, j.uid, t0))                           # the other lane's went
            shutil.rmtree(lane)
            os.remove(os.path.join(self.home, "judgements", j.uid, t0 + ".json"))
        with self.subTest("a job holds that identity now"):
            mine = self._copy(pair, home_dir, "declared")
            cfg = os.path.join(self.tmp, "other", "declared", "config.json")
            with open(cfg, encoding="utf-8") as fh:
                data = json.load(fh)
            with open(cfg, "w", encoding="utf-8") as fh:
                json.dump(dict(data, nullius={"source": old}), fh)
            self.assertEqual((store.old_stores(home_dir, exact=True), store.move(home_dir)), ([], []))
            self.assertIsNone(store.load(self.home, j.uid, t0))
            workspace.delete(home_dir, mine.name)
        self.assertEqual(store.move(home_dir), [])
        self.assertEqual(store.load(self.home, j.uid, t0)["answers"]["q"]["choice"], "before")

    def test_a_page_reads_no_workspace_for_them_and_offers_only_folders_no_save_wrote(self):
        home_dir, folder = os.path.join(self.tmp, "ws"), str(uuid.uuid4())
        with patch.object(store, "stray", side_effect=AssertionError("a job was read")):
            self.assertEqual(store.old_stores(home_dir), [])
            store.save(self.home, str(uuid.uuid4()), "t0", rec("2026-01-01T00:00:00Z"))   # a fresh save: never prompted
            self.assertEqual(store.old_stores(home_dir, hint=True), [])
            self.assertEqual(len(store.old_stores(home_dir)), 1)                         # Settings keeps Move
            os.makedirs(os.path.join(self.home, "judgements-llm", folder))              # one from before
            self.assertEqual([(w.label, n) for w, n in store.old_stores(home_dir, hint=True)], [("Earlier job identities", 0)])
            with open(os.path.join(self.home, "judgements", store.SETTLED), "w") as fh:
                fh.write(f"judgements/{folder}\n")                                        # the same name in another lane
            self.assertEqual(len(store.old_stores(home_dir, hint=True)), 1)
            with open(os.path.join(self.home, "judgements", store.CURRENT), "wb") as fh:
                fh.write(b"\xff\xfe")                                                     # damaged list: offered
            self.assertEqual(len(store.old_stores(home_dir, hint=True)), 1)
        self.assertEqual(store.old_stores(home_dir, exact=True), [])                      # read when the dialog opens: none from before

    def test_a_record_under_an_identity_from_before_793_its_destination_refuses_stays_for_later(self):
        home_dir, pair, j, old = self._saved_before_793()
        t0 = j.trials[0].trial_name
        dest = os.path.join(self.home, "judgements", j.uid, t0 + ".json")
        os.makedirs(os.path.dirname(dest))
        with open(dest, "w") as fh:
            fh.write('{"~adopted": 1}')                                                # damaged: left as it is
        self.assertEqual([(w.label, n) for w, n in store.old_stores(home_dir, exact=True)],
                         [("Earlier job identities (a file cannot be read)", 1)])
        self.assertEqual(store.move(home_dir), ["Earlier job identities (1 file cannot be read)"])
        self.assertEqual(open(dest).read(), '{"~adopted": 1}')
        os.remove(dest)
        with patch("nullius.ondisk.locked", side_effect=PermissionError(13, "Permission denied")):
            self.assertEqual(store.move(home_dir), ["Earlier job identities (1 file cannot be written)"])
        self.assertEqual(store.move(home_dir), [])
        self.assertEqual(store.load(self.home, j.uid, t0)["answers"]["q"]["choice"], "before")

    def test_a_folder_this_version_saved_to_is_never_recovered_as_an_earlier_identity(self):
        home_dir, pair, j, old = self._saved_before_793()
        t0, folder = j.trials[0].trial_name, os.path.join(self.home, "judgements", old)
        store.save(self.home, old, "t-new", rec("2026-06-01T00:00:00Z", "new"))          # a job declaring it saved: mixed
        line = f"Earlier job identities saved to since, never copied: {folder}"
        self.assertEqual([w.label for w, _ in store.old_stores(home_dir, exact=True)], [line])
        self.assertEqual(store.move(home_dir), [line])
        shutil.rmtree(folder); os.remove(os.path.join(self.home, "judgements", store.CURRENT))
        store.save(self.home, old, t0, rec("2026-06-01T00:00:00Z", "new"))               # only this version's
        self.assertEqual((store.old_stores(home_dir, exact=True), store.move(home_dir)), ([], []))
        self.assertIsNone(store.load(self.home, j.uid, t0))

    def test_a_verdict_this_version_saved_is_never_moved_whatever_the_list(self):
        """A job declaring B's earlier identity saves under it: its verdict is never B's, however the list missed it."""
        home_dir, pair, j, old = self._saved_before_793()
        t0, listed = j.trials[0].trial_name, os.path.join(self.home, "judgements", store.CURRENT)
        def saved_during_the_scan(*a, real=store.stray):
            found = real(*a)
            store.save(self.home, old, "t-new", rec("2026-06-01T00:00:00Z", "new"))
            return found
        for schedule in ("before the list", "the list unreadable", "during the move"):
            with self.subTest(schedule):
                if schedule != "during the move":
                    if schedule == "the list unreadable":
                        with open(listed, "wb") as fh:
                            fh.write(b"\xff\xfe")
                    store.save(self.home, old, "t-new", rec("2026-06-01T00:00:00Z", "new"))
                    os.remove(listed)                                                     # gone, or access back: an empty list
                with patch.object(store, "stray", saved_during_the_scan if schedule == "during the move" else store.stray):
                    self.assertEqual(store.move(home_dir), [])
                self.assertEqual(store.load(self.home, j.uid, t0)["answers"]["q"]["choice"], "before")
                self.assertIsNone(store.load(self.home, j.uid, "t-new"))
                shutil.rmtree(os.path.join(self.home, "judgements", j.uid))
                os.remove(os.path.join(self.home, "judgements", old, "t-new.json"))
                for f in (listed, os.path.join(self.home, "judgements", store.SETTLED)):
                    if os.path.exists(f):
                        os.remove(f)

    def test_a_partial_save_keeps_a_record_from_before_whole_under_a_derived_identity(self):
        for name, apart in ((str(uuid.uuid5(job_uid.NS_JOB, "x")), True), (str(uuid.uuid4()), False)):   # a declared one is never earlier
            with self.subTest(apart=apart):
                path = self._before(name, "t0", "B")
                store.save(self.home, name, "t0", dict(rec("2026-06-01T00:00:00Z"), answers={"r": {"choice": "A"}}))
                self.assertEqual(sorted(store.load(self.home, name, "t0")["answers"]), ["r"] if apart else ["q", "r"])
                with open(path, encoding="utf-8") as fh:
                    kept = [r["answers"] for r in json.load(fh).values() if isinstance(r, dict) and not r.get(store.STORED)]
                self.assertEqual(kept, [{"q": {"choice": "B"}}] if apart else [])

    def test_a_record_with_a_damaged_start_is_reported_and_its_neighbours_move(self):
        home_dir, pair, j, old = self._saved_before_793()
        self._before(old, "t-bad", "bad", trial_started_at=["2026"])
        self.assertEqual([(w.label, n) for w, n in store.old_stores(home_dir, exact=True)],
                         [("Earlier job identities", 1), ("Earlier job identities (a file cannot be read)", 1)])
        self.assertEqual(store.move(home_dir), ["Earlier job identities (1 file cannot be read)"])
        self.assertEqual(store.load(self.home, j.uid, j.trials[0].trial_name)["answers"]["q"]["choice"], "before")

    def test_an_unknown_owner_is_told_from_the_records_not_the_list(self):
        home_dir, pair, j, old = self._saved_before_793()
        [ws] = workspace.list_all(home_dir)
        manifest = os.path.join(ws.dir, "workspace.json")
        with open(manifest, encoding="utf-8") as fh:
            data = json.load(fh)
        with open(manifest, "w", encoding="utf-8") as fh:
            json.dump(dict(data, roots=None), fh)
        with open(os.path.join(self.home, "judgements", store.CURRENT), "w") as fh:
            fh.write(f"judgements/{old}\n")
        line = f"Earlier job identities (workspace {ws.name} cannot be read)"
        self.assertEqual([w.label for w, _ in store.old_stores(home_dir, exact=True)], [line])
        self.assertEqual(store.move(home_dir), [line])

    def test_a_verdict_copied_already_is_not_copied_again_for_its_mark(self):
        home_dir, pair, j, old = self._saved_before_793()
        t0 = j.trials[0].trial_name
        store.save(self.home, j.uid, t0, rec("2026-01-01T00:00:00Z", "before"))           # the same verdict, marked
        self.assertEqual((store.old_stores(home_dir, exact=True), store.move(home_dir)), ([], []))
        with open(os.path.join(self.home, "judgements", j.uid, t0 + ".json"), encoding="utf-8") as fh:
            self.assertEqual([k for k in json.load(fh) if k != store.ADOPTED], [Q.VERSION])

    def test_an_unreadable_list_of_folders_written_is_left_as_it_is(self):
        listed = os.path.join(self.home, "judgements", store.CURRENT)
        os.makedirs(os.path.dirname(listed))
        with open(listed, "wb") as fh:
            fh.write(b"\xff\xfe")
        store.save(self.home, str(uuid.uuid4()), "t0", rec("2026-01-01T00:00:00Z"))
        with open(listed, "rb") as fh:
            self.assertEqual(fh.read(), b"\xff\xfe")


if __name__ == "__main__":
    unittest.main()
