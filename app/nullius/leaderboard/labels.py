"""A benchmark's task labels: the ``labels.json`` beside its definition, read and checked rule by rule.

A rule gives axes to the whole benchmark, to one dataset, or to the listed ``tasks`` of one dataset. A task's axes
are the union of its rules' ``axes`` minus their ``not``, so the order of the rules changes nothing. A rule that
does not read is left out alone and said in ``problems``: the definition is never touched, and the benchmark runs.

A ``tasks`` rule names the versions its ids were ``checked`` at, as a run records them
(``definitions.version_identity``). At another version it counts only when asked (``include``).

``copies`` maps tasks of one dataset onto the same tasks of another, unit by unit, at the versions ``checked``:
a true copy is the same question with the same expected answer, in another list or under another id. A variant (a
longer context, another language) measures something else and is never mapped. A mapped task is its copy's, labels
included; at another version the map is not applied. A map that does not read is left out alone and said.
"""
from __future__ import annotations

import json
import os
from dataclasses import dataclass

from nullius.standard.contract import definitions

FILE = "labels.json"
SCHEMA = 1
# The board's axes, as definitions.json defines them.
with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "definitions.json"), encoding="utf-8") as _fh:
    _DEFINED = json.load(_fh)["axes"]
CAPABILITIES = tuple(a for a in _DEFINED if _DEFINED[a]["family"] == "capabilities")
DOMAINS = tuple(a for a in _DEFINED if _DEFINED[a]["family"] == "domains")
DEFINITIONS = {a: _DEFINED[a]["definition"] for a in _DEFINED}
FAMILIES = {"capabilities": CAPABILITIES, "domains": DOMAINS}
AXES = CAPABILITIES + DOMAINS
UNCHECKED = ("omit", "include")
_KEYS = {"dataset", "tasks", "checked", "axes", "not"}
_COPY_KEYS = {"dataset", "of", "checked", "tasks"}


@dataclass(frozen=True)
class Rule:
    axes: frozenset = frozenset()
    drop: frozenset = frozenset()                # its ``not``
    dataset: str = ""                            # "": every dataset
    tasks: frozenset | None = None               # None: every task
    checked: frozenset = frozenset()


@dataclass(frozen=True)
class Copies:
    dataset: str
    of: str                                      # the dataset that holds the same tasks
    checked: frozenset
    tasks: tuple                                 # (unit, the same task's unit in ``of``) pairs


@dataclass(frozen=True)
class Labels:
    rules: tuple = ()
    problems: tuple = ()
    copies: tuple = ()

    def same(self, version: str, dataset: str) -> dict:
        """The tasks of this whole dataset at this version that are copies, each as (dataset, unit) of its copy."""
        return {unit: (c.of, to) for c in self.copies if c.dataset == dataset and version in c.checked for unit, to in c.tasks}

    def unchecked_copies(self, version: str) -> int:
        """How many tasks a map names that no map checked at this version maps, each (dataset, unit) once."""
        mapped = lambda at: {(c.dataset, unit) for c in self.copies if (version in c.checked) == at for unit, _ in c.tasks}
        return len(mapped(False) - mapped(True))

    def unchecked(self, version: str) -> set:
        """The task labels only rules not checked at this version give, each (dataset, unit, axis)."""
        tasks = {(r.dataset, unit) for r in self.rules if r.tasks is not None and version not in r.checked for unit in r.tasks}
        return {(d, unit, a) for d, unit in tasks for a in self.axes(version, d, unit, "include") - self.axes(version, d, unit)}

    def may(self, version: str, dataset: str | None = None, unchecked: str = "omit") -> frozenset:
        """Every axis a rule can give a task of this dataset at this version; None is any dataset."""
        return frozenset().union(*(r.axes for r in self.rules if (dataset is None or r.dataset in ("", dataset))
                                   and (r.tasks is None or unchecked == "include" or version in r.checked)))

    def axes(self, version: str, dataset: str, unit: str, unchecked: str = "omit") -> frozenset:
        """One task's axes; ``dataset`` is the one its list is cut from."""
        hit = [r for r in self.rules if r.dataset in ("", dataset)
               and (r.tasks is None or (unit in r.tasks and (unchecked == "include" or version in r.checked)))]
        return frozenset().union(*(r.axes for r in hit)) - frozenset().union(*(r.drop for r in hit))


def _names(value) -> bool:
    return isinstance(value, list) and bool(value) and all(isinstance(x, str) and x for x in value)


def _whole(dataset, shapes) -> str:
    """Why none of these versions, each its (whole datasets, cuts), has this whole dataset; "" when one has."""
    if any(dataset in wholes for wholes, _ in shapes):
        return ""
    cut = next((cuts[dataset] for _, cuts in shapes if dataset in cuts), "")
    return f"dataset: {dataset} is cut from {cut}; name {cut}" if cut else f"dataset: unknown dataset {dataset!r}"


