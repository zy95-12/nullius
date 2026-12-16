"""The standard from a shell.

    PYTHONPATH=app python3 -m nullius.standard.cli list
    PYTHONPATH=app python3 -m nullius.standard.cli check [PATH]
    PYTHONPATH=app python3 -m nullius.standard.cli fit BENCHMARK[@VERSION]
    PYTHONPATH=app python3 -m nullius.standard.cli pins BENCHMARK[@VERSION] [--tag TAG] [--limit N]
    PYTHONPATH=app python3 -m nullius.standard.cli new benchmark|agent|module KEY [--family F] [--port P]
    PYTHONPATH=app python3 -m nullius.standard.cli new version KEY VERSION
    PYTHONPATH=app python3 -m nullius.standard.cli conform AGENT|MODULE --model M [--provider P] [--port PORT ...] [--attempts K] [--option NAME=VALUE ...] [--unsandboxed | --backend container | --backend boat]
    PYTHONPATH=app python3 -m nullius.standard.cli run BENCHMARK[@VERSION] AGENT|MODULE --model M [--provider P] [--units FILE] [--limit N] [-j N] [--option NAME=VALUE ...] [--bench-option NAME=VALUE ...] [--price MODEL=INPUT,OUTPUT[,CACHED,WRITE,WRITE_1H][/TOKENS=INPUT,OUTPUT...] ...] [--max-usd USD] [--max-usd-per-unit USD] [--timeout PHASE=SECONDS ...] [--max-turns N] [--max-calls N] [--constraint KEY=VALUE ...] [--served-by [MODEL=]SLUG[,SLUG...] ...] [--exchanges whole|text|off] [--exchanges-max-mb N] [--unsandboxed | --backend container [--network offline|model|allowlist [--allow HOST[:PORT] ...]] | --backend boat [--boat-size SIZE]]
    PYTHONPATH=app python3 -m nullius.standard.cli run BENCHMARK[@VERSION] nop|oracle [--dataset D] [--units FILE] [--limit N]
    PYTHONPATH=app python3 -m nullius.standard.cli run SUITE[@VERSION] AGENT|MODULE|nop|oracle [--model M] [--launch ID] ...
    PYTHONPATH=app python3 -m nullius.standard.cli prove BENCHMARK[@VERSION] [--dataset D] [--units FILE] [--limit N] [--bench-option NAME=VALUE ...] [--job nop|oracle=JOB_DIR ...]
    PYTHONPATH=app python3 -m nullius.standard.cli run ... --shard I/N [--launch ID]
    PYTHONPATH=app python3 -m nullius.standard.cli merge JOB_DIR... -o OUT [--force]
    PYTHONPATH=app python3 -m nullius.standard.cli set create|list|show|rename|delete|import ...
    PYTHONPATH=app python3 -m nullius.standard.cli run ... --set NAME
    PYTHONPATH=app python3 -m nullius.standard.cli run ... --start-with N|FILE|set:NAME|ids:ID,ID...
    PYTHONPATH=app python3 -m nullius.standard.cli units BENCHMARK --dataset D [--search TEXT] [--category FIELD=VALUE ...] [--json]
    PYTHONPATH=app python3 -m nullius.standard.cli rerun JOB_DIR (--unit ID ... | --units FILE | --unfinished | --next N | --set NAME) [--reason TEXT] [-j N] [--retries N] [--max-usd USD]
    PYTHONPATH=app python3 -m nullius.standard.cli fidelity AGENT --model M [--provider P] [--option NAME=VALUE ...] [--passes N] --unsandboxed
    PYTHONPATH=app python3 -m nullius.standard.cli replay JOB_DIR TRIAL --call N --times K --max-usd USD [changes] [--read CMD] [-j N] [--dry-run] [--out DIR] [--json]
    PYTHONPATH=app python3 -m nullius.standard.cli replay JOB_DIR TRIAL --list [--read CMD] [--json]
    PYTHONPATH=app python3 -m nullius.standard.cli study DIR --times K --max-usd USD [--targets FILE] [--job JOB_DIR --trial TRIAL ... [--every N] [--where REGEX]] [--arm NAME=CHANGES ...] [--read CMD] [--yes REGEX] [--compare A B] [-j N] [--stop-after N] [--dry-run] [--json]
    PYTHONPATH=app python3 -m nullius.standard.cli recount DIR [--read CMD] [--yes REGEX] [--compare A B] [--json]

An agent runs commands as you on the local backend, which is not a sandbox:
an agent's run or conformance check there is refused without ``--unsandboxed``.
``--backend container`` (``docker`` alias) runs each unit's agent or Module in a container whose
only way out is the unit's relay, or a public web proxy when its environment
declares ``network`` (``standard/backends/container.py``), and needs no such yes.
``--backend boat`` runs each unit's agent or Module in a boat.dev VM of its
own, whose only way out is a tunnel to the unit's relay on this machine
(``standard/backends/boat.py``); its API key is Settings → Sandbox's, or ``BOAT_API_KEY``.
A benchmark's control (``nop``, ``oracle``: its ``controls``) runs no agent
and calls no model - only a judged benchmark's judge - so it asks for neither.
``prove`` runs a benchmark's controls and checks its units and that nothing
leaks, and writes what passed into its ``proven`` (``standard/proofs/prove.py``).

A benchmark, an agent or a Module is named by its key (its default
version) or ``key@version``. ``list`` shows every definition - each version, its kits'
scores - and which pairs fit; ``check`` checks the
definitions (or one file); ``new`` writes a definition to fill in, or a new
version of an agent or a Module (``new version``: the default's pins, with
the version replaced, and nothing proven); ``fit`` says, for one benchmark, what can run it, with
its kits' scores, and why the rest cannot; ``conform`` runs the kits and writes each one's score into
``proofs.json`` - passed or failed, and each skill of its kit shown or not (``--attempts K``:
each check K times, held by a majority); a score never decides what runs; ``run`` runs a benchmark into a job under ``--jobs`` (``jobs_standard/``),
or a suite, a run of each member one after the other (``_run_suite``);
``fidelity`` drives an agent over
ACP and through its CLI, compares the requests its model was sent, and
writes the verdict into ``proofs.json`` (``standard/proofs/fidelity.py``); ``replay`` sends one
recorded call of a trial again K times under a spending cap, as it was or changed, and
counts the answers (``standard/runner/replay.py``); ``study`` does it for calls of several trials under named arms of
changes, one cap for all, and compares the arms call by call, and ``recount`` reads a kept study or replay
again by another rule (``standard/runner/study.py``). ``--shard I/N`` runs one
shard of the dataset's units (``standard/runner/shard.py``: by the unit id's hash, then
``--limit``), the job recording its shard and its launch (``--launch``); ``--units FILE``
runs only the units a file lists (``run.units_file``: one id a line), read on
the machine the command runs on, ``--from-run`` or not; ``merge``
puts a launch's shard jobs together into one job (``standard/runner/merge.py``); ``rerun`` runs
chosen tasks of an ended job again in that job, with its settings, each earlier
try kept (``standard/runner/rerun.py``). ``run --start-with`` plans the whole and
starts with some of it; ``rerun --next``, ``--set`` or ``--unfinished`` runs the
rest in the job later. ``set``
keeps a named list of a benchmark's units in the user catalogue, frozen once
made (``standard/runner/sets.py``), and ``run --set NAME`` runs one: its dataset taken
from it, the job recording which set ran. ``units`` lists a
dataset's tasks, searched and counted by category (``standard/runner/units.py``). ``--option``
sets one of the agent's or Module's options (``options`` in its definition);
the rest keep the vendor's defaults, and the job's config records them all.
``--served-by [MODEL=]SLUG[,SLUG...]`` lets only those serving providers answer
a model on OpenRouter, in that order (``run.served_by``); each call's record
names the provider that served it. ``--reasoning [MODEL=]LEVEL`` sets how much
a model reasons on every call sent as it (``run.reasoning``). ``--exchanges`` says what each unit's relay
keeps of its agent's calls (``standard/calls/exchanges.py``): ``whole`` by default,
``text`` without the pictures' bytes, or ``off``; ``--exchanges-max-mb`` bounds
a unit's.
A run says each stage before its first unit, and each unit's end, as one
``[nullius] stage=...`` line on stderr and in the job's ``progress.jsonl``
(``nullius/progress.py``).

Keys come from the process environment, then the saved user settings. Nothing is printed of them. With ``--from-run`` (a run
the builder or a page started, ``standard/pages/recipe.py``) saved settings are not
read: the key is the one the run was handed, ``OPENAI_API_KEY``, and the
endpoint ``OPENAI_BASE_URL`` when it names one (``run_env``); a role's own provider
(``--judge-provider``, ``--simulator-provider``) its own pair, ``providers.role_vars``. The licences a
benchmark's environments declare are never in either: the run reads them from
the benchmark's store (``nullius.secrets``) on this machine, or, on a host, from
the one line its launcher handed it (``licences``). A data provider's token the
benchmark declares is the exception: a run without ``--from-run`` takes the
provider's variable (``HF_TOKEN``) from the environment first.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import signal
import sys
import tempfile
import time

from nullius.standard.runner.retries import MAX_RETRIES, RETRIES
from nullius import constraints as limits, ondisk, paths, prices as price_list, progress, providers, secrets, settings
# The legacy module command needs saved path overrides before install.HOME
# and other runtime defaults are computed.
if __name__ == "__main__" and "--from-run" not in sys.argv[1:]:
    settings.load(paths.settings_file())

from nullius.standard.backends import boat
from nullius.standard.calls import exchanges, relay
from nullius.standard.contract import definitions, match, ports, proofs
from nullius.standard.proofs import conform, fidelity, pins, prove
from nullius.standard.requirements import network_requirements
from nullius.standard.runner import job, merge, rerun, run, sets, shard, suites
from nullius.standard.runner import units as unit_list

ENV_FILE = paths.settings_file()


def _all():
    got, bad = {}, []
    for kind in definitions.KINDS:
        got[kind], b = definitions.load(kind, every=True)
        bad += b
    return got, bad


def _other(key):
    o = definitions.get("agent", key) or definitions.get("module", key)
    if not o:
        why = definitions.refused("agent", key) + definitions.refused("module", key)      # there, its definition refused
        sys.exit("; ".join(why) if why else
                 f"no agent or Module {key!r}: {[d['_ref'] for k in ('agent', 'module') for d in definitions.load(k, every=True)[0]]}")
    return o


def run_env(provider: str, env=os.environ, role: str = "") -> dict:
    """The environment a run started by Nullius reads its provider from:
    ``execution``'s launcher hands every run its one key as ``OPENAI_API_KEY``
    and its endpoint as ``OPENAI_BASE_URL`` (empty for OpenAI's own), so they
    are named here as the provider's own settings and nothing else is - but
    the Boat key, handed the same way to a run on Boat: on a host, the only
    way it has one. ``role``: a role's own provider, handed under its own
    names (``providers.role_vars``)."""
    key, url = providers.role_vars(role) if role else ("OPENAI_API_KEY", "OPENAI_BASE_URL")
    out = {k: v for k, v in env.items() if k in run.KEEP or k == boat.NAME}
    if env.get(key):
        out[providers.key_setting(provider)] = env[key]
    kind, endpoint = providers.split(provider)
    if kind == "custom" and env.get(url):
        out[providers.endpoint_vars(endpoint)[0]] = env[url]
    return out


def _role_provider(value: str) -> str:
    """A role's provider on the command line: a run provider, or ``custom:ID`` for a named endpoint
    (MODEL_<ID>_API_URL, MODEL_<ID>_API_KEY)."""
    if providers.split(value)[0] not in providers.PROVIDERS:
        raise argparse.ArgumentTypeError(f"{value!r}: one of {', '.join(sorted(providers.PROVIDERS))}, or custom:ID")
    return value


def role_env(providers_: dict, from_run: bool, env=os.environ) -> dict:
    """By role, the environment a role's own provider is read from: what the launcher handed it, for a run
    started by Nullius; none otherwise, so the run reads the provider's settings as it does its own."""
    return {r: run_env(p, env, r) for r, p in providers_.items() if p} if from_run else {}


def licences(bench: dict, env=os.environ, from_run: bool = False):
    """(``run.Licences``, the folder to remove after) for a run on a host,
    whose launcher handed it the benchmark's licences as one line
    (``secrets.HANDED``, ``execution``): a licence file is written to
    ``NULLIUS_LICENCE_DIR`` - in memory, ``/dev/shm`` - and nowhere else.
    The line leaves this process's environment once read. On this machine
    the run reads the benchmark's own store; a headless run (not
    ``from_run``) first takes a data provider's token the benchmark declares
    from ``env``, under the provider's variable (``HF_TOKEN``)."""
    line = env.pop(secrets.HANDED, None)
    if not line:
        return (None if from_run else run.Licences(bench, environ=env)), None
    shm = "/dev/shm" if os.path.isdir("/dev/shm") else tempfile.gettempdir()
    spill = env.get("NULLIUS_LICENCE_DIR") or os.path.join(shm, f"nullius-{os.getpid()}")
    return run.Licences.handed(bench, secrets.unpack(line), spill), spill


def scores(d: dict, ports_=None) -> str:
    """``kits agent.task/v1 3/3, agent.search/v1 2/3 failed, agent.computer/v1 not run``: each port ``d`` offers (of
    ``ports_``, when given) that has a kit, with its kit's last score and why it is worth running again
    (``definitions.recheck``); "" for none. A score never decides what it can run."""
    out = []
    for p in d.get("offers") or []:
        if (ports_ is None or p in ports_) and ports.PORTS[p]["kit"]:
            r = definitions.kit_result(d, p)
            note = definitions.recheck(d, p, r)
            out.append(f"{p} " + ("not run" if r is None else str(r.get("passed", "")) + ("" if r["ok"] else " failed"))
                       + (f" ({note})" if note else ""))
    return "kits " + ", ".join(out) if out else ""


def skills(d: dict, ports_=None) -> list:
    """``agent.tools/v1 skills: decoys ✗ · chain ✓ · retry ✗``, for each port
    ``d`` offers (of ``ports_``, when given) whose kit has skills, from its kit's last score."""
    from nullius.standard.pages.recipe import skills_of
    out = []
    for p in d.get("offers") or []:
        got = skills_of(p, definitions.kit_result(d, p)) if ports_ is None or p in ports_ else []
        if got:
            out.append(f"{p} skills: " + " · ".join(f"{s['id']} {'✓' if s['shown'] else '✗'}" for s in got))
    return out


def cmd_pins(a):
    if a.limit is not None and a.limit < 1:
        print("--limit must be a positive whole number", file=sys.stderr)
        return 2
    if a.tag is not None and not pins.TAG.fullmatch(a.tag):
        print("invalid image tag", file=sys.stderr)
        return 2
    bench = definitions.get("benchmark", a.benchmark)
    if bench is None:
        print("no such benchmark", file=sys.stderr)
        return 2
    try:
        refs = pins.references(bench["_here"])
    except (OSError, ValueError, SyntaxError):
        print("not checked: cannot read image pins from images.json or driver.py", file=sys.stderr)
        return 2
    if not refs:
        print("not checked: no image pins found", file=sys.stderr)
        return 2
    code = 0
    for name, ref in refs[:a.limit]:
        state, detail = pins.check(ref, a.tag)
        print(f"{name}: {state}: {detail}", flush=True)
        code = max(code, 2 if state == "not checked" else 0 if state == "same" else 1)
    return code


@definitions.reading()
def cmd_list(a):
    got, bad = _all()
    for kind in definitions.KINDS:
        print(("Modules" if kind == "module" else definitions.KINDS[kind]["dir"]) + ":")
        for d in got[kind]:
            side = d.get("needs") if kind == "benchmark" else d.get("offers")
            print(f"  {d.get('_ref') or d['key']:<18} {'Original only' if kind == 'benchmark' and not side else ('needs ' if kind == 'benchmark' else 'offers ') + ', '.join(side or []) or 'no port'}"
                  + (f" · {definitions.origin_of(d).capitalize()}" if kind != "module" else ""))
            if kind == "benchmark":
                evaluates = definitions.EVALUATES[definitions.evaluation_kind(d)]
                setup = f" · setup {definitions.setup_label(d, 'original')}" if (d.get("setups") or {}).get("original") else ""
                print(f"  {'':<18}   evaluates {evaluates}{setup}")
            cli_way = definitions.by_way(d, "cli") if kind == "agent" else d
            if cli_way.get("_way"):                      # an agent with ACP and a CLI: the offers above are ACP's
                print(f"  {'':<18}   its CLI offers " + (", ".join(cli_way.get("offers") or []) or "no port"))
            up = d.get("upstream") or {}
            if up.get("repository"):
                print(f"  {'':<18}   upstream {up['repository'].removeprefix('https://')} @ "
                      + (f"{up['tag']} ({str(up.get('tested', ''))[:12]})" if up.get("tag") else str(up.get("tested", ""))[:12]))
            if kind == "benchmark" and d.get("needs_skills"):
                print(f"  {'':<18}   and the skills " + "; ".join(f"{', '.join(s)} of {p}" for p, s in d["needs_skills"].items()))
            for note in ([] if kind == "benchmark" else [scores(d), *skills(d)] + ([f"its CLI's {scores(cli_way)}"] if cli_way.get("_way") and scores(cli_way) else [])):
                if note:
                    print(f"  {'':<18}   {note}")
    found, bad_suites = suites.load()
    bad += bad_suites
    if found:
        print("suites:")
    for s in found:
        print(f"  {s['ref']:<18} {suites.tasks(s)} tasks of {len({m['benchmark'] for m in s['members']})} benchmarks")
        labelled = suites.member_labels(s, got["benchmark"])
        for m in s["members"]:
            axes = labelled[m["id"]]
            facts = [f"{family.capitalize()}: {', '.join(axes[family])}" for family in ("capabilities", "domains") if axes[family]]
            print(f"    {m['id']} @ {m['version']}: {len(m['units'])} task{'s' if len(m['units']) != 1 else ''} · " + " · ".join(facts + axes["notes"]))
    t = match.table(got["benchmark"], got["agent"], got["module"])
    print("pairs:")
    for b, row in t.items():
        print(f"  {b}: " + ", ".join(f"{o} {'fits' if not why else 'no'}" for o, why in row.items()))
    for b in bad:
        print("problem:", b)
    return 1 if bad else 0


def catalogue_problems(benches) -> list:
    """A standard benchmark is listed by the catalogue only through its entry:
    benchmark.json beside it, naming the standard among its harnesses, and the
    whole catalogue consistent (nullius.catalogue.catalog.validate)."""
    from nullius.catalogue import catalog
    bad = []
    for b in benches:
        entry = os.path.join(b["_here"], "benchmark.json")
        if not os.path.isfile(entry):
            bad.append(f"benchmark {b['key']}: no benchmark.json beside standard.json (the catalogue's entry)")
            continue
        with open(entry) as f:
            said = json.load(f)
        if "standard" not in (said.get("harness") or []):
            bad.append(f"benchmark {b['key']}: benchmark.json does not name 'standard' in harness")
        if b.get("_version") == b.get("_default") and catalog.origin_of(said) != definitions.origin_of(b):
            bad.append(f"benchmark {b['key']}: benchmark.json says origin {catalog.origin_of(said)}, its default version is {definitions.origin_of(b)}")
    # each benchmark's settings inventory, against every version of it (definitions.settings_problems)
    every = definitions.load("benchmark", every=True)[0]
    for key in dict.fromkeys(b["key"] for b in benches):
        bad += [f"benchmark {key}: {p}" for p in definitions.settings_problems([v for v in every if v["key"] == key])]
    bad += [f"catalogue: {p}" for p in catalog.validate(catalog.load())]
    return bad


def cmd_check(a):
    if a.path:
        with open(a.path) as f:
            d = definitions.names.definition(json.load(f))
        kind = next((k for k, v in definitions.KINDS.items() if v["schema"] == d.get("schema")), None)
        if not kind:
            print(f"schema: one of {[v['schema'] for v in definitions.KINDS.values()]}")
            return 1
        try:
            d = definitions.read_document(a.path, kind)
            bad = definitions.problems(dict(d, _here=os.path.dirname(os.path.abspath(a.path))), kind)
            notes = definitions.warnings(d, kind)
        except (OSError, ValueError) as e:
            bad, notes = [str(e)], []
    else:
        got, bad = _all()
        notes = list(dict.fromkeys(w for found in got.values() for d in found for w in d.get("_warnings", [])))
        for k in definitions.kits():
            bad += [f"kit {k['key']}: {p}" for p in definitions.problems(k, "benchmark")]
        bad += catalogue_problems(got["benchmark"])
    for w in notes:                              # said, never counted: the definition still loads
        print(f"warning: {w}")
    for b in bad:
        print(b)
    print("ok" if not bad else f"{len(bad)} problem(s)")
    return 1 if bad else 0


@definitions.reading()
def cmd_fit(a):
    b = definitions.get("benchmark", a.benchmark)
    if not b:
        sys.exit(f"no benchmark {a.benchmark!r}")
    print(f"{b['label']} ({definitions.said(b['family'])} benchmark) needs: " + (", ".join(b["needs"]) or "no port: it runs only as its Original setup"))
    for p in b["needs"]:
        print(f"  {p}: {ports.PORTS[p]['summary']}")
        have = definitions.port_skills(p)
        for s in (b.get("needs_skills") or {}).get(p) or []:
            print(f"    and its {s} skill: {have.get(s, '')}")
    others = definitions.load("agent" if b["family"] == "agent" else "module", every=True)[0]
    for whole in others:
        # an agent with ACP and a CLI, each way: what it can be given, and its kits' scores, never a reason to refuse it
        for o in [definitions.by_way(whole)] + ([definitions.by_way(whole, "cli")] if definitions.both_ways(whole.get("start")) else []):
            why = match.fit(b, o)
            notes = [] if why else [n for n in [scores(o, b["needs"]), *skills(o, b["needs"])] if n]
            print(f"  {'✓' if not why else '✗'} {o['_ref']}" + (" through its CLI (--option way=cli)" if o.get("_way") else "")
                  + ("" if not why else ": " + "; ".join(why)) + ("" if not notes else " (" + "; ".join(notes) + ")"))
    return 0


TEMPLATES = {
    "benchmark": {
        "standard.json": {
            "schema": "nullius.benchmark/v1", "key": "<KEY>", "label": "<KEY>", "summary": "SAY WHAT ONE UNIT IS AND HOW IT IS SCORED.",
            "family": "{family}", "needs": ["{port}"],
            "upstream": {"repository": "https://github.com/OWNER/REPO", "tested": "FULL 40-CHARACTER COMMIT", "license": "LICENSE"},
            "driver": {"command": ["python3", "{here}/driver.py"]},
            "datasets": [{"id": "main", "label": "main", "path": "PATH/IN/THE/UPSTREAM", "sha256": "SHA256 OF THE FILE", "units": 1}],
            "units": {"noun": "task", "nouns": "tasks"},
            "score": {"kind": "pass", "says": "WHAT A REWARD OF 1 MEANS"},
        },
        "driver.py": '''"""{key}'s driver for the Nullius standard: JSON lines on stdin and stdout.

$NULLIUS_DATASET is the dataset file (checked by its sha256), $NULLIUS_UPSTREAM
the upstream at its tested commit. Each request is one line, {{"op": ...}};
each reply one line, a JSON object, or {{"error": "..."}}.
"""
import json
import os
import sys


def units(dataset):
    return {{"units": []}}                                   # every unit's id, in order


def setup(unit, dir):
    # fill dir, the unit's workspace; return the prompt (agent family) or
    # {{"memory": {{"add": [...], "recall": [...]}}}} (a memory Module)
    return {{"prompt": ""}}
{extra}

def score(unit, dir, transcript, answer):
    return {{"reward": 0.0, "detail": {{}}}}                  # 1.0 is a pass; a score benchmark gives 0..1


HANDLERS = {{"units": units, "setup": setup, "score": score{handlers}}}
for line in sys.stdin:
    try:
        req = json.loads(line)
        out = HANDLERS[req.pop("op")](**req)
    except Exception as e:
        out = {{"error": f"{{type(e).__name__}}: {{e}}"}}
    print(json.dumps(out), flush=True)
''',
    },
    "agent": {
        "agent.json": {
            "schema": "nullius.agent/v1", "key": "<KEY>", "label": "<KEY>", "summary": "SAY WHAT THE AGENT IS AND HOW IT IS DRIVEN.",
            "upstream": {"package": "PACKAGE", "version": "VERSION", "license": "LICENSE"},
            "install": {"npm": ["PACKAGE@VERSION"]},
            "start": {"acp": ["{install}/node_modules/.bin/PROGRAM"]},
            "model": {"apis": ["chat"], "env": {"OPENAI_BASE_URL": "{base_url}", "OPENAI_API_KEY": "{key}", "MODEL": "{model}"}},
        },
    },
    "module": {
        "capability.json": {
            "schema": "nullius.capability/v1", "key": "<KEY>", "label": "<KEY>", "summary": "SAY WHAT THE MODULE KEEPS AND WHAT IT GIVES BACK.",
            "kind": "memory", "start": {"command": ["python3", "{here}/capability.py"]},
        },
        "capability.py": '''"""{key}: cap.memory/v1 in JSON lines.

add {{session}}      keep a session: {{id, date, turns: [{{role, text}}], text}}
recall {{question, date}}  -> {{"memory": "what was kept that bears on the question"}}
                     (date: when the question is asked, only when the benchmark has one)
"""
import json
import sys

for line in sys.stdin:
    req = json.loads(line)
    try:
        if req["op"] == "add":
            out = {{}}
        elif req["op"] == "recall":
            out = {{"memory": ""}}
        else:
            out = {{"error": "unknown op " + req["op"]}}
    except Exception as e:
        out = {{"error": f"{{type(e).__name__}}: {{e}}"}}
    print(json.dumps(out), flush=True)
''',
    },
}
PRODUCE = '''

def produce(unit, dir, recalled, model, base_url, key):
    # a Module benchmark's own step: answer from what the Module recalled,
    # calling the model at base_url (the relay) with key (a placeholder)
    return {{"answer": ""}}
'''


def new_version(key: str, version: str) -> str:
    """Add ``version`` to an agent's or a Module's file: a copy of its default
    version's block with the old version replaced in its pins, nothing proven.
    A file without ``versions`` is turned into one first, its one version kept
    as it was. Existing evidence stays in ``proofs.json``; the new version has
    none. Returns the definition's path."""
    if not definitions._KEY.match(key):
        sys.exit(f"no agent, Module or benchmark {key!r}")
    kind = next((k for k in ("agent", "module", "benchmark")
                 if (folder := definitions.entry_dir(k, key))
                 and os.path.isfile(definitions.definition_path(folder, k))), None)
    if not kind:
        sys.exit(f"no agent, Module or benchmark {key!r}")
    if not definitions._VERSION.match(version):
        sys.exit("a version is letters, digits and . + _ -")
    source = definitions.definition_path(definitions.entry_dir(kind, key), kind)

    def check(d):
        if "versions" not in d and not (d.get("upstream") or {}).get("version"):
            sys.exit(f"{source}: upstream.version is not set, so its one version has no name")
        if version in definitions.versions(d):
            sys.exit(f"{key} has a version {version} already")

    check(definitions.read_document(source, kind))
    folder = definitions.writable_dir(kind, key)
    path = definitions.definition_path(folder, kind)
    with definitions._locked(path):
        d = definitions.read_document(path, kind)
        check(d)
        evidence = proofs.document(d, kind)
        d = proofs.strip(d)
        if "versions" not in d:
            up = dict(d.get("upstream") or {})
            old = str(up.pop("version"))
            # A benchmark shares its execution settings until an author says what differs.
            block = {} if kind == "benchmark" else {"install": d.pop("install", {})}
            d["upstream"] = up
            d["default"], d["versions"] = old, {old: block}
        old = d["default"]
        copy = json.loads(json.dumps(d["versions"][old]).replace(old, version))
        d["versions"] = {version: copy, **d["versions"]}
        # Old-version evidence is valid for both manifests; publish it first so
        # interruption cannot discard proofs while stripping their legacy fields.
        proofs.write(folder, evidence)
        if "family" in d:
            d["family"] = definitions.names.wire(d["family"])
        ondisk.write_whole(path, json.dumps(d, indent=2) + "\n")
    print(f"wrote {path}: {key}@{version} beside {', '.join(v for v in d['versions'] if v != version)} (default still {old})")
    if kind != "module":
        print('a fork, or someone\'s fixes: say "origin": "experiment" in its upstream')
    if kind == "benchmark":
        print(f"next: say what differs in it (upstream, datasets, driver, score, limits, controls, environments), then: "
              f"cli check, and cli prove {key}@{version} --limit 3; make it the default by setting \"default\": \"{version}\"")
        return path
    print(f"next: check its pins, then: cli check, and cli conform {key}@{version} --model gpt-5-mini"
          + (" --unsandboxed" if kind == "agent" else "") + f"; make it the default by setting \"default\": \"{version}\"")
    return path


def cmd_new(a):
    """A definition to fill in, in the catalogue folder it belongs in."""
    if a.kind == "version":
        if not a.version:
            sys.exit("new version KEY VERSION")
        new_version(a.key, a.version)
        return 0
    kind, key = a.kind, a.key
    if not definitions._KEY.match(key):
        sys.exit("a key is lower case letters, digits and dashes")
    selected_dir = definitions.entry_dir(kind, key)
    selected = definitions.definition_path(selected_dir, kind) if selected_dir else None
    if selected and os.path.exists(selected):
        sys.exit(f"{selected} exists already")
    folder = definitions.writable_dir(kind, key)
    os.makedirs(folder, exist_ok=True)
    family = a.family or "agent"
    port = a.port or ("agent.task/v1" if family == "agent" else "cap.memory/v1")
    for fname, body in TEMPLATES[kind].items():
        if isinstance(body, dict):
            text = json.dumps(body, indent=2).replace('"<KEY>"', json.dumps(key)).replace('"{family}"', json.dumps(definitions.names.wire(family))) \
                .replace('"{port}"', json.dumps(port))
        else:
            feat = family == "module"
            text = body.format(key=key, extra=PRODUCE.format() if feat else "", handlers=', "produce": produce' if feat else "")
        path = os.path.join(folder, fname)
        if os.path.exists(path):
            print("kept", path)
            continue
        with open(path, "w") as f:
            f.write(text + ("\n" if not text.endswith("\n") else ""))
        print("wrote", path)
    if kind == "benchmark":
        then = f"cli run {key} goose --model gpt-5-mini --limit 2 --unsandboxed"
    else:
        then = f"cli conform {key} --model gpt-5-mini" + (" --unsandboxed" if kind == "agent" else "")
    if kind != "module":
        print("recommended: an official version first (a tag, branch or commit of the official source), an experiment after it")
    print(f"next: fill in the CAPITALS{', add benchmark.json beside it (the catalogue entry)' if kind == 'benchmark' else ''}, "
          f"then: cli check, and {then}")
    return 0


def options(pairs, flag: str = "--option", form: str = "NAME=VALUE") -> dict:
    """``--option name=value``, repeatable, as {name: value}."""
    out = {}
    for p in pairs or []:
        name, eq, value = p.partition("=")
        if not eq or not name:
            sys.exit(f"{flag} {p!r}: {form}")
        out[name.strip()] = value.strip()
    return out


def timeouts(pairs) -> dict:
    """``--timeout PHASE=SECONDS``, repeatable, as {phase: seconds}; ``run`` checks the phases and the values."""
    return options(pairs, "--timeout", "PHASE=SECONDS")


def constraint_values(pairs) -> dict:
    """``--constraint KEY=VALUE``, repeatable: what the machine allows the run (``nullius.constraints``)."""
    out = {}
    for p in pairs or []:
        key, eq, value = p.partition("=")
        if not eq or key not in limits.BY_KEY:
            sys.exit(f"--constraint {p!r}: KEY=VALUE, KEY one of {', '.join(limits.BY_KEY)}")
        try:
            out[key] = limits.cli_value(key, value)
        except ValueError:
            sys.exit(f"--constraint {p!r}: not a value of {key}")
    return out


def prices(given) -> dict:
    """``--price MODEL=INPUT,OUTPUT[,CACHED,WRITE,WRITE_1H][/TOKENS=INPUT,OUTPUT...]``, repeatable: this run's own prices, over the user's list."""
    out = {}
    for p in given or []:
        try:
            name, row = price_list.parse(p)
        except ValueError as e:
            sys.exit(str(e))
        out[name] = row
    return out


def _at_least_one(value: str) -> int:
    """``-j`` and ``--attempts``: a whole number of at least 1, as the run builder takes them."""
    try:
        n = int(value)
    except ValueError:
        raise argparse.ArgumentTypeError(f"{value!r} is not a whole number")
    if n < 1:
        raise argparse.ArgumentTypeError(f"{n} is not at least 1")
    return n


def _retries(value: str) -> int:
    """``--retries``: a whole number from 0 to ``MAX_RETRIES``."""
    try:
        n = int(value)
    except ValueError:
        raise argparse.ArgumentTypeError(f"{value!r} is not a whole number")
    if not 0 <= n <= MAX_RETRIES:
        raise argparse.ArgumentTypeError(f"{n} is not between 0 and {MAX_RETRIES}")
    return n


def cmd_conform(a):
    o = _other(a.other)
    if a.max_usd_per_unit is not None:
        try:
            price_list.update()
        except ValueError as e:
            print("refused: capped conformance needs current model prices:", e)
            return 2
    try:
        got = conform.check(o, model=a.model, provider=a.provider, which=a.port or None, jobs_root=a.jobs, say=print,
                            unsandboxed=a.unsandboxed, stamp=a.stamp, backend=a.backend, env=run_env(a.provider) if a.from_run else None,
                            options=options(a.option), repeat=a.repeat, fixture_image=a.fixture_image,
                            max_usd_per_unit=a.max_usd_per_unit, max_calls=a.max_calls)
    except run.Refused as e:
        print("refused:", e)
        return 2
    return 0 if all(r["ok"] for r in got.values()) else 1


def _bench(key):
    """A benchmark of the catalogue, or a conformance kit by its key."""
    b = definitions.get("benchmark", key) or next((k for k in definitions.kits() if k["key"] == key), None)
    if not b:
        sys.exit("; ".join(definitions.refused("benchmark", key)) or f"no benchmark {key!r}")
    return b


# the options a suite refuses (``suites.FIXED``), by their name in the command's namespace
_NOT_FOR_SUITE = (("dataset", "--dataset"), ("task_set", "--set"), ("units", "--units"), ("bench_option", "--bench-option"))


def _for_member(given, a, roles):
    """``--reasoning`` or ``--served-by`` as one member takes it: without the entries that name the model of a
    judge or a simulator (``--judge-model``, ``--simulator-model``) the member does not call."""
    called = {a.model} | {getattr(a, f"{r}_model") for r in roles}
    gone = {getattr(a, f"{r}_model") for r in ("judge", "simulator") if r not in roles} - called
    return [x for x in given or [] if "=" not in x or x.partition("=")[0] not in gone] or None


def _run_suite(a, s) -> int:
    """``run SUITE PARTICIPANT``: one ordinary ``run`` per member the participant runs (``suites.plan``), one after the
    other, into ``--jobs``, with the command's options as typed (``--limit`` and ``--start-with`` are then each
    member's, and an option a run refuses is refused by each) plus the member's dataset and tasks, its benchmark's
    options in the suite, its job's name, the one launch id of the suite run (``--launch``, else ``--name``, else
    the day's), and the suite's record in its config: the suite, its version, the member, the participant and its
    model, and the members unsupported for it, which are said first, and those run by their own procedure. A task its
    benchmark no longer has is said and recorded (``missing``), and the member's other tasks run. A member whose job's config.json is there is skipped
    and said (``rerun --unfinished`` finishes one), one whose folder has none starts again into it; a folder that holds another run fails its member. A member that
    fails never stops the next: exit 2 when refused before any member, 3 when a member failed, else 0."""
    said = suites.fixed({flag: getattr(a, field) for field, flag in _NOT_FOR_SUITE})
    if said:
        print("refused:", said[0])
        return 2
    d = _all()[0]
    try:
        s = suites.select(s, a.member)
        named = options(a.option).get("way")
        p = suites.plan(s, d, a.other, model=a.model or "", provider=a.provider, backend=a.backend, judge_model=a.judge_model or "",
                        way=named)
        if a.other not in definitions.CONTROLS and not a.model:
            raise run.Refused("--model: the model the agent or the Module is run with")
    except (run.Refused, suites.Refused) as e:
        print("refused:", e)
        return 2
    runs, ref = p["runs"], f"{s['key']}@{s['version']}"
    for x in p["unsupported"]:                   # said first: no run takes them
        print(f"unsupported: {x['member']}: {x['why']}")
    launch = a.launch or a.name or shard.launch_id(ref, p["word"], a.model or "")
    part = _shard(a.shard)
    # a member run by its own procedure runs, and is recorded unsupported for the participant: its result is not theirs
    own = [{"member": r["member"], "why": "run by its own procedure"} for r in runs if r["who"] in definitions.SETUPS]
    record = {"key": s["key"], "version": s["version"], "participant": p["participant"], **({"model": a.model} if a.model else {}),
              "unsupported": p["unsupported"] + own}
    failed = []
    handed = os.environ.pop(secrets.HANDED, None)      # a host's licences, every member's: each run takes its own (``licences``)
    for i, r in enumerate(runs, 1):
        if handed:
            os.environ[secrets.HANDED] = handed
        name = suites.job_name(launch, r["member"], part)
        job_dir, mine = os.path.join(a.jobs, name), dict(record, member=r["member"])
        try:
            there = merge._read(os.path.join(job_dir, "config.json")) if os.path.isfile(os.path.join(job_dir, "config.json")) else None
            said = ((there or {}).get("standard") or {}).get("suite") or {}
            if there is not None and all(said.get(k) == mine.get(k) for k in ("key", "version", "member", "participant", "model")):
                print(f"run {i} of {len(runs)}: {name}: its job is there, skipped (nullius standard rerun {job_dir} --unfinished finishes one)")
                continue
            if there == {}:
                print(f"run {i} of {len(runs)}: refused: {job_dir}: its config.json cannot be read: move the folder aside or give another --name")
                code = 2
            elif there is not None:
                by = p["participant"] + (f" with {a.model}" if a.model else "")
                print(f"run {i} of {len(runs)}: refused: {job_dir} holds another run than {r['member']} of {ref} by {by}: give another --name")
                code = 2
            else:
                print(f"run {i} of {len(runs)}: {name}", flush=True)
                listed = {"name": ref, "sha256": hashlib.sha256("\n".join(r["units"]).encode()).hexdigest(), "units": r["units"]}
                # one way for all its members: the one named, else the plan's; a member's own procedure has none
                way = ["way=cli"] if p.get("way") == "cli" and not named and r["who"] == a.other else []
                given = [o for o in a.option or [] if r["who"] == a.other or o.split("=", 1)[0].strip() != "way"]
                code = cmd_run(argparse.Namespace(**dict(vars(a), benchmark=r["benchmark"], other=r["who"], dataset=r["dataset"], model=r.get("model") or a.model,
                                                         option=given + way or None,
                                                         bench_option=[f"{k}={v}" for k, v in r["bench_options"].items()] or None,
                                                         name=name, launch=launch, suite_record=mine, suite_units=listed, member=None,
                                                         # a judge's or simulator's options reach the members that call one alone
                                                         reasoning=_for_member(a.reasoning, a, r["roles"]),
                                                         served_by=_for_member(a.served_by, a, r["roles"]),
                                                         **{f"{role}_{k}": None for role in ("judge", "simulator")
                                                            if role not in r["roles"] for k in ("model", "provider")})))
        except OSError as e:                     # its job's folder: this member's alone, the next one still runs
            print(f"refused: {name}: {e.strerror or e}" + (f": {e.filename}" if e.filename else ""))
            code = 3
        if code:
            failed.append(name)
    os.environ.pop(secrets.HANDED, None)
    if failed:
        print("failed:", ", ".join(failed))
    return 3 if failed else 0


def cmd_run(a):
    s = suites.find(a.benchmark)
    if s:
        return _run_suite(a, s)
    if getattr(a, "member", None) is not None:
        print("refused: --member selects members of a suite: name a suite instead of a benchmark")
        return 2
    b = _bench(a.benchmark)
    task_set, dataset, bench_options = None, a.dataset, options(a.bench_option)
    if a.task_set is not None:
        # the set's dataset over the run's, refused where it differs: before anything starts
        try:
            task_set, dataset = sets.for_run(b, a.task_set, dataset=a.dataset, units_given=a.units is not None)
        except sets.Refused as e:
            print("refused:", e)
            return 2
    if a.other in definitions.CONTROLS:
        other = definitions.control(b, a.other)
        if other is None:
            sys.exit(f"{b['label']} declares no {a.other} control (controls in its standard.json)")
    elif a.other in definitions.SETUPS:
        other, why = definitions.setup(b, a.other, a.model or "", a.provider, options(a.bench_option).get("agent", ""))
        if other is None:
            print("refused:", why)
            return 2
    elif not a.model:
        sys.exit("--model: the model the agent or the Module is run with")
    else:
        other = _other(a.other)
    if a.backend == "local" and other.get("_kind") not in ("control", "upstream") and definitions.needs_container(b):
        print(f"refused: every {(b.get('units') or {}).get('noun', 'unit')} of {b['label']} needs a container: run it with --backend container")
        return 2
    given = constraint_values(a.constraint)
    why = "; ".join(limits.problems(given))
    if not why:
        try:
            limits.confine(given)                # before any thread: every process this one starts inherits it
        except OSError as e:
            why = f"cpu_set: {e.strerror or e}"
    if why:
        print("refused: constraints:", why)
        return 2
    try:
        network = network_requirements.tier(a.network, a.allow)
    except ValueError as e:
        print("refused:", e)
        return 2
    if a.backend == "boat" and definitions.boots_vms(b):
        if network:
            print(f"refused: --network {a.network}: a whole-task Boat VM is not on a network Nullius holds: "
                  "run it with --backend container")
            return 2
        return _boat_units(a, b, other)
    # a cap counts each call at its model's price: the public list fetched first (Settings, Model prices); a machine
    # that cannot reach it runs uncapped where a model has no price, and says so (run.Run)
    unreachable = None
    if a.max_usd is not None or a.max_usd_per_unit is not None:
        try:
            price_list.update()
        except ValueError as e:
            unreachable = str(e)
    try:
        start = start_with(b, a.start_with, dataset) if a.start_with is not None else None
    except (run.Refused, sets.Refused) as e:
        print("refused:", e)
        return 2
    held, spill = licences(b, from_run=a.from_run)
    try:
        job, failed = run.run_and_report(b, other, model=a.model or "", provider=a.provider, dataset=dataset, limit=a.limit,
                      concurrency=a.concurrency, jobs_root=a.jobs, name=a.name, unsandboxed=a.unsandboxed, judge_model=a.judge_model, backend=a.backend,
                      boat_size=a.boat_size, relay_container=a.relay_container, simulator_model=a.simulator_model, options=options(a.option), shard=_shard(a.shard), launch=a.launch,
                      suite=getattr(a, "suite_record", None),
                      shard_by=a.shard_by, licences=held, bench_options=bench_options, repeat=a.repeat, retries=a.retries,
                      remove_images=a.remove_images,
                      prices=prices(a.price), max_usd=a.max_usd, max_usd_per_unit=a.max_usd_per_unit, prices_unreachable=unreachable,
                      constraints=given,
                      timeouts=timeouts(a.timeout), max_turns=a.max_turns, max_calls=a.max_calls,
                      exchanges=a.exchanges, exchanges_max_mb=a.exchanges_max_mb,
                      **({"units_file": run.units_file(a.units)} if a.units is not None else
                         {"units_file": a.suite_units} if getattr(a, "suite_units", None) else {}),
                      **({"task_set": task_set} if task_set else {}),
                      **({"start_with": start} if start else {}),
                      **({"served_by": run.served_by(a.served_by, a.model or "")} if a.served_by else {}),
                      **({"reasoning": run.reasoning(a.reasoning, a.model or "")} if a.reasoning else {}),
                      judge_provider=a.judge_provider, simulator_provider=a.simulator_provider,
                      role_env=role_env({"judge": a.judge_provider, "simulator": a.simulator_provider}, a.from_run),
                      network=network,
                      **({"env": run_env(a.provider)} if a.from_run else {}))
    except run.Refused as e:
        print("refused:", e)
        return 2
    finally:
        if spill:
            shutil.rmtree(spill, ignore_errors=True)
    print(job)
    # no unit reached a verdict (a refusing endpoint, every unit an error) or the spending cap's ledger could not be
    # read: the run failed, and says so
    # by its exit status, so a launch of several agents pauses rather than running the next into the same error.
    # A run its spending cap stopped did what was asked of it: no failure
    return 3 if failed else 0


def start_with(bench: dict, value: str, dataset: str | None = None) -> dict:
    """``run --start-with``: the tasks a run starts with (``run.Run``'s ``start_with``). A whole number is a count,
    ``set:NAME`` a task set of the benchmark (of a set of several datasets, its list of the run's ``dataset``),
    ``ids:ID,ID,...`` the units named there (the run builder's form), anything else a file of ids
    (``run.units_file``)."""
    value = value.strip()
    if value.isdigit():
        if int(value) < 1:
            raise run.Refused(f"--start-with {value}: begin with one unit at least")
        return {"count": int(value)}
    if value.startswith("ids:"):
        ids = value[4:].split(",")
        if not value[4:] or any(not u or u != u.strip() or u.startswith("#") for u in ids):
            raise run.Refused(f"--start-with ids:ID,ID,...: ids separated by commas, none empty or with a space around it")
        twice = sorted({u for u in ids if ids.count(u) > 1})
        if twice:
            raise run.Refused(f"--start-with ids: {', '.join(twice)} given more than once")
        return {"ids": ids}
    if value.startswith("set:"):
        return set_units(bench["key"], value[4:], dataset, "--start-with set:")
    try:
        return {"units_file": run.units_file(value)}
    except run.Refused as e:
        raise run.Refused(str(e).replace("--units", "--start-with", 1))


def set_units(benchmark: str, ref: str, dataset: str | None, flag: str) -> dict:
    """The task set ``ref`` as the tasks of a run of ``dataset``: {"task_set": its record, "dataset": its dataset}. Of
    a set of several datasets, its list of ``dataset``, refused when it holds none; of a set of one, that one, for
    the run to check against its own."""
    name, rev = sets.split_ref(ref)
    entry = sets.load(benchmark, name)
    got = sets.latest(entry, rev)
    if "datasets" not in entry:
        return {"task_set": sets.record(entry, got), "dataset": entry["dataset"]}
    if dataset not in entry["datasets"]:
        raise sets.Refused(f"{flag}{ref}: the task set {name} mixes the datasets {', '.join(entry['datasets'])}"
                           + (f", not {dataset}" if dataset else "; give --dataset, one of them"))
    return {"task_set": sets.record(entry, got, dataset), "dataset": dataset}


def boat_credentials(a, bench, other, vals) -> dict:
    """Only the selected providers and declared benchmark licences cross SSH stdin."""
    import base64
    needs = definitions.option_needs(bench, vals)
    out = {}
    judged = (bench.get("score") or {}).get("judge") or (getattr(a, "judge_model", None) and (bench.get("score") or {}).get("experiment_judge"))
    if other["_kind"] != "control" or judged or needs["embeddings"] or needs["reranker"]:
        base, key = run.provider_endpoint(a.provider, run_env(a.provider) if a.from_run else os.environ)
        out.update(OPENAI_API_KEY=key, OPENAI_BASE_URL=base)
    for role, p in (("judge", getattr(a, "judge_provider", None) if judged else None),
                    ("simulator", getattr(a, "simulator_provider", None) if other["_kind"] != "control" and definitions.simulator_of(
                        bench, getattr(a, "dataset", None) or bench["datasets"][0]["id"]) else None)):   # as run reads its dataset
        if p:
            base, key = run.provider_endpoint(p, run_env(p, os.environ, role) if a.from_run else os.environ)
            out.update(zip(providers.role_vars(role), (key, base)))
    held, spill = licences(bench, from_run=a.from_run)
    try:
        held = held or run.Licences(bench)
        values = {}
        for name in held.kinds:
            item = held.get(name)
            if item:
                if item["kind"] == "file":
                    with open(item["path"], "rb") as f:
                        value = f.read()
                else:
                    value = item["value"].encode()
                values[name] = base64.b64encode(value).decode()
        if values:
            out[secrets.HANDED] = base64.b64encode(json.dumps(values).encode()).decode()
    finally:
        if spill:
            shutil.rmtree(spill, ignore_errors=True)
    return out


def _boat_units(a, b, other) -> int:
    """A benchmark whose units boot VMs of their own, on Boat: each unit whole in a Boat VM (``boat_units``)."""
    from nullius.standard.runner import boat_units
    if a.units or a.shard or a.start_with is not None:
        print("refused: whole-task Boat runs do not accept --units, --shard or --start-with; choose a dataset and --limit")
        return 2
    ds = a.dataset or b["datasets"][0]["id"]
    vals, bad = definitions.bench_options_of(b, ds, options(a.bench_option),
                                            a.other if other["_kind"] == "upstream" else "yours",
                                            kind=other["_kind"])
    if bad:
        print("refused:", "; ".join(bad))
        return 2
    words = [b["key"] if "_version" not in b else definitions.ref_of(b), a.other, "--provider", a.provider,
             "--dataset", ds, "--attempts", str(a.repeat), *(["--retries", str(a.retries)] if a.retries is not None else [])]
    for field in ("model", "judge_model", "simulator_model", "judge_provider", "simulator_provider", "max_usd_per_unit", "max_turns", "max_calls"):
        value = getattr(a, field)
        if value is not None:
            words += ["--" + field.replace("_", "-"), str(value)]
    for field in ("bench_option", "option", "timeout", "constraint", "served_by", "reasoning", "price"):
        for value in getattr(a, field) or []:
            words += ["--" + field.replace("_", "-"), value]
    # Saved price overrides belong to the launching profile, not the fresh VM.
    needs = definitions.option_needs(b, vals)
    models = [a.model, other.get("sent"), a.judge_model or providers.official_as((definitions.judge_of(b, next((x for x in b["datasets"] if x["id"] == ds), None)) or {"model": ""}), a.judge_provider or a.provider),
              (a.simulator_model or providers.official_as(sim, a.simulator_provider or a.provider)) if (sim := definitions.simulator_of(b, ds)) else "",
              *[providers.served_as(m, a.provider) for m in needs["embeddings"] + needs["reranker"]]]
    explicit = prices(a.price)
    for model, row in price_list.given(models, price_list.table()).items():
        if model not in explicit:
            words += ["--price", model + "=" + price_list.text(row)]
    if a.remove_images:
        words.append("--remove-images")
    try:
        _, wanted = boat_units.plan(b, ds, a.limit)
        if a.max_usd is not None:
            if not 0 < a.max_usd < float("inf"):
                raise boat_units.Refused("--max-usd must be finite and above zero")
            # Independent VMs cannot share a ledger: each gets an equal, bounded share.
            words += ["--max-usd", str(a.max_usd / len(wanted))]
        creds = boat_credentials(a, b, other, vals)
    except (run.Refused, boat_units.Refused) as e:
        print("refused:", e)
        return 2
    stamp = time.strftime("%Y-%m-%d__%H-%M-%S")
    name = a.name or f"{stamp}__{definitions.job_word(b)}__{definitions.job_word(other)}"
    try:
        job_dir, failed = boat_units.run(b, words, dataset=a.dataset or b["datasets"][0]["id"], limit=a.limit,
                                         concurrency=a.concurrency, jobs_root=a.jobs, name=name, size=a.boat_size,
                                         launch=a.launch or shard.launch_id(definitions.job_word(b), definitions.job_word(other), ""),
                                         needs=definitions.option_needs(b, vals)["host"], credentials=creds, say=lambda s: print(s, flush=True),
                                         env={**os.environ, **run_env(a.provider)} if a.from_run else os.environ)
    except (boat_units.Refused, boat.Unavailable, merge.Refused) as e:
        print("refused:", e)
        return 2
    print(job_dir)
    return 3 if failed else 0


def _shard(spec):
    if not spec:
        return None
    try:
        return shard.parse(spec)
    except ValueError as e:
        sys.exit(str(e))


def cmd_traces(a):
    said = {"full": "with model calls and tool calls", "partial": "without tool times: the trial kept no ACP events",
            "empty": "nothing recorded", "control": "controls, with nothing to show", "has_trace": "already have a trace, left as they are",
            "not_standard": "not standard runs", "unreadable": "could not be read"}
    counts = {}
    for trial in job.trial_dirs(a.root):
        try:
            got = job.backfill_trace(trial, write=not a.dry_run)
        except (OSError, ValueError, KeyError, TypeError, AttributeError) as e:
            got = "unreadable"
            print(f"{trial}: {e}", file=sys.stderr)
        counts[got] = counts.get(got, 0) + 1
    made = counts.get("full", 0) + counts.get("partial", 0)
    print(f"{'would write' if a.dry_run else 'wrote'} {made} traces")
    for name in ("full", "partial", "empty", "control", "has_trace", "not_standard", "unreadable"):
        if counts.get(name):
            print(f"  {counts[name]:>5}  {said[name]}")
    return 1 if counts.get("unreadable") else 0


def cmd_merge(a):
    try:
        got = merge.merge(a.jobs, a.out, force=a.force)
    except merge.Refused as e:
        print("refused:", e)
        return 2
    print(f"{got['out']}: {got['trials']} trials from {len(got['merged_from'])} shards")
    for line in got["notes"]:
        print("  " + line)
    return 0


SET_EPILOG = """\
A set is frozen once made: another list of tasks is another set. Its name is
any words; the name commands take is made from them, in lower case with
hyphens ("first ten" makes first-ten), with -2 and on for a second equal one.

examples:
  nullius standard set create humaneval "first ten" --dataset humaneval --units ten.txt --description "a quick look"
  nullius standard set create humaneval misses --from-job jobs_standard/JOB --outcome failed,infra
  nullius standard set create osworld1@044bc33 "chrome tabs" --dataset test_nogdrive --search tab --category domain=chrome
  nullius standard set create gaia "twenty" --dataset gaia-validation --sample 20 --seed 7
  nullius standard set show humaneval first-ten --json
  nullius standard set rename humaneval misses "misses of June"
  nullius standard set delete humaneval misses-of-june
  nullius standard run humaneval goose --model M --set first-ten --unsandboxed

exit codes:
  0  done
  1  unexpected error (a traceback: report it)
  2  usage, or refused: a name not allowed, a list the set cannot hold, an import that conflicts,
     an entry of the earlier format, a --sample larger than the list
  3  not found: no such benchmark, set, file or job
"""


def _refused(e: Exception) -> int:
    print(f"refused: {e}", file=sys.stderr)
    return 3 if isinstance(e, (sets.NotFound, unit_list.NotFound)) else 2


def _listed_units(path: str) -> list:
    """A ``--units`` file's ids, read by the rules ``run --units`` reads it by."""
    if not os.path.isfile(path):
        raise sets.NotFound(f"--units {path}: no such file")
    try:
        return run.units_file(path)["units"]
    except run.Refused as e:
        raise sets.Refused(str(e))


def _set_rows(entry: dict) -> dict:
    return {"benchmark": entry["benchmark"], "name": entry["name"], "label": sets.label_of(entry), "id": entry["id"],
            "units": sets.size(entry), "dataset": sets.datasets_of(entry)[0], "datasets": sets.datasets_of(entry),
            "parts": {d: len(ids) for d, ids in sets.parts(entry).items()}, "version": entry.get("version") or "",
            "description": entry.get("description") or ""}


def _parts_line(parts: dict) -> str:
    """A set's datasets as a line says them: its one, or each with its number of ids."""
    return next(iter(parts)) if len(parts) == 1 else ", ".join(f"{d} {n}" for d, n in parts.items())


def _find_bench(key):
    """A benchmark of the catalogue, or a conformance kit, by its key; None when there is none."""
    return definitions.get("benchmark", key) or next((k for k in definitions.kits() if k["key"] == key), None)


def cmd_set_create(a):
    b = _find_bench(a.benchmark)
    if b is None:
        raise sets.NotFound(f"no benchmark {a.benchmark!r}")
    filtered = a.search is not None or bool(a.category)
    listed = filtered or a.sample is not None
    if a.seed is not None and a.sample is None:
        raise sets.Refused("--seed draws --sample's tasks: give it with --sample")
    if sum((a.units is not None, a.questions is not None, a.from_job is not None, listed)) != 1:
        raise sets.Refused("set create: --units FILE, --questions FILE, --from-job JOB_DIR, or --search, --category and --sample")
    if a.from_job is None and (a.outcome or a.unit):
        raise sets.Refused("--outcome and --unit choose a job's trials: give them with --from-job")
    seed = None
    given = a.dataset or []
    if a.units is None and len(given) > 1:
        raise sets.Refused("--dataset once, but with --units: a set of several datasets is each --dataset D --units FILE")
    a.dataset = given[0] if given else None
    if a.questions is not None:
        got = sets.from_questions(b, sets._dataset(b, a.dataset), _listed_units(a.questions))
        got["note"] = "questions from " + os.path.basename(a.questions)
    elif a.units is not None:
        # each --units FILE the ids of the --dataset beside it, in order: two or more pairs make a mixed set
        if len(a.units) != max(1, len(given)) or (len(a.units) > 1 and len(set(given)) != len(given)):
            raise sets.Refused("--dataset D --units FILE for each dataset of the set, each dataset once")
        named = given or [None]
        got = {"parts": {sets._dataset(b, d): _listed_units(f) for d, f in zip(named, a.units)},
               "note": "from " + ", ".join(os.path.basename(f) for f in a.units)}
    elif listed:
        # the ids the listing matches today, under the benchmark's default options, or --sample of them drawn at
        # random; the note keeps the filter and the seed
        dataset = sets._dataset(b, a.dataset)
        chosen = unit_list.categories_of(a.category)
        found = unit_list.find(b, dataset, search=a.search or "", categories=chosen, size=None,
                               licences=run.Licences(b, environ=os.environ))
        if not found["total"]:
            raise sets.Refused(f"no task of {dataset} matches {unit_list.filter_text(a.search or '', chosen)}")
        ids = [t["id"] for t in found["tasks"]]
        if a.sample is not None:
            ids, seed = unit_list.draw(ids, a.sample, a.seed)
            note = unit_list.sample_note(a.sample, seed, a.search or "", chosen)
        else:
            note = f"matched by {unit_list.filter_text(a.search or '', chosen)}"
        got = {"dataset": dataset, "units": ids, "note": note}
    else:
        got = sets.from_job(b, a.from_job, a.outcome, a.unit)
        if a.dataset and a.dataset != got["dataset"]:
            raise sets.Refused(f"--dataset {a.dataset}: the job ran the dataset {got['dataset']}")
    if "parts" in got:
        entry = sets.create(b, a.label, parts=got["parts"], questions=got.get("questions"), description=a.description, note=got["note"])
    else:
        entry = sets.create(b, a.label, dataset=got["dataset"], units=got["units"], questions=got.get("questions"), description=a.description, note=got["note"])
    n = sets.size(entry)
    print(f"wrote {sets.path_of(entry['benchmark'], entry['name'])}: {_named(entry)}, "
          f"{n} {b['units']['nouns'] if n != 1 else b['units']['noun']} of "
          + _parts_line({d: len(ids) for d, ids in sets.parts(entry).items()})
          + (f" at {sets.version_label(b, entry['version'])}" if entry.get("version") else "")
          + (f", drawn with --seed {seed}" if seed is not None else ""))
    return 0


def _named(entry: dict) -> str:
    """A set as a line of output names it: its name, and its label when that is other words."""
    label = sets.label_of(entry)
    return entry["name"] if label == entry["name"] else f"{entry['name']} ({label})"


def cmd_set_list(a):
    got, bad = sets.entries(a.benchmark)
    for problem in bad:
        print("problem:", problem, file=sys.stderr)
    rows = [_set_rows(e) for e in got]
    if a.json:
        print(json.dumps(rows, indent=2))
        return 0
    for r in rows:
        print(f"{r['benchmark']:<16} {r['name']:<24} {r['units']:>6} units of {_parts_line(r['parts'])}"
              + (f" at {r['version']}" if r["version"] else "")
              + (f"  {r['label']}" if r["label"] != r["name"] else "") + (f"  {r['description']}" if r["description"] else ""))
    return 0


def cmd_set_show(a):
    name, rev = sets.split_ref(a.ref)
    entry = sets.load(a.benchmark, name)
    got = sets.latest(entry, rev)
    if a.json:
        listed = {"parts": got["parts"]} if "parts" in got else {"units": got["units"]}
        print(json.dumps({**{k: entry[k] for k in sets.HEADER if k in entry}, "label": sets.label_of(entry),
                          "date": got["date"], "note": got["note"], "hash": got["hash"], **({"questions": got["questions"]} if got.get("questions") else {}), **listed}, indent=2))
        return 0
    bench = _find_bench(a.benchmark)
    each = sets.parts(entry, got)
    print(f"{_named(entry)}: {sets.size(entry, got)} units of {entry['benchmark']} "
          + _parts_line({d: len(ids) for d, ids in each.items()})
          + (f", made at {sets.version_label(bench, entry['version'])}" if entry.get("version") else ""))
    if entry.get("description"):
        print(f"  {entry['description']}")
    print(f"  id {entry['id']}")
    print(f"  {got['date']}  {got['hash'][:12]}" + (f"  {got['note']}" if got["note"] else ""))
    for d, ids in each.items():
        print(f"units of {d}:" if len(each) > 1 else "units:")
        for u in ids:
            print(f"  {u}")
            for q in got.get("questions", {}).get(d, {}).get(u, []):
                print(f"    {q}")
    return 0


def cmd_set_rename(a):
    entry = sets.rename(a.benchmark, a.name, a.new)
    print(f"renamed {a.name} to {_named(entry)} ({sets.path_of(entry['benchmark'], entry['name'])}): its id and its "
          "tasks kept; jobs that ran it find it by its id")
    return 0


def cmd_set_delete(a):
    path = sets._file_of(a.benchmark, a.name, None)
    entry = sets.delete(a.benchmark, a.name)
    if entry is None:
        print(f"deleted {path}: an entry this version could not read")
        return 0
    print(f"deleted {path}: {_named(entry)}, {sets.size(entry)} units; jobs that ran it keep their record")
    return 0


def cmd_set_import(a):
    entry, added = sets.import_path(a.path)
    if added:
        print(f"{_named(entry)} of {entry['benchmark']}: imported into {sets.path_of(entry['benchmark'], entry['name'])}")
    else:
        print(f"{_named(entry)} of {entry['benchmark']}: here already, with the same tasks")
    return 0


def cmd_set(a):
    try:
        return {"create": cmd_set_create, "list": cmd_set_list, "show": cmd_set_show,
                "rename": cmd_set_rename, "delete": cmd_set_delete, "import": cmd_set_import}[a.set_cmd](a)
    except (sets.Refused, unit_list.Refused) as e:
        return _refused(e)


UNITS_EPILOG = """\
examples:
  nullius standard units humaneval --dataset humaneval
  nullius standard units osworld1 --dataset test_nogdrive --search "tab" --category domain=chrome --category domain=vlc
  nullius standard units longmemeval --dataset longmemeval_oracle --bench-option question_type=multi-session --json

exit codes:
  0  listed, a match of no task included
  1  unexpected error (a traceback: report it)
  2  usage, or refused: an option or a category not known, a licence its driver needs not set, a program the
     listing needs not on this machine, a driver that could not list the dataset
  3  not found: no such benchmark or dataset

A first listing fetches what it needs first (the upstream, the dataset, the driver's environment unless the
benchmark names a light listing command), said in one line on stderr; later listings read the cache. The driver
gets the benchmark's saved licences marked to: driver, as a run's does (HF_TOKEN from the environment first).
"""


def cmd_units(a):
    try:
        b = _find_bench(a.benchmark)
        if b is None:
            raise unit_list.NotFound(f"no benchmark {a.benchmark!r}")
        try:
            given = options(a.bench_option, "--bench-option")
        except SystemExit as e:
            raise unit_list.Refused(str(e))
        chosen = unit_list.categories_of(a.category)
        held = run.Licences(b, environ=os.environ)     # as a headless run holds them: a provider's variable first
        before = unit_list.state(b, a.dataset, given, held)
        if before["state"] == "refused":
            raise unit_list.Refused(before["reason"])
        if before["fetch"]:
            print(f"first listing of {a.dataset}: fetching " + ", then ".join(f["text"] for f in before["fetch"]),
                  file=sys.stderr, flush=True)
        found = unit_list.find(b, a.dataset, given, search=a.search or "", categories=chosen, size=None, licences=held)
    except unit_list.Refused as e:
        return _refused(e)
    if a.json:
        print(json.dumps(found, indent=2, ensure_ascii=False))
        return 0
    words = b["units"]
    print(f"{found['total']} of {found['of']} {words['nouns']} of {a.dataset}"
          + ("" if found["described"] else " (its driver gives ids alone: a search reads the ids)"))
    for field, values in found["categories"].items():
        said = found["fields"][field]["label"]                 # the field and the values as named, the key each takes
        print((f"{said} ({field})" if said.lower() != field.replace("_", " ") else field) + ": "
              + ", ".join(f"{v['name']}" + (f" ({v['value']})" if v["name"] != v["value"] else "") + f" {v['count']}" for v in values))
    for t in found["tasks"]:
        print(f"  {t['id']}" + (f"  {t['title']}" if t["title"] else ""))
    return 0


RERUN_EPILOG = """examples:
  nullius standard rerun jobs_standard/JOB --unit HumanEval/12 --reason "the provider failed"
  nullius standard rerun jobs_standard/JOB --units again.txt --max-usd 2
  nullius standard rerun jobs_standard/JOB --unfinished --max-usd 5
  nullius standard rerun jobs_standard/JOB --next 20
  nullius standard rerun jobs_standard/JOB --set chrome-tabs

exit codes:
  0  the tasks ran, or --unfinished or --set found none to run (a refusal on stderr otherwise)
  2  refused before anything moved, or a bad flag
  3  no such job directory"""


def cmd_rerun(a):
    if not os.path.isdir(a.job):
        print(f"no such directory: {a.job}", file=sys.stderr)
        return 3
    try:
        ids = list(a.unit or []) + (run.units_file(a.units)["units"] if a.units is not None else [])
        with open(os.path.join(a.job, "config.json"), encoding="utf-8") as f:
            cfg = json.load(f)
        std = cfg.get("standard") or {}
        given = std.get("constraints") or {}
        ran = str(((cfg.get("datasets") or [{}])[0] or {}).get("name") or "").partition("/")[2]
    except run.Refused as e:
        print("refused:", e, file=sys.stderr)
        return 2
    except (OSError, ValueError, AttributeError):
        std, given, ran = {}, {}, ""
    if isinstance(given, dict) and given.get("cpu_set") is not None:
        try:
            limits.confine(given)                # before any thread, as for its run
        except OSError as e:
            print(f"refused: constraints: cpu_set: {e.strerror or e}", file=sys.stderr)
            return 2
    unreachable = None
    if a.max_usd is not None:
        try:
            price_list.update()
        except ValueError as e:
            unreachable = str(e)
    # started by Nullius (--from-run): the key it was handed, and on a host the licences its launcher handed it
    bench = definitions.get("benchmark", str(std.get("benchmark_ref") or std.get("benchmark") or "")) if isinstance(std, dict) else None
    held, spill = licences(bench, from_run=a.from_run) if bench else (None, None)
    provider = str(std.get("provider") or "openai") if isinstance(std, dict) else "openai"
    try:
        chosen = None
        if a.task_set is not None:
            # a set of the job's benchmark: its tasks the job planned and has not run
            chosen = set_units(str(std.get("benchmark") or "") if isinstance(std, dict) else "", a.task_set, ran or None, "--set ")
        got = rerun.rerun(a.job, ids, reason=a.reason or "", concurrency=a.concurrency, retries=a.retries,
                          max_usd=a.max_usd, prices_unreachable=unreachable, licences=held, every_unfinished=a.unfinished,
                          count=a.next, task_set=chosen, **({"env": run_env(provider)} if a.from_run else {}),
                          role_env=role_env({r: std.get(r + "_provider") for r in ("judge", "simulator")} if isinstance(std, dict) else {},
                                            a.from_run))
    except sets.NotFound as e:
        print("refused:", e, file=sys.stderr)
        return 3
    except (run.Refused, sets.Refused) as e:
        print("refused:", e, file=sys.stderr)
        return 2
    finally:
        if spill:
            shutil.rmtree(spill, ignore_errors=True)
    print(got["job"])
    return 3 if got.get("halted") else 0       # stopped on a refusing endpoint or an unreadable ledger, as a run's


def cmd_fidelity(a):
    o = definitions.get("agent", a.other)
    if not o:
        sys.exit(f"no agent {a.other!r}: {[d['_ref'] for d in definitions.load('agent', every=True)[0]]}")
    try:
        got = fidelity.check(o, model=a.model, provider=a.provider, jobs_root=a.jobs, passes=a.passes, say=print,
                             unsandboxed=a.unsandboxed, options=options(a.option),
                             env=run_env(a.provider) if a.from_run else None)
    except run.Refused as e:
        print("refused:", e)
        return 2
    return 0 if got["verdict"] == "same" else 1


def cmd_prove(a):
    b = _bench(a.benchmark)
    jobs = options(a.job)
    for c in jobs:
        if c not in definitions.CONTROLS:
            sys.exit(f"--job {c}=...: a control, {' or '.join(definitions.CONTROLS)}")
    held, spill = licences(b, from_run=a.from_run)
    try:
        got = prove.prove(b, dataset=a.dataset, limit=a.limit, jobs_root=a.jobs, provider=a.provider, judge_model=a.judge_model,
                          stamp=a.stamp, concurrency=a.concurrency, say=print, shard=_shard(a.shard), launch=a.launch,
                          env=run_env(a.provider) if a.from_run else None, licences=held,
                          bench_options=options(a.bench_option), jobs=jobs, remove_images=a.remove_images,
                          units_file=run.units_file(a.units) if a.units else None)
    except run.Refused as e:
        print("refused:", e)
        return 2
    finally:
        if spill:
            shutil.rmtree(spill, ignore_errors=True)
    return 0 if all(r["ok"] for checks in got.values() for r in checks.values()) else 1


REPLAY_EPILOG = """\
changes, applied in this order, each recorded with the request's sha256 before and after:
  --through CMD, --system FILE, --tools FILE, --tool-description NAME TEXT, --replace OLD NEW,
  --drop-last K, --param FIELD=JSON, --model M, --served-by SLUG[,SLUG...], --provider P
  (a TEXT, OLD or NEW that starts with @ is the text of that file)

examples:
  nullius standard replay jobs_standard/JOB TRIAL --list
  nullius standard replay jobs_standard/JOB TRIAL --call 8 --times 8 --max-usd 0.5 --dry-run
  nullius standard replay jobs_standard/JOB TRIAL --call 8 --times 8 --max-usd 0.5 --json
  nullius standard replay jobs_standard/JOB TRIAL --call 8 --times 8 --max-usd 0.5 --replace @old.txt @new.txt

exit codes:
  0  done: every send made under the cap, or the dry run or the list printed
  1  unexpected error (a traceback: report it)
  2  usage, or refused: a change that does not apply, a stored conversation, no price, no key, a folder in use,
     a send whose most cost has no bound or passes the cap
  3  input not found: no such job, trial, exchange record or call
  4  the operation could not be completed: a request that is not whole in the record, or no send answered
With --json, stdout is exactly one JSON document; everything else goes to stderr.
"""


def _text_arg(v: str) -> str:
    """An option's text, or the text of the file it names after ``@``."""
    from nullius.standard.runner import replay as rp
    if not v.startswith("@"):
        return v
    try:
        with open(v[1:], encoding="utf-8") as f:
            return f.read()
    except OSError as e:
        raise rp.Refused(f"cannot read {v[1:]}: {e.strerror or e}")


def replay_changes(a) -> list:
    """The changes a replay's options name, in the order the help gives."""
    from nullius.standard.runner import replay as rp
    out = []
    if a.through:
        out.append(rp.through(a.through))
    if a.system:
        out.append(rp.system_text(_text_arg("@" + a.system)))
    if a.tools:
        try:
            out.append(rp.tools(json.loads(_text_arg("@" + a.tools))))
        except ValueError as e:
            raise rp.Refused(f"--tools {a.tools}: not JSON ({e})")
    for name, text in a.tool_description or []:
        out.append(rp.tool_description(name, _text_arg(text)))
    for old, new in a.replace or []:
        out.append(rp.replace_text(_text_arg(old), _text_arg(new)))
    if a.drop_last is not None:
        out.append(rp.drop_last(a.drop_last))
    for pair in a.param or []:
        name, eq, value = pair.partition("=")
        try:
            value = json.loads(value) if eq else ValueError
        except ValueError:
            value = ValueError
        if value is ValueError:
            raise rp.Refused(f"--param {pair!r}: FIELD=JSON, the value as JSON (a number, true, null, \"text\")")
        out.append(rp.set_field(name.strip(), value))
    if a.model:
        out.append(rp.model(a.model))
    if a.served_by is not None:
        out.append(rp.served_by([s.strip() for s in a.served_by.split(",") if s.strip()]))
    if a.provider:
        out.append(rp.provider(a.provider))
    return out


def _cut_line(text: str, n: int = 150) -> str:
    text = " ".join(str(text).split())
    return text if len(text) <= n else text[:n - 1] + "…"


def _said_replay(doc: dict, dry: bool) -> None:
    from nullius.standard.calls.ledger import usd
    s, r = doc["source"], doc["request"]
    print(("dry run, nothing sent: " if dry else "") + f"call {s['call']} of {s['trial']}, POST {r['path']}, "
          f"{r['bytes']} bytes, sha256 {r['sha256'][:16]}" + (" (the recorded one)" if r["unchanged"] else " (changed)"))
    print(f"  {r['model']} on {r['provider']} ({r['endpoint']})" + (f", served by {','.join(r['served_by'])}" if r["served_by"] else "")
          + f"; key from {r['key_setting']} ({r['key_header']})")
    for c in doc["changes"]:
        print(f"  change {c['name']}: {c['sha256_before'][:16]} -> {c['sha256_after'][:16]}")
    e = doc["estimate_usd"]
    print(f"  estimate {usd(e['per_call'])} USD a call, {usd(e['all'])} USD for {doc['times']} (no upper bound), cap {usd(doc['max_usd'])} USD"
          + ("" if doc.get("fits") is None else ": fits" if doc["fits"] else ": over the cap, the last sends would be refused")
          + (f"; the recorded call cost {usd(e['recorded_call'])} USD" if isinstance(e.get("recorded_call"), (int, float)) else ""))
    b = doc["booked_usd"]
    print(f"  booked {usd(b['per_call'])} USD a send until its answer, the most it can cost ({b['output_tokens']} output tokens)"
          if b["per_call"] is not None else "  no bound on an answer's length: a send is refused until one is set")
    if dry:
        return
    n, sp = doc["sends"], doc["spend"]
    print(f"  {n['answered']} answered, {n['failed']} failed, {n['refused']} refused, {n['not_sent']} not sent; "
          f"spent {usd(sp.get('spent_usd') or 0.0)} USD of {usd(doc['max_usd'])}" + (f"; stopped: {doc['stopped']}" if doc.get("stopped") else ""))
    print(f"  rule: {doc['rule'].get('name')}; the recorded answer is marked *")
    for row in doc["counts"]:
        print(f"  {row['count']:>5} {'*' if row['recorded'] else ' '} {_cut_line(row['label'])}")
    print(f"  folder: {doc['out']}")


def cmd_replay(a):
    from nullius.standard.runner import replay as rp
    try:
        if a.list:
            rows = rp.calls(a.job_dir, a.trial, rule=rp.command_rule(a.read) if a.read else None)
            if a.json:
                json.dump(rows, sys.stdout, indent=1)
                print()
            else:
                print(f"{'n':>4}  {'status':>6}  {'bytes':>10}  whole  model" + ("  recorded answer" if a.read else ""))
                for c in rows:
                    print(f"{c['n']:>4}  {str(c['status']):>6}  {str(c['bytes'] or '-'):>10}  {'yes' if c['whole'] else 'no ':<5}  "
                          f"{c['model'] or '-'}" + (" (side)" if c["side"] else "") + (f"  {c['why']}" if c["why"] else "")
                          + (f"  {_cut_line(c['label'], 100)}" if a.read else ""))
            return 0
        given = {}
        for p in a.price or []:
            try:
                name, row = price_list.parse(p)
            except ValueError as e:
                raise rp.Refused(str(e))
            given[name] = row
        src = rp.source(a.job_dir, a.trial, a.call)
        prep = rp.prepare(src, replay_changes(a), prices=given)
        if a.dry_run:
            doc = dict(prep.summary(a.times, a.max_usd), dry_run=True)
        else:
            doc = rp.send(prep, a.times, a.max_usd, a.out or rp.default_out(src),
                          rule=rp.command_rule(a.read) if a.read else None, concurrency=a.concurrency)
    except rp.NotFound as e:
        print(str(e), file=sys.stderr)
        return 3
    except rp.NotWhole as e:
        print(str(e), file=sys.stderr)
        return 4
    except rp.Refused as e:
        print("refused:", e, file=sys.stderr)
        return 2
    if a.json:
        json.dump(doc, sys.stdout, indent=1, ensure_ascii=False)
        print()
    else:
        _said_replay(doc, a.dry_run)
    return 0 if a.dry_run or doc["sends"]["answered"] else 4


STUDY_EPILOG = """\
targets: --targets FILE (lines JOB_DIR TRIAL CALL), and the calls of --job's trials (--trial, repeatable):
  every one, every Nth (--every N: its number a multiple of N), or those whose recorded answer the rule
  (--read) labels with a match of --where REGEX
arms: the call as recorded, then each --arm NAME=CHANGES; CHANGES is a JSON list of [NAME, ARG...], or @FILE:
  ["replace_text", OLD, NEW], ["system_text", TEXT], ["tool_description", TOOL, TEXT], ["tools", [...]],
  ["drop_last", K], ["set_field", FIELD, VALUE], ["model", M], ["served_by", [SLUG...]], ["provider", P],
  ["through", CMD]
the same command again goes on with a study that stopped: only what was not answered is sent, under the
same cap or a new --max-usd above what was spent; a study whose targets, arms, rule or model changed is refused

examples:
  nullius standard study studies/s1 --job jobs_standard/JOB --trial TRIAL --every 4 --times 4 --max-usd 0.6 \\
      --arm 'short=[["replace_text", "Act now.", "Act now. Answer in one action."]]' --dry-run
  nullius standard study studies/s1 --targets targets.txt --arm short=@short.json --times 4 --max-usd 0.6 --json
  nullius standard recount studies/s1 --read 'python3 read.py' --json

exit codes:
  0  done: every send answered, or stopped as --stop-after asked, or the dry run printed
  1  unexpected error (a traceback: report it)
  2  usage, or refused: a change that does not apply, a plan unlike the study's, no price, no key, a folder in use,
     a send whose most cost has no bound or does not fit what is left, a cap not above what was spent
  3  input not found: no such job, trial, exchange record, call, targets file or study
  4  the operation could not be completed: a request not whole in the record, or the study stopped before its end
With --json, stdout is exactly one JSON document; everything else goes to stderr.
"""

RECOUNT_EPILOG = """\
examples:
  nullius standard recount studies/s1 --read 'python3 read.py'
  nullius standard recount replays/JOB/TRIAL/call-8__TIME --read 'python3 read.py' --json

exit codes:
  0  counted: the counts written to recounts/ in the folder, beside the earlier ones
  1  unexpected error (a traceback: report it)
  2  usage, or refused: a pattern that is no regular expression, arms the study does not have
  3  input not found: the folder holds no study and no replay
With --json, stdout is exactly one JSON document; everything else goes to stderr.
"""


def _prices_given(given) -> dict:
    from nullius.standard.runner import replay as rp
    out = {}
    for p in given or []:
        try:
            name, row = price_list.parse(p)
        except ValueError as e:
            raise rp.Refused(str(e))
        out[name] = row
    return out


def _said_table(doc: dict) -> None:
    arms = [a["name"] for a in doc["plan"]["arms"]] if "plan" in doc else list(doc["table"][0]["arms"]) if doc["table"] else []
    width = max([len(f"{r['target']} {r['name']}") for r in doc["table"]] + [6])
    print(f"  {'target':<{width}}  " + "  ".join(f"{a:>9}" for a in arms) + "  recorded answer")
    for r in doc["table"]:
        print(f"  {r['target'] + ' ' + r['name']:<{width}}  " + "  ".join(f"{c['yes']}/{c['answered']:<4}".rjust(9) for c in r["arms"].values())
              + f"  {_cut_line(r['recorded'] or '-', 60)}")
    t = doc.get("test")
    if t:
        ties = f" ({', '.join(t['tie_names'])})" if t["tie_names"] else ""
        print(f"  {t['b']} against {t['a']}: {len(t['higher'])} higher, {len(t['lower'])} lower, {len(t['ties'])} "
              f"tie{'' if len(t['ties']) == 1 else 's'}{ties}" + (f", {len(t['not_counted'])} not counted" if t["not_counted"] else "")
              + f"; sign test, two-sided p = {t['p_two_sided']:.4g}")
    print("  counts (* the recorded answer):")
    for c in doc["counts"]:
        for arm, rows in c["arms"].items():
            print(f"  {c['target']} {arm}: " + " | ".join(f"{x['count']}{'*' if x['recorded'] else ''} {_cut_line(x['label'], 80)}"
                                                    for x in rows if x["count"] or x["recorded"]))


def _said_study(doc: dict) -> None:
    from nullius.standard.calls.ledger import usd
    if doc.get("dry_run"):
        s = doc["sends"]
        print(f"dry run, nothing sent: {len(doc['targets'])} targets x {len(doc['arms'])} arms x {doc['times']} sends = {s['all']}; "
              f"{s['to_send']} to send" + (f" (the study goes on: {s['answered']} answered)" if doc["goes_on"] else ""))
        for t in doc["targets"]:
            cost = t.get("recorded_cost_usd")
            print(f"  {t['target']} {t['trial']} call {t['call']}: {t['bytes']} bytes"
                  + (f", the recorded call cost {usd(cost)} USD" if isinstance(cost, (int, float)) else "") + "; "
                  + ", ".join(f"{a['arm']} {usd(a['estimate_usd'])} USD a call" + ("" if a["unchanged"] else " (changed)")
                              + (f", booked at {usd(a['booked_usd'])}" if a["booked_usd"] is not None else ", no bound on its answer")
                              for a in t["arms"]))
        print(f"  estimate {usd(doc['estimate_usd'])} USD for {s['to_send']} (an estimate, no upper bound), cap {usd(doc['max_usd'])} USD, "
              f"spent {usd(doc['spent_usd'])}" + (": fits" if doc["fits"] else ": over the cap, the last sends would be refused"))
        return
    n = sum(r["arms"][a]["answered"] for r in doc["table"] for a in r["arms"])
    sp = doc["spend"]
    print(f"study {doc['out']}: {n} of {n + doc['left']} answered ({doc['state']}), spent {usd(sp.get('spent_usd') or 0.0)} USD "
          f"of {usd(doc['max_usd'])}" + (f"; stopped: {doc['starts'][-1]['stopped']}" if doc["left"] and doc["starts"][-1].get("stopped") else ""))
    print(f"  rule: {doc['plan']['rule'].get('command') or doc['plan']['rule'].get('name')}; yes: {doc['yes'].get('pattern') or doc['yes']['name']}")
    _said_table(doc)


def _on_term_interrupt():
    """A study stopped by TERM ends as by Ctrl-C: what is in flight is answered and written, nothing more is sent."""
    def stopped(signum, frame):
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
        raise KeyboardInterrupt
    signal.signal(signal.SIGTERM, stopped)


def cmd_study(a):
    from nullius.standard.runner import replay as rp, study as sd
    try:
        rule = rp.command_rule(a.read) if a.read else None
        targets = sd.read_targets(a.targets) if a.targets else []
        if a.job:
            targets += sd.targets(a.job, a.trial, every=a.every or 1, where=a.where, rule=rule)
        if not targets:
            raise rp.Refused("no target: the trials named hold no call that can be sent again" + (" and that --where finds" if a.where else ""))
        arms = []
        for spec in a.arm or []:
            name, eq, text = spec.partition("=")
            if not eq:
                raise rp.Refused(f"--arm {spec!r}: NAME=CHANGES, CHANGES a JSON list of [NAME, ARG...] or @FILE")
            try:
                changes = json.loads(_text_arg(text))
            except ValueError as e:
                raise rp.Refused(f"--arm {name}: not JSON ({e})")
            arms.append(sd.Arm(name.strip(), sd.changes_of(changes)))
        if not a.dry_run:
            _on_term_interrupt()
        doc = sd.study(a.out, targets, arms, a.times, a.max_usd, rule=rule, yes=a.yes, compare=a.compare,
                       prices=_prices_given(a.price), concurrency=a.concurrency, stop_after=a.stop_after, dry_run=a.dry_run,
                       say=lambda line: print(line, file=sys.stderr, flush=True))
    except rp.NotFound as e:
        print(str(e), file=sys.stderr)
        return 3
    except rp.NotWhole as e:
        print(str(e), file=sys.stderr)
        return 4
    except rp.Refused as e:
        print("refused:", e, file=sys.stderr)
        return 2
    if a.json:
        json.dump(doc, sys.stdout, indent=1, ensure_ascii=False)
        print()
    else:
        _said_study(doc)
    if a.dry_run or doc["state"] == "done":
        return 0
    return 0 if str(doc["starts"][-1].get("stopped") or "").startswith("stopped after") else 4


def cmd_recount(a):
    from nullius.standard.runner import replay as rp, study as sd
    try:
        doc = sd.recount(a.folder, rule=rp.command_rule(a.read) if a.read else None, yes=a.yes, compare=a.compare)
    except rp.NotFound as e:
        print(str(e), file=sys.stderr)
        return 3
    except rp.Refused as e:
        print("refused:", e, file=sys.stderr)
        return 2
    if a.json:
        json.dump(doc, sys.stdout, indent=1, ensure_ascii=False)
        print()
        return 0
    print(f"recount of the {doc['of']} in {a.folder}: {doc['read']} answers read again, rule "
          f"{doc['rule'].get('command') or doc['rule'].get('name')}; written to {doc['file']}")
    if doc["of"] == "study":
        _said_table(doc)
    else:
        for row in doc["counts"]:
            print(f"  {row['count']:>5} {'*' if row['recorded'] else ' '} {_cut_line(row['label'])}")
    return 0


def _exit_on_term():
    """Stop sends SIGTERM, whose default skips cleanup and can leave containers running. The first TERM is an exit, which runs every ``finally``; a
    second one (Stop signals the group, then the process) is ignored so it
    cannot cut that cleanup short."""
    def stopped(signum, frame):
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
        raise SystemExit(128 + signum)
    signal.signal(signal.SIGTERM, stopped)


def main(argv=None):
    ap = argparse.ArgumentParser(prog="nullius standard", description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("list", help="every definition, and which pairs fit")
    c = sub.add_parser("check", help="check the definitions, or one file")
    c.add_argument("path", nargs="?")
    f = sub.add_parser("fit", help="what can run a benchmark, and why the rest cannot")
    f.add_argument("benchmark")
    p = sub.add_parser("pins", help="compare image pins with registry tags without changing them")
    p.add_argument("benchmark")
    p.add_argument("--tag", help="tag to compare (default: embedded tag, or latest)")
    p.add_argument("--limit", type=int, help="check only the first N pins")
    n = sub.add_parser("new", help="a definition to fill in, in its catalogue folder")
    n.add_argument("kind", type=definitions.names.kind, choices=[*definitions.KINDS, "version"])
    n.add_argument("key")
    n.add_argument("version", nargs="?", help="new version: the version to add")
    n.add_argument("--family", type=definitions.names.kind, choices=list(definitions.FAMILIES), help="a benchmark's family (agent by default)")
    n.add_argument("--port", type=definitions.names.port, help="the port a new benchmark needs")
    helps = {"conform": "run the kits, record each one's score", "run": "run a benchmark into a job",
             "fidelity": "drive an agent over ACP and through its CLI: does its model get the same requests?"}
    for name in ("conform", "run", "fidelity"):
        p = sub.add_parser(name, help=helps[name])
        if name == "run":
            p.add_argument("benchmark")
        p.add_argument("other", help="an agent or a Module: KEY (its default version) or KEY@VERSION"
                       + ("; or nop, oracle: a control the benchmark declares; or original, model: one of its setups" if name == "run" else ""))
        p.add_argument("--model", required=name == "conform",
                       help="the model (a control needs none; original takes one of the paper's, its first by default)" if name == "run" else None)
        p.add_argument("--provider", default="openai", choices=sorted(providers.PROVIDERS))
        p.add_argument("--jobs", default="jobs_standard", help="where jobs are written (default jobs_standard/, gitignored)")
        p.add_argument("--unsandboxed", action="store_true",
                       help="allow an agent, or a setup check without Docker, to execute code on this machine as you")
        p.add_argument("--backend", default="local", type=definitions.names.backend, choices=list(run.BACKENDS),
                       help="local processes (the default); container: each unit in a container, its relay beside it "
                            "(docker: its earlier name); boat: each unit's agent in a boat.dev VM of its own")
        if name == "run":
            p.add_argument("--relay-container", action="store_true",
                           help="run the relay in a separate container while task processes run on this host")
            p.add_argument("--boat-size", default=boat.SIZE, choices=list(boat.SIZES),
                           help="on the boat backend, its VMs' machine type (default small: 2 vCPU, 4 GB)")
            p.add_argument("--network", choices=list(network_requirements.TIERS),
                           help="on the container backend, narrow what the benchmark grants a unit beyond the model route: "
                                "offline (nothing, and the model on this machine or a private network), model (nothing), "
                                "allowlist (what --allow lists), an agent's web tools off; the job records it, each trial "
                                "what it narrowed")
            p.add_argument("--allow", action="append", metavar="HOST[:PORT]",
                           help="with --network allowlist, a destination the units' proxies let through (repeatable): a host "
                                "(its ports 80 and 443, or the one given), *.DOMAIN for a domain's subdomains, or a preset: "
                                "registries (the package registries), licences (the benchmark's licence servers)")
        p.add_argument("--from-run", action="store_true",
                       help="started by Nullius: the key is OPENAI_API_KEY (and OPENAI_BASE_URL), saved settings are not read")
        p.add_argument("--option", action="append", metavar="NAME=VALUE",
                       help="one of the agent's or Module's options (repeatable); the rest keep their defaults")
        if name == "fidelity":
            p.add_argument("--passes", type=int, default=2, help="runs of each way (default 2: the second shows the noise)")
        elif name == "conform":
            p.add_argument("--fixture-image", help="digest-pinned root image for the workspace kit")
            p.add_argument("--max-usd-per-unit", type=float, help="spending cap per kit check")
            p.add_argument("--max-calls", type=int, help="model call cap per kit check")
            p.add_argument("--port", type=definitions.names.port, action="append", help="only this port's kit (repeatable)")
            p.add_argument("--stamp", help="the time stamp the kit jobs are named with (default: now)")
            p.add_argument("--attempts", "--repeat", dest="repeat", type=int, default=1, metavar="K",
                           help="run each check K times; a check passes when it passes in most of them (default 1)")
        else:
            p.add_argument("--dataset")
            # Existing DigitalMate runners pass this flag. Kit scores no longer gate runs.
            p.add_argument("--regression", action="store_true", help=argparse.SUPPRESS)
            p.add_argument("--units", metavar="FILE",
                           help="only the units this file lists, one id a line (# starts a comment): in the dataset's order, "
                                "before --shard and --limit; the job's config records the file's name, sha256 and units")
            p.add_argument("--set", dest="task_set", metavar="NAME",
                           help="only the units of this task set (nullius standard set): its dataset is the run's, the "
                                "options the run's own; the job's config records the set")
            p.add_argument("--limit", type=int)
            p.add_argument("--start-with", metavar="N|FILE|set:NAME|ids:ID,ID...",
                           help="plan the whole (the dataset, or what --units, --set, --limit name) and start with some of it: "
                                "its first N units, the units a file lists, a task set's, or the units named after ids:, "
                                "separated by commas; the rest stay planned with no attempt, for rerun to run in the job later")
            p.add_argument("-j", "--concurrency", type=_at_least_one, default=4)
            p.add_argument("--judge-model", help="a benchmark scored by a model: this judge instead of its official one; "
                                                 "one with an experiment judge (LoCoMo's): run it, as this model")
            p.add_argument("--simulator-model", help="a benchmark whose user a model plays: this model instead of its official one")
            if name == "run":
                p.add_argument("--member", action="append", metavar="BENCHMARK.DATASET",
                               help="only this suite member, keeping its pin and tasks (repeatable; omitted: all members)")
                p.add_argument("--judge-provider", type=_role_provider, metavar="PROVIDER",
                               help="the judge's provider, its own key (default: --provider): "
                                    f"{', '.join(sorted(providers.PROVIDERS))}, or custom:ID for a named endpoint")
                p.add_argument("--simulator-provider", type=_role_provider, metavar="PROVIDER",
                               help="the user simulator's provider, its own key (default: --provider); as --judge-provider")
            p.add_argument("--attempts", "--repeat", dest="repeat", type=_at_least_one, default=1, metavar="K",
                           help="run each unit K times, each an attempt counted whatever its result "
                                "(the upstream's --num-trials, pass^k); default 1")
            p.add_argument("--retries", type=_retries, metavar="N",
                           help="run a failed attempt again, up to N times, after the other units: never after a timeout, "
                                f"a wrong key or model, spent credit or a cap; 0 to {MAX_RETRIES}, default the benchmark's limits.retries, else {RETRIES}")
            p.add_argument("--remove-images", action="store_true",
                           help="remove each image this run pulls or builds when its last unit ends (default: kept for the next run)")
            p.add_argument("--name")
            p.add_argument("--shard", metavar="I/N", help="only shard I of N of the units: by the unit id's hash, before --limit")
            if name == "run":
                p.add_argument("--shard-by", choices=list(shard.BY), default="id",
                               help="split by the unit id's hash (id, the default) or by its place in the dataset (position)")
            p.add_argument("--launch", help="the launch id every shard records (default: the day, the benchmark, the agent, the model)")
            p.add_argument("--bench-option", action="append", metavar="NAME=VALUE",
                           help="one of the benchmark's own options (repeatable: a search, a mode); the rest keep their defaults")
            p.add_argument("--price", action="append", metavar="MODEL=INPUT,OUTPUT[,CACHED,WRITE,WRITE_1H][/TOKENS=INPUT,OUTPUT...]",
                           help="this run's price for a model in USD per million tokens, over your price list; after each /, the rates of a prompt over TOKENS (repeatable; nullius prices)")
            p.add_argument("--max-usd", type=float, metavar="USD",
                           help="the run's spending cap: no call goes out once the spend plus the calls in flight would pass it")
            p.add_argument("--constraint", action="append", metavar="KEY=VALUE",
                           help="what the machine allows the run, repeatable: cpus, memory_mb, processes and cpu_set on its "
                                "containers and, through a systemd scope, on its processes here; concurrency; gpu_ids (empty for none)")
            p.add_argument("--served-by", action="append", metavar="[MODEL=]SLUG[,SLUG...]",
                           help="on OpenRouter, the serving providers that may answer a model, tried in this order and no "
                                "other (repeatable; without MODEL=, the run's model); each call records which one did")
            p.add_argument("--reasoning", action="append", metavar="[MODEL=]LEVEL",
                           help="how much a model reasons on every call sent as it, in place of the caller's own (repeatable; "
                                "without MODEL=, the run's model): " + ", ".join(relay.LEVELS))
            p.add_argument("--max-usd-per-unit", type=float, metavar="USD",
                           help="each unit's own spending cap: a unit that reaches it is cut off there, and the run goes on")
            p.add_argument("--timeout", action="append", metavar="PHASE=SECONDS",
                           help="a unit's time limit for one phase, forced over the task's, the benchmark's and the default "
                                "(repeatable): setup, image, agent (its whole work on the unit), verify, score")
            p.add_argument("--max-turns", type=int, metavar="N",
                           help="the most agent turns in a conversation, over the benchmark's limits.turns")
            p.add_argument("--max-calls", type=int, metavar="N",
                           help="the most model calls a unit's agent may make, the whole unit through: past it the relay refuses "
                                "the next call and the unit is the agent's error, as a timeout is")
            p.add_argument("--exchanges", default=exchanges.DEFAULT, choices=exchanges.MODES,
                           help="what each unit's relay keeps of its agent's calls: the request as sent and the reply as it "
                                "arrived (whole, the default), the same without the pictures' bytes (text), or the call record alone (off)")
            p.add_argument("--exchanges-max-mb", type=int, default=exchanges.MAX_MB, metavar="N",
                           help="a unit's bound on what it keeps of its calls, in MB: past it a call's line says cut and the call "
                                f"record goes on (default {exchanges.MAX_MB})")
    v = sub.add_parser("prove", help="prove a benchmark: its controls, its units, no leak; record what passed")
    v.add_argument("benchmark")
    v.add_argument("--dataset", help="one dataset (default: each)")
    v.add_argument("--units", metavar="FILE", help="selected units, one id a line; recorded separately from dataset proofs")
    v.add_argument("--limit", type=int, help="the first N units of each dataset (the record says so)")
    v.add_argument("--provider", default="openai", choices=sorted(providers.PROVIDERS), help="a judged benchmark's: the judge's provider")
    v.add_argument("--judge-model", help="a judged benchmark: this judge instead of its official one")
    v.add_argument("-j", "--concurrency", type=_at_least_one, default=4)
    v.add_argument("--jobs", default="jobs_standard", help="where the control jobs are written (default jobs_standard/)")
    v.add_argument("--stamp", help="the time stamp the control jobs are named with (default: now)")
    v.add_argument("--shard", metavar="I/N", help="the controls and the leak check on shard I of N only")
    v.add_argument("--launch", help="the launch id the control jobs of every shard record")
    v.add_argument("--bench-option", action="append", metavar="NAME=VALUE",
                   help="one of the benchmark's own options (repeatable), for the checks' driver and the controls' runs")
    v.add_argument("--job", action="append", metavar="CONTROL=JOB_DIR",
                   help="a finished control job over the whole dataset, checked against its bound instead of running the control")
    v.add_argument("--remove-images", action="store_true",
                   help="remove each image this proof pulls or builds after its unit, so the oracle pulls it again (default: kept)")
    g = sub.add_parser("merge", help="merge the shard jobs of one launch into one job")
    g.add_argument("jobs", nargs="+", metavar="JOB_DIR")
    g.add_argument("-o", "--out", required=True, help="the merged job's directory (its name is the job's)")
    g.add_argument("--force", action="store_true", help="merge shards of different launches, versions, models or agents")
    st = sub.add_parser("set", help="task sets: named lists of a benchmark's units, frozen once made",
                        epilog=SET_EPILOG, formatter_class=argparse.RawDescriptionHelpFormatter)
    ss = st.add_subparsers(dest="set_cmd", required=True, metavar="COMMAND")
    sc = ss.add_parser("create", help="a new task set, from a units file or from a job's trials",
                       epilog=SET_EPILOG, formatter_class=argparse.RawDescriptionHelpFormatter)
    sc.add_argument("benchmark", metavar="BENCH")
    sc.add_argument("label", metavar="NAME",
                    help="any words; the name commands take is made from them (lower case, hyphens, -2 for a second one)")
    sc.add_argument("--dataset", action="append", metavar="D",
                    help="the dataset the set is cut from (from a job: the job's); with --units, once per file, "
                         "for a set of several datasets")
    source = sc.add_mutually_exclusive_group()
    source.add_argument("--units", action="append", metavar="FILE",
                        help="the units a file lists, one id a line (# starts a comment): the ids of the --dataset beside it")
    source.add_argument("--questions", metavar="FILE", help="question ids, one per line; keep their conversations as units")
    source.add_argument("--from-job", metavar="JOB_DIR", help="the units a standard job ran (each trial's full unit id)")
    sc.add_argument("--outcome", action="append", metavar="O,...",
                    help="with --from-job: the trials of these outcomes (the pages' names, or passed, failed, infra)")
    sc.add_argument("--unit", action="append", metavar="ID", help="with --from-job: this unit too (repeatable)")
    sc.add_argument("--search", metavar="TEXT",
                    help="the tasks whose id, title or text hold each word (nullius standard units): those matched today")
    sc.add_argument("--category", action="append", metavar="FIELD=VALUE",
                    help="the tasks of this category's value (repeatable: values of one field widen, fields narrow)")
    sc.add_argument("--sample", type=int, metavar="N",
                    help="N of the listed tasks (of those --search and --category match) drawn at random")
    sc.add_argument("--seed", type=int, metavar="S",
                    help="with --sample: the draw's seed; the same seed and listing give the same set "
                         "(default: one drawn, and shown)")
    sc.add_argument("--description", default="")
    sl = ss.add_parser("list", help="the task sets, of one benchmark or all",
                       epilog=SET_EPILOG, formatter_class=argparse.RawDescriptionHelpFormatter)
    sl.add_argument("benchmark", metavar="BENCH", nargs="?")
    sl.add_argument("--json", action="store_true", help="one JSON array of rows")
    sw = ss.add_parser("show", help="one task set: what it holds",
                       epilog=SET_EPILOG, formatter_class=argparse.RawDescriptionHelpFormatter)
    sw.add_argument("benchmark", metavar="BENCH")
    sw.add_argument("ref", metavar="NAME", help="the set's name")
    sw.add_argument("--json", action="store_true", help="the set as one JSON document")
    sr = ss.add_parser("rename", help="another name for a task set: its id and tasks kept",
                       epilog=SET_EPILOG, formatter_class=argparse.RawDescriptionHelpFormatter)
    sr.add_argument("benchmark", metavar="BENCH")
    sr.add_argument("name", metavar="NAME")
    sr.add_argument("new", metavar="NEW", help="any words; the name commands take is made from them again")
    sd = ss.add_parser("delete", help="remove a task set from this catalogue: jobs that ran it keep their record",
                       epilog=SET_EPILOG, formatter_class=argparse.RawDescriptionHelpFormatter)
    sd.add_argument("benchmark", metavar="BENCH")
    sd.add_argument("name", metavar="NAME")
    si = ss.add_parser("import", help="a task set from its file, or from a job that ran one, into this catalogue",
                       epilog=SET_EPILOG, formatter_class=argparse.RawDescriptionHelpFormatter)
    si.add_argument("path", metavar="PATH", help="an entry's .json file, or a job's directory")
    un = sub.add_parser("units", help="a dataset's tasks: their ids, titles and categories, searched and counted",
                        epilog=UNITS_EPILOG, formatter_class=argparse.RawDescriptionHelpFormatter)
    un.add_argument("benchmark", metavar="BENCH")
    un.add_argument("--dataset", required=True, help="the dataset whose tasks are listed")
    un.add_argument("--bench-option", action="append", metavar="NAME=VALUE",
                    help="a benchmark option the driver lists under (repeatable); the others at their defaults")
    un.add_argument("--search", metavar="TEXT", help="the tasks whose id, title or text hold each word, whatever the case")
    un.add_argument("--category", action="append", metavar="FIELD=VALUE",
                    help="the tasks of this category's value (repeatable: values of one field widen, fields narrow)")
    un.add_argument("--json", action="store_true",
                    help="one JSON document: total, of, described, tasks and each category's values with their counts")
    rr = sub.add_parser("rerun", help="run chosen tasks of an ended job again in that job, each earlier try kept",
                        formatter_class=argparse.RawDescriptionHelpFormatter, epilog=RERUN_EPILOG)
    rr.add_argument("job", metavar="JOB_DIR", help="a job of the standard that has ended")
    named = rr.add_mutually_exclusive_group()
    named.add_argument("--unit", action="append", metavar="ID",
                       help="a trial's name, or a unit's id for each of its attempts (repeatable): run again whatever its result")
    named.add_argument("--units", metavar="FILE", help="the ids a file lists, one a line (# starts a comment)")
    named.add_argument("--unfinished", action="store_true",
                       help="every planned trial with no result (never begun or killed), cut off by the run's spending cap, "
                            "or ended by a Stop; excludes scores and execution errors")
    named.add_argument("--next", type=int, metavar="N",
                       help="the next N planned tasks with no result, in the plan's order, each with all its attempts")
    named.add_argument("--set", dest="task_set", metavar="NAME",
                       help="the planned tasks with no result that this task set of the job's dataset names")
    rr.add_argument("--reason", help="why, kept in the job's record of the re-run")
    rr.add_argument("-j", "--concurrency", type=int, help="units at once (default: the job's)")
    rr.add_argument("--retries", type=_retries, default=RETRIES, metavar="N",
                    help=f"run a failed try again, up to N times, as a run's --retries; 0 to {MAX_RETRIES}, default {RETRIES}")
    rr.add_argument("--max-usd", type=float, metavar="USD",
                    help="the job's spending cap from now on, for this run and every later one: each later run of the job has what the runs before it left")
    rr.add_argument("--from-run", action="store_true",
                    help="started by Nullius: the key is OPENAI_API_KEY (and OPENAI_BASE_URL), saved settings are not read")
    tr = sub.add_parser("traces", help="give past standard trials a trace, from the files they kept")
    tr.add_argument("root", metavar="DIR", help="a job, or a folder of jobs")
    tr.add_argument("--dry-run", action="store_true", help="say what it would write, and write nothing")
    v.add_argument("--from-run", action="store_true",
                   help="started by Nullius: the key is OPENAI_API_KEY (and OPENAI_BASE_URL), saved settings are not read")
    rp = sub.add_parser("replay", help="send one recorded model call of a trial again K times under a spending cap, and count the answers",
                        description="Send one recorded model call of a trial again, as it was or changed, K times under a "
                                    "spending cap; read each answer by a rule and count the distinct answers. Everything "
                                    "is kept in one folder outside the run's tree. The key comes from the environment, "
                                    "then the saved settings, by the provider's setting name.",
                        epilog=REPLAY_EPILOG, formatter_class=argparse.RawDescriptionHelpFormatter)
    rp.add_argument("job_dir", metavar="JOB_DIR", help="a job's folder, whose trials saved their exchange record")
    rp.add_argument("trial", metavar="TRIAL", help="a trial's name (an earlier try: NAME.try-N)")
    rp.add_argument("--list", action="store_true",
                    help="list the trial's recorded calls instead: number, status, size, and whether the request is whole")
    rp.add_argument("--call", type=int, metavar="N", help="the call to send again, as the call record numbers it (n)")
    rp.add_argument("--times", type=int, metavar="K", help="how many times to send it")
    rp.add_argument("--max-usd", type=float, metavar="USD",
                    help="the replay's spending cap: each send is booked at the most it can cost, and none ends past it")
    rp.add_argument("--through", metavar="CMD",
                    help="a command that reads the request's JSON on stdin and prints the request to send (run without a key)")
    rp.add_argument("--system", metavar="FILE", help="the system text replaced by this file's text")
    rp.add_argument("--tools", metavar="FILE", help="the tools replaced by this file's JSON list, in the request's own form")
    rp.add_argument("--tool-description", nargs=2, action="append", metavar=("NAME", "TEXT"),
                    help="the description of the tool NAME replaced by TEXT (repeatable)")
    rp.add_argument("--replace", nargs=2, action="append", metavar=("OLD", "NEW"),
                    help="OLD replaced by NEW in the system text or a message; OLD must appear exactly once (repeatable)")
    rp.add_argument("--drop-last", type=int, metavar="K", help="the last K messages left out")
    rp.add_argument("--param", action="append", metavar="FIELD=JSON",
                    help="a top-level parameter set (temperature=0, max_tokens=2048); null removes it (repeatable)")
    rp.add_argument("--model", help="another model; the request's pin is left out unless --served-by gives one")
    rp.add_argument("--served-by", metavar="SLUG[,SLUG...]",
                    help="on OpenRouter, only these serving providers, in this order; an empty value: no pin")
    rp.add_argument("--provider", choices=sorted(providers.PROVIDERS),
                    help="another provider than the job's; one that does not route to serving providers takes no pin")
    rp.add_argument("--price", action="append", metavar="MODEL=INPUT,OUTPUT[,CACHED,WRITE,WRITE_1H][/TOKENS=INPUT,OUTPUT...]",
                    help="a price in USD per million tokens, over the job's and your price list (repeatable)")
    rp.add_argument("--read", metavar="CMD",
                    help="the reading rule: a command that reads one reply's body on stdin and prints its label "
                         "(default: the first tool call's name and arguments; run without a key)")
    rp.add_argument("-j", "--concurrency", type=int, default=1, metavar="N", help="sends in flight at once (default 1)")
    rp.add_argument("--dry-run", action="store_true", help="print what would be sent, its estimated cost and its booking; send nothing")
    rp.add_argument("--out", metavar="DIR",
                    help="the replay's folder, new or empty, outside the job (default replays/<job>/<trial>/call-<N>__<time>)")
    rp.add_argument("--json", action="store_true", help="one JSON document on stdout")
    sy = sub.add_parser("study", help="send recorded model calls of several trials again, as recorded and changed, and compare them call by call",
                        description="Send recorded model calls of several trials again, each K times as recorded and under "
                                    "each named arm of changes, under one spending cap; read each answer by one rule kept "
                                    "before the first send; count the answers by target and arm and compare two arms with "
                                    "an exact sign test. Everything is kept in one folder outside every run's tree.",
                        epilog=STUDY_EPILOG, formatter_class=argparse.RawDescriptionHelpFormatter)
    sy.add_argument("out", metavar="DIR", help="the study's folder: new, or the study's own to go on with it")
    sy.add_argument("--targets", metavar="FILE", help="a file of lines JOB_DIR TRIAL CALL, one target each (# starts a comment)")
    sy.add_argument("--job", metavar="JOB_DIR", help="a job whose trials (--trial) give targets")
    sy.add_argument("--trial", action="append", metavar="TRIAL", help="a trial of --job: its calls are targets (repeatable)")
    sy.add_argument("--every", type=int, metavar="N", help="only every Nth call of the trials: its number a multiple of N")
    sy.add_argument("--where", metavar="REGEX", help="only the calls whose recorded answer the rule labels with a match")
    sy.add_argument("--arm", action="append", metavar="NAME=CHANGES",
                    help="an arm after the call as recorded: its changes as a JSON list of [NAME, ARG...], or @FILE (repeatable)")
    sy.add_argument("--times", type=int, metavar="K", help="sends of each target under each arm")
    sy.add_argument("--max-usd", type=float, metavar="USD",
                    help="the study's spending cap, over all its starts, each send booked at the most it can cost; a new one above the spend replaces it")
    sy.add_argument("--price", action="append", metavar="MODEL=INPUT,OUTPUT[,CACHED,WRITE,WRITE_1H][/TOKENS=INPUT,OUTPUT...]",
                    help="a price in USD per million tokens, over the job's and your price list (repeatable)")
    sy.add_argument("--read", metavar="CMD",
                    help="the reading rule: a command that reads one answer as JSON on stdin and prints its label "
                         "(default: the first tool call's name and arguments; run without a key)")
    sy.add_argument("--yes", metavar="REGEX", help="an answer reads yes when its label matches (default: the label is the recorded answer's)")
    sy.add_argument("--compare", nargs=2, metavar=("A", "B"), help="the two arms of the sign test (default: the first two)")
    sy.add_argument("-j", "--concurrency", type=int, default=1, metavar="N", help="sends in flight at once (default 1)")
    sy.add_argument("--stop-after", type=int, metavar="N", help="at most N sends in this start; the same command again goes on")
    sy.add_argument("--dry-run", action="store_true", help="print the number of sends and the estimate; send nothing, write nothing")
    sy.add_argument("--json", action="store_true", help="one JSON document on stdout")
    rc = sub.add_parser("recount", help="count a kept study or replay again with another rule, with no send",
                        description="Read the answers a study or a replay kept again by another rule, with no send and no "
                                    "key; the counts are written to recounts/ in its folder, beside the earlier ones.",
                        epilog=RECOUNT_EPILOG, formatter_class=argparse.RawDescriptionHelpFormatter)
    rc.add_argument("folder", metavar="DIR", help="a study's folder (study.json) or a replay's (replay.json)")
    rc.add_argument("--read", metavar="CMD", help="the reading rule: a command, as study --read (default: the first tool call)")
    rc.add_argument("--yes", metavar="REGEX", help="a study: an answer reads yes when its label matches (default: the study's reading)")
    rc.add_argument("--compare", nargs=2, metavar=("A", "B"), help="a study: the two arms of the sign test (default: the study's)")
    rc.add_argument("--json", action="store_true", help="one JSON document on stdout")
    # Bootstrap decides whether settings may be read before these modules are
    # imported. Keep --from-run exact here too, so --from-r cannot bypass it.
    for parser in (ap, *sub.choices.values(), *ss.choices.values()):
        parser.allow_abbrev = False
    a = ap.parse_args(argv)
    if a.cmd == "replay" and not a.list and (a.call is None or a.times is None or a.max_usd is None):
        rp.error("--call N, --times K and --max-usd USD go together (or --list)")
    if a.cmd == "replay" and a.list and (a.call is not None or a.dry_run):
        rp.error("--list goes alone, with --read and --json or without")
    if a.cmd == "study" and (a.times is None or a.max_usd is None or not (a.targets or a.job)):
        sy.error("--times K, --max-usd USD and the targets (--targets FILE, or --job JOB_DIR --trial TRIAL) go together")
    if a.cmd == "study" and bool(a.job) != bool(a.trial):
        sy.error("--job JOB_DIR and --trial TRIAL go together")
    if a.cmd == "study" and (a.every or a.where) and not a.job:
        sy.error("--every and --where take the calls of --job's trials")
    if a.cmd in ("run", "prove", "conform", "fidelity", "rerun"):
        _exit_on_term()
        progress.ECHO = sys.stderr           # each stage as a line (nullius/progress.py): stdout stays the job and its units
    if not getattr(a, "from_run", False):
        settings.load(ENV_FILE)
    return {"list": cmd_list, "check": cmd_check, "fit": cmd_fit, "pins": cmd_pins, "new": cmd_new, "conform": cmd_conform, "run": cmd_run,
            "fidelity": cmd_fidelity, "prove": cmd_prove, "merge": cmd_merge, "rerun": cmd_rerun, "traces": cmd_traces,
            "set": cmd_set, "units": cmd_units,
            "replay": cmd_replay, "study": cmd_study, "recount": cmd_recount}[a.cmd](a)


if __name__ == "__main__":
    sys.exit(main())
