"""Running a recipe: on this machine, or on a host from Settings, with the
job mirrored back as it goes - and surviving Nullius going away.

One ``Plan`` is what the builder posts: the run commands compiled for a
runner (they name ``$NULLIUS_HARBOR``, ``$NULLIUS_TASKS`` and
``$NULLIUS_JOBS`` and nothing else about where they run), one part per
agent in the order they run (controls first), the Harbor the recipe pins
(``harbor_pin``, ``harbor/source.py``), the task folder they read, and the
target. ``$NULLIUS_HARBOR`` is a small ``harbor`` script in the run
directory that runs the pinned Harbor through ``uvx``: a release from PyPI,
or a repository's commit built on this machine, whose wheels a host is sent.
A plan can omit the pin, and its
``$NULLIUS_HARBOR`` is ``harbor``, whichever is first on the target's PATH.
An ``Execution`` carries the plan out in a
thread of its own and writes what it does to a log the page follows:

- on a host: ssh in; docker checked for, with ``uv`` for a pinned Harbor
  (installed when missing) or ``harbor`` on the host's PATH for an unpinned
  one (``~/.local/bin`` included); the task folder sent over; each agent's
  script started **detached** there (``setsid nohup``, or Python session creation when
  ``setsid`` is absent; its claim, pid and
  exit code on disk beside its log: ``run-<part>.sh``, ``.launch``, ``.pid``,
  ``.log``, ``.exit``, and ``.stop`` once a Stop has been said to it), so a
  dropped connection or a stopped Nullius does not end it; the job
  directory synced back with rsync every few seconds while it runs and once
  more at the end, so each trial appears here as it finishes;
- on this machine: the same, with the local paths, in ``runs/<name>``; a
  run that needs docker (Harbor's, or the standard's on its container backend)
  first asks that it answer here (``docker_here``) and starts nothing when
  it does not.

A plan for the Nullius standard (``runner`` ``standard``,
``standard/pages/recipe.py``) runs this repository's own ``cli`` from
``$NULLIUS_STANDARD``: this repository here; from an installed wheel or on
a host, a content-addressed copy of the backend and effective catalogue.
Only code, definitions and their declared resources travel, never user
configuration or credentials. Snapshots live in ``standard-app/<content-id>/``
beside the runs and are sent to ``~/.nullius/app/<content-id>`` the way a task
folder is. There it needs ``python3`` and ``git``, gets ``uv`` when missing
(an agent's pip install builds with it), and docker when the plan says so
(``docker``: a recipe on the container backend) - checked, like a Harbor run's,
before anything is sent. A run split over several machines is one plan per
machine, each one shard (``standard/runner/shard.py``).

The target reads an explicit catalogue: the user's catalogue for a local
run; on a host, a writable copy of the snapshot in the run's ``catalogue/``.
Proofs update that copy, never the shared runner. Run again refreshes its
definitions from the new snapshot and keeps the proofs the run wrote. Both ``jobs/`` and
``catalogue/`` are mirrored back beside the run record; remote proofs do
not replace the local user's active definitions.

A run that has ended can take one more part in its own folder, where it
ran (``Execution.again``): the standard's ``rerun`` of chosen tasks of one
of its jobs, started from the job's page, or a suite's command once more,
which starts the members not begun (``Execution.rest``), from its launch.
It is prepared, launched, followed and mirrored as a part is; each job's
end stays its first part's.

An agent's run that fails with more to come pauses the run and the page
asks: continue or stop. Every state change lands in ``runs/<name>/run.json``,
small and of one size from the first trial to the last, with what may change
after the start (a job's cap, a part run ``again``): the plan is beside it in
``plan.json``, written once when the run starts, and its scripts in ``run.sh``
and each part's ``run-<part>.sh``, nowhere else; a run of one part runs
``run.sh`` itself.
``restore`` reads those records when Nullius starts and reattaches to what
is still running, waits again where it was paused, checks a run that had
not begun as a fresh launch is (``_main``), and settles what ended
while nobody was looking, once it holds the runs root's lock (``_follow``):
one web UI per runs folder. What is supported: ``docs/concepts.md``.
A record is checked against the part's files and processes on the target
before it is trusted (``_settle``): a part whose pid
was never saved, but which was claimed or started, is followed by the pid it
wrote itself or by its processes - never started a second time.

A pid is a hint, never proof: a part's processes are the ones running its
script in its run directory (``_part_pids``). A part is alive while it has
one, gone without an exit code when it has none, and nothing else is
signalled - not a pid a record kept after its part ended, nor one the system
has since given to another process. A Stop ends the part it raced, whether
or not its launcher had answered (``_kill_part``).

The model key and endpoint follow the recipe's provider (``Plan.key_var``,
``url_var``, ``base_url``): on OpenRouter the Settings' OPENROUTER_API_KEY
and OpenRouter's own endpoint; on OpenAI, OPENAI_API_KEY and no endpoint, so
the clients use OpenAI's; on an OpenAI-compatible endpoint, its URL and its
key (MODEL_API_URL and MODEL_API_KEY, or a named endpoint's own) - the key
optional: without it the run is sent
``settings.MODEL_KEY_PLACEHOLDER``, for a server that checks no key - and a
run without that endpoint fails before it starts.
A standard recipe whose judge or user simulator has a provider of its own
(``Plan.roles``) is handed that provider's key and endpoint too, as
``providers.role_vars`` names them, and those of no other provider.
They are read on this machine and handed to the run as environment
(API_TOKEN, OPENAI_API_KEY, LLM_API_KEY; API_URL, OPENAI_BASE_URL,
LLM_BASE_URL) - over stdin to the launcher, never in argv (the key to a
docker relay as a file); a stdin cut short starts nothing and fails the
run at that part (``_launch``), and one that holds a line break is never sent
(``_line_break``) - and they are the only credentials it has: its commands get this
process's environment less every secret in Settings, whichever provider it
belongs to (``withheld``); a host gets nothing of it but stdin.

A standard run on a host is also sent its benchmark's licences
(``Plan.licences``: the benchmark and the names its environments declare, for a suite one of each member's,
read from its store, ``nullius.secrets``, or a data provider's token from that
provider's, when each part is launched) as one
more stdin line, ``NULLIUS_LICENCES``: in the launcher's environment, never
on disk there - but for a licence file, which the run writes to
``/dev/shm/nullius-<run>/`` (0600, in memory) and the part's detached shell
removes when it ends, a Stop included. On this machine the run reads the
store itself, and nothing is sent. Log lines pass through
``redact`` before they are kept.

What the run is doing is said in stages (``nullius/progress.py``): the steps
here that get a host ready - connect, uv, the tasks, app/, a pinned Harbor -
each a ``[nullius] stage=...`` line in the run's log, and the run's own (the
standard's cli says its image, installs, dataset and units) read from the
part's log as it comes. ``events`` holds them all, read back from the log on
a restart, and ``summary``'s ``stages`` is them folded for the page.
"""
from __future__ import annotations

import base64
import contextlib
import errno
import fcntl
import hashlib
import json
import os
import re
import shlex
import shutil
import stat
import subprocess
import sys
import threading
import time
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from typing import Callable, Dict, List, Optional

from nullius import hosts, identity, ondisk, paths, prices as price_list, progress, providers, redact, secrets, settings, trash, workspace
from nullius.judge import store as judgements
from nullius.runs import parse, uid as job_uid
from nullius.harbor import source as harbor_source
from nullius.standard.backends import container
from nullius.standard.runner import payload as standard_payload

REMOTE_HOME = "~/.nullius"                    # on a host: tasks/, runs/, app/, harbor/ (a pinned Harbor's wheels)
# The names the launcher gives a run's key and its endpoint (_launch), read
# from stdin: the only credentials a run's commands get.
KEY_NAMES = ("API_TOKEN", "OPENAI_API_KEY", "LLM_API_KEY")
ROLES = ("judge", "simulator")             # the standard's roles a provider of their own may serve (``Plan.roles``)
URL_NAMES = ("API_URL", "OPENAI_BASE_URL", "LLM_BASE_URL")
# The line the launcher's stdin ends with, after the key and the endpoint:
# either may be empty, so only this line says the two arrived whole.
STDIN_END = "@end"
SYNC_EVERY = 1.0                             # seconds between looks at a running part (mirror, log, exit)
COPY_TRIES = 3                                # copies back in a row that fail before a part's end is taken without its job (_follow)
STOP_POLL = 0.5                               # how often a running command looks for a Stop
STOP_WAIT = 20.0                              # seconds a Stop's own commands on the target take at most: the kill and the last copy back, together
LAUNCH_GRACE = 5.0                            # seconds a restart waits for a part a launcher claimed to start (_settle)
UV_INSTALL = "curl -LsSf https://astral.sh/uv/install.sh | sh"
RECORD = "run.json"                           # the run as it is now (``Execution._save``)
PLAN = "plan.json"                            # its plan, recipe included, without the scripts: they are run.sh and each part's file
VERSION = 1                                   # of the record; one without it holds its plan and every trial it said (``recorded``)
LOCK = ".lock"                                # in the runs root, held by the one process that follows its runs
STANDARD = "standard"                         # the Nullius standard's runner key (standard/pages/recipe.py HARNESS)
REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))   # this repository: app/ is in it
_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,79}$")
_ID = re.compile(r"[^A-Za-z0-9_.-]")
ALIVE = ("preparing", "running", "paused", "stopping")
NOT_RUN = "not run"


def runs_root(env=os.environ) -> str:
    return env.get("RUNS_DIR") or paths.runs_dir(env)


def app_root(runs: str) -> str:
    """Content-addressed runner snapshots, in ``standard-app/`` beside runs."""
    return os.path.join(os.path.dirname(os.path.abspath(runs)), "standard-app")


def docker_here(sh: Callable, needs: str = "a Harbor run needs it", program: str = "docker") -> Optional[str]:
    """Why a run cannot use ``program`` on this machine, or None when it can
    (``needs`` says why the run asks): ``docker`` for Harbor, the standard's
    engine (``container.DOCKER``) for its container backend. The command on the
    PATH *and* ``<program> ps`` answered, as a host's probe asks
    (``hosts.PROBE``). The command alone is not enough - Docker Desktop's WSL
    integration leaves ``/usr/bin/docker`` in place while its engine is quit.
    ``sh`` returns (returncode, output)."""
    rc, out = sh(f"command -v {program} >/dev/null 2>&1 || {{ echo @missing; exit 0; }}; {program} ps 2>&1 >/dev/null || echo @down", 60)
    words = out.split()
    if rc != 0 or "@missing" in words:
        return f"{program} is not on this machine; " + needs
    if "@down" in words:
        said = [l for l in out.strip().splitlines() if l.strip() and l.strip() != "@down"]
        return (f"{program} is on this machine but does not answer ({program} ps failed)"
                + (" - is Docker Desktop or the docker daemon running?" if program == "docker" else "")
                + (": " + said[-1].strip()[-300:] if said else ""))
    return None


def _tasks_place(tasks: str, run: str) -> tuple:
    """Where a run's task folder goes on a host, under ~/.nullius: by the
    folder, not the run, so two runs over the same tasks record the same
    dataset and match on the compare page - the folder's name last, under a
    short digest of its whole path, so /a/tasks and /b/tasks do not share
    one copy that ``rsync --delete`` swaps under a run still reading it."""
    src = os.path.realpath(os.path.expanduser(tasks))
    name = _ID.sub("_", os.path.basename(os.path.normpath(src))) or run
    return ("tasks", hashlib.sha256(src.encode()).hexdigest()[:10], name)


def _rq(path: str) -> str:
    """A remote path quoted for the host's shell: ``~`` becomes ``$HOME`` so it
    still expands inside the quotes. The names inside are ours (validated)."""
    return '"' + (("$HOME" + path[1:]) if path.startswith("~") else path).replace('"', '\\"') + '"'


def run_catalogue_sh(snapshot: str, catalogue: str, refresh: bool = False) -> str:
    """Shell that prepares a host run's own catalogue from the snapshot's: copied when it is not there; ``refresh``
    (Run again) replaces its definitions with the snapshot's, keeping each proofs.json the run wrote of an entry
    still there. A restart without it keeps the copy as it is. Staged, so an interrupted copy is never trusted."""
    c, stage, old = _rq(catalogue), _rq(catalogue + ".part"), _rq(catalogue + ".old")
    # An interrupted swap leaves the previous copy in .old.
    recover = f"if [ ! -d {c} ] && [ -d {old} ]; then mv {old} {c}; fi && "
    copy = f"rm -rf {stage} && cp -R {_rq(snapshot)} {stage}"
    first = f"{copy} && mv {stage} {c}"
    if not refresh:
        return recover + f"if [ ! -d {c} ]; then {first}; fi"
    keep = (f"(cd {c} && find . -name proofs.json -type f -exec sh -c "
            "'proof_stage=$1; shift; for f do "
            'if [ -d "$proof_stage/$(dirname "$f")" ]; then cp -p "$f" "$proof_stage/$f" || exit 1; fi; done'
            f"' sh {stage} {{}} +)")
    return (recover + f"if [ ! -d {c} ]; then {first}; else {copy} && {keep} && "
            f"rm -rf {old} && mv {c} {old} && mv {stage} {c} && rm -rf {old}; fi")


def name_taken(name: str, where: str = "") -> str:
    """What a new run is told when a run directory of its name is there
    already - here (``web/execute.py``, before it starts) or on a host
    (``where``, asked by the run before it sends anything)."""
    return f"a run named {name} exists already{' on ' + where if where else ''}; press Run again for a new name"


def _base(part: dict) -> str:
    """The stem of a part's files in the run directory: ``run-<part>``."""
    return f"run-{_ID.sub('_', part['id'])}"


def _write_script(folder: str, name: str, text: str) -> None:
    ondisk.write_whole(os.path.join(folder, name), text if text.endswith("\n") else text + "\n")


def _script(part: dict) -> str:
    """The script a part runs: ``<base>.sh``, or the whole run's ``run.sh``
    for a run of one part (``Plan.steps``)."""
    return "run.sh" if part.get("whole") else _base(part) + ".sh"


def _script_rx(part: dict) -> str:
    """An extended regex for a command line that runs the part's script
    (``_script``): the word itself, alone or at the end of a path - for a run
    of one part ``run-run.sh`` too, which Nullius ran it as before. Each first
    letter is bracketed so the shell that asks, whose own command line holds
    the regex, never matches it."""
    names = [_script(part)] + ([_base(part) + ".sh"] if part.get("whole") else [])
    return "(^|[ /])(" + "|".join("[" + n[0] + "]" + n[1:].replace(".", r"\.") for n in names) + ")( |$)"


# Where a target shows its processes. A target without it (no /proc: not
# Linux) cannot prove a pid is still the part's, and falls back to asking
# whether the pid lives at all.
PROC = "/proc"


def _part_pids(part: dict, pids=()) -> str:
    """Shell, run in the run directory, that prints the part's processes, one
    pid per line: those whose working directory is the run directory and
    whose command line runs its script (``_script_rx``) - the detached shell, the script's
    own bash, or a launcher on its way to them. Asked of ``pids`` (what the
    record holds), of the pid the part wrote, and of whatever ``pgrep`` finds
    by that command line, so a part is found with no pid saved. A pid the
    part held, since given to another process, is never printed, so nothing
    that is not the part's is ever signalled when the target supports ``PROC``."""
    base, rx = _base(part), _script_rx(part)
    return (f"for p in {' '.join(str(int(p)) for p in pids if p)} $(head -c 32 {base}.pid 2>/dev/null | tr -cd 0-9) "
            f"$(pgrep -f '{rx}' 2>/dev/null); do [ \"$p\" != $$ ] || continue; "
            f"if [ -d {PROC}/$$ ]; then [ {PROC}/$p/cwd -ef . ] && tr '\\0' ' ' <{PROC}/$p/cmdline 2>/dev/null | grep -Eq '{rx}' && echo $p; "
            f"else kill -0 $p 2>/dev/null && echo $p; fi; "
            f"done | sort -un")


@dataclass
class Plan:
    name: str                                 # the run's name: a directory here and on the host
    script: str                               # the whole run, as one script (kept for the record)
    host: Optional[hosts.Host] = None         # None: this machine
    tasks: str = ""                           # a local task folder the recipe reads, or ""
    key_var: str = "MODEL_API_KEY"            # the setting the key is read from, on this machine
    url_var: str = "MODEL_API_URL"            # same for the endpoint, which a run on it cannot go without; "" for none
    base_url: str = ""                        # the endpoint when url_var names none: a provider's own (OpenRouter's), or "" for its clients' default
    model: str = ""
    jobs: List[dict] = field(default_factory=list)   # the job directories the script writes: [{"name", "agent", "dataset"}], a shard's also its "launch"
    parts: List[dict] = field(default_factory=list)  # the run, one agent at a time: [{"id", "label", "script"}]; empty: the whole script at once
    recipe: dict = field(default_factory=dict)       # the builder's recipe the script was compiled from, so the run can be opened again as one
    runner: str = "harbor"                    # or "standard" (standard/pages/recipe.py): the Nullius standard's own cli
    harbor_pin: dict = field(default_factory=dict)   # the Harbor the recipe pins (harbor/source.py pin_of); {}: the harbor on PATH
    docker: bool = False                      # a runner that needs docker on its target though it is not Harbor (the standard's container backend)
    keyless: bool = False                     # nothing in it calls a model (the standard's controls): handed no key and no endpoint at all
    licences: dict = field(default_factory=dict)     # the standard's on a host: {"benchmark", "names", "providers"} - what it is sent of that benchmark's licences; a suite's: a list, one per member
    roles: dict = field(default_factory=dict)        # by role, its own provider's {key_var, url_var, base_url}: the standard's judge or user simulator

    def steps(self) -> List[dict]:
        return [p for p in self.parts if p.get("script")] or [{"id": "run", "label": "the run", "script": self.script, "whole": True}]

    def check(self) -> Optional[str]:
        if not _NAME.fullmatch(self.name):
            return "the run needs a name: letters, digits, dots, dashes"
        if not self.script.strip() and not any(p.get("script") for p in self.parts):
            return "nothing to run"
        if self.colliding():
            return self.colliding()
        if self.tasks and not os.path.isdir(os.path.expanduser(self.tasks)):
            return f"the task folder {self.tasks} is not a directory here"
        return None

    def colliding(self) -> Optional[str]:
        """Why two of its parts would run one script file, or None: the second's would overwrite the first's."""
        files = [_base(p) for p in self.parts if p.get("script")]
        same = next((f for f in files if files.count(f) > 1), None)
        return f"two parts run the same script, {same}.sh: give each part its own id" if same else None

    def to_dict(self) -> dict:
        d = asdict(self)
        d["host"] = self.host.entry if self.host else None
        return d

    @classmethod
    def from_dict(cls, d: dict) -> "Plan":
        """A recorded plan; an unknown field is left out."""
        d = dict(d)
        d["host"] = hosts.parse(d["host"]) if d.get("host") else None
        return cls(**{k: v for k, v in d.items() if k in cls.__dataclass_fields__})