def _rule(rule, shapes, task_ids):
    """The rule, or why it does not read."""
    if not isinstance(rule, dict):
        return "an object"
    if set(rule) - _KEYS:
        return f"unknown key {sorted(set(rule) - _KEYS)[0]!r}"
    for key in ("axes", "not"):
        if key in rule and not _names(rule[key]):
            return f"{key}: a list of axis names, never empty"
        unknown = [a for a in rule.get(key, []) if a not in AXES]
        if unknown:
            return f"{key}: unknown axis {unknown[0]!r}"
    if "axes" not in rule and "not" not in rule:
        return "axes or not: at least one"
    dataset = rule.get("dataset", "")
    if "dataset" in rule and not (isinstance(dataset, str) and dataset):
        return "dataset: a dataset id"
    if "dataset" in rule and _whole(dataset, shapes.values()):
        return _whole(dataset, shapes.values())
    if "tasks" not in rule:
        return "checked: only with tasks" if "checked" in rule else Rule(frozenset(rule.get("axes", [])), frozenset(rule.get("not", [])), dataset)
    if not task_ids:
        return "tasks: this benchmark's ids may not be redistributed (units.redistribute, no units.public_ids); dataset rules only"
    if not _names(rule["tasks"]):
        return "tasks: a list of task ids, never empty"
    if not dataset:
        return "tasks: only with a dataset"
    if not _names(rule.get("checked")):
        return "checked: the versions these tasks were checked at"
    unknown = [v for v in rule["checked"] if v not in shapes]
    if unknown:
        return f"checked: unknown version {unknown[0]!r}; one of {', '.join(shapes)}"
    for v in rule["checked"]:
        if _whole(dataset, [shapes[v]]):
            return f"{_whole(dataset, [shapes[v]])}, at {v}"
    return Rule(frozenset(rule.get("axes", [])), frozenset(rule.get("not", [])), dataset, frozenset(rule["tasks"]), frozenset(rule["checked"]))


def _copy(entry, shapes, task_ids, kept):
    """The map, or why it does not read; ``kept`` the maps read before it."""
    if not isinstance(entry, dict):
        return "an object"
    if set(entry) != _COPY_KEYS:
        return f"{', '.join(sorted(_COPY_KEYS))}, and nothing else"
    if not task_ids:
        return "this benchmark's ids may not be redistributed (units.redistribute, no units.public_ids); no map"
    dataset, of = entry["dataset"], entry["of"]
    if not (isinstance(dataset, str) and dataset and isinstance(of, str) and of):
        return "dataset and of: dataset ids"
    if dataset == of:
        return "of: a map onto itself"
    if not _names(entry["checked"]):
        return "checked: the versions these tasks were checked at"
    unknown = [v for v in entry["checked"] if v not in shapes]
    if unknown:
        return f"checked: unknown version {unknown[0]!r}; one of {', '.join(shapes)}"
    for v in entry["checked"]:
        for d in (dataset, of):
            if _whole(d, [shapes[v]]):
                return f"{_whole(d, [shapes[v]])}, at {v}"
    pairs = entry["tasks"]
    if not (isinstance(pairs, list) and pairs and all(isinstance(p, list) and len(p) == 2 and _names(p) for p in pairs)):
        return "tasks: [unit, its copy's unit] pairs, never empty"
    for side, name in ((0, dataset), (1, of)):
        if len({p[side] for p in pairs}) < len(pairs):
            return f"tasks: a unit of {name} mapped twice"
    for c in kept:
        if set(entry["checked"]) & c.checked:
            if dataset == c.dataset:
                return f"dataset: {dataset} already has a map at a version"
            if dataset == c.of or of == c.dataset:
                return "of: a chain of maps; map each onto the last"
    return Copies(dataset, of, frozenset(entry["checked"]), tuple(map(tuple, pairs)))


def check(document, versions) -> Labels:
    """A ``labels.json`` document against its benchmark, ``versions`` the benchmark resolved at each of its versions."""
    if not isinstance(document, dict) or document.get("schema") != SCHEMA or not isinstance(document.get("labels"), list) \
            or not isinstance(document.get("copies", []), list) or set(document) - {"copies"} != {"schema", "labels"}:
        return Labels(problems=(f"{{schema: {SCHEMA}, labels: [...], copies?: [...]}} and nothing else",))
    shapes = {}                                  # each version's whole datasets and its cuts
    for b in versions:
        cuts = {d["id"]: d["subset_of"] for d in b.get("datasets") or [] if d.get("subset_of")}
        shapes[definitions.version_identity(b)] = ({d["id"] for d in b.get("datasets") or []} - set(cuts), cuts)
    task_ids = all((b.get("units") or {}).get("redistribute") is not False or (b.get("units") or {}).get("public_ids")
                   for b in versions)
    rules, problems = [], []
    for i, rule in enumerate(document["labels"]):
        got = _rule(rule, shapes, task_ids)
        if isinstance(got, Rule):
            rules.append(got)
        else:
            problems.append(f"labels[{i}]: {got}")
    copies = []
    for i, entry in enumerate(document.get("copies", [])):
        got = _copy(entry, shapes, task_ids, copies)
        if isinstance(got, Copies):
            copies.append(got)
        else:
            problems.append(f"copies[{i}]: {got}")
    return Labels(tuple(rules), tuple(problems), tuple(copies))


def load(benchmarks) -> dict:
    """Each benchmark's labels by its key, from ``definitions.load("benchmark", every=True)``; a benchmark with no
    ``labels.json`` labels nothing."""
    by_key = {}
    for b in benchmarks:
        by_key.setdefault(b["key"], []).append(b)
    out = {}
    for key, versions in by_key.items():
        try:
            with open(os.path.join(versions[0]["_here"], FILE), encoding="utf-8") as f:
                out[key] = check(json.load(f), versions)
        except FileNotFoundError:
            out[key] = Labels()
        except (OSError, ValueError, RecursionError) as error:
            out[key] = Labels(problems=(str(error),))
    return out
