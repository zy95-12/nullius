"""Which pairs fit, and why the others do not.

A benchmark of the agent family takes an agent, one of the Module family a
Module, and the pair fits when the other side offers every port the
benchmark needs: the ports Nullius can give it, from how it talks to it
(``definitions.offers_of``). What its kits scored is shown beside it and
never refuses a run. An agent with ``only_for`` - a benchmark's own reference
agent - fits those benchmarks alone; a benchmark's own agent
(``definitions.own_agents``) is bound the same way to its benchmark, and
speaks no port to check.
"""
from __future__ import annotations

from typing import Dict, List, Optional

from nullius.standard.contract import ports
from nullius.standard.contract import definitions
from nullius.standard.contract.definitions import CONTROLS, ref_of


def fit(bench: dict, other: dict) -> List[str]:
    """Why ``other`` (an agent or a Module definition, or a control) cannot
    run ``bench``; empty when it can. A control fits the benchmark that
    declares it, whatever its family: it needs no port, it answers itself."""
    side = bench.get("family")
    kind = other.get("_kind") or ("agent" if other.get("schema", "").startswith("nullius.agent") else "module")
    if kind == "upstream":
        return [] if other.get("key") in (bench.get("setups") or {}) else [f"{bench['label']} has no {other.get('key')} setup"]
    if kind == "control":
        declared = (bench.get("controls") or {}).get(other.get("key"))
        return [] if declared else [f"{bench['label']} declares no {other.get('key')} control"]
    if kind != side:
        return [f"{bench['label']} takes {'an agent' if side == 'agent' else 'a Module'}, and {other['label']} is {'an agent' if kind == 'agent' else 'a Module'}"]
    version = str((other.get("upstream") or {}).get("version") or "")
    name = f"{other['label']} {version}" if "@" in str(other.get("_ref") or "") else other["label"]
    name += "'s CLI" if other.get("_way") == "cli" else ""          # an agent with ACP and a CLI, driven by its CLI
    only = other.get("only_for") or []
    if only and bench.get("key") not in only:
        if other.get("benchmark"):                 # a benchmark's own agent (its agents.json)
            return [f"{name} belongs to {other.get('benchmark_label') or other['benchmark']}"]
        return [f"{name} is the reference agent of {', '.join(only)}, and runs no other benchmark"]
    if "driver" in (other.get("start") or {}):     # its benchmark's driver runs it: no port to give it
        return []
    if not bench.get("needs"):
        return [f"{bench['label']} runs only as its Original setup"]
    offers = set(other.get("offers") or [])
    return [f"needs {p} ({ports.PORTS.get(p, {}).get('summary', '')}), which {name} does not offer"
            for p in bench.get("needs") or [] if p not in offers]


def ways(bench: dict, other: dict) -> List[str]:
    """The ways of an agent with ACP and a CLI that can run ``bench``, each given every port it needs that way
    (``definitions.by_way``), ACP first; none for any other agent, which has no way to choose."""
    if not definitions.both_ways(other.get("start")):
        return []
    return [w for w in definitions.WAYS if not fit(bench, definitions.by_way(other, w))]


def way(bench: dict, other: dict) -> str:
    """How a run that names no way drives an agent with ACP and a CLI: over ACP, or through its CLI when only that
    can run ``bench``. A way a run names is never changed."""
    return "cli" if ways(bench, other) == ["cli"] else "acp"


def other_way(bench: dict, other: dict, named: Optional[str]) -> Optional[str]:
    """The way that can run ``bench`` when the one ``named`` (ACP by default) cannot: what a refusal points to."""
    can = ways(bench, other)
    return None if (named or "acp") in can else next(iter(can), None)


def table(benches: List[dict], agents: List[dict], modules: List[dict]) -> Dict[str, Dict[str, List[str]]]:
    """For every benchmark, every agent or Module of its family - each
    version by its ``key@version`` when it has several - and the reasons it
    does not fit (empty: offered), an agent with ACP and a CLI the way a run
    naming none takes (:func:`way`); then the controls it declares, ``nop`` and
    ``oracle``, which always fit. A benchmark is keyed as an agent is: its
    key for its default version, ``key@version`` for another."""
    out = {}
    agents = agents + definitions.benchmark_agents(benches)
    for b in benches:
        others = agents if b.get("family") == "agent" else modules
        k = ref_of(b) if "_version" in b else b["key"]
        out[k] = {(o.get("_ref") or o["key"]): fit(b, definitions.by_way(o, way(b, o))) for o in others}
        out[k].update({c: [] for c in CONTROLS if c in (b.get("controls") or {})})
    return out


def way_table(benches: List[dict], agents: List[dict]) -> Dict[str, Dict[str, List[str]]]:
    """For every benchmark of the agent family, keyed as :func:`table` keys it, each agent with ACP and a CLI and
    the ways that can run it (:func:`ways`), ACP first: a new pick takes the first, a way a recipe names stays."""
    return {ref_of(b) if "_version" in b else b["key"]: {(o.get("_ref") or o["key"]): ways(b, o) for o in agents
                                                         if definitions.both_ways(o.get("start"))}
            for b in benches if b.get("family") == "agent"}
