"""Template filters, the context every page renders with, and the pages for a 404 and a 500."""
from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from pathlib import Path

from flask import g, jsonify, render_template, request, url_for
from markupsafe import Markup

from nullius import NO_VALUE, ondisk, providers
from nullius.judge import client as judge_client
from nullius.runs import classify, parse
from nullius import workspace
from nullius.standard.calls import ledger
from nullius.traces import breakdown, trace
from nullius.standard.contract import ports, definitions

from .core import app
from . import shared


AGENT_MARKS = json.loads((Path(app.static_folder) / "catalogue/agents/marks.json").read_text())


def agent_mark_url(key: str) -> str:
    """An agent's mark (``key`` with or without its ``@version``): its static URL, with the sprite's symbol after
    ``#`` when it is one; "" without a mark."""
    path, _, symbol = (AGENT_MARKS.get(key.split("@")[0]) or "").partition("#")
    return path and url_for("static", filename=path) + ("#" + symbol if symbol else "")


KIT_ICONS = {
    "agent-task-v1": "kit-task", "agent-workspace-v1": "folder",
    "agent-tools-v1": "wrench", "agent-conversation-v1": "kit-conversation",
    "agent-search-v1": "search", "agent-computer-v1": "monitor",
    "cap-memory-v1": "database",
}


def kit_icon(key: str) -> str:
    """The shared icon for a conformance kit."""
    return "#i-" + KIT_ICONS.get(key, "kit")


def module_mark_url(key: str) -> str:
    """A Module's bundled upstream logo, when available."""
    return url_for("static", filename="catalogue/modules/mem0.png") if key.split("@")[0] == "mem0" else ""


@app.template_filter("kind_name")
def kind_name(kind):
    return trace.kind_name(kind)


@app.template_filter("category_name")
def category_name(key):
    return breakdown.category_name(key)


@app.template_filter("pct")
def _pct(value):
    return NO_VALUE if value is None else f"{value * 100:.0f}%"


@app.template_filter("score")
def _score(value):
    """Two decimals, and more for a score between 0 and 1 that two would print as 0.00 or 1.00 (0.996)."""
    if not 0 < value < 1:
        return f"{value or 0:.2f}"
    for digits in range(2, 101):
        text = f"{value:.{digits}f}"
        if 0 < float(text) < 1:
            return text
    # Beyond toFixed's precision limit, keep the round-trip value in scientific notation.
    return re.sub(r"e([+-])0+", r"e\1", str(value))


@app.template_filter("count")
def _count(value):
    """A count, thousands apart (`parse.count`)."""
    return parse.count(value)


@app.template_filter("size")
def _size(value):
    """A size in bytes (`parse.size`)."""
    return parse.size(value)


@app.template_filter("runtime")
def _runtime(minutes):
    """A run's start to finish, to the second (`parse.took`)."""
    return NO_VALUE if minutes is None else parse.took(minutes * 60)


@app.template_filter("try_mark")
def _try_mark(t, job) -> str:
    """How a try a person asked for after the run ended is named: "first run, in a later run of the job" for a task of the plan
    a later run began (the job's run of that time lists it as begun), "run again by hand" otherwise."""
    base = re.sub(r"\.try-\d+$", "", t.trial_name)
    later = any(r["at"] == t.rerun.get("at") and base in {b["trial"] for b in r.get("begun") or []} for r in job.reruns)
    return "first run, in a later run of the job" if later else "run again by hand"


@app.template_filter("n_tasks")
def _n_tasks(trials) -> int:
    """How many tasks a standard job's trial names hold: a task's attempts (``<unit>__uNNNNrK``) count once."""
    return len({re.sub(r"(__u\d+)r\d+$", r"\1", t) for t in trials})


@app.template_filter("run_min")
def _run_min(job):
    """The minutes a job ran: its first run's start to finish, and each later run's in it (``Job.reruns``) added;
    None without the first run's times."""
    total = job.duration_min
    for r in job.reruns if total is not None else ():
        try:
            total += (datetime.fromisoformat(r["finished_at"]) - datetime.fromisoformat(r["at"])).total_seconds() / 60.0
        except (TypeError, ValueError):
            continue                                 # a later run whose times are not both recorded
    return total


