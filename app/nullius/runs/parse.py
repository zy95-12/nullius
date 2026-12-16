"""Walk job directories and build the normalized data model.

A *job* is one Harbor run (a timestamped dir holding a ``result.json`` and one
subdir per *trial*). A *trial* is one task attempt. We read only what we need
and redact on the way in.
"""

from __future__ import annotations

import errno
import functools
import hashlib
import json
import math
import os
import re
import shlex
import stat
from contextlib import ExitStack
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from typing import NamedTuple

from nullius import NO_VALUE, ondisk
from nullius.runs import artifacts
from nullius.runs import verifier
from nullius.runs import classify
from nullius.runs import uid as job_uid
from nullius.redact import redact
from nullius.standard.requirements import network_requirements

DEFAULT_TRACE_NAME = "trace.json"

# The shape this module produces. A workspace caches parsed Jobs keyed on it,
# so bump it when a Trial or Job field is added, renamed or means something
# new — otherwise a cache written by the old parse is read back as current.
SCHEMA = "44"

# What a rate-limit record in a Harbor agent's `agent/gateway.log` looks like. The agent's SDK
# retries a 429 below the harness, so a limit the run survived leaves nothing in result.json —
# the outcome says `resolved` and the only evidence is the log. Three shapes
# are counted: the exception class or the API's error code (`RateLimitError`,
# `rate_limit_exceeded`, "Rate limit reached"), the HTTP reason phrase ("Too
# Many Requests"), and a bare 429 *as a status* — `status_code=429`, `HTTP 429`,
# `Error code: 429`. A bare 429 alone is not enough: event ids, hashes and
# token counts in the same log can carry those digits by chance.
# What is not counted: the SDK's "Retrying request …" line, which names no
# status, so a 5xx retry is not mistaken for a rate limit.
RATE_LIMIT_RE = re.compile(
    rb"rate.?limit|too many requests"
    rb"|(?:status(?:[_ -]?code)?|error code|code|http(?:/\d(?:\.\d)?)?)\W{0,4}429(?!\w|\.\d)",
    re.IGNORECASE)
# A call refused with 429 in a standard run's `agent/gateway.log`, one line a call
# (`nullius.standard.runner.job.write_trial`): when it started, the model, then
# "status" and the call's status. Its error follows on the line and is not read: it
# can name a rate limit or a 429 of its own under another status. An older log's
# error lines, which start with no time, are no call.
STANDARD_429_RE = re.compile(rb"(?:\d{4}-\S+|None) (?:(?! status ).)* status 429(?!\S)")
# How much of a gateway log the scan reads: the count is over the first
# GATEWAY_SCAN_BYTES only. Scanning is a bounded parse-time cost; for a log
# that outgrows the bound, the count is a floor.
GATEWAY_SCAN_BYTES = 8 * 1024 * 1024


def _retried_cost(trial_dir: str, n: int) -> float | None:
    """What an attempt's ``n`` tries before its last cost, summed (each one's
    ``retried/<trial>.try-N``, as ``tries`` reads them); None when none
    recorded a cost."""
    if not n:
        return None
    job_dir, folder = os.path.split(trial_dir)
    costs = [c for k in range(1, min(n, 99) + 1)
             for c in [_token_totals(verifier._read_json(os.path.join(job_dir, "retried", f"{folder}.try-{k}", "result.json")) or {})
                       .get("cost_usd")]
             if isinstance(c, (int, float)) and not isinstance(c, bool)]
    return sum(costs) if costs else None


def _rerun_mark(res: dict) -> dict:
    """``standard.rerun`` of a standard trial's result, read leniently: the try a person asked for, its time and
    reason as text; {} otherwise."""
    std = res.get("standard") if isinstance(res.get("standard"), dict) else {}
    mark = std.get("rerun")
    if not isinstance(mark, dict):
        return {}
    return {"by": str(mark.get("by") or "hand"), "at": str(mark.get("at") or ""), "reason": redact(str(mark.get("reason") or "")),
            "replaced": mark.get("replaced") if isinstance(mark.get("replaced"), dict) else {}}


def _reruns(res: dict) -> list:
    """A job's ``reruns`` (``standard/runner/rerun.py``), each read leniently: what a page lists of each re-run."""
    rows = res.get("reruns")
    num = lambda v: v if isinstance(v, (int, float)) and not isinstance(v, bool) else None
    said = lambda v: {str(k): x for k, x in v.items() if isinstance(x, (str, int, float))} if isinstance(v, dict) else {}
    out = []
    for r in rows if isinstance(rows, list) else ():
        if not isinstance(r, dict):
            continue
        replaced = [x for x in r.get("replaced") or [] if isinstance(x, dict)] if isinstance(r.get("replaced"), list) else []
        begun = [x for x in r.get("begun") or [] if isinstance(x, dict)] if isinstance(r.get("begun"), list) else []
        empty = [str(t) for t in r.get("no_result") or [] if isinstance(t, str)] if isinstance(r.get("no_result"), list) else []
        out.append({"at": str(r.get("at") or ""), "finished_at": str(r.get("finished_at") or ""),
                    "reason": redact(str(r.get("reason") or "")),
                    "trials": [str(t) for t in r.get("trials") or [] if isinstance(t, str)] if isinstance(r.get("trials"), list) else [],
                    "replaced": [{"trial": str(x.get("trial") or ""), "unit": str(x.get("unit") or ""), "try": num(x.get("try")),
                                  "was": said(x.get("was")), "now": said(x.get("now"))} for x in replaced],
                    # the tasks it began, planned and never begun before; the trials it took that had no result
                    **({"begun": [{"trial": str(x.get("trial") or ""), "unit": str(x.get("unit") or ""), "now": said(x.get("now"))}
                                  for x in begun]} if begun else {}),
                    **({"no_result": empty} if empty else {}),
                    # whose definition changed since the job ran (``rerun.changed``): said, not refused
                    "definitions_changed": [s for s in r.get("definitions_changed") or [] if s in ("benchmark", "participant")]
                    if isinstance(r.get("definitions_changed"), list) else [],
                    # its trials' costs, kept when its ledger could not be read at its end, are not what it spent
                    "max_usd": num(r.get("max_usd")), "spent_usd": None if r.get("spent_from") == "trials" else num(r.get("spent_usd")),
                    "unsettled_usd": num(r.get("unsettled_usd")),
                    "stopped": r.get("stopped") is True})
    return out


def _retries_of(res: dict) -> int:
    """``standard.retries`` of a standard trial's result or job's config: the
    retries the trial took, or each attempt could take. 0 otherwise."""
    std = res.get("standard") if isinstance(res.get("standard"), dict) else {}
    n = std.get("retries")
    return n if isinstance(n, int) and not isinstance(n, bool) and n > 0 else 0


# What ended an agent's work on a standard trial (`Trial.ended_by`), by its name; any other end a benchmark's
# detail names reads as written: a tag up to ENDED_CHARS characters, a longer one in failure analysis.
ENDED_LABELS = {"agent": "Answerer", "done": "Done", "fail": "Fail", "steps": "Step limit", "time": "Time limit",
                "calls": "Call limit", "end": "Task end"}
ENDED_CHARS = 16
SCORE_BYTES = 1024 * 1024


def _read_score(trial_dir: str):
    """Read at most SCORE_BYTES from a regular score file without following links inside the trial."""
    try:
        with ExitStack() as opened:
            flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
            trial = os.open(trial_dir, flags)
            opened.callback(os.close, trial)
            folder = os.open("verifier", flags, dir_fd=trial)
            opened.callback(os.close, folder)
            fd = os.open("score.json", os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=folder)
            opened.callback(os.close, fd)
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or info.st_size > SCORE_BYTES:
                return None
            raw = os.read(fd, SCORE_BYTES + 1)
        return json.loads(raw, **ondisk.NUMBERS) if 0 < len(raw) <= SCORE_BYTES else None
    except (OSError, ValueError, RecursionError):
        return None


# A value of a score's detail longer than this is cut on the trial's page, its whole text a click away
DETAIL_CELL = 200


def _plain(value) -> bool:
    return value is None or isinstance(value, (str, int, float, bool))


def _shown(value) -> str:
    """A value of a score's detail as the page writes it: text as written, a boolean as yes or no, none for null or
    empty text, a list of plain values joined, anything deeper as its JSON."""
    if isinstance(value, bool):
        return "yes" if value else "no"
    if value is None or value == "":
        return "none"
    if isinstance(value, (str, int, float)):
        return str(value)
    if isinstance(value, list) and all(_plain(x) for x in value):
        return ", ".join(_shown(x) for x in value) if value else "none"
    return json.dumps(value, ensure_ascii=False)


def read_detail(trial_dir: str) -> dict | None:
    """The detail beside a score's reward, redacted, or None."""
    said = _read_score(trial_dir)
    detail = said.get("detail") if isinstance(said, dict) else None
    return _options(detail) if isinstance(detail, dict) else None


def score_detail(trial_dir: str, leave_out=(), shown=None) -> dict | None:
    """Redacted score evidence for display. Nested objects become named groups,
    structured lists become numbered groups; no object is rendered as raw JSON.
    ``leave_out`` excludes top-level metadata; ``shown`` suppresses duplicate numbers
    by their full path. Long text keeps a preview and its full value."""
    detail = read_detail(trial_dir)
    if detail is None:
        return None
    fields, groups = [], []

    def cell(name, value):
        text = redact(_shown(value))
        return {"name": redact(str(name)), "text": text,
                "cut": text[:DETAIL_CELL] if len(text) > DETAIL_CELL else ""}

    def visit(values, path=""):
        flags = []
        for name, value in values.items():
            full = f"{path}.{name}" if path else str(name)
            if (not path and name in leave_out) or (
                    isinstance(value, (int, float)) and not isinstance(value, bool)
                    and value in (shown or {}).get(full, ())):
                continue
            if isinstance(value, dict):
                visit(value, full)
            elif isinstance(value, list) and not all(_plain(x) for x in value):
                visit({str(i + 1): x for i, x in enumerate(value)}, full)
            elif path:
                item = cell(name, value)
                if not item["cut"]:
                    item.pop("cut")
                item["held"] = value if isinstance(value, bool) else None
                if isinstance(value, bool):
                    item["text"] = ""
                flags.append(item)
            else:
                fields.append(cell(name, value))
        if flags:
            groups.append({"name": redact(path), "flags": flags})

    visit(detail)
    return {"fields": fields, "groups": groups} if fields or groups else None


def _ended_by(res: dict, trial_dir: str) -> str:
    """What ended the agent's work on a standard trial: the run's cut when its record has one (``standard.cut``:
    ``time``, the agent's time; ``calls``, the run's cap on its model calls); else the benchmark's own end as its
    score's detail says it (``detail.ended``: ``done``, ``fail``, ``steps``; ``turn``, the agent ended its turn
    first: ``agent``; any other text of the benchmark's, redacted); ``end`` for a turn cut
    after the benchmark's end with no detail to name it. "" when the trial says none of these."""
    std = res.get("standard") if isinstance(res.get("standard"), dict) else None
    if std is None:
        return ""
    cut = std.get("cut")
    if cut in ("time", "calls"):
        return cut
    said = _read_score(trial_dir)
    detail = said.get("detail") if isinstance(said, dict) else None
    ended = detail.get("ended") if isinstance(detail, dict) else None
    if ended in ("done", "fail", "steps"):
        return ended
    if isinstance(ended, str) and ended.strip() and ended != "turn":
        return redact(ended.strip())               # the benchmark's own end, which the pages have no label for
    if cut == "end":
        return "end"
    return "agent" if ended == "turn" else ""


