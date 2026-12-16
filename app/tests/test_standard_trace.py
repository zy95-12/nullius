"""A standard trial's ``agent/trace.json``: the trial page's waterfall, from what
Nullius saw: the relay's model calls and the ACP tool calls, under the agent's turns."""
from __future__ import annotations

import json
import os
import shutil
import tempfile
import types
import unittest
from unittest import mock

from nullius.runs import parse
from nullius.standard.runner import job
from nullius.traces import trace, trajectory
from nullius.traces.spans import raw_spans_of

T = 1_800_000_000.0
AGENT = {"key": "codex", "_kind": "agent"}
BENCH = {"key": "b", "family": "f", "needs": [], "score": {"kind": "pass", "says": "x"}}


def ev(at, update, **fields):
    return {"t": T + at, "update": {"sessionUpdate": update, **fields}}


def call(t0, t1, **more):
    return {"t0": T + t0, "t1": T + t1, "model": "m", "status": 200, "path": "chat/completions",
            "request": {"last": [{"role": "user", "content": "go"}]},
            "reply": {"text": "ok", "tool_calls": [{"name": "bash"}],
                      "usage": {"input": 10, "output": 4, "cached": 2, "reasoning": 1}}, **more}


EVENTS = [
    ev(0, "user_message_chunk", content={"type": "text", "text": "first"}),
    ev(1, "agent_thought_chunk", content={"type": "text", "text": "hm"}),
    ev(2, "tool_call", toolCallId="a", title="bash", status="pending", kind="execute", rawInput={"command": "ls"}),
    ev(3, "tool_call_update", toolCallId="a", status="in_progress"),
    ev(8, "tool_call_update", toolCallId="a", status="completed", content=[{"type": "content", "content": {"type": "text", "text": "out"}}]),
    ev(10, "tool_call", toolCallId="b", title="never ends", status="in_progress", kind="execute"),
    ev(20, "user_message_chunk", content={"type": "text", "text": "second"}),
    ev(21, "agent_message_chunk", content={"type": "text", "text": "done"}),
]


def timeline(events=EVENTS, calls=(), other=AGENT, produce=(T, T + 30)):
    return job.trace_from_run(job.trajectory_from_events(list(events), list(calls), other, "m", "j/u"), list(calls), other, produce)


