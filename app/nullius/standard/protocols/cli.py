"""An agent through its own CLI, with the calls a run makes of an ACP client (``acp.Client``).

Each prompt is one run of the agent's command, which the run builds and starts (``run``): its
``start.command`` for a session's first prompt, its ``start.resume`` for each later one, the prompt
in ``{prompt}``. What it prints on stdout is its answer; stderr goes to its log. A session's MCP
servers are a JSON file, ``{mcp}``, written when the session begins: ``mcpServers``, each server's
``command``, ``args`` and ``env``, the shape Claude Code's ``--mcp-config`` reads. An agent that
reads another takes them through glue of its own, in its definition's folder.

A prompt past its time ends as an ACP turn does (``acp.Timeout``, the events so far on it), and an
exit other than 0 is ``acp.AgentFailed``, with the end of its log, its stdout then added to it. Nothing runs between two prompts: the session is what the
agent keeps in its own home.
"""
from __future__ import annotations

import json
import os
import subprocess
import time
from typing import Callable, List, Optional

from nullius.standard.protocols import acp


class Client:
    def __init__(self, run: Callable[..., subprocess.CompletedProcess], mcp_file: str, log: str, stopped=None):
        """``run(which, prompt, timeout, stopped)``: one run of the agent's ``start.<which>``
        (``command`` or ``resume``) given ``prompt``; ``subprocess.TimeoutExpired`` past ``timeout``,
        ``CancelledError`` once ``stopped`` is set."""
        self.run, self.mcp_file, self.log, self.stopped = run, mcp_file, log, stopped
        self.events: List[dict] = []
        self.sessions = 0
        self.turns = 0

    def start(self) -> "Client":
        return self

    def new_session(self, cwd: str, mcp: Optional[List[dict]] = None) -> str:
        servers = {s["name"]: {"command": s["command"], "args": list(s.get("args") or []), "env": dict(s.get("env") or {})}
                   for s in mcp or []}
        os.makedirs(os.path.dirname(self.mcp_file), exist_ok=True)
        with open(self.mcp_file, "w") as f:
            json.dump({"mcpServers": servers}, f)
        self.sessions += 1
        self.turns = 0
        return f"cli-{self.sessions}"

    def prompt(self, sid: str, text: str, timeout: float = 600) -> acp.Turn:
        start, t0 = len(self.events), time.time()
        self.events.append({"t": t0, "update": {"sessionUpdate": "user_message_chunk", "content": {"type": "text", "text": text}}})
        which = "resume" if self.turns else "command"
        self.turns += 1
        try:
            p = self.run(which, text, timeout, self.stopped)
        except subprocess.TimeoutExpired:
            raise acp.Timeout(f"the turn did not end in {int(timeout)} s", self.events[start:])
        if p.returncode != 0:
            if (p.stdout or "").strip():          # where some agents print their error (Hermes): kept in its log
                with open(self.log, "a") as f:
                    f.write(p.stdout.rstrip("\n") + "\n")
            raise acp.AgentFailed(f"exit {p.returncode}" + (f" ({self.tail()})" if self.tail() else ""))
        out = p.stdout or ""
        self.events.append({"t": time.time(), "update": {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": out}}})
        return acp.Turn(text=out.strip(), stop="end_turn", events=self.events[start:], started=t0, ended=time.time())

    def tail(self) -> str:
        try:
            with open(self.log, errors="replace") as f:
                return " | ".join(line.strip() for line in f.readlines()[-3:] if line.strip())
        except OSError:
            return ""

    def close(self):
        pass
