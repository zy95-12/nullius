"""The model endpoint every agent, driver and Module of a run is given.

It listens on 127.0.0.1, holds the real key and adds it on the way out, so
what it relays for never holds one: their requests carry a placeholder, and an
error, which can quote the key it was sent, is read whole, streamed or not, and
passed back with the key cut out. Each unit has a route of its own,
``http://127.0.0.1:<port>/<tag>/v1``, so a call is known by the unit that made
it without reading its content.

A reply is passed through as it arrives - a streamed one (server-sent events)
byte for byte - and recorded once it is complete, one line per call in
``<record_dir>/<tag>.jsonl``: when it started and ended, the model, the status,
the tokens, and an abridged request and reply. Four API shapes are read,
Chat Completions, Responses, Anthropic's Messages and Gemini's own
(``generateContent``), streamed or not. An answered model call is timed as its
reply arrives (:func:`latency`): ``ttfb``, the seconds to its headers, ``ttft``, to its first piece, ``tpot``, the
seconds each later output token took, ``reasoning_time``, ``stall`` and ``pieces``; a reply not streamed arrives
whole and says ``null`` for each, never 0. A call keeps the provider's names for it: ``request_id``, its reply
header, and the reply's own ``id``. :func:`reply_facts` extracts ``served_by``, ``end`` and errors on successful HTTP responses. This leaves the caller's reply unchanged and affects only the cost of failed Responses. The
cost is the provider's when it says it (OpenRouter's ``usage.cost``), else an
estimate from ``prices`` when one is given for exactly that model (the
user's price list, ``nullius.prices``), marked as an estimate. A Responses object answered 200 that failed (its ``end``) with no usage
costs 0, marked as failed: the provider keeps no generation for it, and a
key's usage compared with the relay's sum would show one billed after all.
A background Responses call keeps its booking until a terminal reply. Its
first terminal retrieval records the usage and cost under the original
model; repeated polls carry neither again. Polling, deletion and a known
response's cancellation remain available after admission closes.

What the relay changes on the way is kept small, so a call through it costs
what the same call made directly would: the connection to the provider is
kept open between calls; the caller's headers go on as they came - an agent's session
and Module headers are the provider's to read - except the credentials,
which the relay replaces with its own key, and the headers of the hop itself;
the provider's headers come back the same way (its request id, its rate
limits). It never answers for the provider: a 429 reaches the caller and the
record as it was sent, which is what makes rate limits measurable.

Another is a run's cap on a unit's model calls (``max_calls``): the agent's
own route (the unit's tag alone, never its judge's or its simulated user's)
counts each call the provider answered, and once the count reaches the cap
the next call is refused with a 402 the record says ``refused: calls``. A
call the provider refused (a 429, an error) is not counted, so a rate limit
never reads as the agent's steps. Calls in flight together may pass it by
the few that were already sent.

A run may pin, for a model, the serving providers that may answer it
(``serving``, OpenRouter's routing): the relay then puts
``provider: {order, allow_fallbacks: false}`` on every request it sends as
that model, in place of the caller's own, and records both, cleaned of
credentials. Without a pin a request's body goes on as it did.

A run may also set, for a model, how much it reasons (``reasoning``, one of
``LEVELS``): the relay puts it on every request sent as that model, in place
of the caller's own, in the field the request's API reads (:func:`think`).

A run may also keep each call of an agent's route whole (``exchanges``):
the request as sent, by part, and the reply as it arrived, beside the call
record, which then numbers those calls (``n``). The call record is ready
before the reply ends. A single worker saves the exchanges in call record
order. Stop waits for those writes, as does a replay reading one back.

Gemini's own API names its model in the path (``/models/<model>:<method>``)
and streams by another method there (:func:`named`). The relay reads the model
from the path and puts the one it sends back there, so the caps, the record,
the price and a model sent in another's place hold as for a model named in
the body, which is sent on as it came. A serving pin and a reasoning level
are fields of the other APIs' bodies: neither is put on a call of this one.

One answer is the relay's own: a run with a spending cap (``ledger``) books
each call before it goes out, and a call that does not fit is not sent. Its
caller gets a 402 that names the relay and the cap, and the record says
``refused``, so it never reads as the provider's error.
"""
from __future__ import annotations

import base64
import binascii
import bisect
import hashlib
import http.client
import json
import os
import queue
import re
import select
import socket
import threading
import time
import urllib.parse
import uuid
import weakref
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Callable, Dict, List, Optional

from nullius import ondisk, prices as price_list
from nullius.redact import redact
from nullius.standard.calls import exchanges as exchange_store, ledger as ledgers

PLACEHOLDER_KEY = "nullius-relay"
_TAG = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
TIMEOUT = 900                       # one call, streamed or not: a long reasoning turn is still one call
STOP_WAIT = 30                      # stop() waits this long for calls in flight, then cuts them off
# The headers of one hop, which a proxy never passes on (RFC 9110, 7.6.1).
_HOP = {"connection", "keep-alive", "proxy-authenticate", "proxy-authorization", "proxy-connection", "te", "trailer",
        "trailers", "transfer-encoding", "upgrade"}
# Not passed on from the caller: the hop's, the ones the relay sets itself
# (the body it may have rewritten has a length of its own; it asks for an
# uncompressed reply so it can read the reply), and cookies.
_NOT_SENT = _HOP | {"host", "content-length", "accept-encoding", "cookie", "cookie2"}
# A credential, whatever the vendor calls it: the relay's key replaces it.
# The account headers go with them - the relay's key says whose account it is.
_CREDENTIAL = re.compile(r"authorization|api[-_]?key|auth|token|secret|password|credential|"
                         r"^openai-organization$|^openai-project$", re.I)
# Not passed back: the hop's, cookies, and what this server writes itself.
_NOT_RETURNED = _HOP | {"set-cookie", "set-cookie2", "content-length", "date", "server"}
# A kept connection the provider closed while it sat idle fails like this as
# the request is written: worth one new connection.
_STALE = (http.client.RemoteDisconnected, ConnectionResetError, BrokenPipeError, ConnectionAbortedError)
ANTHROPIC_VERSION = "2023-06-01"
CONTEXT_ERROR = "ContextWindowExceededError"
STOP = "stop"
FATAL = "fatal.json"
OVERFLOW = "context window"
COMPLETION = re.compile(r"^/(?:chat/completions|completions|messages|responses|(?:models|tunedModels)/[^/:]+:generateContent)$")
# Gemini's own API: the model in the path, the method after its last colon (generateContent, streamGenerateContent,
# countTokens); a gateway's model can hold one (gemma3:27b)
_NAMED = re.compile(r"^/(models|tunedModels)/([^/]+):([A-Za-z]+)$")
VERSIONS = ("/v1/", "/v1beta/")      # the version a client puts before its path: the provider's base holds its own
RESPONSE = re.compile(r"/responses/([^/]+)(/cancel)?")       # a Responses call made earlier, read again or ended: no call of its own
_WHOLE = ((b"\x89PNG\r\n\x1a\n", b"IEND\xaeB`\x82", "image/png"), (b"\xff\xd8\xff", b"\xff\xd9", "image/jpeg"),
          (b"GIF87a", b";", "image/gif"), (b"GIF89a", b";", "image/gif"))
_CONTEXT = re.compile(r"context[ _-]?(length|window|limit)|prompt is too long|token count .{0,40}exceeds"
                      r"|input length .{0,40}exceeds", re.I)          # the last: vLLM's, DeepInfra's


