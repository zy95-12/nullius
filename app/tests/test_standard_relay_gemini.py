"""The relay on Gemini's own API: the model is the path's, the key Google's header, and a call is recorded,
counted and capped as one that names its model in its body."""
from __future__ import annotations

import json
import os
import pathlib
import shutil
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest import mock

from nullius.standard.calls import exchanges, ledger, relay

KEY = "google-real-key"
REPLY = {"candidates": [{"content": {"role": "model", "parts": [{"text": "hello"}]}, "finishReason": "STOP", "index": 0}],
         "usageMetadata": {"promptTokenCount": 10, "toolUsePromptTokenCount": 1, "candidatesTokenCount": 2,
                           "thoughtsTokenCount": 3, "cachedContentTokenCount": 4, "totalTokenCount": 16}}
CHUNKS = [{"candidates": [{"content": {"role": "model", "parts": [{"text": "hel"}]}, "index": 0}],
           "usageMetadata": {"promptTokenCount": 10, "totalTokenCount": 10}},
          {"candidates": [{"content": {"role": "model", "parts": [{"text": "lo"}]}, "finishReason": "STOP", "index": 0}],
           "usageMetadata": {"promptTokenCount": 10, "candidatesTokenCount": 2, "totalTokenCount": 12}}]
SSE = b"".join(b"data: " + json.dumps(c).encode() + b"\r\n\r\n" for c in CHUNKS)
WRONG_KEY = {"error": {"code": 400, "message": "API key not valid. Please pass a valid API key.", "status": "INVALID_ARGUMENT"}}
EXHAUSTED = {"error": {"code": 429, "message": "Resource has been exhausted (e.g. check quota).", "status": "RESOURCE_EXHAUSTED",
                       "details": [{"@type": "type.googleapis.com/google.rpc.QuotaFailure", "violations": [{"quotaId": "PerMinute"}]},
                                   {"@type": "type.googleapis.com/google.rpc.RetryInfo", "retryDelay": "45s"}]}}
PNG = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR4nGMAAQAAAAUAAQ0KLbQAAAAASUVORK5CYII="


class Google(BaseHTTPRequestHandler):
    """Google's API as far as the relay meets it: a key in ``x-goog-api-key`` or it answers 400, the model and
    the method in the path, a stream as events with ``alt=sse`` and as a JSON array without."""
    seen = []

    def log_message(self, *a):
        pass

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        Google.seen.append((self.path, {k.lower(): v for k, v in self.headers.items()}, body))
        route, _, query = self.path.partition("?")
        mode = body.get("contents", [{}])[0].get("parts", [{}])[0].get("text")
        if self.headers.get("x-goog-api-key") != KEY:
            self.reply(400, WRONG_KEY)
        elif mode == "429":
            self.reply(429, EXHAUSTED)
        elif mode == "hollow":
            self.reply(200, {})
        elif route.endswith(":countTokens"):
            self.reply(200, {"totalTokens": 7})
        elif route.endswith(":streamGenerateContent"):
            self.reply(200, SSE if "alt=sse" in query else CHUNKS, "text/event-stream" if "alt=sse" in query else "application/json")
        else:
            self.reply(200, REPLY)

    def reply(self, status, body, kind="application/json"):
        body = body if isinstance(body, bytes) else json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def ask(text="hi", **more):
    return {"contents": [{"role": "user", "parts": [{"text": text}]}], **more}