def subprocess_run(argv: List[str], timeout: float = 600.0, stdin: Optional[str] = None,
                   stop: Optional[threading.Event] = None) -> tuple:
    """(returncode, combined output); a timeout is a return code of its own,
    and so is a stop: with ``stop`` given, the child is killed the moment the
    event is set (130, "stopped") rather than when its timeout runs out."""
    try:
        # read as UTF-8 whatever the locale, a byte that is not one as U+FFFD: a run is never failed by how
        # its target spelt what it printed
        proc = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                                encoding="utf-8", errors="replace", env=_clean_env())
    except OSError as e:
        return 127, str(e)
    deadline = time.monotonic() + timeout
    got = {}

    def talk():
        # one communicate, whole: a retried one after a timeout stopped sending
        # input past the pipe's buffer
        try:
            got["out"] = proc.communicate(input=stdin if stdin is not None else "")[0]
        except (OSError, ValueError) as e:
            got["out"] = str(e)
    talker = threading.Thread(target=talk, daemon=True)
    talker.start()
    while True:
        talker.join(STOP_POLL if stop is not None else max(0.0, deadline - time.monotonic()))
        if not talker.is_alive():
            return proc.returncode, got.get("out") or ""
        if stop is not None and stop.is_set():
            proc.kill(); talker.join()
            return 130, "stopped"
        if time.monotonic() >= deadline:
            proc.kill(); talker.join()
            return 124, f"no answer within {int(timeout)} s"


# A part's log, as a look at the target prints it: between these, then its size in bytes (_log_since, _logged).
LOG_FROM, LOG_TO = "__log__", "__logged__"


def withheld() -> List[str]:
    """The variables a run's commands never take from this process: every
    secret in Settings (the model keys and endpoints, the judge's key), the
    names other tools give them or this application gave them before
    (``settings.INSTEAD``, those that stand for a secret), the launcher's own
    names for the run's key and endpoint, the agent keys (a Harbor run is
    sent them by its launcher, as the key), the Boat key (a standard run on
    Boat is sent it the same way), the names a standard benchmark's
    own licences go by and GitHub tokens from saved settings or the
    shell Nullius was started in. Every named endpoint's settings too, so a
    run gets its own endpoint's key alone. A data provider's token name is not one."""
    secret = {v.name for v in settings.VARIABLES if v.secret or v.kind in ("endpoint", "provider")} | set(settings.endpoint_names())
    return sorted(secret | {old for old, new in settings.INSTEAD.items() if new in secret}
                  | set(KEY_NAMES + URL_NAMES) | {n for r in ROLES for n in providers.role_vars(r)}
                  | {"GITHUB_TOKEN", "GH_TOKEN", "BOAT_API_KEY"} | set(settings.agent_key_names())
                  | set(_licence_names()))


def _licence_names() -> List[str]:
    """Every name a standard benchmark's environments give a licence of its
    own; a data provider's token (``provider``) is none, so a shell's reaches
    a Harbor run. A standard driver or agent never inherits it (``run.KEEP``)."""
    try:
        from nullius.standard.contract import definitions
        return sorted({s["name"] for b in definitions.load("benchmark", every=True)[0] for s in definitions.secrets_of(b)
                       if not s.get("provider")})
    except Exception:
        return []


def _clean_env() -> Dict[str, str]:
    """The environment a run's commands get: this process's, less what
    ``withheld`` names. ``settings.load`` adds saved settings to this process's
    environment without replacing explicit environment values. A run gets
    its provider's key and endpoint from the launcher alone (``_launch``,
    over stdin); ``--from-run`` prevents the CLI reading saved settings again."""
    gone = set(withheld())
    return {k: v for k, v in os.environ.items() if k not in gone}


