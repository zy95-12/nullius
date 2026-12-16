"""A run written as a job in Harbor's shape, so every page reads it unchanged.

``<jobs>/<job>/``: ``config.json`` (what was run: the benchmark, the agent or
Module, the model), ``result.json`` (the counts), and one folder per unit -
a trial - holding:

- ``result.json``: the unit, the agent, the timings, the verdict
  (``verifier_result.rewards``) or the exception that ended it, the tokens and
  the cost the relay recorded;
- ``agent/trajectory.json``: ATIF, built from what Nullius saw - the session's
  events over ACP (the prompt, the agent's messages and thoughts, each tool
  call with its result) or, for a Module, each request it was sent and its
  reply - with the model calls' tokens and cost from the relay;
- ``agent/trace.json``: the same run as a timeline, ``harbor-trace-v1``: each
  model call as the relay timed it, each tool call as Nullius saw it start and
  end, under the agent's turns, and the simulated user's calls beside them.
  What the agent does inside is not seen;
- ``agent/calls.jsonl``: the relay's record of each model call, and
  ``agent/gateway.log``: one line per call with its status, where the runs
  pages count rate limits;
- ``agent/simulator-calls.jsonl``: the same record of the calls of the model
  that played the benchmark's user, when one did;
- ``verifier/reward.txt`` and ``verifier/score.json``: the driver's verdict
  and its detail.
"""
from __future__ import annotations

import json
import shutil
import os
import re
import uuid
from datetime import datetime, timezone
from typing import Dict, List, Optional

from nullius import ondisk
from nullius.standard.calls import ledger, relay
from nullius.standard.contract import definitions
from nullius.traces import otel, trajectory as traj
from nullius.traces.breakdown import breakdown


def iso(t: Optional[float]) -> Optional[str]:
    return datetime.fromtimestamp(t, timezone.utc).isoformat() if t else None


def _text(content) -> str:
    """ACP content: a block, a list of blocks, or a tool call's content list."""
    if content is None:
        return ""
    if isinstance(content, str):
        return content
    if isinstance(content, dict):
        if content.get("type") == "text":
            text = content.get("text")
            return text if isinstance(text, str) else ""       # a number or a list is no text
        if content.get("type") == "content":
            return _text(content.get("content"))
        if content.get("type") == "diff":
            return f"diff {content.get('path')}\n{content.get('newText') or ''}"[:4000]
        return json.dumps(content)[:4000]
    if isinstance(content, list):
        return "\n".join(_text(c) for c in content)
    return str(content)


def _usage_total(calls: List[dict]) -> dict:
    ok = [c for c in calls if c.get("status") == 200 or c.get("reply")]
    # What a provider says is not always a number: a count is a whole number, a cost an amount, each from 0 to what
    # a float holds exactly. NaN, an infinity, a string and a number of 400 digits are none, and add nothing.
    some = lambda v, kinds: type(v) in kinds and 0 <= v <= 2 ** 53
    u = lambda k: sum(n for c in ok if some(n := ((c.get("reply") or {}).get("usage") or {}).get(k), (int,)))
    costs = [c["cost_usd"] for c in ok if some(c.get("cost_usd"), (int, float)) and c.get("cost_from") != "failed"]
    return {"input": u("input"), "output": u("output"), "cached": u("cached"), "reasoning": u("reasoning"),
            "cost": sum(costs) if costs else None,
            "cost_from": "estimate" if any(c.get("cost_from") == "estimate" for c in ok) else ("provider" if costs else None),
            "n_calls": sum(1 for c in calls if not c.get("refused"))}       # a call its cap refused was never sent


#: who calls a model for a unit: its agent or Module, on the unit's own route; the side models among those calls
#: (``side`` in a call's record); then each role with a route of its own (``relay.ROLES``)
ROLES = ("agent", "side", *relay.ROLES)


def by_role(calls: List[dict], role_calls: Optional[Dict[str, List[dict]]] = None,
            role_models: Optional[Dict[str, Optional[str]]] = None) -> dict:
    """A unit's model usage by who called (``ROLES``): ``calls``, its own route's; ``role_calls``, by role, those
    of that role's route, the role's being the ones sent as its model (``role_models``): a call the route got
    before the run gave it that model went to the agent's provider, and is no role's. Each role's: ``calls``, the model calls its provider answered, as ``served`` reads one (a
    listing of models and a token count are none; nor is a background call read again, whose tokens and cost are
    its call's); their ``input``, ``output`` and ``cached`` tokens; ``cost_usd`` and ``cost_from``, as
    ``agent_result`` says the agent's; ``latency`` when any was timed (``relay.latencies``). ``agent`` holds its
    side models' calls too, as ``agent_result`` does. A role no provider answered is left out."""
    by = {"agent": calls, "side": [c for c in calls if c.get("side")],
          **{role: [c for c in said or [] if c.get("model") == (role_models or {}).get(role)] for role, said in (role_calls or {}).items()}}
    out = {}
    for role in ROLES:
        mine = [c for c in by.get(role) or [] if c.get("model") and not relay._free(str(c.get("path") or ""))]
        tot = _usage_total(mine)
        answered = sum(1 for c in mine if c.get("status") == 200 and not (c.get("reply") or {}).get("error")
                       and not relay.RESPONSE.fullmatch(str(c.get("path") or "").split("?")[0]))
        if answered:
            out[role] = {"calls": answered, "input": tot["input"], "output": tot["output"], "cached": tot["cached"],
                         "cost_usd": tot["cost"], "cost_from": tot["cost_from"],
                         **({"latency": timed} if (timed := relay.latencies(mine)) else {})}
    return out


def _final_metrics(calls: List[dict], steps: List[dict]) -> dict:
    """A trajectory's totals, from the relay's calls. The reasoning tokens among the output, when the calls counted
    any, go in ``extra``: ATIF names no such total."""
    tot = _usage_total(calls)
    return {"total_prompt_tokens": tot["input"], "total_completion_tokens": tot["output"], "total_cached_tokens": tot["cached"],
            "total_cost_usd": tot["cost"], "total_steps": len(steps),
            **({"extra": {"total_reasoning_tokens": tot["reasoning"]}} if tot["reasoning"] else {})}


def _tool_clock(extra: dict, status: Optional[str], t: Optional[float]):
    """When a tool call began to run (announced earlier, it may still wait for the
    model's reply to end) and when it ended, for the trace."""
    if status == "in_progress":
        extra.setdefault("running_at", iso(t))
    elif status in ("completed", "failed"):
        extra["ended_at"] = iso(t)


