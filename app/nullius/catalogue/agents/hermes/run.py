"""Run Hermes in a private unit home and stop its detached gateway on exit.

The native gateway refuses group-writable homes. Shutdown is requested through
its profile-scoped API and checked for remaining owned gateways. A hard kill
can interrupt cleanup; Nullius allows only three seconds after ACP stdin closes.
The private browser libraries apply only to Ubuntu 24.04 x86_64 containers.
Local launches keep host libraries. Neither stdout nor ACP traffic is interpreted.
Its CLI comes with ``--mcp FILE`` first: the session's MCP servers, which the ACP
adapter registers per session, go into config.yaml's ``mcp_servers``, where the
CLI reads them.
"""
import contextlib
import json
import os
import platform
import signal
import subprocess
import sys

# The extracted Ubuntu libraries must not replace a different host's libraries.
prefix = os.environ.get("NULLIUS_HERMES_BROWSER_LIBS")
if prefix and platform.machine() == "x86_64" and (
    os.path.isfile("/.dockerenv") or os.path.isfile("/run/.containerenv")
):
    try:
        release = platform.freedesktop_os_release()
    except OSError:
        release = {}
    if release.get("ID") == "ubuntu" and release.get("VERSION_ID") == "24.04":
        os.environ.update(
            LD_LIBRARY_PATH=os.path.join(prefix, "usr/lib/x86_64-linux-gnu"),
            FONTCONFIG_SYSROOT=prefix,
            FONTCONFIG_PATH=os.path.join(prefix, "etc/fonts"),
            FONTCONFIG_FILE=os.path.join(prefix, "etc/fonts/fonts.conf"),
        )

home = os.environ["HERMES_HOME"]
os.makedirs(home, mode=0o700, exist_ok=True)
os.chmod(home, 0o700)
if os.getuid() == 0 and os.stat(home).st_uid != 0:
    # A task's own image runs the agent as root in a home written as this machine's user, and the gateway
    # refuses a home it does not own (unsafe_control_path). The box gives its folders back at the unit's end.
    for top, dirs, files in os.walk(home):
        for path in [top, *(os.path.join(top, name) for name in dirs + files)]:
            os.lchown(path, 0, 0)
argv = sys.argv[1:]
if argv[:1] == ["--mcp"]:
    with open(argv[1]) as f:
        servers = json.load(f).get("mcpServers") or {}
    if servers:
        import hermes_yaml
        with open(os.path.join(home, "config.yaml")) as f:
            config = hermes_yaml.safe_load(f) or {}
        config["mcp_servers"] = servers
        with open(os.path.join(home, "config.yaml"), "w") as f:
            hermes_yaml.safe_dump(config, f, width=hermes_yaml.ROUNDTRIP_YAML_WIDTH)
    argv = argv[2:]
os.chmod(os.path.join(home, "config.yaml"), 0o600)
with contextlib.redirect_stdout(sys.stderr):
    from hermes_cli.gateway import find_gateway_pids, stop_profile_gateway

child = None


def stop_gateway():
    with contextlib.redirect_stdout(sys.stderr):
        stop_profile_gateway()
        remaining = find_gateway_pids()
    if remaining:
        raise RuntimeError(f"Hermes gateway still running for {home}: {remaining}")


def terminated(signum, _frame):
    signal.signal(signum, signal.SIG_IGN)
    raise SystemExit(128 + signum)


signal.signal(signal.SIGTERM, terminated)
signal.signal(signal.SIGINT, terminated)
try:
    stop_gateway()
    child = subprocess.Popen(argv)
    code = child.wait()
finally:
    if child is not None and child.poll() is None:
        child.terminate()
        try:
            child.wait(timeout=2)
        except subprocess.TimeoutExpired:
            child.kill()
            child.wait()
    stop_gateway()
raise SystemExit(code)
