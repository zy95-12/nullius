"""The live board on the job page: the route, the page, and the renderer's contract.

The `/job/<id>/live`
route is exercised against a synthetic job directory carrying the live
fixture's `events.jsonl`. The job page is checked for its two views — Live open
while the feed says the job is running, Results open once it says `job.end` (Live
still there, a click away), and no views at all for a job with no feed. And the renderer is executed under Node against
the fixture's `expected.json`: "not reported" for a
null cost, an absent counter absent, the redacted line redacted.
"""

from __future__ import annotations

import importlib.util
import json
import os
import re
from html import escape, unescape
import shutil
import subprocess
import sys
import tempfile
import unittest
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch
from nullius.runs import live, parse
from nullius.standard.calls import ledger
from nullius import workspace

APP_DIR = Path(__file__).resolve().parents[1]
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))
spec = importlib.util.spec_from_file_location("nullius_ui_live_test_app", APP_DIR / "app.py")
web = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = web
spec.loader.exec_module(web)

FIXTURE = APP_DIR / "tests" / "fixtures" / "live"
NATIVE = APP_DIR / "tests" / "fixtures" / "native"     # job trees with one trial per upstream question
NOW = "2026-09-12T18:29:20Z"


def write_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value), encoding="utf-8")


def visible(html):
    """What a user reads of a rendered fragment: tags dropped, entities
    resolved, whitespace collapsed — so a test can quote the board's text."""
    return re.sub(r"\s+", " ", unescape(re.sub(r"<[^>]+>", " ", html))).strip()


def job_with_feed(root, job_id, *, feed=True, ended=False):
    """A minimal Harbor-shaped job directory, still running, with the fixture feed."""
    job_dir = root / job_id
    write_json(job_dir / "result.json", {"stats": {"n_trials": 3, "n_running_trials": 1, "n_pending_trials": 0}})
    write_json(job_dir / "config.json", {"agents": [{"name": "my-agent", "model_name": "m"}],
                                          "datasets": [{"name": "tau3-bench", "n_tasks": 3}]})
    if feed:
        shutil.copy(FIXTURE / "events.jsonl", job_dir / "events.jsonl")
        if ended:
            # The fixture feed ends with a deliberately torn line. Ending the job
            # means replacing that torn tail with a job.end, not appending after it —
            # a completed malformed line would be a broken writer, and is refused.
            text = (job_dir / "events.jsonl").read_text(encoding="utf-8")
            complete = text[: text.rfind("\n") + 1]
            (job_dir / "events.jsonl").write_text(
                complete + '{"ts":"2026-09-12T18:40:00Z","seq":900,"job":"demo-x3","trial":null,"event":"job.end","wall_sec":840}\n',
                encoding="utf-8")
    return parse.parse_job(str(job_dir))


class LiveBoardLayout(unittest.TestCase):
    def test_seven_counts_use_one_row_only_on_wide_screens(self):
        css = (APP_DIR / "static/runs/live-board.css").read_text()
        selector = ".lb-stats:has(> .lb-stat:nth-child(7))"
        wide = re.search(r"@media \(min-width: (\d+)px\)\s*\{\s*" + re.escape(selector)
                         + r"\s*\{([^}]+)\}\s*\}", css)
        self.assertIsNotNone(wide)
        self.assertGreater(int(wide[1]), 1000)
        self.assertLessEqual(int(wide[1]), 1280)
        self.assertIn("grid-template-columns: repeat(5, minmax(0, 1fr)) repeat(2, minmax(0, 1.2fr))", wide[2])
        self.assertNotIn(selector, css[:wide.start()] + css[wide.end():])
        for width, columns in ((1000, 3), (640, 6)):
            self.assertRegex(css, rf"@media \(max-width: {width}px\)\s*\{{\s*\.lb-stats\s*\{{\s*"
                                  rf"grid-template-columns: repeat\({columns}, minmax\(0, 1fr\)\)")