def trajectory_from_events(events: List[dict], calls: List[dict], agent: dict, model: str, session: str) -> dict:
    """ATIF from an ACP session's events: a user step per prompt, an agent
    step per stretch of message, and one per tool call with its result as the
    observation. The relay's calls give the totals."""
    steps: List[dict] = []
    tools = {}                                       # toolCallId -> its step

    def add(source, t, **kw):
        steps.append(dict({"step_id": len(steps) + 1, "timestamp": iso(t), "source": source}, **kw))
        return steps[-1]

    open_msg = None
    message_id = None
    for e in events:
        u, t = e.get("update") or {}, e.get("t")
        kind = u.get("sessionUpdate")
        if kind == "user_message_chunk":
            open_msg = None
            add("user", t, message=_text(u.get("content")))
        elif kind in ("agent_message_chunk", "agent_thought_chunk"):
            chunk_id = u.get("messageId") if kind == "agent_message_chunk" else None
            if open_msg is None or (chunk_id and message_id and chunk_id != message_id):
                open_msg = add("agent", t, message="", model_name=model)
                message_id = None
            message_id = chunk_id or message_id
            if kind == "agent_message_chunk":
                open_msg["message"] += _text(u.get("content"))
            else:
                open_msg["reasoning_content"] = open_msg.get("reasoning_content", "") + _text(u.get("content"))
        elif kind == "tool_call":
            open_msg = None
            cid = u.get("toolCallId")
            cid = cid if cid and not isinstance(cid, (list, dict)) else f"call-{len(tools) + 1}"   # a list or an object does not hash
            st = add("agent", t, message="", model_name=model,
                     tool_calls=[{"tool_call_id": cid, "function_name": str(u.get("title") or u.get("kind") or "tool"),
                                  "arguments": u.get("rawInput") if isinstance(u.get("rawInput"), dict) else {"input": u.get("rawInput")}}],
                     extra={"kind": u.get("kind"), "status": u.get("status")})
            tools[cid] = st
            _tool_clock(st["extra"], u.get("status"), t)
            if u.get("content") or u.get("rawOutput") is not None:
                st["observation"] = {"results": [{"source_call_id": cid, "content": _text(u.get("content")) or json.dumps(u.get("rawOutput"))[:8000]}]}
        elif kind == "tool_call_update":
            cid = u.get("toolCallId")
            st = None if isinstance(cid, (list, dict)) else tools.get(cid)
            if st is None:
                continue
            if u.get("status"):
                st["extra"]["status"] = u["status"]
                _tool_clock(st["extra"], u["status"], t)
            out = _text(u.get("content")) if u.get("content") else (json.dumps(u.get("rawOutput"))[:8000] if u.get("rawOutput") is not None else "")
            if out:
                if u.get("status") == "failed" and not out.lower().startswith(("error", "failed")):
                    out = "Error: " + out
                st["observation"] = {"results": [{"source_call_id": u.get("toolCallId"), "content": out}]}
        elif kind == "permission":
            open_msg = None
            call = u.get("toolCall") if isinstance(u.get("toolCall"), dict) else {}
            add("system", t, message=("granted" if u.get("granted") else "refused") + " permission: " + _text(call.get("title") or ""))
        elif kind == "notice":
            # an adapter's warning, sent apart from the agent's message: the client takes notices (acp)
            open_msg = None
            add("system", t, message=f"{u.get('severity') or 'notice'}: {u.get('title') or ''}"
                + (f" - {u['description']}" if u.get("description") else ""))
        elif kind == "plan":
            entries = u.get("entries") if isinstance(u.get("entries"), list) else []
            add("agent", t, message="plan:\n" + "\n".join(f"- [{x.get('status')}] {x.get('content')}" for x in entries if isinstance(x, dict)),
                model_name=model)
    return {"schema_version": "ATIF-v1.6", "session_id": session,
            "agent": {"name": agent.get("key"), "version": str((agent.get("upstream") or {}).get("version") or ""), "model_name": model},
            "steps": steps, "final_metrics": _final_metrics(calls, steps)}


REPLY_CHARS = 100_000      # a Module's reply in its trajectory: its memory and its trace, one request's


def trajectory_from_exchanges(exchanges: List[dict], calls: List[dict], module: dict, model: str, session: str) -> dict:
    """ATIF for a Module: each request Nullius sent it (``add``, ``recall``)
    as a tool call and its reply as the observation, whole up to ``REPLY_CHARS``
    (a reply's ``trace`` is what the library did); then the benchmark's own
    model calls, from the relay, as the reader's steps."""
    steps = []
    for i, x in enumerate(exchanges):
        cid = f"{x['op']}-{i + 1}"
        steps.append({"step_id": len(steps) + 1, "timestamp": iso(x.get("t0")), "source": "agent",
                      "message": "", "tool_calls": [{"tool_call_id": cid, "function_name": f"{module['key']}.{x['op']}",
                                                     "arguments": x.get("request") or {}}],
                      "extra": {"ended_at": iso(x.get("t1"))},
                      "observation": {"results": [{"source_call_id": cid, "content": json.dumps(x.get("reply"))[:REPLY_CHARS]}]}})
    for c in calls:
        last = ((c.get("request") or {}).get("last") or [{}])[-1]
        steps.append({"step_id": len(steps) + 1, "timestamp": iso(c.get("t0")), "source": "user", "message": last.get("content") or ""})
        reply = c.get("reply") or {}
        st = {"step_id": len(steps) + 1, "timestamp": iso(c.get("t1")), "source": "agent", "model_name": c.get("model"),
              "message": reply.get("text") if c.get("status") == 200 else "(" + (c.get("error") or "failed") + ")"}
        if c.get("status") == 200 and reply.get("tool_calls"):
            st["tool_calls"] = [{"tool_call_id": f"call-{len(steps) + 1}-{k + 1}", "function_name": t.get("name") or "",
                                 "arguments": _arguments(t.get("arguments"))} for k, t in enumerate(reply["tool_calls"])]
        if reply.get("usage"):
            st["metrics"] = {"prompt_tokens": reply["usage"]["input"], "completion_tokens": reply["usage"]["output"],
                             "cached_tokens": reply["usage"]["cached"]}
            if isinstance(c.get("cost_usd"), (int, float)):
                st["metrics"]["cost_usd"] = c["cost_usd"]
        steps.append(st)
    return {"schema_version": "ATIF-v1.6", "session_id": session,
            "agent": {"name": module.get("key"), "version": "", "model_name": model},
            "steps": steps, "final_metrics": _final_metrics(calls, steps)}


def _arguments(said) -> dict:
    """A tool call's arguments as a dict; text that is no JSON object goes under ``raw``."""
    try:
        got = json.loads(said) if isinstance(said, str) else said
    except ValueError:
        got = None
    if said is None:
        return {}
    return got if isinstance(got, dict) else {"raw": said if isinstance(said, str) else json.dumps(said)}


