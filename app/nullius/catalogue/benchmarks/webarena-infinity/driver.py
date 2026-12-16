"""WebArena-Infinity's driver for the Nullius standard (JSON lines on stdin and stdout).

Each unit is one real task of one app, run by the upstream's own runner at the
tested commit ($NULLIUS_UPSTREAM): evaluation/run_eval_parallel.py starts the
app's server.py, runs the selected agent in a headless Chromium, then the
task's verifier on the app's state.

    driver.py AGENTS_JSON [BROWSERS]

units    - the dataset's tasks as <app>__<task id>, in each app's real-tasks.json order
describe - each task's instruction, app and difficulty, from real-tasks.json alone
answer   - a setup's (original, model): run_eval_parallel.py on the one task, with the
           run's agent option as its --model, one worker on a port this driver holds
           free, the unit's folder as --output-dir, and the agent's model client pointed
           at the unit's relay (agents.json). The original asks the agent's own model;
           the model setup asks it too, and the relay sends the model chosen. More than
           one try is --repetitions with --failed-only, as run_all_apps.sh passes them
score    - the task's result.json that run wrote (with several tries, the merged one):
           the verifier's passed; for a control (no setup), the control's own verdict
setup    - a control's unit only: the task's instruction
           an external agent: the upstream worker with browser-use's direct MCP tools;
           the worker waits for the final answer, then runs the task's verifier
oracle   - the app's own sanity script (SANITY) on the task, on a port this driver holds free:
           the authors' solver writes the end state, then the task's verifier; its PASS or FAIL line
           for the task is the verdict. nop (no driver op; score) is that script's own loop with the
           task's solver replaced by nothing (nop.py): the verifier on the seed state

The runner gets only the variables below and its agent's: no key of this
machine, and no .env file (python-dotenv's PYTHON_DOTENV_DISABLED), whose
load_dotenv() would read one from any folder above the upstream. browser-use's
telemetry is off (ANONYMIZED_TELEMETRY=false): its PostHog client joins its
sender thread at exit with no time limit, and one stalled DNS lookup there
keeps a runner that has written its result from ending."""
import contextlib
import fcntl
import glob
import json
import os
import queue
import re
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time

UP = os.environ["NULLIUS_UPSTREAM"]
AGENTS_FILE = sys.argv[1]
BROWSERS = sys.argv[2] if len(sys.argv) > 2 else ""      # the driver's install: Chromium, as playwright installs it
STANDARD_FILE = os.path.join(os.path.dirname(os.path.abspath(AGENTS_FILE)), "standard.json")
SUITE = "real-tasks"
# bench/analysis/plot_main_results.py's APPS: the apps of the upstream's reported success rates
PAPER = ("elation-clinical-records", "elation-prescriptions", "gitlab-plan-and-track", "gmail",
         "gmail-accounts-and-contacts", "handshake-career-exploration", "linear-account-settings",
         "paypal-my-wallet", "superhuman-general", "xero-invoicing")
RESULTS = "results"
LOG = "run_eval_parallel.log"
# elation-prescriptions ships both: its sanity_check.py checks the seed state alone, with no solver
SANITY = ("sanity_check_real.py", "sanity_check.py")
NOP = os.path.join(os.path.dirname(os.path.abspath(__file__)), "nop.py")
ORACLE_LOG, ORACLE, NOP_LOG, NOP_OUT = "oracle.log", "oracle.json", "nop.log", "nop.json"
CONTROL_SECONDS = 300
# the runner's start_server first kills whatever listens on the port it is given (server.kill_port):
# a port is used only while this machine's units hold its lock and nothing listens on it
PORTS = range(18001, 19000)
LOCKS = os.path.join(tempfile.gettempdir(), f"nullius-webarena-infinity-{os.getuid()}")
KEPT = ("PATH", "HOME", "USER", "LANG", "LC_ALL", "TMPDIR", "XDG_RUNTIME_DIR",
        "http_proxy", "https_proxy", "no_proxy", "HTTP_PROXY", "HTTPS_PROXY", "NO_PROXY")
