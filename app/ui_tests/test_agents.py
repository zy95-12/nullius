"""Agents and Modules list definitions, their kit scores and matching benchmarks.
Conformance checks require the form token, a local request, and explicit
permission to run an agent unsandboxed."""
from __future__ import annotations

import itertools
import json
import os
import re
import shutil
import subprocess
import tempfile
import unittest
from contextlib import ExitStack
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import ANY, patch

from nullius import execution
from nullius.standard.contract import definitions
from nullius.standard.runner import suites
from .test_routes import web

ROOT = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "tests", "fixtures", "standard", "catalogue")


_LOAD, _GET = definitions.load, definitions.get


def fixture_load(kind, root=None, every=False):
    return _LOAD(kind, ROOT, every=every)


def fixture_get(kind, key, root=None):
    return _GET(kind, key, ROOT)


class Tabs(unittest.TestCase):
    def setUp(self):
        self.stack = ExitStack(); self.addCleanup(self.stack.close)
        self.tmp = Path(tempfile.mkdtemp(prefix="nullius-agents-")); self.addCleanup(shutil.rmtree, self.tmp, True)
        self.stack.enter_context(patch.dict(web.app.config, TESTING=True))
        self.stack.enter_context(patch.dict(os.environ, {"NULLIUS_HOME": str(self.tmp), "NULLIUS_CATALOGUE": str(self.tmp / "user catalogue"),
                                                         "HOSTS": "", "RUNS_DIR": str(self.tmp / "runs"), "OPENAI_API_KEY": "sk-test-0123456789",
                                                         "OPENROUTER_API_KEY": "", "MODEL_API_URL": ""}))
        self.stack.enter_context(patch.object(definitions, "load", fixture_load))
        self.stack.enter_context(patch.object(definitions, "get", fixture_get))
        self.stack.enter_context(patch.dict(execution.EXECUTIONS, clear=True))
        self.started = []
        def start(ex):
            self.started.append(ex.plan)
            ex.state = "done"
            return ex
        self.stack.enter_context(patch.object(execution.Execution, "start", start))
        self.stack.enter_context(patch.object(web.shared, "adopt_runs", lambda runs, into="", **kw: None))
        self.client = web.app.test_client()

    def test_sidebar_lists_agents_and_modules(self):
        html = self.get("/agents").get_data(as_text=True)
        for kind, route in (("agent", "agents"), ("module", "modules")):
            tree = re.search(r'data-tree="nav-' + kind + r'"(.*?)</div>\s*</div>', html, re.S).group(1)
            entries = fixture_load(kind)[0]
            self.assertTrue(entries)
            for entry in entries:
                self.assertIn(f'href="/{route}/{entry["key"]}"', tree)
            self.assertIn('class="tree-caret"', tree)

    def test_catalogue_reads_refresh_after_requests_and_render_failures(self):
        root = self.tmp / "catalogue"
        shutil.copytree(ROOT, root)
        path = root / "agents/fake/agent.json"
        body = json.loads(path.read_text())
        with patch.object(definitions, "load", lambda kind, root=None, every=False: _LOAD(kind, str(self.tmp / "catalogue"), every)):
            self.get("/agents")
            body["label"] = "Changed between requests"
            path.write_text(json.dumps(body))
            self.assertIn(body["label"], self.get("/agents").get_data(as_text=True))
            with patch.object(web.agents, "render_template", side_effect=RuntimeError("render failed")):
                with self.assertRaisesRegex(RuntimeError, "render failed"):
                    self.client.get("/agents")
            body["label"] = "Recovered after failure"
            path.write_text(json.dumps(body))
            # Also check an unscoped caller: failed rendering must leave no cache behind.
            self.assertEqual(definitions.load("agent")[0][0]["label"], body["label"])
            self.assertIn(body["label"], self.get("/agents").get_data(as_text=True))

    def test_catalogue_pages_match_uncached_reads(self):
        for route in ("/agents", "/agents/fake", "/new-run", "/recipes", "/settings?embedded=1"):
            with self.subTest(route=route):
                cached = self.get(route)
                self.assertEqual(cached.status_code, 200)                       # a redirect would pass unrendered
                with patch.object(definitions, "_read_once", side_effect=lambda key, read: read()):
                    self.assertEqual(self.get(route).data, cached.data)

    def test_catalogue_navigation_does_not_expand_a_tree(self):
        for url, tree in (("/benchmarks", "bench"), ("/kits", "kits"), ("/kits/agent-task-v1", "kits"),
                          ("/agents", "agent"), ("/agents/fake", "agent"), ("/modules", "module"), ("/modules/fakemem", "module")):
            with self.subTest(url=url):
                html = self.get(url).get_data(as_text=True)
                self.assertIn(f'<div class="nav-tree folded" data-tree="nav-{tree}">', html)
                block = html.split(f'data-tree="nav-{tree}">', 1)[1].split('<div class="tree-kids"', 1)
                self.assertIn('class="nav-item on"', block[0])               # selection remains distinct from expansion
                self.assertIn('class="tree-caret" type="button" aria-expanded="false"', block[0])
                self.assertTrue(block[1].startswith(' hidden>'))

    def test_only_the_sidebar_caret_changes_its_saved_expansion(self):
        if not shutil.which("node"):
            self.skipTest("Node is required for sidebar interaction")
        source = (Path(__file__).resolve().parents[1] / "templates/base.html").read_text()
        source = source[source.index("    document.querySelectorAll('[data-tree]')"):source.index("    // A leaf that points")]
        out = subprocess.run(["node", "-e", r'''
const source = require('fs').readFileSync(0, 'utf8'), vm = require('vm'), saved = {}, states = [];
const ids = ['nav-bench', 'nav-agent', 'nav-module', 'nav-kits'];
function node(attrs = {}) {
  const handlers = {};
  return {attrs, getAttribute(k) { return this.attrs[k] ?? null; }, setAttribute(k,v) { this.attrs[k] = v; },
    addEventListener(k,f) { handlers[k] = f; }, click() { handlers.click?.(); }};
}
function page(active) {
  const trees = ids.map(id => {
    const caret = node({'aria-expanded': 'false', 'aria-label': 'Unfold the list'}), link = node();
    const kids = {hidden: true, inert: true}, classes = new Set(['folded']);
    return {dataset: {tree: id}, caret, link, kids, classes,
      classList: {toggle(k,on) { on ? classes.add(k) : classes.delete(k); }},
      querySelector(s) { return s === '.tree-caret' ? caret : s === '.tree-kids' ? kids :
        s === '.nav-item' ? link : s === '.nav-item.on, .tree-item.on' && id === active ? link : null; }};
  });
  vm.runInNewContext(source, {document: {querySelectorAll: () => trees},
    readPreference: k => saved[k] ?? null, remember: (k,v) => { saved[k] = v; },
    NulliusDisclosure: {setHidden(kids,open) { kids.hidden = kids.inert = !open; }}});
  return trees;
}
const state = t => [t.caret.getAttribute('aria-expanded'), t.kids.hidden, t.kids.inert, t.classes.has('folded')];
let trees = page(null);
ids.forEach((id,i) => {
  trees[i].link.click(); trees = page(id); states.push(state(trees[i]));   // navigate through the label
  trees[i].caret.click(); states.push(state(trees[i]));
  trees = page(null); states.push(state(trees[i]));                       // keep an explicit open on another page
  trees[i].caret.click(); trees = page(id); states.push(state(trees[i])); // keep an explicit fold on its own page
});
process.stdout.write(JSON.stringify(states));
'''], input=source, capture_output=True, text=True, check=True)
        closed, opened = ["false", True, True, True], ["true", False, False, False]
        self.assertEqual(json.loads(out.stdout), [closed, opened, opened, closed] * 4)

    def test_kits_catalogue_and_proof_links(self):
        from nullius.standard.contract import ports
        from html import unescape
        page = self.get("/kits").get_data(as_text=True)
        self.assertIn('<input type="search" data-search placeholder="Name, port, check"', page)       # the search and the family filter
        self.assertIn('data-filter-menu="family"', page)
        self.assertIn('<input type="checkbox" data-value="capability" checked> Modules', page)
        self.assertIn('data-keys="agent-task-v1" data-f-family="agent&#10;"', page)
        self.assertIn('<p class="empty-note" data-empty="kits" hidden>No kits match.</p>', page)
        memory = page[page.index('data-keys="cap-memory-v1"'):]
        self.assertIn('data-f-family="capability&#10;"', memory[:memory.index(">")])    # the filter's value stays
        self.assertNotIn(">Module</span>", memory.split("</article>")[0])
        self.assertIn('<dl class="bench-stats"><div><dt>Checks</dt><dd>3</dd></div>', page)
        self.assertIn('bench-card-title"><span', page)
        self.assertEqual(re.findall(r'data-sort-col value="(\w*)"', page), ["", "title", "port", "checks"])
        for port, info in ports.PORTS.items():
            if not info["kit"]:
                continue
            self.assertIn('/kits/' + info["kit"], page)
            detail = unescape(self.get('/kits/' + info["kit"]).get_data(as_text=True))
            kit = definitions.kit(port)
            self.assertIn(kit["summary"], detail)
            self.assertIn(kit["score"]["says"], detail)
            self.assertIn("Pass criteria", detail)
            self.assertIn('id="kit-checks-title">Checks', detail)
            self.assertIn('<details class="kit-check">', detail)
            self.assertNotIn('<details class="kit-check" open', detail)
            source = Path(definitions.KITS, kit["key"], "driver.py").read_text()
            rendered = self.get('/kits/' + info["kit"]).get_data(as_text=True)
            self.assertIn(source, unescape(re.sub(r"<[^>]+>", "", rendered)))
            self.assertEqual(rendered.count('aria-label="driver.py"'), 1)
            for check in kit["check_details"].values():
                self.assertIn(check["label"], detail)
                self.assertIn(check["passes"], detail)
        self.assertEqual(self.client.get("/kits/missing").status_code, 404)

    def get(self, url):
        r = self.client.get(url); self.addCleanup(r.close)
        return r

    def csrf(self):
        self.get("/agents/fake")                                                           # the page that holds the form
        with self.client.session_transaction() as s:
            return s["csrf"]

    def test_agents_is_a_card_per_agent_that_opens_its_page(self):
        html = self.get("/agents").get_data(as_text=True)
        self.assertIn("<h1>Agents</h1>", html)
        card = html[html.index('id="fake"'):]
        self.assertIn('href="/agents/fake"', card)
        self.assertIn("<dt>Kits passed</dt><dd>2/6</dd>", card)                      # task and workspace, of the six kits it can take
        self.assertIn("<dt>Benchmarks</dt><dd>1/1</dd>", card)
        self.assertNotIn("agent.task/v1", card[card.index(">"):card.index("</article>")])   # the detail is on its page
        self.assertEqual(self.get("/agents/nope").status_code, 404)

    def test_a_benchmarks_own_agents_are_listed_behind_the_origin_filter(self):
        with patch.object(definitions, "load", _LOAD):
            html = self.get("/agents").get_data(as_text=True)
            table = self.get("/agents?view=table").get_data(as_text=True)
        menu = html[html.index('data-filter-menu="origin"'):]
        menu = menu[:menu.index("</fieldset>")]
        self.assertIn('data-value="official" checked> Official', menu)
        self.assertIn('data-value="benchmark"> A benchmark&#39;s own', menu)     # one click away, off by default
        card = html[html.index('id="osworld1-openai-cua"'):]
        card = card[:card.index("</article>")]
        self.assertIn('data-f-origin="benchmark&#10;"', card)
        self.assertIn('href="/benchmarks/osworld1"', card)
        self.assertIn('<div class="bench-card-setup">computer-use-preview</div>', card)
        self.assertIn('<div class="bench-card-runs run-tags" role="group" aria-label="Kind, Uses, Example"><span class="std-tag">Computer use</span></div>', card)
        self.assertIn('<div class="bench-card-foot"><span class="bench-harness">Benchmark agent · OSWorld1</span></div>', card)
        self.assertIn('data-f-protocol="Its own script&#10;"', card)
        self.assertNotIn("Kits passed", card)
        self.assertIn('id="osworld2-muse-spark"', table)
        self.assertEqual(self.get("/agents/openai-cua").status_code, 404)                 # its benchmark's page is its page

    def test_runs_on_filters_by_the_benchmarks_each_agent_runs(self):
        with patch.object(definitions, "load", _LOAD):
            html = self.get("/agents").get_data(as_text=True)
        menu = html[html.index('data-filter-menu="runs_on"'):]
        menu = menu[:menu.index("</fieldset>")]
        self.assertIn('data-value="osworld1" checked> OSWorld1', menu)
        self.assertIn('data-value="gsm8k" checked> GSM8K', menu)
        cards = re.findall(r'<article class="bench-card" data-card id="([^"]+)"[^>]*?data-f-runs_on="([^"]*)"', html)
        on = sorted(i for i, runs in cards if "osworld1" in runs.split("&#10;"))
        # the way a run naming none takes: all but JiuwenSwarm 0.2.8, whose code drops the computer port either way (lacks);
        # Pi through its CLI, its ACP adapter drops it
        self.assertEqual(on, sorted(["claude-code", "codex", "goose", "hermes", "kilo-code", "openclaw", "opencode", "pi"]
                                    + ["osworld1-" + k for k in ("m3", "prompt", "claude", "gpt54", "openai-cua", "qwen", "os-symphony",
                                                                          "evocua", "autoglm", "autoglm-v", "mano", "muse-spark")]))
        self.assertNotIn("osworld1", dict(cards)["osworld2-m3"].split("&#10;"))         # another benchmark's own runs it alone
        own = html[html.index('id="osworld1-m3"'):]
        self.assertIn('data-unless-origin="runs_on"', own[:own.index(">")])                     # Runs on its benchmark shows it, whatever Origin says
        self.assertNotIn("data-unless-origin", html[html.index('id="codex"'):][:200])
        # the count the card shows and the filter read one record
        card = html[html.index('id="codex"'):]
        n = card[:card.index(">")].split('data-f-runs_on="', 1)[1].split('"', 1)[0].count("&#10;")
        self.assertIn(f"<dt>Benchmarks</dt><dd>{n}/", card)

    def test_agents_modules_and_kits_are_cards_by_default_and_a_table_on_request(self):
        for url in ("/agents", "/modules", "/kits"):
            html = self.get(url).get_data(as_text=True)
            self.assertIn(f'href="{url}?view=table" aria-label="Table" title="Table" aria-current="false"', html)
            self.assertIn(f'href="{url}" aria-label="Cards" title="Cards" aria-current="true"', html)
            self.assertNotIn("data-table", html)
            html = self.get(url + "?view=table&q=1").get_data(as_text=True)
            self.assertIn(f'href="{url}?view=table&amp;q=1" aria-label="Table" title="Table" aria-current="true"', html)
            self.assertIn(f'href="{url}?q=1" aria-label="Cards" title="Cards" aria-current="false"', html)
            self.assertNotIn("data-cards", html)
            self.assertIn('data-col="title" data-type="text" class="sticky-col sticky-edge">Name</th>', html)
        html = self.get("/agents?view=table").get_data(as_text=True)
        row = html[html.index('<tr id="fake"'):]; row = row[:row.index("</tr>")]
        self.assertIn('data-f-proves="agent.task/v1&#10;agent.workspace/v1&#10;"', row)
        self.assertIn('<a href="/agents/fake">', row)
        self.assertIn('<td data-col="ports" data-sort="2/6" class="align-right"><span>2/6</span>', row)
        self.assertIn('<input type="checkbox" data-col="summary" data-off> Summary', html)
        self.assertNotIn('data-col="kind"', html)                                           # no agent has a kind: no column
        kits = self.get("/kits?view=table").get_data(as_text=True)
        self.assertEqual(re.findall(r'<th data-col="(\w+)"', kits), ["title", "family", "port", "checks", "version"])
        self.assertIn('data-filter-menu="family"', kits)
        self.assertIn('class="row-name"><span', kits)

    def test_the_add_dialog_builds_a_prompt_and_keeps_the_steps_by_hand_for_each_kind(self):
        for url, a, skill, words in (
                ("/agents", "an agent", ".agents/skills/import-agent/SKILL.md",
                 ("nullius standard new agent my-agent", "--unsandboxed", "&#34;start&#34;: {")),
                ("/modules", "a Module", ".agents/skills/import-module/SKILL.md",
                 ("nullius standard new module my-memory", "&#34;project&#34;", "from my_memory import Store"))):
            html = self.get(url).get_data(as_text=True)
            self.assertIn(f'<button type="button" class="btn sm" id="std-how-open" aria-haspopup="dialog"><svg class="ic" aria-hidden="true"><use href="#i-plus"/></svg> Add {a}</button>', html)
            self.assertIn('<dialog class="std-how" id="std-how"', html)
            self.assertLess(html.index(">With an assistant<"), html.index(">By hand<"))       # the assistant's tab first
            self.assertIn('aria-selected="true">With an assistant<', html)
            for field in ("std-add-name", "std-add-source", "std-add-remark"):                  # three labelled fields, no example values
                self.assertIn(f'<label for="{field}"', html, (url, field))
            self.assertNotIn("placeholder=", html[html.index('id="std-how"'):html.index("</dialog>")])
            self.assertNotIn('type="url"', html)
            self.assertIn('id="std-add-copy" disabled>Copy</button>', html)
            kind = "agent" if url == "/agents" else "module"
            self.assertIn(f'<option value="{kind}" selected>', html)
            tpl = html[html.index(f'<template data-add-kind="{kind}">'):]
            tpl = tpl[:tpl.index("</template>")]
            for w in (skill, "{name}", "{source}", "Remark: {remark}", "docs/standard.md"):
                self.assertIn(w, tpl, (url, w))
            hand = html[html.index('id="std-pane-hand"'):]
            for w in words + ('class="std-copy"',):                                          # manual steps
                self.assertIn(w, hand, (url, w))
            directory = "agents/my-agent" if url == "/agents" else "modules/my-memory"
            target = str(self.tmp / "user catalogue" / directory)
            self.assertIn(target, hand)
            self.assertIn(str(self.tmp / "user catalogue"), tpl)
            self.assertNotIn("Commands run from the repository root", hand)

    def test_an_agents_page_has_its_ports_and_what_it_runs(self):
        html = self.get("/agents/fake").get_data(as_text=True)
        card = html[html.index('<header class="page-head">'):]
        self.assertIn("Fake agent", card)
        self.assertIn(">1/1</b>", card)
        self.assertIn('<th scope="col">Kit</th>', card)                                              # agent.task/v1's score
        self.assertEqual(card.count("<b>no kit yet</b>"), 1)                             # agent.browser/v1
        self.assertIn('href="/new-run?standard=fakebench&amp;other=fake"', card)         # a fitting pair opens its recipe
        self.assertNotIn("fakememo", card)                                                # a Module benchmark is not an agent's

    def test_the_earlier_capabilities_addresses_redirect_to_modules(self):
        for method, old, new in (("get", "/capabilities?view=table", "/modules?view=table"), ("get", "/capabilities/fakemem", "/modules/fakemem"),
                                 ("post", "/capabilities/fakemem/check", "/modules/fakemem/check")):
            response = getattr(self.client, method)(old)
            self.assertEqual((response.status_code, response.headers["Location"].removeprefix("http://localhost")), (308, new))

    def test_features_lists_each_feature_by_its_kind(self):
        html = self.get("/modules").get_data(as_text=True)
        self.assertIn("<h1>Modules</h1>", html)
        self.assertIn('data-live="capabilities"', html)                                   # its earlier id: saved columns and rows still apply
        self.assertIn('aria-label="Unfold the Modules list"', html)
        self.assertIn('href="/modules/fakemem"', html)
        html = self.get("/modules/fakemem").get_data(as_text=True)
        card = html[html.index('<header class="page-head">'):]
        self.assertIn('<span class="cat-tag">memory</span>', card)
        self.assertIn("cap.memory/v1", card)
        self.assertNotIn("agent.task/v1", card)
        self.assertIn('href="/new-run?standard=fakememo&amp;other=fakemem"', card)
        self.assertNotIn('name="unsandboxed"', card)                                      # a Module runs no commands of its own

    def test_a_pair_that_does_not_fit_says_why(self):
        half = dict(_LOAD("agent", ROOT)[0][0], key="half", _ref="half", label="Half agent", offers=["agent.task/v1"],
                    proven={"agent.task/v1": {"passed": "1/1"}})
        with patch.object(definitions, "load", lambda kind, root=None, every=False: ([half], []) if kind == "agent" else fixture_load(kind)):
            html = self.get("/agents/half").get_data(as_text=True)
        card = html[html.index('id="half"'):]
        self.assertIn('class="unfit"', card)
        self.assertIn("needs agent.workspace/v1", card)
        self.assertNotIn("standard=fakebench&amp;other=half", card)

    def test_check_starts_the_kits_as_a_run_here(self):
        r = self.client.post("/agents/fake/check", data={"csrf": self.csrf(), "provider": "openai", "model": "gpt-5-mini", "unsandboxed": "yes"},
                             headers={"Origin": "http://localhost"})
        self.addCleanup(r.close)
        self.assertEqual(r.status_code, 302)
        (plan,) = self.started
        self.assertEqual((plan.runner, plan.host, plan.key_var), ("standard", None, "OPENAI_API_KEY"))
        self.assertIn("conform fake --model gpt-5-mini --provider openai --stamp ", plan.script)
        self.assertNotIn("sk-test", plan.script)
        self.assertTrue(r.headers["Location"].endswith("/job/" + plan.jobs[0]["name"]))
        going = SimpleNamespace(plan=SimpleNamespace(name=ANY), state="running")          # a run of that very name, still going
        with patch.dict(execution.EXECUTIONS, {"going": going}):
            r = self.client.post("/agents/fake/check", data={"csrf": self.csrf(), "provider": "openai", "model": "gpt-5-mini", "unsandboxed": "yes"},
                                 headers={"Origin": "http://localhost"})
        self.addCleanup(r.close)
        self.assertEqual((r.status_code, r.headers["Location"], len(self.started)), (302, "/agents/fake", 1))
        with self.client.session_transaction() as s:
            self.assertTrue(any(kind == "error" and said.endswith(" is running already") for kind, said in s["_flashes"]), s["_flashes"])

    def test_container_checks_require_an_engine_and_record_the_backend(self):
        from web import execute
        for (kind, key), value in itertools.product((("agents", "fake"), ("modules", "fakemem")), ("container", "docker")):
            with self.subTest(kind=kind, backend=value), patch.object(execute, "docker_problem", return_value=None):
                response = self.client.post(f"/{kind}/{key}/check", data={"csrf": self.csrf(), "provider": "openai",
                                           "model": "m", "backend": value}, headers={"Origin": "http://localhost"})
                self.assertEqual(response.status_code, 302)
                plan = self.started[-1]
                self.assertTrue(plan.docker)
                self.assertIn("--backend container", plan.script)
                self.assertNotIn("--unsandboxed", plan.script)
        count = len(self.started)
        with patch.object(execute, "docker_problem", return_value="Start Docker first."):
            self.client.post("/agents/fake/check", data={"csrf": self.csrf(), "provider": "openai", "model": "m", "backend": "container"},
                             headers={"Origin": "http://localhost"})
        self.assertEqual(len(self.started), count)

    def versioned(self):
        """The fixture catalogue with the fake agent in two versions: 1.0 (the default, its proofs) and 2.0 (nothing proven)."""
        root = self.tmp / "catalogue"
        shutil.copytree(ROOT, root)
        path = root / "agents" / "fake" / "agent.json"
        d = json.loads(path.read_text())
        proven = d.pop("proven"); d.pop("offers")
        d["default"], d["upstream"] = "1.0", {"license": "MIT"}
        d["versions"] = {"2.0": {"upstream": {"origin": "experiment"}, "install": {"npm": ["fake-acp@2.0"]}, "proven": {}},
                         "1.0": {"install": {"npm": ["fake-acp@1.0"]}, "proven": proven}}
        path.write_text(json.dumps(d))
        self.stack.enter_context(patch.object(definitions, "load", lambda kind, root_=None, every=False: _LOAD(kind, str(root), every=every)))
        self.stack.enter_context(patch.object(definitions, "get", lambda kind, key, root_=None: _GET(kind, key, str(root))))

    def test_an_option_with_a_pattern_shows_its_example_not_the_pattern(self):
        root = self.tmp / "catalogue"
        shutil.copytree(ROOT, root)
        path = root / "agents" / "fake" / "agent.json"
        path.write_text(json.dumps(dict(json.loads(path.read_text()), options={"turns": {"summary": "Turns.", "pattern": "[1-9][0-9]{0,2}", "example": "40", "default": "10"}})))
        self.stack.enter_context(patch.object(definitions, "load", lambda kind, root_=None, every=False: _LOAD(kind, str(root), every=every)))
        self.stack.enter_context(patch.object(definitions, "get", lambda kind, key, root_=None: _GET(kind, key, str(root))))
        html = self.get("/agents/fake").get_data(as_text=True)
        self.assertIn("e.g. <code>40</code>", html)
        self.assertNotIn("[1-9]", html)

    def test_an_agent_with_versions_is_one_card_and_a_page_per_version(self):
        self.versioned()
        html = self.get("/agents").get_data(as_text=True)
        self.assertEqual(html.count('id="fake"'), 1)
        self.assertNotIn('Fake agent 1.0</a>', html)
        self.assertNotIn('Fake agent 1.0</span>', html)
        self.assertIn('data-f-origin="official&#10;experiment&#10;"', html)
        self.assertIn('data-filter-menu="origin"', html)
        self.assertIn('data-agent-version="fake"', html)                                     # versions are separate from the name
        table = self.get("/agents?view=table&v:fake=2.0").get_data(as_text=True)
        row = table[table.index('<tr id="fake"'):].split('</tr>')[0]
        self.assertEqual(row.count('data-agent-version="fake"'), 1)
        self.assertIn('data-sort="2.0"', row)
        self.assertIn('data-short-label="v2.0" selected', row)
        self.assertIn('href="/agents/fake?v=2.0"', row)
        self.assertIn('0/6', row)
        self.assertNotIn('2 versions', row)
        changed = self.get("/agents?v:fake=2.0").get_data(as_text=True)
        card = changed[changed.index('id="fake"'):].split('</article>')[0]
        self.assertIn('href="/agents/fake?v=2.0"', card)
        self.assertIn('<dd>0/6</dd>', card)
        self.assertIn('data-short-label="v2.0" selected', card)
        self.assertEqual(self.get("/agents?v:fake=missing").status_code, 404)
        html = self.get("/agents/fake").get_data(as_text=True)                          # the default
        self.assertIn('<nav class="std-versions"', html)
        self.assertIn('href="/agents/fake?v=1.0" aria-current="page"><b>1.0</b><small>2/6 kits passed · default <span class="origin-tag official">Official</span></small>', html)
        self.assertIn('href="/new-run?standard=fakebench&amp;other=fake@1.0"', html)
        html = self.get("/agents/fake?v=2.0").get_data(as_text=True)
        self.assertIn('aria-current="page"><b>2.0</b><small>0/6 kits passed <span class="origin-tag experiment">Experiment</span></small>', html)
        self.assertIn('href="/new-run?standard=fakebench&amp;other=fake@2.0"', html)      # no kit run yet: it runs all the same
        self.assertIn('<input type="hidden" name="version" value="2.0">', html)
        self.assertEqual(self.get("/agents/fake?v=9").status_code, 404)

    def test_check_proves_the_version_it_was_asked_for(self):
        self.versioned()
        r = self.client.post("/agents/fake/check", data={"csrf": self.csrf(), "provider": "openai", "model": "gpt-5-mini",
                                                         "unsandboxed": "yes", "version": "2.0"}, headers={"Origin": "http://localhost"})
        self.addCleanup(r.close)
        plan = self.started[0]
        self.assertIn("conform fake@2.0 --model gpt-5-mini", plan.script)
        self.assertTrue(plan.jobs[0]["name"].endswith("__fake-2.0"))
        self.assertTrue(plan.name.startswith("check-fake-2.0-"))

    def test_an_agent_with_acp_and_its_cli_shows_and_proves_either_way(self):
        root = self.tmp / "catalogue"
        shutil.copytree(ROOT, root)
        path = root / "agents" / "fake" / "agent.json"
        d = json.loads(path.read_text())
        d["start"]["command"] = ["python3", "{here}/cli.py", "{prompt}"]
        d["proven"]["cli"] = {"agent.task/v1": {"on": "2026-10-11", "passed": "3/3"}}
        path.write_text(json.dumps(d))
        self.stack.enter_context(patch.object(definitions, "load", lambda kind, root_=None, every=False: _LOAD(kind, str(root), every=every)))
        self.stack.enter_context(patch.object(definitions, "get", lambda kind, key, root_=None: _GET(kind, key, str(root))))
        html = self.get("/agents/fake").get_data(as_text=True)
        self.assertIn('<nav class="seg-toggle" aria-label="Interface"><a href="/agents/fake" aria-current="true">ACP</a>'
                      '<a href="/agents/fake?way=cli" aria-current="false">CLI</a></nav>', html)
        self.assertIn('<span class="std-tag">ACP</span><span class="std-tag">CLI</span>', html)          # a tag each way
        self.assertIn('href="/new-run?standard=fakebench&amp;other=fake"', html)          # ACP takes what fakebench needs
        cli = self.get("/agents/fake?way=cli").get_data(as_text=True)
        self.assertIn('<a href="/agents/fake?way=cli" aria-current="true">CLI</a>', cli)
        self.assertIn(">3/3</b>", cli)                                                        # its CLI's own proof
        self.assertIn('href="/new-run?standard=fakebench&amp;other=fake&amp;way=cli"', cli)  # agent.workspace/v1 not run that way: it runs
        self.assertIn('<input type="hidden" name="way" value="cli">', cli)
        r = self.client.post("/agents/fake/check", data={"csrf": self.csrf(), "provider": "openai", "model": "gpt-5-mini",
                                                         "unsandboxed": "yes", "way": "cli"}, headers={"Origin": "http://localhost"})
        self.addCleanup(r.close)
        plan = self.started[0]
        self.assertIn("conform fake --model gpt-5-mini --provider openai --stamp ", plan.script)
        self.assertIn(" --option way=cli ", plan.script)
        self.assertEqual({j["name"].rsplit("__", 1)[1] for j in plan.jobs}, {"fake-cli"})
        self.assertEqual([j["dataset"] for j in plan.jobs], ["agent-task-v1", "agent-workspace-v1", "agent-search-v1"])   # what its CLI can serve
        self.assertTrue(plan.name.startswith("check-fake-cli-"))

    def test_prove_its_ports_offers_only_the_providers_that_serve_what_it_speaks(self):
        # the fake agent speaks chat, which Anthropic does not serve: its command would refuse it
        with patch.dict(os.environ, {"ANTHROPIC_API_KEY": "sk-ant-test-0123456789"}):
            form = self.get("/agents/fake").get_data(as_text=True).split('<details class="std-check">')[1]
        self.assertIn('<select name="provider"><option value="openai">OpenAI</option></select>', form)
        with patch.dict(os.environ, {"ANTHROPIC_API_KEY": "sk-ant-test-0123456789", "OPENAI_API_KEY": ""}):
            form = self.get("/agents/fake").get_data(as_text=True).split('<details class="std-check">')[1]
        self.assertNotIn('name="provider"', form)
        self.assertIn("A key for OpenRouter, OpenAI or OpenAI-compatible is needed first", form)

    def test_check_refuses_without_the_yes_the_token_or_a_set_provider(self):
        csrf = self.csrf()
        for form in ({"csrf": csrf, "provider": "openai", "model": "m"},                               # an agent, no yes
                     {"csrf": csrf, "provider": "openrouter", "model": "m", "unsandboxed": "yes"},     # its key not set
                     {"csrf": csrf, "provider": "anthropic", "model": "m", "unsandboxed": "yes"}):     # set, and serves no chat
            with patch.dict(os.environ, {"ANTHROPIC_API_KEY": "sk-ant-test-0123456789"}):
                r = self.client.post("/agents/fake/check", data=form, headers={"Origin": "http://localhost"}); self.addCleanup(r.close)
            self.assertEqual(r.status_code, 302)
        r = self.client.post("/agents/fake/check", data={"provider": "openai", "model": "m", "unsandboxed": "yes"}); self.addCleanup(r.close)
        self.assertEqual(r.status_code, 403)
        self.assertEqual(self.started, [])


