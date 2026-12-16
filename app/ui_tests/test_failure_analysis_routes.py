"""The job page's Filtered score: a switch per kind of accepted flag, off by default, and the adjusted rate of the
job without the trials of the tasks those switches set aside."""
from __future__ import annotations

import json
import re
import tempfile
import unittest
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch

from nullius import NO_VALUE, workspace
from nullius.judge import store
from tests.test_reconcile import record
from nullius.runs import failure_analysis as fa, parse
from .test_routes import web


def plain_job(root: Path, job_id: str, rewards: dict):
    """A job of one agent: per trial name, its task and its reward."""
    job = root / job_id
    job.mkdir(parents=True)
    (job / "config.json").write_text(json.dumps({
        "job_name": job_id, "agents": [{"name": "agent-a", "model_name": "model-a"}],
        "datasets": [{"name": "bench", "n_tasks": len({t for t, _ in rewards.values()})}]}))
    (job / "result.json").write_text(json.dumps({"stats": {"n_trials": len(rewards)}}))
    for name, (task, reward) in rewards.items():
        t = job / name
        (t / "verifier").mkdir(parents=True)
        (t / "verifier" / "reward.txt").write_text(str(reward))
        (t / "result.json").write_text(json.dumps({
            "task_name": f"bench/{task}", "trial_name": name, "source": "bench",
            "verifier_result": {"rewards": {"reward": reward}}}))
    return job