STOP_SECONDS = 30
RUNNER = sys.argv[3] if len(sys.argv) > 3 else os.path.join(os.path.dirname(os.path.abspath(__file__)), "runner.py")
ACTIVE = {}
# the core waits for answer turn_seconds on its monotonic clock: the bound is on the same clock, early enough for
# the runner's stop (STOP_SECONDS) and the reply
MARGIN_SECONDS = 120


class EnvironmentSetupError(RuntimeError):
    pass


class VerifierError(RuntimeError):
    pass


class CancelledError(RuntimeError):
    pass


LINES, CLOSED = queue.Queue(), threading.Event()


def _read():
    for line in sys.stdin:
        LINES.put(line)
    CLOSED.set()
    LINES.put(None)


def _load(path):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


AGENTS = {e["start"]["driver"]["agent"]: dict(e["start"]["driver"], models=e["models"])
          for e in _load(AGENTS_FILE)["agents"].values()}


def _apps(dataset):
    apps = sorted(a for a in os.listdir(os.path.join(UP, "apps"))
                  if os.path.isfile(os.path.join(UP, "apps", a, SUITE + ".json")))
    if dataset == "all-apps":
        return apps
    if dataset == "paper-apps":
        return [a for a in apps if a in PAPER]
    if dataset in apps:
        return [dataset]
    raise RuntimeError(f"no dataset {dataset}")


def _tasks(app):
    """The app's tasks as the upstream's load_tasks reads them: its real-tasks.json."""
    return _load(os.path.join(UP, "apps", app, SUITE + ".json"))


def units(dataset=None, setup=None, **_):
    name = os.environ.get("NULLIUS_DATASET_ID") or dataset
    return {"units": [f"{app}__{t['id']}" for app in _apps(name) for t in _tasks(app)]}


def describe(dataset=None, **_):
    """Each task from its app's file alone: its instruction as its text (its title the first words), its app and
    its difficulty as categories."""
    name = os.environ.get("NULLIUS_DATASET_ID") or dataset
    out = {}
    for app in _apps(name):
        for t in _tasks(app):
            text = str(t.get("instruction") or "")
            line = " ".join(text.split())
            title = line if len(line) <= 100 else line[:100].rsplit(" ", 1)[0] + " ..."
            out[f"{app}__{t['id']}"] = {"title": title, "text": text,
                                         "categories": {"app": app, "difficulty": t.get("difficulty", "")}}
    return {"units": out}


def _split(unit):
    app, _, task = unit.partition("__")
    if not task or app not in _apps("all-apps") or task not in {t["id"] for t in _tasks(app)}:
        raise RuntimeError(f"no task {unit}")
    return app, task


def _agent():
    name = os.environ.get("NULLIUS_OPTION_AGENT", next(iter(AGENTS)))
    if name not in AGENTS:
        raise RuntimeError(f"no agent {name} in agents.json")
    return name, AGENTS[name]


def _free(port):
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        try:
            s.bind(("", port))                          # the app's server binds every address
        except OSError:
            return False
    return True


@contextlib.contextmanager
def _port():
    """A port for the app's server, held by this unit until its runner ends."""
    os.makedirs(LOCKS, mode=0o700, exist_ok=True)
    for port in PORTS:
        f = open(os.path.join(LOCKS, f"{port}.lck"), "a")
        try:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            f.close()
            continue
        if not _free(port):
            f.close()
            continue
        try:
            yield port
        finally:
            f.close()
        return
    raise EnvironmentSetupError(f"no free port for the app's server in {PORTS.start}-{PORTS.stop - 1}")


def _fresh(dir):
    os.makedirs(dir, exist_ok=True)
    ns = time.time_ns()
    for name in (RESULTS, LOG):
        if os.path.lexists(os.path.join(dir, name)):
            os.replace(os.path.join(dir, name), os.path.join(dir, f"{name}.{ns}"))


def _tail(log, n=3):
    try:
        with open(log, encoding="utf-8", errors="replace") as f:
            lines = [ln.strip() for ln in f.read().splitlines() if ln.strip()]
    except OSError:
        return "nothing logged"
    return " | ".join(lines[-n:])[:600] or "nothing logged"


