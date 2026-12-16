"""A run: a benchmark, an agent or a Module, a model - units, then a job.

The plan is units × stages. The driver names the units (``units``); each is
set up (``setup``: its workspace filled, its prompt and environment
returned), produced - the agent driven over ACP in that workspace, or the
Module driven through its port - and scored (``score``). Units run
``concurrency`` at a time, each with a driver process per worker, an agent or
Module process of its own, a home of its own, and a relay of its own.

A relay per unit, not one for the run: a shared relay is one more thing whose
failure stops every unit, and a network hop for a unit sandboxed elsewhere.
One per unit costs a few megabytes and loses only a shared rate limit - each
unit backs off on its own. Its record sits in the trial's
``.work/relay``, and the agent's calls kept whole in its ``exchanges``
(``exchanges``, unless the run is told ``off``).

Backends (``backend``). ``local``: processes on this machine, which are
not a sandbox - what an agent runs, it runs as the user (``docs/standard.md``,
"Safety"). ``docker``: the agent or the Module in a container of its own on
an internal network with the unit's relay beside it (``container``); an
own-image task may grant a public-address proxy with ``internet: true``, and
an agent whose environment declares ``network`` gets a public web proxy by default.
On docker the agent's or Module's packages are installed in the base image, on the libc and tools its container runs on.
A third, ``boat``: the agent's or Module's process alone in a Boat VM of
its own, its relay still here, reached through the VM's tunnel (``boat.Backend``);
a check or a setup on it runs on local processes.
The driver, its environment installed here, stays on this machine either
way: it owns the answers. So do a benchmark's own MCP servers
(``mcp_servers``), in the driver's environment: on the local backend the
agent starts each from it, in a container the run does, behind a door on the
unit's network (``mcp_machine``).

A unit whose environment is an **own image** (``"image": "own"``) runs in
the task's own container, whatever the backend (a control's too: nothing of
an agent runs there; an agent's needs the container backend): its setup names
the image (``image``: a folder of the upstream to build, or a reference by
digest) and, optionally, the working directory (``workdir``; the image's own
by default) and a check (``verify``) - files of the upstream copied in, a
command run, a folder of results copied out - which runs after the agent ends.
A ``capture`` step transfers its collected files into a fresh container for the
check; an optional ``in_place`` step keeps the original check beside it.
``score`` receives what it found (``verified``: {exit, timed_out, output, dir,
collected}) and reads the rest from ``dir``. The
oracle's reference solution is such a step too (its reply's ``solve``). So
the driver never needs docker, and the task's tests reach the container only
once the agent is done and nothing it started still runs there
(``container.Box``).

What a process is given of this machine's environment is a short list
(``KEEP``) - never the keys Settings holds. The relay holds the real key;
everything else gets its address and ``relay.PLACEHOLDER_KEY``.

An agent run on the local backend starts only on the caller's explicit yes
(``unsandboxed``); on either backend its permission requests are granted
(``acp.Client(grant=True)``): no one is there to answer them during a run.
The job's config records both, and the backend.
"""
from __future__ import annotations

import fcntl
import hashlib
import json
import os
import re
import shutil
import signal
import stat
import subprocess
import threading
import time
import traceback
import tempfile
from collections import Counter
from concurrent.futures import FIRST_EXCEPTION, CancelledError, ThreadPoolExecutor, wait
from contextlib import ExitStack, contextmanager
from typing import Callable, Dict, List, Optional, Tuple

from nullius import constraints as limits, paths, prices as price_list, progress, providers, settings
from nullius.redact import redact
from nullius.harbor import feed as live_feed
from nullius.standard.backends import boat, container, mcp_machine
from nullius.standard.calls import exchanges as exchange_store, ledger as ledgers, relay
from nullius.standard.contract import definitions, match
from nullius.standard.protocols import acp, cli, jsonl
from nullius.standard.requirements import hostreq, install, network_requirements
from nullius.standard.runner import job, pace as pacing, payload, sets, shard as shards
from nullius.standard.runner.retries import RETRIES, retryable

# the totals a unit's end carries onto the live board, from its trial's agent_result
FEED_TOTALS = ("n_input_tokens", "n_cache_tokens", "n_output_tokens", "cost_usd")

# The variables of this machine's environment a run's processes keep: where
# programs are, the locale, the temporary folder. Not a key among them.
KEEP = ("PATH", "LANG", "LC_ALL", "TMPDIR", "TERM", "NVM_DIR", "NODE_PATH", "SSL_CERT_FILE", "SSL_CERT_DIR")
APP = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))      # the folder holding the nullius package


def driver_path() -> str:
    """A driver's ``PYTHONPATH``: a folder whose one entry links to the ``nullius`` package, for the
    kits' drivers that import it. Not ``APP``: installed from a wheel, that is the tool's whole
    site-packages, and every package there would come before the driver's own environment's."""
    pkg = os.path.join(APP, "nullius")
    root = os.path.join(paths.cache_dir(), "driver-path", hashlib.sha256(pkg.encode()).hexdigest()[:16])
    link = os.path.join(root, "nullius")
    if os.path.realpath(link) != os.path.realpath(pkg):
        os.makedirs(root, exist_ok=True)
        # written whole beside the folder, then renamed in: drivers start in parallel, and the folder
        # on their PYTHONPATH never holds anything but the link
        part = f"{root}.{os.getpid()}.{threading.get_ident()}.part"
        os.symlink(pkg, part)
        os.replace(part, link)
    return root

TURN_SECONDS = 900
DRIVER_SECONDS = 600                  # a driver's setup, oracle and score requests, each; limits.setup_seconds for setup
IMAGE_SECONDS = 3600                  # an own image's pull or build (container.own_image)
END_SECONDS = 120                     # a driver's answer to a unit's end (driver.unit_end)
MAX_AGENT_SECONDS = 6 * 3600          # the longest a unit's own agent limit (setup's agent_seconds) may ask
MAX_TURNS = 20
# The phases of a unit whose time limit a run may set (``Run(timeouts=)``, ``cli run --timeout PHASE=SECONDS``):
# its environment's setup, its own image's pull or build, the agent's whole work on it, the check, the score
TIMEOUT_PHASES = ("setup", "image", "agent", "verify", "score")
MAX_TIMEOUT_SECONDS = 24 * 3600       # the longest any one phase may be given
BACKENDS = definitions.names.BACKENDS
_PROBED = threading.Lock()                # a run's first unit, claimed once (Run.first_probe)


HELD: dict = {}
LIVE: dict = {}
JOB_LOCK = "rerun.lock"                   # shared by an ordinary run and a re-run, including name reuse
HOLD_WAIT_SECONDS = 0.2                   # how long a start waits out a lock held for an instant before refusing


class Refused(Exception):
    """The run cannot start: the pair does not fit, or a setting is missing."""


def hold_job(job_dir: str):
    """Hold the job through validation and execution; closing the file releases it. Another caller is refused."""
    os.makedirs(os.path.join(job_dir, ".work"), exist_ok=True)
    held = open(os.path.join(job_dir, ".work", JOB_LOCK), "a")
    until = time.monotonic() + HOLD_WAIT_SECONDS    # the page's probe (rerun.running) holds it for an instant
    while True:
        try:
            fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return held
        except OSError:
            if time.monotonic() < until:
                time.sleep(0.01)
                continue
        held.close()
        raise Refused(f"another run under the job name {os.path.basename(job_dir)} is running: "
                      "start this one once it ends, or under another name")


def name_lock(name: str) -> str:
    """The file a container run holds for its job's name: by the name's hash, so no name leaves the folder."""
    return os.path.join(paths.cache_dir(), "job-names", hashlib.sha256(name.encode()).hexdigest() + ".lck")


class BenchmarkRefused(Refused):
    """This benchmark cannot run here; another benchmark may still run."""


def computer_port(bench: dict) -> bool:
    """Whether the benchmark needs the computer port."""
    return any(str(p).startswith("agent.computer/") for p in bench.get("needs") or [])


def setup_request(bench: dict, kind: str, attempt: Optional[int] = None) -> tuple:
    """What a unit's ``setup`` is sent besides the unit and its folder, and how long it may take, for a unit that
    ``kind`` runs (agent, Module, control): ``attempt`` when the benchmark tells attempts apart
    (``limits.attempts``), ``participant`` when its driver asks (``driver.participant``); the benchmark's
    ``limits.setup_seconds``, else ``DRIVER_SECONDS``, whoever runs the unit: a control's setup stages what an agent's does."""
    limits, drv = bench.get("limits") or {}, bench.get("driver") or {}
    sent = {"attempt": attempt} if attempt and limits.get("attempts") else {}
    if drv.get("participant"):
        sent["participant"] = definitions.names.wire(kind)
    return sent, limits.get("setup_seconds") or DRIVER_SECONDS


def provider_endpoint(provider: str, env=os.environ) -> tuple:
    """(base, key) of a run provider (``providers.PROVIDERS``), from its record: ``custom`` is the one at
    MODEL_API_URL, which a run's launcher fills from the run's own provider (``cli.run_env``); ``custom:ID``
    a named one, a role's (MODEL_<ID>_API_URL)."""
    kind, endpoint = providers.split(provider)
    if kind not in providers.PROVIDERS:
        raise Refused(f"provider {provider!r} is not one of {list(providers.PROVIDERS)}")
    rec = providers.record(provider, env)
    base = rec["base"]
    key = env.get(rec["key"]) or (settings.MODEL_KEY_PLACEHOLDER if kind == "custom" else "")
    if not base:
        raise Refused(f"{providers.endpoint_vars(endpoint)[0]} is not set in Settings")
    if not key:
        raise Refused(f"{rec['key']} is not set in Settings")
    if not key.isprintable() or any(ord(c) > 255 for c in key) or key != key.strip():
        # http.client refuses such a value, and quotes it whole in its error
        raise Refused(f"{rec['key']} holds a character a request header cannot carry (a line break, a space or a "
                      "byte-order mark around it, or one outside Latin-1): set it again in Settings")
    return base, key


def units_file(path: str) -> dict:
    """The units a file lists, for a run of those alone (``--units``): one
    id a line, the spaces around it dropped; a blank line, or one whose
    first mark is ``#``, is skipped. The path is opened as given, on the
    machine the run starts on. {name: the file's name, sha256: of its bytes,
    units: the ids in the file's order}. Refused when it cannot be read as
    text, lists no unit, or lists one more than once (``repeat`` runs each
    unit more than once)."""
    try:
        with open(path, "rb") as f:
            data = f.read()
    except OSError as e:
        raise Refused(f"--units {path}: cannot read it: {e.strerror or e}")
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise Refused(f"--units {path}: not UTF-8 text")
    ids = [s for s in (line.strip() for line in text.splitlines()) if s and not s.startswith("#")]
    if not ids:
        raise Refused(f"--units {path} lists no unit: one id a line (a line that starts with # is a comment)")
    counts = Counter(ids)
    twice = [u for u in counts if counts[u] > 1]
    if twice:
        raise Refused(f"--units {path} lists {', '.join(twice)} more than once: list each unit once (--attempts K runs each K times)")
    return {"name": os.path.basename(path), "sha256": hashlib.sha256(data).hexdigest(), "units": ids}


def forced_timeouts(given: Optional[dict]) -> Dict[str, float]:
    """A run's own time limits (``--timeout PHASE=SECONDS``): {phase: seconds},
    each phase one of ``TIMEOUT_PHASES``, each above zero and at most
    ``MAX_TIMEOUT_SECONDS``. Refused otherwise; none given is {}."""
    out: Dict[str, float] = {}
    for k, v in (given or {}).items():
        if k not in TIMEOUT_PHASES:
            raise Refused(f"--timeout {k}: a phase is one of {', '.join(TIMEOUT_PHASES)}")
        try:
            sec = float(v) if not isinstance(v, bool) else 0.0
        except (TypeError, ValueError):
            sec = 0.0
        if not 0 < sec <= MAX_TIMEOUT_SECONDS:
            raise Refused(f"--timeout {k}={v}: seconds above zero, at most {MAX_TIMEOUT_SECONDS}")
        out[k] = sec
    return out


def key_header(provider: str, other: dict, env=os.environ) -> str:
    """How the agent's relay sends the key: by the protocol the agent (or Module) speaks on this
    provider. Refused on a provider that serves none of them."""
    apis = (other.get("model") or {}).get("apis") or ["chat"]
    if providers.split(provider)[0] not in providers.offered(apis, env):
        raise Refused(f"{providers.label(provider, env)} does not serve what {other.get('agent') or other.get('key') or 'the agent'} speaks "
                      f"({', '.join(apis)}): choose another provider")
    return providers.PROTOCOLS[providers.protocol_for(provider, apis, env)]["auth"]


def reasoning(given, model: str) -> Dict[str, str]:
    """``--reasoning [MODEL=]LEVEL``, repeatable: by model, how much it reasons (``relay.LEVELS``, as
    OpenRouter's model list names them). Without ``MODEL=`` it is the run's model. Refused as
    ``relay.parse_reasoning`` finds it wrong."""
    out, bad = relay.parse_reasoning(given, model)
    if bad:
        raise Refused("; ".join(bad))
    return out


def served_by(given, model: str) -> Dict[str, List[str]]:
    """``--served-by [MODEL=]SLUG[,SLUG...]``, repeatable: by model, the
    serving providers that may answer it, in the order they are tried, and no
    other (OpenRouter's slugs, as a model's page gives them: ``deepinfra``,
    ``deepinfra/fp8``). Without ``MODEL=`` it is the run's model. Refused as
    ``relay.parse_served_by`` finds it wrong."""
    out, bad = relay.parse_served_by(given, model)
    if bad:
        raise Refused("--served-by: " + "; ".join(bad))
    return out


def _slug(s: str) -> str:
    return re.sub(r"[^A-Za-z0-9_.-]+", "_", s).strip("_")[:60] or "unit"


def driver_secrets(bench: dict, licences) -> dict:
    """The set secrets a benchmark's environments send to its driver (``to: driver``)."""
    out = {}
    for e in (bench.get("environments") or {}).values():
        out.update(definitions.secret_values(e, licences, "driver"))
    return out


def data_env() -> dict:
    """Where a driver's dataset downloads go: the Hugging Face endpoint
    (``settings.hf_endpoint``), in its process's environment from its start,
    so ``huggingface_hub`` reads it when first imported. Nothing for the default."""
    from nullius import settings
    endpoint = settings.hf_endpoint()
    return {"HF_ENDPOINT": endpoint} if endpoint else {}


def option_env(values: dict) -> dict:
    """A benchmark's option values as its driver reads them: ``NULLIUS_OPTION_<NAME>``."""
    return {"NULLIUS_OPTION_" + n.upper(): str(v) for n, v in (values or {}).items()}


# The endpoint refusing the run itself, not one unit: a key it rejects, a model it does not know.
REFUSALS = ("AgentAuthenticationError", "ModelNotFoundError", "ApiUsageLimitError")
REFUSED_IN_A_ROW = 3
# a unit still running when the run is stopped: Harbor's name for a trial a stopped job cut short
CANCELLED = "CancelledError"


def run_group(cmd: List[str], timeout: float, **kw) -> subprocess.CompletedProcess:
    """``subprocess.run`` for an agent's command, in a session of its own, and
    the whole group ended afterwards - on a timeout, which kills only the
    direct child, and at a normal end, where whatever it left in the
    background would keep running, still writing into the workspace while
    it is scored. Raises ``subprocess.TimeoutExpired`` as ``run`` does.
    The agent ending is what is waited for, not its output's end: a child
    left in the background holding stdout would otherwise hold the unit
    until its timeout."""
    stopped = kw.pop("stopped", None)
    streams = {}
    try:
        for name in ("stdout", "stderr"):
            if kw.get(name) == subprocess.PIPE:
                streams[name] = tempfile.TemporaryFile()
                kw[name] = streams[name]
        p = subprocess.Popen(cmd, start_new_session=True, **kw)
        deadline = time.monotonic() + timeout
        try:
            while p.poll() is None:
                if stopped is not None and stopped.is_set():
                    raise CancelledError("the run was stopped")
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise subprocess.TimeoutExpired(cmd, timeout)
                try:
                    p.wait(timeout=min(remaining, 0.1))
                except subprocess.TimeoutExpired:
                    pass
        finally:
            _kill_group(p)
            p.wait()
        output = {}
        for name, stream in streams.items():
            stream.seek(0)
            data = stream.read()
            if kw.get("text") or kw.get("universal_newlines") or kw.get("encoding"):
                data = data.decode(kw.get("encoding") or "utf-8", errors=kw.get("errors") or "strict")
            output[name] = data
        return subprocess.CompletedProcess(cmd, p.returncode, output.get("stdout"), output.get("stderr"))
    finally:
        for stream in streams.values():
            stream.close()


