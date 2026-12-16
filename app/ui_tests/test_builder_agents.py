"""The builder's Setup step grid (/new-run/agents): the card toolkit's pick cards for one benchmark, from the
entries the Agents page lists, filtered by structural compatibility rather than kit scores."""
import argparse
import io
import json
import os
import re
import shutil
import tempfile
import unittest
from contextlib import redirect_stdout
from unittest.mock import patch

from nullius.standard import cli
from nullius.standard.contract import definitions
from .test_routes import Elements, web


class AgentGrid(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.mkdtemp(prefix="nullius-grid-")
        self.addCleanup(shutil.rmtree, tmp, True)
        env = patch.dict(os.environ, {"NULLIUS_HOME": tmp, "HOSTS": "", "RUNS_DIR": os.path.join(tmp, "runs")})
        env.start(); self.addCleanup(env.stop)
        os.environ.pop("NULLIUS_CATALOGUE", None)
        self.client = web.app.test_client()

    def grid(self, ref):
        r = self.client.get("/new-run/agents?benchmark=" + ref)
        self.assertEqual(r.status_code, 200, ref)
        html = r.get_data(as_text=True)
        cards = {m.group(1): m.group(0) for m in re.finditer(r'<article class="bench-card".*?data-pick="([^"]+)".*?</article>', html, re.S)}
        return html, cards

    def schema(self):
        html = self.client.get("/new-run").get_data(as_text=True)
        return json.loads(re.search(r'<script id="nb-schema" type="application/json">(.*?)</script>', html, re.S).group(1))["standard"]

    def test_its_choices_are_the_builders_fitting_pairs_for_every_benchmark(self):
        st = self.schema()
        offered = {o["key"] for o in st["agents"] + st["modules"]}
        for b in (b for b in st["benchmarks"] if not b.get("suite")):     # suites use their selected members' plan
            with self.subTest(b["key"]):
                _, cards = self.grid(b["key"])
                fits = {k: v for k, v in st["fits"][b["key"]].items() if k in offered}
                self.assertEqual({k for k in cards if k != "original"}, {k for k, why in fits.items() if not why})
                disabled = {k for k, c in cards.items()
                            if any(tag == "button" and "data-pick" in attrs and "disabled" in attrs
                                   for tag, attrs in Elements(c).elements)}
                self.assertEqual(disabled, set())

    def test_the_version_procedure_is_first_and_other_benchmarks_agents_are_absent(self):
        _, cards = self.grid("gsm8k")
        self.assertEqual(list(cards)[0], "original")
        self.assertIn(">Model only</button>", cards["original"])                                    # named as its settings tab
        compatible = [card for ref, card in cards.items() if ref.split("@", 1)[0] == "codex"]
        self.assertTrue(compatible)                         # a Models subject still offers compatible agents
        self.assertTrue(all(' disabled' not in card for card in compatible))
        _, cards = self.grid("locomo@full")
        self.assertIn(">Benchmark pipeline</button>", cards["original"])                            # the version's, no commit
        for c in cards.values():                                                            # origin, protocol, source: filters
            self.assertNotIn("origin-tag", c); self.assertNotIn("std-tag", c.replace('<span class="std-tag">Default</span>', ""))
        html, mem = self.grid("longmemeval")
        self.assertIn("mem0@2.2.1", mem)                                                # each version its card
        self.assertFalse(any(k.startswith("osworld") for k in cards))

    def test_zero_and_unrun_kits_still_offer_structurally_fitting_agents_as_the_cli_does(self):
        for record, note in ((None, "not run"), ({"ok": False, "passed": "0/2"}, "0/2 failed")):
            with self.subTest(record=record), patch.object(definitions, "kit_result", return_value=record):
                _, cards = self.grid("gsm8k")
                codex = [c for k, c in cards.items() if k.split("@", 1)[0] == "codex"]
                self.assertTrue(codex)
                self.assertTrue(all("disabled" not in c and ("0/2" if record else "not run") in c for c in codex))
                self.assertNotIn("mini-swe-agent", cards)             # no task port, independently of its kit result
                out = io.StringIO()
                with redirect_stdout(out):
                    self.assertEqual(cli.cmd_fit(argparse.Namespace(benchmark="gsm8k")), 0)
                self.assertIn("✓ codex", out.getvalue())
                self.assertIn(note, out.getvalue())
                self.assertIn("✗ mini-swe-agent", out.getvalue())       # explicit fit diagnostics remain complete
        self.assertIn("mini-swe-agent", self.client.get("/agents").get_data(as_text=True))

    def test_setup_choices_match_each_benchmark_version_and_stay_outside_agent_filters(self):
        st = self.schema()
        for base in st["benchmarks"]:
            for b in [base] + [v["page"] for v in base.get("versions", []) if v.get("page")]:
                html, cards = self.grid(b["ref"])
                own = any(a.get("benchmark") == b["key"] for a in st["agents"])
                if own:
                    from nullius.standard.contract import definitions
                    resolved = definitions.get("benchmark", b["ref"])
                    model = definitions.own_agents(resolved)[0]["models"][0]
                    participant, why = definitions.setup(resolved, "original", model)
                    with self.subTest(b["ref"]):
                        self.assertEqual(why, "")
                        self.assertTrue(all(s["answerer"] == participant["answerer"] for s in b["setups"]))
                if b["setups"] and not own:
                    with self.subTest(b["ref"]):
                        self.assertIn(b["procedure"], cards["original"])
                        # The default stays visible when an agent search or filter has no matches.
                        self.assertLess(html.index('data-pick="original"'), html.index('id="nb-agents"'))
                else:
                    self.assertNotIn("original", cards)

    def test_grid_interfaces_are_structural_and_kit_notes_are_for_the_preferred_one(self):
        st = self.schema()
        def record(d, port):
            return {"ok": False, "passed": "0/2" if d.get("_way") == "cli" else "0/9"}
        with patch.object(definitions, "kit_result", side_effect=record):
            for bench, expected in (("gsm8k", ["acp", "cli"]), ("webvoyager", ["cli"]), ("osworld2", ["cli"]), ("coverage", ["cli"])):
                for view in ("cards", "table"):
                    with self.subTest(bench=bench, view=view):
                        html, cards = self.grid(bench + "&view=" + view)
                        container = next(attrs for tag, attrs in Elements(html).elements
                                         if attrs.get("id") == "pick-pi")
                        self.assertEqual(json.loads(container["data-ways"]), expected)
                        self.assertEqual(st["ways"][bench]["pi"], expected)
                        if view == "cards":
                            self.assertIn("0/9" if bench == "gsm8k" else "0/2", cards["pi"])
                            self.assertNotIn("0/2" if bench == "gsm8k" else "0/9", cards["pi"])
                            if bench == "osworld2":
                                self.assertNotIn("jiuwenswarm@0.2.7", cards)  # computer is genuinely absent
                                self.assertNotIn("jiuwenswarm@0.2.8", cards)
        _, cards = self.grid('coverage&members=["swe-bench-verified.verified"]')
        self.assertNotIn("data-ways", cards["mini-swe-agent"])   # its CLI is not an Interface option

    def test_benchmark_agents_identify_their_source_on_the_card(self):
        _, cards = self.grid("mypcbench")
        for key in ("mypcbench:claude-cuabash", "mypcbench:openai-cuabash", "mypcbench:qwen-cuabash", "mypcbench:qwen-cua"):
            self.assertIn('<span class="bench-harness">Benchmark agent · MyPCBench</span>', cards[key])
        for key in ("claude-code", "codex"):
            matches = [card for ref, card in cards.items() if ref.split("@", 1)[0] == key]
            self.assertTrue(matches, key)
            for card in matches:
                self.assertNotIn("Benchmark agent", card)

    def test_every_protocol_a_card_shows_is_a_choice_of_its_filter(self):
        html, cards = self.grid("gsm8k")
        shown = {v for vs in re.findall(r'data-f-protocol="([^"]*)"', html) for v in vs.split("&#10;") if v}
        menu = re.search(r'<fieldset data-filter-menu="protocol">.*?</fieldset>', html, re.S).group(0)
        self.assertEqual(set(re.findall(r'data-value="([^"]+)"', menu)), shown)
        self.assertIn('data-f-protocol="ACP&#10;CLI&#10;"', cards["claude-code@2.1.331"])  # each way a value: either filter keeps it

    def test_its_table_view_picks_as_its_cards_do(self):
        cards, _ = self.grid("osworld1")
        self.assertIn('href="/new-run/agents?benchmark=osworld1&amp;view=table" aria-label="Table"', cards)    # the toggle, cards by default
        r = self.client.get("/new-run/agents?benchmark=osworld1&view=table")
        self.assertEqual(r.status_code, 200)
        html = r.get_data(as_text=True)
        self.assertIn('<table class="grid sortable tools snug" id="nb-agents" data-table>', html)
        self.assertNotIn("data-cards", html)
        self.assertIn('<td data-col="_pick" class="pick-col sticky-col"><input type="checkbox" data-pick="osworld1:openai-cua" aria-label="OpenAI CUA"></td>', html)
        self.assertIn('<input type="checkbox" data-pick="goose@1.53.0" aria-label="Goose 1.53.0">', html)               # over ACP: no kit refuses it
        self.assertNotIn('data-pick="osworld2:m3"', html)                  # another benchmark's own
        self.assertNotIn("data-check-all", html)                                                        # one at a time: no box ticks them all
        self.assertIn('<th data-col="_pick" scope="col" class="pick-col sticky-col"><span class="sr">Chosen</span></th>', html)   # as narrow as a check column
        self.assertIn('#nb-agents > * > tr > :nth-child(2) { width: auto;', html)                        # Name takes the spare width, not the box
        self.assertNotIn("pick-check", html)                                                            # the box is the mark
        self.assertNotIn("/static/catalogue/agents/goose.svg</td>", html)                              # its logo beside its name, not a column
        heads = re.findall(r'<th data-col="(\w+)"', html)
        self.assertEqual(heads[:3], ["_pick", "title", "protocol"])                                  # no empty Why not column

    def test_an_unknown_benchmark_is_not_found_and_the_page_loads_the_toolkit(self):
        self.assertEqual(self.client.get("/new-run/agents?benchmark=nope").status_code, 404)
        page = self.client.get("/new-run").get_data(as_text=True)
        self.assertIn("/static/tables.js", page)
        self.assertIn("/static/catalogue/catalogue.css", page)


if __name__ == "__main__":
    unittest.main()
