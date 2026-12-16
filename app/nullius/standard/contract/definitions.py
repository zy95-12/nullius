"""The three definitions, where they live, and what each may say.

- a **benchmark**: ``catalogue/benchmarks/<key>/standard.json``
  (``nullius.benchmark/v1``) beside the catalogue's own ``benchmark.json``;
- an **agent**: ``catalogue/agents/<key>/agent.json`` (``nullius.agent/v1``);
- a **Module**: ``catalogue/modules/<key>/capability.json`` (``nullius.capability/v1``).

An agent or a Module may hold several **versions** in its one file:
``versions`` maps each version to what differs in it - its ``upstream``
(package, licence), ``install``, and optionally ``start``, ``model``, ``env``,
``options`` (added to the shared ones), ``fidelity``; ``default`` names the
one offered when none is named. Generated ``proven`` records, each kit's last
score (a failed one under ``proven.failed``), live beside it in ``proofs.json``
(``proofs``). Loading combines them before validation and resolution. Embedded evidence
in older definitions remains readable until a sibling proof file replaces it.
What every version shares stays at the top. A version is named
``<key>@<version>`` (:func:`split`), and :func:`resolve` turns the file into
one version's definition, as flat as a file without ``versions``: everything
downstream - the matcher, a run, a kit - sees one version at a time, and a
version offers every port it can be given (:func:`offers_of`), whatever its
kits scored. A file without ``versions`` is one version, its ``upstream.version``.

Each version is official or an experiment (:func:`origin_of`): another
source, or someone's fixes (``upstream.origin``, ``upstream.fixes``).

The conformance kits are benchmarks too, kept inside this package
(``standard/kits/<name>/standard.json``), so a kit is run the way any
benchmark is.

A benchmark may name its **controls** (``controls``): ``nop``, the null run
that does nothing and answers "", and ``oracle``, the reference run whose
answer (and, for a workspace, files) the driver's ``oracle`` op gives. Each
says who wrote it - ``source``, one of ``SOURCES`` - and where it comes from
(``from``, a sentence), and may hold it to a bound (``expect``). A control
is run as the other side of a pair (:func:`control`), with no agent, no
Module and no model of its own; ``nop`` and ``oracle`` are the words Harbor
calls its controls by, so the runs pages read the jobs as controls. A
benchmark's ``proven`` is what ``cli prove`` found, per dataset
(``standard/proofs/prove.py``).

A benchmark's **setups** are driver methods behind one Original procedure.
``original`` uses the upstream's model selection; ``model`` substitutes the
chosen model while preserving the ``runs_as`` window and prompt. The driver's
``answer`` op uses the unit's relay and may declare conversation-sized ``units``.
The resolved setup's
``comparable`` flag records whether the run can compare with the paper.

A benchmark may hold **versions** the same way (``key@version``): each
says what differs in it - ``upstream``, ``datasets``, ``driver``, ``score``,
``limits``, ``controls``, ``environments`` - and its own ``proven``
(``BENCH_VERSIONED``). A file without ``versions`` is one version, as an
agent's is; :func:`load` and :func:`get` resolve a benchmark as they resolve
an agent.

A benchmark may give its units **environments** (``environments``): named
Dockerfiles in its folder, each a layer on the standard's base image, or on
its own ``base`` pinned by digest (the Dockerfile has no ``FROM``: Nullius
writes it), with the files it copies
listed (``files``), the licences it needs (``needs_secrets``: each a
``value`` - a key, given as a variable -, a ``file`` - mounted read-only at
its ``path`` -, or a ``server`` - the one ``host:port`` the agent may reach -,
kept per benchmark by ``nullius.secrets``, and where it goes - ``agent`` or
``driver``) and whether the local backend may run it (``local_ok``). A unit's setup names its
environment, or its dataset gives a default; none is the base image
(:func:`environment_of`).
An environment may instead be an **own image** (``"image": "own"``): no
Dockerfile here, each unit's setup naming the task's own image - a folder
of the upstream to build, its ``FROM`` its own, or a reference by digest -
to which the agent is added at run time (``container.Box``).

A definition is a bundled file or a file in the user's catalogue, never a form field, and
:func:`problems` checks it before anything offers it: command words from a
safe alphabet, ports that exist, an https upstream at a full commit, every
dataset with its sha256. The placeholders a command may hold are named here
(``SLOTS``) and filled by the runner, quoted, never by a shell.

An agent or a Module may have **options** (``options``): what a run may set
of its own behaviour, each with its allowed values and a default that is the
vendor's own, filled into its templates as ``{opt_<name>}`` (:func:`options_of`).
An agent's ``start`` is ``acp``, the command that speaks ACP; ``command``, its
own CLI given ``{prompt}`` (with ``resume``, a later prompt of the same session,
and ``{mcp}``, the session's MCP servers in a file: :func:`cli_ports`); or both,
a run then choosing one by the option ``way`` (:func:`by_way`), each way with
its own kit scores - the CLI's under ``proven.cli``. ``fidelity`` drives its CLI
(``start.command``, else ``fidelity.command``) beside ACP to show whether both
send the model the same requests.

A benchmark may bring its **own agents**: ``agents.json`` beside its
``standard.json``, keyed JSON whose ``agents`` are agent definitions that start
with ``start.driver`` - the upstream's own value (``agent``) and what its driver
runs (``script``, ``argv``, ``env``) in the benchmark's Original setup - each
with the ``models`` it is published with. Such an agent speaks no port: no
``offers``, no ``proven``. Where an agent comes from (``from``: ``bundled``,
``yours``, ``benchmark``) and a benchmark agent's ``only_for`` (its benchmark)
are derived from where it sits, never written; :func:`own_agents` lists them,
each named ``<benchmark>:<key>``, and the loader rebuilds the benchmark's
``options.agent`` (its values, names, about and default) from them.
"""
from __future__ import annotations

import contextlib
from contextvars import ContextVar
from copy import deepcopy
import hashlib
import json
import os
import re
import uuid
from typing import Callable, Dict, List, Optional, Tuple
from urllib.parse import urlsplit

from nullius.standard.contract import ports
from nullius import ondisk, paths
from nullius.catalogue import catalog, storage
from . import names, proofs

STANDARD = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))      # the standard's folder, which holds this one
CATALOGUE = os.path.join(os.path.dirname(STANDARD), "catalogue")
KITS = os.path.join(STANDARD, "kits")

_READS: ContextVar[Optional[dict]] = ContextVar("definition_reads", default=None)


@contextlib.contextmanager
def reading():
    """Reuse loads during one read-only operation; callers still own their data.

    Each scope starts fresh and restores its enclosing scope, even on failure.
    Do not span writes or run execution: files and evidence are read again by
    the next operation. No Flask dependency, so shell callers can use it too.
    """
    token = _READS.set({})
    try:
        yield
    finally:
        _READS.reset(token)


def _read_once(key: tuple, read: Callable):
    cache = _READS.get()
    if cache is None:
        return read()
    if key not in cache:
        cache[key] = read()
    return deepcopy(cache[key])

KINDS = {
    "benchmark": {"schema": "nullius.benchmark/v1", "dir": "benchmarks", "file": "standard.json"},
    "agent": {"schema": "nullius.agent/v1", "dir": "agents", "file": "agent.json"},
    "module": {"schema": "nullius.capability/v1", "dir": "modules", "file": "capability.json"},
}

# What a command word may be: a literal from a safe alphabet, or one slot.
# {here} is the definition's folder, {install} the folder its packages were
# installed into, {prompt} the unit's prompt (a command-template agent only).
SLOTS = {"here", "install", "prompt"}
# An agent's CLI (start.command, start.resume) may also name {mcp}: a JSON file of its session's MCP servers.
CLI_SLOTS = SLOTS | {"mcp"}
# How a run drives an agent whose start names both (the option ``way``, :func:`by_way`): ACP, or its own CLI.
WAYS = ("acp", "cli")
_WORD = re.compile(r"^(?:[A-Za-z0-9_./:=@+-]|\{[a-z]+\})+$")
_SLOT = re.compile(r"\{([a-z]+)\}")
# An install command may name extras (path[extra,other]) or an archive version containing ~.
_INSTALL_WORD = re.compile(r"^(?:[A-Za-z0-9_./:=@+,\[\]~-]|\{[a-z]+\})+$")
_KEY = re.compile(r"^[a-z][a-z0-9-]{0,39}$")
_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")
_TAG = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._+/-]{0,127}$")
_COMMIT = re.compile(r"^[0-9a-f]{40}$")
_SHA256 = re.compile(r"^[0-9a-f]{64}$")
_HTTPS = re.compile(r"^https://[A-Za-z0-9.-]+(?:/[A-Za-z0-9_.%@+-]+)+$")
_RELATIVE = re.compile(r"^[A-Za-z0-9_-][A-Za-z0-9_.-]*(?:/[A-Za-z0-9_-][A-Za-z0-9_.-]*)*$")
_WHEEL = re.compile(r"^(?:[A-Za-z0-9_-][A-Za-z0-9_.-]*/)*[A-Za-z0-9_][A-Za-z0-9_.+-]*\.whl\Z")     # relative; + as a local version has one
_NPM = re.compile(r"^(?:@[a-z0-9][a-z0-9._-]*/)?[a-z0-9][a-z0-9._-]*@[0-9][A-Za-z0-9.+-]*$")
_PIP = re.compile(r"^[A-Za-z0-9_.-]+==[A-Za-z0-9_.+!-]+$")
_PIP_GIT = re.compile(r"[A-Za-z0-9_.-]+ @ git\+https://[A-Za-z0-9.-]+/(?:[A-Za-z0-9_.-]+/)*[A-Za-z0-9_.-]+@[0-9a-fA-F]{40}")
FAMILIES = ("agent", "module")
_MODEL_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/@+-]{0,127}$")
APIS = ("chat", "responses", "messages", "gemini")
SCORES = ("pass", "score")
# What may cut an agent's work on a unit short and still leave it scored, for a benchmark that says so
# (``limits.scored_cuts``): the agent's time, the run's cap on its model calls, and the benchmark's own loop
# having ended while the agent went on
CUTS = ("time", "calls", "end")
# A benchmark's controls, by the words Harbor calls them (``runs.parse.CONTROL_AGENTS``),
# and who wrote each: the benchmark's authors, a harness adapter's author, or Nullius.
CONTROLS = ("nop", "oracle")
SOURCES = ("official", "adapter", "nullius")
CONTROL_LABEL = {"nop": "Null control", "oracle": "Reference control"}
# A benchmark's setups (``setups``): the published benchmark as its authors ran it, and the same pipeline with another model.
SETUPS = ("original", "model")


def setup_label(bench, which):
    """What the upstream procedure runs, independently of its model and driver method."""
    original = (bench.get("setups") or {}).get("original") or {}
    kind = setup_kind(bench)
    if kind == "agent":
        return original.get("reference_agent") or "Benchmark agent"
    return "Model only" if kind == "model" else "Benchmark pipeline"


def setup_kind(bench):
    """Unclassified custom procedures remain pipelines; a named reference agent is explicit."""
    original = (bench.get("setups") or {}).get("original") or {}
    return original.get("answerer") or ("agent" if original.get("reference_agent") else "pipeline")


EVALUATES = {"model": "Models", "agent": "Agents", "module": "Modules"}


def evaluation_kind(bench):
    """The catalogue's subject; compatibility still follows the benchmark's port family."""
    family = bench.get("family") or "agent"
    return "model" if family == "agent" and setup_kind(bench) == "model" else family


# The bound a control is held to unless it says otherwise: the null run reaches nothing, the reference everything.
EXPECT = {"nop": ("at_most", 0.0), "oracle": ("at_least", 1.0)}
# How an agent is told where its model is - the relay - in its definition's
# own terms: variables of its environment, and files written into the home
# it is given for the run, each a template with these slots: ``base`` is
# ``base_url`` without its ``/v1``, for a client that adds it (Anthropic's).
MODEL_SLOTS = {"base_url", "base", "key", "model", "home"}
_SEG = re.compile(r"^[A-Za-z0-9_.-]{1,64}$")          # a segment of a path in the agent's own home: a dot folder is fine
_ENV_NAME = re.compile(r"^[A-Z_][A-Z0-9_]{0,63}$")
_TEMPLATE = re.compile(r"^(?:[A-Za-z0-9_./:=@+ -]|\{[a-z_]+\})*$")
_VERSION = re.compile(r"^[0-9A-Za-z][0-9A-Za-z.+_-]{0,39}$")
# What a version may say for itself; the rest of the file is shared.
VERSIONED = ("upstream", "install", "start", "lacks", "model", "env", "options", "caches", "fidelity", "proven", "was")
MAX_RETRIES = 9                        # the most retries of a failed attempt (runner.retries, cli run --retries)
# What a benchmark's version may say for itself: its data, its driver, how it scores, who plays its user, its environments.
BENCH_VERSIONED = ("upstream", "datasets", "files", "driver", "mcp_servers", "score", "simulator", "limits", "controls", "environments",
                   "options", "host", "setups", "proven", "leaderboard", "agent_options")
# What a benchmark definition, or a version of it, may still carry and nothing reads: accepted, ignored, said (warnings).
RETIRED = ("task_parts",)
# What a benchmark option may need: embedding and reranker models through the relay,
# machine requirements (host), and digest-pinned auxiliary files.
NEED_KEYS = ("embeddings", "reranker", "host", "files")
_PROGRAM = re.compile(r"^[a-z0-9][a-z0-9._+-]{0,39}$")
_PACKAGE = re.compile(r"^[@a-z0-9][a-z0-9@/._+-]{0,99}$")
HOST_INSTALLERS = ("apt", "npm")
# A benchmark's environment (``environments``): its name, what it may say, and where a secret it needs may go -
# into the agent's container (``agent``) or the driver's process, which scores (``driver``).
_ENV_KEY = re.compile(r"^[a-z][a-z0-9-]{0,29}$")
ENV_FIELDS = ("summary", "dockerfile", "files", "needs_secrets", "local_ok", "image", "network", "base")
# an environment's own base image, in place of the standard's: a registry reference pinned by digest
_BASE_REF = re.compile(r"[a-z0-9][a-z0-9._/-]*(?::[A-Za-z0-9_][A-Za-z0-9_.-]{0,127})?@sha256:[0-9a-f]{64}")
OWN_IMAGE = "own"                    # an environment whose units each bring their own image (``image``)
SECRET_TO = ("agent", "driver")
# A licence's shape (``kind``): `value` as an environment variable, `file` as a read-only mount, `server` as one reachable address.
SECRET_KINDS = ("value", "file", "server")
SECRET_FIELDS = ("name", "to", "summary", "kind", "path", "env", "provider")
_ABS = re.compile(r"^(?:/[A-Za-z0-9_@+-][A-Za-z0-9_.@+-]*)+$")
_NOT_UNDER = ("/proc", "/sys", "/dev")       # where a licence file is never mounted: the kernel's own
BASE_ENV = "base"                    # the name no environment may take: the base image itself
# An option of an agent or a Module (``options``): a name a template may
# carry as ``{opt_<name>}``, its values a plain word each - they are written
# into variables and config files, so never a quote, a space or a newline.
_OPTION = re.compile(r"^[a-z][a-z_]{0,39}$")
_OPTION_VALUE = re.compile(r"^[A-Za-z0-9_.:@+-]{1,64}$")
_OPT_SLOT = re.compile(r"\{opt_([a-z_]+)\}")


def split(ref: str) -> Tuple[str, Optional[str]]:
    """``codex@2.2.2`` -> (``codex``, ``2.2.2``); a bare key -> (key, None)."""
    key, _, version = str(ref or "").partition("@")
    return key, version or None


def versions(d: dict) -> List[str]:
    """Its versions, in the file's order (a file without ``versions``: its one)."""
    vs = d.get("versions")
    if isinstance(vs, dict) and vs:
        return list(vs)
    return [str((d.get("upstream") or {}).get("version") or "")]


def resolve(d: dict, version: Optional[str] = None) -> Optional[dict]:
    """One version of ``d`` as a flat definition: the shared fields, then the
    version's own (its ``upstream`` over the shared one, ``upstream.version``
    set), ``proven`` its own and ``offers`` the ports it can be given (:func:`offers_of`). It carries
    ``_version``, ``_versions``, ``_default`` and ``_ref`` (what names it).
    None for a version the file does not have."""
    vs = d.get("versions")
    if not isinstance(vs, dict) or not vs:
        v = versions(d)[0]
        if version not in (None, v) and version not in (d.get("was") or []):
            return None
        flat = dict(d, _version=v, _versions=[v], _default=v, _ref=d.get("key"))
        if d.get("schema") != KINDS["benchmark"]["schema"]:
            flat["offers"] = offers_of(flat)
        return _with_way(flat)
    v = version or d.get("default")
    if v not in vs and version:                         # its name as pages show it (``main``), or one it had (``was``), when one version has it
        named = [x for x in vs if isinstance(vs[x], dict) and (version in (vs[x].get("was") or [])
                                                               or version_name(dict(d, upstream=_version_upstream(d, x), _version=x)) == version)]
        v = named[0] if len(named) == 1 else v
    if v not in vs or not isinstance(vs[v], dict):
        return None
    block = vs[v]
    bench = d.get("schema") == KINDS["benchmark"]["schema"]
    out = {k: x for k, x in d.items() if k not in ("versions", "default")}
    for k in (BENCH_VERSIONED if bench else VERSIONED):
        if k in block:
            out[k] = block[k]
    if isinstance(d.get("options"), dict) and isinstance(block.get("options"), dict):
        out["options"] = dict(d["options"], **block["options"])
    out["upstream"] = _version_upstream(d, v)
    out["proven"] = dict(block.get("proven") or {})
    if not bench:                                                     # a benchmark offers nothing: it needs
        out["offers"] = offers_of(out)
    every = {x: dict(d, upstream=_version_upstream(d, x), _version=x) for x in vs if isinstance(vs[x], dict)}
    return _with_way(dict(out, _version=v, _versions=list(vs), _default=d.get("default"), _ref=f"{d.get('key')}@{v}",
                          _labels={x: version_label(e) for x, e in every.items()}, _origins={x: origin_of(e) for x, e in every.items()}))