class AgentTrace(unittest.TestCase):
    def test_message_ids_keep_distinct_answers_in_distinct_steps(self):
        events = [ev(1, "agent_message_chunk", messageId="stream", content={"type": "text", "text": "lan"}),
                  ev(2, "agent_thought_chunk", messageId="thought", content={"type": "text", "text": "hm"}),
                  ev(3, "agent_message_chunk", messageId="stream", content={"type": "text", "text": "tern"}),
                  ev(4, "agent_message_chunk", messageId="final", content={"type": "text", "text": "lantern"})]
        steps = job.trajectory_from_events(events, [], AGENT, "m", "s")["steps"]
        self.assertEqual([s["message"] for s in steps], ["lantern", "lantern"])
        self.assertEqual(steps[0]["reasoning_content"], "hm")
        self.assertNotIn("reasoning_content", steps[1])
        self.assertEqual([s["timestamp"] for s in steps], [job.iso(T + 1), job.iso(T + 4)])

    def setUp(self):
        self.doc = timeline(calls=[call(0.5, 2.5), call(22, 25)])
        self.session = self.doc["spans"][0]
        self.turns = [c for c in self.session["children"] if c["kind"] == "user_message"]

    def test_the_session_is_the_agents_window_and_its_turns_hold_what_began_in_them(self):
        self.assertEqual(self.doc["schema_version"], "harbor-trace-v1")
        self.assertEqual(self.doc["totals"]["wall_ns"], 30 * 10**9)
        self.assertEqual([t["name"] for t in self.turns], ["turn 1", "turn 2"])
        self.assertEqual([c["kind"] for c in self.turns[0]["children"]], ["llm_request", "reasoning", "tool", "tool"])
        self.assertEqual([c["kind"] for c in self.turns[1]["children"]], ["output", "llm_request"])
        self.assertEqual(self.turns[1]["children"][0]["name"], "agent reply")

    def test_a_tool_runs_from_when_it_began_not_when_it_was_announced(self):
        tool = self.turns[0]["children"][2]
        self.assertEqual(tool["attributes"]["tool_name"], "bash")
        self.assertEqual(tool["duration_ns"], 5 * 10**9)
        self.assertEqual(tool["timing_quality"], "measured")
        self.assertEqual(tool["content"], {"arguments": {"command": "ls"}, "result": "out"})
        tool = self.turns[0]["children"][3]                                    # never seen to end
        self.assertNotIn("end_ns", tool)
        self.assertEqual(tool["timing_quality"], "unknown")

    def test_a_model_call_keeps_the_relays_clock_and_tokens(self):
        llm = self.turns[0]["children"][0]
        self.assertEqual((llm["source"], trace.parse(self.doc).rows[2].span.label), ("relay", "Model call: bash"))
        self.assertEqual(llm["duration_ns"], 2 * 10**9)
        self.assertEqual(llm["tokens"], {"input_tokens": 10, "output_tokens": 4, "cache_read_tokens": 2, "reasoning_tokens": 1})
        self.assertEqual(llm["attributes"]["tool_calls"], "bash")

    def test_a_model_call_is_named_by_what_it_produced(self):
        def llm(text="", tools="", model="m"):
            return {"kind": "llm_request", "content": {"output": text}, "attributes": {"model": model, **({"tool_calls": tools} if tools else {})}}
        spans = [llm(tools="airline__get_reservation_details"), llm("May I have your user ID?"), llm("Flight upgrade")]
        job._name_calls(spans, [{"source": "agent", "message": "May I have your user ID? Thanks."}, {"source": "user", "message": "Flight upgrade"}])
        self.assertEqual([s["name"] for s in spans], ["Model call: get reservation details", "Model call: reply", "Model call: other"])
        two = [llm("a"), llm("b", model="n")]
        job._name_calls(two, [])
        self.assertEqual([s["name"] for s in two], ["Model call: other · m", "Model call: other · n"])
        # an MCP tool reads the same in every agent's spelling, once with how many times
        spelled = [llm(tools="airline_search_direct_flight, airline_search_direct_flight"), llm(tools="mcp.airline.get_user_details")]
        job._name_calls(spelled, [], ["airline"])
        self.assertEqual([s["name"] for s in spelled], ["Model call: search direct flight ×2", "Model call: get user details"])
        tools = [job._step_spans(1, {"timestamp": "2026-01-01T00:00:00Z", "tool_calls": [{"function_name": name}]}, "acp", ["airline"])[0]
                 for name in ("airline_get_user_details", "mcp.airline.get_user_details", "bash")]
        self.assertEqual([t["attributes"]["tool_name"] for t in tools], ["airline: get user details"] * 2 + ["bash"])
        warned = job._step_spans(1, {"timestamp": "2026-01-01T00:00:00Z", "source": "system", "message": "warning: no metadata\nmore"}, "acp")
        self.assertEqual((warned[0]["name"], warned[0]["kind"]), ("warning: no metadata", "system"))

    def test_the_reader_draws_it_and_the_totals_add_up(self):
        parsed = trace.parse(self.doc)
        self.assertTrue(parsed.has_spans)
        self.assertEqual(parsed.totals.wall_ns, 30 * 10**9)
        self.assertEqual(parsed.totals.tool_ns, 5 * 10**9)
        self.assertEqual(parsed.totals.llm_ns, 5 * 10**9)

    def test_a_failed_call_says_so_and_a_run_that_never_began_has_no_window(self):
        doc = timeline(events=[], calls=[{"t0": T, "t1": T + 1, "model": "m", "status": 429, "error": "rate limited"}], produce=(None, None))
        llm = doc["spans"][0]["children"][0]
        self.assertEqual((llm["attributes"]["status"], llm["attributes"]["error"]), (429, "rate limited"))
        self.assertEqual(doc["totals"]["wall_ns"], 10**9)


    def test_asking_for_the_model_list_is_not_an_llm_call(self):
        doc = timeline(calls=[{"t0": T, "t1": T + 1, "path": "/models", "status": 200, "reply": {}}, call(0.5, 2.5)])
        listing = next(s for s in raw_spans_of(doc["spans"]) if s["span_id"] == "llm-1")
        self.assertEqual((listing["name"], listing["kind"]), ("list models", "model_list"))
        self.assertEqual(trace.parse(doc).totals.llm_ns, 2 * 10**9)

    def test_the_simulated_users_calls_sit_between_turns_as_the_agent_waiting(self):
        traj = job.trajectory_from_events(list(EVENTS), [call(0.5, 2.5)], AGENT, "m", "j/u")
        doc = job.trace_from_run(traj, [call(0.5, 2.5)], AGENT, (T, T + 30), [call(12, 19, model="sim")])
        user = next(c for c in doc["spans"][0]["children"] if c["kind"] == "simulated_user")
        self.assertEqual((user["parent_span_id"], user["duration_ns"], user["attributes"]["model"]), ("session", 7 * 10**9, "sim"))
        self.assertNotIn("tokens", user)                                       # the benchmark's, never the agent's
        parsed = trace.parse(doc)
        self.assertEqual(parsed.totals.idle_ns, 7 * 10**9)
        self.assertEqual(parsed.totals.llm_ns, 2 * 10**9)


