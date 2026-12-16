"""A Harbor job of two agents, opened by its folder name."""
from __future__ import annotations

import json
import re
import shutil
import tempfile
import unittest
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch

from nullius import workspace

from .test_routes import web

FOLDER = "pair"
AGENTS = [("claude-code", "anthropic/claude-sonnet-4-5"), ("codex", "openai/gpt-5")]


def _write(path: Path, value) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value), encoding="utf-8")


def _job(job: Path, agents, trials, started="2026-01-01T00:00:00+00:00") -> None:
    """A Harbor job folder: ``agents`` (name, model) in its config, ``trials`` (trial name, agent, model)."""
    _write(job / "config.json", {"job_name": job.name, "agents": [{"name": a, "model_name": m} for a, m in agents],
                                 "datasets": [{"name": "terminal-bench", "version": "2.0"}]})
    _write(job / "result.json", {"started_at": started, "stats": {"n_completed_trials": len(trials)}})
    for t, agent, model in trials:
        _write(job / t / "result.json", {"task_name": "hello", "trial_name": t, "source": "terminal-bench",
                                         "agent_info": {"name": agent, "model_info": {"name": model}},
                                         "verifier_result": {"rewards": {"reward": 1.0}}})


class Folders(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="nullius-pair-"))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)

    def open(self, roots):
        stack = ExitStack()
        self.addCleanup(stack.close)
        stack.enter_context(patch.object(web.shared, "WS_HOME", str(self.tmp / "workspaces")))
        stack.enter_context(patch.dict(web.shared.STATE, {"workspace": None, "roots": [], "label": "", "job_roots": []}, clear=True))
        web.shared.open_workspace(workspace.create(web.shared.WS_HOME, [str(r) for r in roots], "W"))
        self.client = web.app.test_client()

    def links(self, url):
        return re.findall(r'href="/job/([^"/?#]+)"', self.client.get(url).get_data(as_text=True))


class TwoAgentJobFolder(Folders):
    def setUp(self):
        super().setUp()
        _job(self.tmp / "jobs" / FOLDER, AGENTS, [(f"hello__{a}", a, m) for a, m in AGENTS])
        _job(self.tmp / "jobs" / "solo", AGENTS[1:], [("hello__solo", *AGENTS[1])])
        self.open([self.tmp / "jobs"])
        self.views = sorted(set(re.findall(r'href="/job/(pair~[^"/?#]+)[?"]', self.client.get("/runs").get_data(as_text=True))))

    def test_the_views_open(self):
        self.assertEqual(self.views, ["pair~claude-code-anthropic-claude-sonnet-4-5", "pair~codex-openai-gpt-5"])
        for v in self.views:
            self.assertEqual(self.client.get(f"/job/{v}").status_code, 200, v)

    def test_the_folder_crumb_starts_with_a_link_to_runs(self):
        html = self.client.get(f"/job/{FOLDER}").get_data(as_text=True)
        crumb = re.search(r'<span class="crumb">(.*?)</span>', html, re.S).group(1)
        self.assertTrue(crumb.lstrip(" /").startswith('<a href="/runs">Runs</a>'), crumb)

    def test_the_folder_name_lists_its_views(self):
        self.assertEqual(self.client.get(f"/job/{FOLDER}").status_code, 200)
        self.assertEqual(self.links(f"/job/{FOLDER}"), self.views)   # config order

    def test_a_trial_under_the_folder_name_redirects_to_its_view(self):
        got = self.client.get(f"/trial/{FOLDER}/hello__codex?hide=x")
        self.assertEqual(got.status_code, 302)
        self.assertEqual(got.headers["Location"], "/trial/pair~codex-openai-gpt-5/hello__codex?hide=x")
        self.assertEqual(self.client.get(f"/trial/{FOLDER}/nope").status_code, 404)

    def test_the_redirect_keeps_the_query_as_it_was(self):
        query = f"workspace={web.shared.STATE['workspace'].name}&hide=a&hide=b+c&hide_span=&job_id=x&trial_name=y&_external=1"
        got = self.client.get(f"/trial/{FOLDER}/hello__codex?{query}")
        self.assertEqual(got.headers["Location"], f"/trial/pair~codex-openai-gpt-5/hello__codex?{query}")

    def test_an_unknown_folder_is_not_found(self):
        self.assertEqual(self.client.get("/job/nope").status_code, 404)
        self.assertEqual(self.client.get("/trial/nope/hello__codex").status_code, 404)

    def test_a_job_of_one_agent_opens_as_before(self):
        got = self.client.get("/job/solo")
        self.assertEqual(got.status_code, 200)
        self.assertNotIn('id="views"', got.get_data(as_text=True))
        self.assertEqual(self.client.get("/trial/solo/hello__solo").status_code, 200)

    def test_a_trial_missing_from_a_job_of_one_folder_reads_that_folder_alone(self):
        with patch.object(web.shared.workspace, "load_jobs", side_effect=AssertionError("the whole workspace read")):
            self.assertEqual(self.client.get("/trial/solo/missing").status_code, 404)
            self.assertEqual(self.client.get(f"/trial/{FOLDER}/missing").status_code, 404)

    def test_a_launch_planning_the_same_name_does_not_hide_the_folder(self):
        with patch.object(web.shared, "run_on_page", return_value=object()):
            self.assertEqual(self.links(f"/job/{FOLDER}"), self.views)


