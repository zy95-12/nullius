"""The catalogue is consistent with the tree it describes.
"""
from __future__ import annotations

import json
import os
import re
import tempfile
import pathlib
import shutil
import unittest

from nullius.catalogue import catalog
from nullius.standard.contract import definitions as standard_definitions

REPO = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
UUID = re.compile(rb"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", re.I)


class Shipped(unittest.TestCase):
    def test_shipped_catalogue_is_consistent(self):
        cat = catalog.load(catalog.ROOT)
        self.assertEqual(catalog.validate(cat), [])
        self.assertTrue(any(b.origin == "official" for b in cat.benchmarks))
        # every benchmark's datasets resolve, and every dataset knows its benchmark
        for b in cat.benchmarks:
            for d in b.datasets:
                self.assertIsNotNone(cat.dataset(d), d)
        for d in cat.datasets:
            self.assertIsNotNone(cat.benchmark(d.benchmark), d.key)

        titles = [b.title for b in cat.listed_benchmarks]
        self.assertEqual(titles, sorted(titles, key=catalog.sort_key))
        # what has a usable route is listed, whoever made it and whether or not it has run
        listed = {x.key for x in cat.listed_benchmarks}
        self.assertEqual(sorted(listed), ["arc-agi-2", "browsecomp", "claw-eval", "clawmark", "gaia", "gpqa", "gsm8k", "healthagentbench", "humaneval", "locomo", "longmemeval", "medagentbench", "mypcbench", "open-telco", "osworld1", "osworld2", "past-bench", "pi-bench", "simpleqa", "swe-bench-multilingual", "swe-bench-pro", "swe-bench-verified", "tau3-bench", "terminal-bench", "terminal-bench-pro", "triggerbench", "vitabench", "webarena-infinity", "webvoyager"])
        self.assertEqual((cat.benchmark("longmemeval").origin, cat.benchmark("longmemeval").label), ("official", "Official"))
        self.assertEqual(cat.benchmark("tau3-bench").label, "Official")
        # τ³ files as "t3…", before "te…": a reader looking under T finds it
        self.assertLess(titles.index("τ³-bench"), titles.index("Terminal-Bench 2.0"))
        self.assertTrue(all(d.source for d in cat.datasets))


    def test_units_that_may_not_be_redistributed_are_named_nowhere(self):
        """No UUID-shaped string, a task id's shape, in such a benchmark's folder or its generated page.
        A failure names the files, never what was found."""
        held = {b["key"]: b["_here"] for b in standard_definitions.load("benchmark", standard_definitions.CATALOGUE, every=True)[0]
                if b["units"].get("redistribute") is False}
        self.assertIn("gaia", held)
        for key, here in held.items():
            files = [os.path.join(REPO, "docs", "benchmarks", "supported", f"{key}.md")]
            for folder, dirs, names in os.walk(here):
                dirs[:] = [d for d in dirs if d != "__pycache__"]
                files += [os.path.join(folder, n) for n in names]
            named = []
            for path in files:
                with open(path, "rb") as f:
                    if UUID.search(f.read()):
                        named.append(os.path.relpath(path, REPO))
            self.assertEqual(named, [], key)


class TaskCounts(unittest.TestCase):
    def catalogue(self, count=None):
        datasets = [catalog.Dataset(key=f"d{i}", title=f"D{i}", benchmark="overlap", tasks=n,
                                    source="Hugging Face") for i, n in enumerate((165, 53, 86, 26))]
        benchmark = catalog.Benchmark(key="overlap", title="Overlap", category="QA",
                                      datasets=[d.key for d in datasets], task_count=count)
        return catalog.Catalog(benchmarks=[benchmark], datasets=datasets), benchmark

    def test_distinct_headline_preserves_dataset_counts_and_builder_payload(self):
        from nullius.recipes import launch
        cat, benchmark = self.catalogue(165)
        self.assertEqual(catalog.validate(cat), [])
        self.assertEqual(cat.tasks_of(benchmark), ("165", "tasks"))
        self.assertEqual([d.tasks for d in cat.datasets_of(benchmark)], [165, 53, 86, 26])
        self.assertEqual(launch.payload(cat, [])["benchmarks"][0]["task_count"], 165)

    def test_no_explicit_count_retains_dataset_summary(self):
        cat, benchmark = self.catalogue()
        self.assertEqual(cat.tasks_of(benchmark), ("26–165", "tasks"))
        for dataset in cat.datasets:
            dataset.tasks = 500
        self.assertEqual(cat.tasks_of(benchmark), ("500", "tasks each"))

    def test_invalid_or_impossible_distinct_count_is_named(self):
        for count in (True, "165", 165.0, 0, -1, 164):
            with self.subTest(count=count):
                cat, _ = self.catalogue(count)
                self.assertTrue(any("task_count" in p for p in catalog.validate(cat)))