def count_rate_limits(path: str, standard: bool = False) -> int | None:
    """Rate-limit records in a gateway log, or None when there is no log. A
    standard run's (``standard``): its calls refused with 429, once each.

    None and 0 are different answers: an agent that wrote no gateway log
    (a control, an imported run, the direct transport) cannot be said to have
    hit no limits, only that nothing recorded it. Bounded by GATEWAY_SCAN_BYTES.
    """
    counted = STANDARD_429_RE.match if standard else RATE_LIMIT_RE.search
    if not os.path.isfile(path):                 # no log; a pipe in its place would hold the reader for a writer
        return None
    try:
        handle = open(path, "rb")
    except OSError:
        return None
    count, budget = 0, GATEWAY_SCAN_BYTES
    with handle:
        for line in handle:
            if counted(line):
                count += 1
            budget -= len(line)
            if budget <= 0:
                break
    return count


def _complement(ver_res) -> dict:
    """A trial's ``verifier_result.complement``, when it is whole: {label, score, n}, and ``why`` when the benchmark says how it differs from the score."""
    c = ver_res.get("complement") if isinstance(ver_res, dict) else None
    if (isinstance(c, dict) and isinstance(c.get("label"), str) and type(c.get("score")) in (int, float)
            and type(c.get("n")) is int and c["n"] > 0):
        return {"label": c["label"], "score": float(c["score"]), "n": c["n"], **({"why": c["why"]} if isinstance(c.get("why"), str) else {})}
    return {}


# A trial's or a job's latency as pages and commands name it: the whole call, then what happens inside it, and how
# deep each sits there. A measure is inside the nearest one before it that is less deep: TTFB is part of TTFT.
LATENCY = (("duration", "Duration", 0), ("ttft", "TTFT", 1), ("ttfb", "TTFB", 2), ("reasoning", "Reasoning", 1),
           ("tpot", "TPOT", 1), ("stall", "Longest stall", 1))


def count(n: int) -> str:
    """A count as pages and commands print it: from 1\u202f000 with a narrow no-break space between thousands, the SI
    form no locale misreads, as the scripts that print it."""
    return f"{n:,}".replace(",", "\u202f")


def size(n: int) -> str:
    """A size in bytes as pages and commands print it: "640 B", "213.4 kB", "1.3 MB", "6.5 GB", in powers of 1,000, the next
    unit up from where one decimal would print 1000.0."""
    for unit, scale in (("GB", 10 ** 9), ("MB", 10 ** 6), ("kB", 10 ** 3)):
        if n * 20000 >= 19999 * scale:
            return f"{n / scale:.1f} {unit}"
    return f"{n} B"


def took(seconds: float) -> str:
    """A duration as pages and commands print it to the second: "49s", "5m 11s", and from an hour to the minute,
    "1h 02m". A tie rounds up, as JavaScript's ``Math.round``, so the scripts that print it agree."""
    whole = math.floor(seconds + 0.5)
    if whole < 3600:
        return f"{whole}s" if whole < 60 else f"{whole // 60}m {whole % 60:02d}s"
    minutes = (whole + 30) // 60
    return f"{minutes // 60}h {minutes % 60:02d}m"


def secs(seconds) -> str:
    """A trial's phase or a step's time: seconds to two decimals, the clock's own, and from a minute `took`."""
    if seconds is None:
        return NO_VALUE
    return f"{seconds:.2f}s" if seconds < 59.995 else took(seconds)


def lasted(seconds: float) -> str:
    """A latency as pages and commands print it: by its own magnitude, as a span's duration reads (the `nsdur` filter),
    and from a minute `took`."""
    ns = round(seconds * 1e9)
    return (f"{ns}ns" if ns < 1e3 else f"{ns / 1e3:.0f}µs" if ns < 999_500 else f"{ns / 1e6:.2f}ms" if ns < 999_995_000
            else f"{ns / 1e9:.2f}s" if ns < 59.995e9 else took(ns / 1e9))


def instant(value) -> datetime | None:
    """A stamp as an aware datetime: a datetime or ISO 8601 text, UTC when it names no zone (stored times are UTC);
    None for a date alone or what is no time."""
    if isinstance(value, datetime):
        return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value
    return _iso(value) if isinstance(value, str) and len(value) > 10 else None


# The zone names Python's ``%Z`` and the browsers' ``Intl`` (en-US, then en-GB) both print, each for the one offset
# it names, in minutes east of UTC; any other zone prints its offset: "+03", "+05:30". ``ZONES`` in ``static/when.js``
# is the same list.
ZONES = {"UTC": 0, "GMT": 0, "WET": 0, "WEST": 60, "CET": 60, "CEST": 120, "EET": 120, "EEST": 180,
         "EST": -300, "EDT": -240, "CST": -360, "CDT": -300, "PST": -480, "PDT": -420, "AKST": -540, "AKDT": -480}


def when(value) -> str:
    """A date and time as pages and commands print it, to the minute, in this machine's zone: "2026-12-10 17:58 CET",
    "2026-12-10 19:58 +03"; a stamp that is a date alone stays one. The scripts' twin is ``nulliusWhen`` in
    ``static/when.js``, in the browser's zone."""
    at = instant(value)
    if at is None:
        return str(value or "")[:16].replace("T", " ")
    at = at.astimezone()
    minutes = round(at.utcoffset().total_seconds() / 60)
    name = at.tzname()
    if ZONES.get(name) != minutes:
        h, m = divmod(abs(minutes), 60)
        name = ("-" if minutes < 0 else "+") + f"{h:02d}" + (f":{m:02d}" if m else "")
    return at.strftime("%Y-%m-%d %H:%M ") + name


def day(value) -> str:
    """A date alone as pages and commands print it: "2026-12-10", the date the stamp was written with."""
    if isinstance(value, datetime):
        return value.strftime("%Y-%m-%d")
    return str(value or "")[:10]


def _latency(said) -> dict:
    """A trial's recorded latency (`Trial.latency`), kept only as far as it reads: a statistic that is no time (not
    a number, not finite, below 0, beyond what a float holds exactly), or one over no whole number of calls, drops its
    metric, so a page never prints one."""
    number = lambda x: type(x) in (int, float) and 0 <= x <= 2 ** 53
    if not isinstance(said, dict):
        return {}
    out = {k: {name: said[k][name] for name in ("n", "mean", "p50", "p99")} for k, *_ in LATENCY
           if isinstance(said.get(k), dict) and all(number(said[k].get(name)) for name in ("n", "mean", "p50", "p99"))
           and type(said[k]["n"]) is int and said[k]["n"] >= 1}
    unmeasured = said.get("unmeasured")
    return dict(out, unmeasured=unmeasured if type(unmeasured) is int and number(unmeasured) else 0) if out else {}


# Who calls a model for a standard trial, as pages and commands name each, in their order, and how deep it sits:
# the side models' calls are among their agent's.
ROLES = (("agent", "Answering", 0), ("side", "Side models", 1), ("judge", "Judge", 0), ("simulator", "User simulator", 0))


def _roles(said) -> dict:
    """A trial's model usage by role (`Trial.roles`) as its result records it (`standard.roles`), read leniently:
    a count that is no count is 0, a cost that is no amount is none: neither is below 0 nor beyond what a float
    holds exactly, so a page prints and adds up whatever is kept."""
    count = lambda v: v if type(v) is int and 0 <= v <= 2 ** 53 else 0
    out = {}
    for role, *_ in ROLES:
        r = said.get(role) if isinstance(said, dict) else None
        if isinstance(r, dict):
            cost = r.get("cost_usd")
            out[role] = {**{k: count(r.get(k)) for k in ("calls", "input", "output", "cached")},
                         "cost_usd": float(cost) if type(cost) in (int, float) and 0 <= cost <= 2 ** 53 else None,
                         "latency": _latency(r.get("latency"))}
    return out


def by_role(trials) -> list:
    """Model usage by who called, over ``trials``: a row for each of ``ROLES`` that called in any, with its ``key``,
    ``label`` and ``depth`` there; its ``calls`` and its ``input``, ``output`` and ``cached`` tokens, added up; its
    ``cost_usd``, None when no trial records one for it; ``ttft`` and ``duration``, each the mean in seconds over
    its calls that measured it, to the microsecond as a Latency row's, None where none did. [] unless a role
    besides the agent called: an agent's alone is the trial's own usage."""
    rows = []
    for key, label, depth in ROLES:
        said = [t.roles[key] for t in trials if key in t.roles]
        if not said:
            continue
        costs = [r["cost_usd"] for r in said if r["cost_usd"] is not None]
        row = {"key": key, "label": label, "depth": depth, "cost_usd": sum(costs) if costs else None,
               **{k: sum(r[k] for r in said) for k in ("calls", "input", "output", "cached")}}
        for name in ("ttft", "duration"):
            timed = [r["latency"][name] for r in said if name in r["latency"]]
            n = sum(x["n"] for x in timed)
            row[name] = round(sum(x["n"] * x["mean"] for x in timed) / n, 6) if n else None
        rows.append(row)
    return rows if any(r["key"] != "agent" for r in rows) else []


# Where a standard trial keeps what each of its proxies let through and refused, a JSON line a request, with
# the phase each served: the task's and the agent's own preparation, the agent's public web and its task's
# internet, the check.
EGRESS_LOGS = (("Preparation", os.path.join("setup", "egress.log")), ("Preparation", os.path.join("agent", "prepare-egress.log")),
               ("Execution", os.path.join(".work", "relay", "egress.log")), ("Execution", os.path.join("agent", "egress.log")),
               ("Check", os.path.join("verifier", "capture", "egress.log")), ("Check", os.path.join("verifier", "in-place", "egress.log")),
               ("Check", os.path.join("verifier", "egress.log")))
EGRESS_BYTES = 16 * 1024 * 1024         # of one log
EGRESS_LINE = 4096                      # a proxy's line is a few hundred bytes: a longer one is not its own
EGRESS_ROWS = 100
_DESTINATION = re.compile(r"[A-Za-z0-9._:-]{1,253}")       # a name or an address, as the proxy takes one (``egress.HOST``)


def _network(said) -> dict:
    """A run's network tier as a job's config or a trial's result records it (``standard.network``), read leniently:
    ``tier``, an allowlist's ``allow`` and a trial's ``narrowed`` grants, each a list of words. {} when it records none."""
    if not isinstance(said, dict) or not isinstance(said.get("tier"), str) or not said["tier"]:
        return {}
    words = lambda key: [redact(x) for x in said[key] if isinstance(x, str)] if isinstance(said.get(key), list) else []
    return {"tier": redact(said["tier"]), **{key: words(key) for key in ("allow", "narrowed") if words(key)}}


def narrowed_in(trials) -> dict:
    """By grant a run's network tier narrowed (its record's name, in a unit's order), in how many of ``trials``."""
    met = [g for t in trials for g in t.network.get("narrowed") or []]
    return {g: met.count(g) for g in network_requirements.GRANTS if g in met}


