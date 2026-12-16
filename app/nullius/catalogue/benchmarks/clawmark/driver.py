"""ClawMark's driver for the Nullius standard (JSON lines on stdin and stdout).

Each unit is one task run by ClawMark's own CLI at the tested commit
($NULLIUS_UPSTREAM), in a process of its own (runner.py): its loader, stages,
services, OpenClaw container and checkers.

units    - the dataset's tasks as domain__taskN, by the upstream's loader
setup    - the task's PROMPT for a control; an external agent's first day and sandbox MCP server
turn     - the agent's final reply to the upstream orchestrator, then its next day
end      - stop the external agent's task and redact its kept evidence
answer   - the Original setup: `clawmark --task`, its model calls through the unit's relay
score    - the upstream's result.json; for the null control, its run by runner.py with no agent.
           A task the framework could not run to its end is the score's error, never a 0

A task with a Notion or Google account runs alone on this machine, as the
upstream's own loop runs them: the accounts' pages and sheets go by name."""
import contextlib
import fcntl
import glob
import hashlib
import json
import os
import pwd
import queue
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

UP = os.environ["NULLIUS_UPSTREAM"]
RUNNER = sys.argv[1]
sys.path.insert(0, os.path.join(UP, "src"))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from clawmark_bridge import request
TASKS = os.path.join(UP, "tasks")
DOCKER = os.path.join(UP, "docker")
RESULTS = "results"
LOG = "clawmark.log"
# the compose file's images, by digest: it names radicale with no version, so its newest at import
RADICALE = "tomsquest/docker-radicale@sha256:665b9016dcee945d3ba3fa1825c9baa9337b2ede6a10eb62c347ebeac6b62ff0"
GREENMAIL = "greenmail/standalone@sha256:d556b8c7df01ba04a0e0f67dacab2c5f75a61207a51774e0654c179b83a671e1"
LOCKS = os.path.join(tempfile.gettempdir(), f"nullius-clawmark-{os.getuid()}")
ACCOUNTS = {"notion": ("NOTION_ADMIN_KEY", "NOTION_AGENT_KEY"), "google_sheets": ("GOOGLE_CREDENTIALS_PATH",)}
PAGES = {"NOTION_SOURCE_PAGE": "ClawMark Source Hub", "NOTION_EVAL_PAGE": "ClawMark Eval Hub"}
KEPT = ("PATH", "HOME", "USER", "LANG", "LC_ALL", "TMPDIR", "DOCKER_HOST", "DOCKER_CONTEXT", "DOCKER_CONFIG", "XDG_RUNTIME_DIR",
        "http_proxy", "https_proxy", "no_proxy", "HTTP_PROXY", "HTTPS_PROXY", "NO_PROXY")
# a driver's HOME is not the user's, whose ~/.docker holds the compose plugin
os.environ.setdefault("DOCKER_CONFIG", os.path.join(pwd.getpwuid(os.getuid()).pw_dir, ".docker"))
STOP_SECONDS = 180
CHECKER_RAISED = re.compile(r"Checker '([^']+)' raised: ")


class EnvironmentSetupError(RuntimeError):
    pass


class VerifierError(RuntimeError):
    pass


class CancelledError(RuntimeError):
    pass


class AgentTimeoutError(RuntimeError):
    pass


class VerifierTimeoutError(RuntimeError):
    pass


LINES, CLOSED = queue.Queue(), threading.Event()
STATE = {}
HOW = ("Use the clawmark MCP server's exec tool to work in the task's container, where files are under /workspace. "
       "Before working, read the task's instructions in /workspace/AGENTS.md and /workspace/TOOLS.md, and its "
       "USER.md, SOUL.md and IDENTITY.md when present. Use read_image to view PNG, JPEG, GIF or WebP files in the container. "
       "Read the upstream's service skills in /root/.openclaw/skills before using mail, calendar, Notion or Sheets. "
       "Your local working folder is not the task's workspace. Your final reply ends this day; the next day arrives as another message.")


def _read():
    for line in sys.stdin:
        LINES.put(line)
    CLOSED.set()
    LINES.put(None)


def _task(unit):
    from clawmark.task_loader import load_task_py
    return load_task_py(Path(TASKS, *unit.split("__")))


def units(dataset=None, setup=None, **_):
    from clawmark.task_loader import discover_task_dirs
    name = os.environ.get("NULLIUS_DATASET_ID") or dataset
    domains = sorted(d for d in os.listdir(TASKS) if os.path.isdir(os.path.join(TASKS, d)))
    if name in domains:
        domains = [name]
    out = [f"{d}__{t.name}" for d in domains for t in discover_task_dirs(Path(TASKS, d))]
    without = {"no_accounts": set(ACCOUNTS), "no_google": {"google_sheets"}}.get(name)
    if without:
        out = [u for u in out if not without & set(_task(u).environments)]
    return {"units": out}