@app.template_filter("hitrate")
def _hitrate(value):
    """Cache hit share. One decimal — two when rounding would claim 100%.

    99.97% is the signature of an Anthropic-style denominator;
    flattening it to 100.0% would hide exactly the artifact worth seeing.
    """
    if value is None:
        return NO_VALUE
    text = f"{value * 100:.1f}%"
    return f"{value * 100:.2f}%" if text == "100.0%" and value < 1 else text


@app.template_filter("share")
def _share(value):
    """A segment's share of the wall clock.

    Never a bare "0%" for time that was really spent: a span worth 40µs of a
    six-second run is 0.0007% and rounding it away would read as "not measured".
    """
    if value is None:
        return NO_VALUE
    if value <= 0:
        return "0%"
    if value < 1:
        return "<1%"
    return f"{value:.1f}%" if value < 10 else f"{value:.0f}%"


@app.template_filter("tokens")
def _tokens(value, kind="agent"):
    """Token count. For a control the zero is real, so render it as 0.

    For a real agent, 0/None means the run happened and we failed to capture
    it — that stays "–". Same glyph for both would make a control look broken
    and a broken measurement look deliberate.
    """
    if not value:
        return "0" if kind == "control" else NO_VALUE
    if value >= 1_000_000:
        return f"{value / 1_000_000:.2f}M"
    if value >= 1_000:
        return f"{value / 1_000:.1f}k"
    return str(value)


@app.template_filter("usd")
def _usd(value, kind="agent"):
    """Cost. A control genuinely spent $0.00; an agent with no figure shows –."""
    if value is None:
        return "$0.00" if kind == "control" else NO_VALUE
    return f"${value:.4f}" if value < 0.01 else f"${value:.2f}"


@app.template_filter("cap")
def _cap(value):
    """A spending cap as it was given, and what was spent of it: cents, and the digits past them it has
    ($0.395, $0.00005). The cost filter rounds to the cent, which would show a cap the run never had."""
    return "$" + ledger.usd(value)


@app.template_filter("dsname")
def _dsname(value, benchmark=""):
    return shared.dataset_title(value, benchmark)


@app.template_filter("agentname")
def _agentname(key):
    return shared.names().agent(key)


@app.template_filter("when")
def _when(value):
    """``parse.when`` in a ``<time>`` that ``static/when.js`` prints again in the browser's zone; a date alone, or
    what is no time, as it is."""
    at = parse.instant(value)
    if at is None:
        return parse.when(value)
    return Markup('<time datetime="{}">{}</time>').format(at.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), parse.when(at))


@app.template_filter("dt")
def _dt(value):
    return _when(value) if value else NO_VALUE


app.add_template_filter(parse.day, "day")


@app.template_filter("ts")
def _ts(value):
    """Sort key for a datetime column; missing values sort first."""
    return f"{value.timestamp():.0f}" if value else "-1"


@app.template_filter("phase")
def _phase(value):
    """Flex weight for a phase segment, or 0 when the phase is effectively nil.

    Harbor records a control's agent setup as 4.2e-05s: truthy, but a segment
    for it would cost a flex gap and a sub-pixel sliver. Anything under 0.05s
    paints nothing; its chip still says the time (`secs`).
    """
    value = value or 0
    return value if value >= 0.05 else 0


_secs = app.template_filter("secs")(parse.secs)


@app.template_filter("nsround")
def _nsround(value):
    """A duration for a chart's axis or headline: ``100ms``, not ``100.00ms``."""
    return re.sub(r"\.0+(?=\D|$)", "", _nsdur(value))