class Execution:
    """One run of one plan, in its own thread. ``state`` is one of preparing,
    running, paused, stopping, done, failed, stopped; ``log`` is what
    happened, redacted. ``look``: a record read by a process that does not
    follow the run (``recorded_runs``): no key is read, nothing settled."""

    def __init__(self, plan: Plan, root: Optional[str] = None, run: Optional[Callable] = None,
                 key: Optional[str] = None, url: Optional[str] = None, env=os.environ, record: Optional[dict] = None,
                 agent_keys: Optional[Dict[str, str]] = None, licences: Optional[Dict[str, bytes]] = None, look: bool = False):
        self.plan = plan
        self.root = root or runs_root(env)
        self._catalogue = paths.catalogue_dir(env)
        self.dir = os.path.join(self.root, plan.name)
        self.jobs = os.path.join(self.dir, "jobs")
        self.log_path = os.path.join(self.dir, "nullius.log")
        self.pins = harbor_source.root(self.root, env)   # where a pinned Harbor is built and kept here
        self._stop = threading.Event()
        # Every command the run makes gives way to a Stop; the kill that a
        # Stop itself sends goes through the plain runner, or it would be
        # the first command cut short.
        self._run_plain = run or subprocess_run
        self._run = run or (lambda argv, timeout=600.0, stdin=None: subprocess_run(argv, timeout, stdin, stop=self._stop))
        if look:
            self._key, self._url, self._roles, self._agent_keys = "", "", {}, {}
        else:
            self._credentials(key, url, env, agent_keys)
        # the benchmark's licences a standard run on a host is sent: read from its store at each launch, unless given
        self._licences_given = licences
        self._redact: List[str] = []              # the licences' values sent, as text: never in a log line
        self._decision = threading.Event()        # set by continue_() or stop() while paused
        # A Stop (the page's thread) and the run's own thread pausing or ending, each with the record
        # it saves, one at a time: a Stop is never written over, a record never half of each.
        self._turn = threading.RLock()
        self.deleted = False                        # its folder went with Delete launch: it never runs again (``again``) nor saves (``_save``)
        self.unanswered = False                     # stopping on a host that has not answered the Stop (``_done``): Delete may take it
        self._lock = threading.RLock()              # the log's lines: a look's trial lines hold it from their record to the last
        self.thread: Optional[threading.Thread] = None
        self._lines: List[str] = []
        #: what a part is downloading, while it does: {label, done, total} in bytes, from its `@progress` lines
        self.progress: Optional[dict] = None
        #: every stage line the log holds, parsed (nullius/progress.py): this run's own and its part's
        self._events: List[dict] = []
        self._unread = False                      # a restored run that ended: its log is read when first asked for
        self._open: Optional[tuple] = None        # (stage, monotonic start) of the step here under way, said as a stage
        rec = record or {}
        self.id = rec.get("id") or f"{plan.name}-{int(time.time())}"
        self.state = rec.get("state", "preparing")
        self.step = rec.get("step", "")
        self.part = int(rec.get("part", 0))       # index of the part running or next
        self.pid: Optional[int] = rec.get("pid")
        # the part that may be running on the target, from its launch until its end is recorded: what a Stop ends
        self._live: Optional[dict] = None
        # the last part whose launch began, saved before its script is sent, so a restart tells a Stop that cut its
        # launch short from one before it (_kill_part)
        self.launched: str = rec.get("launched") or ""
        # the fresh checks passed, the run's name on a host its own (``_checked``): None for a record from before the field
        self.checked: Optional[bool] = rec.get("checked") if record else False
        if self.state == "stopping":               # a Stop that a restart interrupted: finish it, do not run on
            self._stop.set()
        self.log_offset = int(rec.get("log_offset", 0))
        self.exit_code: Optional[int] = rec.get("exit_code")
        self.error: Optional[str] = rec.get("error")
        self.question: Optional[str] = rec.get("question")
        #: each part that ran to its end: {part id: {"rc", "at", "label"}} - an agent's own result in a run of several
        self.ends: Dict[str, dict] = dict(rec.get("ends") or {})
        self.started = rec.get("started") or time.time()
        self.finished: Optional[float] = rec.get("finished")
        self.harbor = rec.get("harbor", "")       # the harbor executable on the target
        self.tasks_on_target = rec.get("tasks_on_target", "")
        self.app_on_target = rec.get("app_on_target", "")   # the standard's source tree or runner snapshot on the target
        self.catalogue_on_target = rec.get("catalogue_on_target", "")   # writable definitions, separate from the immutable runner
        self.workspace = rec.get("workspace", "")   # the workspace its job was added to, the one a restart adds it back to
        # how far into each job's events feed the log has said its trials, in bytes, so a restart reads only what is new
        self._feeds: Dict[str, int] = {str(k): int(v) for k, v in (rec.get("feeds") or {}).items()}
        # a record from before the feeds' positions: the trials it said, (job, trial), until their feed has a position
        self._seen_trials: set = {(k[0], k[1]) for k in rec.get("seen_trials") or ()}
        # the trial lines a look is writing, saved before the first of them (_trial_lines): a restart finds which got there
        self._pending: Optional[dict] = None
        self._waiting: List[str] = []              # lines logged while those could not be settled: written once they are
        self._planned = "version" in rec          # the plan is in its own file already
        self._held: Optional[int] = None          # the folder's lock while it has no record yet (``reserve``)
        self.caps: dict = dict(rec.get("caps") or {})   # a job's spending cap set on its page, {job: USD}: it holds from the job's next run
        self._settled: set = set()                  # the kept tries whose trial's copy was settled (settle_retried)
        # why the last copy back from the host failed, None once one went through (_mirror): a job left there, which Copy back fetches
        self.unsynced: Optional[str] = rec.get("unsynced")
        self._copying: Optional[threading.Thread] = None   # Copy back's copy, while it is made (copy_back)
        if rec.get("pending"):
            self._pending = rec["pending"]
            if not look:                            # the log and the record are the following process's to repair
                self._settle_said()
        if record:
            # a run still going reads its log now, to go on from it; one that ended when its page asks
            self._unread = True
            if self.state in ALIVE:
                self._read_log()

    def _credentials(self, key: Optional[str], url: Optional[str], env, agent_keys: Optional[Dict[str, str]] = None) -> None:
        """The key, the endpoint and the agent keys the run is sent, read from ``env`` unless given: when it
        starts, and again when it runs a part again (``again``)."""
        plan = self.plan
        # an endpoint of the run's own (url_var: an OpenAI-compatible one) may check no key: it is sent the placeholder
        self._key = (key if key is not None else env.get(plan.key_var, "")) or (settings.MODEL_KEY_PLACEHOLDER if plan.url_var else "")
        self._url = url if url is not None else (providers.base_of(plan.url_var, env) if plan.url_var else plan.base_url)
        if plan.keyless:                          # a run that calls no model is given nothing it could leak
            self._key, self._url = "", ""
        # each role's own provider, as the launcher hands it: {name: value}, names from providers.role_vars
        self._roles: Dict[str, str] = {}
        for role, c in sorted((plan.roles or {}).items()):
            if role not in ROLES or plan.keyless:
                continue
            k, u = providers.role_vars(role)
            self._roles[k] = env.get(c.get("key_var", ""), "") or (settings.MODEL_KEY_PLACEHOLDER if c.get("url_var") else "")
            self._roles[u] = providers.base_of(c["url_var"], env) if c.get("url_var") else c.get("base_url", "")
        # the agent keys Settings holds (CURSOR_API_KEY, ...): a Harbor run's agent may need its own vendor's; the standard's never gets one
        self._agent_keys = dict(agent_keys) if agent_keys is not None else (settings.agent_key_values(env) if plan.runner == "harbor" else {})
        if plan.runner == "standard" and (plan.recipe or {}).get("backend") == "boat":
            from nullius.standard.backends import boat      # the Boat key, to the standard run that starts VMs with it, and to no other command
            try:
                held = boat.key(env)
            except (OSError, ValueError) as e:
                raise Unreadable(f"{boat.NAME} could not be read ({getattr(e, 'strerror', None) or e}): "
                                 "set it again in Settings, then retry") from e
            if held:
                self._agent_keys[boat.NAME] = held

    def _read_log(self) -> None:
        self._unread = False
        try:
            with open(self.log_path, encoding="utf-8", errors="replace") as fh:
                self._lines = fh.read().splitlines() + self._waiting
        except OSError:
            pass
        self._events = [e for e in map(progress.parse, self._lines) if e]

    @property
    def lines(self) -> List[str]:
        if self._unread:
            self._read_log()
        return self._lines

    @lines.setter
    def lines(self, value: List[str]) -> None:
        self._unread, self._lines = False, value

    @property
    def events(self) -> List[dict]:
        if self._unread:
            self._read_log()
        return self._events

    @events.setter
    def events(self, value: List[dict]) -> None:
        self._unread, self._events = False, value


    def _save(self, strict: bool = False, inline: bool = False) -> bool:
        """``run.json``, the run as it is now, with what may change after the
        start (``caps``, the parts run ``again``), after its plan
        (``_save_plan``) at the first save; True once written. A write that
        fails is let go, the last record saved standing; ``strict`` (the
        first, ``start_all``): OSError. ``inline``: a record from before
        ``plan.json`` saved as one, its plan in it, no other file written.
        Nothing once ``deleted``: False."""
        with self._turn:
            if self.deleted:
                return False
            data = {"version": VERSION, "id": self.id, "state": self.state, "step": self.step, "part": self.part, "pid": self.pid,
                    "log_offset": self.log_offset, "exit_code": self.exit_code, "error": self.error, "question": self.question, "ends": self.ends,
                    "started": self.started, "finished": self.finished, "harbor": self.harbor, "tasks_on_target": self.tasks_on_target, "app_on_target": self.app_on_target,
                    "catalogue_on_target": self.catalogue_on_target, "workspace": self.workspace,
                    "launched": self.launched, "checked": self.checked, "feeds": self._feeds, "caps": self.caps,
                    "again": [{k: v for k, v in p.items() if k != "script"} for p in self.plan.parts if p.get("again")]}
            if self._pending:
                data["pending"] = self._pending
            if self.unsynced:
                data["unsynced"] = self.unsynced
            if self._seen_trials:
                data["seen_trials"] = [list(k) for k in sorted(self._seen_trials, key=str)]
            if inline:
                del data["version"]
                data["plan"] = self.plan.to_dict()
            try:
                os.makedirs(self.dir, exist_ok=True)
                if not self._planned and not inline:
                    self._save_plan()
                    self._planned = True
                ondisk.write_whole(os.path.join(self.dir, RECORD), json.dumps(data, indent=1))
            except OSError:
                if strict:
                    raise
                return False
            return True

    def _save_plan(self) -> None:
        """``plan.json``, and each script once, in its own file: the whole run's
        in ``run.sh``, a part's in ``run-<part>.sh``, where a run on this
        machine launches it (``_launch``). The parts run ``again`` are the
        record's (``_save``): only their scripts are written here, for a record
        from before ``plan.json``."""
        plan = self.plan.to_dict()
        scripts = {"run.sh": plan.pop("script")}
        for part in plan["parts"]:
            if part.get("script"):
                scripts[_base(part) + ".sh"] = part.pop("script")
            else:
                part["script"] = ""               # said here: a part without the field has its script in its file
        plan["parts"] = [p for p in plan["parts"] if not p.get("again")]
        for name, text in scripts.items():
            _write_script(self.dir, name, text)
        ondisk.write_whole(os.path.join(self.dir, PLAN), json.dumps(plan, indent=1))


    def _log_size(self) -> int:
        try:
            return os.path.getsize(self.log_path)
        except OSError:
            return 0

    def _clean(self, line: str) -> str:
        """A line as the log writes it: redacted."""
        clean = redact.redact(line.rstrip("\n"))
        for key in (self._key, *(v for n, v in self._roles.items() if n.endswith("_KEY"))):
            if key and key != settings.MODEL_KEY_PLACEHOLDER:      # the placeholder is no secret, and a common word
                clean = clean.replace(key, "[REDACTED]")
        for value in list(self._agent_keys.values()) + self._redact:
            if len(value) >= 8:
                clean = clean.replace(value, "[REDACTED]")
        return clean

    def log(self, line: str) -> None:
        if line.startswith("** ") and ("post-quantum" in line or "store now, decrypt later" in line or "openssh.com/pq" in line):
            return                                              # ssh's own warning about the host's key exchange, not the run's
        clean = self._clean(line)
        ev = progress.parse(clean)
        settled = self._settle_said()                  # never a line after trial lines a look left unsettled
        with self._lock:
            self.lines.append(clean)
            if ev is not None:
                self.events.append(ev)
            if settled and self._pending is None:
                self._write(clean)
            else:
                self._waiting.append(clean)

    def _write(self, clean: str) -> bool:
        """One line appended to the log; False when it was refused, or the run deleted."""
        if self.deleted:
            return False
        try:
            os.makedirs(self.dir, exist_ok=True)
            with open(self.log_path, "a", encoding="utf-8") as fh:
                fh.write(clean + "\n")
        except OSError:
            return False
        return True

    def _log_since(self, base: str) -> str:
        """Shell that prints a part's log from ``log_offset`` to its size
        now, between markers, and that size after them. The offset then
        moves by the log's own bytes: never by what the transport prints
        around it - OpenSSH warns on stderr at every connection to a host
        without a post-quantum key exchange, 222 bytes ahead of the command's
        output - nor by what reading it as text changes (a \\r\\n read as
        \\n), so a look never skips the log nor starts inside a character."""
        off = self.log_offset
        return (f"n=$( {{ wc -c <{base}.log; }} 2>/dev/null | tr -d ' '); [ -n \"$n\" ] || n=0; printf '\\n{LOG_FROM}\\n'; "
                f"[ \"$n\" -gt {off} ] && tail -c +{off + 1} {base}.log | head -c $((n - {off})); printf '\\n{LOG_TO} %s\\n' \"$n\"")

    @staticmethod
    def _logged(out: str) -> tuple:
        """(the log text, the log's size in bytes) from what a `_log_since`
        command printed, and nothing printed around it; ("", None) when it
        did not print them."""
        _, start, rest = out.partition(f"\n{LOG_FROM}\n")
        text, end, size = rest.rpartition(f"\n{LOG_TO} ")
        n = size.strip()
        return (text, int(n)) if start and end and n.isdigit() else ("", None)

    def _read(self, line: str) -> None:
        """One line of a part's log: `@progress <label> <done> <total>` is
        the bar the run's page draws while a part downloads, never a log
        line; any other line ends it and is logged."""
        if line.startswith("@progress "):
            bits = line.split()
            if len(bits) == 4 and bits[2].isdigit() and bits[3].isdigit():
                self.progress = {"label": bits[1], "done": int(bits[2]), "total": int(bits[3])}
            return
        self.progress = None
        self.log(line)

    def tail(self, since: int = 0, job_id: Optional[str] = None) -> List[str]:
        return self.lines_of(job_id)[since:]

    def lines_of(self, job_id: Optional[str] = None) -> List[str]:
        """The log a job's page shows. In a run of several parts: what was said before the first part began, then
        the lines of the parts that write the job (the one that writes it, and any part running it again), each
        from the line that begins it (``_launch``, followed again, run again) to the next part's. Otherwise, or
        without a job, the whole log."""
        with self._lock:
            lines = list(self.lines)
        steps = self.plan.steps()
        own = self.part_for(job_id) if job_id is not None and len(steps) > 1 else None
        if own is None:
            return lines
        where = self.plan.host.label if self.on_host else "this machine"
        begins = {}
        for p in steps:
            for said in (f"— running {p['label']} on {where}", f"— following {p['label']} again on {where}", f"— {p['label']}, on {where}"):
                begins.setdefault(said, p["id"])
        mine = {own} | {p["id"] for p in steps if p.get("again") == job_id}
        out, part = [], None
        for line in lines:
            part = begins.get(line, part)
            if part is None or part in mine:
                out.append(line)
        return out

    def part_for(self, job_id: str) -> Optional[str]:
        """The part that writes a job: the part it names (a suite's member), the agent it names (an arm of a run of several), or
        the part its name ends with (a Harbor agent in a run of several); the
        only part of a run of one."""
        steps = self.plan.steps()
        job = next((j for j in self.plan.jobs if str(j.get("name")) == job_id), None)
        if job is None:
            return None
        steps = [p for p in steps if not p.get("again")]          # a part run again later writes no job of its own
        for p in steps:
            if job.get("part", job.get("agent")) == p["id"] or job_id == f"{self.plan.name}-{p['id']}":
                return p["id"]
        return steps[0]["id"] if len(steps) == 1 else None

    def again_of(self, job_id: str) -> Optional[dict]:
        """The part running tasks of this job again (``again``), while it is the run's part under way; else None."""
        steps = self.plan.steps()
        if self.state not in ALIVE or self.part >= len(steps):
            return None
        now = steps[self.part]
        return now if now.get("again") == job_id or job_id in (now.get("jobs") or ()) else None

    def rest(self, names) -> Optional[dict]:
        """What Run again on a suite's launch starts in this run (``again``): the suite's part that writes the jobs
        ``names`` names, its own command once more, which skips each member whose job's config.json is there and
        starts the rest (``standard/cli.py``, ``_run_suite``); ``jobs``, the members it starts, whose end is then
        its own (``job_state``). None when every one is written, or no suite's part writes them."""
        jobs = [j for j in self.plan.jobs if str(j.get("name")) in set(names) and j.get("part")]     # a suite's member names its part
        part = next((p for p in self.plan.steps() if not p.get("again") and jobs and p["id"] == jobs[0]["part"]), None)
        rest = [str(j["name"]) for j in jobs if part and j["part"] == part["id"]
                and not os.path.isfile(os.path.join(self.jobs, str(j["name"]), "config.json"))]
        if not rest:
            return None
        n = 1 + sum(1 for p in self.plan.parts if p.get("again"))
        return {"id": f"again-{n}", "label": f"{part['label']} again", "again": part["id"], "jobs": rest, "script": part["script"]}

    def job_state(self, job_id: str) -> Optional[tuple]:
        """``(state, finished_at)`` for one job of this run once it has ended:
        a complete, error-free standard result when jobs share a part, then
        its own part's result when that part ran to its end - an arm that
        answered every question is done though a later one failed - else the
        run's, once the run has ended. None while it is still to come, or
        while tasks of it run again (``again_of``); once they have, the job's
        end is still its own part's."""
        if self.again_of(job_id) is not None:
            return None
        part = self.part_for(job_id)
        # Conformance runs several kits in one process. Its exit code belongs
        # to the whole step, not to each kit that already finished cleanly.
        # Read only the small result record, including on a restored run or a
        # host's mirrored jobs. Interrupted/errored jobs still use the runner.
        if self._shared(part):
            try:
                with open(os.path.join(self.jobs, job_id, "result.json"), encoding="utf-8") as f:
                    result = json.load(f)
                stats = result["stats"]
                if (result["id"] == job_id and result["n_total_trials"] > 0
                        and stats["n_completed_trials"] == result["n_total_trials"]
                        and all(stats[k] == 0 for k in ("n_errored_trials", "n_cancelled_trials", "n_running_trials", "n_pending_trials"))):
                    at = datetime.fromisoformat(result["finished_at"].replace("Z", "+00:00"))
                    return "done", at
            except (OSError, ValueError, KeyError, TypeError, AttributeError):
                pass                            # absent or being written/synced: the runner still owns the state
        end = self.ends.get(part or "")
        for p in self.plan.steps():              # a member a suite's Run again started (``rest``): that part's end
            if job_id in (p.get("jobs") or ()) and p["id"] in self.ends:
                end = self.ends[p["id"]]
        if end is not None:
            return ("done" if end["rc"] == 0 else "failed"), datetime.fromtimestamp(end["at"], tz=timezone.utc)
        if self.state in ENDED and self.finished:
            return self.state, datetime.fromtimestamp(self.finished, tz=timezone.utc)
        return None

    def refused(self, job_id: str) -> Optional[str]:
        """Why one job of this run was never written, when the run was refused
        before it: the standard's cli said so in the job's folder
        (``stage=refused`` in its ``progress.jsonl``, the only thing it
        wrote there), or the run failed before any part's launch began - a
        key not set, a host without docker. None for a run that got further,
        whose job is elsewhere or still to come. The folder is kept: it holds
        the refusal and the image's build log, and nothing reads it as a job."""
        if self.state in ALIVE:
            return None
        why = progress.refusal(progress.read(os.path.join(self.jobs, job_id)))
        if why is None and self.state == "failed" and not self.launched and not self.ends:
            why = self.error or "the run failed before it started"
        return why

    def live_state(self, job_id: str) -> Optional[str]:
        """What one job of this run is doing while the run lives: the run's
        state for the part running now, ``queued`` for a part still to come
        (the parts run one after another), and the run's own while it
        prepares or stops, which is every part's. ``not run`` for one held
        back by a pause: nothing starts it unless the page says continue. None
        once the run ended."""
        if self.state not in ALIVE:
            return None
        part, again = self.part_for(job_id), self.again_of(job_id)
        if self.state == "running" and self._shared(part) and (part == self.launched and again is None or again and "jobs" in again):
            return self._own_state(job_id)
        if self.state in ("preparing", "stopping") or part is None or part == self.launched or again is not None:
            return self.state
        return NOT_RUN if self.state == "paused" else "queued"

    def _shared(self, part: Optional[str]) -> bool:
        """Whether a standard part writes several jobs, one after the other (a suite's members, conformance's kits)."""
        return self.plan.runner == "standard" and part is not None and sum(
            self.part_for(str(j.get("name"))) == part for j in self.plan.jobs) > 1

    def _own_state(self, job_id: str) -> str:
        """One of the jobs of the part under way (``_shared``), by its own folder: finished once its result says it
        ended, refused when its start was, running once it is written, else queued, still to come."""
        folder = os.path.join(self.jobs, job_id)
        try:
            with open(os.path.join(folder, "result.json"), encoding="utf-8") as f:
                if json.load(f).get("finished_at"):
                    return "finished"
        except (OSError, ValueError, AttributeError):
            pass
        if progress.refusal(progress.read(folder)) is not None:
            return "refused"
        return "running" if os.path.isfile(os.path.join(folder, "config.json")) else "queued"

    def never_ran(self, job_id: str) -> bool:
        """The run ended before this job's part began: nothing of it was launched; or, for a part of several jobs, before
        this one's folder was."""
        ids = [p["id"] for p in self.plan.steps()]
        part = self.part_for(job_id)
        if self.state in ENDED and self._shared(part) and not os.path.isdir(os.path.join(self.jobs, job_id)):
            return True                          # a job of a part that ran others before it: never begun
        return self.state in ENDED and part in ids and part != self.launched and part not in self.ends and ids.index(part) >= self.part

    def wrote(self, job_id: str) -> bool:
        """Whether a look of this run read the job's feed (``_trial_lines``): the job was written, wherever its folder
        is now."""
        return job_id in self._feeds

    def summary(self, job_id: Optional[str] = None) -> dict:
        return {"id": self.id, "name": self.plan.name, "state": self.state, "step": self.step, "host": self.plan.host.label if self.plan.host else "this machine",
                "exit_code": self.exit_code, "error": self.error, "started": self.started, "finished": self.finished, "jobs": self.jobs,
                "job_ids": [str(j.get("name")) for j in self.plan.jobs], "lines": len(self.lines_of(job_id)), "question": self.question,
                "progress": self.progress, "stages": self.stages(job_id), "unsynced": self.unsynced, "copying": self.copying}

    def stages(self, job_id: Optional[str] = None) -> dict:
        """The stages said so far, folded for the page (``progress.fold``).
        Once the run has ended, no stage is running or waiting any more.
        With a job, read its own progress (also mirrored from a host), beside
        the shared host preparation. Never borrow another part's stages when
        the job has not written progress yet. Counts are the events' own."""
        with self._lock:
            events = list(self.events)
        state = self.state
        if job_id is not None:
            if job_id not in {str(j.get("name")) for j in self.plan.jobs}:
                return progress.fold([])
            own = progress.read(os.path.join(self.jobs, job_id))
            # Old single-job runners may say progress only on stderr.
            if own or len(self.plan.jobs) != 1 or len(self.plan.steps()) != 1:
                shared = {"connect", "uv", "tasks", "app", "harbor"}
                events = [e for e in events if e.get("stage") in shared or
                          (e.get("stage") == "plan" and set(str(e.get("stages", "")).split(",")) <= shared)] + own
            end = self.job_state(job_id)
            state = end[0] if end else state
        got = progress.fold(events)
        if state in ("done", "failed", "stopped"):
            def finish(rows):
                return [dict(r, state="done" if state == "done" else "failed") if r["state"] == "running" else r
                        for r in rows if r["state"] != "waiting"]
            got["stages"] = finish(got["stages"])
            if got["units"] and "environments" in got["units"]:
                got["units"]["environments"] = finish(got["units"]["environments"])
            got["current"] = None
        return got


    def start(self) -> "Execution":
        self._save()
        self.thread = threading.Thread(target=self._main, name=f"run-{self.plan.name}", daemon=True)
        self.thread.start()
        return self

    def file_under(self, workspace: str, *, persist: bool = True) -> None:
        """Record the workspace; before launch, defer persistence to start()."""
        self.workspace = workspace
        if persist:
            self._save()

    def resume(self) -> "Execution":
        """Pick a recorded run up where it was: the part that was running is
        followed again, a pause waits again, the rest runs on."""
        self.thread = threading.Thread(target=self._main_resumed, name=f"run-{self.plan.name}", daemon=True)
        self.thread.start()
        return self

    def continue_(self) -> None:
        """Answer a pause: go on with the next agent."""
        self.question = None
        self._decision.set()

    def stop(self) -> None:
        """Say so at once - the page reads `stopping` on its next tick - and
        let the run's own thread do the rest: the command it is inside gives
        way (`subprocess_run`, `stop=`), the follow loop returns, `_done`
        ends the part on the target (`_kill_part`) - one whose launcher it
        cut short included - copies the job back from a host once more, and
        records `stopped` (`_done` says the rule). Nothing
        here waits on the host, so a host that does not answer cannot hold
        the button. Under the profile lock: never between a Delete's look at the run and its move."""
        with identity.held(), self._turn:
            if self.state not in ALIVE:
                return
            self.state = "stopping"
            self.log("— stop requested")
            self._save()
            self._stop.set()
            self._decision.set()

    def _kill_part(self) -> Optional[int]:
        """The part that may be running on the target (``_live``) ended by
        the Stop - unless it had ended by itself - and the part's result
        returned. One command, through the plain runner since the stop is
        already set, reads the part's exit code before it ends anything: a
        part that has one ended by itself before the Stop reached it -
        between two of ``_follow``'s looks, or while Nullius was away - and
        its end is recorded as the look would have recorded it; its exit
        code is returned. Otherwise its processes are ended, by their
        process groups, found as ``_part_pids`` finds them, so a part is
        ended though its launcher was cut short before its pid came back,
        and a pid the record kept is signalled only while it is still the
        part's own. Once they are gone - half a second at most - the exit
        code is read again: a part that ended by itself between the first
        read and the kill has it now, and keeps it. One the kill ended has
        none, since its detached shell, which writes it, dies with it - so
        every process group is signalled before any single process, lest
        the script's own bash die alone and its shell write that down.

        The Stop ended it - 130 - when anything of it was there (its claim,
        pid file, log or a process), or its launch had begun (``launched``:
        its script or its launcher on the way, cut short before anything of
        it reached the target); None when none of that, nor any part under
        way: the Stop ended none. A target that does not answer ended
        nothing: 130, and the part stays under way (``_live``).

        A launcher cut short may yet start the detached shell after this has
        looked - on a host the launcher goes on when the ssh that carried it
        is gone. So the Stop is left in the run directory first
        (``run-<part>.stop``), and the detached shell looks for it after
        writing its pid and before running the script: either it sees the
        Stop and runs nothing, or its pid was on disk, and the shell in the
        process table, before this looked."""
        part = self._live
        if part is None:
            return None
        base = _base(part)
        command = ('export PATH="$HOME/.local/bin:$PATH"; ' + f"cd {self._q(self._run_dir())} 2>/dev/null || exit 0; "
                   f"ended() {{ e=$(head -c 32 {base}.exit 2>/dev/null | tr -cd 0-9); [ -z \"$e\" ] || "
                   f"{{ {self._log_since(base)}; printf '\\n__part__ %s' \"$e\"; exit 0; }}; }}; ended; : >{base}.stop; "
                   f"s=none; [ -e {base}.launch ] || [ -e {base}.pid ] || [ -e {base}.log ] && s=stopped; k=$({_part_pids(part, [self.pid])}); "
                   f"for p in $k; do s=stopped; kill -TERM -- -$p 2>/dev/null; done; for p in $k; do kill -TERM $p 2>/dev/null; done; "
                   f"for i in 1 2 3 4 5 6 7 8 9 10; do a=; for p in $k; do kill -0 $p 2>/dev/null && a=1; done; [ -n \"$a\" ] || break; sleep 0.05; done; "
                   + (f"rm -rf {self._licence_dir()}; " if self._licence_dir() else "")
                   + f"ended; printf '\\n__part__ %s' \"$s\"")
        argv = self.plan.host.argv(command, timeout=15) if self.on_host else ["bash", "-c", command]
        rc, out = self._run_plain(argv, STOP_WAIT)
        if rc != 0:
            return 130                                   # not answered: the part stays under way, for ``_done`` to ask again
        self._live = None                                # answered: it ended, by itself or by this
        text, mark, code = out.rpartition("\n__part__ ")
        code = code.strip()
        if not mark or code == "none":
            # A stopped launch may have left no files.
            return 130 if self.launched == part["id"] else None
        if not code.isdigit():
            return 130
        text, size = self._logged(text)
        for line in text.splitlines():
            self._read(line)
        self._trial_lines()
        with self._turn:
            if size is not None and size > self.log_offset:
                self.log_offset = size
            self.ends[part["id"]] = {"rc": int(code), "at": time.time(), "label": part["label"]}
            self.part = [p["id"] for p in self.plan.steps()].index(part["id"]) + 1
            self.pid, self._live = None, None
        return int(code)

    def _main(self) -> None:
        try:
            os.makedirs(self.jobs, exist_ok=True)
            problem = self.plan.check()
            if problem:
                return self._fail("plan", problem)
            missing = self._missing()
            if missing:
                return self._fail("credentials", missing)
            if not (self._prepare(fresh=False, again=True) if self.checked else self._prepare(fresh=True)):
                return
            self._parts()
        except Exception as e:                           # a step that raised is a failed run, not a dead thread
            self._fail(self.step or "run", f"{type(e).__name__}: {e}")

    def _unbegun(self) -> Optional[bool]:
        """Whether a restored run is checked as a fresh launch is (``_main``):
        no part of it ended, and none reached the target - none was sent
        (``launched``, saved before one is), or, sent or from a record before
        ``checked``, none left a claim, pid, log or exit code there. False
        when one did: it resumes. On a host, a run folder that is not there
        takes the fresh path, name check included; one there that holds no
        part of this run cannot be told from another run's, and None: the run
        failed, as it does when the host does not say - unless a part was
        launched, which is followed as before."""
        if self.state not in ("preparing", "running") or self.ends:
            return False
        sent = bool(self.launched) or self.checked is None          # a part of its own may be on the target
        names = [f"{_base(p)}.{ext}" for p in self.plan.steps() for ext in ("launch", "pid", "log", "exit")]
        if not self.on_host:
            return not (sent and any(os.path.lexists(os.path.join(self.dir, n)) for n in names))
        rc, out = self._sh(f"cd {self._q(self._run_dir())} 2>/dev/null || {{ echo @absent; exit 0; }}; for f in "
                           + " ".join(shlex.quote(n) for n in names) + '; do [ -e "$f" ] && echo @part; done; echo @looked', 30)
        words = out.split()
        if rc != 0 or not {"@absent", "@looked"} & set(words):
            if self.state == "running":                   # a part may be running: followed as before (``_settle``)
                self.log(f"  {self.plan.host.label} did not say whether the run's folder is there; following the run as recorded")
                return False
            self._fail("connect", f"{self.plan.host.label} did not say whether the run's folder is there: " + out.strip()[-400:])
            return None
        if sent and "@part" in words:
            return False
        self.checked = False                             # not its own as far as anyone can tell: never removed with it (``deletion``)
        if "@absent" in words:
            return True
        self._fail("name", "cannot confirm the host folder belongs to this run; delete it and launch again")
        return None

    def _checked(self) -> bool:
        """The fresh checks passed, saved before the target is changed: a
        restart then knows the run's folder there is its own. False, the run
        failed, when it cannot be saved."""
        self.checked = True
        try:
            if self._save(strict=True):
                return True
            why = "the run was deleted"
        except OSError as e:
            why = f"the run's record could not be saved ({e.strerror or e})"
        self.checked = False
        self._fail(self.step or "run", why + "; nothing was changed on the target")
        return False

    def _missing(self) -> Optional[str]:
        """Why the run's key or endpoint cannot be sent, or None: not set, or holding a line break."""
        harbor_model = "NULLIUS_HARBOR" in (self.plan.script + "".join(p.get("script", "") for p in self.plan.parts)) and self.plan.model
        if not self._key and harbor_model:
            return f"{self.plan.key_var} is not set in Settings; the run would have no model key"
        if not self._key and self.plan.runner != "harbor" and not self.plan.keyless:
            return f"{self.plan.key_var} is not set in Settings; the producers and the judge would have no model key"
        if not self._url and self.plan.url_var and not self.plan.keyless and (harbor_model or self.plan.runner != "harbor"):
            return f"{self.plan.url_var} is not set in Settings; an OpenAI-compatible endpoint has no default, so the run would have nowhere to send its calls"
        for role, c in sorted((self.plan.roles or {}).items()):
            k, u = providers.role_vars(role)
            if k in self._roles and not self._roles[k]:
                return f"{c.get('key_var')} is not set in Settings; the {role} would have no model key"
            if k in self._roles and not self._roles[u] and c.get("url_var"):
                return f"{c['url_var']} is not set in Settings; the {role}'s endpoint has no default"
        return self._line_break()

    def again(self, part: dict, env=os.environ, settle: Optional[tuple] = None) -> "Execution":
        """One more part, in this ended run's folder where it ran - here, or on
        its host: a standard ``rerun`` of chosen tasks of one of its jobs
        (``part["again"]``, the job; ``standard/pages/recipe.py`` ``again``),
        or a suite's part once more (``rest``). The run is taken up as it
        was started: the target made ready again (its folder is its own, so
        its name is not asked), the running backend and
        catalogue sent again, the key and the endpoint read now from ``env``
        and sent over stdin, the part launched detached and followed, the job
        mirrored back as it goes. The part's files are its own
        (``run-<part>``): nothing of a part before is read as its. Its end is
        the run's; each job's own end stays its first part's (``job_state``).
        ValueError while the run lives or is being deleted, or a part before
        has its id or script; OSError when its record cannot be saved,
        ``Unreadable`` when a key Settings holds or a file there cannot be
        read: the run then as it was and nothing started. ``settle``: (job,
        cap), the cap set on the page that the job's record now holds, dropped
        with the record that starts the part while ``caps`` still has it. Under the profile lock
        (``ondisk.Busy`` when it is not had in time): a Delete sees it started, or it sees the run deleted."""
        with identity.held(ondisk.deadline()), self._turn:
            if self.state in ALIVE:
                raise ValueError(f"{self.plan.name} is {self.state}: a run takes one more part once it has ended")
            if self.deleted:
                raise ValueError(f"{self.plan.name} is being deleted: nothing was started")
            if self.copying:
                raise ValueError(f"{self.plan.name} is copying its job back: nothing was started")
            name = _base(part) + ".sh"
            if any(p.get("id") == part["id"] or _base(p) + ".sh" == name for p in self.plan.parts):
                raise ValueError(f"{self.plan.name} ran {name} already: nothing was started")
            path = os.path.join(self.dir, name)
            text = part["script"] if part["script"].endswith("\n") else part["script"] + "\n"
            if os.path.lexists(path):                    # left by a run killed before its record: kept as it is
                try:
                    orphan = False
                    if stat.S_ISREG(os.lstat(path).st_mode):     # never a fifo's open, which waits with the lock held
                        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
                        with os.fdopen(fd, "rb") as fh:
                            orphan = stat.S_ISREG(os.fstat(fd).st_mode) and fh.read() == text.encode("utf-8")
                except OSError as e:
                    raise Unreadable(f"{path} could not be read ({e.strerror or e})") from e
                if not orphan:
                    raise ValueError(f"{path} is there already and no part of {self.plan.name} runs it: "
                                     "remove it, then retry. Nothing was started")
            fields = ("part", "state", "step", "exit_code", "error", "question", "finished", "pid", "_live", "log_offset",
                      "progress", "_stop", "_decision", "_key", "_url", "_roles", "_agent_keys", "caps")
            was, made = {k: getattr(self, k) for k in fields}, False
            try:
                self._credentials(None, None, env)
                if not os.path.lexists(path):
                    _write_script(self.dir, name, text)  # first: a record never names a script that is not there
                    made = True
                self.plan.parts.append(dict(part))
                self.part = [p["id"] for p in self.plan.steps()].index(part["id"])
                self.state, self.step, self.exit_code, self.error, self.question, self.finished = "preparing", "", None, None, None, None
                self.pid, self._live, self.log_offset, self.progress = None, None, 0, None
                self._stop, self._decision = threading.Event(), threading.Event()
                if settle and settle[0] in self.caps and self.caps[settle[0]] == settle[1]:
                    self.caps = {k: v for k, v in self.caps.items() if k != settle[0]}
                # a record from before plan.json stays one until the part has started: no file of the run's is rewritten here
                if not self._save(strict=True, inline=not self._planned):
                    raise ValueError(f"{self.plan.name} was deleted: nothing was started")
            except BaseException as err:
                for k, v in was.items():
                    setattr(self, k, v)
                if self.plan.parts and self.plan.parts[-1].get("id") == part["id"]:
                    self.plan.parts.pop()
                if made:
                    try:
                        os.unlink(path)
                    except OSError:
                        if isinstance(err, OSError) and not isinstance(err, Unreadable):
                            raise OSError(err.errno, f"{err.strerror or err}; {path} stays: remove it before a retry") from err
                raise
            self.log(f"— {part['label']}, on {self.plan.host.label if self.on_host else 'this machine'}")
        self.thread = threading.Thread(target=self._main_again, name=f"run-{self.plan.name}", daemon=True)
        self.thread.start()
        return self

    def _main_again(self) -> None:
        try:
            missing = self._missing()
            if missing:
                return self._fail("credentials", missing)
            if not self._prepare(fresh=False, again=True):
                return
            self._parts()
        except Exception as e:
            self._fail(self.step or "run", f"{type(e).__name__}: {e}")

    @property
    def copying(self) -> bool:
        return self._copying is not None and self._copying.is_alive()

    def copy_back(self) -> "Execution":
        """Copy back: the job this ended run left on its host (``unsynced``)
        copied here again, in a thread of its own, through the plain runner so
        a Stop's event does not cut it short. Then its end is said again as
        ``_done`` says it, the job no longer in it once the copy went through.
        ValueError while it lives, is being deleted or copied back, or left no
        job behind: nothing is copied. Under the profile lock, as ``again``."""
        with identity.held(ondisk.deadline()), self._turn:
            if self.state in ALIVE:
                raise ValueError(f"{self.plan.name} is {self.state}: its job comes back as it runs")
            if self.deleted:
                raise ValueError(f"{self.plan.name} is being deleted: nothing was copied")
            if self.copying:
                raise ValueError(f"{self.plan.name} is copying its job back already")
            if not self.on_host or not self.unsynced:
                raise ValueError(f"{self.plan.name} left no job on a host: nothing to copy back")
            self.log(f"— copying the job back from {self.plan.host.label}")
            self._copying = threading.Thread(target=self._copy_again, name=f"copy-{self.plan.name}", daemon=True)
            self._copying.start()
        return self

    def _copy_again(self) -> None:
        try:
            self._mirror(self._run_plain)
        except OSError as e:
            self.unsynced = e.strerror or str(e)
            self.log("  the job did not sync back: " + self.unsynced)
        with self._turn:
            if self.exit_code is not None:               # a step that failed (``_fail``) keeps its own error
                self._ended(self.exit_code, self.state == "stopped")
            if not self.unsynced:
                self.log(f"✓ the job came back from {self.plan.host.label}")
            self._save()

    def holds(self, job_id: str) -> Optional[str]:
        """Why this run cannot run tasks of its job ``job_id`` again where it
        ran, or None when it can: the job's record is there, or the config of
        a run killed before it wrote one (``rerun.killed``) - asked of its
        host now, whose copy Delete launch may have taken."""
        if job_id not in {str(j.get("name")) for j in self.plan.jobs}:
            return f"{self.plan.name} wrote no job {job_id}"
        if not self.on_host:
            here = os.path.join(self.jobs, job_id)
            held = os.path.isfile(os.path.join(here, "result.json")) or os.path.isfile(os.path.join(here, "config.json"))
            return None if held else f"This machine no longer holds {job_id}"
        job = f"{self._run_dir()}/jobs/{job_id}"
        found = f"[ -f {_rq(job + '/result.json')} ] || [ -f {_rq(job + '/config.json')} ]"
        rc, out = self._run_plain(self.plan.host.argv(f"{{ {found}; }} && echo @held || echo @gone", timeout=15), 30)
        words = out.split()
        if rc == 0 and "@held" in words:
            return None
        if rc == 0 and "@gone" in words:
            return f"{self.plan.host.label} no longer holds {job_id}: nothing was started"
        return f"{self.plan.host.label} did not say whether it holds {job_id}: " + redact.redact(out.strip()[-200:])

    def _main_resumed(self) -> None:
        try:
            self.log(f"— Nullius is back; picking the run up at {self.plan.steps()[min(self.part, len(self.plan.steps()) - 1)]['label']}")
            unbegun = self._unbegun()
            if unbegun is None:
                return
            if unbegun:                                  # checked as a fresh launch is, its key read at restore
                self.state, self.pid, self.log_offset = "preparing", None, 0
                return self._main()
            if self.state == "preparing":
                if not self._prepare(fresh=False):
                    return
            self._parts(resumed=True)
        except Exception as e:
            self._fail(self.step or "run", f"{type(e).__name__}: {e}")

    def _fail(self, step: str, why: str) -> None:
        with self._turn:                                 # its end and its record together, as ``_done``'s: a Delete finds both or neither
            stopped = self._stop.is_set()                # read under the lock Stop sets it under: a Stop said meanwhile is seen
            if not stopped:
                self._stage_end("failed", detail=why[:300])
                self.step, self.state, self.error, self.finished = step, "failed", why, time.time()
                self.log(f"✕ {step}: {why}")
                self._save()
        if stopped:                                      # a step cut short by a Stop is the stop, not a failure
            self._done(130)

    def _done(self, rc: int) -> None:
        """The run's end, recorded once: ``done`` or ``failed`` by ``rc``,
        or ``stopped`` under a Stop. What a Stop records is the same whether
        it was said to this run or read from a record by a restart, which
        has taken the part from the target first (``_settle``):

        - a part that ended by itself keeps its result. The part under way
          (``_live``) is asked for its exit code before anything is ended
          (``_kill_part``), and an end found there - since the run's last
          look, or while Nullius was away - is recorded as that look would
          have recorded it: its job reads done or failed.
        - a part the Stop ended - found on the target without an exit code -
          is 130, the line is ``✕ stopped during <part>: exit 130``, and its
          job reads ``stopped``, the run's.
        - a target that does not answer is asked again every ``SYNC_EVERY``
          until it does, said once: the part may be running on there, so
          the run stays ``stopping``, and a restart asks again too. On a
          host, Delete launch may take it meanwhile (``unanswered``): its
          folder here goes, and nothing of it is asked or written again.
        - the run's exit code is its last part's result: the exit code of a
          part that ended by itself, 130 for one the Stop ended. With no
          part under way - a pause, the moment between two parts, a part
          with nothing of it on the target yet - it is the exit the run
          had: the last part's own (0 before any), or 130 for a step the
          Stop cut short (``_fail``) - a part's launch included, though
          nothing of the part reached the target: the record names the part
          whose launch began (``launched``), so a restart records the 130
          too.
        - the line says the run was stopped, and where: ``during <part>``
          for a part the Stop ended, else ``before`` the next part, or
          ``after`` the last one - ``✕ stopped before <part>: exit <rc>``,
          never ``✓ finished``, whatever the exit.
        - on a host, the job is copied back once more before the run is
          recorded, once a part has run: the trials that ended there since
          the run's last look are here, and said. The copy goes through the
          plain runner, and the kill it answered and the copy together take
          at most ``STOP_WAIT``; a host that took it all is not asked again.
        - a job the last copy back left on the host (``_mirror``) is said in
          the run's error, stopped or not, and a run with one is never done
          until Copy back fetches it (``copy_back``).

        The next part is never started."""
        live, ended = self._live, None
        if self._stop.is_set():
            until = time.monotonic() + STOP_WAIT
            ended = self._kill_part()
            if self._live is not None:
                self.log(f"  {self.plan.host.label if self.on_host else 'this machine'} did not answer the Stop: "
                         f"{live['label']} may still be running there; asking again until it answers")
            while self._live is not None:                # stopping meanwhile, after a restart too: never recorded ended
                with self._turn:
                    if self.deleted:                     # Delete took it from this machine: nothing of it is written again
                        return
                    self.unanswered = self.on_host       # on this machine the part runs in the very folder Delete takes
                time.sleep(SYNC_EVERY)
                until = time.monotonic() + STOP_WAIT
                ended = self._kill_part()
            with self._turn:
                if self.deleted:
                    return
                self.unanswered = False
            if ended is not None:
                rc = ended
            if self.on_host and (ended is not None or self.ends):
                left = until - time.monotonic()
                if left >= 1:
                    self._mirror(self._run_plain, left)
                else:
                    self.unsynced = f"the host took the Stop's {int(STOP_WAIT)} s"
                    self.log("  the job did not sync back: " + self.unsynced)
        with self._turn:                                 # a Stop said as the run ends is "stopped", never left "stopping"
            self.exit_code, self.finished, self.pid = rc, time.time(), None
            self._ended(rc, self._stop.is_set())
            if self.state == "stopped":
                steps = self.plan.steps()
                where = (f"during {live['label']}" if live is not None and ended is not None and live["id"] not in self.ends
                         else f"before {steps[self.part]['label']}" if self.part < len(steps) else f"after {steps[-1]['label']}")
                self.log(f"✕ stopped {where}: exit {rc}")
            else:
                self.log(f"{'✓' if self.state == 'done' else '✕'} finished: exit {rc}")
            self._save()

    def _ended(self, rc: int, stopped: bool) -> None:
        """The state and error of a run that ended with ``rc``: from its
        parts' ends and the job it left on its host (``unsynced``)."""
        self.state = "stopped" if stopped else ("done" if rc == 0 and not self.unsynced else "failed")
        failed = [f"{e['label']} exited {e['rc']}" for e in self.ends.values() if e.get("rc")] if self.state == "failed" else []
        if self.unsynced:
            failed.append(f"the job did not come back from {self.plan.host.label}: {self.unsynced}")
        self.error = "; ".join(failed) or (f"the run exited {rc}" if self.state == "failed" else None)

    def _begin(self, step: str, what: str, stage: bool = False) -> None:
        """A step of the run, said and saved. ``stage``: one that gets the
        target ready, said as a stage (``progress``) that ends with the next
        such step, the preparation's end (``_stage_end``) or a failure."""
        self.step = step
        if stage:
            self._stage_end()
            self._open = (step, time.monotonic())
            self.log(progress.line(step, "start", detail=what))
        else:
            self.log(f"— {what}")
        self._save()

    def _stage_end(self, state: str = "done", **fields) -> None:
        """The step under way said ended - done, or failed - with its seconds."""
        if self._open is None:
            return
        step, t0 = self._open
        self._open = None
        self.log(progress.line(step, state, seconds=round(time.monotonic() - t0, 1), **fields))

    def _pause(self, label: str, rc: int, remaining: List[dict]) -> bool:
        """An agent's run failed with more to come: wait for the page to say
        continue or stop. True to go on; False at once for a Stop said since
        the part ended, which this would otherwise clear and pause over."""
        return self._ask(label, rc, remaining) and self._wait_decision(remaining)

    def _ask(self, label: str, rc: int, remaining: List[dict]) -> bool:
        """The pause's question, put and saved; False, and nothing asked, once
        a Stop is said."""
        with self._turn:
            if self._stop.is_set():
                return False
            self._decision.clear()                # before the page can see "paused" and answer
            self.state = "paused"
            self.question = f"{label} exited {rc}. Continue with {remaining[0]['label']}, or stop? A failure this early usually means the dataset or the environment, not the agent."
            self.log(f"✕ {label} exited {rc} — waiting: continue with {remaining[0]['label']}, or stop?")
            self._save()
        return True

    def _wait_decision(self, remaining: List[dict]) -> bool:
        self._decision.wait()
        if self._stop.is_set():
            return False
        self.state, self.question = "running", None
        self.log(f"— continuing with {remaining[0]['label']}")
        self._save()
        return True

    def _settle_said(self, at: Optional[int] = None) -> bool:
        """The pending trial lines (``_trial_lines``) checked against the log's
        bytes from where they began, in this process or after a restart: those
        there whole, in order, move their job's feed past their trial ends (to
        ``at`` when all are); the start of the next one, cut short and nothing
        after it, is taken out; the record is saved without them, and the rest
        are said at the next look. True once saved, or with nothing pending;
        until then the record keeps them and every look stops here."""
        if self._pending is None:
            return True
        with self._turn, self._lock:
            pending = self._pending
            if pending is None:
                return True
            job, start = str(pending.get("job")), int(pending.get("from", 0))
            try:
                with open(self.log_path, "rb") as fh:
                    fh.seek(start)
                    there = fh.read()
            except FileNotFoundError:
                there = b""                                  # no log yet: none of them got there
            except OSError:
                return False
            n, end = 0, 0
            said = pending.get("said") or []
            for line, _ in said:
                b = (line + "\n").encode("utf-8")
                if there[end:end + len(b)] != b:
                    break
                n, end = n + 1, end + len(b)
            rest = there[end:]
            if rest and n < len(said) and (said[n][0] + "\n").encode("utf-8").startswith(rest):
                try:
                    os.truncate(self.log_path, start + end)
                except OSError as e:
                    said_so = f"  the log's last line, cut short, could not be taken out: {e}"
                    if said_so not in self.lines:           # said on the page once, not at every look that tries again
                        self.lines.append(said_so)
                    return False
                self._unread = True                          # the page reads the log as it is now
            feeds, seen = dict(self._feeds), self._seen_trials
            if n:
                self._feeds[job] = at if at is not None and n == len(said) else int(said[n - 1][1])
                self._seen_trials = {k for k in self._seen_trials if k[0] != job}
            self._pending = None
            if not self._save():
                self._pending, self._feeds, self._seen_trials = pending, feeds, seen
                return False
            for line in self._waiting:
                self._write(line)
            self._waiting = []
            return True

    def _trial_lines(self) -> None:
        """One line per trial that ended since the last look, read from the
        jobs' own feeds, so the log says what finished as it finishes. Each
        feed is read from where the last look left it, and that position is
        saved with the record as soon as its trials are said, so a restart
        says none of them twice. Before a job's lines, the record holds them,
        where in the log they begin, and the feed position each says up to; no
        other line is logged until the last, and the log's bytes then tell
        which got there (``_settle_said``). No line is written without that
        record, none after one refused, and no look reads on until it is settled.
        A record from before the positions holds the
        trials it said instead: a feed of its is read once from its start,
        those left out."""
        if not self._settle_said():
            return
        try:
            names = sorted(os.listdir(self.jobs))
        except OSError:
            return
        for name in names:
            feed = os.path.join(self.jobs, name, "events.jsonl")
            old = () if name in self._feeds else self._seen_trials
            ends: Dict[str, int] = {}
            lines: List[tuple] = []                          # (line, the feed's position after its trial end)
            try:
                with open(feed, "rb") as fh:
                    at = self._feeds.get(name, 0)
                    if at > os.fstat(fh.fileno()).st_size:
                        at = 0                               # shorter than what was read: another feed under the name
                    fh.seek(at)
                    for line in fh:
                        if not line.endswith(b"\n"):
                            break                            # a line still being written: read whole at the next look
                        at += len(line)
                        raw = line.decode("utf-8", "replace")
                        if '"trial.end"' not in raw:
                            continue
                        try:
                            ev = json.loads(raw)
                        except ValueError:
                            continue
                        if ev.get("event") != "trial.end" or ev.get("back"):
                            continue                         # a try put back after a Stop ended nothing new
                        if old:
                            # a trial run again ends once more in the same feed: its later ends were recorded as said too
                            k = ends[str(ev.get("trial"))] = ends.get(str(ev.get("trial")), 0) + 1
                            if (name, ev.get("trial") if k == 1 else f"{ev.get('trial')}#{k}") in old:
                                continue
                        d = ev.get("durations") or {}
                        secs = sum(v for v in d.values() if isinstance(v, (int, float)))
                        reward, score = ev.get("reward"), ev.get("score")
                        # a trial its benchmark scored without a pass or fail is neither mark: its score is said
                        mark = "✓" if ev.get("outcome") == "resolved" else "·" if ev.get("outcome") == "scored" else "✕"
                        lines.append((f"  {mark} {name} · {ev.get('task') or ev.get('trial')} · {ev.get('outcome')}"
                                      + (f" · reward {reward}" if reward is not None else f" · score {score:.3g}" if isinstance(score, (int, float)) else "")
                                      + (f" · {parse.took(secs)}" if secs else ""), at))
            except OSError:
                continue
            # the lines and the position together, so a record saved meanwhile (_save) has neither or both
            with self._turn, self._lock:
                if not lines:
                    self._feeds[name] = at
                    self._seen_trials = {k for k in self._seen_trials if k[0] != name}
                    continue
                clean = [self._clean(line) for line, _ in lines]
                self._pending = {"job": name, "from": self._log_size(), "said": [[c, pos] for c, (_, pos) in zip(clean, lines)]}
                if not self._save():
                    self._pending = None
                    return
                kept = self.lines                            # read before the lines are written: a restored run reads its log first
                for c in clean:
                    if not self._write(c):
                        break
                    kept.append(c)
                if not self._settle_said(at):
                    return


    @property
    def on_host(self) -> bool:
        return self.plan.host is not None

    def _remote(self, *parts: str) -> str:
        return "/".join((REMOTE_HOME,) + parts)

    def _run_dir(self) -> str:
        return self._remote("runs", self.plan.name) if self.on_host else self.dir

    def _q(self, path: str) -> str:
        return _rq(path) if self.on_host else shlex.quote(path)

    def _sh(self, command: str, timeout: float = 600.0, stdin: Optional[str] = None) -> tuple:
        """One command on the target, with uv on the PATH; (returncode, output)."""
        command = 'export PATH="$HOME/.local/bin:$PATH"; ' + command
        if self.on_host:
            return self._run(self.plan.host.argv(command, timeout=15), timeout, stdin)
        return self._run(["bash", "-c", command], timeout, stdin)

    def _ssh_prefix(self) -> str:
        return " ".join(shlex.quote(a) for a in self.plan.host.argv("", timeout=15)[:-2])   # ssh + options, without target and command

    def _target(self) -> str:
        return self.plan.host.argv("")[-2]

    def _copy_to(self, src: str, dest: str) -> tuple:
        return self._run(["rsync", "-az", "--delete", "-e", self._ssh_prefix(), src.rstrip("/") + "/", f"{self._target()}:{dest}"], 900)

    def _copy_back(self, run: Optional[Callable] = None, timeout: float = 900.0) -> tuple:
        started = time.monotonic()
        copy = run or self._run
        # a file being written there (ondisk.write_whole's .part, renamed once whole) would stay here: not copied
        result = copy(["rsync", "-az", "--exclude=.*.part", "-e", self._ssh_prefix(),
                       f"{self._target()}:{self._remote('runs', self.plan.name, 'jobs')}/", self.jobs + "/"], timeout)
        if result[0] == 0 and self.plan.runner == STANDARD and self.catalogue_on_target:
            # Proofs write back to this run's definitions. Keep them beside
            # the job evidence, without replacing this user's catalogue.
            local = os.path.join(self.dir, "catalogue")
            os.makedirs(local, exist_ok=True)
            result = copy(["rsync", "-az", "-e", self._ssh_prefix(),
                           f"{self._target()}:{self.catalogue_on_target}/", local + "/"],
                          max(0.1, timeout - (time.monotonic() - started)))
        return result


    def _prepare(self, fresh: bool = True, again: bool = False) -> bool:
        """The target ready for the parts: the tasks, and what the run needs
        there - for a Harbor recipe docker, here or on a host, and the Harbor it pins
        or, without a pin, the harbor
        on the host's PATH; uv and the runner snapshot for the standard. False when a step
        failed and said so.

        A ``fresh`` run on a host first asks whether its run directory is
        there already, and stops before anything is sent when it is: a
        leftover of the same name would otherwise read as this run's parts,
        claimed or ended already.
        A restored run's directory is its own, and so is the directory of a
        run taken up ``again``, which is checked and said as a fresh one is."""
        self.harbor = "harbor"
        if (fresh or again) and not self.on_host and (self.plan.runner == "harbor" or self.plan.docker):
            # before a pin is built: a run here without docker would start, and every trial fail at its container
            why = (docker_here(self._sh) if self.plan.runner == "harbor"
                   else docker_here(self._sh, "this recipe runs its units in containers", container.DOCKER))
            if why:
                self._fail("docker", why)
                return False
        if fresh and not self.on_host and not self._checked():
            return False
        pin = self.plan.harbor_pin if self.plan.runner == "harbor" else {}
        if (fresh or again) and (self.on_host or pin):
            self.log(progress.line("plan", stages=",".join(
                (["harbor"] if pin else []) + (["connect", *(["uv"] if pin or self.plan.runner != "harbor" else []),
                                                *(["tasks"] if self.plan.tasks else []), *(["app"] if self.plan.runner == STANDARD else [])]
                                               if self.on_host else []))))
        record = self._pin_here(pin) if pin else None
        if pin and record is None:
            return False
        if not self.on_host:
            if pin:
                rc, _ = self._sh("command -v uvx", 30)
                if rc != 0:
                    self._fail("harbor", "uv is not on this machine's PATH; the Harbor this recipe pins runs through uvx")
                    return False
                os.makedirs(self.dir, exist_ok=True)
                self.harbor = harbor_source.write_wrapper(os.path.join(self.dir, "harbor"), record,
                                                          shlex.quote(os.path.join(self.pins, harbor_source.key_of(pin))), pin.get("extras", []))
            # absolute: the part runs from its run directory, never from where this process started
            self.tasks_on_target = os.path.abspath(os.path.expanduser(self.plan.tasks)) if self.plan.tasks else ""
            if self.plan.runner == STANDARD:
                self.catalogue_on_target = self._catalogue
                if os.path.isfile(os.path.join(REPO, "app", "nullius", "standard", "cli.py")):
                    self.app_on_target = REPO
                else:
                    got = self._app_here()
                    if got is None:
                        return False
                    self.app_on_target = got[1]
            self._stage_end()
            self._save()
            return True
        host = self.plan.host
        self._begin("connect", f"connecting to {host.label}", stage=True)
        probe = hosts.test(host, run=lambda argv, t: _probe(self._run, argv[:-1] + ['export PATH="$HOME/.local/bin:$PATH"; ' + argv[-1]], t))
        if not probe["ok"]:
            self._fail("connect", probe["error"])
            return False
        if fresh:
            rc, out = self._sh(f"[ -e {_rq(self._run_dir())} ] && echo @taken; true", 30)
            if rc != 0:
                self._fail("connect", "the host did not say whether the run's name is free: " + out.strip()[-400:])
                return False
            if "@taken" in out.split():
                self._fail("name", name_taken(self.plan.name, host.label))
                return False
            if not self._checked():
                return False
        # what this run needs of the host, and nothing it does not
        if self.plan.runner == "harbor":
            self.log(f"  {probe['hostname'] or host.label}: docker {'yes' if probe['docker'] else 'no'}"
                     + (f" · uv {'yes' if probe['uv'] else 'no'}" if pin else f" · harbor {(probe['harbor_version'] or 'yes') if probe['harbor'] else 'no'}"))
            if not probe["docker"]:
                self._fail("connect", "docker is not on the host; a Harbor run needs it")
                return False
            if probe["docker_ok"] is False:
                self._fail("connect", "docker is on the host but this user cannot use it (docker ps failed)")
                return False
            if not pin and not probe["harbor"]:
                self._fail("connect", "harbor is not on the host's PATH (~/.local/bin included); install the Harbor this recipe needs there")
                return False
        elif self.plan.runner == STANDARD:
            # the standard's own cli: python3 and git there, docker or podman when its units run in containers
            engine = probe["engine"]
            self.log(f"  {probe['hostname'] or host.label}: uv {'yes' if probe['uv'] else 'no'} · {engine or 'docker'} {'yes' if engine else 'no'}")
            if self.plan.docker and not engine:
                self._fail("connect", "neither docker nor podman is on the host: this recipe runs its units in containers")
                return False
            if self.plan.docker and probe[engine + "_ok"] is False:
                self._fail("connect", f"{engine} is on the host but this user cannot use it ({engine} ps failed)")
                return False
            rc, out = self._sh("for c in python3 git; do command -v $c >/dev/null 2>&1 || echo @missing $c; done; true", 30)
            gone = [l.split()[1] for l in out.splitlines() if l.startswith("@missing ")]
            if rc != 0 or gone:
                self._fail("connect", (" and ".join(gone) + " not on the host; the standard's cli needs them") if gone
                           else "the host did not say whether python3 is there: " + out.strip()[-400:])
                return False
        else:
            # a run record from a runner no longer offered
            self._fail("connect", f"this run's runner, {self.plan.runner}, is no longer offered")
            return False
        if (pin or self.plan.runner != "harbor") and probe["uv"]:
            self._stage_end()
            self.log(progress.line("uv", "cached", detail="on the host already"))
        if (pin or self.plan.runner != "harbor") and not probe["uv"]:
            # the standard's cli builds its environments with uv; a pinned Harbor runs through uvx
            self._begin("uv", "installing uv on the host", stage=True)
            rc, out = self._sh(f"command -v uv >/dev/null 2>&1 || ({UV_INSTALL}) >/dev/null 2>&1; command -v uv", 300)
            found = [l for l in out.strip().splitlines() if not l.startswith("** ")]
            if rc != 0 or not found:
                self._fail("uv", "uv could not be installed: " + out.strip()[-400:])
                return False
            self.log("  uv: " + found[-1])
        self.tasks_on_target = ""
        if self.plan.tasks:
            self._begin("tasks", f"sending the task folder {self.plan.tasks}", stage=True)
            self.tasks_on_target = self._remote(*_tasks_place(self.plan.tasks, self.plan.name))
            rc, out = self._sh(f"mkdir -p {_rq(self.tasks_on_target)}", 30)
            if rc == 0:
                rc, out = self._copy_to(os.path.expanduser(self.plan.tasks), self.tasks_on_target)
            if rc != 0:
                self._fail("tasks", "the task folder did not copy: " + out.strip()[-400:])
                return False
        if self.plan.runner == STANDARD and not self._app_on_host():
            return False
        run_dir = self._run_dir()
        rc, out = self._sh(f"mkdir -p {_rq(run_dir + '/jobs')} && cat > {_rq(run_dir + '/run.sh')}", 30,
                           stdin=self.plan.script if self.plan.script.endswith("\n") else self.plan.script + "\n")
        if rc != 0:
            self._fail("run", "the script did not land on the host: " + out.strip()[-400:])
            return False
        if self.plan.runner == STANDARD:
            catalogue = run_dir + "/catalogue"
            rc, out = self._sh(run_catalogue_sh(self.app_on_target + "/app/nullius/catalogue", catalogue, refresh=again), 300)
            if rc != 0:
                self._fail("app", "the run's catalogue could not be prepared: " + out.strip()[-400:])
                return False
            self.catalogue_on_target = catalogue
        if pin and not self._pin_on_host(pin, record, run_dir):
            return False
        self._stage_end()
        self._save()
        return True

    def _app_here(self) -> Optional[tuple]:
        """(content ID, folder) for this runtime and its effective catalogue.

        The exact code imported here travels, including source edits, so
        installed wheels and editable checkouts have the same behaviour.
        Configuration and credential stores are not payload inputs; the
        task sets the recipe runs are, from the user catalogue, unless the
        part ahead runs tasks again: those name their own units, and a set
        deleted or renamed since must not stop them.
        """
        steps = self.plan.steps()
        rerun = self.part < len(steps) and steps[self.part].get("again")
        try:
            return standard_payload.build(app_root(self.root), catalogue=self._catalogue,
                                          sets=[] if rerun else standard_payload.recipe_sets(self.plan.recipe))
        except (OSError, ValueError) as e:
            self._fail("app", "the standard runner could not be packed: " + str(e)[-300:])
            return None

    def _app_on_host(self) -> bool:
        """Send the content-addressed runner and catalogue to the host."""
        got = self._app_here()
        if got is None:
            return False
        content_id, here = got
        remote = self._remote("app", content_id)
        self._begin("app", f"sending the standard runner and catalogue at {content_id[:15]}", stage=True)
        rc, out = self._sh(f"mkdir -p {_rq(remote)}", 30)
        if rc == 0:
            rc, out = self._copy_to(here, remote)
        if rc != 0:
            self._fail("app", "app/ did not copy: " + out.strip()[-400:])
            return False
        self.app_on_target = remote
        return True

    def _pin_here(self, pin: dict) -> Optional[dict]:
        """The pinned Harbor ready on this machine - a repository's commit
        built here, once (``harbor_source.ensure``) - and its record; None
        when it could not be, said."""
        building = pin["kind"] == "repo" and harbor_source.record_of(pin, self.pins) is None
        self._begin("harbor", harbor_source.label(pin) + (": building it here, once for this commit" if building else ""), stage=True)
        try:
            return harbor_source.ensure(pin, self.pins, run=lambda argv, t=600.0: harbor_source.run_command(argv, t, stop=self._stop), log=self.log)
        except harbor_source.BuildError as e:
            self._fail("harbor", str(e))
            return None

    def _pin_on_host(self, pin: dict, record: dict, run_dir: str) -> bool:
        """The pinned Harbor on the host: a repository's wheels sent to
        ``~/.nullius/harbor/<pin>/wheels`` (the host resolves the rest from
        PyPI, so it needs no access to the repository), and the ``harbor``
        script that runs it written into the run directory."""
        remote = self._remote("harbor", harbor_source.key_of(pin))
        if record.get("wheel"):
            self._begin("harbor", f"sending the wheels built for {harbor_source.label(pin)}", stage=True)
            rc, out = self._sh(f"mkdir -p {_rq(remote + '/' + harbor_source.WHEELS)}", 30)
            if rc == 0:
                rc, out = self._copy_to(os.path.join(self.pins, harbor_source.key_of(pin), harbor_source.WHEELS), remote + "/" + harbor_source.WHEELS)
            if rc != 0:
                self._fail("harbor", "the wheels did not copy: " + out.strip()[-400:])
                return False
        exe = run_dir + "/harbor"
        rc, out = self._sh(f"cat > {_rq(exe + harbor_source.FEED_SUFFIX)}", 30, stdin=harbor_source.feed_source())   # the live feed it runs
        if rc == 0:
            rc, out = self._sh(f"cat > {_rq(exe)} && chmod +x {_rq(exe)}", 30, stdin=harbor_source.wrapper(record, _rq(remote), pin.get("extras", [])))
        if rc != 0:
            self._fail("harbor", "the harbor script did not land on the host: " + out.strip()[-400:])
            return False
        self.harbor = exe
        return True

    # --- the parts, one agent at a time -----------------------------------------

    def _parts(self, resumed: bool = False) -> None:
        steps = self.plan.steps()
        follow = resumed and self._settle(steps)       # a restored record, checked against the target first
        i = self.part
        # picked up after a part ended: that part's own exit, as the run had it, not a 0 for the restart
        last = self.ends.get(steps[i - 1]["id"], {}).get("rc", 0) if 0 < i <= len(steps) else 0
        while i < len(steps):
            part = steps[i]
            if resumed and self.state == "paused":
                if not self._wait_decision(steps[i:]):
                    break
                launched = self._launch(part)
                if launched is None:
                    break
                if not launched:
                    return
            elif follow and self.state == "running":
                self.log(f"— following {part['label']} again on {self.plan.host.label if self.on_host else 'this machine'}")
            else:
                launched = self._launch(part)
                if launched is None:
                    break
                if not launched:
                    return
            resumed = follow = False
            last = self._follow(part)
            if self._stop.is_set():
                break
            with self._turn:
                # Ended, and recorded so before anything else is: its exit, the next part, and no pid -
                # a restart launches the next part, never follows it by this one's pid.
                self.ends[part["id"]] = {"rc": last, "at": time.time(), "label": part["label"]}
                i += 1
                self.part, self.pid, self._live = i, None, None
            if last != 0 and i < len(steps):
                if not self._pause(part["label"], last, steps[i:]):     # its one save is the end and the question: a restart asks again
                    break
            else:
                self._save()
        self._done(last)

    def _settle(self, steps: List[dict]) -> bool:
        """A restored record's part and pid, checked against the target
        before either is trusted; True when that part is to be followed, not
        launched. A part has started when its run directory there holds its
        pid file (its detached shell's first act), its log or its exit code,
        or when a process runs its script there (``_part_pids``).

        - No pid in the record: it was saved before the pid was. Started, the
          part is followed - by the pid it wrote, else one of its processes,
          else none: its exit code ends it, or, with no process left, it is
          gone without one - its log read from the start. Claimed by a
          launcher (``.launch``) and nothing more: the launcher is on its way
          to starting it, so it is looked at again for ``LAUNCH_GRACE``; still
          nothing - no pid, no process - and the launcher died first: the
          claim is cleared and the part launched. Not claimed: launched.
        - A pid, a part before it, and this part started: the pid is checked
          against the part - the one it wrote, or one of its processes. Not
          its own, it is the part before's. It is dropped, the part
          before's end taken as below, and this part followed as if no pid
          had been saved.
        - A pid, and the part not started - or, past the last part, no end
          recorded for it: a record from before a part's end was one save,
          saved as the previous part ended. The pid is that part's;
          its end is the record's or, from before ``ends``, its ``.exit``
          (none: gone without one). The run goes on as it would have: asks
          after a failure with more to come, else launches the part or ends
          with that exit.
        - A pause: it follows a part's end, so nothing of the run is running.
          A pid it kept is
          nobody's now, and is dropped.
        - A Stop the restart cut short: the part is taken as above, and the
          Stop is then finished as a live one is (``_done``) - a part that
          ended by itself meanwhile keeps its own result, read through the
          plain runner, since the Stop, set already, would cut a slow host's
          answer short.

        A pid with no part before it stands as recorded: it can be no other
        part's, and it is followed and killed only while it runs the part."""
        i = self.part
        if self.state == "paused":
            if self.pid:
                with self._turn:
                    self.pid = None
                    self._save()
            return False
        if self.state not in ("running", "stopping") or i > len(steps):
            return bool(self.pid)
        cur, prev = (steps[i] if i < len(steps) else None), (steps[i - 1] if i else None)
        self._live = cur                                       # running, or being launched, as far as the record knows
        # a pid with no part before it can be no other part's: it stands (followed and killed only while it runs the part)
        check = cur is not None and (not self.pid or prev is not None)
        mine = [f"{_base(cur)}.{ext}" for ext in ("launch", "pid", "log", "exit")] if check else []
        before = [f"{_base(prev)}.exit"] if prev and prev["id"] not in self.ends else []
        if not mine and not before:
            return bool(self.pid)
        look = self._look(mine + before, cur if check else None, [self.pid])
        if look is None:
            return bool(self.pid)
        found, procs = look
        started = lambda: bool(procs) or any(n in found for n in mine[1:])
        if check and mine[0] in found and not started():
            # claimed by a launcher and not started yet: the launcher is on its way to it, or died first
            look = self._await_start(mine + before, cur)
            if look is None:
                return bool(self.pid)
            found, procs = look
            if not started():
                self.log(f"  {cur['label']} was claimed by a launcher that never started it; starting it again")
                self._sh(f"cd {self._q(self._run_dir())} && rm -f {mine[0]}", 30)
        if check and started():
            written = int(found.get(mine[1]) or 0) or None
            if self.pid and prev is not None and self.pid != written and self.pid not in procs:
                with self._turn:
                    if before:
                        rc = found.get(before[0], "")
                        self.ends[prev["id"]] = {"rc": int(rc) if rc else 1, "at": time.time(), "label": prev["label"]}
                    self.pid = None
            if not self.pid:
                with self._turn:
                    self.pid, self.log_offset = written or (procs[0] if procs else None), 0
                    self._save()
            return True
        old = bool(self.pid)                                   # a pid, and no part of its own: the part before's
        if not old and not before:
            return False                                       # never started: launched
        with self._turn:
            if before:
                rc = found.get(before[0], "")
                self.ends[prev["id"]] = {"rc": int(rc) if rc else 1, "at": time.time(), "label": prev["label"]}
            self.pid = None
        rc = self.ends[prev["id"]]["rc"]
        if not (old and cur and rc != 0 and self._ask(prev["label"], rc, steps[i:])):    # asked: that save is the record
            self._save()
        return False

    def _look(self, names: List[str], part: Optional[dict] = None, pids=()) -> Optional[tuple]:
        """Which of ``names`` the run directory on the target holds, each with
        the digits it starts with (a pid, an exit code), and - for ``part`` -
        the pids of its processes there (``_part_pids``, asked of ``pids``
        too): ({name: digits}, [pid]). Asked again while the target does not
        answer, as ``_follow`` does; None for a Stop said meanwhile."""
        files = " ".join(shlex.quote(n) for n in names)
        procs = f"for p in $({_part_pids(part, pids)}); do echo \"@proc $p\"; done; " if part else ""
        while True:
            rc, out = self._sh(f"cd {self._q(self._run_dir())} 2>/dev/null || exit 0; for f in {files}; do "
                               f"[ -f \"$f\" ] && printf '@file %s %s\\n' \"$f\" \"$(head -c 32 \"$f\" | tr -cd 0-9)\"; done; {procs}true", 60)
            if rc == 0:
                lines = [l.split() for l in out.splitlines()]
                return ({b[1]: "".join(b[2:]) for b in lines if len(b) >= 2 and b[0] == "@file"},
                        [int(b[1]) for b in lines if len(b) == 2 and b[0] == "@proc" and b[1].isdigit()])
            if self._stop.wait(SYNC_EVERY):
                return None

    def _await_start(self, names: List[str], part: dict) -> Optional[tuple]:
        """A part its launcher claimed and nothing after: looked at again
        for up to ``LAUNCH_GRACE`` seconds, until its pid file, log or exit
        code is there or a process runs it. A launcher that has claimed a
        part runs in its run directory until it has started the part, so
        nothing there, all that time, means the launcher died first. The
        last look; None for a Stop said meanwhile."""
        look = None
        for _ in range(max(1, int(LAUNCH_GRACE / STOP_POLL))):
            if self._stop.wait(min(STOP_POLL, LAUNCH_GRACE)):
                return None
            look = self._look(names, part, [self.pid])
            if look is None or look[1] or any(n in look[0] for n in names[1:4]):
                return look
        return look

    def _stdin(self) -> str:
        """What the launcher reads: the key, the endpoint, the agent keys and
        each role's own provider as NAME=value, the benchmark's licences as one more (a standard run on a
        host), the end line."""
        lic = self._licence_line()
        return "".join(f"{line}\n" for line in [self._key, self._url, *(f"{n}={v}" for n, v in self._agent_keys.items()),
                                                 *(f"{n}={v}" for n, v in self._roles.items() if v),
                                                 *([f"{secrets.HANDED}={lic}"] if lic else []), STDIN_END])

    def _licence_dir(self) -> str:
        """Where a standard run on a host writes a licence file: in memory, the run's own folder."""
        return f"/dev/shm/nullius-{self.plan.name}" if self.on_host and any(lic.get("names") for lic in self._licences()) else ""

    def _licences(self) -> List[dict]:
        lic = self.plan.licences or {}
        return lic if isinstance(lic, list) else [lic]

    def _licence_trap(self) -> str:
        """The detached shell's first words when it may hold a licence file:
        the folder removed when it ends, by itself or by a Stop's signal."""
        d = self._licence_dir()
        return f'trap "rm -rf {d}" EXIT; trap "exit 143" TERM HUP INT; ' if d else ""

    def _licence_line(self) -> str:
        """The benchmark's licences, as the one line a host's run reads
        (base64 of {name: base64 bytes}): only the names its environments declare, only
        those set - a data provider's token from that provider's store - and nothing
        at all for a run on this machine, which reads the store itself."""
        if not self._licence_dir():
            return ""
        got = {}
        for lic in reversed(self._licences()):   # a name two members declare: the first one's
            names = [n for n in lic.get("names") or [] if isinstance(n, str)]
            providers = lic.get("providers") if isinstance(lic.get("providers"), dict) else {}
            if self._licences_given is not None:
                got.update({n: v for n, v in self._licences_given.items() if n in names and v})
                continue
            try:
                held = {n: secrets.value(*secrets.store_of(lic.get("benchmark") or "", n, providers.get(n) or "")) for n in names}
            except ValueError:
                held = {}
            got.update({n: v for n, v in held.items() if v})
        for v in got.values():
            try:
                text = v.decode().strip()
            except UnicodeDecodeError:
                continue
            if "\n" not in text and text not in self._redact:
                self._redact.append(text)
        if not got:
            return ""
        return base64.b64encode(json.dumps({n: base64.b64encode(v).decode() for n, v in sorted(got.items())},
                                           separators=(",", ":")).encode()).decode()

    def _line_break(self) -> Optional[str]:
        """Why the run's key or endpoint cannot be sent, or None: one that
        holds a line break, which the launcher, reading each as one line
        (``_launch``), would take in pieces. Settings refuses one, so only
        the environment Nullius was started in can hold it. The variable is
        named, never its value."""
        for value, var in ((self._key, self.plan.key_var), (self._url, self.plan.url_var or "the endpoint"),
                           *((v, n) for n, v in self._agent_keys.items()), *((v, n) for n, v in self._roles.items())):
            if "\n" in value or "\r" in value:
                return (f"{var} holds a line break; a key or an endpoint is one line, and the run's launcher would take this one "
                        f"in pieces. Set it again on one line in the environment Nullius was started in (Settings refuses a line break)")
        return None

    def _launch(self, part: dict) -> Optional[bool]:
        """Start one part detached on the target and keep its pid. The key and
        endpoint arrive on stdin, become environment for the launcher, and the
        detached shell inherits them - nothing in argv, nothing on disk. They
        are two lines and ``STDIN_END`` a third: either may be empty, so a
        stdin cut short - Nullius gone as it sent them, a dropped ssh - is
        told by the end line missing, never by an empty value. Without it the
        launcher answers ``@cut`` and does nothing more, the part neither
        claimed nor started, and the run fails at that part. The
        launcher claims the part first (``run-<part>.launch``, created only
        where there is none), and the detached shell writes its own pid
        beside its log before it runs the script: Nullius gone before the pid
        is saved here, a restart finds the claim, the pid or the process
        there (``_settle``) and never starts the part a second time - nor
        does a launcher that reaches the target after the restart's: it finds
        the part claimed, says so and starts nothing, and a restart that
        meets that answer follows the part.

        A key or endpoint that holds a line break is never sent: it would
        reach the launcher in pieces and read as a stdin cut short. A new
        run refuses it before anything is sent (``_main``); a restored one,
        whose key and endpoint are read again, here, before the part.

        True once launched, False when the launch failed (the run is failed),
        None when a Stop was said before it began: nothing is started, and the
        caller ends the run as the Stop records it. The check and the
        ``running`` it sets hold the lock ``stop`` takes, so a Stop is never
        written over."""
        broken = self._line_break()
        if broken:
            self._fail("credentials", broken)
            return False
        with self._turn:                                 # the Stop takes this lock too: said before this, nothing is launched
            if self._stop.is_set():
                return None
            was = self.state, self.launched
            self.state, self._live, self.launched = "running", part, part["id"]
            try:                                         # saved before anything is sent: a restart follows the part, never checks it as unbegun
                why = None if self._save(strict=True) else "the run was deleted"
            except OSError as e:
                why = f"the run's record could not be saved ({e.strerror or e})"
            if why:
                (self.state, self.launched), self._live = was, None
                self._fail("run", f"{why}; {part['label']} was not started")
                return False
        where = self.plan.host.label if self.on_host else "this machine"
        self._begin("run", f"running {part['label']} on {where}")
        run_dir = self._run_dir()
        script, base = _script(part), _base(part)
        # Here each script is the one the record reads back, written whole once (_save_plan, again): never
        # opened again, so a launch cut short cannot leave it empty. On a host, run.sh is there from _prepare.
        if not self.on_host:
            rc, out = 0, ""
            if not os.path.exists(os.path.join(run_dir, script)):
                _write_script(run_dir, script, part["script"])
        elif part.get("whole"):
            rc, out = 0, ""
        else:
            rc, out = self._sh(f"cat > {self._q(run_dir + '/' + script)}", 30, stdin=part["script"] if part["script"].endswith("\n") else part["script"] + "\n")
        if rc != 0:
            self._fail("run", f"the script did not land on {where}: " + out.strip()[-400:])
            return False
        prices_on_target = ""
        if self.plan.runner == STANDARD and self.on_host:
            # the price list and the user's own rows are this machine's user's, so the run takes both along, in the one
            # file of before (nullius.prices) - empty too: a host's own list, if it has one, never prices a run started here
            prices_on_target = run_dir + "/prices.json"
            rc, out = self._sh(f"cat > {self._q(prices_on_target)}", 60, stdin=json.dumps(price_list.load()) + "\n")
            if rc != 0:
                self._fail("run", f"the price list did not land on {where}: " + out.strip()[-400:])
                return False
        exports = " ".join(f"{k}={self._q(v) if v.startswith('~') else shlex.quote(v)}" for k, v in
                           [("NULLIUS_HARBOR", self.harbor), ("NULLIUS_TASKS", self.tasks_on_target), ("NULLIUS_JOBS", run_dir + "/jobs"),
                            ("NULLIUS_PROGRESS", "1")]
                           + ([("NULLIUS_STANDARD", self.app_on_target or REPO), ("PYTHONDONTWRITEBYTECODE", "1")]
                              if self.plan.runner == STANDARD else [])
                           + ([("NULLIUS_CATALOGUE", self.catalogue_on_target)]
                              if self.plan.runner == STANDARD and self.catalogue_on_target else [])
                           + ([("NULLIUS_PRICES", prices_on_target)] if prices_on_target else [])
                           + ([("NULLIUS_PYTHON", sys.executable)] if self.plan.runner == STANDARD and not self.on_host else [])
                           + ([("NULLIUS_LICENCE_DIR", self._licence_dir())] if self._licence_dir() else [])
                           + ([("API_MODEL_NAME", self.plan.model)] if self.plan.model else [])
                           # this machine's Hugging Face endpoint: a host's run reads no saved settings (--from-run)
                           + ([("HF_ENDPOINT", settings.hf_endpoint())] if self.on_host and settings.hf_endpoint() else []))
        # macOS has no setsid executable. Python can create the same session and
        # exec in place, keeping $!, the pid file and the process group identical.
        python = shlex.quote("python3" if self.on_host else sys.executable)
        session = shlex.quote("import os, sys; os.setsid(); os.execvp(sys.argv[1], sys.argv[1:])")
        detach = (f"if ! command -v setsid >/dev/null 2>&1; then "
                  f"command -v {python} >/dev/null 2>&1 || {{ echo 'detached runs need setsid or Python 3'; exit 1; }}; "
                  f"setsid() {{ exec {python} -c {session} \"$@\"; }}; fi; ")
        # stdin: the key, the endpoint, then one NAME=value line per agent key, then the end line - which alone says it all arrived
        launcher = ('IFS= read -r K && IFS= read -r U || { echo @cut; exit 1; }; E=; '
                    'while IFS= read -r L; do [ "$L" = ' + STDIN_END + ' ] && { E=1; break; }; '
                    'case "$L" in [A-Z_]*=*) export "$L";; *) echo @cut; exit 1;; esac; done; [ -n "$E" ] || { echo @cut; exit 1; }; unset E L; '
                    '[ -n "$K" ] && export ' + " ".join(f'{n}="$K"' for n in KEY_NAMES) + '; '
                    '[ -n "$U" ] && export ' + " ".join(f'{n}="$U"' for n in URL_NAMES) + '; unset K U; '
                    f'export {exports}; cd {self._q(run_dir)} || exit 1; '
                    + detach +
                    # An exclusive claim (noclobber: O_EXCL) prevents concurrent launchers starting the same part. From the claim on, this launcher runs
                    # in the run directory until the part has started, which is how a restart tells it is on its way.
                    f'( set -C; : >{base}.launch ) 2>/dev/null || {{ echo @claimed; exit 0; }}; rm -f {base}.exit {base}.pid; '
                    # `&` binds to the setsid command alone (hence `;` before it): $! is the detached shell, a session
                    # leader of its own, with nothing of the launcher's pipes, so the launcher returns at once. Its
                    # first act is its pid ($$, the same $!) on disk, before the log opens; its second, a look for a
                    # Stop that came while its launcher had not answered (_kill_part).
                    f"setsid nohup bash -c '{self._licence_trap()}echo $$ >{base}.pid; [ -e {base}.stop ] && exit 130; bash {script} </dev/null >{base}.log 2>&1; echo $? >{base}.exit' "
                    f"</dev/null >/dev/null 2>&1 & echo $!")
        rc, out = self._sh(launcher, 60, stdin=self._stdin())
        if rc == 124 and not self._stop.is_set():
            # An ssh that stalled says nothing of whether the launcher ran. Asking again is safe: the claim above
            # lets one launcher start the part, and a second that finds it says @claimed and starts nothing.
            self.log(f"  {where} did not answer the launch within 60 s; asking once more")
            rc, out = self._sh(launcher, 60, stdin=self._stdin())
            if rc == 124:
                out = f"{where} did not answer the launch, twice, within 60 s each; nothing is known to have started there"
        if "@cut" in out.split():
            self._fail("run", f"{part['label']} did not start on {where}: the key and endpoint reached its launcher cut short; nothing was started")
            return False
        if rc == 0 and "@claimed" in out.split():
            self.log(f"  {part['label']} was started already, by a launcher sent before Nullius was gone; following it")
            self.pid, self.log_offset = None, 0
            self._save()
            return True
        pid = next((int(l) for l in out.strip().splitlines() if l.strip().isdigit()), None)
        if rc != 0 or not pid:
            self._fail("run", f"{part['label']} did not start on {where}: " + out.strip()[-400:])
            return False
        self.pid, self.log_offset = pid, 0
        self._save()
        return True

    def _follow(self, part: dict) -> int:
        """Look at the running part every few seconds - its log, the mirror,
        the trials - until its exit code lands; a part with no process left
        and no exit code is gone, a failure of its own. On a host its end is
        taken at a look whose copy back went through, or once ``COPY_TRIES``
        in a row have failed: the run's end then says so (``_done``)."""
        base = _base(part)
        # Alive while a process runs its script in its run directory (_part_pids).
        alive = f"[ -n \"$({_part_pids(part, [self.pid])})\" ] && echo alive || echo gone"
        failed = 0                                         # copies back in a row that failed
        while True:
            if not self._settle_said():                # trial lines a look left unsettled: nothing read on, no end taken, until they are
                if self._stop.wait(SYNC_EVERY):
                    return 130
                continue
            # Read in the reverse of the order the target writes them (the log, the exit code, the process
            # ends): an exit code seen means the whole log is there, a process gone means none is coming.
            rc, out = self._sh(f"cd {self._q(self._run_dir())} 2>/dev/null; s=$({alive}); [ -f {base}.exit ] && s=$(cat {base}.exit); "
                               f"{self._log_since(base)}; printf '\\n__nullius__ %s' \"$s\"", 120)
            head, _, status = out.rpartition("\n__nullius__ ")
            if rc == 0:
                text, size = self._logged(head)
                if size is not None and size > self.log_offset:
                    self.log_offset = size
                    for line in text.splitlines():
                        self._read(line)
                    self._save()
                status = status.strip()
                if self.on_host:
                    failed = 0 if self._mirror() else failed + 1
                else:
                    self._trial_lines()
                # else the part ends at a look that settles its trials' lines, and whose copy back went through
                settled = self._pending is None and (failed == 0 or failed >= COPY_TRIES)
                if settled and status.isdigit():
                    return int(status)
                if settled and status == "gone":
                    self.log(f"  {part['label']} is gone without an exit code")
                    return 1
            if self._stop.wait(SYNC_EVERY):
                return 130

    def _mirror(self, run: Optional[Callable] = None, timeout: float = 900.0) -> bool:
        """The job copied back from the host, and the trials that ended said;
        True once copied. Why a copy failed is kept (``unsynced``) until one
        goes through. ``run`` and ``timeout`` for the last copy a Stop makes (``_done``)."""
        rc, out = self._copy_back(run, timeout)
        if rc != 0:
            self.unsynced = out.strip()[-300:] or f"rsync exited {rc}"
            self.log("  the job did not sync back: " + self.unsynced)
        else:
            self.unsynced = None
            settle_retried(self.jobs, self._settled)
        self._trial_lines()
        return rc == 0