def _run(argv, dir, env, until, log):
    """The program in a session of its own, its output in the unit's ``log``; stopped with its app server and browser
    when the run is stopped or the unit's time runs out. Its exit code."""
    with open(os.path.join(dir, log), "w") as f:
        p = subprocess.Popen(argv, cwd=dir, env=env, stdin=subprocess.DEVNULL, stdout=f, stderr=subprocess.STDOUT,
                             start_new_session=True)
    why = None
    while p.poll() is None:
        if CLOSED.wait(1) or time.monotonic() > until:
            why = "the run was stopped" if CLOSED.is_set() else "the unit's time ran out"
            os.killpg(p.pid, signal.SIGTERM)
            try:
                p.wait(STOP_SECONDS)
            except subprocess.TimeoutExpired:
                os.killpg(p.pid, signal.SIGKILL)
                p.wait()
            break
    with contextlib.suppress(ProcessLookupError):       # what the runner left of its group: a server, a browser
        os.killpg(p.pid, signal.SIGKILL)
    if why:
        raise (CancelledError if CLOSED.is_set() else EnvironmentSetupError)(why)
    return p.returncode


def _result(dir, task):
    """The task's result.json: one run's, or with several tries the merged one (merged/success or merged/fail)."""
    at = os.path.join(glob.escape(dir), RESULTS, "*")
    found = glob.glob(os.path.join(at, task, "result.json")) + glob.glob(os.path.join(at, "merged", "*", task, "result.json"))
    if len(found) != 1:
        raise VerifierError(f"no result.json for {task}: see the unit's {LOG}")
    return _load(found[0])


def answer(unit, dir, setup, model, base_url, key, **_):
    app, task = _split(unit)
    name, spec = _agent()
    if setup == "model":
        model = spec["models"][0]                       # the agent's own: the relay sends the model chosen
    elif setup != "original":
        raise RuntimeError(f"unknown setup {setup}")
    elif model not in spec["models"]:
        raise RuntimeError(f"{model} is not one of the {name} agent's models ({', '.join(spec['models'])}): "
                           "choose one of them, or the model setup")
    if not BROWSERS:
        raise EnvironmentSetupError("no browsers folder: the definition's command names the driver's install")
    until = time.monotonic() + _load(STANDARD_FILE)["setups"]["original"]["turn_seconds"] - MARGIN_SECONDS
    slots = {"model": model, "base_url": base_url, "key": key, "base": base_url.removesuffix("/v1")}
    agent_env = {k: v.format(**slots) for k, v in spec["env"].items()}
    env = {**{k: v for k, v in os.environ.items() if k in KEPT}, **agent_env, "PYTHONUNBUFFERED": "1",
           "PYTHON_DOTENV_DISABLED": "1", "ANONYMIZED_TELEMETRY": "false", "PLAYWRIGHT_BROWSERS_PATH": BROWSERS}
    vision = os.environ.get("NULLIUS_OPTION_USE_VISION", "off") == "on"
    tries = os.environ.get("NULLIUS_OPTION_REPETITIONS", "1")
    _fresh(dir)
    with _port() as port:
        argv = [sys.executable, os.path.join(UP, spec["script"]), *spec["argv"],
                "--task-id", task, "--web-app", os.path.join(UP, "apps", app), "--task-suite", SUITE,
                "--workers", "1", "--base-port", str(port), "--output-dir", os.path.join(dir, RESULTS)] \
            + (["--use-vision"] if vision else []) \
            + (["--repetitions", tries, "--failed-only"] if tries != "1" else [])
        code = _run(argv, dir, env, until, LOG)
    if code:
        raise EnvironmentSetupError(f"run_eval_parallel.py exited {code}: " + _tail(os.path.join(dir, LOG)))
    return {"answer": _result(dir, task).get("final_result") or "", "model": model}


def _sanity(app):
    for name in SANITY:
        if os.path.isfile(path := os.path.join(UP, "apps", app, name)):
            return path
    raise EnvironmentSetupError(f"{app} ships no {' or '.join(SANITY)}")