@app.template_filter("nsdur")
def _nsdur(value):
    """A span duration, scaled to its own magnitude.

    None is not zero: it means the span recorded one instant and has no known
    end. Rendering that as "0.00ms" would claim a measurement nobody made.
    """
    if value is None:
        return NO_VALUE
    # A unit hands over where its own figure would round to a thousand: "1.00ms", never "1000µs".
    if value < 1_000:
        return f"{value}ns"
    if value < 999_500:
        return f"{value / 1_000:.0f}µs"
    if value < 999_995_000:
        return f"{value / 1_000_000:.2f}ms"
    if value < 59_995_000_000:
        return f"{value / 1_000_000_000:.2f}s"
    # Hands over to `secs`'s scale at the same mark, so a trace covering an hour reads like the phase bar above it
    # instead of as "3600.00s".
    return parse.took(value / 1_000_000_000)


@app.template_filter("nsoff")
def _nsoff(value):
    """An offset from the start of the trace — always relative.

    Never render the absolute epoch nanoseconds these are derived from: the
    trace's own clock anchor exists precisely because the container clock and
    the host clock disagree, so an absolute instant is not the exact thing its
    19 digits imply. A difference between two stamps from the same clock is.
    """
    if value is None:
        return NO_VALUE
    if not value:
        return "0"          # the axis origin, not "+0ns"
    return "+" + _nsdur(value)


@app.template_filter("provider")
def _provider(value):
    """A judge record's provider by its name in the registry (``local``, an old name, read as ``custom``)."""
    return providers.label(judge_client._choice(value))


# The latency table's rows, a global so the macro that draws it reads them wherever it is imported, and its times
# as the commands print them.
app.jinja_env.globals["LATENCY"] = parse.LATENCY
app.jinja_env.globals["NO_VALUE"] = NO_VALUE
app.jinja_env.filters["lasted"] = parse.lasted


@app.context_processor
def _inject():
    return {
        "LABELS": classify.LABELS,
        "agent_marks": AGENT_MARKS,
        "agent_mark_url": agent_mark_url,
        "module_mark_url": module_mark_url,
        "kit_icon": kit_icon,
        "DESCRIPTIONS": classify.DESCRIPTIONS,
        "INFRA": classify.INFRA_OUTCOMES,
        "ORDER": classify.ORDER,
        "BANDS": classify.BANDS,
        "BAND_LABELS": classify.BAND_LABELS,
        "workspace": shared.STATE["workspace"],
        "record_workspace": None if g.get("error_page") else shared._record_workspace(),
        # For the rail's switcher: the most recent few, and a stable hue per
        # name so a workspace keeps its colour across pages and restarts.
        "workspaces": workspace.list_all(shared.WS_HOME)[:8],
        "ws_hue": lambda name: sum(ord(c) * (i + 7) for i, c in enumerate(name or "")) % 360,
        # The catalogue's two trees in the rail: one small JSON read, cached
        # on its mtime so a page does not re-read it.
        "nav_catalog": shared._catalog_cached(),
        "nav_kits": [{"key": p["kit"], "label": p["label"]}
                     for p in ports.PORTS.values() if p.get("kit")],
        "nav_definitions": {
            kind: sorted(({"key": d["key"], "label": d["label"], "example": bool(d.get("example"))}
                          for d in definitions.load(kind)[0]), key=lambda d: (not d["example"], d["label"].casefold()))
            for kind in ("agent", "module")
        },
        # The runs list's Columns menu; the template reads it by this name.
        "COLUMNS": shared.COLUMNS,
    }


def _error_page(title, status):
    if request.path.startswith("/api/v1"):      # a program reads JSON (web/api.py)
        return jsonify(error=title), status
    g.error_page = True     # an unknown ?workspace= may be what failed: the page does not read it again
    return render_template("error.html", title=title), status


@app.errorhandler(404)
def _not_found(_):
    return _error_page("Not found", 404)


@app.errorhandler(500)
def _server_error(_):
    return _error_page("Server error", 500)


@app.errorhandler(ondisk.Busy)
def _busy(e):
    """The profile's lock not had in time (``identity.held``): the page says to try again."""
    return _error_page(str(e), 503)