def traffic(job, trial) -> dict:
    """What a standard trial's proxies let through and refused (``EGRESS_LOGS``), read when the trial is shown and
    never with its job: a job of thousands has thousands of logs, and one may land after its trial.

    ``rows``: one for each phase and destination, ``{phase, host, port, allowed, refused, unreachable}``, a name in
    lower case without its last dot, one that did not resolve counted unreachable; those let through first, then
    the most asked, ``EGRESS_ROWS`` at most. ``notes``: what the rows leave out, a sentence each, as the page and
    the command say it: rows or a log's end past ``EGRESS_BYTES``, the refusals a proxy stopped saying (``quiet``),
    a proxy whose record was not kept (a ``lost`` line, or a log none of whose lines is a proxy's).

    A line that does not read is skipped; a link, a pipe or a folder in a log's place is not opened."""
    rows, more, quiet, lost = {}, False, False, []
    for phase, name in EGRESS_LOGS if job.runner else ():
        try:
            f = os.fdopen(artifacts._open_under(trial.dir, name.replace(os.sep, "/"), os.O_RDONLY | os.O_NONBLOCK), "rb")
        except OSError:
            continue
        with f:
            if not stat.S_ISREG(os.fstat(f.fileno()).st_mode):
                continue
            read, kept = 0, False
            while line := f.readline(EGRESS_LINE):
                read += len(line)
                if read > EGRESS_BYTES:
                    more = True
                    break
                try:
                    said = json.loads(line)
                except (ValueError, RecursionError):
                    continue
                event = said.get("event") if isinstance(said, dict) else None
                if not isinstance(event, str) or event == "lost":
                    continue
                kept, quiet = True, quiet or event == "quiet"
                host, port = said.get("host"), said.get("port")
                if event not in ("allowed", "refused", "unreachable") or not isinstance(host, str) or not _DESTINATION.fullmatch(host) \
                        or not host.strip(".") or type(port) is not int or not 0 < port < 65536:
                    continue
                key = (phase, host.lower().rstrip("."), port)
                if key not in rows:
                    rows[key] = {"phase": phase, "host": redact(key[1]), "port": port, "allowed": 0, "refused": 0, "unreachable": 0}
                rows[key]["unreachable" if event == "refused" and said.get("addresses") == [] else event] += 1
            if read and not kept and phase not in lost:
                lost.append(phase)
    order = sorted(rows.values(), key=lambda r: (not r["allowed"], -(r["allowed"] + r["refused"] + r["unreachable"])))
    notes = [f"{phase}: the proxy's record was not kept" for phase in lost]
    return {"rows": order[:EGRESS_ROWS], "notes": notes + ["Later refusals were not recorded"] * quiet
            + ["More in the trial's egress.log files"] * (more or len(order) > EGRESS_ROWS)}


def _iso(ts: str | None):
    """A stamp as an aware datetime. Harbor writes its stamps without a zone,
    in UTC; the standard, OpenTelemetry and zoned ATIF imports write one. A
    naive and an aware datetime cannot be compared or subtracted, so every stamp is given UTC."""
    if not ts or not isinstance(ts, str):
        return None
    try:
        when = datetime.fromisoformat(ts.replace("Z", "+00:00"))
    except ValueError:
        return None
    return when.replace(tzinfo=timezone.utc) if when.tzinfo is None else when


def _dur(a: dict | None) -> float | None:
    """Seconds between started_at/finished_at of a phase block."""
    if not a:
        return None
    s, f = _iso(a.get("started_at")), _iso(a.get("finished_at"))
    if s and f:
        return (f - s).total_seconds()
    return None


@dataclass
class Trial:
    job_id: str
    dir: str
    task_name: str
    trial_name: str
    task_base: str            # e.g. django__django-10554
    source: str
    model_name: str
    outcome: str
    reward: float | None
    exception_type: str
    exception_message: str
    # verifier detail. The patch pair is `None` for a benchmark that has no
    # patches to report on — templates show absence, not "No".
    patch_exists: bool | None
    patch_applied: bool | None
    f2p_pass: int
    f2p_fail: int
    p2p_pass: int
    p2p_fail: int
    n_input_tokens: int
    n_output_tokens: int
    n_cache_tokens: int
    cost_usd: float | None
    # timings (seconds)
    dur_total: float | None
    dur_env: float | None
    dur_agent_setup: float | None
    dur_agent: float | None
    dur_verifier: float | None
    has_trajectory: bool = False
    # The resolved agent version recorded in agent_info.
    agent_version: str = ""
    # The agent the trial's own result.json names (agent_info.name). A job
    # config written with defaults left out names no agent when the agent is
    # Harbor's default (oracle); the trials still say who ran.
    agent_info_name: str = ""
    reasoning_effort: str = ""
    # The environment the trial's own result.json records (`config.environment
    # .type`, e.g. "docker") — the job-level config does not carry it.
    env_type: str = ""
    has_trace: bool = False
    # Rate-limit records the agent's own log carries (`count_rate_limits`);
    # on a standard run, its calls refused with 429.
    # None when the trial has no `agent/gateway.log`: not measured, not zero.
    n_rate_limited_retries: int | None = None
    # How many times the runner retried this attempt after an infrastructure or
    # agent failure before this, its last try (the standard's --retries:
    # `standard.retries`). 0 when it did not, or does not say: Harbor retries
    # under the trial's own name and keeps no count in it.
    n_retries: int = 0
    # A try a person asked for after the run ended (``standard.rerun``: by
    # "hand", ``at``, ``reason``, the result it ``replaced``); {} for every
    # other try.
    rerun: dict = field(default_factory=dict)
    # What the tries before this one cost, summed: kept in the job's
    # `retried/` (`tries`), never a trial of their own, but paid for all the
    # same, so the job's cost of all tries counts them
    # (`Job.total_cost_all_tries_usd`). None when none recorded a cost.
    retried_cost_usd: float | None = None
    # A graded verdict (an F1, partial credit), beside the pass or fail the
    # reward says: the runner records it when its benchmark scores that way.
    # A benchmark that gives a score and no pass or fail leaves the reward
    # out: the trial is then scored, not resolved or failed.
    score: float | None = None
    # How many parts that score is the mean of (the questions of a
    # conversation), when the benchmark scores an item part by part; each
    # part is in verifier/parts.json. None: the score is the item's own.
    n_parts: int | None = None
    # Those parts' scores by the field the benchmark breaks its score down by
    # (a question's category): {value: [sum of scores, parts]}, a part with no
    # score counting nothing, as in the trial's own mean; and that field's word.
    part_groups: dict = field(default_factory=dict)
    parts_by: str = ""
    # A second score beside that one, never in its place - an experiment
    # judge's share of answers right - with its label and how many parts it is
    # over: {label, score, n}. Empty when the trial has none.
    complement: dict = field(default_factory=dict)
    # Names of the tests that failed.
    f2p_failures: list = field(default_factory=list)
    p2p_failures: list = field(default_factory=list)
    # Absolute clocks. `phases` maps a Harbor phase name
    # (environment_setup, agent_setup, agent_execution, verifier) to its
    # (started, finished) pair; a phase the run never recorded is absent, so a
    # reader sees nothing rather than a zero-length span.
    started_at: datetime | None = None
    finished_at: datetime | None = None
    phases: dict = field(default_factory=dict)
    # How fast its model answered, over its calls (`agent_result.latency`, a standard trial's): each of `LATENCY`
    # as {n, mean, p50, p99} in seconds over the calls that measured it, and `unmeasured`, the answered calls
    # with no `ttft`. {} when the trial records none.
    latency: dict = field(default_factory=dict)
    # Its model usage by who called (`standard.roles` of a standard trial), by `ROLES` key: `calls`, `input`, `output`
    # and `cached` tokens, `cost_usd` (None when not recorded) and `latency` as above. A role that made no call
    # has no entry; {} when the trial records none.
    roles: dict = field(default_factory=dict)
    # The run's network tier and the grants of this unit it narrowed (`standard.network` of a standard trial:
    # `tier`, `narrowed`); {} for a run with no tier. What its proxies let through and refused is read when the
    # trial is shown (`traffic`).
    network: dict = field(default_factory=dict)
    # What ended the agent's work on a standard trial (`_ended_by`): `agent`,
    # `done`, `fail`, `steps`, `time`, `calls` or `end`, or the benchmark's own
    # word for it; "" when it says none.
    ended_by: str = ""
    # The unit a standard trial ran, as its benchmark names it (`standard.unit`): its task
    # name turns a `/` into `-`, so two units can share one name. None when the trial records none or an empty one.
    unit: str | None = None
    # The driver's task key for means over groups of scored units; absent in older records.
    score_group: str | None = None
    # The benchmark and its version as the trial's own record says them (`standard.benchmark`,
    # `standard.benchmark_version`): a merged job's own may be another's. "" when it records none, or one
    # redaction would change: two redacted names read alike.
    benchmark: str = ""
    benchmark_version: str = ""

    @property
    def ended_label(self) -> str:
        return ENDED_LABELS.get(self.ended_by, self.ended_by)

    @property
    def network_tier(self) -> str:
        """The run's network tier as a page names it; "" for a run with none."""
        return network_requirements.named(self.network)

    @property
    def narrowed(self) -> list:
        """The grants of its unit the run's network tier narrowed, as a page names each."""
        return [network_requirements.GRANTS[g] for g in self.network.get("narrowed") or [] if g in network_requirements.GRANTS]

    @property
    def by_role(self) -> list:
        """Its model usage by who called, a row a role (`by_role`); [] when its agent alone called."""
        return by_role([self])

    @property
    def ended_tag(self) -> str:
        """What cut the agent's work short, for a tag: "" for a normal end and for a reason too long for one."""
        return "" if self.is_infra or self.ended_by in ("agent", "done", "fail") or len(self.ended_label) > ENDED_CHARS else self.ended_label

    @property
    def stop_reason(self) -> str:
        """The benchmark's own reason when it is too long for a tag."""
        return self.ended_label if len(self.ended_label) > ENDED_CHARS else ""

    @property
    def key(self) -> str:
        """The trial within its job's identity (Job.uid): its name; a try under
        ``retried/``, the name of the attempt it is a try of."""
        if os.path.basename(os.path.dirname(self.dir)) == "retried":
            return re.sub(r"\.try-\d+$", "", self.trial_name)
        return self.trial_name

    @property
    def dur_phases(self) -> float:
        """Sum of the four phases Harbor breaks out."""
        return sum(
            v or 0
            for v in (self.dur_env, self.dur_agent_setup, self.dur_agent, self.dur_verifier)
        )

    @property
    def dur_other(self) -> float:
        """Trial time Harbor doesn't attribute to a phase.

        Image pull, container start and teardown, artifact collection. Clamped
        at 0: if the phases ever exceed the total — clock skew, or phases that
        overlap — a negative value would corrupt the bar's geometry silently
        rather than showing an error.
        """
        return max(0.0, (self.dur_total or 0) - self.dur_phases)

    @property
    def is_regression(self) -> bool:
        """The patch broke tests that were passing before it was applied."""
        return self.p2p_fail > 0

    @property
    def outcome_label(self) -> str:
        return classify.LABELS.get(self.outcome, self.outcome)

    @property
    def score_band(self) -> str | None:
        """A scored trial's band (``classify.score_band``); None for every other outcome."""
        return classify.score_band(self.score) if self.outcome == classify.SCORED else None

    @property
    def vocab(self):
        """The dataset's own names for its checks — see `verifier.Vocabulary`."""
        return verifier.vocabulary_for(self.source)

    @property
    def is_infra(self) -> bool:
        return self.outcome in classify.INFRA_OUTCOMES

    @property
    def trajectory_path(self) -> str:
        return os.path.join(self.dir, "agent", "trajectory.json")

    @property
    def trace_path(self) -> str:
        """The timing sidecar, written beside the trajectory when captured."""
        return os.path.join(self.dir, "agent", DEFAULT_TRACE_NAME)

# Harbor's control agents. Neither calls a model: `oracle` applies the task's
# gold patch, `nop` does nothing. Their zero tokens and zero cost are true
# measurements, not missing ones.
CONTROL_AGENTS = {"oracle", "nop"}


