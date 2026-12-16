"""Leaderboard pages, the command beside them, what is left of saved Scoring weights and deferred response isolation."""
from contextlib import ExitStack, redirect_stderr, redirect_stdout
import io
import json
import os
from dataclasses import replace
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from .test_routes import web
from tests.test_comparison import job, trial
from nullius import cli
from nullius import paths
from nullius.runs import parse
from nullius.leaderboard import labels, service
from nullius.standard.contract import definitions


class LeaderboardRoutes(unittest.TestCase):
    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.folder = self.stack.enter_context(tempfile.TemporaryDirectory())
        self.stack.enter_context(patch.dict(os.environ, NULLIUS_HOME=self.folder))
        self.stack.enter_context(patch.dict(web.shared.STATE, workspace=None, roots=[], job_roots=[], label=""))
        self.stack.enter_context(patch.dict(web.app.config, TESTING=True))
        self.jobs = []
        self.stack.enter_context(patch.object(web.shared, "_load_jobs", side_effect=lambda: self.jobs))
        # GAIA's tasks labelled Retrieval, tau3-bench's banking ones Retrieval and Finance: no entry ships labels
        rules = {"gaia": [{"axes": ["Retrieval"]}], "tau3-bench": [{"dataset": "banking_knowledge", "axes": ["Retrieval", "Finance"]},
                                                                    {"dataset": "retail", "axes": ["Shopping"]}, {"dataset": "airline", "axes": ["Travel"]}]}
        by_key = lambda benchmarks, key: [b for b in benchmarks if b["key"] == key]
        self.stack.enter_context(patch.object(labels, "load", lambda benchmarks: {
            key: labels.check({"schema": 1, "labels": rules.get(key, [])}, by_key(benchmarks, key)) for key in {b["key"] for b in benchmarks}}))
        self.client = web.app.test_client()

    def run_of(self, agent, name, outcomes, benchmark="gaia", dataset="gaia-validation", folder="/unused", **fields):
        """A finished standard run: a trial per unit, each recording its benchmark and version."""
        own = {"benchmark": benchmark, "benchmark_version": definitions.version_identity(definitions.get("benchmark", benchmark))}
        got = replace(job([trial(f"{benchmark}/{unit}", outcome, unit=unit, trial_name=f"{name}-{unit}", **own, **fields) for unit, outcome in outcomes.items()],
                          dataset=dataset, agent=agent, job_id=name), dir=f"{folder}/{name}")
        got.identity = dict(own, agent=agent, agent_version=definitions.get("agent", agent)["_version"], model="model")
        self.jobs.append(got)
        return got

    def text(self, *words):
        """What the command prints for these runs."""
        output = io.StringIO()
        with patch.object(parse, "load_all", return_value=self.jobs), redirect_stdout(output):
            self.assertEqual(cli.main(["leaderboard", self.folder, *words]), 0)
        return output.getvalue()

    def test_empty_pages_keep_catalogue_axes_and_four_blocks(self):
        # no mode in the address is the setting's, rendered at once: the page's script writes it into the address
        with patch.dict(os.environ, LEADERBOARD_UNCHECKED_LABELS="include"):
            asked = self.client.get("/leaderboard?tasks=every")
        self.assertEqual(asked.status_code, 200)
        self.assertIn('value="include" aria-pressed="true"', asked.get_data(as_text=True))
        response = self.client.get("/leaderboard")
        self.assertEqual(response.status_code, 200)
        html = response.get_data(as_text=True)
        self.assertIn('value="omit" aria-pressed="true"', html)
        self.assertIn("No workspace open", html)
        for name in labels.AXES:
            self.assertIn(name, html)
        positions = [html.index(f'id="{key}"') for key in ("leaderboard-table", "leaderboard-efficiency", "leaderboard-strips", "leaderboard-radars")]
        self.assertEqual(positions, sorted(positions))
        # the Leaderboard offers its own page sizes; every other table keeps the shared ones
        import re
        sizes = lambda markup: re.findall(r"<option[^>]*>(\w+)</option>", re.search(r"<select data-per>(.*?)</select>", markup, re.S).group(1))
        self.assertEqual(sizes(html), ["5", "10", "25", "50", "All"])
        with web.app.test_request_context():
            self.assertEqual(sizes(str(web.app.jinja_env.get_template("_tables.html").module.pager("any"))), ["10", "25", "100", "All"])
        # the catalogue's agents never run are rows only when asked
        self.assertNotIn('data-f-company="OpenAI"', html)
        shown = self.client.get("/leaderboard?never_run=show").get_data(as_text=True)
        self.assertIn('data-f-company="OpenAI"', shown)
        self.assertIn(definitions.get("agent", "codex")["_version"], shown)
        for gone in ("/scoring", "/api/scoring", "/api/leaderboard/comparison"):
            self.assertEqual(self.client.get(gone).status_code, 404, gone)

    def test_a_named_reference_agent_has_the_same_row_on_the_page_api_and_command(self):
        from tests.test_leaderboard_board import procedure
        self.run_of("codex", "catalogue", {"a": "resolved"})
        reference = self.run_of("codex", "reference", {"a": "resolved", "b": "agent_error"})
        self.jobs[-1] = procedure(reference, "agent", "GAIA reference", "reference")
        response = self.client.get("/api/leaderboard")
        self.assertEqual(response.status_code, 200)
        document = response.get_json()
        setup = next(r for r in document["rows"] if r["agent"] == "setup:agent:gaia:reference")
        self.assertEqual((setup["name"], setup["runs"], setup["evaluated"]), ("GAIA · GAIA reference · model", ["reference"], 2))
        self.assertEqual(json.loads(self.text("--json"))["rows"], document["rows"])
        self.assertIn("GAIA reference", self.text())
        self.assertIn("GAIA reference", self.client.get("/leaderboard").get_data(as_text=True))

    def test_page_and_command_agree_whatever_is_asked_without_eager_trace_loads(self):
        self.run_of("codex", "one", {"a": "resolved", "b": "agent_error", "c": "resolved"})
        self.run_of("goose", "two", {"a": "resolved", "b": "resolved"})
        self.run_of("codex", "bank", {"x": "resolved"}, "tau3-bench", "banking_knowledge")
        with patch("nullius.traces.trajectory.load") as load:
            response = self.client.get("/api/leaderboard")
            self.assertEqual(response.status_code, 200)
            document = response.get_json()
            load.assert_not_called()
        rows = {r["agent"]: r for r in document["rows"] if r["has_runs"]}
        cell = rows["codex"]["shared"]["axes"]["Retrieval"]
        self.assertEqual((document["n"]["Retrieval"], cell["n"], cell["resolved"], rows["codex"]["every"]["axes"]["Retrieval"]["n"]), (2, 2, .5, 4))
        self.assertEqual((rows["goose"]["rank"]["capabilities"], rows["codex"]["rank"]["capabilities"]), (1, 2))
        # Finance is shared by nobody: no task, no rate, and no rank in its family
        self.assertEqual((document["n"]["Finance"], rows["codex"]["shared"]["axes"]["Finance"]["resolved"], rows["codex"]["rank"]["domains"]), (0, None, None))
        gaia, = cell["benchmarks"]
        self.assertEqual(len(gaia["version"]), 40)
        key = rows["codex"]["key"]
        for query, words in (({}, []), ({"row": key}, ["--row", key]), ({"tasks": "every"}, ["--every-task"]),
                             ({"hide_axis": "Retrieval"}, ["--hide-axis", "Retrieval"]),
                             ({"hide_run": "one", "hide_version": "tau3-bench@" + rows["codex"]["every"]["axes"]["Finance"]["benchmarks"][0]["version"]},
                              ["--hide-run", "one", "--hide-version", "tau3-bench@" + rows["codex"]["every"]["axes"]["Finance"]["benchmarks"][0]["version"]]),
                             ({"unchecked": "include"}, ["--unchecked-labels", "include"]), ({"never_run": "show"}, ["--never-run", "show"])):
            page = self.client.get("/api/leaderboard", query_string=query).get_json()
            output = io.StringIO()
            with patch.object(parse, "load_all", return_value=self.jobs), redirect_stdout(output):
                self.assertEqual(cli.main(["leaderboard", self.folder, "--json", *words]), 0)
            command = json.loads(output.getvalue())
            for part in ("rows", "tasks", "never_run", "unchecked", "cohort", "axes", "n", "n_overall", "warnings", "versions", "selected"):
                self.assertEqual(command[part], page[part], (query, part))
        # the cohort is applied before scoring, and the address carries everything asked
        alone = self.client.get("/api/leaderboard", query_string={"row": key}).get_json()
        self.assertEqual((alone["n"]["Retrieval"], alone["n"]["Finance"], alone["cohort"]), (4, 1, [key]))
        # an empty ``row=`` is a cohort of none, not the default: nothing shared, nobody ranked
        empty = self.client.get("/api/leaderboard?row=").get_json()
        self.assertEqual((empty["cohort"], empty["n"]["Retrieval"], [r["rank"]["capabilities"] for r in empty["rows"] if r["rank"]["capabilities"]]), ([], 0, []))
        less = self.client.get("/api/leaderboard", query_string={"hide_axis": "Retrieval", "row": key}).get_json()
        overall = lambda doc: next(r for r in doc["rows"] if r["key"] == key)["shared"]["overall"]["capabilities"]
        self.assertEqual((overall(alone)["n"], overall(less)["n"]), (4, 0))
        # an agent never run is a row only when asked, as on the charts
        self.assertEqual(({r["has_runs"] for r in document["rows"]}, document["never_run"]), ({True}, "hide"))
        self.assertIn(False, {r["has_runs"] for r in self.client.get("/api/leaderboard?never_run=show").get_json()["rows"]})
        for query in ({"row": "nobody"}, {"tasks": "all"}, {"hide_axis": "Speed"}, {"unchecked": "sometimes"}, {"never_run": "all"}):
            self.assertEqual(self.client.get("/api/leaderboard", query_string=query).status_code, 400, query)
            self.assertEqual(self.client.get("/leaderboard", query_string=query).status_code, 400, query)
        with patch.object(service.board, "build", wraps=service.board.build) as built, patch.object(service.metrics.CACHE, "complete", wraps=service.metrics.CACHE.complete) as read:
            response = self.client.get("/api/leaderboard/metrics", query_string={"context": "old-workspace"})
            self.assertEqual(response.status_code, 409)
            asked = self.client.get("/api/leaderboard/metrics", query_string={"context": alone["context"], "row": key})
            self.assertEqual((asked.status_code, sorted(asked.get_json()["rows"][0])), (200, ["every", "key", "shared"]))
        # one board a request, and no trajectory read for a context that changed
        self.assertEqual((built.call_count, read.call_count), (2, 1))

    def test_a_copy_counts_once_on_the_page_as_in_the_command(self):
        version = definitions.version_identity(definitions.get("benchmark", "gsm8k"))
        document = {"schema": 1, "labels": [{"axes": ["Reasoning"]}],
                    "copies": [{"dataset": "platinum", "of": "test", "checked": [version], "tasks": [["0", "5"]]}]}
        loaded = labels.load
        self.stack.enter_context(patch.object(labels, "load", lambda benchmarks: dict(
            loaded(benchmarks), gsm8k=labels.check(document, [b for b in benchmarks if b["key"] == "gsm8k"]))))
        self.run_of("codex", "test", {"5": "agent_error", "6": "resolved"}, "gsm8k", "test")
        self.run_of("codex", "platinum", {"0": "resolved"}, "gsm8k", "platinum")
        page = self.client.get("/api/leaderboard").get_json()
        output = io.StringIO()
        with patch.object(parse, "load_all", return_value=self.jobs), redirect_stdout(output):
            self.assertEqual(cli.main(["leaderboard", self.folder, "--json"]), 0)
        command = json.loads(output.getvalue())
        row, = [r for r in page["rows"] if r["has_runs"]]
        self.assertEqual((page["n"]["Reasoning"], row["shared"]["axes"]["Reasoning"]["n"]), (2, 2))
        for part in ("rows", "n", "warnings"):
            self.assertEqual(command[part], page[part], part)

    def test_runs_of_one_name_in_two_folders_stay_apart_on_the_page_as_in_the_command(self):
        self.run_of("codex", "same", {"0": "resolved"}, folder="/one", cost_usd=1.0)
        self.run_of("codex", "same", {"0": "resolved"}, "tau3-bench", "banking_knowledge", folder="/two", cost_usd=3.0)
        document = self.client.get("/api/leaderboard").get_json()
        row = next(r for r in document["rows"] if r["has_runs"])
        self.assertEqual(row["shared"]["metrics"]["capabilities"]["cost"], {"value": 2.0, "count": 2})          # both trials, each once
        # a name two folders hold opens the first of them: each is named by its folder, without a link
        self.assertEqual([(r["id"], r["url"]) for r in document["runs"]], [("/one/same", ""), ("/two/same", "")])
        self.jobs[:] = [self.run_of("codex", "first", {"0": "resolved"}), self.run_of("goose", "second", {"0": "agent_error"})]
        with patch.object(web.shared, "_jobs_for_request", side_effect=lambda: self.jobs), patch.object(web.runs, "render_template", return_value="") as opened:
            for run in self.client.get("/api/leaderboard").get_json()["runs"]:
                self.assertEqual(self.client.get(run["url"]).status_code, 200)
                self.assertEqual(opened.call_args.kwargs["job"].job_id, run["id"])

    def test_an_axis_names_the_runs_its_own_tasks_come_from_on_the_page_as_in_the_command(self):
        self.run_of("codex", "bank", {"x": "resolved"}, "tau3-bench", "banking_knowledge")
        self.run_of("codex", "shop", {"y": "resolved"}, "tau3-bench", "retail")
        row = next(r for r in self.client.get("/api/leaderboard").get_json()["rows"] if r["has_runs"])
        self.assertEqual({axis: row["shared"]["axes"][axis]["benchmarks"][0]["runs"] for axis in ("Finance", "Retrieval", "Shopping")},
                         {"Finance": ["bank"], "Retrieval": ["bank"], "Shopping": ["shop"]})
        text = self.text()
        # each axis its own run; Overall, over both, names each run its tasks come from
        self.assertEqual((text.count("1 tasks · runs bank\n"), text.count("1 tasks · runs shop\n"), text.count("2 tasks · runs bank, shop\n")), (3, 1, 1))

    def test_an_axis_says_what_it_is_on_the_page_as_in_the_command(self):
        self.run_of("codex", "one", {"a": "resolved"})
        page, text = self.client.get("/api/leaderboard").get_json()["about"], self.text()
        self.assertEqual(json.loads(self.text("--json"))["about"], page)
        self.assertEqual(page["Retrieval"], {"definition": labels.DEFINITIONS["Retrieval"]})
        self.assertEqual(text.count(f"Retrieval: {labels.DEFINITIONS['Retrieval']}\n"), 1)

    def test_the_command_says_why_a_run_scores_nothing(self):
        self.run_of("codex", "one", {"a": "resolved"}).identity.pop("benchmark_version")
        self.assertIn("  Warning: one: benchmark version not recorded\n", self.text())

    def test_the_command_gives_each_axis_its_pass3_and_each_family_its_means_per_attempt(self):
        for name, dataset, outcome in (("bank", "banking_knowledge", "resolved"), ("air", "airline", "agent_error")):
            run = self.run_of("codex", name, {"x": outcome}, "tau3-bench", dataset, cost_usd=1.0 if outcome == "resolved" else 10.0)
            run.trials += [replace(run.trials[0], trial_name=f"{name}-x-{i}") for i in (2, 3)]
        lines = self.text().splitlines()
        said = lambda start: next(line for line in lines if line.startswith(start))
        self.assertTrue(said("  Finance: ").endswith("· pass^3 100% of 1 tasks"), said("  Finance: "))
        self.assertTrue(said("  Travel: ").endswith("· pass^3 0% of 1 tasks"), said("  Travel: "))
        # a task attempted three times at $1 costs $1 per attempt, and each family counts its own attempts
        # in the page's names, order and formats
        self.assertEqual((said("  Capabilities per attempt"), said("  Domains per attempt")),
                         ("  Capabilities per attempt: Steps – (0 observed) · Time 40s (3 observed) · Tool calls – (0 observed) · Cost $1.00 (3 observed)",
                          "  Domains per attempt: Steps – (0 observed) · Time 40s (6 observed) · Tool calls – (0 observed) · Cost $5.50 (6 observed)"))
        self.assertIn("time or cost per attempt", self.client.get("/leaderboard").get_data(as_text=True))

    def weigh(self, body, **query):
        """One change of the weights as the page saves it."""
        self.client.get("/leaderboard").close()
        with self.client.session_transaction() as session:
            token = session["csrf"]
        return self.client.post("/leaderboard/weights", json=body, query_string=query, headers={"X-CSRF-Token": token})

    def test_page_and_command_agree_on_the_function_and_every_number_under_it(self):
        self.run_of("codex", "one", {"a": "resolved", "b": "agent_error", "c": "resolved"})
        self.run_of("codex", "bank", {"x": "agent_error"}, "tau3-bench", "banking_knowledge")
        self.assertEqual(self.client.post("/leaderboard/weights", json={"function": "matrix"}).status_code, 403)
        self.assertEqual(self.weigh({"cell": {"benchmark": "gaia", "axis": "Speed", "weight": 1}}).status_code, 400)
        self.assertEqual(self.weigh({"function": "other"}).status_code, 400)
        board = lambda **query: self.client.get("/api/leaderboard", query_string=query).get_json()
        self.assertEqual(board()["function"], "counts")
        # every cell is 1 at first; three of four Retrieval tasks are GAIA's: 2 of 3 resolved there, 0 of 1 at the bank
        with patch.object(service.board, "build", wraps=service.board.build) as built:
            self.assertEqual(self.weigh({"function": "matrix"}).get_json()["weights"]["benchmarks"][0]["cells"]["Retrieval"], {"weight": 1})
        self.assertEqual(built.call_count, 2)          # the page's and the answer's: the change is checked without one
        self.assertEqual(self.weigh({"cell": {"benchmark": "gaia", "axis": "Retrieval", "weight": .25}}).status_code, 200)
        self.assertEqual(self.weigh({"axis": {"axis": "Retrieval", "weight": 3}}).status_code, 200)
        retrieval = {"counts": 1 / 2, "vector": 1 / 2, "matrix": (.25 * 2 / 3) / 1.25}
        for function in ("counts", "vector", "matrix"):
            # one function set by the command, the others by the page
            self.text("--function", function) if function == "vector" else self.weigh({"function": function})
            for query, words in (({}, []), ({"tasks": "every"}, ["--every-task"]), ({"hide_axis": "Finance"}, ["--hide-axis", "Finance"])):
                page, command = board(**query), json.loads(self.text("--json", *words))
                self.assertEqual((command["function"], command["rows"], command["weights"]), (function, page["rows"], page["weights"]), (function, query))
                row = next(r for r in page["rows"] if r["has_runs"])
                self.assertAlmostEqual(row[page["tasks"]]["axes"]["Retrieval"]["resolved"], retrieval[function], msg=(function, query))
        # the command saves what the page does: Normalize, a weight of the matrix and of the vector, Reset and the function
        self.text("--normalize-weights")
        cells = lambda: {b["key"]: b["cells"]["Retrieval"]["weight"] for b in board()["weights"]["benchmarks"]}
        self.assertEqual(cells(), {"gaia": .2, "tau3-bench": .8})
        self.assertEqual(self.weigh({"normalize": "matrix"}).status_code, 200)
        self.assertEqual(cells(), {"gaia": .2, "tau3-bench": .8})
        self.text("--weight", "tau3-bench:Retrieval=2")
        self.assertEqual(cells(), {"gaia": .2, "tau3-bench": 2})
        self.assertEqual(self.weigh({"reset": "matrix"}).get_json()["function"], "matrix")
        self.assertEqual((cells(), board()["weights"]["vector"]["Retrieval"]), ({"gaia": 1, "tau3-bench": 1}, 3))    # the matrix's, not the vector's
        self.text("--function", "vector", "--axis-weight", "Retrieval=2", "--axis-weight", "Memory=")
        self.assertEqual((board()["function"], board()["weights"]["vector"]["Retrieval"], board()["weights"]["vector"]["Memory"]), ("vector", 2, 1))
        self.assertEqual(self.weigh({"axis": {"axis": "Retrieval"}}).get_json()["weights"]["vector"]["Retrieval"], 1)
        self.text("--function", "counts")
        self.assertEqual(board()["function"], "counts")

    def test_a_refused_change_of_the_weights_saves_nothing(self):
        self.run_of("codex", "one", {"a": "resolved"})
        self.weigh({"function": "matrix"})
        self.weigh({"cell": {"benchmark": "gaia", "axis": "Retrieval", "weight": 3}})
        saved = lambda: self.client.get("/api/leaderboard").get_json()["weights"]["benchmarks"][0]["cells"]["Retrieval"]["weight"]
        # a board the address or the command does not name: refused before Reset, or anything, is saved
        self.assertEqual(self.weigh({"reset": "matrix"}, row="stale").status_code, 400)
        with patch.object(parse, "load_all", return_value=self.jobs):
            self.assertEqual(cli.main(["leaderboard", self.folder, "--row", "unknown-row", "--reset-weights"]), 2)
        self.assertEqual(saved(), 3)
        # what is not one change, spelled as the route says: never read as a cell with no weight
        for body in ({"cell": {"benchmark": "gaia", "axis": "Retrieval", "weights": 5}}, {"cell": {"benchmark": "gaia"}}, {"cell": []}, {"function": True},
                     {"axis": {"weight": 2}}, {"axis": {"axis": "Retrieval", "weights": 2}}, {"on": True},
                     {"reset": False}, {"reset": True}, {"normalize": "other"}, {"reset": True, "function": "matrix"}, {"other": 1}, {}, [], 5):
            self.assertEqual(self.weigh(body).status_code, 400, body)
        self.assertEqual(saved(), 3)
        # several changes, as Apply sends them: saved in order, or none when one is refused
        self.assertEqual(self.weigh([{"cell": {"benchmark": "gaia", "axis": "Retrieval", "weight": 5}}, {"reset": "vector"}]).status_code, 400)
        self.assertEqual(saved(), 3)
        self.assertEqual(self.weigh([{"normalize": "matrix"}, {"cell": {"benchmark": "gaia", "axis": "Retrieval", "weight": 3}}]).status_code, 200)
        self.assertEqual(saved(), 3)
        # Reset and Normalize of a function no longer active, and Reset under Counts: refused, naming the function
        self.text("--function", "vector")
        for body in ({"reset": "matrix"}, {"normalize": "matrix"}):
            answer = self.weigh(body)
            self.assertEqual((answer.status_code, answer.get_json()["error"]), (400, "The function is now Weight vector. Nothing is changed."), body)
        with patch.object(parse, "load_all", return_value=self.jobs), redirect_stderr(io.StringIO()) as said:
            self.assertEqual(cli.main(["leaderboard", self.folder, "--function", "counts", "--reset-weights"]), 2)
        self.assertEqual((said.getvalue(), saved()), ("Counts has no weights to reset. Nothing is changed.\n", 3))
        # every weight of an axis at 0: the command names the axis it cannot score
        self.weigh({"function": "matrix"})
        self.weigh({"cell": {"benchmark": "gaia", "axis": "Retrieval", "weight": 0}})
        self.assertIn("  Not scored: Retrieval. The weights sum to 0.\n", self.text())

    def test_a_weights_file_that_does_not_read_names_the_command_that_resets_it(self):
        self.run_of("codex", "one", {"a": "resolved"})
        path = Path(paths.config_dir()) / "leaderboard-weights.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text('{"schema": 7}')
        html = self.client.get("/leaderboard").get_data(as_text=True)
        self.assertIn("To reset it: nullius leaderboard --reset-weights</p>", html)
        self.assertIn('id="lb-weights" hidden', html)                     # counts, and no weight shown
        answer = self.weigh({"function": "matrix"})
        self.assertEqual((answer.status_code, "nullius leaderboard --reset-weights" in answer.get_json()["error"]), (400, True))
        self.assertEqual(path.read_text(), '{"schema": 7}')
        self.assertIn("Function: Counts\n", self.text("--reset-weights"))
        self.assertNotIn("reset", self.client.get("/leaderboard").get_data(as_text=True).split("<section")[0])

    def test_the_board_the_commands_text_and_its_json_say_the_function(self):
        self.run_of("codex", "one", {"a": "resolved", "b": "agent_error"})
        self.run_of("codex", "bank", {"x": "resolved"}, "tau3-bench", "banking_knowledge")
        pressed = 'data-function="{}" aria-pressed="true"'
        # Scoring is one dialog, opened from the page's title: the view, the unchecked labels and the function
        html = self.client.get("/leaderboard").get_data(as_text=True)
        dialog = html[html.index('<dialog class="std-how lb-scoring" id="lb-scoring"'):html.index("</dialog>")]
        for control in ('data-set="tasks"', 'data-set="never_run"', 'data-set="unchecked"', 'data-function="counts"', 'data-function="vector"', 'data-function="matrix"',
                        'data-weights-do="normalize"', 'data-weights-do="reset"', 'id="lb-weights"'):
            self.assertEqual((control in dialog, control in html.replace(dialog, "")), (True, False), control)
        self.assertIn(">Counts</button>", dialog)
        self.assertIn(">Weight vector</button>", dialog)
        self.assertIn(">Weight matrix</button>", dialog)
        says = '<span class="small muted" id="lb-weights-on">{}</span>'
        notes = {"vector": "Overall: the weighted average of the axes", "matrix": "Overall: the average of the weighted axes"}
        self.assertIn(pressed.format("counts"), html)
        self.assertIn('id="lb-weights-on" hidden', html)
        self.assertIn("Function: Counts\n", self.text())
        self.weigh({"cell": {"benchmark": "gaia", "axis": "Retrieval", "weight": 3}})
        self.weigh({"cell": {"benchmark": "gaia", "axis": "Finance", "weight": 0.123456}})
        self.weigh({"axis": {"axis": "Retrieval", "weight": 4}})
        for function, note in notes.items():
            self.weigh({"function": function})
            html = self.client.get("/leaderboard").get_data(as_text=True)
            self.assertIn(pressed.format(function), html)
            self.assertIn(says.format(note), html)
            self.assertEqual(html.count('aria-pressed="true"', html.index('aria-label="Function"'), html.index('id="lb-weights"')), 1)
        text = self.text("--function", "vector")
        self.assertIn("Function: Weight vector · Overall: the weighted average of the axes\n", text)
        self.assertIn("  Capabilities: ", text)
        self.assertIn("Retrieval 4 · ", text)
        self.assertNotIn("GAIA 3", text)
        text = self.text("--function", "matrix")
        self.assertIn("Function: Weight matrix · Overall: the average of the weighted axes\n", text)
        self.assertIn("  Retrieval: GAIA 3 · τ³-bench 1\n", text)
        self.assertIn("  Not applied: GAIA Finance 0.123. No compared task of the benchmark has the label.\n", text)
        document = json.loads(self.text("--json"))
        self.assertEqual((document["function"], document["weights"]["name"], document["weights"]["unused"]),
                         ("matrix", "Weight matrix", [{"benchmark": "gaia", "name": "GAIA", "axis": "Finance", "weight": 0.123456}]))

    def test_saved_scoring_weights_are_said_and_the_file_is_never_touched(self):
        self.run_of("codex", "one", {"a": "resolved"})
        self.assertEqual(self.client.get("/api/leaderboard").get_json()["notice"], "")
        saved = Path(paths.config_dir()) / "scoring.json"
        saved.parent.mkdir(parents=True, exist_ok=True)
        saved.write_text("{")                                          # whatever it holds: nothing reads it
        before = saved.stat().st_mtime_ns
        html = self.client.get("/leaderboard").get_data(as_text=True)
        self.assertEqual(html.count(service.NOTICE), 1)
        document = self.client.get("/api/leaderboard").get_json()
        self.assertEqual((document["notice"], next(r for r in document["rows"] if r["has_runs"])["shared"]["axes"]["Retrieval"]["resolved"]), (service.NOTICE, 1))
        self.assertEqual((saved.read_text(), saved.stat().st_mtime_ns), ("{", before))