class Versions(unittest.TestCase):
    """An entry is its default version's page; another version on the standard says only what reads differently."""

    def catalogue(self, versions):
        ds = [catalog.Dataset(key="all", title="All", benchmark="v", tasks=369, notes="369 tasks", source="GitHub")]
        b = catalog.Benchmark(key="v", title="V", category="QA", datasets=["all"], limitations=["shared"], versions=versions)
        return catalog.Catalog(benchmarks=[b], datasets=ds), b

    def test_a_version_reads_its_own_lists_and_dataset_fields(self):
        cat, b = self.catalogue({"old": {"limitations": ["its own"], "datasets": {"all": {"tasks": 368, "notes": "368 tasks"}}}})
        self.assertEqual(catalog.validate(cat), [])
        vb, (d,) = cat.in_version(b, "old")
        self.assertEqual((vb.limitations, d.tasks, d.notes, d.source), (["its own"], 368, "368 tasks", "GitHub"))
        self.assertEqual(cat.tasks_of(vb, [d]), ("368", "tasks"))
        self.assertEqual((b.limitations, cat.datasets_of(b)[0].tasks), (["shared"], 369))     # the entry itself unchanged
        self.assertEqual(cat.in_version(b, "unknown"), (b, cat.datasets_of(b)))

    def test_only_what_may_differ_is_accepted(self):
        for bad in ({"old": {"title": "W"}}, {"old": {"limitations": "one line"}}, {"old": {}},
                    {"old": {"datasets": {"other": {"tasks": 1}}}}, {"old": {"datasets": {"all": {"source": "x"}}}},
                    {"old": {"datasets": {"all": {"tasks": "368"}}}}, ["old"]):
            with self.subTest(bad=bad):
                cat, _ = self.catalogue(bad)
                self.assertTrue(any("versions" in p for p in catalog.validate(cat)), bad)

    def test_bundled_versions_are_versions_of_the_standard_definition(self):
        cat = catalog.load(catalog.ROOT)
        for b in cat.benchmarks:
            if not b.versions:
                continue
            with self.subTest(b.key):
                d = standard_definitions.find(standard_definitions.load("benchmark")[0], b.key)
                self.assertTrue(set(b.versions) <= set(d["_versions"]) - {d["_default"]}, b.versions.keys())
                for v in b.versions:                           # its dataset counts are the units its definition proved
                    units = {x["id"]: x["units"] for x in standard_definitions.find(standard_definitions.load("benchmark", every=True)[0], f"{b.key}@{v}")["datasets"]}
                    for k, f in (b.versions[v].get("datasets") or {}).items():
                        if "tasks" in f:
                            self.assertIn(f["tasks"], units.values(), (v, k))


class Validation(unittest.TestCase):
    def test_bad_origin_is_named(self):
        cat = catalog.Catalog(
            benchmarks=[catalog.Benchmark(key="x", title="X", origin="maybe", datasets=["d"])],
            datasets=[])
        bad = catalog.validate(cat)
        self.assertIn("x: origin is official or experiment", bad)
        self.assertTrue(any("dataset 'd'" in m for m in bad))

    def test_a_dataset_its_benchmark_does_not_list_is_named(self):
        # The Benchmarks page shows a dataset only inside its benchmark's
        # entry: one that names no benchmark, or one its benchmark does not
        # list, would be shown nowhere.
        cat = catalog.Catalog(
            benchmarks=[catalog.Benchmark(key="x", title="X", category="C", datasets=["listed"])],
            datasets=[catalog.Dataset(key="listed", title="L", benchmark="x", source="GitHub"),
                      catalog.Dataset(key="stray", title="S", benchmark="x", source="GitHub"),
                      catalog.Dataset(key="orphan", title="O", source="GitHub")])
        bad = catalog.validate(cat)
        self.assertIn("dataset stray: benchmark 'x' does not list it", bad)
        self.assertIn("dataset orphan: names no benchmark", bad)
        self.assertFalse(any("dataset listed" in m for m in bad), bad)