@dataclass
class Job:
    job_id: str
    dir: str
    model_name: str
    dataset: str
    n_tasks: int
    started_at: datetime | None
    finished_at: datetime | None
    trials: list = field(default_factory=list)  # list[Trial]
    agent_name: str = ""       # e.g. "claude-code", "opencode"
    reasoning_effort: str = ""
    # Harbor's own bookkeeping from the job-level result.json stats block.
    # n_running/n_pending distinguish a finished run from one still going —
    # without them an in-progress sweep reads as a run full of misses.
    n_total_trials: int = 0
    n_errored_trials: int = 0
    n_running_trials: int = 0
    n_pending_trials: int = 0
    n_retries: int = 0
    preparing: bool = False    # launched, no result.json yet — see is_preparing_job_dir
    # The agent version a try kept in ``retried/`` records, read when no trial records one: a re-run under way has
    # set every trial it runs again aside there (``agent_version``). "" otherwise.
    kept_agent_version: str = ""
    # The dataset path exactly as the config recorded it (may be relative to
    # wherever harbor ran, and empty for registry fetches). Kept because it's
    # the only lead for finding the checkout — and its gold patches — locally.
    dataset_path: str = ""
    # The `harbor run` invocation reconstructed from this job's recorded
    # config — what a copy-and-rerun needs. Empty when config.json is absent.
    harbor_command: str = ""
    #: the Harbor fork version the job recorded in its lock.json (`harbor.version`),
    #: and whether that Harbor was an editable checkout — what actually ran,
    #: as distinct from what a recipe intended; "" when the tree carries none
    harbor_version: str = ""
    harbor_editable: bool | None = None
    #: a job whose config names `runner`: its runner and resolved upstream
    #: commit, in place of Harbor metadata
    runner: str = ""
    runner_commit: str = ""
    runner_judge: str = ""          # the benchmark's own judge, as the run named it: "official gpt-4o · evaluate_qa.py"
    questions_from: str = ""        # a runner's recipe dataset: the items every arm answers, a control's with a file of its own included
    runner_items: list = field(default_factory=list)   # what the runner calls one item and many, from its definition: ["question", "questions"]
    # A Nullius standard job that ran one of its benchmark's declared controls
    # (config ``standard.control``): who wrote it - official, adapter, nullius.
    # "" for every other job.
    control_source: str = ""
    # A Nullius standard job (config ``standard``): its trials are written as each unit ends.
    standard: bool = False
    # The retries a Nullius standard job allowed each attempt (config
    # ``standard.retries``, its --retries); each attempt says how many it took
    # (Trial.n_retries). 0 for every other job: Harbor counts its retries for
    # the whole job only (``n_retries``).
    retries: int = 0
    # The launch a Nullius standard job was one shard of (config
    # ``standard.launch``): grouped by launches.group. "" for every other job.
    launch_id: str = ""
    # What a suite's member said of the listed tasks its benchmark no longer has
    # (config ``standard.suite.missing_line``), as the command printed it. "" for every other job.
    suite_missing: str = ""
    # The suite run the job was one member of (config ``standard.suite``): its
    # key, version, member and participant, and the members unsupported for
    # that participant (``unsupported``). Empty for every other job.
    suite: dict = field(default_factory=dict)
    # Source job names explicitly recorded by standard merge.
    merged_from: list[str] = field(default_factory=list)
    # The job's identity wherever its folder is (nullius.runs.uid), and whether it was
    # "declared" by its producer, "derived" from its files or is "pending" ("" uid).
    uid: str = ""
    uid_source: str = ""
    # The task set a Nullius standard job ran (config ``standard.task_set``): its name, its label (its name for a
    # job from before labels) and id, its benchmark, and ``units``, its number of ids. {} for every other job.
    task_set: dict = field(default_factory=dict)
    # A Nullius standard job planned on a whole and started on some of it (config ``standard.start_with``): how the
    # start was named, ``by`` count, file, set or ids (named one by one), and ``name`` (the file's, the set's label,
    # "the tasks chosen" for ids; "" for a count),
    # and ``units``, the start's number of units. {} for every other job: the plan is then the job's from the start.
    start_with: dict = field(default_factory=dict)
    # Each time chosen trials of a Nullius standard job were run again in it (``result.json`` ``reruns``,
    # ``standard/runner/rerun.py``): {at, reason, trials, replaced [{trial, unit, try, was, now}], begun [{trial, unit,
    # now}] and no_result [trial] when it had any, max_usd, spent_usd, unsettled_usd, stopped}, oldest first. [] for a job never
    # run again.
    reruns: list = field(default_factory=list)
    # How the job was launched, as its config.json recorded it with Harbor's
    # defaults filled in (launch_of). Empty when config.json is absent.
    launch: dict = field(default_factory=dict)
    # A run with a spending cap (a Nullius standard job's ``result.json``, ``budget``): the cap and what was
    # spent in USD, whether the cap stopped the run, the units it cut off and those never begun; a cap per unit
    # (``unit_max_usd``) and the units that reached it (``over_unit``). {} without one.
    budget: dict = field(default_factory=dict)
    # A Harbor job run with several agents or models (`-m a -m b`, or a config
    # listing several): each one's {name, model, effort}, which split_agents
    # turns into one view per agent. [] for a job of one agent.
    agents: list = field(default_factory=list)
    # What tells a Nullius standard run from another, as its records say it (identity_of): the benchmark, its
    # version and options, the agent, its version and options, the model, the provider, the serving providers
    # pinned and who served, the limits and the caps. A fact the job does not record is not a key. {} for
    # every other job.
    identity: dict = field(default_factory=dict)
    # A merge forced over jobs that differed or held foreign trials (`standard.merged_despite`): the job's
    # dataset is not surely each trial's.
    forced_merge: bool = False

    @property
    def configuration_name(self) -> str:
        """The upstream configuration recorded with this run, empty for other runs."""
        return self.identity.get("configuration", "")

    @property
    def model_label(self) -> str:
        """Configuration, served model and effective effort, shared by pages and commands."""
        name = self.configuration_name
        label = f"{name} ({self.model_name})" if name and name != self.model_name else self.model_name
        return label + (f" · effort {self.reasoning_effort}" if self.reasoning_effort else "")

    @property
    def agent_label(self) -> str:
        """Recorded setup name, otherwise the readable half of the agent id."""
        setup = self.identity.get("setup", {})
        if setup.get("label") and self.agent_name == setup.get("agent"):
            return setup["label"]
        if setup and self.agent_name == setup.get("name"):
            return setup.get("label") or "Benchmark pipeline"
        return self.agent_name.split(":")[-1] if self.agent_name else ""

    @property
    def kind(self) -> str:
        """'control' for Harbor's oracle/nop baselines, else 'agent'. A
        runner's arm is never Harbor's control, whatever it is called:
        a runner's `oracle` arm is its own ceiling, not a reference solution.
        A standard job is one when its config says it ran a declared control."""
        named = self.agent_label.lower() in CONTROL_AGENTS
        return "control" if named and (not self.runner or self.control_source) else "agent"

    @property
    def is_control(self) -> bool:
        return self.kind == "control"

    @property
    def n_planned(self) -> int:
        """How many trials the run set out to do — Harbor's own count when it
        recorded one, else the task count from the config."""
        return self.n_total_trials or self.n_tasks

    @property
    def n_tasks_run(self) -> int:
        """How many of the job's tasks have an attempt that ended: of ``n_tasks`` planned, for a job started on
        some of its plan (``start_with``) the tasks run so far."""
        return len({re.sub(r"(__u\d+)r\d+$", r"\1", t.trial_name) if self.standard else t.task_name
                    for t in self.trials})

    @property
    def is_running(self) -> bool:
        """Trials still executing or queued — the run isn't over yet."""
        return (self.n_running_trials + self.n_pending_trials) > 0

    @property
    def network_tier(self) -> str:
        """The run's network tier as a page names it, an allowlist with its entries; "" for a run with none."""
        return network_requirements.named(self.identity.get("network"))

    @property
    def narrowed(self) -> list:
        """Each grant the run's network tier narrowed, as a page and the command say it, with how many of its trials."""
        return [f"{network_requirements.GRANTS[g]} ({n} trial{'' if n == 1 else 's'})" for g, n in narrowed_in(self.trials).items()]

    @property
    def by_role(self) -> list:
        """Its trials' model usage by who called, a row a role (`by_role`); [] when their agents alone called."""
        return by_role(self.trials)

    @property
    def harbor_label(self) -> str:
        """The recorded Harbor: version, and `editable` when the lock says the
        checkout was — a development Harbor, not a release; empty when unrecorded."""
        if not self.harbor_version:
            return ""
        return self.harbor_version + (" · editable checkout" if self.harbor_editable else "")

    @property
    def is_preparing(self) -> bool:
        """Launched, not started: Harbor has written the job's config and
        nothing else yet — no result record, no trial."""
        return self.preparing

    @property
    def state(self) -> str:
        """``preparing`` → ``running`` → ``finished``, for a badge."""
        return "preparing" if self.preparing else "running" if self.is_running else "finished"

    @property
    def agent_version(self) -> str:
        """The resolved agent version, taken from the first trial that has one, else from a try kept in ``retried/``."""
        return next((t.agent_version for t in self.trials if t.agent_version), "") or self.kept_agent_version

    @property
    def vocab(self):
        """The check vocabulary of the dataset this job ran, from its trials.

        Every job on disk runs one dataset, so the first trial that names its
        checks speaks for the run. A job of only unknown datasets gets the
        empty vocabulary.
        """
        for t in self.trials:
            v = t.vocab
            if v.gained or v.held or v.has_patch:
                return v
        return verifier.GENERIC_VOCABULARY

    @property
    def duration_min(self) -> float | None:
        if self.started_at and self.finished_at:
            return (self.finished_at - self.started_at).total_seconds() / 60.0
        return None

    @property
    def counts(self) -> dict:
        c = {k: 0 for k in classify.ORDER}
        for t in self.trials:
            c[t.outcome] = c.get(t.outcome, 0) + 1
        return c

    @property
    def total_input_tokens(self) -> int:
        return sum(t.n_input_tokens or 0 for t in self.trials)

    @property
    def total_output_tokens(self) -> int:
        return sum(t.n_output_tokens or 0 for t in self.trials)

    @property
    def total_cache_tokens(self) -> int:
        return sum(t.n_cache_tokens or 0 for t in self.trials)

    @property
    def total_cost_usd(self):
        """The trials' costs, each its last try's, as the tokens and the
        results are; None when none reported a cost."""
        costs = [t.cost_usd for t in self.trials if t.cost_usd is not None]
        return sum(costs) if costs else None

    @property
    def total_cost_all_tries_usd(self):
        """``total_cost_usd`` and the costs of the tries the trials replaced
        (``Trial.retried_cost_usd``), paid for all the same; None when none
        reported a cost."""
        costs = [c for t in self.trials for c in (t.cost_usd, t.retried_cost_usd) if c is not None]
        return sum(costs) if costs else None

    @property
    def mean_score(self):
        """The mean of the trials' graded scores, None when none was graded.
        A trial scored part by part weighs as many as it has: the mean is
        then over every part - every question, not every conversation - which
        is the number a paper that scores questions reports."""
        scored = [(t.score, t.n_parts or 1) for t in self.trials if t.score is not None]
        return sum(s * n for s, n in scored) / sum(n for _, n in scored) if scored else None

    @property
    def score_bands(self):
        """The scored trials by band (``classify.score_bands``): None when none has a score, or any trial's is off the scale."""
        if any(t.score is not None and classify.score_band(t.score) is None for t in self.trials):
            return None
        return classify.score_bands([t.score for t in self.trials if t.outcome == classify.SCORED])

    @property
    def score_summary(self):
        """Additional score means and best-of-K, shared by the page and command."""
        from . import attempts
        if not self.scored_only:
            return None
        repeat = (self.identity.get("limits") or {}).get("repeat")
        return attempts.score_summary([(t.unit if t.unit is not None else t.task_name, t.score_group,
                                        None if t.exception_type else t.score) for t in self.trials], repeat)

    @property
    def complement(self) -> dict:
        """The trials' second score (``Trial.complement``), weighed by its parts as ``mean_score`` is:
        {label, score, n, why when every trial says the same}; empty when no trial has one. Trials whose labels differ give none."""
        got = [t.complement for t in self.trials if t.complement]
        if not got or len({c["label"] for c in got}) > 1:
            return {}
        n = sum(c["n"] for c in got)
        why = {c.get("why") for c in got}
        return {"label": got[0]["label"], "score": sum(c["score"] * c["n"] for c in got) / n, "n": n,
                **({"why": why.pop()} if len(why) == 1 and None not in why else {})}

    @property
    def mean_score_planned(self):
        """The mean score over every trial the run planned (``n_planned``), a
        trial with no score - one that ended on an error, one never run -
        counting 0; each trial contributes its own score regardless of part
        counts. ``mean_score`` keeps its part weighting. None when no trial
        was scored."""
        if self.mean_score is None:
            return None
        return sum(t.score for t in self.trials if t.score is not None) / max(self.n_planned, len(self.trials))

    @property
    def score_by_group(self) -> list:
        """The mean score by the field the benchmark breaks it down by - a
        question's category - over every part of every trial: [{group, mean,
        n}], in the order the values sort (numbers as numbers); [] when no
        trial was scored that way."""
        total = {}
        for t in self.trials:
            for g, (s, n) in (t.part_groups or {}).items():
                acc = total.setdefault(g, [0.0, 0])
                acc[0] += s
                acc[1] += n
        key = lambda g: (0, float(g), "") if g.replace(".", "", 1).lstrip("-").isdigit() else (1, 0.0, g)
        return [{"group": g, "mean": s / n, "n": n} for g, (s, n) in sorted(total.items(), key=lambda kv: key(kv[0])) if n]

    @property
    def parts_by(self) -> str:
        """The word for what the score is broken down by, '' when it is not."""
        return next((t.parts_by for t in self.trials if t.parts_by), "")

    @property
    def n_scored_parts(self):
        """How many parts the mean score is over, None when no trial has parts."""
        counts = [t.n_parts for t in self.trials if t.score is not None and t.n_parts]
        return sum(counts) if counts else None

    @property
    def scored_only(self) -> bool:
        """Scores and no pass or fail anywhere: the mean score is the
        headline, and the solve rates stay absent rather than 0% - also when
        a trial failed on an exception, which is a verdict of its own."""
        return any(t.score is not None for t in self.trials) and not any(t.reward is not None for t in self.trials)

    @property
    def n_regressions(self) -> int:
        """Trials whose patch broke previously-passing tests."""
        return sum(1 for t in self.trials if t.is_regression)

    @property
    def reports_regressions(self) -> bool:
        """Can this job's benchmark say whether anything broke?

        `is_regression` reads `p2p_fail`, which a benchmark with no reader for
        held checks leaves at 0 — indistinguishable from "nothing broke"
        unless the question of whether it was asked is kept separate. A job
        where some trial reported held checks at all can be counted; one where
        none did shows absence.
        """
        return any(t.p2p_pass or t.p2p_fail for t in self.trials)

    @property
    def n_resolved(self) -> int:
        return sum(1 for t in self.trials if t.outcome == classify.RESOLVED)

    @property
    def has_verdict(self) -> bool:
        """Did anything score this job?

        A trial's outcome is `unknown` only when it carries no verdict at all
        — no verifier report, no reward and no exception (`classify
        .from_verdict`). A standalone ATIF trajectory or an OTel export is
        nothing but such trials, and "nothing was scored"
        is a different claim from "everything scored missed": the rates
        below are `None` here, and the pages show absence rather than 0%.
        One verified trial is enough — from then on the unknowns stay in the
        denominator.
        """
        return any(t.outcome != classify.UNKNOWN for t in self.trials)

    @property
    def raw_solve_rate(self) -> float | None:
        """Resolved ÷ all trials; `None` when no trial carries a verdict."""
        if not self.trials or not self.has_verdict or self.scored_only:
            return None
        return self.n_resolved / len(self.trials)

    @property
    def adjusted_solve_rate(self) -> float | None:
        """Solve rate over trials that actually ran (excludes infra failures);
        `None` when no trial carries a verdict."""
        if not self.has_verdict or self.scored_only:
            return None
        eligible = [t for t in self.trials if not t.is_infra]
        return (self.n_resolved / len(eligible)) if eligible else None

    def task_id(self, trial) -> tuple | None:
        """A task wherever it ran: the benchmark and version the trial records, the job's dataset and the trial's raw unit.
        None when any is missing, or the dataset is not surely the trial's (another benchmark's job, a forced
        merge): its identity is unresolved and it matches nothing."""
        key = (trial.benchmark, trial.benchmark_version, self.dataset, trial.unit)
        if not all(key[:3]) or trial.unit is None or self.forced_merge or trial.benchmark != self.identity.get("benchmark"):
            return None
        return key

    @property
    def n_infra(self) -> int:
        return sum(1 for t in self.trials if t.is_infra)