def settle_retried(jobs: str, seen: Optional[set] = None) -> None:
    """A standard run's retry moves a trial's folder into ``retried/<trial>.try-N``
    on the host and writes the trial again (``run.run_again``). The copy here is
    taken without deleting, so the trial's own folder still holds the earlier
    try's files the retry did not write again: each one the same, by size and
    time, as the kept try's copy goes - what the retry wrote, and anything
    written here, stays. ``seen``: the kept tries settled already, each
    copied whole by the time it is first seen (the try had ended)."""
    for job in os.listdir(jobs) if os.path.isdir(jobs) else ():
        kept = os.path.join(jobs, job, "retried")
        if not os.path.isdir(kept):
            continue
        for k in os.listdir(kept):
            trial, sep, n = k.rpartition(".try-")
            src, dest = os.path.join(kept, k), os.path.join(jobs, job, trial)
            if not sep or not n.isdigit() or not os.path.isdir(src) or not os.path.isdir(dest) or src in (seen or ()):
                continue
            if seen is not None:
                seen.add(src)
            for d, dirs, files in os.walk(src):
                here = os.path.join(dest, os.path.relpath(d, src))
                for f in files:
                    a, b = os.path.join(d, f), os.path.join(here, f)
                    try:
                        x, y = os.lstat(a), os.lstat(b)
                    except OSError:
                        continue
                    if (x.st_size, int(x.st_mtime)) == (y.st_size, int(y.st_mtime)) and not os.path.isdir(b):
                        os.unlink(b)


