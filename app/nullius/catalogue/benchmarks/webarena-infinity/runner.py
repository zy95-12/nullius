"""An external agent in WebArena-Infinity's own worker, using browser-use's MCP tools.

The upstream worker starts the app, seeds its browser, resets the task and runs
its verifier. Its AgentRunner is BrowserUseAgent with run replaced by a wait
for the external agent. BrowserUseServer supplies the tool schemas and actions;
this file only transports them to the agent's MCP session. Model-powered tools
and browser-session management are not offered. The worker's timeout remains
its own. EOF on stdin cancels the worker and closes its browser and server.

    runner.py UPSTREAM APP TASK PORT OUTPUT SOCKET_DIR

SOCKET_DIR/ready.json announces the browser after the task reset. A JSON line
on stdin, {given: true}, opens the task's clock; {answer: str} ends the agent's
work and lets the upstream score it.
"""
import asyncio
import json
import os
import signal
import sys
import threading
import time
from pathlib import Path

DIRECT = frozenset(("browser_navigate", "browser_click", "browser_type", "browser_get_state",
                    "browser_scroll", "browser_go_back", "browser_list_tabs", "browser_switch_tab", "browser_close_tab"))


class BrowserTools:
    """The upstream MCP server's direct tools, on the benchmark's existing session."""

    def __init__(self, server, types, log):
        self.server, self.types, self.log = server, types, log
        self.lock = asyncio.Lock()
        self.active = False
        self.steps = 0
        self.connections = set()

    async def request(self, req):
        method, params = req.get("method"), req.get("params") or {}
        if method == "initialize":
            return {"protocolVersion": "2024-11-05", "capabilities": {"tools": {}},
                    "serverInfo": {"name": "webarena-infinity", "version": "1"}}
        if method == "ping":
            return {}
        if method == "tools/list":
            reply = await self.server.server.request_handlers[self.types.ListToolsRequest](
                self.types.ListToolsRequest(method="tools/list"))
            return {"tools": [t.model_dump(mode="json", by_alias=True, exclude_none=True)
                              for t in reply.root.tools if t.name in DIRECT]}
        if method != "tools/call":
            raise ValueError(f"unknown method {method}")
        name, arguments = params.get("name"), params.get("arguments") or {}
        if name not in DIRECT:
            raise ValueError(f"no tool {name}")
        async with self.lock:
            if not self.active:
                raise RuntimeError("the task is not running")
            self.steps += 1
            try:
                text = await self.server._execute_tool(name, arguments)
                content = [{"type": "text", "text": text}]
                if name == "browser_get_state":
                    state = json.loads(text)
                    screenshot = state.pop("screenshot", None)
                    if screenshot:
                        content = [{"type": "text", "text": json.dumps(state)},
                                   {"type": "image", "data": screenshot, "mimeType": "image/png"}]
                result = {"content": content}
            except Exception as e:
                result = {"content": [{"type": "text", "text": f"{type(e).__name__}: {e}"}], "isError": True}
            with open(self.log, "a", encoding="utf-8") as f:
                f.write(json.dumps({"name": name, "arguments": arguments, "result": result}) + "\n")
            return result

    async def connection(self, reader, writer):
        self.connections.add(writer)
        try:
            while line := await reader.readline():
                req = json.loads(line)
                if "id" not in req:
                    continue
                try:
                    reply = {"result": await self.request(req)}
                except Exception as e:
                    reply = {"error": {"code": -32603, "message": f"{type(e).__name__}: {e}"}}
                writer.write((json.dumps({"jsonrpc": "2.0", "id": req["id"], **reply}) + "\n").encode())
                await writer.drain()
        except (OSError, ValueError):
            pass
        finally:
            writer.close()
            self.connections.discard(writer)

    async def close(self):
        self.active = False
        async with self.lock:                 # no action may race the verifier
            for writer in self.connections.copy():
                writer.close()


async def run(up, app, task_id, port, output, socket_dir):
    sys.path.insert(0, str(Path(up, "evaluation")))
    from agents import AgentResult, BrowserUseAgent
    from run_eval_parallel import worker
    from tasks import load_tasks
    from browser_use.mcp.server import BrowserUseServer
    import mcp.types as types

    answer = asyncio.get_running_loop().create_future()
    given = asyncio.Event()
    main = asyncio.current_task()
    loop = asyncio.get_running_loop()

    def heard(line):
        if not line:
            main.cancel()
        elif not answer.done():
            try:
                message = json.loads(line)
                if message.get("given"):
                    given.set()
                else:
                    answer.set_result(str(message["answer"]))
            except (ValueError, KeyError) as e:
                answer.set_exception(e)

    def lifeline():
        for line in sys.stdin:
            loop.call_soon_threadsafe(heard, line)
        if not loop.is_closed():
            loop.call_soon_threadsafe(heard, "")

    threading.Thread(target=lifeline, daemon=True).start()
    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, main.cancel)

    class ExternalAgent(BrowserUseAgent):
        async def run(self, task, server_url, task_dir):
            browser = BrowserUseServer()
            browser.browser_session = self._session
            tools = BrowserTools(browser, types, Path(task_dir, "calls.jsonl"))
            server = await asyncio.start_unix_server(tools.connection, path=str(Path(socket_dir, "s")))
            try:
                ready = Path(socket_dir, "ready.json")
                pending = ready.with_suffix(".tmp")
                pending.write_text(json.dumps({"prompt": f"You are interacting with a web application at {server_url}. "
                                                        f"Your task: {task}", "agent_seconds": self.timeout}))
                pending.replace(ready)
                await given.wait()
                started = time.monotonic()
                tools.active = True
                Path(socket_dir, "given").touch()
                final = await asyncio.wait_for(answer, self.timeout)
                return AgentResult(elapsed=round(time.monotonic() - started, 1), steps=tools.steps,
                                   is_done=True, final_result=final, errors=[])
            finally:
                await tools.close()
                server.close()
                await server.wait_closed()

    selected = next(t for t in load_tasks(str(Path(up, "apps", app)), "real-tasks") if t["id"] == task_id)
    queue = asyncio.Queue()
    await queue.put(selected)
    results = []
    await worker(worker_id=0, task_queue=queue, results=results, results_lock=asyncio.Lock(),
                 agent_factory=lambda **kw: ExternalAgent(None, **kw), web_app_dir=str(Path(up, "apps", app)),
                 run_dir=Path(output), env_host="127.0.0.1", port=int(port), use_vision=False, max_steps=50)
    if not results:
        raise RuntimeError("the upstream worker wrote no result")


if __name__ == "__main__":
    try:
        asyncio.run(run(*sys.argv[1:]))
    except asyncio.CancelledError:
        raise SystemExit(130)