def both_ways(start) -> bool:
    return isinstance(start, dict) and "acp" in start and "command" in start


def _way_option() -> dict:
    return {"label": "Interface", "summary": "Over ACP or through its CLI; each way scored apart.", "values": list(WAYS), "names": {"acp": "ACP", "cli": "CLI"}, "default": "acp"}


def _with_way(d: dict) -> dict:
    """An agent whose start names both ACP and its CLI, with the option ``way`` first: how a run drives it."""
    if not both_ways(d.get("start")):
        return d
    rest = {k: v for k, v in d["options"].items() if k != "way"} if isinstance(d.get("options"), dict) else {}
    return dict(d, options={"way": _way_option(), **rest})


def by_way(d: dict, way: Optional[str] = None) -> dict:
    """An agent whose start names both ACP and its CLI as a run of ``way`` drives it (ACP by default): its start
    that way alone, the ports that way can be given and that way's kit scores, the CLI's under ``proven.cli``.
    A CLI is ``_way`` ``cli``. Any other definition, or one already of a way, as it is."""
    st = d.get("start")
    if not both_ways(st):
        return d
    if (way or "acp") != "cli":
        return dict(d, start={"acp": st["acp"]})
    cli = {k: v for k, v in st.items() if k != "acp"}
    return dict(d, start=cli, proven=dict((d.get("proven") or {}).get("cli") or {}), offers=offers_of(dict(d, start=cli)), _way="cli")


def offers_of(d: dict) -> List[str]:
    """The ports ``d`` can be given, from how Nullius talks to it, whatever its kits scored: over ACP every port of
    the agent family (a session's directory, its MCP servers and as many prompts as it takes carry them all);
    through its CLI alone, those :func:`cli_ports` lists; either way, less those its ``lacks`` names for that way,
    which its own code drops (an adapter that never passes MCP servers on); a benchmark's own agent none, its driver
    runs it. A Module, the ports of its kind."""
    if d.get("_kind") == "module" or str(d.get("schema", "")) == KINDS["module"]["schema"]:
        return [p for p in ports.PORTS if ports.family(p) == "module" and p.split(".", 1)[1].split("/")[0] == d.get("kind")]
    st = d.get("start") if isinstance(d.get("start"), dict) else {}
    way = "acp" if "acp" in st else "cli" if "command" in st else None
    if way is None:
        return []
    can = [p for p in ports.PORTS if ports.family(p) == "agent"] if way == "acp" else cli_ports(st)
    lacks = d.get("lacks") if isinstance(d.get("lacks"), dict) else {}
    gone = lacks.get(way) if isinstance(lacks.get(way), list) else []
    return [p for p in can if p not in gone]


def _lacks(d: dict) -> List[str]:
    """``lacks``: for a way its start names, the agent ports that way cannot be given, as its own code shows."""
    lacks, st = d.get("lacks"), d.get("start") if isinstance(d.get("start"), dict) else {}
    if lacks is None:
        return []
    has = {"acp": "acp" in st, "cli": "command" in st}
    ok = isinstance(lacks, dict) and all(                 # {} or an empty list: a version that clears a shared one
        has.get(w) and isinstance(ps, list) and len(set(map(str, ps))) == len(ps)
        and all(isinstance(p, str) and ports.known(p) and ports.family(p) == "agent" for p in ps) for w, ps in lacks.items())
    return [] if ok else ["lacks: {way: the agent ports that way cannot be given, each once}, for a way its start names "
                          "(acp, cli); {} clears a shared one"]


def through(d: dict) -> dict:
    """What a proof of ``d`` made over ACP records of the adapter it went through (``upstream.adapter``),
    ``{"adapter": version}``, so a score through another adapter asks to be run again (:func:`recheck`); {} for
    any other run."""
    a = (d.get("upstream") or {}).get("adapter")
    return {"adapter": str(a["version"])} if isinstance(a, dict) and a.get("version") and "acp" in (d.get("start") or {}) else {}


def cli_ports(start: dict) -> List[str]:
    """The ports an agent's CLI (``start.command``) can serve: one prompt and its answer; the session's MCP
    servers - its tools, a browser's, a desktop's - when each of its commands takes the ``{mcp}`` file; a
    conversation when it can give a later prompt to the same session (``start.resume``)."""
    cmds = [start.get(k) or [] for k in ("command", "resume") if k in start]
    mcp = all(any("{mcp}" in w for w in c if isinstance(w, str)) for c in cmds)
    can = {"agent.task/v1", "agent.workspace/v1", "agent.search/v1"}
    can |= {"agent.tools/v1", "agent.browser/v1", "agent.computer/v1"} if mcp else set()
    can |= {"agent.conversation/v1"} if "resume" in start else set()
    return [p for p in ports.PORTS if p in can]


def _version_upstream(d: dict, v: str) -> dict:
    """One version's upstream: the shared one, its own block over it."""
    up = dict(d.get("upstream") or {})
    own = (d["versions"][v] or {}).get("upstream") or {}
    if ("repository" in own or "tested" in own) and "tag" not in own:
        up.pop("tag", None)                                           # another repository or commit: the shared tag is not its
    if own.get("repository", up.get("repository")) != up.get("repository") and "repository" in up:
        up["origin"] = "experiment"                                   # another source, unless it says its own origin
    return dict(up, **own, version=v)


def version_identity(d: dict) -> str:
    """The explicit release identity, or the pinned source commit of an unversioned definition."""
    return str(d.get("_version") or (d.get("upstream") or {}).get("tested") or "")


def origin_of(d: dict) -> str:
    """Where a resolved version comes from (``catalog.ORIGINS``): what its ``upstream.origin`` says, else
    ``experiment`` when its upstream lists ``fixes``, else its entry's (a benchmark's ``benchmark.json``), else official."""
    up = d.get("upstream") or {}
    return up.get("origin") or ("experiment" if up.get("fixes") else d.get("_origin") or "official")


def fix_parts(fix: str) -> Tuple[str, str, str, str]:
    """A version's fix as (before, words, url, after): ``WORDS (https://...)`` makes its last
    few words a link to that address; a fix without one is all ``before``."""
    m = re.search(r"(\S+(?: \S+){0,3}) \((https://[^\s)]+)\)", fix)
    return (fix[:m.start()], m.group(1), m.group(2), fix[m.end():]) if m else (fix, "", "", "")


def version_label(d: dict) -> str:
    """A version's display label, else its tag, branch and commit, or key."""
    up = d.get("upstream") or {}
    if isinstance(up.get("label"), str) and up["label"].strip():
        commit = f" ({str(up['tested'])[:7]})" if up.get("tested") else ""
        return up["label"] + commit
    if up.get("tag"):
        return str(up["tag"])
    if up.get("branch") and up.get("tested"):
        return f"{up['branch']} ({str(up['tested'])[:7]})"
    return str(d.get("_version") or "")


def version_name(d: dict) -> str:
    """A version as pages and the builder name it: its release tag, else its branch, else its key. ``key@name``
    names it too when no other version has that name."""
    up = d.get("upstream") or {}
    return str(up.get("tag") or (up.get("branch") if up.get("tested") else "") or d.get("_version") or "")


def title(d: dict) -> str:
    """Its label, with the version when the file has ``versions`` (``Codex 2.2.2``)."""
    return f"{d['label']} {d['_version']}" if "@" in str(d.get("_ref") or "") else d["label"]


def ref_of(d: dict) -> str:
    """What names a resolved definition where a bare key means its default
    version: its key for the default, ``key@version`` for any other."""
    return d["key"] if d.get("_version") == d.get("_default") else (d.get("_ref") or d["key"])


def version_of(d: dict) -> Optional[str]:
    """The version a resolved definition is when its file has ``versions``; else None."""
    return d.get("_version") if "@" in str(d.get("_ref") or "") else None


def find(others: List[dict], ref: str) -> Optional[dict]:
    """Among resolved definitions, the one ``ref`` names: ``key@version``, a
    bare key for its default version, or ``key@name`` for the one version so
    named (``version_name``) or once named (``was``)."""
    key, name = split(ref)
    named = [o for o in others if name and o["key"] == key and (version_name(o) == name or name in (o.get("was") or []))]
    return next((o for o in others if o.get("_ref") == ref), None) or \
        next((o for o in others if o["key"] == ref and o.get("_version") == o.get("_default")), None) or \
        (named[0] if len(named) == 1 else None)


def job_word(d: dict) -> str:
    """The resolved definition as a word of a job's name: its key, and its
    version when the file has ``versions`` (``codex-2.2.2``), and ``cli`` when
    its CLI runs it (:func:`by_way`)."""
    word = f"{d['key']}-{d['_version']}" if "@" in str(d.get("_ref") or "") else d["key"]
    return word + ("-cli" if d.get("_way") == "cli" else "")


def _in_home(path) -> bool:
    """``{home}/a/b``: a path inside the home a run gives, never the home itself nor a way out of it."""
    rel = path[len("{home}/"):] if isinstance(path, str) and path.startswith("{home}/") else None
    segs = rel.split("/") if rel else []
    return bool(segs) and all(_SEG.match(x) and x not in (".", "..") for x in segs)


def _caches(d: dict) -> List[str]:
    """``caches``: what the agent or Module fills its home with and no one
    reads after the unit (a package cache, a synced repository) - removed
    when the unit ends, so a job keeps its evidence and not a copy of the
    same download per unit. Paths under ``{home}/``, nowhere else."""
    c = d.get("caches")
    if c is None:
        return []
    if not isinstance(c, list) or not all(_in_home(x) for x in c):
        return ["caches: a list of paths under {home}/ (the agent's own home, never outside it)"]
    return []


def _model(m: dict, here: Optional[str]) -> List[str]:
    bad = []
    if not m.get("apis") or any(a not in APIS for a in m.get("apis") or []):
        bad.append(f"model.apis: some of {APIS}")
    env, files = m.get("env") or {}, m.get("files") or {}
    if not env and not files:
        bad.append("model: env or files, so the agent can be pointed at the relay")
    for k, v in env.items():
        if not _ENV_NAME.match(k) or not isinstance(v, str) or not _TEMPLATE.match(v):
            bad.append(f"model.env.{k}: a variable name and a plain template")
        bad += [f"model.env.{k}: {{{s}}} is not a slot" for s in _SLOT.findall(str(v)) if s not in MODEL_SLOTS]
    for dest, src in files.items():
        if not _in_home(dest):
            bad.append(f"model.files: {dest!r} is a path under {{home}}/")
        if not isinstance(src, str) or not _RELATIVE.match(src):
            bad.append(f"model.files.{dest}: a template file beside the definition")
        elif here and not os.path.isfile(os.path.join(here, src)):
            bad.append(f"model.files.{dest}: {src} is not beside the definition")
    side = m.get("side_models")
    if side is not None and (not isinstance(side, list) or len(set(map(str, side))) != len(side)
                             or not all(isinstance(x, str) and _MODEL_NAME.match(x) for x in side)):
        bad.append("model.side_models: a list of model names, each once")
    return bad


_PYTHON = re.compile(r"^3\.\d{1,2}$")
_EXTRA = re.compile(r"^[A-Za-z0-9_-]{1,40}$")
_PKG = re.compile(r"^[A-Za-z0-9_.-]{1,80}(?:==[A-Za-z0-9_.+!-]{1,40})?$")      # a name, or a name pinned
_HF = re.compile(r"^[A-Za-z0-9_.-]{1,96}/[A-Za-z0-9_.-]{1,96}$")
# The slots a definition's own variables (``env``) may hold.
ENV_SLOTS = {"install", "home", "here"}


def _install(d: dict, where: str = "install") -> List[str]:
    """``install``: packages pinned (``npm``, ``pip``), or the definition's own
    upstream as a Python project (``project``, a folder of the repository at
    ``upstream.tested``, with ``extras``), on a ``python`` of its own;
    ``wheels`` for a wheel served by URL only (a model package), each pinned by
    its sha256, or, an agent's or a Module's, one in the definition's folder (``path``: a candidate built there,
    the file itself and no link), each resolved with ``pip``;
    ``indexes`` for packages served elsewhere (installed first, so the
    project's resolution keeps them; each a name, or a name pinned), and ``prefetch``, models fetched from
    the Hugging Face hub at install time so a run needs no network for them;
    ``locked``, the project's own lock file (``uv.lock``) installed as its
    pins, ``pip`` resolved beside them, rather than its loose requirements;
    ``virtual``, with ``locked``, those pins without the project itself, as
    ``uv sync`` installs a project that declares no build system;
    ``commands``, the upstream's own install steps, run in the folder once its
    packages are in (``{install}`` names it).
    A benchmark's driver has the same block, ``driver.install`` (:func:`driver_install`):
    ``where`` is the name its problems are said under."""
    inst = d.get("install") or {}
    if not isinstance(inst, dict):
        return [f"{where}: an object"]
    return [where + p[len("install"):] for p in _install_block(d, inst)]


def driver_install(bench: dict) -> dict:
    """A benchmark's driver as a definition ``install.packages`` installs:
    its ``driver.install`` - the environment the upstream's own code needs,
    which the driver imports - beside the benchmark's ``upstream`` (for
    ``project``), kept under ``drivers/<key>/<digest>/``. Its ``install`` is
    empty when the driver declares none."""
    return {"key": bench.get("key", ""), "_kind": "driver", "_here": bench.get("_here", ""),
            "install": (bench.get("driver") or {}).get("install") or {}, "upstream": bench.get("upstream") or {}}


def asks_deadline(bench: dict) -> bool:
    """Whether every start of the benchmark's driver sends each request its deadline (``driver.deadline``)."""
    return bool((bench.get("driver") or {}).get("deadline"))


def _install_block(d: dict, inst: dict) -> List[str]:
    bad = []
    for p in inst.get("npm") or []:
        if not _NPM.match(str(p)):
            bad.append(f"install.npm: {p!r} is not name@version")
    for p in inst.get("pip") or []:
        if not (_PIP.fullmatch(str(p)) or _PIP_GIT.fullmatch(str(p))):
            bad.append(f"install.pip: {p!r} is not name==version or name @ git+https://repository@full-commit")
    if "python" in inst and not _PYTHON.match(str(inst["python"])):
        bad.append("install.python: a version such as 3.12")
    if "project" in inst:
        if not _RELATIVE.match(str(inst["project"])) and inst["project"] != ".":
            bad.append("install.project: a folder of the upstream repository, relative")
        if not (d.get("upstream") or {}).get("repository"):
            bad.append("install.project: needs upstream.repository and upstream.tested, the code it installs")
    if any(not _EXTRA.match(str(x)) for x in inst.get("extras") or []):
        bad.append("install.extras: the project's extras, plain names")
    if inst.get("extras") and "project" not in inst:
        bad.append("install.extras: extras of install.project, which is not set")
    if "locked" in inst and not isinstance(inst["locked"], bool):
        bad.append("install.locked: true or false")
    elif inst.get("locked") and "project" not in inst:
        bad.append("install.locked: the lock file of install.project, which is not set")
    if "virtual" in inst and not isinstance(inst["virtual"], bool):
        bad.append("install.virtual: true or false")
    elif inst.get("virtual") and not inst.get("locked"):
        bad.append("install.virtual: the lock's packages without the project, which needs install.locked")
    for i, x in enumerate(inst.get("indexes") or []):
        if not isinstance(x, dict) or not _HTTPS.match(str(x.get("url", ""))) or not x.get("packages") \
                or any(not _PKG.match(str(p)) for p in x.get("packages") or []):
            bad.append(f"install.indexes[{i}]: {{url: https, packages: [names]}}")
    # a wheel of the folder is the candidate an agent or a Module is: its job records it. A driver's is pinned by its sha256
    own, here = d.get("_kind") != "driver", d.get("_here")
    for i, x in enumerate(inst.get("wheels") or []):
        if own and isinstance(x, dict) and set(x) == {"path"} and isinstance(x["path"], str) and _WHEEL.match(x["path"]):
            parts = x["path"].split("/")
            if here and not os.path.isfile(os.path.join(here, x["path"])):
                bad.append(f"install.wheels[{i}]: {x['path']} is not in the definition's folder")
            elif here and any(os.path.islink(os.path.join(here, *parts[:n + 1])) for n in range(len(parts))):
                bad.append(f"install.wheels[{i}]: {x['path']} is a link: put the file itself in the definition's folder")
        elif not isinstance(x, dict) or not _HTTPS.match(str(x.get("url", ""))) or not str(x.get("url")).endswith(".whl") \
                or not _SHA256.match(str(x.get("sha256", ""))) or "path" in x:
            bad.append(f"install.wheels[{i}]: {{url: https, a .whl, sha256: the file's}}"
                       + (", or {path: a .whl in the definition's folder}" if own else ""))
    named = [str(x.get("path") or x.get("url")).rsplit("/", 1)[-1] for x in inst.get("wheels") or [] if isinstance(x, dict)]
    for name in sorted({n for n in named if named.count(n) > 1}):
        bad.append(f"install.wheels: {name} twice: the install keeps one file a name")
    for m in inst.get("prefetch") or []:
        if not _HF.match(str(m)):
            bad.append(f"install.prefetch: {m!r} is not a hub model id (owner/name)")
    if inst.get("prefetch") and not (inst.get("pip") or inst.get("project") or inst.get("indexes") or inst.get("wheels")):
        bad.append("install: prefetch goes with pip, project or indexes, the environment it is installed in")
    if "commands" in inst:
        if not isinstance(inst["commands"], list) or not inst["commands"]:
            bad.append("install.commands: a list of commands")
        else:
            for i, cmd in enumerate(inst["commands"]):
                bad += _command(f"install.commands[{i}]", cmd, {"install"}, _INSTALL_WORD)
    return bad