def _control_env():
    env = {**{k: v for k, v in os.environ.items() if k in KEPT}, "PYTHONUNBUFFERED": "1", "PYTHON_DOTENV_DISABLED": "1"}
    if not shutil.which("node", path=env.get("PATH")):
        raise EnvironmentSetupError("the app's sanity script computes its seed state with Node: node is not on PATH")
    return env


def _control(argv, dir, log):
    """``argv`` and the free port it is given last, with the control's own time."""
    env = _control_env()
    os.makedirs(dir, exist_ok=True)
    with _port() as port:
        return _run(argv + [str(port)], dir, env, time.monotonic() + CONTROL_SECONDS, log)


def _close(unit):
    state = ACTIVE.pop(unit, None)
    if state is None:
        return
    p = state["process"]
    if not p.stdin.closed:
        p.stdin.close()
    try:
        p.wait(STOP_SECONDS)
    except subprocess.TimeoutExpired:
        os.killpg(p.pid, signal.SIGKILL)
        p.wait()
    with contextlib.suppress(ProcessLookupError):
        os.killpg(p.pid, signal.SIGKILL)
    state["port"].__exit__(None, None, None)
    shutil.rmtree(state["socket_dir"], ignore_errors=True)


def end(unit, **_):
    _close(unit)
    return {}


def task_given(unit, deadline=None, **_):
    state = ACTIVE[unit]
    p = state["process"]
    p.stdin.write(json.dumps({"given": True}) + "\n")
    p.stdin.flush()
    until = deadline - STOP_SECONDS if deadline is not None else time.time() + 600
    while not os.path.exists(os.path.join(state["socket_dir"], "given")):
        if p.poll() is not None or CLOSED.wait(0.1) or time.time() >= until:
            raise EnvironmentSetupError("the browser ended before the task was given")
    return {}


def setup(unit, dir, participant=None, deadline=None, **_):
    """The task's instruction; an agent also gets the browser of the upstream worker."""
    for previous in list(ACTIVE):
        _close(previous)
    app, task = _split(unit)
    prompt = next(t for t in _tasks(app) if t["id"] == task)["instruction"]
    if participant != "agent":
        return {"prompt": prompt}
    from nullius.standard.protocols import computer_pipe
    where = os.path.join(os.path.dirname(os.path.abspath(dir)), ".work", "webarena-infinity")
    _fresh(where)
    out = os.path.join(where, RESULTS, "external")
    os.makedirs(out, exist_ok=True)
    socket_dir = tempfile.mkdtemp(prefix="nullius-wai-")
    held = _port()
    try:
        port = held.__enter__()
        env = {**{k: v for k, v in os.environ.items() if k in KEPT}, "PYTHONUNBUFFERED": "1",
               "PYTHON_DOTENV_DISABLED": "1", "ANONYMIZED_TELEMETRY": "false", "PLAYWRIGHT_BROWSERS_PATH": BROWSERS}
        with open(os.path.join(where, LOG), "w") as log:
            p = subprocess.Popen([sys.executable, RUNNER, UP, app, task, str(port), out, socket_dir],
                                 cwd=where, env=env, stdin=subprocess.PIPE, stdout=log, stderr=subprocess.STDOUT,
                                 text=True, start_new_session=True)
        ACTIVE[unit] = {"process": p, "port": held, "socket_dir": socket_dir, "where": where}
        ready = os.path.join(socket_dir, "ready.json")
        until = deadline - STOP_SECONDS if deadline is not None else time.time() + 600
        while not os.path.exists(ready):
            if p.poll() is not None:
                raise EnvironmentSetupError("the browser did not start: " + _tail(os.path.join(where, LOG)))
            if CLOSED.wait(0.1) or time.time() >= until:
                raise EnvironmentSetupError("the browser did not start before the unit ended")
        got = _load(ready)
        return {"prompt": got["prompt"], "agent_seconds": got["agent_seconds"],
                "mcp": [{"name": "browser", "server": "browser",
                         "args": [computer_pipe.__file__, os.path.join(socket_dir, "s")]}]}
    except BaseException:
        if unit in ACTIVE:
            _close(unit)
        else:
            with contextlib.suppress(RuntimeError):
                held.__exit__(None, None, None)
            shutil.rmtree(socket_dir, ignore_errors=True)
        raise


