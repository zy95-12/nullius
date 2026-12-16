"""The Leaderboard's numbers as the page's ``board.js`` prints them, and competition ranking."""
from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal

from nullius import NO_VALUE
from nullius.runs import parse

MEASURES = (("steps", "Steps"), ("time", "Time"), ("calls", "Tool calls"), ("cost", "Cost"))


def percent(value):
    if value is None:
        return NO_VALUE
    # Match the page's toFixed(1), including binary-float values just off a tie.
    rounded = _half_up(100 * value, 1)
    return f"{rounded:f}".rstrip("0").rstrip(".") + "%" if rounded else "0%"


def headline(value):
    """A row's lead, Overall or its Suite line, always with one decimal, as the page's ``fixed1``."""
    return f"{_half_up(100 * value, 1)}%" if value is not None else NO_VALUE


def _half_up(value, places):
    """``value`` at ``places`` decimals, a tie up, as JavaScript's ``toFixed`` and ``Math.round`` read a float."""
    return Decimal(value).quantize(Decimal(1).scaleb(-places), ROUND_HALF_UP)


def _figures(value, n):
    """``value`` to ``n`` significant figures, as JavaScript's ``toPrecision``."""
    exact = Decimal(value)
    if not exact:
        return exact
    rounded = _half_up(value, n - 1 - exact.adjusted())
    return rounded if rounded.adjusted() == exact.adjusted() else _half_up(value, n - 2 - exact.adjusted())


def amount(field, value):
    """A measure per attempt as the page's ``amount``: a time in minutes and seconds, a cost in dollars, a count whole."""
    if value is None:
        return NO_VALUE
    if field == "cost":      # a cost keeps two figures below ten cents, so $0.0042 and $0.0078 read apart
        return f"${_half_up(value, 2)}" if value >= .1 or value == 0 else "<$0.0001" if value < .0001 else f"${_figures(value, 2)}"
    whole = int(_half_up(value, 0))
    # a time is rounded to the second before it is split, so 119.6 s reads 2m 00s
    return parse.took(whole) if field == "time" else str(whole)


def weight(value):
    """A weight to three significant figures, as the page's ``Number(w.toPrecision(3))``."""
    return f"{_figures(value, 3).normalize():f}"


def level(value):
    """A score as ranks and orders compare it: two means that differ only in their last bits, by the order they
    were summed in, are the same score."""
    return round(value, 12) if isinstance(value, float) else value


def competition(rows, value):
    """Competition ranks (1, 1, 3) by a value, compared as ``level`` reads it; a row without one has no rank."""
    eligible = sorted((r for r in rows if value(r) is not None), key=lambda r: (-level(value(r)), r["name"], r["key"]))
    ranks, previous, assigned = {}, None, None
    for i, row in enumerate(eligible, 1):
        if level(value(row)) != previous:
            assigned = i
        ranks[row["key"]], previous = assigned, level(value(row))
    return ranks