def _env(env) -> List[str]:
    """``env``: the variables the process is started with, beside what Nullius
    gives it - templates of ``{install}``, ``{home}``, ``{here}``."""
    if env is None:
        return []
    if not isinstance(env, dict):
        return ["env: an object of variables"]
    bad = []
    for k, v in env.items():
        if not _ENV_NAME.match(k) or not isinstance(v, str) or not _TEMPLATE.match(v):
            bad.append(f"env.{k}: a variable name and a plain template")
        bad += [f"env.{k}: {{{x}}} is not a slot ({', '.join(sorted(ENV_SLOTS))})" for x in _SLOT.findall(str(v)) if x not in ENV_SLOTS]
    return bad


def option_problem(spec: dict, value) -> Optional[str]:
    """Why ``value`` is not one an option ``spec`` allows; None when it is."""
    if not isinstance(value, str) or not _OPTION_VALUE.match(value):
        return f"{value!r} is not a plain word"
    if "values" in spec:
        return None if value in (spec.get("values") or []) else f"{value!r} is not one of {', '.join(spec.get('values') or [])}"
    try:
        return None if re.fullmatch(str(spec.get("pattern")), value) else f"{value!r} is not a value it takes" + (f", e.g. {spec['example']}" if spec.get("example") else "")
    except re.error:
        return "its pattern is not a regular expression"


def _option_slots(d: dict) -> List[Tuple[str, str]]:
    """Every ``{opt_<name>}`` a template of ``d`` carries, with where: its
    ``model.env``, its ``env``, and the files ``model.files`` writes."""
    m = d.get("model") if isinstance(d.get("model"), dict) else {}
    found = []
    for where, vals in (("model.env", m.get("env")), ("env", d.get("env"))):
        for k, v in (vals or {}).items() if isinstance(vals, dict) else ():
            found += [(f"{where}.{k}", n) for n in _OPT_SLOT.findall(str(v))]
    for dest, src in (m.get("files") or {}).items() if isinstance(m.get("files"), dict) else ():
        path = os.path.join(d.get("_here") or "", str(src))
        if d.get("_here") and isinstance(src, str) and _RELATIVE.match(src) and os.path.isfile(path):
            with open(path, errors="replace") as f:
                found += [(f"model.files: {src}", n) for n in _OPT_SLOT.findall(f.read())]
    return found


def _options(d: dict) -> List[str]:
    """``options``: what a run may set of the agent's own behaviour, each with
    a ``summary``, its ``values`` (or a ``pattern`` and an ``example`` of it) and a ``default`` that is
    the vendor's own - so a run that sets nothing is the agent as it ships; ``names``, a name pages show
    for some values.
    Every ``{opt_<name>}`` slot a template carries must be one of them."""
    opts = d.get("options")
    if opts is not None and not isinstance(opts, dict):
        return ["options: an object, name -> {summary, values or pattern and example, default}"]
    opts, bad = opts or {}, []
    for name, o in opts.items():
        w = f"options.{name}"
        if not _OPTION.match(str(name)):
            bad.append(f"options: {name!r} is not a name (lower case letters and _)")
            continue
        if not isinstance(o, dict):
            bad.append(f"{w}: an object")
            continue
        if not isinstance(o.get("summary"), str) or not o["summary"].strip():
            bad.append(f"{w}.summary: say what it changes, and where its default comes from")
        if ("values" in o) == ("pattern" in o):
            bad.append(f"{w}: values or pattern, one of them")
            continue
        if "values" in o:
            vs = o["values"]
            if not isinstance(vs, list) or not vs or len(set(map(str, vs))) != len(vs) \
                    or any(not isinstance(v, str) or not _OPTION_VALUE.match(v) for v in vs):
                bad.append(f"{w}.values: distinct plain words")
                continue
        else:
            try:
                re.compile(str(o["pattern"]))
            except re.error:
                bad.append(f"{w}.pattern: a regular expression")
                continue
            if "example" in o and (option_problem(o, o["example"]) or o["example"] == o.get("default")):
                bad.append(f"{w}.example: a value its pattern allows besides its default, shown in its place")
        if option_problem(o, o.get("default")):
            bad.append(f"{w}.default: the vendor's own default, a value it allows")
        nm = o.get("names", {})
        if not isinstance(nm, dict) or any(k not in (o.get("values") or []) or not isinstance(v, str) or not v.strip() for k, v in nm.items()) \
                or len(set(nm.values())) != len(nm):
            bad.append(f"{w}.names: a name for some of its values, each its own")
        wr = o.get("writes")
        if wr is not None and not ("values" in o and isinstance(wr, dict) and wr and all(k in o["values"] and isinstance(t, str) for k, t in wr.items())):
            bad.append(f"{w}.writes: {{value: the text its slot writes for it}}, for some of its values")
    for where, n in _option_slots(d):
        if n not in opts:
            bad.append(f"{where}: {{opt_{n}}} is not an option (options.{n})")
    return bad


def _when_valid(name: str, when, opts: dict) -> bool:
    return isinstance(when, dict) and all(k != name and k in opts and isinstance(vs, list) and vs
                                          and all(v in opts[k].get("values", []) for v in vs) for k, vs in when.items())


def _when_applies(when: dict, opts: dict, values: dict) -> bool:
    return all(values.get(k, opts[k].get("default")) in vs for k, vs in when.items())


def _bench_options(d: dict) -> List[str]:
    """A benchmark's ``options``: a choice its upstream offers a run (a search, a mode), each with a
    ``summary``, its ``values``, a ``default`` a run gets when it chooses none, and optionally the
    ``datasets`` it applies to, a line ``about`` each value, what a value ``needs``: an
    ``embeddings`` model called through the run's relay, ``host`` requirements or ``files`` by name - and
    ``when`` it applies: another option's values (a retriever's, only with a retrieval). ``limit``:
    a bound the upstream has of its own (its steps, its errors), offered with the run's limits; ``by``:
    its default under each value of another option (an agent's own steps), for a default of ``default``; ``yours``: the value
    an agent's or a Module's run gets for it (the steps of a port's loop). ``names``: a name for some of its values, shown in their place. ``step``: ``where`` for a choice of where the work runs, ``dataset`` for one its datasets need, the builder step that asks it."""
    opts = d.get("options")
    if opts is None:
        return []
    bad = _options({"options": opts})
    if bad or not isinstance(opts, dict):
        return bad
    ids = {x.get("id") for x in d.get("datasets") or [] if isinstance(x, dict)}
    hosts = d.get("host") or {}
    files = d.get("files") if isinstance(d.get("files"), dict) else {}
    for name, o in opts.items():
        w = f"options.{name}"
        ds = o.get("datasets")
        if ds is not None and (not isinstance(ds, list) or not ds or any(x not in ids for x in ds)):
            bad.append(f"{w}.datasets: some of the benchmark's dataset ids")
        on = o.get("setups")
        if "limit" in o and (not isinstance(o["limit"], bool) or "pattern" not in o):
            bad.append(f"{w}.limit: true for a bound the upstream has of its own, a number its pattern allows")
        if o.get("step", "dataset") != "dataset" and (o["step"] != "where" or "values" not in o) or "step" in o and o.get("limit"):
            bad.append(f"{w}.step: where, a choice of where the work runs among its values, or dataset")
        by = o.get("by")
        if by is not None and not (isinstance(by, dict) and len(by) == 1 and all(
                k != name and k in opts and isinstance(m, dict) and set(m) == set(opts[k].get("values") or [None])
                and all(option_problem(o, v) is None for v in m.values()) for k, m in by.items())):
            bad.append(f"{w}.by: another option -> its every value -> this one's default under it")
        if "yours" in o and (o["yours"] == o.get("default") or option_problem(o, o["yours"])
                             or by is None and "yours" not in (on or ["yours"])):
            bad.append(f"{w}.yours: the value an agent's or a Module's run gets in place of the default"
                       " (beside by, for a default of default)")
        only, at = o.get("only"), lambda s: o.get("default") if s in SETUPS else o.get("yours") or o.get("default")
        if only is not None and (not isinstance(only, dict) or not only or any(
                option_problem(o, v) is not None or not isinstance(s, list) or not s or any(x not in (on or ["yours"]) for x in s)
                for v, s in only.items()) or any(s not in only.get(at(s), [s]) for s in (on or ["yours"]))):
            bad.append(f"{w}.only: a value -> the setups alone that take it, some of the option's; never the default an agent or a Module gets")
        # agent: an agent's run alone, on a benchmark agents run, and never beside another scope
        if on is not None and (not isinstance(on, list) or not on or any(x not in SETUPS + ("yours", "agent") for x in on)
                               or "agent" in on and (on != ["agent"] or d.get("family") != "agent")):
            bad.append(f"{w}.setups: where it applies - some of original, model, yours (an agent or a Module); "
                       "or agent alone (an agent's run), on a benchmark agents run")
        when = o.get("when") or {}
        if not _when_valid(name, when, opts):
            bad.append(f"{w}.when: another option -> the values of it this one applies under")
        about = o.get("about") or {}
        if not isinstance(about, dict) or any(option_problem(o, k) is not None or not isinstance(v, str) for k, v in about.items()):
            bad.append(f"{w}.about: a line for some of its values")
        names = o.get("names", {})
        if not isinstance(names, dict) or any(k not in (o.get("values") or []) or not isinstance(v, str) or not v.strip() for k, v in names.items()) \
                or len(set(names.values())) != len(names):
            bad.append(f"{w}.names: a name for some of its values")
        needs = o.get("needs") or {}
        if not isinstance(needs, dict):
            bad.append(f"{w}.needs: value -> {{embeddings, reranker, host, files}}")
            continue
        for v, n in needs.items():
            if option_problem(o, v) is not None or not isinstance(n, dict) or any(k not in NEED_KEYS + ("when", "vm") for k in n):
                bad.append(f"{w}.needs.{v}: one of its values -> {{embeddings: a model, reranker: a model, host: [requirements], files: [names], vm: {{memory_gb}}}}")
                continue
            if "vm" in n and (o.get("step") != "where" or not isinstance(n["vm"], dict) or set(n["vm"]) != {"memory_gb"}
                              or isinstance(n["vm"]["memory_gb"], bool) or not isinstance(n["vm"]["memory_gb"], (int, float))
                              or n["vm"]["memory_gb"] <= 0):
                bad.append(f"{w}.needs.{v}.vm: on a Where option, the memory in GB of the VM each unit boots: {{memory_gb: a number}}")
            if not _when_valid(name, n.get("when") or {}, opts):
                bad.append(f"{w}.needs.{v}.when: another option -> the values that need these requirements")
            for kind in ("embeddings", "reranker"):
                if kind in n and (not isinstance(n[kind], str) or not _MODEL_NAME.fullmatch(n[kind])):
                    bad.append(f"{w}.needs.{v}.{kind}: the model, as its provider names it")
            if "host" in n and (not isinstance(n["host"], list) or any(h not in hosts for h in n["host"])):
                bad.append(f"{w}.needs.{v}.host: names of the benchmark's host requirements")
            if "files" in n and (not isinstance(n["files"], list)
                                 or any(not isinstance(f, str) or f not in files for f in n["files"])):
                bad.append(f"{w}.needs.{v}.files: names of the benchmark's files")
    return bad


def _files(d: dict) -> List[str]:
    """Auxiliary data fetched only when selected options need it, addressed by digest."""
    files = d.get("files", {})
    if not isinstance(files, dict):
        return ["files: name -> {url, sha256}"]
    bad = []
    for name, f in files.items():
        w = f"files.{name}"
        if not _OPTION.fullmatch(str(name)) or not isinstance(f, dict):
            bad.append(f"{w}: a lower case name -> {{url, sha256}}")
            continue
        from urllib.parse import urlsplit
        url = f.get("url", "")
        try:
            parsed = urlsplit(url) if isinstance(url, str) else None
            valid = (parsed and parsed.scheme == "https" and parsed.hostname and not parsed.username
                     and not parsed.password and not parsed.fragment and not any(c.isspace() for c in url))
        except ValueError:
            valid = False
        if not valid:
            bad.append(f"{w}.url: an https address without credentials or a fragment")
        if not _SHA256.fullmatch(str(f.get("sha256", ""))):
            bad.append(f"{w}.sha256: the file's digest")
    return bad


def _host(d: dict) -> List[str]:
    """A benchmark's ``host``: what the machine its driver runs on must have for some of its options,
    by name - a ``label``, a ``summary``, the programs that ``check`` it (each on PATH) and how to ``install`` them
    (``apt`` and ``npm`` packages, pinned where the upstream pins them); no ``install`` for the
    machine's own hardware."""
    h = d.get("host")
    if h is None:
        return []
    if not isinstance(h, dict):
        return ["host: name -> {summary, check, install}"]
    bad = []
    for name, r in h.items():
        w = f"host.{name}"
        if not _OPTION.match(str(name)) or not isinstance(r, dict):
            bad.append(f"{w}: a plain name -> an object")
            continue
        if "label" in r and (not isinstance(r["label"], str) or not r["label"].strip()):
            bad.append(f"{w}.label: its name on a page")
        if not isinstance(r.get("summary"), str) or not r["summary"].strip():
            bad.append(f"{w}.summary: what it is for")
        if not isinstance(r.get("check"), list) or not r["check"] or any(not _PROGRAM.match(str(x)) for x in r["check"]):
            bad.append(f"{w}.check: the programs it puts on PATH")
        if "gpu_memory_mb" in r and (type(r["gpu_memory_mb"]) is not int or r["gpu_memory_mb"] <= 0):
            bad.append(f"{w}.gpu_memory_mb: a positive whole number of MiB")
        if "install" not in r:
            continue
        inst = r["install"]
        if not isinstance(inst, dict) or not inst or any(k not in HOST_INSTALLERS for k in inst) \
                or any(not isinstance(v, list) or any(not _PACKAGE.match(str(x)) for x in v) for v in inst.values()):
            bad.append(f"{w}.install: {{apt: [packages], npm: [packages]}}")
    return bad


def bench_options_of(bench: dict, dataset: str, given: Optional[dict] = None, setup: str = "yours",
                     kind: Optional[str] = None) -> Tuple[dict, List[str]]:
    """The benchmark's options for one run on ``dataset`` in ``setup`` (original, model, or yours: an
    agent or a Module in its port): each that applies to both, at the value ``given`` or its default
    (an agent's or a Module's ``yours`` in its place, unless under ``by``);
    and what is wrong with the given ones. An option given for a dataset or a setup it does not apply
    to is ignored - a run of several carries one choice for all. An option applies to an agent's or a
    Module's run unless its ``setups`` say otherwise; one whose ``setups`` name ``agent`` applies to a run
    whose ``kind`` is an agent, never to a Module's or a control's."""
    opts = {n: o for n, o in (bench.get("options") or {}).items()
            if dataset in (o.get("datasets") or [dataset])
            and (setup in (o.get("setups") or ["yours"]) or (kind == "agent" and setup == "yours" and "agent" in (o.get("setups") or [])))}
    given = {n: v for n, v in (given or {}).items() if n in opts or n not in (bench.get("options") or {})}
    if setup == "yours":                       # an agent's or a Module's own default, where the option has one
        opts = {n: dict(o, default=o["yours"]) if o.get("yours") and not o.get("by") else o for n, o in opts.items()}
    vals, bad = options_of(dict(options=opts, label=bench.get("label"), key=bench.get("key")), given)
    for n, v in vals.items():                  # a value only some setups take
        if setup not in ((opts[n].get("only") or {}).get(v) or [setup]):
            bad.append(f"option {n}: {v} is for {' and '.join(opts[n]['only'][v])} alone, never an agent or a Module"
                       if setup == "yours" else f"option {n}: {v} is not for {setup}")
    return vals, bad


def option_needs(bench: dict, values: dict) -> dict:
    """What the chosen option values need: {"embeddings": [models], "reranker": [models], "host": [requirement names], "files": [names]}."""
    out = {k: [] for k in NEED_KEYS}
    opts = bench.get("options") or {}
    for n, v in values.items():
        option = opts.get(n, {})
        if not _when_applies(option.get("when") or {}, opts, values):
            continue
        need = (option.get("needs") or {}).get(v) or {}
        if not _when_applies(need.get("when") or {}, opts, values):
            continue
        for kind in ("embeddings", "reranker"):
            if need.get(kind) and need[kind] not in out[kind]:
                out[kind].append(need[kind])
        for kind in ("host", "files"):
            out[kind] += [x for x in need.get(kind) or [] if x not in out[kind]]
    return out


def vm_memory_gb(bench: dict, values: dict) -> float:
    """The memory in GB of the VM each unit boots of its own (OSWorld's guest) under the chosen option
    values: a Where option's ``needs.<value>.vm``; 0 when it boots none."""
    opts = bench.get("options") or {}
    return max([((opts.get(n, {}).get("needs") or {}).get(v) or {}).get("vm", {}).get("memory_gb", 0)
                for n, v in values.items() if _when_applies(opts.get(n, {}).get("when") or {}, opts, values)] or [0])


def needs_container(bench: dict) -> bool:
    """Whether every unit an agent or a Module runs needs a container: the benchmark declares environments and
    none says ``local_ok``. On local processes each would be recorded as not run."""
    envs = (bench.get("environments") or {}).values()
    return bool(envs) and not any(e.get("local_ok") for e in envs)


