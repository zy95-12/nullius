"""Suites: a fixed selection of tasks from several benchmarks, run as ordinary runs, one after the other.

An entry is ``suites/<key>/suite.json`` in the catalogue, the user's folder
over the bundled one of the same name (``catalogue.storage``). It is a
catalogue kind of its own: it has no driver, no upstream and no proofs. It
names its versions, each frozen: a version is one
list of tasks, kept in a file of its own beside the entry (``tasks``), and
what the suite fixes for a member benchmark (``settings``).

The task file holds ``{"tasks": [{benchmark, version, dataset, task}, ...]}``;
any other field is ignored. ``version`` is the member benchmark's pin: its
catalogue version, or the commit its definition was tested at.

A member is one dataset of one benchmark at its pin, with its unit ids. What
runs is the member benchmark's own definition and driver: ``plan`` says, for
one participant, an agent, a Module or a check, what runs each member: the
members it fits; the others are unsupported for it, with why, as is a member
whose pin or dataset is gone (``groups``). One that runs none is refused.

A suite's key is no benchmark's: one that is, is left out and said (``load``).

``settings``, by benchmark: ``setup`` (``model`` or ``original``) for a member
that takes no agent, which then runs its own procedure; ``bench_options``, the
member's own.
"""
from __future__ import annotations

import json
import os
import re
from typing import Dict, List, Optional, Tuple

from nullius.catalogue import storage
from nullius.standard.contract import definitions, match

SCHEMA = "nullius.suite/v1"
GROUP = "suites"
FILE = "suite.json"
SETTINGS = ("setup", "bench_options")
_FILE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}\.json$")


class Refused(Exception):
    """The suite cannot be run as asked; the message says why."""


def _members(path: str) -> List[dict]:
    """The members of a task file: one per benchmark and dataset, in the file's order."""
    with open(path, encoding="utf-8") as f:
        doc = json.load(f)
    tasks = doc.get("tasks") if isinstance(doc, dict) else None
    if not isinstance(tasks, list) or not tasks:
        raise ValueError("no tasks")
    found: Dict[tuple, dict] = {}
    pins: Dict[str, str] = {}
    for t in tasks:
        if not isinstance(t, dict) or not all(isinstance(t.get(k), str) and t[k] for k in ("benchmark", "version", "dataset", "task")):
            raise ValueError("a task names its benchmark, version, dataset and id")
        if pins.setdefault(t["benchmark"], t["version"]) != t["version"]:
            raise ValueError(f"{t['benchmark']} is pinned twice")
        m = found.setdefault((t["benchmark"], t["dataset"]), {"id": f"{t['benchmark']}.{t['dataset']}", "benchmark": t["benchmark"],
                                                              "version": t["version"], "dataset": t["dataset"], "units": []})
        if t["task"] in m["units"]:
            raise ValueError(f"{m['id']} lists {t['task']} twice")
        m["units"].append(t["task"])
    return list(found.values())


def _read(folder: str, key: str) -> List[dict]:
    """Every version of the entry in ``folder``, resolved; ValueError says what is wrong with it."""
    with open(os.path.join(folder, FILE), encoding="utf-8") as f:
        d = json.load(f)
    if not isinstance(d, dict) or d.get("schema") != SCHEMA:
        raise ValueError(f"schema {SCHEMA}")
    if d.get("key") != key or not definitions._KEY.match(key):
        raise ValueError("its key is its folder's name")
    for k in ("label", "summary"):
        if not isinstance(d.get(k), str) or not d[k]:
            raise ValueError(f"no {k}")
    versions = d.get("versions")
    if not isinstance(versions, dict) or not versions or not isinstance(d.get("default"), str) or d["default"] not in versions:
        raise ValueError("versions, and the default among them")
    out = []
    for v, block in versions.items():
        if not definitions._VERSION.match(v):
            raise ValueError(f"version {v}: a version's key, as a benchmark's")
        if not isinstance(block, dict) or set(block) - {"tasks", "settings"} or not _FILE.match(str(block.get("tasks") or "")):
            raise ValueError(f"version {v}: tasks, a file beside {FILE}, and settings")
        settings = block.get("settings") or {}
        if not isinstance(settings, dict) or any(not isinstance(s, dict) or set(s) - set(SETTINGS) for s in settings.values()):
            raise ValueError(f"version {v}: settings are {', '.join(SETTINGS)}, by benchmark")
        try:
            members = _members(os.path.join(folder, block["tasks"]))
        except (OSError, ValueError) as e:
            raise ValueError(f"version {v}: {block['tasks']}: {e}")
        for b, s in settings.items():
            if b not in {m["benchmark"] for m in members}:
                raise ValueError(f"version {v}: settings of {b}, which is no member")
            if s.get("setup", "model") not in definitions.SETUPS or not isinstance(s.get("bench_options", {}), dict):
                raise ValueError(f"version {v}: settings of {b}")
        out.append({"key": key, "label": d["label"], "summary": d["summary"], "version": v, "versions": list(versions),
                    "default": d["default"], "ref": key if v == d["default"] else f"{key}@{v}", "members": members,
                    "settings": settings, "_here": folder})
    return out