class TaskRef(NamedTuple):
    """A trial's task, as Compare, feasibility and the task flags all key it (``task_ref``)."""
    key: object     # across runs: ``Job.task_id``; an unresolved standard trial's names its own job; else the task_base
    name: str       # as its job shows it: a standard trial's raw unit, else its task_base
    local: object   # within its job, where its flag is (``local_task``)
    shared: bool    # another job's trial can carry this key


def local_task(trial):
    """The trial's task within its job: its raw unit, as a tuple no task name equals, else its ``task_base``."""
    return trial.task_base if trial.unit is None else (trial.unit,)


def task_ref(job, trial) -> TaskRef:
    """The trial's task. A standard trial (its job's header says so, or its own record: a unit, a benchmark) matches
    another run's on its exact identity alone; unresolved, its key holds its job, and equals no other job's key and
    no resolved one. Any other trial keeps its ``task_base``."""
    local = local_task(trial)
    if not (job.standard or trial.unit is not None or trial.benchmark):
        return TaskRef(local, local, local, True)
    exact = job.task_id(trial)
    return TaskRef(exact or (None, job.dir, job.job_id, local), trial.unit or trial.task_base, local, exact is not None)


def task_selector(key) -> str:
    """A key of tasks (``TaskRef.key``, a Compare row's) as a URL carries it."""
    return hashlib.sha256(repr(key).encode()).hexdigest()[:16]


def shared_tasks(jobs) -> set:
    """The tasks every job ran, by ``Job.task_id``: a trial whose identity is unresolved is in none."""
    sets = [{job.task_id(t) for t in job.trials} - {None} for job in jobs]
    return set.intersection(*sets) if sets else set()


def is_preparing_job_dir(path: str) -> bool:
    """A job directory Harbor has created but not started: its job-level
    ``config.json`` (the one naming ``agents`` or ``datasets`` — a trial's names
    a ``task``) with no ``result.json`` yet. Everything between the launch and
    ``job.start`` looks like this on disk."""
    if os.path.isfile(os.path.join(path, "result.json")):
        return False
    cfg = verifier._read_json(os.path.join(path, "config.json"))
    return isinstance(cfg, dict) and ("agents" in cfg or "datasets" in cfg) and "task" not in cfg


def looks_like_job_dir(path: str) -> bool:
    """A ``result.json`` and either a trial that has one of its own or a live
    feed — or a job that has been launched and not started yet. Harbor writes a
    trial's ``result.json`` when the trial ends, so a job whose first trial is
    still running has none, but it has a feed: its ``events.jsonl`` is Harbor's own sign that the job is underway, so
    it counts. Before even that, the job-level ``config.json`` alone means
    *preparing* (see :func:`is_preparing_job_dir`). A bare ``result.json``
    still does not count.
    """
    if not os.path.isfile(os.path.join(path, "result.json")):
        return is_preparing_job_dir(path)
    if os.path.isfile(os.path.join(path, "events.jsonl")):
        return True
    return any(
        os.path.isdir(os.path.join(path, d))
        and os.path.isfile(os.path.join(path, d, "result.json"))
        for d in os.listdir(path)
    )


def through_links(root):
    """*root* as the system reaches it when a `..` in it goes up from where a link
    points: `local/via/..`, `via` linking to `pair/child`, is `pair`, never `local`.
    A `..` that reaches what its lexical parent is keeps the names spelt before it.
    Any other root, and one that is not a directory, comes back as given."""
    parts = os.fspath(root).split(os.sep)
    if os.pardir not in parts or not os.path.isdir(root):
        return root
    cur, moved = (os.sep if parts[0] == "" else ""), False
    for part in parts:
        if part in ("", os.curdir):
            continue
        if part != os.pardir:
            cur = os.path.join(cur, part)
            continue
        real, named = os.path.realpath(os.path.join(cur, part)), os.path.normpath(os.path.join(cur, part))
        if os.path.realpath(named) == real:
            cur = named
        else:
            cur, moved = real, True
    return cur if moved else root


def find_job_dirs(roots, strict=None) -> list[str]:
    """Return every job directory found under the given root paths.

    A root may itself be a job dir, or a parent containing job dirs (one level
    down). Duplicates are dropped in first-seen order. A root, or a folder in
    one, that cannot be searched is passed over (`unsearched` names the root). `strict`: for a reader
    that must know every job (who owns a judgement), a test on a folder's name:
    OSError when a root, or a folder in one whose name passes, cannot be
    searched (`uid.searched`) or is not there, so a hidden job is never taken for none.
    """
    found: list[str] = []
    seen: set[str] = set()

    def add(path: str) -> None:
        real = os.path.realpath(path)
        tidy = os.path.normpath(path)     # `pair/`, as a glob `pair/**` gives it, is `pair` to every reader,
        if os.path.realpath(tidy) == real:  # unless `..` after a link would make it another folder
            path = tidy
        if real not in seen:
            seen.add(real)
            found.append(path)

    for root in roots:
        if not os.path.isdir(root):
            if strict:                    # gone since its reader listed it: its jobs are unknown, never none
                raise FileNotFoundError(errno.ENOENT, os.strerror(errno.ENOENT), root)
            continue
        if strict:
            try:
                os.stat(os.path.join(root, "result.json"))
            except FileNotFoundError:
                pass
        try:
            if looks_like_job_dir(root):
                add(root)
            names = sorted(os.listdir(root))
        except OSError:
            if strict:
                raise
            continue
        for name in names:
            p = os.path.join(root, name)
            if strict and strict(name):
                job_uid.searched(p)
            try:
                if os.path.isdir(p) and looks_like_job_dir(p):
                    add(p)
            except OSError:
                if strict:
                    raise
    return found


def listable(folder: str) -> bool:
    """Whether *folder* can be listed: a folder without permission exists but hides its jobs."""
    try:
        with os.scandir(folder):
            return True
    except OSError:
        return False


def unsearched(roots) -> list:
    """Those of *roots* that are folders ``find_job_dirs`` cannot search (another user's, say): their jobs are unknown."""
    return [r for r in roots if os.path.isdir(r) and not listable(r)]


def _token_totals(res: dict) -> dict:
    """Token/cost totals for a trial, whichever shape Harbor wrote.

    Single-step trials carry one AgentContext on ``agent_result``; multi-step
    trials leave that null and record one per entry of ``step_results``.
    Mirrors Harbor's ``TrialResult.compute_token_cost_totals``: cost stays
    None unless some step actually reported one — "unpriced" and "free" are
    different claims.
    """
    if res.get("agent_result"):
        contexts = [res["agent_result"]]
    else:
        contexts = [
            sr.get("agent_result")
            for sr in res.get("step_results") or []
            if isinstance(sr, dict) and sr.get("agent_result")
        ]
    totals = {"n_input_tokens": 0, "n_output_tokens": 0, "n_cache_tokens": 0, "cost_usd": None}
    number = lambda v: type(v) in (int, float) and v >= 0          # a file may hold anything: a count is a number
    for ctx in contexts:
        if not isinstance(ctx, dict):
            continue
        for key in ("n_input_tokens", "n_output_tokens", "n_cache_tokens"):
            totals[key] += ctx[key] if number(ctx.get(key)) else 0
        if number(ctx.get("cost_usd")):
            totals["cost_usd"] = (totals["cost_usd"] or 0.0) + ctx["cost_usd"]
    return totals


