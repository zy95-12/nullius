"""One unit's OpenClaw gateway, native MCP registry, and upstream ACP bridge.

OpenClaw's bridge refuses session MCP injection. Before forwarding session/new,
write its servers through the vendor's config CLI into this unit's private
gateway. OpenClaw itself discovers and executes those tools. All other ACP
messages and the vendor's stdout pass through unchanged. A process owns one
session configuration; changing its servers requires a fresh process.

``--cli --mcp FILE [--resume] -- PROMPT`` runs the vendor's own CLI instead,
``openclaw agent --local``: one prompt, FILE's servers
(``{"mcpServers": {name: {command, args, env}}}``) in the same registry, and
``--resume`` the session of the run before, whose id is kept beside FILE. Its
plain output mixes diagnostics into stdout; ``--json`` keeps them on stderr, and
the reply's payloads are printed as the plain output prints them.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import secrets
import signal
import socket
import subprocess
import sys
import threading
import time
import urllib.request
import uuid


def stop(child: subprocess.Popen) -> None:
    try:
        os.killpg(child.pid, signal.SIGTERM)
    except ProcessLookupError:
        child.wait()
        return
    try:
        child.wait(timeout=10)
    except subprocess.TimeoutExpired:
        pass
    try:
        os.killpg(child.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass
    child.wait()


def native_mcp_servers(params: dict) -> dict:
    """ACP's stdio server descriptors in OpenClaw's documented registry shape."""
    servers = {}
    for server in params.get("mcpServers") or []:
        if not server.get("command") or server.get("type", "stdio") != "stdio":
            raise ValueError("this import accepts stdio MCP servers only")
        name = server["name"]
        if name in servers:
            raise ValueError("duplicate MCP server name")
        servers[name] = {
            "command": server["command"],
            "args": server.get("args") or [],
            "env": {item["name"]: item["value"] for item in server.get("env") or []},
            "cwd": params["cwd"],
        }
    return servers


def file_mcp_servers(path: str) -> dict:
    """The CLI's MCP file, read as ACP's session/new gives the same servers."""
    with open(path) as f:
        servers = json.load(f).get("mcpServers") or {}
    return native_mcp_servers({"cwd": os.getcwd(), "mcpServers": [
        dict(server, name=name, env=[{"name": k, "value": v} for k, v in (server.get("env") or {}).items()])
        for name, server in servers.items()]})


def cli_reply(out: bytes, code: int) -> tuple[str, int]:
    """The text and exit status of one ``agent --local --json`` run.

    Its stdout holds the run's result, its payloads printed as its plain output
    prints them, then, when something failed after it, an error envelope. A
    failure after a completed run (a plugin's cleanup missing its deadline,
    whose exit status is 1) leaves the turn completed; anything else keeps the
    vendor's status."""
    text, decoder, docs, at = out.decode("utf-8", "replace"), json.JSONDecoder(), [], 0
    while (at := text.find("{", at)) >= 0:
        try:
            doc, at = decoder.raw_decode(text, at)
            docs.append(doc)
        except ValueError:
            at += 1
    run = next((d for d in docs if isinstance(d, dict) and "payloads" in d), {})
    payloads = [p for p in run.get("payloads") or [] if isinstance(p, dict)]
    meta = run.get("meta") or {}
    completed = ((meta.get("completion") or {}).get("stopReason") == "stop" and not meta.get("aborted")
                 and not meta.get("error") and not any(p.get("isError") for p in payloads))
    failed_after = bool(docs) and docs[-1] is not run and isinstance(docs[-1], dict) and docs[-1].get("ok") is False
    reply = "\n".join(p["text"].rstrip() for p in payloads if p.get("text"))
    return reply, 0 if code == 1 and completed and failed_after else code