def load(root: Optional[str] = None) -> Tuple[List[dict], List[str]]:
    """Every version of every suite, in folder order, and what is wrong with the entries left out."""
    out, bad = [], []
    benchmarks = storage.folders(definitions.KINDS["benchmark"]["dir"], definitions.CATALOGUE, root)
    for key, folder in storage.folders(GROUP, definitions.CATALOGUE, root).items():
        if key in benchmarks:                    # else a recipe or a command naming the benchmark would run the suite
            bad.append(f"suite {key}: a benchmark has this key: give the suite another")
            continue
        if key == "none":                        # the Leaderboard's word for no suite
            bad.append("suite none: this key means no suite: give the suite another")
            continue
        try:
            out += _read(folder, key)
        except (OSError, ValueError) as e:
            bad.append(f"suite {key}: {e}")
    return out, bad


def find(ref: str, root: Optional[str] = None) -> Optional[dict]:
    """The suite ``ref`` names: ``key`` for its default version, or ``key@version``."""
    return next((s for s in load(root)[0] if ref in (s["ref"], f"{s['key']}@{s['version']}")), None)


def tasks(s: dict, members: Optional[List[dict]] = None) -> int:
    return sum(len(m["units"]) for m in (s["members"] if members is None else members))


def select(s: dict, ids: Optional[List[str]] = None) -> dict:
    """The selected members, in suite order, keeping their pins and tasks. Omitted means all; empty is refused."""
    if ids is None:
        return s
    if not isinstance(ids, list) or not all(isinstance(k, str) for k in ids):
        raise Refused("Choose suite members by their benchmark.dataset IDs")
    if not ids:
        raise Refused("Choose at least one suite member")
    known = {m["id"] for m in s["members"]}
    unknown = list(dict.fromkeys(k for k in ids if k not in known))
    if unknown:
        raise Refused("Unknown suite members: " + ", ".join(unknown))
    return dict(s, members=[m for m in s["members"] if m["id"] in ids])


def bench_of(benches: List[dict], member: dict) -> Optional[dict]:
    """The member's benchmark at its pin among the resolved definitions (every version), or None."""
    return next((b for b in benches if b["key"] == member["benchmark"]
                 and member["version"] in (b.get("_version"), (b.get("upstream") or {}).get("tested"))), None)


def groups(s: dict, benches: List[dict]) -> List[dict]:
    """The suite's members by benchmark, in order: [{bench, members, settings, gone}]. ``gone``, by member id: why no
    run takes it, a pin or a dataset its benchmark no longer has, or a benchmark that is not the standard's (no
    ``bench`` then)."""
    out: Dict[str, dict] = {}
    for m in s["members"]:
        b = bench_of(benches, m)
        g = out.setdefault(m["benchmark"], {"bench": b, "members": [], "settings": s["settings"].get(m["benchmark"]) or {}, "gone": {}})
        g["members"].append(m)
        if b is None:
            g["gone"][m["id"]] = "its pin is gone" if any(x["key"] == m["benchmark"] for x in benches) else "not a standard benchmark"
        elif m["dataset"] not in {d["id"] for d in b["datasets"]}:
            g["gone"][m["id"]] = "dataset gone"
    return list(out.values())