def oracle(unit, dir, **_):
    app, task = _split(unit)
    code = _control([sys.executable, _sanity(app), "--task-id", task, "--port"], dir, ORACLE_LOG)
    with open(os.path.join(dir, ORACLE_LOG), encoding="utf-8", errors="replace") as f:
        plain = re.sub(r"\x1b\[[0-9;]*m", "", f.read())
    said = re.findall(rf"^\s*(PASS|FAIL)\s+{re.escape(task)}\s+(.*)$", plain, re.M)
    if len(said) != 1 or (said[0][0] == "PASS") != (code == 0):
        raise EnvironmentSetupError(f"the sanity script exited {code} with no verdict for {task}: " + _tail(os.path.join(dir, ORACLE_LOG)))
    with open(os.path.join(dir, ORACLE), "w", encoding="utf-8") as f:
        json.dump({"passed": code == 0, "said": said[0][1].strip()}, f)
    return {"answer": ""}


def _control_score(app, task, dir):
    """The oracle's verdict, written by its op; without one, the nop's: nop.py on the seed state."""
    if not os.path.exists(os.path.join(dir, ORACLE)):
        code = _control([sys.executable, NOP, _sanity(app), task, os.path.join(dir, NOP_OUT)], dir, NOP_LOG)
        if code or not os.path.exists(os.path.join(dir, NOP_OUT)):
            raise EnvironmentSetupError(f"nop.py exited {code}: " + _tail(os.path.join(dir, NOP_LOG)))
    r = _load(os.path.join(dir, ORACLE if os.path.exists(os.path.join(dir, ORACLE)) else NOP_OUT))
    return {"reward": 1.0 if r["passed"] else 0.0, "passed": r["passed"], "detail": {"verifier": r["said"]}}


def score(unit, dir, setup=None, answer=None, deadline=None, **_):
    app, task = _split(unit)
    if unit in ACTIVE:
        state = ACTIVE[unit]
        p = state["process"]
        try:
            if p.poll() is None:
                with contextlib.suppress(BrokenPipeError):
                    p.stdin.write(json.dumps({"answer": answer or ""}) + "\n")
                    p.stdin.flush()
            until = deadline - STOP_SECONDS if deadline is not None else time.time() + 600
            while p.poll() is None:
                if CLOSED.wait(0.1) or time.time() >= until:
                    raise VerifierError("the upstream worker did not finish before the unit ended")
            if p.returncode:
                raise VerifierError("the upstream worker failed: " + _tail(os.path.join(state["where"], LOG)))
            r = _result(state["where"], task)
            evidence = os.path.join(os.path.dirname(os.path.abspath(dir)), "verifier", "webarena-infinity")
            shutil.copytree(os.path.join(state["where"], RESULTS), evidence, dirs_exist_ok=True)
        finally:
            _close(unit)
    elif setup is None:                                 # the core sends a control's unit no setup
        return _control_score(app, task, dir)
    elif setup not in ("original", "model"):
        raise RuntimeError(f"unknown setup {setup}")
    else:
        r = _result(dir, task)
    passed = r["passed"] is True
    errors = [str(e)[-300:] for e in r.get("errors") or [] if e is not None]     # None: a step without an error
    return {"reward": 1.0 if passed else 0.0, "passed": passed,
            "detail": {"verifier": r.get("verifier_message"), "difficulty": r.get("difficulty"),
                       "steps": r.get("steps"),
                       "is_done": r.get("is_done"), "seconds": r.get("elapsed"), "agent_errors": errors[-3:]}}


if __name__ == "__main__":
    HANDLERS = {"units": units, "describe": describe, "setup": setup, "answer": answer, "oracle": oracle,
                "score": score, "task_given": task_given, "end": end}
    threading.Thread(target=_read, daemon=True).start()
    while (line := LINES.get()) is not None:
        try:
            req = json.loads(line)
            with contextlib.redirect_stdout(sys.stderr):
                out = HANDLERS[req.pop("op")](**req)
        except Exception as e:
            out = {"error": f"{type(e).__name__}: {e}"}
        print(json.dumps(out), flush=True)
    for unit in list(ACTIVE):
        _close(unit)
