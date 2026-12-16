"""One task by ClawMark's own CLI, in a process the driver can stop.

    runner.py COMPOSE_FILE [--nop | --agent] clawmark's arguments

--nop: the null control, the upstream's orchestrator with an agent that does
nothing. --agent passes each stage to an external agent through the bridge;
its tools call the upstream sandbox. The unit's relay listens on this machine's loopback: a forwarder on
the Docker bridge's gateway makes it host.docker.internal for OpenClaw's
container. Once stdin closes, the task is interrupted, so the upstream's own
cleanup runs; what is left of its containers is then removed."""
import os
import signal
import socket
import subprocess
import sys
import threading
from urllib.parse import urlsplit, urlunsplit

CLEANUP_SECONDS = 120


def _pump(a, b):
    try:
        while data := a.recv(65536):
            b.sendall(data)
        b.shutdown(socket.SHUT_WR)
    except OSError:
        for s in (a, b):
            try:
                s.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass


def _accept(server, target):
    while True:
        a, _ = server.accept()
        try:
            b = socket.create_connection(target)
        except OSError:
            a.close()
            continue
        pumps = [threading.Thread(target=_pump, args=x, daemon=True) for x in ((a, b), (b, a))]
        for t in pumps:
            t.start()
        threading.Thread(target=lambda ts, ss: ([t.join() for t in ts], [s.close() for s in ss]),
                         args=(pumps, (a, b)), daemon=True).start()


def _reachable(url):
    """``url`` as a container reaches it."""
    u = urlsplit(url)
    if u.hostname not in ("127.0.0.1", "localhost"):
        return url
    port = u.port
    gateway = subprocess.run(["docker", "network", "inspect", "bridge", "-f", "{{(index .IPAM.Config 0).Gateway}}"],
                             capture_output=True, text=True).stdout.strip()
    try:
        server = socket.create_server((gateway, 0)) if gateway else None
    except OSError:                       # Docker Desktop: the name reaches this machine's loopback itself
        server = None
    if server:
        port = server.getsockname()[1]
        threading.Thread(target=_accept, args=(server, (u.hostname, u.port)), daemon=True).start()
    return urlunsplit((u.scheme, f"host.docker.internal:{port}", u.path, u.query, u.fragment))


def _remove(compose):
    """The containers and networks of the compose project whose file is this unit's."""
    ids = subprocess.run(["docker", "ps", "-aq", "--filter", "label=com.docker.compose.project.config_files=" + compose],
                         capture_output=True, text=True).stdout.split()
    if not ids:
        return
    projects = set(subprocess.run(["docker", "inspect", "-f", '{{index .Config.Labels "com.docker.compose.project"}}', *ids],
                                  capture_output=True, text=True).stdout.split())
    subprocess.run(["docker", "rm", "-f", "-v", *ids], capture_output=True)
    for p in projects:
        nets = subprocess.run(["docker", "network", "ls", "-q", "--filter", "label=com.docker.compose.project=" + p],
                              capture_output=True, text=True).stdout.split()
        if nets:
            subprocess.run(["docker", "network", "rm", *nets], capture_output=True)


def _watch(compose):
    while os.read(0, 4096):
        pass
    os.kill(os.getpid(), signal.SIGINT)
    threading.Event().wait(CLEANUP_SECONDS)
    _remove(compose)
    os._exit(1)


def main():
    compose, args = sys.argv[1], sys.argv[2:]
    threading.Thread(target=_watch, args=(compose,), daemon=True).start()
    from clawmark import main as cli
    bridge = None
    if args[:1] == ["--nop"]:
        args = args[1:]
        from clawmark.sandbox.base import ExecResult

        class NoAgent(cli.Orchestrator):
            async def _send_to_agent(self, **_):
                return ExecResult(stdout="", stderr="", return_code=0)

        cli.Orchestrator = NoAgent
    elif args[:1] == ["--agent"]:
        args = args[1:]
        from clawmark_bridge import Bridge
        bridge = Bridge(os.environ["CLAWMARK_SOCKET"])

        class ExternalAgent(cli.Orchestrator):
            async def _send_to_agent(self, *, message, timeout_sec):
                return await bridge.send(self.sandbox, message, timeout_sec)

        cli.Orchestrator = ExternalAgent
    else:
        os.environ["ANTHROPIC_API_BASE"] = _reachable(os.environ["ANTHROPIC_API_BASE"])
    sys.argv = ["clawmark", *args]
    try:
        cli.main()
    except KeyboardInterrupt:
        sys.exit(130)
    finally:
        if bridge is not None:
            bridge.close()
        _remove(compose)


if __name__ == "__main__":
    main()