def _probe(run: Callable, argv: List[str], timeout: float) -> tuple:
    """hosts.test wants (rc, stdout, stderr); the execution runner gives (rc, output)."""
    rc, out = run(argv, timeout)
    return rc, out, ""


# --- the registry the page reads --------------------------------------------

EXECUTIONS: Dict[str, Execution] = {}


def start(plan: Plan, **kw) -> Execution:
    return start_all([Execution(plan, **kw)])[0]


class Unreadable(OSError):
    """A key Settings holds for a run, or a file in its folder, could not be read: its message names it."""


class NameTaken(ValueError):
    """A run's name another launch took after it was checked (``reserve``)."""


class Undecided(OSError):
    """A launch whose decision could not be read back after it was written
    (``start_all``): a restart starts it or not, as the file says then."""


RESERVED = ".launching"                        # in a run's folder from its reservation until it starts; names its launch's decision (``start_all``)
LEGACY = ".reserved"                           # an older Nullius's mark, until its first record; one left beside a record is ignored, as it did
# What a launch writes in its folder before its first record (``_save``): the
# plan, its scripts (``_base``), an atomic write's own file (``ondisk.write_whole``).
_BEFORE_RECORD = re.compile(r"plan\.json|run\.sh|run-[A-Za-z0-9_.-]*\.sh|\.[0-9a-f]{32}\.part|" + re.escape(RESERVED) + "|" + re.escape(LEGACY))


