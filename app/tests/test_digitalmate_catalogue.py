"""Exercise the catalogue's seam onto DigitalMate's own Hive client.

The catalogue no longer carries a Hive client: ``server.hive_client`` ships with the
product, and this adapter exists only to name the protocol and to let a Bee's question
end the turn. So these tests run against that client's real, scripted peer -- a stand-in
would prove nothing about the code actually being depended on.

The peer below is DigitalMate's own test fixture, copied with its scenario constructor
intact: same frames, same order, same filler pushes between replies.
"""
from collections import deque
import json
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import MagicMock, patch

HERE = Path(__file__).resolve().parent
ADAPTER = HERE.parents[0] / "nullius/catalogue/agents/digitalmate"
sys.path.insert(0, str(ADAPTER))


def stub_websockets():
    """The backend suite has no websockets; every test here patches the socket."""
    try:
        import websockets  # noqa: F401
    except ImportError:
        import types
        exceptions = types.ModuleType("websockets.exceptions")
        exceptions.WebSocketException = type("WebSocketException", (Exception,), {})
        client = types.ModuleType("websockets.sync.client")
        client.connect = None
        sys.modules.update({"websockets": types.ModuleType("websockets"),
                            "websockets.exceptions": exceptions,
                            "websockets.sync": types.ModuleType("websockets.sync"),
                            "websockets.sync.client": client})


stub_websockets()
import catalogue  # noqa: E402

# The client these tests exercise ships with the product, not with the catalogue, so a run
# only has it when a prepared install is named. Skipping says so; a stand-in would test
# this file against itself and prove nothing about the client it now depends on.
if os.environ.get("DIGITALMATE_SOURCE"):
    sys.path.insert(0, os.environ["DIGITALMATE_SOURCE"])
try:
    from server.hive_client import transport
except ImportError:                                     # pragma: no cover - environment
    transport = None


requires_client = unittest.skipIf(
    transport is None,
    "needs DigitalMate's prepared install: set DIGITALMATE_SOURCE to its src directory")


def terminal(ref, *, state=None):
    result = {"event": "digitalmate.task.text", "task_id": ref, "execution_id": "run-" + ref,
              "event_id": "result-" + ref, "committed_message_id": "result-" + ref,
              "version": 1, "final": True, "text": "Worker text, not the product's final answer"}
    if state:
        result.update(state=state, text="")
    return result


def report(ref, *, seq=2, children=(), text="  FINAL ANSWER: Sao Paulo\n"):
    return {"event": "hive.beebou.reply", "event_id": "report-" + ref, "final": True,
            "trigger": "bee_done", "task_ref": ref, "source_seq": seq, "outcome": "committed",
            "task_refs": list(children), "text": text}


class Socket:
    """A scripted product peer: Hive Home's frames, pushes interleaved with RPCs."""

    def __init__(self, *, tasks=(), status="committed", answer="FINAL ANSWER: 42", before=(),
                 polls=None, waiting=(), questions=None, receipt=True):
        self.tasks, self.status, self.answer = list(tasks), status, answer
        self.before, self.polls = list(before), polls or {}
        self.waiting, self.questions, self.receipt = set(waiting), dict(questions or {}), receipt
        self.frames, self.inbox = [], deque()
        self.now = 0.0

    def send(self, text):
        frame = json.loads(text)
        self.frames.append(frame)
        method, params = frame["method"], frame["params"]
        response = {"id": frame["id"], "ok": True}
        events = []
        if method == "digitalmate.request" and params["action"] == "room.home":
            response["result"] = {"room_id": "home-1"}
        elif method == "digitalmate.request" and params["action"] == "room.message":
            response["result"] = {"snapshot": {}, "hive_reply": {
                "status": self.status, "message_id": params["submission_id"],
                "answer": self.answer, "task_refs": self.tasks}}
            if not self.receipt:
                response["result"].pop("hive_reply")
            events = [dict(event) for event in self.before]
            for event in events:
                if event.get("trigger") == "user":
                    event["source_message_id"] = params["submission_id"]
        elif method == "hive.result.get":
            ref = params["task_ref"]
            pending = self.polls.get(ref, deque())
            events = pending.popleft() if pending else []
            response["result"] = {
                "status": "waiting_user" if ref in self.waiting else
                          "available" if any(e.get("event") == "digitalmate.task.text" for e in events)
                          else "pending", "task_ref": ref}
            if ref in self.waiting and ref in self.questions:
                # A real waiting reply carries the question it is waiting on.
                response["result"]["interaction"] = {"question": self.questions[ref]}
        elif method == "hive.bee.stop":
            response["result"] = {"status": "stopped"}
        else:
            raise AssertionError("Unexpected method: " + method)
        self.inbox.extend(json.dumps(e) for e in events)
        self.inbox.append(json.dumps({"kind": "filler", "note": "not an answer"}))
        self.inbox.append(json.dumps(response))

    def recv(self, *, timeout):
        assert timeout > 0
        if self.inbox:
            return self.inbox.popleft()
        self.now += timeout
        raise TimeoutError()