class LiveBoard(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory(prefix="nullius-ui-live-")
        cls.root = Path(cls.temp.name)
        cls.running = job_with_feed(cls.root, "running-run")
        cls.ended = job_with_feed(cls.root, "ended-run", ended=True)
        cls.no_feed = job_with_feed(cls.root, "old-run", feed=False)
        cls.ws = workspace.Workspace("active", "Active", ["/fixture"], "2026-01-01", "2026-01-01",
                                         str(cls.root / "ws"), ["/indexed"])
        cls.node = shutil.which("node")

    @classmethod
    def tearDownClass(cls):
        cls.temp.cleanup()

    def setUp(self):
        self.stack = ExitStack(); self.addCleanup(self.stack.close)
        self.stack.enter_context(patch.dict(web.shared.STATE, {"workspace": self.ws, "roots": list(self.ws.roots),
                                                        "job_roots": list(self.ws.job_roots), "label": self.ws.label}, clear=True))
        self.stack.enter_context(patch.object(web.shared, "WS_HOME", str(self.root / "store")))
        self.stack.enter_context(patch.dict(web.app.config, TESTING=True))
        self.stack.enter_context(patch.object(workspace, "list_all", return_value=[self.ws]))
        self.stack.enter_context(patch.object(workspace, "job_index", return_value={}))
        self.stack.enter_context(patch.object(workspace, "load", side_effect=lambda home, name: self.ws))
        self.stack.enter_context(patch.object(workspace, "load_jobs",
                                              side_effect=lambda ws, roots, runs=None: [self.running, self.ended, self.no_feed]))
        for obj, name in [(web.shared, "open_workspace"), (workspace, "save"), (workspace, "touch")]:
            self.stack.enter_context(patch.object(obj, name, side_effect=AssertionError(f"read-only route called {name}")))
        self.client = web.app.test_client()

    def test_live_route_folds_the_feed_fresh_and_never_caches(self):
        r = self.client.get("/job/running-run/live"); self.addCleanup(r.close)
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.headers.get("Cache-Control"), "no-store")
        s = r.get_json()
        self.assertTrue(s["running"])
        self.assertEqual(s["counts"]["total"], 3)
        self.assertIsNone(s["totals"]["cost_usd"])           # null, never 0
        self.assertNotIn("sk-abcdefghijklmnopqrstuvwxyz1234567890", json.dumps(s))   # the fixture's key, scrubbed on read
        self.assertIn("[REDACTED]", json.dumps(s))
        # the clock is the request's, so the board moves between polls
        self.assertNotEqual(s["now"], NOW)

    def test_a_run_the_runner_ended_reads_stopped_not_running(self):
        """Stop killed Harbor: the feed has no job.end and result.json still
        says one trial runs. The runner's record ends it: /live
        settles with the trial cancelled, the job page says the run was
        stopped, the runs list badge reads `stopped`, not `running`."""
        from nullius import execution
        plan = execution.Plan(name="running-run", script="true", jobs=[{"name": "running-run"}])
        ex = execution.Execution(plan, root=str(self.root / "runs"), run=lambda *a, **k: (0, ""))
        ex.jobs = str(self.root)                                         # the run writes the fixture's folder
        ex.state, ex.finished = "stopped", 1789773420.0                  # 2026-09-18T23:17:00Z
        with patch.dict(execution.EXECUTIONS, {ex.id: ex}, clear=True):
            s = self.client.get("/job/running-run/live").get_json()
            self.assertEqual((s["state"], s["running"], s["ended_by"], s["finished_at"]), ("finished", False, "stopped", "2026-09-18T23:17:00Z"))
            self.assertEqual(s["counts"]["running"], 0)
            self.assertTrue(any(t["outcome"] == "cancelled" for t in s["trials"]))
            self.assertTrue(any("The run was stopped at 23:17:00Z" in n for n in s["notices"]))
            page = self.client.get("/job/running-run"); self.addCleanup(page.close)
            html = page.get_data(as_text=True)
            self.assertIn('id="ended-by-runner"', html); self.assertIn("This run was stopped", html)
            self.assertNotIn("This run is still going", html); self.assertNotIn("Results as of this page's load", html)
            self.assertIn('aria-controls="view-results" aria-selected="true"', html)                 # settled: Results opens
            self.assertIn('id="view-live" aria-labelledby="tab-live" hidden', html)                   # and Live is a click away
            runs = self.client.get("/runs"); self.addCleanup(runs.close)
            row = next(r for r in re.findall(r"<tr [^>]*>.*?</tr>", runs.get_data(as_text=True), re.S) if '/job/running-run?' in r)
            self.assertIn(">stopped</span>", row); self.assertNotIn(">running</span>", row)
        # without the record: running
        self.assertTrue(self.client.get("/job/running-run/live").get_json()["running"])

    def test_a_standard_run_killed_before_its_end_reads_stopped_once_no_process_holds_it(self):
        """A standard runner killed mid-trial leaves its feed open and no record of this application's. The board
        runs while a process holds the job's lock and settles at the feed's last event, stopped, once none does: the
        page opens on Results. A run of this application's keeps its record's word: its runner may be on another
        machine, whose lock this one cannot see."""
        from nullius import execution
        from nullius.harbor import feed
        from nullius.standard.runner import run
        from ui_tests.test_rerun_page import standard_job, trial_name
        d = self.root / "killed-run"
        standard_job(d, "killed-run")
        w = feed.Writer(str(d / "events.jsonl"), "killed-run")
        w.emit("job.start", n_total=1, tasks=["t-2"])
        w.emit("trial.queued", trial_name(2), agent="fake", position=0)
        w.emit("trial.phase", trial_name(2), phase="agent_run")
        killed = parse.parse_job(str(d))
        with patch.object(workspace, "load_jobs", side_effect=lambda ws, roots, runs=None: [killed]):
            with run.hold_job(str(d)):
                s = self.client.get("/job/killed-run/live").get_json()
                self.assertEqual((s["state"], s["running"]), ("running", True))
            s = self.client.get("/job/killed-run/live").get_json()
            self.assertEqual((s["state"], s["running"], s["ended_by"], s["finished_at"]), ("finished", False, "stopped", s["tail"][-1]["ts"]))
            self.assertEqual([t["outcome"] for t in s["trials"]], ["cancelled"])
            page = self.client.get("/job/killed-run"); self.addCleanup(page.close)
            self.assertIn('aria-controls="view-results" aria-selected="true"', page.get_data(as_text=True))
            plan = execution.Plan(name="killed-run", script="true", jobs=[{"name": "killed-run"}])
            ex = execution.Execution(plan, root=str(self.root / "runs"), run=lambda *a, **k: (0, ""))
            ex.jobs, ex.state = str(self.root), "running"
            with patch.dict(execution.EXECUTIONS, {ex.id: ex}, clear=True):
                self.assertTrue(self.client.get("/job/killed-run/live").get_json()["running"])

    def test_live_route_is_404_without_a_feed_or_a_job(self):
        for path in ("/job/old-run/live", "/job/nope/live"):
            r = self.client.get(path); self.addCleanup(r.close)
            self.assertEqual(r.status_code, 404, path)

    def test_a_broken_feed_is_reported_not_fatal(self):
        """A malformed line in the middle: the page still renders, the board says why, /live is 422."""
        broken = self.root / "broken-run"
        job_with_feed(self.root, "broken-run")
        text = (broken / "events.jsonl").read_text(encoding="utf-8")
        complete = text[: text.rfind("\n") + 1]
        (broken / "events.jsonl").write_text(complete + "this is not json\n" + complete.splitlines()[0] + "\n", encoding="utf-8")
        job = parse.parse_job(str(broken))
        with patch.object(workspace, "load_jobs", side_effect=lambda ws, roots, runs=None: [job]):
            page = self.client.get("/job/broken-run"); self.addCleanup(page.close)
            self.assertEqual(page.status_code, 200)
            html = page.get_data(as_text=True)
            self.assertIn("The live feed could not be read", html); self.assertNotIn('id="live-board"', html)
            r = self.client.get("/job/broken-run/live"); self.addCleanup(r.close)
            self.assertEqual(r.status_code, 422); self.assertIn("not a feed", r.get_json()["error"])

    def test_live_route_reads_harbors_recorded_run(self):
        """The feed Harbor's writer really emitted (oracle x 4): every trial names
        its task although the writer stamps it on trial.phase, not trial.queued;
        the recording is finished, so the page opens on Results and /live says so."""
        recorded = self.root / "oracle-x4"
        job_with_feed(self.root, "oracle-x4")
        shutil.copy(FIXTURE / "harbor-oracle-x4" / "events.jsonl", recorded / "events.jsonl")
        job = parse.parse_job(str(recorded))
        with patch.object(workspace, "load_jobs", side_effect=lambda ws, roots, runs=None: [job]):
            r = self.client.get("/job/oracle-x4/live"); self.addCleanup(r.close)
            self.assertEqual(r.status_code, 200)
            s = r.get_json()
            self.assertFalse(s["running"]); self.assertEqual(s["counts"]["resolved"], 4)
            self.assertEqual({t["task"] for t in s["trials"]},
                             {"harbor/hello-world", "harbor/hello-alpine", "reward-kit-example", "harbor/hello-user"})
            self.assertEqual({t["agent"] for t in s["trials"]}, {"oracle"})
            self.assertEqual(s["totals"], {"n_input_tokens": None, "n_cache_tokens": None,
                                           "n_output_tokens": None, "cost_usd": None})
            self.assertIn("timeline", s)                                            # the phases' own times, beside the snapshot
            page = self.client.get("/job/oracle-x4"); self.addCleanup(page.close)
            self.assertEqual(page.status_code, 200)
            html = page.get_data(as_text=True)
            self.assertIn('aria-controls="view-results" aria-selected="true"', html)
            self.assertIn('id="view-live" aria-labelledby="tab-live" hidden', html)

    def test_a_launched_job_is_listed_as_preparing_and_its_page_waits_for_the_feed(self):
        launched = self.root / "launched-run"
        write_json(launched / "config.json", {"agents": [{"name": "my-agent", "model_name": "m"}],
                                              "datasets": [{"name": "tau3-demo", "n_tasks": 3}], "n_concurrent_trials": 3})
        job = parse.parse_job(str(launched))
        self.assertTrue(job.is_preparing)
        with patch.object(workspace, "load_jobs", side_effect=lambda ws, roots, runs=None: [job]):
            runs = self.client.get("/runs"); self.addCleanup(runs.close)
            html = runs.get_data(as_text=True)
            self.assertIn(">preparing</span>", html)
            self.assertNotIn(">running</span>", html)
            self.assertIn("/runs/pulse", html)                                # and the list watches the roots
            page = self.client.get("/job/launched-run"); self.addCleanup(page.close)
            self.assertEqual(page.status_code, 200)
            body = page.get_data(as_text=True)
            self.assertIn('id="preparing"', body); self.assertIn("no trial has started yet", body)
            self.assertIn('data-state="unknown"', body)                       # hidden until the first event
            self.assertNotIn("location.reload()", body)
            live = self.client.get("/job/launched-run/live"); self.addCleanup(live.close)
            self.assertEqual(live.status_code, 200)
            self.assertEqual(live.get_json(), {"state": "preparing", "running": False})
            self.assertEqual(live.headers["Cache-Control"], "no-store")

    def test_a_known_launch_can_be_polled_before_it_writes_any_job_files(self):
        from nullius import execution
        plan = execution.Plan(name="before-source", script="true", jobs=[{"name": "before-source"}])
        ex = execution.Execution(plan, root=str(self.root / "before-source-record"), run=lambda *a, **k: (0, ""))
        ex.jobs = str(self.root)
        with patch.object(workspace, "load_jobs", return_value=[]), patch.dict(execution.EXECUTIONS, {ex.id: ex}, clear=True):
            for state in ("preparing", "running", "failed", "stopped", "done"):
                with self.subTest(state=state):
                    ex.state = state
                    ex.finished = None if state in execution.ALIVE else 1789773420.0
                    response = self.client.get("/job/before-source/live")
                    self.assertEqual(response.status_code, 200)
                    self.assertEqual(response.headers["Cache-Control"], "no-store")
                    snap = response.get_json()
                    self.assertEqual(snap["state"], "preparing" if state in execution.ALIVE else "finished")
                    self.assertFalse(snap["running"])
                    self.assertNotIn("counts", snap)  # keep the live board waiting for its real feed
            self.assertEqual(self.client.get("/job/not-launched/live").status_code, 404)

    def test_benchmark_ending_before_its_feed_stops_the_preparing_poll(self):
        from nullius import execution
        folder = self.root / "no-feed"
        write_json(folder / "config.json", {"agents": [{"name": "oracle"}], "datasets": []})
        job = parse.parse_job(str(folder))
        plan = execution.Plan(name="no-feed", script="true", jobs=[{"name": "no-feed"}])
        ex = execution.Execution(plan, root=str(self.root / "runs"), run=lambda *a, **k: (0, ""))
        ex.jobs = str(self.root)
        with patch.object(workspace, "load_jobs", return_value=[job]), patch.dict(execution.EXECUTIONS, {ex.id: ex}, clear=True):
            for state in ("failed", "stopped", "done"):
                with self.subTest(state=state):
                    ex.state, ex.finished = state, 1789773420.0
                    response = self.client.get("/job/no-feed/live")
                    self.assertEqual(response.status_code, 200)
                    self.assertEqual(response.get_json(), {"state": "finished", "running": False, "ended_by": state})
                    self.assertEqual(response.headers["Cache-Control"], "no-store")
                    html = self.client.get("/job/no-feed").get_data(as_text=True)
                    self.assertIn('id="ended-by-runner"', html)
                    self.assertNotIn('id="preparing"', html)
                    self.assertNotIn('setInterval(tick, 1000)', html)

    def test_the_pulse_changes_when_a_run_is_launched_and_when_its_feed_grows(self):
        with patch.dict(web.shared.STATE, {"job_roots": [str(self.root)]}):
            r = self.client.get("/runs/pulse"); self.addCleanup(r.close)
            self.assertEqual(r.status_code, 200); self.assertEqual(r.headers.get("Cache-Control"), "no-store")
            before = r.get_json()["signature"]
            launched = self.root / "pulse-run"
            write_json(launched / "config.json", {"agents": [{"name": "oracle"}], "datasets": []})
            r2 = self.client.get("/runs/pulse"); self.addCleanup(r2.close)
            after_launch = r2.get_json()["signature"]
            self.assertNotEqual(before, after_launch)                          # a directory appeared
            (launched / "events.jsonl").write_text('{"ts":"2026-09-12T18:00:00Z","seq":1,"job":"pulse-run","trial":null,"event":"job.start"}\n', encoding="utf-8")
            r3 = self.client.get("/runs/pulse"); self.addCleanup(r3.close)
            self.assertNotEqual(after_launch, r3.get_json()["signature"])     # the feed grew
            r4 = self.client.get("/runs/pulse"); self.addCleanup(r4.close)
            self.assertEqual(r3.get_json()["signature"], r4.get_json()["signature"])   # nothing changed

    def test_a_feed_with_only_job_prepare_puts_the_preparation_window_on_the_board(self):
        """Harbor's launcher writes job.prepare at Run: the page shows the board
        in its preparing state — no trial cards, the stage and the time in it —
        and keeps polling, instead of the pre-feed banner."""
        launched = self.root / "prepare-run"
        write_json(launched / "config.json", {"agents": [{"name": "my-agent", "model_name": "m"}], "datasets": [{"name": "tau3-demo", "n_tasks": 2}]})
        shutil.copy(FIXTURE / "prepare-window" / "events.jsonl", launched / "events.jsonl")
        text = (launched / "events.jsonl").read_text(encoding="utf-8").splitlines()
        (launched / "events.jsonl").write_text("\n".join(text[:2]) + "\n", encoding="utf-8")    # as a poller saw it at 08:00:20
        job = parse.parse_job(str(launched))
        self.assertTrue(job.is_preparing)                                  # no result record yet
        with patch.object(workspace, "load_jobs", side_effect=lambda ws, roots, runs=None: [job]):
            r = self.client.get("/job/prepare-run/live"); self.addCleanup(r.close)
            snap = r.get_json()
            self.assertEqual((snap["state"], snap["running"], snap["preparing"]["stage"], snap["trials"]), ("preparing", False, "image", []))
            self.assertEqual(snap["counts"]["total"], 2)                   # job.prepare already said how many
            page = self.client.get("/job/prepare-run"); self.addCleanup(page.close)
            html = page.get_data(as_text=True)
            self.assertIn('id="live-board"', html)                          # the board, in its preparing state
            self.assertIn('aria-controls="view-live" aria-selected="true"', html)   # and the view it opens on
            self.assertNotIn('id="preparing"', html)                        # not the pre-feed banner
            out = self.render(snap)
            self.assertTrue(out["status"].startswith("preparing: image"))
            self.assertIn("in this stage", out["status"])
            self.assertFalse(out["finished"]); self.assertEqual(out["tiles"].count("lb-tile"), 0)
            self.assertIn("Preparing <b>image</b>", out["flight"]); self.assertIn("Nothing is scheduled yet", out["flight"])

    def test_a_runner_s_arm_is_watched_on_its_board_then_read_as_results(self):
        """A LongMemEval arm's config and live feed open before its trials exist.
        Trials appear one per question on completion. The page then opens
        Results, with links to the trial pages."""
        arm = self.root / "lme-arm"
        shutil.copytree(NATIVE / "lme-arm", arm)
        # mid-run, as the folder was before the arm ended: its config and feed only
        running = self.root / "lme-running"
        running.mkdir(); shutil.copy(arm / "config.json", running); shutil.copy(arm / "events.jsonl", running)
        cases = {"lme-running": parse.parse_job(str(running)), "lme-arm": parse.parse_job(str(arm))}
        self.assertTrue(cases["lme-running"].is_preparing)
        self.assertEqual(sorted((t.trial_name, t.outcome) for t in cases["lme-arm"].trials), [("q0", "failed_verification"), ("q1", "resolved")])
        # the relay's record is each trial's evidence: tokens, cached, cost, the 429 the client survived
        q0 = next(t for t in cases["lme-arm"].trials if t.trial_name == "q0")
        self.assertEqual((q0.n_input_tokens, q0.n_cache_tokens, q0.cost_usd, q0.n_rate_limited_retries, q0.has_trajectory, q0.has_trace),
                         (120, 60, 0.0004, 1, True, True))
        self.assertIsNotNone(cases["lme-arm"].duration_min)
        self.assertEqual((cases["lme-arm"].runner_judge, cases["lme-arm"].questions_from), ("official gpt-4o · evaluate_qa.py", "longmemeval_s"))
        with patch.object(workspace, "load_jobs", side_effect=lambda ws, roots, runs=None: list(cases.values())):
            for job_id, opens, base in (("lme-running", "live", ""), ("lme-arm", "results", "/job/lme-arm")):
                with self.subTest(job_id):
                    page = self.client.get("/job/" + job_id); self.addCleanup(page.close)
                    self.assertEqual(page.status_code, 200)
                    html = page.get_data(as_text=True)
                    self.assertIn('id="live-board"', html); self.assertNotIn('id="preparing"', html)
                    self.assertIn('LongMemEval <span class="mono">9e0b455f4ef0</span>', html)          # what ran: the runner and its commit
                    self.assertNotIn(">harbor ", html); self.assertNotIn("Copy command", html)          # never Harbor, never a harbor run line
                    self.assertNotIn("oracle · passed", html)                                         # LongMemEval's oracle arm is not Harbor's control
                    self.assertNotIn("runtime <", html)                                               # no agent runtime to name
                    # the judge reads the trajectories the arm wrote; a running arm has none yet
                    (self.assertIn if base else self.assertNotIn)('id="judgement"', html)
                    self.assertIn(f'data-trial-base="{base}"', html)                                  # a trial link only once there is a trial page
                    self.assertRegex(html, rf'id="tab-{opens}"[^>]*aria-selected="true"')
            trial = self.client.get("/trial/lme-arm/q0"); self.addCleanup(trial.close)
            html = trial.get_data(as_text=True)
            self.assertEqual(trial.status_code, 200)
            self.assertIn("What the phases leave of the trial", html); self.assertNotIn("Harbor", html.split("<main", 1)[1].split("</main>", 1)[0])   # a reader's run, in its own words (the tour after it names both runners)
            self.assertNotIn("How it worked", html); self.assertNotIn(">Tool calls</h3>", html)                    # edits and tests are an agent's, not one call's
            self.assertNotIn('id="runner-verdict"', html)                                                   # no record of the judge's call is kept: no card
            self.assertIn('id="usage-mix"', html); self.assertIn("cache <b>60</b>", html)  # the one call drawn: from cache, new, written
            self.assertNotIn("asks its model once", html)  # recorded usage does not establish how many calls ran
            job = self.client.get("/job/lme-arm"); self.addCleanup(job.close)
            page = job.get_data(as_text=True)
            self.assertIn("Trajectory judge", page); self.assertIn("LongMemEval's judge (official gpt-4o · evaluate_qa.py) sets outcomes", page)
            runs = self.client.get("/runs"); self.addCleanup(runs.close)
            listing = runs.get_data(as_text=True)
            self.assertNotIn("No nop or oracle ran", listing)                                              # a runner's controls are its own arms
            self.assertIn(" · 2 questions", listing); self.assertNotIn("mixed · ", listing)                 # the questions every arm answers
            live = self.client.get("/job/lme-arm/live"); self.addCleanup(live.close)
            board = live.get_json()
            self.assertEqual((board["state"], board["counts"]["resolved"], board["counts"]["unresolved"]), ("finished", 1, 1))

    def test_a_task_scored_on_its_parts_shows_its_score_and_no_solve_rate(self):
        """Each task's cases form one trial with a mean score. The run shows the
        mean across cases, no solve rate, and each trial's answers and scores."""
        arm = self.root / "parts-arm"
        shutil.copytree(NATIVE / "parts-arm", arm)
        job = parse.parse_job(str(arm))
        self.assertEqual(sorted((t.trial_name, t.outcome_label, t.score, t.n_parts) for t in job.trials), [("t1", "Scored", 0.5, 2), ("t2", "Scored", 1.0, 1)])
        with patch.object(workspace, "load_jobs", side_effect=lambda ws, roots, runs=None: [job]):
            page = self.client.get("/job/parts-arm"); self.addCleanup(page.close)
            html = page.get_data(as_text=True)
            self.assertEqual(page.status_code, 200)
            hero = html.split('id="run-hero"', 1)[1].split("</div>\n  </div>", 1)[0]
            self.assertIn(">Mean score<", hero); self.assertIn('id="adjusted-rate">0.67<', hero)        # two of the three cases, not the mean of two tasks
            self.assertNotIn("Adjusted rate", hero); self.assertIn("No pass or fail in this benchmark: no rate", hero)
            self.assertRegex(html, r'<b title="The mean score of its 2 parts[^"]*">0\.50</b>')          # neither resolved nor failed: its score
            self.assertIn('<span class="oc-word sr">Scored</span>', html)
            trial = self.client.get("/trial/parts-arm/t1"); self.addCleanup(trial.close)
            html = trial.get_data(as_text=True)
            self.assertEqual(trial.status_code, 200)
            self.assertIn("Sums's score", html); self.assertNotIn("Sums's judge", html)
            self.assertIn("across 2 cases; unscored parts count nothing.", html)
            table = html.split('id="runner-parts"', 1)[1].split("</table>", 1)[0]
            self.assertIn("<th>Expected</th>", table)
            rows = [" ".join(r.split()) for r in table.split("<tr>")[2:]]
            self.assertIn('<td class="num mono">3</td><td>Add 2 and 2.</td><td>5</td><td>4</td>', rows[1])   # at its published place: the trap was the second
            self.assertIn(">0.000<", rows[1]); self.assertNotIn("Divide by nothing", html)
            runs = self.client.get("/runs"); self.addCleanup(runs.close)
            self.assertEqual(runs.status_code, 200)
            live = self.client.get("/job/parts-arm/live"); self.addCleanup(live.close)
            board = live.get_json()
            self.assertEqual((board["state"], board["counts"]["scored"], board["counts"]["resolved"]), ("finished", 2, 0))
            self.assertEqual([(t["trial"], t["outcome"], t["score"], t["parts"]) for t in board["trials"]], [("t1", "scored", 0.5, 2), ("t2", "scored", 1.0, 1)])
            self.assertEqual([t["band"] for t in board["trials"]], ["partial", "full"])           # the classifier's band, beside the score

    def test_job_page_opens_on_live_while_running_and_on_results_after(self):
        running = self.client.get("/job/running-run"); self.addCleanup(running.close)
        html = running.get_data(as_text=True)
        self.assertIn('id="live-board"', html)
        self.assertIn('data-endpoint="/job/running-run/live"', html)
        self.assertIn('id="live-board-initial"', html)        # first paint needs no fetch
        self.assertIn("live-board.js", html); self.assertIn("live-board.css", html)
        self.assertIn('aria-controls="view-live" aria-selected="true"', html)
        self.assertIn('id="view-results" aria-labelledby="tab-results" hidden', html)
        self.assertIn('id="results-badge" data-trials="0">as of load<', html)                       # Results is the page as it loaded
        self.assertIn("Results as of this page's load", html); self.assertNotIn("This run is still going", html)
        # ?view= wins, both ways: a link opens the view it was copied from
        asked = self.client.get("/job/running-run?view=results"); self.addCleanup(asked.close)
        self.assertIn('aria-controls="view-results" aria-selected="true"', asked.get_data(as_text=True))
        ended = self.client.get("/job/ended-run?view=live"); self.addCleanup(ended.close)
        self.assertIn('aria-controls="view-live" aria-selected="true"', ended.get_data(as_text=True))
        ended = self.client.get("/job/ended-run"); self.addCleanup(ended.close)
        body = ended.get_data(as_text=True)
        self.assertIn('aria-controls="view-results" aria-selected="true"', body)          # ended: Results opens
        self.assertIn('id="live-board"', body); self.assertNotIn("as of load", body)      # Live stays, as the record of the run
        old = self.client.get("/job/old-run?view=live"); self.addCleanup(old.close)
        body = old.get_data(as_text=True)
        self.assertEqual(old.status_code, 200)
        self.assertNotIn('id="live-board"', body); self.assertNotIn('role="tablist"', body)   # no feed: one view, no tabs

    def test_launch_logs_precede_the_board_and_remain_selectable(self):
        from nullius import execution
        plan = execution.Plan(name="old-run", script="true", jobs=[{"name": "old-run"}])
        ex = execution.Execution(plan, root=str(self.root / "logs-test"), run=lambda *a, **k: (0, ""))
        ex.jobs = str(self.root)
        with patch.dict(execution.EXECUTIONS, {ex.id: ex}, clear=True):
            for jobs in ([], [self.no_feed]):
                with self.subTest(job_exists=bool(jobs)), patch.object(workspace, "load_jobs", return_value=jobs):
                    body = self.client.get("/job/old-run").get_data(as_text=True)
                    self.assertIn('aria-controls="view-logs" aria-selected="true"', body)
                    self.assertIn('id="view-logs"', body)
                    self.assertIn('id="execution-lines"', body.split('id="view-logs"', 1)[1])
                    self.assertIn('data-state="unknown"', body)
                    self.assertIn('id="view-live" aria-labelledby="tab-live" hidden', body)
                    self.assertNotIn('location.reload()', body)
            with patch.object(sys.modules["web.runs"], "_live_board_state", return_value={"running": True, "initial": live.snapshot(self.running.dir)}):
                body = self.client.get("/job/old-run").get_data(as_text=True)
                self.assertIn('aria-controls="view-live" aria-selected="true"', body)
                body = self.client.get("/job/old-run?view=logs").get_data(as_text=True)
                self.assertIn('aria-controls="view-logs" aria-selected="true"', body)
                self.assertIn('id="view-live" aria-labelledby="tab-live" hidden', body)

    def test_feed_readiness_switches_to_live_unless_another_tab_was_chosen(self):
        if not self.node:
            self.skipTest("node not available")
        script = r"""
const vm = require('vm'), fs = require('fs'), assert = require('assert');
const source = fs.readFileSync(process.argv[1], 'utf8');
for (const query of ['', '?view=live', '?view=logs', '?view=results']) {
  for (const click of [null, 'logs', 'results']) {
    const panels = {}, events = {};
    const tabs = ['live', 'logs', 'results'].map(view => {
      panels['view-' + view] = {hidden: view !== (query === '?view=results' ? 'results' : 'logs')};
      return {dataset: {viewTab: view}, events: {},
        setAttribute() {}, getAttribute() { return 'view-' + view; },
        addEventListener(k, f) { this.events[k] = f; }};
    });
    const location = {href: 'http://localhost/job/demo' + query};
    const doc = {readyState: 'complete',
      querySelectorAll() { return tabs; },
      getElementById(id) { return panels[id] || null; },
      addEventListener(k, f) { events[k] = f; }};
    vm.runInNewContext(source, {document: doc, URL, location,
      history: {replaceState(a, b, url) { location.href = String(url); }}});
    if (click) tabs.find(t => t.dataset.viewTab === click).events.click();
    events['live-ready']();
    const chosen = click || (query === '?view=logs' ? 'logs' : query === '?view=results' ? 'results' : 'live');
    assert.equal(panels['view-' + chosen].hidden, false, query + ' click=' + click);
  }
}
"""
        subprocess.run([self.node, "-e", script, str(APP_DIR / "static/runs/live-board.js")],
                       capture_output=True, text=True, check=True)

    def render(self, snapshot, **opts):
        if not self.node:
            self.skipTest("node not available")
        prog = ("const L=require(" + json.dumps(str(APP_DIR / "static" / "runs" / "live-board.js")) + ");"
                "const s=JSON.parse(process.argv[1]);const o=JSON.parse(process.argv[2]);"
                "process.stdout.write(JSON.stringify(L.render(s,Object.assign({trialBase:'/job/demo-x3'},o))));")
        out = subprocess.run([self.node, "-e", prog, json.dumps(snapshot), json.dumps(opts)], capture_output=True, text=True, check=True)
        return json.loads(out.stdout)

    def board(self, out):
        """Every part a user reads, in the board's order, as one text."""
        return visible(" ".join(out[k] for k in ("head", "meta", "stats", "legend", "lanesLine", "winners", "tiles", "flight", "drawer")))

    def test_renderer_reads_the_reference_snapshot(self):
        s = json.loads((FIXTURE / "expected.json").read_text())
        out = self.render(s)
        self.assertFalse(out["finished"]); self.assertEqual(out["state"], "running")
        self.assertNotIn("$0", self.board(out)); self.assertNotIn("spent", out["meta"])   # null cost: left out, never $0
        self.assertEqual(out["tiles"].count('class="lb-tile'), len(s["trials"]))         # every trial, one tile
        running = [t for t in s["trials"] if t["state"] == "running"]
        done = [t for t in s["trials"] if t["state"] == "done"]
        self.assertEqual(out["flight"].count('<tr class="lb-row'), len(running) + len(done))   # a row per trial in flight, then each that ended
        self.assertEqual(out["flight"].count('<tr class="lb-row lb-ended'), len(done))
        self.assertLess(out["flight"].rfind('lbp-'), out["flight"].find('lb-ended'))          # the running on top, the ended below
        self.assertIn('class="lb-open-row" href="/trial/demo-x3/', out["flight"])              # an ended trial opens its page
        other = self.render(s, trialBase="/job/demo-x3?workspace=b")
        self.assertRegex(other["flight"], r'href="/trial/demo-x3/[^"?]+\?workspace=b"')        # and stays in the job's workspace
        named = self.render(dict(s, trials=[dict(running[0], task="4")]), noun="task")
        self.assertIn(">Task 4<", named["flight"])                                            # a bare number reads with its noun
        self.assertIn('class="lb-tile done lbo-resolved', out["tiles"])                  # a resolved trial's tile
        self.assertEqual(out["drawer"], "")                                               # nothing selected
        opened = self.render(s, selected=running[0]["trial"])
        self.assertIn('href="/trial/demo-x3/', opened["drawer"])                          # the drawer links to its trial
        self.assertIn(escape(running[0]["task"].split("__")[-1]), opened["drawer"])

    def test_renderer_names_a_timeout_as_results_does(self):
        """A timeout and an agent error end as Execution error on Results: one chip, counting both, and one filter."""
        at = lambda n: f"2026-09-12T18:00:{n:02d}Z"
        line = lambda n, event, trial=None, **d: json.dumps({"ts": at(n), "seq": n, "job": "j", "trial": trial, "event": event, **d})
        feed = [line(1, "job.start", n_total=2, n_concurrent=2)] + [line(2 + i, "trial.phase", f"u{i}", phase="agent_run") for i in range(2)]
        feed += [line(10, "trial.end", "u0", outcome="timeout"), line(11, "trial.end", "u1", outcome="agent_error")]
        with tempfile.TemporaryDirectory() as d:
            path = Path(d, "events.jsonl")
            path.write_text("\n".join(feed) + "\n")
            s = live.load(path).snapshot()
        out = self.render(s)
        self.assertEqual(re.sub(r"\s+", " ", visible(out["legend"])), "Resolved 0 Failed verification 0 Execution error 2")
        self.assertEqual(out["legend"].count('data-filter="agent_error"'), 1)
        self.assertNotIn("data-filter=\"timeout\"", out["legend"])

    def test_renderer_draws_a_scored_trial_by_its_band(self):
        """A full, two partial and a zero score, a score missing, an infra error and one trial running, folded from a
        feed, then drawn: a chip, a colour and a form per band, the full count beside the mean, and a Score column."""
        at = lambda n: f"2026-09-12T18:00:{n:02d}Z"
        line = lambda n, event, trial=None, **d: json.dumps({"ts": at(n), "seq": n, "job": "j", "trial": trial, "event": event, **d})
        feed = [line(1, "job.start", n_total=7, n_concurrent=7)] + [line(2 + i, "trial.phase", f"u{i}", phase="agent_run") for i in range(7)]
        feed += [line(10, "trial.end", "u0", outcome="scored", score=1.0), line(11, "trial.end", "u1", outcome="scored", score=0.94),
                 line(12, "trial.end", "u2", outcome="scored", score=0.0), line(13, "trial.end", "u3", outcome="infra_error"),
                 line(14, "trial.end", "u5", outcome="scored", score=0.996), line(15, "trial.end", "u6", outcome="scored")]
        with tempfile.TemporaryDirectory() as d:
            path = Path(d, "events.jsonl")
            path.write_text("\n".join(feed) + "\n")
            s = live.load(path).snapshot()
        out = self.render(s)
        self.assertEqual(visible(out["legend"]), "Full score 1 Partial score 2 Zero score 1 Scored 1 Infra error 1")   # the score missing keeps its outcome
        self.assertEqual(re.findall(r'<span class="([^"]+)" style="flex', out["mixbar"]),
                         ["lbo-scored sb-full", "lbo-scored sb-partial", "lbo-scored sb-zero", "lbo-scored", "lbo-infra_error"])
        self.assertIn('class="lb-tile done lbo-scored sb-full" data-trial="u0"', out["tiles"])
        self.assertIn('class="lb-tile done lbo-scored sb-partial" data-trial="u1" style="--fill:94%"', out["tiles"])
        self.assertIn('class="lb-tile done lbo-scored sb-zero" data-trial="u2"', out["tiles"])
        self.assertIn('class="lb-tile done lbo-scored" data-trial="u6"', out["tiles"])
        self.assertIn('title="u1: Partial score 0.94"', out["tiles"]); self.assertIn('title="u2: Zero score"', out["tiles"])
        self.assertIn('title="u5: Partial score 0.996"', out["tiles"])                              # never 1.00 below the full score
        self.assertIn("Mean score so far 0.73 Full score so far 1 /5", visible(out["stats"]))
        self.assertIn('<th class="num">Score</th>', out["flight"])
        self.assertIn('<td class="num">1.00</td>', out["flight"]); self.assertIn('<td class="num">0.94</td>', out["flight"])
        self.assertIn('<td class="num">0.996</td>', out["flight"])
        self.assertIn('<span class="lb-outcome lbo-scored sb-zero"><i></i>Scored</span>', out["flight"])   # the word stays, the dot is the band's
        self.assertIn("Score 0.996", visible(self.render(s, selected="u5")["drawer"]))
        zero = self.render(s, filter="scored-zero")
        lit = re.findall(r'class="lb-tile [^"]*?(?<! dim)" data-trial="([^"]+)"', zero["tiles"])
        self.assertEqual(lit, ["u2"])                                                            # the filter keeps the zeros alone
        self.assertEqual(re.findall(r'<tr class="lb-row (?:lb-ended)?" data-trial="([^"]+)"', zero["flight"]), ["u2"])
        # a scored snapshot without bands (one score off the scale, or an older server): one chip
        plain = self.render(dict(s, trials=[{k: v for k, v in t.items() if k != "band"} for t in s["trials"]]))
        self.assertEqual(visible(plain["legend"]), "Scored 5 Infra error 1")
        self.assertNotIn("Full score", visible(plain["stats"])); self.assertNotIn("sb-", plain["tiles"] + plain["flight"])

    def test_renderer_score_text_agrees_with_the_template_filter_at_the_endpoints(self):
        s = json.loads((FIXTURE / "expected.json").read_text())
        score = web.app.jinja_env.filters["score"]
        for value, expected in ((0, "0.00"), (-0.0, "0.00"), (1, "1.00"), (.5, "0.50"),
                                (.996, "0.996"), (.9999999, "0.9999999"),
                                (.9999999999999999, "0.9999999999999999"),
                                (.004, "0.004"), (1e-9, "0.000000001"),
                                (1e-100, "0." + "0" * 99 + "1"), (1e-101, "1e-101"), (5e-324, "5e-324")):
            with self.subTest(value=value):
                trial = dict(s["trials"][0], state="done", outcome="scored", score=value,
                             band="zero" if value == 0 else "full" if value == 1 else "partial")
                out = self.render(dict(s, trials=[trial]), selected=trial["trial"])
                self.assertIn(f'<td class="num">{expected}</td>', out["flight"])
                self.assertIn(f"Score {expected}", visible(out["drawer"]))
                if 0 < value < 1:
                    self.assertIn(f"Partial score {expected}", out["tiles"])
                self.assertEqual(score(value), expected)

    def test_renderer_says_a_spending_cap_as_the_job_page_does(self):
        """One amount, one reading: the cap on the board is what ledger.usd gives, under a cent too."""
        s = json.loads((FIXTURE / "expected.json").read_text())
        amounts = [1, 10, 0.5, 0.395, 0.154, 0.004, 0.00015, 0.00004, 0.002017442, 1234.5]
        said = [re.search(r"spending cap \$([0-9.]+)", visible(self.render(dict(s, budget={"max_usd": v}))["meta"])) for v in amounts]
        self.assertEqual([m and m[1] for m in said], [ledger.usd(v) for v in amounts])   # 0.00015 read "$0.0001", 0.00004 "$0.00"
        self.assertNotIn("spending cap", self.render(s)["meta"])                         # none said where the run has none

    def test_renderer_says_not_run_for_what_a_finished_run_never_began(self):
        """A standard run's feed: six units queued, two run, then its cap ends it. Folded, then drawn."""
        at = lambda n: f"2026-09-12T18:00:{n:02d}Z"
        line = lambda n, event, trial=None, **d: json.dumps({"ts": at(n), "seq": n, "job": "j", "trial": trial, "event": event, **d})
        feed = [line(1, "job.start", n_total=6, n_concurrent=2)] + [line(2 + i, "trial.queued", f"u{i}", position=i) for i in range(6)]
        feed += [line(10, "trial.phase", "u0", phase="agent_run"), line(11, "trial.phase", "u1", phase="agent_run"),
                 line(20, "trial.end", "u0", outcome="resolved", reward=1.0), line(21, "trial.end", "u1", outcome="budget")]
        with tempfile.TemporaryDirectory() as d:
            path = Path(d, "events.jsonl")
            path.write_text("\n".join(feed) + "\n")
            going = live.load(path).snapshot()
            path.write_text("\n".join(feed + [line(22, "job.end", n_completed=1, n_errored=1, n_cancelled=4)]) + "\n")
            ended = live.load(path).snapshot()
        out = self.render(going, selected="u3")
        self.assertIn("Queued 4", visible(out["stats"])); self.assertIn('u3: queued"', out["tiles"]); self.assertIn("Queued, position 4", visible(out["drawer"]))
        out = self.render(ended, selected="u3")
        self.assertIn("Not run 4", visible(out["stats"])); self.assertNotIn("Queued", visible(out["stats"]))
        self.assertIn('u3: not run"', out["tiles"]); self.assertNotIn(': queued"', out["tiles"])
        self.assertIn("Not run", visible(out["drawer"])); self.assertNotIn("Queued", visible(out["drawer"]))

    def test_renderer_shows_the_last_log_line_when_no_activity_and_it_is_redacted(self):
        s = json.loads((FIXTURE / "expected.json").read_text())
        retail = next(t for t in s["trials"] if t["last_line"])
        out = self.render(dict(s, trials=[dict(retail, activity=None)]))
        self.assertIn("[REDACTED]", out["flight"])                     # the fixture's key-shaped string, scrubbed
        self.assertNotIn("sk-abcdefghijklmnopqrstuvwxyz1234567890", self.board(out))

    def test_renderer_leaves_unreported_counters_absent_not_zero(self):
        s = json.loads((FIXTURE / "expected.json").read_text())
        quiet = next(t for t in s["trials"] if t["state"] == "running" and t["step"] is None)
        self.assertIsNone(quiet["n_input_tokens"]); self.assertIsNone(quiet["cost_usd"])
        out = self.render(dict(s, trials=[dict(quiet, timeout_sec=None)]), selected=quiet["trial"])
        self.assertNotIn(">Steps<", out["flight"]); self.assertNotIn(">Tokens<", out["flight"])   # nothing reported them: no column
        self.assertNotRegex(visible(out["flight"]), r"\d:\d\d of ")                             # no limit: the time alone
        self.assertNotIn("of –", visible(out["flight"])); self.assertNotIn("no limit", out["drawer"])
        text = self.board(out)
        self.assertNotIn("step 0", text); self.assertNotIn("tokens 0", text); self.assertNotIn("$0", text)
        self.assertNotIn("Steps", out["drawer"]); self.assertNotIn("Cost", out["drawer"])        # the drawer lists only what was reported

    def running_with(self, **fields):
        """The rate-eta snapshot's running trial, given ``fields``, alone on the board."""
        s = json.loads((FIXTURE / "rate-eta" / "expected.json").read_text())
        t = next(t for t in s["trials"] if t["state"] == "running")
        return self.render(dict(s, trials=[dict(t, **fields)]), selected=t["trial"])

    def test_renderer_draws_the_steps_of_the_limit_and_the_calls_of_a_running_trial(self):
        """Both numbers when both are known: a bar and "37 of 100", then the calls of the cap."""
        out = self.running_with(step=37, step_limit=100, calls=41, calls_limit=100)
        flight = visible(out["flight"])
        self.assertIn("telecom-0 execution 2m 40s of 1h 00m 37 of 100 41 of 100 182.4k", flight)
        self.assertIn("width:37.0%", out["flight"])
        self.assertIn(">Steps<", out["flight"]); self.assertIn(">Model calls<", out["flight"])
        drawer = visible(out["drawer"])
        self.assertIn("Steps 37 of 100", drawer); self.assertIn("Model calls 41 of 100", drawer)
        full = self.running_with(step=120, step_limit=100)                                     # past its limit: a full bar, never more
        self.assertIn('width:100.0%', full["flight"]); self.assertIn("120 of 100", visible(full["flight"]))

    def test_failed_requests_show_even_without_successful_calls_or_tokens(self):
        out = self.running_with(calls=0, failed_requests=149, request_error="agent: HTTP 400",
                                n_input_tokens=0, n_output_tokens=0)
        self.assertIn("149 failed requests", visible(out["flight"]))
        self.assertIn("Failed requests 149", visible(out["drawer"]))
        self.assertIn("Last request error agent: HTTP 400", visible(out["drawer"]))

    def test_renderer_says_the_calls_with_and_without_a_cap(self):
        for fields, said in (({"calls": 41}, "41"), ({"calls": 1}, "1"), ({"calls": 0}, "0"),
                             ({"calls": 41, "calls_limit": 100}, "41 of 100"), ({"calls": 1, "calls_limit": 100}, "1 of 100")):
            with self.subTest(fields):
                out = self.running_with(**fields)
                self.assertRegex(visible(out["flight"]), rf"2m 40s of 1h 00m 8 {said} 182\.4k")   # no step limit: the bare step
                self.assertNotIn(" steps", visible(out["flight"]))
        none = self.running_with(calls=None)
        self.assertNotIn("calls", visible(none["flight"])); self.assertNotIn("Model calls", none["drawer"])

    def test_renderer_says_the_limits_time_only_where_the_phase_has_one(self):
        timed, open_ended = self.running_with(), self.running_with(timeout_sec=None)
        self.assertIn("execution 2m 40s of 1h 00m", visible(timed["flight"])); self.assertIn("execution, 2m 40s of 1h 00m", visible(timed["drawer"]))
        self.assertIn("execution 2m 40s 8", visible(open_ended["flight"])); self.assertIn("execution, 2m 40s · my-agent", visible(open_ended["drawer"]))
        self.assertNotIn("of –", visible(open_ended["flight"])); self.assertNotIn("no limit", open_ended["drawer"])

    def test_renderer_draws_a_feed_without_the_runners_counts_as_before(self):
        """No step limit and no calls on any trial: no calls column, the bare step, the columns as they were."""
        for name in ("expected.json", "rate-eta/expected.json", "harbor-progress-x8/expected.json"):
            with self.subTest(name):
                s = json.loads((FIXTURE / name).read_text())
                self.assertFalse(any(k in t for t in s["trials"] for k in ("step_limit", "calls", "calls_limit")))
                live = dict(s, state="running", running=True, finished_at=None)
                out = self.render(live, selected=s["trials"][0]["trial"])
                self.assertNotRegex(visible(out["flight"]), r"\d+ (of \d+ )?(calls?|steps)\b")
                self.assertNotIn("Model calls", out["flight"] + out["drawer"]); self.assertNotIn("lb-steps", out["flight"])
                self.assertNotRegex(visible(out["drawer"]), r"Steps \d+ of")
        self.assertIn("telecom-0 execution 2m 40s of 1h 00m 8 182.4k", visible(self.running_with()["flight"]))   # the base's words

    def test_renderer_reads_harbors_recorded_run(self):
        s = json.loads((FIXTURE / "harbor-oracle-x4" / "expected.json").read_text())
        out = self.render(s, results="/job/demo-x3?workspace=b&view=results")
        self.assertTrue(out["finished"]); self.assertEqual(out["status"], "")
        self.assertEqual(out["tiles"].count('class="lb-tile done lbo-resolved'), 4)
        for task in ("harbor/hello-world", "harbor/hello-alpine", "reward-kit-example", "harbor/hello-user"):
            self.assertIn(escape(task.split("/")[-1]), out["tiles"])      # no tile is blank
        self.assertIn("The feed saw 4 of 4 trials end, 4 resolved", visible(out["flight"]))
        self.assertIn('href="/job/demo-x3?workspace=b&amp;view=results"', out["flight"])   # the settled board points at Results, the page's own
        self.assertIn("100", out["stats"])                                 # raw and adjusted so far, from the feed's outcomes
        self.assertNotIn("$0", self.board(out)); self.assertNotIn("tokens", out["meta"])   # the oracle reports no counters
        opened = self.render(s, selected=s["trials"][0]["trial"])
        self.assertEqual(opened["drawer"].count('class="lb-seg lbp-'), 0)  # no timeline in a bare snapshot: no phases drawn
        self.assertEqual(opened["drawer"].count('<span class="lbp-'), 4)   # but the four phases are named, each with its time

    def test_renderer_reads_harbors_recorded_progress_run(self):
        # The P3 recording: four reporting trials carry step, tokens and a
        # redacted activity line; four silent ones read "–" in those cells; the header has a measured rate.
        s = json.loads((FIXTURE / "harbor-progress-x8" / "expected.json").read_text())
        self.assertGreater(s["tokens_per_sec"], 0)
        live = dict(s, state="running", running=True, finished_at=None,
                    trials=[dict(t, state="running", phase="agent_run", outcome=None, timeout_sec=None) for t in s["trials"]])
        out = self.render(live)
        self.assertEqual(out["flight"].count('<tr class="lb-row'), 8)
        self.assertIn(">Steps<", out["flight"]); self.assertIn(">Tokens<", out["flight"])   # some trial reported them: the columns show
        self.assertEqual(out["flight"].count('class="lb-line"'), 4)          # one activity line per reporting trial
        self.assertEqual(out["flight"].count('class="lb-line na"'), 4)       # and "–" for the silent ones
        self.assertIn("[REDACTED]", out["flight"])
        meta = visible(out["meta"])
        self.assertNotIn("cached", meta); self.assertIn("2.7k out", meta)      # no cache count was reported: absent, not 0
        self.assertIn("tokens / s, last 30 s", meta)
        self.assertNotIn("$0", self.board(out)); self.assertNotIn("step 0", self.board(out))

    def test_renderer_leaves_an_unknown_total_absent_while_preparing(self):
        # Harbor's prepare lines carry no n_total: the board must not read "0 / 0".
        s = json.loads((FIXTURE / "harbor-prepare-x4" / "expected-preparing.json").read_text())
        self.assertIsNone(s["counts"]["total"])
        out = self.render(s)
        self.assertTrue(out["status"].startswith("preparing: tasks"))
        self.assertIn("0<small>/?</small>", out["stats"]); self.assertNotIn("/0", out["stats"]); self.assertNotIn("null", out["stats"])
        self.assertIn('class="v na">–</span>', out["stats"])                  # queued: not yet known
        after = self.render(json.loads((FIXTURE / "harbor-prepare-x4" / "expected.json").read_text()))
        self.assertIn("4<small>/4</small>", after["stats"]); self.assertTrue(after["finished"])

    def test_renderer_shows_rate_and_eta_as_text_beside_phase_counters_outcome_and_activity(self):
        # rate-eta: hand-written so that one snapshot carries everything the
        # board can say — a measured rate (126100 tokens over the 30 s window →
        # 4203/s), an ETA (median 172 s × 3 remaining ÷ 2), a phase with time in
        # it, counters, two outcomes, and an activity line the writer put a key
        # into. The strings are pinned as rendered, not as folded: test_live pins
        # the numbers, this pins their text.
        s = json.loads((FIXTURE / "rate-eta" / "expected.json").read_text())
        self.assertEqual((s["tokens_per_sec"], s["eta_sec"]), (126100 / 30, 92.0))
        out = self.render(s)
        self.assertIn("4.2k tokens / s, last 30 s", visible(out["meta"]))
        self.assertIn("wall 20m 00s per trial", visible(out["meta"]))
        self.assertIn("795.5k tokens (590.0k cached, 10.5k out)", visible(out["meta"]))
        self.assertEqual(out["head"], "started 10:00:00, 6m 00s elapsed")
        stats = visible(out["stats"])
        self.assertIn("Done 2 /5 Running 2 Queued 1 Rate 0.3 /min", stats)
        self.assertNotIn("ETA", stats)                                          # no ETA card: a guess, not a count
        self.assertIn("Raw solve rate so far 50 % Adjusted so far 50 %", stats)   # 1 resolved of 2 ended
        self.assertNotIn("spent", out["meta"]); self.assertNotIn("$0", self.board(out))   # cost not reported: left out
        # phase and time in phase against its limit, counters, the outcomes as chips
        flight = visible(out["flight"])
        self.assertIn("telecom-0 execution 2m 40s of 1h 00m 8 182.4k", flight)
        self.assertIn("Resolved 1", visible(out["legend"])); self.assertIn("Failed verification 1", visible(out["legend"]))
        self.assertIn('aria-label="tau3-banking_knowledge-task-002: queued"', out["tiles"])
        # the activity line, redacted on read: the key is on the feed, not on the board
        self.assertIn('tool call tau3-runtime_send_message_to_user token=<span class="lb-red">[REDACTED]</span>', out["flight"])
        feed = (FIXTURE / "rate-eta" / "events.jsonl").read_text()
        self.assertIn("sk-test-abcdefghijklmnopqrstuvwxyz1234", feed)
        self.assertNotIn("sk-test-", json.dumps(out))
        self.assertEqual(out["status"], "")                                    # running: the board says it all, no footer
        self.assertFalse(out["finished"])

    def test_renderer_shows_the_four_leader_states_as_text(self):
        # single-agent, strict win, tie, undecided — one fixture each.
        single = self.render(json.loads((FIXTURE / "rate-eta" / "expected.json").read_text()))
        self.assertEqual((single["lanes"], single["winners"], single["lanesLine"]), (0, "", ""))   # one lane, nothing to win
        self.assertNotIn("won", visible(single["meta"] + single["stats"]))

        win = self.render(json.loads((FIXTURE / "two-agents" / "expected.json").read_text()))
        self.assertIn('<tr data-task="tau3-bench__tau3-airline-0"><td class="task" title="tau3-bench__tau3-airline-0">tau3-bench__tau3-airline-0</td>'
                      '<td class="num">1.00</td><td class="num">0.00</td><td><b class="lb-win">my-agent</b></td></tr>', win["winners"])
        self.assertIn("tau3-bench__tau3-airline-0 1.00 0.00 my-agent", visible(win["winners"]))
        self.assertIn("my-agent 3 / 3 completed · 1.00 mean reward · 1 won", visible(win["lanesLine"]))
        self.assertIn("opencode 2 / 3 completed · 1 running · 0.50 mean reward · 0 won", visible(win["lanesLine"]))   # 1.0 and 0.0 finished
        self.assertEqual(win["tiles"].count('class="lb-tile'), 6)                                       # every trial, once
        self.assertNotIn("$0", visible(win["lanesLine"])); self.assertNotIn("spent", visible(win["lanesLine"]))

        tie = self.render(json.loads((FIXTURE / "two-agents-tie" / "expected.json").read_text()))
        self.assertEqual(tie["lanes"], 2); self.assertIn('data-winners="2"', tie["winners"])
        self.assertIn('<td class="num">1.00</td><td class="num">1.00</td><td><span class="na">tie</span></td></tr>', tie["winners"])
        self.assertIn('<td class="num">0.00</td><td class="num">0.00</td><td><span class="na">tie</span></td></tr>', tie["winners"])
        text = visible(tie["winners"])
        self.assertIn("Winner per task my-agent opencode winner tau3-bench__tau3-airline-0 1.00 1.00 tie tau3-bench__tau3-retail-0 0.00 0.00 tie", text)
        self.assertEqual(text.count("tie"), 2 + 1)                                      # two rows, and the footnote
        self.assertNotIn("undecided", text); self.assertNotIn('class="lb-win"', tie["winners"])   # nobody is named
        self.assertEqual(visible(tie["lanesLine"]).count("0 won"), 2)

        early = self.render(json.loads((FIXTURE / "two-agents-undecided" / "expected.json").read_text()))
        self.assertEqual(early["lanes"], 2); self.assertIn('data-winners="2"', early["winners"])
        self.assertIn('<td class="num">1.00</td><td class="num"><span class="na">–</span></td><td><span class="lb-open">undecided</span></td></tr>', early["winners"])
        self.assertIn('<td class="num"><span class="na">–</span></td><td class="num"><span class="na">–</span></td><td><span class="lb-open">undecided</span></td></tr>', early["winners"])
        text = visible(early["winners"])
        self.assertIn("tau3-bench__tau3-airline-0 1.00 – undecided tau3-bench__tau3-retail-0 – – undecided", text)
        self.assertEqual(text.count("undecided"), 2)
        self.assertNotIn("tie", text.replace("A tie names nobody", "")); self.assertNotIn('class="lb-win"', early["winners"])
        self.assertEqual(visible(early["lanesLine"]).count("0 won"), 2)
        self.assertNotIn("tokens / s", early["meta"])                                  # nothing in the window: no rate, not 0
        self.assertIn("wall 20m 00s per trial", visible(early["meta"]))

    def test_renderer_marks_a_finished_job(self):
        s = json.loads((FIXTURE / "expected.json").read_text())
        out = self.render(dict(s, state="finished", running=False, finished_at="2026-09-12T18:40:00Z"))
        self.assertTrue(out["finished"]); self.assertEqual(out["status"], "")
        self.assertNotIn('ETA', out["stats"])
        stopped = self.render(dict(s, state="finished", running=False, ended_by="stopped", finished_at="2026-09-12T18:40:00Z"))
        self.assertEqual(stopped["stateLabel"], "Stopped"); self.assertIn("Stopped at 18:40:00", visible(stopped["flight"]))
        # a feed written before the snapshot carried a state: derived from running and the counts
        legacy = {k: v for k, v in s.items() if k not in ("state", "launched_at", "preparing")}
        self.assertTrue(self.render(dict(legacy, running=False))["finished"])
        self.assertTrue(self.render(dict(legacy, running=True, counts=dict(s["counts"], running=0, completed=0)))["status"].startswith("starting"))

    def test_the_drawer_draws_one_trials_phases_from_the_feeds_own_times(self):
        root = FIXTURE / "harbor-oracle-x4"
        from nullius.runs import live
        s = live.snapshot(str(root), with_timeline=True)
        trial = s["trials"][0]
        out = self.render(s, selected=trial["trial"])
        self.assertEqual(out["drawer"].count('class="lb-seg lbp-'), 4)              # four phases, each a segment on its own clock
        self.assertIn('class="lb-cap lbo-resolved"', out["drawer"])                  # and its outcome where it ended
        self.assertIn("ended " + s["timeline"][trial["trial"]]["ended"][11:19], visible(out["drawer"]))
        self.assertNotIn(" so far", visible(out["drawer"]))                          # nothing is still running in a finished trial

    def test_a_crowd_in_flight_shows_the_nearest_their_limit_first(self):
        s = json.loads((FIXTURE / "rate-eta" / "expected.json").read_text())
        base = next(t for t in s["trials"] if t["state"] == "running")
        crowd = [dict(base, trial=f"t{k:02d}", task=f"x__task-{k:02d}", elapsed_sec=10 * k, timeout_sec=300) for k in range(20)]
        out = self.render(dict(s, trials=crowd, counts=dict(s["counts"], running=20, total=20, completed=0)))
        self.assertEqual(out["flight"].count('<tr class="lb-row'), 12)
        self.assertIn("12 of 20 in flight, nearest their limit first", visible(out["flight"]))
        first = re.search(r'data-trial="(t\d+)"', out["flight"]).group(1)
        self.assertEqual(first, "t19")                                                # the one nearest its limit on top
        self.assertEqual(self.render(dict(s, trials=crowd, counts=dict(s["counts"], running=20, total=20, completed=0)), showAll=True)["flight"].count('<tr class="lb-row'), 20)
        many = self.render(dict(s, trials=crowd * 4))
        self.assertTrue(many["manyTiles"])                                             # past sixty trials, smaller tiles