class SuiteBoardRoutes(unittest.TestCase):
    """A suite's board: the suite of the fixture catalogue, over the open workspace's runs."""

    def setUp(self):
        from tests.test_leaderboard_service import suite_runs
        from nullius import workspace
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.folder = Path(self.stack.enter_context(tempfile.TemporaryDirectory()))
        self.stack.enter_context(patch.dict(os.environ, {"NULLIUS_HOME": str(self.folder / "profile"), "NULLIUS_CATALOGUE": str(self.folder / "catalogue")}))
        self.stack.enter_context(patch.object(web.shared, "WS_HOME", str(self.folder / "workspaces")))
        self.stack.enter_context(patch.dict(web.app.config, TESTING=True))
        self.client = web.app.test_client()
        suite_runs(self.folder)
        ws = workspace.create(str(self.folder / "workspaces"), [str(self.folder / "jobs")], "runs", opened=False, exact=True)
        self.stack.enter_context(patch.dict(web.shared.STATE, workspace=ws, roots=ws.roots, job_roots=workspace.walked(ws), label=""))

    def test_the_suite_s_page_links_to_its_board_and_page_and_command_agree_on_it(self):
        page = self.client.get("/suites/demo").get_data(as_text=True)
        self.assertIn('<a class="btn ghost sm" href="/leaderboard?suite=demo@2026-12">Leaderboard</a>', page)
        self.assertLess(page.index("data-build-run"), page.index('href="/leaderboard?suite=demo@2026-12"'))      # Build a run first
        query = {"suite": "demo@2026-12"}
        html = self.client.get("/leaderboard", query_string=query).get_data(as_text=True)
        self.assertIn('<span class="cat-tag">Suite</span> <a href="/suites/demo?v=2026-12">Demo 2026-12</a>', html)
        self.assertIn('<select data-suite aria-label="Suite"><option value="none">None</option><option value="demo@2026-12" selected>Demo 2026-12</option></select>', html)
        self.assertIn('data-set="never_run"', html)                     # Scoring keeps both controls
        rows = html.count("<tr data-key=")
        self.assertEqual(rows, 3)                                        # the agents with a run of its tasks
        # never-run agents are rows only when asked, as on any board
        shown = self.client.get("/leaderboard", query_string=dict(query, never_run="show")).get_data(as_text=True)
        self.assertEqual(shown.count("<tr data-key="), self.client.get("/leaderboard?never_run=show").get_data(as_text=True).count("<tr data-key="))
        self.assertGreater(shown.count("<tr data-key="), rows)
        self.assertEqual(html.count('<td data-col="suite"'), rows)       # the Suite score its rank is of, a column after the agent
        self.assertEqual(html.count('<td data-col="adjusted"'), rows)    # and beside it the same over the tasks each row fits
        self.assertIn('Suite adjusted', html.split('<tbody>')[0])
        self.assertIn('aria-label="Suite against time or cost per attempt"', html)      # the chart plots the Suite line too
        board = self.client.get("/leaderboard?suite=none").get_data(as_text=True)
        self.assertNotIn('data-col="suite"', board)
        self.assertNotIn('data-col="adjusted"', board)
        self.assertIn('<option value="none" selected>None</option>', board)
        # nothing asked: the suite the runs ran, on the page and the command alike; none: the whole board on both
        self.assertIn('<option value="demo@2026-12" selected>', self.client.get("/leaderboard").get_data(as_text=True))
        for asked, words in (({}, []), ({"suite": "none"}, ["--suite", "none"])):
            output = io.StringIO()
            with redirect_stdout(output):
                self.assertEqual(cli.main(["leaderboard", str(self.folder / "jobs"), "--json", *words]), 0)
            self.assertEqual(json.loads(output.getvalue())["suite"], self.client.get("/api/leaderboard", query_string=asked).get_json()["suite"])
        for more, words in (({}, []), ({"tasks": "every"}, ["--every-task"]), ({"never_run": "show"}, ["--never-run", "show"]),
                            ({"hide_run": "run-second"}, ["--hide-run", "run-second"])):
            page = self.client.get("/api/leaderboard", query_string=dict(query, **more)).get_json()
            output = io.StringIO()
            with redirect_stdout(output):
                self.assertEqual(cli.main(["leaderboard", str(self.folder / "jobs"), "--suite", "demo@2026-12", "--json", *words]), 0)
            command = json.loads(output.getvalue())
            for row in command["rows"] + page["rows"]:                   # the command alone reads the trajectories, for Steps and Tool calls
                for view in ("shared", "every"):
                    (row[view] or {}).pop("metrics", None)
            self.assertEqual(sorted(command["cohort"]), sorted(page["cohort"]), more)       # in the order the jobs were read
            for part in ("suite", "suites", "rows", "tasks", "never_run", "axes", "n", "n_overall", "warnings", "versions", "selected", "empty"):
                self.assertEqual(command[part], page[part], (more, part))
        self.assertEqual([(r["agent"], r["shared"]["overall"]["capabilities"]["n"]) for r in page["rows"] if r["shared"]], [("fake", 2), ("third", 2)])
        # the second agent's Ghost, unsupported: a miss of its Suite line, left out of its adjusted one, on both sides alike
        page = self.client.get("/api/leaderboard", query_string=query).get_json()
        self.assertEqual([(r["agent"], r["suite"]["unsupported"], r["suite"]["resolved"], r["suite"]["adjusted"]["resolved"]) for r in page["rows"] if r["suite"]],
                         [("fake", 0, 1 / 3, 1 / 3), ("second", 1, 1 / 3, .5), ("third", 0, 1 / 3, 1 / 3)])
        for url in ("/leaderboard", "/api/leaderboard"):
            self.assertEqual(self.client.get(url, query_string={"suite": "nothing@2026-12"}).status_code, 400, url)


if __name__ == "__main__":
    unittest.main()