def _control(other: dict) -> dict:
    """A control's run says so, and who wrote the control: the runs pages read
    a standard job named ``nop`` or ``oracle`` as a control only by this."""
    if other.get("_kind") != "control":
        return {}
    return {"control": {"name": other["key"], "source": other.get("source", ""), "from": other.get("from", "")}}


def _setup(other: dict) -> dict:
    """A setup's run says which one it is, the model the upstream's code was
    asked as and the one sent in its place, and whether its scores compare with
    the paper's: only the original's do; and the benchmark's own agent it ran (``agent``), when it has them."""
    if other.get("_kind") != "upstream":
        return {}
    if "_recorded_setup" in other:
        return {"setup": other["_recorded_setup"]} if other["_recorded_setup"] else {}
    return {"setup": {"name": other["key"], **({"agent": other["agent"]} if other.get("agent") else {}),
                      "answerer": other.get("answerer", "pipeline"), "label": other.get("label", "Benchmark pipeline"),
                      "asked": other.get("asked", ""), "sent": other.get("sent", ""),
                      "comparable_with_paper": bool(other.get("comparable"))}}


def agent_name(other: dict) -> str:
    """Who ran, as a job's records name it: a benchmark's own agent by its key, else the other side's key."""
    return other.get("agent") or other["key"]


def _version(bench: dict) -> dict:
    """Record the explicit benchmark release or source pin, never an inferred current default."""
    v = definitions.version_identity(bench)
    return {"benchmark_version": v, "benchmark_ref": bench["_ref"]} if v else {}


def _write(path: str, text: str) -> None:
    """A trial file written whole (``ondisk.write_whole``) as a new regular file: whatever is at the path -
    a link the agent planted in a folder it could write, above all - is
    replaced, never written through (verifier/score.json -> ~/.bashrc)."""
    if os.path.isdir(path) and not os.path.islink(path):
        shutil.rmtree(path)                      # a rename replaces anything else, never a folder
    ondisk.write_whole(path, text, mode=0o644)


def mean_score(results: List[dict]):
    """The trials' mean score as the pages read it (parse.Job.mean_score): a
    trial scored over several parts weighs as many. None when none was scored."""
    scored = []
    for r in results:
        v = r.get("verifier_result") or {}
        s = (v.get("rewards") or {}).get("score")
        if isinstance(s, (int, float)) and not isinstance(s, bool):
            scored.append((s, (v.get("parts") or {}).get("n") or 1))
    return sum(s * n for s, n in scored) / sum(n for _, n in scored) if scored else None


def _ns(stamp) -> Optional[int]:
    """A time as the trace's nanoseconds: a clock's seconds, or a step's ISO time."""
    try:
        if isinstance(stamp, str):
            stamp = datetime.fromisoformat(stamp).timestamp()
        return int(stamp * 1e9) if stamp else None
    except (TypeError, ValueError, OverflowError, OSError):
        return None


def _span(span_id: str, name: str, kind: str, source: str, start: int, end: Optional[int], **fields) -> dict:
    """One span. No end: a moment when it says so (``measured``), else a call seen to start and never to end."""
    moment = fields.pop("moment", False)
    span = {"span_id": span_id, "name": name, "kind": kind, "start_ns": start, "source": source,
            "timing_quality": "measured" if end is not None or moment else "unknown", "attributes": {}, "children": [], **fields}
    if end is not None:
        span["end_ns"], span["duration_ns"] = end, end - start
    return span


def _call_span(n: int, c: dict) -> Optional[dict]:
    """A model call, as the relay timed it."""
    start, end = _ns(c.get("t0")), _ns(c.get("t1"))
    if start is None:
        return None
    reply = c.get("reply") or {}
    usage = reply.get("usage") or {}
    tokens = {name: usage[k] for k, name in (("input", "input_tokens"), ("output", "output_tokens"), ("cached", "cache_read_tokens"),
                                             ("cache_write", "cache_write_tokens"), ("reasoning", "reasoning_tokens")) if usage.get(k)}
    attributes = {k: c[k] for k in ("model", "model_asked", "path", "status", "error", "cost_usd", "cost_from", "request_id", *relay.TIMED)
                  if c.get(k) not in (None, "")}
    attributes.update({"reply_id": reply["id"]} if reply.get("id") else {},
                      **{f"server_{k}": v for k, v in (reply.get("timing") or {}).items()})
    named = [str(x.get("name")) for x in reply.get("tool_calls") or [] if isinstance(x, dict) and x.get("name")]
    if named:
        attributes["tool_calls"] = ", ".join(named)
    last = ((c.get("request") or {}).get("last") or [{}])[-1]
    content = {"input": _text(last.get("content")) if isinstance(last, dict) else "", "output": _text(reply.get("text"))}
    if str(c.get("path") or "").split("?", 1)[0].rstrip("/").endswith("models"):
        # the agent asking which models there are: no model answers it, and it is not LLM time
        return _span(f"llm-{n}", "list models", "model_list", "relay", start, end, attributes=attributes)
    return _span(f"llm-{n}", "Model call", "llm_request", "relay", start, end, tokens=tokens, content=content, attributes=attributes)


def _tool_words(name: str, servers=()) -> tuple:
    """``(server, tool)`` of a tool call, the tool in words: an MCP tool in any agent's spelling
    (``mcp.airline.get_details``, ``airline_get_details``) reads the same, its server apart."""
    server, tool = traj.mcp_tool(name, servers) or ("", name.rsplit("__", 1)[-1])
    return server, tool.replace("_", " ")


def _name_calls(spans: List[dict], steps: List[dict], servers=()) -> None:
    """Each model call by what it produced: the tools it asked for, each once with how many times,
    the agent's reply (its text is a message the agent sent), or other (an answer the agent kept
    to itself, a session's title say). Its model too, when the run asked more than one."""
    said = [_text(st.get("message")) for st in steps if st.get("source") == "agent" and st.get("message")]
    calls = [s for s in spans if s["kind"] == "llm_request"]
    several = len({s["attributes"].get("model") for s in calls}) > 1
    for s in calls:
        tools = [_tool_words(t, servers)[1] for t in (s["attributes"].get("tool_calls") or "").split(", ") if t]
        text = (s.get("content") or {}).get("output") or ""
        what = (", ".join(t + (f" ×{tools.count(t)}" if tools.count(t) > 1 else "") for t in dict.fromkeys(tools)) or
                ("reply" if text.strip() and any(text.strip()[:80] in m for m in said) else "other"))
        model = s["attributes"].get("model")
        s["name"] = f"Model call: {what}" + (f" · {model}" if several and model else "")