def wait_ready(port: int, gateway: subprocess.Popen, seconds: float) -> None:
    """Until the gateway's ``/readyz`` says ready. Its port opens well before it serves
    sessions.create, and the bridge's 30 s request timeout must not cover that start-up."""
    deadline = time.monotonic() + seconds
    while True:
        if gateway.poll() is not None:
            raise RuntimeError("OpenClaw gateway exited before it was ready")
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/readyz", timeout=2) as r:
                if json.load(r).get("ready") is True:
                    return
        except (OSError, ValueError):
            pass
        if time.monotonic() >= deadline:
            raise RuntimeError(f"OpenClaw gateway was not ready within {seconds} seconds")
        time.sleep(0.5)


def forward_requests(src, dst, command: list[str], env: dict, ready=None) -> None:
    """Register the session's tools before the native bridge opens its session.

The vendor CLI routes config writes through the running gateway and waits for
hot application. A rejected or timed-out write never becomes an empty-server
session. The private gateway is never shared between benchmark units.
``ready``, called once, holds every message after ``initialize`` (the bridge's
own answer) until the gateway serves them.
"""
    configured = None
    for line in iter(src.readline, b""):
        try:
            message = json.loads(line)
        except ValueError:
            message = None
        if ready is not None and not (isinstance(message, dict) and message.get("method") == "initialize"):
            ready()
            ready = None
        if isinstance(message, dict) and message.get("method") == "session/new":
            params = message["params"]
            servers = native_mcp_servers(params)
            if configured is not None and servers != configured:
                raise ValueError("different session MCP servers require a fresh OpenClaw process")
            if configured is None and servers:
                result = subprocess.run(
                    command + ["config", "patch", "--stdin", "--replace-path", "mcp.servers"],
                    input=json.dumps({"mcp": {"servers": servers}}).encode(),
                    stdout=sys.stderr, stderr=sys.stderr, env=env, timeout=120,
                )
                if result.returncode:
                    raise RuntimeError("OpenClaw could not register the session's MCP servers")
                print(f"[nullius openclaw] registered {len(servers)} native MCP server(s)",
                      file=sys.stderr, flush=True)
            configured = servers
            params["mcpServers"] = []
            line = (json.dumps(message) + "\n").encode()
        dst.write(line)
        dst.flush()


