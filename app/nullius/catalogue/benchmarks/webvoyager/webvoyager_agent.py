"""An external agent at WebVoyager's model boundary, with its browser loop unchanged.

``run UPSTREAM SOCKET ...`` calls the upstream's main with a local client: its
observations go to the session, and the agent's action text goes back as the
client's reply. ``mcp`` passes those observations and actions over stdio MCP.
The upstream alone opens the browser, executes actions, bounds steps and writes
the screenshots and messages its judge reads. Model context and limits belong
to the external agent; the local client makes no model calls.
"""
import contextlib
import json
import os
import socket
import sys
import tempfile
import threading
import time
from types import SimpleNamespace


def request(at, op, **values):
    with socket.socket(socket.AF_UNIX) as conn:
        conn.connect(at)
        with conn.makefile("rwb") as stream:
            stream.write((json.dumps(dict(op=op, **values)) + "\n").encode())
            stream.flush()
            got = json.loads(stream.readline())
    if "error" in got:
        raise RuntimeError(got["error"])
    return got


class Session:
    """One upstream process, paused at its client while an agent chooses an action."""

    def __init__(self, run, argv, env, upstream, where, log):
        self.tmp = tempfile.TemporaryDirectory(prefix="nullius-webvoyager-")
        self.at = os.path.join(self.tmp.name, "s")
        self.stop = threading.Event()
        self.changed = threading.Condition()
        self.calls = threading.Lock()
        self.pending = self.messages = self.response = None
        self.error = None
        self.done = False
        self.started = False
        self.sequence = 0
        self.server = socket.socket(socket.AF_UNIX)
        try:
            self.server.bind(self.at)
            self.server.listen(8)
            self.server.settimeout(0.2)
        except OSError:
            self.server.close()
            self.tmp.cleanup()
            raise
        threading.Thread(target=self._accept, daemon=True).start()
        command = [argv[0], os.path.abspath(__file__), "run", upstream, self.at, *argv[2:]]

        def loop():
            try:
                code = run(command, where, env, float("inf"), log, stopped=self.stop)
                if code:
                    raise RuntimeError(f"run.py exited {code}: see run.log")
            except Exception as e:
                self.error = e
            finally:
                with self.changed:
                    self.done = True
                    self.changed.notify_all()

        self.thread = threading.Thread(target=loop, daemon=True)
        self.thread.start()

    def _accept(self):
        while not self.stop.is_set():
            try:
                conn, _ = self.server.accept()
            except socket.timeout:
                continue
            except OSError:
                return
            threading.Thread(target=self._call, args=(conn,), daemon=True).start()

    def _call(self, conn):
        with conn, conn.makefile("rwb") as stream:
            try:
                req = json.loads(stream.readline())
                op = req.pop("op")
                if op == "model":
                    out = self._model(req["messages"])
                elif op == "observe":
                    out = self.observe()
                elif op == "act":
                    response = req["response"]
                    if not isinstance(response, str) or not response.strip():
                        raise ValueError("response must be the upstream's Thought and Action text")
                    out = self.act(response)
                else:
                    raise ValueError(f"unknown operation {op}")
            except Exception as e:
                out = {"error": f"{type(e).__name__}: {e}"}
            with contextlib.suppress(OSError):
                stream.write((json.dumps(out) + "\n").encode())
                stream.flush()

    def _model(self, messages):
        with self.changed:
            if self.stop.is_set():
                raise RuntimeError("the task has ended")
            self.messages = messages
            self.sequence += 1
            self.pending = self.sequence
            self.response = None
            self.changed.notify_all()
            while self.pending is not None and not self.stop.is_set():
                self.changed.wait()
            if self.stop.is_set() or self.response is None:
                raise RuntimeError("the agent gave no further action")
            return {"response": self.response}

    def _wait(self, deadline=None, after=0):
        while not self.done and not self.stop.is_set() and (self.pending is None or self.sequence <= after):
            left = None if deadline is None else deadline - time.time()
            if left is not None and left <= 0:
                raise TimeoutError("WebVoyager did not reach its next observation in time")
            self.changed.wait(left)
        if self.error is not None:
            raise self.error
        if self.stop.is_set():
            raise RuntimeError("the task has ended")
        return {"messages": self.messages or [], "done": self.done}

    def observe(self, deadline=None):
        with self.changed:
            return self._wait(deadline)

    def act(self, response, deadline=None):
        with self.calls, self.changed:
            if not self.started:
                raise RuntimeError("the task has not been given to the agent yet")
            got = self._wait(deadline)
            if got["done"]:
                return got
            previous = self.sequence
            self.response, self.pending = response, None
            self.changed.notify_all()
            return self._wait(deadline, after=previous)

    def begin(self):
        with self.changed:
            self.started = True

    def finish(self, answer, deadline):
        """Keep formatted actions, wrap plain answers as ANSWER, and end the upstream client."""
        got = self.observe(deadline)
        if not got["done"]:
            response = answer if "Thought:" in answer and "Action:" in answer else "Thought: Finished.\nAction: ANSWER; " + answer
            got = self.act(response if answer else None, deadline)
        if not got["done"]:
            # A malformed or non-final reply may have requested another step.
            # No agent remains to answer it: let the upstream record its failure.
            got = self.act(None, deadline)
        if not got["done"]:
            raise RuntimeError("WebVoyager did not finish writing its evidence")
        return got

    def close(self):
        self.stop.set()
        with self.changed:
            self.changed.notify_all()
        self.server.close()
        self.thread.join(timeout=35)
        self.tmp.cleanup()