def _step_spans(n: int, st: dict, source: str, servers=()) -> List[dict]:
    """What a trajectory step adds to the relay's calls: its tool call, or what the agent said at that moment."""
    at = _ns(st.get("timestamp"))
    if at is None:
        return []
    extra = st.get("extra") or {}
    if st.get("tool_calls"):
        call = st["tool_calls"][0]
        said = ((st.get("observation") or {}).get("results") or [{}])[0].get("content")
        name = str(call.get("function_name") or "tool")
        server, tool = _tool_words(name, servers) if traj.mcp_tool(name, servers) else ("", "")
        return [_span(f"tool-{n}", name, "tool", source, _ns(extra.get("running_at")) or at, _ns(extra.get("ended_at")),
                      content={"arguments": call.get("arguments"), "result": said},
                      attributes={"tool_name": f"{server}: {tool}" if server else traj.short_title(name), "title": name, **{k: extra[k] for k in ("kind", "status") if extra.get(k)}})]
    spans = []
    if st.get("reasoning_content"):
        spans.append(_span(f"reasoning-{n}", "reasoning", "reasoning", source, at, None, moment=True, content={"reasoning": st["reasoning_content"]}))
    if st.get("message"):
        kind = "system" if st.get("source") == "system" else "output"
        # the agent's message out, not its model's: those are the calls before it; a system
        # message (Codex's warnings) by its first line
        label = "agent reply" if kind == "output" else (_text(st["message"]).strip().splitlines() or [kind])[0][:120]
        spans.append(_span(f"{kind}-{n}", label, kind, source, at, None, moment=True, content={"output": st["message"]}))
    return spans


def trace_from_run(trajectory: dict, calls: List[dict], other: dict, produce: tuple,
                   simulator_calls: List[dict] = ()) -> Optional[dict]:
    """``agent/trace.json``: the agent's window as one session, its turns in it
    (an agent's only: a Module's and a setup's user steps are the benchmark's
    own model calls), each holding the model calls and tool calls that began in
    it, and between them the simulated user's calls: the time the agent waited
    for its next message. Nothing recorded, no trace: a control has none to show."""
    agent = other.get("_kind") == "agent"
    source = "acp" if agent else "driver"
    steps = trajectory.get("steps") or []
    spans = [s for s in (_call_span(i + 1, c) for i, c in enumerate(calls)) if s is not None]
    servers = (trajectory.get("extra") or {}).get("mcp_servers") or ()
    _name_calls(spans, steps, servers)
    turns = []
    for i, st in enumerate(steps):
        if agent and st.get("source") == "user":
            at = _ns(st.get("timestamp"))
            if at is not None:
                turns.append(_span(f"turn-{len(turns) + 1}", f"turn {len(turns) + 1}", "user_message", source, at, None, moment=True,
                                   content={"input": st.get("message")}))
        elif agent or (st.get("tool_calls") and not st.get("model_name")):
            spans.extend(_step_spans(i + 1, st, source, servers))
    if not spans and not turns:
        return None
    # its tokens are the benchmark's, not the agent's: the breakdown would add them to the agent's
    waits = [_span(f"user-{i + 1}", "simulated user", "simulated_user", "relay", start, _ns(c.get("t1")),
                   attributes={k: c[k] for k in ("model", "status", "error") if c.get(k) not in (None, "")})
             for i, c in enumerate(simulator_calls) if (start := _ns(c.get("t0"))) is not None]
    ends = lambda rows: [s["end_ns"] if "end_ns" in s else s["start_ns"] for s in rows]
    first = min(s["start_ns"] for s in spans + turns + waits)
    begin, finish = produce if produce else (None, None)
    begin = min(_ns(begin) or first, first)
    finish = max([_ns(finish) or 0] + ends(spans + turns + waits))
    session = _span("session", str(other.get("label") or other.get("key") or "Execution"), "session", "nullius", begin, finish)
    for span in sorted(spans, key=lambda s: s["start_ns"]):
        holder = next((t for t in reversed(turns) if t["start_ns"] <= span["start_ns"]), session)
        span["parent_span_id"] = holder["span_id"]
        holder["children"].append(span)
    for turn in turns:
        turn["parent_span_id"] = "session"
        if turn["children"]:
            end = max(ends(turn["children"]))
            turn.update(end_ns=end, duration_ns=end - turn["start_ns"])
    for wait in waits:
        wait["parent_span_id"] = "session"
    session["children"] = sorted(session["children"] + turns + waits, key=lambda s: s["start_ns"])
    return {"schema_version": otel.SCHEMA, "producer": "app/nullius/standard/runner/job.py", "trial_name": trajectory.get("session_id") or "",
            "session_id": trajectory.get("session_id") or "", "agent": trajectory.get("agent") or {}, **_setup(other),
            "clock": {"source": "this machine's clock, as the relay and the ACP client saw each call",
                      "note": "wall_ns is the execution window; a tool call's time is what its caller reported"},
            "spans": [session], "totals": breakdown([session], finish - begin).as_totals()}


def _jsonl(path: str) -> List[dict]:
    with open(path, errors="replace") as f:
        return [json.loads(line) for line in f if line.strip()]


def trial_dirs(root: str) -> List[str]:
    """The trials under a job, or under a folder of jobs. Two levels, no deeper: a trial holds its agent's own files."""
    jobs = [root] if os.path.isfile(os.path.join(root, "config.json")) else [e.path for e in os.scandir(root) if e.is_dir(follow_symlinks=False)]
    return sorted(e.path for j in jobs for e in os.scandir(j) if e.is_dir(follow_symlinks=False) and os.path.isfile(os.path.join(e.path, "result.json")))


