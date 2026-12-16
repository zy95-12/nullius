"""The Runs search and outcome, and the Benchmarks search, kept in the address through Chromium and the Flask routes.

Run with app/ui_tests/browser/requirements.txt and app/requirements.txt.
"""
import os
from pathlib import Path
import re
import sys
import tempfile
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from playwright.sync_api import sync_playwright, expect
from ui_tests import test_controls_apart


class SearchInAddress(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.playwright = sync_playwright().start()
        options = {"executable_path": os.environ["NULLIUS_TEST_CHROMIUM"]} if os.environ.get("NULLIUS_TEST_CHROMIUM") else {}
        cls.browser = cls.playwright.chromium.launch(**options)
        test_controls_apart.ControlsApart.setUpClass()

    @classmethod
    def tearDownClass(cls):
        test_controls_apart.ControlsApart.tearDownClass()
        cls.browser.close()
        cls.playwright.stop()

    def setUp(self):
        self.home = tempfile.TemporaryDirectory()
        self.addCleanup(self.home.cleanup)
        env = patch.dict(os.environ, NULLIUS_HOME=self.home.name)
        env.start()
        self.addCleanup(env.stop)
        self.fixture = test_controls_apart.ControlsApart()   # one agent run and its nop and oracle
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        context = self.browser.new_context(viewport={'width': 1280, 'height': 900})
        self.addCleanup(context.close)
        self.page = context.new_page()
        def route(r):
            u = urlsplit(r.request.url)
            if u.hostname != 'localhost':
                r.abort()
                return
            response = self.fixture.client.open(u.path + ('?' + u.query if u.query else ''), method=r.request.method,
                data=r.request.post_data, headers=dict(r.request.headers))
            try:
                headers = dict(response.headers)
                headers.pop('Content-Length', None)
                r.fulfill(status=response.status_code, headers=headers, body=response.get_data())
            finally:
                response.close()
        self.page.route('**/*', route)
        self.page.add_init_script("localStorage.setItem('nullius-onboarding', JSON.stringify({asked:true,dismissed:true}))")
        self.page.set_default_timeout(5000)

    def query(self):
        return parse_qs(urlsplit(self.page.url).query)

    def kept(self, search, term, items, link, query, more=lambda: None):
        """`term` typed and `more` done, then a reload, then a link opened and Back: the search, the items shown and
        the address's `query` stay; typing made no history entry; the search emptied leaves no parameter."""
        page = self.page
        entries = page.evaluate('history.length')
        page.locator(search).press_sequentially(term)
        more()
        self.assertEqual((self.query(), page.evaluate('history.length')), (query, entries))
        shown = lambda: page.evaluate('s => [...document.querySelectorAll(s)].filter(e => !e.hidden).length', items)
        n = shown()
        for leave in ('reload', 'Back'):
            with self.subTest(leave=leave):
                if leave == 'reload':
                    page.reload()
                else:
                    page.locator(link).first.click()
                    page.wait_for_load_state()
                    page.go_back()
                expect(page.locator(search)).to_have_value(term)
                self.assertEqual((self.query(), shown()), (query, n))
        page.locator(search).fill('')
        self.assertNotIn('q', self.query())

    def test_runs_keep_their_search_and_outcome(self):
        self.page.goto('http://localhost/runs?view=all')
        chip = self.page.locator('.legend [data-outcome=resolved]')
        self.kept('#runs-tools [data-search]', 'my-agent', '#runs tbody tr', '#runs tbody tr:not([hidden]) a[href^="/job/"]',
                  {'view': ['all'], 'q': ['my-agent'], 'outcome': ['resolved']}, more=chip.click)
        expect(chip).to_have_class(re.compile(r'\bactive\b'))
        pressed = lambda: self.page.evaluate("[...document.querySelectorAll('.legend [data-outcome]')].map(e => e.getAttribute('aria-pressed'))")
        expect(chip).to_have_attribute('aria-pressed', 'true')       # after the reload in `kept`: from the address
        self.assertEqual(pressed().count('true'), 1)
        self.page.locator('#clear-filter').click()
        self.assertEqual(set(pressed()), {'false'})
        self.page.locator('.legend [data-outcome=resolved]').click()
        expect(chip).to_have_attribute('aria-pressed', 'true')

    def test_benchmarks_keep_their_search(self):
        self.page.goto('http://localhost/benchmarks')
        name = self.page.locator('#benchmarks [data-card] .card-link').nth(1).inner_text().strip()
        self.kept('#benchmarks-tools [data-search]', name, '#benchmarks [data-card]', '#benchmarks [data-card]:not([hidden]) .card-link',
                  {'q': [name]})


if __name__ == "__main__":
    unittest.main()