class BuilderStandard(unittest.TestCase):
    """The standard as a runner of the builder: offered after Harbor, its
    choices and reasons in the schema, compiled by the server for the preview
    and again for /run, on this machine, a host, or one shard per machine."""
    def setUp(self):
        self.stack = ExitStack(); self.addCleanup(self.stack.close)
        self.tmp = Path(tempfile.mkdtemp(prefix="nullius-std-builder-")); self.addCleanup(shutil.rmtree, self.tmp, True)
        self.stack.enter_context(patch.dict(web.app.config, TESTING=True))
        self.stack.enter_context(patch.dict(os.environ, {"HOSTS": "me@bench", "RUNS_DIR": str(self.tmp / "runs"), "OPENAI_API_KEY": "sk-test-0123456789",
                                                         "OPENROUTER_API_KEY": "", "MODEL_API_URL": ""}))
        self.stack.enter_context(patch.object(definitions, "load", fixture_load))
        self.stack.enter_context(patch.object(suites, "load", return_value=([], [])))          # a bundled suite's members are none of the fixture's
        self.stack.enter_context(patch.object(web.execute, "docker_problem", lambda: None))     # this machine's docker, said usable
        self.stack.enter_context(patch.dict(execution.EXECUTIONS, clear=True))
        self.started = []
        def start(ex):
            self.started.append(ex.plan)
            ex.state = "done"
            return ex
        self.stack.enter_context(patch.object(execution.Execution, "start", start))
        self.stack.enter_context(patch.object(web.shared, "adopt_runs", lambda runs, into="", **kw: None))
        self.client = web.app.test_client()
        r = self.client.get("/new-run"); self.addCleanup(r.close)
        self.schema = json.loads(re.search(r'<script id="nb-schema" type="application/json">(.*?)</script>', r.get_data(as_text=True), re.S).group(1))
        self.headers = {"Origin": "http://localhost", "X-CSRF-Token": self.schema["csrf"]}

    def post(self, url, body):
        r = self.client.post(url, data=json.dumps(body), content_type="application/json", headers=self.headers); self.addCleanup(r.close)
        return r

    def recipe(self, **kw):
        r = {"version": 1, "harness": "standard", "name": "fake-0101-120000", "title": "t", "benchmark": "fakebench", "dataset": "all", "other": "fake",
             "provider": "openai", "model": "gpt-5-mini", "limit": 2, "concurrency": 2, "unsandboxed": True, "where": "local"}
        r.update(kw)
        return r

    def test_the_schema_offers_the_standard_before_harbor_with_choices_only(self):
        self.assertEqual([x["key"] for x in self.schema["runners"]], ["standard", "harbor"])     # Nullius first
        st = self.schema["standard"]
        self.assertEqual([b["key"] for b in st["benchmarks"]], ["fakebench", "fakememo"])
        self.assertEqual(st["fits"]["fakebench"], {"fake": []})
        self.assertNotIn('"command"', json.dumps(st))

    def test_review_is_validated_on_the_server_without_script_exports(self):
        out = self.post("/new-run/runner", {"recipe": self.recipe()}).get_json()
        self.assertEqual(out["errors"], [])
        self.assertNotIn("artifacts", out)
        refused = self.post("/new-run/runner", {"recipe": self.recipe(unsandboxed=False)}).get_json()
        self.assertEqual(refused["errors"][0]["step"], 7)                                   # the Where step: local processes, or docker

    def test_a_recipe_of_a_runner_no_longer_offered_is_refused_by_name_and_nothing_starts(self):
        from nullius import providers
        native = {"version": 1, "harness": "longmemeval", "name": "lme", "dataset": "longmemeval_s", "where": "local"}
        r = self.post("/new-run/runner", {"recipe": native})
        self.assertEqual(r.status_code, 404)
        self.assertEqual(r.get_json()["errors"], [{"step": providers.STEP["runner"], "message": providers.GONE}])
        r = self.post("/run", {"name": "lme", "where": "local", "recipe": native})
        self.assertEqual((r.status_code, r.get_json()), (400, {"ok": False, "error": providers.GONE}))
        r = self.post("/new-run/prerequisites", {"recipe": native})
        self.assertEqual(r.get_json()["errors"], [providers.GONE])
        self.assertEqual(self.started, [])

    def test_run_compiles_again_and_never_reads_a_posted_script(self):
        body = {"name": "fake-0101-120000", "where": "local", "script": "rm -rf ~", "recipe": self.recipe()}
        r = self.post("/run", body)
        self.assertTrue(r.get_json()["ok"], r.get_json())
        plan = self.started[0]
        self.assertNotIn("rm -rf", plan.script)
        self.assertEqual((plan.runner, plan.jobs[0]["name"], plan.parts[0]["id"]), ("standard", "fake-0101-120000", "fake"))

    def test_a_host_in_settings_runs_it_there_and_several_machines_split_it(self):
        r = self.post("/run", {"name": "fake-0101-120000", "where": "me@bench", "recipe": self.recipe(where="me@bench")})
        self.assertTrue(r.get_json()["ok"], r.get_json())
        (plan,) = self.started
        self.assertEqual((plan.host.entry, plan.runner, plan.name, plan.docker), ("me@bench", "standard", "fake-0101-120000", False))
        self.started.clear()
        r = self.post("/run", {"name": "x", "where": ["local", "me@bench"], "recipe": self.recipe(where=["local", "me@bench"], backend="container")})
        self.assertTrue(r.get_json()["ok"], r.get_json())
        self.assertEqual([(p.host.entry if p.host else "local", p.name, p.docker) for p in self.started],
                         [("local", "fake-0101-120000-shard-1of2", True), ("me@bench", "fake-0101-120000-shard-2of2", True)])
        self.assertIn("--shard 2/2 --launch fake-0101-120000", self.started[1].parts[0]["script"])
        self.assertEqual(len(r.get_json()["runs"]), 2)

    def test_an_offline_recipe_on_a_public_endpoint_is_refused_at_where_and_never_started(self):
        offline = self.recipe(provider="custom", backend="container", unsandboxed=False, network="offline")
        with patch.dict(os.environ, {"MODEL_API_URL": "http://93.184.216.34:8000/v1"}), patch.dict(web.execute._OUTSIDE, clear=True):
            (error,) = self.post("/new-run/runner", {"recipe": offline}).get_json()["errors"]
            self.assertEqual(error["step"], 7)
            self.assertIn("93.184.216.34 is a public address (93.184.216.34): choose Model only", error["message"])
            started = self.post("/run", {"where": "local", "name": "fake-0101-120000", "recipe": offline})
            self.assertEqual((started.status_code, started.get_json()["error"]), (400, error["message"]))
            self.assertEqual(self.post("/new-run/runner", {"recipe": dict(offline, network="model")}).get_json()["errors"], [])
        with patch.dict(os.environ, {"MODEL_API_URL": "http://10.0.0.7:8000/v1"}), patch.dict(web.execute._OUTSIDE, clear=True):
            self.assertEqual(self.post("/new-run/runner", {"recipe": offline}).get_json()["errors"], [])      # a private network's
        self.assertEqual(self.started, [])

    def test_run_refuses_a_host_a_misfit_and_an_unset_provider(self):
        for body, why in (({"where": ["local", "you@elsewhere"], "recipe": self.recipe(where=["local", "you@elsewhere"])}, "not one of the hosts in Settings"),
                          ({"where": "local", "recipe": self.recipe(other="fakemem")}, "Choose an agent"),
                          ({"where": "local", "recipe": self.recipe(provider="openrouter")}, "OPENROUTER_API_KEY")):
            r = self.post("/run", dict(body, name="fake-0101-120000"))
            self.assertEqual(r.status_code, 400)
            self.assertIn(why, r.get_json()["error"])
        self.assertEqual(self.started, [])