class OtherTrace(unittest.TestCase):
    def test_a_modules_requests_are_tools_and_its_model_calls_are_not_turns(self):
        other = {"key": "mem0", "_kind": "module"}
        calls = [call(2, 3)]
        traj = job.trajectory_from_exchanges([{"op": "recall", "request": {"q": 1}, "reply": {"memory": "x"}, "t0": T, "t1": T + 4}],
                                             calls, other, "m", "j/u")
        spans = job.trace_from_run(traj, calls, other, (T, T + 5))["spans"][0]["children"]
        self.assertEqual([s["kind"] for s in spans], ["tool", "llm_request"])
        self.assertEqual(spans[0]["attributes"]["tool_name"], "mem0.recall")
        self.assertEqual(spans[0]["duration_ns"], 4 * 10**9)

    def test_model_only_evidence_keeps_its_identity_for_trace_and_both_judges(self):
        from nullius.judge import state
        other = {"key": "original", "_kind": "upstream", "answerer": "model", "label": "Model only"}
        calls = [call(1, 2, reply={"text": "42", "usage": {"input": 10, "output": 1, "cached": 0}})]
        traj = job.trajectory_from_exchanges([], calls, other, "m", "j/u")
        with tempfile.TemporaryDirectory() as root:
            trial = os.path.join(root, "u")
            job.write_trial(trial, job="j", bench=BENCH, other=other, model="m", unit="u", t0=T, t1=T + 3,
                            produce=(T, T + 2), score={"reward": 1.0}, exception=None, calls=calls, trajectory=traj)
            with open(os.path.join(trial, "agent", "trace.json")) as f:
                doc = json.load(f)
            self.assertEqual(doc["setup"]["answerer"], "model")
            self.assertEqual(doc["spans"][0]["name"], "Model only")
            self.assertEqual([x["kind"] for x in doc["spans"][0]["children"]], ["llm_request"])
            parsed = trajectory.load(os.path.join(trial, "agent", "trajectory.json"))
            self.assertEqual(parsed.last_agent_message, "42")
            for kind in ("trial", "failure", "final", "pair"):
                text, cut = state.build(kind, parsed, other=parsed)
                self.assertIn("Model only (model)", text)
                self.assertIn("42", text)
                self.assertFalse(cut)
            # Rebuilding only the missing trace must use recorded identity too.
            with open(os.path.join(root, "config.json"), "w") as f:
                json.dump({"standard": {"kind": "upstream"}}, f)
            os.unlink(os.path.join(trial, "agent", "trace.json"))
            job.backfill_trace(trial, write=True)
            with open(os.path.join(trial, "agent", "trace.json")) as f:
                self.assertEqual(json.load(f)["setup"]["answerer"], "model")

    def test_nothing_recorded_is_no_trace(self):
        self.assertIsNone(timeline(events=[]))

    def test_a_trajectory_says_the_reasoning_tokens_its_calls_counted_and_none_when_they_counted_none(self):
        quiet = call(3, 4, reply={"usage": {"input": 10, "output": 4, "cached": 2, "reasoning": 0}})
        for written in (lambda calls: job.trajectory_from_events(list(EVENTS), calls, AGENT, "m", "j/u"),
                        lambda calls: job.trajectory_from_exchanges([], calls, {"key": "mem0"}, "m", "j/u")):
            for calls, said in (([call(1, 2), call(3, 4)], 2), ([quiet], None)):
                with tempfile.NamedTemporaryFile("w", suffix=".json", dir=os.environ.get("TMPDIR")) as f:
                    json.dump(written(calls), f)
                    f.flush()
                    self.assertEqual(trajectory.load(f.name).total_reasoning_tokens, said)