class FilteredScore(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory(prefix="nullius-filtered-")
        tmp = Path(cls.temp.name)
        # five trials, two solved: 40%; without t2 (flawed) 50%; without t2 and t3 (ambiguous) 67%
        job = plain_job(tmp / "jobs", "run-a", {"t1__1": ("t1", 1), "t1__2": ("t1", 0), "t2__1": ("t2", 0),
                                                "t3__1": ("t3", 0), "t4__1": ("t4", 1)})
        plain_job(tmp / "jobs", "run-b", {"t1__1": ("t1", 1)})
        c = plain_job(tmp / "jobs", "run-c", {"t1__1": ("t1", 1), "t2__1": ("t2", 0)})     # every task flagged
        fa.update(str(c), lambda x: (x.set_flag("t1", "flawed", "x", by="ann"), x.set_flag("t2", "flawed", "x", by="ann")))
        d = plain_job(tmp / "jobs", "run-d", {"t1__1": ("t1", 1)})                         # only a pending flag
        fa.update(str(d), lambda x: x.set_flag("t1", "flawed", "x", by="bot", source="import:feasibility"))
        e = plain_job(tmp / "jobs", "run-e", {"t1__1": ("t1", 1)})                         # a file that cannot be read
        (e / fa.FILE).write_text("{not json")
        f = plain_job(tmp / "jobs", "run-f", {"t1__1": ("t1", 1)})
        fa.update(str(f), lambda x: x.set_flag("t1", "ambiguous", "two readings", by="ann"))
        g = plain_job(tmp / "jobs", "run-g", {"t1__1": ("t1", 1)})
        result = g / "t1__1" / "result.json"
        body = json.loads(result.read_text()); body["task_checksum"] = "v2"; result.write_text(json.dumps(body))
        fa.update(str(g), lambda x: x.set_flag("t1", "flawed", "x", by="ann", task_version="v1"))
        a = fa.Analysis()
        a.set_flag("t2", "flawed", "unreachable", by="ann")
        a.set_flag("t3", "ambiguous", "two_readings", by="ann")
        fa.update(str(job), lambda x: x.flags.update(a.flags))
        fa.update(str(job), lambda x: x.set_label("t2__1", "evaluator", by="ann", note="expected answer is wrong"))
        cls.stack = ExitStack()
        cls.stack.enter_context(patch.object(web.shared, "WS_HOME", str(tmp / "ws")))
        cls.stack.enter_context(patch.dict(web.app.config, TESTING=True))
        cls.stack.enter_context(patch.dict(web.shared.STATE, {"workspace": None, "roots": [], "label": "", "job_roots": []}))
        cls.ws = workspace.create(str(tmp / "ws"), [str(tmp / "jobs")], label="filtered")
        web.shared.open_workspace(cls.ws)
        cls.client = web.app.test_client()

    @classmethod
    def tearDownClass(cls):
        cls.stack.close()
        cls.temp.cleanup()

    def page(self, path):
        r = self.client.get(path); self.addCleanup(r.close)
        self.assertEqual(r.status_code, 200, path)
        return r.get_data(as_text=True)

    def filtered_rate(self, html):
        m = re.search(r'id="filtered-rate"[^>]*>Filtered score <b>([^<]*)</b>', html)
        return m and m.group(1)

    def test_a_job_with_no_accepted_flag_or_an_unreadable_file_shows_no_switch(self):
        for run in ("run-b", "run-d", "run-e"):
            html = self.page(f"/job/{run}")
            self.assertNotIn('id="filtered-score"', html, run)
            self.assertNotIn('>Exclude:</span>', html, run)
        stale = self.page("/job/run-g")
        self.assertIn('id="filter-other-version"', stale)
        self.assertNotIn('>Exclude:</span>', stale)
        self.assertNotIn('class="filter-choice"', stale)

    def test_the_switches_are_off_by_default_and_the_adjusted_rate_is_unchanged(self):
        html = self.page("/job/run-a")
        self.assertIn('id="filter-flawed"', html)
        self.assertIn('id="filter-ambiguous"', html)
        self.assertIn('>Exclude:</span>', html)
        self.assertIn('> Flawed</label>', html)
        self.assertIn('> Ambiguous</label>', html)
        self.assertIn('aria-label="Exclude 1 flawed task"', html)
        self.assertIn('aria-label="Exclude 1 ambiguous task"', html)
        self.assertIsNone(self.filtered_rate(html))
        self.assertIn('id="adjusted-rate">40%', html)

    def test_every_combination_is_on_the_page_for_switching_in_place(self):
        html = self.page("/job/run-a?flawed=1")
        rates = re.findall(r'<p class="filtered-rate"( id="filtered-rate"| hidden) data-kinds="([^"]*)"[^>]*>Filtered score <b>([^<]*)</b>', html)
        self.assertEqual(rates, [(' id="filtered-rate"', "flawed", "50%"), (" hidden", "ambiguous", "50%"),
                                 (" hidden", "flawed,ambiguous", "67%")])
        self.assertIn('data-kind="flawed" checked', html)

    def test_a_switch_the_page_does_not_offer_is_off(self):
        for run, present, absent in (("run-c", "flawed", "ambiguous"), ("run-f", "ambiguous", "flawed")):
            with self.subTest(run=run):
                html = self.page(f"/job/{run}?flawed=1&ambiguous=1")
                self.assertNotIn(f'id="filter-{absent}"', html)
                self.assertIn(f'id="filter-{present}"', html)
                self.assertIn(f'id="filtered-rate" data-kinds="{present}"', html)

    def test_each_switch_sets_its_tasks_aside(self):
        flawed = self.page("/job/run-a?flawed=1")
        self.assertEqual(self.filtered_rate(flawed), "50%")
        self.assertIn('id="adjusted-rate">40%', flawed)
        self.assertIn('data-kind="flawed" checked', flawed)
        self.assertIn('data-kind="ambiguous">', flawed)
        self.assertEqual(self.filtered_rate(self.page("/job/run-a?flawed=1&ambiguous=1")), "67%")
        self.assertIsNone(self.filtered_rate(self.page("/job/run-a?flawed=0")))

    def test_the_switches_keep_the_pages_other_query_values(self):
        html = self.page("/job/run-a?outcome=failed&flawed=1")
        self.assertIn('<input type="hidden" name="outcome" value="failed">', html)
        self.assertNotIn('<input type="hidden" name="flawed"', html)

    def test_with_every_task_left_out_there_is_no_rate(self):
        self.assertEqual(self.filtered_rate(self.page("/job/run-c?flawed=1")), NO_VALUE)

    def test_the_trial_table_tags_flagged_tasks_and_labelled_trials(self):
        html = self.page("/job/run-a")
        self.assertRegex(html, r'<tr data-outcome="[^"]*"[^>]*data-trial="t2__1" data-task-flag="flawed"')
        self.assertRegex(html, r'<span class="tflag tf-flawed" data-tip="Task flagged flawed: unreachable">flawed</span>')
        self.assertRegex(html, r'<span class="tflag tf-ambiguous" data-tip="Task flagged ambiguous: two_readings">ambiguous</span>')
        self.assertIn('<span class="tlabel" data-tip="Why it failed, set by ann: expected answer is wrong">evaluator</span>', html)
        self.assertEqual(html.count('class="tflag'), 2)                # t1 and t4 are not flagged
        self.assertRegex(html, r'<td class="fa"><span class="tflag tf-flawed"')   # its own column, after the outcome
        self.assertIn('>User judge</span></th>', html)
        self.assertNotIn('>User judge</span></th>', self.page("/job/run-b"))     # no flag, no label: no column

    def test_the_rows_of_tasks_left_out_follow_the_switches(self):
        self.assertIn('<table class="tt" data-leave-out="">', self.page("/job/run-a"))
        self.assertIn('<table class="tt" data-leave-out="flawed ambiguous">', self.page("/job/run-a?flawed=1&ambiguous=1"))

    def test_a_pending_flag_is_tagged_but_never_left_out(self):
        html = self.page("/job/run-d")
        self.assertIn('class="tflag tf-flawed tf-pending"', html)
        self.assertIn('flawed · pending</span>', html)
        self.assertNotIn('data-task-flag=', html)
        self.assertIn('<table class="tt">', html)



class FailureTab(unittest.TestCase):
    """The trial page's User judge tab: a label for a failed trial, a flag for its task, written by a form."""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="nullius-failure-tab-")
        self.addCleanup(self.temp.cleanup)
        tmp = Path(self.temp.name)
        self.job = plain_job(tmp / "jobs", "run-t", {"t1__1": ("t1", 1), "t2__1": ("t2", 0),
                                                     "t3__1": ("t3", 0), "t3__2": ("t3", 0)})
        self.units = plain_job(tmp / "jobs", "run-u", {"u__1": ("group-1", 1), "u__2": ("group-1", 0)})
        for name, unit in (("u__1", "group/1"), ("u__2", "group-1")):       # two units, one display name
            result = self.units / name / "result.json"
            result.write_text(json.dumps(dict(json.loads(result.read_text()), standard={"unit": unit})))
        stack = ExitStack()
        self.addCleanup(stack.close)
        stack.enter_context(patch.object(web.shared, "WS_HOME", str(tmp / "ws")))
        stack.enter_context(patch.object(store, "home", return_value=str(tmp / "data")))
        stack.enter_context(patch.dict(web.app.config, TESTING=True))
        stack.enter_context(patch.dict(web.shared.STATE, {"workspace": None, "roots": [], "label": "", "job_roots": []}))
        stack.enter_context(patch.object(fa, "who", lambda: "Ann"))
        web.shared.open_workspace(workspace.create(str(tmp / "ws"), [str(tmp / "jobs")], label="tab"))
        self.client = web.app.test_client()
        with self.client.session_transaction() as session:
            session["csrf"] = "tab-test"

    def page(self, path):
        r = self.client.get(path); self.addCleanup(r.close)
        self.assertEqual(r.status_code, 200, path)
        return r.get_data(as_text=True)

    def post(self, trial, **data):
        r = self.client.post(f"/failure/run-t/{trial}", data={"csrf": "tab-test", **data})
        self.addCleanup(r.close)
        return r

    def test_the_tab_sits_after_the_judges_and_asks_for_a_label_only_on_a_failed_trial(self):
        failed = self.page("/trial/run-t/t2__1")
        self.assertIn('id="tab-failure"', failed)
        self.assertLess(failed.index('id="tab-llm-judge"'), failed.index('id="tab-failure"'))
        self.assertIn('id="fa-label"', failed)
        self.assertNotIn('id="fa-label"', self.page("/trial/run-t/t1__1"))
        self.assertIn('id="fa-flag"', self.page("/trial/run-t/t1__1"))

    def test_a_label_is_saved_shown_and_cleared(self):
        r = self.post("t2__1", action="label", label="model", note="rule in context")
        self.assertEqual(r.status_code, 302)
        self.assertTrue(r.headers["Location"].endswith("#failure"))
        lab = fa.load(str(self.job)).labels["t2__1"]
        self.assertEqual((lab.label, lab.note, lab.by), ("model", "rule in context", "Ann"))
        self.assertIn('id="fa-label-value">Model</span>', self.page("/trial/run-t/t2__1"))
        self.post("t2__1", action="clear_label")
        self.assertEqual(fa.load(str(self.job)).labels, {})

    def test_a_flag_is_set_for_the_task_shown_on_its_trials_and_removed(self):
        self.post("t1__1", action="flag", kind="flawed", category="unreachable", evidence="tool docs")
        flag = fa.load(str(self.job)).flags["t1"]
        self.assertEqual((flag.kind, flag.status, flag.by), ("flawed", "accepted", "Ann"))
        self.assertIn('id="fa-flag-value">Flawed</b>', self.page("/trial/run-t/t1__1"))
        self.post("t1__1", action="flag", kind="ambiguous", category="two readings", evidence="updated evidence")
        html = self.page("/trial/run-t/t1__1")
        self.assertIn('value="ambiguous" required checked', html)
        self.assertIn('value="two readings"', html)
        self.assertIn('value="updated evidence"', html)
        self.post("t1__1", action="remove_flag")
        self.assertEqual(fa.load(str(self.job)).flags, {})

    def test_a_flag_on_one_unit_leaves_the_unit_that_shares_its_name(self):
        r = self.client.post("/failure/run-u/u__2", data={"csrf": "tab-test", "action": "flag", "kind": "flawed", "category": "c"})
        self.addCleanup(r.close)
        self.assertEqual(set(fa.load(str(self.units)).flags), {"group-1"})
        self.assertIn('id="fa-flag-value">Flawed</b>', self.page("/trial/run-u/u__2"))
        self.assertNotIn('id="fa-flag-value"', self.page("/trial/run-u/u__1"))
        job = self.page("/job/run-u?flawed=1")
        self.assertIn('Filtered score <b>100%</b>', job)                      # group/1's pass stays
        self.assertEqual(len(re.findall(r'<tr [^>]*data-task-flag="flawed"', job)), 1)

    def test_a_record_under_a_name_two_units_share_is_not_accepted_or_removed_from_a_trial(self):
        fa.update(str(self.units), lambda a: a.set_flag("group-1", "flawed", "c", by="bot", source="import:old"))
        for action in ("accept", "remove_flag"):                              # a form kept from before, on the unit of that name
            r = self.client.post("/failure/run-u/u__2", data={"csrf": "tab-test", "action": action})
            self.addCleanup(r.close)
            self.assertEqual(r.status_code, 400, action)
        self.assertEqual({k: f.status for k, f in fa.load(str(self.units)).flags.items()}, {"group-1": "pending"})

    def checksums(self, **by_trial):
        for trial, checksum in by_trial.items():
            result = self.job / trial / "result.json"
            body = {k: v for k, v in json.loads(result.read_text()).items() if k != "task_checksum"}
            result.write_text(json.dumps(dict(body, **({"task_checksum": checksum} if checksum else {}))))

    def test_a_flag_set_from_an_attempt_is_on_the_version_that_attempt_ran(self):
        self.checksums(t3__1="A", t3__2="B")
        self.assertEqual(self.post("t3__2", action="flag", kind="flawed", category="c").status_code, 302)
        self.assertEqual(fa.load(str(self.job)).flags["t3"].task_version, "B")
        self.assertIn('id="fa-flag-value">Flawed</b>', self.page("/trial/run-t/t3__2"))
        self.assertNotIn('id="fa-flag-value"', self.page("/trial/run-t/t3__1"))        # the other attempt: not its flag
        job = self.page("/job/run-t?flawed=1")
        self.assertEqual(re.findall(r'data-trial="([^"]+)" data-task-flag="flawed"', job), ["t3__2"])
        self.assertNotRegex(job, r'<tr class="task-group"[^>]*data-task-flag')          # the task keeps an attempt
        rows = dict(re.findall(r'<tr [^>]*?data-(?:trial|group)="([^"]+)"[^>]*>(.*?)</tr>', job, re.S))
        self.assertEqual([name for name in ("g-t3__1", "t3__1", "t3__2") if 'class="tflag' in rows[name]], ["t3__2"])
        for name in ("t3__1", "t3__2"):                                                 # the tab says what the flag covers
            tab = self.page(f"/trial/run-t/{name}")
            self.assertIn("<h3>Task flag · 1 of 2 attempts</h3>", tab)
            self.assertIn('id="fa-flag-scope">One flag per task in this run, shared by attempts of the same version.</p>', tab)
        for action in ("accept", "remove_flag"):
            self.assertEqual(self.post("t3__1", action=action).status_code, 400, action)
        self.assertEqual(self.post("t3__2", action="remove_flag").status_code, 302)
        # an attempt that records no version would cover the other one's: refused
        self.checksums(t3__2=None)
        self.assertEqual(self.post("t3__2", action="flag", kind="flawed", category="c").status_code, 400)
        self.assertEqual(fa.load(str(self.job)).flags, {})

    def test_the_category_box_suggests_this_benchmarks_categories_first(self):
        fa.update(str(self.job), lambda a: a.set_flag("t1", "flawed", "flaky test", by="Ann"))
        html = self.page("/trial/run-t/t2__1")
        options = re.findall(r'<option value="([^"]*)">', html.split('id="fa-categories"')[1].split("</datalist>")[0])
        self.assertEqual(options[0], "flaky test")
        self.assertIn("unreachable", options)
        fa.update(str(self.job), lambda a: (a.remove_flag("t1"),
                                            a.set_flag("t2", "ambiguous", "two_readings", by="Ann")))
        html = self.page("/trial/run-t/t1__1")                         # t1 has no flag: its form is shown
        options = re.findall(r'<option value="([^"]*)">', html.split('id="fa-categories"')[1].split("</datalist>")[0])
        self.assertIn("two_readings", options)
        self.assertNotIn("two readings", options)

    def test_a_pending_flag_can_be_accepted(self):
        fa.update(str(self.job), lambda a: a.set_flag("t1", "ambiguous", "two_readings", by="bot", source="import:x"))
        self.assertIn(">Accept</button>", self.page("/trial/run-t/t1__1"))
        self.post("t1__1", action="accept")
        flag = fa.load(str(self.job)).flags["t1"]
        self.assertEqual((flag.status, flag.by, flag.accepted_by), ("accepted", "bot", "Ann"))

    def test_the_judges_cause_is_suggested_and_kept_with_the_label(self):
        store.save(web.shared.STATE["workspace"].dir, "run-t", "t2__1", record("agent_error"))
        html = self.page("/trial/run-t/t2__1")
        self.assertIn('id="fa-suggestion">Judge suggests Agent or Model</p>', html)
        self.post("t2__1", action="label", label="agent")
        self.assertEqual(fa.load(str(self.job)).labels["t2__1"].judge_cause, "agent_error")

    def test_each_model_judges_answers_to_the_same_two_questions_are_shown_beside_the_persons(self):
        ws = web.shared.STATE["workspace"].dir
        rec = record("agent_error")
        rec["answers"].update({"failure_label": {"choice": "model", "confidence": 0.7, "probabilities": {"model": 0.62}},
                               "task_flag": {"choice": "ambiguous", "confidence": 0.6, "probabilities": {"ambiguous": 0.55}}})
        store.save(ws, "run-t", "t2__1", rec)
        llm = record("agent_error")
        llm["answers"]["task_flag"] = {"choice": "fair", "confidence": 0.8, "probabilities": {"fair": 0.8}}
        store.save(ws, "run-t", "t2__1", llm, lane="llm")
        html = self.page("/trial/run-t/t2__1")
        self.assertIn('id="fa-model-labels">Decision model judge: <b>Model</b> <span title="The probability the judge gave this answer">62%</span></p>', html)       # the LLM judge gave no label
        self.assertIn('id="fa-model-flags">Decision model judge: <b>Ambiguous</b> <span title="The probability the judge gave this answer">55%</span> · LLM judge: <b>Fair</b> <span title="The probability the judge gave this answer">80%</span></p>', html)
        self.assertNotIn('id="fa-suggestion"', html)                    # their own answers replace the mapped suggestion
        self.assertIn('data-question="failure_label"', html)            # and each model's tab has the two cards
        self.assertIn('data-question="task_flag"', html)
        self.post("t2__1", action="flag", kind="flawed", category="unreachable")
        self.assertEqual(fa.load(str(self.job)).set_aside(["ambiguous"]), set())     # a model's answer never sets a task aside

    def test_the_label_names_its_attempt_and_the_flag_says_it_covers_every_attempt(self):
        once = self.page("/trial/run-t/t2__1")
        self.assertIn("<h3>Why it failed</h3>", once)
        self.assertIn("<h3>Task flag</h3>", once)
        twice = self.page("/trial/run-t/t3__2")
        self.assertIn("<h3>Why attempt 2 failed</h3>", twice)
        self.assertIn("<h3>Task flag · all 2 attempts</h3>", twice)
        self.assertIn('id="fa-flag-scope">One flag per task in this run, shared by attempts of the same version.</p>', twice)

    def test_a_remote_browser_sees_the_tab_without_forms_and_cannot_write(self):
        self.post("t2__1", action="label", label="model")
        remote = {"REMOTE_ADDR": "10.0.0.9"}
        r = self.client.get("/trial/run-t/t2__1", environ_base=remote); self.addCleanup(r.close)
        html = r.get_data(as_text=True)
        self.assertIn('id="fa-label-value">Model</span>', html)
        self.assertNotIn('action="/failure/', html)
        r = self.client.post("/failure/run-t/t2__1", data={"csrf": "tab-test", "action": "clear_label"},
                             environ_base=remote); self.addCleanup(r.close)
        self.assertEqual(r.status_code, 403)

    def test_an_unreadable_file_is_said_and_offers_no_form(self):
        (self.job / fa.FILE).write_text("{not json")
        html = self.page("/trial/run-t/t2__1")
        self.assertIn('id="failure-error"', html)
        self.assertNotIn('action="/failure/', html)

    def test_a_bad_value_or_a_missing_token_changes_nothing(self):
        self.assertEqual(self.post("t1__1", action="label", label="model").status_code, 400)   # a passed trial
        self.assertEqual(self.post("t2__1", action="label", label="luck").status_code, 400)
        self.assertEqual(self.post("t2__1", action="explode").status_code, 400)
        r = self.client.post("/failure/run-t/t2__1", data={"action": "label", "label": "model"}); self.addCleanup(r.close)
        self.assertEqual(r.status_code, 403)
        self.assertEqual(fa.load(str(self.job)).labels, {})


