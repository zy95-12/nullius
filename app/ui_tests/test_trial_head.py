"""The trial page's head: its own metrics, without repeated run metadata.

A block says only what the trial has: no dash under a label and no repeated
benchmark, runner, agent or model cards. Jobs are synthetic, from tests.test_feasibility, and the scored
runner fixture; nothing is run."""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import tempfile
import time
import unittest
from contextlib import ExitStack
from html import unescape
from unittest.mock import patch

from nullius import NO_VALUE, workspace
from nullius.judge import store
from nullius.runs import artifacts, parse
from nullius.traces import trajectory
from tests.test_feasibility import swe_report, write_job
from tests.test_reconcile import record
from .test_routes import APP_DIR, web

NATIVE = APP_DIR / "tests" / "fixtures" / "native"


def text_of(html):
    return " ".join(unescape(re.sub(r"<[^>]+>", " ", html)).split())


class TrialHead(unittest.TestCase):
    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.stack.enter_context(patch.dict(web.app.config, TESTING=True))
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.client = web.app.test_client()

    def head(self, job, trial):
        """(the head's text, its HTML) of one trial's page."""
        with patch.object(web.shared, "_jobs_for_request", return_value=[job]):
            response = self.client.get(f"/trial/{job.job_id}/{trial}")
        self.addCleanup(response.close)
        self.assertEqual(response.status_code, 200)
        html = response.get_data(as_text=True)
        block = html.split('<nav class="trial-tabs"', 1)[0].partition('<div class="trial-head">')[2]
        return text_of(block), block

    def test_a_trial_keeps_its_metrics_and_leaves_run_metadata_on_the_overview(self):
        job = write_job(self.tmp.name, "tb-agent", "my-agent", {"good": 1})
        said, html = self.head(job, "good__x")
        self.assertEqual(said, "Outcome Resolved Reward 1")
        self.assertNotIn('th-card', html)
        with patch.object(web.shared, "_jobs_for_request", return_value=[job]):
            response = self.client.get(f"/job/{job.job_id}")
        self.addCleanup(response.close)
        overview = response.get_data(as_text=True)
        self.assertIn("my-agent", overview)
        self.assertIn("openai/x", overview)

    def test_usage_summary_covers_calls_totals_and_missing_records(self):
        from types import SimpleNamespace
        from nullius.traces.trajectory import CacheAccounting

        trial = SimpleNamespace(n_input_tokens=100, n_cache_tokens=20, n_output_tokens=30)
        def trajectory(series, cache=None, final=None, error=""):
            series = [dict(step_id=i, sent=100, cached=20, new=80, **p) for i, p in enumerate(series)]
            return SimpleNamespace(token_series=series, cache=cache, final_metrics=final or {},
                                   total_reasoning_tokens=None, error=error)
        cases = [
            ("one call", trajectory([dict(completion=30)], CacheAccounting("openai", 20, 80, 100, 20)), 100, 20, 30),
            ("multiple calls", trajectory([dict(completion=30), dict(completion=40)], CacheAccounting("anthropic", 120, 180, 200, 120)), 300, 120, 70),
            ("final metrics", trajectory([], CacheAccounting("openai", 40, 160, 200, 40), {"total_completion_tokens": 50}), 200, 40, 50),
            ("trial totals", None, 100, 20, 30),
            ("unreadable trajectory", trajectory([], error="bad JSON"), 100, 20, 30),
        ]
        with web.app.test_request_context():
            panel = web.app.jinja_env.get_template("traces/_usage.html").module.usage_panel
            for name, traj, sent, cached, output in cases:
                with self.subTest(name=name):
                    html = panel(trial, traj)
                    self.assertIn(f'aria-label="Input {sent} tokens, {cached} from cache; output {output} tokens"', html)
                    self.assertNotIn("asks its model once", html)
                    self.assertEqual("Prompt growth" in html, bool(traj and traj.token_series))      # no section with nothing in it
            native = panel(trial, None, [dict(step_id=1, sent=100, cached=20, new=80, completion=30)])
            self.assertIn('class="spark-col"', native)
            # a bar is as tall as its prompt: a call's new tokens keep 3px of it, and a call that sent none draws no such part
            grown = panel(trial, None, [dict(step_id=i, sent=s, cached=c, new=s - c, completion=0)
                                        for i, (s, c) in enumerate(((1000, 0), (1120, 1110), (1120, 1120)))])
            self.assertEqual([re.findall(r'class="(sp-\w+)" style="height:([\d.]+)px"', col) for col in grown.split('class="spark-col"')[1:]],
                             [[("sp-fresh", "78.6")], [("sp-fresh", "3"), ("sp-cached", "85.0")], [("sp-cached", "88.0")]])
            empty = SimpleNamespace(n_input_tokens=0, n_cache_tokens=0, n_output_tokens=0)
            self.assertEqual(str(panel(empty, None)).strip(), "")                # nor a panel: a control calls no model
            empty.n_output_tokens = 12
            self.assertIn('id="usage-mix"', panel(empty, None))
            # latency: a row a measure over the calls that measured it, the whole call first and what it holds indented
            # under it (TTFB inside TTFT); none measured, no table
            self.assertNotIn('id="usage-latency"', html)
            empty.latency = {"ttft": {"n": 6, "mean": 0.462074, "p50": 0.401347, "p99": 1.2}, "unmeasured": 2,
                             "ttfb": {"n": 6, "mean": 0.2, "p50": 0.2, "p99": 0.2},
                             "tpot": {"n": 5, "mean": 0.027787, "p50": 0.0005, "p99": 0.035064},
                             "duration": {"n": 8, "mean": 75.0, "p50": 2.5, "p99": 130.0}}
            table = panel(empty, None).partition('id="usage-latency"')[2].partition("</table>")[0]
            self.assertEqual([text_of(row) for row in re.findall(r"<tr[^>]*>(.*?)</tr>", table, re.S)],
                             ["Calls Mean p50 p99", "Duration 8 1m 15s 2.50s 2m 10s", "TTFT 6 462.07ms 401.35ms 1.20s",
                              "TTFB 6 200.00ms 200.00ms 200.00ms", "TPOT 5 27.79ms 500µs 35.06ms"])
            self.assertEqual(re.findall(r'--depth:(\d)">(\w+)<', table), [("0", "Duration"), ("1", "TTFT"), ("2", "TTFB"), ("1", "TPOT")])
            empty.n_output_tokens = 0                                            # calls timed that counted no token: the table alone
            self.assertIn('id="usage-latency"', panel(empty, None))
            self.assertNotIn('Tokens', panel(empty, None))
            # by role: a row a role that called, the side models under their agent; a measure no call took has a dash;
            # its agent alone, no table
            self.assertNotIn('id="usage-roles"', panel(empty, None))
            row = lambda key, label, depth, **said: dict(key=key, label=label, depth=depth, **said)
            empty.by_role = [row("agent", "Agent", 0, calls=12, input=3400, output=900, cost_usd=0.1234, ttft=0.34, duration=2.1),
                             row("side", "Side models", 1, calls=2, input=600, output=0, cost_usd=None, ttft=None, duration=None),
                             row("judge", "Judge", 0, calls=1, input=200, output=30, cost_usd=0.004, ttft=None, duration=1.2)]
            table = panel(empty, None).partition('id="usage-roles"')[2].partition("</table>")[0]
            self.assertEqual([text_of(row) for row in re.findall(r"<tr[^>]*>(.*?)</tr>", table, re.S)],
                             ["Calls Input Output Cost Mean TTFT Mean duration", "Agent 12 3.4k 900 $0.12 340.00ms 2.10s",
                              "Side models 2 600 0 – – –", "Judge 1 200 30 $0.0040 – 1.20s"])
            self.assertEqual(re.findall(r'--depth:(\d)">([\w ]+)<', table), [("0", "Agent"), ("1", "Side models"), ("0", "Judge")])
            del empty.latency                                                    # a control a judge scored: the roles alone
            self.assertIn('id="usage-roles"', panel(empty, None))

    def test_a_trial_held_to_a_network_tier_lists_what_its_proxies_let_through_and_refused(self):
        """Its Network panel: the tier, what it narrowed, a row a destination with those let through first, and a
        line when its logs hold more. The job page says the tier; a run with none has no panel."""
        from tests.test_parse import standard_job
        path = standard_job(self.tmp.name, "narrow", [1.0, 0.0], backend="container", network={"tier": "allowlist", "allow": ["registries"]},
                            narrowed={"tier": "allowlist", "narrowed": ["web"]})
        said = lambda event, host: json.dumps({"event": event, "host": host, "port": 443}) + "\n"
        os.makedirs(os.path.join(path, "t-0__u0000", ".work", "relay"))
        with open(os.path.join(path, "t-0__u0000", ".work", "relay", "egress.log"), "w") as f:
            f.write(said("refused", "example.com") * 2 + said("allowed", "pypi.org") + json.dumps({"event": "quiet", "refused": 2000}) + "\n")
        jobs = [parse.parse_job(path), write_job(self.tmp.name, "tb-plain", "my-agent", {"good": 1})]
        with patch.object(web.shared, "_jobs_for_request", return_value=jobs):
            pages = [self.client.get(url) for url in ("/trial/narrow/t-0__u0000", "/trial/narrow/t-1__u0001", "/job/narrow", "/trial/tb-plain/good__x")]
        for page in pages:
            self.addCleanup(page.close)
        self.assertEqual([page.status_code for page in pages], [200] * 4)
        logged, quiet, whole, plain = (page.get_data(as_text=True) for page in pages)
        panel = lambda html: html.partition('id="trial-network"')[2].partition('<div class="panel"')[0]
        rows = lambda html: [text_of(row) for row in re.findall(r"<tr[^>]*>(.*?)</tr>", html, re.S)]
        self.assertEqual(rows(panel(logged)), ["Tier Allowlist", "Narrowed Public web", "Phase Destination Allowed Refused",
                                               "Execution pypi.org:443 1 –", "Execution example.com:443 – 2"])
        self.assertIn("Later refusals were not recorded", panel(logged))
        self.assertEqual(rows(panel(quiet)), ["Tier Allowlist", "Narrowed Public web"])       # no proxy log: no table, no line
        self.assertNotIn("recorded", panel(quiet))
        # a record that lands after its job was read is shown, and a line with no row to stand under is still said
        os.makedirs(os.path.join(path, "t-1__u0001", "verifier"), exist_ok=True)
        with open(os.path.join(path, "t-1__u0001", "verifier", "egress.log"), "w") as f:
            f.write(said("allowed", "late.example"))
        with open(os.path.join(path, "t-0__u0000", ".work", "relay", "egress.log"), "w") as f:
            f.write(json.dumps({"event": "lost"}) + "\n")
        with patch.object(web.shared, "_jobs_for_request", return_value=jobs):
            later = [self.client.get(url) for url in ("/trial/narrow/t-1__u0001", "/trial/narrow/t-0__u0000")]
        for page in later:
            self.addCleanup(page.close)
        late, lost = (panel(page.get_data(as_text=True)) for page in later)
        self.assertEqual(rows(late)[2:], ["Phase Destination Allowed Refused", "Check late.example:443 1 –"])
        self.assertEqual((rows(lost), "Execution: the proxy&#39;s record was not kept" in lost), (["Tier Allowlist", "Narrowed Public web"], True))
        self.assertRegex(text_of(whole), r"Network Allowlist: Package registries Narrowed Public web")
        self.assertNotIn('id="trial-network"', plain)

    def test_a_value_the_trial_has_not_has_no_cell_and_no_dash(self):
        """No verifier record: no Reward. No trajectory: no Steps. No agent
        window: no Agent time. The outcome is its only cell."""
        job = write_job(self.tmp.name, "tb-none", "my-agent", {"lost": None})
        said, html = self.head(job, "lost__x")
        self.assertEqual(said, "Outcome Unknown")
        self.assertNotIn("–", said)

    def test_a_swe_bench_trial_shows_the_checks_it_ran_and_none_it_did_not(self):
        held, fix = ["tests/test_a.py::test_ok", "tests/test_b.py::test_ok"], "tests/test_fix.py::test_it"
        job = write_job(self.tmp.name, "swe-agent", "my-agent", {"fixed": swe_report(resolved=True, f2p=([fix], []), p2p=(held, [])),
                                                                 "bare": swe_report(),
                                                                 "mixed": swe_report(f2p=([fix] * 3, ["tests/test_no.py::test_it"]), p2p=(held, []))}, dataset="../datasets/swebench-verified")
        os.remove(os.path.join(self.tmp.name, "swe-agent", "bare__x", "verifier", "report.json"))     # a trial that ended before its report
        job = parse.parse_job(os.path.join(self.tmp.name, "swe-agent"))
        said, _ = self.head(job, "fixed__x")
        self.assertIn("Fail → Pass 1 of 1 Pass → Pass 2 of 2 Patch applied Yes Reward 1.0", said)
        # a count with a failed check is red, an all-passing one green, in the trial head and the job table
        _, ok_html = self.head(job, "fixed__x")
        said, bad_html = self.head(job, "mixed__x")
        self.assertIn("Fail → Pass 3 of 4 Pass → Pass 2 of 2", said)
        self.assertRegex(bad_html, r'<span class="bad">3</span><small> of 4')
        self.assertRegex(bad_html, r'<span class="ok">2</span><small> of 2')
        self.assertRegex(ok_html, r'<span class="ok">1</span><small> of 1')
        with patch.object(web.shared, "_jobs_for_request", return_value=[job]):
            page = self.client.get("/job/swe-agent")
        self.addCleanup(page.close)
        table = page.get_data(as_text=True)
        self.assertRegex(table, r'<span class="bad">3</span><span class="faint"> of 4')
        self.assertRegex(table, r'<span class="ok">1</span><span class="faint"> of 1')
        bare, _ = self.head(job, "bare__x")
        self.assertNotIn("Fail → Pass", bare); self.assertNotIn("Pass → Pass", bare); self.assertNotIn("Patch applied", bare)
        self.assertNotIn("–", bare)

    def test_a_scored_trial_shows_its_score_beside_no_reward(self):
        job = parse.parse_job(str(NATIVE / "parts-arm"))
        trial = next(t for t in job.trials if t.reward is None and t.score is not None)
        said, html = self.head(job, trial.trial_name)
        self.assertIn(f"Score {trial.score:.2f}", said)
        self.assertNotIn("Reward", said)
        self.assertIn(f"The mean score of its {trial.n_parts} parts", html)
        self.assertNotIn("Harbor", said)                             # a runner's job: its runner, in its own word
        self.assertNotIn("Runner", said)

    def test_steps_are_the_benchmarks_own_count_of_its_limit_where_the_score_gives_them(self):
        """The score's count of steps and its limit: Steps says them without a second session count. A trial whose score does not give both shows its trajectory's agent steps as Steps."""
        root = os.path.join(self.tmp.name, "parts-arm")
        shutil.copytree(NATIVE / "parts-arm", root)
        items = trajectory.load(os.path.join(root, "t1", "agent", "trajectory.json")).n_steps
        score = os.path.join(root, "t1", "verifier", "score.json")
        for detail, steps in (({"steps": 15, "steps_limit": 60, "ended": "done"}, "15 of 60"), ({"steps": 0, "steps_limit": 1}, "0 of 1"),
                              ({"steps": 15}, None), ({"steps": 15, "steps_limit": 0}, None), ({"steps": True, "steps_limit": 60}, None),
                              ({"steps": "15", "steps_limit": 60}, None), ({"steps": -1, "steps_limit": 60}, None), ([15, 60], None), (None, None)):
            with self.subTest(detail=detail):
                with open(score, "w") as f:
                    f.write(json.dumps({"reward": 1.0, "detail": detail}) if detail is not None else "not json")
                said, _ = self.head(parse.parse_job(root), "t1")
                if steps:
                    self.assertTrue(said.endswith(f"Steps {steps}"), said)
                else:
                    self.assertTrue(said.endswith(f"Steps {items}"), said)
                    self.assertNotIn("Session items", said)
        os.remove(score)
        said, _ = self.head(parse.parse_job(root), "t1")
        self.assertTrue(said.endswith(f"Steps {items}"), said)

    def test_stop_reasons_are_separate_from_outcomes_and_normal_completion_is_quiet(self):
        """Limits belong with metrics and under the outcome in the job's table; normal completion has no badge."""
        root = os.path.join(self.tmp.name, "parts-arm")
        shutil.copytree(NATIVE / "parts-arm", root)
        path = os.path.join(root, "t1", "result.json")
        score = os.path.join(root, "t1", "verifier", "score.json")
        badge = re.compile(r'<span class="[^"]*ended-by">([^<]*)</span>')
        long = 'launcher stopped after the window focus changed <"again">'
        with open(path) as f:
            res = json.load(f)
        for cut, ended, label in ((None, "steps", "Step limit"), ("time", "steps", "Time limit"), ("calls", "steps", "Call limit"),
                                  (None, "done", None), (None, "fail", None), (None, "turn", None),
                                  (None, "x" * parse.ENDED_CHARS, "x" * parse.ENDED_CHARS), (None, long, None)):
            with self.subTest(cut=cut, ended=ended):
                with open(score, "w") as f:
                    json.dump({"reward": 0.5, "detail": {"steps": 60, "steps_limit": 60, "ended": ended}}, f)
                with open(path, "w") as f:
                    json.dump(dict(res, standard=dict(res.get("standard") or {}, **({"cut": cut} if cut else {}))), f)
                job = parse.parse_job(root)
                with patch.object(web.shared, "_jobs_for_request", return_value=[job]):
                    trial = self.client.get(f"/trial/{job.job_id}/t1")
                    table = self.client.get(f"/job/{job.job_id}")
                self.addCleanup(trial.close)
                self.addCleanup(table.close)
                pages = trial.get_data(as_text=True), table.get_data(as_text=True)
                subtitle = pages[0].partition('<div class="page-head-sub">')[2].split("</div>", 1)[0]
                self.assertNotIn('ended-by', subtitle)
                head = pages[0].split('<nav class="trial-tabs"', 1)[0].partition('<div class="trial-head">')[2]
                row = pages[1].split('data-trial="t1"', 1)[1].split("</tr>", 1)[0]
                self.assertNotIn('<"again">', pages[0])
                stop = pages[0].partition('id="stop-reason"')[2].partition("</tr>")[0]
                self.assertEqual(long in unescape(stop), ended == long)
                if label:
                    self.assertIn('class="stop-reason"', row)
                for page, part in zip(pages, (head, row)):
                    said = badge.search(part)
                    if label is None:
                        self.assertIsNone(said)
                        continue
                    self.assertIsNotNone(said)
                    expected = label + " reached" if part == head and cut != "calls" and ended == "steps" else label
                    self.assertEqual(unescape(said[1]), expected)
        os.remove(score)
        with open(path, "w") as f:
            json.dump(dict(res, standard=dict(res.get("standard") or {})), f)
        job = parse.parse_job(root)
        with patch.object(web.shared, "_jobs_for_request", return_value=[job]):
            trial = self.client.get(f"/trial/{job.job_id}/t1")
        self.addCleanup(trial.close)
        self.assertNotIn("ended-by", trial.get_data(as_text=True))


