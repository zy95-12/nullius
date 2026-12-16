## Traces, as this application renders them

The reader itself is `app/nullius/traces/trace.py`, with `spans.py` (the span tree,
grouping), `fold.py`, `breakdown.py` (time accounting) and `waterfall.py` (layout).

Four things about a rendered trace are load-bearing:

- **`totals` is displayed verbatim, never recomputed.** Spans nest, so summing
  them double-counts. The producer already resolved that.
- **One global axis.** Bars are placed against the whole trace, not their
  parent. Log-derived children really do start before their OTel parents, and
  a per-parent layout would have to clamp that away.
- **The axis is the instrumented window, not the run.** It is derived from the
  spans, so it fills the width no matter how little was captured — which is why
  a coverage gauge comes first.
- **`totals.wall_ns` is the execution window, not the trial total.** The trial
  also carries image pull, setup and the verifier; the phase bar covers those.

### Filtering a trace

The trial page can hide a label's spans or one call, each with its subtree. The filter lives in the query string
(`?hide=<label>&hide_span=<span id>`), the one definition of "which spans are in
this view": the page, its charts and the Perfetto export all read it.

Two rules:

- **The axis does not move.** It comes from the *unfiltered* spans, so hiding one
  leaves a gap instead of re-scaling the survivors — otherwise a filter looks
  like it changed the timings it was only asked to leave out. The coverage gauge
  is unchanged too: it describes the capture, not the view.
- **`totals` is still displayed verbatim.** The page shows no recomputed
  strip.

**Zooming is not filtering.** `?zoom=<span id>` re-bases the waterfall on one
subtree's own extent (`extent_of`, never clamped) and draws that subtree alone; spans outside it are left out, never
re-scaled in. It rides on `trace.Filter` so every filter link carries it, but it
hides nothing: the coverage gauge, `totals`, the breakdown and the charts are
exactly what the un-zoomed view shows.
Offsets in a zoomed view count from the zoomed span's start; the chip says where
that is in the capture. A zoom on a span not in the view — unknown, or hidden by
the filter — is the whole trace with a note.

The trace tab writes nothing into a run's folder. *Download* exports the view.