class GeminiTest(unittest.TestCase):
    PRICES = {"gemini-run": {"input": 1.0, "cached": 0.1, "output": 10.0}}

    @classmethod
    def setUpClass(cls):
        cls.up = ThreadingHTTPServer(("127.0.0.1", 0), Google)
        threading.Thread(target=cls.up.serve_forever, daemon=True).start()
        cls.base = f"http://127.0.0.1:{cls.up.server_address[1]}/v1beta"

    @classmethod
    def tearDownClass(cls):
        cls.up.shutdown()

    def setUp(self):
        Google.seen = []

    def relay(self, key=KEY, **kw):
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, True)
        kw.setdefault("prices", self.PRICES)
        r = relay.Relay(self.base, key, os.path.join(tmp, "relay"), key_header="x-goog-api-key", **kw).start()
        self.addCleanup(r.stop)
        return r

    def post(self, r, tag, path, body):
        """As Google's client asks: its version before the path, the key it holds in Google's header."""
        req = urllib.request.Request(r.url(tag).removesuffix("/v1") + "/v1beta" + path, data=json.dumps(body).encode(),
                                     headers={"Content-Type": "application/json", "x-goog-api-key": relay.PLACEHOLDER_KEY})
        try:
            with urllib.request.urlopen(req) as got:
                return got.status, got.read()
        except urllib.error.HTTPError as e:
            with e:
                return e.code, e.read()

    def test_the_paths_model_is_sent_as_the_runs_with_googles_key_and_the_body_as_it_came(self):
        r = self.relay(model="gemini-run", side_models=["gemini-side"])
        body = ask(generationConfig={"maxOutputTokens": 64})
        status, got = self.post(r, "u1", "/models/gemini-asked:generateContent?key=" + relay.PLACEHOLDER_KEY, body)
        self.assertEqual((status, json.loads(got)), (200, REPLY))
        path, headers, sent = Google.seen[-1]
        self.assertEqual(path, "/v1beta/models/gemini-run:generateContent")        # the caller's key left its query too
        self.assertEqual((headers["x-goog-api-key"], headers.get("authorization")), (KEY, None))
        self.assertEqual(sent, body)                                                # no model put into it
        rec = r.calls("u1")[-1]
        self.assertEqual((rec["path"], rec["model"], rec["model_asked"], rec["status"]),
                         ("/models/gemini-run:generateContent", "gemini-run", "gemini-asked", 200))
        # a tool's prompt beside the prompt, the thoughts beside the candidates
        self.assertEqual(rec["reply"], {"text": "hello", "tool_calls": [], "end": "STOP",
                                        "usage": {"input": 11, "output": 5, "cached": 4, "reasoning": 3}})
        self.assertAlmostEqual(rec["cost_usd"], (7 * 1.0 + 4 * 0.1 + 5 * 10.0) / 1e6)
        self.assertEqual((rec["request"]["n_messages"], rec["request"]["last"], rec["request"]["stream"]),
                         (1, [{"role": "user", "content": "hi"}], False))
        self.post(r, "u1", "/models/gemini-side:generateContent", body)            # a side model, sent as asked
        self.assertEqual(Google.seen[-1][0], "/v1beta/models/gemini-side:generateContent")
        self.assertTrue(r.calls("u1")[-1]["side"])
        pinned = r.url("u1-judge", model="tunedModels/judge").removesuffix("/v1") + "/v1beta/models/gemini-asked:generateContent"
        urllib.request.urlopen(urllib.request.Request(pinned, data=json.dumps(body).encode())).read()
        self.assertEqual(Google.seen[-1][0], "/v1beta/tunedModels/judge:generateContent")

    def test_a_stream_passes_as_it_came_and_its_last_usage_is_the_calls(self):
        r = self.relay()
        status, got = self.post(r, "u1", "/models/gemini-run:streamGenerateContent?alt=sse", ask())
        self.assertEqual((status, got), (200, SSE))
        self.assertEqual(Google.seen[-1][0], "/v1beta/models/gemini-run:streamGenerateContent?alt=sse")
        rec = r.calls("u1")[-1]
        self.assertEqual((rec["model"], rec["request"]["stream"], rec["reply"]["text"], rec["reply"]["end"]),
                         ("gemini-run", True, "hello", "STOP"))
        self.assertEqual(rec["reply"]["usage"], {"input": 10, "output": 2, "cached": 0, "reasoning": 0})
        self.assertEqual((rec["pieces"], rec["ttft"] > 0, rec["ttfb"] > 0), (2, True, True))    # timed as any stream of events
        status, got = self.post(r, "u1", "/models/gemini-run:streamGenerateContent", ask())     # no alt=sse: a JSON array
        self.assertEqual((status, json.loads(got)), (200, CHUNKS))
        rec = r.calls("u1")[-1]
        self.assertEqual((rec["reply"]["text"], rec["reply"]["usage"]["output"]), ("hello", 2))
        self.assertEqual({k: rec[k] for k in relay.TIMED}, dict.fromkeys(relay.TIMED))          # an answer that came whole: none timed
        self.post(r, "u1", "/models/gemini-run:countTokens", ask())
        self.assertNotIn("ttft", r.calls("u1")[-1])                                             # a token count is no answer

    def test_googles_refusals_reach_the_caller_and_name_the_units_failure(self):
        r = self.relay()
        status, got = self.post(r, "u1", "/models/gemini-run:generateContent", ask("429"))
        self.assertEqual((status, json.loads(got)), (429, EXHAUSTED))
        rec = r.calls("u1")[-1]
        self.assertEqual((rec["status"], rec["error_code"], relay.failure(r.calls("u1"))[0]), (429, "RESOURCE_EXHAUSTED", "RateLimitError"))
        self.assertEqual(rec["retry_after"], 45.0)                                             # its RetryInfo, Google's Retry-After
        status, _ = self.post(r, "u1", "/models/gemini-run:generateContent", ask("hollow"))     # a 200 that holds no reply
        self.assertEqual((status, r.calls("u1")[-1]["answered"]), (502, 200))
        status, _ = self.post(r, "u1", "/tunedModels/mine:generateContent", ask("hollow"))      # a tuned model's too
        self.assertEqual((status, r.calls("u1")[-1]["answered"]), (502, 200))
        wrong = self.relay(key="google-wrong-key")
        status, got = self.post(wrong, "u1", "/models/gemini-run:generateContent", ask())
        self.assertEqual((status, json.loads(got)), (400, WRONG_KEY))                         # Google's 400 for a key it refuses
        self.assertEqual(relay.failure(wrong.calls("u1"))[0], "AgentAuthenticationError")
        self.assertTrue(relay.permanent(wrong.calls("u1")[-1]))
        self.assertIsNotNone(relay.fatal(wrong.dir))

    def test_the_spending_cap_and_the_call_cap_hold_a_model_named_in_the_path(self):
        led = ledger.Ledger.create(os.path.join(tempfile.mkdtemp(), "ledger.json"), 1.0)
        self.addCleanup(shutil.rmtree, os.path.dirname(led.path), True)
        r = self.relay(ledger=led.path, max_calls=2)
        self.assertEqual(self.post(r, "u1", "/models/gemini-run:generateContent", ask())[0], 200)
        rec = r.calls("u1")[-1]
        self.assertGreater(rec["booked_usd"], 0)
        self.assertAlmostEqual(led.state()["spent_usd"], rec["cost_usd"])
        status, got = self.post(r, "u1", "/models/gemini-other:generateContent", ask())        # no price: not sent
        self.assertEqual((status, json.loads(got)["error"]["code"], r.calls("u1")[-1]["refused"]), (402, "unpriced_model", "price"))
        self.assertEqual(self.post(r, "u1", "/models/gemini-run:countTokens", ask())[0], 200)   # free: neither booked nor counted
        self.assertNotIn("booked_usd", r.calls("u1")[-1])
        self.assertEqual(self.post(r, "u1", "/models/gemini-run:generateContent", ask("429"))[0], 429)   # refused by Google: not counted
        self.assertEqual(self.post(r, "u1", "/models/gemini-run:streamGenerateContent?alt=sse", ask())[0], 200)
        sent = len(Google.seen)
        status, got = self.post(r, "u1", "/models/gemini-run:generateContent", ask())
        self.assertEqual((status, json.loads(got)["error"]["code"], r.calls("u1")[-1]["refused"]), (402, "unit_call_cap", "calls"))
        self.assertEqual(len(Google.seen), sent)
        self.assertEqual(relay.failure(r.calls("u1"))[0], relay.CALLS_ERROR)
        small = ledger.Ledger.create(os.path.join(os.path.dirname(led.path), "small.json"), 1e-7)
        r = self.relay(ledger=small.path)
        status, got = self.post(r, "u1", "/models/gemini-run:generateContent", ask())
        self.assertEqual((status, json.loads(got)["error"]["type"], r.calls("u1")[-1]["refused"]), (402, "spending_cap", "cap"))
        self.assertEqual(len(Google.seen), sent)
        alias = self.relay(model="gemma3:27b", prices={"gemma3:27b": self.PRICES["gemini-run"]}, max_calls=1)   # a gateway's, ':' in it
        self.assertEqual(self.post(alias, "u1", "/models/gemini-asked:generateContent", ask())[0], 200)
        self.assertEqual((Google.seen[-1][0], alias.calls("u1")[-1]["reply"]["text"]), ("/v1beta/models/gemma3%3A27b:generateContent", "hello"))
        self.assertEqual(self.post(alias, "u1", "/models/gemini-asked:generateContent", ask())[0], 402)

    def test_a_body_that_is_no_json_object_is_refused_unsent(self):
        """Google takes other encodings; the caps read none, so such a call would pass them unbooked and uncounted."""
        r = self.relay(model="gemini-run", max_calls=1)
        for body in (b"\x0a\x02hi", b"[]", b"{}", b""):
            req = urllib.request.Request(r.url("u1").removesuffix("/v1") + "/v1beta/models/gemini-asked:generateContent", data=body,
                                         method="POST", headers={"Content-Type": "application/x-protobuf"})
            with self.assertRaises(urllib.error.HTTPError) as e:
                urllib.request.urlopen(req)
            e.exception.close()
            self.assertEqual(e.exception.code, 400, body)
        self.assertEqual(Google.seen, [])

    def test_an_inline_picture_is_no_prompt_to_book_and_is_kept_once_or_left_out(self):
        body = ask(tools=[{"functionDeclarations": [{"name": "click"}]}])
        body["contents"][0]["parts"].append({"inlineData": {"mimeType": "image/png", "data": PNG}})
        raw = json.dumps(body).encode()
        for b in (body, json.loads(raw.decode().replace("inlineData", "inline_data").replace("mimeType", "mime_type"))):   # either spelling Google takes
            self.assertEqual(ledger.bound(b, json.dumps(b).encode(), self.PRICES["gemini-run"], output=False) * 1e6,
                             -(-(len(json.dumps(b)) - len(PNG)) // 3))
        for mode, kept in (("whole", True), ("text", False)):
            r = self.relay(model="gemini-run", exchanges=mode)
            self.post(r, "u1", "/models/gemini-asked:generateContent", body)
            r.flush_exchanges()
            folder = os.path.join(r.dir, exchanges.FOLDER)
            (line,) = exchanges.lines(folder, "u1")
            self.assertEqual((line["path"], sorted(line["sent"])), ("/models/gemini-run:generateContent", ["contents", "tools"]))
            self.assertEqual(sorted(line["sent"]["contents"]), ["parts"])                      # the conversation by part, as messages are
            stored = "".join(pathlib.Path(folder, f).read_text() for f in os.listdir(folder) if f.endswith(".jsonl"))
            self.assertNotIn(PNG, stored)
            self.assertEqual(os.path.isdir(os.path.join(folder, exchanges.BLOBS)), kept)
            self.assertEqual(exchanges.check(folder, "u1", 1)["same"], kept)                   # whole: the bytes Google was sent

    def test_a_reply_is_read_by_its_parts(self):
        path = "/models/gemini-run:generateContent"
        said = json.dumps({"candidates": [{"content": {"parts": [{"text": "let me see", "thought": True}, {"text": "clicking"},
                                                                 {"functionCall": {"name": "click", "args": {"x": 1}}}]},
                                           "finishReason": "STOP"}]}).encode()
        got = relay.read_reply(path, said, False, reasoning=True)
        self.assertEqual((got["text"], got["reasoning"], got["tool_calls"]),
                         ("clicking", "let me see", [{"name": "click", "arguments": '{"x": 1}'}]))
        blocked = json.dumps({"promptFeedback": {"blockReason": "SAFETY"}, "usageMetadata": {"promptTokenCount": 3}}).encode()
        self.assertEqual(relay.read_reply(path, blocked, False)["usage"]["input"], 3)
        self.assertIsNone(relay._hollow(path, blocked))                                        # a reply, with no candidate
        self.assertEqual(relay.reply_facts(path, blocked, False), {"end": "blocked: SAFETY"})
        self.assertEqual(relay.named("/models/gemini-2.5-flash:generateContent?alt=sse"), ("gemini-2.5-flash", "generateContent"))
        self.assertIsNone(relay.named("/models/gemini-2.5-flash"))                             # a model's description, no call

    def test_the_sidecar_takes_googles_key_header(self):
        """A container run's relay is started with ``--key-header``: the relay it builds sends the key in that header."""
        class Built(Exception):
            pass
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(relay, "Relay", side_effect=Built) as made:
            with open(os.path.join(tmp, "k"), "w") as f:
                f.write("key")
            with self.assertRaises(Built):
                relay.serve(["--base", self.base, "--record", tmp, "--key-file", os.path.join(tmp, "k"),
                             "--key-header", "x-goog-api-key"])
        self.assertEqual(made.call_args.kwargs["key_header"], "x-goog-api-key")


if __name__ == "__main__":
    unittest.main()