class Collisions(Folders):
    def test_a_view_whose_id_another_job_holds_is_listed_without_a_link(self):
        # a one-agent folder named like a view of "duo", in a root read first
        _job(self.tmp / "r1" / "duo~alpha-m-1", [("other", "m/9")], [("x__o", "other", "m/9")])
        _job(self.tmp / "r2" / "duo", [("alpha", "m/1"), ("beta", "m/2")], [("a__t", "alpha", "m/1"), ("b__t", "beta", "m/2")])
        self.open([self.tmp / "r1", self.tmp / "r2"])
        self.assertIn("x__o", self.client.get("/job/duo~alpha-m-1").get_data(as_text=True))
        self.assertEqual(self.links("/job/duo"), ["duo~beta-m-2"])
        self.assertIn("duo~alpha-m-1", self.client.get("/job/duo").get_data(as_text=True))
        self.assertEqual(self.client.get("/trial/duo/a__t").status_code, 404)
        self.assertEqual(self.client.get("/trial/duo/b__t").headers["Location"], "/trial/duo~beta-m-2/b__t")

    def test_the_same_folder_in_two_roots_links_only_the_first(self):
        for root, started in (("r1", "2026-02-01T00:00:00+00:00"), ("r2", "2026-01-01T00:00:00+00:00")):
            _job(self.tmp / root / "twin", [("alpha", "m/1"), ("beta", "m/2")],
                 [(f"{root}__a", "alpha", "m/1"), (f"{root}__b", "beta", "m/2")], started=started)
        self.open([self.tmp / "r1", self.tmp / "r2"])
        self.assertEqual(self.links("/job/twin"), ["twin~alpha-m-1", "twin~beta-m-2"])
        self.assertEqual(self.client.get("/trial/twin/r1__a").status_code, 302)
        self.assertEqual(self.client.get("/trial/twin/r2__a").status_code, 404)    # its view's id opens r1's

    def test_a_newer_folder_holding_a_view_id_does_not_take_it_from_the_view(self):
        # found after the view's folder, as the CLI finds it (test_cli: ..._opens_what_the_page_opens)
        _job(self.tmp / "jobs" / "duo", [("alpha", "m/1"), ("beta", "m/2")], [("a__t", "alpha", "m/1"), ("b__t", "beta", "m/2")])
        _job(self.tmp / "jobs" / "duo~alpha-m-1", [("other", "m/9")], [("x__o", "other", "m/9")], started="2026-02-01T00:00:00+00:00")
        self.open([self.tmp / "jobs"])
        self.assertEqual(self.links("/job/duo"), ["duo~alpha-m-1", "duo~beta-m-2"])
        self.assertEqual(self.client.get("/trial/duo/a__t").headers["Location"], "/trial/duo~alpha-m-1/a__t")

    def test_unassigned_trials_link_only_the_runs_of_their_own_folder(self):
        for root in ("r1", "r2"):
            _job(self.tmp / root / "twins", [("alpha", "m/1"), ("beta", "m/2")],
                 [(f"{root}__a", "alpha", "m/1"), (f"{root}__b", "beta", "m/2")] + ([("z__t", "zeta", "m/3")] if root == "r2" else []))
        self.open([self.tmp / "r1", self.tmp / "r2"])
        self.assertIn("z__t", self.client.get("/job/twins").get_data(as_text=True))
        self.assertEqual([x for x in self.links("/job/twins") if x.startswith("twins~")], [])   # their ids open r1's

    def test_unassigned_trials_stay_reachable_beside_the_views(self):
        _job(self.tmp / "jobs" / "duo", [("alpha", "m/1"), ("beta", "m/2")],
             [("a__t", "alpha", "m/1"), ("b__t", "beta", "m/2"), ("z__t", "zeta", "m/3")])
        self.open([self.tmp / "jobs"])
        self.assertIn("z__t", self.client.get("/job/duo").get_data(as_text=True))    # the job of the unassigned trial
        self.assertEqual([x for x in self.links("/job/duo") if x.startswith("duo~")], ["duo~alpha-m-1", "duo~beta-m-2"])
        self.assertEqual(self.client.get("/trial/duo/z__t").status_code, 200)
        self.assertEqual(self.client.get("/trial/duo/a__t").headers["Location"], "/trial/duo~alpha-m-1/a__t")


if __name__ == "__main__":
    unittest.main()
