"""The catalogue's names for what a job records by key: its agent, its benchmark and dataset.

A key the catalogue does not have is kept. One ``Names`` serves one page or one command: each part is read
from the catalogue the first time it is asked for, and again by the next ``Names``."""
from __future__ import annotations

from functools import cached_property

from nullius.catalogue import catalog
from nullius.standard.contract import definitions


class Names:
    @cached_property
    def _agents(self) -> dict:
        return {d["key"]: d["label"] for kind in ("agent", "module") for d in definitions.load(kind)[0]}

    @cached_property
    def _benchmarks(self) -> dict:
        # a benchmark of the standard: its name and each dataset's
        return {d["key"]: (d["label"], {str(x.get("id")): x.get("label") for x in d.get("datasets") or []})
                for d in definitions.load("benchmark")[0]}

    @cached_property
    def _catalog(self):
        return catalog.load()

    def agent(self, key: str) -> str:
        """An agent's or a Module's name, for the key a job records (``Job.agent_label``)."""
        return self._agents.get(key, key) if key else key

    def benchmark(self, key: str) -> str:
        """A benchmark's name, for the key a job of the standard records (``Job.identity``)."""
        return self._benchmarks[key][0] if key in self._benchmarks else key

    def parts(self, dataset: str, benchmark: str = "") -> tuple:
        """A recorded dataset's benchmark and its own name, as the catalogue says them: ("", ``dataset``) when it
        has neither, the benchmark's alone with "" when a launch mixes its datasets (``mixed``).
        ``benchmark``: the key a job of the standard records; a Harbor job's dataset is found among the
        catalogue's datasets."""
        if benchmark in self._benchmarks:
            title, own = self._benchmarks[benchmark]
            return title, own.get(dataset) or ("" if dataset == "mixed" else dataset)
        d = next((d for d in self._catalog.datasets if dataset and dataset in (d.key, d.registry, d.hub)), None)
        b = d and self._catalog.benchmark(d.benchmark)
        return (b.title, d.title) if b else ("", dataset)

    def dataset(self, dataset: str, benchmark: str = "") -> str:
        """``parts`` as one name, "Benchmark / Dataset", the one alone when the other is missing or the same."""
        title, name = self.parts(dataset, benchmark)
        return name if not title else title if not name or name == title else f"{title} / {name}"