class CompareFilters(unittest.TestCase):
    """Compare's flag filters: one list of flagged tasks set aside in every column, and the tasks the runs flag
    differently."""

    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory(prefix="nullius-compare-flags-")
        tmp = Path(cls.temp.name)
        # four tasks in both runs; run A flags t2 flawed, run B flags t2 flawed and t3 ambiguous
        a = plain_job(tmp / "jobs", "run-a", {"t1__1": ("t1", 1), "t2__1": ("t2", 0), "t3__1": ("t3", 0), "t4__1": ("t4", 1)})
        b = plain_job(tmp / "jobs", "run-b", {"t1__1": ("t1", 0), "t2__1": ("t2", 0), "t3__1": ("t3", 1), "t4__1": ("t4", 1)})
        fa.update(str(a), lambda x: x.set_flag("t2", "flawed", "x", by="ann"))
        fa.update(str(b), lambda x: (x.set_flag("t2", "flawed", "x", by="ann"),
                                     x.set_flag("t3", "ambiguous", "two readings", by="ann")))
        cls.stack = ExitStack()
        cls.stack.enter_context(patch.object(web.shared, "WS_HOME", str(tmp / "ws")))
        cls.stack.enter_context(patch.dict(web.app.config, TESTING=True))
        cls.stack.enter_context(patch.dict(web.shared.STATE, {"workspace": None, "roots": [], "label": "", "job_roots": []}))
        cls.ws = workspace.create(str(tmp / "ws"), [str(tmp / "jobs")], label="cmp")
        web.shared.open_workspace(cls.ws)
        cls.client = web.app.test_client()
        cls.base = f"/compare?pick={cls.ws.name}:run-a&pick={cls.ws.name}:run-b"

    @classmethod
    def tearDownClass(cls):
        cls.stack.close()
        cls.temp.cleanup()

    def page(self, path):
        r = self.client.get(path); self.addCleanup(r.close)
        self.assertEqual(r.status_code, 200, path)
        return r.get_data(as_text=True)

    def test_the_switches_count_flags_over_all_runs_and_name_the_tasks_flagged_differently(self):
        html = self.page(self.base)
        self.assertIn('id="compare-filter-flawed"', html)
        self.assertIn('aria-label="Exclude 1 flawed task"', html)
        self.assertIn('aria-label="Exclude 1 ambiguous task"', html)
        self.assertIn('>Exclude:</span>', html)
        self.assertIn('> Flawed</label>', html)
        self.assertNotIn(' checked> Flawed', html)
        self.assertNotIn('id="compare-set-aside"', html)
        self.assertIn('title="t3">Flags differ on 1 task</span>', html)

    def test_a_task_flagged_in_any_run_is_set_aside_in_every_column(self):
        from nullius.compare import comparison
        html = self.page(self.base + "&ambiguous=1")
        self.assertIn('id="compare-set-aside">Filtered: 1 task set aside in every column', html)
        self.assertIn('id="compare-set-aside-0">1 trials of flagged tasks set aside', html)
        with web.app.test_request_context(self.base + "&ambiguous=1"):
            view, _ = web.compare._columns_requested()
        self.assertEqual([sorted(t.task_base for t in j.trials) for j in view.jobs], [["t1", "t2", "t4"]] * 2)
        self.assertEqual(view.set_aside_trials, (1, 1))
        self.assertEqual(view.shared_tasks, 3)                                 # the shared tasks left
        # the command, for the same choice: the page's totals and rows; without it, none set aside
        import io
        from contextlib import redirect_stdout
        from nullius.compare import cli as compare_cli

        def run(*argv):
            out = io.StringIO()
            with redirect_stdout(out):
                self.assertEqual(compare_cli.main([str(Path(self.temp.name) / "jobs"), "run-a", "run-b", *argv]), 0)
            return out.getvalue()
        doc = json.loads(run("--exclude", "ambiguous", "--json"))
        self.assertEqual([(t["n_trials"], t["n_resolved"], t["adjusted_solve_rate"]) for t in (r["totals"] for r in doc["runs"])],
                         [(len(j.trials), j.n_resolved, j.adjusted_solve_rate) for j in view.jobs])
        self.assertEqual([r["task"] for r in doc["tasks"]], [row.task for row in view.tasks])
        self.assertEqual((doc["flags"]["set_aside"], doc["flags"]["set_aside_trials"], doc["flags"]["differ"]), (["t3"], [1, 1], ["t3"]))
        self.assertIn("filtered (ambiguous): 1 task set aside in every column · trials set aside 1, 1", run("--exclude", "ambiguous"))
        self.assertEqual([r["totals"]["n_trials"] for r in json.loads(run("--json"))["runs"]], [4, 4])

    def test_the_sidebars_compare_link_does_not_carry_the_filters(self):
        html = self.page(self.base + "&flawed=1")
        self.assertIn('href="/compare" data-label="Compare"', html)

    def test_matched_tasks_and_the_task_page_take_the_same_filter(self):
        html = self.page(self.base + "&cohort=matched&ambiguous=1")
        self.assertIn('id="compare-set-aside">Filtered: 1 task set aside', html)
        r = self.client.get(f"/compare/task/t3?pick={self.ws.name}:run-a&pick={self.ws.name}:run-b&ambiguous=1")
        self.addCleanup(r.close)
        self.assertIn(r.status_code, (302, 404))                       # t3 is set aside: not in this comparison

    def test_a_task_on_another_version_in_one_column_is_not_set_aside_and_is_named(self):
        tmp = Path(self.temp.name)
        c = plain_job(tmp / "jobs2", "run-c", {"t1__1": ("t1", 1), "t5__1": ("t5", 0)})
        d = plain_job(tmp / "jobs2", "run-d", {"t1__1": ("t1", 0), "t5__1": ("t5", 1)})
        for job, version in ((c, "v1"), (d, "v2")):
            rj = job / "t5__1" / "result.json"
            body = json.loads(rj.read_text()); body["task_checksum"] = version; rj.write_text(json.dumps(body))
        fa.update(str(c), lambda x: x.set_flag("t5", "flawed", "x", by="ann", task_version="v1"))
        ws = workspace.create(str(tmp / "ws"), [str(tmp / "jobs2")], label="versions")
        with patch.dict(web.shared.STATE, {"workspace": None, "roots": [], "label": "", "job_roots": []}):
            web.shared.open_workspace(ws)
            html = self.page(f"/compare?pick={ws.name}:run-c&pick={ws.name}:run-d&flawed=1")
            web.shared.open_workspace(self.ws)
        self.assertIn('id="compare-set-aside">Filtered: 0 tasks set aside', html)
        self.assertIn('title="t5">Flags differ on 1 task</span>', html)

    def test_a_flag_sets_aside_every_identity_its_unit_ran_under(self):
        from types import SimpleNamespace
        from nullius.compare import comparison
        from tests.test_attempts import TaskIdentity
        from tests.test_comparison import selected
        where = TaskIdentity.written(SimpleNamespace(tmp=self.temp.name), "twice", [("u", 1.0), ("u", 0.0), ("v", 1.0)])
        rj = Path(where) / "twice-u0" / "result.json"                        # one attempt records no version
        body = json.loads(rj.read_text()); del body["standard"]["benchmark_version"]; rj.write_text(json.dumps(body))
        run = parse.parse_job(where)
        fa.update(where, lambda a: fa.put_flag(a, run, ("u",), "flawed", "x", by="ann"))
        self.assertEqual(fa.filtered(run, fa.load(where), ["flawed"]).ran, 1)
        with web.app.test_request_context("/compare?flawed=1"):
            aside = web.compare._flag_filter(selected(run))["trials"]
        self.assertEqual([t.unit for t in comparison.build(selected(run), set_aside=aside).jobs[0].trials], ["v"])
        # a flag that names a version: the attempt that recorded it alone, in the job's score and in Compare
        for i, checksum in enumerate("AB"):
            rj = Path(where) / f"twice-u{i}" / "result.json"
            rj.write_text(json.dumps(dict(json.loads(rj.read_text()), task_checksum=checksum)))
        fa.update(where, lambda a: a.set_flag("u", "flawed", "x", by="ann", task_version="B"))
        with web.app.test_request_context("/job/twice?flawed=1"):
            score = web.runs._filtered_of(run, *web.runs._analysis_of(run))["view"]
        self.assertEqual((score.ran, score.set_aside), (2, {"flawed": 1}))
        with web.app.test_request_context("/compare?flawed=1"):
            aside = web.compare._flag_filter(selected(run))["trials"]
        self.assertEqual([t.trial_name for t in comparison.build(selected(run), set_aside=aside).jobs[0].trials], ["twice-u0", "twice-u2"])

    def test_a_flag_on_one_version_sets_aside_the_attempts_that_ran_it_in_one_column(self):
        from nullius.compare import comparison
        from tests.test_comparison import selected
        where = plain_job(Path(self.temp.name) / "attempts", "run-v", {"t1__1": ("t1", 0), "t1__2": ("t1", 1)})
        fa.update(str(where), lambda a: a.set_flag("t1", "flawed", "x", by="ann", task_version="A"))
        for checksums in (("A", "B"), ("A", None)):                          # the other attempt: another version, or none
            for name, checksum in zip(("t1__1", "t1__2"), checksums):
                rj = where / name / "result.json"
                rj.write_text(json.dumps(dict(json.loads(rj.read_text()), task_checksum=checksum)))
            run = parse.parse_job(str(where))
            with web.app.test_request_context("/compare?flawed=1"):
                view = comparison.build(selected(run), set_aside=web.compare._flag_filter(selected(run))["trials"])
            self.assertEqual(([t.trial_name for t in view.jobs[0].trials], view.tasks[0].attempts, view.set_aside_trials),
                             (["t1__2"], (1,), (1,)), checksums)

    def versions(self, root, runs):
        """Harbor runs under *root*: per run, each trial's task, reward and checksum (None: not recorded)."""
        from tests.test_comparison import selected
        out = []
        for name, trials in runs.items():
            where = plain_job(Path(self.temp.name) / root, name, {t: row[:2] for t, row in trials.items()})
            for t, (_, _, checksum) in trials.items():
                rj = where / t / "result.json"
                rj.write_text(json.dumps(dict(json.loads(rj.read_text()), **({"task_checksum": checksum} if checksum else {}))))
            out.append(where)
        return out, lambda: selected(*(parse.parse_job(str(where)) for where in out))

    def test_a_task_left_in_one_column_is_in_whole_runs_and_not_matched(self):
        from nullius.compare import comparison
        (left, _), picked = self.versions("jobs3", {"run-l": {"x__1": ("x", 0, "A"), "y__1": ("y", 1, None)},
                                                    "run-r": {"x__1": ("x", 1, None), "y__1": ("y", 1, None)}})
        fa.update(str(left), lambda a: a.set_flag("x", "flawed", "c", by="ann", task_version="A"))
        with web.app.test_request_context("/compare?flawed=1"):
            ff = web.compare._flag_filter(picked())
        whole, matched = (comparison.build(picked(), cohort, ff["trials"]) for cohort in ("whole", "matched"))
        tasks = lambda view: [[t.task_base for t in j.trials] for j in view.jobs]
        self.assertEqual((tasks(whole), tasks(matched)), ([["y"], ["x", "y"]], [["y"], ["y"]]))
        self.assertEqual((matched.shared_tasks, [r.task for r in matched.tasks], matched.set_aside_trials, matched.excluded_trials),
                         (1, ["y"], (1, 0), (0, 1)))
        ws = workspace.create(str(Path(self.temp.name) / "ws"), [str(left.parent)], label="one-column")
        with patch.dict(web.shared.STATE, {"workspace": None, "roots": [], "label": "", "job_roots": []}):
            web.shared.open_workspace(ws)
            html = self.page(f"/compare?pick={ws.name}:run-l&pick={ws.name}:run-r&flawed=1")
            web.shared.open_workspace(self.ws)
        self.assertIn('id="compare-set-aside">Filtered: 1, 0 tasks set aside, by column</span>', html)

    def test_a_task_outside_the_matched_cohort_is_not_counted_set_aside(self):
        from nullius.compare import comparison
        (left, _), picked = self.versions("jobs5", {"run-l": {"x__1": ("x", 0, None), "y__1": ("y", 1, None)},
                                                    "run-r": {"y__1": ("y", 1, None)}})
        fa.update(str(left), lambda a: a.set_flag("x", "flawed", "c", by="ann"))
        with web.app.test_request_context("/compare?flawed=1"):
            ff = web.compare._flag_filter(picked())
        views = [comparison.build(picked(), cohort, ff["trials"]) for cohort in ("whole", "matched")]
        self.assertEqual([view.set_aside_tasks for view in views], [(1, 0), (0, 0)])
        ws = workspace.create(str(Path(self.temp.name) / "ws"), [str(left.parent)], label="outside")
        with patch.dict(web.shared.STATE, {"workspace": None, "roots": [], "label": "", "job_roots": []}):
            web.shared.open_workspace(ws)
            html = self.page(f"/compare?pick={ws.name}:run-l&pick={ws.name}:run-r&flawed=1&cohort=matched")
            web.shared.open_workspace(self.ws)
        self.assertIn('id="compare-set-aside">Filtered: 0 tasks set aside in every column</span>', html)

    def test_two_columns_that_flag_different_attempts_of_a_task_are_named(self):
        from nullius.compare import comparison
        both = {"t1__1": ("t1", 0, "A"), "t1__2": ("t1", 0, "B")}
        (a, b), picked = self.versions("jobs4", {"run-a": both, "run-b": both})
        fa.update(str(a), lambda x: x.set_flag("t1", "flawed", "c", by="ann", task_version="A"))
        for version, differ in (("A", []), ("B", ["t1"])):
            fa.update(str(b), lambda x: x.set_flag("t1", "flawed", "c", by="ann", task_version=version))
            with web.app.test_request_context("/compare?flawed=1"):
                ff = web.compare._flag_filter(picked())
            self.assertEqual(ff["differ"], differ, version)
            if version == "A":                       # one attempt of t1 leaves each column: the task stays
                for cohort in ("whole", "matched"):
                    view = comparison.build(picked(), cohort, ff["trials"])
                    self.assertEqual((view.set_aside_trials, view.set_aside_tasks), ((1, 1), (0, 0)), cohort)
                # the command, for the same choice: the covered attempt alone leaves each column
                import io
                from contextlib import redirect_stdout
                from nullius.compare import cli as compare_cli
                out = io.StringIO()
                with redirect_stdout(out):
                    self.assertEqual(compare_cli.main([str(a.parent), "run-a", "run-b", "--exclude", "flawed", "--json"]), 0)
                doc = json.loads(out.getvalue())
                self.assertEqual(([r["totals"]["n_trials"] for r in doc["runs"]], [r["task"] for r in doc["tasks"]],
                                  doc["flags"]["set_aside_trials"], doc["flags"]["set_aside_tasks"]),
                                 ([1, 1], ["t1"], [1, 1], [0, 0]))

    def test_an_unreadable_flag_file_is_named(self):
        tmp = Path(self.temp.name)
        e = plain_job(tmp / "jobs3", "run-e", {"t1__1": ("t1", 1)})
        f = plain_job(tmp / "jobs3", "run-f", {"t1__1": ("t1", 1)})
        (e / fa.FILE).write_text("{not json")
        ws = workspace.create(str(tmp / "ws"), [str(tmp / "jobs3")], label="broken")
        with patch.dict(web.shared.STATE, {"workspace": None, "roots": [], "label": "", "job_roots": []}):
            web.shared.open_workspace(ws)
            html = self.page(f"/compare?pick={ws.name}:run-e&pick={ws.name}:run-f")
            web.shared.open_workspace(self.ws)
        self.assertIn('id="compare-flags-unreadable">Flags unreadable: run-e</span>', html)

    def test_the_comparisons_links_keep_the_filters_and_the_form_keeps_its_runs(self):
        html = self.page(self.base + "&flawed=1")
        form = re.search(r'<form[^>]*id="compare-flags".*?</form>', html, re.S).group(0)
        self.assertIn('id="compare-filter-flawed" name="flawed" value="1" checked>', form)
        self.assertIn('id="compare-filter-ambiguous" name="ambiguous" value="1">', form)
        self.assertEqual(re.findall(r'type="hidden" name="([^"]*)" value="([^"]*)"', form),        # every run, no filter
                         [("pick", f"{self.ws.name}:run-a"), ("pick", f"{self.ws.name}:run-b")])
        self.assertIn("cohort=matched", html)
        self.assertRegex(html, r'href="/compare\?[^"]*cohort=matched[^"]*flawed=1')


if __name__ == "__main__":
    unittest.main()
