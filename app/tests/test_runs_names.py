"""A job's keys read as the catalogue names them, and stay keys where it has none."""
import unittest

from nullius.catalogue import catalog
from nullius.runs.names import Names


def names() -> Names:
    n = Names()
    # what the catalogue would hold: an agent, a benchmark of the standard and its datasets, a Harbor dataset
    n.__dict__.update(
        _agents={"kilo-code": "Kilo Code"},
        _benchmarks={"vita": ("VitaBench", {"delivery": "Delivery (Chinese)"})},
        _catalog=catalog.Catalog(
            benchmarks=[catalog.Benchmark(key="swe", title="SWE-bench Verified", datasets=["swe-v"]),
                        catalog.Benchmark(key="maths", title="GSM8K", datasets=["gsm-test"])],
            datasets=[catalog.Dataset(key="swe-v", benchmark="swe", title="SWE-bench Verified", registry="swebench-verified@1.0"),
                      catalog.Dataset(key="gsm-test", benchmark="maths", title="GSM8K test")]))
    return n


class JobNames(unittest.TestCase):
    def test_an_agent_by_its_name_else_its_key(self):
        n = names()
        self.assertEqual(n.agent("kilo-code"), "Kilo Code")
        self.assertEqual(n.agent("my-agent"), "my-agent")
        self.assertEqual(n.agent(""), "")

    def test_a_dataset_with_its_benchmark(self):
        n = names()
        cases = (
            (("delivery", "vita"), ("VitaBench", "Delivery (Chinese)"), "VitaBench / Delivery (Chinese)"),
            (("mixed", "vita"), ("VitaBench", ""), "VitaBench"),                         # a launch of several datasets
            (("other", "vita"), ("VitaBench", "other"), "VitaBench / other"),
            (("swebench-verified@1.0", ""), ("SWE-bench Verified", "SWE-bench Verified"), "SWE-bench Verified"),
            (("gsm-test", ""), ("GSM8K", "GSM8K test"), "GSM8K / GSM8K test"),
            (("full", ""), ("", "full"), "full"),                                       # nothing to name it by
            (("mixed", ""), ("", "mixed"), "mixed"),
        )
        for given, parts, name in cases:
            with self.subTest(given):
                self.assertEqual(n.parts(*given), parts)
                self.assertEqual(n.dataset(*given), name)
        self.assertEqual((n.benchmark("vita"), n.benchmark("gone")), ("VitaBench", "gone"))


if __name__ == "__main__":
    unittest.main()