def boots_vms(bench: dict) -> bool:
    """Whether each unit boots a VM of its own on the machine its driver runs on: a Where option of the
    benchmark has a value that declares one (``needs.<value>.vm``)."""
    return any("vm" in (n or {}) for o in (bench.get("options") or {}).values() if o.get("step") == "where"
               for n in (o.get("needs") or {}).values())


def options_of(d: dict, given: Optional[dict] = None) -> Tuple[dict, List[str]]:
    """Every option's value for one run - the ones ``given``, the rest at their
    defaults - and what is wrong with the given ones (a name it does not have,
    a value it does not allow)."""
    opts, given = d.get("options") or {}, given or {}
    bad = [f"{d.get('label') or d.get('key')} has no option {n!r}" + (f" (its options: {', '.join(opts)})" if opts else "")
           for n in given if n not in opts]
    for n, v in given.items():
        why = option_problem(opts[n], v) if n in opts else None
        if why:
            bad.append(f"option {n}: {why}")
    return {n: given.get(n, o.get("default")) for n, o in opts.items()}, bad


def agent_options_of(bench: dict, d: dict, given: Optional[dict] = None, held: Optional[dict] = None) -> Tuple[dict, List[str]]:
    """:func:`options_of` for a run of ``bench``: an agent that has an option the benchmark sets for every
    agent (``agent_options``, as its rules require) runs with that value; another value given is refused.
    ``held``: what the run itself sets the same way, by who sets it (``{"--network model": {"web_tools": "off"}}``)."""
    vals, bad = options_of(d, given)
    if d.get("_kind") != "agent":
        return vals, bad
    opts, given = d.get("options") or {}, given or {}
    for who, fixed in ((bench.get("label") or bench.get("key"), bench.get("agent_options") or {}), *(held or {}).items()):
        for n, v in fixed.items():
            if n not in opts:
                continue                                     # it has no such setting: nothing of it to set
            if given.get(n, v) != v:
                bad.append(f"{who} runs every agent with {n}={v}, not {given[n]}")
            why = option_problem(opts[n], v)
            if why:
                bad.append(f"option {n}: {why}, and {who} runs every agent with {n}={v}")
            vals[n] = v
    return vals, bad


def option_slots(d: dict, values: dict) -> Dict[str, str]:
    """The ``{opt_<name>}`` slots of ``d``'s templates for the run's ``values``: what each option ``writes``
    for its value, else the value itself."""
    opts = d.get("options") or {}
    return {"opt_" + n: str(((opts.get(n) or {}).get("writes") or {}).get(v, v)) for n, v in values.items()}


def _command(where: str, cmd, slots=SLOTS, word=_WORD) -> List[str]:
    if not isinstance(cmd, list) or not cmd or not all(isinstance(w, str) for w in cmd):
        return [f"{where}: a list of words"]
    bad = []
    for w in cmd:
        if not word.match(w):
            bad.append(f"{where}: {w!r} is not a plain word")
        for s in _SLOT.findall(w):
            if s not in slots:
                bad.append(f"{where}: {{{s}}} is not a slot ({', '.join(sorted(slots))})")
    return bad


def _ports(where: str, names, side: Optional[str]) -> List[str]:
    if not isinstance(names, list) or not all(isinstance(p, str) for p in names):
        return [f"{where}: a list of port names"]
    bad = []
    for p in names:
        if not ports.known(p):
            bad.append(f"{where}: {p!r} is not a port ({', '.join(ports.PORTS)})")
        elif side and ports.family(p) != side:
            bad.append(f"{where}: {p} is a port of the {ports.family(p)} family, not the {side}")
    return bad


_SERVER = re.compile(r"^[a-z0-9][a-z0-9-]{0,39}$")


def _mcp_servers(servers, has_install: bool) -> List[str]:
    """``mcp_servers``: the benchmark's own MCP servers, run **on the
    machine** in the driver's environment rather than in the agent's - each
    a name, its ``command`` (slots ``{here}``, ``{install}``) and a
    ``summary``. A unit's setup asks for one by name in its ``mcp`` entry
    (``{"name", "server", "args", "env"}``)."""
    if servers is None:
        return []
    if not isinstance(servers, dict) or not servers:
        return ["mcp_servers: an object, a name for each server"]
    bad = []
    for name, sv in servers.items():
        w = f"mcp_servers.{name}"
        if not _SERVER.match(str(name)):
            bad.append(f"{w}: a name of lower case letters, digits and dashes")
        if not isinstance(sv, dict):
            bad.append(f"{w}: {{command, summary}}")
            continue
        bad += _command(f"{w}.command", sv.get("command"), {"here", "install"})
        if any("{install}" in x for x in sv.get("command") or [] if isinstance(x, str)) and not has_install:
            bad.append(f"{w}.command: {{install}} names driver.install, which is not set")
        if not isinstance(sv.get("summary"), str) or not sv["summary"].strip():
            bad.append(f"{w}.summary: say what it serves")
        extra = set(sv) - {"command", "summary"}
        if extra:
            bad.append(f"{w}: {', '.join(sorted(extra))} is not a field (command, summary)")
    return bad


def tag_ok(tag) -> bool:
    """A plain git tag name: no spaces, no ``..``, nothing git refuses in a ref."""
    t = str(tag) if isinstance(tag, str) else ""
    return bool(_TAG.match(t)) and ".." not in t and not t.endswith((".lock", "/", ".")) and "//" not in t and "@{" not in t


def _upstream(u) -> List[str]:
    if u is None:
        return []
    if not isinstance(u, dict):
        return ["upstream: an object"]
    bad = []
    if "label" in u and (not isinstance(u["label"], str) or not u["label"].strip()):
        bad.append("upstream.label: a non-empty display label")
    if "repository" in u:
        if not _HTTPS.match(str(u["repository"])):
            bad.append("upstream.repository: an https address")
        if not _COMMIT.match(str(u.get("tested", ""))):
            bad.append("upstream.tested: the full commit the definition was checked against")
    if "tag" in u and not tag_ok(u["tag"]):
        bad.append("upstream.tag: the release tag the tested commit is, a plain tag name (v1.0.1)")
    elif "tag" in u and "repository" not in u:
        bad.append("upstream.tag: a tag of upstream.repository, which is not set")
    if "branch" in u and (not tag_ok(u["branch"]) or "tag" in u or "repository" not in u):
        bad.append("upstream.branch: the branch an untagged tested commit is on (main), with upstream.repository and no tag")
    if "origin" in u and u["origin"] not in catalog.ORIGINS:
        bad.append(f"upstream.origin: one of {catalog.ORIGINS}")
    if not u.get("license"):
        bad.append("upstream.license: say it, or 'unknown'")
    a = u.get("adapter")
    if a is not None and not (isinstance(a, dict) and set(a) == {"package", "version", "license"} and _PACKAGE.match(str(a["package"]))
                              and _VERSION.match(str(a["version"])) and isinstance(a["license"], str) and a["license"].strip()):
        bad.append("upstream.adapter: {package, version, license}, the ACP adapter its ACP side runs through")
    return bad


def _was(was, taken) -> List[str]:
    """``was``: the names a version had before, so a reference under one still finds it; never one it has now."""
    if was is None:
        return []
    if not (isinstance(was, list) and all(isinstance(x, str) and _VERSION.match(x) for x in was)):
        return ["was: a list of the versions it was named before"]
    return [f"was: {x} names a version already" for x in was if x in taken]


def _proven(d) -> List[str]:
    proven = d.get("proven") or {}
    if not isinstance(proven, dict) or not isinstance(proven.get("failed", {}), dict):
        return ["proven: an object, written by the conformance run"]
    return []


def _versioned(d: dict, kind: str) -> List[str]:
    """A file with ``versions``: the list itself, then each version resolved
    and checked as a flat definition - a problem every version shares said
    once, one of a single version prefixed with it."""
    vs, bad = d["versions"], []
    own = BENCH_VERSIONED if kind == "benchmark" else VERSIONED
    if not isinstance(vs, dict) or not vs:
        return ["versions: an object, version -> what differs in it"]
    for k in (("proven",) if kind == "benchmark" else ("install", "proven", "offers")):
        if k in d:
            bad.append(f"{k}: goes in each version, under versions")
    if (d.get("upstream") or {}).get("version"):
        bad.append("upstream.version: the versions are the keys of versions")
    if d.get("default") not in vs:
        bad.append(f"default: one of the versions ({', '.join(vs)})")
    per = {}
    former = [x for b in vs.values() if isinstance(b, dict) and isinstance(b.get("was"), list) for x in b["was"]]
    bad += [f"versions: {x} names a version already, or two (was)" for x in sorted(set(former)) if x in vs or former.count(x) > 1]
    for v, block in vs.items():
        if not _VERSION.match(str(v)):
            bad.append(f"versions: {v!r} is not a version (letters, digits, . + _ -)")
            continue
        if not isinstance(block, dict):
            bad.append(f"versions.{v}: an object")
            continue
        extra = [k for k in block if k not in own and not (kind == "benchmark" and k in RETIRED)]
        if extra:
            bad.append(f"versions.{v}: {', '.join(extra)} cannot differ between versions (only {', '.join(own)})")
        if (block.get("upstream") or {}).get("version"):
            bad.append(f"versions.{v}.upstream.version: the version is its key")
        if kind != "benchmark" and not block.get("install"):
            bad.append(f"versions.{v}.install: what this version installs")
        for p, rec in (block.get("proven") or {}).items():
            if isinstance(rec, dict) and rec.get("version") not in (None, "", v):
                bad.append(f"versions.{v}.proven.{p}: proven on {rec['version']}, not {v}")
        per[v] = problems(resolve(d, v), kind)
    if per:
        shared = set.intersection(*(set(x) for x in per.values()))
        bad += [p for p in next(iter(per.values())) if p in shared]
        bad += [f"versions.{v}: {p}" for v, x in per.items() for p in x if p not in shared]
    return bad


def _controls(c) -> List[str]:
    """``controls``: {nop|oracle: {source, from, expect?}}. ``expect`` is the
    one bound a control is held to - ``at_most`` for the null run, ``at_least``
    for the reference - as a pass rate or a mean score, from 0 to 1: a judged
    benchmark's reference may fall short of every unit and still be right.
    The reference may also say why a prompt can name its answer (``in_prompt``:
    a choice question), which the leak check then counts instead of failing."""
    if c is None:
        return []
    if not isinstance(c, dict) or not c:
        return ["controls: an object, nop and/or oracle"]
    bad = []
    for k, x in c.items():
        w = f"controls.{k}"
        if k not in CONTROLS:
            bad.append(f"{w}: a control is one of {CONTROLS}")
            continue
        if not isinstance(x, dict):
            bad.append(f"{w}: an object {{source, from}}")
            continue
        if x.get("source") not in SOURCES:
            bad.append(f"{w}.source: one of {SOURCES} (who wrote it)")
        if not isinstance(x.get("from"), str) or not x["from"].strip():
            bad.append(f"{w}.from: say where it comes from, in a sentence")
        e = x.get("expect")
        if e is not None:
            bound = EXPECT[k][0]
            v = e.get(bound) if isinstance(e, dict) else None
            if not isinstance(e, dict) or set(e) != {bound} or isinstance(v, bool) or not isinstance(v, (int, float)) or not 0 <= v <= 1:
                bad.append(f"{w}.expect: {{{bound}: a number from 0 to 1}}")
        if "in_prompt" in x and (k != "oracle" or not isinstance(x["in_prompt"], str) or not x["in_prompt"].strip()):
            bad.append(f"{w}.in_prompt: the reference's, a sentence on why a prompt may name its answer")
        extra = [f for f in x if f not in ("source", "from", "expect", "in_prompt")]
        if extra:
            bad.append(f"{w}: {', '.join(extra)} is not a field of a control")
    return bad


def dockerfile_lines(text: str) -> List[str]:
    """A Dockerfile's instructions, one per entry: comments and blank lines
    dropped, continuation lines joined."""
    out, cur = [], ""
    for raw in text.splitlines():
        line = raw.strip()
        if not cur and (not line or line.startswith("#")):
            continue
        if line.endswith("\\"):
            cur += line[:-1] + " "
            continue
        out.append((cur + line).strip())
        cur = ""
    if cur.strip():
        out.append(cur.strip())
    return out


def _dockerfile(w: str, text: str, files: List[str]) -> List[str]:
    """An environment's Dockerfile: a layer on the base image, so no ``FROM``
    (Nullius writes it); ``COPY`` only of the files it lists (they are its whole
    build context), and no ``ADD``, which can fetch what nothing pins."""
    bad = []
    for line in dockerfile_lines(text):
        word, _, rest = line.partition(" ")
        word = word.upper()
        if word == "FROM":
            bad.append(f"{w}: no FROM - Nullius writes it: nullius/base:<hash>, or the environment's base")
        elif word == "ADD":
            bad.append(f"{w}: COPY, not ADD")
        elif word == "COPY":
            args = [a for a in rest.split() if not a.startswith("--")]
            if any(a.startswith("--from") for a in rest.split()):
                bad.append(f"{w}: COPY --from: one stage, on the base image")
            elif rest.lstrip().startswith("["):
                bad.append(f"{w}: COPY src... dest, not its JSON form")
            else:
                bad += [f"{w}: COPY {a}, which is not in files" for a in args[:-1] if a not in files]
    return bad


def _environments(envs, here: Optional[str]) -> List[str]:
    """``environments``: name -> {summary, dockerfile, files?, needs_secrets?,
    local_ok?, base?}, or {summary, image: "own", needs_secrets?} for units that
    each bring their own image. ``dockerfile`` and each of ``files`` are paths in the
    benchmark's folder; ``needs_secrets`` is [{name, to, kind, ...}] - a
    credential the user sets in Settings → Data providers (one with ``provider``)
    or Custom keys (``nullius.secrets``), its
    shape (:func:`_secrets`), and where it goes: ``agent``, into the agent's
    container, or ``driver``, into the driver's process, which scores. One
    name is one kind, and one source, in every environment that asks for it."""
    if envs is None:
        return []
    if not isinstance(envs, dict) or not envs:
        return ["environments: an object, name -> {summary, dockerfile, ...}"]
    from nullius import settings              # the names Settings keeps for itself, which no secret may take
    bad = []
    for name, e in envs.items():
        w = f"environments.{name}"
        if not _ENV_KEY.match(str(name)) or name == BASE_ENV:
            bad.append(f"environments: {name!r} is not a name (lower case letters, digits, dashes; not {BASE_ENV!r})")
            continue
        if not isinstance(e, dict):
            bad.append(f"{w}: an object")
            continue
        extra = [k for k in e if k not in ENV_FIELDS]
        if extra:
            bad.append(f"{w}: {', '.join(extra)} is not a field of an environment ({', '.join(ENV_FIELDS)})")
        if not isinstance(e.get("summary"), str) or not e["summary"].strip():
            bad.append(f"{w}.summary: say what it holds that the base image does not")
        if "image" in e and e["image"] != OWN_IMAGE:
            bad.append(f"{w}.image: {OWN_IMAGE!r} (each unit's own image, its setup naming it) or left out (a layer on the base)")
        if own_image(e):
            # the task's own image: its setup names it, so there is no Dockerfile here, and no local run
            bad += [f"{w}.{k}: not with an own image - the unit's setup names the image" for k in ("dockerfile", "files") if k in e]
            if e.get("local_ok"):
                bad.append(f"{w}.local_ok: an own image runs only in a container")
        files = [] if own_image(e) else e.get("files") or []
        if not isinstance(files, list) or any(not isinstance(f, str) or not _RELATIVE.match(f) for f in files):
            bad.append(f"{w}.files: paths in the benchmark's folder, relative")
            files = []
        for f in files:
            if here and not os.path.isfile(os.path.join(here, f)):
                bad.append(f"{w}.files: {f} is not in the benchmark's folder")
        df = e.get("dockerfile")
        if own_image(e):
            pass
        elif not isinstance(df, str) or not _RELATIVE.match(df):
            bad.append(f"{w}.dockerfile: a Dockerfile in the benchmark's folder, relative")
        elif here:
            try:
                with open(os.path.join(here, df)) as f:
                    bad += _dockerfile(f"{w}.dockerfile", f.read(), files)
            except OSError:
                bad.append(f"{w}.dockerfile: {df} is not in the benchmark's folder")
        if "base" in e:
            if own_image(e):
                bad.append(f"{w}.base: not with an own image - the unit's setup names the image")
            elif not isinstance(e["base"], str) or not _BASE_REF.fullmatch(e["base"]):
                bad.append(f"{w}.base: an image reference pinned by digest (name[:tag]@sha256:<64 hex>)")
        if "local_ok" in e and not isinstance(e["local_ok"], bool):
            bad.append(f"{w}.local_ok: true or false")
        if "network" in e:
            bad += [f"{w}.{message}" for message in _network(e["network"])]
        bad += _secrets(w, e.get("needs_secrets"), bool(e.get("local_ok")), settings)
    kinds: Dict[str, set] = {}
    sources: Dict[str, set] = {}
    for e in envs.values():
        for s in (e.get("needs_secrets") or []) if isinstance(e, dict) and isinstance(e.get("needs_secrets"), list) else []:
            if isinstance(s, dict) and isinstance(s.get("name"), str):
                kinds.setdefault(s["name"], set()).add(s.get("kind") or "value")
                sources.setdefault(s["name"], set()).add(str(s.get("provider") or "the benchmark"))
    bad += [f"environments: {n} is a {' and a '.join(sorted(k))} - one name, one kind, in every environment"
            for n, k in kinds.items() if len(k) > 1]
    bad += [f"environments: {n} comes from {' and from '.join(sorted(k))} - one name, one source, in every environment"
            for n, k in sources.items() if len(k) > 1]
    return bad