def backfill_trace(trial_dir: str, write: bool = False) -> str:
    """Give a standard trial written before traces its ``agent/trace.json``, from
    the files it kept. Says which: ``full`` (it kept its ACP events: tool calls
    with their times), ``partial`` (none kept: the relay's model calls, and any
    tool call at its start, with no duration), ``empty`` (nothing recorded),
    ``control``, ``has_trace`` (never replaced: a capture cannot be taken again),
    or ``not_standard``."""
    with open(os.path.join(trial_dir, "result.json")) as f:
        res = json.load(f)
    if "standard" not in res:
        return "not_standard"
    agent_dir = os.path.join(trial_dir, "agent")
    target = os.path.join(agent_dir, "trace.json")
    if os.path.lexists(target):
        return "has_trace"
    if "control" in res["standard"]:
        return "control"
    with open(os.path.join(os.path.dirname(trial_dir), "config.json")) as f:
        kind = (json.load(f).get("standard") or {}).get("kind")
    info = res.get("agent_info") or {}
    other = {"key": info.get("name"), "_kind": kind, "upstream": {"version": info.get("version")}}
    recorded = res["standard"].get("setup") or {}
    other["_recorded_setup"] = recorded
    if recorded:
        other.update(key=recorded.get("name") or other["key"], label=recorded.get("label"))
    calls_at = os.path.join(agent_dir, "calls.jsonl")
    calls = _jsonl(calls_at) if os.path.isfile(calls_at) else []
    simulated_at = os.path.join(agent_dir, "simulator-calls.jsonl")
    simulated = _jsonl(simulated_at) if os.path.isfile(simulated_at) else []
    session = f"{res['standard'].get('job') or ''}/{res['standard'].get('unit') or ''}"
    events_at, kept_at = os.path.join(agent_dir, "acp.jsonl"), os.path.join(agent_dir, "trajectory.json")
    full = kind == "agent" and os.path.isfile(events_at)
    if full:
        trajectory = trajectory_from_events(_jsonl(events_at), calls, other, (info.get("model_info") or {}).get("name") or "", session)
    elif os.path.isfile(kept_at):
        with open(kept_at) as f:
            trajectory = json.load(f)
    else:
        trajectory = {"session_id": session}
    if full and os.path.isfile(kept_at):         # the servers the run gave the agent, kept beside its events
        try:
            with open(kept_at) as f:
                kept = json.load(f)
        except (OSError, ValueError):
            kept = None
        servers = ((kept.get("extra") or {}).get("mcp_servers")) if isinstance(kept, dict) and isinstance(kept.get("extra"), dict) else None
        if servers:
            trajectory["extra"] = dict(trajectory.get("extra") or {}, mcp_servers=servers)
    window = res.get("agent_execution") or {}
    clock = lambda name: datetime.fromisoformat(window[name]).timestamp() if window.get(name) else None
    timeline = trace_from_run(trajectory, calls, other, (clock("started_at"), clock("finished_at")), simulated)
    if timeline is None:
        return "empty"
    if write:
        fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), 0o644)
        with os.fdopen(fd, "w") as f:
            json.dump(timeline, f, indent=1)
    return "full" if full else "partial"


def _named(name: str) -> str:
    """A serving provider's name as its slug reads: lowercased, its words joined by dashes (``DeepInfra`` reads
    ``deepinfra``) and nothing else folded: ``Prov/A`` is not ``prov-a``, and a provider whose name differs from its
    slug otherwise (``Google`` serving ``google-vertex``) reads as another."""
    return re.sub(r"\s+", "-", name.strip().lower())


def served(calls: List[dict], serving: Optional[Dict[str, List[str]]] = None) -> Optional[dict]:
    """Who served a unit's answered calls (each record's ``reply.served_by``): the calls by serving provider and
    those that named none; and, for each model the run pinned (``serving``), whether the pin held - true when
    every answered call sent as that model names a provider that reads as one of its pinned slugs (``_named``,
    a slug's first part), ``unknown`` when one names none or another name, None when it has no answered call.
    A slug's endpoint variant (``/fp8``) is not in a reply's name: ``held`` says which provider answered, and
    cannot tell one of its endpoints from another. None for a unit with no answered call in a run with no pin."""
    answered = [c for c in calls if c.get("status") == 200 and not (c.get("reply") or {}).get("error")]
    by: Dict[str, int] = {}
    unnamed = 0
    for c in answered:
        name = (c.get("reply") or {}).get("served_by")
        if isinstance(name, str) and name:
            by[name] = by.get(name, 0) + 1
        else:
            unnamed += 1
    if not answered and not serving:
        return None
    out = {"calls": dict(sorted(by.items())), "unnamed": unnamed}
    if serving:
        held = {}
        for m, slugs in sorted(serving.items()):
            mine = [c for c in answered if c.get("model") == m]
            pinned = {str(s).split("/")[0].lower() for s in slugs}
            held[m] = None if not mine else True if all(
                _named(str((c.get("reply") or {}).get("served_by") or "")) in pinned for c in mine) else "unknown"
        out["held"] = held
    return out


def served_total(results: List[dict], also: Optional[dict] = None) -> Optional[dict]:
    """The job's ``served``: its trials' added up with ``also`` (the benchmark's own relay's, :func:`served`), a
    pin held where it held in every one that called its model."""
    parts = [p for p in [(r.get("standard") or {}).get("served") for r in results] + [also] if p]
    if not parts:
        return None
    calls: Dict[str, int] = {}
    for p in parts:
        for name, n in (p.get("calls") or {}).items():
            calls[name] = calls.get(name, 0) + n
    out = {"calls": dict(sorted(calls.items())), "unnamed": sum(p.get("unnamed") or 0 for p in parts)}
    models = sorted({m for p in parts for m in (p.get("held") or {})})
    if models:
        out["held"] = {}
        for m in models:
            said = [p["held"][m] for p in parts if (p.get("held") or {}).get(m) is not None]
            out["held"][m] = None if not said else True if all(v is True for v in said) else "unknown"
    return out


def reward(score: dict) -> float:
    """A score reply's reward as its trial records it, none as 0; one that is not a number raises."""
    return float(score.get("reward") or 0.0)


