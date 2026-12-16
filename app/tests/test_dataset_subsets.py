"""A benchmark's list cut from another of its lists (``subset_of`` on a dataset of its definition): the field is
optional and names another list, one cut from none, that holds at least as many units; OSWorld1 declares its three
cuts of All tasks at each of its versions, and GAIA its three levels of All levels; a run still names the list it
runs, so a recipe of a cut compiles as before. No key, no network."""
from __future__ import annotations

import copy
import unittest

from nullius.standard.contract import definitions
from nullius.standard.pages import recipe
from nullius.standard.proofs import prove


def clean(d: dict) -> dict:
    return copy.deepcopy({k: v for k, v in d.items() if not k.startswith("_")})


class TheField(unittest.TestCase):
    def setUp(self):
        self.osw = clean(definitions.get("benchmark", "osworld1"))

    def said(self, d):
        return [p for p in definitions.problems(d, "benchmark") if "subset_of" in p]

    def test_it_is_optional_and_the_declared_lists_pass(self):
        self.assertEqual(self.said(self.osw), [])
        plain = copy.deepcopy(self.osw)
        for x in plain["datasets"]:
            x.pop("subset_of", None)
        self.assertEqual(self.said(plain), [])

    def test_it_names_another_list_cut_from_none_holding_as_many_units(self):
        ids = [x["id"] for x in self.osw["datasets"]]
        nogdrive, whole, small = ids.index("test_nogdrive"), ids.index("test_all"), ids.index("test_small")
        for change, said in (((nogdrive, "subset_of", "nowhere"), f"datasets[{nogdrive}].subset_of: the id of another of its datasets"),
                             ((whole, "subset_of", "test_all"), f"datasets[{whole}].subset_of: the id of another of its datasets"),
                             ((small, "subset_of", "test_nogdrive"), f"datasets[{small}].subset_of: test_nogdrive is cut from another list"),
                             ((nogdrive, "subset_of", 3), f"datasets[{nogdrive}].subset_of: the id of another of its datasets"),
                             ((whole, "units", 10), f"datasets[{nogdrive}].subset_of: it holds more units than test_all")):
            with self.subTest(change=change):
                d = copy.deepcopy(self.osw)
                i, k, v = change
                d["datasets"][i][k] = v
                self.assertTrue(any(p.startswith(said) for p in self.said(d)), self.said(d))