_DECISION = re.compile(r"\.launch-[0-9a-f]{32}")


def _regular(path: str) -> str:
    """The text of the regular file *path*, never through a link nor waiting
    on a pipe; OSError for anything else."""
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, encoding="utf-8") as fh:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise OSError(errno.EINVAL, f"{path} is not a file")
        return fh.read()


def _decided(folder: str) -> Optional[bool]:
    """Whether the launch of the run folder *folder*, marked ``RESERVED``,
    decided to start, as its decision file says under the mark's token: True
    ``committed``, False ``preparing`` or an empty mark before any record;
    None when unknown: the file or the mark missing, unreadable, of another
    shape or another token. Unknown never starts a run nor frees its name."""
    try:
        text = _regular(os.path.join(folder, RESERVED))
        if not text:
            return None if os.path.lexists(os.path.join(folder, RECORD)) else False
        mark = json.loads(text)
        decision, token = mark["decision"], mark["token"]
        if not (set(mark) == {"decision", "token"} and isinstance(decision, str) and isinstance(token, str)
                and os.path.isabs(decision) and os.path.basename(decision) == f".launch-{token}" and _DECISION.fullmatch(os.path.basename(decision))):
            return None
        said = json.loads(_regular(decision))
        return {"preparing": False, "committed": True}.get(said["state"]) if said == {"token": token, "state": said["state"]} else None
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return None