class Written(unittest.TestCase):
    def write(self, other, trajectory):
        d = tempfile.mkdtemp(dir=os.environ.get("TMPDIR"))
        job.write_trial(d, job="j", bench=BENCH, other=other, model="m", unit="u", t0=T, t1=T + 40, produce=(T, T + 30),
                        score={"reward": 1.0}, exception=None, calls=[call(1, 2)] if trajectory else [], trajectory=trajectory)
        return os.path.join(d, "agent", "trace.json")

    def test_a_trial_writes_its_trace_beside_its_trajectory(self):
        path = self.write(AGENT, job.trajectory_from_events(list(EVENTS), [call(1, 2)], AGENT, "m", "j/u"))
        with open(path) as f:
            self.assertEqual(json.load(f)["spans"][0]["name"], "codex")
        self.assertTrue(trace.load(path).has_spans)

    def test_a_call_its_cap_refused_was_never_sent_and_is_no_model_call(self):
        d = tempfile.mkdtemp(dir=os.environ.get("TMPDIR"))
        refused = {"t0": T + 3, "t1": T + 3, "model": "m", "status": 402, "refused": "unit", "path": "chat/completions", "request": {},
                   "error": "this unit's spending cap"}
        failed = call(4, 5, status=500, reply=None)                                # sent, and the provider failed: a call all the same
        res = job.write_trial(d, job="j", bench=BENCH, other=AGENT, model="m", unit="u", t0=T, t1=T + 40, produce=(T, T + 30), score=None,
                              exception=("UnitSpendingCapError", "its own spending cap"), calls=[call(1, 2), refused, failed], trajectory=None)
        self.assertEqual((res["agent_result"]["n_model_calls"], res["agent_result"]["n_input_tokens"]), (2, 10))

    def test_a_trial_records_how_fast_its_model_answered_and_its_reader_and_its_trace_say_it(self):
        calls = [call(1, 2, ttft=0.4, tpot=0.02, request_id="req-1"), call(3, 4, ttft=0.8, tpot=0.04, stall=0.3, pieces=7),
                 call(5, 6, ttft=None, tpot=None)]
        calls[0]["reply"].update(id="chatcmpl-1", timing={"queue": 0.001})
        res, doc = self.trial(EVENTS, calls)
        want = {"ttft": {"n": 2, "mean": 0.6, "p50": 0.6, "p99": 0.796}, "tpot": {"n": 2, "mean": 0.03, "p50": 0.03, "p99": 0.0398},
                "stall": {"n": 1, "mean": 0.3, "p50": 0.3, "p99": 0.3}, "duration": {"n": 3, "mean": 1.0, "p50": 1.0, "p99": 1.0},
                "unmeasured": 1}
        self.assertEqual(res["agent_result"]["latency"], want)
        self.assertEqual(parse.parse_trial("j", self.at).latency, want)
        with open(os.path.join(self.at, "result.json")) as f:                 # a result holding what is no time: that measure is not read
            odd = json.load(f)
        odd["agent_result"]["latency"].update(ttft=dict(want["ttft"], mean=float("nan")), tpot=dict(want["tpot"], p99=float("inf")),
                                              stall=dict(want["stall"], p50=-1))
        with open(os.path.join(self.at, "result.json"), "w") as f:
            json.dump(odd, f)
        self.assertEqual(parse.parse_trial("j", self.at).latency, {"duration": want["duration"], "unmeasured": 1})
        self.assertEqual(parse._latency({"ttft": want["ttft"], "duration": dict(want["duration"], n=10 ** 400)}),
                         {"ttft": want["ttft"], "unmeasured": 0})           # nor a number beyond what a page prints
        for n in (0, 2.5, 1e308):                                           # nor a summary of no call, or of no whole number of them
            self.assertEqual(parse._latency({"ttft": dict(want["ttft"], n=n), "duration": want["duration"], "unmeasured": 0.5}),
                             {"duration": want["duration"], "unmeasured": 0})
        spans = [s for s in raw_spans_of(doc["spans"]) if s["kind"] == "llm_request"]
        self.assertEqual([(s["attributes"].get("ttft"), s["attributes"].get("tpot")) for s in spans], [(0.4, 0.02), (0.8, 0.04), (None, None)])
        # and the provider's names for a call, what its server took, its longest wait and its pieces
        self.assertEqual({k: spans[0]["attributes"].get(k) for k in ("request_id", "reply_id", "server_queue")},
                         {"request_id": "req-1", "reply_id": "chatcmpl-1", "server_queue": 0.001})
        self.assertEqual((spans[1]["attributes"]["stall"], spans[1]["attributes"]["pieces"]), (0.3, 7))
        self.assertNotIn("latency", self.trial(EVENTS, [call(1, 2)])[0]["agent_result"])      # calls that say neither: no block

    def test_a_trial_records_its_usage_by_who_called_and_its_reader_adds_trials_up(self):
        """The agent's route: two calls, a side model's, a listing of models, a call its provider failed. The judge's:
        one call, not streamed. The simulated user's: no call answered."""
        paid = lambda usd, source="estimate", **more: call(more.pop("t0"), more.pop("t1"), cost_usd=usd, cost_from=source, **more)
        agent = [paid(0.01, t0=1, t1=2, ttft=0.4), paid(0.03, t0=3, t1=4, ttft=0.2), paid(0.001, t0=5, t1=5.5, side=True, path="embeddings"),
                 dict(call(6, 6.1, path="models"), model=None), call(7, 8, status=500, reply=None)]
        routes = {"judge": [paid(0.05, "provider", t0=9, t1=12, ttft=None)], "simulator": [call(13, 14, status=429, reply=None)]}
        res, _ = self.trial(EVENTS, agent, role_calls=routes, role_models=dict.fromkeys(routes, "m"))
        said = res["standard"]["roles"]
        self.assertEqual(list(said), ["agent", "side", "judge"])
        counts = lambda r: {k: v for k, v in r.items() if k not in ("cost_usd", "latency")}
        self.assertEqual(counts(said["agent"]), {"calls": 3, "input": 30, "output": 12, "cached": 6, "cost_from": "estimate"})
        self.assertEqual(counts(said["side"]), {"calls": 1, "input": 10, "output": 4, "cached": 2, "cost_from": "estimate"})
        self.assertEqual(said["judge"], {"calls": 1, "input": 10, "output": 4, "cached": 2, "cost_usd": 0.05, "cost_from": "provider",
                                         "latency": {"duration": {"n": 1, "mean": 3.0, "p50": 3.0, "p99": 3.0}, "unmeasured": 1}})
        self.assertEqual(said["agent"]["latency"], res["agent_result"]["latency"])
        self.assertEqual(res["agent_result"]["n_model_calls"], 5)             # every request of its route, as before
        trial = parse.parse_trial("j", self.at)
        rows = [{k: r[k] for k in ("key", "label", "depth", "calls", "input", "output", "ttft", "duration")} for r in trial.by_role]
        self.assertEqual(rows, [
            {"key": "agent", "label": "Answering", "depth": 0, "calls": 3, "input": 30, "output": 12, "ttft": 0.3, "duration": 1.0},
            {"key": "side", "label": "Side models", "depth": 1, "calls": 1, "input": 10, "output": 4, "ttft": None, "duration": None},
            {"key": "judge", "label": "Judge", "depth": 0, "calls": 1, "input": 10, "output": 4, "ttft": None, "duration": 3.0}])
        both = parse.by_role([trial, trial])                                  # a job's: added up, each mean over its calls
        self.assertEqual([(r["calls"], r["input"], round(r["cost_usd"], 6), r["duration"]) for r in both],
                         [(6, 60, 0.082, 1.0), (2, 20, 0.002, None), (2, 20, 0.1, 3.0)])
        # trials of two calls and of one: the mean over the three calls, not over the two trials (0.275), to the microsecond
        timed = lambda n, mean: types.SimpleNamespace(roles=parse._roles({"judge": {"calls": n, "latency": {
            "ttft": {"n": n, "mean": mean, "p50": mean, "p99": mean}}}}))
        self.assertEqual(parse.by_role([timed(2, 0.3), timed(1, 0.25)])[0]["ttft"], 0.283333)
        alone, _ = self.trial(EVENTS, agent[:2])
        self.assertEqual(list(alone["standard"]["roles"]), ["agent"])
        self.assertEqual(parse.parse_trial("j", self.at).by_role, [])         # its agent alone called: the trial's own usage
        self.assertNotIn("roles", self.trial(EVENTS, [])[0]["standard"])      # no call answered: no record
        # a background call read again is no other call, and brings its call's tokens and cost; a 200 holding an error is no answer
        unsaid = {"text": ""}
        polled = [dict(call(1, 2, path="/responses"), reply=unsaid), *(dict(call(2 + i, 2.1 + i, path="/responses/resp_1"), reply=unsaid) for i in range(3)),
                  paid(0.02, "provider", t0=6, t1=6.1, path="/responses/resp_1?include=usage"), dict(call(7, 8), reply={"error": {"code": 502}})]
        got = job.by_role([], {"judge": polled}, {"judge": "m"})["judge"]
        self.assertEqual((got["calls"], got["input"], got["cost_usd"]), (1, 10, 0.02))
        # a cost that is no amount is none to its reader
        self.assertIsNone(parse._roles({"judge": dict(got, cost_usd=float("inf"))})["judge"]["cost_usd"])
        # what a role's provider says is not always a number: the record adds up the counts and costs that are some
        said = lambda usd=None, **usage: dict(call(1, 2), reply={"usage": usage}, cost_usd=usd, cost_from="provider")
        odd = [said(float("nan"), input="38", output=-3, cached=float("inf")), said(True, input=7, output=True, cached=10 ** 400),
               said(10 ** 400, input=3.5, output=None), said(0.01, input=5, output=2, cached=1)]
        got = job.by_role([], {"judge": odd}, {"judge": "m"})["judge"]
        self.assertEqual({k: got[k] for k in ("calls", "input", "output", "cached", "cost_usd")},
                         {"calls": 4, "input": 12, "output": 2, "cached": 1, "cost_usd": 0.01})
        # and a number beyond what a page prints is none to the reader, which raises on none
        huge = parse._roles({"judge": dict(got, input=10 ** 400, cost_usd=10 ** 400,
                                           latency={"duration": {"n": 10 ** 400, "mean": 1e300, "p50": 1, "p99": 1}})})["judge"]
        self.assertEqual((huge["input"], huge["cost_usd"], huge["latency"]), (0, None, {}))
        none = parse._roles({"judge": dict(got, calls="3", input=-1, output=3.5, cached=True)})["judge"]      # a count that is no count is 0
        self.assertEqual([none[k] for k in ("calls", "input", "output", "cached")], [0, 0, 0, 0])

    def scratch(self):
        d = tempfile.mkdtemp(dir=os.environ.get("TMPDIR"))
        self.addCleanup(shutil.rmtree, d, True)
        return d

    def trial(self, events, calls, **kw):
        d = self.at = self.scratch()
        traj = job.trajectory_from_events(list(events), list(calls), AGENT, "m", "j/u") if events is not None else None
        res = job.write_trial(d, job="j", bench=BENCH, other=AGENT, model="m", unit="u", t0=T, t1=T + 40, produce=(T + 1, T + 30),
                              score=kw.pop("score", {"reward": 1.0}), exception=kw.pop("exception", None), calls=list(calls),
                              trajectory=traj, setup_end=T + 1, **kw)
        at = os.path.join(d, "agent", "trace.json")
        if not os.path.isfile(at):
            return res, None
        with open(at) as f:
            return res, json.load(f)

    #: an agent first asked at T+4, once it is in its session
    LATE = [ev(4, "user_message_chunk", content={"type": "text", "text": "first"}),
            ev(6, "agent_message_chunk", content={"type": "text", "text": "done"})]

    def test_the_agent_s_setup_is_its_own_phase_and_its_run_and_its_trace_start_after_it(self):
        """In its session at T+3: its setup is T+1 to T+3, its run and its
        trace's window T+3 to T+30, as Harbor's agent_setup and agent_execution are."""
        res, doc = self.trial(self.LATE, [call(5, 6)], agent_ready=T + 3)
        self.assertEqual(res["agent_setup"], {"started_at": job.iso(T + 1), "finished_at": job.iso(T + 3)})
        self.assertEqual(res["agent_execution"], {"started_at": job.iso(T + 3), "finished_at": job.iso(T + 30)})
        session = doc["spans"][0]
        self.assertEqual((session["start_ns"], session["end_ns"]), (int((T + 3) * 10**9), int((T + 30) * 10**9)))
        self.assertEqual(doc["totals"]["wall_ns"], 27 * 10**9)
        unset, same = self.trial(self.LATE, [call(5, 6)])                      # no clock given: the window is the whole of produce
        self.assertEqual(same["spans"][0]["start_ns"], int((T + 1) * 10**9))
        self.assertEqual(same["totals"]["wall_ns"], 29 * 10**9)
        self.assertIsNone(unset["agent_setup"])
        self.assertEqual(unset["agent_execution"]["started_at"], job.iso(T + 1))
        self.assertEqual(job.feed_durations(unset), {"env_setup": 1.0, "agent_run": 29.0})
        self.assertIsNone(job.feed_durations({}))

    def test_a_call_made_while_the_agent_set_up_widens_its_trace_and_is_never_clamped(self):
        """A model call at T+2, before the session opened at T+3: it is in the
        setup, and the trace's session starts with it."""
        res, doc = self.trial(self.LATE, [call(2, 2.5), call(5, 6)], agent_ready=T + 3)
        self.assertEqual(res["agent_execution"]["started_at"], job.iso(T + 3))
        self.assertEqual(doc["spans"][0]["start_ns"], int((T + 2) * 10**9))
        self.assertEqual(res["agent_result"]["n_model_calls"], 2)             # counted all the same

    def test_a_start_that_ended_with_no_session_is_all_setup_and_no_run(self):
        """It never answered its start, or exited: Harbor writes a failed agent
        setup with its window and no agent_execution, and so does a standard run."""
        res, doc = self.trial(None, [], agent_unready=T + 5, score=None, exception=("AgentSetupTimeoutError", "the agent did not answer initialize in time"))
        self.assertEqual(res["agent_setup"], {"started_at": job.iso(T + 1), "finished_at": job.iso(T + 5)})
        self.assertIsNone(res["agent_execution"])
        self.assertIsNone(doc)
        self.assertEqual(job.feed_durations(res), {"env_setup": 1.0, "agent_setup": 4.0})

    def test_a_control_writes_none(self):
        self.assertFalse(os.path.exists(self.write({"key": "nop", "_kind": "control"}, None)))

    def test_a_trace_that_fails_leaves_the_result_and_says_its_error(self):
        traj = job.trajectory_from_events(list(EVENTS), [call(1, 2)], AGENT, "m", "j/u")
        with mock.patch.object(job, "trace_from_run", side_effect=KeyError("the task's own words")):
            path = self.write(AGENT, traj)
        agent = os.path.dirname(path)
        self.assertFalse(os.path.exists(path))
        with open(os.path.join(os.path.dirname(agent), "result.json")) as f:
            self.assertEqual(json.load(f)["verifier_result"]["rewards"], {"reward": 1.0})
        with open(os.path.join(agent, "trace.error.txt")) as f:
            self.assertEqual(f.read(), "KeyError\n")
        self.assertTrue(os.path.exists(os.path.join(agent, "trajectory.json")))

    def test_a_trace_error_that_cannot_be_written_leaves_the_result(self):
        traj = job.trajectory_from_events(list(EVENTS), [call(1, 2)], AGENT, "m", "j/u")
        write = job._write

        def refusing(path, text):
            if os.path.basename(path).startswith("trace"):
                raise PermissionError(path)
            write(path, text)

        with mock.patch.object(job, "_write", refusing):
            path = self.write(AGENT, traj)
        self.assertTrue(os.path.exists(os.path.join(os.path.dirname(os.path.dirname(path)), "result.json")))