def parse_trial(job_id: str, trial_dir: str) -> Trial | None:
    res = verifier._read_json(os.path.join(trial_dir, "result.json"))
    if not res:
        return None

    task_name = res.get("task_name", os.path.basename(trial_dir))
    task_base = task_name.split("/")[-1]
    exc = res.get("exception_info") or {}
    exc_type = exc.get("exception_type", "") or ""

    agent_res = _token_totals(res)
    ver_res = res.get("verifier_result") or {}
    reward = None
    if isinstance(ver_res, dict):
        reward = (ver_res.get("rewards") or {}).get("reward")

    # Older jobs record `source`; newer ones only carry it as the prefix of
    # a "<dataset>/<task>" task name. It selects the verifier loader and
    # reader, so it has to be resolved before the report is touched.
    source = res.get("source") or (task_name.rsplit("/", 1)[0] if "/" in task_name else "")

    report = verifier.load(source, trial_dir, task_base)
    verdict = verifier.read(source, report, reward)
    outcome = classify.from_verdict(exc_type, verdict)
    rewards = (ver_res.get("rewards") or {}) if isinstance(ver_res, dict) else {}
    score = rewards.get("score") if isinstance(rewards.get("score"), (int, float)) and not isinstance(rewards.get("score"), bool) else None
    part_groups, parts_by = {}, ""
    pj = verifier._read_json(os.path.join(trial_dir, "verifier", "parts.json"))
    if isinstance(pj, dict) and pj.get("by") and isinstance(pj.get("parts"), list):
        parts_by = str(pj["by"])
        for x in pj["parts"]:
            if isinstance(x, dict) and "group" in x:
                acc = part_groups.setdefault(str(x["group"]), [0.0, 0])
                acc[0] += x["score"] if isinstance(x.get("score"), (int, float)) and not isinstance(x.get("score"), bool) else 0.0
                acc[1] += 1
    # a score and no pass or fail, no exception: the benchmark measured it and gave no verdict to classify
    if outcome == classify.UNKNOWN and score is not None and reward is None and not exc_type:
        outcome = classify.SCORED

    traj_path = os.path.join(trial_dir, "agent", "trajectory.json")
    trace_path = os.path.join(trial_dir, "agent", "trace.json")

    phases = {}
    for name in ("environment_setup", "agent_setup", "agent_execution", "verifier"):
        block = res.get(name) or {}
        started, finished = _iso(block.get("started_at")), _iso(block.get("finished_at"))
        if started and finished:
            phases[name] = (started, finished)

    return Trial(
        job_id=job_id,
        dir=trial_dir,
        task_name=task_name,
        trial_name=res.get("trial_name", os.path.basename(trial_dir)),
        task_base=task_base,
        source=source,
        model_name=(res.get("agent_info", {}).get("model_info", {}) or {}).get("name", ""),
        agent_version=(res.get("agent_info") or {}).get("version") or "",
        reasoning_effort=str((((res.get("config") or {}).get("agent") or {}).get("kwargs") or {}).get("reasoning_effort") or ""),
        agent_info_name=str((res.get("agent_info") or {}).get("name") or ""),
        outcome=outcome,
        reward=reward,
        score=score,
        score_group=ver_res.get("group") if isinstance(ver_res.get("group"), str) else None,
        part_groups=part_groups,
        parts_by=parts_by,
        complement=_complement(ver_res),
        n_parts=(ver_res.get("parts") or {}).get("n") if isinstance(ver_res, dict) and isinstance(ver_res.get("parts"), dict)
        and isinstance((ver_res.get("parts") or {}).get("n"), int) and not isinstance((ver_res.get("parts") or {}).get("n"), bool) else None,
        exception_type=exc_type,
        exception_message=redact(exc.get("exception_message", "")),
        patch_exists=verdict.produced,
        patch_applied=verdict.usable,
        f2p_pass=verdict.gained_pass,
        f2p_fail=verdict.gained_fail,
        p2p_pass=verdict.held_pass,
        p2p_fail=verdict.held_fail,
        f2p_failures=list(verdict.gained_failures),
        p2p_failures=list(verdict.held_failures),
        n_input_tokens=agent_res.get("n_input_tokens") or 0,
        n_output_tokens=agent_res.get("n_output_tokens") or 0,
        n_cache_tokens=agent_res.get("n_cache_tokens") or 0,
        cost_usd=agent_res.get("cost_usd"),
        dur_total=_dur(
            {
                "started_at": res.get("started_at"),
                "finished_at": res.get("finished_at"),
            }
        ),
        dur_env=_dur(res.get("environment_setup")),
        dur_agent_setup=_dur(res.get("agent_setup")),
        dur_agent=_dur(res.get("agent_execution")),
        dur_verifier=_dur(res.get("verifier")),
        has_trajectory=os.path.isfile(traj_path),
        has_trace=os.path.isfile(trace_path),
        n_rate_limited_retries=count_rate_limits(os.path.join(trial_dir, "agent", "gateway.log"), isinstance(res.get("standard"), dict)),
        n_retries=_retries_of(res),
        rerun=_rerun_mark(res),
        retried_cost_usd=_retried_cost(trial_dir, _retries_of(res)),
        env_type=((res.get("config") or {}).get("environment") or {}).get("type", ""),
        started_at=_iso(res.get("started_at")),
        finished_at=_iso(res.get("finished_at")),
        phases=phases,
        ended_by=_ended_by(res, trial_dir),
        latency=_latency(said.get("latency") if isinstance(said := res.get("agent_result"), dict) else None),
        roles=_roles(res["standard"].get("roles")) if isinstance(res.get("standard"), dict) else {},
        network=_network(res["standard"].get("network")) if isinstance(res.get("standard"), dict) else {},
        unit=unit if isinstance(std := res.get("standard"), dict) and isinstance(unit := std.get("unit"), str) and unit else None,
        benchmark=b if isinstance(std, dict) and isinstance(b := std.get("benchmark"), str) and redact(b) == b else "",
        benchmark_version=v if isinstance(std, dict) and isinstance(v := std.get("benchmark_version"), str) and redact(v) == v else "",
    )


def tries(trial: Trial) -> list[tuple[int, Trial]]:
    """``(number, trial)`` for each try of an attempt, Try 1 first and
    ``trial``, its last and the one the job counts, last; [] when no try
    before it was kept. The standard moves each into the job's ``retried/``
    as ``<trial>.try-N`` before it runs the attempt again; Harbor keeps none.
    A try's ``trial_name`` is ``<trial>.try-N``: how a page addresses it."""
    if not trial.n_retries:
        return []
    job_dir, folder = os.path.split(trial.dir)
    out = []
    # a record's count is read, not trusted: a page addresses at most try 99 (two digits)
    for n in range(1, min(trial.n_retries, 99) + 1):
        t = parse_trial(trial.job_id, os.path.join(job_dir, "retried", f"{folder}.try-{n}"))
        if t:
            out.append((n, replace(t, trial_name=f"{trial.trial_name}.try-{n}")))
    return out + [(trial.n_retries + 1, trial)] if out else []


def harbor_command(cfg: dict, env_type: str = "") -> str:
    """Reconstruct the `harbor run` invocation a job's config.json records.

    Faithful to the file: only flags the harness actually recorded appear, so
    a copied command reruns what ran rather than what a form would suggest. The one
    outside fact is `--env`, which the job-level config does not carry; the
    caller passes it from a trial's recorded environment when it has one.

    A job that another harness produced records its own invocation under
    ``command`` and it is returned verbatim: reconstructing a ``harbor run``
    for a run Harbor never performed would print a line that cannot reproduce
    it. No Harbor
    config carries that key, so this cannot shadow a real one.
    """
    recorded = cfg.get("command")
    if isinstance(recorded, str) and recorded.strip():
        return recorded.strip()

    agents = cfg.get("agents") or [{}]
    agent = agents[0]
    name = agent.get("name", "")
    if not name:
        return ""

    # A recorded module:Class name does not reconstruct PYTHONPATH. The --agent value is what the job
    # recorded, verbatim.
    parts = ["harbor", "run"]

    n_tasks = 0
    datasets = cfg.get("datasets") or []
    if datasets:
        d0 = datasets[0]
        if d0.get("path"):
            parts += ["-p", shlex.quote(d0["path"])]
        elif d0.get("name"):
            ref = d0["name"] + (f"@{d0['version']}" if d0.get("version") else "")
            parts += ["-d", shlex.quote(ref)]
        n_tasks = d0.get("n_tasks") or 0

    if env_type:
        parts += ["--env", shlex.quote(env_type)]
    if agent.get("model_name"):
        parts += ["--model", shlex.quote(agent["model_name"])]
    parts += ["--agent", shlex.quote(name)]
    for key, value in (agent.get("kwargs") or {}).items():
        parts += ["--ak", shlex.quote(f"{key}={value}")]
    if n_tasks:
        parts += ["--n-tasks", str(n_tasks)]
    if cfg.get("n_concurrent_trials"):
        parts += ["--n-concurrent", str(cfg["n_concurrent_trials"])]
    if (cfg.get("retry") or {}).get("max_retries"):
        parts += ["--max-retries", str(cfg["retry"]["max_retries"])]
    return " ".join(parts)


# Harbor writes config.json with `exclude_defaults=True` (harbor/job.py,
# 0.22): a key it leaves out held Harbor's default, which is not the
# builder's (concurrency 4 and no retries here, 1 and 3 there). Read from
# harbor/models/job/config.py at 0.22; a launch says which ones it filled.
HARBOR_DEFAULTS = {"n_concurrent_trials": 4, "max_retries": 0, "n_attempts": 1, "timeout_multiplier": 1.0}
_PHASE_MULTIPLIERS = ("agent_timeout_multiplier", "agent_setup_timeout_multiplier",
                      "verifier_timeout_multiplier", "environment_build_timeout_multiplier")
# A launch carries only the name of a value filed under a name like these: it
# is a credential, and the record is embedded in the builder's page.
_SECRET_KEY = re.compile(r"(?:api[-_]?key|token|password|authorization|credential|secret)", re.I)
_TOKEN_COUNT_KEY = re.compile(r"^(?:(?:(?:max|min|num|n|total|input|output|prompt|completion|new)[-_])+tokens|token[-_](?:count|limit|budget))$", re.I)
# What a recipe can say; any other key a config recorded is named, not dropped.
_LAUNCH_TOP = {"job_name", "jobs_dir", "quiet", "debug", "agents", "datasets", "tasks", "retry",
               "n_concurrent_trials", "n_attempts", "timeout_multiplier", "environment", *_PHASE_MULTIPLIERS}
_LAUNCH_AGENT = {"name", "import_path", "model_name", "kwargs", "env"}
_LAUNCH_DATASET = {"path", "name", "version", "task_names", "exclude_task_names", "n_tasks"}


def _scrub(values, at: str = "") -> tuple:
    """(kept, secret names): string values redacted, credential-named ones left
    out - at any depth, since a kwarg may nest them (``llm_kwargs.api_key``,
    an MCP server's ``headers.Authorization``); a nested one is named by its path."""
    kept, secret = {}, []
    for key, value in (values if isinstance(values, dict) else {}).items():
        name = f"{at}{key}"
        if _SECRET_KEY.search(str(key)) and not _TOKEN_COUNT_KEY.fullmatch(str(key)):
            secret.append(name)
        else:
            kept[str(key)], inner = _scrub_value(value, name)
            secret += inner
    return kept, secret