class RecordDownload(unittest.TestCase):
    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.stack.enter_context(patch.dict(web.app.config, TESTING=True))
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.job = write_job(self.tmp.name, "tb-agent", "my-agent", {"good": 1})
        self.stack.enter_context(patch.object(web.shared, "_jobs_for_request", return_value=[self.job]))
        self.client = web.app.test_client()

    def get(self, path):
        response = self.client.get(path)
        self.addCleanup(response.close)
        return response

    def test_a_record_past_the_readers_limit_is_saved_under_a_name_that_says_it_is_cut(self):
        whole = self.get("/trial/tb-agent/good__x/artifact/result/download")
        self.assertEqual(whole.headers["Content-Disposition"], 'attachment; filename="result.json"')
        self.assertEqual(whole.headers["X-Content-Type-Options"], "nosniff")
        with patch.object(artifacts, "MAX_READ", 40):
            cut = self.get("/trial/tb-agent/good__x/artifact/result/download")
        self.assertEqual(cut.headers["Content-Disposition"], 'attachment; filename="result.partial.json"')
        self.assertEqual(len(cut.get_data(as_text=True)), 40)
        self.assertEqual(whole.get_data(as_text=True)[:40], cut.get_data(as_text=True))

    def test_computer_records_appear_on_the_trial_and_use_the_same_download_guard(self):
        from pathlib import Path
        trial = Path(self.job.trials[0].dir)
        path = trial / "verifier/computer-calls.jsonl"
        path.parent.mkdir(exist_ok=True)
        path.write_text('{"tool":"click","note":"sk-abcdefgh1234567890"}\n')
        for name in ("verifier/osworld/computer-calls.jsonl", ".work/osworld/computer-calls.jsonl"):
            calls = trial / name
            calls.parent.mkdir(parents=True, exist_ok=True)
            calls.write_text(path.read_text())
        page = self.get("/trial/tb-agent/good__x").get_data(as_text=True)
        self.assertIn("Computer tool calls", page)
        self.assertIn("OSWorld runner tool calls", page)
        self.assertNotIn("OSWorld computer tool calls", page)
        download = self.get("/trial/tb-agent/good__x/artifact/computer-calls/download")
        self.assertEqual(download.status_code, 200)
        self.assertIn("[REDACTED]", download.get_data(as_text=True))
        self.assertNotIn("abcdefgh", download.get_data(as_text=True))
        path.unlink()
        path.symlink_to(trial.parent / "outside.jsonl")
        self.assertEqual(self.get("/trial/tb-agent/good__x/artifact/computer-calls/download").status_code, 404)