def _network(value) -> List[str]:
    """An environment's ``network``, which ``requirements.network_requirements`` asks before a run's first unit."""
    if not isinstance(value, dict) or set(value) != {"access", "probe"}:
        return ["network: {access: public, probe: an HTTPS URL}"]
    try:
        u = urlsplit(value["probe"])
        valid = (value["access"] == "public" and u.scheme == "https" and u.hostname
                 and not u.username and not u.password and not u.query and not u.fragment
                 and u.port in (None, 443))
    except (TypeError, ValueError, AttributeError):
        valid = False
    return [] if valid else ["network: public access with an HTTPS probe URL without credentials, query or fragment"]


def _secrets(w: str, secrets, local_ok: bool, settings) -> List[str]:
    """An environment's ``needs_secrets``: [{name, to, kind?, summary?,
    path?, env?, provider?}]. ``kind`` (``value`` when unsaid): a ``value`` reaches its
    process as the variable ``name``; a ``file`` is mounted read-only at
    ``path`` in the agent's container, and ``env``, when said, names the
    variable that points to it - the only way a driver, or an agent on local
    processes, finds it; a ``server`` (``host:port``) is the variable
    ``name``, and in a container the one address the agent's container may reach.
    ``provider`` (``huggingface``): a ``value`` to the ``driver``, from Settings → Data providers alone."""
    if secrets is None:
        return []
    if not isinstance(secrets, list):
        return [f"{w}.needs_secrets: a list of {{name, to, kind}}"]
    bad, seen, paths = [], set(), set()
    for i, s in enumerate(secrets):
        sw = f"{w}.needs_secrets[{i}]"
        if not isinstance(s, dict) or set(s) - set(SECRET_FIELDS):
            bad.append(f"{sw}: {{{', '.join(SECRET_FIELDS)}}} (name and to always)")
            continue
        n = s.get("name")
        if not isinstance(n, str) or not _ENV_NAME.match(n) or n in seen:
            bad.append(f"{sw}.name: a variable name, each once")
        elif settings.reserved_name(n, records=False):
            bad.append(f"{sw}.name: {n} is already the name of something else")
        seen.add(n)
        to, kind = s.get("to"), s.get("kind", "value")
        if to not in SECRET_TO:
            bad.append(f"{sw}.to: one of {SECRET_TO} - where it goes, said explicitly")
        if kind not in SECRET_KINDS:
            bad.append(f"{sw}.kind: one of {SECRET_KINDS}")
            continue
        if "provider" in s:
            from nullius.secrets import PROVIDERS          # the data providers Settings keeps a token for
            if not isinstance(s["provider"], str) or s["provider"] not in PROVIDERS:
                bad.append(f"{sw}.provider: one of {', '.join(PROVIDERS)}")
            if to != "driver":
                bad.append(f"{sw}.to: driver - a data provider's token never reaches an agent")
            if kind != "value":
                bad.append(f"{sw}.kind: value - a data provider's token is a key")
        p, v = s.get("path"), s.get("env")
        if kind != "file":
            if p is not None or v is not None:
                bad.append(f"{sw}: path and env are a file's; a {kind} reaches its process as the variable {n}")
            continue
        if v is not None:
            if not isinstance(v, str) or not _ENV_NAME.match(v) or settings.reserved_name(v, records=False) or v in seen:
                bad.append(f"{sw}.env: a variable name of its own, which will hold the file's path")
            seen.add(v)
        if to == "driver":
            if p is not None:
                bad.append(f"{sw}.path: the driver runs on the machine, not in a container - it finds the file by env")
            if v is None:
                bad.append(f"{sw}.env: the variable the driver finds the file by")
            continue
        if not isinstance(p, str) or not _ABS.match(p) or "/../" in p + "/" or "/./" in p + "/" \
                or any(p == u or p.startswith(u + "/") for u in _NOT_UNDER):
            bad.append(f"{sw}.path: an absolute path in the agent's container, where the software looks for it "
                       f"(not under {', '.join(_NOT_UNDER)})")
        elif p in paths:
            bad.append(f"{sw}.path: {p} is another licence's")
        paths.add(p)
        if local_ok and v is None:
            bad.append(f"{sw}.env: on local processes (local_ok) the agent finds the file by a variable, not at {p}")
    return bad


def judge_of(bench: dict, dataset: Optional[dict] = None) -> Optional[dict]:
    """The official judge of a benchmark scored by a model, on one of its datasets: the dataset's own
    (``judge``), else ``score.judge``. None when no model scores it."""
    judge = (bench.get("score") or {}).get("judge")
    return ((dataset or {}).get("judge") or judge) if judge else None


def simulator_of(bench: dict, dataset=None) -> Optional[dict]:
    """The official simulated user of a benchmark whose user a model plays, on one of its datasets (a dataset or its
    id): None on one its ``simulator.datasets`` leaves out. No dataset: the benchmark's, whichever dataset calls it."""
    sim = bench.get("simulator")
    ds = dataset.get("id") if isinstance(dataset, dict) else dataset
    return sim if sim and (not ds or "datasets" not in sim or ds in sim["datasets"]) else None


def environment_of(bench: dict, unit_setup: Optional[dict], dataset: Optional[dict] = None) -> Tuple[Optional[str], Optional[dict]]:
    """The environment a unit runs in: the one its setup names
    (``environment``), else its dataset's default, else none - the base image.
    (name, its definition); (None, None) for the base. A name the benchmark
    does not declare raises ValueError."""
    envs = bench.get("environments") or {}
    name = (unit_setup or {}).get("environment") or (dataset or {}).get("environment")
    if not name or name == BASE_ENV:
        return None, None
    if name not in envs:
        raise ValueError(f"environment {name!r} is not one of {bench.get('label') or bench.get('key')}'s "
                         f"({', '.join(envs) or 'it declares none'})")
    return name, envs[name]


def own_image(env_def: Optional[dict]) -> bool:
    """Whether an environment is an own image: the setup supplies each unit's image."""
    return isinstance(env_def, dict) and env_def.get("image") == OWN_IMAGE


def secrets_of(bench: dict) -> List[dict]:
    """Every licence the benchmark's environments need: {name, to, kind,
    environment, summary, path?, env?, provider?}, once per environment that asks."""
    return [dict({k: s[k] for k in ("path", "env", "provider") if k in s}, name=s["name"], to=s["to"], kind=s.get("kind") or "value",
                 environment=n, summary=s.get("summary", ""))
            for n, e in (bench.get("environments") or {}).items() if isinstance(e, dict)
            for s in e.get("needs_secrets") or [] if isinstance(s, dict) and s.get("name")]


def missing_secrets(env_def: Optional[dict], held) -> List[str]:
    """The licences an environment needs that ``held`` (name -> what the run
    holds of it, ``run.Licences``) does not."""
    return [s["name"] for s in (env_def or {}).get("needs_secrets") or [] if not held.get(s["name"])]


def secret_values(env_def: Optional[dict], held, to: str, *, inside: bool = False) -> dict:
    """The variables an environment's licences bound for ``to`` (agent,
    driver) give their process, those that are held: a value or a server as
    ``name``; a file's path as its ``env`` - where it is mounted
    (``inside`` a container) or where it is on the machine."""
    out = {}
    for s in (env_def or {}).get("needs_secrets") or []:
        h = held.get(s["name"])
        if s.get("to") != to or not h:
            continue
        if (s.get("kind") or "value") != "file":
            out[s["name"]] = h["value"]
        elif s.get("env"):
            out[s["env"]] = s["path"] if inside and s.get("path") else h["path"]
    return out


def control(bench: dict, which: str) -> Optional[dict]:
    """The control ``which`` of ``bench`` as the other side of a run, or None
    when the benchmark does not declare it. It installs nothing, starts
    nothing and calls no model: the run answers "" for ``nop`` and asks the
    driver's ``oracle`` for the reference."""
    c = (bench.get("controls") or {}).get(which)
    if which not in CONTROLS or not isinstance(c, dict):
        return None
    bound, value = EXPECT[which]
    return {"key": which, "label": CONTROL_LABEL[which], "summary": c.get("from", ""), "source": c.get("source", ""),
            "from": c.get("from", ""), "expect": {bound: (c.get("expect") or {}).get(bound, value)}, "upstream": {},
            "_kind": "control", "_ref": which, "_here": bench.get("_here", "")}


def comparable(orig: dict, model: str) -> bool:
    """Whether a run of the original with ``model`` compares with the paper's: ``comparable`` a bool, or the models that do."""
    c = orig.get("comparable", True)
    return model in c if isinstance(c, list) else bool(c)


def setup_model(orig: dict, model: str, provider: str) -> str:
    """An original model's served name; direct OpenAI takes no OpenRouter maker prefix."""
    served = (orig.get("served_as") or {}).get(model, model)
    if isinstance(served, dict):
        return served.get(provider, (orig.get("providers") or {}).get(provider, "") + model)
    name = (orig.get("providers") or {}).get(provider, "") + served
    return name.removeprefix("openai/") if provider == "openai" else name


def upstream_name(orig: dict, model: str, provider: str) -> str:
    """``model`` by the name the original's upstream knows, when given as ``provider`` lists it."""
    names = {}
    for m in orig.get("models") or []:
        names.setdefault(setup_model(orig, m, provider), m)
    return model if model in (orig.get("models") or []) else names.get(model, model)


def paper_models(orig: dict) -> List[str]:
    """The original's models whose runs compare with the paper's."""
    c = orig.get("comparable", True)
    return [m for m in orig.get("models") or [] if not isinstance(c, list) or m in c]


def _judge(j) -> bool:
    return isinstance(j, dict) and bool(_MODEL_NAME.match(str(j.get("model", "")))) and bool(j.get("says"))


def _leaderboard(d: dict) -> List[str]:
    """``leaderboard``: {says, simulator?, judge?, bench_options?, repeat?} - what the
    upstream's leaderboard fixes besides the ranked model, from its own submission
    rules: the user simulator's model, the judge's, the benchmark's options (a
    simulator's reasoning effort) and the fewest attempts per unit."""
    lb = d.get("leaderboard")
    if lb is None:
        return []
    w = "leaderboard"
    if not isinstance(lb, dict):
        return [f"{w}: {{says, simulator?, judge?, bench_options?, repeat?}}"]
    bad = [f"{w}.{k}: not a leaderboard key" for k in lb if k not in ("says", "simulator", "judge", "bench_options", "repeat")]
    if not isinstance(lb.get("says"), str) or not lb["says"].strip():
        bad.append(f"{w}.says: which leaderboard, and where its rules say so")
    for k, has in (("simulator", d.get("simulator")), ("judge", (d.get("score") or {}).get("judge"))):
        if k in lb and (not has or not _MODEL_NAME.match(str(lb[k]))):
            bad.append(f"{w}.{k}: the leaderboard's model, as its maker names it, on a benchmark that has one")
    opts, given = d.get("options") or {}, lb.get("bench_options", {})
    if not isinstance(given, dict):
        bad.append(f"{w}.bench_options: an object, option to value")
    else:
        bad += [f"{w}.bench_options.{k}: one of the benchmark's options, at one of its values" for k, v in given.items()
                if k not in opts or v not in (opts[k].get("values") or [])]
    r = lb.get("repeat", 1)
    if isinstance(r, bool) or not isinstance(r, int) or not 1 <= r <= 32:
        bad.append(f"{w}.repeat: the fewest attempts per unit, 1 to 32")
    return bad


def _setups(s) -> List[str]:
    """``setups``: {original: {summary, models, default, served_as?, providers,
    side_models?, units?, turn_seconds?, paper?, comparable?}, model?: {summary, runs_as}}. ``original``'s
    ``models`` are the paper's, by the names the upstream's code knows them;
    ``side_models`` the ones its code asks besides the answerer (an extraction,
    a summary), sent as asked through served_as and the provider's prefix;
    ``providers`` the ones that serve them, each with the prefix its names
    carry there; ``model`` needs ``original`` (its pipeline) and asks as one
    of its models (``runs_as``)."""
    if s is None:
        return []
    if not isinstance(s, dict) or not s:
        return ["setups: an object, original and/or model"]
    bad = []
    for k, x in s.items():
        w = f"setups.{k}"
        if k not in SETUPS:
            bad.append(f"{w}: a setup is one of {SETUPS}")
            continue
        if not isinstance(x, dict):
            bad.append(f"{w}: an object")
            continue
        if not isinstance(x.get("summary"), str) or not x["summary"].strip():
            bad.append(f"{w}.summary: what runs, in a sentence")
        allowed = {"summary"}
        if k == "original":
            allowed |= {"models", "default", "served_as", "providers", "side_models", "units", "turn_seconds", "paper", "comparable", "reference_agent", "apis", "answerer"}
            if "answerer" in x and x["answerer"] not in ("model", "agent", "pipeline"):
                bad.append(f"{w}.answerer: model, agent or pipeline")
            if x.get("reference_agent") and x.get("answerer", "agent") != "agent":
                bad.append(f"{w}.answerer: a reference_agent requires agent")
            if "reference_agent" in x and (not isinstance(x["reference_agent"], str) or not x["reference_agent"].strip()):
                bad.append(f"{w}.reference_agent: the upstream agent's display name")
            models = x.get("models")
            if models is None:                     # any model: the upstream's leaderboard ranks models, its pipeline fixed
                models = []
                if "default" in x or "served_as" in x:
                    bad.append(f"{w}: default and served_as come with models")
            elif not isinstance(models, list) or not models or not all(isinstance(m, str) and _MODEL_NAME.match(m) for m in models):
                bad.append(f"{w}.models: the paper's models, by the names the upstream's code knows - or no models: any")
                models = []
            elif x.get("default") not in models:
                bad.append(f"{w}.default: one of its models")
            side = x.get("side_models", [])
            if not isinstance(side, list) or not all(isinstance(m, str) and _MODEL_NAME.match(m) for m in side) \
                    or len(set(side)) != len(side) or (side and "models" not in x):
                bad.append(f"{w}.side_models: the models the upstream's code asks besides its answerer, each once, beside models")
                side = []
            sa = x.get("served_as", {})
            if not isinstance(sa, dict) or not all(m in models + side and (isinstance(v, str) and _MODEL_NAME.match(v)
                    or isinstance(v, dict) and v and all(
                        isinstance(x.get("providers"), dict) and p in x["providers"] and isinstance(n, str) and _MODEL_NAME.match(n)
                        for p, n in v.items())) for m, v in sa.items()):
                bad.append(f"{w}.served_as: {{one of its models: a name, or {{provider: exact served name}}}}")
            pv = x.get("providers")
            if not isinstance(pv, dict) or not pv or not all(p in ("openrouter", "openai", "anthropic", "google", "custom") and isinstance(v, str) for p, v in pv.items()):
                bad.append(f"{w}.providers: {{openrouter|openai|anthropic|google|custom: the prefix its models' names carry there}}")
            ap = x.get("apis", ["chat"])
            if not isinstance(ap, list) or not ap or any(a not in APIS for a in ap):
                bad.append(f"{w}.apis: some of {APIS}, what its code speaks (default chat)")
            u = x.get("units")
            if u is not None and (not isinstance(u, dict) or not all(isinstance(u.get(f), str) and u[f] for f in ("noun", "nouns"))):
                bad.append(f"{w}.units: {{noun, nouns}}, what one of its units is")
            t = x.get("turn_seconds")
            if t is not None and (isinstance(t, bool) or not isinstance(t, int) or t < 1):
                bad.append(f"{w}.turn_seconds: a whole number of seconds")
            if "paper" in x and (not isinstance(x["paper"], str) or not x["paper"].strip()):
                bad.append(f"{w}.paper: where the paper reports its numbers, in a phrase")
            c = x.get("comparable", True)
            if not isinstance(c, bool) and (not isinstance(c, list) or len(set(c)) != len(c) or any(m not in models for m in c)
                                            or (c and x.get("default") not in c)):
                bad.append(f"{w}.comparable: false when no served model is the paper's, so its runs compare with each other only; "
                           "or those of its models whose runs compare with the paper's, its default among them; or [] when none can be run any more")
        else:
            allowed |= {"runs_as"}
            orig = s.get("original") if isinstance(s.get("original"), dict) else None
            if orig is None:
                bad.append(f"{w}: needs original, whose pipeline it runs")
            elif "models" not in orig:
                bad.append(f"{w}: the original takes any model already")
            elif x.get("runs_as") not in (orig.get("models") or []):
                bad.append(f"{w}.runs_as: one of original's models, the one whose window and batching it takes")
        extra = [f for f in x if f not in allowed]
        if extra:
            bad.append(f"{w}: {', '.join(extra)} is not a field of the {k} setup")
    return bad


# Every setting of a benchmark's upstream, and what Nullius does with it (``upstream-settings.json`` in its folder).
SETTINGS_FILE = "upstream-settings.json"
_DISPOSITION = re.compile(r"^(option:[a-z0-9_]+|setup:(original|model)|dataset:[A-Za-z0-9_.-]+|fixed:.+ - .+|not offered - .+)$")