def _scrub_value(value, at: str) -> tuple:
    if isinstance(value, str):
        return redact(value), []
    if isinstance(value, dict):
        return _scrub(value, at + ".")
    if isinstance(value, list):
        out, secret = [], []
        for i, v in enumerate(value):
            v, inner = _scrub_value(v, f"{at}[{i}]")
            out.append(v); secret += inner
        return out, secret
    return value, []


def launch_of(cfg: dict) -> dict:
    """How a job was launched, from its config.json: the agents with their
    models, kwargs and environment, the first dataset and its task filters,
    the limits and the timeout multipliers - Harbor's defaults filled in for
    the keys it left out (``defaulted`` names them), credential-named values
    left out (``secret`` names them per agent), and every recorded key a
    builder recipe has no field for named in ``unexpressed``. Empty for a
    config another harness wrote (``command``) and for no config at all."""
    if not isinstance(cfg, dict) or not cfg or cfg.get("command"):
        return {}
    unexpressed = sorted(k for k in cfg if k not in _LAUNCH_TOP)
    agents = []
    for i, a in enumerate(cfg.get("agents") or []):
        if not isinstance(a, dict):
            continue
        kwargs, secret = _scrub(a.get("kwargs"))
        env, secret_env = _scrub(a.get("env"))
        agents.append({"name": a.get("name") or a.get("import_path") or "", "model": a.get("model_name") or "",
                       "kwargs": kwargs, "env": env, "secret": secret + secret_env})
        unexpressed += [f"agents[{i}].{k}" for k in sorted(a) if k not in _LAUNCH_AGENT]
    datasets = [d for d in cfg.get("datasets") or [] if isinstance(d, dict)]
    d0 = datasets[0] if datasets else {}
    dataset = ({"path": redact(str(d0["path"]))} if d0.get("path") else
               {"name": str(d0["name"]), "version": str(d0.get("version") or "")} if d0.get("name") else {})
    unexpressed += [f"datasets[0].{k}" for k in sorted(d0) if k not in _LAUNCH_DATASET]
    unexpressed += [f"datasets[{i}]" for i in range(1, len(datasets))]
    retry = cfg.get("retry") if isinstance(cfg.get("retry"), dict) else {}
    unexpressed += [f"retry.{k}" for k in sorted(retry) if k != "max_retries"]
    environment = cfg.get("environment") if isinstance(cfg.get("environment"), dict) else {}
    unexpressed += [f"environment.{k}" for k in sorted(environment) if k != "type"]
    recorded = {"n_concurrent_trials": cfg.get("n_concurrent_trials"), "max_retries": retry.get("max_retries"),
                "n_attempts": cfg.get("n_attempts"), "timeout_multiplier": cfg.get("timeout_multiplier")}
    return {
        "agents": agents,
        "dataset": dataset,
        "tasks": len(cfg.get("tasks") or []),
        "task_names": [str(t) for t in d0.get("task_names") or []],
        "exclude_task_names": [str(t) for t in d0.get("exclude_task_names") or []],
        "n_tasks": d0.get("n_tasks") or None,
        **{k: (HARBOR_DEFAULTS[k] if v is None else v) for k, v in recorded.items()},
        **{k: cfg.get(k) for k in _PHASE_MULTIPLIERS},
        "environment": str(environment.get("type") or ""),
        "defaulted": [k for k, v in recorded.items() if v is None],
        "unexpressed": unexpressed,
    }


def _budget(b) -> dict:
    """A job's recorded spending cap, read leniently: {} unless it names a cap; an amount that is no number is
    None (not reported), never zero."""
    num = lambda v: v if isinstance(v, (int, float)) and not isinstance(v, bool) else None
    if not isinstance(b, dict) or not (num(b.get("max_usd")) or num(b.get("unit_max_usd"))):
        return {}
    names = lambda v: [str(x) for x in v] if isinstance(v, list) else []
    return {"max_usd": num(b.get("max_usd")), "spent_usd": num(b.get("spent_usd")), "unsettled_usd": num(b.get("unsettled_usd")),
            # only the run's cap stops a run: without one there is no stop to say
            "stopped": b.get("stopped") is True and num(b.get("max_usd")) is not None,
            "cut_off": names(b.get("cut_off")), "not_run": names(b.get("not_run")),
            "unit_max_usd": num(b.get("unit_max_usd")), "over_unit": names(b.get("over_unit")),
            # a merged job: its shards, and how many stopped at their share
            "shards": num(b.get("shards")) or 0, "shards_stopped": num(b.get("shards_stopped")) or 0}


def _options(values) -> dict:
    """A run's options as a page may show them: strings redacted at any depth
    (``_scrub``), and an option filed under a credential's name kept by its
    name with its value replaced. Token counts are not credentials."""
    out = {}
    for key, value in (values if isinstance(values, dict) else {}).items():
        hidden = _SECRET_KEY.search(str(key)) and not _TOKEN_COUNT_KEY.fullmatch(str(key))
        out[str(key)] = "[REDACTED]" if hidden else _scrub_value(value, str(key))[0]
    return out


def _served(v) -> dict:
    """Who served a job's calls (``result.json``'s ``served``): the calls by
    serving provider, those that named none, and for each pinned model
    whether the pin ``held`` (true, ``unknown``, or null with no call); {}
    when the job records none."""
    if not isinstance(v, dict):
        return {}
    count = lambda n: n if isinstance(n, int) and not isinstance(n, bool) and n >= 0 else None
    calls = {redact(str(k)): count(n) for k, n in v["calls"].items() if count(n) is not None} if isinstance(v.get("calls"), dict) else {}
    held = {redact(str(m)): h for m, h in v["held"].items() if h is True or h is None or h == "unknown"} if isinstance(v.get("held"), dict) else {}
    unnamed = count(v.get("unnamed")) or 0
    if not calls and not unnamed and not held:
        return {}
    return {"calls": calls, "unnamed": unnamed, **({"held": held} if held else {})}


def identity_of(cfg: dict, res: dict, agent_version: str = "") -> dict:
    """What tells a Nullius standard run from another, from its ``config.json``
    (``cfg``) and its ``result.json`` (``res``): the benchmark, its version and
    options; the agent as the run named it, the version its trials report
    (``agent_version``) and its options, defaults included, and each wheel of its definition's folder it was
    installed with (``wheels``: its path there and its sha256); the backend its units ran on and the network
    tier it held them to (``network``: ``tier``, an allowlist's ``allow``); the model; the
    provider, and a judge's or user simulator's own (``role_providers``); the serving providers pinned by model (``served_by``) and who
    served (``served``); and the limits in force: time limits by phase, turns,
    model calls, attempts of each unit, retries, units at a time, and the
    spending caps and resource constraints. A fact the job does not record is not a key, never an
    empty value, and a control that calls no model has no provider. {} for a
    job not of the standard. Every string is redacted."""
    std = cfg.get("standard") if isinstance(cfg, dict) and isinstance(cfg.get("standard"), dict) else {}
    if not std:
        return {}
    word = lambda v: redact(v) if isinstance(v, str) else ""
    number = lambda v: isinstance(v, (int, float)) and not isinstance(v, bool) and v > 0
    agents = cfg.get("agents") if isinstance(cfg.get("agents"), list) else []
    first = agents[0] if agents and isinstance(agents[0], dict) else {}
    out = {"benchmark": word(std.get("benchmark")), "benchmark_version": word(std.get("benchmark_version")),
           "benchmark_options": _options(std.get("benchmark_options")),
           "agent": word(std.get("plugged")), "agent_version": word(agent_version),
           "agent_options": _options(std.get("options")), "backend": word(std.get("backend")), "model": word(first.get("model_name"))}
    setup = std.get("setup") if isinstance(std.get("setup"), dict) else {}
    if setup.get("name") in ("original", "model"):
        out["setup"] = {k: word(setup.get(k)) for k in ("name", "answerer", "label", "agent") if word(setup.get(k))}
    out["configuration"] = word(setup.get("asked")) if setup.get("name") == "original" else ""
    out["reasoning"] = _options(std.get("reasoning"))
    # a control asks no model unless it has a judge or a simulated user; the provider it records is then a default
    asks = out["model"] or std.get("judge") or std.get("simulator") or std.get("kind") != "control"
    out["provider"] = word(std.get("provider")) if asks else ""
    out["role_providers"] = {r: word(std[r + "_provider"]) for r in ("judge", "simulator") if isinstance(std.get(r + "_provider"), str)}
    out["network"] = _network(std.get("network"))
    out["wheels"] = [{"path": word(x["path"]), "sha256": word(x["sha256"])}       # a file's name and its digest, or no row
                     for x in (std.get("wheels") if isinstance(std.get("wheels"), list) else [])
                     if isinstance(x, dict) and isinstance(x.get("path"), str) and x["path"].rpartition("/")[2]
                     and isinstance(x.get("sha256"), str) and x["sha256"]]
    pins = std.get("served_by") if isinstance(std.get("served_by"), dict) else {}
    out["served_by"] = {redact(str(m)): [word(s) for s in slugs if isinstance(s, str)]
                        for m, slugs in pins.items() if isinstance(slugs, list) and slugs}
    out["served"] = _served(res.get("served") if isinstance(res, dict) else None)
    timeouts = std.get("timeouts") if isinstance(std.get("timeouts"), dict) else {}
    budget = _budget(res.get("budget") if isinstance(res, dict) else None)
    whole = lambda v: v if number(v) and isinstance(v, int) else None
    retries = std.get("retries")
    limits = {"timeouts": {str(k): v for k, v in timeouts.items() if number(v)},
              "constraints": _options(std.get("constraints")),
              "max_turns": whole(std.get("max_turns")), "max_calls": whole(std.get("max_calls")),
              "repeat": whole(std.get("repeat")) if (whole(std.get("repeat")) or 0) > 1 else None,
              "retries": retries if type(retries) is int and retries >= 0 else None, "concurrency": whole(cfg.get("n_concurrent_trials")),
              "max_usd": budget.get("max_usd"), "unit_max_usd": budget.get("unit_max_usd")}
    out["limits"] = {k: v for k, v in limits.items() if v is not None and v != {}}
    return {k: v for k, v in out.items() if v not in ("", {}, [])}


