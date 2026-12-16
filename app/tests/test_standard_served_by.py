"""A pin of the serving providers that may answer a model (``--served-by``):
the relay puts OpenRouter's routing field on every request it sends as that
model and on no other, in place of the caller's own; each call records the
routing sent, the provider that served the reply, how the reply ended and an
error inside a success, as cleaned copies, read apart from the rest of the
record; the job and each trial say who served the calls of every route and
whether the pin held; ``merge`` refuses shards of different pins; a
container's relay is given the pin as the unit's own relay is. A run without
the option sends the same requests and ends its units as it did. Every
upstream here is a fake on this machine's loopback: no request leaves it."""
from __future__ import annotations

import contextlib
import io
import json
import os
import select
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
import urllib.request
from contextlib import redirect_stdout
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest import mock

from nullius import progress
from nullius.standard import cli
from nullius.standard.backends import container
from nullius.standard.calls import relay
from nullius.standard.contract import definitions
from nullius.standard.requirements import install
from nullius.standard.runner import job, merge, rerun, run

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures", "standard", "catalogue")
APP = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PIN = {"order": ["prov-a", "prov-b/fp8"], "allow_fallbacks": False}
KEY = "or-test-relay-key-0123456789"
NEW = ("served_by", "end", "error", "id", "timing")


def sse(*events) -> bytes:
    return b"".join(b"data: " + json.dumps(e).encode() + b"\n\n" for e in events) + b"data: [DONE]\n\n"


def routing_facts(selected, *others) -> dict:
    """OpenRouter's routing facts (``openrouter_metadata``) as a reply holds them when asked: the endpoint that
    served it is the one marked ``selected`` among the available ones."""
    available = [{"provider": o, "model": "asked", "selected": False} for o in others]
    if selected is not None:
        available.insert(len(available) // 2, {"provider": selected, "model": "asked", "selected": True})
    return {"requested": "asked", "attempt": 1, "summary": f"available={len(available)}, selected={selected}",
            "endpoints": {"total": len(available) + 2, "available": available}}


# Each reply names its serving provider and how it ended, as OpenRouter's do: Chat Completions and Messages of
# themselves; Responses in the routing facts alone, given when the request asks for them (``ASKED``).
CHAT = {"id": "c1", "provider": "Prov A", "choices": [{"message": {"role": "assistant", "content": "hi"}, "finish_reason": "stop"}],
        "usage": {"prompt_tokens": 3, "completion_tokens": 1}}
CHAT_SSE = sse({"id": "c1", "provider": "Prov A", "choices": [{"index": 0, "delta": {"content": "h"}, "finish_reason": None}]},
               {"id": "c1", "provider": "Prov A", "choices": [{"index": 0, "delta": {"content": "i"}, "finish_reason": "length"}]},
               {"id": "c1", "provider": "Prov A", "choices": [], "usage": {"prompt_tokens": 3, "completion_tokens": 1}})
MESSAGES = {"type": "message", "provider": "Prov B", "content": [{"type": "text", "text": "hi"}], "stop_reason": "end_turn",
            "usage": {"input_tokens": 3, "output_tokens": 1}}
MESSAGES_SSE = sse({"type": "message_start", "message": {"type": "message", "provider": "Prov B", "usage": {"input_tokens": 3}}},
                   {"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": "hi"}},
                   {"type": "message_delta", "delta": {"stop_reason": "max_tokens"}, "usage": {"output_tokens": 1}},
                   {"type": "message_stop"})
RESPONSES = {"object": "response", "status": "incomplete", "incomplete_details": {"reason": "max_output_tokens"},
             "output": [{"type": "message", "content": [{"type": "output_text", "text": "hi"}]}],
             "usage": {"input_tokens": 3, "output_tokens": 1}}
COMPLETED = {"object": "response", "status": "completed", "output": [], "usage": {"input_tokens": 3, "output_tokens": 1}}
RESPONSES_SSE = sse({"type": "response.created", "response": {"object": "response", "status": "in_progress"}},
                    {"type": "response.output_text.delta", "delta": "hi"},
                    {"type": "response.completed", "response": COMPLETED})
RESPONSES_ASKED = dict(RESPONSES, openrouter_metadata=routing_facts("Prov C", "Prov D", "Prov E"))
RESPONSES_SSE_ASKED = sse({"type": "response.created", "response": {"object": "response", "status": "in_progress"}},
                          {"type": "response.output_text.delta", "delta": "hi"},
                          {"type": "response.completed", "response": dict(COMPLETED, openrouter_metadata=routing_facts("Prov C", "Prov D"))})
UNASKED = {False: RESPONSES, True: RESPONSES_SSE}
SHAPES = {("/chat/completions", False): (CHAT, "Prov A", "stop"), ("/chat/completions", True): (CHAT_SSE, "Prov A", "length"),
          ("/messages", False): (MESSAGES, "Prov B", "end_turn"), ("/messages", True): (MESSAGES_SSE, "Prov B", "max_tokens"),
          ("/responses", False): (RESPONSES_ASKED, "Prov C", "incomplete: max_output_tokens"),
          ("/responses", True): (RESPONSES_SSE_ASKED, "Prov C", "completed")}


def body_for(path: str, stream: bool) -> dict:
    """A caller's request of that shape."""
    if path == "/responses":
        return {"model": "asked", "input": "hello", "stream": stream}
    return {"model": "asked", "messages": [{"role": "user", "content": "hello"}], "max_tokens": 5, "stream": stream}


def without_new(reply: dict) -> dict:
    return {k: v for k, v in reply.items() if k not in NEW}


class Upstream(BaseHTTPRequestHandler):
    """A provider on the loopback: keeps every request as it came, bytes and headers, and answers it in its shape;
    ``Upstream.next`` replaces the next reply (status, content type, body), ``Upstream.always`` every one."""
    seen = []
    next = None
    always = None

    def log_message(self, *a):
        pass

    def do_POST(self):
        raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        Upstream.seen.append((self.path, {k.lower(): v for k, v in self.headers.items()}, raw))
        req = json.loads(raw)
        if Upstream.next is not None or Upstream.always is not None:
            (status, kind, body), Upstream.next = Upstream.next or Upstream.always, None
        else:
            path = "/" + self.path.split("/v1/", 1)[-1]
            reply = SHAPES.get((path, bool(req.get("stream"))), (CHAT,))[0]
            if path == "/responses" and self.headers.get("X-OpenRouter-Metadata") != "enabled":
                reply = UNASKED[bool(req.get("stream"))]
            status, kind, body = 200, "text/event-stream" if req.get("stream") else "application/json", \
                reply if isinstance(reply, bytes) else json.dumps(reply).encode()
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def post(url: str, body: dict, headers=None) -> bytes:
    req = urllib.request.Request(url, data=json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json", "Authorization": "Bearer " + relay.PLACEHOLDER_KEY,
                                          **(headers or {})})
    with urllib.request.urlopen(req, timeout=10) as r:
        return r.read()