class Declared(unittest.TestCase):
    def test_osworld1_declares_its_three_cuts_of_all_tasks_at_each_version(self):
        for v in ("desktop-env-v1.0.3", "044bc33"):
            with self.subTest(version=v):
                b = definitions.get("benchmark", f"osworld1@{v}")
                self.assertEqual({x["id"]: x.get("subset_of") for x in b["datasets"]},
                                 {"test_all": None, "test_nogdrive": "test_all", "test_small": "test_all", "test_infeasible": "test_all"})
                whole = next(x for x in b["datasets"] if x["id"] == "test_all")
                self.assertTrue(all(x["units"] <= whole["units"] for x in b["datasets"]))
                self.assertEqual([x["subset_of"] for x in recipe._bench_page(b)["datasets"]],
                                 ["test_all" if x.get("subset_of") else "" for x in b["datasets"]])

    def test_a_list_never_run_takes_the_counts_of_the_cuts_that_were(self):
        b = definitions.get("benchmark", "osworld1")
        every = prove.status(b)
        self.assertIsNone(every["test_all"]["nop"]["proven"])            # All tasks never ran the nop
        self.assertIsNone(every["test_all"]["nop"]["failed"])
        got = prove.from_cuts(b, every)
        self.assertEqual(got["test_all"]["nop"]["passed"],               # one cut's own units, never a sum of the cuts
                         {"count": 360, "cut": "Without Google Drive"})
        self.assertEqual(got["test_all"]["nop"]["issues"]["count"], 5)
        self.assertEqual(got["test_all"]["nop"]["issues"]["cut"], "Small")
        self.assertEqual(got["test_small"], {})                          # a cut takes nothing from another
        gaia = definitions.get("benchmark", "gaia")                      # All levels ran its own: it takes nothing
        self.assertEqual(prove.from_cuts(gaia, prove.status(gaia))["gaia-validation"], {})

    def test_a_control_record_counts_the_units_that_behaved_as_it_asks(self):
        # at most: the units that scored nothing, less those that ended before a score; at least: those at the full mark.
        # Each issue has one of two causes, and the bound over all of them is a verdict of its own: held here, missed below.
        self.assertEqual(prove.outcomes({"passed": "0/39", "units": 39, "value": 0.0, "expect": {"at_most": 0.0},
                                         "problems": ["5 unit(s) ended in an error before the score"]}, kind="pass", failed=True),
                         {"passed": 34, "issues": 5, "scored": 0, "ended": 5, "met": True})
        self.assertEqual(prove.outcomes({"passed": "1871/2000", "units": 2000, "value": 0.9355,
                                         "expect": {"at_least": 0.93}}),
                         {"passed": 1871, "issues": 129, "scored": 129, "ended": 0, "met": True})
        self.assertEqual(prove.outcomes({"passed": "5/39", "units": 39, "value": 0.1282, "expect": {"at_most": 0.0},
                                         "problems": ["pass rate 0.1282, expected at most 0.0"]}, kind="pass", failed=True),
                         {"passed": 34, "issues": 5, "scored": 5, "ended": 0, "met": False})
        self.assertIsNone(prove.outcomes({"passed": "39 ids, the same twice, unique", "units": 39}))
        self.assertIsNone(prove.outcomes(None))                          # a check that counts no units has none

    def test_old_records_do_not_invent_zero_scores_or_missing_error_counts(self):
        rec = {"passed": "0/2", "units": 2, "value": 0.25, "expect": {"at_most": 0.3}}
        got = prove.outcomes(rec, kind="score")
        self.assertIsNone(got["passed"])
        self.assertIsNone(got["issues"])
        self.assertTrue(got["met"])
        rec.update(value=0.0, expect={"at_most": 0.0}, problems=[])
        b = {"score": {"kind": "pass"}, "datasets": [{"id": "all"}, {"id": "cut", "label": "Cut", "subset_of": "all"}]}
        every = {"all": {"nop": {}}, "cut": {"nop": {"failed": rec}}}
        self.assertIsNone(prove.outcomes(rec, kind="pass", failed=True)["passed"])
        self.assertEqual(prove.from_cuts(b, every)["all"]["nop"], {"unknown": {"cut": "Cut"}})

    def test_a_run_still_names_the_list_it_runs(self):
        b = definitions.get("benchmark", "osworld1@044bc33")
        out = recipe.compile({"version": 1, "harness": "standard", "name": "osw", "title": "t", "benchmark": "osworld1@044bc33",
                              "datasets": ["test_nogdrive"], "others": ["nop"], "provider": "openai", "model": "", "where": "local",
                              "concurrency": 1}, {"benchmark": [b], "agent": [], "module": []})
        self.assertEqual(out["errors"], [], out["errors"])
        self.assertIn("--dataset test_nogdrive ", out["shards"][0]["command"])
        self.assertEqual(next(r for r in out["review"] if r[1] == "Dataset")[2], "Without Google Drive · 361 tasks")
        # One list per family, even when sibling lists have no tasks in common.
        gaia = definitions.get("benchmark", "gaia")
        out = recipe.compile({"version": 1, "harness": "standard", "name": "g", "title": "t", "benchmark": "gaia",
                              "datasets": ["gaia-validation-level1", "gaia-validation-level2"], "others": ["nop"],
                              "provider": "openai", "model": "", "where": "local", "concurrency": 1},
                             {"benchmark": [gaia], "agent": [], "module": []})
        self.assertIn("Validation · Level 1 and Validation · Level 2 belong to the same dataset: choose one of them.",
                      [e["message"] for e in out["errors"]])


if __name__ == "__main__":
    unittest.main()