def _kill_group(p: subprocess.Popen) -> None:
    try:
        os.killpg(p.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        pass


def base_env(home: str, extra: Optional[dict] = None) -> dict:
    env = {k: os.environ[k] for k in KEEP if k in os.environ}
    env.setdefault("PATH", os.defpath)
    env["HOME"] = home
    env.update(extra or {})
    return env


def _render(template: str, slots: Dict[str, str]) -> str:
    for k, v in slots.items():
        template = template.replace("{" + k + "}", v)
    return template


def agent_env(agent: dict, inst: str, home: str, base_url: str, model: str, options: Optional[dict] = None) -> dict:
    """The environment of an agent - or of a Module that calls a model - and
    its config files written into its home, from its definition's ``model``
    templates; then its own ``env`` (``install.process_env``). ``options``:
    the run's value of each option (``definitions.options_of``), the slots
    ``{opt_<name>}``; an option left out is filled with its default."""
    options = definitions.options_of(agent, options)[0]
    slots = {"base_url": base_url, "base": base_url.removesuffix("/v1"), "key": relay.PLACEHOLDER_KEY, "model": model, "home": home,
             **definitions.option_slots(agent, options)}
    m = agent.get("model") or {}
    for dest, src in (m.get("files") or {}).items():
        path = _render(dest, slots)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(os.path.join(agent["_here"], src)) as f:
            text = _render(f.read(), slots)
        with open(path, "w") as f:
            f.write(text)
    env = base_env(home, {k: _render(v, slots) for k, v in (m.get("env") or {}).items()})
    env.update(install.process_env(agent, inst, home, options))
    env["PATH"] = os.pathsep.join(install.bin_dirs(inst) + [env["PATH"]])
    return env


def _own_dir(path: str) -> None:
    """``path`` as a folder this user alone owns: made 0700 when absent; when
    there already - a shared place like /dev/shm, where another user could
    have made it first, or put a link there - kept only if it is a real
    folder, this user's, open to no one else. Refused otherwise."""
    try:
        os.mkdir(path, 0o700)
    except FileExistsError:
        pass
    st = os.lstat(path)
    if not stat.S_ISDIR(st.st_mode) or st.st_uid != os.getuid() or st.st_mode & 0o077:
        raise Refused(f"{path} is not a folder of this user's alone: no licence is written there")


class Licences:
    """What a run holds of its benchmark's licences, by name: ``get(name)``
    is {kind, value} for a key or a server, {kind, path} for a file, or None.

    On this machine they are read from the benchmark's store
    (``nullius.secrets``) when asked - when a unit starts - and a file is
    used where it is kept; a data provider's token (``provider``) from that
    provider's store alone, unless ``environ`` - a headless run's own
    environment, ``standard.cli.licences`` - holds that provider's variable
    (``HF_TOKEN``), which then wins. A run on a host is handed them instead
    (``handed``): its launcher's stdin, a file written to a folder in memory
    (``/dev/shm``) that the run removes when it ends. Only the names the
    benchmark's environments declare are ever looked up, each as the kind
    it is declared."""

    def __init__(self, bench: dict, given: Optional[Dict[str, dict]] = None, environ=None):
        from nullius.secrets import PROVIDERS
        self.key = bench["key"]
        declared = definitions.secrets_of(bench)
        self.kinds = {s["name"]: s["kind"] for s in declared}
        self.providers = {s["name"]: s.get("provider") or "" for s in declared}
        self.given = given
        self.environ = {name: v for name, p in self.providers.items() if p in PROVIDERS
                        for v in [(environ or {}).get(PROVIDERS[p][1], "").strip()] if v}

    @classmethod
    def handed(cls, bench: dict, values: Dict[str, bytes], spill: str) -> "Licences":
        """The licences a host's run was sent (name -> bytes), a file among
        them written to ``spill`` (0700) as a 0600 file of its own."""
        me = cls(bench, {})
        for name, data in values.items():
            kind = me.kinds.get(name)
            if kind is None:
                continue
            if kind == "file":
                _own_dir(spill)
                p = os.path.join(spill, name)
                if os.path.lexists(p):               # ours: the folder is checked to be this user's alone
                    os.unlink(p)
                fd = os.open(p, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
                with os.fdopen(fd, "wb") as f:
                    f.write(data)
                me.given[name] = {"kind": kind, "path": p}
            else:
                me.given[name] = {"kind": kind, "value": data.decode(errors="replace").strip()}
        return me

    def get(self, name: str) -> Optional[dict]:
        kind = self.kinds.get(name)
        if kind is None:
            return None
        if self.given is not None:
            return self.given.get(name)
        if name in self.environ:
            return {"kind": kind, "value": self.environ[name]}
        from nullius import secrets
        store, kept = secrets.store_of(self.key, name, self.providers.get(name, ""))
        if kind == "file":
            p = secrets.path(store, kept)
            return {"kind": kind, "path": p} if p else None
        data = secrets.value(store, kept)
        text = data.decode(errors="replace").strip() if data else ""
        return {"kind": kind, "value": text} if text else None


TICK_SECONDS = 5.0                    # how often the live feed is told the counts of each running unit (Ticker)
PROGRESS_BYTES = 4096                 # the most of a progress file read: it holds a few small numbers
# how long an agent's turn may go on once its benchmark's own loop has ended (the progress file's ``ended``), for a
# benchmark that scores that cut (``limits.scored_cuts``); and how often a running turn's cuts are looked for
END_GRACE_SECONDS = 60.0
CUT_LOOK_SECONDS = 1.0


def progress_path(progress) -> Optional[str]:
    """The progress file a setup named (``progress``), as a path relative to its trial; None for any other value:
    not a string, absolute, or leading out of the trial."""
    if isinstance(progress, str) and progress and not os.path.isabs(progress):
        norm = os.path.normpath(progress)
        if norm != os.pardir and not norm.startswith(os.pardir + os.sep):
            return norm
    return None


def read_progress(trial: str, path: Optional[str]) -> Optional[dict]:
    """A unit's progress file (``path``, from :func:`progress_path`) as it reads now: each folder from ``trial`` on
    opened without following a link, the file read only when it is a plain one of at most PROGRESS_BYTES. None when
    it is missing, half written, or anything else."""
    if path is None:
        return None
    try:
        with ExitStack() as opened:
            flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
            parent = os.open(trial, flags)
            opened.callback(os.close, parent)
            parts = path.split(os.sep)
            # Keep each folder open. A replacement cannot redirect the next open.
            for part in parts[:-1]:
                parent = os.open(part, flags, dir_fd=parent)
                opened.callback(os.close, parent)
            fd = os.open(parts[-1], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
            opened.callback(os.close, fd)
            raw = os.read(fd, PROGRESS_BYTES + 1) if stat.S_ISREG(os.fstat(fd).st_mode) else b""
        got = json.loads(raw) if 0 < len(raw) <= PROGRESS_BYTES else None
    except (OSError, ValueError):
        return None
    return got if isinstance(got, dict) else None


class Ticker:
    """The job's one thread that tells the live feed the counts of each running unit (``trial.progress``).

    Every ``every`` seconds, for each unit it watches, it reads the unit's progress file when its setup named one
    (``progress``, a path inside the trial: ``{steps, steps_limit, ...}``) and the lines the unit's relay added to
    the record of its agent's calls since the last read. It sends an event only when a value changed: ``step`` and
    ``step_limit``; ``calls``, the calls answered, counted as a cap on them counts them, and ``calls_limit`` when the
    run has that cap; the tokens and the cost, as the unit's end gives them. A progress file that is missing, half
    written, not a plain file inside the trial or not readable gives nothing and is no error, and the last value
    read stays; a record line not yet ended is read once it is. A unit's last counts are queued as it stops
    being watched (:meth:`drop`). Its end waits at most one tick for them."""

    def __init__(self, feed, every: Optional[float] = None, on_failure=None, failure_records=()):
        self.on_failure, self.failure_records = on_failure, failure_records
        self.feed, self.every = feed, TICK_SECONDS if every is None else every
        self.units: Dict[str, dict] = {}          # by trial name: what is read of it, and what was last sent
        self.pending: List[tuple] = []
        self.lock = threading.Lock()
        self.wake = threading.Event()
        self.ended = threading.Event()
        self.thread: Optional[threading.Thread] = None

    def start(self) -> "Ticker":
        self.thread = threading.Thread(target=self._run, name="feed-ticker", daemon=True)
        self.thread.start()
        return self

    def _run(self) -> None:
        while not self.ended.is_set():
            self.wake.wait(self.every)
            self.wake.clear()
            if not self.ended.is_set():
                self.tick()

    def close(self) -> None:
        """The job's end: the thread stops, waited for one tick at most."""
        self.ended.set()
        self.wake.set()
        if self.thread is not None:
            self.thread.join(self.every)

    def watch(self, name: str, *, task: str, agent: str, trial: str, record: Optional[str] = None,
              progress=None, calls_limit: Optional[int] = None) -> None:
        """A unit to read from now on: ``record``, its relay's record of its agent's calls; ``progress``, the
        path its setup named, relative to ``trial`` (any other value is not read)."""
        path = progress_path(progress)
        with self.lock:
            self.units[name] = {"task": task, "agent": agent, "trial": trial, "record": record, "progress": path,
                                "calls_limit": calls_limit, "at": 0, "counts": None, "steps": None, "sent": None}

    def drop(self, name: str) -> None:
        """Queue a unit's last counts. Wait at most one tick for the read."""
        with self.lock:
            u = self.units.pop(name, None)
            if u is None:
                return
            done = threading.Event()
            self.pending.append((name, u, done))
        self.wake.set()
        done.wait(self.every)

    def tick(self) -> None:
        for folder in self.failure_records:
            failed = relay.fatal(folder)
            if failed and self.on_failure is not None:
                self.on_failure(failed)
        with self.lock:
            units = list(self.units.items())
            pending, self.pending = self.pending, []
        for name, u, done in pending:
            try:
                self._read(name, u)
            finally:
                done.set()
        for name, u in units:
            self._read(name, u)

    def _read(self, name: str, u: dict) -> None:
        self._steps(u)
        self._calls(u)
        self._failures(u)
        n, steps = u["counts"], u["steps"] or (None, None)
        values = {"step": steps[0], "step_limit": steps[1],
                  **({"failed_requests": u["failed_requests"], "request_error": u["request_error"]} if u.get("failed_requests") else {}),
                  **({"calls": n["calls"], "calls_limit": u["calls_limit"], "n_input_tokens": n["input"],
                      "n_cache_tokens": n["cached"], "n_output_tokens": n["output"], "cost_usd": n["cost"]} if n else {})}
        if all(v is None for v in values.values()) or values == u["sent"]:
            return
        try:
            self.feed.emit("trial.progress", name, task=u["task"], agent=u["agent"], **values)
        except Exception:                        # noqa: BLE001 - a count the board misses is no unit's error
            return
        u["sent"] = values

    def _failures(self, u: dict) -> None:
        """Every route of this unit, including its judge and simulated user."""
        if u["record"] is None:
            return
        folder = os.path.dirname(u["record"])
        failed = relay.fatal(folder)
        if failed and self.on_failure is not None:
            self.on_failure(failed)
        try:
            names = os.listdir(folder)
        except OSError:
            return
        positions = u.setdefault("error_positions", {})
        for name in sorted(names):
            if not name.endswith(".jsonl"):
                continue
            try:
                with open(os.path.join(folder, name), "rb") as f:
                    f.seek(positions.get(name, 0))
                    got = f.read()
            except OSError:
                continue
            end = got.rfind(b"\n") + 1
            positions[name] = positions.get(name, 0) + end
            for line in got[:end].splitlines():
                try:
                    c = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(c, dict) or not c.get("model") or relay._free(str(c.get("path") or "")):
                    continue
                if isinstance(c.get("status"), int) and c["status"] >= 400:
                    u["failed_requests"] = u.get("failed_requests", 0) + 1
                    # Public progress never contains provider text (it may quote a gated task).
                    role = name[:-6].split("-", 1)[-1] if "-" in name else "agent"
                    u["request_error"] = f"{role}: HTTP {c['status']}"

    @staticmethod
    def _steps(u: dict) -> None:
        """The progress file's steps and limit, when it reads as one; the values before it otherwise."""
        got = read_progress(u["trial"], u["progress"])
        whole = lambda v, least: isinstance(v, int) and not isinstance(v, bool) and v >= least
        if isinstance(got, dict) and whole(got.get("steps"), 0):
            u["steps"] = (got["steps"], got["steps_limit"] if whole(got.get("steps_limit"), 1) else None)

    @staticmethod
    def _calls(u: dict) -> None:
        """The record's lines ended since the last read, added to the unit's counts."""
        if u["record"] is None:
            return
        try:
            with open(u["record"], "rb") as f:
                f.seek(u["at"])
                got = f.read()
        except OSError:
            return
        end = got.rfind(b"\n") + 1               # a line the relay is still writing is read at the next look
        u["at"] += end
        n = u["counts"] = u["counts"] or {"calls": 0, "input": 0, "cached": 0, "output": 0, "cost": None}
        number = lambda v: isinstance(v, (int, float)) and not isinstance(v, bool)
        for line in got[:end].splitlines():
            try:
                c = json.loads(line)
            except ValueError:
                continue
            if not isinstance(c, dict) or c.get("status") != 200:
                continue
            reply = c.get("reply") if isinstance(c.get("reply"), dict) else {}
            usage = reply.get("usage") if isinstance(reply.get("usage"), dict) else {}
            for k in ("input", "cached", "output"):
                n[k] += usage[k] if number(usage.get(k)) else 0
            if number(c.get("cost_usd")):
                n["cost"] = (n["cost"] or 0) + c["cost_usd"]
            if c.get("model") and not relay._free(str(c.get("path") or "")):
                n["calls"] += 1


class CutWatch:
    """What may end an agent's turn on a unit before the agent ends it, for a benchmark that scores the cut
    (``limits.scored_cuts``, ``kinds``), looked for by a thread of its own every CUT_LOOK_SECONDS while the turn runs:
    ``calls``, the run's cap on the agent's model calls refused one (a line of its relay's ``record`` says
    ``refused: calls``); ``end``, the benchmark's own loop ended (its ``progress`` file, inside ``trial``, says
    ``ended``) END_GRACE_SECONDS before. ``event`` is set at the first of them, and ``by`` says which."""

    def __init__(self, kinds, trial: str, record: Optional[str], progress=None):
        self.kinds, self.trial, self.record, self.progress = frozenset(kinds), trial, record, progress_path(progress)
        self.event, self.done, self.lock = threading.Event(), threading.Event(), threading.Lock()
        self.by: Optional[str] = None
        self.at, self.refusal, self.ended_at = 0, False, None
        self.thread: Optional[threading.Thread] = None

    def start(self) -> "CutWatch":
        if self.kinds & {"calls", "end"}:
            self.thread = threading.Thread(target=self._run, name="cut-watch", daemon=True)
            self.thread.start()
        return self

    def stop(self) -> None:
        self.done.set()
        if self.thread is not None:
            self.thread.join(2 * CUT_LOOK_SECONDS)

    def _run(self) -> None:
        while not self.done.wait(CUT_LOOK_SECONDS):
            by = self.look()
            if by:
                self.by = by
                self.event.set()
                return

    def look(self) -> Optional[str]:
        """``calls`` or ``end`` when that cut has come, as the files read now; None otherwise."""
        if "calls" in self.kinds and self.refused():
            return self.capped()
        if "end" in self.kinds and self.loop_ended() and time.monotonic() - self.ended_at >= END_GRACE_SECONDS:
            return "end"
        return None

    def capped(self) -> str:
        """What a refusal at the run's cap cut: ``end`` when the benchmark's own loop had ended, else ``calls``."""
        return "end" if "end" in self.kinds and self.loop_ended() else "calls"

    def refused(self) -> bool:
        """Whether the run's cap on model calls has refused one of the agent's calls: the record's lines ended since
        the last look are read."""
        with self.lock:
            if self.refusal or self.record is None:
                return self.refusal
            try:
                with open(self.record, "rb") as f:
                    f.seek(self.at)
                    got = f.read()
            except OSError:
                return False
            end = got.rfind(b"\n") + 1           # a line the relay is still writing is read at the next look
            self.at += end
            for line in got[:end].splitlines():
                try:
                    c = json.loads(line)
                except ValueError:
                    continue
                if isinstance(c, dict) and c.get("refused") == "calls":
                    self.refusal = True
                    break
            return self.refusal

    def loop_ended(self) -> bool:
        """Whether the benchmark's own loop has ended, as its progress file says; ``ended_at`` keeps when that was
        first seen."""
        with self.lock:
            if self.ended_at is None:
                got = read_progress(self.trial, self.progress) or {}
                if isinstance(got.get("ended"), str) and got["ended"].strip():
                    self.ended_at = time.monotonic()
            return self.ended_at is not None

    def steps(self) -> int:
        """The steps the benchmark counted, as its progress file says now; 0 without one."""
        got = (read_progress(self.trial, self.progress) or {}).get("steps")
        return got if isinstance(got, int) and not isinstance(got, bool) and got > 0 else 0


def resolve_bench_options(bench: dict, dataset: str, given: Optional[dict] = None, setup: str = "yours",
                  which=shutil.which) -> Tuple[dict, dict]:
    """The benchmark's options for a run on ``dataset`` and what their values need; refused before anything starts."""
    vals, bad = definitions.bench_options_of(bench, dataset, given, setup)
    if bad:
        raise Refused("; ".join(bad))
    needs = definitions.option_needs(bench, vals)
    lacking = hostreq.problems(bench, needs["host"], which)
    if lacking:
        raise Refused(f"{', '.join(f'{k}={v}' for k, v in vals.items())} needs on this machine "
                      + "; ".join(f"{n} ({why})" for n, why in lacking.items())
                      + (". Install with: " + " && ".join(lines) if (lines := hostreq.install_lines(bench, list(lacking)))
                         else ". Run it on a machine that has it"))
    return vals, needs


class Run:
    call_seconds: float = relay.TIMEOUT
    timeouts: Dict[str, float] = {}           # the run's own time limits by phase (__init__)
    forced_turns: Optional[int] = None
    max_calls: Optional[int] = None           # the run's cap on a unit's agent's model calls (__init__)
    network: Optional[dict] = None            # the run's network tier (__init__); none for a stand-in of a run
    _tries: Dict[str, int] = {}               # by trial, the try a re-run by hand begins it with (``rerun``); none in a run
    exchanges: str = "off"                    # whether a unit's relay keeps its agent's calls whole (__init__: whole by default)
    exchanges_max_mb: int = exchange_store.MAX_MB
    inst: str = ""                            # where its agent or Module is installed (ready); none before, nor for a control
    def __init__(self, bench: dict, other: dict, *, model: str, provider: str, dataset: Optional[str] = None,
                 limit: Optional[int] = None, concurrency: int = 4, jobs_root: str = "jobs", name: Optional[str] = None,
                 turn_seconds: Optional[int] = None, say: Callable[[str], None] = print, env=os.environ,
                 unsandboxed: bool = False, judge_model: Optional[str] = None,
                 backend: str = "local", options: Optional[dict] = None, shard: Optional[tuple] = None, shard_by: str = "id",
                 launch: Optional[str] = None, suite: Optional[dict] = None, repeat: int = 1, retries: Optional[int] = None,
                 retry_if: Optional[Callable[[dict], bool]] = None, simulator_model: Optional[str] = None,
                 licences: Optional[Licences] = None, bench_options: Optional[dict] = None, which=shutil.which,
                 remove_images: bool = False, prices: Optional[dict] = None, max_usd: Optional[float] = None,
                 max_usd_per_unit: Optional[float] = None, prices_unreachable: Optional[str] = None,
                 units_file: Optional[dict] = None, task_set: Optional[dict] = None, start_with: Optional[dict] = None,
                 constraints: Optional[dict] = None, timeouts: Optional[dict] = None, max_turns: Optional[int] = None,
                 max_calls: Optional[int] = None, served_by: Optional[Dict[str, List[str]]] = None, boat_size: str = boat.SIZE,
                 relay_container: bool = False, exchanges: str = exchange_store.DEFAULT,
                 exchanges_max_mb: int = exchange_store.MAX_MB, reasoning: Optional[Dict[str, str]] = None,
                 judge_provider: Optional[str] = None, simulator_provider: Optional[str] = None,
                 role_env: Optional[Dict[str, dict]] = None, network: Optional[dict] = None):
        """``other``: refused only when it cannot be given a port the benchmark needs (``match.fit``); what its
        kits scored refuses nothing. ``unsandboxed``: consent to execute code as the user: required for
        local agents, and for setup checks that run code without Docker.
        ``backend``: ``local``, ``container`` (or ``docker``), which needs
        no such yes and is refused when docker is missing or not usable, or ``boat``;
        ``relay_container``: keep local task processes on the host but run each
        unit's relay in a separate container, as inside a whole-task Boat VM.
        ``boat_size``: its VMs' machine type (``boat.SIZES``), refused when the
        account cannot start it.
        ``options``: the
        agent's or Module's options set for this run, by name; the rest keep
        their defaults, and the job's config records every value.
        ``shard``: (I, N), only the units of shard I of N (``shard``), before
        ``limit``, ``shard_by`` its units' id (by hash) or place (``shard.BY``); ``launch``: the id every
        shard of one launch records.
        ``suite``: the suite run this run is a member of, kept in the job's
        config (``job.write_config``). Its listed ids the dataset no longer
        holds are said and kept there (``missing``, and the line said: ``missing_line``), never refused.
        ``units_file``: the units a file lists (:func:`units_file`): only
        those of the dataset run, in the dataset's order, before ``limit``;
        an id the dataset does not hold refuses the run before any unit
        starts. The job's config records the file's name, its sha256 and its
        units.
        ``task_set``: a task set's record (``sets.record``): its units run as
        a file's would, and the job's config keeps the record. Refused beside
        ``units_file``.
        ``start_with``: the tasks of the plan the run starts with (``run --start-with``):
        ``{"count": N}``, the plan's first N units; ``{"units_file": ...}`` or
        ``{"task_set": ..., "dataset": D}``, the plan's units the file or the set
        lists. The plan is the whole (the dataset, the file, the set, the shard and
        the limit, as without it): the job records it, its feed queues each of its
        trials, and only the start's begin, each with all its attempts; the rest
        stand planned with no attempt, for ``rerun`` to run in the job later.
        Refused before any unit starts for a start that names a unit outside the
        plan, more units than it holds, or a set of another dataset.
        ``repeat``: each unit run that many times (a conformance check run for
        confidence, ``conform``), each run a trial of its own tagged
        ``u0042r2``; once by default, tagged ``u0042``. Each is an
        attempt, counted whatever its result.
        ``retries``: how many times an attempt that ended in a failure a
        further try may mend (``retry_if``, ``retries.retryable`` unless
        given: a proof run's is ``retries.rate_limited``) runs again, after
        the others and as many at once as the concurrency; each try before
        is kept under the job's ``retried/``.
        ``simulator_model``: a benchmark whose user a model plays
        (``simulator``): this model instead of its official one.
        ``prices``: this run's own prices, by model, over the user's list
        (``nullius.prices``): what a call's cost is estimated from.
        ``max_usd_per_unit``: each unit's own spending cap, kept in the same
        ledger: its own calls and its simulated user's count toward it, its
        judge's do not. A unit that reaches it ends as ``ledger.UNIT_ERROR``,
        an agent error counted against the agent, and the run goes on.
        ``max_usd``: the run's spending cap (``ledger``): every relay of the
        job books a call before sending it, and once one does not fit no
        further call goes out and nothing more is begun. Refused when a model
        the run calls has no price.
        ``licences``: what the run holds of the benchmark's licences
        (:class:`Licences`); by default its store on this machine.
        ``bench_options``: the benchmark's own options for this run
        (``options`` in its definition: a search, a mode), the rest at their
        defaults; a value that needs an embedding model gets a relay of the
        run's own for it, one that needs something of this machine
        (``host``) is refused without it.
        ``constraints``: what the machine allows Nullius (``nullius.constraints``):
        flags on every container the run starts here (``container.cap``); the most units at a time, the driver's environment and a
        systemd scope for each process it starts here (its drivers, and its
        agents on the local backend). Before the first unit the container
        constraints are checked on the engine (where those containers run), and the scope's on systemd: on
        the local backend a cap no scope holds is refused, on the container
        backend its drivers then run without one.
        ``timeouts``: the run's own time limit for each phase of a unit, by
        name (``TIMEOUT_PHASES``), in seconds, forced over whatever the task,
        the setup, the benchmark or this module would give it. ``agent`` is
        the agent's whole work on a unit, every turn of a conversation
        included. ``max_turns``: the most agent turns in a conversation, over
        the benchmark's ``limits.turns``. ``max_calls``: the most model calls
        a unit's agent may make, the whole unit through (``relay.max_calls``):
        a unit that reaches it ends as ``relay.CALLS_ERROR``, the agent's,
        as a timeout is, and the run goes on. The job's config records all three.
        ``served_by``: by model, the serving providers that may answer it
        (:func:`served_by`), put on every request sent as that model by the
        run's relays (``relay.routing``) and recorded in the job's config.
        Refused when the provider routes no model to several (only
        ``openrouter`` does), or when it names a model the run does not call.
        ``reasoning``: by model, the reasoning put on every request sent as
        that model (:func:`reasoning`, ``relay.think``), recorded the same way;
        refused when it names a model the run does not call.
        ``exchanges``: what each unit's relay keeps of its agent's calls
        (``exchanges``): ``whole``, the request as sent and the reply as it
        arrived; ``text``, without the pictures' bytes; ``off``, the call
        record alone. ``exchanges_max_mb``: a unit's bound on it, in MB. The
        job's config records both.
        ``judge_provider``, ``simulator_provider``: the provider the judge's and the
        user simulator's routes call, by default ``provider``; its key and endpoint
        read from ``role_env`` by role, else ``env``. The job's config records each
        that is not ``provider``.
        ``network``: the run's network tier (``network_requirements.tier``), which narrows what the
        benchmark grants a unit's containers beyond the model route: every proxy the run starts lets through
        its destinations alone (``container.allow``), none for ``offline`` and ``model``, and a licence server
        is reached only with its preset; an agent that has the option runs with its web tools off
        (``network_requirements.AGENT_OPTIONS``). Refused where the unit's network is not Nullius's to hold (local
        processes, Boat, an Original setup) and, ``offline``, when a provider's endpoint is a public address.
        The job's config records it, each trial the grants it narrowed there."""
        backend = definitions.names.backend(backend)
        if backend not in BACKENDS:
            raise Refused(f"backend {backend!r} is not one of {list(BACKENDS)}")
        if "way" not in (options or {}) and match.way(bench, other) == "cli":
            options = dict(options or {}, way="cli")       # only its CLI can run it: the run takes it, the job says so
        whole, other = other, definitions.by_way(other, (options or {}).get("way"))      # as the run drives it
        if backend == "boat" and other.get("_way") == "cli" and "agent.conversation/v1" in (bench.get("needs") or []):
            raise BenchmarkRefused(f"{other['label']}'s CLI starts once a turn, and each start in a Boat VM sends it its workspace "
                          "again, over the work of its turns before: run its conversation over ACP, or on this machine or a host")
        if backend == "boat" and other.get("_kind") not in ("agent", "module"):
            # a setup or a check runs on the machine; on Boat it would run here unasked, beside the VMs
            raise Refused(f"{other['label']} runs on a machine, not in a Boat VM: run it on this machine or a host "
                          "(--backend local or container)")
        if backend == "boat" and other.get("_kind") == "agent" and computer_port(bench):
            raise BenchmarkRefused("the computer port uses a socket on this machine, which an agent in a Boat VM "
                                   "cannot reach: choose local processes or the container backend")
        if backend == "boat":
            why = boat.unusable(env=env, which=which)
            if why:
                raise Refused(f"the Boat backend cannot run here: {why}")
        if backend == "local" and other.get("_kind") == "agent" and not unsandboxed:
            raise Refused(f"{other['label']} would run commands as you: the local backend is not a sandbox. "
                          "Say so explicitly to go on (--unsandboxed), or run it in a container (--backend container).")
        try:
            self.network = network_requirements.tier((network or {}).get("tier"), (network or {}).get("allow"))
        except ValueError as e:
            raise Refused(str(e))
        if self.network:
            tier = "--network " + self.network["tier"]
            if other.get("_kind") == "upstream":              # what no backend holds first: the way out it names is one that works
                raise Refused(f"{tier}: {other['label']} runs {bench['label']}'s own scripts, whose network Nullius "
                              "does not hold: run it without --network")
            if definitions.boots_vms(bench):
                raise Refused(f"{tier}: {bench['label']} starts each unit's VM on the machine, on a network Nullius "
                              "does not hold: run it without --network")
            if backend != "container":
                raise Refused(f"{tier}: only containers are on a network Nullius holds, not local processes or Boat "
                              "VMs: run it with --backend container")
        container.allow(network_requirements.allowed(self.network))      # every proxy the run starts, as cap below
        why = match.fit(bench, other)
        if why:
            can = match.other_way(bench, whole, (options or {}).get("way"))      # a way named that cannot: the one that can
            raise Refused(f"{other['label']} cannot run {bench['label']}: " + "; ".join(why)
                          + (f"; its {can.upper()} can: --option way={can}" if can else ""))
        self.relay_container = bool(relay_container)
        if relay_container and backend != "local":
            raise Refused("a separate relay container requires the local process backend")
        if backend == "container" or relay_container:
            why = container.unusable()
            if why:
                raise Refused(f"the container backend cannot run here: {why}")
        bad = limits.problems(constraints or {})
        if bad:
            raise Refused("constraints: " + "; ".join(bad))
        self.constraints = dict(constraints or {})
        self.container_limits = limits.container(self.constraints)
        container.cap(self.constraints)          # every container the run starts on this machine, whatever the backend
        self.scope_limits: dict = {}             # what each process started here gets, once ready() checked systemd
        self.container_check = False
        if backend == "local" and other.get("_kind") == "upstream" and (bench.get("score") or {}).get("runs_code"):
            why = container.unusable()
            if why and not unsandboxed:
                raise Refused(f"{bench['label']}'s check executes generated code, but Docker is unavailable: {why}. "
                              "Make Docker usable, or explicitly allow execution as you (--unsandboxed).")
            self.container_check = not why
        if backend == "boat" and (bench.get("score") or {}).get("runs_code"):
            # the agent's code comes back from its VM to be checked here: in a throwaway container, never as you
            why = container.unusable()
            if why:
                raise Refused(f"{bench['label']}'s check executes the agent's code on this machine, in a container, "
                              f"but Docker is unavailable: {why}. Make Docker usable here, or run it with --backend container.")
            self.container_check = True
        self.bench, self.other, self.model, self.provider, self.backend = bench, other, model, provider, backend
        # A setup (definitions.setup): the upstream's own answerer, asked as one model (``asked``), the relay
        # sending another (``sent``); its units may be its own (a conversation where the paper batches questions).
        self.upstream = other.get("_kind") == "upstream"
        self.setup_driver = None
        self.asked = other.get("asked", "") if self.upstream else ""
        if self.upstream:
            self.model = other["sent"]
            self.bench = bench = dict(bench, units=other["units"])
        self.licences = licences or Licences(bench)     # where a benchmark's environments find the licences they need
        self.unsandboxed = bool(unsandboxed)
        self.image = ""
        self.options, bad = definitions.agent_options_of(
            bench, other, options, {"--network " + self.network["tier"]: network_requirements.AGENT_OPTIONS} if self.network else None)
        if bad:
            raise Refused("; ".join(bad))
        if self.options.get("way") == "acp":
            del self.options["way"]              # recorded as every ACP run before it: one Leaderboard row with them
        # each role's own provider, when the run names one that is not the agent's (or reads it from elsewhere)
        role_env = dict(role_env or {})
        asked = {r: p for r, p in (("judge", judge_provider), ("simulator", simulator_provider))
                 if p and (p != provider or r in role_env)}
        # A control (definitions.control) calls no model: its run needs a key only for the benchmark's judge.
        ds = [d for d in bench["datasets"] if dataset in (None, d["id"])]
        if not ds:
            raise BenchmarkRefused(f"{bench['label']} has no dataset {dataset!r}: {[d['id'] for d in bench['datasets']]}")
        self.ds = ds[0]
        # A benchmark whose user a model plays, on this dataset: its driver's turns ask that model the same way, on
        # <tag>-simulator. A control holds no conversation, so it never asks it.
        sim = definitions.simulator_of(bench, self.ds)
        self.simulator_model = (simulator_model or providers.official_as(sim, asked.get("simulator", provider))) if sim else None
        # A benchmark scored by a model: the dataset's official judge, or the one asked for; its calls go through the relay
        # on a route of their own (<tag>-judge), recorded beside the unit's and never counted as the agent's.
        # The official one is written as its maker spells it; the run's provider may spell it otherwise.
        # An experiment judge (``score.experiment_judge``) runs only when the run names its model.
        j = definitions.judge_of(bench, self.ds)
        # A retired one is never the default: an agent's run names another; a control's run without one sends none.
        if j and j.get("retired") and not judge_model:
            if other.get("_kind") != "control":
                raise Refused(f"{bench.get('label') or bench['key']}'s official judge, {j['model']}, is retired: name another with --judge-model")
            j = None
        self.judge_model = ((judge_model or providers.official_as(j, asked.get("judge", provider))) if j
                            else judge_model or None if (bench.get("score") or {}).get("experiment_judge") else None)
        for role, p in asked.items():
            if not getattr(self, role + "_model"):
                raise Refused(f"--{role}-provider: {bench['label']} has no {'judge' if role == 'judge' else 'user simulator'}")
        try:
            _, env_def = definitions.environment_of(bench, None, self.ds)
        except ValueError as e:
            raise BenchmarkRefused(str(e))
        if backend != "container" and other.get("_kind") == "control" and definitions.own_image(env_def):
            why = container.unusable()
            if why:
                raise BenchmarkRefused(f"each {(bench.get('units') or {}).get('noun', 'unit')} of {bench['label']} runs in its own image, "
                              f"which needs docker: {why}")
        # The benchmark's own options on this dataset; what their values need: an embedding model the driver
        # calls through a relay of the run's own (bench_relay), programs on this machine.
        # each option where it applies: a setup's own (a retriever, a top-k), or those of the benchmark's port
        self.bench_options, bad = definitions.bench_options_of(bench, self.ds["id"], bench_options,
                                                               other["key"] if self.upstream else "yours",
                                                               kind=other.get("_kind"))
        if bad:
            raise BenchmarkRefused("; ".join(bad))
        needs = definitions.option_needs(bench, self.bench_options)
        self.files = needs["files"]
        self.file_env: Dict[str, str] = {}
        for m in needs["embeddings"]:
            why = providers.embedding_problem(m, provider)
            if why:
                raise BenchmarkRefused(why)
        self.embed_model = providers.served_as(needs["embeddings"][0], provider) if needs["embeddings"] else None
        self.rerank_model = providers.served_as(needs["reranker"][0], provider) if needs["reranker"] else None
        # What a call's cost is estimated from when the provider does not say it: the user's price list
        # (nullius.prices, fetched before a capped run by ``cli run``), this run's own prices over it. Read once, here.
        self.run_prices = dict(prices or {})
        self.prices = {**price_list.table(), **self.run_prices}
        self.max_usd, self.unit_max_usd, self.ledger = None, None, None
        self.capped = False                      # whether the run's spending cap stopped it
        for flag, given, what in (("--max-usd", max_usd, "the run's spending cap"), ("--max-usd-per-unit", max_usd_per_unit, "a unit's spending cap")):
            if given is None:
                continue
            try:
                cap = float(given)
            except (TypeError, ValueError):
                cap = 0.0
            if not 0 < cap < float("inf"):
                raise Refused(f"{flag} {given!r}: {what} in USD, above zero")
            if flag == "--max-usd":
                self.max_usd = cap
            else:
                self.unit_max_usd = cap
        self.cap_dropped = None                  # why the spending cap asked for is not applied
        if self.max_usd is not None or self.unit_max_usd is not None:
            unpriced = [m for m in self.models_called() if m not in self.prices]
            if unpriced and prices_unreachable:
                # the price list could not be fetched before the run (``cli run``): no price, no cap, and the user told
                self.cap_dropped = (f"no spending cap: the price list could not be fetched, and "
                                    f"{', '.join(unpriced)} {'has' if len(unpriced) == 1 else 'have'} no price")
                self.cap_why = prices_unreachable
                self.max_usd = self.unit_max_usd = None
            elif unpriced:
                raise Refused("a spending cap needs a price for every model the run calls, and there is none for "
                              + ", ".join(unpriced) + ": nullius prices set MODEL INPUT OUTPUT, "
                              "or --price MODEL=INPUT,OUTPUT")
        on_host = needs["host"]
        if self.upstream and backend == "container":
            # its image installs what has an install; nothing else reaches its container
            imaged = hostreq.in_image(bench, on_host)
            cannot = [n for n in hostreq.requirements(bench, on_host) if n not in imaged]
            if cannot:
                raise BenchmarkRefused(f"{', '.join(f'{k}={v}' for k, v in self.bench_options.items())} needs "
                              f"{', '.join(cannot)}, which a container setup cannot provide: choose local processes")
            on_host = []
        lacking = hostreq.problems(bench, on_host, which, self.constraints.get("gpu_ids"))
        if lacking:
            raise BenchmarkRefused(f"{', '.join(f'{k}={v}' for k, v in self.bench_options.items())} needs on this machine "
                          + "; ".join(f"{n} ({why})" for n, why in lacking.items())
                          + (". Install with: " + " && ".join(lines) if (lines := hostreq.install_lines(bench, list(lacking)))
                             else ". Run it on a machine that has it"))
        self.serving = dict(served_by or {})
        if self.serving:
            bad = relay.serving_problems(self.serving)
            if bad:
                raise Refused("--served-by: " + "; ".join(bad))
            self.serving = {m: list(s) for m, s in self.serving.items()}
            # the pin goes with the name: a model called on the agent's provider and on a role's own would take it on both
            theirs = lambda r: None if r in asked else getattr(self, r + "_model")
            control = other.get("_kind") == "control"
            mine = {None if control else self.model, theirs("judge"), None if control else theirs("simulator"), self.embed_model, self.rerank_model}
            twice = sorted(m for m in self.serving if m in mine and m in {getattr(self, r + "_model") for r in asked})
            if twice:
                raise Refused(f"--served-by {', '.join(twice)}: called on the agent's provider and on a role's own, so a pin "
                              "would reach both: pin none, or give both one provider")
            own = {getattr(self, r + "_model"): p for r, p in asked.items()}
            serving = sorted({own.get(m, provider) for m in self.serving} - {"openrouter"})
            if serving:
                raise Refused(f"--served-by: {', '.join(serving)} serves each model itself, with no serving providers to choose "
                              "among; the option needs a provider that routes a model to several (openrouter)")
            # a control calls no model of its own and plays no user: only its judge and an option's models
            called = ([m for m in (self.judge_model, self.embed_model, self.rerank_model) if m] if other.get("_kind") == "control"
                      else self.models_called())
            stray = [m for m in self.serving if m not in called]
            if stray:
                raise Refused(f"--served-by names {', '.join(stray)}, which this run does not call: it calls "
                              + (", ".join(called) or "no model"))
        self.reasoning = dict(reasoning or {})
        if self.reasoning:
            bad = [f"{m}={v}" for m, v in self.reasoning.items() if v not in relay.LEVELS]
            if bad:
                raise Refused(f"--reasoning {', '.join(bad)}: the level is one of {', '.join(relay.LEVELS)}")
            called = ([m for m in (self.judge_model,) if m] if other.get("_kind") == "control" else self.models_called())
            stray = [m for m in self.reasoning if m not in called]
            if stray:
                raise Refused(f"--reasoning names {', '.join(stray)}, which this run does not call: it calls "
                              + (", ".join(called) or "no model"))
        self.bench_relay = None
        keyless = other.get("_kind") == "control" and not self.judge_model and not self.embed_model and not self.rerank_model
        self.base, self.key = (None, None) if keyless else provider_endpoint(provider, env)
        self.provider_env = env                  # where the provider's model list is asked (``known_models``)
        self.key_header = "authorization" if keyless else key_header(provider, other, env)
        # Google's header is Gemini's own API, whose calls go as the agent sent them (relay.think): a level would be kept, never sent
        spoken = [m for m in self.reasoning if m in ledgers.models(other, self.model, None, None, None)] if self.key_header == "x-goog-api-key" else []
        if spoken:
            raise Refused(f"--reasoning {', '.join(spoken)}: called in Gemini's own API, whose calls go as the agent sends them; "
                          "leave its reasoning to the agent")
        # by role, its own provider: (base, key) its relay routes call (``relay.Relay``'s upstreams), and where it is read
        self.role_providers, self.role_env, self.upstreams = {}, {}, {}
        for role, p in asked.items():
            if role == "simulator" and other.get("_kind") == "control":
                continue                         # a control plays no user: its provider is never called
            e = role_env.get(role, env)
            self.upstreams[role] = provider_endpoint(p, e)
            key_header(p, {"key": "the judge" if role == "judge" else "the user simulator", "model": {"apis": ["chat"]}}, e)
            self.role_providers[role], self.role_env[role] = p, e
        if (self.network or {}).get("tier") == "offline":
            for who, base in [(provider, self.base), *[(self.role_providers[r], b) for r, (b, _) in self.upstreams.items()]]:
                why = base and network_requirements.outside(base)
                if why:
                    raise Refused(f"--network offline: {who}'s endpoint, {why}: an offline run calls a model on this "
                                  "machine or a private network (--network model lets the relay reach a provider)")
        self.limit, self.concurrency = limit, limits.concurrency(max(1, int(concurrency)), self.constraints)
        if units_file and task_set:
            raise Refused("a run takes its units from a file or from a task set, not both")
        self.units_file = units_file
        self.task_set = task_set
        if start_with is not None:
            n = start_with.get("count", 1)
            if isinstance(n, bool) or not isinstance(n, int) or n < 1:
                raise Refused(f"--start-with {n!r}: a whole number of units, at least 1")
            if shard and shard[1] > 1:
                raise Refused("--start-with and --shard: a run started on some of its plan is run on one machine")
            given = start_with.get("task_set") and start_with.get("dataset")
            if given and given != self.ds["id"]:
                raise Refused(f"--start-with: the task set {start_with['task_set']['name']} is cut from the dataset "
                              f"{given}, and the run plans {self.ds['id']}")
        self.start_with = start_with
        if (task_set or {}).get("questions") and not (bench.get("driver") or {}).get("questions"):
            raise Refused(f"{bench['key']} does not offer the task set's question selection")
        self.repeat = max(1, int(repeat or 1))
        # not given: the upstream's own retries (limits.retries), else none
        self.retries = max(0, int((bench.get("limits") or {}).get("retries", RETRIES) if retries is None else retries))
        self.retry_if = retry_if or retryable
        # an attempt a try may follow keeps what that try needs: its own image (removed when no try follows,
        # ``release_image``), its unit's count of what it spent (``ledger.forget``), and a rate limit's end
        # (when it ended, when the provider said to call again), which its retry's pause counts from
        self._held_images: Dict[str, str] = {}
        self._counted: Dict[str, str] = {}
        self._waits: Dict[str, tuple] = {}
        # an own image this run pulled or built stays for the next run, unless the user asks it removed
        # when its last unit ends (never with a repeat): {image: how many units are using it now}
        self.keep_images = not remove_images or self.repeat > 1
        self._image_users: Dict[str, int] = {}
        self.turn_seconds = (turn_seconds or (other.get("turn_seconds") if self.upstream else None)
                             or (bench.get("limits") or {}).get("turn_seconds") or TURN_SECONDS)
        self.timeouts = forced_timeouts(timeouts)
        # the most agent turns a conversation runs; a driver whose upstream ends the conversation by its own
        # limits sets this above them (limits.turns), so that its limits, not this one, are the ones met
        if max_turns is not None and (isinstance(max_turns, bool) or not isinstance(max_turns, int) or not 1 <= max_turns <= 100000):
            raise Refused(f"--max-turns {max_turns!r}: a whole number of turns, at least 1")
        self.forced_turns = max_turns
        if max_calls is not None and (isinstance(max_calls, bool) or not isinstance(max_calls, int) or not 1 <= max_calls <= 1000000):
            raise Refused(f"--max-calls {max_calls!r}: a whole number of model calls, at least 1")
        if max_calls is not None and other.get("_kind") == "module":
            # a Module's route carries the benchmark's reader too (produce): the cap would charge its calls to the Module
            raise Refused("--max-calls caps an agent's model calls: a Module's unit route carries the benchmark's reader too")
        self.max_calls = max_calls
        if exchanges not in exchange_store.MODES:
            raise Refused(f"--exchanges {exchanges!r}: one of {', '.join(exchange_store.MODES)}")
        if isinstance(exchanges_max_mb, bool) or not isinstance(exchanges_max_mb, int) or exchanges_max_mb < 1:
            raise Refused(f"--exchanges-max-mb {exchanges_max_mb!r}: a whole number of MB, at least 1")
        self.exchanges, self.exchanges_max_mb = exchanges, exchanges_max_mb
        self.max_turns = max_turns or (bench.get("limits") or {}).get("turns") or MAX_TURNS
        self.score_seconds = (bench.get("limits") or {}).get("score_seconds") or DRIVER_SECONDS
        self.call_seconds = (bench.get("limits") or {}).get("call_seconds") or relay.TIMEOUT
        self.say = say
        stamp = time.strftime("%Y-%m-%d__%H-%M-%S")
        self.shard = tuple(shard) if shard and shard[1] > 1 else None
        if shard_by not in shards.BY:
            raise Refused(f"--shard-by {shard_by!r}: one of {', '.join(shards.BY)}")
        self.shard_by = shard_by
        self.suite = suite
        self.launch = launch or (shards.launch_id(definitions.job_word(bench), definitions.job_word(other), model)
                                 if self.shard else None)
        self.name = name or (f"{stamp}__{definitions.job_word(bench)}__{definitions.job_word(other)}"
                             + (f"__shard-{self.shard[0]}of{self.shard[1]}" if self.shard else ""))
        self.job_dir = os.path.abspath(os.path.join(jobs_root, self.name))
        # each stage said as it goes
        self.progress = progress.Reporter(self.job_dir)
        self._said = threading.Lock()
        self.boat = boat.Backend(self.name, env, size=boat_size, say=say) if backend == "boat" else None
        if self.boat is not None:
            why = boat.size_problem(self.boat.client, boat_size)
            if why:
                raise Refused(f"Boat cannot start a {boat_size} VM: {why}")
            most = self.boat.most()
            if most is not None and self.concurrency > most:
                say(f"Boat runs {most} VMs at once on this account: {most} units at a time, not {self.concurrency}")
                self.concurrency = most
        # the job page's live board (nullius/runs/live.py): written once the units are known
        self.feed: Optional[live_feed.Writer] = None
        self._ended = 0                      # units ended so far: the i of the next unit's line
        self._envs: set = set()              # environments whose build was said
        self.n_units: Optional[int] = None
        self.local = threading.local()
        self.drivers: List[jsonl.Proc] = []
        self._stopped = threading.Event()
        self._fatal_event = threading.Event()
        self.permanent_failure = None

    @property
    def cancellation(self):
        from ..protocols.cancellation import Either
        event = getattr(self, "_fatal_event", None)
        return Either(self._stopped, event) if event is not None else self._stopped

    def fail_provider(self, failure):
        """End protocol waits and stop queued units on a permanent relay refusal."""
        with self._said:
            if self.permanent_failure is None:
                self.permanent_failure = failure
                self.say("stopping: " + failure[1])
            self._fatal_event.set()
            self._halt.set()

    def question_env(self) -> dict:
        """The selected questions of this job's dataset, for local or container drivers."""
        chosen = (getattr(self, "task_set", None) or {}).get("questions", {}).get(self.ds["id"], {})
        return {"NULLIUS_TASK_QUESTIONS": json.dumps(chosen)} if chosen else {}

    def driver(self) -> jsonl.Proc:
        d = getattr(self.local, "driver", None)
        if d is not None and d.p is not None and d.p.poll() is not None:
            d.close()
            d = None                     # it ended - a reply that never came closed it: the next unit gets a new one
        if d is None:
            if self.setup_driver is not None:
                home = os.path.join(self.job_dir, ".work", "driver-home")
                cwd = os.path.join(self.job_dir, ".work", "driver")
                os.makedirs(home, exist_ok=True)
                os.makedirs(cwd, exist_ok=True)
                env = {"HOME": home, "NULLIUS_UPSTREAM": self.up or "", "NULLIUS_DATASET": self.data or "",
                       "NULLIUS_DATASET_ID": self.ds["id"], "NULLIUS_VERSION": str(self.bench.get("_version") or ""),
                       "NULLIUS_PROVIDER": getattr(self, "provider", "") or "", **option_env(self.bench_options), **self.question_env(), **data_env(), **self.file_env, **self.embeddings_env(), **self.driver_secrets()}
                files = [h["path"] for s in definitions.secrets_of(self.bench)
                         if s.get("to") == "driver" and s.get("kind") == "file"
                         for h in [self.licences.get(s["name"])] if h] + list(self.file_env.values())
                d = self.setup_driver.start(env, cwd, os.path.join(self.job_dir, ".work", f"driver-{threading.get_ident()}.log"),
                                            files=files, stopped=self.cancellation,
                                            servers=[s["name"] for s in definitions.secrets_of(self.bench)
                                                     if s.get("to") == "driver" and s.get("kind") == "server"])
                self.local.driver = d
                self.drivers.append(d)
                return d
            try:
                cmd, extra = install.driver_argv(self.bench)     # its driver.install: installed in ready(), found here
            except install.InstallFailed as e:
                raise BenchmarkRefused(f"could not install the driver's environment: {e}")
            env = base_env(os.path.join(self.job_dir, ".work", "driver-home"),
                           {**extra, "NULLIUS_UPSTREAM": self.up or "", "NULLIUS_DATASET": self.data or "",
                            "NULLIUS_DATASET_ID": self.ds["id"], "PYTHONPATH": driver_path(), "PYTHONDONTWRITEBYTECODE": "1",
                            "NULLIUS_VERSION": str(self.bench.get("_version") or ""), "NULLIUS_PROVIDER": getattr(self, "provider", "") or "",
                            **({container.CHECK_IMAGE: self.image, **container.check_env(self.name)} if self.image else {}),
                            **option_env(getattr(self, "bench_options", {})), **self.question_env(), **data_env(), **self.file_env, **self.embeddings_env(), **self.driver_secrets(),
                            **limits.environment(getattr(self, "constraints", {}))})
            os.makedirs(env["HOME"], exist_ok=True)
            # its working directory is the job's, never its catalogue folder: an upstream that writes
            # beside itself (tau2's embeddings cache) would write into the package or the runner snapshot
            cwd = os.path.join(self.job_dir, ".work", "driver")
            os.makedirs(cwd, exist_ok=True)
            cmd, env = limits.wrap(cmd, env, getattr(self, "scope_limits", {}))
            d = jsonl.Proc(cmd, cwd, env, os.path.join(self.job_dir, ".work", f"driver-{threading.get_ident()}.log"), stopped=self.cancellation,
                           deadline=definitions.asks_deadline(self.bench)).start()
            self.local.driver = d
            self.drivers.append(d)
        return d

    @contextmanager
    def name_held(self):
        """The job's name, held on this machine while a run under it uses containers: they and their networks carry
        the name alone, whichever jobs folder holds the job, so a second run's cleanup would end the first's units.
        Another is refused; what a killed run under the name left is removed, no live one holding it."""
        if not (self.backend == "container" or self.relay_container or self.container_check):
            yield
            return
        path = name_lock(self.name)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        while True:
            held = open(path, "a")
            try:
                fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                held.close()
                raise Refused(f"another run under the job name {self.name} is running: "
                              "start this one once it ends, or under another name") from None
            try:
                if os.path.samestat(os.fstat(held.fileno()), os.stat(path)):
                    break
            except OSError:
                pass
            held.close()                         # the file its last holder removed as it let go: the name's new one
        try:
            container.sweep(self.name)
            yield
        finally:
            try:
                os.unlink(path)                  # while held: a run that opened it meanwhile finds it gone, and takes the new one
            except OSError:
                pass                             # the cache was cleared under the run
            held.close()

    def start(self) -> str:
        with self.name_held(), hold_job(self.job_dir):
            lck, mine = os.path.join(self.job_dir, ".work", "job.lck"), object()
            try:
                return self._start(lck, mine)
            finally:
                if LIVE.get(lck) is mine:
                    del LIVE[lck]

    def _start(self, lck, mine) -> str:
        t0 = time.time()
        os.makedirs(os.path.join(self.job_dir, ".work"), exist_ok=True)
        held = HELD.get(lck) or open(lck, "a")
        try:
            if LIVE.setdefault(lck, mine) is not mine:
                raise BlockingIOError
            fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise Refused(f"another run under the job name {self.name} is running: "
                          "start this one once it ends, or under another name") from None
        HELD[lck] = held
        self.say(f"job {self.job_dir}")
        p, control = self.progress, self.other["_kind"] == "control"
        p.emit("plan", stages=",".join((["models"] if self.base else []) + ["requirements"] + (["image"] if self.backend == "container" or self.relay_container or self.container_check else [])
                                      + (["upstream"] if install.upstream_dir(self.bench) else [])
                                      + (["dataset"] if self.ds.get("url") else [])
                                      + (["driver"] if install.driver_dir(self.bench) else [])
                                      + ([] if control or self.upstream else ["install"]) + (["compatibility"] if self.base else []) + ["units"]))
        if (self.max_usd is not None or self.unit_max_usd is not None) and self.base:
            # one ledger for the job, in a folder of its own: all a unit's relay container is given of the job besides its record
            self.ledger = ledgers.Ledger.create(os.path.join(self.job_dir, ".work", "ledger", "ledger.json"), self.max_usd, self.unit_max_usd)
        if self.cap_dropped:
            self.say(f"warning: {self.cap_dropped} ({self.cap_why})")
        try:
            if self.base:
                with p.stage("models", start="checking the provider’s model list"):
                    self.known_models()
            self.ready()
            if self.base:
                with p.stage("compatibility", start="checking captured upstream requests"):
                    self.compatibility()
        except BaseException as e:
            if isinstance(e, Refused):
                # The launch page reads the refusal even before a unit exists.
                p.emit("refused", detail=str(e))
            for driver in self.drivers:
                driver.close()
            if self.bench_relay is not None:
                self.bench_relay.stop()
            if self.backend == "container" or self.relay_container or self.container_check:
                container.sweep(self.name)
            raise
        try:
            units = self.driver().request("units", dataset=self.ds["id"], timeout=300,
                                          **({"setup": self.other["key"]} if self.upstream else {}))["units"]
        except BaseException:
            for driver in self.drivers:
                driver.close()
            if self.bench_relay is not None:
                self.bench_relay.stop()
            if self.backend == "container" or self.relay_container or self.container_check:
                container.sweep(self.name)
            raise
        everything = [str(u) for u in units]
        listed = self.units_file["units"] if self.units_file else self.task_set["units"] if self.task_set else None
        why, unknown = "", []
        if listed is not None:
            held = set(everything)
            unknown = [u for u in listed if u not in held]
            if unknown:
                words = self.bench["units"]
                if self.units_file:
                    why = (f"{self.units_file['name']} lists {len(unknown)} {words['noun'] if len(unknown) == 1 else words['nouns']} "
                           f"that {self.bench['label']}'s dataset {self.ds['id']} does not hold: " + ", ".join(unknown))
                    if self.suite:               # a suite's member runs the tasks its benchmark still has
                        self.say(why)
                        self.suite, why = dict(self.suite, missing=unknown, missing_line=why), ""
                elif self.task_set.get("version") and self.task_set["version"] != str(self.bench.get("_version") or ""):
                    # made at another version of the benchmark, whose list may hold other tasks
                    label = self.task_set.get("label") or self.task_set["name"]
                    ours, theirs = (sets.version_label(self.bench, v) for v in (str(self.bench.get("_version") or ""), self.task_set["version"]))
                    why = (f"the task set {label} was made at {self.bench['label']} {theirs}, and {unknown[0]} is not a task of "
                           f"{self.ds['id']} at {ours}, the version this run is at"
                           + (f" ({len(unknown) - 1} more are not either)" if len(unknown) > 1 else "")
                           + f": run it at {theirs}, or make a set at {ours}")
                else:
                    # a set holds no option: its ids are checked against the listing under this run's own
                    given = ", ".join(f"{k}={v}" for k, v in sorted(self.bench_options.items())) or "none"
                    why = (f"{len(unknown)} of the {len(listed)} ids of the task set {self.task_set.get('label') or self.task_set['name']} "
                           f"are not listed by {self.bench['label']}'s dataset {self.ds['id']} "
                           f"under the run's options ({given}): " + ", ".join(unknown[:5]) + (", ..." if len(unknown) > 5 else ""))
        # the list and the shard, then the limit; each unit keeps its place in the whole dataset (its trial's tag)
        mine = shards.select(everything, *self.shard, by=self.shard_by) if self.shard else list(enumerate(everything))
        if listed is not None:
            wanted = set(listed)
            mine = [(i, u) for i, u in mine if u in wanted]
        mine = mine[: self.limit] if self.limit else mine
        start = None
        if not why and self.start_with is not None:
            start, why = self.start_of_plan([u for _, u in mine])
        if why:
            # what the run holds is let go as when its driver cannot list the units: on the container
            # backend that includes the containers its driver or its doors started
            for d in self.drivers:
                d.close()
            if self.bench_relay is not None:
                self.bench_relay.stop()
            if self.backend == "container" or self.relay_container or self.container_check:
                container.sweep(self.name)
            # the record a refusal in ready() leaves, which the runs list reads (execution's refused):
            # the job's folder with its progress.jsonl, the driver's working folders and logs taken out
            work = os.path.join(self.job_dir, ".work")
            for name in os.listdir(work):
                path = os.path.join(work, name)
                if name in ("driver", "driver-home"):
                    shutil.rmtree(path, ignore_errors=True)
                elif name.startswith("driver-") and name.endswith(".log"):
                    os.remove(path)
            p.emit("refused", detail=why)
            raise Refused(why)
        units = [u for _, u in mine]
        begin = units if start is None else start
        self.n_units = len(begin)
        if getattr(self, "boat", None) is not None:
            why = self.boat.starts(len(begin) * self.repeat)
            if why:
                self.say(why)
        p.emit("units", "start", job=self.name, n=len(begin) * self.repeat, of=len(everything), noun=self.bench["units"]["nouns"],
               **({"planned": len(units) * self.repeat} if start is not None else {}),
               **({"detail": self.cap_dropped} if self.cap_dropped else {}))
        # A fresh run reusing a name starts its own budget and try numbers. Keep the prior re-runs' evidence
        # beside it, where their ledgers cannot be mistaken for an interrupted part of this new run, and the
        # earlier run's feed and trials whole, which the job would read as this run's until it runs each again.
        work_dir = os.path.join(self.job_dir, ".work")
        earlier = [os.path.join(work_dir, n) for n in os.listdir(work_dir)
                   if n == "progress.json" or re.fullmatch(r"rerun-[1-9][0-9]*", n)]
        earlier += [os.path.join(self.job_dir, n) for n in os.listdir(self.job_dir)
                    if n == live_feed.FEED or re.search(r"__u\d{4,}(r\d+)?$", n)]
        retried = os.path.join(self.job_dir, "retried")
        if os.path.lexists(retried):
            earlier.append(retried)
        if earlier:
            kept = os.path.join(work_dir, f"earlier-reruns.{time.time_ns()}")
            os.mkdir(kept)
            for path in earlier:
                os.replace(path, os.path.join(kept, os.path.basename(path)))
            if os.path.isfile(config := os.path.join(self.job_dir, "config.json")):
                shutil.copy2(config, os.path.join(kept, "config.json"))
        job.write_config(self.job_dir, job=self.name, bench=self.bench, other=self.other, model=self.model,
                         provider=self.provider, dataset=self.ds["id"], units=units, concurrency=self.concurrency,
                         granted=self.other["_kind"] == "agent", judge=self.judge_model or "", backend=self.backend,
                         boat_size=self.boat.size if getattr(self, "boat", None) is not None else "",
                         image=self.setup_driver.image if self.setup_driver else self.image,
                         options=self.options, launch=self.launch or "", suite=self.suite, bench_options=self.bench_options,
                         # a shard of a list splits the listed units: they are its whole
                         shard=shards.record(*self.shard, len(everything) if listed is None else len(listed), units, self.limit, by=self.shard_by)
                         if self.shard else None, units_file=self.units_file, task_set=self.task_set,
                         start_with=self.start_record(start) if start is not None else None,
                         repeat=self.repeat, retries=self.retries, prices=self.prices_record(), constraints=self.constraints, served_by=self.serving, reasoning=self.reasoning,
                         timeouts=self.timeouts, max_turns=self.forced_turns, max_calls=self.max_calls,
                         exchanges=self.exchanges, exchanges_max_mb=self.exchanges_max_mb,
                         simulator=self.simulator_model if self.other["_kind"] in ("agent", "upstream") and self.simulator_model else "",
                         role_providers=self.role_providers, wheels=install.local_wheels(self.inst), network=self.network,
                         digests=payload.digests(self.bench, self.other))
        # the earlier result too, once write_config has read the job's identity from it (job_uuid): left, it would
        # stand for this run's until its end, and for good after a kill
        if earlier and os.path.lexists(result := os.path.join(self.job_dir, "result.json")):
            os.replace(result, os.path.join(kept, "result.json"))
        # every unit once, then every unit again: a repeat cut short still has each unit's first run
        work = [(i, u, r) for r in range(1, self.repeat + 1) for i, u in mine]
        # started on some of the plan: the plan's every trial queued, the start's begun; the rest stand planned for a re-run
        begun = set(start or ())
        first = work if start is None else [(i, u, r) for i, u, r in work if u in begun]
        self.n_units = len(first)                # what the progress counts: every run of every unit
        self.feed = live_feed.Writer(os.path.join(self.job_dir, live_feed.FEED), self.name)
        self.feed.emit("job.start", n_total=len(work), n_concurrent=self.concurrency, agents=[job.agent_name(self.other)], tasks=units,
                       **({"budget": {k: v for k, v in (("max_usd", self.max_usd), ("unit_max_usd", self.unit_max_usd)) if v is not None}}
                          if self.ledger is not None else {}))   # the live board says the cap
        for pos, (i, u, r) in enumerate(work):
            self.feed.emit("trial.queued", self.trial_name(i, u, r), agent=job.agent_name(self.other), position=pos)
        results, budget, u0 = self.run_units(first, lambda results, budget: job.write_result(
            self.job_dir, self.name, t0, time.time(), results, len(work), budget=budget, repeat=self.repeat,
            served=job.served(self.benchmark_calls(), getattr(self, "serving", None))))
        # the units' stage says why it ended early: a line of its own would be a stage that never starts
        p.emit("units", "done", seconds=round(time.time() - u0, 1),
               **({"detail": f"stopped at the spending cap of {ledgers.usd(budget['max_usd'])} USD: "
                             f"{len(budget['cut_off'])} cut off, {len(budget['not_run'])} not run"} if budget and budget["stopped"] else {}))
        self.n_verdicts, self.n_ended = sum(1 for x in results if x.get("verifier_result")), len(results)
        if budget and budget["stopped"]:
            spent = "" if budget["spent_usd"] is None else f" ({ledgers.usd(budget['spent_usd'])} spent)"
            self.say(f"stopped: a call did not fit the spending cap of {ledgers.usd(budget['max_usd'])} USD"
                     f"{spent}: {len(budget['cut_off'])} cut off, {len(budget['not_run'])} not run")
        elif budget and budget["spent_usd"] is None:
            pass                                 # its ledger could not be read: what it spent is unknown, said below
        elif budget and budget["max_usd"] is not None:
            self.say(f"spent {ledgers.usd(budget['spent_usd'])} of the {ledgers.usd(budget['max_usd'])} USD cap")
        elif budget:
            self.say(f"spent {ledgers.usd(budget['spent_usd'])} USD")
        if budget and budget.get("unsettled_usd"):
            self.say(f"{ledgers.usd(budget['unsettled_usd'])} USD stays booked for calls whose cost was never reported")
        if unread := self.unread_said(budget):
            self.say(unread)
        if budget and budget.get("over_unit"):
            self.say(f"{len(budget['over_unit'])} of the {self.bench['units']['nouns']} reached the cap of "
                     f"{ledgers.usd(budget['unit_max_usd'])} USD each and were cut off there")
        if self.permanent_failure:
            self.say("stopped: " + self.permanent_failure[1])
        elif self.halted:
            self.say(self.halt_said(len(first) - len(results)))
        rewards = [(r.get("verifier_result") or {}).get("rewards", {}) for r in results]
        if self.bench["score"]["kind"] == "pass":
            ok = sum(1 for w in rewards if w.get("reward") == 1.0)
            p.emit("done", n=len(results), passed=ok, seconds=round(time.time() - t0, 1))
            self.say(f"done: {self.counted(results)}, {ok} passed")
        else:
            scores = [w["score"] for w in rewards if "score" in w]
            mean = job.mean_score(results)
            p.emit("done", n=len(results), scored=len(scores), mean=round(mean, 3) if mean is not None else None,
                   seconds=round(time.time() - t0, 1))
            self.say(f"done: {self.counted(results)}, {len(scores)} scored"
                     + (f", mean {mean:.3f}" if mean is not None else ""))
        if start is not None:
            words, ran = self.bench["units"], len({(x.get("standard") or {}).get("unit") for x in results})
            self.say(f"{ran} of {len(units)} planned {words['noun'] if len(units) == 1 else words['nouns']} run"
                     + (f"; the rest in this job: nullius standard rerun {self.job_dir} --unfinished (or --next N, --set NAME)"
                        if len(begin) < len(units) else ""))
        return self.job_dir

    def start_of_plan(self, plan: List[str]) -> tuple:
        """(the units of ``plan`` the run begins with, in the plan's order; why it is refused, or "")."""
        given, words = self.start_with or {}, self.bench["units"]
        many = lambda n: words["noun"] if n == 1 else words["nouns"]
        if "count" in given:
            n = given["count"]
            if n > len(plan):
                return None, (f"--start-with {n}: more {words['nouns']} than the plan holds, {len(plan)} "
                              f"{many(len(plan))} of {self.ds['id']}")
            return plan[:n], ""
        source = given.get("units_file") or given.get("task_set") or ({"units": given["ids"]} if "ids" in given else {})
        named = (f"set:{source['name']}" if given.get("task_set") else ("ids:" + ",".join(given["ids"][:3]) + (",..." if len(given["ids"]) > 3 else "")) if "ids" in given
                 else source.get("name", ""))
        held = set(plan)
        outside = [u for u in source.get("units") or [] if u not in held]
        if outside:
            return None, (f"--start-with {named} names {len(outside)} {many(len(outside))} outside the plan of "
                          f"{len(plan)} {many(len(plan))}: " + ", ".join(outside[:5]) + (", ..." if len(outside) > 5 else ""))
        wanted = set(source.get("units") or [])
        return [u for u in plan if u in wanted], ""

    def start_record(self, start: List[str]) -> dict:
        """What the job's config keeps of the tasks it started with (``standard.start_with``): how it was named -
        a count, a file (its name, sha256 and units) or a task set (``sets.record``); ids named on the command
        line, nothing more - and its units, in the plan's order."""
        given = self.start_with or {}
        how = ({"count": given["count"]} if "count" in given else {"units_file": given["units_file"]} if given.get("units_file")
               else {"task_set": given["task_set"]} if given.get("task_set") else {})
        return dict(how, units=list(start))

    def run_units(self, work: list, write: Callable[[List[dict], Optional[dict]], None], first=None) -> tuple:
        """The units of ``work`` ((i, unit, r) each), as many at once as the
        concurrency, then each attempt's retries (``run_again``). Whatever
        ends them - their end, a Stop, an error - what the run holds is let
        go, the spending cap's record is read, ``write`` is given the
        attempts that ended (each its last try) and that record, and the feed
        says the job's end. ``first``: how each item begins, given the item
        and the unit's own run: the unit run (by default), or a further try
        of a trial already in the job (``try_again``, a re-run by hand).
        Returns (the attempts that ended, the cap's record, when they began)."""
        results = []
        u0 = time.time()
        self._halt, self._refused, self.halted = threading.Event(), [], None
        self._cut: List[str] = []                # units the spending cap cut off
        self._over: List[str] = []               # units that reached their own cap: cut off there, the run going on
        self.loopback = None
        self.loopbacks: Dict[str, container.Loopback] = {}     # by role, a door to its own provider on this machine's loopback
        self.pace = pacing.Pace(self._stopped, self._halt)
        self._running = 0
        self.ticker = Ticker(self.feed, on_failure=self.fail_provider,
                             failure_records=[self.bench_relay.dir] if self.bench_relay is not None else [])
        again: Dict[str, dict] = {}              # an attempt's last try, by its trial's name, when it was retried

        def work_unit(iur):
            self.pace.wait()                     # a unit ended rate-limited: the next waits its pause out
            if self._stopped.is_set():
                return None
            with self._said:
                self._running += 1
            try:
                res = self.unit(*iur)
            except BaseException:
                self._stopped.set()
                self._halt.set()
                raise
            finally:
                with self._said:
                    self._running -= 1
            self.paced(res)
            return res

        pool = ThreadPoolExecutor(self.concurrency)
        futures = []
        try:
            self.ticker.start()
            # a model server on this machine's loopback, which the relays' containers cannot reach as written
            if (self.backend == "container" or self.relay_container) and self.base and container.on_loopback(self.base):
                self.loopback = container.Loopback(self.base, image=self.image, job=self.name).start()
            for role, (base, _) in self.upstreams.items():
                if (self.backend == "container" or self.relay_container) and container.on_loopback(base):
                    self.loopbacks[role] = container.Loopback(base, image=self.image, job=self.name, role=role).start()
            for iur in work:
                futures.append(pool.submit(work_unit, iur) if first is None else pool.submit(first, iur, work_unit))
            pending = set(futures)
            while pending:
                # timed: Python runs signal handlers only in this thread, and Stop's SIGTERM can reach another thread
                done, pending = wait(pending, timeout=0.5, return_when=FIRST_EXCEPTION)
                for future in done:
                    res = future.result()
                    if res is not None:          # None: a unit not begun once the endpoint refused the run
                        results.append(res)
            self.run_again(results, work, work_unit, again, pool)
        except BaseException:
            self._stopped.set()
            self._halt.set()
            if self.backend == "container" or self.relay_container or self.container_check:
                container.sweep(self.name)
            raise
        finally:
            # a Stop or Ctrl-C: the units not begun are not begun, those running end with their agents
            pool.shutdown(wait=True, cancel_futures=True)
            self.ticker.close()
            self.let_go()
            begun = [not f.cancelled() and f.exception() is None and f.result() is not None for f in futures]
            results = [again.get(f.result()["trial_name"], f.result()) for f, ran in zip(futures, begun) if ran]
            for d in self.drivers:
                d.close()
            if self.bench_relay is not None:
                self.bench_relay.stop()
            if self.backend == "container" or self.relay_container or self.container_check:
                container.sweep(self.name)          # whatever an interrupted unit left
            if getattr(self, "boat", None) is not None:
                self.boat.close()
            if self.loopback is not None:
                self.loopback.stop()
            for door in self.loopbacks.values():
                door.stop()
            budget = self.budget([self.attempt_name(u, r) for n, (_, u, r) in enumerate(work) if n >= len(begun) or not begun[n]])
            self.capped = bool(budget and budget["stopped"])
            write(results, budget)
            errored = sum(1 for x in results if x.get("exception_info"))
            self.feed.emit("job.end", n_completed=len(results) - errored, n_errored=errored, n_cancelled=len(work) - len(results))
        return results, budget, u0

    def halt_said(self, not_begun: int) -> str:
        """The line that says why a halted run (``halted``) began no more units, a re-run's too."""
        why = ("the agent's first call was longer than the model's context window in" if self.halted[0] == relay.CONTEXT_ERROR
               else "the endpoint refused")
        said = (self.halted[1] if self.halted[0] is ledgers.Unavailable
                else f"{why} {REFUSED_IN_A_ROW} units in a row ({self.halted[0]}: {redact(str(self.halted[1]))[:200]})")
        return f"stopped: {said}; the {not_begun} units not begun were not run"

    def unread_said(self, budget: Optional[dict]) -> Optional[str]:
        """The line that says what a run spent is unknown, its ledger unread at its end (``budget``, a re-run's
        too); None when it was read, or the run's halt names the ledger already (``halt_said``)."""
        if not budget or budget["spent_usd"] is not None or (self.halted and self.halted[0] is ledgers.Unavailable):
            return None
        return f"what this run spent is unknown: {self.unread}"

    def counted(self, results: List[dict]) -> str:
        """What ended, as the run's last line says it: ``3 problems``, and
        ``6 attempts`` beside them when each was attempted more than once."""
        n = len({(r.get("standard") or {}).get("unit") for r in results})
        words = self.bench["units"]
        return f"{n} {words['noun'] if n == 1 else words['nouns']}" + (f", {len(results)} attempts" if self.repeat > 1 else "")

    def paced(self, res: Optional[dict]) -> None:
        """A unit's end, told to the run's pace: one that ended rate-limited
        holds the next unit back - as long as the provider said, when it said
        longer - said with how many units run meanwhile."""
        if res is None:
            return
        _, ready = self._waits.get(res.get("trial_name"), (None, None))
        pause = self.pace.ended((res.get("exception_info") or {}).get("exception_type"),
                                said=ready - time.time() if ready else None)
        if pause is not None:
            self.progress.emit("units", "progress", detail=f"rate limited: no unit starts for {pause:.3g} s; "
                                                           f"{self._running} running of {self.concurrency} at once")

    def tag_of(self, i: int, r: int = 1) -> str:
        """A unit's attempt as its relay's routes and the ledger name it: ``u0042``, ``u0042r2`` with attempts."""
        return f"u{i:04d}" + (f"r{r}" if self.repeat > 1 else "")

    def cap_spent(self, i: int, r: int = 1) -> bool:
        """Whether an attempt spent its own spending cap, all its tries
        together: no try follows then. A ledger that cannot be read refuses
        every capped call, so none follows either."""
        if getattr(self, "ledger", None) is None or self.unit_max_usd is None:
            return False
        try:
            left = self.ledger.unit_left(self.tag_of(i, r))
        except ledgers.Unavailable:
            return True
        return left is not None and left <= 0

    def let_go(self, name: Optional[str] = None) -> None:
        """What an attempt's last try held for a try that does not follow -
        ``name``'s, or every attempt's: its image released, its count dropped
        from the ledger."""
        for n in [name] if name is not None else list({**self._held_images, **self._counted}):
            image = self._held_images.pop(n, None)
            if image:
                self.release_image(image)
            tag = self._counted.pop(n, None)
            if tag is not None and getattr(self, "ledger", None) is not None and self.unit_max_usd is not None:
                try:
                    self.ledger.forget(tag)
                except ledgers.Unavailable:
                    pass

    def run_again(self, results: List[dict], work: list, work_unit, done: Dict[str, dict], pool) -> None:
        """Each attempt that ended in a failure a further try may mend
        (``retry_if``), run again after the others, on the run's own ``pool`` (as
        many at once as its concurrency) and paced as the rest - a rate
        limit's retry not before the provider's pause is over - up to
        ``retries`` times. Each try before is moved into the job's
        ``retried/`` as ``<trial>.try-N`` (kept whole, its calls and its cost
        with it, where no reader takes it for a trial of its own); the last is
        written under the trial's own name and counted (into ``done``, as each
        ends), its ``result.json`` saying how many retries it took. Nothing is
        run again once the run is stopped or halted, nor an attempt that spent
        its own spending cap, all its tries together."""
        by_name = {self.trial_name(*iur): iur for iur in work}
        latest = {r["trial_name"]: r for r in results if r["trial_name"] in by_name}
        for retry in range(1, self.retries + 1):
            if self._stopped.is_set() or self._halt.is_set():
                return
            # each attempt whose last try ended with a try to follow (``unit``: what it held stays held)
            todo = [name for name, res in latest.items() if name in self._counted and self.retry_if(res)
                    and relay.asked(os.path.join(self.job_dir, name, ".work", "relay")) is None]
            if not todo:
                return
            self.progress.emit("units", "progress", detail=f"trying {len(todo)} again: retry {retry} of {self.retries}")
            self.say(f"trying again: {len(todo)}, retry {retry} of {self.retries}")
            tries = {pool.submit(self.try_again, name, by_name[name], self._tries.get(name, 0) + retry, work_unit): name for name in todo}
            pending = set(tries)
            while pending:
                # Poll so this thread can handle Stop.
                ended, pending = wait(pending, timeout=0.5, return_when=FIRST_EXCEPTION)
                for future in ended:
                    res = future.result()
                    if res is not None:
                        done[tries[future]] = latest[tries[future]] = res

    def try_again(self, name: str, iur: tuple, retry: int, work_unit) -> Optional[dict]:
        """One attempt's next try (``run_again``): the try before moved into
        ``retried/<name>.try-<retry>``, the next run under the trial's name.
        A try that does not end - not begun, or stopped under it - leaves the
        try before where it was, the attempt as it stood; what the stopped
        try had written goes."""
        here = os.path.join(self.job_dir, name)
        keep = os.path.join(self.job_dir, "retried", f"{name}.try-{retry}")
        ended, ready = self._waits.pop(name, (None, None))
        if ended is not None:                    # a rate limit's: not before the provider's pause, from its end
            left = self.pace.due(ended, ready - ended if ready else None)
            if left > 0:
                self.progress.emit("units", "progress", detail=f"rate limited: trying again in {left:.0f} s")
        self.pace.wait()                         # the attempt stands as it is while it waits
        if self._stopped.is_set() or self._halt.is_set():
            return None
        os.makedirs(os.path.dirname(keep), exist_ok=True)
        os.replace(here, keep)
        held = self._held_images.pop(name, None)  # the try before's image, kept for this one
        self.feed.emit("trial.queued", name, agent=self.other["key"], position=0)
        res = None
        try:
            res = work_unit((*iur, retry))
            if res is not None and self._stopped.is_set() and (res.get("exception_info") or {}).get("exception_type") == CANCELLED:
                res = None                       # stopped under it: the try before says more than the Stop
        finally:
            if held:
                self.release_image(held)
            if res is None:
                if os.path.lexists(here):
                    gone = keep + ".stopped"
                    os.replace(here, gone)
                    shutil.rmtree(gone, ignore_errors=True)
                os.replace(keep, here)
                try:
                    os.rmdir(os.path.dirname(keep))
                except OSError:
                    pass
                self._back(name, iur[1], here)
        return res

    def _back(self, name: str, unit: str, here: str) -> None:
        """The try before, back in its place: said on the feed as its end once more (``back``), so the live
        board's card reads it, and not a try that never ended."""
        if self.feed is None:
            return
        try:
            with open(os.path.join(here, "result.json"), encoding="utf-8") as f:
                res = json.load(f)
        except (OSError, ValueError):
            return
        ei = res.get("exception_info") or {}
        exc = (str(ei["exception_type"]), str(ei.get("exception_message") or "")) if ei.get("exception_type") else None
        self.feed.emit("trial.end", name, task=unit, agent=self.other["key"], back=True,
                       **job.feed_outcome(self.bench["score"]["kind"], (res.get("verifier_result") or {}).get("rewards") or {}, exc),
                       **{k: v for k, v in (res.get("agent_result") or {}).items() if k in FEED_TOTALS},
                       durations=job.feed_durations(res))

    def ready(self) -> None:
        """What the run needs before its first unit, each a stage said as it
        goes - or as there already: the base image (docker), the benchmark's
        upstream, its dataset when it is downloaded, its driver's environment
        when it declares one (``driver.install``), the agent's or Module's
        packages. Refused when one cannot be had."""
        p = self.progress
        with p.stage("requirements", start="checking network access and machine limits"):
            why = [] if self.network else network_requirements.check(self.bench, self.other)
            if why:
                raise BenchmarkRefused("; ".join(why))
            self.scope_limits = self.scope_ready(limits.scoped(self.constraints), refuse=self.backend == "local")
        owns = any(definitions.own_image(e) for e in (self.bench.get("environments") or {}).values())
        if self.backend == "container" or self.relay_container or self.container_check:
            try:
                tag = container.base_tag()
                there = container.present(tag)
                with p.stage("image", cached=there, start=f"building {tag} (first time on this machine)", **({"detail": tag} if there else {})):
                    self.image = container.base_image(os.path.join(self.job_dir, ".work", "image.log"))
            except container.Unavailable as e:
                raise Refused(f"the Docker image: {e}")
        # every container the run starts takes the caps: its agents', relays' and installs' on the container
        # backend, its checks' and own images' on either
        if self.backend == "container" or self.relay_container or self.container_check or owns:
            refusal = Refused if self.backend == "container" else BenchmarkRefused
            try:
                # Docker can drop a limit with only a warning: a result would look limited when it was not
                not_applied = container.unenforced(self.image or limits.PROBE_IMAGE, self.container_limits)
            except container.Unavailable as e:
                raise refusal(str(e))
            if not_applied:
                raise refusal("this machine's engine does not apply " + "; ".join(
                    f"{limits.BY_KEY[k].label} ({limits.explain(k, self.container_limits[k], why)})" for k, why in not_applied.items()))
        image = self.image if self.backend == "container" else None
        run_in = (lambda cmd, where, env=None: container.install_argv(image, where, cmd, env)) if image else None
        try:
            where = install.upstream_dir(self.bench)
            self.up = None
            if where is not None:
                up = self.bench["upstream"]
                with p.stage("upstream", cached=install.ready(where), start=f"fetching {up['repository']} at {str(up['tested'])[:12]}"):
                    self.up = install.upstream(self.bench)
            if self.ds.get("url"):
                there = os.path.isfile(install.download_path(self.ds["url"], self.ds["sha256"]))
                with p.stage("dataset", cached=there, start=f"downloading {self.ds['id']}"):
                    self.data = install.dataset(self.bench, self.ds, self.up, progress=None if there else p.download("dataset"))
            else:
                self.data = install.dataset(self.bench, self.ds, self.up)
            for name in self.files:
                f = self.bench["files"][name]
                there = os.path.isfile(install.download_path(f["url"], f["sha256"]))
                with p.stage("file", cached=there, start=f"downloading {name}", name=name):
                    self.file_env["NULLIUS_FILE_" + name.upper()] = install.download(
                        f["url"], f["sha256"], progress=None if there else p.download("file"))
            drv = install.driver_dir(self.bench)
            if self.backend == "container" and self.upstream:
                from nullius.standard.backends import setup_container
                with p.stage("driver", start=f"preparing {self.bench['key']}'s container driver"):
                    needs = definitions.option_needs(self.bench, self.bench_options)["host"]
                    image = setup_container.image(self.image, self.bench, needs, os.path.join(self.job_dir, ".work", "image.log"))
                    self.setup_driver = setup_container.Driver(self.bench, image=image, app=APP, job=self.name,
                                                               work=self.job_dir, upstream=self.up, data=self.data, needs=needs)
                    self.setup_driver.prepare()
            elif drv is not None:                  # the environment the upstream's own code needs, for the driver
                with p.stage("driver", cached=install.ready(drv), start=f"installing {self.bench['key']}'s driver environment"):
                    install.driver_packages(self.bench)
        except (install.InstallFailed, container.Unavailable) as e:
            if self.backend == "container" or self.relay_container or self.container_check:
                container.sweep(self.name)
            raise BenchmarkRefused(f"could not install what the run needs: {e}")
        try:
            self.inst = ""
            if self.other["_kind"] not in ("control", "upstream"):
                with p.stage("install", cached=install.ready(install.packages_dir(self.other, image=image)), agent=self.other.get("_ref") or self.other["key"]):
                    self.inst = install.packages(self.other, run_in=run_in, image=image)
        except (install.InstallFailed, container.Unavailable) as e:
            if self.backend == "container" or self.relay_container or self.container_check:
                container.sweep(self.name)
            raise Refused(f"could not install what the run needs: {e}")
        # An own image has none of what the agent runs on: it is mounted in, fetched once on this machine.
        self.runtimes: Dict[str, tuple] = {}
        if owns and self.other["_kind"] == "agent" and self.backend == "container" and self.runtimes_needed():
            try:
                with p.stage("runtime", start="fetching " + ", ".join(self.runtimes_needed()), name=",".join(self.runtimes_needed())):
                    self.runtimes = container.runtime_mounts(self.runtimes_needed())
            except container.Unavailable as e:
                raise BenchmarkRefused(f"the agent's runtime for an own image: {e}")
        # An option whose driver embeds or reranks: its calls go through a relay of the run's
        # own, recorded in the job's .work/relay-benchmark beside the units', never counted as the agent's.
        if (self.embed_model or self.rerank_model) and self.bench_relay is None:
            self.bench_relay = relay.Relay(self.base, self.key, os.path.join(self.job_dir, ".work", "relay-benchmark"),
                                           prices=self.prices, model=self.rerank_model or self.embed_model, ledger=self.ledger_file(),
                                           unit_caps=False, serving=self.serving, timeout=self.call_seconds).start()      # embeddings and rerank: a bearer key

    def runtimes_needed(self) -> List[str]:
        """What the agent needs in an own image that the image may not have:
        Node for an agent npm installs, Python for one started as ``python3``
        with no environment of its own (a uv environment's interpreter is
        mounted with the install, as on the base image)."""
        a = self.other
        start = (a.get("start") or {}).get("acp") or (a.get("start") or {}).get("command") or [""]
        needs = ["node"] if (a.get("install") or {}).get("npm") else []
        if container.bare_python(start[0]) and not os.path.isfile(os.path.join(self.inst, ".venv", "pyvenv.cfg")):
            needs.append("python")
        return needs

    def attempt_kw(self) -> dict:
        """What the driver is told of the attempt this unit's run is (1, 2, ...), when the benchmark
        declares that its upstream tells attempts apart (``limits.attempts``: a seed per trial)."""
        a = getattr(self.local, "attempt", None)
        return {"attempt": a} if a and (self.bench.get("limits") or {}).get("attempts") else {}

    def setup_kw(self) -> dict:
        """What ``setup`` is told besides the unit (:func:`setup_request`)."""
        return setup_request(self.bench, self.other["_kind"], getattr(self.local, "attempt", None))[0]

    def setup_seconds(self) -> int:
        """How long a unit's ``setup`` may take (:func:`setup_request`)."""
        return setup_request(self.bench, self.other["_kind"])[1]

    def unit_ended(self, unit: str, ws: str) -> bool:
        """A driver that asks for it (``driver.unit_end``) is told that a unit an agent ran has ended, scored or not -
        also when the run was stopped - so that what its setup started for the agent ends now. The driver the unit
        used is asked, never a new one, and only while it runs with no request the stop left unanswered (that
        request's late reply would be read as this one's); its answer is waited for ``END_SECONDS`` at most, and a
        failure is no unit's. Returns whether the request failed."""
        if self.other.get("_kind") != "agent" or not (self.bench.get("driver") or {}).get("unit_end"):
            return False
        d = getattr(self.local, "driver", None)
        if d is None or d.p is None or d.p.poll() is not None or d.unanswered:
            return False
        try:
            d.request("end", unit=unit, dir=ws, timeout=END_SECONDS, force=True)
        except Exception:                        # noqa: BLE001 - the unit's result is written; its clean-up is not its result
            return True
        return False

    def task_given(self, unit: str, ws: str, rl=None, tag: str = "") -> None:
        """A driver that asks for it (``driver.task_given``) is told, and has answered, before the agent is sent its
        task: its first prompt, or its command, which holds it. A computer port closes its window before the task
        there. A failure ends the unit as its environment's, the task never sent."""
        if self.other.get("_kind") != "agent" or not (self.bench.get("driver") or {}).get("task_given"):
            return
        try:
            self.driver().request("task_given", unit=unit, dir=ws, timeout=END_SECONDS,
                                  **(self.simulator(rl, tag) if rl is not None else {}))
        except jsonl.Failed as e:
            raise _Ended("EnvironmentSetupError", f"the benchmark was not told that the task is given: {e}",
                         retryable=not isinstance(e, jsonl.NoReply))

    def trial_name(self, i: int, unit: str, r: int = 1) -> str:
        return f"{_slug(unit)}__u{i:04d}" + (f"r{r}" if self.repeat > 1 else "")

    def phase(self, name: str, unit: str, phase: str, timeout: Optional[float] = None) -> None:
        if self.feed is not None:
            self.feed.emit("trial.phase", name, task=unit, agent=self.other["key"], phase=phase, timeout_sec=timeout)

    def watch(self, name: str, unit: str, trial: str, setup: dict, rl, tag: str) -> None:
        """A unit whose counts the live feed is told while it runs (:class:`Ticker`): the progress file its setup
        named, and its relay's record of its agent's calls. A relay in a container writes that record into the
        trial, as this machine's user, so the same file is read on every backend."""
        if getattr(self, "ticker", None) is None:
            return
        record = getattr(rl, "dir", None) if rl is not None else None
        self.ticker.watch(name, task=unit, agent=self.other["key"], trial=trial, progress=setup.get("progress"),
                          record=os.path.join(record, tag + ".jsonl") if record else None,
                          calls_limit=getattr(self, "max_calls", None))

    def over_acp(self) -> bool:
        """Whether the unit's other is an agent driven over ACP: the one kind with a setup of its own,
        its start and its session. An agent's CLI starts with each prompt, an upstream setup and a
        control are the driver's, and a Module's process answers nothing until its first request."""
        return self.other["_kind"] == "agent" and "command" not in self.other["start"]

    def unit(self, i: int, unit: str, r: int = 1, retry: int = 0) -> Optional[dict]:
        """One unit (:meth:`_unit`); once its setup was sent, whatever happened after, the driver is told its end
        (:meth:`unit_ended`)."""
        self.local.set_up = None
        try:
            return self._unit(i, unit, r, retry)
        finally:
            asked, self.local.set_up = self.local.set_up, None
            if asked is not None:
                if self.unit_ended(*asked) and computer_port(self.bench):
                    # A failed end leaves the agent's desktop for the driver's exit cleanup.
                    d = getattr(self.local, "driver", None)
                    if d is not None:
                        d.close()
                        self.local.driver = None

    def _unit(self, i: int, unit: str, r: int = 1, retry: int = 0) -> Optional[dict]:
        if self._stopped.is_set() or (getattr(self, "_halt", None) is not None and self._halt.is_set()):
            return None                          # the endpoint refused the run: nothing more is begun
        if getattr(self, "ledger", None) is not None:
            try:
                closed = self.ledger.state()["closed"]
            except ledgers.Unavailable as e:     # read again in vain: no call it guards would be sent, and the run fails
                with self._said:
                    if self.halted is None:
                        self.halted = (ledgers.Unavailable, ledgers.unread(e, self.ledger.path))
                closed = True
            if closed:
                self._halt.set()                 # the spending cap refused a call: every later one is refused too
                return None
        tag = self.tag_of(i, r)
        self.local.attempt = r
        trial = os.path.join(self.job_dir, self.trial_name(i, unit, r))
        name = os.path.basename(trial)
        ws, home = os.path.join(trial, "workspace"), os.path.join(trial, ".home")
        os.makedirs(ws, exist_ok=True)
        # The workspace is a repository of its own: agents look up to the git root
        # for instructions (AGENTS.md, CLAUDE.md, their config) and, with jobs kept
        # inside a checkout, would otherwise read that checkout's into every prompt.
        subprocess.run(["git", "init", "-q", ws], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)
        os.makedirs(home, exist_ok=True)
        t0 = time.time()
        self.progress.emit("unit", "start", unit=unit)
        self.phase(name, unit, "env_setup", None if self.upstream else self.phase_limit("setup", self.setup_seconds()))
        produce, score, exc, traj, logs = (None, None), None, None, None, {}
        p0, p1, checking = None, None, (None, None)   # when the agent began and ended; the check's start and end
        clock: dict = {}                         # an agent's start: "ready" when its session opened, "failed" when it ended with none
        setup: dict = {}
        transcript: List[dict] = []
        rl, environment, env_def, box, changes = None, None, None, None, None
        image, finished = None, False            # its own image; whether it ended, or was broken off (a Stop)
        retry_ok = True                          # whether its failure is one a further try may mend
        again = retry - self._tries.get(name, 0)  # the run's own retry this try is: its tries before the run counted out
        try:
            try:
                # a setup's unit needs none: the upstream's answerer reads its data itself. The unit is set up
                # once its request is written: a stop before that leaves the driver nothing to end
                def sent():
                    self.local.set_up = (unit, ws)
                setup = {} if self.upstream else self.driver().request("setup", unit=unit, dir=ws, timeout=self.phase_limit("setup", self.setup_seconds()),
                                                                       on_sent=sent, **self.setup_kw())
            except jsonl.Failed as e:            # a driver that did not answer in its time is not asked again
                raise _Ended("EnvironmentSetupError", str(e), retryable=not isinstance(e, jsonl.NoReply))
            environment, env_def = self.unit_environment(setup)
            why = self.not_run(environment, env_def)
            if why:                              # this machine cannot give it: no further try can
                raise _Ended(*why, retryable=False)
            own = definitions.own_image(env_def)
            if "internet" in setup and (not isinstance(setup["internet"], bool) or not own):
                raise _Ended("EnvironmentSetupError", "the unit's setup: internet is true or false, only in an own image", retryable=False)
            if self.other["_kind"] == "agent" and self.backend == "boat" and (mcp_machine.wanted(setup) or setup.get("mcp")):
                raise _Ended("EnvironmentSetupError", "not run: " + boat.MCP_REFUSAL, retryable=False)
            if self.other["_kind"] == "agent" and self.backend == "local" and mcp_machine.wanted(setup):
                try:                             # the benchmark's own servers: the agent starts them from the driver's environment
                    setup = dict(setup, mcp=mcp_machine.entries(self.bench, setup, install.driver_dir(self.bench),
                                                                self.machine_env(trial)))
                except mcp_machine.Unknown as e:
                    raise _Ended("EnvironmentSetupError", f"the unit's setup: {e}", retryable=False)
            if "env" in setup and not own:
                raise _Ended("EnvironmentSetupError", "the unit's setup: env requires an own image", retryable=False)
            if setup.get("verify") is not None and not own:
                raise _Ended("EnvironmentSetupError", "the unit's setup: verify runs in an own image, and this unit has none", retryable=False)
            if setup.get("prepare") is not None and not own:
                raise _Ended("EnvironmentSetupError", "the unit's setup: prepare runs in an own image, and this unit has none", retryable=False)
            if setup.get("mount") is not None and not own:
                raise _Ended("EnvironmentSetupError", "the unit's setup: mount is an own image's, and this unit has none", retryable=False)
            try:
                rl = self.unit_relay(tag, trial, setup, env_def, own)
            except (container.Unavailable, OSError) as e:
                raise _Ended("EnvironmentSetupError", f"the unit's relay: {e}")
            if rl is not None:
                rl.unit_secrets = self.agent_licences(env_def, rl)
            self.watch(name, unit, trial, setup, rl, tag)
            if own:
                self.phase(name, unit, "env_setup", self.phase_limit("image", IMAGE_SECONDS))     # its image, pulled or built when not here yet
                box = self.own_box(tag, setup, rl, home)
                if setup.get("prepare") is not None:
                    self.prepare(setup["prepare"], box, trial)
            if self.other.get("prepare") is not None and self.other["_kind"] == "agent":
                if box is None:
                    raise _Ended("EnvironmentSetupError", "agent preparation requires an own-image container", retryable=False)
                self.prepare(self.other["prepare"], box, trial, agent=True)
            with self.unit_vm(ws, home, trial, setup):     # boat: the VM up and given its files before the agent's time starts
                try:
                    with self.agent_internet(setup, box, rl, trial):
                        p0 = time.time()         # the task's door is open: the environment is ready, the agent begins
                        try:
                            if self.over_acp():  # its start and session are its setup: its limit begins once it is in one
                                self.phase(name, unit, "agent_setup", acp.INITIALIZE_SECONDS + acp.SESSION_SECONDS)
                            else:
                                self.phase(name, unit, "agent_run", self.agent_limit(setup) if self.other["_kind"] != "control"
                                           else self.phase_limit("agent", DRIVER_SECONDS) if self.other["key"] == "oracle" else None)
                            if self.other["_kind"] == "control":
                                answer = self.control_answer(unit, ws, box, name)
                            elif self.upstream:
                                answer, traj = self.drive_upstream(unit, ws, tag, transcript, rl)
                            elif self.other["_kind"] == "agent":
                                answer, traj, logs = self.drive_agent(unit, ws, home, tag, setup, transcript, rl, box, name, clock=clock)
                            else:
                                answer, traj = self.drive_feature(unit, ws, home, tag, setup, transcript, rl)
                        finally:
                            p1 = time.time()     # before the door closes
                finally:
                    produce = (p0, p1 if p1 is not None else time.time())
                    if box is not None:          # what the agent (or the control) left in the container, before the check
                        changes = self.box_changes(box)
            fatal = relay.fatal(rl.dir) if rl is not None else None
            if fatal:
                self.fail_provider(fatal)
                raise _Ended(*fatal, trajectory=traj, retryable=False)
            cut = self.cap_reached(rl, tag)
            if cut and not (cut[0] == relay.CALLS_ERROR and clock.get("cut")):
                # cut off at a spending cap: nothing of it is checked, and its judge is asked nothing; at the cap on
                # model calls too, unless its benchmark scores that cut
                raise _Ended(cut[0], cut[1], traj)
            step = setup.get("verify") if box is not None else None
            checking = (time.time(), None)
            self.phase(name, unit, "verify", self.phase_limit("score", self.score_seconds) + (self.step_limit("verify", step) if step else 0))
            verified = self.verify(setup["verify"], box, trial) if box is not None and setup.get("verify") else None
            if self.backend == "container":     # the agent could write here (an MCP server's log folder): no link it left is read
                container.plain_only(os.path.join(trial, "verifier"))
            try:
                judge = self.judge(rl, tag)
                score = self.driver().request("score", unit=unit, dir=ws, transcript=transcript, answer=answer, timeout=self.phase_limit("score", self.score_seconds),
                                              **judge, **({"setup": self.other["key"]} if self.upstream else {}), **({"verified": verified} if verified is not None else {}))
                checking = (checking[0], time.time())
            except jsonl.Failed as e:
                raise _Ended(_kind(e, "VerifierError"), str(e), retryable=not isinstance(e, jsonl.NoReply))
            try:
                job.reward(score)
            except Exception:                    # noqa: BLE001 - a reward its trial cannot record is the driver's error, never the run's
                said, score = score.get("reward"), None
                raise _Ended("VerifierError", f"score: the reward is not a number: {json.dumps(said)[:200]}")
            finished = True
        except _Ended as e:
            exc = (e.kind, e.said)
            traj = traj or e.trajectory
            image = image or e.image
            retry_ok, finished = e.retryable, True
        except Exception as e:                   # anything else is this unit's error, never the whole job's
            exc = (type(e).__name__, f"{type(e).__name__}: {e}\n" + "".join(traceback.format_exc().splitlines(True)[-6:]))
            finished = True
        finally:
            if checking[0] is not None and checking[1] is None:
                checking = (checking[0], time.time())
            if box is not None:
                # the home it wrote as root given back, then the container gone
                box.give_back([home, *getattr(rl, "unit_rw", [])])
                box.stop()
                image = box.image
                if not finished:                 # broken off: no try of it follows
                    self.release_image(image)
            if rl is not None:
                rl.stop()
                for ln in getattr(rl, "mcp_listeners", None) or []:
                    ln.stop()
            if getattr(self, "ticker", None) is not None:
                self.ticker.drop(name)           # Its last counts are given one tick before its end.
        calls = rl.calls(tag) if rl is not None else []
        if rl is not None:
            progress = relay.pending_calls(rl.dir, tag, calls)
            if progress:
                logs = dict(logs or {}, **{"pending-calls.jsonl": progress})
        words = not self.bench.get("gated")
        failed = relay.failure(calls, words, agent=True)
        if failed and clock.get("cut") and failed[0] not in (ledgers.ERROR, ledgers.UNIT_ERROR):
            # its agent's work was cut and the unit went on to its score (``cut_of``): the cap's refusal, or one
            # after the benchmark's own end, is not how it ended. At its time, a call begun before the cut whose
            # refusal came after it is the provider's, as one that came before it
            failed = relay.failure([c for c in calls if c.get("t0", 0) <= clock.get("cut_at", 0)], words, agent=True) \
                if clock["cut"] == "time" else None
        if failed and failed[0] not in (ledgers.ERROR, ledgers.UNIT_ERROR, relay.CALLS_ERROR) and exc is None \
                and self.bench["score"]["kind"] == "pass" and score.get("reward") == 1.0:
            # a passed unit's failed last call came after its answer (jiuwenswarm's image probe, which some
            # models refuse): the pass stands, the call stays in its record. A failed or score-only unit's is
            # the endpoint's, and a cap's refusal is the cap's
            failed = None
        if failed and failed[0] == relay.CONTEXT_ERROR and ((score or {}).get("stopped")
                                                          or self.upstream and exc and ": VerifierError: " in exc[1]):
            failed = None
        if failed and failed[0] not in (ledgers.ERROR, ledgers.UNIT_ERROR) and (score or {}).get("stopped") not in (None, "", relay.OVERFLOW) \
                and rl is not None and relay.asked(rl.dir) is not None \
                and [(c.get("status"), c.get("error_code") == "insufficient_quota") for c in relay._begun(calls) if not c.get("side")][-1:] == [(429, False)]:
            failed = None
        if not failed and rl is not None and exc is not None and (exc[0] == "VerifierError" or not words):
            # the judge's or the simulated user's model failing (a 429, a refused request) is the
            # unit's infrastructure, as the agent's own would be - not a miss counted against it
            failed = next(filter(None, (relay.failure(rl.calls(f"{tag}-{side}"), words) for side in ("judge", "simulator"))), None)
        if failed and (exc is None or exc[0] not in ("EnvironmentSetupError",)):
            exc = failed                     # what the endpoint said outranks how the agent took it
            score, retry_ok = None, True     # a time run out under refused calls is the provider's: tried again
        cut = self.cap_reached(rl, tag)          # at scoring too: its judge's call, or a refusal its agent made something else of
        if cut and not (cut[0] == relay.CALLS_ERROR and clock.get("cut")):
            exc, score = cut, None
        if exc and exc[0] in ("EnvironmentSetupError", "VerifierError") and getattr(self, "ledger", None) is not None \
                and getattr(self, "bench_relay", None) is not None:
            # its driver failed, at setup or at scoring, and the cap refused a call that driver made for this unit (an
            # option's embeddings, on its thread's route of the benchmark's relay): the unit was cut off there. Another
            # unit's refusal is not this one's, and an agent's own error stays the agent's
            late = [c for c in self.bench_relay.calls(self.embeddings_tag()) if c.get("refused") == "cap" and c.get("t0", 0) >= t0]
            if late:
                exc, score = (ledgers.ERROR, late[0].get("error") or ""), None
        fatal = relay.fatal(rl.dir) if rl is not None else None
        if not fatal and getattr(self, "bench_relay", None) is not None:
            fatal = relay.fatal(self.bench_relay.dir)
        if fatal:
            self.fail_provider(fatal)
            exc, score, retry_ok = fatal, None, False
        elif getattr(self, "permanent_failure", None) and exc:
            exc, score, retry_ok = (CANCELLED, "stopped after a permanent provider refusal: " + self.permanent_failure[1]), None, False
        if self._stopped.is_set() and score is None:
            # the Stop ended its agent, its relay or its containers under it: what it then failed with is
            # the Stop's doing, not the agent's nor the environment's
            exc = (CANCELLED, "the run was stopped before this unit ended" + (f"; it then failed with {exc[0]}" if exc else ""))
        if traj is None and self.other["_kind"] == "agent":
            traj = job.trajectory_from_events([], calls, self.other, self.model, f"{self.name}/{unit}")
        if traj is not None and setup.get("mcp"):    # how a reader tells the benchmark's tools in any agent's spelling
            traj["extra"] = dict(traj.get("extra") or {}, mcp_servers=[str(m.get("name")) for m in setup["mcp"] if m.get("name")])
        res = job.write_trial(trial, job=self.name, bench=self.bench, other=self.other, model=self.model, unit=unit,
                              t0=t0, t1=time.time(), produce=produce, score=score, exception=exc, calls=calls,
                              setup_end=p0 or time.time(), agent_ready=clock.get("ready"), agent_unready=clock.get("failed"),
                              checking=checking,
                              trajectory=traj, extra_logs=dict(logs or {}, **({"container-changes.txt": changes} if changes else {})),
                              environment=environment or "", retries=retry, retryable=retry_ok, serving=getattr(self, "serving", None),
                              cut=clock.get("cut"), network=self.narrowed(setup, env_def),
                              # its judge's and its simulated user's calls, each on a route of its own
                              role_calls={role: rl.calls(f"{tag}-{role}") for role in relay.ROLES} if rl is not None else None,
                              role_models={role: getattr(self, role + "_model") for role in relay.ROLES},
                              image=(box.image if box is not None else getattr(rl, "unit_image", "")) or "")
        install.prune(self.other, home)          # its declared caches: the trial is written, no one reads them now
        verdict = "error " + exc[0] if exc else f"reward {score.get('reward')}"
        self.say(f"  {unit}: {verdict}")
        self.said_unit(unit, score, exc, again)
        if self.feed is not None:
            self.feed.emit("trial.end", name, task=unit, agent=self.other["key"],
                           **job.feed_outcome(self.bench["score"]["kind"], score, exc),
                           **{k: v for k, v in (res.get("agent_result") or {}).items() if k in FEED_TOTALS},
                           durations=job.feed_durations(res))
        self.note_refusal(exc, calls)
        if exc and exc[0] == ledgers.ERROR and getattr(self, "_halt", None) is not None:
            with self._said:
                self._cut.append(self.attempt_name(unit, r))
            self._halt.set()
        elif exc and exc[0] == ledgers.UNIT_ERROR:
            with self._said:
                self._over.append(self.attempt_name(unit, r))     # its own cap: the others go on
        if exc and exc[0] == pacing.RATE_LIMITED:  # when it ended, and when the provider said to call again
            side = [c for x in ("judge", "simulator") for c in rl.calls(f"{tag}-{x}")] if rl is not None else []
            self._waits[name] = (time.time(), self.provider_ready(calls + side))
        # a try may follow: its image and its count of what it spent stay for it (``let_go`` when none does)
        self._held_images.pop(name, None)
        self._counted[name] = tag
        if image:
            self._held_images[name] = image
        if not (again < self.retries and self.retry_if(res) and not self._stopped.is_set()
                and not (getattr(self, "_halt", None) is not None and self._halt.is_set()) and not self.cap_spent(i, r)):
            self.let_go(name)                    # its rate limit's end stays: the next unit's pause reads it (``paced``)
        return res

    @staticmethod
    def provider_ready(calls: List[dict]) -> Optional[float]:
        """When the provider said its refused calls could come again
        (``Retry-After``, ``relay``): the latest; None when it never said."""
        said = [c["t1"] + c["retry_after"] for c in calls
                if c.get("status") == 429 and isinstance(c.get("retry_after"), (int, float)) and isinstance(c.get("t1"), (int, float))]
        return max(said) if said else None

    def cap_reached(self, rl, tag: str) -> Optional[tuple]:
        """A spending cap's refusal among a unit's calls - its agent's, its
        judge's or its simulated user's - as what the unit ends with: cut
        off by the run's own limit, never a miss, before its own; then the
        cap on its agent's model calls (``max_calls``). None without one."""
        if rl is None or (getattr(self, "ledger", None) is None and not self.max_calls):
            return None
        cuts = [f for f in (relay.failure(rl.calls(t)) for t in (tag, f"{tag}-judge", f"{tag}-simulator")) if f]
        return next((f for k in (ledgers.ERROR, ledgers.UNIT_ERROR, relay.CALLS_ERROR) for f in cuts if f[0] == k), None)

    def attempt_name(self, unit: str, r: int = 1) -> str:
        """A unit as the budget lists it: by its name, and its attempt when the run repeats its units."""
        return unit if self.repeat <= 1 else f"{unit} (attempt {r})"

    def budget(self, not_run: List[str]) -> Optional[dict]:
        """What ``result.json`` says of the run's spending cap: the cap,
        what was spent, what was booked for calls whose cost was never known
        (``unsettled_usd``, said only when there is some), whether the cap
        stopped the run, the units it cut off and those never begun. With a
        cap per unit, that cap and the units that reached it
        (``unit_max_usd``, ``over_unit``); ``max_usd`` is then None when the
        run itself had none. None for a run without a cap. A ledger that
        cannot be read: spent None (``unread`` says why), and the cap stopped
        the run only if it cut a unit off before."""
        if getattr(self, "ledger", None) is None:
            return None
        self.unread = None
        try:
            got = self.ledger.state()
        except ledgers.Unavailable as e:
            got = {"spent_usd": None, "unsettled_usd": 0.0, "held_usd": 0.0, "closed": False}
            self.unread = ledgers.unread(e, self.ledger.path)
        unsettled = round(got["unsettled_usd"] + got["held_usd"], 6)
        cut = getattr(self, "_cut", [])
        stopped = (bool(got["closed"]) or bool(cut)) and self.max_usd is not None     # only the run's cap stops a run
        return {"max_usd": self.max_usd, "spent_usd": None if got["spent_usd"] is None else round(got["spent_usd"], 6),
                **({"unsettled_usd": unsettled} if unsettled else {}), "stopped": stopped,
                "cut_off": list(dict.fromkeys(cut)), "not_run": list(dict.fromkeys(not_run)) if stopped else [],
                **({"unit_max_usd": self.unit_max_usd, "over_unit": list(dict.fromkeys(getattr(self, "_over", [])))}
                   if self.unit_max_usd is not None else {})}

    def note_refusal(self, exc: Optional[tuple], calls: Optional[List[dict]] = None) -> None:
        """A unit's end, counted toward the endpoint refusing the run: a wrong
        key or an unknown model fails every unit the same way, and running
        the rest only repeats it (with their containers and relays). So does
        a model whose context window the agent's first call already overflows:
        the unit's prompt and tools alone are longer. After
        ``REFUSED_IN_A_ROW`` such ends in a row, nothing more is begun."""
        if getattr(self, "_halt", None) is None:
            return
        first = bool(exc) and exc[0] == relay.CONTEXT_ERROR and \
            not any(c.get("status") == 200 and not c.get("side") for c in calls or [])
        with self._said:
            if exc and (exc[0] in REFUSALS or first):
                self._refused.append(exc)
                if len(self._refused) >= REFUSED_IN_A_ROW and self.halted is None:
                    self.halted = exc
                    self._halt.set()
            else:
                self._refused.clear()

    def said_unit(self, unit: str, score: Optional[dict], exc: Optional[tuple], retry: int = 0) -> None:
        """A unit's end, as a progress line: the i-th to end of the run's n,
        and how - passed or failed (a pass benchmark), scored, or the error.
        A retry's end takes the place of its try before, an error, which
        leaves the count (``unit retried``): the run's n counts attempts."""
        with self._said:
            if not retry:
                self._ended += 1
            i = self._ended
        if retry:
            self.progress.emit("unit", "retried", unit=unit)
        score = score or {}
        if exc:
            how = {"outcome": "error", "error": exc[0]}
        elif self.bench["score"]["kind"] == "pass":
            how = {"outcome": "passed" if score.get("reward") == 1.0 else "failed", "reward": score.get("reward")}
        else:
            how = {"outcome": "scored", "score": score.get("score", score.get("reward"))}
        self.progress.emit("unit", "done", i=i, of=self.n_units, unit=unit, **how)

    def unit_environment(self, setup: dict):
        """(name, definition) of the environment the unit asks for - its
        setup's ``environment``, else its dataset's - or (None, None), the base
        image. A name the benchmark does not declare is the driver's error."""
        try:
            return definitions.environment_of(self.bench, setup, self.ds)
        except ValueError as e:
            raise _Ended("EnvironmentSetupError", f"the unit's setup: {e}", retryable=False)

    def not_run(self, name: Optional[str], env_def: Optional[dict]) -> Optional[tuple]:
        """Why a unit cannot be run in its environment here, as (kind, said),
        or None. A secret it needs that is not set: the unit is not run, and
        that is no one's result (``EnvironmentSecretMissingError``, a setup
        error to the runs pages). An environment the local backend cannot
        give - anything but the base image, unless it says ``local_ok`` -
        refused the same way, for what would run in it (not a control)."""
        if name is None:
            return None
        if self.backend in ("local", "boat") and self.other["_kind"] not in ("control", "upstream") and not env_def.get("local_ok"):
            return ("EnvironmentSetupError", f"not run: the environment {name} needs the container backend "
                                             "(--backend container); it does not say local_ok")
        if self.backend == "boat":
            why = boat.refusal(env_def)
            if why:
                return ("EnvironmentSetupError", f"not run: the environment {name} {why}")
        missing = definitions.missing_secrets(env_def, self.licences)
        if missing:
            return ("EnvironmentSecretMissingError", "not run: needs " + ", ".join(missing))
        return None

    def first_probe(self) -> bool:
        """True once a run: its first unit checks its route to the public web,
        the check before the run having found the public web reachable."""
        with _PROBED:
            first = not getattr(self, "_probed", False)
            self._probed = True
        return first

    def driver_secrets(self) -> dict:
        """The secrets the benchmark's environments send to its driver
        (``to: driver``) that are set: in its process's environment, never in
        a request, so never in a log."""
        return driver_secrets(self.bench, self.licences)

    # -- the unit's relay, and where its process runs ------------------------
    def agent_licences(self, env_def: Optional[dict], rl) -> dict:
        """The variables the unit's environment gives the agent of its
        licences (``to: agent``): a key; a file's path, where it is mounted
        in a container (``rl.unit_binds``) or kept here; a server's address - in a
        container the one its forwarder answers at (``container.Unit``)."""
        inside = self.backend == "container"
        out = definitions.secret_values(env_def, self.licences, "agent", inside=inside)
        reach = getattr(rl, "reach", None) or {}
        for s in (env_def or {}).get("needs_secrets") or []:
            if inside and s.get("to") == "agent" and s.get("kind") == "server" and s["name"] in out:
                out[s["name"]] = reach.get(out[s["name"]], out[s["name"]])
        return out

    def agent_files(self, env_def: Optional[dict]) -> List[tuple]:
        """(where it is kept, its path inside) for each licence file the
        environment mounts into the agent's container."""
        out = []
        for s in (env_def or {}).get("needs_secrets") or []:
            h = self.licences.get(s["name"]) if s.get("to") == "agent" and s.get("kind") == "file" else None
            if h and s.get("path"):
                out.append((h["path"], s["path"]))
        return out

    def agent_servers(self, env_def: Optional[dict]) -> List[str]:
        """The licence servers the environment's agent must reach: host:port each."""
        out = []
        for s in (env_def or {}).get("needs_secrets") or []:
            h = self.licences.get(s["name"]) if s.get("to") == "agent" and s.get("kind") == "server" else None
            if h:
                out.append(h["value"])
        return out

    def narrowed(self, setup: dict, env_def: Optional[dict]) -> Optional[dict]:
        """What a trial records of the run's network tier: the tier, and the grants of its unit the tier
        narrowed, by ``network_requirements.GRANTS`` name - a licence server, a preparation's network (the
        task's, or the agent's own), the agent's public web, the task's internet, the check's network. None
        for a run with no tier."""
        tier = self.network
        if not tier:
            return None
        agent = self.other["_kind"] == "agent"
        check = setup.get("verify") if isinstance(setup.get("verify"), dict) else {}
        steps = [(setup.get("prepare"),), (self.other.get("prepare") if agent else None,),
                 (check, check.get("capture"), check.get("in_place"))]              # the check, and its own steps before it
        asks = [any(isinstance(step, dict) and bool(step.get("network")) for step in of) for of in steps]
        got = network_requirements.narrowed(tier, {
            "licence": bool(self.agent_servers(env_def)), "preparation": asks[0] or asks[1],
            "web": agent and bool((env_def or {}).get("network")), "internet": setup.get("internet") is True, "check": asks[2]})
        return {"tier": tier["tier"], **({"narrowed": got} if got else {})}

    def prices_record(self) -> Optional[dict]:
        """What the job's config keeps of its prices: the rows of the models
        it calls, each with its ``source`` (``list`` the public list, ``own``
        the user's own row, ``run`` this run's ``--price``), and where and
        when the list was fetched when a row is its. None when it has none."""
        rows = price_list.given(self.models_called(), self.prices)
        if not rows:
            return None
        doc, mine = price_list.load(), getattr(self, "run_prices", {})
        rows = {n: {**r, "source": "run" if n in mine else "own" if n in doc["own"] else "list"} for n, r in rows.items()}
        listed = doc["from"] and any(r["source"] == "list" for r in rows.values())
        return {**({"from": doc["from"], "on": doc["on"]} if listed else {}), "models": rows}

    def ledger_file(self) -> Optional[str]:
        """The file of the run's spending cap, for a relay; None without a cap."""
        led = getattr(self, "ledger", None)
        return led.path if led is not None else None

    def benchmark_calls(self) -> List[dict]:
        """Preflight and benchmark calls (embeddings or reranking), outside the agent's task usage."""
        calls = []
        for kind in ("relay-benchmark", "relay-preflight"):
            folder = os.path.join(self.job_dir, ".work", kind)
            for name in sorted(os.listdir(folder)) if os.path.isdir(folder) else []:
                if name.endswith(".jsonl"):
                    with open(os.path.join(folder, name)) as f:
                        calls += [json.loads(line) for line in f if line.strip()]
        return calls

    def compatibility(self) -> None:
        """Check only requests the integration can capture before its task starts.
        Every remaining role is explicitly unchecked; model-list lookup is not a
        claim of protocol, native-tool or image support."""
        from ..calls import preflight
        models = {role: model for role, model in (("agent", self.model if self.other["_kind"] != "control" else None),
                  ("judge", self.judge_model), ("simulator", self.simulator_model),
                  ("embeddings", self.embed_model), ("reranker", self.rerank_model)) if model}
        for model in self.models_called():
            if model not in models.values():
                models[f"side-{len(models)}"] = model
        requests = []
        if (self.bench.get("driver") or {}).get("preflight"):
            try:
                captured = self.driver().request("preflight", participant="setup" if self.upstream else self.other["_kind"],
                                                 setup=self.other["key"], model=self.asked, roles=list(models), timeout=300)
                requests = captured.get("requests", [])
            except jsonl.Failed as e:
                raise Refused(f"compatibility request capture failed: {e}") from e
        try:
            results = preflight.check(requests, models, base=self.base, key=self.key, key_header=self.key_header,
                                      folder=os.path.join(self.job_dir, ".work", "relay-preflight"),
                                      identity=[self.bench, self.other, self.bench_options, self.options],
                                      serving=self.serving, reasoning=self.reasoning, prices=self.prices,
                                      ledger=self.ledger_file(), timeout=min(self.call_seconds, 60),
                                      upstreams=getattr(self, "upstreams", {}))
        except preflight.Rejected as e:
            raise Refused(str(e)) from e
        for role, model in models.items():
            state = results.get(role)
            self.say(f"compatibility: {role} ({model}): " + (state if state else "not checked; no upstream request capture"))
        checked = [role for role in models if role in results]
        unchecked = [role for role in models if role not in results]
        detail = "; ".join((["Checked: " + ", ".join(checked)] if checked else []) +
                           (["Not checked: " + ", ".join(unchecked) + " (no upstream request capture)"] if unchecked else []))
        self.progress.emit("compatibility", detail=detail)

    def known_models(self) -> None:
        """Refused before anything is installed when the provider lists its
        models and one this run calls is not among them: every call to it
        would be refused the same way. A list that cannot be read checks
        nothing; the first refusals then stop the run (``note_refusal``). One
        refused with the key of a provider this run calls, the agent's or a
        role's own, is said and the run goes on: a key may call a model and
        not list them.
        A name's ``:suffix`` (OpenRouter's ``:nitro``, ``:floor``) routes the
        model it follows. A role's own provider (``role_providers``) is asked
        for that role's model alone."""
        if not self.base:
            return
        roles = getattr(self, "role_providers", {})
        own = {getattr(self, r + "_model", None) for r in roles}
        # the agent's provider: every model but one only a role on its own calls; a name both call is asked of both
        control = (getattr(self, "other", None) or {}).get("_kind") == "control"
        agents = {None if control else getattr(self, "model", None), getattr(self, "embed_model", None), getattr(self, "rerank_model", None),
                  *(getattr(self, r + "_model", None) for r in ("judge", "simulator") if r not in roles)}
        asked: Dict[tuple, List[str]] = {(self.provider, ""): [m for m in self.models_called() if m not in own or m in agents]}
        for role, p in roles.items():
            if getattr(self, role + "_model", None):
                asked.setdefault((p, role), []).append(getattr(self, role + "_model"))
        # side models go as asked: OpenRouter lists text-embedding-3-small as openai/text-embedding-3-small, among its embeddings
        side = set(((getattr(self, "other", None) or {}).get("model") or {}).get("side_models") or ())
        warned: List[str] = []
        for (provider, role), models in asked.items():
            env = self.role_env[role] if role else getattr(self, "provider_env", os.environ)
            try:
                listed = {m["id"] for m in providers.list_models(
                    provider, env, include_embeddings=not role and bool(getattr(self, "embed_model", None) or side), check_key=True)}
            except ValueError as e:
                listed = {m["id"] for m in getattr(e, "listed", ())}      # the list a refused key still got: names are checked
                if models and getattr(e, "key_refused", False):
                    whose = {"": "its", "judge": "the judge's", "simulator": "the user simulator's"}[role]
                    name, key = providers.label(provider, env), providers.record(provider, env)["key"]
                    # its key endpoint refused the key itself; a list refused may be all that key may not do
                    warned.append(f"{name} refused {whose} key: set {key} again in Settings" if hasattr(e, "listed") else
                                  f"{name} refused to list its models with {whose} key: check {key} in Settings")
                    self.say("warning: " + warned[-1])
                    self.progress.emit("models", detail="; ".join(warned), warning=True)      # a stage keeps one detail: every warning so far
            # Google lists gemini-x for models/gemini-x, and no tuned model
            unknown = [m for m in models if m not in listed and m.rpartition(":")[0] not in listed
                       and m.removeprefix("models/") not in listed and not m.startswith("tunedModels/")
                       and not (m in side and providers.served_as(m, provider) in listed)]
            if listed and unknown:
                raise Refused(f"{providers.label(provider, env)} lists no model {', '.join(unknown)}: check the name")

    def models_called(self) -> List[str]:
        """Every model this run's relays may send a call to, as sent: the
        run's, the judge's, the simulator's, an option's embeddings and the
        agent's side models. Any other name a caller asks for is replaced by
        the run's (``relay``), so these are all a run can be priced for."""
        models = ledgers.models(self.other, *(getattr(self, n, None) for n in ("model", "judge_model", "simulator_model", "embed_model")),
                                control=self.other.get("_kind") == "control")
        reranker = getattr(self, "rerank_model", None)
        return models + ([reranker] if reranker and reranker not in models else [])

    def unit_relay(self, tag: str, trial: str, setup: dict, env_def: Optional[dict] = None, own: bool = False):
        """The unit's own relay, started: in this process on the local
        backend, else a sidecar container. Either answers ``url`` (the
        driver's way in, on this machine), ``calls`` and ``stop``;
        ``unit_url`` is the address the agent or Module is given. ``own``:
        the unit runs in its own image (:meth:`own_box`), not one of the
        benchmark's layers on the base."""
        if not self.base:
            return None                          # a control with no judge: no model is called
        record = os.path.join(trial, ".work", "relay")
        # whether the relay keeps its agent's calls whole, and its bound: the class's defaults for a stand-in of a run
        keep = {"exchanges": getattr(self, "exchanges", Run.exchanges),
                "exchanges_max_mb": getattr(self, "exchanges_max_mb", Run.exchanges_max_mb),
                "reasoning": getattr(self, "reasoning", None)}
        side = tuple((self.other.get("model") or {}).get("side_models") or ())
        key_header = self.key_header
        upstreams = getattr(self, "upstreams", {})
        if self.backend in ("local", "boat") and not getattr(self, "relay_container", False):     # boat: the agent reaches it through its VM's tunnel
            rl = relay.Relay(self.base, self.key, record, prices=getattr(self, "prices", None), model=self.model, side_models=side,
                             key_header=key_header, ledger=self.ledger_file(), serving=getattr(self, "serving", None),
                             timeout=self.call_seconds, max_calls=self.max_calls, upstreams=upstreams, **keep).start()
            rl.unit_url = rl.url(tag)
            return rl
        routes = {tag + "-judge": self.judge_model} if self.judge_model else {}
        if self.simulator_model:
            routes[tag + "-simulator"] = self.simulator_model
        # each role's own provider as the relay's container reaches it: through its door when on this machine's loopback
        doors_of = getattr(self, "loopbacks", {})
        upstreams = {r: (doors_of[r].base if r in doors_of else b, k) for r, (b, k) in upstreams.items()}
        role_hosts = {n: ip for d in doors_of.values() for n, ip in d.hosts.items()}
        if getattr(self, "relay_container", False):
            door = getattr(self, "loopback", None)
            rl = container.Unit(self.name, tag, record, image=self.image, app=APP,
                                base=door.base if door else self.base, key=self.key, model=self.model,
                                routes=routes, side_models=side, key_header=key_header,
                                prices=price_list.given(self.models_called(), getattr(self, "prices", None)),
                                hosts={**(door.hosts if door else {}), **role_hosts} or None, ledger=self.ledger_file(),
                                serving=self.serving, max_calls=self.max_calls, timeout=self.call_seconds,
                                upstreams=upstreams, **keep).start()
            rl.unit_url = rl.url(tag)  # driver and agent run on this host, outside the relay container
            return rl
        doors, listeners = [], []
        if self.other["_kind"] == "agent" and mcp_machine.wanted(setup):
            # the benchmark's own servers run here, in the driver's environment; the agent reaches each
            # through a door of its own on the unit's network (mcp_machine), its entry the bridge
            work = os.path.join(trial, ".work")
            try:
                setup["mcp"], doors, listeners = mcp_machine.doors(self.bench, setup, install.driver_dir(self.bench),
                                                                   self.machine_env(trial), work, work)
            except mcp_machine.Unknown as e:
                raise _Ended("EnvironmentSetupError", f"the unit's setup: {e}", retryable=False)
        from ..backends import web_services
        try:
            doors.extend(web_services.doors(setup))
        except (ValueError, OSError) as e:
            for ln in listeners:
                ln.stop()
            raise _Ended("EnvironmentSetupError", f"the unit's web services: {e}")
        door = getattr(self, "loopback", None)
        probe = ((env_def or {}).get("network") or {}).get("probe") if self.other["_kind"] == "agent" else None
        tier = self.network                      # the run's: its proxy lets through the tier's destinations, unprobed
        rl = container.Unit(self.name, tag, record, image=self.image, app=APP, base=door.base if door else self.base, key=self.key,
                            model=self.model, routes=routes, side_models=side, key_header=key_header,
                            prices=price_list.given(self.models_called(), getattr(self, "prices", None)),   # a sidecar's argv: its models' rows
                            servers=self.agent_servers(env_def) if network_requirements.keeps_licences(tier) else [], doors=doors, hosts={**(door.hosts if door else {}), **role_hosts} or None,
                            ledger=self.ledger_file(), serving=getattr(self, "serving", None), max_calls=self.max_calls, upstreams=upstreams,
                            **keep, timeout=self.call_seconds if self.call_seconds != relay.TIMEOUT else None,
                            allow_direct=not own and not tier,
                            network_probe=probe, probe_now=bool(probe) and not tier and self.first_probe())
        rl.mcp_listeners = listeners
        try:
            try:
                rl.unit_image = self.setup_driver.image if self.setup_driver else "" if own else self.unit_image(setup)
            except container.Unavailable as e:
                raise _Ended("EnvironmentSetupError", f"the unit's environment: {e}")
            rl.unit_rw, rl.unit_files = container.mcp_mounts(setup.get("mcp") or [], trial)
            rl.unit_binds = self.agent_files(env_def)
            rl.start()
        except BaseException:
            for ln in listeners:
                ln.stop()
            raise
        rl.unit_url = rl.inside(tag)
        return rl

    def machine_env(self, trial: str) -> dict:
        """The environment of a benchmark's MCP server run on this machine
        (``mcp_machine``): the driver's, less its secrets - the agent may see
        it on the local backend - with a home of its own in the trial."""
        home = os.path.join(trial, ".work", "mcp-home")
        os.makedirs(home, exist_ok=True)
        drv = install.driver_dir(self.bench)
        extra = install.process_env(definitions.driver_install(self.bench), drv, home) if drv else {}
        return base_env(home, {**extra, "NULLIUS_UPSTREAM": self.up or "", "NULLIUS_DATASET": self.data or "",
                               "NULLIUS_DATASET_ID": self.ds["id"], "PYTHONDONTWRITEBYTECODE": "1",
                               **option_env(getattr(self, "bench_options", {})), **data_env(), **self.embeddings_env(),
                               **limits.environment(getattr(self, "constraints", {}))})

    def embeddings_env(self) -> dict:
        """The driver's (and its MCP servers') search calls: one OpenAI base URL, with embeddings
        and reranking pinned separately. Nothing when the selected search calls no model."""
        if getattr(self, "bench_relay", None) is None:
            return {}
        return {"OPENAI_BASE_URL": self.bench_relay.url(self.embeddings_tag(), model=self.rerank_model or self.embed_model,
                                                       embeddings=self.embed_model if self.rerank_model else None),
                "OPENAI_API_KEY": relay.PLACEHOLDER_KEY}

    def embeddings_tag(self) -> str:
        """This thread's route on the benchmark's relay. A driver serves one thread, one unit at a time: what
        it was refused there is that unit's, never one running beside it."""
        return f"embeddings-{threading.get_ident()}"

    def unit_image(self, setup: dict) -> str:
        """The image a unit runs in (``container.image_for``); the first unit
        to ask for an environment says its build - or that it is there
        already - as a stage of its own."""
        work = os.path.join(self.job_dir, ".work")
        name, _ = definitions.environment_of(self.bench, setup, self.ds)
        with self._said:
            first = name is not None and name not in self._envs
            self._envs.add(name)
        if not first:
            return container.image_for(self.bench, setup, self.ds, work)
        tag = container.env_tag(self.bench, name, self.image)
        with self.progress.stage("environment", cached=container.present(tag), start=f"building {tag}", name=name):
            return container.image_for(self.bench, setup, self.ds, work)

    @staticmethod
    def scope_ready(wanted: dict, refuse: bool = True) -> dict:
        """What a scope gives each process the run starts here: ``wanted``, once
        systemd here was seen to hold each cap of it (``constraints.scope_check``);
        refused otherwise. Without ``refuse`` (the container backend: the caps
        hold on its containers, and only its drivers run here) a driver no
        scope holds runs unlimited instead. Without a scope, ``cpu_set`` stays
        the run's affinity (``constraints.confine``), and nothing is wrapped."""
        if not wanted:
            return {}
        found = limits.scope_check(wanted)
        lost = [k for k in wanted if not limits.BY_KEY[k].machine and k not in found["enforced"]]
        if lost and refuse:
            raise Refused("systemd does not enforce on this machine's processes " + "; ".join(
                f"{limits.BY_KEY[k].label} ({found['why'] or limits.explain(k, wanted[k], found['refused'][k], scope=True)})" for k in lost))
        return {} if found["why"] else wanted

    def place(self, rl, cmd: List[str], env: dict, workdir: str, home: str, interactive: bool = True, box=None):
        """A unit's command and environment as they are started: on the local
        backend in a systemd scope when the machine sets caps
        (``constraints.wrap``); in a container, ``docker run`` on the unit's network,
        with the folders it reads at their own paths and the image's ``PATH``
        behind the install's. The secrets its environment sends the agent
        (``to: agent``) are added to its environment - in a container passed by
        name, never on an argument list. In an own image (``box``), ``docker
        exec`` in the unit's container, the image's own ``PATH`` first - the
        task's programs are the task's - then the install's and the runtimes'."""
        env = dict(env, **(getattr(rl, "unit_secrets", None) or {}))
        env.update(getattr(rl, "network_env", {}))
        if box is not None:
            inside = {**box.env, **{k: v for k, v in env.items() if k not in container.HOST_ONLY},
                      **getattr(box, "agent_proxy", {})}
            path = ":".join(([box.env["PATH"]] if "PATH" in box.env else []) + [box.path]
                            + install.bin_dirs(self.inst) + [d + "/bin" for _, d in box.runtimes.values()])
            inside["NULLIUS_TASK_PATH"] = ":".join(p for p in (box.env.get("PATH"), box.path) if p)
            inside["IS_SANDBOX"] = "1"  # Harbor's marker: root agents are inside a task sandbox.
            argv = box.exec_argv(container.in_runtime(cmd, box.runtimes), inside, path, interactive=interactive)
            return argv, container.program_env(inside)
        if self.backend == "local":
            return limits.wrap(cmd, env, getattr(self, "scope_limits", {}))
        ws = os.path.join(os.path.dirname(home), "workspace")
        if self.backend == "boat":
            try:
                return self.boat.place(cmd, env, workdir, inst=self.inst, owned=[ws, home], relay_url=rl.unit_url if rl is not None else None, local=KEEP)
            except boat.Unavailable as e:
                raise _Ended("EnvironmentSetupError", str(e))
        # What the agent's container sees: its workspace and home, its own
        # install and definition, and the files its MCP servers need - never
        # this application's folder (its .env holds the keys) nor the
        # benchmark's (its data holds the answers).
        mounted = container.mounts([ws, home, *getattr(rl, "unit_rw", [])],
                                   [self.inst, self.other.get("_here")],
                                   getattr(rl, "unit_files", []))
        env = dict(env, PATH=os.pathsep.join(install.bin_dirs(self.inst) + [container.IMAGE_PATH]))
        return rl.wrap(list(cmd), env, workdir, mounted, image=rl.unit_image, interactive=interactive,
                       binds=getattr(rl, "unit_binds", []))

    # -- a control: nothing, or the benchmark's own reference -----------------
    def control_answer(self, unit, ws, box=None, name: str = "") -> str:
        """``nop`` answers "" and leaves the workspace as setup left it;
        ``oracle`` is the driver's ``oracle`` - its answer, and whatever it
        wrote into the workspace, or, in an own image (``box``), the step its
        reply names (``solve``: the reference solution copied in and run in
        the unit's container). Either goes to ``score`` as an agent's answer
        would; a Module benchmark's skips ``produce``."""
        if self.other["key"] != "oracle":
            return ""
        try:
            reply = self.driver().request("oracle", unit=unit, dir=ws, timeout=self.phase_limit("agent", DRIVER_SECONDS))
        except jsonl.Failed as e:
            raise _Ended("NonZeroAgentExitCodeError", "the benchmark's oracle: " + str(e), retryable=not isinstance(e, jsonl.NoReply))
        if reply.get("solve") is not None:
            if box is None:
                raise _Ended("NonZeroAgentExitCodeError", "the benchmark's oracle: solve runs in an own image, and this unit has none",
                             retryable=False)
            if name:                             # the reference solution, run under its own limit
                self.phase(name, unit, "agent_run", self.step_limit("agent", reply["solve"]))
            done = self.in_box(box, reply["solve"], collect=False, what="the benchmark's oracle")
            os.makedirs(os.path.join(os.path.dirname(ws), "agent"), exist_ok=True)
            with open(os.path.join(os.path.dirname(ws), "agent", "solve.txt"), "w") as f:
                f.write(done["output"])
            if done["timed_out"] or done["exit"] != 0:
                raise _Ended("AgentTimeoutError" if done["timed_out"] else "NonZeroAgentExitCodeError", "the benchmark's oracle: its solution "
                             + ("did not end in time" if done["timed_out"] else f"ended with exit {done['exit']}"),
                             retryable=not done["timed_out"])
        return str(reply.get("answer") or "")

    # -- an own image: the unit's container ------------------------------------
    @contextmanager
    def unit_vm(self, ws: str, home: str, trial: str, setup: dict):
        """On the boat backend, the unit's VM while its agent or Module runs (``boat.Backend.unit``),
        living as long as its work may take: an agent's limit is its whole unit's, a Module's each add's and recall's."""
        if getattr(self, "boat", None) is None:
            yield
            return
        plan = setup.get("memory") or {}
        requests = 1 if self.other["_kind"] == "agent" else max(1, len(plan.get("add") or []) + len(plan.get("recall") or []))
        try:
            with self.boat.unit(trial, ws, home, stopped=self.cancellation, inst=self.inst, here=self.other.get("_here"),
                                seconds=self.agent_limit(setup) * requests):
                yield
        except boat.Unavailable as e:
            raise _Ended("EnvironmentSetupError", str(e))

    @contextmanager
    def agent_internet(self, setup: dict, box, rl, trial: str):
        """The benchmark's task policy, never a run option: a public-address proxy
        during the agent or reference solution, removed before any verification.
        Internal relay/server aliases stay direct; failed and cancelled work closes
        the same door and keeps its traffic record in ``agent/egress.log``."""
        if not setup.get("internet"):
            yield
            return
        try:
            try:
                box.online()
                box.agent_proxy = container.proxy_env(rl.direct() if isinstance(rl, container.Unit) else [container.RELAY_ALIAS])
            except (container.Unavailable, ValueError) as e:
                raise _Ended("EnvironmentSetupError", f"the task's internet access: {e}")
            yield
        finally:
            box.agent_proxy = {}
            try:
                try:
                    said = box.egress_said()
                    if said:
                        out = os.path.join(trial, "agent")
                        os.makedirs(out, exist_ok=True)
                        with open(os.path.join(out, "egress.log"), "w") as f:
                            f.write(said)
                finally:
                    box.offline()
            except container.Unavailable as e:
                raise _Ended("VerifierError", f"the task's internet access could not be closed: {e}")

    def own_box(self, tag: str, setup: dict, rl, home: str):
        """The unit's own container, started (``container.Box``): the image its
        setup names, built or pulled on first use and said as a stage, with
        the setup's ``mount``; for an
        agent, its install, definition, home and runtimes mounted, and each
        runtime shown to start in the image - a unit where one cannot (a
        glibc runtime in a musl image) is not run, which is no one's result."""
        spec = setup.get("image")
        bad = container.spec_problems(spec)
        bad += container.task_env_problems(setup.get("env", {}), (self.other.get("model") or {}).get("env", {}))
        if setup.get("verify") is not None:
            bad += ["verify." + p for p in container.step_problems(setup["verify"], collect=True)]
        if setup.get("prepare") is not None:
            bad += ["prepare." + p for p in container.step_problems(setup["prepare"], collect=False)]
        if setup.get("mount") is not None:
            bad += container.mount_problems(setup["mount"])
        if setup.get("workdir") is not None and not (isinstance(setup["workdir"], str) and setup["workdir"].startswith("/")):
            bad.append("workdir: an absolute path inside the image")
        if bad:
            raise _Ended("EnvironmentSetupError", "the unit's setup: " + "; ".join(bad), retryable=False)
        why = container.unusable()
        if why:
            raise _Ended("EnvironmentSetupError", f"not run: its own image needs docker, and {why}", retryable=False)
        box = counted = None
        try:
            image = counted = self.own_image(spec)
            if self.other["_kind"] == "agent" and self.other.get("prepare_image"):
                image = self.prepare_agent_image(image, setup, os.path.dirname(home))
            cfg = container.image_config(image)
            volumes = {container.within(self.up or self.bench["_here"], src): inside for src, inside in (setup.get("mount") or {}).items()}
            mounted, runtimes = [], {}
            if self.other["_kind"] == "agent":
                # as on the base: the unit home, install, definition, and MCP files, and what it runs on, under /opt/nullius
                mounted = container.mounts([home, *getattr(rl, "unit_rw", [])],
                                           [self.inst, self.other.get("_here")],
                                           getattr(rl, "unit_files", []))
                runtimes = self.runtimes
            box = container.Box(self.name, tag, image, workdir=setup.get("workdir") or cfg["workdir"], path=cfg["path"],
                                network=rl.names["network"] if isinstance(rl, container.Unit) else None,
                                mounted=mounted, runtimes=runtimes, app=APP, env=setup.get("env"), volumes=volumes,
                                task={k: spec[k] for k in ("cpus", "memory_mb") if k in spec},
                                keep_entrypoint=spec.get("keep_entrypoint", False)).start()
            for name in runtimes:
                why = box.runtime_problem(name)
                if why:
                    raise _Ended("EnvironmentSetupError", "not run: " + why, retryable=False)
            return box
        except (container.Unavailable, ValueError, OSError) as e:
            if box is not None:
                box.stop()
            ended = _Ended("EnvironmentSetupError", f"the unit's own image: {e}")
            ended.image = counted                # no box: its unit holds or releases the image by this
            raise ended
        except _Ended as e:
            box.stop()
            e.image = counted
            raise

    def prepare_agent_image(self, image: str, setup: dict, trial: str) -> str:
        """Build the agent's upstream Dockerfile before starting an own-image unit."""
        out = os.path.join(trial, "agent")
        os.makedirs(out, exist_ok=True)
        command = install.words(self.other["prepare_image"],
                                {"here": self.other["_here"], "install": self.inst, "image": image})
        # Only the task's configuration, not the run's model environment or credentials.
        env = {"PATH": os.defpath, **{k: v for k, v in setup.get("env", {}).items() if k != "PATH"}}
        try:
            result = run_group(command, 60, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                               text=True, stopped=self.cancellation)
            with open(os.path.join(out, "prepare-image.txt"), "w") as f:
                f.write(result.stderr)
            if result.returncode:
                raise container.Unavailable(f"agent image configuration exited {result.returncode}: {result.stderr[-1000:]}")
            if not result.stdout.strip():
                return image
            # Use the existing content-addressed image builder and retain its exact input.
            with tempfile.TemporaryDirectory() as root:
                context = os.path.join(root, "image")
                os.mkdir(context)
                for folder in (context, out):
                    with open(os.path.join(folder, "Dockerfile"), "w") as f:
                        f.write(result.stdout)
                return container.own_image(self.other, {"build": "image"}, root, out)
        except subprocess.TimeoutExpired as e:
            raise container.Unavailable("agent image configuration timed out") from e

    @staticmethod
    def box_changes(box) -> Optional[str]:
        """What changed in the unit's container since its image - the work
        itself, where the workspace is the container's: the trial keeps it
        (``agent/container-changes.txt``)."""
        try:
            return box.diff()
        except container.Unavailable:
            return None

    def release_image(self, image: str) -> None:
        """A unit is done with its own image: with ``remove_images``, removed
        when no other unit is using it and this run fetched it
        (``container.drop_image``)."""
        with self._said:
            left = self._image_users.get(image, 1) - 1
            if left > 0:
                self._image_users[image] = left
                return
            self._image_users.pop(image, None)
        if not self.keep_images and container.fetched(image):
            container.drop_image(image)

    def own_image(self, spec: dict) -> str:
        """The image an own-image unit names, built or pulled the first time
        a unit asks for it (``container.own_image``) - said as a stage then, or
        that it is there already."""
        root = self.up or self.bench["_here"]
        tag = spec.get("pull") or container.own_tag(self.bench, spec["build"], container.within(root, spec["build"]))
        work = os.path.join(self.job_dir, ".work")
        with self._said:
            first = tag not in self._envs
            self._envs.add(tag)
            self._image_users[tag] = self._image_users.get(tag, 0) + 1
        seconds = self.phase_limit("image", IMAGE_SECONDS)
        try:
            if not first:
                return container.own_image(self.bench, spec, root, work, timeout=seconds)
            with self.progress.stage("environment", cached=container.present(tag),
                                     start=("pulling " if spec.get("pull") else "building ") + tag, name=tag):
                return container.own_image(self.bench, spec, root, work, timeout=seconds)
        except BaseException:                    # not got: this unit is not one of its users
            self.release_image(tag)
            raise

    def in_box(self, box, step: dict, *, collect: bool, what: str, out: Optional[str] = None) -> dict:
        """A step (``verify``, ``solve``) run in the unit's container. For the
        check (``collect``), what the agent left running is stopped first
        (``container.Box.settle``) - unless the step keeps it
        (``keep_processes``) - and what was stopped kept in ``out``
        (``stopped.txt``). Then its files are copied in from the upstream and the ones
        the driver gives by their text written in (``write``), a
        way out to public addresses given when it asks for the network
        (``container.Box.online``: a proxy, named to the command alone), and
        its command run in the working directory."""
        bad = container.step_problems(step, collect=collect)
        if bad:
            raise _Ended("VerifierError" if collect else "NonZeroAgentExitCodeError", f"{what}: " + "; ".join(bad))
        root = self.up or self.bench["_here"]
        try:
            if collect and not step.get("keep_processes"):
                stopped = box.settle()
                if stopped and out:
                    with open(os.path.join(out, "stopped.txt"), "w") as f:
                        f.write("".join(s + "\n" for s in stopped))
            for src, dest in (step.get("copy") or {}).items():
                box.copy_in(container.within(root, src), dest)
            for dest, text in (step.get("write") or {}).items():
                box.write_in(dest, text)
            env = box.online() if step.get("network") else (getattr(box, "agent_proxy", None) if not collect else None)
            if step.get("collect"):
                box.run(["mkdir", "-p", step["collect"]], 60, user="0")
            return box.run(step["run"], self.step_limit("verify" if collect else "agent", step), env=env)
        except (container.Unavailable, ValueError) as e:
            raise _Ended("VerifierError" if collect else "NonZeroAgentExitCodeError", f"{what}: {e}")

    def prepare(self, step: dict, box, trial: str, *, agent: bool = False) -> None:
        """The benchmark's preparation of the unit's container (``prepare``),
        before the agent or a control starts: what the task's own harness adds
        to every image (Terminal-Bench's tmux). Its files copied and written
        in, its command run as root - with a way out, when it asks for the
        network, through the check's proxy (``container.Box.online``) - then
        that proxy removed and shown gone (``Box.offline``) and whatever it
        left running stopped (``Box.settle``): the agent starts with no way
        out but its model, as it would have without one. Its output and what
        the proxy let through are kept (``setup/prepare.txt``,
        ``setup/egress.log``). Any failure, closing the way out included, is
        the environment's (``EnvironmentSetupError``), never the agent's.

        With ``agent=True``, resolve files and command slots from the agent's
        definition and install, preserving separate evidence under ``agent/``.
        The preparation receives no model configuration or provider key."""
        out = os.path.join(trial, "agent" if agent else "setup")
        os.makedirs(out, exist_ok=True)
        root = self.other["_here"] if agent else self.up or self.bench["_here"]
        who = "agent" if agent else "benchmark"
        command = install.words(step["run"], {"here": root, "install": self.inst}) if agent else step["run"]
        done = None
        try:
            for src, dest in (step.get("copy") or {}).items():
                box.copy_in(container.within(root, src), dest)
            for dest, text in (step.get("write") or {}).items():
                box.write_in(dest, text)
            try:
                env = box.online() if step.get("network") else None
                if agent:
                    task_env = getattr(box, "env", {})
                    path = ":".join(p for p in (task_env.get("PATH"), getattr(box, "path", None)) if p)
                    env = {**task_env, **({"PATH": path} if path else {}), **(env or {})}
                done = box.run(command, self.step_limit("setup", step), user="0", env=env)
            finally:
                try:
                    said = box.egress_said()
                    if said:
                        with open(os.path.join(out, "prepare-egress.log" if agent else "egress.log"), "w") as f:
                            f.write(said)
                finally:
                    box.offline()
                    box.settle()
        except (container.Unavailable, ValueError, OSError) as e:
            raise _Ended("EnvironmentSetupError", f"the {who}'s preparation: {e}")
        finally:
            if done is not None:
                with open(os.path.join(out, "prepare.txt"), "w") as f:
                    f.write(done["output"])
        if done["exit"] != 0:
            raise _Ended("EnvironmentSetupError", f"the {who}'s preparation "
                         + ("did not end in time" if done["timed_out"] else f"ended with exit {done['exit']}")
                         + ": " + done["output"].strip()[-300:], retryable=not done["timed_out"])

    def verify(self, step: dict, box, trial: str, *, folder: str = "verifier", allow_timeout: bool = False, separate_files: bool = False) -> dict:
        """The benchmark's check, run in the unit's container once the agent
        has ended (``in_box``), what it collects copied out into the trial's
        ``verifier/`` and its output kept there (``test-stdout.txt``, and what
        its proxy let through and refused, ``egress.log``): what ``score`` is
        sent as ``verified``, the folder to read the rest from. With ``capture``,
        only captured files cross into a fresh box; ``in_place`` keeps the
        original check beside the fresh result."""
        bad = container.step_problems(step, collect=True)
        if bad:
            raise _Ended("VerifierError", "the benchmark's check: " + "; ".join(bad))
        if "capture" in step:
            out = os.path.join(trial, folder)
            capture = self.verify(step["capture"], box, out, folder="capture", separate_files=True)
            if capture["exit"] != 0 or not capture["collected"]:
                raise _Ended("VerifierError", "the benchmark's capture failed or its folder is missing")
            original = None
            fresh = None
            try:
                box.offline()
                if "in_place" in step:
                    original = self.verify(step["in_place"], box, out, folder="in-place", allow_timeout=True)
                    box.offline()
                fresh = box.fresh()
                fresh.copy_in(capture["dir"], step["capture"]["collect"])
                done = self.verify({k: v for k, v in step.items() if k not in ("capture", "in_place")}, fresh, trial)
                done["capture"] = capture
                if original is not None:
                    done["in_place"] = original
                return done
            except (container.Unavailable, ValueError, OSError) as e:
                raise _Ended("VerifierError", "the fresh check: " + str(e))
            finally:
                if fresh is not None:
                    fresh.stop()
        out = os.path.join(trial, folder)
        os.makedirs(out, exist_ok=True)
        try:
            done = self.in_box(box, step, collect=True, what="the benchmark's check", out=out)
        finally:
            said = box.egress_said()
            if said:
                with open(os.path.join(out, "egress.log"), "w") as f:
                    f.write(said)
        with open(os.path.join(out, "test-stdout.txt"), "w") as f:
            f.write(done["output"])
        files = os.path.join(out, "files") if separate_files else out
        collected = box.copy_out(step["collect"], files) if step.get("collect") else False
        if done["timed_out"] and not allow_timeout:
            raise _Ended("VerifierError", "the benchmark's check did not end in time: "
                         + done["output"].strip()[-300:], retryable=False)
        return {"exit": done["exit"], "timed_out": done["timed_out"], "output": done["output"][-4000:],
                "dir": files, "collected": collected}

    # -- an agent, over ACP ----------------------------------------------------
    def simulator(self, rl, tag: str) -> dict:
        """What a ``turn`` request carries when a model plays the benchmark's
        user: that model's route on the unit's relay, recorded beside the
        unit's calls (``<tag>-simulator``) and never counted as the agent's."""
        if not self.simulator_model:
            return {}
        return {"simulator": {"model": self.simulator_model, "key": relay.PLACEHOLDER_KEY,
                              "base_url": rl.url(tag + "-simulator", model=self.simulator_model)}}

    def judge(self, rl, tag: str) -> dict:
        """What a ``score`` request carries when the benchmark is graded by a
        model - and every ``turn`` too, for a driver whose upstream grades the
        conversation as it ends: that model's route on the unit's relay."""
        if not self.judge_model:
            return {}
        return {"judge": {"model": self.judge_model, "base_url": rl.url(tag + "-judge", model=self.judge_model),
                          "key": relay.PLACEHOLDER_KEY}}

    def phase_limit(self, phase: str, default: float) -> float:
        """A phase's time limit: the run's own (``timeouts``) when it sets one, else ``default``."""
        return self.timeouts.get(phase) or default

    def step_limit(self, phase: str, step: dict) -> float:
        """A step's time limit in the unit's container (``prepare``, ``solve``, ``verify``): the run's own
        for its phase, else the step's ``seconds``, else the run's ``turn_seconds``."""
        return float(self.timeouts.get(phase) or step.get("seconds") or self.turn_seconds)

    def agent_limit(self, setup: dict) -> float:
        """How long the agent's whole work on a unit may take, every turn of a conversation included:
        the run's own (``timeouts["agent"]``), else the unit's when its ``setup`` names one
        (``agent_seconds``: a task that declares its agent timeout),
        else the run's ``turn_seconds``."""
        if self.timeouts.get("agent"):
            return self.timeouts["agent"]
        own = setup.get("agent_seconds") if isinstance(setup, dict) else None
        if isinstance(own, (int, float)) and not isinstance(own, bool) and 0 < own <= MAX_AGENT_SECONDS:
            return float(own)
        return self.turn_seconds

    def scored_cuts(self) -> frozenset:
        """The cuts after which a unit an agent ran is still scored, as its benchmark declares them
        (``limits.scored_cuts``): none for any other participant, nor for a benchmark that declares none. Only an
        agent over a session is cut (:meth:`drive_agent`); one started as a command keeps the errors."""
        if not self.over_acp():
            return frozenset()
        return frozenset((self.bench.get("limits") or {}).get("scored_cuts") or ())

    def cut_of(self, watch: Optional[CutWatch], rl, tag: str) -> Optional[str]:
        """What cut an agent's turn that its ``watch`` ended, or that ran past the agent's time: ``calls``, ``end`` or
        ``time``, when its benchmark scores that cut. None for a unit that stays an error, as it is without the
        declaration: a cut the benchmark does not score; a time that ran out while the provider refused the agent's
        last call (the unit is tried again); a unit where nothing moved, no model call answered and no step counted."""
        if watch is None:
            return None
        by = watch.by or (watch.capped() if "calls" in watch.kinds and watch.refused() else None)
        if by is None and "end" in watch.kinds and watch.loop_ended():
            by = "end"                           # its time ran out within the grace: the benchmark's end came first
        if by is not None or "time" not in watch.kinds:
            return by
        calls = rl.calls(tag)
        if relay.failure(calls, agent=True) is not None:
            return None
        if not any(c.get("status") == 200 and not c.get("side") for c in calls) and not watch.steps():
            return None
        return "time"

    def drive_agent(self, unit, ws, home, tag, setup, transcript, rl, box=None, name="", clock=None):
        """The agent over ACP, its session's ``cwd`` the unit's workspace - in
        an own image (``box``), the container's working directory, which this
        machine does not see. Files are served (``acp.Client(fs=)``) only to an
        agent running here: one in a container has its workspace mounted, and
        serving it from this machine would let it swap a folder for a link
        between the check and the open and reach any file of the user's.
        An agent run through its CLI (``start.command``) gets the same session
        and turns from :class:`cli.Client`, each prompt one run of its command.
        ``clock`` gets when its setup ended: ``ready``, its session open, or
        ``failed``, its start over with none (it never answered, it exited, the
        run was stopped); and ``cut``, what cut its work short (:meth:`cut_of`)
        when its benchmark scores that cut: its turn then ends as at a timeout,
        and the unit goes on to its score."""
        a = self.other
        env = agent_env(a, self.inst, home, rl.unit_url, self.model, self.options)
        log = os.path.join(os.path.dirname(ws), "agent", "agent.log")
        os.makedirs(os.path.dirname(log), exist_ok=True)
        over_acp = "acp" in a["start"]
        if over_acp:
            cmd = install.words(a["start"]["acp"], {"here": a["_here"], "install": self.inst})
            if self.backend == "local":              # inside a container, its own PATH finds it
                cmd[0] = shutil.which(cmd[0], path=env["PATH"]) or cmd[0]
            cmd, env = self.place(rl, cmd, env, ws, home, box=box)
            c = acp.Client(cmd, env, log, cwd=ws, grant=True, fs=box is None and self.backend == "local", stopped=self.cancellation)
        else:
            c = self.cli_client(a, env, ws, home, log, rl, box)
        events: List[dict] = []
        kinds, cut = self.scored_cuts(), None
        record = getattr(rl, "dir", None)
        watch = CutWatch(kinds, os.path.dirname(ws), os.path.join(record, tag + ".jsonl") if record else None,
                         setup.get("progress")) if kinds else None
        try:
            try:
                try:
                    c.start()
                    sid = c.new_session(box.workdir if box is not None else ws, setup.get("mcp") or [])
                except TimeoutError as e:
                    # the agent never answered its start: this unit's setup failed, not the run
                    raise _Ended("AgentSetupTimeoutError", f"the agent did not answer {e} in time ({c.tail()})")
                if clock is not None and over_acp:
                    clock["ready"] = time.time()
                prompt = setup["prompt"]
                answer = ""
                limit = self.agent_limit(setup)
                if over_acp:                     # a CLI has no start of its own: its unit said its run began
                    self.phase(name, unit, "agent_run", limit)
                deadline = time.monotonic() + limit

                def left() -> float:
                    rest = deadline - time.monotonic()
                    if rest <= 0:
                        raise acp.Timeout(f"the agent did not end its work in {int(limit)} s", [])
                    return rest
                # a conversation's turns carry its simulated user's route and its judge's (each when it has one)
                sim = dict(self.simulator(rl, tag), **self.judge(rl, tag)) if "agent.conversation/v1" in self.bench["needs"] else {}
                opened = True
                if self.simulator_model and "agent.conversation/v1" in self.bench["needs"]:
                    # The simulated user speaks first: the first turn, asked with nothing said yet,
                    # follows setup's prompt (what the agent is told before anyone speaks).
                    first = self.driver().request("turn", unit=unit, dir=ws, transcript=[], timeout=600, **sim, **self.attempt_kw())
                    opened = not first.get("done")
                    if opened:
                        prompt = prompt + "\n\n" + first["message"]
                if opened:
                    self.task_given(unit, ws, rl, tag)    # before the first prompt: the window from the session's start closes
                if watch is not None:
                    watch.start()
                for n in range(self.max_turns if opened else 0):
                    transcript.append({"role": "user", "text": prompt})
                    try:
                        turn = c.prompt(sid, prompt, timeout=left(), **({"cut": watch.event} if watch is not None else {}))
                    except acp.Timeout as e:     # said as the whole work's limit, not the seconds this turn had left
                        raise acp.Timeout(f"the agent did not end its work in {int(limit)} s", e.events) from e
                    answer = turn.text
                    transcript.append({"role": "agent", "text": turn.text, "stop": turn.stop})
                    if watch is not None and "calls" in kinds and watch.refused():
                        cut = watch.capped()     # it ended its turn once the cap refused its next call
                        break
                    if "agent.conversation/v1" not in self.bench["needs"]:
                        break
                    # asked after the last allowed turn too: the driver hears the agent's last reply there
                    nxt = self.driver().request("turn", unit=unit, dir=ws, transcript=transcript, timeout=600, **sim, **self.attempt_kw())
                    if nxt.get("done") or n == self.max_turns - 1:
                        break
                    left()                       # the simulated user's time is the conversation's too
                    prompt = nxt["message"]
                    if nxt.get("restart"):
                        # the upstream started its conversation again (its own retry of an attempt that
                        # raised): a new session, told what it was told before anyone spoke
                        sid = c.new_session(box.workdir if box is not None else ws, setup.get("mcp") or [])
                        prompt = setup["prompt"] + "\n\n" + prompt
                events = c.events
            except acp.Timeout as e:
                events = c.events
                if clock is not None:
                    clock["cut_at"] = time.time()
                cut = self.cut_of(watch, rl, tag)
                if cut is None:
                    raise _Ended("AgentTimeoutError", str(e), job.trajectory_from_events(events, rl.calls(tag), a, self.model, f"{self.name}/{unit}"))
            except acp.AgentFailed as e:
                events = c.events
                cut = watch.capped() if watch is not None and "calls" in kinds and watch.refused() else None
                if cut is None:                  # an agent that ends once the cap refused its next call is cut by the cap
                    raise _Ended("NonZeroAgentExitCodeError", str(e), job.trajectory_from_events(events, rl.calls(tag), a, self.model, f"{self.name}/{unit}"))
            except TimeoutError as e:
                events = c.events               # a later request the agent never answered (a new session)
                raise _Ended("AgentTimeoutError", f"the agent did not answer {e} in time",
                             job.trajectory_from_events(events, rl.calls(tag), a, self.model, f"{self.name}/{unit}"))
            except jsonl.Failed as e:
                raise _Ended("VerifierError", "the benchmark's next turn: " + str(e), retryable=not isinstance(e, jsonl.NoReply))
        finally:
            if watch is not None:
                watch.stop()
            if clock is not None and over_acp and "ready" not in clock:
                clock["failed"] = time.time()            # its start ended with no session: all of it was its setup
            c.close()
        if cut is not None and clock is not None:
            clock["cut"] = cut
        raw = "".join(json.dumps(e) + "\n" for e in events)
        return answer, job.trajectory_from_events(events, rl.calls(tag), a, self.model, f"{self.name}/{unit}"), \
            {"acp.jsonl": raw} if over_acp else {}

    def cli_client(self, a, env, ws, home, log, rl, box=None) -> cli.Client:
        """The agent through its CLI: each prompt one run of its ``start.command``, then of its
        ``start.resume``, placed as its ACP command would be, with no stdin. Its answer is what it
        printed, whatever the bytes; its session's MCP servers are the file ``{mcp}``, in its home.
        Each run ends whole: its group, what it started in a session of its own (``acp.reap``), and,
        ended early, its container."""
        mcp = os.path.join(home, ".nullius", "mcp.json")
        tag = os.urandom(16).hex()

        def run(which, prompt, timeout, stopped):
            # the prompt last: a "{mcp}" it holds is the prompt's own
            cmd = install.words(a["start"][which], {"here": a["_here"], "install": self.inst, "mcp": mcp, "prompt": prompt})
            if self.backend == "local":
                cmd[0] = shutil.which(cmd[0], path=env["PATH"]) or cmd[0]
            placed, placed_env = self.place(rl, cmd, env, ws, home, interactive=False, box=box)
            try:
                with open(log, "a") as err:
                    return run_group(placed, timeout, stopped=stopped, cwd=ws, env=dict(placed_env, **{acp.REAP_VAR: tag}),
                                     stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=err, text=True, errors="replace")
            except (subprocess.TimeoutExpired, CancelledError):
                if box is None and self.backend == "container":
                    rl.remove_agent()
                raise
            finally:
                acp.reap(tag)
        return cli.Client(run, mcp, log, stopped=self.cancellation)

    # -- a Module, through its port -------------------------------------------
    def drive_feature(self, unit, ws, home, tag, setup, transcript, rl):
        f = self.other
        cmd = install.words(f["start"]["command"], {"here": f["_here"], "install": self.inst})
        env = agent_env(f, self.inst, home, rl.unit_url, self.model, self.options)
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        cmd, env = self.place(rl, cmd, env, f["_here"], home)
        cwd = os.path.join(os.path.dirname(ws), ".work", "capability")     # the unit's, never the catalogue folder
        os.makedirs(cwd, exist_ok=True)
        proc = jsonl.Proc(cmd, cwd, env, os.path.join(os.path.dirname(ws), "agent", "capability.log"), stopped=self.cancellation)
        os.makedirs(os.path.join(os.path.dirname(ws), "agent"), exist_ok=True)
        exchanges: List[dict] = []
        # each add and each recall its own limit: a memory adds a unit's sessions one by one, each its own model calls,
        # so a limit on the whole would grow with the haystack (LongMemEval's ~50 sessions a question)
        limit = self.agent_limit(setup)

        def send(op, **kw):
            t0 = time.time()
            reply = proc.request(op, timeout=limit, **kw)
            exchanges.append({"op": op, "request": kw, "reply": reply, "t0": t0, "t1": time.time()})
            return reply

        try:
            try:
                proc.start()
                plan = setup.get("memory") or {}
                for s in plan.get("add") or []:
                    send("add", session=s)
                # a question asked on a date of its own carries it: "how long ago" is counted from then, not from today
                recalled = [{"id": q.get("id"), "memory": send("recall", question=q["question"],
                                                               **({"date": q["date"]} if q.get("date") else {})).get("memory", "")}
                            for q in plan.get("recall") or []]
            except jsonl.Failed as e:
                raise _Ended("NonZeroAgentExitCodeError", "the Module: " + str(e),
                             job.trajectory_from_exchanges(exchanges, [], f, self.model, f"{self.name}/{unit}"), retryable=not isinstance(e, jsonl.NoReply))
        finally:
            proc.close()
        try:
            out = self.driver().request("produce", unit=unit, dir=ws, recalled=recalled, model=self.model,
                                        base_url=rl.url(tag), key=relay.PLACEHOLDER_KEY, timeout=self.turn_seconds)
        except jsonl.Failed as e:
            raise _Ended("VerifierError", "the benchmark's reader: " + str(e),
                         job.trajectory_from_exchanges(exchanges, rl.calls(tag), f, self.model, f"{self.name}/{unit}"), retryable=not isinstance(e, jsonl.NoReply))
        transcript.append({"role": "capability", "recalled": recalled})     # the word a driver's score reads
        return out.get("answer"), job.trajectory_from_exchanges(exchanges, rl.calls(tag), f, self.model, f"{self.name}/{unit}")


    def drive_upstream(self, unit, ws, tag, transcript, rl):
        """The setup's unit: the driver runs the upstream's own answerer on it
        (``answer``), asked as ``asked`` through the unit's relay, which sends
        the run's model in its place. A last reply with no text or tool call - a reasoning model
        that spent the upstream's token budget thinking - is said as such; a unit a guard stopped is cancelled."""
        o = self.other
        try:
            # the benchmark's other models reach the upstream's pipeline as they reach a turn or a score: their own routes
            out = self.driver().request("answer", unit=unit, dir=ws, setup=o["key"], model=self.asked, **self.attempt_kw(),
                                        **self.simulator(rl, tag), **self.judge(rl, tag),
                                        base_url=rl.url(tag), key=relay.PLACEHOLDER_KEY, timeout=self.agent_limit({}))
        except jsonl.Failed as e:
            calls = rl.calls(tag)
            stop = relay.asked(rl.dir)
            if stop and not _kind(e, None):
                raise _Ended(CANCELLED, f"a guard asked the unit to stop ({stop[:200]}); {o['label']}: {e}",
                             job.trajectory_from_exchanges([], calls, o, self.model, f"{self.name}/{unit}"))
            own = [c for c in relay._begun(calls) if not c.get("side")][-1:]
            failed = [((c["reply"].get("error") or {}).get("code") or "no code") for c in own if (c.get("reply") or {}).get("end") == "failed"]
            kind = _kind(e, "ApiError" if failed else None)
            if kind:
                raise _Ended(kind, f"{o['label']}: {e}" + "".join(f"; {self.model}'s last reply failed ({c})" for c in failed),
                             job.trajectory_from_exchanges([], calls, o, self.model, f"{self.name}/{unit}"))
            silent = [c for c in own if c.get("status") == 200 and not ((c.get("reply") or {}).get("text") or "").strip()
                      and not (c.get("reply") or {}).get("tool_calls")]
            if silent:
                u = (silent[-1].get("reply") or {}).get("usage") or {}
                thought = u.get("reasoning") or 0
                raise _Ended("OutputLengthExceededError",
                             f"{self.model} returned no text" + (f" ({thought} of its {u.get('output')} tokens were reasoning)" if thought else "")
                             + f": {self.bench['label']}'s code asks for a short answer, and a reasoning model can spend it all before it answers"
                             + (" - the original's models do not reason" if o["key"] == "model" else ""),
                             job.trajectory_from_exchanges([], calls, o, self.model, f"{self.name}/{unit}"))
            raise _Ended("NonZeroAgentExitCodeError", f"{o['label']}: " + str(e),
                         job.trajectory_from_exchanges([], calls, o, self.model, f"{self.name}/{unit}"), retryable=not isinstance(e, jsonl.NoReply))
        transcript.append({"role": "upstream", "setup": o["key"], "asked": self.asked, "sent": self.model})
        return out.get("answer"), job.trajectory_from_exchanges([], rl.calls(tag), o, self.model, f"{self.name}/{unit}")


def _kind(e, otherwise):
    """A driver's own EnvironmentSetupError, VerifierError, CancelledError or CauseUnknownError keeps its kind, and so
    does its AgentTimeoutError or VerifierTimeoutError: work it ended at its deadline, never tried again (``retries``)."""
    m = re.match(r"\w+: (EnvironmentSetupError|VerifierError|CancelledError|CauseUnknownError|AgentTimeoutError|VerifierTimeoutError): ", str(e))
    return m.group(1) if m else otherwise


class _Ended(Exception):
    """A unit's end in an error: ``kind``, Harbor's exception name; ``retryable`` False for one a further try
    meets again whatever its name (a setup this machine cannot give, a time run out: ``retries``)."""
    def __init__(self, kind, said, trajectory=None, retryable=True):
        super().__init__(said)
        self.kind, self.said, self.trajectory, self.retryable = kind, said, trajectory, retryable
        self.image = None                        # an own image counted for a unit whose box did not start


def run(bench: dict, other: dict, **kw) -> str:
    return Run(bench, other, **kw).start()


def run_and_report(bench: dict, other: dict, **kw) -> tuple:
    """(job directory, whether it failed): it stopped on a refusing endpoint or
    a spending cap's ledger it could not read, or units ran and none reached a
    verdict - what the CLI's exit status says.
    A run its spending cap stopped ended as it was asked to: no failure,
    whatever it reached."""
    r = Run(bench, other, **kw)
    job_dir = r.start()
    return job_dir, bool(r.halted or r.permanent_failure) or (r.n_ended > 0 and r.n_verdicts == 0 and not r.capped)