def _lock(path: str) -> Optional[int]:
    """*path*, a run's folder, locked by this process: its descriptor, or
    None when another launch holds it; OSError when it cannot be locked.
    The lock goes when the process ends, however it ends (a child forked
    without exec, which Nullius does not do, would keep it until it ends);
    a link is not followed."""
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        os.close(fd)
        return None
    except OSError:
        os.close(fd)
        raise
    return fd


def _unhold(ex: Execution) -> None:
    fd, ex._held = ex._held, None
    if fd is not None:
        os.close(fd)


def _make(ex: Execution) -> Optional[int]:
    """The run's folder made and locked, with its ``RESERVED`` mark; None
    when it is there already. OSError, the folder removed, when it cannot be."""
    try:
        os.mkdir(ex.dir)
    except FileExistsError:
        return None
    fd = None
    try:
        fd = _lock(ex.dir)
        if fd is None:
            raise OSError(f"{ex.dir} could not be locked")
        os.close(os.open(RESERVED, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644, dir_fd=fd))
        return fd
    except OSError:
        if fd is not None:
            os.close(fd)
        shutil.rmtree(ex.dir, ignore_errors=True)
        raise


def _orphan(ex: Execution) -> Optional[int]:
    """The run's folder taken over, locked and emptied but for its mark, made fresh,
    from a launch that reserved it and ended before it started; None when it
    is not one: a folder no live launch holds, with ``RESERVED`` whose launch
    did not decide to start (``_decided``), and nothing but what a launch
    writes before it starts, its record included; or with ``LEGACY``, no
    ``run.json`` and nothing but what a launch writes before its record. Any
    other entry is left as it is.
    OSError when the folder cannot be locked."""
    try:
        if not stat.S_ISDIR(os.lstat(ex.dir).st_mode):        # a file or a link holds the name
            return None
    except FileNotFoundError:
        return None
    fd = _lock(ex.dir)
    if fd is None:
        return None
    try:
        names = os.listdir(fd)
        undecided = RESERVED in names and _decided(ex.dir) is False
        if not (undecided or LEGACY in names and RESERVED not in names) or not all(
                (_BEFORE_RECORD.fullmatch(n) or undecided and n == RECORD)
                and stat.S_ISREG(os.stat(n, dir_fd=fd, follow_symlinks=False).st_mode) for n in names):
            os.close(fd)
            return None
        if RESERVED not in names:                                 # a mark at every instant: the new one first
            os.close(os.open(RESERVED, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644, dir_fd=fd))
        for n in sorted(names, key=lambda n: n != RECORD):           # the record first
            if n != RESERVED:
                os.unlink(n, dir_fd=fd)
        ondisk.write_whole(os.path.join(ex.dir, RESERVED), "")
        return fd
    except OSError:
        os.close(fd)
        raise


def reserve(runs: List[Execution]) -> None:
    """Each run's folder made, or taken over from a launch that ended before
    its first record (``_orphan``), and held until that record (``_lock``),
    so one launch alone holds each name; one launch at a time decides, the
    runs root itself locked. NameTaken for a name taken, OSError when
    the runs root cannot hold or lock it; either way the folders this
    reserved are removed. Under the profile lock: never between a Delete's move of a run
    and its roots' detaching."""
    with identity.held():
        _reserve(runs)


def _reserve(runs: List[Execution]) -> None:
    made = []
    try:
        for ex in runs:
            os.makedirs(ex.root, exist_ok=True)
            root = os.open(ex.root, os.O_RDONLY | os.O_DIRECTORY)
            try:
                fcntl.flock(root, fcntl.LOCK_EX)
                fd = _make(ex)
                if fd is None:
                    fd = _orphan(ex)
            finally:
                os.close(root)
            if fd is None:
                raise NameTaken(name_taken(ex.plan.name))
            ex._held = fd
            made.append(ex)
    except (OSError, NameTaken):
        release(made)
        raise


def release(runs: List[Execution], kept: Optional[list] = None) -> bool:
    """The folders of *runs*, reserved and not started, removed with what was
    written there: their names are free again, and a later save writes the
    plan anew. Each record goes first, then its folder is moved aside whole,
    so no instant leaves a record without its mark; a record that cannot go
    keeps its folder as it is (``_orphan`` takes it over). True when every
    folder went; *kept* given the folders that stay."""
    every = True
    for ex in runs:
        try:
            with contextlib.suppress(FileNotFoundError):
                os.unlink(os.path.join(ex.dir, RECORD))
            aside = os.path.join(ex.root, f".released-{os.urandom(16).hex()}")
            os.rename(ex.dir, aside)
            shutil.rmtree(aside, ignore_errors=True)
        except FileNotFoundError:
            pass
        except OSError:
            every = False
            if kept is not None:
                kept.append(ex.dir)
        _unhold(ex)
        ex._planned = False
    return every


def _refuse(runs: List[Execution], decision: str, undo: Optional[Callable], kept: Optional[list]) -> None:
    """A launch refused before its decision: ``undo``, then its folders
    released and its decision removed once no mark is left to name it."""
    try:
        if undo is not None:
            undo()
    finally:
        if release(runs, kept) and decision:         # else kept: a mark left may name it
            with contextlib.suppress(OSError):
                os.unlink(decision)


def start_all(runs: List[Execution], reserved: bool = False, then: Optional[Callable] = None,
              undo: Optional[Callable] = None, kept: Optional[list] = None) -> List[Execution]:
    """Start *runs*, those of one launch, once each has its first record: a
    run without one could not be picked up after a restart (``restore``).
    Their folders are reserved first unless ``reserved`` says they are. OSError
    when one cannot be saved: none is registered or started, and their
    folders are released, since a restart would start them and their names
    would stay taken. ValueError, before anything is written, for a plan whose
    parts would run one script file (``Plan.colliding``).

    ``then``: called once every record is saved, the records saved again
    after it; ``undo``: called on a refusal before the folders go, while the
    names and the decision are held, to take back what ``then`` did; *kept*:
    as ``release``'s. What ``then`` raises refuses the launch as a failed
    save does. A failed decision write is read back: written, the launch
    starts (an interrupt leaves it to the restart); still ``preparing``, it
    is refused; unknown, everything stays and ``Undecided`` says so.

    The launch starts by one decision: a file of this call's own token in the
    first run's root, ``preparing`` before any mark names it, ``committed``
    once every record is saved. A restart starts every run or none
    (``restore``); a launch still preparing is taken over (``_orphan``). The
    file goes once this call removes every mark; otherwise it stays, until a start-up
    (``sweep``) finds no mark naming it. All of it under the profile lock, held briefly."""
    if not runs:
        return runs
    with identity.held():
        return _start_all(runs, reserved, then, undo, kept)


def _start_all(runs, reserved, then, undo, kept) -> List[Execution]:
    for ex in runs:
        if ex.plan.colliding():
            if reserved:
                release(runs)
            raise ValueError(ex.plan.colliding())
    if not reserved:
        reserve(runs)
    decision = ""
    try:
        token = os.urandom(16).hex()
        decision = os.path.join(os.path.realpath(runs[0].root), f".launch-{token}")
        ondisk.write_whole(decision, json.dumps({"token": token, "state": "preparing"}))
        for ex in runs:
            ondisk.write_whole(os.path.join(ex.dir, RESERVED), json.dumps({"decision": decision, "token": token}))
        for ex in runs:
            ex._save(strict=True)
        if then is not None:
            then()
            for ex in runs:
                ex._save(strict=True)
    except BaseException:
        _refuse(runs, decision, undo, kept)
        raise
    try:
        ondisk.write_whole(decision, json.dumps({"token": token, "state": "committed"}))
    except BaseException as error:
        said = _decided(runs[0].dir)                 # read back while the names are held
        if said is False:
            _refuse(runs, decision, undo, kept)
            raise
        if said is None and isinstance(error, Exception):
            raise Undecided(f"the launch's decision, {decision}, could not be read back") from error
        if said is None or not isinstance(error, Exception):
            raise                                       # left as it is: a restart reads the decision
    unmarked = 0
    for ex in runs:
        try:
            os.unlink(os.path.join(ex.dir, RESERVED))
            unmarked += 1
        except OSError:
            pass
    if unmarked == len(runs):
        with contextlib.suppress(OSError):
            os.unlink(decision)
    for ex in runs:
        _unhold(ex)
        EXECUTIONS[ex.id] = ex
        ex.start()
    return runs


def active() -> List[Execution]:
    return [e for e in EXECUTIONS.values() if e.state in ALIVE]


def writers(recs: Optional[List[Execution]] = None) -> Dict[str, List[Execution]]:
    """Each job a plan names -> the executions whose script writes it, newest
    first; those started at once, as listed. ``recs``: the runs read, else
    this process's (``EXECUTIONS``)."""
    out: Dict[str, List[Execution]] = {}
    for e in EXECUTIONS.values() if recs is None else recs:
        for j in e.plan.jobs:
            out.setdefault(str(j.get("name")), []).append(e)
    for runs in out.values():
        if len(runs) > 1:
            runs.sort(key=lambda e: -e.started)
    return out


def writing(runs: List[Execution], job_id: str, path: Optional[str] = None, roots=None) -> Optional[Execution]:
    """The first of *runs*, ``writers()``'s of this job, that is the run of
    one job folder. ``path``: the job's folder on disk; its run writes that
    very folder, links resolved. ``roots``: a workspace's resolved job roots,
    for a job not written yet; its run's folder for it is one those roots
    would find, a root or its folder of that name. Neither: the newest of
    that name."""
    real = path and os.path.realpath(path)
    for e in runs:
        out = os.path.realpath(os.path.join(e.jobs, job_id)) if path or roots is not None else None
        if (not path or out == real) and (roots is None or out in roots
                                          or any(os.path.realpath(os.path.join(r, job_id)) == out for r in roots)):
            return e
    return None


def owners() -> Dict[str, Execution]:
    """Each job a plan names -> the newest execution whose script writes it; of
    several started at once, the first listed."""
    return {name: runs[0] for name, runs in writers().items()}


def run_ends(writer: Optional[Dict[str, List[Execution]]] = None) -> Callable[[str], object]:
    """The ``runs`` of ``workspace.load_jobs``: a job folder -> the end of the
    run that writes that very folder (``writing``), its ``job_state`` once the
    whole run has ended, None while the run is alive, "" when no run writes
    it. A part's end is written down before the run's last copy from its
    host. ``writer``: ``writers()``, when the caller holds it."""
    writer = writers() if writer is None else writer

    def end(job_dir: str):
        name = os.path.basename(job_dir)
        e = writing(writer[name], name, job_dir) if name in writer else None
        return "" if e is None else None if e.state in ALIVE else e.job_state(name)
    return end


ENDED = ("stopped", "failed", "done")


class Followed(RuntimeError):
    """Another process follows the runs under this root."""


_FOLLOWED: Dict[str, object] = {}                 # runs root -> its lock, open for the rest of this process


def _follow(root: str) -> None:
    """Hold *root*'s lock for the rest of this process, or raise ``Followed``:
    two processes following one run both resume it and both write its record.
    The lock goes with the process, however it ends."""
    key = os.path.realpath(root)
    if key in _FOLLOWED:
        return
    try:
        os.makedirs(key, exist_ok=True)
        fh = open(os.path.join(key, LOCK), "a")
    except OSError:
        return                                    # no runs root here: nothing to resume
    try:
        fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        fh.close()
        raise Followed(f"another Nullius follows the runs in {key}: stop it before starting this one") from None
    _FOLLOWED[key] = fh


def recorded(path: str, scripts: bool = True) -> tuple:
    """The record and the plan of the run folder *path*, each as it was saved
    (``Plan.from_dict`` takes the plan): the plan from ``plan.json``, with the
    parts run ``again`` and its ``scripts`` read back from their files, or
    whole from a record written before it had a file of its own; the caps
    the record's (``caps``), wherever they were. OSError or ValueError when
    either cannot be read, a record of a later version included."""
    with open(os.path.join(path, RECORD), encoding="utf-8") as fh:
        rec = json.load(fh)
    if "plan" in rec:
        plan = rec["plan"]
        rec.setdefault("caps", plan.pop("caps", None) or {})
        return rec, plan
    if rec.get("version", 0) > VERSION:
        raise ValueError(f"{path} was recorded by a later Nullius")
    with open(os.path.join(path, PLAN), encoding="utf-8") as fh:
        plan = json.load(fh)
    rec.setdefault("caps", plan.pop("caps", None) or {})
    ids = {p.get("id") for p in plan.get("parts") or ()}
    plan["parts"] = (plan.get("parts") or []) + [dict(p) for p in rec.get("again") or () if p.get("id") not in ids]
    for part, name in ((plan, "run.sh"), *((p, _base(p) + ".sh") for p in plan.get("parts") or () if "script" not in p)) if scripts else ():
        with open(os.path.join(path, name), encoding="utf-8") as fh:
            part["script"] = fh.read()
    return rec, plan


def recorded_runs(root: Optional[str] = None, **kw):
    """Every run recorded under the root, one by one, as its record left it:
    none reattached. A run still marked ``RESERVED`` is left out unless its
    launch decided to start (``_decided``). ``look=True``: only read (``Execution``)."""
    root = root or runs_root(kw.get("env", os.environ))
    try:
        names = sorted(os.listdir(root))
    except OSError:
        return
    for name in names:
        if name == trash.FOLDER:                  # runs being deleted
            continue
        if os.path.lexists(os.path.join(root, name, RESERVED)) and not _decided(os.path.join(root, name)):
            continue
        try:
            rec, plan = recorded(os.path.join(root, name))
            plan = Plan.from_dict(plan)
        except (OSError, ValueError, KeyError, TypeError):
            continue
        yield Execution(plan, root=root, record=rec, **kw)


def restore(root: Optional[str] = None, **kw) -> List[Execution]:
    """At start-up: every recorded run under the root (``recorded_runs``).
    The ones still alive are reattached (their thread follows the part that
    was running, or waits at the pause it was at); the finished ones are
    listed as they ended. Returns the ones reattached. ``Followed`` when
    another process holds the root (``_follow``)."""
    root = root or runs_root(kw.get("env", os.environ))
    _follow(root)
    back = []
    for ex in recorded_runs(root, **kw):
        EXECUTIONS[ex.id] = ex
        if ex.state in ALIVE:
            back.append(ex.resume())
    return back


# --- deleting a launch ---------------------------------------------------------

def run_folder(name: str, root: Optional[str] = None) -> str:
    """The folder of the run *name* directly in the runs root, holding its
    record; ValueError for any other path, a link included."""
    root = os.path.realpath(root or runs_root())
    path = os.path.join(root, name or "")
    if not _NAME.fullmatch(name or "") or os.path.realpath(path) != path or not os.path.isfile(os.path.join(path, RECORD)):
        raise ValueError(f"{name} is not a run Nullius made")
    return path


def run_of(path: str, root: Optional[str] = None) -> Optional[str]:
    """The name of the run Nullius made whose folder, or its ``jobs`` folder,
    *path* is once its links are resolved; None for any other path: the one
    folder a workspace root may be deleted as is a run's own, in the runs root."""
    real, runs = os.path.realpath(path), os.path.realpath(root or runs_root())
    name, _, rest = os.path.relpath(real, runs).partition(os.sep)
    if name in (os.curdir, os.pardir) or rest not in ("", "jobs"):
        return None
    try:
        run_folder(name, runs)
    except ValueError:
        return None
    return name


def size_of(path: str) -> int:
    """The bytes of every file under *path*, links not followed; a file gone
    since the walk listed it (a run still writing replaces its own) counts 0."""
    total = 0
    for d, _, names in os.walk(path):
        for n in names:
            try:
                total += os.lstat(os.path.join(d, n)).st_size
            except FileNotFoundError:
                pass
    return total


# Sizes of ended runs' folders, by folder: (what they were read at, bytes).
_SIZES: Dict[str, tuple] = {}
_SIZES_LOCK = threading.Lock()


