"""Settings opened over a page, through Chromium and the Flask routes: what Escape and Close close first.

Run with app/ui_tests/browser/requirements.txt and app/requirements.txt.
"""
import os
import re
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
from urllib.parse import urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from playwright.sync_api import sync_playwright, expect
from ui_tests import test_settings_page
from nullius import hosts


class SettingsModalBrowser(unittest.TestCase):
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
        self.home = tempfile.TemporaryDirectory()
        self.addCleanup(self.home.cleanup)
        env = patch.dict(os.environ, NULLIUS_HOME=self.home.name)
        env.start()
        self.addCleanup(env.stop)
        self.fixture = test_settings_page.SettingsPage()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        ssh = patch.object(hosts, 'scan_ssh_config', return_value=[])      # Add host opens on its manual fields
        ssh.start()
        self.addCleanup(ssh.stop)

    def runs_page(self, width=1280):
        context = self.browser.new_context(viewport={'width': width, 'height': 900}, reduced_motion='reduce')
        self.addCleanup(context.close)
        page = context.new_page()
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
        page.route('**/*', route)
        page.add_init_script("localStorage.setItem('nullius-onboarding', JSON.stringify({asked:true,dismissed:true}))")
        page.set_default_timeout(5000)
        page.goto('http://localhost/runs')
        return page

    def hosts_over_a_page(self):
        page = self.runs_page()
        page.locator('.nav-item[href="/settings"]').click()
        frame = page.frame_locator('#settings-frame')
        frame.locator('.st-index [data-section="hosts"]').click()
        return page, frame

    def test_settings_entry_opens_popup_at_its_section(self):
        page, frame = self.hosts_over_a_page()
        # The /settings redirect is covered by the route test; request routing here does not follow redirects.
        page.goto('http://localhost/runs?settings=1#providers')
        expect(page.locator('#settings-modal')).to_be_visible()
        expect(page.frame_locator('#settings-frame').locator('#providers')).to_be_visible()
        expect(page).to_have_url('http://localhost/runs')
        page.locator('[data-settings-close]').click()
        expect(page.locator('#settings-modal')).to_be_hidden()

    def test_settings_from_the_phone_drawer_closes_it_and_one_escape_returns_to_the_menu_button(self):
        page = self.runs_page(width=375)
        page.locator('#rail-open').click()
        page.locator('.nav-item[href="/settings"]').click()
        expect(page.locator('#settings-modal')).to_be_visible()
        expect(page.locator('#side')).not_to_have_class(re.compile(r'\bdrawer-open\b'))
        page.keyboard.press('Escape')
        expect(page.locator('#settings-modal')).to_be_hidden()
        expect(page.locator('#rail-open')).to_be_focused()

    def add_host_over_a_page(self):
        page, frame = self.hosts_over_a_page()
        frame.locator('#hosts [data-add-host]').click()
        frame.locator('[form=add-host-form][name=display_name]').fill('GPU lab')
        return page, frame

    def test_escape_or_close_shuts_the_add_host_panel_and_then_settings(self):
        for how in ('Escape', 'Close'):
            with self.subTest(how=how):
                page, frame = self.add_host_over_a_page()
                press = (lambda: page.keyboard.press('Escape')) if how == 'Escape' else page.locator('[data-settings-close]').click
                press()
                expect(page.locator('#settings-modal')).to_be_visible()
                expect(frame.locator('#add-host')).to_be_hidden()
                expect(frame.locator('[form=add-host-form][name=display_name]')).to_have_value('GPU lab')
                press()
                expect(page.locator('#settings-modal')).to_be_hidden()

    def test_escape_shuts_a_host_rows_panel_and_then_settings(self):
        self.fixture.post({'HOSTS': 'bench'})
        page, frame = self.hosts_over_a_page()
        row = frame.locator('#HOSTS [data-machine="bench"]')
        for panel in ('info', 'edit', 'limits', 'delete'):
            with self.subTest(panel=panel):
                row.locator(f'[data-open="{panel}"]').click()
                if panel == 'edit':
                    row.locator('[data-field="alias"]').fill('lab')
                page.keyboard.press('Escape')
                expect(page.locator('#settings-modal')).to_be_visible()
                expect(row.locator(f'[data-panel="{panel}"]')).to_be_hidden()
        expect(row.locator('[data-field="alias"]')).to_have_value('lab')        # typed, not saved: kept as on /settings
        page.keyboard.press('Escape')
        expect(page.locator('#settings-modal')).to_be_hidden()


if __name__ == "__main__":
    unittest.main()
