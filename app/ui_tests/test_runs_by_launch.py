"""The Runs page's first view: runs grouped by the launch that made them.

A launch is one block: its task checks (the nop and oracle that ran with it),
then its agents on one scale, best adjusted rate first, then the runs its record
named that Harbor has not written yet. The flat table is the second view,
`?view=all`. Jobs are Harbor-shaped, written by `tests.test_feasibility.write_job`
and given start times here; nothing is run.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import tempfile
import unittest
from contextlib import ExitStack
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from nullius import execution, workspace
from nullius.runs import parse
from tests.test_feasibility import write_job
from .test_controls_apart import text_of
from .test_routes import web

T0 = datetime(2026, 9, 19, 11, 29, tzinfo=timezone.utc)


def blocks(html):
    return re.findall(r'<section class="launch".*?</section>', html, re.S)


class RunsByLaunch(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory(prefix="nullius-ui-launch-")
        root = cls.temp.name
        cls.nop = write_job(root, "sweep-0919-nop", "nop", {t: 0 for t in "abcd"}, n_tasks=4)
        cls.oracle = write_job(root, "sweep-0919-oracle", "oracle", {t: 1 for t in "abcd"}, n_tasks=4)
        cls.strong = write_job(root, "sweep-0919-strong", "my-agent", {"a": 1, "b": 1, "c": 1, "d": 0}, n_tasks=4)
        cls.weak = write_job(root, "sweep-0919-weak", "opencode", {"a": 1, "b": 0, "c": 0, "d": "ApiRateLimitError"}, n_tasks=4)
        cls.later = write_job(root, "later-run", "my-agent", {"a": 1}, n_tasks=1)
        for job, minutes in ((cls.nop, 0), (cls.oracle, 11), (cls.weak, 20), (cls.strong, 24), (cls.later, 60 * 24)):
            job.started_at = T0 + timedelta(minutes=minutes)
        cls.ws = workspace.Workspace("active", "Active", [root], "2026-01-01", "2026-01-01", str(Path(root) / "ws"), [root])

    @classmethod
    def tearDownClass(cls):
        cls.temp.cleanup()

    def setUp(self):
        self.stack = ExitStack(); self.addCleanup(self.stack.close)
        self.stack.enter_context(patch.dict(web.shared.STATE, {"workspace": self.ws, "roots": list(self.ws.roots),
                                                              "job_roots": list(self.ws.job_roots), "label": self.ws.label}, clear=True))
        self.stack.enter_context(patch.dict(web.app.config, TESTING=True))
        self.stack.enter_context(patch.object(workspace, "list_all", return_value=[self.ws]))
        self.stack.enter_context(patch.object(workspace, "job_index", return_value={}))
        self.stack.enter_context(patch.object(workspace, "load", side_effect=lambda home, name: self.ws))
        self.jobs = [self.later, self.strong, self.nop, self.weak, self.oracle]
        self.stack.enter_context(patch.object(workspace, "load_jobs", side_effect=lambda ws, roots, runs=None: self.jobs))
        self.stack.enter_context(patch.object(web.shared, "_jobs_for_request", side_effect=lambda: self.jobs))
        self.stack.enter_context(patch.dict(execution.EXECUTIONS, {}, clear=True))
        self.client = web.app.test_client()

    def get(self, path):
        response = self.client.get(path)
        self.addCleanup(response.close)
        self.assertEqual(response.status_code, 200, path)
        return response.get_data(as_text=True)

    def test_a_merge_replaces_only_its_sources_in_counts_and_launches(self):
        with tempfile.TemporaryDirectory() as root:
            jobs = []
            for name, trials in (("shard-a", {"a": 1}), ("shard-b", {"b": 0}),
                                 ("merged", {"a": 1, "b": 0}), ("unmerged", {"c": 1})):
                j = write_job(root, name, "my-agent", trials, n_tasks=len(trials))
                path = Path(j.dir) / "config.json"
                cfg = json.loads(path.read_text())
                cfg["standard"] = {"launch": "one-launch"}
                if name == "merged":
                    cfg["standard"]["merged_from"] = [{"job": "shard-a"}, {"job": "shard-b"}]
                path.write_text(json.dumps(cfg))
                jobs.append(parse.parse_job(j.dir))
            self.jobs = jobs
            self.assertEqual(jobs[2].merged_from, ["shard-a", "shard-b"])
            # A builder record must not resurrect replaced shards as pending rows.
            plan = execution.Plan(name="source-run", script="", jobs=[{"name": "shard-a"}, {"name": "shard-b"}])
            ex = execution.Execution(plan, root=root)
            execution.EXECUTIONS[ex.id] = ex
            for view in ("launch", "all"):
                html = self.get("/runs?view=" + view)
                self.assertIn('data-runs="2" data-trials="3"', html)
                self.assertNotIn("shard-a", html)
                self.assertNotIn("shard-b", html)
                self.assertIn("merged", html)
                self.assertIn("unmerged", html)
                self.assertEqual(len(blocks(html)), 1)
                self.assertIn("Compare 2", html)
            # Removing the merge makes both source jobs count again.
            self.jobs = [j for j in jobs if j.job_id != "merged"]
            self.assertIn('data-runs="3" data-trials="3"', self.get("/runs"))

    def test_a_launch_is_one_block_checks_first_then_its_agents_best_first(self):
        html = self.get("/runs")
        self.assertIn('id="view-launch" class="launches">', html)                 # the first view, open
        self.assertIn('id="view-all" hidden', html)
        sweep, later = None, None
        for b in blocks(html):
            if "sweep-0919-*" in b: sweep = b
            if "later-run" in b: later = b
        self.assertIsNotNone(sweep); self.assertIsNotNone(later)
        self.assertLess(html.index("later-run</span>"), html.index("sweep-0919-*"))     # newest launch first
        text = text_of(sweep)
        self.assertIn("nop task check sweep-0919-nop finished 4/4 rejected", text); self.assertIn("oracle task check sweep-0919-oracle finished 4/4 passed", text)
        self.assertIn("Every task is feasible", text)
        self.assertLess(sweep.index("sweep-0919-strong"), sweep.index("sweep-0919-weak"))  # 75% above 33%
        self.assertLess(sweep.index("sweep-0919-oracle</small>"), sweep.index("sweep-0919-strong</small>"))   # the checks' rows first, apart
        self.assertEqual(sweep.count('<tr class="la-control'), 2)
        self.assertIn("75%", text); self.assertIn("33%", text)                         # weak: 1 of the 3 that ran; the rate limit is infra
        self.assertIn("OpenCode", text); self.assertNotIn("opencode", text)          # the catalogue's name; a key it lacks is kept
        self.assertIn("my-agent", text)
        self.assertIn("?job=sweep-0919-strong&amp;job=sweep-0919-weak", sweep)      # compare the two finished agents
        self.assertIn("Compare 2", text)
        self.assertIn("No nop or oracle ran with this launch", text_of(later))
        self.assertIn("Compare needs two finished agents", text_of(later))

    def test_a_part_held_back_by_a_pause_or_an_ended_run_reads_not_run(self):
        plan = execution.Plan(name="x", script="", runner="standard", jobs=[{"name": "x-a"}, {"name": "x-b"}],
                              parts=[{"id": "a", "label": "A", "script": "true"}, {"id": "b", "label": "B", "script": "true"}])
        for state, says in (("paused", "continue or stop"), ("stopped", None)):
            with self.subTest(state), tempfile.TemporaryDirectory() as root:
                ex = execution.Execution(plan, root=root, record={"id": "r9", "state": state, "launched": "a", "part": 1, "started": 1.0, "finished": 2.0,
                                                                   "ends": {"a": {"rc": 3, "at": 2.0, "label": "A"}}})
                ex.jobs = self.ws.roots[0]
                with patch.dict(execution.EXECUTIONS, {"r9": ex}, clear=True):
                    html = self.get("/runs")
                block = next(b for b in blocks(html) if 'data-launch="run:r9"' in b)
                self.assertIn('<span class="la-state not-run">', block)
                self.assertNotIn(">queued<", block.replace("</i>", ">"))
                if says:
                    self.assertIn(says, block)

    def test_finished_kits_do_not_inherit_the_shared_process_state(self):
        from nullius.standard.runner import job
        with tempfile.TemporaryDirectory() as root:
            plan = execution.Plan(name="kits", script="conform", runner="standard",
                                  jobs=[{"name": "kit-conversation"}, {"name": "kit-tools"}, {"name": "kit-computer"}])
            ex = execution.Execution(plan, root=root)
            ex.launched = "run"
            self.jobs = []
            for name in ("kit-conversation", "kit-tools", "kit-computer"):
                ok = name != "kit-computer"
                j = write_job(ex.jobs, name, "my-agent", {"a": 1 if ok else "RuntimeError"}, n_tasks=1)
                job.write_result(j.dir, name, 1, 2, [{}] if ok else [{"exception_info": {"exception_type": "RuntimeError"}}], 1)
                self.jobs.append(parse.parse_job(j.dir))
            execution.EXECUTIONS[ex.id] = ex
            for state in ("running", "failed"):
                with self.subTest(state=state):
                    ex.state = state
                    ex.finished = 3 if state == "failed" else None
                    ex.ends = {"run": {"rc": 1, "at": 3}} if state == "failed" else {}
                    html = self.get("/runs")
                    for name in ("kit-conversation", "kit-tools", "kit-computer"):
                        row = next(row for row in re.findall(r"<tr\b.*?</tr>", html, re.S)
                                   if f"{name}</small>" in row)
                        # an errored kit has ended while the next runs; once the process ends, its exit says how
                        expected = state if name == "kit-computer" and state != "running" else "finished"
                        self.assertIn(f'class="la-state {expected}"', row)
                    self.assertEqual(ex.state, state)

    def test_a_later_paused_shard_has_a_resume_link(self):
        from web.runs import _launch_view
        group = SimpleNamespace(job_ids=[], pending=["first", "second"], source="record", dataset="")
        first = SimpleNamespace(state="done", copying=False, deleted=False, rest=lambda _: None, plan=SimpleNamespace(recipe={}, jobs=[]), refused=lambda _: None, never_ran=lambda _: False,
                                job_state=lambda _: ("done", None), jobs=self.temp.name)
        second = SimpleNamespace(state="paused", unanswered=False, copying=False, deleted=False, plan=SimpleNamespace(recipe={}, jobs=[]), live_state=lambda _: "paused")
        with patch("nullius.workspace_runs.control_planned", return_value=""):
            self.assertEqual(_launch_view(group, {}, {}, {}, {"first": first, "second": second}.get)["paused"], "second")

    def test_a_run_record_groups_its_jobs_and_names_the_ones_not_written_yet(self):
        plan = SimpleNamespace(name="sweep-0919", recipe={"agents": ["my-agent", "opencode", "claude-code"]}, runner="harbor",
                               jobs=[{"name": "sweep-0919-strong"}, {"name": "sweep-0919-weak"}, {"name": "sweep-0919-claude-code"}])
        ex = SimpleNamespace(id="r1", plan=plan, state="paused", unanswered=False, started=1.0, finished=None, job_state=lambda job_id: None, live_state=lambda job_id: "paused",
                             jobs=self.temp.name, summary=lambda: {"job_ids": [j["name"] for j in plan.jobs], "state": "paused"})
        with patch.dict(execution.EXECUTIONS, {"r1": ex}, clear=True):
            html = self.get("/runs")
        rec = next(b for b in blocks(html) if 'data-launch="run:r1"' in b)
        self.assertIn("sweep-0919-claude-code", rec)                                   # named by the record, not written yet
        self.assertIn('<span class="la-state paused">', rec); self.assertIn("Open to resume", rec)
        self.assertIn(">claude-code</a>", rec)                                          # its name after the launch's prefix
        solved = {re.findall(r'<small class="mono">([^<]*)</small>', row)[-1]: re.search(r'<td class="num lh-solved">(.*?)</td>', row, re.S).group(1)
                  for row in re.findall(r"<tr .*?</tr>", rec, re.S)}
        self.assertEqual(solved["sweep-0919-claude-code"], '<span class="faint">–</span>')   # no job: nothing to count, not 0 of 4
        self.assertEqual(solved["sweep-0919-strong"], '3<span class="faint">/4</span>')
        self.assertIn("Recipe", rec)
        inferred = next(b for b in blocks(html) if "sweep-0919-nop" in b)
        self.assertNotIn("sweep-0919-strong", inferred)                                 # the record's jobs are not also inferred

    def test_a_run_refused_before_it_started_reads_refused_with_why(self):
        """Not "not in this workspace": its job was never written anywhere."""
        from nullius import progress
        plan = execution.Plan(name="std-0919", script="", runner="standard", jobs=[{"name": "std-0919"}],
                              parts=[{"id": "goose", "label": "Goose", "script": "true"}])
        with tempfile.TemporaryDirectory() as root:
            ex = execution.Execution(plan, root=root, record={"id": "r3", "state": "failed", "launched": "goose", "error": "Goose exited 2",
                                                               "ends": {"goose": {"rc": 2, "at": 1.0, "label": "Goose"}}})
            ex.jobs = self.ws.roots[0]                                          # its job root is the workspace's: a launch here
            progress.Reporter(f"{ex.jobs}/std-0919").emit("refused", detail="could not install what the run needs: npm is not on this machine")
            self.addCleanup(shutil.rmtree, f"{ex.jobs}/std-0919", True)
            with patch.dict(execution.EXECUTIONS, {"r3": ex}, clear=True):
                html, page = self.get("/runs"), self.get("/job/std-0919")
        block = next(b for b in blocks(html) if 'data-launch="run:r3"' in b)
        self.assertIn('<span class="la-state refused" title="Refused before it started: could not install what the run needs: npm is not on this machine">', block)
        self.assertIn('id="execution-state">refused</span>', page)                      # its page's chip, as Runs
        self.assertNotIn("not in this workspace", block)

    def test_a_run_ended_before_its_job_was_written_reads_its_own_state(self):
        """Stopped while its base image was made, or its part died there and the run was stopped at its question:
        the job's folder holds no job. Stopped before it made one: no folder, and no look read its feed. "not in this
        workspace" stays for a job written, its folder elsewhere, or one holding a job."""
        from nullius import progress
        plan = execution.Plan(name="nop-0919", script="", runner="standard", jobs=[{"name": f"nop-0919-{c}", "agent": c} for c in ("nop", "oracle")],
                              parts=[{"id": c, "label": c, "script": "true"} for c in ("nop", "oracle")])
        died = {"part": 1, "ends": {"nop": {"rc": 137, "at": 2.0, "label": "nop"}}}
        fed = {"feeds": {"nop-0919-nop": 812}}
        for record, folder, says in (({}, "progress", "stopped"), (died, "progress", "failed"), ({}, None, "stopped"),
                                     (fed, None, "not in this workspace"), ({}, "job", "not in this workspace")):
            with self.subTest(says, folder=folder), tempfile.TemporaryDirectory() as root:
                ex = execution.Execution(plan, root=root, record={"id": "r4", "state": "stopped", "launched": "nop", "started": 1.0,
                                                                   "finished": 2.0, **record})
                ex.jobs = self.ws.roots[0]                                      # a launch here; the workspace holds self.jobs alone
                try:
                    if folder == "job":
                        write_job(ex.jobs, "nop-0919-nop", "nop", {"a": 0}, n_tasks=1)
                    elif folder:
                        progress.Reporter(f"{ex.jobs}/nop-0919-nop").emit("image", "start")
                    with patch.dict(execution.EXECUTIONS, {"r4": ex}, clear=True):
                        html, page = self.get("/runs"), self.get("/job/nop-0919-nop?workspace=active")
                finally:
                    shutil.rmtree(f"{ex.jobs}/nop-0919-nop", True)
                block = next(b for b in blocks(html) if 'data-launch="run:r4"' in b)
                self.assertIn(f'<span class="la-state {says.replace(" ", "-")}">', block)
                self.assertIn(f"Task checks incomplete: nop {says}, oracle not run.", text_of(block))
                if says == "not in this workspace":
                    self.assertNotIn('<a href="/job/nop-0919-nop?workspace=active">Open', block)
                else:
                    self.assertIn('<a href="/job/nop-0919-nop?workspace=active">Open', block)
                    self.assertIn(f'id="execution-state">{says}</span>', page)

    def test_a_job_outside_the_workspace_links_nowhere(self):
        """Neither its name nor Open links: the page they would open is its run's, not its job's."""
        parts = ("nop", "oracle", "my-agent")
        plan = execution.Plan(name="elsw-0919", script="", runner="standard", jobs=[{"name": f"elsw-0919-{p}", "agent": p} for p in parts],
                              parts=[{"id": p, "label": p, "script": "true"} for p in parts])
        with tempfile.TemporaryDirectory() as root:
            ex = execution.Execution(plan, root=root, record={"id": "r6", "state": "done", "launched": "my-agent", "part": 2, "started": 1.0, "finished": 3.0,
                                                               "ends": {p: {"rc": 0, "at": 2.0, "label": p} for p in parts}})
            for p in parts:
                write_job(ex.jobs, f"elsw-0919-{p}", p, {"a": 0 if p == "nop" else 1}, n_tasks=1)
            self.jobs = [parse.parse_job(os.path.join(ex.jobs, "elsw-0919-nop"))]     # the workspace holds the nop's folder alone
            with patch.dict(execution.EXECUTIONS, {"r6": ex}, clear=True):
                html = self.get("/runs")
        block = next(b for b in blocks(html) if 'data-launch="run:r6"' in b)
        row = {i: next(r for r in re.findall(r"<tr\b.*?</tr>", block, re.S) if f"elsw-0919-{i}</small>" in r) for i in parts}
        self.assertIn('<a href="/job/elsw-0919-nop?workspace=active">nop</a>', row["nop"])
        for i in ("oracle", "my-agent"):
            self.assertIn(">not in this workspace</span>", row[i])
            self.assertNotIn("<a ", row[i])

    def test_a_run_of_several_is_running_one_part_and_the_rest_are_queued(self):
        # The parts run one after another: only the one launched is running. A
        # control the record names is a task check still to come, not an agent.
        agents = ("nop", "oracle", "codex", "copilot-cli")
        plan = execution.Plan(name="exp-1008", script="", jobs=[{"name": f"exp-1008-{a}", "agent": a} for a in agents],
                              parts=[{"id": a, "label": f"{a} run", "script": "true"} for a in agents])
        with tempfile.TemporaryDirectory() as root:
            ex = execution.Execution(plan, root=root, record={"id": "r2", "state": "running", "launched": "nop", "started": 1.0})
            ex.jobs = self.ws.roots[0]
            with patch.dict(execution.EXECUTIONS, {"r2": ex}, clear=True):
                html = self.get("/runs")
        block = next(b for b in blocks(html) if 'data-launch="run:r2"' in b)
        text = text_of(block)
        self.assertIn('data-control="nop" data-state="pending"', block)                  # a task check's row, not an agent's
        self.assertIn("nop task check exp-1008-nop running", text); self.assertIn("oracle task check exp-1008-oracle queued", text)
        self.assertIn("Not checked yet: a control has not finished.", text)
        self.assertNotIn("No nop or oracle ran", text)
        self.assertIn('<span class="la-state queued">', block)                           # codex and copilot-cli wait their turn
        self.assertEqual(block.count('<span class="la-state running">'), 1)                # the nop alone
        self.assertIn("1 running · 3 queued", text)
        with patch.dict(execution.EXECUTIONS, {"r2": ex}, clear=True):
            page = self.get("/job/exp-1008-codex")                                     # its own page, before Harbor writes it
        self.assertIn('id="execution-state">queued</span>', page)
        self.assertIn("· the launch: running", page)
        # it fails in codex's part, before either job is written: the run's error once, by the chip or the launch's line
        ex.state, ex.launched, ex.part, ex.finished, ex.error = "failed", "codex", 3, 2.0, "codex run exited 1"
        ex.ends = {a: {"rc": int(a == "codex"), "at": 2.0, "label": f"{a} run"} for a in agents[:3]}
        with patch.dict(execution.EXECUTIONS, {"r2": ex}, clear=True):
            failed, later = self.get("/job/exp-1008-codex"), self.get("/job/exp-1008-copilot-cli")
        self.assertIn('id="execution-state">failed</span>', failed)
        self.assertIn('id="execution-error">codex run exited 1</span>', failed); self.assertIn('id="execution-run" hidden>', failed)
        self.assertIn('id="execution-state">not run</span>', later)
        self.assertNotIn('id="execution-error"', later); self.assertIn("· the launch: failed · codex run exited 1", later)

    def test_a_page_opened_at_a_pause_ends_as_a_reload_draws_it(self):
        """Its part died and the run asks whether to go on. The page opened then, its own script answered the end,
        after Continue or after its own Stop, draws what the page served after the end draws: no Stop, the run's
        error once, the job's own state in its chip. Its Delete comes with a reload alone."""
        node = shutil.which("node")
        if not node:
            self.skipTest("Node runs the page's script")
        plan = execution.Plan(name="nop-0919", script="", runner="standard", jobs=[{"name": f"nop-0919-{c}", "agent": c} for c in ("nop", "oracle")],
                              parts=[{"id": c, "label": c, "script": "true"} for c in ("nop", "oracle")])

        def line(html):      # the run's line: each part by its id, else its class, whether it is hidden, and its text
            row = re.search(r'<div class="execution-line">(.*?)</div>', html, re.S).group(1)
            return [[(re.search(r'\bid="([^"]*)"', a) or re.search(r'\bclass="([^"]*)"', a))[1], bool(re.search(r"\shidden\b", a)), text_of(inner)]
                    for _, a, inner in re.findall(r"<(span|button|a)\b([^>]*)>(.*?)</\1>", row, re.S)]
        program = r"""
const vm = require('vm');
const [source, data, line, answer, stop] = JSON.parse(process.argv[1]), kids = [], others = {};
const node = (id, className, hidden, textContent = '') => ({id, className, hidden, textContent, dataset: {}, children: [], on: {},
  remove() { const i = kids.indexOf(this); if (i >= 0) kids.splice(i, 1); },
  after(e) { kids.splice(kids.indexOf(this) + 1, 0, e); }, before(e) { kids.splice(kids.indexOf(this), 0, e); },
  addEventListener(k, f) { this.on[k] = f; }, querySelector() { return this; }, replaceChildren() {}});
for (const [key, hidden, text] of line) kids.push(key.startsWith('execution-') ? node(key, '', hidden, text) : node('', key, hidden, text));
const box = Object.assign(node('execution', '', false), {dataset: data}), button = kids.find(k => k.id === 'execution-stop');
const document = {createElement: () => node('', '', false),
  getElementById: id => id === 'execution' ? box : kids.find(k => k.id === id) || (others[id] ||= node(id, '', false))};
vm.runInNewContext(source, {document, setTimeout() {}, nulliusFetch: async (url, o) => ({ok: true, json: async () => o.method ? {state: 'stopping'} : answer})});
if (stop) button.on.click({target: button});
setImmediate(() => console.log(JSON.stringify(kids.map(k => [k.id || k.className, !!k.hidden, k.textContent.trim().split(/\s+/).join(' ')]))));
"""
        for stop in (False, True):
            with self.subTest(stop=stop), tempfile.TemporaryDirectory() as root:
                ex = execution.Execution(plan, root=root, record={"id": "r5", "state": "paused", "launched": "nop", "part": 1, "started": 1.0,
                                                                   "ends": {"nop": {"rc": 137, "at": 2.0, "label": "nop"}}})
                ex.jobs = self.ws.roots[0]
                with patch.dict(execution.EXECUTIONS, {"r5": ex}, clear=True):
                    opened = self.get("/job/nop-0919-nop")
                    if stop:                    # stopped at its question
                        ex.state, ex.finished = "stopped", 3.0
                    else:                       # continued, and the next part died too
                        ex.state, ex.launched, ex.part, ex.finished, ex.error = "failed", "oracle", 2, 3.0, "nop exited 137; oracle exited 137"
                        ex.ends["oracle"] = {"rc": 137, "at": 3.0, "label": "oracle"}
                    answer, reloaded = json.loads(self.get("/run/r5?since=0&job=nop-0919-nop")), self.get("/job/nop-0919-nop")
                box = re.search(r'<section class="execution"[^>]*>', opened).group(0)
                script = re.search(r"<script>(.*?)</script>", opened.split(box, 1)[1], re.S).group(1)
                data = dict(re.findall(r'\bdata-([a-z]+)="([^"]*)"', box))
                self.assertIn("execution-stop", json.dumps(line(opened)))
                drawn = subprocess.run([node, "-e", program, json.dumps([script, data, line(opened), answer, stop])], check=True, capture_output=True, text=True)
                self.assertEqual(json.loads(drawn.stdout), [p for p in line(reloaded) if p[0] != "small run-delete"])

    def test_a_standard_launch_draws_its_controls_whatever_their_state(self):
        # A standard job carries a runner; its declared controls are still task checks, before and after they are written.
        def standard(job, control=""):
            path = Path(job.dir) / "config.json"
            cfg = json.loads(path.read_text())
            cfg.update(runner="standard", runner_label="Nullius", runner_items=["problem", "problems"],
                       standard={"control": {"name": control, "source": "nullius"}} if control else {})
            path.write_text(json.dumps(cfg))
            return parse.parse_job(job.dir)
        agents = ("my-agent", "nop", "oracle")
        plan = execution.Plan(name="std-1113", script="", runner="standard", jobs=[{"name": f"std-1113-{a}", "agent": a} for a in agents],
                              parts=[{"id": a, "label": a, "script": "true"} for a in agents])
        done = {"rc": 0, "at": 2.0, "label": "done"}
        cases = (  # record, controls written with their trials, the states drawn, the task-check line
            ({"state": "running", "launched": "nop", "part": 1, "ends": {"my-agent": done}}, {"nop": {"a": 0}},
             ["running", "queued"], "Not checked yet: a control has not finished."),
            ({"state": "stopped", "launched": "nop", "part": 1, "ends": {"my-agent": done}}, {"nop": {"a": 0, "b": "CancelledError"}},
             ["stopped", "not run"], "Task checks incomplete: nop stopped, oracle not run."),           # Stop cut b short
            ({"state": "stopped", "launched": "nop", "part": 1, "ends": {}}, {"nop": {"a": 0}},           # before the agent wrote its job
             ["stopped", "not run"], "Task checks incomplete: nop stopped, oracle not run."),
            ({"state": "failed", "launched": "oracle", "part": 2, "ends": {"my-agent": done, "nop": done, "oracle": dict(done, rc=1)}},
             {"nop": {t: 0 for t in "abcd"}, "oracle": {"a": 1}}, ["finished", "failed"], "Task checks incomplete: oracle failed."),
            ({"state": "done", "launched": "oracle", "part": 2, "ends": {a: done for a in agents}},
             {"nop": {t: 0 for t in "abcd"}, "oracle": {"a": 1, "b": 1}}, ["finished", "finished"], "Task checks incomplete: oracle ran 2 of 4."),
            ({"state": "done", "launched": "oracle", "part": 2, "ends": {a: done for a in agents}},
             {"nop": {t: 0 for t in "abcd"}, "oracle": {t: 1 for t in "abcd"}}, ["finished", "finished"], "Every task is feasible"),
        )
        for record, written, states, line in cases:
            with self.subTest(record["state"], line=line), tempfile.TemporaryDirectory() as root:
                self.jobs = [standard(write_job(root, "std-1113-my-agent", "my-agent", {t: 1 for t in "abcd"}, n_tasks=4))] if "my-agent" in record["ends"] else []
                for c, trials in written.items():
                    job = write_job(root, f"std-1113-{c}", c, trials, n_tasks=4)
                    if len(trials) < 4:
                        os.remove(Path(job.dir) / "result.json")       # cut short: no job-level result
                    self.jobs.append(standard(job, c))
                ex = execution.Execution(plan, root=root, record={"id": "r5", "started": 1.0, "finished": 3.0, **record})
                ex.jobs = root
                with patch.dict(execution.EXECUTIONS, {"r5": ex}, clear=True):
                    html = self.get("/runs")
                block = next(b for b in blocks(html) if 'data-launch="run:r5"' in b)
                self.assertIn("· 1 run · 2 checks</span>", block)
                self.assertIn("tb-small · 4 problems", text_of(block))                    # the benchmark's word, with or without an agent job
                self.assertEqual(block.count("<tr class="), 3)                       # every run counted is drawn
                self.assertEqual(re.findall(r'<tr class="la-control st-([^"]+)" data-control="(\w+)"', block),
                                 list(zip(states, ("nop", "oracle"))))
                self.assertIn(line, text_of(block))
                self.assertNotIn("setup failure", text_of(block))
                if record["state"] != "running":
                    self.assertNotIn("· running", text_of(block))              # the run's record wins over a result left "running"
                self.assertNotIn("std-1113-nop&", block); self.assertNotIn("Compare these", block)   # never offered to Compare

    def test_a_run_record_from_another_workspace_is_not_a_launch_here(self):
        def ex_of(key, name, jobs_dir, state="running"):
            plan = SimpleNamespace(name=name, recipe={}, runner="harbor", jobs=[{"name": f"{name}-agent"}, {"name": f"{name}-nop"}])
            return SimpleNamespace(id=key, plan=plan, state=state, unanswered=False, started=1.0, finished=None, jobs=jobs_dir, job_state=lambda job_id: None, live_state=lambda job_id: state,
                                   summary=lambda: {"job_ids": [j["name"] for j in plan.jobs], "state": state})
        with tempfile.TemporaryDirectory() as elsewhere:
            records = {"away": ex_of("away", "elsewhere-0930", elsewhere),                 # launched into another workspace
                       "here": ex_of("here", "here-0930", self.ws.roots[0])}               # launched into this one, nothing written yet
            with patch.dict(execution.EXECUTIONS, records, clear=True):
                html = self.get("/runs")
        self.assertNotIn("elsewhere-0930", html)                                         # no block, no preparing line
        self.assertNotIn('data-launch="run:away"', html)
        self.assertIn('data-launch="run:here"', html)
        self.assertIn("here-0930-agent", html)

    def test_a_run_in_another_workspace_does_not_move_this_pulse(self):
        with tempfile.TemporaryDirectory() as elsewhere:
            plan = SimpleNamespace(name="elsewhere-0930", recipe={}, jobs=[{"name": "elsewhere-0930-agent"}])
            away = SimpleNamespace(id="away", plan=plan, state="running", jobs=elsewhere)
            def pulse():
                r = self.client.get("/runs/pulse"); self.addCleanup(r.close)
                return r.get_json()["signature"]
            with patch.dict(execution.EXECUTIONS, {}, clear=True):
                before = pulse()
            with patch.dict(execution.EXECUTIONS, {"away": away}, clear=True):
                during = pulse(); away.state = "done"; after = pulse()
        self.assertEqual(before, during); self.assertEqual(during, after)

    def test_the_flat_table_is_the_second_view(self):
        html = self.get("/runs?view=all")
        self.assertIn('id="view-launch" class="launches" hidden', html)
        self.assertIn('<div id="view-all">', html)
        between = html[html.index('<div id="view-launch"'):html.index('<div id="view-all"')]
        self.assertEqual(between.count("<div"), between.count("</div>"))           # a sibling, never inside the hidden view
        self.assertIn('aria-current="true">All runs</a>', html)
        self.assertNotIn('aria-pressed="true"', html)
        self.assertRegex(html, r'data-outcome="[a-z_]+" aria-pressed="false"')
        for job in self.jobs:
            self.assertIn(f'<td data-col="run"><a href="/job/{job.job_id}?', html)   # every run, one row
        self.assertIn("Tick two or more runs to compare", html)


if __name__ == "__main__":
    unittest.main()
