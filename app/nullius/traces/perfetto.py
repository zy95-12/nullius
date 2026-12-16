"""A trace's view in Perfetto's own trace format, for Perfetto to open.

Perfetto's format rather than Chrome's JSON: a JSON trace names a track after a
thread and adds its number ("Agent 1 main thread"), while here a track is shown
under the name it is given. A track holds only spans that nest, which both
formats require: calls that overlap without nesting, such as subagents running
side by side, are laid on tracks of their own, in the order they start. Labels
are the redacted ones the page shows; no prompt or reply goes into the file.

The few protobuf messages used are written by hand (standard library only):
``Trace``, ``TracePacket``, ``TrackDescriptor`` and ``TrackEvent``, with field
numbers from Perfetto's ``protos/perfetto/trace``.
"""

from __future__ import annotations

from .spans import all_spans

_SEQUENCE = 1
_ROOT_UUID = 1
_BEGIN, _END, _INSTANT = 1, 2, 3


def trace_bytes(trace) -> bytes:
    """The spans of *trace*'s view, filter and zoom applied, as a Perfetto trace."""
    spans = sorted(all_spans([r.span for r in trace.rows if r.depth == 0]),
                   key=lambda s: (s.start_ns, -(s.end_ns if s.end_ns is not None else s.start_ns)))
    lanes: list = []        # per track, the ends of the spans still open on it
    events: list = []       # (ts, order, lane, type, name)
    for span in spans:
        end = span.end_ns if span.end_ns is not None else span.start_ns
        lane, depth = _lane(lanes, span.start_ns, end)
        name = span.label or span.name or span.kind
        if end <= span.start_ns:
            events.append((span.start_ns, 1, depth, lane, _INSTANT, name))
        else:
            # At one instant, ends come before begins, the inner end first, the outer begin first.
            events.append((span.start_ns, 1, depth, lane, _BEGIN, name))
            events.append((end, 0, -depth, lane, _END, ""))
    events.sort(key=lambda e: e[:3])
    origin = trace.extent.start_ns      # offsets from the capture's start, as the page's axis reads

    packets = [_packet(track_descriptor=_message(_varint_field(1, _ROOT_UUID),
                                                 _bytes_field(2, (trace.run_id or "trace").encode())))]
    for i in range(len(lanes)):
        packets.append(_packet(track_descriptor=_message(
            _varint_field(1, _ROOT_UUID + 1 + i),
            _bytes_field(2, ("Execution" if i == 0 else "Parallel").encode()),
            _varint_field(5, _ROOT_UUID))))
    for ts, _, _, lane, kind, name in events:
        fields = [_varint_field(9, kind), _varint_field(11, _ROOT_UUID + 1 + lane)]
        if kind != _END:
            fields.append(_bytes_field(23, name.encode()))
        packets.append(_packet(timestamp=ts - origin, track_event=_message(*fields)))
    return b"".join(_bytes_field(1, p) for p in packets)


def _lane(lanes: list, start: int, end: int) -> tuple:
    """(track, depth on it): the first track where [start, end] nests inside what is open there, or a new one."""
    for i, open_ends in enumerate(lanes):
        while open_ends and open_ends[-1] <= start:
            open_ends.pop()
        if not open_ends or end <= open_ends[-1]:
            open_ends.append(end)
            return i, len(open_ends)
    lanes.append([end])
    return len(lanes) - 1, 1


def _packet(timestamp=None, track_event=None, track_descriptor=None) -> bytes:
    fields = [_varint_field(10, _SEQUENCE)]
    if timestamp is not None:
        fields.append(_varint_field(8, max(int(timestamp), 0)))
    if track_event is not None:
        fields.append(_bytes_field(11, track_event))
    if track_descriptor is not None:
        fields.append(_bytes_field(60, track_descriptor))
    return _message(*fields)


def _message(*fields: bytes) -> bytes:
    return b"".join(fields)


def _varint(value: int) -> bytes:
    out = bytearray()
    while True:
        byte = value & 0x7F
        value >>= 7
        if value:
            out.append(byte | 0x80)
        else:
            out.append(byte)
            return bytes(out)


def _varint_field(number: int, value: int) -> bytes:
    return _varint(number << 3) + _varint(value)


def _bytes_field(number: int, value: bytes) -> bytes:
    return _varint(number << 3 | 2) + _varint(len(value)) + value