class JudgeTabNotes(unittest.TestCase):
    """What changes how a judgement reads - questions the judge refused, a
    state it was cut for - is said on one line, each note apart from the next;
    a judgement with nothing of the kind has no such line."""

    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.stack.enter_context(patch.dict(web.app.config, TESTING=True))
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.stack.enter_context(patch.object(store, "home", return_value=self.tmp.name + "/data"))
        self.job = write_job(self.tmp.name, "r-agent", "my-agent", {"failed": 0, "plain": 0})
        self.stack.enter_context(patch.object(web.shared, "_jobs_for_request", return_value=[self.job]))
        self.ws = workspace.create(self.tmp.name + "/home", [self.tmp.name], label="notes")
        self.stack.enter_context(patch.dict(web.shared.STATE, {"workspace": self.ws}))
        self.client = web.app.test_client()

    def notes(self, trial):
        response = self.client.get(f"/trial/r-agent/{trial}")
        self.addCleanup(response.close)
        panel = response.get_data(as_text=True).split('id="judgement"', 1)[1].split('<div class="jcards">', 1)[0]
        found = re.search(r'<p class="small muted judgement-provenance">(.*?)</p>', panel, re.S)
        return text_of(found.group(1)) if found else None

    def test_a_refusal_and_a_truncated_state_are_two_notes_and_a_clean_judgement_has_none(self):
        store.save(self.ws.dir, "r-agent", "failed__x", dict(record("environment_error", 0.9), truncated=True,
                                                             refusals={"task_completion": "policy"}, states={"trial": {"truncated": True}}))
        store.save(self.ws.dir, "r-agent", "plain__x", record("environment_error", 0.9))
        self.assertEqual(self.notes("failed__x"), "1 refused · state truncated (trial)")
        self.assertIsNone(self.notes("plain__x"))

    def test_the_last_call_says_its_time_model_tokens_and_cost_beside_the_button(self):
        """After a judgement, beside the button: how long the calls took, the model, the tokens and
        the cost, each only when the record has it."""
        rec = record("environment_error", 0.9)
        store.save(self.ws.dir, "r-agent", "failed__x", dict(rec, usage={"input_tokens": 1200, "output_tokens": 34,
                                                                       "seconds": 12.4, "cost_usd": 0.0031}))
        store.save(self.ws.dir, "r-agent", "plain__x", rec)          # an older record: no time, no cost

        def said(trial):
            response = self.client.get(f"/trial/r-agent/{trial}")
            self.addCleanup(response.close)
            panel = response.get_data(as_text=True).split('id="judgement"', 1)[1]
            row = re.search(r'<div class="judge-actions">(.*?)</div>', panel, re.S).group(1)
            self.assertIn("Judge again</button>", row) if "<form" in row else None
            found = re.search(r'<span class="small muted judge-call">(.*?)</span>\s*$', row.strip(), re.S)
            return text_of(found.group(1)) if found else None
        self.assertEqual(said("failed__x"), "Judged in 12.40s · jev-latest · 1.2k tokens · $0.0031")
        self.assertEqual(said("plain__x"), "jev-latest · 2 tokens")


