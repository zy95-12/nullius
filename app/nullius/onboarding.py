"""Getting started: the checklist a person is guided through on a first open.

Sections, each a page of the application and its sub-tasks. A sub-task
is done by a fact this machine can check (``fact``: a key set, a run on disk,
a trial judged) or, where nothing on disk records it, by the person having
been on the page that does it (``visit``: a path pattern the browser matches
and remembers). Nothing here is stored: the facts are read on each ask, and
the visits stay in the browser that made them. Nothing asks for a run or a
key: those sub-tasks are ``optional``.

``target`` says where on a page the thing to do is, so the guide can point at
it: a list of (CSS selector, label) tried in order on the page the person is
on; when none is there, the guide opens ``page`` and tries again. A sub-task
with ``args`` opens its page with them, whatever page the person is on;
``anchor`` names the section of it (Settings, a dialog over the page).
"""
from __future__ import annotations

import os
from typing import Callable, Iterable, Optional

from nullius import providers

CONTROLS = ("nop", "oracle")

SECTIONS = [
    {"id": "bench", "name": "Pick a benchmark", "page": "benchmarks_page", "where": "Benchmarks", "subs": [
        {"id": "browse", "text": "Browse the catalogue", "visit": r"^/benchmarks/?$",
         "target": [["#benchmarks-tools", "Search or filter by category, runner or origin"]]},
        {"id": "open", "text": "Open a benchmark's page", "visit": r"^/benchmarks/(?!new)[^/]+$",
         "target": [[".bench-card", "Open a benchmark"]]},
    ]},
    {"id": "build", "name": "Build a run", "page": "new_run", "where": "Run builder", "subs": [
        {"id": "builder", "text": "Open the run builder", "visit": r"^/new-run/?(?:\?|$)",
         "target": [[".nb-steps", "Start with a benchmark, then go step by step"]]},
        {"id": "provider", "text": "Add a model key", "fact": "provider", "optional": True, "page": "settings_page", "anchor": "providers",
         "target": [["[data-provider-add]", "Add a provider and its key"]]},
        # the builder opened on the two controls and one task: only the benchmark is left to choose
        {"id": "check", "text": "Run the free check: nop and oracle on 1 task", "fact": "control_run", "optional": True,
         "args": {"others": ",".join(CONTROLS), "limit": 1},
         "target": [[".nb-steps", "Choose a benchmark, then press Run on the last step"]]},
    ]},
    {"id": "read", "name": "Read a result", "page": "index", "where": "Runs", "subs": [
        {"id": "job", "text": "Open a run", "visit": r"^/job/[^/]+$",
         "target": [["main table tbody tr a[href*='/job/']", "Open a run"],
                    [".start-ways", "Import runs, or build one"], [".setup-card", "Add run folders"]]},
        {"id": "trial", "text": "Open a trial and its trace", "visit": r"^/trial/[^/]+/[^/]+$",
         "target": [["tr[data-outcome] a[href*='/trial/']", "Open a trial"],
                    ["main table tbody tr a[href*='/job/']", "Open a run, then one of its trials"],
                    [".start-ways", "Import runs, or build one"], [".setup-card", "Add run folders"]]},
        {"id": "judged", "text": "Ask a judge about a trial", "fact": "judged", "optional": True,
         "target": [["[id^='judge-all'], #judgement", "Judge the trials"],
                    ["main table tbody tr a[href*='/job/']", "Open a run to judge its trials"]]},
    ]},
    {"id": "compare", "name": "Compare runs", "page": "compare", "where": "Compare", "subs": [
        {"id": "compared", "text": "Compare two runs", "visit": r"^/compare/?\?(.*&)?pick=",
         "target": [["main form, main table", "Pick two runs on the same tasks"]]},
    ]},
]


def facts(env, jobs: Iterable[dict] = (), judged: bool = False) -> dict:
    """What this machine says is done: ``env`` the settings Nullius reads,
    ``jobs`` the open workspace's job index entries (each with its ``agent``),
    ``judged`` whether any of its trials holds a judgement."""
    agents = [(j.get("agent") or "").lower() for j in jobs]
    return {
        "provider": bool(providers.available(env)),            # a run provider: a TypeSafe key serves the judge only
        "control_run": any(a in CONTROLS for a in agents),
        "judged": bool(judged),
    }


def any_judged(ws_dir: Optional[str]) -> bool:
    """Whether the user's store, or the store a workspace kept before, holds a judgement from either judge."""
    from nullius.judge import store
    for base in filter(None, (store.home(), ws_dir)):
        for lane in store.ROOTS.values():
            root = os.path.join(base, lane)
            if os.path.isdir(root) and any(n.endswith(".json") for _, _, files in os.walk(root) for n in files):
                return True
    return False


def checklist(found: dict, url_for: Callable) -> list:
    """The sections for the guide, each sub-task with ``done`` set from a
    fact (True/False) or left None for the browser to settle by its visits."""
    out = []
    for s in SECTIONS:
        subs = [{"id": x["id"], "text": x["text"], "optional": x.get("optional", False),
                 "done": bool(found.get(x["fact"])) if "fact" in x else None, "visit": x.get("visit"),
                 "url": url_for(x.get("page", s["page"]), **x.get("args", {})) + ("#" + x["anchor"] if "anchor" in x else ""),
                 "exact": "args" in x,
                 "target": x["target"]} for x in s["subs"]]
        out.append({"id": s["id"], "name": s["name"], "where": s["where"], "url": url_for(s["page"]), "subs": subs})
    return out