class ARunAndItsJob(unittest.TestCase):
    """A run is shown on the job its own folder holds: never on a job of that
    name in another workspace, a link to its neighbour, or a newer run's."""

    def setUp(self):
        from nullius import execution
        stack = ExitStack(); self.addCleanup(stack.close)
        self.tmp = Path(stack.enter_context(tempfile.TemporaryDirectory(prefix="nullius-ui-owner-")))
        self.ex = self.run_in("runs", 1.0)
        stack.enter_context(patch.object(web.shared, "WS_HOME", str(self.tmp / "workspaces")))
        stack.enter_context(patch.dict(web.shared.STATE, {"workspace": None, "roots": [], "label": "", "job_roots": []}, clear=True))
        stack.enter_context(patch.dict(execution.EXECUTIONS, {self.ex.id: self.ex}, clear=True))
        stack.enter_context(patch.dict(web.app.config, TESTING=True))
        self.a = workspace.create(web.shared.WS_HOME, [self.ex.jobs], "A")
        web.shared.open_workspace(self.a)
        self.client = web.app.test_client()

    def run_in(self, root, started):
        from nullius import execution
        ex = execution.Execution(execution.Plan(name="job-x", script="true", jobs=[{"name": "job-x"}], recipe={"name": root}),
                                 root=str(self.tmp / root), run=lambda *a, **k: (0, ""))
        ex.id, ex.started, ex.state, ex.finished = f"job-x-{root}", started, "stopped", 1789773420.0
        job_with_feed(Path(ex.jobs), "job-x")
        return ex

    def other(self, label, link=None):
        """Another workspace: with its own job-x, or a link to *link* under that name."""
        root = self.tmp / label
        job_with_feed(root, "job-x") if link is None else (root.mkdir(), (root / "job-x").symlink_to(link))
        return workspace.create(web.shared.WS_HOME, [str(root)], label)

    def shown(self, ws):
        """(the run whose strip the job page of *ws* shows, the recipe its New run opens, the poll's ended_by)."""
        html = self.client.get(f"/job/job-x?workspace={ws.name}").get_data(as_text=True)
        strip = re.search(r'data-stop="/run/([^"/]+)/stop"', html)
        self.assertEqual(bool(strip), 'id="tab-logs"' in html); self.assertEqual(bool(strip), 'id="ended-by-runner"' in html)
        link = unescape(re.search(r'href="(/new-run\?[^"]*)"', html).group(1))
        recipe = re.search(r'"loadRecipe":\s*\{"name":\s*"(\w+)"', self.client.get(link).get_data(as_text=True))
        return strip and strip.group(1), recipe and recipe.group(1), self.client.get(f"/job/job-x/live?workspace={ws.name}").get_json().get("ended_by")

    def test_a_job_of_that_name_elsewhere_is_not_the_run_s(self):
        from nullius import execution
        mine = (self.ex.id, "runs", "stopped")
        self.assertEqual(self.shown(self.a), mine)
        self.assertEqual(self.shown(self.other("b")), (None, None, None))
        job_with_feed(Path(self.ex.jobs), "sibling")
        self.assertEqual(self.shown(self.other("neighbour", Path(self.ex.jobs) / "sibling")), (None, None, None))
        self.assertEqual(self.shown(self.other("linked", Path(self.ex.jobs) / "job-x")), mine)
        newer = self.run_in("newer", 2.0)
        with patch.dict(execution.EXECUTIONS, {newer.id: newer}):
            self.assertEqual(self.shown(self.a), mine)
            self.assertEqual(self.shown(workspace.create(web.shared.WS_HOME, [newer.jobs], "N")), (newer.id, "newer", "stopped"))

    def listed(self, ws):
        """The Runs page of *ws*, opened: (its launches' keys, the Deletes it offers, its rows' states, what its
        links offer, its pulse)."""
        web.shared.open_workspace(ws)
        html = self.client.get("/runs?view=launch").get_data(as_text=True)
        return (re.findall(r'<section class="launch" data-launch="([^"]+)"', html), re.findall(r'action="(/launch/[^"]+/delete)"', html),
                re.findall(r'class="la-state ([^"]+)"', html), [t for t in ("continue or stop", "Recipe") if ">" + t + "</a>" in html],
                self.client.get("/runs/pulse").get_json()["signature"])

    def test_the_runs_page_lists_a_run_only_over_the_folder_it_writes(self):
        """Another workspace's job of that name is a launch of its own: none of the run's state, links, Delete or pulse."""
        key = f"run:{self.ex.id}"
        delete = lambda **form: self.client.post(f"/launch/{key}/delete", data=form).status_code
        self.ex._save()
        b = self.other("b")
        with patch.object(web.shared, "_require_csrf"), patch.object(web.shared, "_local_client", return_value=True):
            self.assertEqual(self.listed(self.a)[:3], ([key], [f"/launch/{key}/delete"], ["stopped"]))
            self.assertEqual(self.listed(b)[:4], (["inferred:job-x"], [], ["running"], []))
            pulse = self.listed(b)[4]
            self.ex.state = "paused"
            self.assertEqual(self.listed(self.a)[2:4], (["not-run"], ["continue or stop", "Recipe"]))
            self.assertEqual(self.listed(b)[1:], ([], ["running"], [], pulse))
            self.ex.state = "stopped"
            self.assertEqual((delete(), os.path.isdir(self.ex.dir)), (404, True))             # B is open: not its launch
            self.assertIn(f'data-launch="{key}"', self.client.get("/launches").get_data(as_text=True))
            self.listed(self.a)
            self.assertEqual((delete(), os.path.isdir(self.ex.dir), os.path.isdir(b.roots[0] + "/job-x")), (302, False, True))

    def test_the_job_page_offers_the_delete_of_its_own_launch_only(self):
        """A job shown from another workspace than the open one: not the open one's launch of that name."""
        from nullius import execution
        newer = self.run_in("newer", 2.0)
        spaces = [(self.a, self.ex), (workspace.create(web.shared.WS_HOME, [newer.jobs], "N"), newer)]
        with patch.dict(execution.EXECUTIONS, {newer.id: newer}):
            for ex in (self.ex, newer):
                ex._save()
            for opened, _ in spaces:
                web.shared.open_workspace(opened)
                for shown, ex in spaces:
                    html = self.client.get(f"/job/job-x?workspace={shown.name}").get_data(as_text=True)
                    self.assertIn(f'data-stop="/run/{ex.id}/stop"', html)
                    self.assertEqual(re.findall(r'href="/runs\?[^"]*delete=run(?:%3A|:)([^"&#]+)', html), [ex.id] if shown is opened else [],
                                     (opened.label, shown.label))
            # A's own Delete takes A's run, not the newer one of that name
            with patch.object(web.shared, "_require_csrf"), patch.object(web.shared, "_local_client", return_value=True):
                self.assertEqual(self.listed(self.a)[:2], ([f"run:{self.ex.id}"], [f"/launch/run:{self.ex.id}/delete"]))
                page = self.client.get("/runs?view=launch").get_data(as_text=True)
                asked = visible(" ".join(re.findall(r'<template class="launch-ask">(.*?)</template>', page, re.S)))
                self.assertIn("workspace A", asked); self.assertNotIn("workspace N", asked)
                self.assertEqual(self.client.post(f"/launch/run:{self.ex.id}/delete").status_code, 302)
                self.assertEqual((os.path.isdir(self.ex.dir), os.path.isdir(newer.dir)), (False, True))

    def test_two_runs_that_plan_one_job_in_one_workspace_offer_no_delete(self):
        """Neither wrote it: the block is the first record's, whichever is the newer, and no Delete takes either."""
        from nullius import execution
        later = self.run_in("later", 2.0)
        for ex in (self.ex, later):
            ex._save(); shutil.rmtree(Path(ex.jobs) / "job-x")
        both = workspace.create(web.shared.WS_HOME, [self.ex.jobs, later.jobs], "Both")
        for first, second in ((self.ex, later), (later, self.ex)):
            with self.subTest(first=first.id), patch.dict(execution.EXECUTIONS, {first.id: first, second.id: second}, clear=True), \
                 patch.object(web.shared, "_require_csrf"), patch.object(web.shared, "_local_client", return_value=True):
                self.assertEqual(self.listed(both)[:2], ([f"run:{first.id}"], []))
                self.assertEqual(self.client.post(f"/launch/run:{first.id}/delete").status_code, 302)
                self.assertEqual([os.path.isdir(e.dir) for e in (first, second)], [True, True])
                second.state = "paused"                                  # the block is the first record's: not paused
                self.assertEqual(self.listed(both)[3], [])               # nor a link that would open the newer of the two
                self.assertNotIn('href="/job/job-x', self.client.get("/runs?view=launch").get_data(as_text=True))
                second.state = "stopped"

    def followed(self, ws, opened=None):
        """Where the links of the one block of *ws*, and of its All runs, lead, followed with *opened* open (*ws* by
        default): (the runs its job links show, the recipes its recipe links open)."""
        web.shared.open_workspace(ws)
        html = self.client.get("/runs?view=launch").get_data(as_text=True)
        web.shared.open_workspace(opened or ws)
        strips = [re.search(r'data-stop="/run/([^"/]+)/stop"', self.client.get(unescape(u)).get_data(as_text=True))
                  for u in re.findall(r'href="(/job/job-x[^"]*)"', html)]
        return ({s and s.group(1) for s in strips}, {self.opened(unescape(u)) for u in re.findall(r'href="(/new-run\?run=[^"]*)"', html)})

    def test_a_row_not_written_yet_opens_its_own_run_not_a_newer_one_elsewhere(self):
        from nullius import execution
        later = self.run_in("later", 2.0)
        for ex in (self.ex, later):
            shutil.rmtree(Path(ex.jobs) / "job-x")
        self.ex.state = "paused"
        with patch.dict(execution.EXECUTIONS, {later.id: later}):
            self.assertEqual(self.listed(self.a)[3], ["continue or stop", "Recipe"])
            self.assertEqual(self.followed(self.a), ({self.ex.id}, {(200, "runs")}))

    def test_a_runs_page_links_its_own_job_run_and_recipe_whichever_workspace_is_open(self):
        """A's and N's paused runs each write job-x and two shards into their own folder; E holds none. Every link of
        A's Runs page - a row, its Open, a shard, "continue or stop", the recipe, an All runs row - followed with A, N
        or E open, opens A's job, A's run and A's recipe, written or not yet."""
        from nullius import execution
        from tests.test_standard_shard import write_shard
        newer = self.run_in("newer", 2.0)
        for ex in (self.ex, newer):
            ex.plan.jobs += [{"name": f"job-x-s-shard-{i}of2"} for i in (1, 2)]
            for i in (1, 2):
                write_shard(ex.jobs, f"job-x-s-shard-{i}of2", [f"u-{i}"], i, 2, total=2, launch="job-x-s")
            ex.state = "paused"
        (self.tmp / "e").mkdir()
        spaces = [self.a, workspace.create(web.shared.WS_HOME, [newer.jobs], "N"), workspace.create(web.shared.WS_HOME, [str(self.tmp / "e")], "E")]
        with patch.dict(execution.EXECUTIONS, {newer.id: newer}):
            for written in (True, False):
                if not written:
                    for ex in (self.ex, newer):
                        shutil.rmtree(ex.jobs); os.makedirs(ex.jobs)
                web.shared.open_workspace(self.a)
                html = self.client.get("/runs").get_data(as_text=True)
                self.assertEqual([t in html for t in ("continue or stop", ">Recipe</a>", 'title="job-x-s-shard-2of2">shard 2')],
                                 [True] * 3, written)
                self.assertEqual(len(re.findall(r'<td data-col="run"><a href="/job/job-x', html)), 3 if written else 0)
                for opened in spaces:
                    self.assertEqual(self.followed(self.a, opened), ({self.ex.id}, {(200, "runs")}), (written, opened.label))

    def test_two_folders_of_one_job_in_one_workspace_show_the_first_and_offer_no_delete(self):
        """The row, its link and its state are the first root's; whose launch it is cannot be told: no Delete, no recipe."""
        from nullius import execution
        newer = self.run_in("newer", 2.0)
        with patch.dict(execution.EXECUTIONS, {newer.id: newer}), patch.object(web.shared, "_require_csrf"), \
             patch.object(web.shared, "_local_client", return_value=True):
            for first, second in ((self.ex, newer), (newer, self.ex)):
                first._save(); second._save()
                second.state, first.state = "failed", "stopped"
                ws = workspace.create(web.shared.WS_HOME, [first.jobs, second.jobs], f"first {first.id}")
                self.assertEqual(self.listed(ws)[:4], ([f"run:{first.id}"], [], ["stopped"], []))
                self.assertEqual(self.followed(ws), ({first.id}, set()))
                self.assertEqual(self.client.post(f"/launch/run:{first.id}/delete").status_code, 302)
                self.assertEqual([os.path.isdir(e.dir) for e in (first, second)], [True, True])

    def test_a_sibling_not_written_yet_opens_from_a_workspace_that_holds_the_written_job_alone(self):
        self.ex.plan.jobs.append({"name": "job-y"})
        ws = self.other("linked", Path(self.ex.jobs) / "job-x")
        web.shared.open_workspace(ws)
        html = self.client.get("/runs?view=launch").get_data(as_text=True)
        links = [unescape(u) for u in re.findall(r'href="(/job/job-y[^"]*)"', html)]
        self.assertTrue(links)
        for u in links:
            self.assertIn(f'data-stop="/run/{self.ex.id}/stop"', self.client.get(u).get_data(as_text=True), u)
        # another run that plans job-y, listed first, joins the workspace by its own written job: the saved link opens neither
        from nullius import execution
        b = execution.Execution(execution.Plan(name="b", script="true", jobs=[{"name": "job-b"}, {"name": "job-y"}], recipe={}),
                                root=str(self.tmp / "b"), run=lambda *a, **k: (0, ""))
        b.id, b.started, b.state = "run-b", 2.0, "paused"
        job_with_feed(Path(b.jobs), "job-b")
        with patch.dict(execution.EXECUTIONS, {b.id: b, self.ex.id: self.ex}, clear=True), patch.object(web.shared, "_require_csrf"):
            web.shared.adopt_roots([str(Path(b.jobs) / "job-b")], into=ws.name)
            self.assertNotIn('href="/job/job-y', self.client.get("/runs?view=launch").get_data(as_text=True))
            for u in links:
                r = self.client.get(u)
                self.assertEqual((r.status_code, "data-stop=" in r.get_data(as_text=True)), (404, False), u)

    def test_the_pulse_moves_with_the_run_of_each_folder_listed(self):
        """Two folders of one name, each a root: either one's run moves the pulse, a run of that name elsewhere does not."""
        from nullius import execution
        second, outside = self.run_in("second", 2.0), self.run_in("outside", 3.0)
        pulse = lambda: self.client.get("/runs/pulse").get_json()["signature"]
        with patch.dict(execution.EXECUTIONS, {second.id: second, outside.id: outside}):
            for n, order in enumerate(((self.ex, second), (second, self.ex))):
                web.shared.open_workspace(workspace.create(web.shared.WS_HOME, [str(Path(e.jobs) / "job-x") for e in order], f"roots {n}"))
                for ex, moves in ((self.ex, True), (second, True), (outside, False)):
                    before = pulse()
                    ex.state = "running"
                    self.assertEqual(pulse() != before, moves, (n, ex.id))
                    ex.state = "stopped"

    def test_two_folders_of_one_job_count_and_check_as_the_first_and_list_each_as_it_is(self):
        """An agent's and a nop's folder of one id: the launch and Compare read the first; All runs reads each folder,
        the header and the workspace's counts count each, and the pulse follows the first one's run."""
        from nullius import execution
        nop = self.run_in("nop", 2.0)
        cfg = Path(nop.jobs) / "job-x" / "config.json"
        write_json(cfg, dict(json.loads(cfg.read_text()), agents=[{"name": "nop"}]))
        nop.state = "failed"
        with patch.dict(execution.EXECUTIONS, {nop.id: nop}):
            for first, second in ((self.ex, nop), (nop, self.ex)):
                ws = workspace.create(web.shared.WS_HOME, [first.jobs, second.jobs], f"first {first.id}")
                web.shared.open_workspace(ws)
                html = self.client.get("/runs?view=launch").get_data(as_text=True)
                block = html[html.index('<section class="launch"'):html.index("</section>", html.index('<section class="launch"'))]
                check = first is nop
                self.assertEqual(('data-control="nop"' in block, "task check" in block), (check, check), first.id)
                self.assertEqual(sorted(re.findall(r'title="This run was (\w+) at', html)), ["failed", "stopped"])     # All runs: each its own
                self.assertIn('data-runs="1"', html)                                    # the header: the agent's folder, wherever it is
                self.assertIn('<span class="dot">·</span>1 check</span>', html)        # and the nop's
                with web.app.test_request_context("/"):
                    self.assertEqual([bool(web.runs.feasibility.control_of(j)) for _, j, _, _ in web.runs.offered()], [check])
                    web.workspaces._COUNTS.clear()
                    self.assertEqual(web.workspaces._counts(ws, (), ()), {"runs": 1, "checks": 1})
                pulse = self.client.get("/runs/pulse").get_json()["signature"]
                first.state = "running"
                self.assertNotEqual(self.client.get("/runs/pulse").get_json()["signature"], pulse)
                first.state = "failed" if check else "stopped"

    def test_a_second_folder_of_one_job_is_a_run_unless_it_started_with_the_first(self):
        """Two folders of one id that started apart are two runs, in the header and the workspace's counts; one that
        started when the other did is a copy of that run: All runs lists it once, and nothing counts it twice."""
        from nullius import execution
        other = self.run_in("other", 2.0)
        with patch.dict(execution.EXECUTIONS, {other.id: other}):
            for n, at in ((1, "2026-12-07T10:00:00Z"), (2, "2026-12-07T11:00:00Z")):
                for ex, started in ((self.ex, "2026-12-07T10:00:00Z"), (other, at)):
                    res = Path(ex.jobs) / "job-x" / "result.json"
                    write_json(res, dict(json.loads(res.read_text()), started_at=started))
                ws = workspace.create(web.shared.WS_HOME, [self.ex.jobs, other.jobs], f"{n} started")
                web.shared.open_workspace(ws)
                html = self.client.get("/runs").get_data(as_text=True)
                self.assertIn(f'data-runs="{n}"', html)
                self.assertEqual(len(re.findall(r'title="This run was (\w+) at', html)), n)          # All runs: a copy once
                with web.app.test_request_context("/"):
                    web.workspaces._COUNTS.clear()
                    self.assertEqual(web.workspaces._counts(ws, (), ()), {"runs": n, "checks": 0})

    def test_a_row_reads_the_end_of_the_record_that_placed_it(self):
        """Two records write one folder: the block, its row's state and its withheld Delete are the first's, whichever is newer;
        its row opens the job with neither run's controls."""
        from nullius import execution
        later = self.run_in("later", 2.0)
        shutil.rmtree(later.jobs); os.symlink(self.ex.jobs, later.jobs)
        later.state = "failed"
        for first, second in ((self.ex, later), (later, self.ex)):
            with self.subTest(first=first.id), patch.dict(execution.EXECUTIONS, {first.id: first, second.id: second}, clear=True):
                first._save(); second._save()
                self.assertEqual(self.listed(self.a)[:3], ([f"run:{first.id}"], [], [first.state]))
                self.assertEqual(self.followed(self.a), ({None}, set()))
                # nor can its rerun or cap routes take the newer one: they hand the job's own run, none here, to again_offer
                for route in ("rerun", "cap"):
                    with patch.object(web.execute, "again_offer", return_value=None) as offer, patch.object(web.shared, "_require_csrf"), \
                            patch.object(web.shared, "_local_client", return_value=True):
                        self.assertEqual(self.client.post(f"/job/job-x/{route}?workspace={self.a.name}", json={}).status_code, 409)
                        self.assertIsNone(offer.call_args.args[1], route)

    def opened(self, url):
        """(status, the recipe the builder opens at *url*)."""
        r = self.client.get(url)
        recipe = re.search(r'"loadRecipe":\s*\{"name":\s*"(\w+)"', r.get_data(as_text=True))
        return r.status_code, recipe and recipe.group(1)

    def test_a_job_not_written_yet_is_prepared_only_where_its_run_writes(self):
        """Two runs plan job-x, neither wrote it: each workspace prepares its own, one that would not find it none."""
        from nullius import execution
        later = self.run_in("later", 2.0)
        for ex in (self.ex, later):
            shutil.rmtree(Path(ex.jobs) / "job-x")
        (self.tmp / "empty").mkdir(); job_with_feed(Path(self.ex.jobs), "sibling")
        spaces = [(self.a, self.ex), (workspace.create(web.shared.WS_HOME, [later.jobs], "L"), later),
                  (workspace.create(web.shared.WS_HOME, [str(self.tmp / "empty")], "Empty"), None),
                  (workspace.create(web.shared.WS_HOME, [str(Path(self.ex.jobs) / "sibling")], "Sibling"), None),
                  (self.other("linked", Path(self.ex.jobs) / "job-x"), self.ex)]
        for runs in ({}, {later.id: later}):                   # A's run alone, then the later one too
            for ws, ex in spaces:
                with self.subTest(ws.label, later=bool(runs)), patch.dict(execution.EXECUTIONS, runs):
                    ex = ex if runs or ex is self.ex else None
                    r = self.client.get(f"/job/job-x?workspace={ws.name}")
                    strip = re.search(r'data-stop="/run/([^"/]+)/stop"', r.get_data(as_text=True))
                    self.assertEqual((r.status_code, strip and strip.group(1)), (200, ex.id) if ex else (404, None))
                    for ask in ("like", "run"):
                        self.assertEqual(self.opened(f"/new-run?{ask}=job-x&workspace={ws.name}"),
                                         (200, os.path.basename(ex.root)) if ex else (404, None), ask)

    def test_a_bare_run_link_opens_the_run_of_that_name(self):
        """/new-run with no workspace named: ?run= opens the open workspace's run first, then any of that name."""
        for ws in (self.a, self.other("empty", self.tmp / "nowhere"), self.other("imported")):
            web.shared.open_workspace(ws)
            self.assertEqual(self.opened("/new-run?run=job-x"), (200, "runs"), ws.label)
            # ?like= stays in the open workspace: its run, no job, or the job's own record
            self.assertEqual(self.opened("/new-run?like=job-x"), {"A": (200, "runs"), "empty": (404, None), "imported": (200, None)}[ws.label])


if __name__ == "__main__":
    unittest.main()