def main() -> int:
    install = Path(sys.argv[1])
    command = [str(install / "node_modules/node/bin/node"),
               str(install / "node_modules/openclaw/openclaw.mjs")]
    state = Path(os.environ["OPENCLAW_STATE_DIR"])
    state.mkdir(parents=True, exist_ok=True)
    # OpenClaw requires private home/state ancestors for its temporary files.
    Path.home().chmod(0o700)
    state.chmod(0o700)
    model = os.environ["NULLIUS_MODEL"]
    defaults = {"workspace": str(Path.cwd()), "model": {"primary": "nullius/" + model}}
    reasoning = os.environ.get("NULLIUS_REASONING", "default")
    # Image input, as Pi's models.json declares: a model without it gets every image a tool returns replaced by
    # "(tool image omitted: model does not support images)".
    model_info = {"id": model, "name": model, "input": ["text", "image"]}
    if reasoning != "default":
        defaults["thinkingDefault"] = reasoning
        if reasoning not in ("off", "adaptive", "ultra"):
            model_info["reasoning"] = True
        if reasoning in ("xhigh", "max"):
            model_info["compat"] = {"supportedReasoningEfforts": [reasoning]}
    # These are the upstream's documented custom-provider and workspace keys.
    config = {
        "agents": {"defaults": defaults},
        "models": {"providers": {"nullius": {
            "baseUrl": os.environ["NULLIUS_BASE_URL"],
            "apiKey": os.environ["NULLIUS_KEY"],
            "api": "openai-completions",
            "models": [model_info],
        }}},
        "gateway": {"mode": "local", "bind": "loopback", "auth": {"mode": "token"}},
        # OpenClaw's own computer tool drives a paired device (a node host), which a run never has; a desktop
        # comes as the computer port's MCP server.
        "tools": {"deny": ["computer"]},
    }
    if os.environ.get("NULLIUS_WEB_TOOLS") == "off":
        config["tools"]["deny"] += ["web_search", "web_fetch"]
    cli = sys.argv[2:3] == ["--cli"]
    if cli:
        flags, prompt = sys.argv[3:sys.argv.index("--")], sys.argv[sys.argv.index("--") + 1]
        mcp_file = flags[flags.index("--mcp") + 1]
        servers = file_mcp_servers(mcp_file)
        if servers:
            config["mcp"] = {"servers": servers}
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    config["gateway"]["port"] = port
    config_path = Path(os.environ["OPENCLAW_CONFIG_PATH"])
    config_path.write_text(json.dumps(config))
    config_path.chmod(0o600)
    if cli:
        # The vendor CLI owns its one-shot agent loop; a later prompt goes to the
        # same session by OpenClaw's own --session-id.
        named = Path(mcp_file).with_name("openclaw-session")
        if "--resume" not in flags:
            named.write_text(str(uuid.uuid4()))
        done = subprocess.run(command + ["agent", "--local", "--agent", "main", "--session-id",
                                         named.read_text(), "--json", "--message", prompt],
                              stdin=subprocess.DEVNULL, stdout=subprocess.PIPE)
        sys.stderr.buffer.write(done.stdout)
        reply, code = cli_reply(done.stdout, done.returncode)
        sys.stdout.buffer.write(reply.encode())
        return code
    env = dict(os.environ, OPENCLAW_GATEWAY_TOKEN=secrets.token_hex(24))
    token_file = state / "gateway.token"
    token_file.write_text(env["OPENCLAW_GATEWAY_TOKEN"])
    token_file.chmod(0o600)
    gateway = subprocess.Popen(command + ["gateway", "run", "--port", str(port)],
                               stdin=subprocess.DEVNULL, stdout=sys.stderr,
                               stderr=sys.stderr, env=env, start_new_session=True)
    bridge = None

    def interrupted(signum, _frame):
        raise SystemExit(128 + signum)

    previous = {sig: signal.signal(sig, interrupted) for sig in (signal.SIGTERM, signal.SIGINT)}
    try:
        deadline = time.monotonic() + 120
        while True:
            if gateway.poll() is not None:
                raise RuntimeError("OpenClaw gateway exited before accepting connections")
            try:
                with socket.create_connection(("127.0.0.1", port), timeout=1):
                    break
            except OSError:
                if time.monotonic() >= deadline:
                    raise RuntimeError("OpenClaw gateway did not start within 120 seconds")
                time.sleep(0.25)
        # The upstream bridge still owns sessions, prompts, and all tool events. It answers initialize
        # once connected; the wait for the rest falls in session/new's own time (ACP gives it 180 s),
        # since the gateway took up to two minutes to be ready on a busy machine.
        bridge = subprocess.Popen(command + ["acp", "--url", f"ws://127.0.0.1:{port}",
                                             "--token-file", str(token_file)],
                                  stdin=subprocess.PIPE, env=env, start_new_session=True)
        failures = []

        def feed():
            try:
                forward_requests(sys.stdin.buffer, bridge.stdin, command, env,
                                 ready=lambda: wait_ready(port, gateway, 150))
            except BrokenPipeError:
                pass
            except Exception as exc:
                failures.append(type(exc).__name__)
                print(f"[nullius openclaw] session setup failed: {exc}", file=sys.stderr, flush=True)
                stop(bridge)
            finally:
                try:
                    bridge.stdin.close()
                except OSError:
                    pass

        threading.Thread(target=feed, daemon=True).start()
        code = bridge.wait()
        return code if code else int(bool(failures))
    finally:
        if bridge is not None:
            stop(bridge)
        stop(gateway)
        for sig, handler in previous.items():
            signal.signal(sig, handler)


if __name__ == "__main__":
    raise SystemExit(main())
