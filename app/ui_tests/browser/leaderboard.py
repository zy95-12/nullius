"""Real Chromium interactions against Flask routes and the shipped Leaderboard scripts.

Run with the test-only requirements in this directory. No server or benchmark is started.
"""
from contextlib import ExitStack
import os
from pathlib import Path
import re
import sys
import tempfile
import unittest
from unittest.mock import patch
from urllib.parse import urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from playwright.sync_api import sync_playwright, expect
from ui_tests.test_routes import web
from tests.test_comparison import job, trial
from nullius.leaderboard import labels, service, weighting
from nullius.standard.contract import definitions


class LeaderboardBrowser(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.playwright = sync_playwright().start()
        options = {"executable_path": os.environ["NULLIUS_TEST_CHROMIUM"]} if os.environ.get("NULLIUS_TEST_CHROMIUM") else {}
        cls.browser = cls.playwright.chromium.launch(**options)

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.playwright.stop()

    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        home = self.stack.enter_context(tempfile.TemporaryDirectory())
        self.stack.enter_context(patch.dict(os.environ, NULLIUS_HOME=home))
        self.stack.enter_context(patch.dict(web.shared.STATE, workspace=None, roots=[], job_roots=[], label=""))
        self.stack.enter_context(patch.dict(web.app.config, TESTING=True))
        self.jobs = [self.run_of("codex", 2, 2), self.run_of("goose", 1, 2)]
        self.stack.enter_context(patch.object(web.shared, "_load_jobs", return_value=self.jobs))
        # GAIA's tasks are Retrieval and Communication: no entry ships labels
        self.stack.enter_context(patch.object(labels, "load", lambda benchmarks: {
            key: labels.check({"schema": 1, "labels": [{"axes": ["Retrieval", "Communication"]}] if key == "gaia" else []},
                              [b for b in benchmarks if b["key"] == key]) for key in {b["key"] for b in benchmarks}}))
        self.client = web.app.test_client()
        self.context = self.browser.new_context(viewport={"width": 1280, "height": 900})
        self.addCleanup(self.context.close)
        self.page = self.context.new_page()
        self.page.set_default_timeout(5000)
        self.errors, self.asked = [], []
        self.page.on("pageerror", lambda error: self.errors.append(str(error)))
        self.page.route("**/*", self.route)

    def run_of(self, agent, passed, tasks, name=None, first=0, **fields):
        """A finished GAIA run: ``passed`` of its ``tasks`` resolved, each recorded under its unit, from ``first`` on."""
        own = {"benchmark": "gaia", "benchmark_version": definitions.version_identity(definitions.get("benchmark", "gaia"))}
        name = name or agent
        r = job([trial(f"gaia/{i}", "resolved" if i < first + passed else "agent_error", unit=str(i), trial_name=f"{name}-{i}", **own, **fields)
                 for i in range(first, first + tasks)], dataset="gaia-validation", agent=agent, job_id=name)
        r.identity = dict(own, agent=agent, agent_version=definitions.get("agent", agent)["_version"])
        return r

    def route(self, route):
        request = route.request
        url = urlsplit(request.url)
        if url.hostname != "localhost":
            route.abort()
            return
        self.answer(route)

    def answer(self, route):
        request = route.request
        url = urlsplit(request.url)
        self.asked.append(url.path)
        response = self.client.open(url.path + ("?" + url.query if url.query else ""), method=request.method,
                                    data=request.post_data, headers=dict(request.headers))
        try:
            body=response.get_data()
            mutation=os.environ.get('NULLIUS_BROWSER_MUTATION')
            changes={
                'keyboard': ('/static/leaderboard/board.js', "if(e.key==='Enter'||e.key===' ')", 'if(false)'),
                'escape': ('/static/leaderboard/board.js', 'if(target&&!returningFocus)', 'if(target)'),
                'morph': ('/static/leaderboard/motion.js', 'if(!keys.length||reduced.matches)', 'if(true)'),
            }
            if mutation in changes and url.path==changes[mutation][0]:
                _,before,after=changes[mutation]
                assert before.encode() in body
                body=body.replace(before.encode(),after.encode())
            headers=dict(response.headers)
            headers.pop('Content-Length',None)
            route.fulfill(status=response.status_code, headers=headers, body=body)
        finally:
            response.close()

    def open(self, path):
        self.page.goto("http://localhost" + path)
        self.page.wait_for_load_state("networkidle")
        self.page.evaluate("document.querySelector('[data-a=\"no\"]')?.click()")

    def selection(self, tab):
        """Scoring open on the Selection tab ``tab``: agents, versions, runs or axes."""
        if not self.page.locator('#lb-scoring').is_visible():
            self.page.locator('#lb-scoring-open').click()
        self.page.locator(f'#lb-tab-{tab}').click()

    def apply(self, navigates=True):
        """Scoring's draft applied: the dialog closes, then the board it names is drawn."""
        with self.page.expect_navigation() if navigates else self.page.expect_response("**/leaderboard/weights*"):
            self.page.locator('#lb-scoring-apply').click()
        expect(self.page.locator('#lb-scoring')).to_be_hidden()
        self.page.wait_for_load_state("networkidle")
        expect(self.page.locator('main[aria-busy]')).to_have_count(0)

    def choose(self, selector, index):
        button=self.page.locator(selector).first.locator('xpath=following-sibling::button[1]')
        button.scroll_into_view_if_needed()
        self.page.evaluate('()=>new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(r)))')
        button.click()
        self.page.locator(f'.ui-select-menu [data-index="{index}"]').click()

    def test_a_search_or_a_filter_reads_nothing_and_keeps_the_ranks_and_n(self):
        self.open("/leaderboard")
        goose = self.page.locator('#leaderboard-table tbody tr', has_text="Goose")
        retrieval = self.page.locator('th[data-col="Retrieval"]')
        expect(retrieval).to_contain_text("2 shared")
        del self.asked[:]
        self.page.locator('#leaderboard-table-tools [data-search]').fill("Goose")
        expect(self.page.locator('tbody tr:visible')).to_have_count(1)
        self.page.locator('[data-tools-btn="filter"]').click()
        self.page.locator('[data-filter-menu="status"] [data-value="not-ranked"]').uncheck()
        self.page.locator('#leaderboard-table-tools [data-clear]').click()
        self.page.wait_for_load_state("networkidle")
        expect(goose.locator('[data-col="rank"]')).to_have_text("2")
        expect(goose.locator('[data-col="overall"]')).to_contain_text("50.0%")
        expect(retrieval).to_contain_text("2 shared")
        self.assertEqual((self.asked.count("/api/leaderboard"), self.page.url.count("row=")), (0, 0))
        self.assertFalse(self.errors)

    def test_the_agents_counted_are_scorings_and_in_the_address(self):
        self.jobs[:] = [self.run_of("codex", 2, 2), self.run_of("goose", 3, 3)]     # alone, Goose has 3 tasks
        self.open("/leaderboard")
        goose = self.page.locator('#leaderboard-table tbody tr', has_text="Goose")
        retrieval = self.page.locator('th[data-col="Retrieval"]')
        expect(retrieval).to_contain_text("2 shared")
        key = goose.get_attribute("data-key")
        self.selection("agents")
        self.page.locator(f'[data-choose="row"]:not([value="{key}"])').uncheck()
        expect(self.page.locator('#lb-tab-agents')).to_have_text("Setups 1 of 2")   # the draft's count
        self.apply()
        expect(self.page).to_have_url(re.compile(f"row={re.escape(key)}"))
        expect(retrieval).to_contain_text("3 shared")
        expect(goose.locator('[data-col="rank"]')).to_have_text("1")
        # none counted is an empty `row=`, never every row
        self.selection("agents")
        expect(self.page.locator('#lb-tab-agents')).to_have_text("Setups 1 of 2")
        self.page.locator(f'[data-choose="row"][value="{key}"]').uncheck()
        self.apply()
        expect(self.page).to_have_url(re.compile(r"row=(&|$)"))
        expect(retrieval).to_contain_text("0 shared")
        # all of them again: no row named
        self.selection("agents")
        for box in (f'[data-choose="row"][value="{key}"]', f'[data-choose="row"]:not([value="{key}"])'):
            self.page.locator(box).click()
        self.apply()
        self.assertNotIn("row=", self.page.url)
        expect(retrieval).to_contain_text("2 shared")
        self.assertFalse(self.errors)

    def test_a_restored_search_keeps_the_rank_the_address_scored(self):
        # the field holds "Goose" before the table is set up, as a restored form value does
        self.page.add_init_script("""new MutationObserver((_, seen) => { const box = document.querySelector('#leaderboard-table-tools [data-search]');
            if (box) { box.value = 'Goose'; seen.disconnect(); } }).observe(document, {childList: true, subtree: true});""")
        self.open("/leaderboard")
        goose = self.page.locator('#leaderboard-table tbody tr', has_text="Goose")
        expect(goose.locator('[data-col="rank"]')).to_have_text("2")
        expect(self.page.locator('#lb-card')).to_contain_text("rank 2 of 2")
        self.assertEqual((self.asked.count("/api/leaderboard"), self.page.url.count("row=")), (0, 0))
        self.assertFalse(self.errors)

    def test_no_match_hides_the_chosen_agent(self):
        self.open("/leaderboard")
        card = self.page.locator('#lb-card')
        expect(card).to_be_visible()
        self.page.locator('#leaderboard-table-tools [data-search]').fill("nobody")
        expect(self.page.locator('[data-empty="leaderboard-table"]')).to_be_visible()
        expect(card).to_be_hidden()
        self.page.locator('#leaderboard-table-tools [data-search]').fill("Goose")
        expect(card).to_be_visible()
        expect(card).to_contain_text("Goose")
        self.assertFalse(self.errors)

    def test_the_family_shown_stays_through_a_change_of_the_selection(self):
        self.open("/leaderboard")
        self.page.locator('[data-family="domains"]').click()
        self.selection("axes")
        self.page.locator('[data-choose="hide_axis"][value="Travel"]').uncheck()
        self.apply()
        expect(self.page).to_have_url(re.compile("hide_axis=Travel"))
        expect(self.page.locator('[data-family="domains"]')).to_have_attribute("aria-pressed", "true")
        expect(self.page.locator('th[data-col="Shopping"]')).to_be_visible()
        self.assertFalse(self.errors)

    def test_escape_from_evidence_link_dismisses_and_returns_focus(self):
        self.open("/leaderboard")
        cell = self.page.locator('tbody tr [data-axis="Retrieval"]').first
        cell.focus()
        link = self.page.locator('#lb-evidence a').first
        expect(link).to_be_visible()
        self.page.keyboard.press("Enter")                              # Enter on a score goes into its card
        expect(link).to_be_focused()
        self.page.keyboard.press("Escape")
        expect(self.page.locator('#lb-evidence')).to_be_hidden()
        expect(cell).to_be_focused()
        # Returning normally to the trigger still opens it.
        self.page.locator('[data-family="capabilities"]').focus()
        cell.focus()
        expect(self.page.locator('#lb-evidence')).to_be_visible()
        self.assertFalse(self.errors)

    def test_tab_from_a_radar_s_point_enters_its_card_and_tab_from_the_card_leaves_it(self):
        self.stack.enter_context(patch.object(labels, "load", lambda benchmarks: {
            key: labels.check({"schema": 1, "labels": [{"axes": ["Retrieval", "Work"]}] if key == "gaia" else []},
                              [b for b in benchmarks if b["key"] == key]) for key in {b["key"] for b in benchmarks}}))
        self.open("/leaderboard")
        link = self.page.locator('#lb-evidence a').last
        for chart, axis in (("radars-domains", "Work"), ("radars-capabilities", "Retrieval")):
            point = self.page.locator(f'[data-chart="{chart}"] circle.lb-point:not(.lb-comparison)[data-axis="{axis}"]')
            point.focus()
            self.page.keyboard.press("Tab")                            # either radar's point reaches its card
            expect(link).to_be_focused()
            self.page.keyboard.press("Tab")                            # and the card's last link leaves it
            self.assertFalse(self.page.evaluate("document.getElementById('lb-evidence').contains(document.activeElement)"), chart)
            self.assertFalse(self.page.evaluate(f"document.querySelector('[data-chart=\"{chart}\"]').contains(document.activeElement)"), chart)
        self.assertFalse(self.errors)

    def test_an_axis_name_says_what_the_axis_is_and_its_node_keeps_the_evidence(self):
        self.open("/leaderboard")
        evidence = self.page.locator('#lb-evidence')
        radar = self.page.locator('[data-chart="radars-capabilities"]')
        said = labels.DEFINITIONS["Retrieval"]
        radar.locator('[data-node="pill:Retrieval"]').scroll_into_view_if_needed()
        radar.locator('[data-node="pill:Retrieval"]').hover()
        expect(evidence.locator('strong')).to_have_text('Retrieval')
        expect(evidence.locator('p')).to_have_text(said)
        radar.locator('circle.lb-point:not(.lb-comparison)[data-axis="Retrieval"]').dispatch_event('pointerover')
        expect(evidence.locator('strong')).to_have_text('Retrieval · Codex · model')
        # the strips' and the table's axis names open the same card; focus does as a hover does
        self.page.locator('[data-chart="strips-capabilities"] [data-axis-name="Retrieval"]').focus()
        expect(evidence.locator('p')).to_have_text(said)
        self.page.locator('th[data-col="Retrieval"]').hover()
        expect(evidence.locator('strong')).to_have_text('Retrieval')
        self.assertFalse(self.errors)

    def test_a_radar_s_card_opens_next_to_its_node_or_name_and_the_pointer_reaches_it(self):
        self.stack.enter_context(patch.object(labels, "load", lambda benchmarks: {
            key: labels.check({"schema": 1, "labels": [{"axes": ["Retrieval", "Work"]}] if key == "gaia" else []},
                              [b for b in benchmarks if b["key"] == key]) for key in {b["key"] for b in benchmarks}}))
        box = "e=>{const b=e.getBoundingClientRect();return {l:b.left,t:b.top,r:b.right,b:b.bottom}}"
        evidence = self.page.locator('#lb-evidence')
        radar = self.page.locator('[data-chart="radars-domains"]')
        for width, height in ((1400, 1000), (390, 844)):
            self.page.set_viewport_size({"width": width, "height": height})
            self.open("/leaderboard")
            for target, said in ((radar.locator('circle.lb-point:not(.lb-comparison)[data-axis="Work"]'), 'Work · Codex · model'),
                                 (radar.locator('[data-node="label:Work"]'), 'Work')):
                self.page.mouse.move(0, 0)
                target.scroll_into_view_if_needed()
                target.hover()
                expect(evidence.locator('strong')).to_have_text(said)
                card, near = evidence.evaluate(box), target.evaluate(box)
                self.assertTrue(card["l"] >= 0 and card["t"] >= 0 and card["r"] <= width and card["b"] <= height, (width, card))
                apart = max(card["l"] - near["r"], near["l"] - card["r"], card["t"] - near["b"], near["t"] - card["b"])
                self.assertLessEqual(apart, 16, (width, said, card, near))                 # next to what it explains
                self.page.mouse.move((card["l"] + card["r"]) / 2, (card["t"] + card["b"]) / 2, steps=8)
                self.page.wait_for_timeout(300)
                expect(evidence.locator('strong')).to_have_text(said)                      # the pointer reaches it open
            if width == 1400:                                                               # and it follows on scroll
                target.evaluate("e=>e.scrollIntoView({block:'center'})")
                target.click()
                gap = "document.getElementById('lb-evidence').getBoundingClientRect().top - document.querySelector('[data-chart=\"radars-domains\"] [data-node=\"label:Work\"]').getBoundingClientRect().bottom"
                before = self.page.evaluate(gap)
                self.page.mouse.wheel(0, 40)
                self.page.wait_for_timeout(200)
                self.page.wait_for_timeout(200)
                self.assertEqual(self.page.evaluate(gap), before)
        self.assertFalse(self.errors)

    def test_the_card_closes_on_escape_or_a_focus_elsewhere_and_follows_its_score(self):
        self.open("/leaderboard")
        evidence = self.page.locator('#lb-evidence')
        cell = self.page.locator('tbody tr [data-axis="Retrieval"]').first
        search = self.page.locator('#leaderboard-table-tools [data-search]')
        cell.hover()
        expect(evidence).to_be_visible()
        search.focus()                                                 # focus on something else closes the card
        expect(evidence).to_be_hidden()
        self.page.keyboard.press("Escape")                             # and Escape there moves no focus
        expect(search).to_be_focused()
        cell.click()                                                   # kept open by a click, closed by Escape
        self.page.keyboard.press("Escape")
        expect(evidence).to_be_hidden()
        self.page.locator('tbody tr [data-axis="Communication"]').first.hover()
        expect(evidence).to_be_visible()                               # a later hover opens it again
        cell.click()
        gap = ("document.getElementById('lb-evidence').getBoundingClientRect().top"
               " - document.querySelector('tbody tr [data-axis=\"Retrieval\"]').getBoundingClientRect().bottom")
        before = self.page.evaluate(gap)
        self.page.mouse.wheel(0, 60)
        self.page.wait_for_timeout(200)
        self.assertEqual(self.page.evaluate(gap), before)              # the card follows its score
        self.page.mouse.wheel(0, 3000)
        expect(evidence).to_be_hidden()                                # and closes once the score is out of sight
        self.page.mouse.wheel(0, -3000)
        cell.click()
        self.page.evaluate("document.querySelector('[data-family=\"domains\"]').click()")
        expect(evidence).to_be_hidden()                                # a card for a column that left goes with it
        self.page.evaluate("document.querySelector('[data-family=\"capabilities\"]').click()")
        self.page.set_viewport_size({"width": 820, "height": 900})
        cell = self.page.locator('tbody tr [data-axis="Retrieval"]').first
        cell.click()
        expect(evidence).to_be_visible()
        self.page.locator('#leaderboard-board .table-wrap').evaluate("w=>{w.scrollLeft=220}")
        expect(evidence).to_be_hidden()                                # its score went behind the pinned columns
        self.assertFalse(self.errors)

    def test_a_family_switch_drops_a_sort_that_leaves_and_menus_list_the_shown_columns(self):
        self.open('/leaderboard')
        names = self.page.locator('tbody tr:visible [data-name]')
        head = self.page.locator('th[data-col="Communication"]')
        head.click()
        self.assertLessEqual(head.evaluate("th=>th.scrollWidth-th.clientWidth"), 0)   # a sorted name and its arrow are whole
        head.click()                                                   # ascending: Goose before Codex
        expect(names.first).to_have_text('Goose · model')
        self.page.locator('[data-family="domains"]').click()
        expect(self.page.locator('th[data-sorted]')).to_have_count(0)
        expect(names.first).to_have_text('Codex · model')              # no domain is labelled here: the names' order
        self.page.locator('[data-tools-btn="sort"]').click()
        listed = [t.strip() for t in self.page.locator('[data-tools="sort"] fieldset').first.locator('label:visible').all_inner_texts()]
        # the columns the table shows, and columns only: a domain with no shared task keeps its column
        self.assertEqual(listed, ['Default', '#', 'Setup', 'Overall', 'Mean score', 'pass^3', 'Travel', 'Dining', 'Shopping', 'Finance', 'Health', 'Home', 'Work', 'Mathematics', 'Natural sciences', 'Telecommunications', 'Software engineering',
                                  'Steps', 'Time', 'Tool calls', 'Cost'])
        # Columns lists the shown family's axes and never the other's
        columns = lambda: {t.strip() for t in self.page.locator('[data-tools="columns"] label:visible').all_inner_texts()}
        capabilities, domains = (set(labels.FAMILIES[family]) for family in ("capabilities", "domains"))
        self.page.keyboard.press("Escape")
        self.page.locator('[data-tools-btn="columns"]').click()
        self.assertEqual((columns() & capabilities, columns() & domains), (set(), domains))
        self.page.keyboard.press("Escape")
        self.page.locator('[data-family="capabilities"]').click()
        expect(self.page.locator('th[data-col="Retrieval"]')).to_be_visible()
        self.page.locator('[data-tools-btn="columns"]').click()
        self.assertEqual((columns() & capabilities, columns() & domains), (capabilities, set()))
        self.page.keyboard.press("Escape")
        self.page.locator('[data-family="domains"]').click()
        expect(self.page.locator('th[data-col="Travel"]')).to_be_visible()
        self.page.locator('[data-tools-btn="sort"]').click()
        # Default is the shown family's ranking, whatever the page first came in
        self.page.locator('[data-tools="sort"] input[value="agent"]').check()
        self.page.locator('[data-tools="sort"] input[data-sort-dir][value="desc"]').check()
        expect(names.first).not_to_have_text('Codex · model')
        self.page.locator('[data-tools="sort"] input[data-sort-col][value=""]').check()
        expect(names.first).to_have_text('Codex · model')
        self.assertFalse(self.errors)

    def test_an_empty_axis_says_0_shared_and_every_task_is_never_ranked(self):
        self.open('/leaderboard')
        memory = self.page.locator('th[data-col="Memory"]')
        expect(memory).to_have_text(re.compile(r'Memory\s*0 shared'))        # no shared task: its column stays, with no rate
        first = self.page.locator('tbody tr:visible').first
        expect(first.locator('td[data-col="Memory"]')).to_have_text('0 shared')
        expect(first.locator('td[data-col="Memory"] [data-axis]')).to_have_count(0)
        expect(self.page.locator('th[data-col="Retrieval"]')).to_have_text(re.compile(r'Retrieval\s*2 shared'))
        self.assertEqual([t.strip() for t in self.page.locator('tbody tr:visible [data-col="rank"]').all_inner_texts()][:2], ["1", "2"])
        expect(self.page.locator('#lb-card')).to_contain_text('Best against the field')
        # every task: each row over its own tasks, so no N in a head, no rank, no medal and nothing against the field
        self.page.locator('#lb-scoring-open').click()
        self.page.locator('[data-set="tasks"][value="every"]').click()
        self.apply()
        self.assertIn("tasks=every", self.page.url)
        self.assertNotIn("#", self.page.url)
        expect(self.page.locator('th[data-col="Retrieval"]')).to_have_text('Retrieval')
        self.assertEqual({t.strip() for t in self.page.locator('tbody tr:visible [data-col="rank"]').all_inner_texts()}, {""})
        expect(self.page.locator('tbody tr:visible').first.locator('td[data-col="Retrieval"]')).to_contain_text('2 tasks')
        expect(self.page.locator('#lb-card .lb-figure .muted')).to_have_text('not comparable')
        expect(self.page.locator('#lb-card')).not_to_contain_text('against the field')
        self.assertFalse(self.errors)

    def test_the_selection_and_the_unchecked_mode_are_in_the_address(self):
        self.open('/leaderboard')
        self.assertIn("unchecked=omit", self.page.url)                    # the default, written without a second request
        expect(self.page.locator('#leaderboard-table-tools [data-dropdown]')).to_have_count(0)   # the selection is Scoring's
        self.page.locator('#lb-scoring-open').click()
        self.page.locator('#lb-scoring [data-measure="mean_score"]').click()
        self.assertNotIn("measure=mean_score", self.page.url)              # a draft until Apply, like the rest
        self.selection("runs")
        self.page.locator('#lb-runs-tools [data-dropdown]').first.click()
        self.page.keyboard.press("Escape")                                # closes the menu, not Scoring
        expect(self.page.locator('#lb-runs-tools .menu').first).to_be_hidden()
        expect(self.page.locator('#lb-scoring')).to_be_visible()
        self.selection("axes")
        self.page.locator('[data-choose="hide_axis"][value="Retrieval"]').uncheck()
        self.apply()
        self.assertIn("hide_axis=Retrieval", self.page.url)
        self.assertIn("measure=mean_score", self.page.url)
        expect(self.page.locator('th[data-col="Retrieval"]')).to_have_count(0)
        expect(self.page.locator('th[data-col="Communication"]')).to_be_visible()
        self.page.locator('#lb-scoring-open').click()
        self.page.locator('[data-set="unchecked"][value="include"]').click()
        self.apply()
        self.assertIn("unchecked=include", self.page.url)
        self.assertIn("hide_axis=Retrieval", self.page.url)               # one choice keeps the others
        self.assertIn("measure=mean_score", self.page.url)
        expect(self.page.locator('[data-measure="mean_score"]')).to_have_attribute("aria-pressed", "true")
        expect(self.page.locator('[data-measure-name]').first).to_have_text("Mean score")
        expect(self.page.locator('[data-set="unchecked"][value="include"]')).to_have_attribute("aria-pressed", "true")
        never = self.page.locator('#leaderboard-table tbody tr', has_text="DigitalMate")
        expect(never).to_have_count(0)                                    # an agent never run is hidden, as on the charts
        self.page.locator('#lb-scoring-open').click()
        self.page.locator('[data-set="never_run"][value="show"]').click()
        self.apply()
        self.assertIn("never_run=show", self.page.url)
        self.assertIn("hide_axis=Retrieval", self.page.url)
        expect(never).to_have_count(1)
        self.page.locator('#lb-scoring-open').click()                     # Cancel drops a measure; Apply shows it alone
        self.page.locator('#lb-scoring [data-measure="resolved"]').click()
        self.page.locator('#lb-scoring [data-scoring-close]').first.click()
        expect(self.page.locator('[data-measure-name]').first).to_have_text("Mean score")
        self.page.locator('#lb-scoring-open').click()
        expect(self.page.locator('[data-measure="mean_score"]')).to_have_attribute("aria-pressed", "true")
        self.page.locator('#lb-scoring [data-measure="resolved"]').click()
        self.page.locator('#lb-scoring-apply').click()                    # nothing to read: no request, no reload
        expect(self.page.locator('#lb-scoring')).to_be_hidden()
        expect(self.page.locator('[data-measure-name]').first).to_have_text("Resolved")
        self.assertNotIn("measure=", self.page.url)
        self.assertFalse(self.errors)

    def test_columns_hide_an_axis_from_view_and_scoring_leaves_it_out(self):
        self.open('/leaderboard')
        overall = lambda: self.page.locator('tbody tr td[data-col="overall"]').all_inner_texts()
        shown, gaia = overall(), ("Retrieval", "Communication")          # GAIA's two axes
        # Columns only hides from view: Overall, the ranks and the address stay
        self.page.locator('[data-tools-btn="columns"]').click()
        for axis in gaia:
            self.page.locator(f'[data-tools="columns"] input[data-col="{axis}"]').uncheck()
            expect(self.page.locator(f'th[data-col="{axis}"]')).to_be_hidden()
        self.page.keyboard.press("Escape")
        self.page.wait_for_load_state("networkidle")
        self.assertNotIn("_axis", self.page.url)
        self.assertEqual(overall(), shown)
        # Scoring's Axes decides what counts: left out there, an axis leaves Overall
        self.selection("axes")
        for axis in gaia:
            self.page.locator(f'[data-choose="hide_axis"][value="{axis}"]').uncheck()
        self.apply()
        for axis in gaia:
            expect(self.page).to_have_url(re.compile(f"hide_axis={axis}"))
        self.assertNotEqual(overall(), shown)
        self.assertFalse(self.errors)

    def test_scoring_saves_the_function_and_its_weights_on_apply(self):
        self.open('/leaderboard')
        scoring, apply = self.page.locator('#lb-scoring'), self.page.locator('#lb-scoring-apply')
        self.page.locator('#lb-scoring-open').click()
        scoring.locator('h2').click()                                     # a click inside keeps it open
        expect(scoring).to_be_visible()
        self.page.mouse.click(5, 5)                                       # one on the backdrop closes it
        expect(scoring).to_be_hidden()
        self.page.locator('#lb-scoring-open').click()
        matrix, counts, vector = (self.page.locator(f'[data-function="{name}"]') for name in ("matrix", "counts", "vector"))
        posts = []
        self.page.on("request", lambda r: posts.append(r.post_data) if r.method == "POST" else None)
        # back to the board's function: nothing to apply
        matrix.click()
        expect(self.page.locator('#lb-weights')).to_be_visible()
        expect(apply).to_be_enabled()
        counts.click()
        expect(self.page.locator('#lb-weights')).to_be_hidden()           # no weight under Counts
        expect(apply).to_be_disabled()
        # the vector: one row, a cell an axis, each 1 at first
        vector.click()
        expect(self.page.locator('#lb-weights tbody tr')).to_have_count(1)
        axis = self.page.locator('#lb-weights input[data-cell="Retrieval"]')
        expect(axis).to_have_value("1")
        axis.fill("2")
        self.apply(navigates=False)
        self.assertEqual(posts, ['[{"function":"vector"},{"axis":{"axis":"Retrieval","weight":2}}]'])
        self.assertEqual((weighting.load()["function"], weighting.load()["vector"], weighting.load()["weights"]), ("vector", {"Retrieval": 2}, {}))
        expect(self.page.locator('#lb-weights-on')).to_have_text("Overall: the weighted average of the axes")
        self.page.locator('#lb-scoring-open').click()
        matrix.click()
        cell = self.page.get_by_label("GAIA Retrieval")
        expect(cell).to_have_value("1")
        cell.fill("1.2")
        self.apply(navigates=False)
        self.assertEqual((weighting.load()["weights"], weighting.load()["vector"]), ({"gaia": {"Retrieval": 1.2}}, {"Retrieval": 2}))
        expect(self.page.locator('#lb-weights-on')).to_have_text("Overall: the average of the weighted axes")
        # what is no number changes nothing, and the field says so
        self.page.locator('#lb-scoring-open').click()
        cell.press("Control+a")
        cell.press_sequentially("1e")
        cell.press("Tab")
        self.assertTrue(cell.evaluate("e=>e.validity.badInput"))
        expect(apply).to_be_disabled()
        # Normalize and Reset are drafts too; emptied, a cell is 1 again
        self.page.locator('[data-weights-do="reset"]').click()
        expect(cell).to_have_value("1")
        cell.fill("3")
        cell.fill("")
        cell.press("Tab")
        expect(cell).to_have_value("1")
        self.apply(navigates=False)
        self.assertEqual(weighting.load()["weights"], {})
        self.assertEqual(len(posts), 3)
        self.assertFalse(self.errors)

    def test_scoring_is_a_draft_until_apply_which_saves_once_and_opens_one_board(self):
        weighting.change(function="matrix")
        self.open('/leaderboard')
        scoring, apply = self.page.locator('#lb-scoring'), self.page.locator('#lb-scoring-apply')
        cell = lambda axis: self.page.get_by_label(f"GAIA {axis}")
        self.page.locator('#lb-scoring-open').click()
        expect(apply).to_be_disabled()
        del self.asked[:]
        # Escape drops the draft
        cell("Retrieval").fill("4")
        self.selection("axes")
        self.page.locator('[data-choose="hide_axis"][value="Travel"]').uncheck()
        self.page.keyboard.press("Escape")
        expect(scoring).to_be_hidden()
        self.page.locator('#lb-scoring-open').click()
        expect(cell("Retrieval")).to_have_value("1")
        expect(self.page.locator('[data-choose="hide_axis"][value="Travel"]')).to_be_checked()
        expect(apply).to_be_disabled()
        # the notes follow the draft
        cell("Retrieval").fill("0")
        expect(self.page.locator('#lb-weights [data-note="zero"]')).to_have_text("Not scored: Retrieval. The weights sum to 0.")
        for axis, weight in (("Retrieval", "2"), ("Communication", "3")):
            cell(axis).fill(weight)
            cell(axis).press("Enter")
        expect(self.page.locator('#lb-weights [data-note="zero"]')).to_be_hidden()
        self.page.locator('[data-set="tasks"][value="every"]').click()
        self.page.locator('[data-choose="hide_axis"][value="Travel"]').uncheck()
        self.page.wait_for_timeout(300)
        self.assertEqual([p for p in self.asked if not p.startswith("/static/")], [])
        # one Apply: one save, then one board
        self.apply()
        self.assertEqual([p for p in self.asked if p in ("/leaderboard/weights", "/leaderboard", "/api/leaderboard")], ["/leaderboard/weights", "/leaderboard"])
        self.assertEqual(weighting.load()["weights"], {"gaia": {"Retrieval": 2, "Communication": 3}})
        self.assertIn("tasks=every", self.page.url)
        self.assertIn("hide_axis=Travel", self.page.url)
        self.assertFalse(self.errors)

    def test_a_refused_apply_saves_nothing_and_opens_no_board(self):
        weighting.change(function="vector")
        self.open('/leaderboard')
        self.page.locator('#lb-scoring-open').click()
        held = []
        self.page.route("**/leaderboard/weights*", lambda route: held.append(route))
        cell = lambda axis: self.page.locator(f'#lb-weights input[data-cell="{axis}"]')
        cell("Retrieval").fill("5")
        self.selection("axes")
        box = self.page.locator('[data-choose="hide_axis"][value="Retrieval"]')
        box.uncheck()
        self.page.locator('#lb-scoring-apply').click()
        expect(self.page.locator('#lb-scoring')).to_be_hidden()
        expect(self.page.locator('main[aria-busy="true"]')).to_have_count(1)     # the board says it is loading
        held[0].abort()
        expect(self.page.locator('.toast.bad')).to_have_text(re.compile("Weights not saved."))
        expect(self.page.locator('main[aria-busy]')).to_have_count(0)
        self.assertNotIn("hide_axis", self.page.url)
        self.assertEqual(weighting.load()["vector"], {})
        self.page.locator('#lb-scoring-open').click()
        expect(cell("Retrieval")).to_have_value("1")
        expect(box).to_be_checked()
        self.assertFalse(self.errors)

    def test_a_change_of_one_selection_leaves_the_agents_counted_as_the_address_has_them(self):
        # Codex ran GAIA alone, Retrieval; Goose τ³-bench alone, Shopping: no task is shared
        own = {"benchmark": "tau3-bench", "benchmark_version": definitions.version_identity(definitions.get("benchmark", "tau3-bench"))}
        bank = job([trial("tau3-bench/x", "resolved", unit="x", trial_name="bank-x", **own)], dataset="banking_knowledge", agent="goose", job_id="bank")
        bank.identity = dict(own, agent="goose", agent_version=definitions.get("agent", "goose")["_version"])
        self.jobs[:] = [self.run_of("codex", 1, 1), bank]
        self.stack.enter_context(patch.object(labels, "load", lambda benchmarks: {
            key: labels.check({"schema": 1, "labels": [{"axes": [axis]}] if axis else []}, [b for b in benchmarks if b["key"] == key])
            for key in {b["key"] for b in benchmarks} for axis in [{"gaia": "Retrieval", "tau3-bench": "Shopping"}.get(key)]}))
        self.open('/leaderboard')
        retrieval = self.page.locator('th[data-col="Retrieval"]')
        expect(retrieval).to_contain_text("0 shared")
        def tick(tab, box, on):
            self.selection(tab)
            self.page.locator(box).set_checked(on)
            self.apply()
        tick("axes", '[data-choose="hide_axis"][value="Shopping"]', False)
        expect(self.page).to_have_url(re.compile("hide_axis=Shopping"))
        expect(retrieval).to_contain_text("1 shared")                    # Goose has no task of a shown axis left
        tick("axes", '[data-choose="hide_axis"][value="Shopping"]', True)
        self.assertNotIn("row=", self.page.url)                           # nobody was named, nobody is
        expect(retrieval).to_contain_text("0 shared")
        # and one left out stays out when its only run is hidden, then shown again
        goose = self.page.locator('#leaderboard-table tbody tr', has_text="Goose").get_attribute("data-key")
        tick("agents", f'[data-choose="row"][value="{goose}"]', False)
        self.assertEqual((self.page.url.count("row="), f"row={goose}" in self.page.url), (1, False))
        tick("runs", '[data-choose="hide_run"][value="bank"]', False)
        tick("runs", '[data-choose="hide_run"][value="bank"]', True)
        self.assertEqual((self.page.url.count("row="), f"row={goose}" in self.page.url, "hide_run" in self.page.url), (1, False, False))
        expect(retrieval).to_contain_text("1 shared")
        self.assertFalse(self.errors)

    def test_the_header_box_ticks_or_clears_every_run_shown(self):
        self.open('/leaderboard')
        self.selection("runs")
        runs, tab = self.page.locator('#lb-runs'), self.page.locator('#lb-tab-runs')
        expect(tab).to_have_text("Runs 2 of 2")
        self.page.locator('#lb-runs-tools [data-dropdown]').first.click()      # Agent
        self.page.locator('#lb-runs-tools [data-filter-menu="agent"] [data-none]').click()
        self.page.locator('#lb-runs-tools [data-filter-menu="agent"] label', has_text="Goose").click()
        self.page.keyboard.press("Escape")
        expect(runs.locator('tbody tr:visible')).to_have_count(1)
        runs.locator('[data-check-all]').click()
        expect(tab).to_have_text("Runs 1 of 2")
        self.apply()
        expect(self.page).to_have_url(re.compile("hide_run=goose"))
        self.assertNotIn("hide_run=codex", self.page.url)
        self.selection("runs")
        expect(tab).to_have_text("Runs 1 of 2")
        # a search narrows the rows the header box changes
        self.page.locator('#lb-runs-tools [data-search]').fill("codex")
        expect(runs.locator('[data-check-all]')).to_be_checked()
        runs.locator('[data-check-all]').click()
        self.apply()
        expect(self.page).to_have_url(re.compile("hide_run=codex"))
        self.assertIn("hide_run=goose", self.page.url)
        self.assertFalse(self.errors)

    def test_a_row_is_an_agent_its_version_and_its_model_and_measures_round_as_they_read(self):
        runs = []
        for name, agent, model, backend, passed, seconds, cost in (("a", "codex", "gpt-a", "", 2, 119.6, .004), ("b", "codex", "gpt-b", "", 1, 40, 1),
                                                                    ("d", "codex", "gpt-a", "docker", 0, 40, 1), ("g", "goose", "", "", 1, 40, 1)):
            r = self.run_of(agent, passed, 2, name, dur_agent=seconds, cost_usd=cost)
            if model:
                r.identity["model"] = model
            if backend:
                r.identity["backend"] = backend
            runs.append(r)
        self.jobs[:] = runs
        self.open('/leaderboard?never_run=show')
        options = self.page.locator('[data-agent-select]').first.locator('option').all_inner_texts()
        self.assertEqual(len(options), len(set(options)))               # no two rows read the same
        self.assertEqual([o for o in options if o.startswith('Codex')], ['Codex · gpt-a', 'Codex · gpt-b'])   # whatever backend its runs had
        first = self.page.locator('tbody tr:visible').first
        self.assertEqual((first.locator('[data-col="time"]').inner_text(), first.locator('[data-col="cost"]').inner_text()), ('2m 00s', '$0.0040'))
        versus = self.page.locator('[data-vs-select]').first.locator('option').all_inner_texts()
        self.assertNotIn('Codex · gpt-a', versus)                       # the chosen agent is not its own comparison
        self.assertIn('Codex · gpt-b', versus)
        search = self.page.locator('#leaderboard-table-tools [data-search]')
        search.fill('gpt-b')                                            # a row is found by what its name shows
        expect(self.page.locator('tbody tr:visible')).to_have_count(1)
        search.fill('')
        dot = self.page.locator('[data-chart="strips-capabilities"] i[data-select]:not(.lb-me)').first
        chosen = dot.get_attribute('aria-label')
        dot.focus()
        self.page.keyboard.press('Enter')                               # a strip's dot answers the keyboard
        expect(self.page.locator('[data-chart="strips-capabilities"] i.lb-me').first).to_have_attribute('aria-label', chosen)
        expect(self.page.locator('[data-chart="strips-capabilities"] i.lb-me').first).to_be_focused()   # and keeps the focus
        inside = "() => !!document.activeElement.closest('[data-chart=\"strips-capabilities\"]')"
        self.page.keyboard.press('Tab')                                 # a chart is one Tab stop, redrawn or not
        self.assertFalse(self.page.evaluate(inside))
        self.page.keyboard.press('Shift+Tab')                           # back to the mark it left from
        expect(self.page.locator('[data-chart="strips-capabilities"] i.lb-me').first).to_be_focused()
        self.page.keyboard.press('Home')                                # its marks are the arrow keys'
        expect(self.page.locator('[data-chart="strips-capabilities"] .lb-axis-name').first).to_be_focused()
        self.page.keyboard.press('ArrowDown')
        expect(self.page.locator('[data-chart="strips-capabilities"] .lb-axis-name').nth(1)).to_be_focused()
        # choosing a row that has no score shows that row in the pickers too
        self.page.locator('#leaderboard-table tbody tr', has_text='DigitalMate').locator('.lb-agent').click()
        expect(self.page.locator('#lb-card h2')).to_have_text('DigitalMate')
        expect(self.page.locator('[data-agent-select]').first.locator('xpath=following-sibling::button[1]')).to_have_text('DigitalMate')
        # a filter that leaves no scored agent: the card follows the board, to an agent still on it
        self.page.locator('tbody tr:visible').first.locator('.lb-agent').click()
        self.page.evaluate("document.querySelectorAll('[data-filter-menu=\"status\"] input').forEach(box=>{if(box.dataset.value!=='no-run'){box.checked=false;box.dispatchEvent(new Event('change',{bubbles:true}));}})")
        shown = self.page.locator('tbody tr:visible [data-name]').first.inner_text()
        expect(self.page.locator('#lb-card h2')).to_have_text(shown)
        expect(self.page.locator('#lb-card .lb-figure .muted')).to_have_text('not ranked')
        self.assertFalse(self.errors)

    def test_logo_keyboard_selection_keeps_node_focus_and_morphs_radar(self):
        self.open("/leaderboard")
        self.page.locator('[data-chart="radars-capabilities"]').scroll_into_view_if_needed()
        self.page.wait_for_timeout(700)  # settle the first visibility animation
        self.page.evaluate("window.oldRadar=document.querySelector('[data-chart=\"radars-capabilities\"] svg')")
        point = self.page.locator('#lb-scatter g[data-select][aria-label="Goose · model"]')
        point.focus()
        self.page.evaluate("window.oldPoint=document.activeElement")
        self.page.keyboard.press("Enter")
        expect(self.page.locator('#lb-card h2')).to_have_text('Goose · model')
        self.assertTrue(self.page.evaluate("oldPoint.isConnected && document.activeElement===oldPoint && oldRadar===document.querySelector('[data-chart=\"radars-capabilities\"] svg')"))
        self.assertGreater(self.page.evaluate("document.querySelector('[data-chart=\"radars-capabilities\"]').getAnimations({subtree:true}).length"), 0)
        self.assertFalse(self.errors)

    def test_a_scatter_name_without_room_waits_for_hover_or_focus(self):
        agents = [r["agent"] for r in service.document([], never_run="show")["rows"]]
        self.jobs[:] = [self.run_of(agent, 5 + i % 2, 10, dur_agent=60 + i) for i, agent in enumerate(agents)]
        self.open('/leaderboard')
        shown = """() => [...document.querySelectorAll('#lb-scatter g[data-select]')].map(g => {
            const box = e => e.getBoundingClientRect(), names = [...g.querySelectorAll('.lb-name, .lb-version')].filter(t => getComputedStyle(t).visibility === 'visible').map(box);
            return {mark: box(g.querySelector('[data-node="tile"]')), names}; })"""
        hit = lambda a, b: a["left"] < b["right"] and b["left"] < a["right"] and a["top"] < b["bottom"] and b["top"] < a["bottom"]
        points = self.page.evaluate(shown)
        self.assertGreater(len(points), 10)
        named = [p for p in points if p["names"]]
        self.assertLess(len(named), len(points))                        # crowded: some marks go unnamed
        for p in named:
            for q in points:
                if q is not p:
                    self.assertFalse(any(hit(n, q["mark"]) or any(hit(n, m) for m in q["names"]) for n in p["names"]))
        spare = self.page.locator('#lb-scatter g.lb-spare').first
        spare.locator('[data-node="tile"]').hover(force=True)
        expect(spare.locator('.lb-name')).to_be_visible()
        self.page.mouse.move(0, 0)
        self.page.keyboard.press('Shift')                               # the keyboard's focus names it too
        spare.focus()
        expect(spare.locator('.lb-name')).to_be_visible()
        self.assertFalse(self.errors)

    def test_best_compares_each_axis_with_the_highest_agent_shown(self):
        self.jobs.append(self.run_of("opencode", 0, 2))
        self.open("/leaderboard")
        self.choose('#leaderboard-radars [data-agent-select]', 1)
        self.choose('#leaderboard-radars [data-vs-select]', 1)
        expect(self.page.locator('#leaderboard-radars [data-vs-select]')).to_have_value('best')
        dots = self.page.locator('[data-chart="strips-capabilities"] .lb-srow', has=self.page.locator('[data-axis="Retrieval"]')).locator('i[data-select]')
        shown = [re.match(r'(.*) (\d+)%$', label).groups() for label in dots.evaluate_all('ds=>ds.map(d=>d.getAttribute("aria-label"))')]
        best = max(int(v) for _, v in shown)
        holders = ', '.join(name for name, v in shown if int(v) == best)
        line = f'Best {best}%: {holders}'
        evidence = self.page.locator('#lb-evidence')
        radar = self.page.locator('[data-chart="radars-capabilities"]')
        radar.locator('circle.lb-comparison[data-axis="Retrieval"]').dispatch_event('pointerover')
        expect(evidence.locator('strong')).to_have_text('Retrieval · Best')
        expect(evidence).to_contain_text(line)
        radar.locator('circle.lb-point:not(.lb-comparison)[data-axis="Retrieval"]').dispatch_event('pointerover')
        expect(evidence).to_contain_text(line)
        self.assertFalse(self.errors)

    def test_a_strip_draws_average_best_or_an_agent_alike(self):
        self.jobs.append(self.run_of("opencode", 0, 2))
        self.open("/leaderboard")
        strips = self.page.locator('[data-chart="strips-capabilities"]')
        retrieval = strips.locator('.lb-srow', has=self.page.locator('[data-axis="Retrieval"]'))
        for index, name in ((0, 'Average'), (1, 'Best'), (2, None)):
            self.choose('#leaderboard-strips [data-vs-select]', index)
            name = name or self.page.locator('#leaderboard-strips [data-vs-select] option').nth(index).inner_text()
            marker = retrieval.locator('.lb-track em')
            expect(marker).to_have_attribute('title', re.compile(rf'^{re.escape(name)} \d+%$'))
            expect(retrieval.locator('.lb-sval small')).to_have_text(marker.get_attribute('title').rsplit(' ', 1)[1])
            expect(strips.locator('.lb-track u')).to_have_count(0)     # no other average tick
        self.assertFalse(self.errors)

    def test_an_average_node_inside_the_agent_s_area_opens_its_card(self):
        self.stack.enter_context(patch.object(labels, "load", lambda benchmarks: {
            key: labels.check({"schema": 1, "labels": [{"axes": ["Retrieval", "Closed-book knowledge", "Communication"]}] if key == "gaia" else []},
                              [b for b in benchmarks if b["key"] == key]) for key in {b["key"] for b in benchmarks}}))
        self.open("/leaderboard")
        expect(self.page.locator('#leaderboard-radars [data-vs-select]')).to_have_value('average')
        radar = self.page.locator('[data-chart="radars-capabilities"]')
        node = radar.locator('circle.lb-comparison[data-axis="Closed-book knowledge"]')
        node.scroll_into_view_if_needed()
        self.page.wait_for_timeout(600)                                 # the radar's reveal settles
        # Codex 100%, the Average 75%: the node lies inside Codex's filled area
        at = node.evaluate("e=>{const b=e.getBoundingClientRect();return {x:b.left+b.width/2,y:b.top+b.height/2}}")
        self.page.mouse.move(0, 0)
        self.page.mouse.move(at["x"], at["y"], steps=4)
        expect(self.page.locator('#lb-evidence strong')).to_have_text('Closed-book knowledge · Average')
        self.assertFalse(self.errors)

    def test_a_phone_scrolls_the_table_not_the_page(self):
        for width in (360, 390):
            self.page.set_viewport_size({"width": width, "height": 900})
            self.open('/leaderboard')
            wrap = self.page.locator('.table-wrap').first
            self.assertGreater(wrap.evaluate("w=>w.scrollWidth-w.clientWidth"), 0)
            self.assertEqual(self.page.evaluate("document.documentElement.scrollWidth-document.documentElement.clientWidth"), 0)
            # Overall is whole before any sideways scroll, and no name is cut
            self.assertLessEqual(self.page.locator('tbody td[data-col="overall"]').first.evaluate("o=>o.getBoundingClientRect().right-o.closest('.table-wrap').getBoundingClientRect().right"), .5, width)
            self.assertEqual(self.page.locator('.lb-who b').evaluate_all("n=>n.filter(b=>b.scrollWidth>b.clientWidth+1).length"), 0, width)
        # the Agent header's sort arrow sits in its header, unpinned as it is
        head = self.page.locator('#leaderboard-table th[data-col="agent"]')
        head.click()
        self.assertLess(head.evaluate("th=>parseFloat(getComputedStyle(th,'::after').top)"), head.evaluate("th=>th.offsetHeight"))
        # only # stays pinned: Agent scrolls away with the scores
        self.assertEqual([self.page.locator(f'tbody td[data-col="{col}"]').first.evaluate("c=>getComputedStyle(c).position") for col in ("rank", "agent")], ["sticky", "relative"])
        self.assertFalse(self.errors)

    def test_an_agent_chosen_outside_the_table_brings_its_row_s_page(self):
        agents = [r["agent"] for r in service.document([], never_run="show")["rows"]][:6]
        runs = [self.run_of(agent, passed, 10) for agent, passed in zip(agents, (10, 9, 8, 7, 6, 5))]
        self.jobs[:] = runs
        self.open('/leaderboard')
        self.choose('[data-pager="leaderboard-table"] [data-per]', 0)       # five rows a page: the sixth agent is on the second
        note = self.page.locator('[data-pager="leaderboard-table"] [data-note]')
        expect(note).to_have_text(re.compile(r'^1–5 of \d+$'))
        total = int(note.inner_text().rsplit(' ', 1)[1])                   # every agent the board lists
        sixth = self.page.locator('tbody tr[data-sort-group="0"]').nth(5)
        expect(sixth).to_be_hidden()
        key = sixth.get_attribute('data-key')
        self.page.evaluate("key=>{const s=document.querySelector('[data-agent-select]');s.value=key;s.dispatchEvent(new Event('change'));}", key)
        expect(note).to_have_text(f'6–{min(total, 10)} of {total}')        # the table turned to its page
        expect(sixth).to_be_visible()
        expect(sixth).to_have_class(re.compile(r'\blb-sel\b'))
        expect(sixth.locator('.lb-agent')).to_have_attribute('aria-pressed', 'true')     # the selection is said, not only shown
        expect(self.page.locator('.lb-agent[aria-pressed="true"]')).to_have_count(1)
        name = sixth.locator('[data-name]').inner_text()
        expect(self.page.get_by_role('article', name=name)).not_to_have_attribute('aria-live', 'polite')   # redrawn too often to be read
        expect(self.page.get_by_role('status').filter(has_text=name)).to_have_count(1)                       # the choice, said once
        chip = sixth.locator('.lb-chip').first
        self.assertEqual(chip.get_attribute('aria-label'), f"{name}, {chip.get_attribute('data-axis')} {chip.inner_text()}")
        self.assertFalse(self.errors)

    def test_medals_for_the_first_four_ranks_then_plain_numbers(self):
        agents = [r["agent"] for r in service.document([], never_run="show")["rows"]][:6]
        runs = [self.run_of(agent, passed, 10) for agent, passed in zip(agents, (9, 9, 8, 7, 6, 5))]    # a tie for 1st, then 3, 4, 5, 6
        self.jobs[:] = runs
        self.open('/leaderboard')
        ranked = self.page.locator('tbody tr[data-sort-group="0"]')
        expect(ranked).to_have_count(6)
        cells = ranked.locator('[data-col="rank"]')
        self.assertEqual([t.strip() for t in cells.all_inner_texts()], ["1", "1", "3", "4", "5", "6"])
        medals = cells.locator('.lb-medal')
        self.assertEqual(medals.evaluate_all("e=>e.map(m=>m.getAttribute('aria-label'))"),
                         ["Rank 1, gold", "Rank 1, gold", "Rank 3, bronze", "Rank 4, chocolate"])
        self.assertEqual(self.page.get_by_role('img', name='Rank 4, chocolate').count(), 1)
        self.assertFalse(self.errors)

    def test_keyboard_focus_rings_a_card_a_sticky_header_and_a_strip_dot_in_the_accent(self):
        ring = """(e, pseudo) => { const s = getComputedStyle(e, pseudo), probe = document.createElement('i');
            probe.style.color = 'var(--accent)'; document.body.append(probe);
            const accent = getComputedStyle(probe).color; probe.remove();
            return [document.activeElement === e && e.matches(':focus-visible'), s.outlineStyle, s.outlineWidth, s.outlineColor === accent]; }"""
        for path, selector, pseudo in (('/benchmarks', '.bench-card .card-link', '::after'),
                                       ('/leaderboard', '.grid.sortable thead th.sticky-col.sticky-edge', None),
                                       ('/leaderboard', '.lb-track i', None)):
            for theme, palette in (('light', 'charcoal'), ('dark', 'midnight')):
                with self.subTest(path=path, theme=theme):
                    self.open(path)
                    self.page.evaluate("([t, p]) => Object.assign(document.documentElement.dataset, {theme: t, palette: p})", [theme, palette])
                    target = self.page.locator(selector).first
                    target.focus()
                    self.page.keyboard.press('Shift+Tab')
                    self.page.keyboard.press('Tab')     # reached from the keyboard, so :focus-visible
                    self.assertEqual(target.evaluate(ring, pseudo), [True, 'solid', '2px', True])
        self.assertFalse(self.errors)


if __name__ == '__main__':
    unittest.main()