def write_trial(trial_dir: str, *, job: str, bench: dict, other: dict, model: str, unit: str, t0: float, t1: float,
                produce: tuple, score: Optional[dict], exception: Optional[tuple], calls: List[dict],
                trajectory: Optional[dict], extra_logs: Optional[dict] = None, environment: str = "",
                image: str = "", setup_end: Optional[float] = None, agent_ready: Optional[float] = None,
                agent_unready: Optional[float] = None, checking: tuple = (None, None),
                serving: Optional[Dict[str, List[str]]] = None, role_calls: Optional[Dict[str, List[dict]]] = None,
                role_models: Optional[Dict[str, Optional[str]]] = None, retries: int = 0, retryable: bool = True, cut: Optional[str] = None,
                network: Optional[dict] = None) -> dict:
    """Write one unit's trial and return its result. ``role_calls``: by role
    (``relay.ROLES``), the unit's calls on that role's route of its relay: its
    judge's, its simulated user's; ``role_models``, the model the run gave
    each. ``standard.roles`` says what the answered
    calls of each came to, and of its agent's (:func:`by_role`). ``serving``:
    the run's pin of serving providers by model; ``standard.served`` says who
    served the unit's calls on every route and
    whether the pin held (:func:`served`). ``environment``: the
    benchmark's environment the unit asked for (none: the base image), and
    ``image``, the one it ran in on the container backend - names only.
    ``setup_end``: when the unit's environment was ready and the agent began
    (its setup, relay and container from ``t0``); ``agent_ready``: when the
    agent, started and in its session, was first asked - its setup from
    ``setup_end``, its run from there; ``agent_unready``: when its start ended
    with no session (it never answered, it exited) - its setup ends there and
    it has no run, as Harbor writes a failed agent setup; ``checking``: the check's
    start and end (its own step in the container, then the driver's score).
    ``retryable``: False for an exception a further try meets again
    whatever its name (``retries``), which its record then says. ``cut``:
    what cut the agent's work short before the unit was scored, for a
    benchmark that scores that cut (``time``, ``calls`` or ``end``), which
    its record says as ``standard.cut``; a unit no limit cut has none.
    ``network``: the run's network tier and the grants of this unit it narrowed
    (``run.Run.narrowed``), which its record says as ``standard.network``; a run with no tier has none."""
    os.makedirs(os.path.join(trial_dir, "agent"), exist_ok=True)
    os.makedirs(os.path.join(trial_dir, "verifier"), exist_ok=True)
    if produce and produce[0] and agent_ready:   # its run starts once it is set up: the trace's window too
        produce = (agent_ready, produce[1])
    elif agent_unready:                          # it never got a session: no run to time
        produce = (None, None)
    tot = _usage_total(calls)
    every = calls + [c for role in relay.ROLES for c in (role_calls or {}).get(role) or []]
    # the pages read a task's name after its last slash: a unit's own slashes
    # (a unit id like "set/12") would leave only its last part
    res = {"task_name": f"{bench['key']}/{unit.replace('/', '-')}","trial_name": os.path.basename(trial_dir), "source": bench["key"],
           "started_at": iso(t0), "finished_at": iso(t1),
           "agent_info": {"name": agent_name(other), "version": str((other.get("upstream") or {}).get("version") or ""),
                          "model_info": {"name": model}},
           "environment_setup": {"started_at": iso(t0), "finished_at": iso(setup_end)} if setup_end else None,
           "agent_setup": {"started_at": iso(setup_end), "finished_at": iso(agent_ready or agent_unready)}
                          if setup_end and (agent_ready or agent_unready) else None,
           "agent_execution": {"started_at": iso(produce[0]), "finished_at": iso(produce[1])} if produce and produce[0] else None,
           "verifier": {"started_at": iso(checking[0]), "finished_at": iso(checking[1])} if checking and checking[0] and checking[1] else None,
           "agent_result": {"n_input_tokens": tot["input"], "n_output_tokens": tot["output"], "n_cache_tokens": tot["cached"],
                            "cost_usd": tot["cost"], "cost_from": tot["cost_from"], "n_model_calls": tot["n_calls"],
                            **({"latency": timed} if (timed := relay.latencies(calls)) else {})},
           "standard": {"benchmark": bench["key"], "family": definitions.names.wire(bench["family"]), "needs": bench["needs"], "unit": unit,
                        "plugged": other.get("_ref") or other["key"], "job": job, **_version(bench), **_control(other), **_setup(other),
                        **({"environment": environment} if environment else {}), **({"image": image} if image else {}),
                        **({"served": who} if (who := served(every, serving)) else {}),
                        **({"roles": roles} if (roles := by_role(calls, role_calls, role_models)) else {}),
                        **({"retries": retries} if retries else {}), **({"cut": cut} if cut else {}),
                        **({"network": network} if network else {})}}
    if score is not None:
        value = reward(score)
        # a pass benchmark leaves a reward, as a verifier does; a score
        # benchmark a score and no pass or fail - the trial reads as Scored
        rewards = {"reward": value} if bench["score"]["kind"] == "pass" else {"score": value}
        res["verifier_result"] = {"rewards": rewards}
        if isinstance(score.get("group"), str) and score["group"]:
            res["verifier_result"]["group"] = score["group"]
        if score.get("stopped"):
            res["verifier_result"]["stopped"] = str(score["stopped"])
        also = score.get("complement")
        if (isinstance(also, dict) and isinstance(also.get("label"), str) and type(also.get("score")) in (int, float)
                and type(also.get("n")) is int and also["n"] > 0):
            # a second score beside the reward, never in its place (an experiment judge's): the job weighs it by its n
            res["verifier_result"]["complement"] = {"label": also["label"], "score": float(also["score"]), "n": also["n"],
                                                   **({"why": also["why"]} if isinstance(also.get("why"), str) else {})}
        parts = score.get("parts")
        if isinstance(parts, dict) and isinstance(parts.get("n"), int) and not isinstance(parts["n"], bool) and parts["n"] > 0:
            # a score over several parts (a conversation's questions): the job's mean weighs it by them
            res["verifier_result"]["parts"] = {"n": parts["n"]}
            if parts.get("by") and isinstance(parts.get("parts"), list):
                _write(os.path.join(trial_dir, "verifier", "parts.json"),
                       json.dumps({"by": parts["by"], "parts": parts["parts"]}, indent=1))
        if "reward" in rewards:
            _write(os.path.join(trial_dir, "verifier", "reward.txt"), str(value) + "\n")
        _write(os.path.join(trial_dir, "verifier", "score.json"),
               json.dumps(dict({k: v for k, v in score.items() if k != "parts"}, says=bench["score"]["says"]), indent=1))
    if exception:
        res["exception_info"] = {"exception_type": exception[0], "exception_message": exception[1][:2000],
                                 **({} if retryable else {"retryable": False})}
    _write(os.path.join(trial_dir, "agent", "calls.jsonl"), "".join(json.dumps(c) + "\n" for c in calls))
    simulator_calls = (role_calls or {}).get("simulator") or []
    if simulator_calls:
        _write(os.path.join(trial_dir, "agent", "simulator-calls.jsonl"), "".join(json.dumps(c) + "\n" for c in simulator_calls))
    # one line a call, whatever its error says: a provider's error can hold several
    _write(os.path.join(trial_dir, "agent", "gateway.log"),
           "".join(" ".join(f"{iso(c.get('t0'))} {c.get('model')} status {c.get('status')} {c.get('error') or ''}".splitlines()) + "\n"
                   for c in calls))
    if trajectory is not None:
        trajectory = {**trajectory, **_setup(other)}
        _write(os.path.join(trial_dir, "agent", "trajectory.json"), json.dumps(trajectory, indent=1))
        try:
            timeline = trace_from_run(trajectory, calls, other, produce, simulator_calls)
            if timeline is not None:
                _write(os.path.join(trial_dir, "agent", "trace.json"), json.dumps(timeline, indent=1))
        except Exception as e:
            try:
                _write(os.path.join(trial_dir, "agent", "trace.error.txt"), type(e).__name__ + "\n")
            except OSError:
                pass
    for name, text in (extra_logs or {}).items():
        _write(os.path.join(trial_dir, "agent", name), text)
    _write(os.path.join(trial_dir, "result.json"), json.dumps(res, indent=1))
    return res