def setup(unit, dir, participant=None, deadline=None, **_):
    if participant != "agent":
        return {"prompt": _task(unit).prompt}
    end(unit, dir)
    state = STATE[unit] = AgentUnit(unit, dir)
    try:
        first = state.next(deadline)
        if first.get("done"):
            raise EnvironmentSetupError("ClawMark ended before giving the agent a day: see clawmark.log")
        return {"prompt": HOW + "\n\n" + first["message"],
                "mcp": [{"name": "clawmark", "server": "sandbox", "env": {
                    "CLAWMARK_SOCKET": state.socket, "CLAWMARK_STAGE": state.stage_file}}]}
    except BaseException:
        end(unit, dir)
        raise


def _docker(*args, seconds=120):
    try:
        return subprocess.run(["docker", *args], capture_output=True, text=True, timeout=seconds)
    except (OSError, subprocess.TimeoutExpired) as e:
        raise EnvironmentSetupError(f"docker {args[0]}: {type(e).__name__}") from None


@contextlib.contextmanager
def _locked(name, until=None, stop=None):
    os.makedirs(LOCKS, mode=0o700, exist_ok=True)
    with open(os.path.join(LOCKS, name + ".lck"), "a") as f:
        while True:
            try:
                fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if CLOSED.wait(1) or (stop is not None and stop.is_set()):
                    raise CancelledError("the run was stopped before the task started")
                if until and time.time() > until:
                    raise EnvironmentSetupError("the unit's time ran out while another task held what it waits for")
        yield f


def _image(stop=None):
    """The upstream's main image, from its own Dockerfile, built once on this machine."""
    with open(os.path.join(DOCKER, "Dockerfile"), "rb") as f:
        tag = "nullius/clawmark-main:" + hashlib.sha256(f.read()).hexdigest()[:12]
    if _docker("image", "inspect", tag).returncode:
        with _locked("image", stop=stop):
            if _docker("image", "inspect", tag).returncode:
                print(f"building {tag}: the upstream's Dockerfile, about 7 GB of Whisper models among it", file=sys.stderr, flush=True)
                p = subprocess.Popen(["docker", "build", "-t", tag, "-f", os.path.join(DOCKER, "Dockerfile"), DOCKER],
                                     stdin=subprocess.DEVNULL, stdout=sys.stderr, stderr=sys.stderr)
                while p.poll() is None:
                    if CLOSED.wait(1) or (stop is not None and stop.is_set()):
                        p.terminate()
                        try:
                            p.wait(STOP_SECONDS)
                        except subprocess.TimeoutExpired:
                            p.kill()
                            p.wait()
                        raise CancelledError("the run was stopped while the image was built")
                if p.returncode:
                    raise EnvironmentSetupError(f"the upstream's image did not build (docker build exited {p.returncode}): see the driver's log")
    return tag


def _compose(dir, image):
    """The upstream's compose file, with its images pinned and the relay's host name."""
    path = os.path.join(dir, "compose.yaml")
    override = os.path.join(dir, "compose.override.yaml")
    with open(override, "w") as f:
        json.dump({"services": {"main": {"image": image, "extra_hosts": ["host.docker.internal:host-gateway"]},
                                "radicale": {"image": RADICALE}, "greenmail": {"image": GREENMAIL}}}, f)
    with open(path, "w") as f:
        json.dump({"include": [{"path": [os.path.join(DOCKER, "docker-compose.yaml"), override]}]}, f)
    return path


def _account_env(environments):
    """What the task's accounts need, and nothing of an account it does not use."""
    out, missing = {}, []
    for env, names in ACCOUNTS.items():
        if env in environments:
            out.update({n: os.environ.get(n, "") for n in names})
            missing += [n for n in names if not os.environ.get(n)]
    if missing:
        raise EnvironmentSetupError("the task needs " + ", ".join(missing).replace("GOOGLE_CREDENTIALS_PATH", "GOOGLE_CREDENTIALS")
                                    + ": set them in Settings")
    if "notion" in environments:
        out.update(PAGES)
    return out


def _hidden(env):
    """The credentials an agent could have repeated in what the unit keeps."""
    out = [env[n] for n in ACCOUNTS["notion"] if env.get(n)]
    if env.get("GOOGLE_CREDENTIALS_PATH"):
        with contextlib.suppress(OSError, ValueError, AttributeError):
            with open(env["GOOGLE_CREDENTIALS_PATH"], encoding="utf-8") as f:
                google = json.load(f)
            out += [google[k] for k in ("token", "refresh_token", "client_secret") if google.get(k)]
    return [s.encode() for s in out]


