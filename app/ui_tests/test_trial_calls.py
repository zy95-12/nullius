"""The Conversation tab by model call: the three kinds of trial, the picture
route, the weight of a long trial and each try's own calls. The trials are
written with the relay's own store; nothing runs."""
from __future__ import annotations

import base64
import json
import re
import shutil
import subprocess
import tempfile
import unittest
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch

from nullius import workspace
from nullius.runs import parse
from tests.test_trace_calls import P1, P2, SYSTEM, T0, TOOLS, chat_reply, data_url, history, picture, sha, write_trial

from .test_routes import web, write_json

STEPS = [("user", T0 + 1, "open the file"), ("agent", T0 + 11, "looking"), ("agent", T0 + 21, "typing")]


def trial(job_dir: Path, name: str, kept, retries=0, **kw):
    folder = write_trial(str(job_dir / name), kept, steps=STEPS, **kw)
    write_json(Path(folder) / "result.json", {
        "task_name": f"bench/{name.split('__')[0]}", "trial_name": name.rsplit("/", 1)[-1], "source": "bench",
        "started_at": "2026-09-01T10:00:00Z", "finished_at": "2026-09-01T10:01:00Z",
        "verifier_result": {"rewards": {"reward": 1}}, **({"standard": {"retries": retries}} if retries else {})})
    return folder


def long_trial():
    msgs, kept = [SYSTEM, {"role": "user", "content": "start"}], []
    for i in range(60):
        kept.append({"req": {"model": "m", "messages": list(msgs), "tools": TOOLS}, "body": chat_reply(tool=("click", "{}"))})
        msgs += [{"role": "assistant", "content": None, "tool_calls": [{"id": f"c{i}", "type": "function", "function": {"name": "click", "arguments": "{}"}}]},
                 {"role": "user", "content": [{"type": "image_url", "image_url": {"url": data_url(picture(500 + i, 50_000))}}]}]
    return kept