class DurationTwins(unittest.TestCase):
    """A duration reads the same wherever it is drawn: the ``secs`` filter, a
    span's ``nsdur`` once it reaches a minute, the run page's script, which
    redraws the stage times the template drew, and the Live board's and the
    Leaderboard's scripts (``parse.took``)."""
    VALUES = (0, 0.04, 0.05, 9.96, 41, 59.994, 59.996, 135, 754.3, 3599.4, 3599.5, 3629.5, 3630, 18840)

    def test_a_spans_minutes_read_as_a_phases_do(self):
        secs, nsdur = web.app.jinja_env.filters["secs"], web.app.jinja_env.filters["nsdur"]
        for v in (59.994, 59.996, 135, 754.3, 3630):
            self.assertEqual(nsdur(int(v * 10**9)), secs(v), v)
        self.assertEqual([secs(v) for v in (59.994, 59.996, 754.3, 3599.4, 3599.5, 3629.5, 18840)],
                         ["59.99s", "1m 00s", "12m 34s", "59m 59s", "1h 00m", "1h 01m", "5h 14m"])
        self.assertEqual(web.app.jinja_env.filters["runtime"](314), "5h 14m")          # a run's, from its minutes

    def test_the_live_board_and_the_leaderboard_draw_a_duration_as_the_pages_do(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("node is not installed")
        values = [0.4, 41, 59.5, 119.6, 311.08, 3599.5, 3629.5, 18840]
        board = (APP_DIR / "static" / "leaderboard" / "board.js").read_text(encoding="utf-8")
        live = (APP_DIR / "static" / "runs" / "live-board.js").read_text(encoding="utf-8")
        rules = [re.search(r"^\s*const minutes = .*;$", board, re.M), re.search(r"^  function clock\(sec\) \{.*?^  \}$", live, re.M | re.S)]
        for rule, name in zip(rules, ("minutes", "clock")):
            self.assertIsNotNone(rule, name)
            program = rule.group(0) + "process.stdout.write(JSON.stringify(" + json.dumps(values) + f".map({name})))"
            drawn = json.loads(subprocess.run([node, "-"], input=program, capture_output=True, text=True, check=True).stdout)
            self.assertEqual(drawn, [parse.took(v) for v in values], name)

    def test_a_span_changes_unit_where_its_figure_would_round_to_a_thousand(self):
        nsdur = web.app.jinja_env.filters["nsdur"]
        self.assertEqual([nsdur(v) for v in (999, 999_499, 999_500, 999_600, 999_994_999, 999_995_000, 999_999_600)],
                         ["999ns", "999µs", "1.00ms", "1.00ms", "999.99ms", "1.00s", "1.00s"])

    def test_the_run_pages_script_draws_a_stages_time_as_the_template_does(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("node is not installed")
        source = (APP_DIR / "templates" / "runs" / "_execution.html").read_text(encoding="utf-8")
        rule = re.search(r"^\s*const secs = .*;$", source, re.M)
        self.assertIsNotNone(rule, "the stages' script no longer has its own secs")
        program = rule.group(0) + "process.stdout.write(JSON.stringify(" + json.dumps(self.VALUES) + ".map(secs)))"
        drawn = json.loads(subprocess.run([node, "-"], input=program, capture_output=True, text=True, check=True).stdout)
        self.assertEqual(drawn, [web.app.jinja_env.filters["secs"](v) for v in self.VALUES])

    def test_a_calls_latency_reads_as_a_spans_duration_wherever_it_is_printed(self):
        nsdur = web.app.jinja_env.filters["nsdur"]
        values = (0.0000004, 0.0005, 0.0009996, 0.0012, 0.035064, 0.9999996, 1.2, 59.994, 59.996, 130)
        drawn = [parse.lasted(v) for v in values]                 # the tables', the commands' and the conversation's text
        self.assertEqual(drawn, [nsdur(round(v * 1e9)) for v in values])
        self.assertEqual(drawn, ["400ns", "500µs", "1.00ms", "1.20ms", "35.06ms", "1.00s", "1.20s", "59.99s", "1m 00s", "2m 10s"])


class DateTwins(unittest.TestCase):
    """A date reads the same wherever it is drawn: the ``dt`` filter on a datetime, ``when`` on a stamp, and the
    scripts' ``nulliusWhen`` (``parse.when``), in local time with its zone, named where both know its name; a stamp
    with no zone is UTC."""
    STAMPS = ("2026-11-26T13:23:54.500000+00:00", "2026-12-05T18:00:00Z", "2026-11-23T18:57:09", "2026-07-02 08:05:00+02:00",
              "2026-12-02", "")
    SHOWN = ["2026-11-26 14:23 CET", "2026-12-05 19:00 CET", "2026-11-23 19:57 CET", "2026-07-02 08:05 CEST", "2026-12-02", ""]

    def setUp(self):
        zone = patch.dict(os.environ, {"TZ": "Europe/Paris"})
        zone.start()
        self.addCleanup(time.tzset)
        self.addCleanup(zone.stop)
        time.tzset()

    def test_pages_commands_and_scripts_print_one_date_form(self):
        f = web.app.jinja_env.filters
        self.assertEqual([parse.when(s) for s in self.STAMPS], self.SHOWN)
        self.assertEqual([unescape(re.sub(r"<[^>]+>", "", f["when"](s))) for s in self.STAMPS], self.SHOWN)
        self.assertEqual(f["dt"](parse._iso(self.STAMPS[0])), '<time datetime="2026-11-26T13:23:54Z">2026-11-26 14:23 CET</time>')
        self.assertEqual((f["day"](self.STAMPS[1]), f["day"](self.STAMPS[3]), f["dt"](None)), ("2026-12-05", "2026-07-02", NO_VALUE))
        node = shutil.which("node")
        if not node:
            self.skipTest("node is not installed")
        zoned = ("2026-01-15T12:00:00Z", "2026-07-15T12:00:00Z")
        program = ("globalThis.window = globalThis; require(" + json.dumps(str(APP_DIR / "static" / "when.js")) + ");"
                   "process.stdout.write(JSON.stringify([" + json.dumps(self.STAMPS + zoned) + ".map(nulliusWhen), nulliusWhen.zones]))")
        for zone, shown in (("Europe/Paris", ["2026-01-15 13:00 CET", "2026-07-15 14:00 CEST"]),
                            ("Europe/Moscow", ["2026-01-15 15:00 +03", "2026-07-15 15:00 +03"]),    # MSK: not in Intl
                            ("Asia/Kolkata", ["2026-01-15 17:30 +05:30", "2026-07-15 17:30 +05:30"]),
                            ("America/Sao_Paulo", ["2026-01-15 09:00 -03", "2026-07-15 09:00 -03"]),
                            ("UTC", ["2026-01-15 12:00 UTC", "2026-07-15 12:00 UTC"])):
            with self.subTest(zone=zone), patch.dict(os.environ, {"TZ": zone}):
                time.tzset()
                self.assertEqual([parse.when(s) for s in zoned], shown)
                drawn, zones = json.loads(subprocess.run([node, "-"], input=program, capture_output=True, text=True, check=True).stdout)
                self.assertEqual(drawn, [parse.when(s) for s in self.STAMPS + zoned])
                self.assertEqual(zones, parse.ZONES)                                     # one list, in two languages

    def test_times_are_drawn_again_in_the_browser_s_zone_once_parsed_then_as_content_arrives(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("node is not installed")
        program = ("const el = (stamp, kids = []) => ({nodeType: 1, dateTime: stamp, textContent: 'server', kids,"
                   " matches: q => !!stamp && q.includes('time'), querySelectorAll: () => kids});"
                   "const first = el('2026-01-15T12:00:00Z'), late = el('2026-07-15T12:00:00Z'), panel = el('', [late]);"
                   "let ready, seen; globalThis.window = globalThis;"
                   "globalThis.document = {readyState: 'loading', body: {}, querySelectorAll: () => [first],"
                   " addEventListener: (type, f) => { ready = f; }};"
                   "globalThis.MutationObserver = class { constructor(f) { seen = f; } observe() {} };"
                   "require(" + json.dumps(str(APP_DIR / "static" / "when.js")) + ");"
                   "const parsing = [first.textContent, typeof seen]; ready();"                 # nothing watched while parsing
                   "seen([{target: {nodeType: 1, matches: () => false}, addedNodes: [panel]}]);"  # Settings' Info, after a test
                   "process.stdout.write(JSON.stringify([parsing, first.textContent, late.textContent]))")
        with patch.dict(os.environ, {"TZ": "Europe/Moscow"}):
            out = json.loads(subprocess.run([node, "-"], input=program, capture_output=True, text=True, check=True).stdout)
        self.assertEqual(out, [["server", "undefined"], "2026-01-15 15:00 +03", "2026-07-15 15:00 +03"])


class CountAndSizeTwins(unittest.TestCase):
    """A count and a size read the same wherever they are drawn: ``parse.count`` and ``parse.size``, the
    Leaderboard's ``count`` and the Conversation's ``size``."""

    def test_the_scripts_draw_a_count_and_a_size_as_the_pages_do(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("node is not installed")
        counts, sizes = [0, 999, 1000, 1366, 20132, 537625, 1234567], [0, 640, 999, 1000, 213400, 999949, 999950, 1300000, 6500000000]
        board = (APP_DIR / "static" / "leaderboard" / "board.js").read_text(encoding="utf-8")
        talk = (APP_DIR / "static" / "traces" / "conversation.js").read_text(encoding="utf-8")
        for source, rule, values, ours in ((board, r"^\s*const count = .*;$", counts, parse.count), (talk, r"^\s*const size = .*;$", sizes, parse.size)):
            found = re.search(rule, source, re.M)
            self.assertIsNotNone(found, rule)
            name = "count" if ours is parse.count else "size"
            program = found.group(0) + "process.stdout.write(JSON.stringify(" + json.dumps(values) + f".map(v => {name}(v))))"
            drawn = json.loads(subprocess.run([node, "-"], input=program, capture_output=True, text=True, check=True).stdout)
            self.assertEqual(drawn, [ours(v) for v in values], name)
        self.assertEqual([parse.size(v) for v in (640, 999949, 999950)], ["640 B", "999.9 kB", "1.0 MB"])
        self.assertEqual(web.app.jinja_env.filters["count"](20132), "20\u202f132")


if __name__ == "__main__":
    unittest.main()
