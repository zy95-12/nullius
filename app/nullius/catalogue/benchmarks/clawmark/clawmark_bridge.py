"""ClawMark's agent boundary and sandbox, passed through a private socket.

The upstream orchestrator still advances days, changes state and checks the
workspace. Its ``_send_to_agent`` waits here for the ACP turn's final message;
MCP commands call its own ``sandbox.exec`` and images its ``download_file`` on
that same event loop. A stage number keeps late commands out of a day the agent
has not been given yet.
Run this file as the stdio MCP server; it needs only the standard library.
"""
import asyncio
import base64
import contextlib
import json
import os
import queue
import shlex
import socket
import socketserver
import stat
import sys
import tempfile
import threading
import time
from pathlib import Path

IMAGE_BYTES = 12 * 1024 * 1024       # the computer port's READ_BYTES bound; this runner has only upstream packages
IMAGE_SIZE = "import os,stat,sys; s=os.lstat(sys.argv[1]); print(s.st_size if stat.S_ISREG(s.st_mode) else -1)"


def image_content(data):
    """An encoded image passed through without decoding or modifying its pixels."""
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        mime = "image/png"
    elif data.startswith(b"\xff\xd8\xff"):
        mime = "image/jpeg"
    elif data.startswith((b"GIF87a", b"GIF89a")):
        mime = "image/gif"
    elif data.startswith(b"RIFF") and data[8:12] == b"WEBP":
        mime = "image/webp"
    else:
        raise ValueError("read_image supports PNG, JPEG, GIF and WebP files")
    return {"type": "image", "mimeType": mime, "data": base64.b64encode(data).decode("ascii")}


def request(path, body, timeout):
    with socket.socket(socket.AF_UNIX) as conn:
        conn.settimeout(timeout)
        conn.connect(path)
        with conn.makefile("rwb") as stream:
            stream.write((json.dumps(body) + "\n").encode())
            stream.flush()
            out = json.loads(stream.readline())
    if "error" in out:
        raise RuntimeError(out["error"])
    return out