def job_uuid(job_dir: str, *, benchmark: str, plugged: str, model: str, dataset: str) -> Optional[str]:
    """The identity a job already in ``job_dir`` keeps when the run is the same job: its
    ``config.json`` names the same benchmark, plugged agent or Module, model and dataset.
    The uid it is read under (``nullius.runs.uid``): its declared ``standard.uuid`` when that
    is a UUID, else the derived one, so what was recorded against it still finds it. None
    otherwise: another job under the same name is a job of its own."""
    from nullius.runs import uid as job_uid
    try:
        with open(os.path.join(job_dir, "config.json"), encoding="utf-8") as f:
            old = json.load(f)
    except (OSError, ValueError):
        return None
    if not isinstance(old, dict):
        return None
    std = old.get("standard") if isinstance(old.get("standard"), dict) else {}
    agents = [a for a in old.get("agents") or [] if isinstance(a, dict)]
    datasets = [d for d in old.get("datasets") or [] if isinstance(d, dict)]
    if (std.get("benchmark"), std.get("plugged"), (agents[0] if agents else {}).get("model_name"),
            (datasets[0] if datasets else {}).get("name")) != (benchmark, plugged, model, dataset):
        return None
    try:
        with open(os.path.join(job_dir, "result.json"), encoding="utf-8") as f:
            res = json.load(f)
    except (OSError, ValueError):
        res = {}
    return job_uid.of(job_dir, old, res if isinstance(res, dict) else {})[0] or None


def write_config(job_dir: str, *, job: str, bench: dict, other: dict, model: str, provider: str, dataset: str, units: List[str],
                 concurrency: int, granted: bool, judge: str = "", backend: str = "local", image: str = "", boat_size: str = "",
                 options: Optional[dict] = None, launch: str = "", suite: Optional[dict] = None, shard: Optional[dict] = None, repeat: int = 1,
                 retries: int = 0, bench_options: Optional[dict] = None,
                 simulator: str = "", prices: Optional[dict] = None, units_file: Optional[dict] = None,
                 task_set: Optional[dict] = None, start_with: Optional[dict] = None,
                 constraints: Optional[dict] = None, timeouts: Optional[dict] = None, max_turns: Optional[int] = None,
                 max_calls: Optional[int] = None, served_by: Optional[Dict[str, List[str]]] = None,
                 exchanges: str = "", exchanges_max_mb: Optional[int] = None, reasoning: Optional[Dict[str, str]] = None,
                 role_providers: Optional[Dict[str, str]] = None, wheels: Optional[List[dict]] = None,
                 network: Optional[dict] = None, digests: Optional[Dict[str, str]] = None):
    """``unsandboxed`` is true for an agent on the local backend only: in a
    container (``backend``, ``image``) it is not. ``standard.options`` holds
    every option's value, the defaults included, so two runs read side by side
    say what differed. ``launch`` and ``shard``: a shard of a launch run over
    several machines (``shard``), which ``merge`` reads back. ``suite``: the
    suite run the job is a member of (``run SUITE``): its key, version, member,
    participant and model, the members unsupported for its participant, and the tasks its benchmark no longer has (``missing``) with the line the run said of them (``missing_line``). ``units_file``:
    the file a run's units were listed in (``run.units_file``), its name, its
    sha256 and its units, said only for such a run. ``task_set``: the task
    set a run's units came from (``sets.record``): its id, name, revision,
    hash and units, and what ``set import`` rebuilds the entry from, said
    only for such a run. ``start_with``: a run started on some of its plan
    (``run.Run.start_record``): how the start was named and its units, said only
    for such a run; ``units`` is then the whole plan's. ``repeat``: how
    many times each unit was run, each an attempt, said only when more than
    once; ``retries``: how many times an attempt could be tried again after a
    failure a further try might mend (``retries.retryable``), always said.
    ``judge`` and
    ``simulator``: the models that graded and that played the user, when the
    benchmark has them. ``prices``: the rows its models' costs are
    estimated from and where the user's list came from, when it has any.
    ``constraints``: what the machine allowed the run (``nullius.constraints``), when it set any.
    ``timeouts``, ``max_turns`` and ``max_calls``: the time limits by phase,
    in seconds, the most turns of a conversation and the most model calls of
    a unit's agent the run forced (``run --timeout``, ``--max-turns``,
    ``--max-calls``), when it forced any.
    ``served_by``: by model, the serving providers the run let answer it
    (``--served-by``), said only for a run that pinned them. ``reasoning``: by
    model, the reasoning the run set (``--reasoning``), said only for a run that set one.
    ``exchanges`` and ``exchanges_max_mb``: what each unit's relay kept of
    its agent's calls (``run --exchanges``) and its bound in MB, said for
    every run that gives them.
    ``role_providers``: by role, the provider its calls went to when not
    ``provider`` (``judge_provider``, ``simulator_provider``), said only then.
    ``wheels``: each wheel of its definition's folder the agent or Module was installed with, its path there and
    its sha256 (``install.local_wheels``), said only for a run that installed one.
    ``digests``: the digest of the benchmark's folder and of the participant's (``payload.digests``), as
    ``definitions``.
    ``network``: the run's network tier and, for an allowlist, its entries (``network_requirements.tier``),
    said only for a run that set one.
    ``uuid``: the job's identity, made once; a run resumed into the same
    folder keeps the one already written when it is the same job (``job_uuid``)."""
    uid = job_uuid(job_dir, benchmark=bench["key"], plugged=other.get("_ref") or other["key"], model=model,
                   dataset=f"{bench['key']}/{dataset}") or str(uuid.uuid4())
    ondisk.write_whole(os.path.join(job_dir, "config.json"), json.dumps({"job_name": job, "runner": "standard", "runner_label": "Nullius",
                   "standard": {"uuid": uid, "benchmark": bench["key"], **_version(bench), "plugged": other.get("_ref") or other["key"], "kind": definitions.names.wire(other["_kind"]), "provider": provider,
                                "needs": bench["needs"], "permissions_granted": granted,
                                "unsandboxed": granted and backend == "local", "backend": backend,
                                **({"image": image} if image else {}), **({"boat_size": boat_size} if boat_size else {}),
                                **({"judge": judge} if judge else {}),
                                **{f"{r}_provider": p for r, p in sorted((role_providers or {}).items())},
                                **({"wheels": wheels} if wheels else {}),
                                **({"definitions": digests} if digests else {}),
                                **({"network": network} if network else {}),
                                **({"simulator": simulator} if simulator else {}), **({"options": options} if options else {}), **({"benchmark_options": bench_options} if bench_options else {}), **_control(other), **_setup(other),
                                **({"launch": launch} if launch else {}), **({"suite": suite} if suite else {}), **({"shard": shard} if shard else {}),
                                **({"units_file": units_file} if units_file else {}),
                                **({"task_set": task_set} if task_set else {}),
                                **({"start_with": start_with} if start_with else {}),
                                **({"repeat": repeat} if repeat > 1 else {}), "retries": retries, **({"prices": prices} if prices else {}),
                                **({"constraints": constraints} if constraints else {}),
                                **({"timeouts": timeouts} if timeouts else {}), **({"max_turns": max_turns} if max_turns else {}),
                                **({"max_calls": max_calls} if max_calls else {}),
                                **({"served_by": dict(sorted(served_by.items()))} if served_by else {}),
                                **({"reasoning": dict(sorted(reasoning.items()))} if reasoning else {}),
                                **({"exchanges": exchanges, "exchanges_max_mb": exchanges_max_mb} if exchanges else {})},
                   "runner_items": [bench["units"]["noun"], bench["units"]["nouns"]],
                   "n_concurrent_trials": concurrency,
                   "agents": [{"name": agent_name(other), "model_name": model,
                               **({"kwargs": {"reasoning_effort": reasoning[model]}} if reasoning and model in reasoning else {})}],
                   "datasets": [{"name": f"{bench['key']}/{dataset}", "n_tasks": len(units)}]}, indent=2))