def settings_problems(versions: List[dict]) -> List[str]:
    """What is wrong with a benchmark's settings inventory: every setting of
    every evaluation entry point of its upstream, one row each,
    ``{entry, setting, values, default, nullius}``, ``nullius`` exactly one of
    ``option:<name>``, ``setup:<original|model>``, ``dataset:<id>``,
    ``fixed:<value> - <why>`` or ``not offered - <why>``; an option, setup or
    dataset named must be one some version of the benchmark has. ``versions``:
    the benchmark resolved at each of its versions. Missing, it is a problem:
    a benchmark's settings are inventoried before it counts as imported."""
    if not versions:
        return []
    here = versions[0].get("_here") or ""
    path = os.path.join(here, SETTINGS_FILE)
    if not os.path.isfile(path):
        return [f"{SETTINGS_FILE}: none - every setting of the upstream's evaluation, and what Nullius does with each"]
    try:
        with open(path) as f:
            rows = json.load(f)
    except (OSError, ValueError) as e:
        return [f"{SETTINGS_FILE}: {e}"]
    if not isinstance(rows, list) or not rows:
        return [f"{SETTINGS_FILE}: a list of rows, one per setting"]
    options = {n for v in versions for n in (v.get("options") or {})}
    setups = {n for v in versions for n in (v.get("setups") or {})}
    datasets = {d.get("id") for v in versions for d in (v.get("datasets") or [])}
    bad, seen = [], set()
    for i, r in enumerate(rows):
        w = f"{SETTINGS_FILE}[{i}]"
        if not isinstance(r, dict) or not all(isinstance(r.get(k), str) and r[k].strip() for k in ("entry", "setting", "nullius")):
            bad.append(f"{w}: {{entry, setting, values, default, nullius}}, the first and last two non-empty")
            continue
        key = (r["entry"], r["setting"])
        if key in seen:
            bad.append(f"{w}: {r['entry']} {r['setting']} twice")
        seen.add(key)
        n = r["nullius"].strip()
        if not _DISPOSITION.match(n):
            bad.append(f"{w} ({r['setting']}): nullius is option:<name>, setup:<original|model>, dataset:<id>, "
                       "fixed:<value> - <why> or not offered - <why>")
        elif n.startswith("option:") and n[7:] not in options:
            bad.append(f"{w} ({r['setting']}): no option {n[7:]} in any version")
        elif n.startswith("setup:") and n[6:] not in setups:
            bad.append(f"{w} ({r['setting']}): no {n[6:]} setup in any version")
        elif n.startswith("dataset:") and n[8:] not in datasets:
            bad.append(f"{w} ({r['setting']}): no dataset {n[8:]} in any version")
    return bad


def setup(bench: dict, which: str, model: str = "", provider: str = "", agent: str = "") -> tuple:
    """The setup ``which`` of ``bench`` as the other side of a run, with
    ``model`` on ``provider``: (definition, why not). The definition says the
    model the upstream's code is asked as (``asked``) and the one the relay
    sends (``sent``). ``original`` takes only the paper's models, on a
    provider that serves them; ``model`` takes any, asked as its ``runs_as`` - or,
    on a benchmark with agents of its own, as the agent's first model, the one its driver asks.
    On a benchmark with agents of its own, ``agent`` is the upstream's name of
    the one that runs (its agent option; none, the first), whose key the
    definition carries (``agent``).
    (None, why) when the benchmark has no such setup or the model is refused."""
    s = bench.get("setups") or {}
    if which not in SETUPS or not isinstance(s.get(which), dict):
        return None, f"{bench['label']} has no {which} setup"
    own = own_agents(bench)
    mine = next((a for a in own if a["start"]["driver"]["agent"] == agent), None) if agent else (own[0] if own else None)
    orig, x = s["original"], s[which]
    model = (model or "").strip()
    side = []
    if which == "original" and "models" not in orig:      # any model, sent as the provider lists it
        if not model:
            return None, f"the original {bench['label']} needs a model: its leaderboard ranks models"
        if provider and provider not in orig["providers"]:
            return None, f"the original runs on " + " or ".join(orig["providers"])
        asked = sent = model
    elif which == "original" and not paper_models(orig):     # none can be run any more (comparable: [])
        return None, "Paper models unavailable" + (": choose the model setup for another" if "model" in s else "")
    elif which == "original":
        model = model or orig["default"]
        if model not in orig["models"]:
            return None, (f"the original {bench['label']} runs only the paper's models ({', '.join(orig['models'])}): "
                          f"{model} is not one" + (" - choose the model setup for another" if "model" in bench.get("setups", {}) else ""))
        if provider and provider not in orig["providers"]:
            return None, (f"the paper's models are not served by {provider}: the original runs on "
                          + " or ".join(orig["providers"]))
        asked = model
        served = lambda m: setup_model(orig, m, provider)
        sent = served(model)
        # the other models its code asks, each sent as the provider serves it; one the answerer is served as is its own
        side = [f"{m}={served(m)}" for m in orig.get("side_models") or [] if served(m) != sent]
    else:
        if not model:
            return None, f"the model setup needs a model: the one to put in {orig['default']}'s place"
        asked, sent = (mine["models"][0] if mine else x["runs_as"]), model      # its own agent asks its own first model
    # the vendor a name proves: a first-party provider's, or OpenRouter's prefix; a server of your own proves none
    vendor = provider if provider in ("openai", "anthropic") else model.split("/", 1)[0] if provider == "openrouter" else ""
    if mine and mine.get("vendors") and vendor and vendor not in mine["vendors"]:
        from nullius.providers import PRESETS
        name = lambda v: (PRESETS.get(v) or {}).get("name", v)
        return None, (f"{mine['label']} sends tools only {' or '.join(map(name, mine['vendors']))} models know: "
                      f"{model}{' on ' + name(provider) if provider in ('openai', 'anthropic') else ''} is not one")
    # a family its code's requests do not fit, by the name's start; OpenRouter's vendor prefix aside
    family = next((p for p in (mine or {}).get("refuses", []) if model.rsplit("/", 1)[-1].lower().startswith(p)), "")
    if family:
        return None, f"{mine['label']}'s code sends what {family} models refuse: {model} is one"
    units = orig.get("units") or bench.get("units") or {"noun": "unit", "nouns": "units"}
    return {**({"agent": mine["key"]} if mine else {}), "model": {"side_models": side, "apis": apis_of(bench, mine)}, "key": which,
            "label": mine["label"] if mine else setup_label(bench, which), "answerer": orig.get("answerer") or ("agent" if mine else setup_kind(bench)),
            "summary": x["summary"], "asked": asked, "sent": sent, "units": units, "comparable": which == "original" and comparable(x, model),
            "turn_seconds": orig.get("turn_seconds"), "upstream": {}, "_kind": "upstream", "_ref": which,
            "_here": bench.get("_here", "")}, ""


AGENTS_FILE = "agents.json"
FROM = {"bundled": "Nullius", "yours": "Yours", "benchmark": "A benchmark's own"}


def apis_of(bench: dict, agent: Optional[dict] = None) -> List[str]:
    """What a run of ``bench``'s own code speaks, in its order of preference: ``agent``'s, one of its own
    agents (``model.apis``), else the Original setup's, else chat. The builder and the run read it alike."""
    orig = (bench.get("setups") or {}).get("original") or {}
    return list(((agent or {}).get("model") or {}).get("apis") or orig.get("apis") or ["chat"])


def _driver_agent(d: dict) -> List[str]:
    """An agent of a benchmark's ``agents.json``: ``start.driver``, what the benchmark's driver runs; the
    models it is published with; what its code speaks (``model.apis``), left out its Original setup's; no
    port, so no ``offers`` and no ``proven``; its benchmark in ``only_for``."""
    st, bad = d["start"], []
    if "acp" in st or "command" in st:
        bad.append("start: acp, command or driver, one of them")
    drv = st["driver"]
    if not isinstance(drv, dict):
        return bad + ["start.driver: {agent, script, argv, env}, what the benchmark's driver runs"]
    if not isinstance(drv.get("agent"), str) or not _OPTION_VALUE.match(drv["agent"]):
        bad.append("start.driver.agent: the upstream's own name for it, a plain word")
    if not isinstance(drv.get("script"), str) or not _RELATIVE.match(drv["script"]):
        bad.append("start.driver.script: its script, a path in the upstream")
    if not isinstance(drv.get("argv", []), list) or not all(isinstance(w, str) for w in drv.get("argv", [])):
        bad.append("start.driver.argv: the words its documented invocation passes")
    env = drv.get("env", {})
    if not isinstance(env, dict) or not all(_ENV_NAME.match(str(k)) and isinstance(v, str) for k, v in env.items()):
        bad.append("start.driver.env: variable names and templates")
    if d.get("offers") or d.get("proven"):
        bad.append("offers, proven: none - a benchmark's own agent speaks no port, its driver runs it")
    only = d.get("only_for")
    if not isinstance(only, list) or len(only) != 1:
        bad.append(f"start.driver: a benchmark's own agent, in its folder's {AGENTS_FILE}")
    ms = d.get("models")
    if not isinstance(ms, list) or not ms or len(set(map(str, ms))) != len(ms) \
            or not all(isinstance(m, str) and _MODEL_NAME.match(m) for m in ms):
        bad.append("models: the models it is published with, each once, as its code names them")
    m = d.get("model")
    if "model" in d and (not isinstance(m, dict) or set(m) != {"apis"}):
        bad.append("model: {apis}, what its code speaks - left out, its Original setup's")
    elif "model" in d and (not isinstance(m["apis"], list) or not m["apis"] or any(a not in APIS for a in m["apis"])):
        bad.append(f"model.apis: some of {APIS}")
    vs = d.get("vendors", [])
    if not isinstance(vs, list) or not all(isinstance(v, str) and _OPTION_VALUE.match(v) for v in vs):
        bad.append("vendors: the model vendors whose built-in tools it sends, as a provider names them (anthropic)")
    rs = d.get("refuses", [])
    if not isinstance(rs, list) or not all(isinstance(r, str) and r == r.lower() and _OPTION_VALUE.match(r) for r in rs):
        bad.append("refuses: the starts of model names its code's requests do not fit, in lower case (gpt-5)")
    return bad


def _own_entry(bench: dict, key: str, e: dict) -> dict:
    """One entry of a benchmark's ``agents.json`` as an agent definition: where it comes from and the one
    benchmark it runs derived from its folder."""
    return dict(e, schema=KINDS["agent"]["schema"], only_for=[bench.get("key")], benchmark=bench.get("key"),
                benchmark_label=bench.get("label"), _kind="agent", _here=bench.get("_here", ""),
                _ref=f"{bench.get('key')}:{key}", _version="", _versions=[""], _default="", _origin=origin_of(bench), **{"from": "benchmark"})


def own_agents(bench: dict) -> List[dict]:
    """A benchmark's own agents (its ``agents.json``), each an agent definition named ``<benchmark>:<key>``,
    speaking (``model.apis``) what :func:`apis_of` says."""
    rows = bench.get("_agents")
    own = [_own_entry(bench, k, e) for k, e in rows.items() if isinstance(e, dict)] if isinstance(rows, dict) else []
    return [dict(a, model={"apis": apis_of(bench, a)}) for a in own]


def benchmark_agents(benches: List[dict]) -> List[dict]:
    """Every benchmark's own agents, once: those of each benchmark's default version."""
    return [a for b in benches if b.get("_version") == b.get("_default") for a in own_agents(b)]


def own_agent(bench: dict, ref: str) -> Optional[dict]:
    """The benchmark's own agent ``ref`` names (``<benchmark>:<key>``), or None."""
    return next((a for a in own_agents(bench) if a["_ref"] == ref), None)


def _with_agents(d: dict, here: str) -> dict:
    """A benchmark whose folder holds ``agents.json``: its entries (``_agents``) and ``options.agent``
    rebuilt from them - the upstream values in order, their labels and summaries, the first the default."""
    path = os.path.join(here, AGENTS_FILE)
    if not isinstance(d, dict) or not os.path.isfile(path):
        return d
    with open(path) as f:
        raw = json.load(f)
    rows = raw.get("agents") if isinstance(raw, dict) else None
    d = dict(d, _agents=rows)
    opt = (d.get("options") or {}).get("agent") if isinstance(d.get("options"), dict) else None
    if not isinstance(opt, dict) or not isinstance(rows, dict):
        return d
    written = [k for k in ("values", "names", "about", "default") if k in opt]
    if written:
        return dict(d, _agents_written=written)
    es = [e for e in rows.values() if isinstance(e, dict)]
    ups = [((e.get("start") or {}).get("driver") or {}).get("agent") if isinstance(e.get("start"), dict) else None for e in es]
    opt = dict(opt, values=ups, names={u: e.get("label") for u, e in zip(ups, es)},
               about={u: e.get("summary") for u, e in zip(ups, es)}, default=ups[0] if ups else None)
    return dict(d, options=dict(d["options"], agent=opt))


def _own_agents(d: dict) -> List[str]:
    """A benchmark's ``agents.json``: each entry an agent (:func:`_driver_agent`) keyed by its key, each
    upstream value once, each model among the Original setup's; ``options.agent`` with its label, summary
    and setups only, the rest rebuilt from the file."""
    if "_agents" not in d:
        return []
    rows, w = d["_agents"], AGENTS_FILE
    if not isinstance(rows, dict) or not rows:
        return [f"{w}: agents, key -> an agent (nullius.agent/v1, start.driver)"]
    bad = [f"options.agent.{k}: from {w}, not written here (label, summary and setups only)" for k in d.get("_agents_written") or []]
    if not isinstance((d.get("options") or {}).get("agent"), dict):
        bad.append(f"options.agent: {{label, summary, setups}}, its values from {w}")
    orig = (d.get("setups") or {}).get("original") or {}
    seen = set()
    for k, e in rows.items():
        at = f"{w}: agents.{k}"
        if not isinstance(e, dict):
            bad.append(f"{at}: an object")
            continue
        if "only_for" in e and e["only_for"] != [d.get("key")]:
            bad.append(f"{at}.only_for: its own benchmark ({d.get('key')}) alone, or left out")
        if e.get("key") != k:
            bad.append(f"{at}.key: {k}, its name in agents")
        bad += [f"{at}: {p}" for p in problems(_own_entry(d, k, dict(e, only_for=[d.get("key")])), "agent")]
        up = ((e.get("start") or {}).get("driver") or {}).get("agent") if isinstance(e.get("start"), dict) else None
        if up in seen:
            bad.append(f"{at}.start.driver.agent: {up} is another entry's")
        seen.add(up)
        if isinstance(orig.get("models"), list) and isinstance(e.get("models"), list):
            bad += [f"{at}.models: {m} is not one of setups.original.models" for m in e["models"] if m not in orig["models"]]
    return bad


STEP = ("copy", "write", "run", "collect", "seconds", "network", "keep_processes", "capture", "in_place")


def step_problems(step, *, collect: bool, fresh: bool = True) -> List[str]:
    """Validate a preparation, solve or verification step in a unit container."""
    if not isinstance(step, dict):
        return ["a step: {copy?, write?, run, collect?, seconds?, network?, keep_processes?}"]
    bad = [f"{k}: not a field ({', '.join(STEP)})" for k in step
           if k not in STEP or (k in ("collect", "keep_processes", "capture", "in_place") and not collect)
           or (k in ("capture", "in_place") and not fresh)]
    run = step.get("run")
    if not isinstance(run, list) or not run or not all(isinstance(w, str) and w for w in run):
        bad.append("run: the command, a list of words")
    copy = step.get("copy") or {}
    if not isinstance(copy, dict) or not all(isinstance(d, str) and d.startswith("/") for d in copy.values()):
        bad.append("copy: {path in the upstream: absolute path inside}")
    write = step.get("write") or {}
    if not isinstance(write, dict) or not all(isinstance(d, str) and d.startswith("/") and isinstance(t, str)
                                              for d, t in write.items()):
        bad.append("write: {absolute path inside: the file's text}")
    if "collect" in step and not (isinstance(step["collect"], str) and step["collect"].startswith("/")):
        bad.append("collect: an absolute path inside")
    if "seconds" in step and (not isinstance(step["seconds"], (int, float)) or step["seconds"] <= 0):
        bad.append("seconds: a positive number")
    if "network" in step and not isinstance(step["network"], bool):
        bad.append("network: true or false")
    if "keep_processes" in step and not isinstance(step["keep_processes"], bool):
        bad.append("keep_processes: true or false")
    if "capture" in step:
        capture = step["capture"]
        bad += ["capture." + p for p in step_problems(capture, collect=True, fresh=False)]
        if isinstance(capture, dict) and not capture.get("collect"):
            bad.append("capture.collect: the folder transferred to the fresh container at the same path")
        if step.get("keep_processes"):
            bad.append("keep_processes: not with a fresh check")
    if "in_place" in step:
        if "capture" not in step:
            bad.append("in_place: needs capture and a fresh check")
        bad += ["in_place." + p for p in step_problems(step["in_place"], collect=True, fresh=False)]
    return bad


def mount_problems(mount) -> List[str]:
    """Validate an own image's ``mount``: folders of the upstream, each at its own absolute path inside,
    read-only when that path ends in ``:ro``, as a compose file writes it."""
    inside = [d.removesuffix(":ro") if isinstance(d, str) else d for d in (mount.values() if isinstance(mount, dict) else ())]
    if (not isinstance(mount, dict) or not mount or len(set(inside)) != len(inside)
            or not all(isinstance(s, str) and s and not s.startswith("/") for s in mount)
            or not all(isinstance(d, str) and d.startswith("/") and d != "/" and ":" not in d for d in inside)):
        return ["mount: {path in the upstream: absolute path inside, :ro after it for read-only}, each path inside once"]
    return []


def warnings(d: dict, kind: str) -> List[str]:
    """What definition ``d`` of ``kind`` carries that no longer has an effect, each said once; never a problem."""
    if names.kind(kind) != "benchmark" or not isinstance(d, dict):
        return []
    versions_ = d.get("versions")
    blocks = [d] + [b for b in (versions_.values() if isinstance(versions_, dict) else ()) if isinstance(b, dict)]
    return [f"{k}: no longer has an effect; remove it" for k in RETIRED if any(k in b for b in blocks)]