def _redact(dir, secrets):
    for path in (os.path.join(root, name) for root, _, files in os.walk(dir, followlinks=False) for name in files) if secrets else ():
        if os.path.isfile(path) and not os.path.islink(path):
            with contextlib.suppress(OSError):
                with open(path, "rb") as f:
                    data = f.read()
                clean = data
                for s in secrets:
                    clean = clean.replace(s, b"[redacted]")
                if clean != data:
                    with open(path, "wb") as f:
                        f.write(clean)


def _fresh(dir):
    os.makedirs(dir, exist_ok=True)
    ns = time.time_ns()
    for name in (RESULTS, LOG):
        if os.path.lexists(os.path.join(dir, name)):
            os.replace(os.path.join(dir, name), os.path.join(dir, f"{name}.{ns}"))


def _run(unit, dir, env, until, ran_out, *flags, stop=None):
    """runner.py on the unit, in a session of its own: it cleans up once its stdin closes, however this driver ends.
    ``ran_out``: the error a run still going at ``until`` raises."""
    _fresh(dir)
    environments = _task(unit).environments
    accounts = _account_env(environments)
    with contextlib.ExitStack() as held:
        compose = _compose(dir, _image(stop))
        if any(e in ACCOUNTS for e in environments):
            held.enter_context(_locked("accounts", until, stop))
        if CLOSED.is_set() or (stop is not None and stop.is_set()):
            raise CancelledError("the run was stopped before the task started")
        full = {**{k: v for k, v in os.environ.items() if k in KEPT}, **accounts, **env, "PYTHONUNBUFFERED": "1",
                "PYTHONPATH": os.path.join(UP, "src")}
        with open(os.path.join(dir, LOG), "w") as log:
            p = subprocess.Popen([sys.executable, RUNNER, compose, *flags, "--task", os.path.join(TASKS, *unit.split("__")),
                                  "--results-dir", RESULTS, "--compose-file", compose],
                                 cwd=dir, env=full, stdin=subprocess.PIPE, stdout=log, stderr=subprocess.STDOUT, start_new_session=True)
        why = None
        while p.poll() is None:
            if CLOSED.wait(1) or (stop is not None and stop.is_set()) or time.time() > until:
                why = "the unit's time ran out" if time.time() > until else "the run was stopped"
                p.stdin.close()
                try:
                    p.wait(STOP_SECONDS)
                except subprocess.TimeoutExpired:
                    os.killpg(p.pid, signal.SIGKILL)
                    p.wait()
                break
        p.stdin.close()
        _redact(dir, _hidden(accounts))
        if why:
            raise (ran_out if time.time() > until else CancelledError)(why)
    if p.returncode:
        raise EnvironmentSetupError(f"clawmark exited {p.returncode}: see the unit's {LOG}")


class AgentUnit:
    """The existing stoppable runner, held across the agent's days."""
    def __init__(self, unit, directory):
        self.trial = os.path.dirname(os.path.abspath(directory))
        self.secrets = _hidden(_account_env(_task(unit).environments))
        self.tmp = tempfile.mkdtemp(prefix="nullius-clawmark-agent-")
        self.socket = os.path.join(self.tmp, "socket")
        self.stage_file = os.path.join(self.tmp, "stage.json")
        self.stage = 0
        self.stop = threading.Event()
        self.finished = threading.Event()
        self.error = None

        def run():
            try:
                _run(unit, directory, {"ANTHROPIC_API_KEY": "none", "MODEL": "external-agent",
                     "CLAWMARK_SOCKET": self.socket}, float("inf"), AgentTimeoutError, "--agent", stop=self.stop)
            except BaseException as e:
                self.error = e
            finally:
                if self.stop.is_set():
                    _redact(self.trial, self.secrets)
                self.finished.set()

        self.thread = threading.Thread(target=run, daemon=True)
        self.thread.start()

    def check(self):
        if self.error is not None:
            raise self.error

    def next(self, deadline, text=""):
        while not os.path.exists(self.socket):
            if self.finished.wait(0.1):
                self.check()
                return {"done": True}
            if CLOSED.is_set() or self.stop.is_set():
                raise CancelledError("the run was stopped")
            if time.time() >= deadline - 1:
                raise EnvironmentSetupError("ClawMark did not start before the deadline: see clawmark.log")
        if self.finished.is_set():
            self.check()
            return {"done": True}
        try:
            out = request(self.socket, {"op": "next", "stage": self.stage, "text": text, "deadline": deadline - 1},
                          max(0.01, deadline - time.time()))
        except (ConnectionRefusedError, FileNotFoundError):
            self.wait(deadline)
            return {"done": True}
        if not out.get("done"):
            self.stage = out.pop("stage")
            with open(self.stage_file + ".new", "w") as f:
                json.dump(self.stage, f)
            os.replace(self.stage_file + ".new", self.stage_file)
        return out

    def given(self, deadline):
        return request(self.socket, {"op": "given", "stage": self.stage, "deadline": deadline - 1},
                       max(0.01, deadline - time.time()))

    def wait(self, deadline):
        if not self.finished.wait(max(0, deadline - time.time() - 1)):
            raise VerifierTimeoutError("ClawMark did not finish its checkers before the deadline")
        self.check()

    def close(self):
        self.stop.set()
        _redact(self.trial, self.secrets)
        self.thread.join(STOP_SECONDS + 5)
        if not self.thread.is_alive():
            _redact(self.trial, self.secrets)
            shutil.rmtree(self.tmp, ignore_errors=True)


