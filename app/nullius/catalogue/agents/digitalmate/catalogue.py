"""How a catalogue trial gets its turn answered, in the product's own client.

DigitalMate ships the Hive client (``server.hive_client``, release_v0.1.13); the catalogue
no longer keeps one of its own. Two things a product must not know live here:

* which protocol binding a definition asks for (``BINDINGS``);
* that a turn which stops to ask the user a question is a *finished* turn in a benchmark,
  not a failed trial. A conversational benchmark's user can answer it; a single-turn one
  scores the question as a wrong answer -- either beats a crashed run.

Everything else belongs to the product: request ids, deadlines, the poll loop, which
frames may carry an answer, and which status values mean what.
"""
from __future__ import annotations

import sys
import time
import uuid
from pathlib import Path

#: agent.json's ``hive.protocol`` -> (module, binding, its poll method, its waiting status).
#: The two names come from the binding's own module: they are module-level there, because
#: the binding is the only thing entitled to spell a method name or a status value.
BINDINGS = {
    # release_v0.1.13's private Hive RPC over /digitalmate/ws.
    "legacy": ("server.hive_client.legacy", "LegacyHive", "POLL_METHOD", "WAITING_USER"),
}


def _install(source: Path) -> None:
    """Make the prepared install's product package importable.

    Checked before anything is imported from it: an install that predates
    ``server.hive_client`` would otherwise fail later, on a missing attribute, in a place
    that says nothing about which install was wrong.
    """
    if not (source / "server" / "hive_client").is_dir():
        raise RuntimeError("The prepared DigitalMate install has no server.hive_client; "
                           "it predates the client this catalogue relies on")
    if str(source) not in sys.path:
        sys.path.insert(0, str(source))


def binding(definition: dict, source: Path):
    """``(dialect, poll method, waiting statuses)`` for the definition's protocol."""
    name = (definition.get("hive") or {}).get("protocol", "legacy")
    if name not in BINDINGS:
        raise RuntimeError("Unknown Hive protocol in agent.json: " + str(name))
    _install(source)
    module_name, attribute, poll, waiting = BINDINGS[name]
    module = __import__(module_name, fromlist=[attribute, poll, waiting])
    return getattr(module, attribute)(), getattr(module, poll), getattr(module, waiting)


class Asking:
    """A binding whose turn can end with the user's question as its answer.

    ``poll`` is the only method replaced, and it is replaced *whole* rather than wrapped
    around the binding's own: the reply carrying the question is the one the binding would
    raise on, so its poll must not run at all for that reply. The two protocol names it
    needs still come from the binding's module, so a new protocol adds a ``BINDINGS`` row
    and nothing else.
    """

    def __init__(self, inner, poll_method: str, waiting):
        self.inner, self.poll_method, self.waiting = inner, poll_method, waiting
        self.name = inner.name
        self.answered: set[int] = set()

    def __getattr__(self, attribute):
        return getattr(self.inner, attribute)

    def poll(self, rpc, turn, task) -> None:
        reply = rpc.call(self.poll_method, task_ref=task)
        if reply.get("status") in self.waiting:
            interaction = reply.get("interaction")
            question = interaction.get("question") if isinstance(interaction, dict) else None
            if isinstance(question, str) and question.strip():
                # ``offer`` keeps the answer with the greatest ordering key and never takes
                # empty text, so a question only lands when the turn has no answer yet.
                turn.offer(question, turn.answer_key + 1 if turn.answer_key is not None else 0)
                self.answered.add(id(turn))
                # The product raises here, and its caller then stops the turn's Bees.
                # Ending on the question keeps that courtesy: a Bee still waiting for an
                # answer nobody will send holds the trial's container open.
                self.inner.stop(rpc, task)
                return
            raise RuntimeError("DigitalMate Bee task requires user input")
        self.inner.poll(rpc, turn, task)

    def ready(self, turn) -> bool:
        return id(turn) in self.answered or self.inner.ready(turn)


def submit(definition: dict, prompt: str, token: str, *, source: Path, port: int = 18092,
           timeout: float = 600) -> str:
    """Submit one turn through the product client and return its answer.

    The product's ``submit_task`` is not reused because it builds its own ``Rpc``, and the
    one seam a benchmark needs -- ending the turn on a question -- is a poll decision.
    """
    _install(source)
    from server.hive_client import transport

    inner, poll_method, waiting = binding(definition, source)
    dialect = Asking(inner, poll_method, waiting)
    deadline = time.monotonic() + timeout
    turn = transport.Turn(uuid.uuid4().hex, prompt)
    try:
        with transport.connect(dialect.connect_url("127.0.0.1", port),
                               additional_headers={"Authorization": "Bearer " + token},
                               open_timeout=min(30, timeout), close_timeout=5,
                               max_size=32 * 1024 * 1024, proxy=None) as socket:
            rpc = transport.Rpc(socket, deadline, dialect)
            rpc.turn = turn
            try:
                dialect.subscribe(rpc, turn)
                receipt = dialect.submit(rpc, turn)
                dialect.expect_receipt(turn, receipt)
                return transport.await_answer(rpc, turn)
            except BaseException:
                transport.stop_tasks(rpc, turn)
                raise
    except transport.WebSocketException as error:
        raise RuntimeError("DigitalMate Gateway connection failed") from error
