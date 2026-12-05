"""Start the product service with relay credentials and submit Nullius's task."""
from __future__ import annotations

import argparse
from contextlib import contextmanager
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import time
from urllib.error import URLError
from urllib.request import urlopen
import uuid

import catalogue
from run import stop, require_container


@contextmanager
def product(install: Path, revision: str, project: Path, port: int = 18092, *, patch=None, mcp_config=None):
    source = install / "src"
    runtime = install / "runtime/bin/python"
    launcher = source / "harness/personal-agent/services/agent_bridge/src/server_engine/workswarm_launcher.py"
    from hive_patch import receipt
    expected = receipt(revision, patch)
    marker = install / ".digitalmate-runtime-ready"
    if not runtime.is_file() or not marker.is_file() or marker.read_text() != expected:
        raise RuntimeError("DigitalMate runtime is not prepared; run the catalogue prepare.py for this version first")
    if not launcher.is_file():
        raise RuntimeError("Pinned DigitalMate installation is missing its product launcher")
    for name in ("API_BASE", "API_KEY", "MODEL_NAME"):
        if not os.environ.get(name):
            raise RuntimeError("Nullius relay setting is missing: " + name)
    require_container()

    # Keep product state outside the benchmark workspace and isolated per trial.
    with tempfile.TemporaryDirectory(prefix="digitalmate-", dir=Path.home()) as temporary:
        state = Path(temporary) / "state"
        home = Path(temporary) / "home"
        home.mkdir()
        # A CI trial owns a fresh instance, including both Hive runtime processes.
        # Do not inherit another deployment's endpoints, identity or config files.
        env = {key: value for key, value in os.environ.items()
               if not key.startswith(("DIGITALMATE_", "ORBIT_", "LUNA_"))
               and key not in {"PYTHONPATH", "PYTHONHOME", "PYTHONUSERBASE", "HF_TOKEN",
                               "NULLIUS_LICENCES", "OPENROUTER_API_KEY", "OPENAI_API_KEY",
                               "ANTHROPIC_API_KEY", "MODEL_API_KEY", "GH_TOKEN", "GITHUB_TOKEN"}}
        token = uuid.uuid4().hex
        env.update(
            HOME=str(home), XDG_CONFIG_HOME=str(home / ".config"),
            XDG_CACHE_HOME=str(home / ".cache"), XDG_DATA_HOME=str(home / ".local/share"),
            PYTHONNOUSERSITE="1",
            DIGITALMATE_ACCESS_TOKEN=token,
            DIGITALMATE_CLIENT_AUTH="instance",
            DIGITALMATE_SECRET_STORE="file",
            DIGITALMATE_MEMORY_BACKEND="sqlite-offline",
            DIGITALMATE_SCHEDULE_SCAN_ENABLED="0",
            DIGITALMATE_WORKSWARM_COMMAND=json.dumps([str(runtime), str(launcher)]),
            DIGITALMATE_SEARCH_PYTHON=sys.executable,
            DIGITALMATE_WORKSWARM_TOOL_PYTHON=str(runtime),
            DIGITALMATE_IMAGE_MODEL=os.environ.get("MODEL_NAME") or "",
        )
        if mcp_config:
            env["DIGITALMATE_HIVE_SESSION_MCP"] = str(mcp_config)
        for key in ("NO_PROXY", "no_proxy"):
            env[key] = ",".join(filter(None, (env.get(key), "127.0.0.1,localhost,::1")))
        # The candidate's operator command owns binding validation and records.
        # State must not exist yet and must be disjoint from the project directory.
        subprocess.run([sys.executable, "-m", "dm_hive_tools.workspace",
                        "--state-dir", str(state), "--project-dir", str(project)],
                       env=env, stdin=subprocess.DEVNULL, stdout=sys.stderr,
                       stderr=sys.stderr, check=True)
        service = subprocess.Popen(
            [sys.executable, "-m", "server_engine.engine_cli", "serve", "--workspace", str(state),
             "--host", "127.0.0.1", "--port", str(port),
             "--hive-results", "--hive-turns", "--hive-bees", "--hive-bee-effects", "--hive-beebou-id", "beebou"],
            env=env, stdin=subprocess.DEVNULL, stdout=sys.stderr, stderr=sys.stderr,
            start_new_session=True, cwd=state,
        )
        previous = {}
        def interrupted(signum, _frame):
            raise SystemExit(128 + signum)
        for signum in (signal.SIGTERM, signal.SIGINT):
            previous[signum] = signal.signal(signum, interrupted)
        try:
            deadline = time.monotonic() + 300
            while True:
                if service.poll() is not None:
                    raise RuntimeError("DigitalMate service exited during startup; inspect agent stderr")
                try:
                    with urlopen(f"http://127.0.0.1:{port}/health/ready", timeout=2) as response:
                        if response.status == 200:
                            break
                except (URLError, TimeoutError, ConnectionError):
                    pass
                if time.monotonic() >= deadline:
                    raise RuntimeError("DigitalMate service did not become ready in 300 seconds")
                time.sleep(0.5)
            yield token
        finally:
            stop(service)
            # Preserve both runtime logs before deleting trial state.
            for name in ("workswarm", "bee-workswarm"):
                runtime_log = state / name / "process.log"
                if runtime_log.is_file():
                    from server_engine.engine_config import redact_credentials
                    with runtime_log.open("rb") as handle:
                        handle.seek(max(0, runtime_log.stat().st_size - 32768))
                        tail = handle.read().decode("utf-8", errors="replace")
                    print(redact_credentials(tail, env), file=sys.stderr)
            for signum, handler in previous.items():
                signal.signal(signum, handler)


def definition() -> dict:
    return json.loads(Path(__file__).with_name("agent.json").read_text())


def run(install: Path, prompt: str, revision: str) -> str:
    with product(install, revision, Path.cwd()) as token:
        return catalogue.submit(definition(), prompt, token,
                                source=install / "src", timeout=1800)


def session(install: Path, revision: str, port: int, *, patch=None, mcp_config=None) -> None:
    """Keep the product instance alive; Hive alone owns conversation history."""
    options = {"patch": patch, "mcp_config": mcp_config} if patch or mcp_config else {}
    with product(install, revision, Path.cwd(), port, **options) as token:
        print(json.dumps({"ready": True}), flush=True)
        for line in sys.stdin:
            request = json.loads(line)
            prompt = request.get("prompt")
            if not isinstance(prompt, str):
                raise ValueError("Session prompt must be text")
            answer = catalogue.submit(definition(), prompt, token,
                                      source=install / "src", port=port, timeout=1800)
            print(json.dumps({"answer": answer}), flush=True)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--install", required=True, type=Path)
    parser.add_argument("--revision", required=True)
    parser.add_argument("--session", action="store_true")
    parser.add_argument("--port", type=int, default=18092)
    parser.add_argument("--mcp-patch")
    parser.add_argument("--mcp-config", type=Path)
    parser.add_argument("prompt", nargs="?")
    args = parser.parse_args()
    try:
        if args.session:
            session(args.install.resolve(), args.revision, args.port, patch=args.mcp_patch, mcp_config=args.mcp_config)
        elif args.prompt is not None:
            print(run(args.install.resolve(), args.prompt, args.revision))
        else:
            parser.error("a prompt or --session is required")
        return 0
    except (RuntimeError, subprocess.SubprocessError, ValueError, OSError) as error:
        print("digitalmate-nullius: " + str(error), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