def problems(d: dict, kind: str) -> List[str]:
    """What is wrong with definition ``d`` of ``kind``; empty when it may be offered."""
    kind = names.kind(kind)
    d = names.definition(d)
    if kind not in KINDS:
        return [f"{kind!r} is not a kind of definition"]
    if not isinstance(d, dict):
        return ["a JSON object"]
    if "versions" in d:
        return _versioned(d, kind)
    bad = []
    if d.get("schema") != KINDS[kind]["schema"]:
        bad.append(f"schema: {KINDS[kind]['schema']}")
    if not _KEY.match(str(d.get("key", ""))):
        bad.append("key: lower case letters, digits and dashes")
    elif kind != "benchmark" and d.get("key") in CONTROLS:
        bad.append(f"key: {d['key']} is the word for a benchmark's control")
    elif kind != "benchmark" and d.get("key") in SETUPS:
        bad.append(f"key: {d['key']} is the word for a benchmark's setup")
    for f in ("label", "summary"):
        if not isinstance(d.get(f), str) or not d[f].strip():
            bad.append(f"{f}: say it")
    if "example" in d and (kind == "benchmark" or not isinstance(d["example"], bool)):
        bad.append("example: true or false, an agent's or a Module's")
    if "company" in d and (kind != "agent" or not isinstance(d["company"], str) or not d["company"].strip()):
        bad.append("company: nonempty text on an agent definition")
    bad += _upstream(d.get("upstream"))
    bad += _was(d.get("was"), versions(d))
    if kind == "benchmark":
        if d.get("family") not in FAMILIES:
            bad.append(f"family: one of {FAMILIES}")
        needs = d.get("needs")
        bad += _ports("needs", needs, d.get("family"))
        if needs == [] and "original" not in (d.get("setups") or {}):
            bad.append("needs: at least one port, or an original setup to run as")
        bad += _host(d)
        bad += _files(d)
        bad += _bench_options(d)
        ao = d.get("agent_options")
        if ao is not None and not (isinstance(ao, dict) and all(_OPTION.match(str(n)) and isinstance(v, str) and _OPTION_VALUE.match(v)
                                                                for n, v in ao.items())):
            bad.append("agent_options: {an agent option's name: the value every agent that has it runs with}")
        drv = d.get("driver") or {}
        bad += _command("driver.command", drv.get("command") if isinstance(drv, dict) else None, {"here", "install"})
        if isinstance(drv, dict):
            if "install" in drv:
                bad += _install(dict(driver_install(d), install=drv["install"]), "driver.install")
            elif any("{install}" in w for w in drv.get("command") or [] if isinstance(w, str)):
                bad.append("driver.command: {install} names driver.install, which is not set")
            if "preflight" in drv and not isinstance(drv["preflight"], bool):
                bad.append("driver.preflight: true or false - whether the driver captures synthetic upstream requests")
            if "participant" in drv and not isinstance(drv["participant"], bool):
                bad.append("driver.participant: true or false - whether setup is told the participant's kind")
            if "unit_end" in drv and not isinstance(drv["unit_end"], bool):
                bad.append("driver.unit_end: true or false - whether the driver is told each unit's end")
            if "describe" in drv and not isinstance(drv["describe"], bool):
                bad.append("driver.describe: true or false - whether the driver answers describe")
            if "questions" in drv and (not isinstance(drv["questions"], bool) or not drv.get("describe")):
                bad.append("driver.questions: true or false, with describe: questions selectable within each unit")
            if "list_command" in drv:
                # a listing's start: the standard library and the dataset's files, never the driver's install
                bad += _command("driver.list_command", drv["list_command"], {"here"})
            if "task_given" in drv and not isinstance(drv["task_given"], bool):
                bad.append("driver.task_given: true or false - whether the driver is told when the agent is given its task")
            if "deadline" in drv and not isinstance(drv["deadline"], bool):
                bad.append("driver.deadline: true or false - whether each request is told when its reply stops being waited for")
        bad += _mcp_servers(d.get("mcp_servers"), isinstance(drv, dict) and "install" in drv)
        ds = d.get("datasets")
        if not isinstance(ds, list) or not ds:
            bad.append("datasets: at least one")
        else:
            ids = set()
            for i, x in enumerate(ds):
                w = f"datasets[{i}]"
                if not isinstance(x, dict):
                    bad.append(f"{w}: an object")
                    continue
                if not _ID.match(str(x.get("id", ""))) or x.get("id") in ids:
                    bad.append(f"{w}.id: a unique plain name")
                ids.add(x.get("id"))
                if x.get("path") is not None and x.get("url") is not None:
                    bad.append(f"{w}: path (in the upstream) or url (downloaded), not both")
                if x.get("path") is not None:
                    if not _RELATIVE.match(str(x["path"])):
                        bad.append(f"{w}.path: a relative path")
                if x.get("url") is not None and not _HTTPS.match(str(x["url"])):
                    bad.append(f"{w}.url: an https address, pinned (a fixed revision, not main)")
                if (x.get("path") is not None or x.get("url") is not None) and not _SHA256.match(str(x.get("sha256", ""))):
                    bad.append(f"{w}.sha256: the file's digest")
                if not isinstance(x.get("units"), int) or x["units"] < 1:
                    bad.append(f"{w}.units: how many units it holds")
            # a list cut from another of the benchmark's lists, which holds every unit it holds: the pages draw it as
            # that dataset's own task set. One level: the list it names is cut from none
            by_id = {x.get("id"): x for x in ds if isinstance(x, dict)}
            for i, x in enumerate(ds):
                if not isinstance(x, dict) or "subset_of" not in x:
                    continue
                whole = by_id.get(x["subset_of"]) if isinstance(x["subset_of"], str) else None
                if whole is None or whole is x:
                    bad.append(f"datasets[{i}].subset_of: the id of another of its datasets, the list this one is cut from")
                elif "subset_of" in whole:
                    bad.append(f"datasets[{i}].subset_of: {x['subset_of']} is cut from another list; name one cut from none")
                elif isinstance(x.get("units"), int) and isinstance(whole.get("units"), int) and x["units"] > whole["units"]:
                    bad.append(f"datasets[{i}].subset_of: it holds more units than {x['subset_of']}")
        u = d.get("units") or {}
        if not (isinstance(u.get("noun"), str) and isinstance(u.get("nouns"), str)):
            bad.append("units: {noun, nouns}")
        if "redistribute" in u and not isinstance(u["redistribute"], bool):
            bad.append("units.redistribute: false when the data may not be redistributed")
        if "public_ids" in u:
            if not (isinstance(u["public_ids"], str) and _RELATIVE.match(u["public_ids"])):
                bad.append("units.public_ids: the path in the upstream repository where it publishes the task ids")
            elif u.get("redistribute") is not False or not (d.get("upstream") or {}).get("repository"):
                bad.append("units.public_ids: only with units.redistribute: false and an upstream repository")
        cats = u.get("categories", {})
        if not isinstance(cats, dict) or not all(
                isinstance(c, dict) and set(c) <= {"label", "names"} and isinstance(c.get("label", ""), str)
                and isinstance(c.get("names", {}), dict) and all(isinstance(v, str) and v for v in c.get("names", {}).values())
                for c in cats.values()):
            bad.append("units.categories: {FIELD: {label, names: {VALUE: name}}}, how a listing's categories read")
        lim = d.get("limits")
        if lim is not None:
            if not isinstance(lim, dict):
                bad.append("limits: an object")
            else:
                for f in ("turn_seconds", "turns", "setup_seconds", "score_seconds", "call_seconds"):
                    v = lim.get(f)
                    if v is not None and (isinstance(v, bool) or not isinstance(v, int) or not 1 <= v <= 100000):
                        bad.append(f"limits.{f}: a whole number from 1")
                r = lim.get("retries")
                if r is not None and (isinstance(r, bool) or not isinstance(r, int) or not 0 <= r <= MAX_RETRIES):
                    bad.append(f"limits.retries: the upstream's own retries of a failed unit, a whole number from 0 to {MAX_RETRIES}")
                cuts = lim.get("scored_cuts")
                if cuts is not None and (not isinstance(cuts, list) or not cuts or len(set(map(str, cuts))) != len(cuts)
                                         or any(c not in CUTS for c in cuts)):
                    bad.append(f"limits.scored_cuts: the cuts after which an agent's unit is still scored, each once, of {CUTS}")
                a = lim.get("attempts")
                if a is not None and (not isinstance(a, str) or not a.strip()):
                    bad.append("limits.attempts: how the upstream tells one attempt of a unit from another (its seed per trial), "
                               "in a sentence - the driver is then sent attempt with setup, turn and answer")
        if "gated" in d and not isinstance(d["gated"], bool):
            bad.append("gated: true for a benchmark whose tasks are gated, so no provider's words about them are kept")
        s = d.get("score") or {}
        if s.get("kind") not in SCORES or not s.get("says"):
            bad.append(f"score: {{kind: one of {SCORES}, says}}")
        if "runs_code" in s and not isinstance(s["runs_code"], bool):
            bad.append("score.runs_code: true or false")
        if "kit_version" in d and (isinstance(d["kit_version"], bool) or not isinstance(d["kit_version"], int) or d["kit_version"] < 1):
            bad.append("kit_version: a kit's version, a whole number from 1")
        bad += _skills(d)
        j = s.get("judge")
        if j is not None and not _judge(j):
            bad.append("score.judge: {model: the official judge, as the provider names it; says: what it is asked}")
        elif j is not None and not isinstance(j.get("retired", False), bool):
            bad.append("score.judge.retired: true when the official judge can no longer be called")
        bad += _served_as("score.judge", j)
        x = s.get("experiment_judge")
        if x is not None and (j is not None or not isinstance(x, dict) or not x.get("label") or not x.get("says")
                              or not _MODEL_NAME.match(str(x.get("model", "")))):
            bad.append("score.experiment_judge: {label, model: the one its source used, says}, on a benchmark with no official judge")
        for i, x in enumerate(ds if isinstance(ds, list) else []):
            if isinstance(x, dict) and "judge" in x:
                if j is None or not _judge(x["judge"]):
                    bad.append(f"datasets[{i}].judge: {{model, says}}, this dataset's official judge, on a benchmark with a score.judge")
                else:
                    bad += _served_as(f"datasets[{i}].judge", x["judge"])
        sim = d.get("simulator")
        if sim is not None:
            if not isinstance(sim, dict) or not _MODEL_NAME.match(str(sim.get("model", ""))) or not sim.get("says"):
                bad.append("simulator: {model: the official simulated user's model, as the provider names it; says: whom it plays}")
            elif not {"agent.conversation/v1", "agent.computer/v1"}.intersection(needs if isinstance(needs, list) else []):
                bad.append("simulator: only a benchmark that needs agent.conversation/v1 or agent.computer/v1 has a user to simulate")
            elif "agent.conversation/v1" not in needs and not (d.get("driver") or {}).get("task_given"):
                bad.append("simulator: a desktop benchmark needs driver.task_given to receive its route")
            elif "datasets" in sim and (not isinstance(sim["datasets"], list) or not sim["datasets"]
                                       or not all(isinstance(x, str) for x in sim["datasets"]) or len(set(sim["datasets"])) < len(sim["datasets"])
                                       or not set(sim["datasets"]) <= {
                    x.get("id") for x in (ds if isinstance(ds, list) else []) if isinstance(x, dict)}):
                bad.append("simulator.datasets: the ids of the datasets whose user it plays, each once; omitted, every dataset's")
            bad += _served_as("simulator", sim)
        bad += _controls(d.get("controls"))
        bad += _leaderboard(d)
        bad += _setups(d.get("setups"))
        bad += _own_agents(d)
        bad += _environments(d.get("environments"), d.get("_here"))
        envs = d.get("environments") if isinstance(d.get("environments"), dict) else {}
        if d.get("family") == "module":
            bad += [f"environments.{n}.image: an own image holds an agent's work; a Module benchmark has none"
                    for n, e in envs.items() if own_image(e)]
        for i, x in enumerate(ds if isinstance(ds, list) else []):
            if isinstance(x, dict) and "environment" in x and x["environment"] not in envs:
                bad.append(f"datasets[{i}].environment: one of environments ({', '.join(envs) or 'none declared'})")
        if d.get("proven") is not None and not isinstance(d.get("proven"), dict):
            bad.append("proven: an object, per dataset, written by cli prove")
    elif kind == "agent" and isinstance(d.get("start"), dict) and "driver" in d["start"]:
        bad += _driver_agent(d)
    elif kind == "agent":
        if "prepare_image" in d:
            bad += _command("prepare_image", d["prepare_image"], {"here", "install", "image"})
        if "prepare" in d:
            bad += ["prepare." + p for p in step_problems(d["prepare"], collect=False)]
            if isinstance(d["prepare"], dict):
                bad += _command("prepare.run", d["prepare"].get("run"), {"here", "install"})
        st = d.get("start") if isinstance(d.get("start"), dict) else {}
        if "acp" not in st and "command" not in st:
            bad.append("start: acp, command (its own CLI), or both")
        if "acp" in st:
            bad += _command("start.acp", st["acp"], {"here", "install"})
        if "resume" in st and "command" not in st:
            bad.append("start.resume: a later prompt to the session of start.command, which it has not")
        for k in ("command", "resume") if "command" in st else ():
            if k in st:
                bad += _command(f"start.{k}", st[k], CLI_SLOTS)
                if not any("{prompt}" in w for w in st.get(k) or [] if isinstance(w, str)):
                    bad.append(f"start.{k}: carries {{prompt}}")
        if "way" in (d.get("options") or {}) and (not both_ways(st) or d["options"]["way"] != _way_option()):
            bad.append("options.way: Nullius's own, for an agent whose start names both acp and command")
        only = d.get("only_for")
        if only is not None and (not isinstance(only, list) or not only or len(set(map(str, only))) != len(only)
                                 or not all(isinstance(k, str) and _KEY.match(k) for k in only)):
            bad.append("only_for: the keys of the benchmarks it is the reference agent of, each once")
        bad += _lacks(d)
        bad += _proven(d)
        bad += _install(d)
        bad += _env(d.get("env"))
        bad += _model(d.get("model") or {}, d.get("_here"))
        bad += _options(d)
        bad += _caches(d)
        fid = d.get("fidelity")
        if fid is not None:
            if not isinstance(fid, dict):
                bad.append("fidelity: {command: the agent's own non-interactive command, carrying {prompt}}")
            else:
                bad += _command("fidelity.command", fid.get("command"))
                if not any("{prompt}" in w for w in fid.get("command") or [] if isinstance(w, str)):
                    bad.append("fidelity.command: carries {prompt}")
    else:
        if not _KEY.match(str(d.get("kind", ""))):
            bad.append("kind: what kind of Module (memory, ...)")
        bad += _command("start.command", (d.get("start") if isinstance(d.get("start"), dict) else {}).get("command"), {"here", "install"})
        bad += _proven(d)
        bad += _install(d)
        bad += _env(d.get("env"))
        bad += _options(d)
        bad += _caches(d)
        if d.get("model") is not None:                 # a Module that calls a model of its own: the relay, as an agent's
            bad += _model(d["model"], d.get("_here"))
    return bad


def entry_dir(kind: str, key: str, root: Optional[str] = None) -> Optional[str]:
    """The selected entry folder, or None; a user folder wins in its entirety."""
    return storage.entry_dir(KINDS[names.kind(kind)]["dir"], key, CATALOGUE, root)


def writable_dir(kind: str, key: str, root: Optional[str] = None) -> str:
    """The user folder, copying all bundled files before an edit if needed."""
    if not _KEY.fullmatch(key):
        raise ValueError("a key is lower case letters, digits and dashes")
    return copied(kind, key, root)


def copied(kind: str, key: str, root: Optional[str] = None, bundled: Optional[str] = None) -> str:
    """The user folder of an entry, first copied from ``bundled`` if it is
    there alone. The user's proofs of the bundled entry are written into the
    copy before it takes its place."""
    kind = names.kind(kind)
    group = KINDS[kind]["dir"]
    with _lock(f"{group}/{key}"):
        source = storage.entry_dir(group, key, bundled or CATALOGUE, root)
        evidence = with_own(source, kind) if source else None
        return storage.writable_dir(group, key, bundled or CATALOGUE, root,
                                    (lambda staged: proofs.write(staged, evidence)) if evidence else None)


def _own(folder: str, kind: str) -> Optional[str]:
    """Where the user's proofs of a bundled entry are kept, apart from the
    package and the user catalogue; None for a folder outside the bundle."""
    try:
        storage.ensure_writable(folder, CATALOGUE)
    except ValueError:
        return os.path.join(paths.proofs_dir(), KINDS[names.kind(kind)]["dir"], os.path.basename(folder))
    return None


def with_own(folder: str, kind: str) -> Optional[dict]:
    """A bundled entry's evidence with the user's proofs of it, as its copy
    or a host is given it in one ``proofs.json``; None when the user has none."""
    kind = names.kind(kind)
    user, path = _own(folder, kind), definition_path(folder, kind)
    if not user or not os.path.lexists(os.path.join(user, proofs.FILE)) or not os.path.isfile(path):
        return None
    with open(path) as f:
        return proofs.combined(names.definition(json.load(f)), kind, folder, user)


class Unfit(ValueError):
    """A user copy's proofs that the bundled entry cannot take: the copy stays."""


def _held(folder: str, d: Optional[dict], kind: str) -> dict:
    """The version blocks a user copy holds as evidence of the bundled ``d``:
    its ``proofs.json``, else what its definition embeds. A bundled entry
    without a definition, ``d`` None, can take none."""
    file = os.path.join(folder, proofs.FILE)
    try:
        value = proofs.read(folder)
    except ValueError:
        value = []                               # not a document: said below
    if value is None:
        file = definition_path(folder, kind)
        try:
            with open(file) as f:
                value = proofs.document(names.definition(json.load(f)), kind)
        except (FileNotFoundError, ValueError, TypeError, AttributeError, KeyError):
            return {}                            # a definition that does not read embeds no evidence
        value["versions"] = {v: b for v, b in value["versions"].items() if b}
        if not value["versions"]:
            return {}
    if d is None:
        vs = value.get("versions") if isinstance(value, dict) else None
        bad = sorted(v for v, b in vs.items() if b and (not isinstance(b, dict) or any(b.values()))) \
            if isinstance(vs, dict) else [""]
        value = {"versions": {}}
    else:
        bad = proofs.unfit(value, d, kind)
    if bad:
        of = ", ".join(v for v in bad if v)
        raise Unfit(f"{said(kind).capitalize()} {os.path.basename(folder)}: the copy is kept. Its proofs"
                    f"{' of ' + of if of else ''} do not fit the bundled entry; remove them from {file} first.")
    return value["versions"]


