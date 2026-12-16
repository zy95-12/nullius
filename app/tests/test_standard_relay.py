"""The relay passes replies through unchanged, streamed or not, records each
call by its unit, and names a unit's failure the way the classifier reads it.
A driver or Module process answers one JSON line per request."""
from __future__ import annotations

import base64
import http.client
import json
import math
import os
import resource
import shutil
import signal
import socket
import ssl
import struct
import subprocess
import sys
import tempfile
import threading
import time
from unittest import mock
import unittest
import urllib.error
import urllib.request
from concurrent.futures import CancelledError
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from nullius.runs import classify, parse
from nullius.standard.calls import ledger, relay
from nullius.standard.protocols import jsonl
from nullius.standard.runner import job

CHAT = {"choices": [{"message": {"role": "assistant", "content": "hello"}}],
        "usage": {"prompt_tokens": 10, "completion_tokens": 2, "prompt_tokens_details": {"cached_tokens": 4}}}
CHAT_SSE = (b'data: {"choices":[{"delta":{"content":"hel"}}]}\n\n'
            b'data: {"choices":[{"delta":{"content":"lo"}}]}\n\n'
            b'data: {"choices":[],"usage":{"prompt_tokens":7,"completion_tokens":2}}\n\n'
            b'data: [DONE]\n\n')
RESP_SSE = (b'event: response.output_text.delta\ndata: {"type":"response.output_text.delta","delta":"hi"}\n\n'
            b'event: response.completed\ndata: {"type":"response.completed","response":{"output":['
            b'{"type":"function_call","name":"shell","arguments":"{\\"cmd\\":\\"ls\\"}"},'
            b'{"type":"message","content":[{"type":"output_text","text":"hi"}]}],'
            b'"usage":{"input_tokens":20,"output_tokens":5,"input_tokens_details":{"cached_tokens":10}}}}\n\n')

RESP_FAILED = json.dumps({"object": "response", "id": "gen-1", "status": "failed", "output": [], "usage": None,
                          "error": {"code": "server_error", "message": "the request said x"}}).encode()
RESP_FAILED_SSE = (b'event: response.failed\ndata: {"type":"response.failed","response":{"status":"failed","output":[],'
                   b'"error":{"code":"server_error","message":"the request said x"}}}\n\n')
RESP_INCOMPLETE = json.dumps({"object": "response", "status": "incomplete", "output": [],
                              "incomplete_details": {"reason": "max_output_tokens"},
                              "usage": {"input_tokens": 30, "output_tokens": 8}}).encode()

PACE = 0.3                                   # the pause before each token of a paced stream

HOLLOW = {"hollow": json.dumps({"id": "gen-1", "provider": "Minimax", "model": "m"}).encode(),
          "hollow-error": json.dumps({"id": "gen-1", "error": {"code": 502, "message": "the request said x"}}).encode(),
          "hollow-429": json.dumps({"id": "gen-1", "error": {"code": 429, "message": "the request said x"}}).encode(),
          "hollow-402": json.dumps({"id": "gen-1", "error": {"code": 402, "message": "the request said x"}}).encode(),
          "hollow-404": json.dumps({"id": "gen-1", "error": {"code": 404, "message": "the request said x"}}).encode(),
          "count": json.dumps({"input_tokens": 12}).encode(), "no-choice": json.dumps({"choices": []}).encode(),
          "list": json.dumps([{"index": 0, "score": 0.9}]).encode(),          # a rerank server's
          "not-json": b"<html>the request said x</html>"}


class Upstream(BaseHTTPRequestHandler):
    seen = []

    def log_message(self, *a):
        pass

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        Upstream.seen.append((self.path, self.headers.get("Authorization"), body))
        mode = body.get("mode")
        if mode in ("slow", "hang"):
            time.sleep(0.5 if mode == "slow" else 10)
        if mode == "progress-test":
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            self.wfile.write(CHAT_SSE[:8])
            self.wfile.flush()
            self.server.finish_progress.wait(10)
            self.wfile.write(CHAT_SSE[8:])
            return
        if mode == "429":
            self.reply(429, b'{"error":{"message":"Rate limit reached"}}', "application/json")
        elif mode == "unsupported-native-tools":
            self.reply(400, json.dumps({"error": {"message": "Invalid Anthropic Messages API request",
                       "metadata": {"raw": [{"path": ["tools", 0, "type"], "message": "Unknown server-tool shorthand"}]}}}).encode(), "application/json")
        elif mode == "401":
            self.reply(401, b'{"error":{"message":"Incorrect API key"}}', "application/json")
        elif mode == "no-usage":
            self.reply(200, b'{"choices":[{"message":{"role":"assistant","content":"hello"}}]}', "application/json")
        elif mode in ("400", "413", "422"):
            self.reply(int(mode), b'{"error":{"message":"could not process image"}}', "application/json")
        elif mode in ("cut", "short"):
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header(*(("Transfer-Encoding", "chunked") if mode == "cut" else ("Content-Length", str(len(CHAT_SSE) + 9))))
            self.end_headers()
            self.wfile.write(b"%x\r\n%s\r\n" % (len(CHAT_SSE), CHAT_SSE) if mode == "cut" else CHAT_SSE)
        elif mode == "stall":                    # a stream stalled midway, its connection closed after it (nginx's last reply on one)
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Transfer-Encoding", "chunked")
            self.send_header("Connection", "close")
            self.end_headers()
            first = CHAT_SSE.split(b"\n\n")[0] + b"\n\n"
            self.wfile.write(b"%x\r\n%s\r\n" % (len(first), first))
            self.wfile.flush()
            time.sleep(10)
        elif mode == "paced":                    # a role, then a pause before each of the two tokens
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("X-Request-Id", "req-7")
            self.end_headers()
            self.wfile.write(b'data: {"id":"chatcmpl-7","choices":[{"delta":{"role":"assistant","content":""}}]}\n\n')
            for event in CHAT_SSE.split(b"\n\n")[:2]:
                time.sleep(PACE)
                self.wfile.write(event + b"\n\n")
            self.wfile.write(b"\n\n".join(CHAT_SSE.split(b"\n\n")[2:]))
        elif mode in HOLLOW:
            self.reply(200, HOLLOW[mode], "application/json", *[("X-Generation-Id", "gen-1")] * (mode == "not-json"),
                       ("Retry-After", "30"))
        elif self.path.endswith("/responses") and mode == "failed":
            self.reply(200, RESP_FAILED, "application/json")
        elif self.path.endswith("/responses") and mode == "failed-sse":
            self.reply(200, RESP_FAILED_SSE, "text/event-stream")
        elif self.path.endswith("/responses") and mode == "incomplete":
            self.reply(200, RESP_INCOMPLETE, "application/json")
        elif self.path.endswith("/responses"):
            self.reply(200, RESP_SSE, "text/event-stream")
        elif body.get("stream"):
            self.reply(200, CHAT_SSE, "text/event-stream")
        else:
            self.reply(200, json.dumps(CHAT).encode(), "application/json")

    def reply(self, status, body, kind, *headers):
        try:
            self.send_response(status)
            for header in (("Content-Type", kind),) + headers:
                self.send_header(*header)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        except OSError:
            pass                                 # the relay hung up first: a test of a reply that never came


class RelayTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.up = ThreadingHTTPServer(("127.0.0.1", 0), Upstream)
        threading.Thread(target=cls.up.serve_forever, daemon=True).start()
        cls.tmp = tempfile.mkdtemp()
        cls.relay = relay.Relay(f"http://127.0.0.1:{cls.up.server_address[1]}/v1", "sk-real", cls.tmp,
                                prices={"m": {"input": 1.0, "cached": 0.1, "output": 10.0}}).start()

    @classmethod
    def tearDownClass(cls):
        cls.relay.stop()
        cls.up.shutdown()

    def post(self, tag, path, body):
        req = urllib.request.Request(self.relay.url(tag) + path, data=json.dumps(body).encode(),
                                     headers={"Content-Type": "application/json", "Authorization": "Bearer " + relay.PLACEHOLDER_KEY})
        try:
            with urllib.request.urlopen(req) as r:
                return r.status, r.read()
        except urllib.error.HTTPError as e:
            self.retry_after = e.headers.get("Retry-After")
            return e.code, e.read()

    def test_a_units_agent_is_refused_past_its_cap_on_model_calls(self):
        """``max_calls`` counts the answered calls of a unit's agent route alone: a refused
        call (a 429) is not one, its judge's and simulated user's never are, and past the cap
        the next call is the relay's own 402, which the unit ends with as the agent's."""
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, True)
        r = relay.Relay(f"http://127.0.0.1:{self.up.server_address[1]}/v1", "sk-real", tmp, max_calls=2).start()
        self.addCleanup(r.stop)

        def post(tag, body):
            req = urllib.request.Request(r.url(tag) + "/chat/completions", data=json.dumps(body).encode(),
                                         headers={"Content-Type": "application/json"})
            try:
                with urllib.request.urlopen(req) as got:
                    return got.status, got.read()
            except urllib.error.HTTPError as e:
                return e.code, e.read()
        ask = {"model": "m", "messages": [{"role": "user", "content": "hi"}]}
        self.assertEqual(post("u0007", dict(ask, mode="429"))[0], 429)          # refused upstream: not counted
        self.assertEqual([post("u0007", ask)[0] for _ in range(2)], [200, 200])
        for side in ("u0007-judge", "u0007-simulator"):                          # never the agent's
            self.assertEqual(post(side, ask)[0], 200)
        status, body = post("u0007", ask)
        self.assertEqual(status, 402)
        self.assertEqual(json.loads(body)["error"]["code"], "unit_call_cap")
        self.assertEqual(post("u0008", ask)[0], 200)                             # another unit counts its own
        kind, said = relay.failure(r.calls("u0007"))
        self.assertEqual(kind, relay.CALLS_ERROR)
        self.assertIn("cap of 2 model calls", said)
        self.assertEqual(classify.from_verdict(kind, None), classify.AGENT_ERROR)

    def test_calls_arriving_at_once_are_all_answered(self):
        """Sixty-four callers connect in the same instant: each waits to be accepted, none is reset."""
        class Wide(ThreadingHTTPServer):
            request_queue_size = 128             # the endpoint is never the narrow place

        up, tmp = Wide(("127.0.0.1", 0), Upstream), tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, True)
        self.addCleanup(up.server_close)
        self.addCleanup(up.shutdown)
        threading.Thread(target=up.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()
        r = relay.Relay(f"http://127.0.0.1:{up.server_address[1]}/v1", "sk-real", tmp).start()
        self.addCleanup(r.stop)
        go, got = threading.Event(), []

        def call(i):
            req = urllib.request.Request(r.url(f"u{i}") + "/chat/completions", headers={"Content-Type": "application/json"},
                                         data=json.dumps({"model": "m", "messages": [{"role": "user", "content": "hi"}]}).encode())
            go.wait()
            try:
                with urllib.request.urlopen(req, timeout=30) as answer:
                    got.append(answer.status)
            except OSError as e:
                got.append(str(e))
        callers = [threading.Thread(target=call, args=(i,)) for i in range(64)]
        for c in callers:
            c.start()
        go.set()
        for c in callers:
            c.join()
        self.assertEqual(got, [200] * 64)

    def test_plain_reply_passes_through_and_the_real_key_goes_out(self):
        status, body = self.post("u1", "/chat/completions", {"model": "m", "messages": [{"role": "user", "content": "hi"}]})
        self.assertEqual((status, json.loads(body)), (200, CHAT))
        path, auth, _ = Upstream.seen[-1]
        self.assertEqual((path, auth), ("/v1/chat/completions", "Bearer sk-real"))
        rec = self.relay.calls("u1")[-1]
        self.assertEqual(rec["reply"]["text"], "hello")
        self.assertEqual(rec["reply"]["usage"], {"input": 10, "output": 2, "cached": 4, "reasoning": 0})
        self.assertAlmostEqual(rec["cost_usd"], (6 * 1.0 + 4 * 0.1 + 2 * 10.0) / 1e6)
        self.assertEqual(rec["cost_from"], "estimate")

    def test_a_model_is_priced_by_exactly_its_name(self):
        """``m`` has a price; a model whose name only starts with it is another model, and has no cost."""
        status, _ = self.post("u1x", "/chat/completions", {"model": "m-large", "messages": [{"role": "user", "content": "hi"}]})
        self.assertEqual(status, 200)
        rec = self.relay.calls("u1x")[-1]
        self.assertEqual(rec["model"], "m-large")
        self.assertNotIn("cost_usd", rec)
        self.assertNotIn("cost_from", rec)

    def test_streamed_chat_is_passed_byte_for_byte_and_read_whole(self):
        status, body = self.post("u2", "/chat/completions", {"model": "m", "stream": True, "messages": []})
        self.assertEqual(body, CHAT_SSE)
        self.assertTrue(Upstream.seen[-1][2]["stream_options"]["include_usage"])   # asked so the stream says its tokens
        rec = self.relay.calls("u2")[-1]
        self.assertEqual(rec["reply"]["text"], "hello")
        self.assertEqual(rec["reply"]["usage"]["input"], 7)
        self.post("u2n", "/chat/completions", {"model": "m", "stream": True, "stream_options": None, "messages": []})
        self.assertEqual(Upstream.seen[-1][2]["stream_options"], {"include_usage": True})   # null is no options

    def test_a_request_of_the_wrong_shape_is_answered_400_unsent(self):
        """A model that is no name, stream options that are no object, a length that is no
        number of bytes: each a 400 saying which, at once, held open or not."""
        sent = len(Upstream.seen)
        for body in ({"model": ["m"], "messages": []}, {"model": {"id": "m"}, "messages": []},
                     {"model": "m", "stream": True, "stream_options": "x", "messages": []}):
            status, said = self.post("ushape", "/chat/completions", body)
            self.assertEqual(status, 400, body)
            self.assertIn(b"not ", said)
        for length in ("abc", "-1"):
            with socket.create_connection(self.relay.server.server_address[:2], timeout=5) as s:
                s.sendall(f"POST /ushape/v1/chat/completions HTTP/1.1\r\nHost: x\r\nContent-Length: {length}\r\n\r\n{{}}".encode())
                self.assertTrue(s.recv(4096).startswith(b"HTTP/1.0 400 "), length)
        self.assertEqual(len(Upstream.seen), sent)
        self.assertEqual(self.relay.calls("ushape"), [])

    def test_a_streamed_reply_is_timed_as_it_arrives_and_one_not_streamed_says_none(self):
        self.post("ut", "/chat/completions", {"model": "m", "stream": True, "mode": "paced", "messages": []})
        rec = self.relay.calls("ut")[-1]
        self.assertGreaterEqual(rec["ttft"], PACE)                 # the role is no output: the first token came after the pause
        self.assertLess(rec["ttft"], rec["t1"] - rec["t0"])
        self.assertGreater(rec["tpot"], PACE / 3)                  # the second of its two tokens: a pause after the first
        self.assertLess(rec["ttfb"], PACE)                         # its headers came before any token
        self.assertEqual((rec["pieces"], rec["reasoning_time"]), (2, None))
        self.assertGreater(rec["stall"], PACE / 3)                 # the pause between its two tokens
        self.assertEqual((rec["request_id"], rec["reply"]["id"]), ("req-7", "chatcmpl-7"))     # the provider's names for it
        self.post("ut", "/chat/completions", {"model": "m", "messages": []})
        rec = self.relay.calls("ut")[-1]
        self.assertEqual({k: rec[k] for k in relay.TIMED}, dict.fromkeys(relay.TIMED))   # arrived whole: said, and never 0
        self.post("ut", "/chat/completions", {"model": "m", "mode": "429", "messages": []})
        self.assertNotIn("ttft", self.relay.calls("ut")[-1])        # no reply at all

    def test_inflight_evidence_is_visible_before_the_completed_call(self):
        tag = "progress1"
        self.up.finish_progress = threading.Event()
        req = urllib.request.Request(self.relay.url(tag) + "/chat/completions",
                                     data=json.dumps({"model": "m", "mode": "progress-test", "stream": True}).encode())
        def evidence():
            return [json.loads(line) for line in relay.pending_calls(self.tmp, tag, self.relay.calls(tag)).splitlines()]

        with urllib.request.urlopen(req, timeout=10) as response:
            try:
                self.assertEqual(response.read(8), CHAT_SSE[:8])
                self.assertEqual(self.relay.calls(tag), [])
                events = evidence()
                self.assertEqual(len(events), 1)
                self.assertEqual(events[0]["outcome"], "unknown")
                self.assertGreaterEqual(events[0]["elapsed"], 0)
                self.assertEqual(set(events[0]), {"call_id", "t0", "elapsed", "outcome"})
                self.assertEqual(relay.pending_calls(self.tmp, tag, events), "")
            finally:
                self.up.finish_progress.set()
            self.assertEqual(response.read(), CHAT_SSE[8:])
        self.assertEqual(evidence(), [])
        self.assertEqual([c["t0"] for c in self.relay.calls(tag)], [events[0]["t0"]])

    def test_a_stream_cut_off_after_its_headers_is_a_failed_call(self):
        for mode in ("cut", "short"):
            self.post("u" + mode, "/chat/completions", {"model": "m", "stream": True, "mode": mode, "messages": []})
            self.assertEqual(relay.pending_calls(self.tmp, "u" + mode, self.relay.calls("u" + mode)), "")
            rec = self.relay.calls("u" + mode)[-1]
            self.assertEqual(rec["status"], 502)
            self.assertIn("cut off", rec["error"])
            self.assertEqual(rec["reply"]["usage"]["input"], 7)
            self.assertEqual(job._usage_total([rec])["cost"], rec["cost_usd"])
            self.assertNotIn("ttft", rec)        # no answer: nothing to time

    def test_a_refused_call_keeps_each_inline_image_by_its_type_wholeness_and_size_alone(self):
        png = base64.b64encode(b"\x89PNG\r\n\x1a\n" + b"x" * 20 + b"IEND\xaeB`\x82\n").decode()
        cut = base64.b64encode(b"\x89PNG\r\n\x1a\n" + b"x" * 20).decode()
        jpeg = base64.b64encode(b"\xff\xd8\xff" + b"y" * 9 + b"\xff\xd9tail").decode()
        webp = base64.b64encode(b"RIFF" + (12).to_bytes(4, "little") + b"WEBPVP8 " + b"z" * 4 + b"\n").decode()
        image = lambda kind, data: {"type": "image", "source": {"type": "base64", "media_type": kind, "data": data}}
        content = [image("image/png", png), image("image/png", cut), image("image/gif", "not base64!"),
                   {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{jpeg}"}},
                   {"type": "input_image", "image_url": f"data:image/webp;base64,{webp}"},
                   {"type": "image_url", "image_url": {"url": "https://example.com/a.png"}}, {"type": "text", "text": "grade"}]
        sent = [{"type": "image/png", "is": "image/png", "bytes": len(png)}, {"type": "image/png", "is": None, "bytes": len(cut)},
                {"type": "image/gif", "is": None, "bytes": 11}, {"type": "image/jpeg", "is": "image/jpeg", "bytes": len(jpeg)},
                {"type": "image/webp", "is": "image/webp", "bytes": len(webp)}]
        for mode in ("400", "413", "422", "429", None):
            self.post("img", "/messages", {"model": "m", "mode": mode, "messages": [{"role": "user", "content": content}]})
            rec = self.relay.calls("img")[-1]
            with self.subTest(mode):
                self.assertEqual(rec.get("images"), sent if mode in ("400", "413", "422") else None)
                self.assertFalse(any(data in json.dumps(rec) for data in (png, cut, jpeg, webp)))

    def test_a_200_to_a_model_call_with_no_reply_is_a_502_said_by_its_kind_alone(self):
        for mode, path, code, said, kind in (
                ("hollow", "/messages", 502, "no reply", "NetworkConnectionError"),
                ("hollow", "/chat/completions", 502, "no reply", "NetworkConnectionError"),
                ("hollow", "/responses", 502, "no reply", "NetworkConnectionError"),
                ("hollow-error", "/messages", 502, "an error 502", "NetworkConnectionError"),
                ("hollow-429", "/messages", 429, "an error 429", "RateLimitError"),
                ("hollow-404", "/completions", 502, "an error 404", "NetworkConnectionError"),
                ("hollow-402", "/messages", 402, "an error 402", "ApiUsageLimitError"),
                ("not-json", "/messages", 502, "no reply", "NetworkConnectionError")):
            tag = f"uh-{mode}{path.replace('/', '-')}"
            status, body = self.post(tag, path, {"model": "m", "mode": mode, "messages": []})
            rec = self.relay.calls(tag)[-1]
            self.assertEqual(self.retry_after, "30")
            with self.subTest(mode=mode, path=path):
                self.assertEqual((status, rec["status"]), (code, code))
                self.assertEqual(json.loads(body)["error"]["message"], f"the endpoint answered 200 with {said}")
                self.assertEqual(rec["error"], f"HTTP {code}: the endpoint answered 200 with {said}")
                self.assertEqual(rec["answered"], 200)
                self.assertFalse({"reply", "cost_usd"} & set(rec))
                self.assertNotIn("the request said", json.dumps(rec))
                self.assertEqual(relay.failure([rec], agent=True)[0], kind)
        self.assertEqual(self.post("uk-asked-stream", "/messages", {"model": "m", "mode": "hollow", "stream": True,
                                                                     "messages": []}), (200, HOLLOW["hollow"]))
        for mode, path in (("count", "/messages/count_tokens"), ("no-choice", "/chat/completions"), ("hollow", "/models"),
                           ("hollow", "/threads/t1/messages")):
            tag = f"uk-{mode}{path.replace('/', '-')}"
            status, body = self.post(tag, path, {"model": "m", "mode": mode, "messages": []})
            with self.subTest(path):
                self.assertEqual((status, body), (200, HOLLOW[mode]))
                self.assertEqual(self.relay.calls(tag)[-1]["status"], 200)
                self.assertNotIn("answered", self.relay.calls(tag)[-1])

    def test_streamed_responses_read_from_the_completed_event(self):
        with mock.patch.object(relay, "json", wraps=json) as decoder:
            status, body = self.post("u3", "/responses", {"model": "m", "stream": True, "input": "x"})
        self.assertEqual(body, RESP_SSE)
        # Accounting, timing and the reply record share one decode per event.
        decoded = [json.loads(call.args[0]) for call in decoder.loads.call_args_list]
        self.assertEqual([ev for ev in decoded if "type" in ev],
                         [json.loads(line[5:]) for line in body.splitlines() if line.startswith(b"data:")])
        rec = self.relay.calls("u3")[-1]
        self.assertEqual(rec["pieces"], 1)
        self.assertEqual(rec["reply"]["text"], "hi")
        self.assertEqual(rec["reply"]["tool_calls"][0]["name"], "shell")
        self.assertEqual(rec["reply"]["usage"]["cached"], 10)

    def test_a_failed_response_with_no_usage_costs_nothing(self):
        for tag, mode in (("uf1", "failed"), ("uf2", "failed-sse")):
            status, _ = self.post(tag, "/responses", {"model": "m", "mode": mode, "input": "x", "stream": mode == "failed-sse"})
            self.assertEqual(status, 200)
            rec = self.relay.calls(tag)[-1]
            self.assertEqual((rec["reply"]["end"], rec["reply"]["error"]["code"]), ("failed", "server_error"))
            self.assertEqual((rec["cost_usd"], rec["cost_from"]), (0.0, "failed"))
        failed = {"status": 200, "cost_usd": 0.0, "cost_from": "failed"}
        self.assertEqual(job._usage_total([failed, {"status": 200}])["cost"], None)
        self.assertEqual({k: job._usage_total([failed, {"status": 200, "cost_usd": 0.5, "cost_from": "provider"}])[k]
                          for k in ("cost", "cost_from")}, {"cost": 0.5, "cost_from": "provider"})

    def test_an_incomplete_response_is_priced_from_its_usage(self):
        self.post("uf3", "/responses", {"model": "m", "mode": "incomplete", "input": "x"})
        rec = self.relay.calls("uf3")[-1]
        self.assertTrue(rec["reply"]["end"].startswith("incomplete"))
        self.assertEqual(rec["cost_from"], "estimate")
        self.assertGreater(rec["cost_usd"], 0)

    def test_a_unit_that_ended_on_429_is_rate_limited(self):
        status, _ = self.post("u4", "/chat/completions", {"model": "m", "mode": "429"})
        self.assertEqual(status, 429)
        exc, said = relay.failure(self.relay.calls("u4"))
        self.assertEqual(classify.from_verdict(exc, None), classify.RATE_LIMITED)
        self.assertIn("Rate limit", said)

    def test_nested_tool_validation_failure_marks_a_permanent_refusal(self):
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, True)
        r = relay.Relay(self.relay.base, "k", folder).start()
        self.addCleanup(r.stop)
        req = urllib.request.Request(r.url("u0-simulator") + "/messages", data=json.dumps(
            {"model": "m", "mode": "unsupported-native-tools"}).encode(), headers={"Content-Type": "application/json"})
        with self.assertRaises(urllib.error.HTTPError) as caught:
            urllib.request.urlopen(req)
        self.assertEqual(caught.exception.code, 400)
        self.assertTrue(r.calls("u0-simulator")[0]["permanent"])
        kind, reason = relay.fatal(folder)
        self.assertEqual(kind, "ApiError")
        self.assertIn("u0-simulator", reason)
        self.assertNotIn("metadata", reason)

    def test_a_refused_key_is_infrastructure(self):
        self.post("u5", "/chat/completions", {"model": "m", "mode": "401"})
        exc, _ = relay.failure(self.relay.calls("u5"))
        self.assertEqual(classify.from_verdict(exc, None), classify.API_ERROR)

    def test_a_failure_the_agent_recovered_from_is_not_the_units(self):
        self.post("u6", "/chat/completions", {"model": "m", "mode": "429"})
        self.post("u6", "/chat/completions", {"model": "m", "messages": []})
        self.assertIsNone(relay.failure(self.relay.calls("u6")))

    def test_bad_tag_is_refused(self):
        with self.assertRaises(ValueError):
            self.relay.url("../x")

    def test_an_advertised_address_is_what_url_hands_out(self):
        r = relay.Relay(self.relay.base, "k", tempfile.mkdtemp())
        r.public = "http://relay:8080"
        r.start(host="127.0.0.1", port=0)
        try:
            self.assertEqual(r.url("u7"), "http://relay:8080/u7/v1")
        finally:
            r.stop()


def _past_descriptor_1023(test):
    """Descriptors held until the next one is past 1023, which select.select refuses, as in a busy local
    run whose units' relays share one process; given back at the test's end."""
    soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
    if soft < 2048:
        try:
            resource.setrlimit(resource.RLIMIT_NOFILE, (2048, hard))
        except (ValueError, OSError):
            test.skipTest("no descriptor past 1023 here")
        test.addCleanup(resource.setrlimit, resource.RLIMIT_NOFILE, (soft, hard))
    held = []
    test.addCleanup(lambda: [os.close(fd) for fd in held])
    while not held or held[-1] < 1024:
        held.append(os.open(os.devnull, os.O_RDONLY))


class LatencyTest(unittest.TestCase):
    """``relay.latency``: the request goes out at 0 and each event arrives alone, a second after the one before."""

    def timed(self, events, usage, reads=None, at=None, headers=None):
        """``reads``: the stream's reads; ``at``: when each event arrives alone, else a second after the one before."""
        body = b"".join(b"data: " + json.dumps(e).encode() + b"\n\n" for e in events)
        ends, end = [], 0
        for e in events:
            end += len(b"data: " + json.dumps(e).encode() + b"\n\n")
            ends.append(end)
        marks = list(zip(ends, at or [float(i) for i in range(1, len(ends) + 1)])) if reads is None else reads
        return relay.latency(0.0, body, marks, usage, headers)

    def test_the_first_token_is_the_first_output_and_the_rest_share_the_time_after_it(self):
        chat = lambda **delta: {"choices": [{"delta": delta}]}
        thought = [chat(role="assistant"), chat(reasoning_content="hm"), chat(reasoning="hm"), chat(content="a"),
                   chat(tool_calls=[{"index": 0, "function": {"name": "ls"}}])]
        cases = {
            # a role and a usage are no output: tokens at 2, 3 and 4
            "chat": ([chat(role="assistant", content=""), chat(content="a"), chat(content="b"), chat(content="c"),
                      {"choices": [], "usage": {}}], {"output": 3}, (2.0, 1.0)),
            # reasoning that is streamed and not counted apart is output: all ten tokens came from 2 to 5
            "chat, reasoning streamed": (thought, {"output": 10}, (2.0, round(3 / 9, 6))),
            # counted apart or not, reasoning that is streamed is timed with the rest
            "chat, reasoning streamed and counted": (thought, {"output": 10, "reasoning": 7}, (2.0, round(3 / 9, 6))),
            # reasoning counted that the stream gives no sign of came before the first token: the three others came from 2 to 4
            "chat, reasoning counted and never shown": ([chat(role="assistant"), chat(content="a"), chat(content="b"), chat(content="c")],
                                                        {"output": 10, "reasoning": 7}, (2.0, 1.0)),
            # reasoning that is hidden began when the reply announced it: all ten tokens came from 2 to 6
            "responses, reasoning hidden": ([{"type": "response.created"}, {"type": "response.output_item.added", "item": {"type": "reasoning"}},
                                             {"type": "response.output_item.done", "item": {"type": "reasoning"}},
                                             {"type": "response.output_text.delta", "delta": "a"}, {"type": "response.output_text.delta", "delta": "b"},
                                             {"type": "response.output_item.done", "item": {"type": "message"}}, {"type": "response.completed"}],
                                            {"output": 10, "reasoning": 7}, (4.0, round(4 / 9, 6))),
            "messages": ([{"type": "message_start"}, {"type": "content_block_start", "content_block": {"type": "text", "text": ""}},
                          {"type": "ping"}, {"type": "content_block_delta", "delta": {"type": "thinking_delta", "thinking": "hm"}},
                          {"type": "content_block_delta", "delta": {"type": "signature_delta", "signature": "x"}},
                          {"type": "content_block_delta", "delta": {"type": "text_delta", "text": "a"}},
                          {"type": "content_block_stop"}, {"type": "message_delta", "usage": {}}], {"output": 5}, (4.0, 0.5)),
            # hidden and not counted apart, the same: all forty tokens came from its announcement at 1 to 4
            "messages, reasoning hidden": ([{"type": "content_block_start", "content_block": {"type": "thinking", "thinking": ""}},
                                            {"type": "content_block_delta", "delta": {"type": "signature_delta", "signature": "x"}},
                                            {"type": "content_block_delta", "delta": {"type": "text_delta", "text": "a"}},
                                            {"type": "content_block_delta", "delta": {"type": "text_delta", "text": "b"}}],
                                           {"output": 40}, (3.0, round(3 / 39, 6))),
            # one piece, or no token count: a first token, and no time per token
            "one piece": ([chat(content="all of it"), {"choices": [], "usage": {}}], {"output": 5}, (1.0, None)),
            "no usage": ([chat(content="a"), chat(content="b")], None, (1.0, None)),
            "no output": ([chat(role="assistant"), {"error": {"message": "x"}}], {"output": 0}, (None, None)),
            # an event of the wrong shape is no piece, and the others are still timed: tokens at 1, 4 and 5
            "an event of the wrong shape": ([chat(content="a"), {"type": "response.output_item.added", "item": "x"}, {"choices": 5},
                                             chat(content="b"), chat(content="c")], {"output": 3}, (1.0, 2.0)),
            # Gemini's own: a thought at 1, text at 2, a tool call at 3, and an end that says nothing: ten tokens from 1 to 3
            "gemini": ([{"candidates": [{"content": {"parts": [{"text": "hm", "thought": True}]}}]},
                        {"candidates": [{"content": {"parts": [{"text": "a"}]}}]},
                        {"candidates": [{"content": {"parts": [{"functionCall": {"name": "ls", "args": {}}}]}}]},
                        {"candidates": [{"content": {"parts": [{"text": ""}]}, "finishReason": "STOP"}], "usageMetadata": {}}],
                       {"output": 10, "reasoning": 3}, (1.0, round(2 / 9, 6))),
        }
        for name, (events, usage, want) in cases.items():
            with self.subTest(name):
                got = self.timed(events, usage)
                self.assertEqual((got["ttft"], got["tpot"]), want)

    def test_an_event_arrives_with_the_read_that_ends_its_line_and_a_reply_not_streamed_says_none(self):
        events = [{"choices": [{"delta": {"content": "a"}}]}, {"choices": [{"delta": {"content": "b"}}]}]
        whole = len(b"".join(b"data: " + json.dumps(e).encode() + b"\n\n" for e in events))
        # the first read stops inside the first event, the second inside the second
        got = self.timed(events, {"output": 2}, reads=[(10, 1.0), (whole // 2 + 10, 2.0), (whole, 3.0)])
        self.assertEqual((got["ttft"], got["tpot"]), (2.0, 1.0))
        alone = b"".join(b"data: " + json.dumps(e).encode() + b"\r\r" for e in events)      # lines a CR alone ends, as the relay reads a stream's
        got = relay.latency(0.0, alone, [(len(alone) // 2, 1.0), (len(alone), 2.0)], {"output": 2})
        self.assertEqual((got["ttft"], got["tpot"]), (1.0, 1.0))
        # two reads an instant apart: a time per token that rounds to nothing is none, never 0
        self.assertEqual(self.timed(events, {"output": 2000}, reads=[(whole // 2, 1.0), (whole, 1.0000001)])["tpot"], None)
        self.assertEqual(self.timed(events, {"output": 2}, reads=[]), dict.fromkeys(relay.TIMED))
        self.assertEqual(relay.latency(0.0, b"data: 7\n\ndata: [1]\n\n", [(20, 1.0)], {"output": 2}), dict.fromkeys(relay.TIMED))
        deep = b"data: " + b"[" * 100_000 + b"\n\n"            # an event no reader can read still says when its headers came
        self.assertEqual(relay.latency(0.0, deep, [(len(deep), 1.0)], None, 0.25), dict(dict.fromkeys(relay.TIMED), ttfb=0.25))

    def test_a_reply_says_when_its_headers_came_how_long_it_reasoned_its_longest_wait_and_its_pieces(self):
        chat = lambda **delta: {"choices": [{"delta": delta}]}
        events = [chat(role="assistant"), chat(reasoning_content="hm"), chat(reasoning_content="hm"), chat(content="a"), chat(content="b")]
        got = self.timed(events, {"output": 4}, at=[1.0, 2.0, 2.5, 6.0, 6.5], headers=0.25)
        # reasoning from 2 to the first output at 6, the longest wait between them, a role is no piece
        self.assertEqual({k: got[k] for k in ("ttfb", "ttft", "reasoning_time", "stall", "pieces")},
                         {"ttfb": 0.25, "ttft": 2.0, "reasoning_time": 4.0, "stall": 3.5, "pieces": 4})
        # reasoning the reply announces at 1 and first shows at 3 began at 1: five seconds to the first output, ten tokens from 1 to 7
        late = [{"type": "response.output_item.added", "item": {"type": "reasoning"}}, {"type": "response.reasoning_summary_text.delta", "delta": "hm"},
                {"type": "response.output_text.delta", "delta": "a"}, {"type": "response.output_text.delta", "delta": "b"}]
        got = self.timed(late, {"output": 11, "reasoning": 8}, at=[1.0, 3.0, 6.0, 7.0])
        self.assertEqual((got["ttft"], got["reasoning_time"], got["tpot"], got["pieces"]), (3.0, 5.0, 0.6, 3))
        # output first, or alone: no reasoning to time; one piece, or all at one instant: no wait, said and never 0
        self.assertIsNone(self.timed(events[3:] + events[1:3], {"output": 4}, headers=0.25)["reasoning_time"])
        self.assertEqual([self.timed(events[3:4], {"output": 1})[k] for k in ("stall", "pieces")], [None, 1])
        self.assertIsNone(self.timed(events[3:], {"output": 2}, at=[1.0, 1.0])["stall"])
        self.assertIsNone(self.timed(events, {"output": 4}, reads=[], headers=0.25)["ttfb"])       # not streamed

    def test_a_reply_says_its_own_id_and_what_its_server_took(self):
        vllm = {"id": "chatcmpl-9", "choices": [], "usage": {"prompt_tokens": 5, "completion_tokens": 3},
                "metrics": {"time_to_first_token_ms": 35.2, "generation_time_ms": 410.0, "queue_time_ms": 0.4, "mean_itl_ms": 20.5,
                            "tokens_per_second": 44.9}}
        stream = b'data: {"id":"chatcmpl-9","choices":[{"delta":{"content":"a"}}]}\n\ndata: ' + json.dumps(vllm).encode() + b"\n\n"
        want = {"queue": 0.0004, "ttft": 0.0352, "generation": 0.41, "itl": 0.0205}
        self.assertEqual({k: relay.reply_facts("/chat/completions", stream, True).get(k) for k in ("id", "timing")},
                         {"id": "chatcmpl-9", "timing": want})
        groq = {"id": "chatcmpl-1", "choices": [{"message": {"content": "a"}, "finish_reason": "stop"}],
                "usage": {"queue_time": 0.02, "prompt_time": 0.003, "completion_time": 0.25, "total_time": 0.253, "completion_tokens": "x"}}
        self.assertEqual(relay.reply_facts("/chat/completions", json.dumps(groq).encode(), False)["timing"],
                         {"queue": 0.02, "prompt": 0.003, "completion": 0.25, "total": 0.253})
        # a Responses object's, a message's; an id that is no name and a time that is no number are left out
        done = b'data: ' + json.dumps({"type": "response.completed", "response": {"id": "resp_1", "status": "completed",
                                                                                 "metrics": {"queue_time_ms": True}}}).encode() + b"\n\n"
        self.assertEqual(relay.reply_facts("/responses", done, True), {"end": "completed", "id": "resp_1"})
        start = b'data: ' + json.dumps({"type": "message_start", "message": {"id": "msg 1"}}).encode() + b"\n\n"
        self.assertEqual(relay.reply_facts("/messages", start, True), {})

    def test_a_trial_says_its_calls_latency_over_those_that_measured_it(self):
        calls = [{"t0": 0.0, "t1": 1.0 * i, "ttft": 0.1 * i, "tpot": 0.01 * i, "ttfb": 0.01, "stall": 0.2, "reasoning_time": None, "pieces": 9}
                 for i in range(1, 11)] + [{"t0": 0.0, "t1": 3.0, "ttft": 2.0, "tpot": None, "reasoning_time": 1.5},
                                           {"t0": 5.0, "t1": 9.0, "ttft": None, "tpot": None}, {"status": 429, "t0": 0.0, "t1": 60.0}]
        even = lambda v: {"n": 10, "mean": v, "p50": v, "p99": v}
        self.assertEqual(relay.latencies(calls), {
            "ttfb": even(0.01), "ttft": {"n": 11, "mean": 0.681818, "p50": 0.6, "p99": 1.9}, "reasoning": {"n": 1, "mean": 1.5, "p50": 1.5, "p99": 1.5},
            "tpot": {"n": 10, "mean": 0.055, "p50": 0.055, "p99": 0.0991}, "stall": even(0.2),
            # the whole call: the one a reply not streamed has
            "duration": {"n": 12, "mean": 5.166667, "p50": 4.5, "p99": 9.89}, "unmeasured": 1})
        self.assertEqual(sorted(relay.latencies(calls))[:-1], sorted(name for name, *_ in parse.LATENCY))  # the ones pages and commands name
        self.assertEqual(relay.latencies([{"t0": 1.0, "t1": 3.0, **dict.fromkeys(relay.TIMED)}]),
                         {"duration": {"n": 1, "mean": 2.0, "p50": 2.0, "p99": 2.0}, "unmeasured": 1})
        self.assertEqual(relay.latencies([{"status": 200, "reply": {}, "t0": 1.0, "t1": 3.0}]), {})   # an older relay's record: not timed
        # a record is a file: a value in it that is no time is not one its call measured
        odd = {"t0": 0.0, "t1": float("inf"), "ttft": float("nan"), "tpot": -0.5, "stall": float("inf"), "ttfb": True, "reasoning_time": "2"}
        huge = {"t0": 0.0, "t1": 1e300, "ttft": 10 ** 400, "tpot": 1.7e308, "stall": 2 ** 53 + 2}     # nor one no page can print
        inside = {"t0": 1.0, "t1": 1.1, "ttft": 0.05, "reply": {"error": {"code": 502}}}      # a 200 holding an error is no answer
        back = {"t0": 9.0, "t1": 4.0, "ttft": None}                                           # nor a call ending before it began
        self.assertEqual(relay.latencies([odd, huge, inside, back, {"t0": 1.0, "t1": 3.0, "ttft": 0.5, "reply": "unread"}]),
                         {"ttft": {"n": 1, "mean": 0.5, "p50": 0.5, "p99": 0.5}, "duration": {"n": 1, "mean": 2.0, "p50": 2.0, "p99": 2.0}, "unmeasured": 1})


class CapTest(unittest.TestCase):
    """A relay of a run with a spending cap: a call is booked before it goes
    out and is not sent when it does not fit - the one answer that is the
    relay's own, and marked so."""
    PRICES = {"m": {"input": 1.0, "cached": 0.1, "output": 10.0}}

    @classmethod
    def setUpClass(cls):
        cls.up = ThreadingHTTPServer(("127.0.0.1", 0), Upstream)
        threading.Thread(target=cls.up.serve_forever, daemon=True).start()
        cls.base = f"http://127.0.0.1:{cls.up.server_address[1]}/v1"

    @classmethod
    def tearDownClass(cls):
        cls.up.shutdown()

    def capped(self, cap, prices=None, base=None):
        tmp = tempfile.mkdtemp()
        led = ledger.Ledger.create(os.path.join(tmp, "ledger", "ledger.json"), cap)
        r = relay.Relay(base or self.base, "sk-real", os.path.join(tmp, "relay"), prices=prices or self.PRICES, ledger=led.path).start()
        self.addCleanup(r.stop)
        return r, led

    def post(self, r, tag, body):
        req = urllib.request.Request(r.url(tag) + "/chat/completions", data=json.dumps(body).encode(),
                                     headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req) as got:
                return got.status, dict(got.headers.items()), got.read()
        except urllib.error.HTTPError as e:
            return e.code, dict(e.headers.items()), e.read()

    def test_a_body_sent_chunked_is_read_and_booked_and_one_past_the_limit_never_leaves(self):
        """Node, Go and reqwest send a streamed body chunked, with no Content-Length."""
        r, led = self.capped(1.0)
        body = json.dumps({"model": "m", "messages": [{"role": "user", "content": "hi"}], "max_tokens": 100}).encode()

        def chunked(parts):
            conn = http.client.HTTPConnection(*r.server.server_address[:2], timeout=5)
            conn.request("POST", "/u1/v1/chat/completions", body=iter(parts), encode_chunked=True,
                         headers={"Content-Type": "application/json", "Transfer-Encoding": "chunked"})
            self.addCleanup(conn.close)
            return conn.getresponse().status

        sent = len(Upstream.seen)
        self.assertEqual(chunked([body[:10], body[10:]]), 200)
        self.assertEqual(Upstream.seen[-1][2]["messages"], [{"role": "user", "content": "hi"}])
        rec = r.calls("u1")[-1]
        self.assertEqual(rec["model"], "m")
        self.assertGreater(rec["booked_usd"], 0)
        with mock.patch.object(relay, "CHUNKED_MAX", 20):
            self.assertEqual(chunked([body[:10], body[10:]]), 413)
        self.assertEqual(len(Upstream.seen), sent + 1)

    def test_a_call_that_fits_is_sent_and_its_booking_becomes_what_it_cost(self):
        r, led = self.capped(1.0)
        body = {"model": "m", "messages": [{"role": "user", "content": "hi"}], "max_tokens": 100}
        status, _, _ = self.post(r, "u1", body)
        self.assertEqual(status, 200)
        rec = r.calls("u1")[-1]
        self.assertAlmostEqual(rec["booked_usd"], ledger.bound(body, json.dumps(body).encode(), self.PRICES["m"]))
        got = led.state()
        self.assertAlmostEqual(got["spent_usd"], rec["cost_usd"])
        self.assertEqual((got["held_usd"], got["unsettled_usd"], got["closed"]), (0, 0.0, False))

    def test_a_stream_cut_off_or_a_failed_response_with_no_usage_keeps_its_whole_booking(self):
        r, led = self.capped(1.0)
        for tag, path, body in (("uc", "/chat/completions", {"model": "m", "stream": True, "mode": "cut", "messages": []}),
                                ("uf", "/responses", {"model": "m", "mode": "failed", "input": "x"})):
            req = urllib.request.Request(r.url(tag) + path, data=json.dumps(body).encode(), headers={"Content-Type": "application/json"})
            try:
                urllib.request.urlopen(req).read()
            except (http.client.IncompleteRead, urllib.error.HTTPError):
                pass
        (cut,), (failed,) = r.calls("uc"), r.calls("uf")
        self.assertEqual((cut["status"], failed["cost_from"]), (502, "failed"))
        self.assertIsNotNone(cut.get("cost_usd"))
        got = led.state()
        self.assertEqual((got["spent_usd"], got["held_usd"]), (0.0, 0))
        self.assertAlmostEqual(got["unsettled_usd"], cut["booked_usd"] + failed["booked_usd"])
        self.assertNotIn("m", led._read()["seen"])

    def test_a_stream_cut_off_that_already_cost_more_than_its_booking_counts_what_it_cost(self):
        r, led = self.capped(1.0)
        body = {"model": "m", "stream": True, "mode": "cut", "messages": []}
        req = urllib.request.Request(r.url("uc") + "/chat/completions", data=json.dumps(body).encode(),
                                     headers={"Content-Type": "application/json"})
        with mock.patch.object(ledger, "bound", lambda *a, **k: 1e-9):
            try:
                urllib.request.urlopen(req).read()
            except (http.client.IncompleteRead, urllib.error.HTTPError):
                pass
        (cut,) = r.calls("uc")
        got = led.state()
        self.assertEqual((cut["status"], got["unsettled_usd"]), (502, 0.0))
        self.assertGreater(cut["cost_usd"], cut["booked_usd"])
        self.assertAlmostEqual(got["spent_usd"], cut["cost_usd"])
        self.assertNotIn("m", led._read()["seen"])

    def test_a_call_in_flight_at_stop_is_recorded_and_settled_before_stop_returns(self):
        # the runner reads a unit's calls right after stop(): an agent killed at its time limit mid-call
        self.enterContext(mock.patch.object(Upstream, "protocol_version", "HTTP/1.1"))   # a kept connection, as a provider's
        for mode, wait in (("slow", relay.STOP_WAIT), ("hang", 0.2)):    # answered in time; cut off at the bound
            r, led = self.capped(1.0)
            self.post(r, "u0", {"model": "m", "messages": []})
            sent = len(Upstream.seen)
            threading.Thread(target=lambda: self.post(r, "u1", {"model": "m", "mode": mode, "messages": []}), daemon=True).start()
            deadline = time.time() + 10
            while len(Upstream.seen) == sent and time.time() < deadline:     # at the provider
                time.sleep(0.02)
            with mock.patch.object(relay, "STOP_WAIT", wait):
                t = time.time()
                r.stop()
            (call,) = r.calls("u1")
            got = led.state()
            self.assertLess(time.time() - t, 5)
            self.assertEqual(len(Upstream.seen), sent + 1)                  # never sent again
            self.assertEqual(got["held_usd"], 0)
            if mode == "slow":
                self.assertEqual(call["status"], 200)
                self.assertAlmostEqual(got["spent_usd"], r.calls("u0")[0]["cost_usd"] + call["cost_usd"])
            else:                                # it may have been billed: its whole booking kept
                self.assertEqual(call["status"], 502)
                self.assertAlmostEqual(got["unsettled_usd"], call["booked_usd"])

    def test_stop_cuts_off_a_reply_that_closes_its_connection_and_a_connection_never_answered(self):
        # http.client hands the socket of a reply that closes its connection to the reply, and has none while it
        # connects: the cut reached neither, and stop() gave up on the call, unrecorded, its booking held
        self.enterContext(mock.patch.object(Upstream, "protocol_version", "HTTP/1.1"))
        tmp = self.enterContext(tempfile.TemporaryDirectory())
        cert, key = os.path.join(tmp, "cert.pem"), os.path.join(tmp, "key.pem")
        subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1", "-subj", "/CN=127.0.0.1",
                        "-addext", "subjectAltName=IP:127.0.0.1", "-keyout", key, "-out", cert], check=True, capture_output=True)
        tls = ThreadingHTTPServer(("127.0.0.1", 0), Upstream)                          # a provider's, over TLS as theirs are
        served = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        served.load_cert_chain(cert, key)
        tls.socket = served.wrap_socket(tls.socket, server_side=True)
        threading.Thread(target=tls.serve_forever, daemon=True).start()
        self.addCleanup(tls.server_close)
        self.addCleanup(tls.shutdown)
        self.enterContext(mock.patch.object(ssl, "_create_default_https_context", lambda: ssl.create_default_context(cafile=cert)))
        full = socket.create_server(("127.0.0.1", 0), backlog=0)
        self.addCleanup(full.close)
        self.addCleanup(socket.create_connection(full.getsockname(), timeout=5).close)    # its queue full: no connect is answered
        for base, mode in ((self.base, "stall"), (f"https://127.0.0.1:{tls.server_address[1]}/v1", "stall"),
                           (f"http://127.0.0.1:{full.getsockname()[1]}/v1", "")):
            with self.subTest(base=base):
                r, led = self.capped(1.0, base=base)
                caller = http.client.HTTPConnection(*r.server.server_address[:2], timeout=30)
                self.addCleanup(caller.close)
                caller.request("POST", "/u1/v1/chat/completions", json.dumps({"model": "m", "mode": mode, "messages": []}),
                               {"Content-Type": "application/json"})
                if mode:
                    caller.getresponse()         # its headers passed on: the relay reads the reply
                deadline = time.time() + 10
                while not r.flying and time.time() < deadline:
                    time.sleep(0.02)
                with mock.patch.object(relay, "STOP_WAIT", 0.2):
                    t = time.time()
                    r.stop()
                self.assertLess(time.time() - t, 5)
                (call,) = r.calls("u1")
                got = led.state()
                self.assertEqual((call["status"], call.get("stopped"), got["held_usd"]), (502, True, 0))
                self.assertAlmostEqual(got["unsettled_usd"], call["booked_usd"] if mode else 0)   # may have been billed; never sent

    def test_a_unit_asked_to_stop_books_nothing_and_a_200_with_no_reply_keeps_its_whole_booking(self):
        r, led = self.capped(1.0)
        with open(os.path.join(r.dir, relay.STOP), "w") as f:
            f.write("batch cap\n")
        self.assertEqual(self.post(r, "u1", {"model": "m", "messages": []})[0], 400)
        got = led.state()
        self.assertEqual((got["spent_usd"], got["held_usd"], got["unsettled_usd"]), (0.0, 0, 0.0))
        os.unlink(os.path.join(r.dir, relay.STOP))
        self.assertEqual(self.post(r, "u1", {"model": "m", "mode": "hollow", "messages": []})[0], 502)
        (call,) = r.calls("u1")
        got = led.state()
        self.assertEqual((call["answered"], got["spent_usd"], got["held_usd"]), (200, 0.0, 0))
        self.assertAlmostEqual(got["unsettled_usd"], call["booked_usd"])

    def test_a_call_is_booked_at_what_the_runs_replies_have_been_once_one_came_back(self):
        """Fifteen calls at the model's limit would fill a cap nothing was spent of: after the first reply
        (2 output tokens here) a call that names no limit is booked those, at the same price."""
        r, led = self.capped(1.0)
        body = {"model": "m", "messages": [{"role": "user", "content": "hi"}]}
        raw = json.dumps(body).encode()
        self.assertEqual(self.post(r, "u1", body)[0], 200)
        first = r.calls("u1")[-1]
        self.assertAlmostEqual(first["booked_usd"], ledger.bound(body, raw, self.PRICES["m"]))            # no reply yet: the start
        self.assertEqual(self.post(r, "u2", body)[0], 200)
        second = r.calls("u2")[-1]
        self.assertAlmostEqual(second["booked_usd"], ledger.bound(body, raw, self.PRICES["m"], seen=first["reply"]["usage"]["output"]))
        self.assertLess(second["booked_usd"], first["booked_usd"])

    def test_a_call_over_a_prices_size_is_booked_at_its_rates_and_not_sent_when_they_pass_the_cap(self):
        """The same request under the same cap: let out at the first rates, refused before it is sent at the second;
        under a cap that holds it, booked at the second, its output too."""
        body = {"model": "m", "messages": [{"role": "user", "content": "x" * 3000}]}
        sized = {"m": dict(self.PRICES["m"], above=[{"tokens": 100, "input": 5.0, "output": 50.0}])}
        least = ledger.bound(body, json.dumps(body).encode(), self.PRICES["m"], output=False)
        self.assertAlmostEqual(ledger.bound(body, json.dumps(body).encode(), sized["m"], output=False), 5 * least)
        sent = len(Upstream.seen)
        r, _ = self.capped(2 * least)
        self.assertEqual(self.post(r, "u1", body)[0], 200)
        r, led = self.capped(2 * least, sized)
        status, headers, _ = self.post(r, "u1", body)
        self.assertEqual((status, headers.get("X-Nullius-Refused"), r.calls("u1")[-1]["refused"]), (402, "cap", "cap"))
        self.assertEqual((len(Upstream.seen), led.state()["spent_usd"]), (sent + 1, 0.0))
        r, _ = self.capped(1.0, sized)
        self.assertEqual(self.post(r, "u1", body)[0], 200)
        raw = json.dumps(body).encode()                  # by hand: its characters over three, and the output booked before a reply
        self.assertAlmostEqual(r.calls("u1")[-1]["booked_usd"], (math.ceil(len(raw) / 3) * 5.0 + ledger.OUTPUT * 50.0) / 1e6)

    def test_a_units_own_cap_refuses_its_calls_and_its_simulated_users_not_its_judges_nor_another_units(self):
        tmp = tempfile.mkdtemp()
        led = ledger.Ledger.create(os.path.join(tmp, "ledger", "ledger.json"), None, 0.0005)
        r = relay.Relay(self.base, "sk-real", os.path.join(tmp, "relay"), prices=self.PRICES, ledger=led.path).start()
        self.addCleanup(r.stop)
        body = {"model": "m", "messages": [{"role": "user", "content": "hi"}], "max_tokens": 100}
        big = {"model": "m", "messages": [{"role": "user", "content": "x" * 3000}], "max_tokens": 100}    # a thousand tokens of request: 0.001, over 0.0005
        sent = len(Upstream.seen)
        status, headers, answer = self.post(r, "u1", big)
        self.assertEqual((status, headers.get("X-Nullius-Refused"), json.loads(answer)["error"]["code"]), (402, "unit", "unit_spending_cap"))
        self.assertEqual(len(Upstream.seen), sent)                                 # never sent
        self.assertEqual(r.calls("u1")[-1]["refused"], "unit")
        exc, why = relay.failure(r.calls("u1"))
        self.assertEqual(exc, ledger.UNIT_ERROR)
        self.assertIn("this unit's spending cap of 0.0005 USD", why)
        self.assertEqual(self.post(r, "u1-judge", body)[0], 200)                   # the scorer is no part of the unit's task
        self.assertEqual(self.post(r, "u1-simulator", body)[0], 402)               # its simulated user is
        self.assertEqual(self.post(r, "u2", body)[0], 200)                         # another unit: booked what a reply has been, within its own cap
        self.assertFalse(led.closed())
        # the benchmark's own relay books for no unit: only the run's cap holds its calls
        shared = relay.Relay(self.base, "sk-real", os.path.join(tmp, "shared"), prices=self.PRICES, ledger=led.path, unit_caps=False).start()
        self.addCleanup(shared.stop)
        self.assertEqual(self.post(shared, "u1", body)[0], 200)

    def test_only_a_call_a_model_answers_is_booked_and_a_missing_price_is_no_cap_reached(self):
        r, led = self.capped(1.0)
        # a token count, and a body that names no model, cost nothing and report no usage: never booked, so never
        # kept against the cap as a call whose cost was not known
        for path, body in (("/messages/count_tokens", {"model": "m", "messages": [{"role": "user", "content": "x" * 6000}]}),
                           ("/responses/abc/cancel", {})):
            req = urllib.request.Request(r.url("u1") + path, data=json.dumps(body).encode(), headers={"Content-Type": "application/json"})
            try:
                urllib.request.urlopen(req).read()
            except urllib.error.HTTPError as e:
                e.read()
        self.assertEqual(len(r.calls("u1")), 2)
        self.assertFalse(any("booked_usd" in c or c.get("refused") for c in r.calls("u1")))
        self.assertEqual((led.state()["held_usd"], led.state()["unsettled_usd"], led.state()["spent_usd"]), (0, 0.0, 0.0))
        # a model with no price is not sent, and that is no cap reached: the unit is not the cap's, and the run goes on
        sent = len(Upstream.seen)
        status, headers, answer = self.post(r, "u2", {"model": "another", "messages": [{"role": "user", "content": "hi"}]})
        self.assertEqual((status, headers.get("X-Nullius-Refused"), json.loads(answer)["error"]["code"]), (402, "price", "unpriced_model"))
        self.assertIn("no price for the model 'another'", json.loads(answer)["error"]["message"])
        self.assertEqual(len(Upstream.seen), sent)
        self.assertEqual(r.calls("u2")[-1]["refused"], "price")
        self.assertEqual(relay.failure(r.calls("u2"))[0], "ApiError")
        self.assertFalse(led.closed())

    def test_a_call_waits_for_the_calls_in_flight_and_is_refused_only_when_they_do_not_settle(self):
        r, led = self.capped(0.0015)
        body = {"model": "m", "messages": [{"role": "user", "content": "hi"}], "max_tokens": 100}     # booked a little over 0.001
        held, _ = led.reserve(0.001)                                               # another call, in flight
        got = {}
        waiting = threading.Thread(target=lambda: got.update(status=self.post(r, "u1", body)[0]))
        waiting.start()
        time.sleep(0.6)
        self.assertEqual((got, led.closed()), ({}, False))                         # not refused, not sent: waiting
        led.settle(held, 0.0001)                                                   # the call in flight comes back, far under its booking
        waiting.join(10)
        self.assertEqual((got.get("status"), led.closed()), (200, False))
        # one that waits in vain is refused, and the run stops there
        stuck, _ = led.reserve(led.state()["left_usd"] - 0.00001)                 # a call in flight that never comes back, leaving next to nothing
        with mock.patch.object(ledger, "WAIT", 0.5):
            status, headers, _ = self.post(r, "u2", body)
        self.assertEqual((status, headers.get("X-Nullius-Refused"), led.closed()), (402, "cap", True))
        # once the cap is reached, a call with nothing to price is not sent either
        req = urllib.request.Request(r.url("u3") + "/responses/abc/cancel", data=b"{}", headers={"Content-Type": "application/json"})
        with self.assertRaises(urllib.error.HTTPError) as refused:
            urllib.request.urlopen(req)
        self.assertEqual((refused.exception.code, refused.exception.headers.get("X-Nullius-Refused")), (402, "cap"))
        refused.exception.read()

    def test_a_call_waits_for_the_calls_in_flight_past_descriptor_1023(self):
        _past_descriptor_1023(self)              # its caller's connection there: still waiting, not taken for hung up
        self.test_a_call_waits_for_the_calls_in_flight_and_is_refused_only_when_they_do_not_settle()

    def test_a_call_that_names_a_model_is_booked_on_any_route_and_a_ledger_that_fails_is_no_cap_reached(self):
        r, led = self.capped(1.0)
        req = urllib.request.Request(r.url("u1") + "/images/generations", data=json.dumps({"model": "m", "prompt": "a cat"}).encode(),
                                     headers={"Content-Type": "application/json"})
        try:
            urllib.request.urlopen(req).read()
        except urllib.error.HTTPError as e:
            e.read()
        self.assertIn("booked_usd", r.calls("u1")[-1])                             # a route the relay does not know is booked all the same
        os.unlink(led.path)                                                        # the ledger gone: the call is not sent, and that is no cap
        status, headers, answer = self.post(r, "u2", {"model": "m", "messages": [{"role": "user", "content": "hi"}]})
        self.assertEqual((status, headers.get("X-Nullius-Refused"), json.loads(answer)["error"]["code"]), (402, "ledger", "ledger_unavailable"))
        self.assertEqual(relay.failure(r.calls("u2"))[0], "ApiError")
        # a call with nothing to price the same way: not sent, and not the cap's
        req = urllib.request.Request(r.url("u3") + "/responses/abc/cancel", data=b"{}", headers={"Content-Type": "application/json"})
        with self.assertRaises(urllib.error.HTTPError) as refused:
            urllib.request.urlopen(req)
        self.assertEqual((refused.exception.code, refused.exception.headers.get("X-Nullius-Refused")), (402, "ledger"))
        refused.exception.read()
        self.assertEqual(relay.failure(r.calls("u3"))[0], "ApiError")

    def test_a_call_that_does_not_fit_is_answered_by_the_relay_and_never_sent(self):
        r, led = self.capped(0.0005)             # a thousand tokens of request at 1 USD a million are 0.001 already
        sent = len(Upstream.seen)
        status, headers, body = self.post(r, "u1", {"model": "m", "messages": [{"role": "user", "content": "x" * 3000}], "max_tokens": 100})
        self.assertEqual((status, headers.get("X-Nullius-Refused")), (402, "cap"))
        error = json.loads(body)["error"]
        self.assertEqual(error["type"], "spending_cap")
        self.assertIn("nullius relay: the run's spending cap of 0.0005 USD", error["message"])
        rec = r.calls("u1")[-1]
        self.assertEqual((rec["status"], rec["refused"]), (402, "cap"))
        self.assertNotIn("reply", rec)
        self.assertTrue(led.closed())
        # a call small enough to fit is refused too: a run stops at one point
        status, _, _ = self.post(r, "u1", {"model": "m", "messages": [], "max_tokens": 1})
        self.assertEqual(status, 402)
        self.assertEqual(len(Upstream.seen), sent)                       # neither reached the provider
        self.assertEqual(led.state()["spent_usd"], 0.0)
        exc, said = relay.failure(r.calls("u1"))
        self.assertEqual(exc, ledger.ERROR)
        self.assertIn("spending cap", said)

    def test_a_cap_under_one_guessed_call_lets_the_first_out_and_books_the_next_from_its_reply(self):
        """100 output tokens at 10 USD a million are 0.001, over this cap of 0.0005: before any reply that is a
        guess, and refusing on it refused every call of the run with nothing spent."""
        r, led = self.capped(0.0005)
        body = {"model": "m", "messages": [{"role": "user", "content": "hi"}], "max_tokens": 100}
        self.assertEqual(self.post(r, "u1", body)[0], 200)
        first = r.calls("u1")[-1]
        self.assertAlmostEqual(first["booked_usd"], 0.0005)                        # the room there was
        self.assertEqual(self.post(r, "u2", body)[0], 200)
        self.assertLess(r.calls("u2")[-1]["booked_usd"], 0.0001)                   # what a reply has been
        self.assertFalse(led.closed())

    def test_a_call_that_never_left_gives_its_booking_back_and_one_cut_off_after_it_was_sent_keeps_it(self):
        r, led = self.capped(1.0)
        body = {"model": "m", "messages": [{"role": "user", "content": "hi"}], "max_tokens": 100}
        def a_connection(**failing):
            conn = http.client.HTTPConnection(*self.up.server_address[:2], timeout=5)
            for step, error in failing.items():
                setattr(conn, step, mock.Mock(side_effect=error))
            return conn, False

        for step, failing in (("connect", TimeoutError("timed out")), ("connect", OSError(113, "No route to host")),
                              ("connect", ssl.SSLCertVerificationError("certificate verify failed")),
                              ("send", ConnectionResetError(104, "Connection reset by peer"))):     # reset as it was written
            with mock.patch.object(r.pool, "take", side_effect=lambda fresh=False: a_connection(**{step: failing})):
                self.assertEqual(self.post(r, "u1", body)[0], 502)
            got = led.state()
            self.assertEqual((got["held_usd"], got["unsettled_usd"], got["spent_usd"]), (0, 0.0, 0.0), failing)   # never sent: nothing kept
        kept, _ = a_connection()
        kept.sock = socket.socket()
        kept.sock.close()                                                          # a kept connection its check fails on
        r.pool.idle.append(kept)
        self.assertEqual(self.post(r, "u1", body)[0], 502)
        got = led.state()
        self.assertEqual((got["held_usd"], got["unsettled_usd"], got["spent_usd"], kept.sock), (0, 0.0, 0.0, None))   # never sent, and closed
        with mock.patch.object(r.pool, "take", side_effect=lambda fresh=False: a_connection(getresponse=TimeoutError("timed out"))):
            self.assertEqual(self.post(r, "u1", body)[0], 502)
        got = led.state()
        self.assertEqual(got["held_usd"], 0)
        self.assertAlmostEqual(got["unsettled_usd"], r.calls("u1")[-1]["booked_usd"])       # sent, then silence: it may have been billed

    def test_a_waiting_call_whose_caller_hung_up_is_dropped_and_closes_nothing(self):
        r, led = self.capped(0.0015)
        body = json.dumps({"model": "m", "messages": [{"role": "user", "content": "hi"}], "max_tokens": 100}).encode()
        self.assertEqual(self.post(r, "u0", json.loads(body))[0], 200)             # a reply, so the next is booked from it
        held, _ = led.reserve(led.state()["left_usd"] - 0.000001)                  # a call in flight, leaving next to nothing
        sent = len(Upstream.seen)
        host, port = r.server.server_address[:2]
        caller = socket.create_connection((host, port))
        caller.sendall(b"POST /u1/v1/chat/completions HTTP/1.1\r\nHost: x\r\nContent-Type: application/json\r\n"
                       b"Content-Length: " + str(len(body)).encode() + b"\r\n\r\n" + body)
        time.sleep(0.5)
        self.assertEqual(len(Upstream.seen), sent)                                 # waiting
        caller.close()                                                             # its agent gave up
        time.sleep(0.6)
        led.settle(held, 0.0)                                                      # room now: an orphan would be booked and sent here
        time.sleep(0.6)
        got = led.state()
        self.assertEqual((len(Upstream.seen), got["held_usd"], got["closed"], r.calls("u1")), (sent, 0, False, []))
        # a relay that stops lets its waiting calls go the same way
        stuck, _ = led.reserve(led.state()["left_usd"] - 0.000001)
        answered = {}

        def call():
            try:
                answered.update(status=self.post(r, "u2", json.loads(body))[0])
            except OSError as e:                                                   # let go without an answer
                answered.update(dropped=type(e).__name__)

        waiting = threading.Thread(target=call, daemon=True)
        waiting.start()
        time.sleep(0.5)
        r.stopping.set()
        waiting.join(5)
        self.assertEqual((answered, len(Upstream.seen), led.closed()), ({"dropped": "RemoteDisconnected"}, sent, False))

    def test_a_stream_whose_caller_reset_is_still_read_to_its_end_recorded_and_settled(self):
        """A caller that resets its connection while the model thinks, or after the first event: the provider
        answers and bills all the same, so the reply is read to its end, recorded, its booking settled, and
        the connection kept for the next call."""
        asked, go = threading.Event(), threading.Event()
        first = CHAT_SSE[:CHAT_SSE.index(b"\n\n") + 2]

        class Provider(KeptAlive):
            def do_POST(self):
                after = json.loads(self.rfile.read(int(self.headers["Content-Length"])))["mode"] == "after"
                asked.set()
                if not after:
                    go.wait(10)                  # the model thinks; its caller resets meanwhile
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Content-Length", str(len(CHAT_SSE)))
                self.end_headers()
                self.wfile.write(first if after else b"")
                go.wait(10)                      # its caller resets after the first event
                self.wfile.write(CHAT_SSE[len(first):] if after else CHAT_SSE)

        up = ThreadingHTTPServer(("127.0.0.1", 0), Provider)
        up.daemon_threads = True
        threading.Thread(target=up.serve_forever, daemon=True).start()
        self.addCleanup(up.server_close)
        self.addCleanup(up.shutdown)
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, True)
        led = ledger.Ledger.create(os.path.join(tmp, "ledger", "ledger.json"), 1.0)
        r = relay.Relay(f"http://127.0.0.1:{up.server_address[1]}/v1", "sk-real", os.path.join(tmp, "relay"),
                        prices=self.PRICES, ledger=led.path).start()
        self.addCleanup(r.stop)
        for n, mode in enumerate(("before", "after"), 1):
            asked.clear()
            go.clear()
            body = json.dumps({"model": "m", "stream": True, "mode": mode, "messages": [], "max_tokens": 100}).encode()
            caller = socket.create_connection(r.server.server_address[:2], timeout=10)
            caller.sendall(b"POST /u1/v1/chat/completions HTTP/1.1\r\nHost: x\r\nContent-Type: application/json\r\n"
                           b"Content-Length: %d\r\n\r\n%s" % (len(body), body))
            self.assertTrue(asked.wait(10))
            read = b""
            while mode == "after" and first not in read:
                read += caller.recv(65536)
            caller.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0))   # a reset, as an aborting client closes
            caller.close()
            time.sleep(0.2)                                                            # the reset has reached the relay
            go.set()
            for _ in range(1000):
                if len(r.calls("u1")) == n and r.pool.idle:
                    break
                time.sleep(0.01)
            calls = r.calls("u1")
            self.assertEqual(len(calls), n, mode)
            self.assertEqual((calls[-1]["status"], calls[-1]["reply"]["text"], calls[-1]["reply"]["usage"]["input"]), (200, "hello", 7))
        got = led.state()
        self.assertEqual((got["held_usd"], got["unsettled_usd"]), (0, 0.0))
        self.assertAlmostEqual(got["spent_usd"], sum(c["cost_usd"] for c in calls))
        self.assertEqual((r.pool.opened, len(r.pool.idle)), (1, 1))                    # one connection carried both, kept

    def test_a_refused_call_is_the_units_whatever_its_agent_did_next(self):
        calls = [{"status": 200}, {"status": 402, "refused": "cap", "error": "the run's spending cap"}, {"status": 200}]
        self.assertEqual(relay.failure(calls), (ledger.ERROR, "the run's spending cap"))

    def test_an_error_gives_the_booking_back_and_a_reply_without_tokens_keeps_it(self):
        r, led = self.capped(1.0)
        status, _, _ = self.post(r, "u1", {"model": "m", "mode": "429", "max_tokens": 100})
        self.assertEqual(status, 429)                                     # the provider's own, passed on as ever
        got = led.state()
        self.assertEqual((got["spent_usd"], got["unsettled_usd"], got["held_usd"]), (0.0, 0.0, 0))
        status, _, _ = self.post(r, "u1", {"model": "m", "mode": "no-usage", "max_tokens": 100})
        self.assertEqual(status, 200)
        rec = r.calls("u1")[-1]
        self.assertNotIn("cost_usd", rec)
        got = led.state()
        self.assertEqual((got["spent_usd"], got["held_usd"]), (0.0, 0))
        self.assertAlmostEqual(got["unsettled_usd"], rec["booked_usd"])     # it may have been billed

    def test_a_200_that_is_json_but_no_object_reaches_its_caller_and_leaves_nothing_held(self):
        """A rerank or embedding server may answer a list: it reaches its caller as it came, is recorded once,
        and its booking is settled. A list, a number or null holds no reply to read."""
        r, led = self.capped(1.0)
        body = {"model": "m", "mode": "list", "query": "q", "documents": ["a"]}
        req = urllib.request.Request(r.url("u1") + "/rerank", data=json.dumps(body).encode(), headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=10) as answer:
            self.assertEqual((answer.status, answer.read()), (200, HOLLOW["list"]))
        (call,) = r.calls("u1")
        got = led.state()
        self.assertEqual((call["status"], call["reply"], got["held_usd"]), (200, {}, 0))
        self.assertAlmostEqual(got["unsettled_usd"], call["booked_usd"])    # no token count: it may have been billed
        for said in (b"[]", b"3", b"null"):
            self.assertEqual(relay.read_reply("/rerank", said, False), {})


class EffortTest(unittest.TestCase):
    def test_the_record_says_the_reasoning_effort_a_request_asked_for(self):
        # chat's reasoning_effort, the Responses API's reasoning.effort, Messages' output_config.effort, and none at all
        self.assertEqual(relay._request_tail({"messages": [], "reasoning_effort": "low"})["reasoning_effort"], "low")
        self.assertEqual(relay._request_tail({"input": [], "reasoning": {"effort": "high"}})["reasoning_effort"], "high")
        self.assertEqual(relay._request_tail({"messages": [], "output_config": {"effort": "medium"}})["reasoning_effort"], "medium")
        self.assertIsNone(relay._request_tail({"messages": []})["reasoning_effort"])

    def test_reasoning_is_read_as_reasoning_or_thinking_tokens(self):
        self.assertEqual(relay._usage({"completion_tokens_details": {"reasoning_tokens": 3}})["reasoning"], 3)
        self.assertEqual(relay._usage({"output_tokens_details": {"reasoning_tokens": 5}})["reasoning"], 5)
        self.assertEqual(relay._usage({"output_tokens": 9, "output_tokens_details": {"thinking_tokens": 7}})["reasoning"], 7)

    def test_reasoning_counted_apart_from_the_completion_is_output_too(self):
        # xAI's usage: a total of prompt, completion and reasoning says the completion leaves the reasoning out
        apart = {"prompt_tokens": 32, "completion_tokens": 9, "total_tokens": 135, "completion_tokens_details": {"reasoning_tokens": 94}}
        self.assertEqual({k: relay._usage(apart)[k] for k in ("input", "output", "reasoning")}, {"input": 32, "output": 103, "reasoning": 94})
        self.assertEqual(relay._usage({"input_tokens": 32, "output_tokens": 9, "total_tokens": 135,
                                       "output_tokens_details": {"reasoning_tokens": 94}})["output"], 103)
        # inside the completion, as OpenAI counts it, or with no total to tell: the completion is the output
        self.assertEqual(relay._usage(dict(apart, completion_tokens=103))["output"], 103)
        self.assertEqual(relay._usage({k: v for k, v in apart.items() if k != "total_tokens"})["output"], 9)

    def test_a_usage_gives_only_the_counts_and_the_cost_that_are_numbers(self):
        """A provider's word is read, never trusted: Python's json reads NaN and Infinity, and a count may be anything."""
        none = {"input": 0, "output": 0, "cached": 0, "reasoning": 0}
        odd = json.loads('{"prompt_tokens": "7", "completion_tokens": -3, "cost": NaN, "prompt_tokens_details": [1],'
                         ' "completion_tokens_details": {"reasoning_tokens": true}, "cache_creation": 5}')
        self.assertEqual(relay._usage(odd), none)
        self.assertEqual(relay._usage({"prompt_tokens": 10 ** 400, "completion_tokens": 5.5, "cost": float("inf")}), none)
        self.assertEqual(relay._usage({"input_tokens": 7, "cache_creation_input_tokens": "x", "cache_read_input_tokens": 2, "cost": -1}),
                         dict(none, input=9, cached=2))
        self.assertEqual(relay._usage({"prompt_tokens": 7, "completion_tokens": 5, "cost": 0.25}), dict(none, input=7, output=5, cost=0.25))
        # a total that is no number says nothing of where the reasoning is counted
        self.assertEqual(relay._usage({"total_tokens": True, "completion_tokens_details": {"reasoning_tokens": 1}}), dict(none, reasoning=1))
        gemini = json.loads('{"promptTokenCount": "7", "toolUsePromptTokenCount": NaN, "candidatesTokenCount": -3,'
                            ' "thoughtsTokenCount": true, "cachedContentTokenCount": [1]}')
        self.assertEqual(relay._gemini_usage(gemini), none)
        self.assertEqual(relay._gemini_usage({"promptTokenCount": 7, "candidatesTokenCount": 2, "thoughtsTokenCount": 3}),
                         dict(none, input=7, output=5, reasoning=3))


class ServeTest(unittest.TestCase):
    """The relay as a process of its own: the key from its environment only,
    one line when it listens, a clean stop on SIGTERM."""

    @classmethod
    def setUpClass(cls):
        cls.up = ThreadingHTTPServer(("127.0.0.1", 0), Upstream)
        threading.Thread(target=cls.up.serve_forever, daemon=True).start()
        cls.app = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

    @classmethod
    def tearDownClass(cls):
        cls.up.shutdown()

    def serve(self, key, *extra):
        import subprocess
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d, True)
        with open(os.path.join(d, "key"), "w") as f:
            f.write(key + "\n")
        env = {"PATH": os.environ.get("PATH", ""), "PYTHONPATH": self.app}
        return subprocess.Popen([sys.executable, "-m", "nullius.standard.calls.relay", "serve", "--listen", "127.0.0.1:0",
                                 "--base", f"http://127.0.0.1:{self.up.server_address[1]}/v1", "--record", d,
                                 "--key-file", os.path.join(d, "key"), "--model", "the-recipes", *extra],
                                env=env, stdout=subprocess.PIPE, text=True)

    def test_serve_relays_with_the_key_from_its_file_and_stops_on_sigterm(self):
        import signal
        p = self.serve("sk-from-file", "--route", "u1-judge=the-judge")
        try:
            where = json.loads(p.stdout.readline())["listening"]
            for tag, model in (("u1", "the-recipes"), ("u1-judge", "the-judge")):
                req = urllib.request.Request(f"{where}/{tag}/v1/chat/completions", data=b'{"model":"asked"}',
                                             headers={"Content-Type": "application/json"})
                urllib.request.urlopen(req).read()
                self.assertEqual(Upstream.seen[-1][1], "Bearer sk-from-file")
                self.assertEqual(Upstream.seen[-1][2]["model"], model)
            p.send_signal(signal.SIGTERM)
            self.assertEqual(p.wait(timeout=10), 0)
        finally:
            if p.poll() is None:
                p.kill()
            p.stdout.close()

    def test_serve_sends_a_roles_calls_to_its_own_provider_with_the_key_from_its_own_file(self):
        import signal
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d, True)
        with open(os.path.join(d, "judge-key"), "w") as f:
            f.write("sk-judge\n")
        p = self.serve("sk-from-file", "--route", "u1-judge=the-judge",
                       "--upstream", f"judge=http://127.0.0.1:{self.up.server_address[1]}/judge/v1",
                       "--upstream-key-file", "judge=" + os.path.join(d, "judge-key"))
        try:
            where = json.loads(p.stdout.readline())["listening"]
            for tag, path, key in (("u1", "/v1/chat/completions", "Bearer sk-from-file"),
                                   ("u1-judge", "/judge/v1/chat/completions", "Bearer sk-judge")):
                req = urllib.request.Request(f"{where}/{tag}/v1/chat/completions", data=b'{"model":"asked"}',
                                             headers={"Content-Type": "application/json"})
                urllib.request.urlopen(req).read()
                self.assertEqual(Upstream.seen[-1][:2], (path, key))
            p.send_signal(signal.SIGTERM)
            self.assertEqual(p.wait(timeout=10), 0)
        finally:
            if p.poll() is None:
                p.kill()
            p.stdout.close()

    def test_serve_books_its_calls_in_the_runs_ledger(self):
        """A docker unit's relay: the ledger is a file it is given, shared with every other relay of the job."""
        import signal
        led = ledger.Ledger.create(os.path.join(tempfile.mkdtemp(), "ledger", "ledger.json"), 1.0)
        p = self.serve("sk-from-env", "--ledger", led.path, "--prices", json.dumps({"the-recipes": {"input": 1.0, "output": 10.0}}))
        try:
            where = json.loads(p.stdout.readline())["listening"]
            req = urllib.request.Request(f"{where}/u1/v1/chat/completions", data=b'{"model":"asked","max_tokens":5}',
                                         headers={"Content-Type": "application/json"})
            urllib.request.urlopen(req).read()
            self.assertAlmostEqual(led.state()["spent_usd"], (10 * 1.0 + 2 * 10.0) / 1e6)
            p.send_signal(signal.SIGTERM)
            self.assertEqual(p.wait(timeout=10), 0)
        finally:
            if p.poll() is None:
                p.kill()
            p.stdout.close()

    def test_serve_without_a_key_in_its_file_refuses(self):
        import subprocess
        missing = lambda: subprocess.Popen(
            [sys.executable, "-m", "nullius.standard.calls.relay", "serve", "--base", "http://127.0.0.1:9/v1",
             "--record", tempfile.mkdtemp(), "--key-file", "/nonexistent/key"],
            env={"PATH": os.environ.get("PATH", ""), "PYTHONPATH": self.app}, stdout=subprocess.PIPE, text=True)
        for said, start in (("cannot read --key-file", missing), ("contains no key", lambda: self.serve(""))):
            with self.subTest(said=said):
                p = start()
                self.assertIn(said, p.stdout.readline())
                self.assertEqual(p.wait(timeout=10), 2)
                p.stdout.close()


MSG = {"type": "message", "role": "assistant",
       "content": [{"type": "text", "text": "hel"}, {"type": "text", "text": "lo"},
                   {"type": "tool_use", "id": "t1", "name": "bash", "input": {"cmd": "ls"}}],
       "usage": {"input_tokens": 12, "output_tokens": 3, "cache_read_input_tokens": 100, "cache_creation_input_tokens": 20}}
MSG_SSE = (b'event: message_start\ndata: {"type":"message_start","message":{"usage":{"input_tokens":5,'
           b'"cache_read_input_tokens":40,"cache_creation_input_tokens":0,"output_tokens":1}}}\n\n'
           b'event: content_block_start\ndata: {"type":"content_block_start","index":0,"content_block":{"type":"text","text":""}}\n\n'
           b'event: content_block_delta\ndata: {"type":"content_block_delta","index":0,"delta":{"type":"text_delta","text":"hi"}}\n\n'
           b'event: content_block_start\ndata: {"type":"content_block_start","index":1,"content_block":{"type":"tool_use","id":"t","name":"bash","input":{}}}\n\n'
           b'event: content_block_delta\ndata: {"type":"content_block_delta","index":1,"delta":{"type":"input_json_delta","partial_json":"{\\"cmd\\":"}}\n\n'
           b'event: content_block_delta\ndata: {"type":"content_block_delta","index":1,"delta":{"type":"input_json_delta","partial_json":"\\"ls\\"}"}}\n\n'
           b'event: message_delta\ndata: {"type":"message_delta","delta":{"stop_reason":"tool_use"},"usage":{"output_tokens":9}}\n\n'
           b'event: message_stop\ndata: {"type":"message_stop"}\n\n')


class KeptAlive(BaseHTTPRequestHandler):
    """An upstream that keeps its connections open, as a provider does, and
    says which of them each call came on."""
    protocol_version = "HTTP/1.1"
    seen, peers = [], []

    def log_message(self, *a):
        pass

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        KeptAlive.seen.append((self.path, dict(self.headers.items()), body))
        KeptAlive.peers.append(self.client_address)
        if body.get("mode") == "drop":                   # read whole, worked on, then the connection drops without a reply
            self.close_connection = True
            return
        if body.get("mode") == "429":
            return self.reply(429, b'{"error":{"message":"Rate limit reached"}}', "application/json",
                              {"retry-after": "7", "x-ratelimit-remaining-requests": "0"})
        if body.get("mode") == "quote-key":      # a refused key's 401 quotes it; streamed, in two parts that split it
            key = self.headers["Authorization"].split()[-1].encode()
            said = b'{"error":{"message":"%sIncorrect API key provided: %s"}}' % (b"x" * body.get("pad", 0), key)
            if body.get("plain"):
                return self.reply(401, said[21:-3], "text/plain")
            if not body.get("stream"):
                return self.reply(401, said, "application/json")
            said = b"data: %s\n\n" % said
            self.send_response(401)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Content-Length", str(len(said)))
            self.end_headers()
            half = said.index(key) + 3
            self.wfile.write(said[:half])
            time.sleep(0.05)
            return self.wfile.write(said[half:])
        if self.path.endswith("/messages"):
            if body.get("stream"):
                return self.reply(200, MSG_SSE, "text/event-stream")
            return self.reply(200, json.dumps(MSG).encode(), "application/json")
        self.reply(200, json.dumps(CHAT).encode(), "application/json",
                   {"x-request-id": "req_1", "Set-Cookie": "track=1", "x-ratelimit-remaining-tokens": "99"})
        self.close_connection = body.get("mode") == "bye"     # kept, as the reply says, then closed: an idle timeout

    def reply(self, status, body, kind, extra=None):
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)


class PassThroughTest(unittest.TestCase):
    """What the relay keeps of a call: one connection to the provider for
    many calls, the caller's headers but its credentials, the provider's
    answer as it was - a 429 included - and Anthropic's Messages read."""

    @classmethod
    def setUpClass(cls):
        cls.up = ThreadingHTTPServer(("127.0.0.1", 0), KeptAlive)
        cls.up.daemon_threads = True
        threading.Thread(target=cls.up.serve_forever, daemon=True).start()
        cls.base = f"http://127.0.0.1:{cls.up.server_address[1]}/v1"

    @classmethod
    def tearDownClass(cls):
        cls.up.shutdown()

    def setUp(self):
        KeptAlive.seen.clear()
        KeptAlive.peers.clear()

    def relay(self, **kw):
        r = relay.Relay(self.base, "sk-real", tempfile.mkdtemp(), **kw).start()
        self.addCleanup(r.stop)
        return r

    def post(self, r, tag, path, body, headers=None):
        req = urllib.request.Request(r.url(tag) + path, data=json.dumps(body).encode(),
                                     headers={"Content-Type": "application/json", **(headers or {})})
        try:
            with urllib.request.urlopen(req) as got:
                return got.status, dict(got.headers.items()), got.read()
        except urllib.error.HTTPError as e:
            return e.code, dict(e.headers.items()), e.read()

    def test_one_connection_carries_many_calls(self):
        r = self.relay(model="m")
        for _ in range(4):
            self.assertEqual(self.post(r, "u", "/chat/completions", {"model": "m", "messages": []})[0], 200)
        self.assertEqual(len(set(KeptAlive.peers)), 1)
        self.assertEqual(r.pool.opened, 1)
        time.sleep(0.2)
        with mock.patch.object(relay._Pool, "IDLE", 0.1):       # idle past it: a NAT may have forgotten the flow
            self.assertEqual(self.post(r, "u", "/chat/completions", {"model": "m", "messages": []})[0], 200)
        self.assertEqual((r.pool.opened, len(KeptAlive.seen)), (2, 5))

    def test_one_connection_carries_many_calls_past_descriptor_1023(self):
        _past_descriptor_1023(self)
        self.test_one_connection_carries_many_calls()

    def test_a_connection_the_provider_closed_is_replaced_once(self):
        r = self.relay(model="m")
        self.post(r, "u", "/chat/completions", {"model": "m", "messages": []})
        for _ in range(100):                      # given back just after the caller has its reply
            if r.pool.idle:
                break
            time.sleep(0.01)
        for c in r.pool.idle:                     # the provider dropped it while it sat idle
            c.sock.shutdown(2)
        status, _, body = self.post(r, "u", "/chat/completions", {"model": "m", "messages": []})
        self.assertEqual((status, json.loads(body)), (200, CHAT))
        self.assertEqual(len(KeptAlive.seen), 2)  # sent once, not twice
        self.assertEqual(r.pool.opened, 2)
        self.post(r, "u", "/chat/completions", {"model": "m", "messages": [], "mode": "bye"})
        time.sleep(0.2)                           # the provider closed it while it sat idle
        status, _, body = self.post(r, "u", "/chat/completions", {"model": "m", "messages": []})
        self.assertEqual((status, json.loads(body)), (200, CHAT))
        self.assertEqual((len(KeptAlive.seen), r.pool.opened), (4, 3))

    def test_a_call_the_provider_read_and_dropped_is_not_sent_again(self):
        r = self.relay(model="m")
        self.post(r, "u", "/chat/completions", {"model": "m", "messages": []})
        status, _, _ = self.post(r, "u", "/chat/completions", {"model": "m", "messages": [], "mode": "drop"})
        self.assertEqual((status, len(KeptAlive.seen), r.pool.opened), (502, 2, 1))   # may have been billed: not twice
        self.assertEqual([c["status"] for c in r.calls("u")], [200, 502])

    def test_headers_go_on_but_the_credentials_and_the_hops(self):
        r = self.relay(model="m")
        status, back, _ = self.post(r, "u", "/chat/completions", {"model": "m", "messages": []}, {
            "Authorization": "Bearer " + relay.PLACEHOLDER_KEY, "x-api-key": "sk-agent", "api-key": "sk-agent2",
            "OpenAI-Organization": "org-x", "Cookie": "c=1", "Keep-Alive": "timeout=5", "Upgrade": "h2c",
            "session-id": "s-1", "thread-id": "t-1", "x-codex-beta-capabilities": "a,b", "User-Agent": "codex/2"})
        sent = {k.lower(): v for k, v in KeptAlive.seen[-1][1].items()}
        self.assertEqual(sent["authorization"], "Bearer sk-real")       # the relay's key, and only it
        for gone in ("x-api-key", "api-key", "openai-organization", "cookie", "keep-alive", "upgrade"):
            self.assertNotIn(gone, sent)
        self.assertEqual((sent["session-id"], sent["thread-id"], sent["x-codex-beta-capabilities"], sent["user-agent"]),
                         ("s-1", "t-1", "a,b", "codex/2"))
        self.assertEqual(sent["accept-encoding"], "identity")           # the relay reads the reply
        self.assertEqual([k.lower() for k in KeptAlive.seen[-1][1]].count("content-type"), 1)
        rec = r.calls("u")[-1]
        self.assertIn("session-id", rec["headers"])
        self.assertNotIn("authorization", rec["headers"])
        self.assertNotIn("s-1", json.dumps(rec))                         # names recorded, never values
        back = {k.lower(): v for k, v in back.items()}
        self.assertEqual((back["x-request-id"], back["x-ratelimit-remaining-tokens"]), ("req_1", "99"))
        self.assertNotIn("set-cookie", back)

    def test_a_search_route_pins_embeddings_separately_and_keeps_other_routes(self):
        led = ledger.Ledger.create(os.path.join(tempfile.mkdtemp(), "ledger.json"), 1.0)
        rates = {"embedding": {"input": 1, "output": 0}, "reranker": {"input": 3, "output": 15},
                 "agent": {"input": 2, "output": 4}, "reviewer": {"input": 1, "output": 1}}
        r = self.relay(model="agent", side_models=["reviewer"], prices=rates, ledger=led.path)
        r.url("search", model="reranker", embeddings="embedding")
        schema = {"type": "json_schema", "json_schema": {"name": "RelevanceScore", "strict": True,
                  "schema": {"type": "object", "properties": {"relevance_score": {"type": "integer"}},
                             "required": ["relevance_score"], "additionalProperties": False}}}
        for tag, path, asked, sent in (("search", "/embeddings", "asked", "embedding"),
                                     ("search", "/chat/completions", "asked", "reranker"),
                                     ("search", "/responses", "asked", "reranker"),
                                     ("agent", "/embeddings", "asked", "agent"),
                                     ("agent", "/chat/completions", "reviewer", "reviewer")):
            status, _, _ = self.post(r, tag, path, {"model": asked, "input": "query", "max_tokens": 8,
                                                   "response_format": schema, "reasoning_effort": "low"})
            self.assertEqual(status, 200)
            request = KeptAlive.seen[-1][2]
            self.assertEqual((request["model"], request["response_format"], request["reasoning_effort"]),
                             (sent, schema, "low"))
            record = r.calls(tag)[-1]
            self.assertEqual((record["model"], record["model_asked"]), (sent, asked))
            self.assertIsNotNone(record["cost_usd"])
        self.assertAlmostEqual(led.state()["spent_usd"], sum(x["cost_usd"] for t in ("search", "agent") for x in r.calls(t)))

    def test_a_side_model_goes_as_asked_and_another_is_the_runs(self):
        r = self.relay(model="run-model", side_models=["reviewer"])
        self.post(r, "u", "/responses", {"model": "reviewer", "input": "x"})
        self.assertEqual(KeptAlive.seen[-1][2]["model"], "reviewer")
        self.post(r, "u", "/responses", {"model": "elsewhere", "input": "x"})
        self.assertEqual(KeptAlive.seen[-1][2]["model"], "run-model")
        side, other = r.calls("u")
        self.assertEqual((side["model"], side.get("side")), ("reviewer", True))
        self.assertEqual((other["model"], other["model_asked"], other.get("side")), ("run-model", "elsewhere", None))

    def test_a_side_model_may_be_sent_as_the_provider_names_it(self):
        r = self.relay(model="vendor/reader", side_models=["extractor=vendor/extractor"])
        self.post(r, "u", "/chat/completions", {"model": "extractor", "messages": []})
        self.assertEqual(KeptAlive.seen[-1][2]["model"], "vendor/extractor")
        rec = r.calls("u")[-1]
        self.assertEqual((rec["model"], rec["model_asked"], rec.get("side")), ("vendor/extractor", "extractor", True))

    def test_a_429_reaches_the_caller_as_sent_and_is_not_retried(self):
        r = self.relay(model="m")
        status, back, body = self.post(r, "u", "/chat/completions", {"model": "m", "mode": "429"})
        self.assertEqual((status, body), (429, b'{"error":{"message":"Rate limit reached"}}'))
        back = {k.lower(): v for k, v in back.items()}
        self.assertEqual((back["retry-after"], back["x-ratelimit-remaining-requests"]), ("7", "0"))
        self.assertEqual(len(KeptAlive.seen), 1)
        self.assertEqual(r.calls("u")[-1]["status"], 429)

    def test_a_benchmark_route_beside_an_anthropic_agent_takes_a_bearer_key(self):
        r = self.relay(model="claude-x", key_header="x-api-key")
        self.post(r, "u", "/messages", {"model": "claude-x", "max_tokens": 10, "messages": []}, {"x-api-key": relay.PLACEHOLDER_KEY})
        self.assertIn("x-api-key", {k.lower() for k in KeptAlive.seen[-1][1]})
        r.url("u-judge", model="judge-x")
        self.post(r, "u-judge", "/chat/completions", {"model": "any", "messages": []})
        sent = {k.lower(): v for k, v in KeptAlive.seen[-1][1].items()}
        self.assertEqual(sent["authorization"], "Bearer sk-real")
        self.assertFalse({"x-api-key", "anthropic-version"} & set(sent))

    def test_a_roles_routes_call_its_own_provider_with_its_own_key(self):
        other = ThreadingHTTPServer(("127.0.0.1", 0), KeptAlive)
        other.daemon_threads = True
        threading.Thread(target=other.serve_forever, daemon=True).start()
        self.addCleanup(other.shutdown)
        r = self.relay(model="claude-x", key_header="x-api-key",
                       upstreams={"judge": (f"http://127.0.0.1:{other.server_address[1]}/judge/v1", "sk-judge")})
        r.url("u-judge", model="judge-x")
        r.url("u-simulator", model="user-x")
        for tag, path in (("u", "/messages"), ("u-judge", "/chat/completions"), ("u-simulator", "/chat/completions")):
            self.assertEqual(self.post(r, tag, path, {"model": "any", "max_tokens": 5, "messages": []})[0], 200)
        (agent, a_head, _), (judge, j_head, j_body), (user, u_head, _) = KeptAlive.seen
        self.assertEqual((agent, a_head.get("x-api-key")), ("/v1/messages", "sk-real"))
        self.assertEqual((judge, j_head.get("Authorization"), j_body["model"]), ("/judge/v1/chat/completions", "Bearer sk-judge", "judge-x"))
        self.assertEqual((user, u_head.get("Authorization")), ("/v1/chat/completions", "Bearer sk-real"))   # no provider of its own: the agent's
        self.assertEqual((r.pool.opened, r.upstreams["judge"].pool.opened), (1, 1))
        self.assertNotIn("sk-judge", r._said(OSError("refused with sk-judge")))
        # a tag that merely ends in -judge, not one the run pinned, never reaches the judge's provider or key
        self.post(r, "x-judge", "/messages", {"model": "any", "max_tokens": 5, "messages": []})
        self.assertEqual((KeptAlive.seen[-1][0], KeptAlive.seen[-1][1].get("x-api-key")), ("/v1/messages", "sk-real"))

    def test_anthropic_messages_take_the_key_as_x_api_key_and_their_usage_is_read(self):
        r = self.relay(model="claude-x", key_header="x-api-key")
        status, _, body = self.post(r, "u", "/messages", {"model": "claude-x", "max_tokens": 10, "messages": []},
                                    {"x-api-key": relay.PLACEHOLDER_KEY})
        self.assertEqual(json.loads(body), MSG)
        sent = {k.lower(): v for k, v in KeptAlive.seen[-1][1].items()}
        self.assertEqual((sent["x-api-key"], sent["anthropic-version"]), ("sk-real", relay.ANTHROPIC_VERSION))
        self.assertNotIn("authorization", sent)
        rec = r.calls("u")[-1]["reply"]
        self.assertEqual(rec["text"], "hello")
        self.assertEqual(rec["tool_calls"], [{"name": "bash", "arguments": '{"cmd": "ls"}'}])
        self.assertEqual(rec["usage"], {"input": 132, "output": 3, "cached": 100, "reasoning": 0, "cache_write": 20})

    def test_tokens_written_to_a_cache_are_priced_apart_from_those_read_from_it(self):
        """The reply read 100 tokens and wrote 20: a write costs more than a fresh token, a read less."""
        row = {"input": 3.0, "cached": 0.3, "cache_write": 3.75, "output": 15.0}
        for prices, cost in ((row, 12 * 3.0 + 100 * 0.3 + 20 * 3.75 + 3 * 15.0),
                             ({k: v for k, v in row.items() if k != "cache_write"}, 12 * 3.0 + 100 * 0.3 + 20 * 3.0 + 3 * 15.0)):   # no price for a write: the input's
            r = self.relay(model="claude-x", key_header="x-api-key", prices={"claude-x": prices})
            self.post(r, "u", "/messages", {"model": "claude-x", "max_tokens": 10, "messages": []}, {"x-api-key": relay.PLACEHOLDER_KEY})
            rec = r.calls("u")[-1]
            self.assertEqual(rec["cost_from"], "estimate")
            self.assertAlmostEqual(rec["cost_usd"], cost / 1e6)

    def test_a_cache_write_said_in_the_chat_format_is_priced_as_one(self):
        """The usage of a real call that wrote 7,081 tokens, then of one that read them: charged 0.000889025 and 0.00007471 USD."""
        r = self.relay(prices={"m": {"input": 0.10, "output": 0.50, "cached": 0.01, "cache_write": 0.125}})
        wrote = relay._usage({"prompt_tokens": 7105, "completion_tokens": 3, "prompt_tokens_details": {"cached_tokens": 0, "cache_write_tokens": 7081}})
        self.assertEqual(wrote, {"input": 7105, "output": 3, "cached": 0, "reasoning": 0, "cache_write": 7081})
        self.assertAlmostEqual(r._cost("m", wrote)[0], 0.000889025)                  # 0.000712 at the input rate
        read = relay._usage({"prompt_tokens": 7105, "completion_tokens": 3, "prompt_tokens_details": {"cached_tokens": 7081, "cache_write_tokens": 0}})
        self.assertEqual(read, {"input": 7105, "output": 3, "cached": 7081, "reasoning": 0})
        self.assertAlmostEqual(r._cost("m", read)[0], 0.00007471)

    def test_mixed_cache_lifetimes_reach_cost_ledger_totals_and_spans(self):
        usage = {"input_tokens": 2048, "cache_read_input_tokens": 1800, "cache_creation_input_tokens": 248,
                 "output_tokens": 503, "cache_creation": {"ephemeral_5m_input_tokens": 148, "ephemeral_1h_input_tokens": 100}}
        row = {"input": 3.0, "output": 15.0, "cached": 0.3, "cache_write": 3.75, "cache_write_1h": 6.0}
        expected = (2048 * 3 + 1800 * 0.3 + 148 * 3.75 + 100 * 6 + 503 * 15) / 1e6
        with tempfile.TemporaryDirectory() as folder:
            led = ledger.Ledger.create(os.path.join(folder, "ledger.json"), 1.0)
            r = self.relay(model="m", prices={"m": row}, ledger=led.path)
            # Two real local HTTP exchanges: the same provider usage as JSON and SSE.
            for stream in (False, True):
                sse = ('data: ' + json.dumps({"type": "message_start", "message": {"usage": usage}}) + '\n\n'
                       + 'data: {"type":"message_delta","usage":{"output_tokens":503}}\n\n').encode()
                with mock.patch.dict(MSG, usage=usage), mock.patch(__name__ + ".MSG_SSE", sse):
                    status, _, body = self.post(r, "u", "/messages", {"model": "m", "max_tokens": 600, "messages": [], "stream": stream})
                self.assertEqual(status, 200)
                if stream:
                    self.assertEqual(body, sse)
                call = r.calls("u")[-1]
                self.assertEqual(call["reply"]["usage"], {"input": 4096, "output": 503, "cached": 1800,
                                                         "reasoning": 0, "cache_write": 248, "cache_write_1h": 100})
                self.assertAlmostEqual(call["cost_usd"], expected)
                tokens = job._call_span(0, call)["tokens"]
                self.assertEqual((tokens["input_tokens"], tokens["cache_read_tokens"], tokens["cache_write_tokens"]), (4096, 1800, 248))
            self.assertAlmostEqual(led.state()["spent_usd"], 2 * expected)
            self.assertEqual(job._usage_total(r.calls("u"))["cached"], 3600)
            self.assertEqual(job._usage_total(r.calls("u"))["input"], 8192)
            r.prices["m"] = {k: v for k, v in row.items() if k != "cache_write_1h"}
            normalized = relay._usage(usage)
            self.assertAlmostEqual(r._cost("m", normalized)[0], (2048 * 3 + 1800 * 0.3 + 248 * 3.75 + 503 * 15) / 1e6)
            self.assertEqual(r._cost("m", dict(normalized, cost=0.02)), (0.02, "provider"))

    def test_a_prompt_over_a_prices_size_is_priced_wholly_at_its_rates_its_cache_reads_and_writes_counted(self):
        """A prompt of 100,000 tokens is priced at the first rates, one of 100,001 at the second, every part of it."""
        row = {"input": 0.1, "output": 0.5, "cached": 0.01, "cache_write": 0.125,
               "above": [{"tokens": 100000, "input": 0.5, "output": 2.5, "cached": 0.05, "cache_write": 0.625}]}
        r = self.relay(model="m", prices={"m": row})
        for written, (fresh, read, write, out) in ((39990, (0.1, 0.01, 0.125, 0.5)), (39991, (0.5, 0.05, 0.625, 2.5))):
            usage = {"input_tokens": 10, "cache_read_input_tokens": 60000, "cache_creation_input_tokens": written, "output_tokens": 1000}
            with mock.patch.dict(MSG, usage=usage):
                self.assertEqual(self.post(r, "u", "/messages", {"model": "m", "max_tokens": 1000, "messages": []})[0], 200)
            self.assertAlmostEqual(r.calls("u")[-1]["cost_usd"], (10 * fresh + 60000 * read + written * write + 1000 * out) / 1e6)

    def test_anthropic_messages_streamed(self):
        r = self.relay(model="claude-x", key_header="x-api-key")
        _, _, body = self.post(r, "u", "/messages", {"model": "claude-x", "stream": True, "messages": []},
                               {"anthropic-version": "2099-01-01"})
        self.assertEqual(body, MSG_SSE)
        sent = KeptAlive.seen[-1]
        self.assertNotIn("stream_options", sent[2])                     # Chat Completions' only: Messages would refuse it
        self.assertEqual({k.lower(): v for k, v in sent[1].items()}["anthropic-version"], "2099-01-01")
        rec = r.calls("u")[-1]["reply"]
        self.assertEqual(rec["text"], "hi")
        self.assertEqual(rec["tool_calls"], [{"name": "bash", "arguments": '{"cmd":"ls"}'}])
        self.assertEqual(rec["usage"], {"input": 45, "output": 9, "cached": 40, "reasoning": 0})

    def test_an_endpoint_out_of_reach_is_a_502_recorded(self):
        r = relay.Relay("http://127.0.0.1:9/v1", "k", tempfile.mkdtemp()).start()
        self.addCleanup(r.stop)
        status, _, body = self.post(r, "u", "/chat/completions", {"model": "m"})
        self.assertEqual(status, 502)
        self.assertIn("could not reach", r.calls("u")[-1]["error"])

    def test_a_key_the_header_refuses_never_reaches_the_reply_or_the_record(self):
        """http.client quotes a header value it refuses in its error: a key
        read from a CRLF file, with a trailing CR, would have been sent to
        the agent and written into the run's records."""
        key = "sk-proj-SECRETSECRETSECRET\r"
        d = tempfile.mkdtemp()
        r = relay.Relay(self.base, key, d).start()
        self.addCleanup(r.stop)
        status, _, body = self.post(r, "u", "/chat/completions", {"model": "m"})
        self.assertEqual(status, 502)
        self.assertNotIn("SECRETSECRET", body.decode() if isinstance(body, bytes) else str(body))
        for name in os.listdir(d):
            with open(os.path.join(d, name)) as f:
                self.assertNotIn("SECRETSECRET", f.read())

    def test_a_key_the_provider_quotes_never_reaches_the_reply_or_the_record(self):
        """A provider's error can quote the key it refused: cut out of what the agent reads, streamed or not,
        and out of every file of the record, its exchanges kept or not. The rest of its words stay."""
        for mode in ("off", "whole"):
            r = self.relay(exchanges=mode)
            for stream in (False, True):
                status, _, body = self.post(r, "u", "/chat/completions", {"model": "m", "mode": "quote-key", "stream": stream})
                self.assertEqual(status, 401)
                self.assertIn(b"Incorrect API key provided: [REDACTED]", body)
            self.assertEqual(["provided: [REDACTED]" in c["error"] for c in r.calls("u")], [True, True])
            r.flush_exchanges()
            for folder, _, names in os.walk(r.dir):
                for name in names:
                    with open(os.path.join(folder, name), "rb") as f:
                        self.assertNotIn(b"sk-real", f.read(), (mode, name))

    def test_a_quoted_key_is_cut_out_before_the_error_is_cut_to_length(self):
        """The record keeps an error's first 300 characters, a text reply's first 200: a key quoted across
        that cut left its first part in calls.jsonl, where no key shape tells redact it is one."""
        key = "0f1e2d3c4b5a6978" * 4                  # no shape redact knows, as Together's
        r = relay.Relay(self.base, key, tempfile.mkdtemp()).start()
        self.addCleanup(r.stop)
        for pad, plain in ((250, False), (160, True)):
            status, _, _ = self.post(r, "u", "/chat/completions", {"model": "m", "mode": "quote-key", "pad": pad, "plain": plain})
            self.assertEqual(status, 401)
            self.assertIn("provided: [RED", r.calls("u")[-1]["error"])
        for folder, _, names in os.walk(r.dir):
            for name in names:
                with open(os.path.join(folder, name), "rb") as f:
                    self.assertNotIn(key[:12].encode(), f.read(), name)

    def test_a_run_refuses_such_a_key_before_it_starts(self):
        from nullius.standard.runner import run
        for key in ("sk-abc\r", " sk-abc", "\ufeffsk-abc", "sk-ab\u200bc"):
            with self.assertRaises(run.Refused):
                run.provider_endpoint("openai", {"OPENAI_API_KEY": key})
        self.assertEqual(run.provider_endpoint("openai", {"OPENAI_API_KEY": "sk-abc"})[1], "sk-abc")


ECHO = r"""
import sys
sys.path.insert(0, sys.argv[1])
from nullius.standard.protocols import jsonl
jsonl.serve({"echo": lambda **kw: {"got": kw}, "boom": lambda **kw: 1 / 0})
"""


class ProcTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        script = os.path.join(self.tmp, "p.py")
        open(script, "w").write(ECHO)
        app = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        self.p = jsonl.Proc([sys.executable, script, app], self.tmp, dict(os.environ), os.path.join(self.tmp, "log")).start()

    def tearDown(self):
        self.p.close()

    def test_an_error_reply_is_raised_and_the_program_goes_on(self):
        with self.assertRaisesRegex(jsonl.Failed, "ZeroDivisionError"):
            self.p.request("boom")
        self.assertEqual(self.p.request("echo"), {"got": {}})

    def test_a_program_that_asks_is_sent_each_requests_deadline(self):
        q = jsonl.Proc(self.p.cmd, self.tmp, dict(os.environ), os.path.join(self.tmp, "log3"), deadline=True).start()
        for timeout in (5, 300):
            before = time.time()
            got = q.request("echo", timeout=timeout, unit="a")["got"]
            self.assertEqual(got["unit"], "a")
            self.assertTrue(before + timeout <= got["deadline"] <= time.time() + timeout, got)
        q.close()

    def test_a_line_that_is_no_reply_is_raised_and_ends_the_program(self):
        code = "import sys\nfor line in sys.stdin:\n    sys.stdout.buffer.write(bytes.fromhex(sys.argv[1]) + b'\\n{}\\n'); sys.stdout.flush()\n"
        for line, said in ((b"caf\xe9", r"x: the reply is not UTF-8: b'caf\\xe9\\n'"),
                           (b"loading upstream data...", r"x: the reply is not JSON: 'loading upstream data...\\n'"),
                           (b"[1]", "x: the reply is not an object")):
            with self.subTest(line):
                q = jsonl.Proc([sys.executable, "-c", code, line.hex()], self.tmp, dict(os.environ),
                               os.path.join(self.tmp, "log2")).start()
                self.addCleanup(q.close)
                with self.assertRaisesRegex(jsonl.Failed, said):
                    q.request("x", timeout=10)              # at once, not "no reply in 10 s"
                with self.assertRaisesRegex(jsonl.Failed, "y: the program had already ended"):
                    q.request("y", timeout=10)              # never x's reply, the line after it

    def test_no_reply_in_time_is_raised(self):
        q = jsonl.Proc([sys.executable, "-c", "import time; time.sleep(30)"], self.tmp, dict(os.environ),
                       os.path.join(self.tmp, "log2")).start()
        with self.assertRaisesRegex(jsonl.Failed, "no reply in 1 s"):
            q.request("x", timeout=1)
        q.close()

    def test_a_program_that_ends_while_its_child_holds_its_stdout_is_reported_at_once(self):
        code = "import os, subprocess, sys\nsys.stdin.readline()\nsubprocess.Popen(['sleep', '60'])\nos._exit(3)\n"
        q = jsonl.Proc([sys.executable, "-c", code], self.tmp, dict(os.environ), os.path.join(self.tmp, "log2")).start()
        self.addCleanup(q.close)
        with self.assertRaisesRegex(jsonl.Failed, "x: the program ended without replying"):
            q.request("x", timeout=60)                  # not "no reply in 60 s"

    def test_a_request_the_program_does_not_read_ends_in_time_and_at_a_stop(self):
        """Larger than the pipe holds: the write itself waits for the program."""
        for stop in (False, True):
            with self.subTest(stop=stop):
                stopped = threading.Event()
                q = jsonl.Proc([sys.executable, "-c", "import time; time.sleep(30)"], self.tmp, dict(os.environ),
                               os.path.join(self.tmp, "log2"), stopped=stopped).start()
                self.addCleanup(q.close)
                if stop:
                    threading.Timer(1, stopped.set).start()
                before = time.time()
                with self.assertRaises(CancelledError if stop else jsonl.NoReply):
                    q.request("x", timeout=60 if stop else 1, history="x" * (1 << 20))
                self.assertLess(time.time() - before, 10)

    @unittest.skipUnless(os.path.isdir("/proc"), "finding what holds the pipe reads /proc")
    def test_closing_stops_a_child_in_a_session_of_its_own_that_holds_its_stdout(self):
        pid = os.path.join(self.tmp, "child.pid")
        code = ("import subprocess, sys\n"
                f"p = subprocess.Popen(['sleep', '60'], start_new_session=True); open({pid!r}, 'w').write(str(p.pid))\n"
                "for line in sys.stdin:\n    print('{}', flush=True)\n")
        q = jsonl.Proc([sys.executable, "-c", code], self.tmp, dict(os.environ), os.path.join(self.tmp, "log3")).start()
        self.assertEqual(q.request("x", timeout=10), {})
        with open(pid) as f:
            child = int(f.read())
        self.addCleanup(lambda: _running(child) and os.kill(child, signal.SIGKILL))
        t0 = time.time()
        q.close()
        self.assertLess(time.time() - t0, 20)           # not for as long as the child runs
        self.assertFalse(_running(child))


def _running(pid):
    """Running, not a zombie waiting for init to reap it."""
    try:
        with open(f"/proc/{pid}/stat") as f:
            return f.read().rsplit(")", 1)[1].split()[0] != "Z"
    except OSError:
        return False


class Failure(unittest.TestCase):
    """What a unit whose last call failed ends with: named so a retry is asked
    only of what a second call may mend (``retries``)."""

    def test_a_spent_credit_and_an_unknown_model_are_named_as_no_retry_mends(self):
        def named(status, said, **kw):
            return relay.failure([{"status": status, "error": said, **kw}])[0]
        self.assertEqual(named(429, "HTTP 429: Rate limit reached for requests"), "RateLimitError")
        # OpenAI's spent credit is a 429 too; Gemini says "exceeded your current quota" for its per-minute limit
        self.assertEqual(named(429, "HTTP 429: You exceeded your current quota", error_code="insufficient_quota"), "ApiUsageLimitError")
        self.assertEqual(named(429, "HTTP 429: You exceeded your current quota, please check your plan"), "RateLimitError")
        self.assertEqual(named(402, "HTTP 402: Insufficient credits"), "ApiUsageLimitError")
        self.assertEqual(named(402, "HTTP 402: no price for the model", refused="price"), "ApiError")
        for said in ("HTTP 400: xyz is not a valid model ID", "HTTP 400: Invalid model: foo", "HTTP 400: Model Not Exist",
                     "HTTP 404: models/x is not found for API version v1beta"):
            with self.subTest(said=said):
                self.assertEqual(named(int(said[5:8]), said), "ModelNotFoundError")
        for said in ("HTTP 400: This model's maximum context length is 8192 tokens", "HTTP 400: The model does not support tools"):
            with self.subTest(said=said):
                self.assertEqual(named(400, said), "ApiError")

    def test_the_providers_word_on_when_to_call_again_is_read(self):
        self.assertEqual(relay._retry_after([("Retry-After", "20")]), 20.0)
        self.assertEqual(relay._retry_after([("retry-after-ms", "1500")]), 1.5)
        self.assertEqual(relay._retry_after([("Retry-After", "Wed, 21 Oct 2015 07:28:00 GMT")]), 0.0)   # a date gone by
        self.assertIsNone(relay._retry_after([("Retry-After", "soon")]))
        self.assertIsNone(relay._retry_after([]))
        self.assertEqual(relay._code(b'{"error": {"message": "x", "type": "insufficient_quota", "code": "insufficient_quota"}}'),
                         "insufficient_quota")
        self.assertIsNone(relay._code(b'{"error": {"message": "x", "code": 429}}'))
        self.assertIsNone(relay._code(b"not json"))

    def test_a_spent_credit_openrouter_passes_on_is_a_usage_limit(self):
        """OpenRouter's ``code`` is its status, a number: a call's code is the provider's own, ``metadata.provider_code``
        else the code of ``metadata.raw``, so OpenAI's spent credit is a usage limit no retry mends, as from OpenAI
        directly, and an upstream rate limit said in words stays a rate limit."""
        quota = {"error": {"message": "You exceeded your current quota", "type": "insufficient_quota", "code": "insufficient_quota"}}
        for meta, code, kind in (({"raw": json.dumps(quota, indent=2), "provider_name": "OpenAI"}, "insufficient_quota", "ApiUsageLimitError"),
                                 ({"provider_code": "insufficient_quota", "raw": "x"}, "insufficient_quota", "ApiUsageLimitError"),
                                 ({"raw": "m is temporarily rate-limited upstream."}, None, "RateLimitError")):
            body = json.dumps({"error": {"message": "Provider returned error", "code": 429, "metadata": meta}}).encode()
            call = {"status": 429, "error": relay._said(429, body), "error_code": relay._code(body)}
            with self.subTest(meta=meta):
                self.assertEqual((call["error_code"], relay.failure([call])[0], relay.permanent(call)),
                                 (code, kind, kind == "ApiUsageLimitError"))

    def test_a_providers_reason_beneath_the_routers_message_is_kept(self):
        """OpenRouter's "Provider returned error" keeps the provider's reason in ``error.metadata.raw``, JSON or
        text: a call's error says it after the message, on one line, in UTF-8, within the cap, and a unit's
        failure is named by it as by a direct reply's."""
        def said(raw):
            return relay._said(400, json.dumps({"error": {"message": "Provider returned error", "code": 400,
                                                          "metadata": {"raw": raw, "provider_name": "OpenAI"}}}).encode())
        why = "Invalid schema for function 'shell': array schema missing items."
        for raw in (json.dumps({"error": {"message": why, "type": "invalid_request_error"}}, indent=2),
                    json.dumps({"type": "error", "error": {"type": "invalid_request_error", "message": why}}),
                    [{"path": ["tools", 0, "type"], "message": why}], why.replace(" array", "\n  array") + "\n"):
            with self.subTest(raw=raw):
                self.assertEqual(said(raw), "HTTP 400: Provider returned error: " + why)
        self.assertEqual(said('{"detail": "x"}'), 'HTTP 400: Provider returned error: {"detail": "x"}')   # no message: as it came
        self.assertEqual(said(json.dumps({"error": {"message": "ok \ud83d"}})), "HTTP 400: Provider returned error: ok ?")
        self.assertEqual(len(said("x" * 1000)), 300)
        over = said(json.dumps({"type": "error", "error": {"message": "prompt is too long: 1200 tokens > 1000 maximum"}}))
        self.assertEqual(relay.failure([{"status": 400, "error": over}], agent=True)[0], relay.CONTEXT_ERROR)
        gone = said(json.dumps({"error": {"message": "The model `x-1` does not exist or you do not have access to it."}}))
        self.assertEqual(relay.failure([{"status": 400, "error": gone}])[0], "ModelNotFoundError")




class BackgroundResponsesTest(unittest.TestCase):
    """The provider finishes a booked call on retrieval, possibly many times."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.seen = []
        self.streamed = False
        self.status = 200
        self.reply = {"object": "response", "id": "resp-1", "status": "queued", "output": [], "usage": None}
        owner = self

        class Provider(Upstream):
            def answer(self):
                raw = self.rfile.read(int(self.headers.get("Content-Length", 0)))
                owner.seen.append((self.command, self.path, self.headers.get("Authorization"), raw))
                body = json.dumps(owner.reply).encode()
                if owner.streamed:
                    body = b"".join(b"data: " + json.dumps(e).encode() + b"\n\n" for e in owner.streamed) \
                        if isinstance(owner.streamed, list) else \
                        b'data: ' + json.dumps({"type": "response.completed", "response": owner.reply}).encode() + b'\n\ndata: [DONE]\n\n'
                self.reply(owner.status, body, "text/event-stream" if owner.streamed else "application/json")

            do_POST = do_GET = do_DELETE = answer

        self.up = ThreadingHTTPServer(("127.0.0.1", 0), Provider)
        threading.Thread(target=self.up.serve_forever, daemon=True).start()
        self.addCleanup(self.up.server_close)
        self.addCleanup(self.up.shutdown)
        self.led = ledger.Ledger.create(os.path.join(self.tmp.name, "ledger.json"), 1.0)
        self.r = relay.Relay(f"http://127.0.0.1:{self.up.server_address[1]}/v1", "provider-key",
                             os.path.join(self.tmp.name, "records"), model="m",
                             prices={"m": {"input": 100000, "output": 100000}},
                             ledger=self.led.path, booking=lambda raw: 0.4).start()
        self.addCleanup(self.r.stop)

    def call(self, method="POST", path="/responses", tag="u1", body=None):
        data = json.dumps(body or {"model": "asked", "background": True, "input": "hi"}).encode() if method == "POST" else None
        req = urllib.request.Request(self.r.url(tag) + path, data=data, method=method)
        try:
            with urllib.request.urlopen(req) as got:
                return got.status, json.loads(got.read())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read())

    def finish(self, status="completed", usage=True):
        self.reply.update(status=status, usage={"input_tokens": 2, "output_tokens": 3} if usage else None)

    def test_polls_settle_once_and_background_calls_reach_the_cap(self):
        for i in range(2):
            self.reply.update(id=f"resp-{i}", status="queued", usage=None)
            self.assertEqual(self.call()[0], 200)
            self.assertAlmostEqual(self.led.state()["held_usd"], 0.4)
            self.assertEqual(self.led.state()["unsettled_usd"], 0)
            path = f"/responses/resp-{i}"
            self.assertEqual(self.call("GET", path)[1]["status"], "queued")
            self.finish()
            from concurrent.futures import ThreadPoolExecutor
            with ThreadPoolExecutor(max_workers=4) as pool:
                replies = list(pool.map(lambda _: self.call("GET", path + "?include=usage"), range(8)))
            self.assertTrue(all(status == 200 and body == self.reply for status, body in replies))
            self.assertEqual(self.led.state()["held_usd"], 0)
            self.assertAlmostEqual(self.led.state()["spent_usd"], (i + 1) * 0.5)
        charged = [c for c in self.r.calls("u1") if "cost_usd" in c]
        self.assertEqual([c["cost_usd"] for c in charged], [0.5, 0.5])
        self.assertTrue(all(c["model"] == "m" and c["model_asked"] == "asked" for c in charged))
        self.assertEqual(sum((c.get("reply", {}).get("usage") or {}).get("output", 0) for c in self.r.calls("u1")), 6)
        sent = len(self.seen)
        self.assertEqual(self.call()[0], 402)
        self.assertEqual(len(self.seen), sent)
        self.assertTrue(self.led.closed())
        self.assertEqual(self.call("GET", path)[0], 200)
        self.assertEqual(self.call("DELETE", path)[0], 200)
        self.assertEqual(self.seen[-1][:3], ("DELETE", "/v1" + path, "Bearer provider-key"))
        self.assertEqual(self.led.state()["spent_usd"], 1.0)

    def test_failed_poll_retains_hold_and_other_routes_cannot_claim_it(self):
        self.call()
        self.finish()
        self.call("GET", "/responses/resp-1", tag="u2")
        self.assertEqual(self.led.state()["spent_usd"], 0)
        self.assertEqual(self.led.state()["held_usd"], 0.4)
        self.status = 503
        self.reply = {"error": {"message": "temporarily unavailable"}}
        self.assertEqual(self.call("GET", "/responses/resp-1")[0], 503)
        self.assertEqual(self.led.state()["held_usd"], 0.4)
        self.status = 200
        self.reply = {"object": "response", "id": "resp-1", "output": []}
        self.finish("incomplete")
        self.call("GET", "/responses/resp-1")
        self.assertEqual(self.led.state()["spent_usd"], 0.5)

    def test_terminal_failure_without_usage_keeps_conservative_unsettled_cost(self):
        for status in ("failed", "cancelled", "completed"):
            with self.subTest(status=status):
                self.reply.update(id=status, status="queued", usage=None)
                self.call()
                self.finish(status, usage=False)
                for _ in range(2):
                    self.call("GET", "/responses/" + status)
                self.assertEqual(self.led.state()["held_usd"], 0)
                if status != "completed":
                    # Give the next case room without changing the existing holds.
                    self.led.reopen(3.0)
        self.assertAlmostEqual(self.led.state()["unsettled_usd"], 1.2)
        self.assertEqual(self.led.state()["spent_usd"], 0)

    def test_immediate_completion_is_not_billed_again_on_poll(self):
        self.finish()
        self.call()
        self.call("GET", "/responses/resp-1")
        self.assertEqual(self.led.state()["spent_usd"], 0.5)
        self.assertEqual(len([c for c in self.r.calls("u1") if "cost_usd" in c]), 1)

    def test_cancel_is_forwarded_after_cap_closes_and_settles_usage(self):
        self.call()
        self.led.reserve(2.0)  # closes admission, but the outstanding call can be cancelled
        self.finish("cancelled")
        self.assertEqual(self.call("POST", "/responses/resp-1/cancel", body={})[0], 200)
        self.assertEqual(self.seen[-1][:2], ("POST", "/v1/responses/resp-1/cancel"))
        self.assertEqual(self.led.state()["spent_usd"], 0.5)
        self.assertEqual(self.led.state()["held_usd"], 0)

    def test_settlement_failure_is_retried_without_duplicate_cost(self):
        self.call()
        self.finish()
        with mock.patch.object(self.r.ledger, "settle", side_effect=ledger.Unavailable("try later")):
            self.call("GET", "/responses/resp-1")
        self.assertEqual(self.led.state()["held_usd"], 0.4)
        self.call("GET", "/responses/resp-1")
        self.assertEqual(self.led.state()["held_usd"], 0)
        self.assertEqual(self.led.state()["spent_usd"], 0.5)
        self.assertEqual(len([c for c in self.r.calls("u1") if "cost_usd" in c]), 1)

    def test_stream_ended_before_a_terminal_response_settles_its_booking(self):
        created = {"type": "response.created", "response": dict(self.reply, status="in_progress")}
        error = {"type": "error", "code": "server_error", "message": "The server had an error"}
        for i, events in enumerate(([created, error], [created])):
            self.streamed = events
            req = urllib.request.Request(self.r.url("u1") + "/responses", method="POST",
                                         data=json.dumps({"model": "m", "stream": True, "input": "hi"}).encode())
            with urllib.request.urlopen(req) as got:
                got.read()
            self.assertEqual(self.led.state()["held_usd"], 0)
            self.assertAlmostEqual(self.led.state()["unsettled_usd"], 0.4 * (i + 1))
        self.assertEqual(self.r.responses, {})
        self.assertEqual([c["booked_usd"] for c in self.r.calls("u1")], [0.4, 0.4])

    def test_streamed_poll_and_uncapped_calls_also_record_usage_once(self):
        self.r.ledger = None
        self.call()
        self.finish()
        self.streamed = True
        for _ in range(2):
            with urllib.request.urlopen(self.r.url("u1") + "/responses/resp-1?stream=true") as got:
                self.assertIn(b"response.completed", got.read())
        calls = self.r.calls("u1")
        self.assertEqual([c["cost_usd"] for c in calls if "cost_usd" in c], [0.5])
        self.assertEqual(job._usage_total(calls)["output"], 3)


if __name__ == "__main__":
    unittest.main()
