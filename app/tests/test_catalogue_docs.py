"""The Supported pages say what the catalogue holds: each section's README
block and each entry's page are what `app/tests/catalogue_docs.py` renders
from the definitions now.

A definition added, a version pinned, a port proven or an option declared
without the pages following fails here; `python3 app/tests/catalogue_docs.py
--write` refreshes them, to be committed with the change.
"""
from __future__ import annotations

import unittest

from nullius.catalogue import catalog
from nullius.standard.contract import definitions
from tests import catalogue_docs


class SupportedPages(unittest.TestCase):
    def test_agent_option_rows_group_only_versions_with_the_same_choices(self):
        shared = {"summary": "Shared setting.", "values": ["off", "on"], "default": "off"}
        versions = [dict(key="sample", label="Sample", _ref=f"sample@{v}", _version=v, _default="3",
                         upstream={"version": v}, options={"shared": shared, "effort": dict(shared, **changes)})
                    for v, changes in [("3", {"values": ["off", "on", "max"]}), ("2", {}), ("1", {})]]
        page = catalogue_docs.render_agent_page(versions)
        rows = [line for line in page.splitlines() if line.startswith("| `effort`")]
        self.assertEqual(len(rows), 2)
        self.assertIn("`max`", rows[0])
        self.assertIn("`sample@3`", rows[0])
        self.assertNotIn("`sample@2`", rows[0])
        self.assertNotIn("`max`", rows[1])
        self.assertIn("`sample@2`", rows[1])
        self.assertIn("`sample@1`", rows[1])
        self.assertNotIn("every version", "\n".join(rows))
        self.assertIn("every version", next(line for line in page.splitlines() if line.startswith("| `shared`")))

    def test_the_generated_files_are_current(self):
        self.assertEqual(catalogue_docs.stale(), [],
                         "run: python3 app/tests/catalogue_docs.py --write")

    def test_the_pages_name_every_definition(self):
        def named(key, text):
            # a key is a code chip: markdown's in a table, HTML's on a card
            self.assertTrue(f"`{key}`" in text or f"<code>{key}</code>" in text, key)
        agents = catalogue_docs.render_agents_index()
        entries, problems = definitions.load("agent", root=definitions.CATALOGUE, every=True)
        self.assertEqual(problems, [])
        for entry in entries:
            named(entry.get("_ref") or entry["key"], agents)
        for port in ("agent.task/v1", "agent.workspace/v1", "agent.tools/v1", "agent.conversation/v1"):
            self.assertIn(f"`{port}`", agents)
        pages = catalogue_docs.render_pages("agents")
        self.assertEqual(set(pages), {f"{entry['key']}.md" for entry in entries if not entry.get("example")})
        named("codex@0.137.0", pages["codex.md"])
        for text in (agents, *pages.values()):
            self.assertNotIn("2026-", text, "no proof dates on a page")
        self.assertNotIn("gpt-5-mini", agents, "no proof models on a page")
        modules = catalogue_docs.render_features_index()
        for key in ("mem0@2.2.1", "mem0@observation-date"):
            named(key, modules)
        self.assertIn("`cap.memory/v1`", modules)
        self.assertEqual(sorted(catalogue_docs.render_pages("modules")), ["mem0.md"])
        benchmarks = catalogue_docs.render_benchmarks_index()
        pages = catalogue_docs.render_pages("benchmarks")
        for key in ("gsm8k", "humaneval", "locomo", "longmemeval", "swe-bench-verified", "tau3-bench", "terminal-bench"):
            named(key, benchmarks)
            self.assertIn(f'<a href="{key}.md">', benchmarks)
            self.assertIn("## Datasets", pages[f"{key}.md"])
        self.assertIn("https://github.com/openai/grade-school-math", pages["gsm8k.md"])   # the origin, linked
        # a benchmark on the standard says its definition's controls; one Harbor alone runs would say Harbor's two
        how = benchmarks[benchmarks.index("### How each runs"):]
        row = how[how.index('<a href="swe-bench-verified.md">'):].split("</tr>")[0]
        self.assertIn("<td>Nullius</td><td>the authors</td>", row)
        harbor_only = catalog.load().benchmark("swe-bench-verified")
        harbor_only.harness = ["harbor"]
        self.assertEqual(catalogue_docs._controls({}, harbor_only), {"nop": "Harbor", "oracle": "the authors"})
        self.assertEqual(catalogue_docs._controls({}, None), {})
        self.assertIn("## Cite", pages["gsm8k.md"])

    def test_apply_replaces_only_the_block(self):
        text = "# Page\n\nhand-written\n\n" + catalogue_docs.START + "\n\nold\n\n" + catalogue_docs.END + "\n\nmore\n"
        new = catalogue_docs.apply(text, "new block")
        self.assertTrue(new.startswith("# Page\n\nhand-written\n\n"))
        self.assertTrue(new.endswith(catalogue_docs.END + "\n\nmore\n"))
        self.assertIn("\n\nnew block\n\n", new)
        self.assertNotIn("old", new)
        with self.assertRaises(ValueError):
            catalogue_docs.apply("no markers", "x")


if __name__ == "__main__":
    unittest.main()