def use_bundled(group: str, key: str, bundled_root: Optional[str] = None) -> None:
    """Remove the user's copy of a bundled entry, of ``bundled_root`` for a
    catalogue-only benchmark. The proofs it holds that the bundle does not
    are kept, as the user's proofs of the bundled entry, and replace the ones
    kept before of the versions it holds; ``Unfit`` before anything is
    removed when the bundled entry cannot take them."""
    kind = next((k for k, spec in KINDS.items() if spec["dir"] == group), None)
    with _lock(f"{group}/{key}"):
        bundled = kind and storage.can_restore(group, key, CATALOGUE) and entry_dir(kind, key, root=CATALOGUE)
        if bundled:
            path, d, held = definition_path(bundled, kind), None, {}
            if os.path.isfile(path):
                with open(path) as f:
                    d = names.definition(json.load(f))
            for directory in (storage.LEGACY if group == "modules" else (group,)):
                folder = os.path.join(paths.catalogue_dir(), directory, key)
                if os.path.isdir(folder):
                    held.update(_held(folder, d, kind))
            if held:
                shipped = (proofs.read(bundled) or proofs.document(d, kind))["versions"]
                user = _own(bundled, kind)
                was = proofs.own(d, kind, user) or dict(proofs.document(d, kind), versions={})
                mine = {v: b for v, b in held.items() if b != shipped.get(v)}
                if mine or set(held) & set(was["versions"]):
                    kept = {v: b for v, b in was["versions"].items() if v not in held}
                    proofs.write_own(user, dict(was, versions={**kept, **mine}), d, kind)
        mark = _removal(group, key)
        os.makedirs(os.path.dirname(mark), exist_ok=True)
        ondisk.write_whole(mark, uuid.uuid4().hex)
        storage.use_bundled(group, key, bundled_root or CATALOGUE)


def _removal(group: str, key: str) -> str:
    return os.path.join(paths.cache_dir(), "removed", group, key)


def removed(group: str, key: str) -> str:
    """The mark of the last ``use_bundled`` of an entry, "" before any: a copy made
    since is another entry, though its path, key and schema are the same."""
    try:
        with open(_removal(group, key), encoding="utf-8") as f:
            return f.read()
    except OSError:
        return ""


def read_document(path: str, kind: str) -> dict:
    """An authored definition with sibling evidence, before semantic checks."""
    with open(path) as f:
        d = names.definition(json.load(f))
    folder = os.path.dirname(path)
    return proofs.attach(d, names.kind(kind), folder, _own(folder, kind))


def _read(path: str, kind: str, key: str) -> Tuple[Optional[dict], List[str]]:
    mark = removed(KINDS[kind]["dir"], key)      # before the definition: a copy made since is not taken for this one
    try:
        d = read_document(path, kind)
        if kind == "benchmark":
            d = _with_agents(d, os.path.dirname(path))
    except (OSError, ValueError, TypeError, AttributeError) as e:
        return None, [f"{said(kind)} {key}: {e}"]
    try:
        found = problems(dict(d, _here=os.path.dirname(path)) if isinstance(d, dict) else d, kind)
    except Exception as e:                       # a field of the wrong type the checks do not expect: left out, said
        found = [f"malformed ({type(e).__name__}: {e}); a field holds a value of the wrong type"]
    bad = [f"{said(kind)} {key}: {p}" for p in found]
    if isinstance(d, dict) and d.get("key") != key:
        bad.append(f"{said(kind)} {key}: key {d.get('key')!r} is not its folder's name")
    if kind == "agent" and isinstance(d, dict) and isinstance(d.get("start"), dict) and "driver" in d["start"]:
        bad.append(f"{said(kind)} {key}: start.driver: only an entry of a benchmark's {AGENTS_FILE}")
    if bad:
        return None, bad
    notes = warnings(d, kind)
    d = dict(d, _here=os.path.dirname(path), _kind=kind, _removed=mark)
    if notes:                                    # carried by each of its versions: ``nullius standard check`` says them once
        d["_warnings"] = [f"{said(kind)} {key}: {p}" for p in notes]
    if kind == "benchmark":
        d["_origin"] = _entry_origin(os.path.dirname(path))
    if kind == "agent":                          # where it comes from: the user's catalogue, or the bundle
        user = os.path.realpath(paths.catalogue_dir())
        d["from"] = "yours" if os.path.realpath(path).startswith(user + os.sep) else "bundled"
    return d, []


def _entry_origin(folder: str) -> str:
    """The origin a benchmark's catalogue entry says; official without one that reads."""
    try:
        with open(os.path.join(folder, catalog.ENTRY)) as f:
            origin = catalog.origin_of(json.load(f))
    except (OSError, ValueError, AttributeError):
        return "official"
    return origin if origin in catalog.ORIGINS else "official"


def load(kind: str, root: Optional[str] = None, every: bool = False) -> Tuple[List[dict], List[str]]:
    """Every definition of ``kind``, in folder order, and errors in those left out.
    With no root the user catalogue overlays the bundle, by whole folder;
    an explicit root reads that tree alone. An invalid override never falls
    back to the bundled definition.
    A loaded definition carries ``_here``, its folder, and ``_kind``, and is
    resolved (:func:`resolve`) to its default version, or, with ``every``, to
    each of its versions in turn - a benchmark as an agent or a Module."""
    kind = names.kind(kind)
    return _read_once(("load", kind, os.fspath(root) if root is not None else None,
                       every, os.getcwd(), CATALOGUE, paths.catalogue_dir(), paths.proofs_dir()),
                      lambda: _load(kind, root, every))


def _load(kind: str, root: Optional[str], every: bool) -> Tuple[List[dict], List[str]]:
    name = KINDS[kind]["file"]
    selected = storage.folders(KINDS[names.kind(kind)]["dir"], CATALOGUE, root)
    out, bad = [], []
    for n, folder in selected.items():
        path = definition_path(folder, kind)
        if not os.path.isfile(path):
            if kind != "benchmark":  # a Harbor-only benchmark needs no standard definition
                bad.append(f"{said(kind)} {n}: missing {name}")
            continue
        d, why = _read(path, kind, n)
        bad += why
        if d:
            out += [resolve(d, v) for v in versions(d)] if every else [resolve(d)]
    return out, bad


def refused(kind: str, ref: str, root: Optional[str] = None) -> List[str]:
    """Why the entry ``ref`` names is left out: :func:`load`'s errors about it. [] when it is not there, or loads."""
    start = f"{said(kind)} {split(ref)[0]}: "
    return [why for why in load(kind, root, every=True)[1] if why.startswith(start)]


def get(kind: str, ref: str, root: Optional[str] = None) -> Optional[dict]:
    """One definition by ``key`` (its default version) or ``key@version``, resolved."""
    kind = names.kind(kind)
    key, version = split(ref)
    if not _KEY.match(key or ""):
        return None
    folder = entry_dir(kind, key, root)
    if folder is None:
        return None
    path = definition_path(folder, kind)
    if not os.path.isfile(path):
        return None
    d, _ = _read(path, kind, key)
    return None if d is None else resolve(d, version)


def kits() -> List[dict]:
    """The conformance kits: benchmarks kept in this package, one per port."""
    return _read_once(("kits", KITS, CATALOGUE, paths.catalogue_dir(), paths.proofs_dir()), _kits)


def _kits() -> List[dict]:
    out = []
    for n in sorted(os.listdir(KITS)):
        path = os.path.join(KITS, n, "standard.json")
        if os.path.isfile(path):
            d, bad = _read(path, "benchmark", n)
            if bad:
                raise ValueError("; ".join(bad))
            out.append(d)
    return out


def kit(port: str) -> Optional[dict]:
    name = (ports.PORTS.get(names.port(port)) or {}).get("kit")
    if not name:
        return None
    return _read_once(("kit", name, KITS, CATALOGUE, paths.catalogue_dir(), paths.proofs_dir()),
                      lambda: next((k for k in kits() if k["key"] == name), None))


# Every kit is at version 1 and stays there: a stronger check scores the bundled
# entries again instead. Each proof records the version it passed. A proof on an
# older kit stays a proof, but it is said to be one, so a re-run can be asked for.
def kit_version(k: Optional[dict]) -> int:
    """A kit's version; 1 for a kit that does not say."""
    return int((k or {}).get("kit_version") or 1)


def proof_kit(record: Optional[dict]) -> int:
    """The kit version a ``proven`` record passed; 1 if the record names none."""
    return int((record or {}).get("kit_version") or 1)


def on_current_kit(port: str, record: Optional[dict]) -> bool:
    """Whether ``record``, a proof of ``port``, was made on its kit's current version."""
    return proof_kit(record) >= kit_version(kit(port))


def older_kit(port: str, record: Optional[dict]) -> Optional[str]:
    """``scored on kit v1; kit v2 is current`` for a score on an older kit, else None."""
    if not record or on_current_kit(port, record):
        return None
    return f"scored on kit v{proof_kit(record)}; kit v{kit_version(kit(port))} is current"


def kit_result(d: dict, port: str) -> Optional[dict]:
    """``d``'s last score on ``port``'s kit, a record with ``ok``: its ``proven`` one, or the failed one kept under
    ``proven.failed``; None for a kit it has not run. A score never decides what it can run (``match.fit``)."""
    proven = d.get("proven") or {}
    if isinstance(proven.get(port), dict):
        return dict(proven[port], ok=True)
    failed = proven.get("failed") if isinstance(proven.get("failed"), dict) else {}
    return dict(failed[port], ok=False) if isinstance(failed.get(port), dict) else None


def recheck(d: dict, port: str, record: Optional[dict]) -> Optional[str]:
    """Why ``record``, ``d``'s score on ``port``'s kit, is worth running again: made on another version of it,
    through another ACP adapter, or on an older kit; None when it is current."""
    if not record:
        return None
    version, adapter, on = str((d.get("upstream") or {}).get("version") or ""), through(d).get("adapter"), str(record.get("version") or "")
    if on and version and on != version:
        return f"scored on version {on}, not {version}"
    if adapter and record.get("adapter", adapter) != adapter:
        return f"scored through its ACP adapter {record['adapter']}, not {adapter}"
    return older_kit(port, record)


# A kit's checks are of two sorts. Its **basic** checks are the port itself:
# the port is proven when every one passes. Its **skills** (``skills``: id ->
# what it shows, in plain words) are harder uses of the same contract - an
# agent that misses one still has the port, and its proof says which skills
# it showed; a benchmark that relies on one says so (``needs_skills``). A
# check a kit does not name a skill is basic, so a kit without ``skills``
# is every check basic.
def skills_of(k: Optional[dict]) -> dict:
    """A kit's skills, {id: what it shows}; empty for a kit without."""
    s = (k or {}).get("skills")
    return dict(s) if isinstance(s, dict) else {}


def port_skills(port: str) -> dict:
    """The skills of ``port``'s kit, {id: what it shows}."""
    return skills_of(kit(port))


def skills_shown(port: str, record: Optional[dict]) -> List[str]:
    """The skills of ``port`` that ``record``, its proof, showed. A proof that records no skills showed every skill of the current kit; on an older kit, none."""
    if not record:
        return []
    if isinstance(record.get("skills"), dict):
        return [s for s, r in record["skills"].items() if isinstance(r, dict) and r.get("ok")]
    return list(port_skills(port)) if on_current_kit(port, record) else []


def _served_as(w: str, spec) -> List[str]:
    """An official judge's or simulated user's ``served_as``: {provider: the name that provider serves it as}."""
    sa = spec.get("served_as") if isinstance(spec, dict) else None
    if sa is None:
        return []
    from nullius.providers import PROVIDERS
    if not isinstance(sa, dict) or not sa or any(p not in PROVIDERS or not _MODEL_NAME.match(str(m))
                                                  for p, m in sa.items()):
        return [f"{w}.served_as: {{provider: the name it serves the model as}}"]
    return []


def _skills(d: dict) -> List[str]:
    """A kit's ``basic`` and ``skills``, a benchmark's ``needs_skills``."""
    bad = []
    basic, skills = d.get("basic"), d.get("skills")
    if basic is not None and (not isinstance(basic, list) or not all(isinstance(x, str) and _ID.match(x) for x in basic)):
        bad.append("basic: a list of the kit's check ids that are the port itself")
    if skills is not None:
        if not isinstance(skills, dict) or not all(_ID.match(str(k)) and isinstance(v, str) and v.strip() for k, v in skills.items()):
            bad.append("skills: {check id: what the skill shows, in plain words}")
        elif isinstance(basic, list) and set(basic) & set(skills):
            bad.append(f"skills: {', '.join(sorted(set(basic) & set(skills)))} cannot be a basic check and a skill")
    want = d.get("needs_skills")
    if want is None:
        return bad
    if not isinstance(want, dict):
        return bad + ["needs_skills: {port: [skill ids of its kit]}"]
    for p, ids in want.items():
        w = f"needs_skills.{p}"
        if p not in (d.get("needs") or []):
            bad.append(f"{w}: a port the benchmark needs")
        elif not isinstance(ids, list) or not ids or not all(isinstance(x, str) for x in ids):
            bad.append(f"{w}: a list of skill ids")
        else:
            have = port_skills(p)
            bad += [f"{w}: {x!r} is not a skill of its kit ({', '.join(have) or 'it has none'})" for x in ids if x not in have]
    return bad


def said(kind: str) -> str:
    """A kind as a message names it."""
    return "Module" if kind == "module" else kind


def definition_path(folder: str, kind: str) -> str:
    kind = names.kind(kind)
    path = os.path.join(folder, KINDS[kind]["file"])
    legacy = os.path.join(folder, "feature.json")
    return legacy if kind == "module" and not os.path.exists(path) and os.path.isfile(legacy) else path


def path_of(d: dict) -> str:
    return definition_path(d["_here"], d["_kind"])


def _slot(folder: str) -> Optional[str]:
    """``group/key`` for an entry folder of the bundled or the user catalogue."""
    parent, key = os.path.split(os.path.realpath(folder))
    base, group = os.path.split(parent)
    group = "modules" if group in storage.LEGACY else group
    if group in {spec["dir"] for spec in KINDS.values()} and base in {os.path.realpath(r) for r in storage.roots(CATALOGUE)}:
        return f"{group}/{key}"
    return None


@contextlib.contextmanager
def _lock(name: str):
    where = os.path.join(paths.cache_dir(), "locks")
    os.makedirs(where, exist_ok=True)
    with ondisk.locked(os.path.join(where, hashlib.sha256(name.encode()).hexdigest()[:24])):
        yield


def _locked(path: str):
    """One writer of an entry at a time, across processes: of its definition,
    its proofs, its copy and the copy's removal. A catalogue entry is one
    whichever folder holds it; any other is its file."""
    return _lock(_slot(os.path.dirname(path)) or os.path.realpath(path))


def save(d: dict, change: Optional[Callable[[dict], None]] = None) -> None:
    """Write only generated evidence to the entry's sibling ``proofs.json``;
    a bundled entry's to the user's proofs of it, its version alone.

    ``change``: what the run decided, applied to the definition as it is on
    disk now, under a lock - not to the copy loaded when a long run started,
    which would put back what another proof or the user wrote meanwhile. It
    is given the dict holding ``proven`` (a version's own, for a version) and
    changes it in place; ``d`` then holds the result too. Without it, save the
    caller's evidence for its version. Authored fields are never written,
    including legacy embedded evidence; the sibling then supersedes that
    evidence, and an ``offers`` stored there before is dropped (:func:`offers_of`
    says what it offers). A deleted or replaced definition is refused.
    An agent's CLI (:func:`by_way`) changes and keeps its own, ``proven.cli``."""
    user = _own(d["_here"], d["_kind"])           # explicit fixture roots remain local
    path = path_of(d)
    with _locked(path):
        current = read_document(path, d["_kind"])
        selected = user and entry_dir(d["_kind"], d["key"])    # a copy made since hides the bundled entry
        if (not isinstance(current, dict) or current.get("key") != d["key"] or current.get("schema") != KINDS[d["_kind"]]["schema"]
                or (selected and os.path.realpath(selected) != os.path.realpath(d["_here"]))
                or (not user and removed(KINDS[d["_kind"]]["dir"], d["key"]) != d.get("_removed", ""))):    # a copy made since reuses path, key and schema
            raise ValueError("the definition changed identity while its proof ran")
        version = d.get("_version", str((d.get("upstream") or {}).get("version") or ""))
        resolved = resolve(current, version)
        if resolved is None:
            raise ValueError("the definition no longer has the version this proof ran on")
        way, whole = d.get("_way"), resolved.get("proven") or {}
        work = {"proven": dict(whole.get(way) or {}) if way else whole}
        if change is not None:
            change(work)
        else:
            work = {"proven": d.get("proven") or {}}
        stored = work["proven"]
        if way:
            rest = {k: v for k, v in whole.items() if k != way}
            stored = dict(rest, **({way: work["proven"]} if work["proven"] else {}))
        evidence = proofs.document(current, d["_kind"])
        if user:
            evidence["versions"] = dict((proofs.own(current, d["_kind"], user) or {}).get("versions") or {})
        evidence["versions"][version] = {"proven": stored}
        if user:
            proofs.write_own(user, evidence, current, d["_kind"])
        else:
            proofs.validate(evidence, current, d["_kind"])
            proofs.write(d["_here"], evidence)
        d["proven"] = work["proven"]