def run_size(ex: "Execution") -> int:
    """``size_of`` the run's folder, as the Launches page lists it: walked at
    each ask while the run is alive; once it has ended, again only when its
    state, its record, its folder or its jobs folder moved. What Delete asks
    (``deletion``) walks the folder afresh.
    shortcut: a file changed deep in an ended run alone is counted from the next move of those; walk the job folders too if that matters."""
    if ex.state in ALIVE:
        return size_of(ex.dir)

    def mtime(path):
        try:
            return os.stat(path).st_mtime_ns
        except OSError:
            return None
    seen = (ex.state, ex.finished, *map(mtime, (ex.dir, os.path.join(ex.dir, RECORD), ex.jobs)))
    with _SIZES_LOCK:
        known = _SIZES.get(ex.dir)
    if known is not None and known[0] == seen:
        return known[1]
    size = size_of(ex.dir)
    with _SIZES_LOCK:
        _SIZES[ex.dir] = (seen, size)
    return size


def _live(name: str, path: str) -> str:
    """Why the run *name*, its folder *path*, is live, '' when it is not: only from what a
    process holds, never from a record a process that ended left. Its execution here going
    (not one stopping on a host that has not answered the Stop, ``unanswered``) or copying
    its job back, or a rerun of one of its jobs holding that job's lock (``rerun.running``)."""
    from nullius.standard.runner import rerun
    for ex in [e for e in list(EXECUTIONS.values()) if os.path.realpath(e.dir) == path]:
        if ex.state in ALIVE and not ex.unanswered:
            return f"{name} is {ex.state}: stop it before you delete it"
        if ex.copying:
            return f"{name} is copying its job back: delete it once that is done"
    jobs = os.path.join(path, "jobs")
    try:
        names = sorted(os.listdir(jobs))
    except OSError:
        names = []
    if any(rerun.running(os.path.join(jobs, n)) for n in names):
        return f"{name} has a job being rerun: delete it once that is done"
    return ""


def _deletable(name: str, root: Optional[str]) -> tuple:
    """A run's folder, record and execution here, when it is not live (``_live``);
    ValueError (live, or not a run) or OSError (its record unreadable) otherwise."""
    path = run_folder(name, root)
    with open(os.path.join(path, RECORD), encoding="utf-8") as fh:
        rec = json.load(fh)
    ex = next((e for e in EXECUTIONS.values() if e.plan.name == name and os.path.realpath(e.dir) == path), None)
    why = _live(name, path)
    if why:
        raise ValueError(why)
    return path, rec, ex


def deletable(names: List[str], root: Optional[str] = None) -> None:
    """Raise as ``deletion`` would for the runs *names*, without working out what goes."""
    for n in dict.fromkeys(names):
        _deletable(n, root)


def _run_deletion(name: str, home: str, root: Optional[str], holding: Callable, ends: Callable, final: bool = False) -> dict:
    """What deleting the run *name* removes. Its judgements are counted, the
    older records its workspaces kept included, nothing written; *final* (the
    delete itself) copies in first those older records one of its jobs alone
    owns (`judgements.adopt_owned`), and names their folders (``judged``) to remove with it.
    ``uids``: its jobs' identities and where each came from (``Job.uid_source``),
    whose judgements ``delete`` keeps when a copy is found elsewhere.
    ``unanswered``: the host that has not answered its Stop, whose copy stays."""
    path, rec, ex = _deletable(name, root)
    unanswered = ex.plan.host.label if ex is not None and ex.state in ALIVE else ""
    try:
        plan = recorded(path, scripts=False)[1] or {}
    except (OSError, ValueError):            # a run whose plan cannot be read goes from this machine alone
        plan = {}
    # the host folder is its own once its name was checked there (``checked``); a record from before that field,
    # once it launched or got past the name check. Any other folder of that name there is not its own
    owned = rec["checked"] if rec.get("checked") is not None else rec.get("launched") or rec.get("step") in ("uv", "tasks", "app", "run")
    host = hosts.parse(plan["host"]) if plan.get("host") and owned and not unanswered else None
    held, olds = [], []
    for ws, roots in holding(path):
        dirs = parse.find_job_dirs(roots)
        jobs = workspace.load_jobs(ws, roots, ends)
        judged = []
        # the workspace's records from before: those of its jobs alone copied in; one that cannot be read keeps its own
        if final and workspace.readable(ws):
            done = judgements.adopt_owned(ws, dirs=set(dirs)) or set()
            judged = [d for d in judgements.job_dirs(ws.dir, [j.job_id for j in jobs])
                      if all(os.path.join(d, n) in done for n in os.listdir(d) if n.endswith(".json"))]
        elif not final:                      # else counted as they are
            olds += [judgements.overlay(ws.dir, j) for j in jobs]
        unread = final and not workspace.readable(ws) and bool(judgements.job_dirs(ws.dir, [j.job_id for j in jobs]))
        held.append({"ws": ws, "roots": roots, "jobs": dirs, "judged": judged, "unread": unread})
    uids = _uids(path)
    return {"name": name, "dir": path, "id": rec.get("id"), "folder": _folder_id(path),
            "bytes": size_of(path), "host": host, "workspaces": held, "uids": uids, "unanswered": unanswered,
            "judged": judgements.job_dirs(judgements.home(), sorted(uids)),
            "judgements": judgements.records_of(judgements.home(), uids, olds)}


def _folder_id(path: str) -> tuple:
    """A folder's device and inode: another made under its name since is not it."""
    found = os.stat(path)
    return found.st_dev, found.st_ino


def _env(root: str, home: str) -> dict:
    """This process's settings with *root* as the runs folder and *home* as the workspaces
    folder: where their ``.deleting`` folders are (``trash``)."""
    return {**os.environ, "RUNS_DIR": root, "WORKSPACES_DIR": home}


def _scanned(home: str, root: str) -> list:
    """The folders a copy of a job is looked for in: every workspace's (``walked``) and each
    run's ``jobs`` in the runs folder *root*, none being deleted. OSError while one of them,
    or a workspace, cannot be read: who owns a job is then unknown."""
    roots = []
    for ws in workspace.every(home):
        for r in workspace.walked(ws):
            if not os.path.isdir(r):
                raise OSError(f"{r}, a root of workspace {ws.name}, cannot be found")
        roots += workspace.walked(ws)
    with os.scandir(root) as listed:
        roots += sorted(j for e in listed if e.name != trash.FOLDER and e.is_dir(follow_symlinks=False)
                        and os.path.isdir(j := os.path.join(e.path, "jobs")))
    return roots


def _copies(home: str, root: str, uids: set, env: dict) -> tuple:
    """Which of the jobs *uids* still have a folder of the same identity outside ``.deleting``,
    read afresh, never from a cache, and the folders looked in (``_scanned``)."""
    roots = _scanned(home, root)
    found = {job_uid.strict(d) for d in parse.find_job_dirs(roots, strict=lambda name: True) if not trash.in_trash(d, env)}
    return found & uids, roots


def _unread(e: OSError) -> str:
    return f"{e.filename} cannot be read: {e.strerror}" if e.filename else str(e)


def _forget_judgements(uids: set, home: str, root: str, env: dict) -> list:
    """The judgements in the user's store of the jobs *uids*, removed, but those of a job a
    copy of which is left (``_copies``), or all when a folder or a workspace cannot be read.
    The copies are looked for outside the profile lock, then the folders looked in are
    listed again under it: the same, the judgements go; changed meanwhile, looked for once
    more, then kept. Why some were kept when it is not a copy, one line each. Safe to repeat."""
    if not uids or not judgements.job_dirs(judgements.home(), sorted(uids)):
        return []
    for _ in range(2):
        try:
            kept, roots = _copies(home, root, uids, env)
            with identity.held(env=env):                  # waited for: the run went already, nothing is asked again
                if _scanned(home, root) != roots:
                    continue
                for d in judgements.job_dirs(judgements.home(), sorted(uids - kept)):
                    judgements.remove(d)
                return []
        except OSError as e:
            return [_unread(e)]
    return ["the workspaces changed while Delete looked for copies"]


def _uids(folder: str) -> dict:
    """The identities of the jobs of the run folder *folder* and where each came from (``Job.uid_source``)."""
    return {j.uid: j.uid_source for j in (parse.parse_job(d, trials=False) for d in parse.find_job_dirs([os.path.join(folder, "jobs")]))
            if j.uid}


def deletion(names: List[str], home: str, root: Optional[str] = None, holding: Optional[Callable] = None,
             final: bool = False) -> dict:
    """What deleting the runs *names* of one launch removes: per run (``runs``)
    its folder and size, the host copy that is its own, and per workspace that
    holds it its roots, parsed jobs and judgement folders; the totals, the
    number of copies per host, and per run stopping on a host that has not
    answered the Stop that host (``unanswered``). ValueError when any of them is alive, is not
    a run or is among a workspace's roots that are not all paths: nothing goes then. ``holding``: a run folder's ``workspace.holding``,
    when the caller has it already. Its judgement folders in the user's store
    (``judged``) are those of every job of the runs; ``delete`` decides which
    go once the runs went."""
    holding, memo = holding or (lambda path: workspace.holding(home, path)), {}

    def held(path):
        if path not in memo:
            memo[path] = holding(path)
        return memo[path]
    for n in dict.fromkeys(names):           # every run first: a refusal writes nothing
        for ws, _ in held(run_folder(n, root)):
            if not workspace.path_list(ws.roots):    # its roots could not be written without the run's: nothing goes
                raise ValueError(f"{n} is in workspace {ws.name}, whose roots are not all paths: repair its workspace.json")
    ends = run_ends()
    runs = [_run_deletion(n, home, root, held, ends, final) for n in dict.fromkeys(names)]
    copies: Dict[str, int] = {}
    for r in runs:
        if r["host"]:
            copies[r["host"].label] = copies.get(r["host"].label, 0) + 1
    return {"runs": runs, "bytes": sum(r["bytes"] for r in runs), "judgements": sum(r["judgements"] for r in runs),
            "workspaces": list(dict.fromkeys(w["ws"].label for r in runs for w in r["workspaces"])), "hosts": copies,
            "unanswered": {r["name"]: r["unanswered"] for r in runs if r["unanswered"]}}


def _detach(path: str, home: str, judged=None) -> list:
    """The run folder *path* out of every workspace that holds it: its roots, their parsed
    jobs, and *judged* ({workspace folder: older judgement folders its delete copied in}).
    Safe to repeat: a workspace without them is left as it is. One line per workspace that
    could not be written, which keeps them until the next start (``sweep``)."""
    kept = []
    for ws, roots in workspace.holding(home, path):
        try:
            judgements.forget(ws.dir, (judged or {}).get(ws.dir, []))
            workspace.forget(ws, roots, [])
        except OSError as e:
            kept.append(f"workspace {ws.name} still lists {path}: {e.strerror or e}; Nullius takes it out at its next start")
    return kept


def delete(names: List[str], home: str, root: Optional[str] = None, copies=(), run: Optional[Callable] = None) -> dict:
    """Delete the runs *names* of one launch (``deletion`` says what goes). Under the profile
    lock, each run found not live (``_live``) - ValueError for one that is, nothing moved -
    goes by one rename into ``.deleting`` (``trash.move``), and in the same hold is taken out
    of every workspace (``_detach``) and of this process's runs; a rename that fails keeps
    that run whole under its name (``stays``). Then the judgements of its jobs no copy is
    left of (``_forget_judgements``), its copy on its host when that host's label is in
    *copies*, and its files, unless a workspace still lists it. Returns ``deletion``'s answer, with ``stays`` and ``kept``: one
    line per thing that stays. A step killed part way is finished at the next start
    (``sweep``). One stopping on a host that has not answered the Stop (``unanswered``) goes
    from this machine alone, said in ``kept``."""
    root = os.path.realpath(root or runs_root())
    env = _env(root, home)
    deletable(names, root)                       # at once, before a parse
    gone = deletion(names, home, root, final=True)
    gone["stays"], gone["kept"] = [], []
    went, held = [], []
    try:
        with identity.held(ondisk.deadline(), env):
            for r in gone["runs"]:                # again, under the lock: refused whole
                path, rec, _ = _deletable(r["name"], root)
                if (rec.get("id"), _folder_id(path)) != (r["id"], r["folder"]):
                    raise ValueError(f"{r['name']} is another run since Delete read it: nothing was deleted")
            for r in gone["runs"]:
                runs = [e for e in list(EXECUTIONS.values()) if os.path.realpath(e.dir) == r["dir"]]
                try:
                    with contextlib.ExitStack() as turns:
                        for ex in runs:
                            turns.enter_context(ex._turn)     # a save waits for the move, then is refused
                        if any(ex.state in ALIVE and not ex.unanswered for ex in runs):
                            raise OSError(errno.EBUSY, "its host answered the Stop meanwhile: delete it once it has stopped")
                        r["entry"] = trash.move("run", r["dir"], env)
                        for ex in runs:
                            ex.deleted = True                 # a Rerun that found it is refused, a line its Stop says is not written
                except (OSError, trash.Refused) as e:
                    gone["stays"].append(r["name"])
                    how = ", its owner or root can remove it" if getattr(e, "errno", None) in (errno.EPERM, errno.EACCES) else ""
                    gone["kept"].append(f"{r['name']} stays in {r['dir']}: {getattr(e, 'strerror', None) or e}{how}")
                    continue
                went.append(r)
                with contextlib.suppress(OSError):
                    held.append(trash.hold(r["entry"]))       # another start's sweep leaves it to this delete
                for ex in runs:                               # these alone: a launch of the name since is its own
                    if EXECUTIONS.get(ex.id) is ex:
                        del EXECUTIONS[ex.id]
                r["listed"] = _detach(r["dir"], home, {w["ws"].dir: w["judged"] for w in r["workspaces"]})
                gone["kept"] += r["listed"]
        for r in went:
            if r["unanswered"]:
                gone["kept"].append(f"{r['unanswered']} has not answered the Stop: {r['name']} may still be running there, and its copy stays")
            host = r["host"]
            if host and host.label in copies:
                rc, out = (run or subprocess_run)(host.argv(f"rm -rf {_rq(REMOTE_HOME + '/runs/' + r['name'])}", timeout=15), 60)
                if rc != 0:
                    gone["kept"].append(f"the copy of {r['name']} on {host.label} stays: " + redact.redact(out.strip()[-200:]))
        # a run that stayed keeps its jobs' identities as they were read before the delete
        uids = {u for r in went for u in r["uids"]} - {u for r in gone["runs"] if r not in went for u in r["uids"]}
        # a workspace that cannot be read keeps its records from before, as the user's store does its own then
        whys = [f"workspace {w['ws'].name} cannot be read" for r in went for w in r["workspaces"] if w["unread"]]
        whys += _forget_judgements(uids, home, root, env)
        gone["kept"] += [f"Judgements kept because {why}" for why in dict.fromkeys(whys) if why]
        for r in went:
            if r["listed"]:                               # its entry is what the next start takes it out by
                continue
            try:
                trash.remove(r["entry"])
            except OSError as e:
                gone["kept"].append(f"the files of {r['name']} stay in {r['entry']}: {e.strerror or e}; Nullius removes them at its next start")
    finally:
        for fd in held:
            if fd is not None:
                os.close(fd)
    return gone


def live_in(ws) -> str:
    """Why the workspace *ws* is live, '' when it is not: a run of this process going, or
    copying its job back, that files its jobs under it or whose jobs it reads."""
    roots = {os.path.realpath(r) for r in workspace.walked(ws) if isinstance(r, str)} if workspace.readable(ws) else set()
    for ex in list(EXECUTIONS.values()):
        if ((ex.state in ALIVE and not ex.unanswered) or ex.copying) and (ex.workspace == ws.name or os.path.realpath(ex.jobs) in roots):
            return f"{ws.label} stays: its run {ex.plan.name} is {ex.state if ex.state in ALIVE else 'copying its job back'}. Delete it once that has ended."
    return ""


# --- the start-up sweep ---------------------------------------------------------

_PART = re.compile(r"\.[0-9a-f]{32}\.part")             # an atomic write's own file (``ondisk.write_whole``)


def _drop_decisions(root: str) -> None:
    """The launch decisions (``.launch-<token>``) in the runs folder *root* that no run's mark
    names any more, and the halves of their writes, removed; every one kept while a mark cannot
    be read. The caller holds the profile lock: no launch is deciding meanwhile."""
    named = set()
    with os.scandir(root) as listed:
        folders = [e.path for e in listed if e.is_dir(follow_symlinks=False)]
    for folder in folders:
        mark = os.path.join(folder, RESERVED)
        if not os.path.lexists(mark):
            continue
        try:
            text = _regular(mark)
            if text:
                named.add(os.path.basename(json.loads(text)["decision"]))
        except (OSError, ValueError, KeyError, TypeError):
            return
    with os.scandir(root) as listed:
        for e in listed:
            if (_DECISION.fullmatch(e.name) and e.name not in named or _PART.fullmatch(e.name)) and e.is_file(follow_symlinks=False):
                with contextlib.suppress(OSError):
                    os.unlink(e.path)


def _finish(kind: str, entry: str, home: str, root: str, env: dict) -> list:
    """The cleanup of one ``.deleting`` entry, as its delete does it, then its files: what
    stays, one line each, the judgements kept as a delete keeps them among it. One whose intent cannot be read, of another profile or another
    folder, is left whole; one another process is cleaning, alone."""
    try:
        fd = trash.hold(entry)
    except OSError as e:
        return [f"{entry} is left as it is: {e.strerror or e}"]
    if fd is None:
        return []
    try:
        said, named = trash.read(kind, os.path.basename(entry), env), trash.parse(os.path.basename(entry))
        if (said is None or said["profile"] != identity.profile(env) or os.path.dirname(said["path"]) != trash.root(kind, env)
                or os.path.basename(said["path"]) != named[0]):
            return [f"{entry} is left as it is: what it was cannot be read"]
        kept = []
        if kind == "workspace":
            left = workspace.finish(entry, said["path"])
        else:
            left = []
            with identity.held(ondisk.deadline(), env):
                if not os.path.lexists(said["path"]):        # else a run of its name since holds the roots
                    left = _detach(said["path"], home)
            if not left:                                     # as its delete: they stay, said, and its files go
                kept = [f"Judgements of {named[0]} kept because {why}" for why in _forget_judgements(set(_uids(entry)), home, root, env)]
        if left:
            return left
        trash.remove(entry)
        return kept
    except Exception as e:                                # never a start stopped by one entry
        return [f"{entry} stays: {getattr(e, 'strerror', None) or e}"]
    finally:
        os.close(fd)


def sweep(root: Optional[str] = None, home: Optional[str] = None) -> list:
    """At start-up, by the process that follows the runs folder *root* (``restore``): each
    run and workspace left in ``.deleting`` finished as its Delete does it, then its files
    removed (``_finish``), and the launch decisions no mark names (``_drop_decisions``).
    What it cannot do, one line each; never raises, so it never stops a start."""
    root, home = os.path.realpath(root or runs_root()), home or workspace.home()
    env, said = _env(root, home), []
    try:
        with identity.held(ondisk.deadline(), env):
            _drop_decisions(root)
    except OSError as e:
        said.append(f"the launch decisions in {root} stay: {e.strerror or e}")
    for kind in trash.KINDS:
        try:
            entries = trash.entries(kind, env)
        except (OSError, trash.Refused) as e:
            said.append(f"the {kind}s being deleted stay: {getattr(e, 'strerror', None) or e}")
            continue
        for entry in entries:
            said += _finish(kind, entry, home, root, env)
    return said