class Bridge:
    def __init__(self, path):
        self.events = queue.Queue()
        self.loop = self.pending = self.sandbox = self.given = None
        self.stage = 0
        self.over = False
        self.until = 0
        self.commands = None
        bridge = self

        class Handler(socketserver.StreamRequestHandler):
            def handle(self):
                try:
                    req = json.loads(self.rfile.readline())
                    out = bridge.dispatch(req)
                except Exception as e:
                    out = {"error": f"{type(e).__name__}: {e}"}
                with contextlib.suppress(OSError):
                    self.wfile.write((json.dumps(out) + "\n").encode())

        class Server(socketserver.ThreadingUnixStreamServer):
            daemon_threads = True

        self.server = Server(path, Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    async def send(self, sandbox, message, timeout_sec):
        """The upstream's one agent call; return its ExecResult shape."""
        from clawmark.sandbox.base import ExecResult
        self.loop = asyncio.get_running_loop()
        if self.commands is None:
            self.commands = asyncio.Lock()
        self.sandbox = sandbox
        self.stage += 1
        self.until = 0
        self.given = self.loop.create_future()
        pending = self.pending = self.loop.create_future()
        self.events.put({"message": message, "stage": self.stage})
        try:
            await self.given
            self.until = time.time() + timeout_sec
            text = await asyncio.wait_for(pending, timeout_sec)
            return ExecResult(stdout=text, stderr="", return_code=0)
        except asyncio.TimeoutError:
            return ExecResult(stdout="", stderr=f"Timeout after {timeout_sec}s", return_code=-1)
        finally:
            # Sandbox operations have their own timeouts and must finish before
            # the upstream takes a snapshot or starts the next day's checkers.
            async with self.commands:
                self.pending = None

    async def give(self, stage):
        if stage == self.stage and self.given is not None and not self.given.done():
            self.given.set_result(None)

    async def respond(self, stage, text):
        async with self.commands:
            if stage == self.stage and self.pending is not None and not self.pending.done():
                self.pending.set_result(text)

    def remaining(self, stage):
        if self.over or stage != self.stage or self.pending is None or self.pending.done():
            raise RuntimeError("this day has ended; the tool was not run")
        left = self.until - time.time()
        if left <= 0:
            raise RuntimeError("this day's time ran out; the tool was not run")
        return left

    async def execute(self, stage, command, timeout_sec):
        async with self.commands:
            left = self.remaining(stage)
            result = await self.sandbox.exec(command, timeout_sec=min(timeout_sec, left))
            return {"stdout": result.stdout, "stderr": result.stderr, "return_code": result.return_code}

    async def read_image(self, stage, path):
        async with self.commands:
            left = self.remaining(stage)
            size = await self.sandbox.exec("python3 -c " + shlex.quote(IMAGE_SIZE) + " " + shlex.quote(path),
                                           timeout_sec=min(300, left))
            if size.return_code:
                raise RuntimeError(size.stderr or "could not inspect the image")
            length = int(size.stdout.strip())
            if length < 0:
                raise ValueError("read_image requires a regular file, not a link or directory")
            if length > IMAGE_BYTES:
                raise ValueError("read_image accepts files up to 12 MiB")
            self.remaining(stage)
            # DockerSandbox.download_file shells out to docker cp without quoting
            # either path. Quote the requested path and keep our local path shell-safe.
            with tempfile.TemporaryDirectory(prefix="nullius-clawmark-image-", dir="/tmp") as tmp:
                local = Path(tmp) / "image"
                await self.sandbox.download_file(shlex.quote(path), local)
                self.remaining(stage)
                # docker cp can copy a link if the source changed after inspection.
                with os.fdopen(os.open(local, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as f:
                    if not stat.S_ISREG(os.fstat(f.fileno()).st_mode):
                        raise ValueError("read_image requires a regular file")
                    data = f.read(IMAGE_BYTES + 1)
                if len(data) > IMAGE_BYTES:
                    raise ValueError("read_image accepts files up to 12 MiB")
                return {"content": [image_content(data)], "isError": False}

    def dispatch(self, req):
        op = req.get("op")
        timeout = max(0.01, req.get("deadline", time.time() + 300) - time.time())
        if op == "next":
            if req.get("stage") and self.loop is not None and not self.loop.is_closed():
                asyncio.run_coroutine_threadsafe(self.respond(req["stage"], req.get("text", "")), self.loop).result(timeout)
            if self.over and self.events.empty():
                return {"done": True}
            return self.events.get(timeout=timeout)
        if op == "given":
            asyncio.run_coroutine_threadsafe(self.give(req.get("stage")), self.loop).result(timeout)
            return {}
        if op in ("exec", "read_image"):
            if self.loop is None or self.loop.is_closed() or self.over:
                raise RuntimeError("the task is not waiting for an agent")
            if op == "read_image":
                path = req.get("path")
                if not isinstance(path, str) or not path.startswith("/") or "\0" in path:
                    raise ValueError("path must be an absolute path in the task's container")
                return asyncio.run_coroutine_threadsafe(self.read_image(req.get("stage"), path), self.loop).result(timeout)
            command, seconds = req.get("command"), req.get("timeout_sec", 300)
            if not isinstance(command, str) or not command:
                raise ValueError("command must be a nonempty string")
            if isinstance(seconds, bool) or not isinstance(seconds, (float, int)) or not 0 < seconds <= 7200:
                raise ValueError("timeout_sec must be greater than 0 and at most 7200")
            return asyncio.run_coroutine_threadsafe(self.execute(req.get("stage"), command, seconds), self.loop).result(timeout)
        raise ValueError(f"unknown operation {op}")

    def close(self):
        self.over = True
        self.events.put({"done": True})
        self.server.shutdown()
        self.server.server_close()
        self.thread.join()


TOOLS = [{"name": "exec", "description": "Run a shell command in this task's ClawMark container. Files are in /workspace; the upstream's service skills are in /root/.openclaw/skills.",
        "inputSchema": {"type": "object", "properties": {"command": {"type": "string"},
                        "timeout_sec": {"type": "number", "description": "Command timeout in seconds (default 300)."}}, "required": ["command"]}},
         {"name": "read_image", "description": "View a PNG, JPEG, GIF or WebP image in the task's container, up to 12 MiB. Returns the original image, without resizing or conversion.",
          "inputSchema": {"type": "object", "properties": {"path": {"type": "string", "description": "Absolute image path in the task's container."}},
                          "required": ["path"], "additionalProperties": False}}]


def main():
    for line in sys.stdin:
        try:
            req = json.loads(line)
        except ValueError:
            continue
        if "id" not in req:
            continue
        reply = {"jsonrpc": "2.0", "id": req["id"]}
        method = req.get("method")
        if method == "initialize":
            reply["result"] = {"protocolVersion": "2024-11-05", "capabilities": {"tools": {}},
                               "serverInfo": {"name": "clawmark", "version": "1"}}
        elif method == "ping":
            reply["result"] = {}
        elif method == "tools/list":
            reply["result"] = {"tools": TOOLS}
        elif method == "tools/call":
            try:
                params = req.get("params") or {}
                name = params.get("name")
                if name not in ("exec", "read_image"):
                    raise ValueError("unknown tool")
                with open(os.environ["CLAWMARK_STAGE"]) as f:
                    stage = json.load(f)
                out = request(os.environ["CLAWMARK_SOCKET"], {**(params.get("arguments") or {}), "op": name, "stage": stage,
                              "deadline": time.time() + 7260}, 7260)
                result = out if name == "read_image" else {"content": [{"type": "text", "text": json.dumps(out)}], "isError": out["return_code"] != 0}
            except Exception as e:
                result = {"content": [{"type": "text", "text": str(e)}], "isError": True}
            reply["result"] = result
        else:
            reply["error"] = {"code": -32601, "message": f"unknown method {method}"}
        print(json.dumps(reply), flush=True)


if __name__ == "__main__":
    main()