def parse_job(job_dir: str, reuse=None, trials: bool = True) -> Job:
    """One job directory. ``reuse(trial_dir)``: a Trial already parsed from
    files that have not changed since (a workspace's cache, for a running
    job), or None to parse it. ``trials=False``: the job's own records only."""
    res = verifier._read_json(os.path.join(job_dir, "result.json")) or {}
    cfg = verifier._read_json(os.path.join(job_dir, "config.json")) or {}
    stats = res.get("stats") or {}

    agents = cfg.get("agents") or [{}]
    model = agents[0].get("model_name") or ""

    # Three config shapes in the wild: `datasets: [{path, n_tasks}]` for a
    # local checkout, `datasets: [{name, version, n_tasks}]` for a registry
    # fetch (no `path` key at all), and `tasks: [{name: "<dataset>/<task>"}]`
    # where the dataset is only a prefix.
    datasets = cfg.get("datasets") or []
    tasks = cfg.get("tasks") or []
    dataset_path = ""
    if datasets:
        d0 = datasets[0]
        dataset = dataset_path = d0.get("path", "")
        if not dataset:
            name, version = d0.get("name", ""), d0.get("version", "")
            dataset = f"{name}@{version}" if name and version else name
        n_tasks = d0.get("n_tasks") or 0
    elif tasks:
        prefixes = {
            t["name"].rsplit("/", 1)[0]
            for t in tasks
            if isinstance(t.get("name"), str) and "/" in t["name"]
        }
        dataset = prefixes.pop() if len(prefixes) == 1 else ("mixed" if prefixes else "")
        n_tasks = len(tasks)
    else:
        dataset, n_tasks = "", 0

    job = Job(
        job_id=os.path.basename(os.path.abspath(job_dir)),   # `pair/` and `pair/.` are `pair` too
        dir=job_dir,
        model_name=model,
        dataset=os.path.basename(dataset.rstrip("/")) if dataset else "",
        n_tasks=n_tasks,
        started_at=_iso(res.get("started_at")),
        finished_at=_iso(res.get("finished_at")),
        agent_name=agents[0].get("name", ""),
        reasoning_effort=str((agents[0].get("kwargs") or {}).get("reasoning_effort") or ""),
        n_total_trials=res.get("n_total_trials") or 0,
        n_errored_trials=stats.get("n_errored_trials") or 0,
        n_running_trials=stats.get("n_running_trials") or 0,
        n_pending_trials=stats.get("n_pending_trials") or 0,
        n_retries=stats.get("n_retries") or 0,
        preparing=is_preparing_job_dir(job_dir),
        # what a job recorded about itself is shown and copied verbatim, so a
        # key that leaked into a path or an importer's --command is scrubbed here
        dataset_path=redact(dataset_path),
    )

    with verifier.held():
        for name in sorted(os.listdir(job_dir)) if trials else ():
            sub = os.path.join(job_dir, name)
            if os.path.isdir(sub) and os.path.isfile(os.path.join(sub, "result.json")):
                t = (reuse(sub) if reuse else None) or parse_trial(job.job_id, sub)
                if t:
                    job.trials.append(t)
    kept = os.path.join(job_dir, "retried")
    if trials and not job.agent_version and os.path.isdir(kept):
        # a re-run moves each trial it runs again here before its new try has a result: the job's agent is the same
        for name in sorted(os.listdir(kept)):
            info = (verifier._read_json(os.path.join(kept, name, "result.json")) or {}).get("agent_info") or {}
            if info.get("version"):
                job.kept_agent_version = str(info["version"])
                break
    if not job.agent_name:
        # a config written with defaults left out names no agent for Harbor's default one; the trials do
        job.agent_name = next((t.agent_info_name for t in job.trials if t.agent_info_name), "")
    job.runner = str(cfg.get("runner_label") or cfg.get("runner") or "") if isinstance(cfg.get("runner"), str) else ""
    job.runner_commit = str(cfg.get("runner_commit") or "")[:12] if job.runner else ""
    job.runner_judge = str(cfg.get("runner_judge") or "") if job.runner else ""
    job.questions_from = str(cfg.get("questions_from") or "") if job.runner else ""
    words = cfg.get("runner_items") if job.runner else None
    job.runner_items = [str(w) for w in words[:2]] if isinstance(words, list) and len(words) >= 2 else []
    std = cfg.get("standard") if isinstance(cfg.get("standard"), dict) else {}
    ctl = std.get("control") if isinstance(std.get("control"), dict) else {}
    job.control_source = str(ctl.get("source") or "control") if ctl.get("name") == job.agent_label.lower() else ""
    job.launch_id = str(std.get("launch") or "")
    job.suite = std["suite"] if isinstance(std.get("suite"), dict) else {}
    job.suite_missing = str(job.suite["missing_line"]) if isinstance(job.suite.get("missing_line"), str) else ""
    merged = std.get("merged_from")
    job.merged_from = [s["job"] for s in merged if isinstance(s, dict) and isinstance(s.get("job"), str) and s["job"]] if isinstance(merged, list) else []
    ts = std.get("task_set") if isinstance(std.get("task_set"), dict) else {}
    job.task_set = ({"name": str(ts["name"]), "label": str(ts.get("label") or ts["name"]),
                     "id": str(ts.get("id") or ""), "benchmark": str(std.get("benchmark") or ""),
                     "units": len(ts["units"]) if isinstance(ts.get("units"), list) else 0}
                    if isinstance(ts.get("name"), str) and ts["name"] else {})
    sw = std.get("start_with") if isinstance(std.get("start_with"), dict) else {}
    if isinstance(sw.get("units"), list):
        src = sw.get("units_file") if isinstance(sw.get("units_file"), dict) else sw.get("task_set") if isinstance(sw.get("task_set"), dict) else {}
        by = "file" if sw.get("units_file") else "set" if sw.get("task_set") else "count" if "count" in sw else "ids"
        job.start_with = {"by": by, "units": len(sw["units"]),
                          "name": (str(src.get("label") or src.get("name") or "") if by == "set" else "the tasks chosen" if by == "ids"
                                   else str(src.get("name") or ""))}
    job.budget = _budget(res.get("budget"))
    job.identity = identity_of(cfg, res, job.agent_version)
    effort = job.identity.get("reasoning", {}).get(job.model_name)
    if isinstance(effort, str):
        job.reasoning_effort = effort
    job.forced_merge = bool(std.get("merged_despite"))
    job.reruns = _reruns(res)
    job.standard = bool(std)
    setup = std.get("setup") if isinstance(std.get("setup"), dict) else {}
    was = (std.get("benchmark_options") or {}).get("agent") if isinstance(std.get("benchmark_options"), dict) else None
    if setup and not setup.get("agent") and job.agent_name == setup.get("name") and isinstance(was, str):
        own = _own_agent_key(str(std.get("benchmark") or ""), was)       # a job from before: named as a new one is
        if own:
            job.agent_name = own
            for t in job.trials:
                t.agent_info_name = own
    job.retries = _retries_of(cfg)
    # a runner's job was never a `harbor run`: there is no command to rebuild
    job.harbor_command = "" if job.runner else redact(harbor_command(
        cfg, next((t.env_type for t in job.trials if t.env_type), "")))
    job.launch = launch_of(cfg)
    if len(agents) > 1 and not job.runner:
        job.agents = [{"name": a.get("name") or a.get("import_path") or "", "model": a.get("model_name") or "",
                       "effort": str((a.get("kwargs") or {}).get("reasoning_effort") or ""),
                       "command": redact(harbor_command(dict(cfg, agents=[a]),
                                                        next((t.env_type for t in job.trials if t.env_type), "")))}
                      for a in agents if isinstance(a, dict)]
    lock = verifier._read_json(os.path.join(job_dir, "lock.json")) or {}
    harbor = lock.get("harbor") if isinstance(lock.get("harbor"), dict) else {}
    job.harbor_version = str(harbor.get("version") or "")
    job.harbor_editable = harbor.get("is_editable") if isinstance(harbor.get("is_editable"), bool) else None
    job.uid, job.uid_source = job_uid.of(job_dir, cfg, res)
    return job


def _own_agent_key(bench: str, upstream: str) -> str:
    """The key of the benchmark's own agent the upstream names ``upstream`` (its ``agents.json``,
    ``start.driver.agent``); empty for a benchmark without, or a name none has."""
    from nullius.standard.contract import definitions          # the catalogue, read only for a job from before
    folder = definitions.entry_dir("benchmark", bench) if re.fullmatch(r"[a-z][a-z0-9-]{0,39}", bench) else None
    path = os.path.join(folder, definitions.AGENTS_FILE) if folder else ""
    return _own_keys(path, os.path.getmtime(path)).get(upstream, "") if path and os.path.isfile(path) else ""


@functools.lru_cache(maxsize=16)
def _own_keys(path: str, mtime: float) -> dict:
    rows = (verifier._read_json(path) or {}).get("agents")
    return {e["start"]["driver"]["agent"]: k for k, e in rows.items()
            if isinstance(e, dict) and isinstance((e.get("start") or {}).get("driver"), dict) and "agent" in e["start"]["driver"]} \
        if isinstance(rows, dict) else {}


def _agent_of(t, agents: list) -> int:
    """Which of a job's agents ran trial ``t``: by its model, then its name."""
    def named(a):
        return t.agent_info_name and t.agent_info_name in (a["name"], a["name"].split(":")[-1])
    by_model = [i for i, a in enumerate(agents) if a["model"] == t.model_name]
    if len(by_model) == 1:
        return by_model[0]
    pool = by_model or list(range(len(agents)))
    named_pool = [i for i in pool if named(agents[i])]
    pool = named_pool or pool
    if len(pool) == 1:
        return pool[0]
    exact = [i for i in pool if agents[i]["effort"] == t.reasoning_effort]
    return exact[0] if len(exact) == 1 else -1


def split_agents(jobs: list) -> list:
    """A Harbor job of several agents or models as one view per agent, in
    their config's order: each its own trials, rate, control or not, and
    command. A
    view's id is the job's with the agent after ``~``; its trials link to it.
    Harbor's job-level counts are shared evenly; the rest is the view's own."""
    out = []
    for job in jobs:
        if len(job.agents) < 2:
            out.append(job)
            continue
        k = len(job.agents)
        groups = {i: [] for i in range(k)}
        for t in job.trials:
            groups.setdefault(_agent_of(t, job.agents), []).append(t)
        labels = set()
        for i, a in enumerate(job.agents):
            label = re.sub(r"[^A-Za-z0-9._-]+", "-", f"{a['name'].split(':')[-1]}-{a['model']}".strip("-")) or str(i + 1)
            if label in labels:
                label += f"-{i + 1}"
            labels.add(label)
            vid = f"{job.job_id}~{label}"
            trials = [replace(t, job_id=vid) for t in groups[i]]
            out.append(replace(
                job, job_id=vid, model_name=a["model"], agent_name=a["name"], reasoning_effort=a["effort"],
                trials=trials, harbor_command=a["command"], agents=[],
                n_total_trials=job.n_total_trials // k if job.n_total_trials % k == 0 else len(trials),
                n_errored_trials=sum(1 for t in trials if t.exception_type),
                n_running_trials=job.n_running_trials // k + (i < job.n_running_trials % k),
                n_pending_trials=job.n_pending_trials // k + (i < job.n_pending_trials % k),
                n_retries=job.n_retries // k + (i < job.n_retries % k)))
        orphans = groups.get(-1)
        if orphans:                       # a trial of an agent the config does not list: kept, under the job's own id
            out.append(replace(job, trials=orphans, agents=[]))
    return out


def views_of(jobs, folder: str, within: str = "") -> list[tuple]:
    """The views ``split_agents`` made of each job folder named ``folder``, in
    its config's order, as ``(view, opens)``: ``opens`` when the view's id
    finds that view, the first of ``jobs`` (in the order the folders are found)
    with it, and no other job. ``within``: that folder's alone."""
    first = {}
    for j in jobs:
        first.setdefault(j.job_id, j)
    real = os.path.realpath(within) if within else ""
    return [(j, first[j.job_id] is j) for j in jobs if j.job_id.rpartition("~")[0] == folder
            and os.path.basename(os.path.abspath(j.dir)) == folder and (not real or os.path.realpath(j.dir) == real)]


def view_of_trial(views, trial_name: str):
    """Of ``views_of``, the view that holds ``trial_name`` when exactly one
    does and its id opens it; else None."""
    held = [(v, opens) for v, opens in views if any(t.trial_name == trial_name for t in v.trials)]
    return held[0][0] if len(held) == 1 and held[0][1] else None


def load_all(roots, newest_first: bool = True) -> list[Job]:
    """``newest_first`` False: in the order the folders are found, the order
    in which, as on the pages, the first job of an id is the one it names."""
    jobs = split_agents([parse_job(d) for d in find_job_dirs([through_links(r) for r in roots])])
    return newest(jobs) if newest_first else jobs


def newest(jobs: list) -> list:
    """``jobs`` sorted newest first, in place."""
    # Compared as epoch numbers, not datetimes: a job whose
    # result.json never got a started_at (a crashed run) yields None, and
    # datetime.min is naive where parsed stamps are aware — mixing the two
    # in one sort raises. -inf sorts the undated to the end instead.
    jobs.sort(
        key=lambda j: j.started_at.timestamp() if j.started_at else float("-inf"),
        reverse=True,
    )
    return jobs