class Folders(unittest.TestCase):
    """One folder per benchmark, named by its key, and everything about the
    benchmark in it: its entry, its datasets nested in the entry, a runner's
    definition beside them."""

    ROOT = pathlib.Path(catalog.ROOT)

    def test_every_folder_holds_an_entry_named_after_it(self):
        folders = catalog.folders(catalog.ROOT)
        self.assertTrue(folders)
        for name in folders:
            with self.subTest(name):
                entry = json.loads((self.ROOT / catalog.BENCHMARKS / name / catalog.ENTRY).read_text(encoding="utf-8"))
                self.assertEqual(entry["key"], name)
                for d in entry["datasets"]:
                    self.assertIsInstance(d, dict)              # nested in the entry, not a key pointing elsewhere
                    self.assertNotIn("benchmark", d)            # the folder says which
        self.assertEqual([b.key for b in catalog.load(catalog.ROOT).benchmarks], folders)
        self.assertEqual(catalog.layout(catalog.ROOT), [])

    def test_an_entry_that_does_not_read_is_left_out_and_named(self):
        """A hand-edited user entry - a trailing comma, a list, no title -
        must not fail every page."""
        with tempfile.TemporaryDirectory() as root:
            shutil.copytree(self.ROOT / catalog.BENCHMARKS / "gsm8k", pathlib.Path(root, catalog.BENCHMARKS, "gsm8k"))
            for name, text in (("comma", '{"key": "comma",}'), ("list", "[]"), ("bare", '{"key": "bare"}')):
                d = pathlib.Path(root, catalog.BENCHMARKS, name); d.mkdir()
                (d / catalog.ENTRY).write_text(text, encoding="utf-8")
            cat = catalog.load(root)
            self.assertEqual([b.key for b in cat.benchmarks], ["gsm8k"])
            problems = catalog.validate(cat)
            for name in ("comma", "list", "bare"):
                self.assertTrue(any(p.startswith(f"{catalog.BENCHMARKS}/{name}/") for p in problems), (name, problems))

    def test_validation_refuses_a_misnamed_folder_and_a_repeated_dataset(self):
        with tempfile.TemporaryDirectory() as root:
            def entry(folder, key, datasets):
                p = pathlib.Path(root, catalog.BENCHMARKS, folder)
                p.mkdir(parents=True)
                (p / catalog.ENTRY).write_text(json.dumps(
                    {"key": key, "title": key.upper(), "category": "Coding",
                     "datasets": [{"key": k, "title": k, "source": "GitHub"} for k in datasets]}))
                return p
            entry("a", "a", ["shared"])
            entry("b", "bee", ["shared"])
            entry("c", "c", [])
            pathlib.Path(root, catalog.BENCHMARKS, "empty").mkdir()
            cat = catalog.load(root)
            self.assertEqual(cat.path, root)
            self.assertEqual([b.key for b in cat.benchmarks], ["a", "bee", "c"])
            self.assertEqual([d.benchmark for d in cat.datasets], ["a", "b"])   # the folder, not what the entry claims
            bad = catalog.validate(cat)
            self.assertIn("benchmarks/b/benchmark.json: key 'bee' is not its folder's name", bad)
            self.assertIn("dataset key 'shared' used twice: a dataset key is unique across the catalogue", bad)
            self.assertIn("benchmarks/empty/ has no benchmark.json", bad)

    def test_a_folder_left_with_only_its_python_cache_is_not_a_benchmark(self):
        """A checkout that had a package there keeps its untracked __pycache__
        after the package moves; that folder is no benchmark and no problem."""
        with tempfile.TemporaryDirectory() as root:
            p = pathlib.Path(root, catalog.BENCHMARKS, "old_reader", "__pycache__")
            p.mkdir(parents=True); (p / "__init__.cpython-312.pyc").write_bytes(b"")
            self.assertEqual(catalog.folders(root), [])
            self.assertEqual(catalog.layout(root), [])