def member_labels(s: dict, benches: List[dict]) -> Dict[str, dict]:
    """Checked Leaderboard axes of each member's included tasks at its pin. Cuts and checked copies use their
    whole/source dataset's labels, as on the board. Unchecked task rules never supply badges; notes say when labels
    are missing, unreadable or unchecked. A missing family is left empty, never inferred from the category."""
    from nullius.leaderboard import labels   # its data does not travel in a runner snapshot, which never asks this
    keys = {m["benchmark"] for m in s["members"]}
    loaded, out = labels.load([b for b in benches if b["key"] in keys]), {}
    for g in groups(s, benches):
        b = g["bench"]
        for m in g["members"]:
            axes, notes = set(), []
            if m["id"] in g["gone"]:
                notes.append("Labels unavailable: " + g["gone"][m["id"]])
            else:
                own, version = loaded[b["key"]], definitions.version_identity(b)
                d = next(d for d in b["datasets"] if d["id"] == m["dataset"])
                whole = d.get("subset_of") or d["id"]
                copies = own.same(version, whole)
                tasks = {copies.get(unit, (whole, unit)) for unit in m["units"]}
                axes.update(*(own.axes(version, dataset, unit) for dataset, unit in tasks))
                if own.problems:
                    notes.append("Some labels could not be read")
                if any((d, unit) in tasks for d, unit, _ in own.unchecked(version)):
                    notes.append("Labels not checked at this version")
                if any(c.dataset == whole and version not in c.checked and unit not in copies
                       for c in own.copies for unit, _ in c.tasks if unit in m["units"]):
                    notes.append("Task copies not checked at this version")
                if not axes and not notes:
                    notes.append("No labels")
            out[m["id"]] = {**{family: [a for a in values if a in axes] for family, values in labels.FAMILIES.items()},
                            "notes": notes}
    return out


def roles(b: dict, dataset: str, who: str, judge_model: str = "") -> List[str]:
    """The roles besides the participant's that a run of ``b``'s ``dataset`` by ``who`` calls a model for, as ``run``
    reads them: ``judge`` (its dataset's judge, a retired one only when named, an experiment judge only when named) and
    ``simulator`` (a model playing its user on that dataset, never asked by a check). A suite passes ``--judge-*`` and
    ``--simulator-*`` to these members alone: ``run`` refuses a role's provider of a benchmark without that role."""
    j = definitions.judge_of(b, next((d for d in b["datasets"] if d["id"] == dataset), None))
    judged = bool(j) and (judge_model or not j.get("retired") or who not in definitions.CONTROLS) \
        or bool(judge_model and (b.get("score") or {}).get("experiment_judge"))
    return [r for r, on in (("judge", judged), ("simulator", bool(definitions.simulator_of(b, dataset)) and who not in definitions.CONTROLS)) if on]


# the command's options a suite refuses
FIXED = ("--dataset", "--set", "--units", "--bench-option")


def fixed(given: Dict[str, object]) -> List[str]:
    """What a suite refuses of ``given``, options by flag (``FIXED``): one line for each given, as the command and the
    builder say it."""
    return [f"{flag}: a suite fixes each member's tasks and options" for flag, v in given.items() if v not in (None, "", [], {})]


def job_name(launch: str, member: str, shard: Optional[Tuple[int, int]] = None) -> str:
    """A member's job in a suite run: ``LAUNCH__MEMBER``, and ``__shard-IofN`` on shard I of N."""
    return f"{launch}__{member}" + (f"__shard-{shard[0]}of{shard[1]}" if shard else "")