class TrialCalls(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory(prefix="nullius-ui-calls-")
        root = Path(cls.temp.name)
        for job_id in ("calls-run", "other-run"):
            job_dir = root / job_id
            write_json(job_dir / "result.json", {"stats": {"n_trials": 4}})
            write_json(job_dir / "config.json", {"agents": [{"name": "fixture-agent", "model_name": "m"}],
                                                 "datasets": [{"name": "bench", "n_tasks": 4}]})
        job_dir = root / "calls-run"
        trial(job_dir, "kept__u0001", history())
        trial(job_dir, "record__u0002", history(), mode=None)
        trial(job_dir, "plain__u0003", [], mode=None)
        trial(job_dir, "long__u0004", long_trial())
        trial(job_dir, "retry__u0005", history(), retries=1)
        trial(job_dir, "retried/retry__u0005.try-1", history()[:1])
        later = Path(trial(job_dir, "later__u0006", history())) / ".work" / "relay" / "exchanges" / "parts.jsonl"
        later.write_text(json.dumps({"schema": "nullius.exchanges/v2"}) + "\n" + later.read_text().split("\n", 1)[1])
        for name, marked in (("later-route__u0007", "u0001.jsonl"), ("later-parts__u0008", "parts.jsonl")):
            folder = Path(trial(job_dir, name, history()))
            (folder / "agent" / "calls.jsonl").unlink()
            path = folder / ".work" / "relay" / "exchanges" / marked
            path.write_text(json.dumps({"schema": "nullius.exchanges/v2"}) + "\n" + path.read_text().split("\n", 1)[1])
        trial(root / "other-run", "kept__u0001", history()[:1])
        (Path(job_dir) / "plain__u0003" / "agent" / "calls.jsonl").unlink()
        cls.job = parse.parse_job(str(job_dir))
        cls.other = parse.parse_job(str(root / "other-run"))
        cls.ws = workspace.Workspace("active", "Active workspace", ["/fixture"], "2026-01-01", "2026-01-01",
                                     str(root / "ws"), ["/indexed"])

    @classmethod
    def tearDownClass(cls):
        cls.temp.cleanup()

    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        stack.enter_context(patch.dict(web.shared.STATE, {"workspace": self.ws, "roots": list(self.ws.roots),
                                                          "job_roots": list(self.ws.job_roots), "label": self.ws.label}, clear=True))
        stack.enter_context(patch.dict(web.app.config, TESTING=True))
        stack.enter_context(patch.object(workspace, "list_all", return_value=[self.ws]))
        stack.enter_context(patch.object(workspace, "job_index", return_value={}))
        stack.enter_context(patch.object(workspace, "load", side_effect=lambda home, name: self.ws if name == "active" else None))
        stack.enter_context(patch.object(workspace, "load_jobs", side_effect=lambda ws, roots, *_: [self.job, self.other]))
        self.client = web.app.test_client()

    def get(self, path, status=200, **kw):
        r = self.client.get(path, **kw)
        self.addCleanup(r.close)
        self.assertEqual(r.status_code, status, path)
        return r

    def tab(self, name):
        html = self.get(f"/trial/calls-run/{name}").get_data(as_text=True)
        return re.search(r'<section class="conversation-reader".*?</section>', html, re.S).group(0), html

    def test_the_three_kinds_of_trial(self):
        kept, _ = self.tab("kept__u0001")
        self.assertIn('data-default-kind="calls"', kept)
        self.assertIn('<button type="button" data-kind="calls" aria-pressed="true">Calls</button>', kept)
        self.assertIn("4 calls · 2 steps", kept)
        data = self.get("/trial/calls-run/kept__u0001/conversation", query_string={"kind": "calls", "position": 1}).get_json()
        self.assertEqual((data["view"], data["record"], data["total"]), ("calls", "exchanges", 4))
        (result,) = data["selected"]["sent"]["items"]
        self.assertEqual((result["label"], result["pictures"][0]["sha256"]), ("Tool result · c1", sha(P2)))
        self.assertEqual(result["pictures"][0]["url"], f"/trial/calls-run/kept__u0001/picture/{sha(P2)}")
        self.assertEqual([s["step_id"] for s in data["selected"]["steps"]], [3])
        flat = self.get("/trial/calls-run/kept__u0001/conversation", query_string={"kind": "all"}).get_json()
        self.assertEqual((flat["kind"], flat["total"], flat["matches"], len(flat["rows"])), ("all", 2, 2, 3))   # the header's "2 steps": the user's prompt is listed, not counted

        record, _ = self.tab("record__u0002")
        self.assertIn('data-kind="calls"', record)
        data = self.get("/trial/calls-run/record__u0002/conversation", query_string={"kind": "calls"}).get_json()
        self.assertEqual((data["record"], data["selected"]["sent"]["note"], data["selected"]["answer"]["abridged"]),
                         ("calls", "Not recorded", True))
        self.assertEqual(data["rows"][0]["tokens"]["input"], 100)

        plain, _ = self.tab("plain__u0003")
        for mark in ("data-default-kind", 'data-kind="calls"', " calls"):
            self.assertNotIn(mark, plain)
        self.assertIn('<span class="reader-total mono">2 steps</span>', plain)
        self.assertIn('<button type="button" data-kind="all" aria-pressed="true">All steps</button>', plain)
        steps = self.get("/trial/calls-run/plain__u0003/conversation", query_string={"kind": "calls"}).get_json()
        self.assertNotIn("view", steps)                   # no call is inferred: the steps, as today
        self.assertEqual(steps["total"], 2)

    def test_the_artifacts_tab_counts_the_pictures_sent_and_links_the_conversation(self):
        _, html = self.tab("kept__u0001")
        tab = re.search(r'<section class="trial-tab" id="trial-artifacts".*?</section>', html, re.S).group(0)
        row = re.search(r'<tr class="artifact-pictures">(.*?)</tr>', tab, re.S).group(1)
        self.assertIn("Pictures sent to the model <span class=\"muted\">· 3</span>", row)
        self.assertIn(parse.size(3 * len(P1)), row)
        self.assertIn('href="/trial/calls-run/kept__u0001?tab=conversation" data-open-tab="conversation">Conversation</a>', row)
        _, plain = self.tab("record__u0002")                     # a call record with no store keeps no picture
        self.assertNotIn("artifact-pictures", plain)
        script = (Path(__file__).resolve().parents[1] / "static/traces/conversation.js").read_text(encoding="utf-8")
        self.assertIn("document.getElementById('trial-artifacts')?.addEventListener('click', event => {\n"
                      "    const link = event.target.closest('a[data-open-tab]');", script)       # the link opens the tab in place

    def test_a_picture_opens_over_the_page_and_closes_by_close_or_a_click_outside(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("Node is required for the picture viewer")
        script = (Path(__file__).resolve().parents[1] / "static/traces/conversation.js").read_text(encoding="utf-8")
        cut = (script[script.index("  const el = "):script.index("  let viewer = null;")]
               + script[script.index("  let viewer = null;"):script.index("  const readJSON")]
               + script[script.index("    const size = value =>"):script.index("    const said = ")]
               + script[script.index("    const picture = p => {"):script.index("    const item = (entry, selected) => {")])
        program = r"""
const assert = require('node:assert/strict');
function node(tag) {
  return {tagName: tag.toUpperCase(), children: [], listeners: {}, attrs: {}, className: '', open: false,
    append(...c) { this.children.push(...c); }, setAttribute(k, v) { this.attrs[k] = v; },
    addEventListener(e, f) { (this.listeners[e] = this.listeners[e] || []).push(f); },
    querySelector(tag) { const walk = n => n.tagName === tag.toUpperCase() ? n : n.children.map(walk).find(Boolean); return this.children.map(walk).find(Boolean) || null; },
    showModal() { this.open = true; }, close() { this.open = false; }};
}
const body = node('body'), document = {createElement: node, body};
const click = (on, target) => (on.listeners.click || []).forEach(f => f({target}));
// a click as the browser sends it, with the keys held: whether the page kept the link from opening its new tab
const press = (on, keys = {}) => { let kept = false;
  (on.listeners.click || []).forEach(f => f({target: on, button: 0, metaKey: false, ctrlKey: false, shiftKey: false, altKey: false, ...keys,
                                             preventDefault() { kept = true; }}));
  return kept; };
""" + cut + r"""
const link = picture({url: '/p/1', sha256: 'abc'.padEnd(64, '0'), type: 'image/png', bytes: 2048});
assert.equal(link.tagName, 'A'); assert.equal(link.target, '_blank');
assert.equal(press(link, {ctrlKey: true}), false); assert.equal(body.children.length, 0);   // a key held: its own tab
assert.equal(press(link), true);                                                           // a plain click: over the page
const dialog = body.children[0], box = dialog.children[0], close = box.children[0];
assert.equal(dialog.tagName, 'DIALOG'); assert.ok(dialog.open); assert.equal(dialog.attrs['aria-label'], 'Picture');
assert.deepEqual([dialog.querySelector('img').src, dialog.querySelector('img').alt], ['/p/1', 'Picture abc000000000, image/png']);
assert.equal(close.textContent, 'Close');
click(close, close); assert.ok(!dialog.open);
viewPicture('/p/2', 'b'); assert.equal(body.children.length, 1); assert.equal(dialog.querySelector('img').src, '/p/2');
click(dialog, box); assert.ok(dialog.open);            // on the picture: it stays
click(dialog, dialog); assert.ok(!dialog.open);        // outside it, on the backdrop
"""
        got = subprocess.run([node, "-"], input=program, capture_output=True, text=True, timeout=10)
        self.assertEqual(got.returncode, 0, got.stderr)

    def test_a_redraw_keeps_the_keyboard_in_the_list_and_the_open_step(self):
        """loadConversation itself, on stand-in elements: which row or control holds the focus once the list and the
        open step are drawn again."""
        node = shutil.which("node")
        if not node:
            self.skipTest("Node is required for the conversation reader")
        script = (Path(__file__).resolve().parents[1] / "static/traces/conversation.js").read_text(encoding="utf-8")
        load = script[script.index("    loadConversation = async () => {"):script.index("    search.addEventListener('submit'")]
        program = r"""
const assert = require('node:assert/strict');
const body = {name: 'body', matches: () => false}, document = {activeElement: body};
// focus(): a row scrolled into view says so
const control = (name, cls, dataset = {}) => ({name, dataset, matches: s => s.split(', ').includes(cls),
  focus(how) { document.activeElement = this; if (!how?.preventScroll) this.name += ', in view'; }});
// the list as the answer draws it: rows by position, one of them open
let rows = [], answer = {positions: [], open: null}, release;
const reader = {dataset: {endpoint: '/c'}, setAttribute() {}, removeAttribute() {}, querySelectorAll: () => [], contains: e => e !== body && e.name !== 'elsewhere'};
const indexHost = {querySelector: s => rows.find(r => s === `[data-position="${r.dataset.position}"]` || s === '[aria-current=true]' && r.open) || null};
const pages = {querySelector: () => null}, status = {}, location = {href: 'http://x/t'}, history = {replaceState() {}};
// the open step as the answer draws it: its controls by key in their groups, '!' for a disabled one, '#' for one without a key
let pane = [];
const selectedHost = {contains: e => pane.includes(e), querySelector: s => pane.find(c => s === `[data-key="${c.dataset.key}"]`) || null};
const drawPane = () => { if (pane.includes(document.activeElement)) document.activeElement = body;     // a removed control loses the focus
  pane = (answer.pane || []).flatMap(group => {
    const parentElement = {querySelector: s => s === 'button:enabled' && drawn.find(c => !c.disabled) || null};
    const drawn = group.map(k => Object.assign(control(k.replace('!', ''), 'button', k.startsWith('#') ? {} : {key: k.replace('!', '')}),
                                               {disabled: k.endsWith('!'), parentElement}));
    return drawn; }); };
const readJSON = () => new Promise(done => { release = () => done({view: 'calls', query: '', kind: 'calls', page: 1}); });
const renderCalls = () => { if (rows.includes(document.activeElement)) document.activeElement = body;       // a removed row loses the focus
  rows = answer.positions.map(p => Object.assign(control('row ' + p, '.reader-row', {position: String(p)}), {open: p === answer.open}));
  drawPane(); };
let state = {}, latest, controller, conversationStarted, loadConversation;
""" + load + r"""
const got = [];
const load = async (on, next, before = () => {}) => { document.activeElement = on; answer = next; const done = loadConversation(); before(); release(); await done; got.push(document.activeElement.name); };
(async () => {
  await load(body, {positions: [0, 1, 2], open: 0});
  await load(rows[1], {positions: [0, 1, 2], open: 1});                                                   // Enter on a row
  await load(rows[1], {positions: [0, 1, 2], open: 1}, () => { document.activeElement = rows[2]; });     // Tab before the answer
  await load(rows[2], {positions: [12, 13], open: 12});                                                   // a row no longer listed
  await load(control('Tools', '[data-kind]'), {positions: [4, 9], open: 4});
  const tools = control('Tools', '[data-kind]');
  await load(control('Messages', '[data-kind]'), {positions: [1, 2], open: 1}, () => { document.activeElement = tools; });   // Tab before the answer
  await load(control('Next page', '[data-page]'), {positions: [24, 25], open: 24});
  await load(control('Errors', '[data-kind]'), {positions: [], open: null});                              // no row: the filter keeps it
  await load(control('Search', 'input'), {positions: [0, 1], open: 0});
  await load(control('elsewhere', '[data-page]'), {positions: [0, 1], open: 0});                          // another list's page button
  // the open step: Previous and Next of the step or call, a section tab or a sent or answer item, Previous and Next of its parts
  const open = (step = ['previous', 'next'], parts = ['part-previous!', 'part-next']) => ({positions: [0, 1, 2], open: 1, pane: [step, ['message', 'sent-0'], parts, ['#3']]});
  const key = k => pane.find(c => (c.dataset.key ?? c.name) === k);
  await load(body, open());
  await load(key('next'), open());                                                                      // Enter on Next
  await load(key('next'), open(['previous', 'next!']));                                                 // to the last step
  await load(key('previous'), open(['previous!', 'next']));                                             // to the first
  await load(key('sent-0'), open());
  await load(key('part-next'), open(undefined, ['part-previous', 'part-next!']));                       // to the last part
  await load(key('next'), open(), () => { document.activeElement = key('message'); });                 // Tab before the answer
  await load(key('#3'), {positions: [3, 4], open: 3, pane: [['previous', 'next']]});                    // a step under a call
  await load(key('next'), open(['previous!', 'next!']));                                                // neither: the open row
  assert.deepEqual(got, ['body', 'row 1', 'row 2', 'row 12, in view', 'row 4, in view', 'Tools', 'row 24, in view', 'Errors', 'Search', 'elsewhere',
    'body', 'next, in view', 'previous, in view', 'next, in view', 'sent-0, in view', 'part-previous, in view', 'message, in view', 'row 3, in view', 'row 1, in view']);
})();
"""
        got = subprocess.run([node, "-"], input=program, capture_output=True, text=True, timeout=10)
        self.assertEqual(got.returncode, 0, got.stderr)

    def test_the_picture_route(self):
        r = self.get(f"/trial/calls-run/kept__u0001/picture/{sha(P2)}")
        self.assertEqual((r.data, r.mimetype), (P2, "image/png"))
        self.assertIn("max-age=31536000", r.headers["Cache-Control"])
        self.assertEqual(r.headers["X-Content-Type-Options"], "nosniff")
        for bad in (sha(b"none"), sha(P2).upper(), sha(P2)[:-1], "not-a-digest"):
            self.get(f"/trial/calls-run/kept__u0001/picture/{bad}", status=404)
        self.get(f"/trial/calls-run/record__u0002/picture/{sha(P2)}", status=404)     # a trial that does not list it
        self.get(f"/trial/other-run/kept__u0001/picture/{sha(P2)}", status=404)       # another trial's store lacks it
        self.get(f"/trial/calls-run/kept__u0001/picture/{sha(P1)}")
        # a blob the store lists under a type that is not an image
        store = Path(self.job.trials[0].dir).parent / "kept__u0001" / ".work" / "relay" / "exchanges"
        page = b"<script>alert(1)</script>"
        (store / "blobs" / (sha(page) + ".bin")).write_bytes(page)
        with open(store / "parts.jsonl", "a") as f:
            f.write(json.dumps({"sha256": "e" * 64, "part": {"x": {"blob": sha(page), "type": "text/html", "bytes": len(page), "as": "base64"}}}) + "\n")
        self.get(f"/trial/calls-run/kept__u0001/picture/{sha(page)}", status=404)

    def test_a_long_trial_pages_twelve_calls_and_holds_no_picture_bytes(self):
        _, html = self.tab("long__u0004")
        data = self.get("/trial/calls-run/long__u0004/conversation", query_string={"kind": "calls"})
        for body in (html.encode(), data.data):
            self.assertNotIn(base64.b64encode(picture(530, 50_000))[:40], body)
            self.assertNotIn(b";base64,", body)
        doc = data.get_json()
        self.assertEqual((doc["total"], len(doc["rows"]), doc["pages"]), (60, 12, 5))
        self.assertLess(len(data.data), 20_000)

    def test_each_try_shows_its_own_calls(self):
        last = self.get("/trial/calls-run/retry__u0005/conversation", query_string={"kind": "calls"}).get_json()
        first = self.get("/trial/calls-run/retry__u0005.try-1/conversation", query_string={"kind": "calls"}).get_json()
        self.assertEqual((last["total"], first["total"]), (4, 1))
        tab, _ = self.tab("retry__u0005.try-1")
        self.assertIn("1 call · 2 steps", tab)
        self.get(f"/trial/calls-run/retry__u0005.try-1/picture/{sha(P1)}")
        self.get(f"/trial/calls-run/retry__u0005.try-1/picture/{sha(P2)}", status=404)

    def test_a_later_store_without_call_records_shows_its_refusal(self):
        for name in ("later-route__u0007", "later-parts__u0008"):
            with self.subTest(name=name):
                _, html = self.tab(name)
                self.assertIn('<div class="toast bad">', html)
                self.assertIn("version 2", html)
                self.assertIn("version 1", html)
                data = self.get(f"/trial/calls-run/{name}/conversation", query_string={"kind": "calls"}).get_json()
                self.assertEqual((data["view"], data["total"], data["selected"]), ("calls", 0, None))
                self.assertIn("version 2", data["notice"])
                self.assertIn("version 1", data["notice"])

    def test_a_store_in_a_later_format_is_refused_naming_both_versions(self):
        tab, _ = self.tab("later__u0006")
        self.assertIn("4 calls · 2 steps", tab)
        data = self.get("/trial/calls-run/later__u0006/conversation", query_string={"kind": "calls"}).get_json()
        self.assertEqual((data["record"], data["total"], data["selected"]["sent"]["unreadable"]), ("calls", 4, True))
        self.assertEqual(data["selected"]["sent"]["note"], "Unreadable: parts.jsonl is in version 2 of the exchange store's "
                                                           "format; this Nullius reads version 1: read it with a later Nullius")
        self.get(f"/trial/calls-run/later__u0006/picture/{sha(P1)}", status=404)


if __name__ == "__main__":
    unittest.main()
