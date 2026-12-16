"""A runner's scored run, read from disk the way a run writes it: each
trial's score in result.json and its questions in verifier/parts.json. The
job page and the comparison break the mean score down by the field the
parts name (`by`)."""
from __future__ import annotations

import io
import json
import re
import tempfile
import unittest
from contextlib import ExitStack, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from nullius import workspace
from nullius.runs import parse
from tests.test_comparison import timed
from .test_routes import web


def scored_job(root: Path, job_id: str, trials: dict):
    """A job of one runner arm: per trial, its parts as (category, score)."""
    job = root / job_id
    job.mkdir(parents=True)
    (job / "config.json").write_text(json.dumps({
        "job_name": job_id, "runner": "locomo", "runner_label": "LoCoMo", "runner_items": ["conversation", "conversations"],
        "agents": [{"name": "conversation", "model_name": "gpt-4-turbo"}], "datasets": [{"name": "locomo10", "n_tasks": len(trials)}]}))
    (job / "result.json").write_text(json.dumps({"stats": {"n_trials": len(trials)}}))
    for name, parts in trials.items():
        t = job / name
        (t / "verifier").mkdir(parents=True)
        mean = sum(s for _, s in parts) / len(parts)
        (t / "result.json").write_text(json.dumps({
            "task_name": f"locomo10/{name}", "trial_name": name, "source": "locomo10",
            "verifier_result": {"rewards": {"score": mean}, "parts": {"n": len(parts), "scored": len(parts)}}}))
        (t / "verifier" / "parts.json").write_text(json.dumps({
            "says": "token F1, the mean over a conversation's questions", "nouns": "questions", "by": "category",
            "parts": [{"n": i + 1, "text": f"question {i + 1}", "score": s, "group": g} for i, (g, s) in enumerate(parts)]}))