#: an error kind naming the machine or the benchmark's side rather than the agent: the live board's infra_error
_INFRA = ("Setup", "Verifier", "Api", "RateLimit", "Environment", "Docker", "Build", "Connection", "Network", "Authentication",
          "ModelNotFound")


FEED_PHASES = (("env_setup", "environment_setup"), ("agent_setup", "agent_setup"), ("agent_run", "agent_execution"), ("verify", "verifier"))


def feed_durations(res: dict) -> Optional[dict]:
    """The phases a trial recorded, in the live feed's words and in seconds, read from its result so
    the board and the trial's page say the same. A
    phase it has none of is left out; None when it recorded none."""
    out = {}
    for phase, key in FEED_PHASES:
        window = res.get(key) or {}
        if window.get("started_at") and window.get("finished_at"):
            out[phase] = round((datetime.fromisoformat(window["finished_at"]) - datetime.fromisoformat(window["started_at"])).total_seconds(), 3)
    return out or None


def feed_outcome(kind: str, score: Optional[dict], exception: Optional[tuple]) -> dict:
    """A unit's end in the live feed's words (``nullius.runs.live``): its
    outcome, with the reward (a pass benchmark) or the score, and the error's
    kind as evidence. A unit the run's spending cap cut off (``ledger.ERROR``)
    is the feed's ``budget``."""
    score = score or {}
    if exception:
        k = exception[0]
        return {"outcome": "cancelled" if k == "CancelledError" else "budget" if k == ledger.ERROR else "timeout" if "Timeout" in k else "infra_error" if any(w in k for w in _INFRA) else "agent_error",
                "exc": k, "evidence": (exception[1] or k)[:200]}
    if kind == "pass":
        reward = score.get("reward")
        return {"outcome": "resolved" if reward == 1.0 else "unresolved", "reward": reward, "evidence": f"reward {reward}"}
    value = score.get("score", score.get("reward"))
    return {"outcome": "scored", "score": value, "evidence": f"score {value}"}


def pass_hat(results: List[dict]) -> Optional[dict]:
    """pass^k of a run that tried each unit several times (``repeat``), as τ-bench defines it: over
    the units, the chance that k attempts drawn from its n all passed, C(c, k) / C(n, k), averaged -
    pass^1 is the pass rate; and pass@k (``at``), the chance that one of them did, as HumanEval reads it. A unit with an attempt that ended in an error, with no verdict, is left
    out, as the upstreams leave an infrastructure error out. None for a run of one attempt each.
    The estimators are ``nullius.runs.attempts``', the ones the pages use."""
    from nullius.runs import attempts
    per: Dict[str, List[bool]] = {}
    broken = set()
    for r in results:
        u = (r.get("standard") or {}).get("unit")
        rewards = (r.get("verifier_result") or {}).get("rewards") or {}
        if u is None:
            continue
        if r.get("exception_info") or "reward" not in rewards:
            broken.add(u)
            continue
        per.setdefault(u, []).append(rewards["reward"] == 1.0)
    got = attempts.estimate(v for u, v in per.items() if u not in broken)
    if got is None:
        return None
    return {"units": got["units"], "attempts": got["attempts"],
            **{str(k): round(v, 4) for k, v in got["hat"].items()},
            "at": {str(k): round(v, 4) for k, v in got["at"].items()}}


def score_summary(results: List[dict], repeat: Optional[int] = None) -> Optional[dict]:
    """The shared score attempt summary, from stored standard trial records."""
    from nullius.runs import attempts
    if not any("score" in ((r.get("verifier_result") or {}).get("rewards") or {}) for r in results):
        return None
    return attempts.score_summary([
        ((r.get("standard") or {}).get("unit", r.get("task_name")),
         (r.get("verifier_result") or {}).get("group"),
         None if r.get("exception_info") else ((r.get("verifier_result") or {}).get("rewards") or {}).get("score"))
        for r in results], repeat)


def n_retries(results: List[dict]) -> int:
    """The retries a job's attempts took, all together: Harbor's ``stats.n_retries``, from each trial's ``standard.retries``."""
    return sum(int((r.get("standard") or {}).get("retries") or 0) for r in results)


def write_result(job_dir: str, job: str, t0: float, t1: float, results: List[dict], planned: int, budget: Optional[dict] = None,
                 served: Optional[dict] = None, repeat: Optional[int] = None):
    """``budget``: a run with a spending cap (``run.Run.budget``): the cap,
    what was spent, whether it stopped the run, the units it cut off and
    those never begun. ``served``: who served the benchmark's own relay's
    calls (:func:`served`); the job's ``served`` adds its trials' to them."""
    errored = sum(1 for r in results if r.get("exception_info"))
    hat = pass_hat(results)
    scores = score_summary(results, repeat)
    who = served_total(results, served)
    ondisk.write_whole(os.path.join(job_dir, "result.json"), json.dumps({"id": job, "started_at": iso(t0), "finished_at": iso(t1), "n_total_trials": planned,
                   "stats": {"n_completed_trials": len(results) - errored, "n_errored_trials": errored,
                             "n_cancelled_trials": planned - len(results), "n_running_trials": 0, "n_pending_trials": 0,
                             "n_retries": n_retries(results)},
                   **({"pass_hat_k": hat} if hat else {}), **({"score_summary": scores} if scores else {}), **({"budget": budget} if budget else {}),
                   **({"served": who} if who else {})}, indent=1))