class StandardPieces(unittest.TestCase):
    """What the pages say of the standard beyond a pair: an agent's options,
    fidelity and proofs by kit and backend; the Where step's backend, refused
    where docker cannot run; a benchmark's proofs as chips by source, and its
    Prove it, a run of this machine handed no key when nothing calls a model."""
    def setUp(self):
        self.stack = ExitStack(); self.addCleanup(self.stack.close)
        self.tmp = Path(tempfile.mkdtemp(prefix="nullius-std-pieces-")); self.addCleanup(shutil.rmtree, self.tmp, True)
        self.stack.enter_context(patch.dict(web.app.config, TESTING=True))
        self.stack.enter_context(patch.dict(os.environ, {"HOSTS": "me@bench", "RUNS_DIR": str(self.tmp / "runs"), "OPENAI_API_KEY": "sk-test-0123456789",
                                                         "OPENROUTER_API_KEY": "", "MODEL_API_URL": ""}))
        self.stack.enter_context(patch.object(web.execute, "docker_problem", lambda: None))
        self.stack.enter_context(patch.dict(execution.EXECUTIONS, clear=True))
        self.started = []
        def start(ex):
            self.started.append(ex.plan)
            ex.state = "done"
            return ex
        self.stack.enter_context(patch.object(execution.Execution, "start", start))
        self.stack.enter_context(patch.object(web.shared, "adopt_runs", lambda runs, into="", **kw: None))
        self.client = web.app.test_client()

    def get(self, url):
        r = self.client.get(url); self.addCleanup(r.close)
        return r

    def fixture(self, **agent):
        """The fixture catalogue with the fake agent given ``agent``'s fields and fakebench two controls."""
        root = self.tmp / "catalogue"
        shutil.copytree(ROOT, root)
        a = root / "agents" / "fake" / "agent.json"
        a.write_text(json.dumps(dict(json.loads(a.read_text()), **agent)))
        b = root / "benchmarks" / "fakebench" / "standard.json"
        b.write_text(json.dumps(dict(json.loads(b.read_text()), controls={"nop": {"source": "nullius", "from": "Nothing runs."},
                                                                           "oracle": {"source": "adapter", "from": "Harbor's solution."}})))
        self.stack.enter_context(patch.object(definitions, "load", lambda kind, root_=None, every=False: _LOAD(kind, str(root), every=every)))
        self.stack.enter_context(patch.object(definitions, "get", lambda kind, key, root_=None: _GET(kind, key, str(root))))

    def test_an_agents_page_names_its_ports_shows_kit_backend_fidelity_and_options(self):
        self.fixture(options={"effort": {"summary": "How hard it thinks.", "default": "medium", "values": ["low", "medium", "high"]},
                              "web_tools": {"summary": "Its web search.", "default": "default", "values": ["default", "off"],
                                            "names": {"default": "On", "off": "Off"}}},
                     proven={"agent.task/v1": {"on": "2026-10-10", "passed": "1/1", "kit_version": 1, "backend": "docker"},
                             "agent.workspace/v1": {"on": "2026-10-10", "passed": "1/1"},
                             "fidelity": {"verdict": "same", "on": "2026-10-12", "model": "m", "passes": 2, "differs": []}})
        html = self.get("/agents/fake").get_data(as_text=True)
        self.assertRegex(html, r'<b class="std-portname"[^>]*><a href="/kits/agent-tools-v1">MCP tools</a></b> <code class="std-portid">agent.tools/v1</code>')
        self.assertIn("kit v1, container", html)                                    # in the title: no date, model or kit as text; docker its earlier name
        self.assertIn("ACP = its own CLI <svg class=\"ic\" aria-hidden=\"true\"><use href=\"#i-check\"/></svg>", html)
        self.assertIn("<code>effort</code> <span class=\"std-tag\">medium (its default)</span><small>takes low, medium, high</small>", html)
        self.assertIn("<code>web_tools</code> <span class=\"std-tag\">On (its default)</span><small>takes On, Off</small>", html)

    def test_an_agents_page_names_the_fields_its_own_cli_differs_in(self):
        self.fixture(proven={"agent.task/v1": {"on": "2026-10-10", "passed": "1/1"}, "agent.workspace/v1": {"on": "2026-10-10", "passed": "1/1"},
                             "fidelity": {"verdict": "differs", "model": "m", "passes": 2,
                                          "differs": [{"field": "thinking.display", "acp": ['"updates"'], "cli": ['"omitted"']},
                                                      {"field": "tools[Bash]", "acp": ["sha256:a"], "cli": ["sha256:b"]}]}})
        html = self.get("/agents/fake").get_data(as_text=True)
        self.assertIn("ACP ≠ its own CLI: differs", html)
        self.assertIn("<li><code>thinking.display</code></li><li><code>tools[Bash]</code></li>", html)                 # the fields cli fidelity names, not their records

    SKILLS = {"agent.tools/v1": {"on": "2026-10-12", "passed": "2/2", "kit_version": 2, "repeat": 3,
                                 "skills": {"decoys": {"passed": "1/3", "ok": False}, "chain": {"passed": "3/3", "ok": True},
                                            "retry": {"passed": "0/3", "ok": False}}}}

    def test_an_agents_page_shows_each_skill_of_a_port_under_it(self):
        self.fixture(offers=["agent.tools/v1"], proven=self.SKILLS)
        html = self.get("/agents/fake").get_data(as_text=True)
        line = re.search(r'<details class="std-skills-list">(.*?)</details>', html, re.S).group(1)
        self.assertIn('<summary>Skills <span class="muted small">1/3</span></summary>', line)
        self.assertIn('<li class="std-fidelity no" title="decoys · 1/3">chooses the right tool among similar ones <svg class="ic" aria-label="Not proven"><use href="#i-x-circle"/></svg></li>', line)   # its id and count in the title
        self.assertIn('<li class="std-fidelity ok" title="chain · 3/3">feeds one tool&#39;s answer into the next, three times over <svg class="ic" aria-label="Passed"><use href="#i-check"/></svg></li>', line)

    def test_the_builder_gets_the_skills_and_a_benchmark_needing_one_shows_who_lacks_it(self):
        self.fixture(offers=["agent.tools/v1"], proven=self.SKILLS)
        b = self.tmp / "catalogue" / "benchmarks" / "fakebench" / "standard.json"
        b.write_text(json.dumps(dict(json.loads(b.read_text()), needs=["agent.tools/v1"], needs_skills={"agent.tools/v1": ["decoys"]})))
        html = self.get("/new-run").get_data(as_text=True)
        schema = json.loads(re.search(r'<script id="nb-schema" type="application/json">(.*?)</script>', html, re.S).group(1))
        fake = next(a for a in schema["standard"]["agents"] if a["base"] == "fake")
        tools = fake["kits"]["agent.tools/v1"]
        self.assertEqual(tools["label"], "MCP tools")
        self.assertEqual([(s["id"], s["shown"], s["passed"]) for s in tools["skills"]],
                         [("decoys", False, "1/3"), ("chain", True, "3/3"), ("retry", False, "0/3")])
        self.assertEqual(schema["standard"]["fits"]["fakebench"]["fake"], [])          # a skill not shown is a score: it still runs
        grid = self.get("/new-run/agents?benchmark=fakebench").get_data(as_text=True)          # the agent step draws a skill not shown, as a tick
        card = grid[grid.index('id="pick-fake"'):]
        self.assertIn('<span class="nb-tick no" title="chooses the right tool among similar ones">decoys<svg class="ic" aria-hidden="true"><use href="#i-x-circle"/></svg></span>', card[:card.index("</article>")])

    def test_the_builder_is_given_the_controls_their_proofs_and_whether_docker_runs_here(self):
        from nullius.standard.backends import boat
        self.fixture()
        with patch.object(boat, "unusable", lambda here=True: "no Boat API key: set it in Settings → Sandbox"):
            html = self.get("/new-run").get_data(as_text=True)
        schema = json.loads(re.search(r'<script id="nb-schema" type="application/json">(.*?)</script>', html, re.S).group(1))
        ds = schema["standard"]["benchmarks"][0]["datasets"][0]
        self.assertEqual([(c["key"], c["source"], c["proven"], c["failed"]) for c in ds["controls"]],
                         [("nop", "nullius", None, None), ("oracle", "adapter", None, None)])
        # no benchmark here needs a machine setup
        sizes = [{"key": "small", "label": "Small", "spec": "2 vCPU, 4 GB", "memory_gb": 4, "why": None},
                 {"key": "default", "label": "Default", "spec": "4 vCPU, 8 GB", "memory_gb": 8, "why": None},
                 {"key": "large", "label": "Large", "spec": "", "memory_gb": None, "why": None},
                 {"key": "xlarge", "label": "XLarge", "spec": "", "memory_gb": None, "why": None}]
        here = schema["standardHere"]
        # a container run's network tiers, none first, and an allowlist's presets, each by its name; what a tier sets of an agent
        self.assertEqual(([(t["key"], t["label"]) for t in here.pop("networkTiers")], [(p["key"], p["label"]) for p in here.pop("networkPresets")]),
                         ([("", "As granted"), ("offline", "Offline"), ("model", "Model only"), ("allowlist", "Allowlist")],
                          [("registries", "Package registries"), ("licences", "Licence servers")]))
        self.assertEqual(here.pop("networkAgentOptions"), {"web_tools": "off"})
        self.assertEqual(here, {"docker": None, "boat": "no Boat API key: set it in Settings → Sandbox",
                                "boatSizes": sizes, "boatSlots": None, "boatKey": False, "licences": {}, "host": {}})

    def test_the_builder_offers_the_boat_sizes_and_vms_at_once_its_account_says(self):
        from nullius.standard.backends import boat
        self.fixture()
        account = {"types": {"small": None, "default": None, "large": "not during the free trial"}, "slots": 2}
        with patch.object(boat, "unusable", lambda here=True: None), patch.object(web.execute, "boat_account", lambda: account):
            html = self.get("/new-run").get_data(as_text=True)
        here = json.loads(re.search(r'<script id="nb-schema" type="application/json">(.*?)</script>', html, re.S).group(1))["standardHere"]
        self.assertEqual(here["boatSlots"], 2)
        self.assertEqual([(z["key"], z["why"]) for z in here["boatSizes"]],
                         [("small", None), ("default", None), ("large", "not during the free trial")])     # xlarge: not the account's

    def test_docker_is_refused_on_the_where_step_with_this_machines_reason(self):
        self.fixture()
        self.stack.enter_context(patch.object(web.execute, "docker_problem", lambda: "docker is not installed"))
        r = self.get("/new-run")
        csrf = json.loads(re.search(r'<script id="nb-schema" type="application/json">(.*?)</script>', r.get_data(as_text=True), re.S).group(1))["csrf"]
        recipe = {"version": 1, "harness": "standard", "name": "fake-0101-120000", "title": "t", "benchmark": "fakebench", "dataset": "all",
                  "other": "fake", "provider": "openai", "model": "gpt-5-mini", "limit": 2, "concurrency": 2, "where": "local", "backend": "container"}
        headers = {"Origin": "http://localhost", "X-CSRF-Token": csrf}
        out = self.client.post("/new-run/runner", data=json.dumps({"recipe": recipe}), content_type="application/json", headers=headers).get_json()
        self.assertEqual([e["step"] for e in out["errors"]], [7])
        self.assertIn("docker is not installed", out["errors"][0]["message"])
        r = self.client.post("/run", data=json.dumps({"recipe": recipe}), content_type="application/json", headers=headers); self.addCleanup(r.close)
        self.assertEqual(r.status_code, 400)
        ok = self.client.post("/new-run/runner", data=json.dumps({"recipe": dict(recipe, where="me@bench")}), content_type="application/json",
                              headers=headers).get_json()
        self.assertEqual(ok["errors"], [])                                              # a host's docker is the host's to check
        self.assertIn("container backend", str(ok["review"]))
        self.assertEqual(self.started, [])

    def test_the_recipe_core_keeps_backend_options_machines_and_lets_a_control_run_keyless(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("Node is required for the recipe core")
        import subprocess
        self.fixture()
        html = self.get("/new-run").get_data(as_text=True)
        schema = json.loads(re.search(r'<script id="nb-schema" type="application/json">(.*?)</script>', html, re.S).group(1))
        core = Path(__file__).resolve().parents[1] / "static" / "builder" / "command-builder-core.js"
        program = ("const C=require(" + json.dumps(str(core)) + ")(" + json.dumps(schema) + ");\n"
                   "const r=C.fromJSON({version:1,harness:'standard',benchmark:'fakebench',other:'fake',where:['local','me@bench'],backend:'docker',options:{effort:'high',bad:3}});\n"
                   "const c=C.createStandard('fakebench','nop');\n"
                   "const m=C.fromJSON({version:1,harness:'standard',benchmark:'fakebench',others:['fake','nop'],options:{fake:{effort:'low'},gone:{x:'y'}}});\n"
                   "process.stdout.write(JSON.stringify({where:C.whereList(r),label:C.whereLabel(r),backend:r.backend,options:r.options,others:r.others,many:m.others,manyOptions:m.options,mixedKeyless:C.standardKeyless(m),"
                   "keyless:C.standardKeyless(c),agentKeyless:C.standardKeyless(r),controls:C.standardOthers(c).filter(o=>o.control).map(o=>o.source)}));")
        out = json.loads(subprocess.run([node, "-"], input=program, check=True, capture_output=True, text=True).stdout)
        self.assertEqual(out, {"where": ["local", "me@bench"], "label": "This machine + me@bench", "backend": "container", "options": {"fake": {"effort": "high"}},
                               "others": ["fake"], "many": ["fake", "nop"], "manyOptions": {"fake": {"effort": "low"}}, "mixedKeyless": False,   # a recipe from before: its one agent's options
                               "keyless": True, "agentKeyless": False, "controls": ["nullius", "adapter"]})

    def test_a_recipe_or_link_naming_a_version_by_its_former_name_opens_that_version(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("Node is required for the recipe core")
        import subprocess
        self.fixture()
        html = self.get("/new-run").get_data(as_text=True)
        schema = json.loads(re.search(r'<script id="nb-schema" type="application/json">(.*?)</script>', html, re.S).group(1))
        next(a for a in schema["standard"]["agents"] if a["key"] == "fake")["was"] = ["fake@0.1"]
        core = Path(__file__).resolve().parents[1] / "static" / "builder" / "command-builder-core.js"
        program = ("const C=require(" + json.dumps(str(core)) + ")(" + json.dumps(schema) + ");\n"
                   "const r=C.fromJSON({version:1,harness:'standard',benchmark:'fakebench',others:['fake@0.1'],options:{'fake@0.1':{effort:'low'}}});\n"
                   "const p=C.prefill({standard:'fakebench',other:'fake@0.1'});\n"
                   "process.stdout.write(JSON.stringify({others:r.others,options:r.options,linked:p.others}));")
        out = json.loads(subprocess.run([node, "-"], input=program, check=True, capture_output=True, text=True).stdout)
        self.assertEqual(out, {"others": ["fake"], "options": {"fake": {"effort": "low"}}, "linked": ["fake"]})

    def test_a_benchmark_page_shows_its_proofs_as_plain_chips_their_source_in_the_title(self):
        html = self.get("/benchmarks/gsm8k").get_data(as_text=True)
        panel = html[html.index('id="standard"'):html.index('id="datasets"')]
        self.assertIn("from the authors:", panel)                                      # the source is in the chip's title
        self.assertIn("made by Nullius:", panel)
        self.assertNotIn("Nullius-made", panel); self.assertNotIn("std-src-", panel)    # not a word a reader has to decode
        self.assertIn("<b>stable</b>", panel); self.assertIn("<b>no leak</b>", panel)
        self.assertIn('action="/benchmarks/gsm8k/prove"', panel)
        self.assertIn("No model calls or key required.", panel)
        self.assertIn('<select name="dataset"><option value="">All datasets</option><option value="test">GSM8K test</option>'
                      '<option value="platinum">GSM8K-Platinum</option></select>', panel)      # two datasets: a choice
        html = self.get("/benchmarks/humaneval").get_data(as_text=True)
        panel = html[html.index('id="standard"'):html.index('id="datasets"')]
        self.assertIn('type="hidden" name="dataset" value="humaneval"', panel)                # a single one: a fixed value
        self.assertNotIn('<select name="dataset">', panel)

    def test_run_control_checks_offers_only_the_providers_its_judge_speaks(self):
        def panel():
            html = self.get("/benchmarks/browsecomp").get_data(as_text=True)
            return html[html.index('id="standard"'):html.index('id="datasets"')]
        with patch.dict(os.environ, {"ANTHROPIC_API_KEY": "sk-ant-test-0123456789"}):
            got = panel()
            self.get("/benchmarks/browsecomp")
            with self.client.session_transaction() as s:
                csrf = s["csrf"]
            r = self.client.post("/benchmarks/browsecomp/prove", data={"csrf": csrf, "provider": "anthropic", "limit": "1"},
                                 headers={"Origin": "http://localhost"}); self.addCleanup(r.close)
        self.assertIn('<select name="provider"><option value="openai">OpenAI</option></select>', got)      # Anthropic serves no chat
        self.assertEqual((r.status_code, self.started), (302, []))                                       # a refused one never starts
        with self.client.session_transaction() as s:
            self.assertIn("does not serve what BrowseComp", str(s["_flashes"]))
        with patch.dict(os.environ, {"ANTHROPIC_API_KEY": "sk-ant-test-0123456789", "OPENAI_API_KEY": ""}):
            got = panel()
        self.assertNotIn('name="provider"', got)
        self.assertIn("The judge needs a key for OpenRouter, OpenAI or OpenAI-compatible first", got)
        self.assertNotIn(">Run checks</button>", got)

    def test_selected_proofs_are_shown_beside_dataset_proofs(self):
        from nullius.standard.proofs import prove
        from nullius.standard.pages import recipe
        b = definitions.get("benchmark", "gsm8k")
        selection = {"name": "available.txt", "sha256": "a" * 64, "units": ["one"], "selected": ["one"]}
        b["proven"] = prove._merged(b.get("proven") or {}, {"test": {
            "oracle": {"ok": True, "passed": "1/1", "units": 1, "selection": selection},
            "nop": {"ok": False, "passed": "1/1", "units": 1, "selection": selection, "problems": ["unexpected pass"]}}})
        real = recipe.page_of
        def page(key):
            data = real(key)
            if key == "gsm8k":
                data["datasets"][0]["selections"] = prove.selections_of(b, "test")
            return data
        with patch.object(recipe, "page_of", side_effect=page):
            response = self.get("/benchmarks/gsm8k")
        self.assertEqual(response.status_code, 200)
        html = response.get_data(as_text=True)
        self.assertIn("Selected units", html)
        self.assertIn("available.txt", html)
        self.assertIn("sha256 " + "a" * 64, html)
        self.assertIn("unexpected pass", html)
        self.assertIn('name="units_file"', html)

    def test_prove_it_starts_cli_prove_here_handed_no_key(self):
        self.get("/benchmarks/gsm8k")
        with self.client.session_transaction() as s:
            csrf = s["csrf"]
        r = self.client.post("/benchmarks/gsm8k/prove", data={"csrf": csrf, "dataset": "test", "limit": "2", "units_file": "/tmp/available tasks.txt"}, headers={"Origin": "http://localhost"})
        self.addCleanup(r.close)
        self.assertEqual(r.status_code, 302)
        (plan,) = self.started
        self.assertTrue(plan.keyless)
        self.assertEqual(plan.runner, "standard")
        self.assertIn('runpy.run_module("nullius.standard.cli"', plan.script)
        self.assertIn("exec nullius standard prove gsm8k --dataset test --limit 2", plan.script)
        self.assertIn("--units '/tmp/available tasks.txt'", plan.script)
        self.assertIn("--from-run", plan.script)
        self.assertEqual([j["agent"] for j in plan.jobs], ["nop", "oracle"])
        self.assertTrue(r.headers["Location"].endswith("/job/" + plan.jobs[0]["name"]))
        r = self.client.post("/benchmarks/gsm8k/prove", data={"dataset": "test"}); self.addCleanup(r.close)
        self.assertEqual(r.status_code, 403)                                             # no form token
        self.assertEqual(len(self.started), 1)
        going = SimpleNamespace(plan=SimpleNamespace(name=ANY), state="running")          # a run of that very name, still going
        with patch.dict(execution.EXECUTIONS, {"going": going}):
            r = self.client.post("/benchmarks/gsm8k/prove", data={"csrf": csrf, "dataset": "test", "limit": "2"}, headers={"Origin": "http://localhost"})
        self.addCleanup(r.close)
        self.assertEqual((r.status_code, r.headers["Location"], len(self.started)), (302, "/benchmarks/gsm8k#standard", 1))
        with self.client.session_transaction() as s:
            self.assertTrue(any(kind == "error" and said.endswith(" is running already") for kind, said in s["_flashes"]), s["_flashes"])


if __name__ == "__main__":
    unittest.main()