class WithUpstream(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.up = ThreadingHTTPServer(("127.0.0.1", 0), Upstream)
        threading.Thread(target=cls.up.serve_forever, daemon=True).start()
        cls.base = f"http://127.0.0.1:{cls.up.server_address[1]}/v1"

    @classmethod
    def tearDownClass(cls):
        cls.up.shutdown()
        cls.up.server_close()

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        Upstream.seen, Upstream.next, Upstream.always = [], None, None
        self.relays = []
        self.addCleanup(setattr, Upstream, "always", None)

    def tearDown(self):
        for r in self.relays:
            r.stop()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def relay(self, **kw):
        r = relay.Relay(self.base, kw.pop("key", "or-test"), os.path.join(self.tmp, f"rec{len(self.relays)}"), **kw).start()
        self.relays.append(r)
        return r

    def sent(self, i=-1) -> dict:
        return json.loads(Upstream.seen[i][2])


class TheRelay(WithUpstream):
    def test_the_pin_goes_on_every_request_sent_as_the_pinned_model_and_on_no_other(self):
        r = self.relay(model="m-run", serving={"m-run": ["prov-a", "prov-b/fp8"]})
        post(r.url("u0") + "/chat/completions", body_for("/chat/completions", False))
        post(r.url("u0-judge", model="m-judge") + "/chat/completions", body_for("/chat/completions", False))
        post(r.url("u0") + "/messages", body_for("/messages", True))
        self.assertEqual([(json.loads(raw)["model"], json.loads(raw).get("provider")) for _, _, raw in Upstream.seen],
                         [("m-run", PIN), ("m-judge", None), ("m-run", PIN)])
        self.assertEqual([c["request"].get("routing") for c in r.calls("u0")], [PIN, PIN])
        self.assertNotIn("routing", r.calls("u0-judge")[0]["request"])

    def test_a_level_goes_on_every_request_sent_as_its_model_in_the_field_its_api_reads(self):
        r = self.relay(model="m-run", reasoning={"m-run": "high"})
        post(r.url("u0") + "/chat/completions", dict(body_for("/chat/completions", False), reasoning={"effort": "low"}))
        post(r.url("u0") + "/messages", dict(body_for("/messages", False), output_config={"effort": "low", "format": {"type": "json"}}))
        post(r.url("u0-judge", model="m-judge") + "/chat/completions", dict(body_for("/chat/completions", False), reasoning_effort="low"))
        chat, messages, judge = (json.loads(raw) for _, _, raw in Upstream.seen)
        self.assertEqual((chat["reasoning_effort"], chat.get("reasoning")), ("high", None))
        self.assertEqual(messages["output_config"], {"format": {"type": "json"}, "effort": "high"})
        self.assertEqual(judge["reasoning_effort"], "low")                    # another model: as its caller sent it
        # OpenRouter's one field for both of its APIs; on and off where a model has no levels
        for path, level, want in (("/chat/completions", "high", {"effort": "high"}), ("/responses", "off", {"enabled": False}),
                                  ("/chat/completions", "on", {"enabled": True})):
            req = {"model": "m", "reasoning_effort": "low", "reasoning": {"exclude": True, "max_tokens": 9, "context": "all_turns"}}
            relay.think(req, path, level, routed=True)
            self.assertEqual(req, {"model": "m", "reasoning": {"exclude": True, "context": "all_turns", **want}})
        req = {"model": "m", "thinking": {"type": "enabled", "budget_tokens": 2048}}
        relay.think(req, "/messages", "off", routed=False)
        self.assertEqual(req, {"model": "m", "thinking": {"type": "disabled"}})
        # elsewhere off sends no reasoning field, which a model with no levels refuses, "none" included; none sends "none"
        for path, level, want in (("/responses", "off", {}), ("/chat/completions", "off", {}),
                                  # a level replaces the caller's alone: a client's API may refuse a call without the rest
                                  ("/responses", "none", {"reasoning": {"summary": "auto", "context": "all_turns", "effort": "none"}}),
                                  ("/chat/completions", "none", {"reasoning_effort": "none"})):
            req = {"model": "m", "reasoning": {"effort": "low", "summary": "auto", "context": "all_turns"}}
            relay.think(req, path, level, routed=False)
            self.assertEqual(req, {"model": "m", **want}, (path, level))

    def test_a_callers_own_routing_is_replaced_and_both_are_recorded(self):
        r = self.relay(model="m-run", serving={"m-run": ["prov-a", "prov-b/fp8"]})
        post(r.url("u0") + "/chat/completions", dict(body_for("/chat/completions", False), provider={"sort": "price"}))
        self.assertEqual(self.sent()["provider"], PIN)
        (c,) = r.calls("u0")
        self.assertEqual((c["request"]["routing"], c["request"]["routing_asked"]), (PIN, {"sort": "price"}))

    def test_without_a_pin_a_callers_routing_goes_on_as_it_came_and_is_recorded(self):
        r = self.relay(model="m-run")
        post(r.url("u0") + "/chat/completions", dict(body_for("/chat/completions", False), provider={"only": ["prov-z"]}))
        self.assertEqual(self.sent()["provider"], {"only": ["prov-z"]})
        (c,) = r.calls("u0")
        self.assertEqual(c["request"]["routing"], {"only": ["prov-z"]})
        self.assertNotIn("routing_asked", c["request"])

    def test_the_recorded_copies_are_cleaned_and_what_is_sent_is_not(self):
        """An error that echoes the request's credentials, and a routing object holding a token: the record keeps
        neither the relay's key nor the token; the provider receives the caller's bytes as they were."""
        Upstream.always = (200, "application/json", json.dumps({"choices": [{"message": {"content": "ok"}}],
                                                                "error": {"code": 401, "message": f"Authorization: Bearer {KEY}"}}).encode())
        for serving in (None, {"m-run": ["prov-a"]}):
            with self.subTest(serving=serving):
                r = self.relay(model="m-run", key=KEY, serving=serving)
                asked = dict(body_for("/chat/completions", False), provider={"order": ["prov-a"], "token": KEY, "note": f"key {KEY}", KEY: "as a key"})
                post(r.url("u0") + "/chat/completions", asked)
                c = r.calls("u0")[-1]
                self.assertNotIn(KEY, json.dumps(c))
                self.assertEqual(c["reply"]["error"]["code"], 401)
                if serving is None:                  # sent as the caller sent it: the record alone is cleaned
                    self.assertEqual(self.sent()["provider"], asked["provider"])
                    self.assertEqual(c["request"]["routing"]["token"], "[REDACTED]")
                else:
                    self.assertEqual(c["request"]["routing_asked"]["token"], "[REDACTED]")

    def test_each_shape_streamed_or_not_says_who_served_it_and_how_it_ended(self):
        r = self.relay(model="m-run", serving={"m-run": ["prov-a"]}, facts=True)
        for (path, stream), (_, who, end) in SHAPES.items():
            with self.subTest(path=path, stream=stream):
                post(r.url("u0") + path, body_for(path, stream))
                self.assertEqual(self.sent()["provider"], {"order": ["prov-a"], "allow_fallbacks": False})
                reply = r.calls("u0")[-1]["reply"]
                self.assertEqual((reply.get("served_by"), reply.get("end"), reply.get("error")), (who, end, None))
                self.assertEqual(without_new(reply), relay.read_reply(path, SHAPES[(path, stream)][0] if stream
                                                                      else json.dumps(SHAPES[(path, stream)][0]).encode(), stream))

    def test_several_choices_keep_their_endings_and_errors_by_index(self):
        body = {"choices": [{"index": 0, "message": {"content": "ok"}, "finish_reason": "stop"},
                            {"index": 1, "message": {}, "finish_reason": "error", "error": {"code": 429, "message": "limited"}}]}
        self.assertEqual(relay.reply_facts("/chat/completions", json.dumps(body).encode(), False),
                         {"end": {"0": "stop", "1": "error"}, "error": {"code": 429, "message": "limited", "choice": 1}})
        stream = sse({"choices": [{"index": 0, "delta": {}, "finish_reason": "length"}, {"index": 1, "delta": {}, "finish_reason": None}]},
                     {"choices": [{"index": 1, "delta": {}, "finish_reason": "stop"}]})
        self.assertEqual(relay.reply_facts("/chat/completions", stream, True)["end"], {"0": "length", "1": "stop"})
        two = [{"index": 0, "finish_reason": "error", "error": {"code": 429, "message": "rate limited"}},
               {"index": 1, "finish_reason": "error", "error": {"code": 503, "message": "unavailable"}}]
        self.assertEqual(relay.reply_facts("/chat/completions", json.dumps({"choices": two}).encode(), False)["error"],
                         {"code": 429, "message": "rate limited", "choice": 0})                # of several, the first
        top = {"choices": two, "error": {"code": 500, "message": "whole"}}
        self.assertEqual(relay.reply_facts("/chat/completions", json.dumps(top).encode(), False)["error"], {"code": 500, "message": "whole"})

    def test_an_error_beside_a_whole_reply_is_read_in_every_shape(self):
        error = {"code": 502, "message": "failed"}
        for path, body in (("/messages", {"type": "message", "content": [], "error": error}),
                           ("/embeddings", {"object": "list", "data": [], "error": error}),
                           ("/chat/completions", {"choices": [{"message": {"content": "ok"}}], "error": error}),
                           ("/responses", {"object": "response", "status": "failed", "output": [], "error": error})):
            with self.subTest(path=path):
                self.assertEqual(relay.reply_facts(path, json.dumps(body).encode(), False)["error"], error)

    def test_facts_of_the_wrong_type_are_left_out_and_never_stop_a_reply(self):
        odd = [{"choices": [{"message": {"content": "ok"}}], "openrouter_metadata": {"endpoints": {"available": 1}}},
               {"type": "message", "content": [], "provider": 7, "error": "a string", "stop_reason": ["x"]},
               {"choices": [{"index": "0", "finish_reason": 3, "error": []}], "openrouter_metadata": [1]},
               {"choices": [], "openrouter_metadata": {"endpoints": [1]}},
               {"choices": [], "openrouter_metadata": {"endpoints": {"available": [7, {"provider": 7, "selected": True},
                                                                                   {"provider": "Prov A", "selected": "true"}]}}}]
        r = self.relay(model="m-run", serving={"m-run": ["prov-a"]})
        for body in odd:
            with self.subTest(body=body):
                raw = json.dumps(body).encode()
                Upstream.next = (200, "application/json", raw)
                self.assertEqual(post(r.url("u0") + "/chat/completions", body_for("/chat/completions", False)), raw)
                self.assertEqual({k: v for k, v in r.calls("u0")[-1]["reply"].items() if k in NEW}, {})
        self.assertEqual(relay.reply_facts("/chat/completions", b"[1, 2]", False), {})
        self.assertEqual(relay.reply_facts("/chat/completions", b"not json", False), {})
        self.assertEqual(relay.reply_facts("/chat/completions", b"data: [1]\n\ndata: {\"error\": 5}\n\n", True), {})

    def test_a_reply_of_a_shape_no_api_gives_reaches_its_caller_and_is_recorded(self):
        """An event that is no object is skipped and the rest of its stream read; a field of another type leaves the
        reply unread. Either way the caller has the reply as it came, and the call its record."""
        r = self.relay(model="m-run")
        usage = relay._usage({"prompt_tokens": 3, "completion_tokens": 1})
        odd = [(b"data: null\n\n" + CHAT_SSE, True, usage), (b'data: "x"\n\ndata: [1, 2]\n\ndata: 7\n\n' + CHAT_SSE, True, usage),
               (b'data: {"choices": 5}\n\n' + CHAT_SSE, True, None),
               (b'data: {"choices": [{"delta": {"tool_calls": [3]}}]}\n\n' + CHAT_SSE, True, None),
               (b'data: {"type": "content_block_start", "content_block": "x"}\n\n' + CHAT_SSE, True, None),
               (json.dumps({"choices": [5]}).encode(), False, None),
               (json.dumps({"choices": [{"message": {"content": "ok", "tool_calls": "x"}}]}).encode(), False, None)]
        for n, (body, streamed, said) in enumerate(odd, 1):
            for asked in {streamed, True}:       # a reply that is no stream, to a caller that asked for one too
                with self.subTest(body=body, asked=asked):
                    Upstream.next = (200, "text/event-stream" if streamed else "application/json", body)
                    self.assertEqual(post(r.url(f"u{n}{asked:d}") + "/chat/completions", body_for("/chat/completions", asked)), body)
                    calls = r.calls(f"u{n}{asked:d}")
                    self.assertEqual([(c["status"], c["reply"].get("usage")) for c in calls], [(200, said)])

    def test_a_failed_responses_stream_is_read_beside_its_facts(self):
        """The facts are read apart: a failed Responses stream's text, tool calls and usage are read from its
        ``response.failed`` event, its error beside them."""
        body = sse({"type": "response.output_text.delta", "delta": "part"},
                   {"type": "response.failed", "response": {"object": "response", "status": "failed",
                                                            "error": {"code": "server_error", "message": "failed"},
                                                            "output": [{"type": "message", "content": [{"type": "output_text", "text": "x"}]}],
                                                            "usage": {"input_tokens": 5, "output_tokens": 2}}})
        self.assertEqual(relay.read_reply("/responses", body, True), {"text": "x", "tool_calls": [], "usage": relay._usage({"input_tokens": 5, "output_tokens": 2})})
        self.assertEqual(relay.reply_facts("/responses", body, True),
                         {"end": "failed", "error": {"code": "server_error", "message": "failed"}})

    def test_a_stream_is_cut_into_events_at_its_line_ends_alone(self):
        """A JSON string may hold U+2028, U+2029 or U+0085 unescaped: an event holding one is still one event."""
        raw = lambda *events: b"".join(b"data: " + json.dumps(e, ensure_ascii=False).encode() + b"\r\n\r\n" for e in events)
        text, usage = "a\u2028b\u2029c\u0085d", relay._usage({"input_tokens": 5, "output_tokens": 2})
        chat = raw({"choices": [{"delta": {"content": text}, "finish_reason": "stop"}], "usage": {"prompt_tokens": 5, "completion_tokens": 2}})
        whole = {"object": "response", "status": "completed", "usage": {"input_tokens": 5, "output_tokens": 2},
                 "output": [{"type": "message", "content": [{"type": "output_text", "text": text}]}]}
        messages = raw({"type": "message_start", "message": {"usage": {"input_tokens": 5, "output_tokens": 0}}},
                       {"type": "content_block_delta", "delta": {"type": "text_delta", "text": text}},
                       {"type": "message_delta", "delta": {"stop_reason": "end_turn"}, "usage": {"output_tokens": 2}})
        for path, body, end in (("/chat/completions", chat, "stop"), ("/responses", raw({"type": "response.completed", "response": whole}), "completed"),
                                ("/messages", messages, "end_turn")):
            self.assertEqual(relay.read_reply(path, body, True), {"text": text, "tool_calls": [], "usage": usage}, path)
            self.assertEqual(relay.reply_facts(path, body, True), {"end": end}, path)

    def test_an_error_inside_a_200_is_recorded_and_changes_nothing_else(self):
        """Recorded beside the reply as it was read; the call keeps its status, no ``error`` of the record's own
        is added, and a unit's failure reads it as before (a 200 is no failure)."""
        r = self.relay(model="m-run")
        errors = [(sse({"id": "c1", "provider": "Prov A", "choices": [{"index": 0, "delta": {"content": "part"}}]},
                       {"id": "c1", "error": {"code": "server_error", "message": "upstream ended"},
                        "choices": [{"index": 0, "delta": {}, "finish_reason": "error"}]}), "text/event-stream",
                   {"code": "server_error", "message": "upstream ended"}),
                  (sse({"type": "error", "error": {"type": "overloaded_error", "message": "Overloaded"}}), "text/event-stream",
                   {"type": "overloaded_error", "message": "Overloaded"})]
        for body, kind, said in errors:
            with self.subTest(said=said):
                Upstream.next = (200, kind, body)
                streamed = kind == "text/event-stream"
                self.assertEqual(post(r.url("u0") + "/chat/completions", body_for("/chat/completions", streamed)), body)
                c = r.calls("u0")[-1]
                self.assertEqual((c["status"], c["reply"]["error"]), (200, said))
                self.assertNotIn("error", c)
                self.assertEqual(without_new(c["reply"]), relay.read_reply("/chat/completions", body, streamed))
                self.assertIsNone(relay.failure(r.calls("u0")))

    def test_an_error_inside_a_200_keeps_the_providers_reason_and_code(self):
        """OpenRouter's error chunk nests the provider's reason in ``metadata.raw``, JSON or text, and its code in
        ``metadata.provider_code``: the call's error keeps both, the reason after the message, within its cap. The
        relay's key is cut out first: the cap would leave its first part."""
        r = self.relay(model="m-run", key=KEY)
        why = "Invalid schema for function 'shell': array schema missing items."
        for raw, said in ((json.dumps({"error": {"message": why, "type": "invalid_request_error"}}, indent=2), why),
                          (why.replace(" array", "\n  array"), why), ("x" * 1000, "x" * 1000),
                          ("y" * 95 + KEY + " z" * 400, "y" * 95 + "[REDACTED]" + " z" * 400)):      # the key across the cut
            with self.subTest(raw=raw[:20]):
                meta = {"raw": raw, "provider_name": "OpenAI", "provider_code": "invalid_function_parameters", "error_type": "provider_error"}
                Upstream.next = (200, "text/event-stream", sse(
                    {"id": "c1", "provider": "OpenAI", "choices": [{"index": 0, "delta": {"content": "part"}}]},
                    {"id": "c1", "error": {"code": 502, "message": "Provider returned error", "metadata": meta},
                     "choices": [{"index": 0, "delta": {"content": ""}, "finish_reason": "error"}]}))
                post(r.url("u0") + "/chat/completions", body_for("/chat/completions", True))
                self.assertEqual(r.calls("u0")[-1]["reply"]["error"], {"code": 502, "provider_code": "invalid_function_parameters",
                                                                       "message": relay._cut("Provider returned error: " + said, 500)})

    def test_the_routing_facts_are_asked_of_openrouter_alone_and_always_as_enabled(self):
        meta = json.dumps(dict({k: v for k, v in CHAT.items() if k != "provider"},
                               openrouter_metadata=routing_facts("Prov A", "Prov X"))).encode()
        r = self.relay(model="m-run", serving={"m-run": ["prov-a"]}, facts=True)
        Upstream.next = (200, "application/json", meta)
        post(r.url("u0") + "/chat/completions", body_for("/chat/completions", False), {"X-OpenRouter-Metadata": "disabled"})
        got = [v for k, v in Upstream.seen[-1][1].items() if k == "x-openrouter-metadata"]
        self.assertEqual(got, ["enabled"])
        self.assertEqual(r.calls("u0")[-1]["reply"]["served_by"], "Prov A")
        for stream in (False, True):                                        # a Responses request: asked too
            post(r.url("u0") + "/responses", body_for("/responses", stream), {"X-OpenRouter-Metadata": "disabled"})
            self.assertEqual([v for k, v in Upstream.seen[-1][1].items() if k == "x-openrouter-metadata"], ["enabled"])
        post(r.url("u0") + "/messages", body_for("/messages", False))       # a Messages reply names its provider: nothing asked
        self.assertNotIn("x-openrouter-metadata", Upstream.seen[-1][1])
        for kw in ({"serving": {"m-run": ["prov-a"]}}, {"facts": True}):     # another provider's address; no pin
            with self.subTest(kw=kw):
                other = self.relay(model="m-run", **kw)
                post(other.url("u1") + "/chat/completions", body_for("/chat/completions", False))
                self.assertNotIn("x-openrouter-metadata", Upstream.seen[-1][1])
        self.assertTrue(relay.Relay("https://openrouter.ai/api/v1", "k", os.path.join(self.tmp, "or")).facts)
        self.assertFalse(relay.Relay("https://api.openai.com/v1", "k", os.path.join(self.tmp, "oa")).facts)

    def test_without_a_pin_every_request_goes_on_byte_for_byte_as_before(self):
        """What a relay sends without a pin: the caller's body with the model set (and a streamed Chat
        Completions request's usage flag), serialised once, and the caller's headers but its credentials."""
        for serving in (None, {"m-other": ["prov-a"]}):
            r = self.relay(model="m-run", side_models=("m-side",), serving=serving)
            for (path, stream) in SHAPES:
                for extra in ({}, {"provider": {"order": ["prov-z"]}}):
                    for url, asked, model in ((r.url("u0"), "asked", "m-run"), (r.url("u0"), "m-side", "m-side"),
                                              (r.url("u0-judge", model="m-judge"), "asked", "m-judge")):
                        with self.subTest(serving=serving, path=path, stream=stream, extra=extra, model=model):
                            req = dict(body_for(path, stream), model=asked, **extra)
                            post(url + path, req, {"X-Caller": "kept"})
                            expected = dict(req, model=model)
                            if stream and path == "/chat/completions":
                                expected.setdefault("stream_options", {})["include_usage"] = True
                            sent_path, headers, raw = Upstream.seen[-1]
                            self.assertEqual(raw, json.dumps(expected).encode())
                            self.assertEqual(sent_path, "/v1" + path)
                            self.assertEqual({k: v for k, v in headers.items() if k not in ("host", "content-length")},
                                             {"content-type": "application/json", "x-caller": "kept", "accept": "*/*",
                                              "accept-encoding": "identity", "authorization": "Bearer or-test",
                                              "user-agent": headers["user-agent"]})


class TheSidecar(WithUpstream):
    def setUp(self):
        super().setUp()
        self.enterContext(mock.patch.object(container, "_security", ""))      # a default rootful engine, never asked

    def test_the_containers_relay_is_given_the_pin_on_its_command_line(self):
        argv = container.relay_argv("img", name="r", job="j", app="/app", record="/rec", key_file="/k", base="http://x/v1",
                                    model="m-run", routes={"u0-judge": "m-judge"},
                                    serving={"m-run": ["prov-a", "prov-b/fp8"], "m-judge": ["prov-c"]})
        got = [argv[i + 1] for i, a in enumerate(argv) if a == "--served-by"]
        self.assertEqual(got, ["m-judge=prov-c", "m-run=prov-a,prov-b/fp8"])
        self.assertNotIn("--served-by", container.relay_argv("img", name="r", job="j", app="/app", record="/rec", key_file="/k",
                                                             base="http://x/v1", model="m-run", routes={}))
        argv = container.relay_argv("img", name="r", job="j", app="/app", record="/rec", key_file="/k", base="http://x/v1",
                                    model="m-run", routes={}, reasoning={"m-run": "high", "m-embed": "low"})
        self.assertEqual([argv[i + 1] for i, a in enumerate(argv) if a == "--reasoning"], ["m-run=high"])

    def test_the_unit_hands_its_pin_to_the_sidecars_command(self):
        unit = container.Unit("job", "u0", os.path.join(self.tmp, "rec"), image="img", app=APP, base=self.base, key="or-test",
                              model="m-run", serving={"m-run": ["prov-a"]})
        ran = []

        def docker(args, **kw):
            ran.append(args)
            if "run" in args[:1]:
                raise container.Unavailable("no engine in this test")
            return subprocess.CompletedProcess(args, 0, "", "")
        with mock.patch.object(container, "_docker", docker), self.assertRaises(container.Unavailable):
            unit.start()
        (started,) = [a for a in ran if a[:1] == ["run"]]
        self.assertIn("m-run=prov-a", started[started.index("--served-by") + 1:])

    def test_the_relay_as_a_process_of_its_own_puts_the_pin_on_its_requests(self):
        key = os.path.join(self.tmp, "key")
        with open(key, "w") as f:
            f.write("or-test")
        p = subprocess.Popen([sys.executable, "-m", "nullius.standard.calls.relay", "serve", "--listen", "127.0.0.1:0", "--base", self.base,
                              "--record", os.path.join(self.tmp, "rec"), "--key-file", key, "--model", "m-run",
                              "--served-by", "m-run=prov-a,prov-b/fp8", "--routing", "--reasoning", "m-run=minimal"],
                             cwd=APP, env=dict(os.environ, PYTHONPATH=APP), stdout=subprocess.PIPE, text=True)
        try:
            ready, _, _ = select.select([p.stdout], [], [], 20)
            self.assertTrue(ready, "the relay did not say it listens within 20 s")
            url = json.loads(p.stdout.readline())["listening"]
            post(url + "/u0/v1/chat/completions", body_for("/chat/completions", False))
            self.assertEqual(self.sent()["provider"], PIN)
            self.assertEqual(self.sent()["reasoning"], {"effort": "minimal"})     # --routing: OpenRouter's field
        finally:
            p.terminate()
            try:
                p.wait(10)
            except subprocess.TimeoutExpired:
                p.kill()
                p.wait(10)
            p.stdout.close()


class TheRun(WithUpstream):
    def setUp(self):
        super().setUp()
        self._home = install.HOME
        install.HOME = os.path.join(self.tmp, "home")
        self.b = definitions.get("benchmark", "fakebench", ROOT)
        self.a = definitions.get("agent", "fake", ROOT)

    def tearDown(self):
        install.HOME = self._home
        super().tearDown()

    def make(self, **kw):
        kw.setdefault("other", self.a)
        return run.Run(kw.pop("bench", self.b), kw.pop("other"), model=kw.pop("model", "m-1"), provider=kw.pop("provider", "openrouter"),
                       env=kw.pop("env", {"OPENROUTER_API_KEY": "or-test"}), unsandboxed=True,
                       jobs_root=os.path.join(self.tmp, "jobs"), say=lambda s: None, **kw)

    def test_the_option_reads_model_and_slugs_and_refuses_what_it_cannot_take(self):
        self.assertEqual(run.served_by(["prov-a", "m-judge=prov-b/fp8, prov-c"], "m-run"),
                         {"m-run": ["prov-a"], "m-judge": ["prov-b/fp8", "prov-c"]})
        for given, said in ((["m-run=prov-a,"], "not a serving provider's slug"), (["m-run=a b"], "not a serving provider's slug"),
                            (["prov-a,prov-a"], "named twice"), (["prov-a", "m-run=prov-b"], "m-run twice"),
                            (["m-run="], "not a serving provider's slug")):
            with self.subTest(given=given), self.assertRaisesRegex(run.Refused, said):
                run.served_by(given, "m-run")
        with self.assertRaisesRegex(run.Refused, "MODEL=SLUG"):
            run.served_by(["prov-a"], "")

    def test_a_run_refuses_a_pin_it_cannot_take_however_it_is_given(self):
        for pin in ({"m-1": []}, {"m-1": ["bad slug"]}, {"m-1": ["prov-a", "prov-a"]}, {"": ["prov-a"]}, {"m-1": "prov-a"}):
            with self.subTest(pin=pin), self.assertRaisesRegex(run.Refused, "--served-by"):
                self.make(served_by=pin)

    def test_a_level_is_read_by_model_and_refused_for_a_model_the_run_does_not_call(self):
        self.assertEqual(run.reasoning(["high", "m-judge=off"], "m-run"), {"m-run": "high", "m-judge": "off"})
        for given, said in ((["turbo"], "the level is one of"), (["high", "m-run=low"], "m-run twice")):
            with self.subTest(given=given), self.assertRaisesRegex(run.Refused, said):
                run.reasoning(given, "m-run")
        with self.assertRaisesRegex(run.Refused, "names m-other, which this run does not call"):
            self.make(reasoning={"m-1": "high", "m-other": "low"})
        self.assertEqual(self.make(provider="openai", env={"OPENAI_API_KEY": "sk-x"}, reasoning={"m-1": "high"}).reasoning, {"m-1": "high"})
        gemini = dict(self.a, model=dict(self.a.get("model") or {}, apis=["gemini"]))      # its calls in Gemini's own API: never set
        with self.assertRaisesRegex(run.Refused, r"--reasoning m-1: called in Gemini's own API"):
            self.make(other=gemini, provider="google", env={"GOOGLE_API_KEY": "g"}, reasoning={"m-1": "high"})

    def test_a_provider_that_routes_no_model_to_several_is_refused_before_any_unit(self):
        for provider, env in (("openai", {"OPENAI_API_KEY": "sk-x"}), ("anthropic", {"ANTHROPIC_API_KEY": "x"}),
                              ("custom", {"MODEL_API_URL": self.base})):
            with self.subTest(provider=provider), self.assertRaisesRegex(run.Refused, "no serving providers to choose among"):
                self.make(provider=provider, env=env, served_by={"m-1": ["prov-a"]})

    def test_a_model_the_run_does_not_call_is_refused_before_any_unit(self):
        with self.assertRaisesRegex(run.Refused, "names m-other, which this run does not call: it calls m-1"):
            self.make(served_by={"m-1": ["prov-a"], "m-other": ["prov-b"]})
        nop = definitions.control(dict(self.b, controls={"nop": {"source": "nullius", "from": "nothing said"}}), "nop")
        with self.assertRaisesRegex(run.Refused, "names m-1, which this run does not call: it calls no model"):
            self.make(other=nop, bench=dict(self.b, controls={"nop": {"source": "nullius", "from": "nothing said"}}),
                      served_by={"m-1": ["prov-a"]})

    def test_the_command_line_refuses_each_with_exit_2(self):
        for patch in (mock.patch.object(cli, "_bench", return_value=self.b), mock.patch.object(cli, "_other", return_value=self.a),
                      mock.patch.object(cli, "_exit_on_term"), mock.patch.object(cli.settings, "load"),
                      mock.patch.object(progress, "ECHO", None)):
            patch.start()
            self.addCleanup(patch.stop)
        for extra, said in ((["--provider", "openai", "--served-by", "prov-a"], "no serving providers"),
                            (["--served-by", "m-2=prov-a"], "does not call"),
                            (["--served-by", "m-1=bad slug"], "not a serving provider's slug"),
                            (["--served-by", "m-1="], "not a serving provider's slug"),
                            (["--served-by", "prov-a,prov-a"], "named twice"),
                            (["--served-by", "prov-a", "--served-by", "m-1=prov-b"], "m-1 twice")):
            with self.subTest(extra=extra), mock.patch.dict(os.environ, {"OPENAI_API_KEY": "sk-x", "OPENROUTER_API_KEY": "or-test"}):
                out = io.StringIO()
                with redirect_stdout(out):
                    code = cli.main(["run", "fakebench", "fake", "--model", "m-1", "--unsandboxed", "--provider", "openrouter",
                                     "--jobs", os.path.join(self.tmp, "jobs"), *extra])
                self.assertEqual(code, 2)
                self.assertTrue(out.getvalue().strip().splitlines()[-1].startswith("refused:"), out.getvalue())
                self.assertIn(said, out.getvalue())

    def test_a_pinned_run_records_its_pin_and_says_who_served_each_unit(self):
        b = dict(self.b, datasets=[{"id": "responding", "units": 3}])
        with mock.patch.dict(run.providers.PRESETS, {"openrouter": dict(run.providers.PRESETS["openrouter"], base=self.base)}):
            job_dir = run.run(b, self.a, model="m-1", provider="openrouter", env={"OPENROUTER_API_KEY": "or-test"}, unsandboxed=True,
                              jobs_root=os.path.join(self.tmp, "jobs"), say=lambda s: None, dataset="responding",
                              served_by={"m-1": ["prov-a"]})
        self.assertTrue(Upstream.seen)
        self.assertTrue(all(json.loads(raw).get("provider") == {"order": ["prov-a"], "allow_fallbacks": False}
                            for _, _, raw in Upstream.seen))
        with open(os.path.join(job_dir, "config.json")) as f:
            self.assertEqual(json.load(f)["standard"]["served_by"], {"m-1": ["prov-a"]})
        trials = {}
        for d in os.listdir(job_dir):
            if "__u" in d:
                with open(os.path.join(job_dir, d, "result.json")) as f:
                    trials[d.split("__")[0]] = json.load(f)["standard"]
        n = len(Upstream.seen)
        self.assertEqual(trials["model"]["served"], {"calls": {"Prov A": n}, "unnamed": 0, "held": {"m-1": True}})
        self.assertEqual(trials["good"]["served"], {"calls": {}, "unnamed": 0, "held": {"m-1": None}})   # it called no model
        with open(os.path.join(job_dir, "model__u0002", "agent", "calls.jsonl")) as f:
            calls = [json.loads(line) for line in f]
        self.assertTrue(all(c["request"]["routing"]["order"] == ["prov-a"] and c["reply"]["served_by"] == "Prov A" for c in calls))
        with open(os.path.join(job_dir, "result.json")) as f:
            self.assertEqual(json.load(f)["served"], {"calls": {"Prov A": n}, "unnamed": 0, "held": {"m-1": True}})

    def test_a_task_run_again_in_its_job_keeps_the_jobs_pin_and_reasoning(self):
        b = dict(self.b, datasets=[{"id": "responding", "units": 3}])
        with mock.patch.dict(run.providers.PRESETS, {"openrouter": dict(run.providers.PRESETS["openrouter"], base=self.base)}):
            job_dir = run.run(b, self.a, model="m-1", provider="openrouter", env={"OPENROUTER_API_KEY": "or-test"}, unsandboxed=True,
                              jobs_root=os.path.join(self.tmp, "jobs"), say=lambda s: None, dataset="responding",
                              served_by={"m-1": ["prov-a"]}, reasoning={"m-1": "high"})
            with open(os.path.join(job_dir, "config.json")) as f:
                self.assertEqual(json.load(f)["standard"]["reasoning"], {"m-1": "high"})
            first, Upstream.seen = Upstream.seen, []
            with mock.patch.object(rerun, "resolve", return_value=(b, self.a)):
                got = rerun.rerun(job_dir, ["model"], env={"OPENROUTER_API_KEY": "or-test"}, say=lambda s: None, root=ROOT)
        self.assertEqual([x["unit"] for x in got["replaced"]], ["model"])

        def sent(seen):
            return [(c.get("provider"), c.get("reasoning_effort")) for c in (json.loads(raw) for _, _, raw in seen)]
        self.assertEqual(sent(first), [({"order": ["prov-a"], "allow_fallbacks": False}, "high")])   # a base that is not OpenRouter's: the field of its API
        self.assertEqual(sent(Upstream.seen), sent(first))

    def test_a_run_without_the_option_sends_records_and_ends_as_before(self):
        """Every request as before, the record's earlier fields as they were read, and the same verdicts, even
        when the provider answers a 200 that holds an error: the relay reads that error beside the reply and the
        unit ends as it did."""
        b = dict(self.b, datasets=[{"id": "responding", "units": 3}])
        reply = dict({k: v for k, v in CHAT.items() if k != "provider"}, error={"code": 502, "message": "Provider returned error"})
        Upstream.always = (200, "application/json", json.dumps(reply).encode())
        job_dir = run.run(b, self.a, model="m-1", provider="custom", env={"MODEL_API_URL": self.base, "MODEL_API_KEY": "k"},
                          unsandboxed=True, jobs_root=os.path.join(self.tmp, "jobs"), say=lambda s: None, dataset="responding")
        self.assertTrue(Upstream.seen)
        for _, headers, raw in Upstream.seen:
            self.assertNotIn("provider", json.loads(raw))
            self.assertNotIn("x-openrouter-metadata", headers)
        with open(os.path.join(job_dir, "config.json")) as f:
            self.assertNotIn("served_by", json.load(f)["standard"])
        with open(os.path.join(job_dir, "model__u0002", "result.json")) as f:
            res = json.load(f)
        self.assertNotIn("exception_info", res)                  # a 200 is no failure: the unit's verdict stands
        self.assertEqual(res["verifier_result"]["rewards"]["reward"], 0.0)
        self.assertNotIn("served", res["standard"])               # no call answered, no pin: nothing to say
        with open(os.path.join(job_dir, "model__u0002", "agent", "calls.jsonl")) as f:
            calls = [json.loads(line) for line in f]
        for c in calls:
            self.assertEqual((c["status"], "error" in c), (200, False))
            self.assertEqual(without_new(c["reply"]), relay.read_reply("/chat/completions", json.dumps(reply).encode(), False))
            self.assertEqual(c["reply"]["error"], {"code": 502, "message": "Provider returned error"})
            self.assertNotIn("routing", c["request"])

    def test_a_judge_on_its_own_provider_is_named_listed_and_called_there_with_its_own_key(self):
        judged = dict(self.b, score=dict(self.b["score"], judge={"model": "gpt-4o-mini", "says": "a judge"}))
        own = {"judge_provider": "custom", "role_env": {"judge": {"MODEL_API_URL": self.base, "MODEL_API_KEY": "sk-judge"}}}
        r = self.make(bench=judged, served_by={"m-1": ["prov-a"]}, **own)
        # the official judge as its own provider names it, not OpenRouter's openai/gpt-4o-mini
        self.assertEqual((r.judge_model, r.upstreams, r.role_providers), ("gpt-4o-mini", {"judge": (self.base, "sk-judge")}, {"judge": "custom"}))
        asked = []
        with mock.patch.object(run.providers, "list_models", lambda p, env, **kw: asked.append((p, env.get("MODEL_API_KEY"), kw["check_key"])) or [{"id": "m-1"}, {"id": "gpt-4o-mini"}]):
            r.known_models()
        self.assertEqual(asked, [("openrouter", None, True), ("custom", "sk-judge", True)])

        def refuses(p, env, **kw):                # a provider refuses its key for the list
            failed = ValueError("Model list unavailable. Enter a model ID manually.")
            failed.key_refused = True
            raise failed
        warned = ["OpenRouter refused to list its models with its key: check OPENROUTER_API_KEY in Settings",
                  "OpenAI-compatible refused to list its models with the judge's key: check MODEL_API_KEY in Settings"]
        # said of each provider the run calls a model on, and no refusal; a control calls none on the agent's.
        # The stage keeps one detail: each event holds every warning so far, and marks it one the page keeps
        for model, expected in ((r.model, warned), (None, warned[1:])):
            with self.subTest(model=model), mock.patch.object(r, "model", model), mock.patch.object(run.providers, "list_models", refuses), \
                    mock.patch.object(r, "say") as said, mock.patch.object(r.progress, "emit") as line:
                r.known_models()
                self.assertEqual((said.call_args_list, line.call_args_list),
                                 ([mock.call("warning: " + w) for w in expected],
                                  [mock.call("models", detail="; ".join(expected[:n + 1]), warning=True) for n in range(len(expected))]))

        def refuses_after_listing(p, env, **kw):  # as OpenRouter: its lists answer any key, its key endpoint refuses it
            failed = ValueError("The provider refused the key.")
            failed.key_refused, failed.listed = True, [{"id": "another"}]
            raise failed
        # a name is still checked against the list a refused key got: said, then refused
        with mock.patch.object(run.providers, "list_models", refuses_after_listing), mock.patch.object(r, "say") as said, \
                self.assertRaisesRegex(run.Refused, "OpenRouter lists no model m-1: check the name"):
            r.known_models()
        self.assertEqual(said.call_args_list, [mock.call("warning: OpenRouter refused its key: set OPENROUTER_API_KEY again in Settings")])
        rl = r.unit_relay("u0", os.path.join(self.tmp, "trial"), {})
        self.relays.append(rl)
        post(rl.url("u0-judge", model=r.judge_model) + "/chat/completions", {"model": "asked", "messages": []})
        self.assertEqual((self.sent()["model"], Upstream.seen[-1][1]["authorization"]), ("gpt-4o-mini", "Bearer sk-judge"))
        for kw, said in (({"served_by": {"gpt-4o-mini": ["prov-c"]}}, "custom serves each model itself"),
                         ({"simulator_provider": "custom"}, "has no user simulator")):
            with self.subTest(kw=kw), self.assertRaisesRegex(run.Refused, said):
                self.make(bench=judged, **{**own, **kw})

    def test_a_role_names_an_endpoint_by_id_and_each_provider_lists_its_own_models(self):
        judged = dict(self.b, score=dict(self.b["score"], judge={"model": "m-1", "says": "a judge"}))
        env = {"OPENROUTER_API_KEY": "or-test", "MODEL_LAB_API_URL": self.base, "MODEL_LAB_API_KEY": "sk-lab"}
        r = self.make(bench=judged, env=env, judge_provider="custom:LAB")
        # by hand, no --from-run: the named endpoint's own settings
        self.assertEqual((r.upstreams, r.role_providers), ({"judge": (self.base, "sk-lab")}, {"judge": "custom:LAB"}))
        self.assertEqual(cli.run_env("custom:LAB", {"NULLIUS_JUDGE_API_KEY": "k", "NULLIUS_JUDGE_BASE_URL": "u"}, "judge"),
                         {"MODEL_LAB_API_KEY": "k", "MODEL_LAB_API_URL": "u"})
        asked = []
        with mock.patch.object(run.providers, "list_models", lambda p, env, **kw: asked.append(p) or [{"id": "m-1"}]):
            r.known_models()
        self.assertEqual(asked, ["openrouter", "custom:LAB"])                 # m-1 on both: each lists it
        # a pin goes with the name: one called on two providers would reach both, and is refused
        with self.assertRaisesRegex(run.Refused, "m-1: called on the agent's provider and on a role's own"):
            self.make(bench=judged, env=env, judge_provider="custom:LAB", served_by={"m-1": ["prov-a"]})

    def test_the_summary_counts_every_route_of_the_unit(self):
        """A judge on the pinned model, served by another provider than the agent's: the pin does not hold."""
        r = self.make(judge_model="m-1", served_by={"m-1": ["prov-a"]})
        call = lambda who, model="m-1": {"model": model, "status": 200, "reply": {"served_by": who}}
        r.judge_model, r.simulator_model = "m-1", "m-2"
        # the judge's route also got a call before the run gave it its model: sent on as the agent's, it is no judge's call
        routes = {"u0000": [call("Prov A")], "u0000-judge": [call("Prov A", "m-0"), call("Prov Z")], "u0000-simulator": [call("Prov A", "m-2")]}
        rr = mock.Mock(mcp_listeners=[], unit_image="", dir=self.tmp)
        rr.calls.side_effect = lambda tag: routes.get(tag, [])
        driver = mock.Mock()
        driver.request.side_effect = lambda op, **kw: {} if op == "setup" else {"reward": 1}
        with contextlib.ExitStack() as stack:
            for name in ("phase", "said_unit", "note_refusal"):
                stack.enter_context(mock.patch.object(r, name))
            stack.enter_context(mock.patch.object(r, "driver", return_value=driver))
            stack.enter_context(mock.patch.object(r, "unit_relay", return_value=rr))
            stack.enter_context(mock.patch.object(r, "drive_agent", return_value=("answer", None, {})))
            stack.enter_context(mock.patch.object(run.subprocess, "run"))
            stack.enter_context(mock.patch.object(run.progress, "ECHO", None))
            res = r.unit(0, "good")
        self.assertEqual(res["standard"]["served"], {"calls": {"Prov A": 3, "Prov Z": 1}, "unnamed": 0, "held": {"m-1": "unknown"}})
        self.assertEqual(res["agent_result"]["n_model_calls"], 1)          # the tokens and cost: the agent's calls
        self.assertEqual({role: said["calls"] for role, said in res["standard"]["roles"].items()},
                         {"agent": 1, "judge": 1, "simulator": 1})         # and each role's, by its route

    def test_the_benchmarks_own_relay_counts_in_the_job(self):
        r = self.make(served_by={"m-1": ["prov-a"]})
        folder = os.path.join(r.job_dir, ".work", "relay-benchmark")
        os.makedirs(folder)
        with open(os.path.join(folder, "embed-1.jsonl"), "w") as f:
            f.write(json.dumps({"model": "m-1", "status": 200, "reply": {"served_by": "Prov Z"}}) + "\n")
        bench = job.served(r.benchmark_calls(), r.serving)
        job.write_result(r.job_dir, r.name, 0, 1, [{"standard": {"served": {"calls": {"Prov A": 2}, "unnamed": 0, "held": {"m-1": True}}}}],
                         1, served=bench)
        with open(os.path.join(r.job_dir, "result.json")) as f:
            self.assertEqual(json.load(f)["served"], {"calls": {"Prov A": 2, "Prov Z": 1}, "unnamed": 0, "held": {"m-1": "unknown"}})

    def test_the_containers_unit_is_given_the_runs_pin(self):
        with mock.patch.object(container, "unusable", return_value=None):
            r = run.Run(self.b, self.a, model="m-1", provider="openrouter", env={"OPENROUTER_API_KEY": "or-test"}, backend="container",
                        jobs_root=os.path.join(self.tmp, "jobs"), say=lambda s: None, served_by={"m-1": ["prov-a"]})
        r.image, r.setup_driver, r.licences = "img", None, run.Licences(self.b, given={})
        trial = os.path.join(self.tmp, "trial")
        with mock.patch.object(container, "Unit") as unit, mock.patch.object(run.Run, "unit_image", return_value="img"):
            r.unit_relay("u0000", trial, {})
        self.assertEqual(unit.call_args.kwargs["serving"], {"m-1": ["prov-a"]})


class TheRecord(unittest.TestCase):
    def call(self, model, who=None, status=200, error=None):
        reply = {**({"served_by": who} if who else {}), **({"error": error} if error else {})}
        return {"model": model, "status": status, "reply": reply}

    def test_who_served_a_units_calls_and_whether_the_pin_held(self):
        pin = {"m-1": ["google-ai-studio", "prov-b/fp8"], "m-judge": ["prov-c"]}
        self.assertEqual(job.served([self.call("m-1", "Google AI Studio"), self.call("m-1", "Prov B"), self.call("m-1", status=429)], pin),
                         {"calls": {"Google AI Studio": 1, "Prov B": 1}, "unnamed": 0, "held": {"m-1": True, "m-judge": None}})
        self.assertEqual(job.served([self.call("m-1", "Prov Z"), self.call("m-1")], pin)["held"]["m-1"], "unknown")
        self.assertEqual(job.served([self.call("m-1", "Prov B", error={"message": "x"})], pin)["calls"], {})   # failed: not answered
        self.assertEqual(job.served([self.call("m-1", "Prov A")], None), {"calls": {"Prov A": 1}, "unnamed": 0})
        self.assertIsNone(job.served([self.call("m-1", status=429)], None))

    def test_a_name_reads_as_a_slug_by_its_case_and_spaces_alone(self):
        pin = {"m-1": ["prov-a"]}
        for name, held in (("Prov A", True), ("prov-a", True), ("PROV  A", True), ("Prov/A", "unknown"), ("Prov_A", "unknown"),
                           ("Prov.A", "unknown"), ("Prov Ab", "unknown")):
            with self.subTest(name=name):
                self.assertEqual(job.served([self.call("m-1", name)], pin)["held"]["m-1"], held)

    def test_answered_calls_that_name_no_provider_are_counted(self):
        known, unknown = job.served([self.call("m-1", "Prov A")]), job.served([self.call("m-1")])
        self.assertEqual(unknown, {"calls": {}, "unnamed": 1})
        self.assertEqual(job.served_total([{"standard": {"served": known}}, {"standard": {"served": unknown}}, {"standard": {}}]),
                         {"calls": {"Prov A": 1}, "unnamed": 1})
        parts = [{"standard": {"served": {"calls": {"Prov A": 2}, "unnamed": 1, "held": {"m-1": True}}}},
                 {"standard": {"served": {"calls": {"Prov A": 1, "Prov B": 1}, "unnamed": 0, "held": {"m-1": "unknown"}}}}]
        self.assertEqual(job.served_total(parts), {"calls": {"Prov A": 3, "Prov B": 1}, "unnamed": 1, "held": {"m-1": "unknown"}})


class TheReview(unittest.TestCase):

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def test_the_selected_endpoint_of_the_replys_end_is_recorded_never_another(self):
        """The routing facts list the endpoints available: the one marked selected served the reply, never the
        first listed nor one an earlier event's facts marked."""
        events = [{"type": "response.created", "response": {"status": "in_progress", "openrouter_metadata": routing_facts("Prov A")}},
                  {"type": "response.completed", "response": dict(COMPLETED, openrouter_metadata=routing_facts("Prov B", "Prov A", "Prov C"))}]
        facts = relay.reply_facts("/responses", sse(*events), True)
        held = job.served([{"status": 200, "model": "m", "reply": facts}], {"m": ["prov-a"]})["held"]["m"]
        self.assertEqual((facts["served_by"], held), ("Prov B", "unknown"))
        body = dict(RESPONSES, openrouter_metadata=routing_facts("Prov B", "Prov A"))
        self.assertEqual(relay.reply_facts("/responses", json.dumps(body).encode(), False)["served_by"], "Prov B")

    def test_facts_that_mark_no_single_named_endpoint_take_no_earlier_name(self):
        both = routing_facts("Prov A", "Prov X")
        for e in both["endpoints"]["available"]:
            e["selected"] = True
        for meta in (routing_facts(None, "Prov A", "Prov X"), routing_facts(7, "Prov A"), both):
            with self.subTest(meta=meta):
                body = {"choices": [{"message": {"content": "ok"}}], "openrouter_metadata": meta}
                self.assertNotIn("served_by", relay.reply_facts("/chat/completions", json.dumps(body).encode(), False))
                stream = sse({"type": "response.created", "response": {"status": "in_progress", "openrouter_metadata": routing_facts("Prov A")}},
                             {"type": "response.completed", "response": dict(COMPLETED, openrouter_metadata=meta)})
                self.assertNotIn("served_by", relay.reply_facts("/responses", stream, True))
                chunks = sse({"provider": "Prov A", "choices": [{"index": 0, "delta": {"content": "o"}}]},
                             {"choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}], "openrouter_metadata": meta})
                self.assertNotIn("served_by", relay.reply_facts("/chat/completions", chunks, True))

    def test_an_error_keeps_its_stated_fields_alone(self):
        nested = relay.reply_facts("/chat/completions", json.dumps({"error": {"api_key": ["review-only-credential"]}}).encode(), False)
        self.assertNotIn("review-only-credential", json.dumps(nested))
        self.assertEqual(relay.reply_facts("/messages", b'{"type":"message","content":[],"error":{"code":[],"type":{},"message":17}}', False), {})
        self.assertEqual(relay.reply_facts("/chat/completions", b'{"error":{"code":502,"message":"m","detail":{"key":"x"}}}', False),
                         {"error": {"code": 502, "message": "m"}})

    def test_a_merged_job_keeps_each_shards_whole_summary(self):
        """A shard's summary holds its benchmark relay's calls too: a merge made of its trials alone would drop
        them, and an ``unknown`` would read true."""
        pin = {"m": ["prov-a"]}
        trial = {"standard": {"served": job.served([{"status": 200, "model": "m", "reply": {"served_by": "Prov A"}}], pin), "shard_job": "s1"}}
        bench = job.served([{"status": 200, "model": "m", "reply": {"served_by": "Prov B"}}], pin)
        shard = {"name": "s1", "config": {"standard": {"served_by": pin}}, "result": {"served": job.served_total([trial], bench)}}
        self.assertEqual(merge._served([shard], [trial]), shard["result"]["served"])
        old = {"name": "s2", "config": {"standard": {"served_by": pin}}, "result": {}}          # a shard written before: its trials
        self.assertEqual(merge._served([old], [dict(trial, standard=dict(trial["standard"], shard_job="s2"))])["held"], {"m": True})

    def test_the_relays_own_command_refuses_another_provider_and_a_model_it_does_not_send(self):
        key = os.path.join(self.tmp, "key")
        with open(key, "w") as f:
            f.write("review-test-key")
        for base, model, extra in (("https://api.openai.com/v1", "m", []), ("https://openrouter.ai/api/v1", "unused", []),
                                   ("http://127.0.0.1:9/v1", "m", [])):
            with self.subTest(base=base, model=model):
                out = io.StringIO()
                with mock.patch.object(relay, "Relay") as fake, redirect_stdout(out):
                    code = relay.serve(["--base", base, "--model", "m", "--key-file", key, "--record", self.tmp,
                                        "--served-by", model + "=prov-a", *extra])
                self.assertEqual(code, 2)
                self.assertIn("--served-by", json.loads(out.getvalue())["error"])
                fake.assert_not_called()


class TheMerge(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self._home = install.HOME
        install.HOME = os.path.join(self.tmp, "home")
        self.b = dict(definitions.get("benchmark", "fakebench", ROOT), controls={"nop": {"source": "nullius", "from": "nothing said"}})

    def tearDown(self):
        install.HOME = self._home
        shutil.rmtree(self.tmp, ignore_errors=True)

    def shards(self, *pins):
        jobs = [run.run(self.b, definitions.control(self.b, "nop"), model="", provider="openai", jobs_root=os.path.join(self.tmp, "jobs"),
                        env={}, say=lambda s: None, shard=(i, len(pins)), launch="L", name=f"run-shard-{i}of{len(pins)}")
                for i in range(1, len(pins) + 1)]
        for job_dir, pin in zip(jobs, pins):
            path = os.path.join(job_dir, "config.json")
            with open(path) as f:
                cfg = json.load(f)
            cfg["standard"]["served_by"] = pin
            with open(path, "w") as f:
                json.dump(cfg, f)
        return jobs

    def test_shards_of_different_pins_are_refused(self):
        jobs = self.shards({"m-1": ["prov-a"]}, {"m-1": ["prov-b"]})
        with self.assertRaisesRegex(merge.Refused, "serving providers"):
            merge.check(jobs)
        self.assertEqual(merge.check(jobs, force=True)["differ"][0].split(":")[0], "serving providers")
        jobs = self.shards({"m-1": ["prov-a", "prov-b"]}, {"m-1": ["prov-b", "prov-a"]})       # the order is the pin's
        with self.assertRaisesRegex(merge.Refused, "serving providers"):
            merge.check(jobs)


    def test_a_forced_merge_of_different_pins_holds_no_pin(self):
        jobs = self.shards({"m-1": ["prov-a"]}, {"m-1": ["prov-b"]})
        for job_dir, who in zip(jobs, ("Prov A", "Prov B")):
            trial = sorted(d for d in os.listdir(job_dir) if "__u" in d)[0]
            path = os.path.join(job_dir, trial, "result.json")
            with open(path) as f:
                res = json.load(f)
            res["standard"]["served"] = {"calls": {who: 1}, "unnamed": 0, "held": {"m-1": True}}
            with open(path, "w") as f:
                json.dump(res, f)
        out = os.path.join(self.tmp, "merged")
        merge.merge(jobs, out, force=True)
        with open(os.path.join(out, "config.json")) as f:
            self.assertEqual(json.load(f)["standard"]["served_by"], {"m-1": ["prov-a"]})
        with open(os.path.join(out, "result.json")) as f:
            self.assertEqual(json.load(f)["served"], {"calls": {"Prov A": 1, "Prov B": 1}, "unnamed": 0, "held": {"m-1": "unknown"}})


if __name__ == "__main__":
    unittest.main()