def run(upstream, at, args):
    sys.path.insert(0, upstream)
    import run as upstream_run

    class Client:
        def __init__(self, **_):
            self.chat = self.completions = self

        def create(self, messages, **_):
            got = request(at, "model", messages=messages)
            return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=got["response"]))],
                                   usage=SimpleNamespace(prompt_tokens=0, completion_tokens=0))

    upstream_run.OpenAI = Client
    sys.argv = [os.path.join(upstream, "run.py"), *args]
    upstream_run.main()


TOOLS = [
    {"name": "observe", "description": "Read WebVoyager's current browser observation and its instructions.",
     "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False}},
    {"name": "act", "description": "Send one reply in WebVoyager's Thought and Action format; its own browser loop executes it and returns the next observation.",
     "inputSchema": {"type": "object", "properties": {"response": {"type": "string"}}, "required": ["response"], "additionalProperties": False}},
]


def content(got):
    """The upstream's text and embedded screenshots, in MCP's content format."""
    if got["done"]:
        return [{"type": "text", "text": "The upstream's task has ended; no further actions are accepted."}]
    out = []
    for message in got["messages"]:
        blocks = message["content"]
        if isinstance(blocks, str):
            blocks = [{"type": "text", "text": blocks}]
        out.append({"type": "text", "text": message["role"] + ":"})
        for block in blocks:
            if block["type"] == "text":
                out.append({"type": "text", "text": block["text"]})
            elif block["type"] == "image_url":
                header, data = block["image_url"]["url"].split(",", 1)
                if not header.startswith("data:image/") or not header.endswith(";base64"):
                    raise ValueError("the upstream's screenshot is not an embedded image")
                out.append({"type": "image", "mimeType": header[5:-7], "data": data})
    out.append({"type": "text", "text": "Continue the browser task by sending your next complete Thought and Action reply "
                "in act's response argument. Keep using act with the returned observations until you submit ANSWER and the task ends."})
    return out


def mcp(at):
    for line in sys.stdin:
        req = json.loads(line)
        if "id" not in req:
            continue
        reply = {"jsonrpc": "2.0", "id": req["id"]}
        try:
            method, params = req["method"], req.get("params") or {}
            if method == "initialize":
                result = {"protocolVersion": "2024-11-05", "capabilities": {"tools": {}},
                          "serverInfo": {"name": "webvoyager", "version": "1"}}
            elif method == "ping":
                result = {}
            elif method == "tools/list":
                result = {"tools": TOOLS}
            elif method == "tools/call":
                try:
                    if params.get("name") not in ("observe", "act"):
                        raise ValueError("unknown WebVoyager tool")
                    got = request(at, params["name"], **(params.get("arguments") or {}))
                    result = {"content": content(got), "isError": False}
                except Exception as e:
                    result = {"content": [{"type": "text", "text": str(e)}], "isError": True}
            else:
                raise ValueError(f"unknown method {method}")
            reply["result"] = result
        except Exception as e:
            reply["error"] = {"code": -32601, "message": str(e)}
        print(json.dumps(reply), flush=True)


if __name__ == "__main__":
    if sys.argv[1] == "run":
        run(sys.argv[2], sys.argv[3], sys.argv[4:])
    else:
        mcp(os.environ["WEBVOYAGER_AT"])