class Routes(unittest.TestCase):
    """A benchmark's routes: every harness named, usable or not and why. A
    listing alone is never a usable route: only a named harness with an
    adapter behind it."""

    def _bench(self, **kw):
        return catalog.Benchmark(key="k", title="T", category="Coding", **kw)

    def test_a_benchmark_on_both_names_both_usable_nullius_first(self):
        tb = catalog.load(catalog.ROOT).benchmark("swe-bench-verified")
        self.assertEqual([r.summary for r in tb.routes], ["Nullius · runnable", "Harbor · runnable"])
        self.assertEqual([r.harness for r in tb.usable_routes], ["standard", "harbor"])
        self.assertEqual(tb.blocker, "")

    def test_a_named_harness_that_is_here_is_usable_run_or_not(self):
        b = self._bench(harness=["harbor"], origin="experiment")
        self.assertEqual([r.summary for r in b.routes], ["Harbor · runnable"])
        self.assertEqual((b.route_case, b.blocker), ("harbor-only", ""))

    def test_no_usable_route_says_what_is_missing(self):
        none = self._bench()
        self.assertEqual((none.usable_routes, none.blocker), ([], "it names no harness"))
        elsewhere = self._bench(harness=["docker"])
        self.assertEqual(elsewhere.blocker, "no harness here for docker")
        self.assertEqual(elsewhere.route_case, "none")
        cat = catalog.Catalog(benchmarks=[elsewhere], datasets=[])
        self.assertTrue(any("harness 'docker'" in m for m in catalog.validate(cat)))
        self.assertEqual(cat.listed_benchmarks, [])

    def test_older_words_for_an_experiment_load_as_experiment(self):
        with tempfile.TemporaryDirectory() as root:
            for key, extra in (("old-exp", {"status": "blocked", "experiment": True}),
                               ("new", {"origin": "experiment"}), ("community", {"origin": "community"})):
                p = pathlib.Path(root, catalog.BENCHMARKS, key); p.mkdir(parents=True)
                (p / catalog.ENTRY).write_text(json.dumps(
                    {"key": key, "title": key, "category": "Coding", "harness": ["harbor"], "datasets": [], **extra}))
            cat = catalog.load(root)
            self.assertEqual([(b.key, b.origin, b.blocker) for b in cat.benchmarks],
                             [("community", "experiment", ""), ("new", "experiment", ""), ("old-exp", "experiment", "")])


class Example(unittest.TestCase):
    """docs/examples/new-benchmark is what a person copies to add a benchmark by
    hand: its two folders are benchmark folders as the catalogue holds them, so
    the catalogue's own checks read them, and an example that stopped passing
    them would teach a broken entry."""

    EXAMPLES = os.path.join(REPO, "docs", "examples", "new-benchmark")

    def setUp(self):
        # a catalogue root around the two folders: benchmarks/<key>/, as load() reads it
        tmp = tempfile.mkdtemp(); self.addCleanup(shutil.rmtree, tmp, True)
        self.ROOT = tmp
        for folder in ("harbor",):                          # copied under its own key, as the catalogue names it
            with open(os.path.join(self.EXAMPLES, folder, catalog.ENTRY), encoding="utf-8") as fh:
                key = json.load(fh)["key"]
            shutil.copytree(os.path.join(self.EXAMPLES, folder), os.path.join(tmp, catalog.BENCHMARKS, key))

    def test_the_examples_pass_the_catalogue_checks(self):
        cat = catalog.load(self.ROOT)
        self.assertEqual([b.key for b in cat.benchmarks], ["example-harbor"])
        self.assertEqual(catalog.validate(cat), [])
        self.assertEqual([b.key for b in cat.listed_benchmarks], ["example-harbor"])
        self.assertEqual({b.origin for b in cat.benchmarks}, {"official"})

class ReportSources(unittest.TestCase):
    def test_a_source_two_benchmarks_claim_is_named(self):
        spec = {"sources": ["shared-name"]}
        cat = catalog.Catalog(benchmarks=[catalog.Benchmark(key="a", title="A", category="C", report=spec),
                                          catalog.Benchmark(key="b", title="B", category="C", report=spec)], datasets=[])
        self.assertIn("b: report source 'shared-name' is a's too", catalog.validate(cat))


if __name__ == "__main__":
    unittest.main()
