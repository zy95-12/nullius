"""A job page's header card opens its rows inside the window, at any width.

Run with app/ui_tests/browser/requirements.txt and app/requirements.txt.
"""
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
from urllib.parse import urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from playwright.sync_api import sync_playwright
from ui_tests import test_capped_job


class JobCards(unittest.TestCase):
    def test_a_card_with_a_long_value_opens_inside_the_window(self):
        fixture = test_capped_job.RunFactsOnTheJobPage
        with tempfile.TemporaryDirectory() as home, patch.dict(os.environ, NULLIUS_HOME=home), sync_playwright() as pw:
            fixture.setUpClass()
            self.addCleanup(fixture.tearDownClass)
            options = {"executable_path": os.environ["NULLIUS_TEST_CHROMIUM"]} if os.environ.get("NULLIUS_TEST_CHROMIUM") else {}
            browser = pw.chromium.launch(**options)
            try:
                page = browser.new_page(reduced_motion="reduce")
                errors = []
                page.on("pageerror", lambda error: errors.append(str(error)))

                def route(r):
                    url = urlsplit(r.request.url)
                    if url.hostname != "localhost":
                        r.abort()
                        return
                    response = fixture.client.get(url.path + ("?" + url.query if url.query else ""))
                    try:
                        headers = dict(response.headers)
                        headers.pop("Content-Length", None)
                        r.fulfill(status=response.status_code, headers=headers, body=response.get_data())
                    finally:
                        response.close()
                page.route("**/*", route)
                page.add_init_script("localStorage.setItem('nullius-onboarding', JSON.stringify({asked:true,dismissed:true}))")
                page.set_default_timeout(5000)
                page.goto("http://localhost/job/facts")
                card = page.locator("details.run-identity-more", has_text="Requested")
                # a run pinned to many serving providers: one row far longer than its card
                card.locator("dt", has_text="Requested").evaluate(
                    "dt => dt.nextElementSibling.textContent = Array(12).fill('deepinfra/fp8').join(', ')")
                for width in (1280, 900, 700, 390):
                    with self.subTest(width=width):
                        page.set_viewport_size({"width": width, "height": 900})
                        card.locator("summary").click()
                        inside = """() => { const dl = document.querySelector('details.run-identity-more[open] dl'), root = document.documentElement;
                            const r = dl && dl.getBoundingClientRect();
                            return !!r && r.left >= 0 && r.right <= root.clientWidth && root.scrollWidth === root.clientWidth; }"""
                        page.wait_for_function(inside)          # its rows are moved once the card has opened
                        card.locator("summary").click()
                # a closed card's value with no break in it, such as a commit: it wraps inside the window
                page.set_viewport_size({"width": 375, "height": 900})
                card.locator("summary .v").first.evaluate("v => v.textContent = '5680b8b11ff2'.repeat(4)")
                self.assertEqual(page.evaluate("document.documentElement.scrollWidth - document.documentElement.clientWidth"), 0)
                # a judge tally of many groups: they wrap inside the board
                page.locator(".rp .tally").evaluate("t => { const gs = [...t.children]; for (let i = 0; i < 2; i++) gs.forEach(g => t.append(g.cloneNode(true))); }")
                for width in (1280, 900, 375):
                    with self.subTest(tally=width):
                        page.set_viewport_size({"width": width, "height": 900})
                        self.assertEqual(page.evaluate("""() => { const t = document.querySelector('.rp .tally'), root = document.documentElement;
                            return [Math.max(0, t.scrollWidth - t.clientWidth), root.scrollWidth - root.clientWidth]; }"""), [0, 0])
                self.assertFalse(errors, errors)
            finally:
                browser.close()


if __name__ == "__main__":
    unittest.main()