class ScoredJobFromDisk(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory(prefix="nullius-scored-job-")
        tmp = Path(cls.temp.name)
        # 4-turbo: category 1 at 0.75 over 4, category 4 at 0.5 over 2; 3.5: 0.25 and 1.0
        scored_job(tmp / "jobs", "loco-gpt-4-turbo", {"conv-1": [(1, 1.0), (1, 1.0), (4, 0.5)], "conv-2": [(1, 0.5), (1, 0.5), (4, 0.5)]})
        scored_job(tmp / "jobs", "loco-gpt-3.5", {"conv-1": [(1, 0.0), (1, 0.5), (4, 1.0)], "conv-2": [(1, 0.5), (1, 0.0), (4, 1.0)]})
        # three conversations at the full score, two between, one at zero
        scored_job(tmp / "jobs", "loco-bands", {
            "conv-1": [(1, 1.0)], "conv-2": [(1, 0.5), (1, 1.0)], "conv-3": [(1, 0.0)],
            "conv-4": [(1, 1.0)], "conv-5": [(1, 0.5)], "conv-6": [(1, 1.0)]})
        cls.jobs = tmp / "jobs"
        for name, firsts in (("conv-1", (0.1, 0.2, 0.3)), ("conv-2", (1.0,))):      # 4-turbo's trials kept their calls
            timed(str(tmp / "jobs" / "loco-gpt-4-turbo" / name), firsts)
        cls.stack = ExitStack()
        cls.stack.enter_context(patch.object(web.shared, "WS_HOME", str(tmp / "ws")))
        cls.stack.enter_context(patch.dict(web.app.config, TESTING=True))
        cls.stack.enter_context(patch.dict(web.shared.STATE, {"workspace": None, "roots": [], "label": "", "job_roots": []}))
        cls.ws = workspace.create(str(tmp / "ws"), [str(tmp / "jobs")], label="scored")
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

    def test_the_job_page_shows_the_score_by_category_read_from_parts_json(self):
        html = self.page("/job/loco-gpt-4-turbo")
        rows = re.findall(r'<div class="kv by-group"[^>]*><span class="k">([^<]*)</span><span class="v">([^<]*) <small class="faint">(\d+)</small>', html)
        self.assertEqual(rows, [("Category 1", "0.75", "4"), ("Category 4", "0.50", "2")])
        mean = re.search(r'<span class="k">Mean score</span><span class="v">([^<]*)</span>', html)
        self.assertEqual(mean.group(1), "0.67")                                      # over the six questions, not the two conversations

    def test_the_job_page_shows_its_latency_over_every_call_of_its_trials(self):
        table = self.page("/job/loco-gpt-4-turbo").partition('id="job-latency"')[2].partition("</table>")[0]
        rows = [re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", row)).strip() for row in re.findall(r"<tr[^>]*>(.*?)</tr>", table, re.S)]
        # the middle of the four calls, never a mean of each trial's own: the command's numbers (test_cli's JobShow)
        self.assertEqual(rows, ["Calls Mean p50 p99", "Duration 4 2.00s 2.00s 2.00s", "TTFT 4 400.00ms 250.00ms 979.00ms"])
        self.assertNotIn('id="latency"', self.page("/job/loco-gpt-3.5"))                # no call kept: no section

    def test_the_comparison_has_a_row_a_category(self):
        name = self.ws.name
        text = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", self.page(f"/compare?pick={name}:loco-gpt-4-turbo&pick={name}:loco-gpt-3.5")))
        self.assertRegex(text, r"Category 1 0\.75 0\.25 ")
        self.assertRegex(text, r"Category 4 0\.50 1\.00 ")

    def test_a_scored_trial_is_drawn_by_its_band_on_the_job_page_the_runs_page_and_the_command(self):
        from nullius.runs import cli
        bands = cli.job_detail(parse.parse_job(str(self.jobs / "loco-bands")))["score_bands"]
        self.assertEqual(bands, {"full": 3, "partial": 2, "zero": 1})
        html = self.page("/job/loco-bands")
        bar = html.split('class="mix run-mix"', 1)[1].split("</div>", 1)[0]
        self.assertEqual(re.findall(r'class="mseg fx hl oc-scored sb-(\w+)" style="flex:(\d+)" data-o="scored"', bar),
                         [("full", "3"), ("partial", "2"), ("zero", "1")])          # the Scored part, a segment a band
        self.assertIn('aria-label="Zero score: 1"', bar)
        self.assertRegex(html, r'<dt>full score</dt><dd id="full-score"[^>]*>3/6</dd>')
        self.assertIn('<span>Scored</span>', html)                                    # the legend row and its filter stay
        # one Scored row, so the judge's lanes keep their lines: its swatch, and the filter menu's, in the bands' colours
        self.assertIn('<i class="sw sb-banded"></i><b>6</b>', html)
        self.assertIn('<i class="sw oc-scored sb-banded"></i><span>Scored</span>', html)
        runs = self.page("/runs")
        self.assertIn('class="chip oc-scored sb-banded"', runs)
        self.assertIn('title="Full score: 3&#10;Partial score: 2&#10;Zero score: 1&#10;"', runs)
        self.assertRegex(runs, r'<span class="seg oc-scored sb-full" style="flex:3"></span><span class="seg oc-scored sb-partial" style="flex:2"></span>'
                               r'<span class="seg oc-scored sb-zero" style="flex:1"></span>')

    def test_every_trial_score_sets_the_scale_but_only_scored_trials_count(self):
        from nullius.runs import cli
        for score in (3.0, -0.1, None, 1.0):
            with self.subTest(score=score), tempfile.TemporaryDirectory() as d:
                root = Path(d)
                scored_job(root, "mixed", {"partial": [(1, .5)], "error": [(1, 1)]})
                path = root / "mixed/error/result.json"
                result = json.loads(path.read_text())
                result["verifier_result"]["rewards"] = {} if score is None else {"score": score}
                result["exception_info"] = {"exception_type": "ApiRateLimitError"}
                path.write_text(json.dumps(result))
                job = parse.parse_job(str(root / "mixed"))
                self.assertEqual({t.trial_name: t.outcome for t in job.trials},
                                 {"partial": "scored", "error": "rate_limited"})
                expected = None if score in (3.0, -0.1) else {"full": 0, "partial": 1, "zero": 0}
                self.assertEqual(job.score_bands, expected)
                output = io.StringIO()
                with redirect_stdout(output):
                    self.assertEqual(cli.main(["show", d, "mixed", "--json"]), 0)
                self.assertEqual(json.loads(output.getvalue())["score_bands"], expected)
                output = io.StringIO()
                with redirect_stdout(output):
                    self.assertEqual(cli.main(["show", d, "mixed"]), 0)
                with patch.object(web.shared, "_jobs_for_request", return_value=[job]), \
                        patch.object(web.shared, "_load_jobs", return_value=[job]):
                    html = self.page("/job/mixed")
                    runs = self.page("/runs")
                if expected is None:
                    self.assertNotIn("full score", output.getvalue())
                    self.assertNotIn("sb-", html + runs)
                    self.assertNotIn('id="full-score"', html)
                else:
                    self.assertIn("scored: 0 full score · 1 partial · 0 zero", output.getvalue())
                    self.assertRegex(html, r'<dt>full score</dt><dd id="full-score"[^>]*>0/1</dd>')
                    self.assertIn('class="mseg fx hl oc-scored sb-partial" style="flex:1"', html)
                    self.assertIn('class="seg oc-scored sb-partial" style="flex:1"', runs)


class ScoredAttempts(unittest.TestCase):
    """A scored task's row: its mean score, and a square per attempt filled by its score."""

    def row(self, scores):
        with tempfile.TemporaryDirectory(prefix="nullius-scored-attempts-") as d:
            job_id = "attempts"
            scored_job(Path(d), job_id, {f"t{n}": [("1", score)] for n, score in enumerate(scores)})
            for n in range(len(scores)):
                path = Path(d, job_id, f"t{n}", "result.json")
                path.write_text(json.dumps(dict(json.loads(path.read_text()), task_name="locomo10/t")))
            job = parse.parse_job(str(Path(d, job_id)))
            with patch.object(web.shared, "_jobs_for_request", return_value=[job]):
                page = web.app.test_client().get(f"/job/{job_id}")
            self.addCleanup(page.close)
            return re.search(r'<span class="group-pass">.*?</td>', page.get_data(as_text=True), re.S)[0]

    def test_grouped_best_score_agrees_with_command_json(self):
        from nullius.runs import cli
        with tempfile.TemporaryDirectory() as d:
            scored_job(Path(d), "grouped", {"a1": [("1", 0)], "a2": [("1", 1)],
                                           "b1": [("1", 0)], "b2": [("1", 0)],
                                           "c1": [("1", 1)], "c2": [("1", 1)]})
            for name in ("a1", "a2", "b1", "b2", "c1", "c2"):
                path = Path(d, "grouped", name, "result.json")
                result = json.loads(path.read_text())
                result["standard"] = {"unit": name[0]}
                result["verifier_result"]["group"] = "A" if name[0] in "ab" else "B"
                path.write_text(json.dumps(result))
            job = parse.parse_job(str(Path(d, "grouped")))
            self.assertEqual(cli.job_detail(job)["score_summary"]["grouped_best"], .75)
            with patch.object(web.shared, "_jobs_for_request", return_value=[job]):
                response = web.app.test_client().get("/job/grouped")
            self.addCleanup(response.close)
            self.assertEqual(response.status_code, 200)
            html = response.get_data(as_text=True)
            self.assertIn("Grouped best of 2", html)
            self.assertIn('Grouped mean</span><span class="v">0.6250', html)
            self.assertIn('Grouped best of 2</span><span class="v">0.7500', html)
            self.assertIn('Best of 2</span><span class="v">0.6667', html)

    def test_squares_are_filled_by_scores_out_of_one_only(self):
        row = self.row([1.0, 0.5, 0.0])
        self.assertIn('title="Mean score of 3 attempts"><b>0.50</b>', row)
        self.assertEqual(re.findall(r"--fill:(\d+)%", row), ["100", "50", "0"])
        self.assertIn('title="Attempt 2: 0.50"', row)
        self.assertEqual(re.findall(r'class="sw oc-scored sw-fill sb-(\w+)"', row), ["full", "partial", "zero"])
        self.assertIn('title="Attempt 1: 0.996"', self.row([0.996, 1.0]))          # a partial score never reads 1.00
        self.assertRegex(self.row([0.996]), r'<b[^>]*>0\.996</b>')
        row = self.row([3.0, 0.5])
        self.assertIn("<b>1.75</b>", row)
        self.assertNotIn("sw-fill", row); self.assertNotIn("--fill", row); self.assertNotIn("sb-", row)

if __name__ == "__main__":
    unittest.main()