def turn(unit, dir, transcript, deadline, **_):
    state = STATE[unit]
    out = state.next(deadline, transcript[-1].get("text", "") if transcript else "")
    if not out.get("done"):
        state.given(deadline)
    return out


def task_given(unit, dir, deadline, **_):
    return STATE[unit].given(deadline)


def end(unit, dir, **_):
    state = STATE.pop(unit, None)
    if state is not None:
        state.close()
    return {}


def answer(unit, dir, setup, model, base_url, key, deadline, **_):
    if setup != "original":
        raise RuntimeError(f"unknown setup {setup}")
    until = deadline - STOP_SECONDS - 30
    api = os.environ.get("NULLIUS_OPTION_API_FORMAT", "anthropic")
    base = base_url if api == "openrouter" else base_url.removesuffix("/v1")
    inputs = os.environ.get("NULLIUS_OPTION_MODEL_INPUTS", "text_image").split("_")
    _run(unit, dir, {"ANTHROPIC_API_KEY": key, "ANTHROPIC_API_BASE": base, "MODEL": model, "API_FORMAT": api}, until,
         AgentTimeoutError, "--model-inputs", *inputs)
    return {"answer": "", "model": model}


def score(unit, dir, setup=None, answer=None, deadline=None, **_):
    if unit in STATE:
        STATE[unit].wait(deadline)
    elif setup is None:
        until = deadline - STOP_SECONDS - 30
        _run(unit, dir, {"ANTHROPIC_API_KEY": "none", "MODEL": "none"}, until, VerifierTimeoutError, "--nop")
    found = glob.glob(os.path.join(glob.escape(dir), RESULTS, "**", "result.json"), recursive=True)
    if len(found) != 1:
        raise VerifierError(f"no result.json: see the unit's {LOG}")
    with open(found[0], encoding="utf-8") as f:
        result = json.load(f)
    # the upstream scores what ran before a framework failure over the checks it reached: not the task's score
    broken = next((s for s in result["stages"] if not s["success"] and s["verification_score"] < 0), None)
    if broken:
        stage = "the task" if broken["id"] == "FRAMEWORK_ERROR" else broken["id"]
        raise EnvironmentSetupError(f"ClawMark could not run {stage}: {broken['error'][:300]}")
    with open(os.path.join(dir, LOG), encoding="utf-8", errors="replace") as f:
        raised = sorted(set(CHECKER_RAISED.findall(f.read())))
    rubric = result["rubric"]
    return {"reward": result["score"],
            "detail": {"checks_passed": f"{sum(r['passed'] for r in rubric)} of {len(rubric)}",
                       "checks_failed": [r["id"] for r in rubric if not r["passed"]],
                       "checks_raised": raised,
                       "stages": {s["id"]: s["verification_score"] for s in result["stages"] if s["verification"]},
                       "agent_errors": {s["id"]: s["error"][-300:] for s in result["stages"] if not s["success"]}}}


if __name__ == "__main__":
    HANDLERS = {"units": units, "setup": setup, "task_given": task_given, "turn": turn, "end": end, "answer": answer, "score": score}
    threading.Thread(target=_read, daemon=True).start()
    while (line := LINES.get()) is not None:
        try:
            req = json.loads(line)
            with contextlib.redirect_stdout(sys.stderr):
                out = HANDLERS[req.pop("op")](**req)
        except Exception as e:
            out = {"error": f"{type(e).__name__}: {e}"}
        print(json.dumps(out), flush=True)