class CatalogueTests(unittest.TestCase):
    prompt = '  Read the file.\nReturn {"answer": "its content"}.\n'
    definition = {"hive": {"protocol": "legacy"}}

    def setUp(self):
        import tempfile
        self.directory = tempfile.TemporaryDirectory()
        # The adapter only asks that the client be there; the real one is imported below.
        client = Path(self.directory.name) / "server" / "hive_client"
        client.mkdir(parents=True)
        (client / "__init__.py").write_text("")
        # Resolving a protocol reads the client, so the real one is what the source must hold
        # -- the import root, which is the directory that contains ``server``.
        self.source = Path(transport.__file__).resolve().parents[2] if transport else \
            Path(self.directory.name)
        if transport is None:
            for name in ("transport.py", "legacy.py"):
                (client / name).write_text("")

    def tearDown(self):
        self.directory.cleanup()

    def submit(self, socket, timeout=3):
        connection = MagicMock()
        connection.__enter__.return_value = socket
        # ``catalogue.submit`` reaches the client through the module, so the socket and the
        # clock are patched where the client looks for them.
        with patch.object(transport, "connect", return_value=connection) as connect, \
                patch.object(transport.time, "monotonic", side_effect=lambda: socket.now):
            answer = catalogue.submit(self.definition, self.prompt, "local-test-token",
                                      source=self.source, port=18092, timeout=timeout)
        self.assertEqual(connect.call_args.args, ("ws://127.0.0.1:18092/digitalmate/ws",))
        self.assertEqual(connect.call_args.kwargs["additional_headers"],
                         {"Authorization": "Bearer local-test-token"})
        connection.__exit__.assert_called_once()
        return answer

    @requires_client
    def test_nondelegated_turn_preserves_prompt_and_product_answer(self):
        socket = Socket()
        self.assertEqual(self.submit(socket), "FINAL ANSWER: 42")
        submitted = [f for f in socket.frames if f["params"].get("action") == "room.message"]
        self.assertEqual(submitted[0]["params"]["text"], self.prompt)

    @requires_client
    def test_all_delegated_tasks_and_beebou_reports_are_required(self):
        socket = Socket(tasks=("a", "b"), answer=None,
                        before=[terminal("a"), report("a")],
                        polls={"b": deque([[terminal("b")], [report("b")]])})
        self.assertIn("Sao Paulo", self.submit(socket))

    @requires_client
    def test_a_question_ends_the_turn_and_stops_its_bee(self):
        # The product raises here; a benchmark answers. Both stop the Bee.
        socket = Socket(tasks=("a",), waiting=("a",),
                        questions={"a": "Which file did you mean?"})
        self.assertEqual(self.submit(socket), "Which file did you mean?")
        stops = [f for f in socket.frames if f["method"] == "hive.bee.stop"]
        self.assertEqual(len(stops), 1)
        self.assertEqual(stops[0]["params"]["task_ref"], "a")

    @requires_client
    def test_a_waiting_bee_without_a_question_keeps_the_product_failure(self):
        # Nothing to hand the user, so the product's own failure has to stand rather than
        # this adapter inventing a success.
        socket = Socket(tasks=("a",), waiting=("a",))
        with self.assertRaisesRegex(RuntimeError, "requires user input"):
            self.submit(socket)

    @requires_client
    def test_malformed_or_empty_answer_is_rejected(self):
        for answer in (None, "", " \n", 42, ["42"]):
            with self.subTest(answer=answer), \
                    self.assertRaisesRegex(RuntimeError, "without a final answer"):
                self.submit(Socket(answer=answer))

    @requires_client
    def test_a_reply_without_its_submission_receipt_is_refused(self):
        with self.assertRaisesRegex(RuntimeError, "no Hive submission receipt"):
            self.submit(Socket(receipt=False))

    def test_an_install_without_the_client_is_named(self):
        with self.assertRaisesRegex(RuntimeError, "no server.hive_client"):
            catalogue.submit(self.definition, self.prompt, "t", source=HERE)

    def test_unknown_protocol_is_named_not_guessed(self):
        with self.assertRaisesRegex(RuntimeError, "Unknown Hive protocol"):
            catalogue.binding({"hive": {"protocol": "hm-c1"}}, self.source)

    @requires_client
    def test_legacy_is_the_default_when_a_definition_is_silent(self):
        self.assertEqual(catalogue.binding({}, self.source)[0].name, "legacy")
        self.assertEqual(catalogue.binding({"hive": {}}, self.source)[0].name, "legacy")

    @requires_client
    def test_the_wire_is_the_products_own(self):
        # Same frames, same order as the product's client: this adapter adds none of its own.
        socket = Socket(tasks=("a",), answer=None, before=[terminal("a"), report("a")])
        self.submit(socket)
        self.assertEqual([f["method"] for f in socket.frames][:2],
                         ["digitalmate.request", "digitalmate.request"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