def _cut(text, n=4000):
    if not isinstance(text, str) or n is None or len(text) <= n:
        return text
    return text[: n // 4] + f"\n[... {len(text) - n} characters left out ...]\n" + text[-(3 * n // 4):]


def _said(status: int, body: bytes, keys=()) -> str:
    """An error reply's message, then the provider's own reason beneath it when the message does not
    say it (OpenRouter's ``error.metadata.raw``): the message of its JSON, else its text; ``keys`` cut
    out before it is cut short, which would leave a key's first part."""
    for k in exchange_store.secret_keys(keys):
        body = body.replace(k.encode(), b"[REDACTED]")
    try:
        e = json.loads(body).get("error") or {}
        m = e.get("message") if isinstance(e, dict) else str(e)
    except Exception:
        e, m = None, body[:200].decode("utf-8", "replace")
    m = _reason(e, m)
    # a lone surrogate (JSON's "\ud83d", a string cut inside an emoji) would fail the trial's UTF-8 files
    return f"HTTP {status}: {m or ''}".strip()[:300].encode("utf-8", "replace").decode("utf-8")


def _reason(e, m):
    """``m``, the message of the error object ``e``, then the provider's own reason beneath it when ``m``
    does not say it (OpenRouter's ``error.metadata.raw``): the message of its JSON, else its text, on one line."""
    raw = e["metadata"].get("raw") if isinstance(e, dict) and isinstance(e.get("metadata"), dict) else None
    if raw:
        try:
            why = json.loads(raw) if isinstance(raw, str) else raw
        except Exception:                                # text, or JSON too deep to read: as it came
            why = raw
        while isinstance(why, (dict, list)) and why:     # OpenAI's, Anthropic's or Google's error; a list's first
            why = why[0] if isinstance(why, list) else why.get("message") or why.get("error")
        if not isinstance(why, str):                     # JSON with no message: as it came
            why = raw if isinstance(raw, str) else json.dumps(raw)
        why = " ".join(why.split())
        if why not in str(m or ""):
            m = f"{m}: {why}" if m else why
    return m


def _code(body: bytes) -> Optional[str]:
    """An error reply's own code (OpenAI's ``code`` or ``type``, Google's ``status``), None when it gives none.
    Under a ``code`` that is a number, OpenRouter's status, the provider's own first: ``metadata.provider_code``,
    else the code of the provider's reply in ``metadata.raw``."""
    try:
        e = json.loads(body).get("error")
    except Exception:
        return None
    if not isinstance(e, dict):
        return None
    meta = e.get("metadata") if isinstance(e.get("metadata"), dict) else {}
    own = meta.get("provider_code") if isinstance(meta.get("provider_code"), str) else _code(meta.get("raw"))
    code = e.get("code") if isinstance(e.get("code"), str) else own or e.get("type") or e.get("status")
    return code[:80] if isinstance(code, str) and code else None


def _retry_after(headers) -> Optional[float]:
    """Seconds the provider says to wait (``Retry-After``, in seconds or as a date; ``retry-after-ms``), None when unsaid."""
    got = {n.lower(): v for n, v in headers or ()}
    try:
        if "retry-after-ms" in got:
            return max(0.0, float(got["retry-after-ms"]) / 1000)
        if "retry-after" in got:
            v = got["retry-after"].strip()
            try:
                return max(0.0, float(v))
            except ValueError:
                from email.utils import parsedate_to_datetime
                return max(0.0, parsedate_to_datetime(v).timestamp() - time.time())
    except (TypeError, ValueError, OverflowError):
        return None
    return None


def _retry_delay(body: bytes) -> Optional[float]:
    """Seconds Google says to wait, in its error's details (``RetryInfo``'s ``retryDelay``, ``"45s"``), None when unsaid."""
    try:
        said = next(d["retryDelay"] for d in json.loads(body)["error"]["details"] if isinstance(d, dict) and "retryDelay" in d)
        return max(0.0, float(said.removesuffix("s")))
    except Exception:
        return None


# Google's words for a key it refuses, under a 400
_NO_KEY = re.compile(r"\bAPI key not valid\b", re.I)
# a provider's words for a model it does not have: no second call finds it
_NO_MODEL = re.compile(r"\b(not a valid model|invalid model|unknown model|no such model)\b"
                       r"|\bmodels?\b[^.]{0,80}?\b(does not exist|not exist|not found)\b", re.I)


def _count(v) -> int:
    """A token count as a usage says it: a whole number from 0 up that a page can print, else 0 (a string, a NaN,
    a negative one, a 400-digit one)."""
    return v if type(v) is int and 0 <= v <= 2 ** 53 else 0


def named(path: str) -> Optional[tuple]:
    """(model, method) of a call in Gemini's own API, which names its model in the path
    (``/models/gemini-2.5-flash:generateContent``, a tuned model as ``tunedModels/<name>``); None for another API's."""
    m = _NAMED.match(urllib.parse.unquote(path.split("?")[0]))
    return (m[2] if m[1] == "models" else f"{m[1]}/{m[2]}", m[3]) if m else None


def _renamed(path: str, model: str) -> str:
    """A path of Gemini's own API (:func:`named`) with ``model`` in the place of the one it names."""
    query = path.partition("?")[1:]
    return "/" + ("" if "/" in model else "models/") + urllib.parse.quote(model, safe="/") + ":" + named(path)[1] + "".join(query)


def _gemini_usage(u) -> Optional[dict]:
    """Gemini's ``usageMetadata`` in :func:`_usage`'s shape. Its prompt count holds the cached tokens; a tool's
    results are counted beside the prompt, and the thoughts beside the candidates: both are added, input and output."""
    if not isinstance(u, dict):
        return None
    thought = _count(u.get("thoughtsTokenCount"))
    return {"input": _count(u.get("promptTokenCount")) + _count(u.get("toolUsePromptTokenCount")),
            "output": _count(u.get("candidatesTokenCount")) + thought,
            "cached": _count(u.get("cachedContentTokenCount")), "reasoning": thought}


def _gemini_chunks(body: bytes, events) -> List[dict]:
    """Gemini sends objects or arrays, in events (alt=sse) or as one JSON reply."""
    if events is None:
        try:
            events = [(len(body), json.loads(body))]
        except ValueError:
            return []
    return [ch for _, obj in events for ch in (obj if isinstance(obj, list) else [obj]) if isinstance(ch, dict)]


def _gemini_reply(chunks: List[dict], limit: Optional[int]) -> dict:
    """What a Gemini reply said, its chunks together: the first candidate's text and function calls, its thoughts
    apart, and the last usage given. {} when no chunk is a reply (an error, a token count, an embedding)."""
    if not any(k in ch for ch in chunks for k in ("candidates", "usageMetadata", "promptFeedback")):
        return {}
    text, calls, thought, usage = [], [], [], None
    for ch in chunks:
        first = ch["candidates"][0] if isinstance(ch.get("candidates"), list) and ch["candidates"] else None
        content = first.get("content") if isinstance(first, dict) else None
        for p in (content.get("parts") if isinstance(content, dict) else None) or []:
            if not isinstance(p, dict):
                continue
            if isinstance(p.get("functionCall"), dict):
                calls.append({"name": p["functionCall"].get("name"), "arguments": _cut(json.dumps(p["functionCall"].get("args")), limit)})
            elif isinstance(p.get("text"), str):
                (thought if p.get("thought") else text).append(p["text"])
        usage = _gemini_usage(ch.get("usageMetadata")) or usage
    return {"text": "".join(text), "tool_calls": calls, "usage": usage, "reasoning": "".join(thought)}


def _usage(u: Optional[dict]) -> Optional[dict]:
    """Chat Completions', Responses' and Messages' usage, in one shape:
    ``input`` counts every prompt token, ``cached`` those of them a cache
    served. ``cache_write`` counts writes separately; ``cache_write_1h`` is
    their one-hour subset when reported. Anthropic's ``input_tokens`` excludes
    cache reads and writes, so both are added to input, once. Chat Completions
    already includes both in ``prompt_tokens``. ``output`` counts every token
    the model wrote, ``reasoning`` those of them it reasoned with: a provider
    that counts reasoning apart from the completion (xAI) says so by its total,
    and both are then the output. A count or a cost that is no number
    (``_count``) is not taken: a provider's word is read, never trusted."""
    if not isinstance(u, dict):
        return None
    of = lambda d: d if isinstance(d, dict) else {}
    inp = _count(u.get("prompt_tokens", u.get("input_tokens")))
    out = _count(u.get("completion_tokens", u.get("output_tokens")))
    det = of(u.get("prompt_tokens_details") or u.get("input_tokens_details"))
    rdet = of(u.get("completion_tokens_details") or u.get("output_tokens_details"))
    reasoning = _count(rdet.get("reasoning_tokens")) or _count(rdet.get("thinking_tokens"))
    if reasoning and _count(u.get("total_tokens")) == inp + out + reasoning:
        out += reasoning
    cached = _count(det.get("cached_tokens"))
    written = _count(u.get("cache_creation_input_tokens"))
    if "cache_read_input_tokens" in u or "cache_creation_input_tokens" in u:
        cached = _count(u.get("cache_read_input_tokens"))
        inp += cached + written
    else:
        written = _count(det.get("cache_write_tokens"))
    got = {"input": inp, "output": out, "cached": cached, "reasoning": reasoning}
    if written:
        got["cache_write"] = written
        hour = _count(of(u.get("cache_creation")).get("ephemeral_1h_input_tokens"))
        if hour:
            got["cache_write_1h"] = min(hour, written)
    cost = u.get("cost")
    if type(cost) in (int, float) and 0 <= cost <= 2 ** 53:
        got["cost"] = cost
    return got


def _text_of_responses(resp: dict, limit: Optional[int] = 2000) -> (str, List[dict]):
    text, calls = [], []
    for item in resp.get("output") or []:
        if item.get("type") == "message":
            for c in item.get("content") or []:
                if c.get("type") in ("output_text", "text"):
                    text.append(c.get("text") or "")
        elif item.get("type") in ("function_call", "custom_tool_call", "local_shell_call"):
            calls.append({"name": item.get("name") or item.get("type"),
                          "arguments": _cut(item.get("arguments") or item.get("input") or json.dumps(item.get("action")), limit)})
    return "".join(text), calls


def _reasoning_of_responses(resp: dict) -> str:
    """A Responses object's reasoning items: their text, else their summary."""
    out = []
    for item in resp.get("output") or []:
        if isinstance(item, dict) and item.get("type") == "reasoning":
            said = [c.get("text") or "" for c in item.get("content") or [] if isinstance(c, dict) and c.get("type") == "reasoning_text"]
            out += said or [c.get("text") or "" for c in item.get("summary") or [] if isinstance(c, dict)]
    return "".join(out)


def _text_of_messages(msg: dict, limit: Optional[int] = 2000) -> (str, List[dict]):
    text, calls = [], []
    for c in msg.get("content") or []:
        if c.get("type") == "text":
            text.append(c.get("text") or "")
        elif c.get("type") in ("tool_use", "server_tool_use"):
            calls.append({"name": c.get("name"), "arguments": _cut(json.dumps(c.get("input")), limit)})
    return "".join(text), calls


def _chat_reasoning(m: dict) -> str:
    """A chat message's or delta's reasoning: OpenRouter's ``reasoning``, or ``reasoning_content``."""
    said = m.get("reasoning") if isinstance(m.get("reasoning"), str) else m.get("reasoning_content")
    return said if isinstance(said, str) else ""


def _hollow(path: str, body: bytes) -> Optional[tuple]:
    """A 200 to a model call that holds no reply: the status it stands for, 429 or 402 when an error it held says so, else
    502, and its kind alone, since its words can quote the request."""
    if not COMPLETION.search(path.split("?")[0]):
        return None
    try:
        got = json.loads(body)
    except ValueError:
        return 502, "no reply"
    if not isinstance(got, dict):
        return 502, "no reply"
    try:
        if read_reply(path, body, False):
            return None
    except Exception:                            # a reply's shape with a field of another type: passed on as it came
        return None
    code = got["error"].get("code") if isinstance(got.get("error"), dict) else None
    code = code if isinstance(code, int) and not isinstance(code, bool) and 400 <= code < 600 else None
    return ((code if code in (402, 429) else 502), "an error" + (f" {code}" if code else "")) if got.get("error") \
        else (502, "no reply")


def stream_lines(body: bytes) -> List[str]:
    """A stream's lines, cut where server-sent events end one (CR, LF, CRLF) and nowhere else: a JSON string may
    hold U+2028, U+2029 or U+0085 unescaped, and an event cut there reads as nothing."""
    return [raw.decode("utf-8", "replace") for raw in body.splitlines()]


def _events(body: bytes):
    """Each decoded data line and the byte offset where it finished, for timing."""
    at = 0
    for line in body.splitlines(keepends=True):  # cut as :func:`stream_lines` cuts them
        at += len(line)
        if not line.startswith(b"data:"):
            continue
        data = line[5:].decode("utf-8", "replace").strip()
        if not data or data == "[DONE]":
            continue
        try:
            event = json.loads(data)
        except (ValueError, RecursionError):
            continue
        yield at, event


def read_reply(path: str, body: bytes, streamed: bool, reasoning: bool = False, whole: bool = False, *, events=None) -> dict:
    """What a reply said: its text, its tool calls, its usage; with
    ``reasoning``, also the reasoning text it gave (chat's ``reasoning`` or
    ``reasoning_content``, Messages' thinking blocks, a Responses reasoning
    item's text or summary, Gemini's thought parts). A tool call's arguments are cut to 2,000
    characters, as the call record keeps them, unless ``whole``."""
    if streamed and events is None:
        events = _events(body)
    got = _read_reply(path, body, events, reasoning, None if whole else 2000)
    if not reasoning:
        got.pop("reasoning", None)
    return got


def _read_reply(path: str, body: bytes, events, reasoning: bool, limit: Optional[int]) -> dict:
    if named(path):
        return _gemini_reply(_gemini_chunks(body, events), limit)
    if events is None:
        try:
            got = json.loads(body)
        except ValueError:
            return {}
        if not isinstance(got, dict):            # a list (a rerank server's), a number, null: no reply to read
            return {}
        if "choices" in got:
            m = ((got.get("choices") or [{}])[0].get("message")) or {}
            calls = [{"name": (c.get("function") or {}).get("name"), "arguments": _cut((c.get("function") or {}).get("arguments"), limit)}
                     for c in m.get("tool_calls") or []]
            return {"text": m.get("content"), "tool_calls": calls, "usage": _usage(got.get("usage")), "reasoning": _chat_reasoning(m)}
        if got.get("type") == "message" and isinstance(got.get("content"), list):
            text, calls = _text_of_messages(got, limit)
            return {"text": text, "tool_calls": calls, "usage": _usage(got.get("usage")),
                    "reasoning": "".join(c.get("thinking") or "" for c in got["content"] if isinstance(c, dict) and c.get("type") == "thinking")}
        if got.get("object") == "response" or "output" in got:
            text, calls = _text_of_responses(got, limit)
            return {"text": text, "tool_calls": calls, "usage": _usage(got.get("usage")), "reasoning": _reasoning_of_responses(got)}
        if got.get("object") == "list" and path.split("?")[0].endswith("/embeddings"):     # how many inputs, and the usage: never the vectors
            return {"embeddings": len(got.get("data") or []), "usage": _usage(got.get("usage"))}
        return {}
    text, calls, usage, args, thought = [], {}, None, {}, []
    told = None                                  # Messages: the usage of message_start, then message_delta's on it
    for _, ev in events:
        if not isinstance(ev, dict):             # an event that is no object says nothing
            continue
        kind = ev.get("type")
        if kind == "message_start":
            told = dict(((ev.get("message") or {}).get("usage")) or {})
            continue
        if kind == "message_delta":
            told = {**(told or {}), **{k: v for k, v in (ev.get("usage") or {}).items() if v is not None}}
            continue
        if kind == "content_block_start":
            b, i = ev.get("content_block") or {}, ev.get("index", 0)
            if b.get("type") in ("tool_use", "server_tool_use"):
                calls[i], args[i] = b.get("name"), ""
            elif b.get("text"):
                text.append(b["text"])
            elif b.get("type") == "thinking" and isinstance(b.get("thinking"), str):
                thought.append(b["thinking"])
            continue
        if kind == "content_block_delta":
            d, i = ev.get("delta") or {}, ev.get("index", 0)
            if d.get("type") == "text_delta":
                text.append(d.get("text") or "")
            elif d.get("type") == "input_json_delta":
                args[i] = args.get(i, "") + (d.get("partial_json") or "")
            elif d.get("type") == "thinking_delta":
                thought.append(d.get("thinking") or "")
            continue
        if kind in ("response.completed", "response.done", "response.incomplete", "response.failed"):
            t, c = _text_of_responses(ev.get("response") or {}, limit)
            return {"text": t, "tool_calls": c, "usage": _usage((ev.get("response") or {}).get("usage")),
                    "reasoning": _reasoning_of_responses(ev.get("response") or {})}
        for ch in ev.get("choices") or []:
            d = ch.get("delta") or {}
            if d.get("content"):
                text.append(d["content"])
            if reasoning:
                thought.append(_chat_reasoning(d))
            for tc in d.get("tool_calls") or []:
                i = tc.get("index", 0)
                f = tc.get("function") or {}
                if f.get("name"):
                    calls[i] = f["name"]
                args[i] = args.get(i, "") + (f.get("arguments") or "")
        if ev.get("usage"):
            usage = _usage(ev["usage"])
    return {"text": "".join(text), "tool_calls": [{"name": calls[i], "arguments": _cut(args.get(i, ""), limit)} for i in sorted(calls)],
            "usage": _usage(told) if told is not None else usage, "reasoning": "".join(thought)}


def _piece(ev: dict) -> Optional[str]:
    """What an event of a streamed reply carries of the model's output: ``output`` (text, a tool call, a refusal),
    ``reasoning``, ``hidden`` for reasoning that is announced without its text, or None for one that carries none:
    a role, a usage, a ping, a signature, an empty block's start."""
    kind = ev.get("type")
    if kind == "content_block_delta":            # Messages
        d = (ev.get("delta") or {}).get("type")
        return None if d == "signature_delta" else "reasoning" if d == "thinking_delta" else "output"
    if kind == "content_block_start":
        b = ev.get("content_block") or {}
        if b.get("type") in ("thinking", "redacted_thinking"):
            return "reasoning" if b.get("thinking") else "hidden"
        return "output" if b.get("type") in ("tool_use", "server_tool_use") or b.get("text") else None
    if kind in ("response.output_item.added", "response.output_item.done"):     # Responses
        if (ev.get("item") or {}).get("type") == "reasoning":
            return "hidden"
        return "output" if kind.endswith(".done") else None      # an item that came whole (a computer call) is output once done
    if isinstance(kind, str) and kind.endswith(".delta"):
        return "reasoning" if "reasoning" in kind else "output"
    for ch in ev.get("choices") or []:           # Chat Completions, and /completions' text
        d = ch.get("delta") if isinstance(ch, dict) else None
        if isinstance(d, dict) and (d.get("content") or d.get("tool_calls") or d.get("function_call") or d.get("refusal")):
            return "output"
        if isinstance(d, dict) and _chat_reasoning(d):
            return "reasoning"
        if isinstance(ch, dict) and ch.get("text"):
            return "output"
    for c in ev.get("candidates") or []:         # Gemini's own: a part's text or tool call, a thought's text
        parts = [p for p in (c.get("content") or {}).get("parts") or [] if isinstance(p, dict)] if isinstance(c, dict) else []
        if any(p.get("functionCall") or (p.get("text") and not p.get("thought")) for p in parts):
            return "output"
        if any(p.get("text") for p in parts):
            return "reasoning"
    return None


def _pieces(events, marks: List[tuple]) -> tuple:
    """The pieces of a streamed reply, in order, each (when it arrived, ``output`` or ``reasoning``), and when the
    reply first announced reasoning without its text (None when it never did). ``marks``: each read of the stream as
    (the bytes read by its end, when it ended), so an event arrived with the read that brought the end of its line."""
    ends = [end for end, _ in marks]
    got, announced = [], None
    for at, ev in events:
        try:
            kind = _piece(ev) if isinstance(ev, dict) else None
        except (AttributeError, TypeError):      # an event of the wrong shape is no piece: the others are still timed
            kind = None
        if kind in ("output", "reasoning", "hidden"):
            when = marks[min(bisect.bisect_left(ends, at), len(marks) - 1)][1]
            if kind != "hidden":
                got.append((when, kind))
            elif announced is None:
                announced = when
    return got, announced


TIMED = ("ttfb", "ttft", "reasoning_time", "tpot", "stall", "pieces")


def latency(t0: float, body: bytes, marks: List[tuple], usage: Optional[dict], headers: Optional[float] = None,
            *, events=None) -> dict:
    """How fast a model's reply came, for its call record, in seconds from the relay sending the call on (``t0``: a
    call that opens its connection includes that) unless said otherwise.
    ``ttfb``: to the reply's headers (``headers``, when they came). ``ttft``: to the first piece of the
    reply, reasoning included when the provider streams it. ``reasoning_time``: how long it reasoned before its first
    piece of output: from its first piece of reasoning, or from the reply announcing reasoning it had yet to show (a
    summary may start late), whichever came first. ``tpot``: what each output token took after the first: from there,
    or from the first piece of a reply that did not reason first, to the last piece, over the reply's token count,
    its reasoning tokens among them; or, for a reply that counts reasoning it gives no sign of, from its first piece
    of output to the last, over the others. ``stall``: the longest wait between two pieces. ``pieces``: how many
    pieces it came in. Each is None, never 0, for a reply that cannot say: all of them for one not streamed (no
    ``marks``), which arrives whole; ``tpot`` for one that came in one piece or names no token count.
    Nothing here can stop a reply reaching its caller."""
    out = dict.fromkeys(TIMED)
    try:
        if marks and headers is not None:
            out["ttfb"] = round(max(0.0, headers - t0), 6) or None
        if not marks:
            return out
        got, announced = _pieces(_events(body) if events is None else events, marks)
        if got:
            times = [t for t, _ in got]
            said = [t for t, kind in got if kind == "output"]
            thought_at = min((t for t in (announced, next((t for t, kind in got if kind == "reasoning"), None)) if t is not None), default=None)
            out["ttft"], out["pieces"] = round(max(0.0, times[0] - t0), 6) or None, len(got)
            if len(times) > 1:
                out["stall"] = round(max(b - a for a, b in zip(times, times[1:])), 6) or None
            if thought_at is not None and said and said[0] > thought_at:
                out["reasoning_time"] = round(said[0] - thought_at, 6) or None
            tokens, thought = ((usage or {}).get(k) or 0 for k in ("output", "reasoning"))
            first, last = min(times[0], times[0] if thought_at is None else thought_at), times[-1]
            if thought and thought_at is None:           # reasoning it counts and gives no sign of: its output alone is timed
                first, last, tokens = (said[0], said[-1], tokens - thought) if said else (0.0, 0.0, 0)
            if tokens > 1 and last > first:
                out["tpot"] = round((last - first) / (tokens - 1), 6) or None
    except Exception:
        pass
    return out


def _spread(values: List[float]) -> dict:
    """How many values, their mean, and their 50th and 99th percentiles, each read between its two nearest values."""
    v = sorted(values)

    def at(q):
        lo, part = divmod((len(v) - 1) * q, 1)
        return v[int(lo)] + (v[min(int(lo) + 1, len(v) - 1)] - v[int(lo)]) * part
    return {"n": len(v), "mean": round(sum(v) / len(v), 6), "p50": round(at(0.5), 6), "p99": round(at(0.99), 6)}


# A trial's or a job's latency, in the order a call unfolds: its name there, and the call's own key (None: its duration).
SPREADS = (("ttfb", "ttfb"), ("ttft", "ttft"), ("reasoning", "reasoning_time"), ("tpot", "tpot"), ("stall", "stall"),
           ("duration", None))


def measured(calls: List[dict]) -> dict:
    """What the answered model calls among ``calls`` (those :func:`latency` timed, but one whose reply holds an error
    though its status was a success: no answer, as ``job.served`` reads it) measured, in seconds: for each of
    ``SPREADS`` the values of the calls that measured it, ``duration`` being the whole call, the one a reply not
    streamed has; and ``unmeasured``, the answered calls with no ``ttft`` (not streamed, or a stream that brought no
    piece). A value that is no time (not a number, not finite, below 0, beyond what a float holds exactly) is not
    one a call measured."""
    number = lambda x: type(x) in (int, float) and 0 <= x <= 2 ** 53
    timed = [c for c in calls if isinstance(c, dict) and "ttft" in c
             and not (isinstance(c.get("reply"), dict) and c["reply"].get("error"))]
    return dict({name: [c[key] for c in timed if number(c.get(key))] if key else
                 [round(c["t1"] - c["t0"], 6) for c in timed if number(c.get("t0")) and number(c.get("t1")) and c["t1"] >= c["t0"]]
                 for name, key in SPREADS}, unmeasured=sum(1 for c in timed if c["ttft"] is None))


def spreads(values: dict) -> dict:
    """The latency that what calls :func:`measured` comes to: for each of ``SPREADS``, the calls that measured it
    (``n``) and their ``mean``, ``p50`` and ``p99``; ``unmeasured`` said rather than counted as 0. {} when none
    was timed."""
    out = {name: _spread(values[name]) for name, _ in SPREADS if values.get(name)}
    return dict(out, unmeasured=values.get("unmeasured", 0)) if out else {}


def latencies(calls: List[dict]) -> dict:
    """The latency of the answered model calls among ``calls``: :func:`spreads` of what they :func:`measured`."""
    return spreads(measured(calls))


# -- serving providers: the pin a run sets, and what a reply says of who served it --
SLUG = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*(?:/[A-Za-z0-9._-]+)*")


def routing(slugs) -> dict:
    """OpenRouter's routing field for a strict pin: these serving providers,
    tried in this order, and no other."""
    return {"order": list(slugs), "allow_fallbacks": False}


def serving_problems(serving) -> List[str]:
    """What is wrong with a pin by model (``{model: [slug, ...]}``)."""
    if not isinstance(serving, dict):
        return ["the serving providers are given by model: {MODEL: [SLUG, ...]}"]
    bad = []
    for model, slugs in serving.items():
        if not isinstance(model, str) or not model.strip():
            bad.append("a pin names no model")
            continue
        if not isinstance(slugs, (list, tuple)) or not slugs:
            bad.append(f"{model}: no serving provider")
            continue
        wrong = [s for s in slugs if not isinstance(s, str) or not SLUG.fullmatch(s)]
        if wrong:
            bad.append(f"{model}: {', '.join(repr(s) for s in wrong)} is not a serving provider's slug "
                       "(as a model's page names it: deepinfra, deepinfra/fp8)")
        elif len(set(slugs)) != len(slugs):
            bad.append(f"{model}: a serving provider is named twice")
    return bad


# -- reasoning: the level a run sets for a model, as OpenRouter's model list names its levels --
LEVELS = ("none", "minimal", "low", "medium", "high", "xhigh", "max", "off", "on")


def parse_reasoning(given, model: str) -> tuple:
    """``--reasoning [MODEL=]LEVEL``, repeatable, as ``({model: level}, problems)``. Without ``MODEL=`` it is
    ``model``, the run's. A model named twice is a problem, and so is a level not in ``LEVELS``."""
    out: Dict[str, str] = {}
    bad = []
    for g in given or []:
        name, eq, level = str(g).rpartition("=")
        name, level = (name.strip() if eq else (model or "")), level.strip()
        if not name:
            bad.append(f"--reasoning {g!r}: MODEL=LEVEL, or LEVEL for the run's model")
        elif name in out:
            bad.append(f"--reasoning names {name} twice")
        elif level not in LEVELS:
            bad.append(f"--reasoning {g!r}: the level is one of {', '.join(LEVELS)}")
        else:
            out[name] = level
    return out, bad


def think(req: dict, path: str, level: str, routed: bool) -> None:
    """Sets ``req``'s reasoning to ``level``, in place of the caller's own, in the field its API reads: Messages'
    ``output_config.effort`` and ``thinking`` (``on`` adaptive, ``off`` and ``none`` disabled); on an endpoint that
    routes (``routed``, OpenRouter's) Chat Completions' and Responses' ``reasoning`` (``effort``, or ``enabled`` for
    ``on`` and ``off``); elsewhere their ``reasoning_effort`` and ``reasoning.effort``, ``off`` removing both (a
    model with no levels refuses either, ``none`` included) and ``on`` left as the caller asked. What else the
    caller's ``reasoning`` says (a summary, the context a client's own API asks for) goes on as sent. A level the
    model does not offer is the provider's to refuse. A call of Gemini's own API is left as its caller asked."""
    off, on = level in ("none", "off"), level == "on"
    route = path.split("?")[0]
    if route.endswith("/messages"):
        config = {k: v for k, v in (req.get("output_config") or {}).items() if k != "effort"}
        if off or on:
            req["thinking"] = {"type": "adaptive" if on else "disabled"}
        else:
            config["effort"] = level
        if config:
            req["output_config"] = config
        else:
            req.pop("output_config", None)
        return
    if not (route.endswith("/chat/completions") or route.endswith("/responses")) or (on and not routed):
        return
    kept = req.get("reasoning") if isinstance(req.get("reasoning"), dict) else {}
    if routed:                                   # one field for both APIs, OpenRouter's
        req.pop("reasoning_effort", None)
        req["reasoning"] = {**{k: v for k, v in kept.items() if k not in ("effort", "enabled", "max_tokens")},
                            **({"enabled": on} if level in ("on", "off") else {"effort": level})}
    elif level == "off":
        req.pop("reasoning", None)
        req.pop("reasoning_effort", None)
    elif route.endswith("/responses"):
        req["reasoning"] = {**{k: v for k, v in kept.items() if k != "effort"}, "effort": level}
    else:
        req.pop("reasoning", None)
        req["reasoning_effort"] = level


def parse_served_by(given, model: str) -> tuple:
    """``--served-by [MODEL=]SLUG[,SLUG...]``, repeatable, as ``({model: [slug, ...]}, problems)``. Without
    ``MODEL=`` it is ``model``, the run's. A model named twice is a problem; so is each of :func:`serving_problems`."""
    out: Dict[str, List[str]] = {}
    bad = []
    for g in given or []:
        name, eq, listed = str(g).rpartition("=")
        name = name.strip() if eq else (model or "")
        if not name:
            bad.append(f"--served-by {g!r}: MODEL=SLUG[,SLUG...], or SLUG[,SLUG...] for the run's model")
            continue
        if name in out:
            bad.append(f"--served-by names {name} twice: list its serving providers once, in the order they are tried")
            continue
        out[name] = [s.strip() for s in listed.split(",")]
    return out, bad + serving_problems(out)


def _clean(value, secrets=()):
    """A recorded copy, never what is sent: a value under a credential's name
    replaced, the relay's own key cut out of every string - a key of a
    mapping as much as a value - then ``redact``."""
    if isinstance(value, dict):
        return {_clean(k, secrets): "[REDACTED]" if isinstance(k, str) and _CREDENTIAL.search(k) else _clean(v, secrets)
                for k, v in value.items()}
    if isinstance(value, list):
        return [_clean(v, secrets) for v in value]
    if isinstance(value, str):
        for s in exchange_store.secret_keys(secrets):
            value = value.replace(s, "[REDACTED]")
        return redact(value)
    return value


def _name(v) -> Optional[str]:
    return v if isinstance(v, str) and v else None


def _an_error(e) -> Optional[dict]:
    """An error object, in one shape: its code (a word or a number), type and
    message (words), as given, the provider's own reason after the message (:func:`_reason`) and the
    provider's own code (OpenRouter's ``metadata.provider_code``); None when it has none of them of
    that kind. Nothing else of the object is kept."""
    if not isinstance(e, dict) or not e:
        return None
    meta = e["metadata"] if isinstance(e.get("metadata"), dict) else {}
    got = {k: v for k, v in (("code", e.get("code")), ("type", e.get("type")), ("provider_code", meta.get("provider_code")))
           if isinstance(v, (str, int)) and not isinstance(v, bool)}
    m = _reason(e, e["message"] if isinstance(e.get("message"), str) else None)
    if isinstance(m, str):
        got["message"] = _cut(m, 500)
    return got or None


def _routing_facts(obj) -> Optional[list]:
    """The serving endpoints OpenRouter's routing facts (``openrouter_metadata``)
    list as available, in an object of a reply, its ``message`` or its
    ``response``; None when none of them holds such a list."""
    if not isinstance(obj, dict):
        return None
    for o in (obj, obj.get("message"), obj.get("response")):
        meta = o.get("openrouter_metadata") if isinstance(o, dict) else None
        endpoints = meta.get("endpoints") if isinstance(meta, dict) else None
        available = endpoints.get("available") if isinstance(endpoints, dict) else None
        if isinstance(available, list):
            return available
    return None


def _provider(obj) -> Optional[str]:
    """The serving provider an object of a reply names: its own ``provider``,
    its ``message``'s or its ``response``'s, else the one endpoint OpenRouter's
    routing facts mark ``selected`` among the available ones (asked for with
    ``X-OpenRouter-Metadata``; a Responses reply names its provider there
    alone). Facts that mark no single named endpoint give none."""
    if not isinstance(obj, dict):
        return None
    for o in [obj] + [o for o in (obj.get("message"), obj.get("response")) if isinstance(o, dict)]:
        if _name(o.get("provider")):
            return o["provider"]
    chosen = [a for a in _routing_facts(obj) or () if isinstance(a, dict) and a.get("selected") is True]
    return _name(chosen[0].get("provider")) if len(chosen) == 1 else None


def _choices(choices, ends: dict, errors: dict) -> None:
    """Each choice's end and error, by its index."""
    if not isinstance(choices, list):
        return
    for n, ch in enumerate(choices):
        if not isinstance(ch, dict):
            continue
        i = ch.get("index") if isinstance(ch.get("index"), int) and not isinstance(ch.get("index"), bool) else n
        if _name(ch.get("finish_reason")):
            ends[i] = ch["finish_reason"]
        e = _an_error(ch.get("error"))
        if e and i not in errors:
            errors[i] = e


def _status(resp) -> Optional[str]:
    """A Responses object's end: its status, and why when it is incomplete."""
    if not isinstance(resp, dict) or not _name(resp.get("status")):
        return None
    why = resp.get("incomplete_details")
    why = _name(why.get("reason")) if isinstance(why, dict) else None
    return f"{resp['status']}: {why}" if why else resp["status"]


_ID = re.compile(r"[!-~]{1,200}")
# A server's own timing, where each says it: (the object, its field, the name here, the field's unit in seconds).
# vLLM's per-request metrics, Groq's usage, Cerebras's time_info, llama.cpp's timings.
_SERVER_TIMES = (("metrics", "queue_time_ms", "queue", .001), ("metrics", "time_to_first_token_ms", "ttft", .001),
                 ("metrics", "generation_time_ms", "generation", .001), ("metrics", "mean_itl_ms", "itl", .001),
                 ("usage", "queue_time", "queue", 1), ("usage", "prompt_time", "prompt", 1),
                 ("usage", "completion_time", "completion", 1), ("usage", "total_time", "total", 1),
                 ("time_info", "queue_time", "queue", 1), ("time_info", "prompt_time", "prompt", 1),
                 ("time_info", "completion_time", "completion", 1), ("time_info", "total_time", "total", 1),
                 ("timings", "prompt_ms", "prompt", .001), ("timings", "predicted_ms", "generation", .001))


def _an_id(v) -> Optional[str]:
    return v if isinstance(v, str) and _ID.fullmatch(v) else None


def _server_times(obj) -> dict:
    """What ``obj`` (a reply, or an event of one) says its server took, by ``_SERVER_TIMES``, in seconds."""
    out = {}
    for where, field, name, unit in _SERVER_TIMES:
        v = obj[where].get(field) if isinstance(obj.get(where), dict) else None
        if isinstance(v, (int, float)) and not isinstance(v, bool) and 0 <= v < 1e9:
            out[name] = round(v * unit, 6)
    return out


def _facts(path: str, body: bytes, events) -> dict:
    served, end, error, ends, errors, own, timing = None, None, None, {}, {}, None, {}
    if named(path):                              # Gemini: the first candidate's finishReason, else why the prompt was blocked
        for ch in _gemini_chunks(body, events):
            first = ch["candidates"][0] if isinstance(ch.get("candidates"), list) and ch["candidates"] else None
            blocked = _name(ch["promptFeedback"].get("blockReason")) if isinstance(ch.get("promptFeedback"), dict) else None
            end = _name(first.get("finishReason") if isinstance(first, dict) else None) or (blocked and f"blocked: {blocked}") or end
            error = error or _an_error(ch.get("error"))
            own = own or _an_id(ch.get("responseId"))
    elif events is None:
        got = json.loads(body)
        if not isinstance(got, dict):
            return {}
        served, error, own, timing = _provider(got), _an_error(got.get("error")), _an_id(got.get("id")), _server_times(got)
        _choices(got.get("choices"), ends, errors)
        if got.get("type") == "message":
            end = _name(got.get("stop_reason"))
        elif got.get("object") == "response" or "output" in got:
            end = _status(got)
    else:
        for _, ev in events:
            if not isinstance(ev, dict):
                continue
            # the latest event that names one; routing facts that mark no single named endpoint leave none
            served = _provider(ev) if _routing_facts(ev) is not None else (_provider(ev) or served)
            kind = ev.get("type")
            inner = ev.get("response") if isinstance(ev.get("response"), dict) else ev.get("message") if isinstance(ev.get("message"), dict) else {}
            own = own or _an_id(ev.get("id")) or _an_id(inner.get("id"))          # a chunk's, a Responses object's, a message's
            timing.update(_server_times(ev), **_server_times(inner))
            if kind == "error":                  # Messages' error event, or a Responses one
                error = error or _an_error(ev.get("error")) or _an_error({k: v for k, v in ev.items() if k != "type"})
            elif isinstance(ev.get("error"), dict):     # an error chunk under a 200
                error = error or _an_error(ev["error"])
            if kind == "message_delta" and isinstance(ev.get("delta"), dict):
                end = _name(ev["delta"].get("stop_reason")) or end
            if kind in ("response.completed", "response.done", "response.incomplete", "response.failed"):
                resp = ev.get("response")
                end = _status(resp) or end
                error = error or _an_error(resp.get("error") if isinstance(resp, dict) else None)
            _choices(ev.get("choices"), ends, errors)
    if ends:
        end = ends[min(ends)] if len(ends) == 1 else {str(i): ends[i] for i in sorted(ends)}
    if error is None and errors:
        i = min(errors)
        error = dict(errors[i], choice=i)
    return {k: v for k, v in (("served_by", served), ("end", end), ("error", error), ("id", own), ("timing", timing or None))
            if v is not None}


def reply_facts(path: str, body: bytes, streamed: bool, keys=(), *, events=None) -> dict:
    """What a reply says besides what :func:`read_reply` reads, read apart from
    it: the serving provider that answered (``served_by``), how it ended
    (``end``: ``finish_reason``, ``stop_reason``, a Responses status or Gemini's
    ``finishReason``; one per choice, by index, when there are several), an error it holds though its
    status was a success (``error``: code, type, message and the provider's own code; a top-level one
    whatever else the reply holds, else a choice's), its own ``id``, to find it in the provider's logs, and
    ``timing``, what its server says it took, in seconds, each as that server defines it (``_SERVER_TIMES``). A fact of the wrong type
    is left out, and a reply that cannot be read gives none: nothing here can
    stop a reply reaching its caller. ``keys`` are cut out first, as :func:`_said` cuts them: an error's
    message is cut short, which would leave a key's first part."""
    try:
        original = body
        for k in exchange_store.secret_keys(keys):
            body = body.replace(k.encode(), b"[REDACTED]")
        if streamed and (events is None or body != original):
            events = _events(body)               # never use unredacted events for a shortened error
        return _facts(path, body, events)
    except Exception:
        return {}


def _request_tail(req: dict) -> dict:
    """The part of a request a reader needs: the model, how many messages,
    the last two, abridged, and the reasoning effort it asked for (chat's
    ``reasoning_effort``, the Responses API's ``reasoning.effort``, Messages'
    ``output_config.effort``; None when it sent none). A coding
    agent resends its whole context on every call; the trajectory comes from
    the session, not from here."""
    items = req.get("messages") if isinstance(req.get("messages"), list) else req.get("input") or req.get("contents")
    if isinstance(items, str):
        items = [{"role": "user", "content": items}]
    items = items if isinstance(items, list) else []
    tail = []
    for m in items[-2:]:
        if isinstance(m, dict):
            c = m.get("content") or m.get("parts")       # Gemini's contents hold parts
            if isinstance(c, list):
                c = " ".join(str(x.get("text") or "") for x in c if isinstance(x, dict))
            tail.append({"role": m.get("role") or m.get("type"), "content": _cut(c if isinstance(c, str) else json.dumps(c) if c else "", 2000)})
    effort = req.get("reasoning_effort")
    if effort is None and isinstance(req.get("reasoning"), dict):
        effort = req["reasoning"].get("effort")
    if effort is None and isinstance(req.get("output_config"), dict):
        effort = req["output_config"].get("effort")
    return {"n_messages": len(items), "last": tail, "stream": bool(req.get("stream")),
            "reasoning_effort": effort if isinstance(effort, str) else None}


def _image(data: str) -> Optional[str]:
    """An inline image's type when its bytes show a whole one: its head, and its end after it."""
    try:
        raw = base64.b64decode(data, validate=True)
    except (binascii.Error, ValueError):
        return None
    if raw[:4] == b"RIFF" and raw[8:12] == b"WEBP":
        return "image/webp" if int.from_bytes(raw[4:8], "little") + 8 <= len(raw) else None
    if raw[:2] == b"BM":
        return "image/bmp" if int.from_bytes(raw[2:6], "little") <= len(raw) else None
    return next((t for head, tail, t in _WHOLE if raw.startswith(head) and tail in raw[len(head):]), None)


def _images(x) -> List[dict]:
    """Each inline image a request carries, as Messages or chat sends one: its declared type, the type its bytes
    show whole (None when they show none) and its size, never a byte of it."""
    if isinstance(x, list):
        return [i for v in x for i in _images(v)]
    if not isinstance(x, dict):
        return []
    src, url = x.get("source"), x.get("image_url")
    url = url.get("url") if isinstance(url, dict) else url
    if x.get("type") == "image" and isinstance(src, dict) and src.get("type") == "base64" and isinstance(src.get("data"), str):
        said, data = src.get("media_type"), src["data"]
    elif isinstance(url, str) and url.startswith("data:") and ";base64," in url:
        said, data = url[5:].split(";", 1)[0], url.split(";base64,", 1)[1]
    else:
        return _images(list(x.values()))
    return [{"type": str(said)[:40] if said else None, "is": _image(data), "bytes": len(data)}]


def _digest(obj) -> str:
    text = obj if isinstance(obj, str) else json.dumps(obj, sort_keys=True)
    # Hash long histories without holding a second full copy as UTF-8.
    digest = hashlib.sha256()
    step = 64 * 1024
    for start in range(0, len(text), step):
        digest.update(text[start:start + step].encode("utf-8", "replace"))
    return digest.hexdigest()[:16]


def request_fields(req: dict) -> dict:
    """Every top-level field of a request, for ``fidelity`` to compare two
    ways of driving one agent - and no prompt: ``instructions``, each tool
    and each ``input``/``messages`` item are kept as a digest and a length (an
    item with its type and role, digested without its own ``id``), the rest as
    sent, a large value digested too."""
    out = {}
    for k, v in req.items():
        if k in ("input", "messages"):
            items = [{"role": "user", "content": v}] if isinstance(v, str) else v if isinstance(v, list) else []
            items = [{n: x for n, x in i.items() if n != "id"} if isinstance(i, dict) else i for i in items]   # an item's own id
            out[k] = [{"type": i.get("type"), "role": i.get("role"), "sha256": _digest(i), "chars": len(json.dumps(i))}
                      if isinstance(i, dict) else {"sha256": _digest(i)} for i in items]
        elif k == "tools" and isinstance(v, list):
            out[k] = [{"name": t.get("name") or (t.get("function") or {}).get("name") or t.get("type"), "sha256": _digest(t)}
                      if isinstance(t, dict) else {"sha256": _digest(t)} for t in v]
        elif k == "instructions" or len(json.dumps(v)) > 600:
            out[k] = {"sha256": _digest(v), "chars": len(v) if isinstance(v, str) else len(json.dumps(v))}
        else:
            out[k] = v
    return out


def forwarded(headers) -> Dict[str, str]:
    """The caller's request headers the relay passes on: all of them but the
    hop's, the ones it sets itself, cookies and every credential."""
    named = {n.strip().lower() for n in (headers.get("Connection") or "").split(",")}     # hop headers by name
    out = {}
    for name, value in headers.items():
        low = name.lower()
        if low in _NOT_SENT or low in named or low.startswith("proxy-") or _CREDENTIAL.search(low):
            continue
        out[name] = value
    return out


CHUNKED_MAX = 64 << 20              # a chunked request body past this is refused: it names no length to check first


def dechunked(rfile) -> bytes:
    """A request body sent ``Transfer-Encoding: chunked``, as Node, Go and reqwest send a streamed one;
    ValueError when it is malformed or longer than CHUNKED_MAX."""
    out = bytearray()
    while True:
        size = int(rfile.readline(1024).split(b";")[0].strip() or b"x", 16)
        if size == 0:
            break
        if size < 0 or len(out) + size > CHUNKED_MAX:
            raise ValueError("chunked body too long")
        chunk = rfile.read(size)
        if len(chunk) < size or rfile.readline(3).strip():
            raise ValueError("chunked body cut off")
        out += chunk
    while rfile.readline(1024).strip():         # trailers, unused
        pass
    return bytes(out)


def returned(headers) -> List[tuple]:
    """The provider's reply headers passed back to the caller."""
    named = {n.strip().lower() for n in (headers.get("Connection") or "").split(",")}
    return [(n, v) for n, v in headers.items() if n.lower() not in _NOT_RETURNED and n.lower() not in named]


class _Pool:
    """Kept connections to the provider. A connection is taken for one call
    and given back once its reply was read to the end, so no two calls ever
    share one at a time; calls made one after another, from whichever
    thread, reuse it. (The relay's server starts a thread for each of its
    callers' connections, so a pool per thread would rarely be reused.)"""

    KEEP = 16                                    # idle connections kept per provider; more are closed
    IDLE = 60.0                                  # seconds a connection is kept idle: a NAT forgets a flow after minutes, then resets it

    def __init__(self, base: str, timeout: float = TIMEOUT):
        u = urllib.parse.urlsplit(base)
        self.timeout = timeout
        self.https = u.scheme == "https"
        self.host, self.port = u.hostname, u.port or (443 if self.https else 80)
        self.prefix = u.path.rstrip("/")
        self.idle: List[http.client.HTTPConnection] = []
        self.socks = weakref.WeakSet()           # each socket of a call, from before it connects to its reply's end, for cut()
        self.shut = False                        # cut(): a call cut off is never sent again
        self.lock = threading.Lock()
        self.opened = 0                          # connections made, for a test to count

    def take(self, fresh: bool = False):
        while not fresh:
            with self.lock:
                conn = self.idle.pop() if self.idle else None
            if conn is None:
                break
            try:
                if not _readable(conn.sock):
                    return conn, True
            except Exception as e:               # a failure here is before anything was sent
                conn.close()
                e.unsent = True
                raise
            conn.close()                         # readable while idle: the provider closed it
        kind = http.client.HTTPSConnection if self.https else http.client.HTTPConnection
        conn = kind(self.host, self.port, timeout=self.timeout)
        conn._create_connection = self._open
        with self.lock:
            self.opened += 1
        return conn, False

    def _watch(self, s):
        """``s``, which ``cut()`` shuts: http.client has no socket while it connects, and hands
        a reply that closes its connection the socket. Refused once cut: nothing goes out after it."""
        with self.lock:
            if self.shut:
                raise ConnectionAbortedError("the relay stopped")
            self.socks.add(s)

    def _open(self, address, timeout, source_address=None):
        """``socket.create_connection`` (the pool binds no ``source_address``), each socket watched before it connects."""
        err = OSError("getaddrinfo returns an empty list")
        for family, kind, proto, _, addr in socket.getaddrinfo(*address, 0, socket.SOCK_STREAM):
            s = None
            try:
                s = socket.socket(family, kind, proto)
                self._watch(s)
                s.settimeout(timeout)
                s.connect(addr)
                return s
            except OSError as e:
                err = e
                if s is not None:
                    s.close()
        raise err

    def give(self, conn, r):
        """Back to the pool when the reply was read whole and the provider
        keeps the connection open; else closed."""
        if r.isclosed() and not r.will_close:
            with self.lock:
                if len(self.idle) < self.KEEP:
                    conn.kept = time.monotonic()
                    self.idle.append(conn)
                    return
        conn.close()

    def send(self, method: str, path: str, body: Optional[bytes], headers: Dict[str, str]):
        """The connection and the provider's response, its headers read. A
        kept connection idle past IDLE is closed unused; one found closed as
        the request is written is replaced once; one that drops after the
        request went out whole is not, since the provider may have read and
        billed it."""
        conn, reused = self.take()
        while reused and time.monotonic() - conn.kept > self.IDLE:     # the newest kept; those under it are older
            conn.close()
            conn, reused = self.take()
        while True:
            try:
                if conn.sock is None:
                    try:
                        conn.connect()           # the address, the connection, TLS: a failure here is before anything was sent
                        self._watch(conn.sock)   # TLS's own, made from the one _open watched
                    except Exception as e:
                        e.unsent = True
                        raise
                try:
                    conn.request(method, self.prefix + path, body=body, headers=headers)
                except Exception as e:
                    if not isinstance(e, _STALE) or not reused or self.shut:
                        e.unsent = True          # not written whole: the provider cannot have answered it
                        raise
                    conn.close()
                    conn, reused = self.take(fresh=True)
                    continue
                return conn, conn.getresponse()
            except BaseException:
                conn.close()
                raise

    def close(self):
        with self.lock:
            idle, self.idle = self.idle, []
        for c in idle:
            c.close()

    def cut(self):
        """Every open connection shut: a call still connecting or reading its reply ends cut off."""
        with self.lock:
            self.shut = True
            socks = list(self.socks)
        for s in socks:
            try:
                socket.socket.shutdown(s, socket.SHUT_RDWR)
            except OSError:
                pass


# The routes a provider of their own may answer, by the suffix of their tag (``<tag>-judge``): the run's judge and its user simulator.
ROLES = ("judge", "simulator")


def role_of(tag: str) -> str:
    """The role a route's tag carries (``u0042-judge``: judge), or "" for any other: the agent's, a Module's."""
    role = tag.rpartition("-")[2] if "-" in tag else ""
    return role if role in ROLES else ""


class _Upstream:
    """A provider the relay sends calls to: its endpoint, its key, its kept connections, and
    whether it routes a model to several serving providers and says who served it (OpenRouter)."""

    def __init__(self, base: str, key: str, timeout: float, routed: Optional[bool] = None, facts: Optional[bool] = None):
        self.base, self.key = base.rstrip("/"), key
        host = (urllib.parse.urlsplit(base).hostname or "").lower()
        openrouter = host == "openrouter.ai" or host.endswith(".openrouter.ai")
        self.routed = openrouter if routed is None else bool(routed)
        self.facts = openrouter if facts is None else bool(facts)
        self.pool = _Pool(self.base, timeout)


class Relay:
    def __init__(self, base: str, key: str, record_dir: str, prices: Optional[Dict[str, dict]] = None,
                 model: Optional[str] = None, side_models=(), key_header: str = "authorization", fields: bool = False,
                 ledger: Optional[str] = None, unit_caps: bool = True, serving: Optional[Dict[str, List[str]]] = None,
                 facts: Optional[bool] = None, timeout: float = TIMEOUT, max_calls: Optional[int] = None,
                 exchanges: str = "off", exchanges_max_mb: int = exchange_store.MAX_MB,
                 reasoning: Optional[Dict[str, str]] = None, routed: Optional[bool] = None,
                 booking: Optional[Callable[[bytes], Optional[float]]] = None,
                 upstreams: Optional[Dict[str, tuple]] = None):
        """``base``: the provider's endpoint (``https://api.openai.com/v1``).
        ``model``: when given, every call is sent as this model, whatever the
        caller named - the run's model is the recipe's, not the agent's. A
        route of its own may name another (``url(tag, model=...)``): a
        benchmark's judge is asked as the judge, not as the run's model.
        ``side_models``: the models an agent's own side jobs ask for (a
        review, a summary) that it may call besides the run's model - its
        definition's ``model.side_models``, or a setup's: the upstream's
        code asking a model of its own besides the answerer. Each is a name,
        sent as asked, or ``asked=sent``, sent as the provider names it; a
        side call is recorded ``side``. Any other model is replaced by the
        run's, recorded with ``model_asked``. ``key_header``: how the provider takes its key - a
        bearer ``authorization``, Anthropic's ``x-api-key`` or Google's ``x-goog-api-key``.
        ``fields``: each record also holds the request's fields as sent
        (:func:`request_fields`) - ``fidelity``'s, never a normal run's.
        ``ledger``: the file of the run's spending cap (``ledger``). ``serving``: by model, the serving
        providers that may answer a request sent as that model (:func:`routing`),
        put on every such request in place of the caller's own. ``facts``: a
        pinned Chat Completions or Responses request asks OpenRouter for its
        routing facts, where its reply names who served it; by default when
        ``base`` is OpenRouter's. ``timeout``: the seconds one call may wait.
        ``max_calls``: the most model calls the agent's own route of a unit
        may make (:func:`agent_route`), each answered call counted.
        ``exchanges``: ``whole`` or ``text`` keeps each call of an agent's
        route whole in ``<record_dir>/exchanges`` (``exchanges``), bounded at
        ``exchanges_max_mb``, and numbers its calls in the record (``n``);
        ``off``, the default, keeps the call record alone. ``reasoning``: by
        model, the level put on every request sent as that model (:func:`think`);
        ``routed``: ``base`` routes a model to several serving providers, by default when it is OpenRouter's.
        ``booking``: what a capped call is booked at, by the bytes it sends, in
        place of the ledger's estimate (:func:`ledgers.bound`): the most it can
        cost, held whole until its reply; None, a call it cannot bound, refused unsent.
        ``upstreams``: by role (:data:`ROLES`), ``(base, key)`` of the provider that role's routes
        call instead of ``base``, with a bearer key; a role not given calls ``base``."""
        self.fields = fields
        self.booking = booking
        self.max_calls = max_calls
        if exchanges not in exchange_store.MODES:
            raise ValueError(f"exchanges {exchanges!r}: one of {', '.join(exchange_store.MODES)}")
        self.upstream = _Upstream(base, key, timeout, routed, facts)
        self.upstreams = {role: _Upstream(b, k, timeout) for role, (b, k) in (upstreams or {}).items()}
        bad = [r for r in self.upstreams if r not in ROLES]
        if bad:
            raise ValueError(f"upstreams {', '.join(bad)}: a role is one of {', '.join(ROLES)}")
        # every key this relay holds, cut out of whatever it records or says
        self.secrets = tuple(x for u in (self.upstream, *self.upstreams.values()) for x in (u.key, (u.key or "").strip()))
        self.exchanges = (exchange_store.Store(record_dir, exchanges, exchanges_max_mb, self.secrets)
                          if exchanges != "off" else None)
        self._writes = queue.Queue(maxsize=1) if self.exchanges else None
        self._writer = None
        self.numbered: Dict[str, int] = {}       # the calls each agent route was sent, for the record's n
        self.answered: Dict[str, int] = {}       # the calls each agent route had answered, for max_calls
        self.serving = {m: list(s) for m, s in (serving or {}).items()}
        self.reasoning = dict(reasoning or {})
        self.routed, self.facts = self.upstream.routed, self.upstream.facts
        self.ledger = ledgers.Ledger(ledger) if ledger else None
        # False for the benchmark's own relay: its calls (an option's embeddings) are no one unit's, so only the run's cap holds them
        self.unit_caps = unit_caps
        self.stopping = threading.Event()        # said by stop(): a call waiting for room gives up
        self.flying = 0                          # calls being answered, which stop() waits for
        self.landed = threading.Condition()
        self.base, self.key, self.dir = base.rstrip("/"), key, record_dir
        self.prices, self.model = prices or {}, model
        self.side_models = {a: (b or a) for a, _, b in (str(m).partition("=") for m in side_models or ())}
        self.key_header = key_header.lower()
        self.models: Dict[str, str] = {}
        self.embedding_models: Dict[str, str] = {}
        self.lock = threading.Lock()
        self.response_lock = threading.Lock()
        self.responses: Dict[tuple, dict] = {}  # (route, response id): original call and its settlement
        self.pool = self.upstream.pool
        self.server: Optional[ThreadingHTTPServer] = None
        os.makedirs(record_dir, exist_ok=True)

    def url(self, tag: str, model: Optional[str] = None, *, embeddings: Optional[str] = None) -> str:
        """A route's model pin, with an optional override only for /embeddings requests on this tag.
        Reusing the URL without new pins preserves them; other tags keep their own routing."""
        if not _TAG.match(tag):
            raise ValueError(f"tag {tag!r}")
        if model:
            self.models[tag] = model
        if embeddings:
            self.embedding_models[tag] = embeddings
        return f"{self.public or self._own()}/{tag}/v1"

    def _own(self) -> str:
        host, port = self.server.server_address[:2]
        return f"http://{'127.0.0.1' if host in ('0.0.0.0', '') else host}:{port}"

    def calls(self, tag: str) -> List[dict]:
        try:
            with open(os.path.join(self.dir, tag + ".jsonl")) as f:
                return [json.loads(l) for l in f if l.strip()]
        except OSError:
            return []

    def _save_exchange(self, *args):
        # Under response_lock. Only one whole request may wait behind the one
        # being written. If the disk falls behind, wait for room rather than drop a call.
        if self._writer is None:
            if self.stopping.is_set():
                return self.exchanges.write(*args)
            worker = threading.Thread(target=self._write_exchanges, name="relay-exchanges", daemon=True)
            try:
                worker.start()
            except RuntimeError:                # no thread available
                return self.exchanges.write(*args)
            self._writer = worker
        self._writes.put(args)

    def _write_exchanges(self):
        while True:
            args = self._writes.get()
            try:
                if args is None:
                    return
                self.exchanges.write(*args)     # Store records its own failures
            finally:
                del args                        # release the request while idle
                self._writes.task_done()

    def flush_exchanges(self):
        """Wait for queued exchanges before reading them from a running relay."""
        if self._writes is not None:
            self._writes.join()

    def _cost(self, model: str, usage: Optional[dict]):
        if not usage:
            return None, None
        if "cost" in usage:
            return usage["cost"], "provider"
        p = self.prices.get(model)                # exactly this model: one whose name only starts the same is another
        if not p:
            return None, None
        p = price_list.rates(p, usage["input"])  # the rates of a prompt this size: input counts every prompt token
        written = min(usage.get("cache_write") or 0, max(0, usage["input"] - usage["cached"]))
        hour = min(usage.get("cache_write_1h") or 0, written)
        fresh = max(0, usage["input"] - usage["cached"] - written)
        write_rate = p.get("cache_write", p["input"])
        return (fresh * p["input"] + usage["cached"] * p.get("cached", p["input"])
                + (written - hour) * write_rate + hour * p.get("cache_write_1h", write_rate)
                + usage["output"] * p["output"]) / 1e6, "estimate"

    def _said(self, e: Exception) -> str:
        """An exception as the agent and the record may see it: http.client
        quotes a header value it refuses (a key with a stray CR, a BOM), so
        the key itself is cut out of the text whatever else it says."""
        text = f"{type(e).__name__}: {e}"
        for k in exchange_store.secret_keys(self.secrets):
            text = text.replace(k, "[REDACTED]")
        return redact(text)[:200]

    def _up(self, tag: str) -> _Upstream:
        """The provider a route's calls go to: its role's own (``upstreams``) on a route the run pinned for it, else
        ``base``: a tag merely ending in -judge reaches no role's key."""
        return self.upstreams.get(role_of(tag)) if tag in self.models and role_of(tag) in self.upstreams else self.upstream

    def _headers(self, caller, tag: str = "", facts: bool = False, gemini: bool = False) -> Dict[str, str]:
        """The headers sent on: the key as ``key_header`` says on the agent's own routes; a route pinned
        to a model of the benchmark's (a judge, a simulator, embeddings) speaks chat, so a bearer header,
        but on a call of Gemini's own API (``gemini``), which takes Google's header alone;
        a role's own provider's key on its routes.
        ``facts``: a pinned Chat Completions or Responses request to
        OpenRouter, sent asking for its routing facts whatever the caller
        said of them."""
        out = forwarded(caller)
        if facts:
            out = {k: v for k, v in out.items() if k.lower() != "x-openrouter-metadata"}
            out["X-OpenRouter-Metadata"] = "enabled"
        has = {k.lower() for k in out}           # a name in any case is the same header: never send it twice
        up = self._up(tag)
        own = up is self.upstream and (gemini and self.key_header == "x-goog-api-key" if tag in self.models or tag in self.embedding_models
                                       else self.key_header != "authorization")
        for name, value in (("Content-Type", "application/json"), ("Accept", "*/*")) + \
                (("anthropic-version", ANTHROPIC_VERSION),) * (own and self.key_header == "x-api-key"):
            if name.lower() not in has:
                out[name] = value
        if own:
            out[self.key_header] = up.key
        else:
            out["Authorization"] = "Bearer " + up.key
        return out

    def _asked(self) -> bool:
        return asked(self.dir) is not None

    def _forward(self, h: BaseHTTPRequestHandler):
        """One call of a caller, ``h``: sent on, passed back, recorded. A caller's own call
        refused for its context window also leaves STOP beside the records; one made once
        another asked by STOP is refused unsent and unrecorded."""
        bits = h.path.split("/", 2)
        if len(bits) < 3 or not _TAG.match(bits[1]):
            h.send_error(404, "no route: /<tag>/v1/...")
            return
        tag, rest = bits[1], "/" + bits[2]
        rest = next((rest[len(v) - 1:] for v in VERSIONS if rest.startswith(v)), rest)
        response_path = RESPONSE.fullmatch(rest.split("?")[0])
        retrieval = response_path is not None and (h.command in ("GET", "DELETE")
                                                    or (h.command == "POST" and response_path[2]
                                                        and (tag, response_path[1]) in self.responses))
        if "chunked" in (h.headers.get("Transfer-Encoding") or "").lower():
            try:
                raw = dechunked(h.rfile)
            except ValueError as e:              # refused before anything goes upstream
                h.close_connection = True
                h.send_error(413 if "long" in str(e) else 400, str(e))
                return
        else:
            length = h.headers.get("Content-Length") or "0"
            if not (length.isascii() and length.isdigit()):
                h.send_error(400, "Content-Length is not a number of bytes")
                return
            raw = h.rfile.read(int(length))
        try:
            req = json.loads(raw) if raw else {}
        except ValueError:
            req = {}
        gemini, came = named(rest) if h.command == "POST" else None, req
        if gemini and not (isinstance(req, dict) and req):       # nothing to read a call from: Google takes other encodings, the caps none
            h.send_error(400, "a call of Gemini's API needs a JSON object as its body")
            return
        if isinstance(req, dict) and not isinstance(req.get("model"), (str, type(None))):
            h.send_error(400, "the request's model is not a name")
            return
        if isinstance(req, dict) and not isinstance(req.get("stream_options"), (dict, type(None))):
            h.send_error(400, "the request's stream_options is not an object")
            return
        number = None                            # a call of an agent's route kept whole: its number there, in its record and its line
        if self.exchanges is not None and agent_route(tag) and h.command == "POST":
            with self.lock:
                number = self.numbered[tag] = self.numbered.get(tag, 0) + 1
        asked = req.get("model") if isinstance(req, dict) else None
        up = self._up(tag)
        pool = self.pool if up is self.upstream else up.pool
        if up is self.upstream and self.key_header == "x-goog-api-key":
            rest = _keyless(rest)
        if gemini:                               # the path's model and method, read below as a body's; the body goes on as it came
            asked = gemini[0]
            req = dict(req, model=asked, **({"stream": True} if gemini[1] == "streamGenerateContent" else {}))
        side = False
        routing_asked, pinned = None, None
        dumped = False                           # raw is json.dumps(req): what the store splits into parts
        if isinstance(req, dict) and req:
            if rest.split("?")[0] == "/embeddings" and self.embedding_models.get(tag):
                req["model"] = self.embedding_models[tag]
            elif self.models.get(tag):
                req["model"] = self.models[tag]
            elif self.model and asked != self.model and asked in self.side_models:
                side = True
                req["model"] = self.side_models[asked]
            elif self.model:
                req["model"] = self.model
            if req.get("stream") and rest.split("?")[0].endswith("/chat/completions"):
                req["stream_options"] = dict(req.get("stream_options") or {}, include_usage=True)
            pinned = self.serving.get(req["model"]) if isinstance(req.get("model"), str) and not gemini else None
            if pinned:
                routing_asked = req.get("provider")
                req["provider"] = routing(pinned)
            if isinstance(req.get("model"), str) and self.reasoning.get(req["model"]):
                think(req, rest, self.reasoning[req["model"]], up.routed)
            if gemini:
                rest = _renamed(rest, req["model"])
            del raw                              # release the incoming body before building the outgoing one
            raw, dumped = json.dumps(came if gemini else req).encode(), True
        if not retrieval and not side and not self.models.get(tag) and self._asked():
            h.send_error(400, "the unit was asked to stop")
            return
        if self.max_calls and not retrieval and agent_route(tag) and h.command == "POST" and isinstance(req, dict) and req.get("model") and not _free(rest):
            with self.lock:
                made = self.answered.get(tag, 0)
            if made >= self.max_calls:
                self._refuse(h, tag, rest, req, asked, f"the unit's cap of {self.max_calls} model calls was reached: "
                             "no further call of its agent is sent", "calls", number=number)
                return
        booking = booked = None
        # a call that names its model is booked, whatever its route, but a token count, which costs nothing and
        # reports no usage; one that names none (a cancellation, a body that is no request) has no price to book
        if self.ledger is not None and h.command == "POST" and not retrieval:
            if isinstance(req, dict) and req.get("model") and not _free(rest):
                booking, booked, why, by = self._book(req, raw, rest, tag, h)
            else:                                # nothing to price: sent as it is, but not once the run's cap is reached
                try:
                    why, by = (("the run's spending cap was reached: no further call of this run is sent", "cap")
                               if self.ledger.state()["closed"] else (None, None))
                except ledgers.Unavailable as e:     # as for a call it would book: not sent, and no cap reached
                    why, by = str(e), "ledger"
            if by == "gone":                     # its caller hung up while it waited: nothing was booked, nothing is sent
                return
            if why:
                self._refuse(h, tag, rest, req, asked, why, by, number=number)
                return
        t0 = time.time()
        marker = None
        call_id = uuid.uuid4().hex if agent_route(tag) and h.command == "POST" and not retrieval else None

        conn, r, back, body = None, None, [], b""
        marks: List[tuple] = []                  # a streamed reply's reads: (the bytes read by its end, when), for its latency
        headers_at = None                        # when the reply's headers came
        cut = False                              # the reply was cut off: the call may have been billed
        sent_headers: Dict[str, str] = {}
        cut_off = None
        try:
            # a Responses reply names its provider in the routing facts alone; a Messages reply names it of itself
            facts = bool(pinned) and up.facts and rest.split("?")[0].endswith(("/chat/completions", "/responses"))
            sent_headers = self._headers(h.headers, tag, facts, bool(gemini))
            if call_id:
                marker = os.path.join(self.dir, f"{tag}.{call_id}.inflight")
                try:
                    ondisk.write_whole(marker, json.dumps(dict(call_id=call_id, t0=t0)))
                except OSError:
                    pass  # Evidence must never prevent forwarding.
            conn, r = pool.send(h.command, rest, raw if h.command == "POST" else None, sent_headers)
            headers_at = time.time()
            status, kind, back = r.status, r.getheader("Content-Type") or "application/json", returned(r.headers)
        except Exception as e:
            status, kind = 502, "application/json"
            # the connection was never made (refused, unknown or unreachable address, a timeout or TLS failing as
            # it opened): never sent. Anything else came after the request may have gone out: it may have been
            # billed, so its booking is kept
            cut = not getattr(e, "unsent", False)
            body = json.dumps({"error": {"message": "the relay could not reach the endpoint: " + self._said(e)}}).encode()
        streamed = r is not None and "text/event-stream" in kind
        whole = False                            # the reply read to its end: its connection can be kept
        if r is not None and not (streamed and status == 200):      # an error is read whole, even streamed, to cut the key out
            try:
                body, whole = r.read(), True
            except Exception as e:               # cut off mid-reply
                status, kind, back, cut = 502, "application/json", [], True
                body = json.dumps({"error": {"message": "the endpoint's reply was cut off: " + self._said(e)}}).encode()
        empty = _hollow(rest, body) if status == 200 and not streamed and h.command == "POST" \
            and not (isinstance(req, dict) and req.get("stream")) else None
        if empty:
            (status, inside), kind = empty, "application/json"
            back = [(n, v) for n, v in back if n.lower() in ("retry-after", "retry-after-ms")]
            body = json.dumps({"error": {"message": f"the endpoint answered 200 with {inside}"}}).encode()

        def record_locked(body):
            nonlocal booking, booked
            # Decode once for accounting, reply, timing and provider facts. Keep the original bytes for the exchange.
            events = list(_events(body)) if streamed and (status == 200 or cut_off) else None
            response = None
            if status == 200 and (response_path or rest.split("?")[0] == "/responses"):
                if streamed:
                    candidates = (ev.get("response") for _, ev in events if isinstance(ev, dict))
                else:
                    try:
                        candidates = [json.loads(body)]
                    except ValueError:
                        candidates = []
                for candidate in candidates:
                    if isinstance(candidate, dict) and (candidate.get("object") == "response" or "output" in candidate):
                        response = candidate
            terminal = response is not None and response.get("status") in ("completed", "failed", "incomplete", "cancelled")
            state = None
            if response_path and retrieval:
                state = self.responses.get((tag, response_path[1]))
                booking = booked = None
            elif (rest.split("?")[0] == "/responses" and h.command == "POST" and response
                  and response.get("id") and (req.get("background") or terminal or response.get("status") and not streamed)):
                state = self.responses.setdefault((tag, response["id"]),
                    {"model": req.get("model"), "model_asked": asked, "side": side,
                     "booking": booking, "booked": booked, "done": False})
            charge = state is not None and terminal and not state["done"]
            if state is not None:
                booking, booked = (state["booking"], state["booked"]) if charge else (None, None)
            rec = {"t0": t0, "t1": time.time(), "path": rest, "model": req.get("model") if isinstance(req, dict) else None,
                   "model_asked": asked, "status": status,
                   "request": dict(_request_tail(req), sha256=_digest(req)) if isinstance(req, dict) else {},
                   "headers": sorted(k.lower() for k in forwarded(h.headers))}        # the names sent on, never a value
            asked_as = r is not None and _an_id(r.getheader("x-request-id") or r.getheader("request-id"))
            if asked_as:                         # the provider's own name for the call, to find it in its logs
                rec["request_id"] = _clean(asked_as, self.secrets)
            if state is not None:
                rec.update({k: state[k] for k in ("model", "model_asked")})
            if side or (state is not None and state["side"]):
                rec["side"] = True
            if isinstance(req, dict) and req.get("provider") is not None:
                # the routing as sent, and the caller's own the pin replaced: recorded copies, cleaned
                rec["request"]["routing"] = _clean(req["provider"], self.secrets)
                if pinned and routing_asked is not None:
                    rec["request"]["routing_asked"] = _clean(routing_asked, self.secrets)
            if self.fields and isinstance(req, dict) and req:
                rec["fields"] = request_fields(req)
            cost = None
            if status == 200 or cut_off:
                if status == 200 and not retrieval and self.max_calls and agent_route(tag) and isinstance(req, dict) and req.get("model") and not _free(rest):
                    with self.lock:
                        self.answered[tag] = self.answered.get(tag, 0) + 1
                try:
                    rec["reply"] = read_reply(rest, body, streamed, events=events)
                except Exception:                # a field of a type no API gives: unread, the call recorded all the same
                    rec["reply"] = {}
                if status == 200 and h.command == "POST" and not retrieval and (
                        COMPLETION.search(rest.split("?")[0]) or (gemini and gemini[1] == "streamGenerateContent")):
                    rec.update(latency(t0, body, marks, rec["reply"].get("usage"), headers_at, events=events))
                try:
                    facts = reply_facts(rest, body, streamed, self.secrets, events=events)
                    rec["reply"].update({k: v for k, v in _clean(facts, self.secrets).items() if k not in rec["reply"]})
                except Exception:
                    pass
                cost, how = (0.0, "failed") if rec["reply"].get("end") == "failed" and not rec["reply"].get("usage") \
                    else self._cost(rec["model"], rec["reply"].get("usage"))
                if (state is not None and not charge) or (retrieval and state is None):
                    cost = None
                    rec["reply"].pop("usage", None)
                if cost is not None:
                    rec["cost_usd"], rec["cost_from"] = cost, how
            if status != 200:
                rec["error"] = cut_off or _clean(_said(status, body, self.secrets), self.secrets)
                if status == 502 and pool.shut:
                    rec["stopped"] = True        # cut off as its relay stopped (cut()): the relay's doing, never the endpoint's
                code, wait = _code(body), _retry_after(back)
                wait = _retry_delay(body) if wait is None and status == 429 else wait
                if code:
                    rec["error_code"] = code
                if wait is not None:
                    rec["retry_after"] = wait    # the provider's word on when to call again (pace)
            if rec.get("model") and permanent(dict(rec, error=body[:100000].decode("utf-8", "replace"))):
                rec["permanent"] = True          # validation details can be nested in provider metadata
            sent = _images(req) if status in (400, 413, 422) else []
            if sent:
                rec["images"] = sent
            if empty:
                rec["answered"] = 200
            if charge and booking is not None:
                whole = not (cut_off or rec.get("cost_from") == "failed")
                state["settlement"] = (cost if whole or (cost is not None and cost > booked) else None,
                                       ((rec.get("reply") or {}).get("usage") or {}).get("output") if whole else None)
                rec["booked_usd"] = booked
            if state is not None and "settlement" in state:
                try:
                    known, output = state["settlement"]
                    self.ledger.settle(state["booking"], known, state["model"], output)
                    del state["settlement"]
                except ledgers.Unavailable:
                    pass  # a later poll retries settlement, without recording the cost twice
            if booking is not None and state is None:
                rec["booked_usd"] = booked
                try:
                    if status == 200 or cut or empty:  # what it cost; unknown (no token count, cut off), the booking is kept whole
                        whole = not (cut_off or rec.get("cost_from") == "failed")
                        known = cost if whole or (cost is not None and cost > booked) else None
                        self.ledger.settle(booking, known, rec["model"],
                                           ((rec.get("reply") or {}).get("usage") or {}).get("output") if whole else None)
                    else:                        # an error of the provider's, or never reached: not billed
                        self.ledger.release(booking)
                except ledgers.Unavailable:
                    pass                         # the booking stays held, against the cap
            if charge:
                state["done"] = True
            if number is not None:
                rec = {"n": number, **rec}
            with self.lock:
                with open(os.path.join(self.dir, tag + ".jsonl"), "a") as f:
                    f.write(json.dumps(exchange_store._cut_key(rec, self.exchanges.keys) if self.exchanges else rec) + "\n")
                if marker:
                    try:
                        os.unlink(marker)
                    except OSError:
                        pass  # A terminal row also supersedes a leftover marker.
                if not side and not self.models.get(tag) and overflowed(rec):
                    with open(os.path.join(self.dir, STOP), "a") as f:
                        f.write(OVERFLOW + "\n")
                if rec.get("model") and permanent(rec) and not os.path.exists(os.path.join(self.dir, FATAL)):
                    # The runner reads this also when the relay lives in a container.
                    # Keep provider text in the call record, never in the public stop reason.
                    kind = failure([rec], words=False)[0]
                    why = f"{tag}: the model endpoint rejected a required request (HTTP {status}, {kind}); check the model, credentials and API/tool support"
                    ondisk.write_whole(os.path.join(self.dir, FATAL), json.dumps([kind, why]))
            if number is not None:
                self._save_exchange(tag, number, t0, rest, (came if gemini else req) if dumped else None, raw,
                                    {k: v for k, v in sent_headers.items() if not _CREDENTIAL.search(k)}, status, streamed, body)

        def record(body):
            # Polls can finish together. Claim the terminal usage and settle its
            # original booking under one lock, including the calls.jsonl write.
            with self.response_lock:
                record_locked(body)

        h.send_response(status)
        if not any(n.lower() == "content-type" for n, _ in back):
            back = back + [("Content-Type", kind)]
        for n, v in back:
            h.send_header(n, v)
        if streamed and status == 200:
            if not r.getheader("Cache-Control"):
                h.send_header("Cache-Control", "no-cache")
            try:
                h.end_headers()
            except OSError:
                pass                             # the caller went away; the reply is still read and recorded
            parts = []
            try:
                while True:
                    chunk = r.read1(65536)
                    if not chunk:
                        if r.length:
                            raise http.client.IncompleteRead(b"", r.length)
                        whole = True
                        break
                    parts.append(chunk)
                    marks.append(((marks[-1][0] if marks else 0) + len(chunk), time.time()))
                    try:
                        h.wfile.write(chunk)
                        h.wfile.flush()
                    except OSError:
                        pass                     # the caller went away; the record still completes
            except Exception as e:
                status, cut, cut_off = 502, True, "the endpoint's reply was cut off: " + self._said(e)
            record(b"".join(parts))              # before the connection closes: the caller's end of stream
        else:
            record(body)                         # before the caller has the reply, so a reader after it finds the call
            if conn is not None:                 # read whole: back to the pool before the caller can make its next call
                if whole:
                    pool.give(conn, r)
                else:
                    conn.close()
                conn = None
            if status != 200:                    # an error can quote the key it was sent: never to the caller
                for k in exchange_store.secret_keys(self.secrets):
                    body = body.replace(k.encode(), b"[REDACTED]")
            h.send_header("Content-Length", str(len(body)))
            h.end_headers()
            try:
                h.wfile.write(body)
            except OSError:
                pass
        if conn is not None:
            if whole:
                pool.give(conn, r)
            else:
                conn.close()

    def _book(self, req: dict, raw: bytes, rest: str, tag: str = "", h: Optional[BaseHTTPRequestHandler] = None) -> tuple:
        """(booking, its amount, None, None) for a call the cap lets out;
        (None, its amount, why, by) for one it does not - ``by`` the run's
        cap (``cap``), the cap of the unit ``tag`` routes for (``unit``),
        ``price`` (a model with no price is not sent either, a capped run
        sending no call it cannot price) or ``ledger`` (it could not be
        read or written) - and those two are no cap reached. ``gone``: its
        caller ``h`` hung up, or this relay stopped, while it waited."""
        row = self.prices.get(req.get("model"))
        if not row:
            return None, None, f"no price for the model {req.get('model')!r}: a run with a spending cap sends no call it cannot price", "price"
        most = self.booking(raw) if self.booking is not None else None
        if self.booking is not None and most is None:
            return None, None, "nothing bounds what this call can cost: a capped call is booked at its most", "price"
        try:
            deadline = time.time() + ledgers.WAIT
            least = None if most is not None else ledgers.bound(req, raw, row, rest, output=False)
            while True:
                booking, seen = self.ledger.reserve(most if most is not None else lambda usual: ledgers.bound(req, raw, row, rest, usual),
                                                    ledgers.unit_of(tag) if self.unit_caps and tag else None, req.get("model"),
                                                    wait=time.time() < deadline, least=least)
                if booking or seen["by"] != "wait":
                    break
                if self.stopping.is_set() or _gone(h):
                    return None, None, None, "gone"     # no one waits for it: not booked later, and the cap not closed in its name
                time.sleep(0.2)
        except ledgers.Unavailable as e:         # not a cap reached: the unit is not the cap's, and the run goes on if the ledger reads again
            return None, None, str(e), "ledger"
        amount = seen["amount"]
        return (booking, amount, None, None) if booking else (None, amount, ledgers.refusal(seen, amount), seen["by"])

    def _refuse(self, h: BaseHTTPRequestHandler, tag: str, rest: str, req, asked, why: str, by: str = "cap",
                number: Optional[int] = None) -> None:
        """A call a capped run did not let out - at the run's cap (``by`` is
        ``cap``), at its unit's own (``unit``), or for want of a price
        (``price``): answered here and recorded as the relay's own
        (``refused``), nothing sent. ``number``: its ``n`` on a route whose
        calls are kept whole; nothing sent, it has no line there."""
        t = time.time()
        rec = {"t0": t, "t1": t, "path": rest, "model": req.get("model") if isinstance(req, dict) else None, "model_asked": asked,
               "status": 402, "refused": by, "error": why, "request": _request_tail(req) if isinstance(req, dict) else {},
               "headers": sorted(k.lower() for k in forwarded(h.headers))}
        if number is not None:
            rec = {"n": number, **rec}
        with self.lock:
            with open(os.path.join(self.dir, tag + ".jsonl"), "a") as f:
                f.write(json.dumps(exchange_store._cut_key(rec, self.exchanges.keys) if self.exchanges else rec) + "\n")
        body = json.dumps({"type": "error", "error": {"type": "call_cap" if by == "calls" else "spending_cap",
                                                      "code": {"unit": "unit_spending_cap", "price": "unpriced_model", "ledger": "ledger_unavailable",
                                                               "calls": "unit_call_cap"}.get(by, "spending_cap"),
                                                      "message": "nullius relay: " + why}}).encode()
        h.send_response(402)
        for n, v in (("Content-Type", "application/json"), ("X-Nullius-Refused", by), ("Content-Length", str(len(body)))):
            h.send_header(n, v)
        h.end_headers()
        try:
            h.wfile.write(body)
        except OSError:
            pass

    # The address ``url`` hands out: the listening one unless the caller sets
    # another - a sidecar listens on 0.0.0.0 and is reached as ``relay``.
    public: Optional[str] = None

    def start(self, host: str = "127.0.0.1", port: int = 0) -> "Relay":
        relay = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                self.forward()

            def do_POST(self):
                self.forward()

            def do_DELETE(self):
                self.forward()

            def forward(self):
                with relay.landed:
                    relay.flying += 1
                try:
                    relay._forward(self)
                finally:
                    with relay.landed:
                        relay.flying -= 1
                        relay.landed.notify_all()

        class Server(ThreadingHTTPServer):
            request_queue_size = 128             # calls arriving at once wait to be accepted: past the default 5 they are reset

        self.server = Server((host, port), Handler)
        self.server.daemon_threads = True
        # stop() waits for the serving loop's next look: at the default half-second that idled a worker
        # slot up to 0.5 s at the end of every unit
        threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()
        return self

    def stop(self):
        """No new call, and each in flight recorded and its booking settled before it returns: the runner
        reads a unit's calls next. One still answered after ``STOP_WAIT`` is cut off, its booking kept whole."""
        self.stopping.set()
        if self.server:
            self.server.shutdown()
            self.server.server_close()
        pools = (self.pool, *(u.pool for u in self.upstreams.values()))
        with self.landed:
            if not self.landed.wait_for(lambda: not self.flying, STOP_WAIT):
                for p in pools:
                    p.cut()
                self.landed.wait_for(lambda: not self.flying, 5)
        for p in pools:
            p.close()
        with self.response_lock:
            if self._writer is not None:
                self._writes.put(None)
                self._writer.join()
                self._writer = None


def pending_calls(directory: str, tag: str, calls: list) -> str:
    """Only requests still unaccounted for at the trial boundary. No usage or outcome is inferred."""
    import glob

    done = {row.get("t0") for row in calls}
    now = time.time()
    rows = []
    for path in sorted(glob.glob(glob.escape(os.path.join(directory, tag)) + ".*.inflight")):
        try:
            with open(path, encoding="ascii") as f:
                row = json.load(f)
            if row["t0"] not in done:
                rows.append(json.dumps(dict(call_id=row["call_id"], t0=row["t0"],
                                            elapsed=max(0, now - row["t0"]), outcome="unknown")))
        except (OSError, ValueError, KeyError, TypeError):
            continue
    return "".join(line + "\n" for line in rows)


def agent_route(tag: str) -> bool:
    """Whether a route is a unit's agent's own (``u0042``, ``u0042r2``): its
    judge's and its simulated user's carry a suffix (``-judge``, ``-simulator``)."""
    return "-" not in tag


def _free(rest: str) -> bool:
    """A route that names a model and is not billed: a token count."""
    return rest.split("?")[0].rstrip("/").endswith(("/count_tokens", ":countTokens"))


def _keyless(rest: str) -> str:
    """A path without the key Google's API also takes in its query (``?key=``): the caller's, which the relay's replaces."""
    route, _, query = rest.partition("?")
    kept = [q for q in query.split("&") if q and q.partition("=")[0] != "key"]
    return route + ("?" + "&".join(kept) if kept else "")


def _readable(sock) -> bool:
    """Whether a socket has something to read, or its other end closed, now. By poll: select.select refuses
    a descriptor past 1023, which a busy local run's process holds."""
    ready = select.poll()
    ready.register(sock, select.POLLIN)
    return bool(ready.poll(0))


def _gone(h: Optional[BaseHTTPRequestHandler]) -> bool:
    """Whether a caller hung up while its call waited: its end of the connection reads closed."""
    if h is None:
        return False
    try:
        return _readable(h.connection) and h.connection.recv(1, socket.MSG_PEEK) == b""
    except (OSError, ValueError):
        return True


def asked(record_dir: str) -> Optional[str]:
    """What a guard's STOP in ``record_dir`` says, or None: none there, or only the context window's."""
    try:
        with open(os.path.join(record_dir, STOP)) as f:
            said = next((ln.strip() for ln in f.read().splitlines() or [""] if ln.strip() != OVERFLOW), None)
    except OSError:
        return None
    return None if said is None else said or STOP


# what a unit whose agent reached the run's cap on model calls carries (``max_calls``): an agent error, counted
# against the agent (runs.classify)
CALLS_ERROR = "UnitCallCapError"


def permanent(call: dict) -> bool:
    """Failures retrying cannot repair. Ordinary 400s can be corrected by an agent;
    only explicit model/tool compatibility refusals stop the run. Rate limits,
    context overflow, malformed conversations and server failures remain retryable."""
    if call.get("refused") or _free(str(call.get("path") or "")):
        return False
    if call.get("permanent") is True:
        return True
    status, said = call.get("status"), str(call.get("error") or "")
    if status in (401, 403, 402) or (status == 429 and call.get("error_code") == "insufficient_quota"):
        return True
    if status == 400 and _NO_KEY.search(said):
        return True
    if status == 404 and "model" in said.lower():
        return True
    return status in (400, 422) and bool(_NO_MODEL.search(said) or re.search(
        r"unknown server-tool shorthand|(?:unsupported|not supported|does not support)[^\n]{0,100}(?:computer.use|tool.type|tool_choice)|"
        r"(?:computer.use|tool.type|tool_choice)[^\n]{0,100}(?:unsupported|not supported|does not support)", said, re.I))


def fatal(record_dir: str) -> Optional[tuple]:
    """The relay's permanent refusal, if fully written."""
    try:
        with open(os.path.join(record_dir, FATAL)) as f:
            value = json.load(f)
        return tuple(value) if isinstance(value, list) and len(value) == 2 and all(isinstance(v, str) for v in value) else None
    except (OSError, ValueError):
        return None


def failure(calls: List[dict], words: bool = True, agent: bool = False) -> Optional[tuple]:
    """When a unit's model calls ended failing, the exception a trial carries
    for it - named so ``nullius.runs.classify`` sorts it as the
    infrastructure it was - and the endpoint's words. None when the last call
    succeeded (a failure the agent recovered from is not the unit's).
    ``words`` False: the status alone, never the provider's text, which can quote
    a gated task. ``agent``: the agent's last call over the model's context
    window is ``ContextWindowExceededError``, its own, whatever side call followed, and a side call's 200 does not
    recover the agent's own. Calls are taken in the order they began. A call
    the run's spending cap refused is the unit's wherever it falls: once one
    is refused, every later one is. One cut off as its relay stopped
    (``stopped``), after the unit's end, is passed over."""
    cut = next((c for c in calls if c.get("refused") == "cap"), None)
    if cut:
        return ledgers.ERROR, cut.get("error") or ""
    over = next((c for c in calls if c.get("refused") == "unit"), None)
    if over:                                     # its own cap: the unit's doing, and the run goes on
        return ledgers.UNIT_ERROR, over.get("error") or ""
    many = next((c for c in calls if c.get("refused") == "calls"), None)
    if many:                                     # its agent made the calls it was allowed: the agent's doing
        return CALLS_ERROR, many.get("error") or ""
    calls = _begun([c for c in calls if not c.get("stopped")])
    ok = [i for i, c in enumerate(calls) if c.get("status") == 200]
    after, side = max((i for i in ok if not (agent and calls[i].get("side"))), default=-1), max(ok, default=-1)
    calls = [c for i, c in enumerate(calls) if i > after and c.get("status") != 200 and not (c.get("side") and i < side)]
    if not calls:
        return None
    own = next((c for c in reversed(calls) if not c.get("side")), None) if agent else None
    if own is not None and overflowed(own):
        said = (own.get("error") or "") if words else ("the endpoint answered 400 to the agent's call, longer than the model's "
                                                       "context window (provider text not kept: gated benchmark)")
        return CONTEXT_ERROR, said
    last = calls[-1]
    s = last.get("status")
    said = (last.get("error") or "") if words else f"the endpoint answered {s} (provider text not kept: gated benchmark)"
    if s == 429:
        # OpenAI's spent credit comes as a 429 too: a usage limit, no pace mends it
        return ("ApiUsageLimitError" if last.get("error_code") == "insufficient_quota" else "RateLimitError"), said
    if s == 402 and not last.get("refused"):
        return "ApiUsageLimitError", said        # the provider's credit spent
    if s in (401, 403) or (s == 400 and _NO_KEY.search(last.get("error") or "")):
        return "AgentAuthenticationError", said
    if (s == 404 and "model" in (last.get("error") or "").lower()) or (s == 400 and _NO_MODEL.search(last.get("error") or "")):
        return "ModelNotFoundError", said
    if s == 502:
        return "NetworkConnectionError", said
    return "ApiError", said


def _begun(calls: List[dict]) -> List[dict]:
    timed = all(isinstance(c.get("t0"), (int, float)) for c in calls)
    return sorted(calls, key=lambda c: c["t0"]) if timed else list(calls)


def overflowed(call: dict) -> bool:
    """A 400 for a request longer than the model's context window, by the provider's words."""
    return call.get("status") == 400 and bool(_CONTEXT.search(call.get("error") or ""))


# -- the relay as a process of its own: a container backend's sidecar ----------
def serve(argv=None) -> int:
    """``python3 -m nullius.standard.calls.relay serve --listen HOST:PORT --base URL
    --record DIR --key-file PATH [--model M] [--route TAG=MODEL ...] [--side-model M ...] [--key-header NAME]
    [--public URL] [--prices JSON] [--ledger FILE] [--served-by MODEL=SLUG[,SLUG...] ...] [--reasoning MODEL=LEVEL ...]
    [--exchanges whole|text|off] [--exchanges-max-mb N] [--upstream ROLE=URL --upstream-key-file ROLE=PATH ...]``.

    ``--base``: provider endpoint. ``--route``: send a tag as another model. ``--public``: address returned by ``url``.
    ``--upstream``: a role's own provider (``upstreams``), its key in ``--upstream-key-file``.
    The real key is read from ``--key-file`` and nowhere else: an argument or
    an environment variable is visible to anyone who lists processes or
    inspects a container. One JSON line, ``{"listening": "http://host:port"}``, says it
    is ready; SIGTERM (or SIGINT) stops it."""
    import argparse
    import signal
    ap = argparse.ArgumentParser(prog="nullius.standard.calls.relay serve")
    ap.add_argument("--listen", default="127.0.0.1:0", help="HOST:PORT")
    ap.add_argument("--base", required=True, help="the provider's endpoint")
    ap.add_argument("--record", required=True, help="the folder each route's calls are recorded in")
    ap.add_argument("--key-file", required=True, help="the file that holds the provider's key")
    ap.add_argument("--model", help="every call sent as this model")
    ap.add_argument("--route", action="append", default=[], help="TAG=MODEL")
    ap.add_argument("--side-model", action="append", default=[], help="a model the agent may call as asked")
    ap.add_argument("--key-header", default="authorization", choices=("authorization", "x-api-key", "x-goog-api-key"))
    ap.add_argument("--public", help="the address url() hands out, when not the listening one")
    ap.add_argument("--prices", help="a JSON object: model -> USD per million tokens, for a cost estimate")
    ap.add_argument("--ledger", help="the file of the run's spending cap: a call is booked there before it is sent")
    ap.add_argument("--max-calls", type=int, help="the most model calls a unit's agent route may make")
    ap.add_argument("--served-by", action="append", default=[], metavar="MODEL=SLUG[,SLUG...]",
                    help="the serving providers that may answer a request sent as MODEL, in order, and no other; "
                         "MODEL one this relay sends (--model, a --route's, a --side-model's), and --base OpenRouter's "
                         "or --routing given")
    ap.add_argument("--reasoning", action="append", default=[], metavar="MODEL=LEVEL",
                    help=f"the reasoning put on every request sent as MODEL: one of {', '.join(LEVELS)}")
    ap.add_argument("--routing", action="store_true",
                    help="the endpoint at --base routes a model to several serving providers, as OpenRouter does")
    ap.add_argument("--timeout", type=float, default=TIMEOUT, help="seconds one call may wait for the provider's reply")
    ap.add_argument("--exchanges", default="off", choices=exchange_store.MODES,
                    help="keep each call of an agent's route whole in the record's exchanges/ (whole), without "
                         "the pictures' bytes (text), or not (off, the default)")
    ap.add_argument("--exchanges-max-mb", type=int, default=exchange_store.MAX_MB, metavar="N",
                    help=f"the most MB a unit's exchanges take: past it a call's line says cut (default {exchange_store.MAX_MB})")
    ap.add_argument("--upstream", action="append", default=[], metavar="ROLE=URL",
                    help=f"the provider a role's routes call instead of --base: ROLE one of {', '.join(ROLES)}")
    ap.add_argument("--upstream-key-file", action="append", default=[], metavar="ROLE=PATH",
                    help="the file that holds that provider's key")
    a = ap.parse_args(argv)
    if a.exchanges_max_mb < 1:
        print(json.dumps({"error": f"--exchanges-max-mb {a.exchanges_max_mb}: a whole number of MB, at least 1"}), flush=True)
        return 2
    serving, bad = parse_served_by(a.served_by, "")
    if serving and not bad:
        hosts = [(urllib.parse.urlsplit(u).hostname or "").lower() for u in [a.base, *(u.partition("=")[2] for u in a.upstream)]]
        if not (a.routing or any(h == "openrouter.ai" or h.endswith(".openrouter.ai") for h in hosts)):
            bad.append(f"{a.base} routes no model to several serving providers (OpenRouter's does; --routing says another does)")
        sent = {a.model} | {r.partition("=")[2] for r in a.route} | {(s.partition("=")[2] or s) for s in a.side_model}
        stray = [m for m in serving if a.model and m not in sent]
        if stray:
            bad.append(f"{', '.join(stray)}: a model this relay does not send (it sends {', '.join(sorted(x for x in sent if x))})")
    if bad:
        print(json.dumps({"error": "--served-by: " + "; ".join(bad)}), flush=True)
        return 2
    reasoning, bad = parse_reasoning(a.reasoning, "")
    if bad:
        print(json.dumps({"error": "; ".join(bad)}), flush=True)
        return 2
    try:
        with open(a.key_file) as f:
            key = f.read().strip()
    except OSError as e:
        print(json.dumps({"error": f"cannot read --key-file: {e}"}), flush=True)
        return 2
    if not key:
        print(json.dumps({"error": f"--key-file {a.key_file} contains no key"}), flush=True)
        return 2
    bases = dict(u.partition("=")[::2] for u in a.upstream)
    files = dict(u.partition("=")[::2] for u in a.upstream_key_file)
    if sorted(bases) != sorted(files) or any(r not in ROLES or not bases[r] for r in bases):
        print(json.dumps({"error": f"--upstream ROLE=URL and --upstream-key-file ROLE=PATH, each ROLE one of {', '.join(ROLES)}, "
                                   "given together"}), flush=True)
        return 2
    upstreams = {}
    for role, path in files.items():
        try:
            with open(path) as f:
                upstreams[role] = (bases[role], f.read().strip())
        except OSError as e:
            print(json.dumps({"error": f"cannot read --upstream-key-file {role}: {e}"}), flush=True)
            return 2
        if not upstreams[role][1]:
            print(json.dumps({"error": f"--upstream-key-file {role} contains no key"}), flush=True)
            return 2
    host, _, port = a.listen.rpartition(":")
    r = Relay(a.base, key, a.record, prices=json.loads(a.prices) if a.prices else None, model=a.model,
              side_models=a.side_model, key_header=a.key_header, ledger=a.ledger, serving=serving, reasoning=reasoning,
              routed=True if a.routing else None, timeout=a.timeout, max_calls=a.max_calls, exchanges=a.exchanges, exchanges_max_mb=a.exchanges_max_mb,
              upstreams=upstreams)
    for route in a.route:
        tag, _, model = route.partition("=")
        if not _TAG.match(tag) or not model:
            print(json.dumps({"error": f"--route {route!r}: TAG=MODEL"}), flush=True)
            return 2
        r.models[tag] = model
    r.public = a.public
    stop = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: stop.set())
    signal.signal(signal.SIGINT, lambda *_: stop.set())
    r.start(host or "127.0.0.1", int(port or 0))
    print(json.dumps({"listening": r._own()}), flush=True)
    while not stop.wait(1):
        pass
    r.stop()
    return 0


if __name__ == "__main__":
    import sys
    if sys.argv[1:2] != ["serve"]:
        sys.exit("python3 -m nullius.standard.calls.relay serve --listen HOST:PORT --base URL --record DIR --key-file PATH [--model M]")
    sys.exit(serve(sys.argv[2:]))