class Backfill(unittest.TestCase):
    """A trial written before traces gets one from the files it kept, and nothing else changes."""

    def job(self, kind="agent"):
        d = tempfile.mkdtemp(dir=os.environ.get("TMPDIR"))
        with open(os.path.join(d, "config.json"), "w") as f:
            json.dump({"standard": {"kind": kind}}, f)
        return d

    def trial(self, job_dir, name, other=AGENT, events=True, score=None):
        trial = os.path.join(job_dir, name)
        calls = [call(1, 2)] if other["_kind"] != "control" else []
        traj = None if other["_kind"] == "control" else job.trajectory_from_events(list(EVENTS), calls, other, "m", "j/u")
        job.write_trial(trial, job="j", bench=BENCH, other=other, model="m", unit="u", t0=T, t1=T + 40, produce=(T, T + 30),
                        score=score or {"reward": 1.0}, exception=None, calls=calls, trajectory=traj,
                        extra_logs={"acp.jsonl": "".join(json.dumps(e) + "\n" for e in EVENTS)} if events else None)
        path = os.path.join(trial, "agent", "trace.json")
        if os.path.exists(path):
            os.unlink(path)                  # as a trial from before traces has it
        return trial, path

    def test_a_trial_that_kept_its_events_gets_tool_times_and_a_dry_run_writes_nothing(self):
        trial, path = self.trial(self.job(), "a")
        self.assertEqual(job.backfill_trace(trial), "full")
        self.assertFalse(os.path.exists(path))
        self.assertEqual(job.backfill_trace(trial, write=True), "full")
        with open(path) as f:
            session = json.load(f)["spans"][0]
        tool = next(s for s in session["children"][0]["children"] if s["kind"] == "tool")
        self.assertEqual(tool["duration_ns"], 5 * 10**9)
        self.assertEqual(session["duration_ns"], 30 * 10**9)

    def test_a_trial_that_kept_none_gets_its_model_calls_and_tools_with_no_duration(self):
        trial, path = self.trial(self.job(), "a", events=False)
        with open(os.path.join(trial, "agent", "trajectory.json")) as f:
            kept = json.load(f)
        for step in kept["steps"]:
            (step.get("extra") or {}).pop("ended_at", None)        # written before tool clocks
            (step.get("extra") or {}).pop("running_at", None)
        with open(os.path.join(trial, "agent", "trajectory.json"), "w") as f:
            json.dump(kept, f)
        self.assertEqual(job.backfill_trace(trial, write=True), "partial")
        with open(path) as f:
            spans = list(raw_spans_of(json.load(f)["spans"]))
        self.assertEqual(next(s for s in spans if s["kind"] == "llm_request")["duration_ns"], 10**9)
        self.assertTrue(all("duration_ns" not in s for s in spans if s["kind"] == "tool"))

    def test_an_existing_trace_is_never_replaced_a_link_included(self):
        trial, path = self.trial(self.job(), "a")
        with open(path, "w") as f:
            f.write("captured")
        self.assertEqual(job.backfill_trace(trial, write=True), "has_trace")
        with open(path) as f:
            self.assertEqual(f.read(), "captured")
        os.unlink(path)
        os.symlink("/nonexistent/elsewhere", path)
        self.assertEqual(job.backfill_trace(trial, write=True), "has_trace")
        self.assertTrue(os.path.islink(path))

    def test_controls_and_other_runners_are_left_alone(self):
        d = self.job("control")
        trial, path = self.trial(d, "a", other={"key": "nop", "_kind": "control"}, events=False)
        self.assertEqual(job.backfill_trace(trial, write=True), "control")
        self.assertFalse(os.path.exists(path))
        harbor = os.path.join(d, "h")
        os.makedirs(os.path.join(harbor, "agent"))
        with open(os.path.join(harbor, "result.json"), "w") as f:
            json.dump({"task_name": "t"}, f)
        self.assertEqual(job.backfill_trace(harbor, write=True), "not_standard")
        self.assertEqual(job.trial_dirs(d), [os.path.join(d, "a"), harbor])

    def test_a_folder_of_jobs_is_walked_two_levels(self):
        parent = tempfile.mkdtemp(dir=os.environ.get("TMPDIR"))
        d = os.path.join(parent, "one")
        os.makedirs(d)
        with open(os.path.join(d, "config.json"), "w") as f:
            json.dump({"standard": {"kind": "agent"}}, f)
        self.trial(d, "a")
        self.assertEqual(job.trial_dirs(parent), [os.path.join(d, "a")])


class ShortTitle(unittest.TestCase):
    def test_a_path_reads_as_its_last_part_and_the_whole_title_is_kept(self):
        for title, short in (("Fetching file:///var/tmp/run/x__u1/workspace/calc.py", "Fetching calc.py"),
                             ("Reading x__u1/workspace/test_calc.py", "Reading test_calc.py"),
                             ("pytest -q", "pytest -q"), ("Tool Call", "Tool Call"),
                             ("sed -i '/def f/a x' a.py", "sed -i '/def f/a x' a.py"), ("sed 's/foo/bar/g' x", "sed 's/foo/bar/g' x"),
                             ("cat src/app.py", "cat app.py"), ("ls /start/,/end/p", "ls /start/,/end/p")):
            self.assertEqual(trajectory.short_title(title), short)
        doc = timeline([ev(0, "tool_call", toolCallId="a", title="Reading /a/b/c.py", status="completed")])
        tool = doc["spans"][0]["children"][0]
        self.assertEqual(tool["attributes"]["tool_name"], "Reading c.py")
        self.assertEqual(tool["attributes"]["title"], "Reading /a/b/c.py")


if __name__ == "__main__":
    unittest.main()