def plan(s: dict, defs: Dict[str, List[dict]], who: str, *, model: str = "", provider: str = "", backend: str = "local",
         judge_model: str = "", way: Optional[str] = None) -> dict:
    """What a run of the suite by one participant ``who`` (an agent's or a Module's ref, ``nop`` or ``oracle``) does:
    {word, participant, runs, unsupported}. ``runs``, in the suite's order: {member, benchmark (its ref at the
    member's pin), dataset, units, who, bench_options, roles, model?}, ``who`` the participant or, for a member the suite
    gives its own procedure (its ``setup``), that procedure whoever the agent or Module, run with ``model`` (``model``:
    as the original asks it, its paper's name for the one ``provider`` serves); a check
    (``nop``, ``oracle``) runs its control there too. ``roles`` (``roles``) the judge and simulator it calls, with
    ``judge_model``. ``unsupported``: [{member, why}],
    the members it does not run: one whose pin or dataset is gone (``groups``), those it does not fit, one whose own
    procedure cannot run with ``model`` (none yet: it runs, the model is asked later), and on the boat ``backend`` one
    whose tasks each boot a VM, where a run takes a whole dataset. ``participant``: its ref, as a job's config names
    it. ``word``: the participant in a job's name. An agent with ACP and a CLI is judged ``way``, the one its run names,
    never changed; with none, the first of ``ways``, else the way that runs more of them, ACP on a tie. ``way``, the one
    judged, and ``ways``, those that run every member the other runs, ACP first, are said for such an agent alone.
    Refused: an unknown participant, a procedure named as one, and a participant that runs no member."""
    if who in definitions.SETUPS:
        raise Refused(f"{who}: a member runs its own procedure when the suite gives it one: name an agent, a Module or a check")
    o = None if who in definitions.CONTROLS else definitions.find(defs["agent"], who) or definitions.find(defs["module"], who)
    if o is None and who not in definitions.CONTROLS:
        raise Refused(f"no agent or Module {who!r}")
    gs = groups(s, defs["benchmark"])

    def members(w: Optional[str]):
        runs, unsupported = [], []
        for g in gs:
            b, settings = g["bench"], g["settings"]
            setup, ran, why = settings.get("setup") or "", who, []
            if b is None:                            # every member of it is gone
                pass
            elif o is None:                          # a check: the members that declare it
                why = [] if definitions.control(b, who) else [f"{b['label']} declares no {who} control"]
            elif setup:
                # the original asks a paper model by its own name, given as the provider serves it too (a benchmark's run in the builder)
                asked = definitions.upstream_name((b.get("setups") or {}).get("original") or {}, model, provider) if setup == "original" else model
                got, said = definitions.setup(b, setup, asked, provider, (settings.get("bench_options") or {}).get("agent", "")) if model else (True, "")
                why, ran = [] if got else [f"{b['label']} cannot run its own procedure: {said}"], setup
            else:
                why = match.fit(b, definitions.by_way(o, w))
            if b and backend == "boat" and definitions.boots_vms(b):
                why = why + [f"{b['label']} boots a VM for each task: on the boat backend it runs a whole dataset, never a suite's tasks alone"]
            for m in g["members"]:
                gone = g["gone"].get(m["id"]) or "; ".join(why)
                if gone:
                    unsupported.append({"member": m["id"], "why": gone})
                else:
                    runs.append({"member": m["id"], "benchmark": definitions.ref_of(b), "dataset": m["dataset"], "units": m["units"], "who": ran,
                                 "bench_options": dict(settings.get("bench_options") or {}), "roles": roles(b, m["dataset"], ran, judge_model),
                                 **({"model": asked} if ran == setup and model else {})})
        return runs, unsupported

    two = o is not None and definitions.both_ways(o.get("start"))
    tried = {w: members(w) for w in (definitions.WAYS if two else (None,))}
    ran_by = {w: {r["member"] for r in got[0]} for w, got in tried.items()}
    ways = [w for w in tried if w and all(ran_by[w] >= x for x in ran_by.values())]
    judged = (way if way in definitions.WAYS else ways[0] if ways else
              max(definitions.WAYS, key=lambda w: (len(ran_by[w]), w == "acp"))) if two else None
    runs, unsupported = tried[judged]
    if not runs:
        raise Refused(f"{who} runs no member: " + "; ".join(f"{x['member']}: {x['why']}" for x in unsupported))
    return {"word": who if o is None else definitions.job_word(o), "participant": who if o is None else o.get("_ref") or o["key"],
            **({"way": judged, "ways": ways} if two else {}),
            "runs": runs, "unsupported": unsupported}
