"""Generated evidence beside an authored definition, in ``proofs.json``.

One document owns one entry's evidence, keyed by the declared version (the
empty string for a definition without a version). A version block holds
``proven``: each kit's last score, a failed one under ``proven.failed``. An
``offers`` an older document stored is read and ignored: what a participant
offers follows from how Nullius talks to it (``definitions.offers_of``).

An existing document replaces all embedded evidence; an absent document keeps
legacy definitions readable. Never combine evidence from different folders,
but for a bundled entry: the user's proofs of it are kept apart, in the same
document, and each version block there replaces the bundle's.
Writers hold the definition's lock while reading, changing and replacing it.
"""
from __future__ import annotations

import copy
import json
import os
import tempfile

from . import names

FILE = "proofs.json"
SCHEMA = "nullius.proofs/v1"
FIELDS = ("offers", "proven")


def blocks(d: dict) -> dict:
    """The raw version blocks, including the single unnamed version."""
    if "versions" in d:
        if not isinstance(d["versions"], dict) or not all(isinstance(b, dict) for b in d["versions"].values()):
            raise ValueError("versions: an object of version objects")
        return d["versions"]
    return {str((d.get("upstream") or {}).get("version") or ""): d}


def document(d: dict, kind: str) -> dict:
    """Extract evidence without modifying the combined definition."""
    return {"schema": SCHEMA, "kind": names.wire(names.kind(kind)), "key": d["key"],
            "versions": {v: {f: copy.deepcopy(b[f]) for f in FIELDS if f in b}
                         for v, b in blocks(d).items()}}


def strip(d: dict) -> dict:
    """The authored definition, without generated fields or loader metadata."""
    out = copy.deepcopy(d)
    for b in [out, *blocks(out).values()]:
        for f in list(b):
            if f in FIELDS or f.startswith("_"):
                b.pop(f)
    return out


def validate(value: dict, d: dict, kind: str) -> None:
    """Check ownership and structure before evidence reaches a definition."""
    def refuse(message):
        raise ValueError(f"{FILE}: {message}")

    if not isinstance(value, dict):
        refuse("a JSON object")
    expected = {"schema": SCHEMA, "kind": names.kind(kind), "key": d.get("key")}
    for field, wanted in expected.items():
        if (names.kind(value.get(field)) if field == "kind" else value.get(field)) != wanted:
            refuse(f"{field}: expected {wanted!r}")
    if set(value) != {*expected, "versions"}:
        refuse("only schema, kind, key and versions are allowed")
    vs = value["versions"]
    if not isinstance(vs, dict):
        refuse("versions: an object")
    declared = blocks(d)
    for v, block in vs.items():
        if v not in declared:
            refuse(f"versions.{v}: not a declared version")
        if not isinstance(block, dict) or set(block) - set(FIELDS):
            refuse(f"versions.{v}: only proven and offers are allowed")
        if "offers" in block:
            offers = block["offers"]
            if kind == "benchmark":
                refuse(f"versions.{v}.offers: only an agent or Module stores offers")
            if not isinstance(offers, list) or not all(isinstance(p, str) for p in offers) or len(set(offers)) != len(offers):
                refuse(f"versions.{v}.offers: a list of distinct port names")
        proven = block.get("proven", {})
        if not isinstance(proven, dict):
            refuse(f"versions.{v}.proven: an object")
        for name, rec in proven.items():
            if not isinstance(rec, dict):
                refuse(f"versions.{v}.proven.{name}: an object")
            # Flat legacy entries can retain an old record after a pin changes:
            # its page asks for the kit again (definitions.recheck).
            if "versions" in d and kind != "benchmark" and rec.get("version") not in (None, "", v):
                refuse(f"versions.{v}.proven.{name}: proven on {rec['version']}, not {v}")


def _unique(pairs):
    out = {}
    for key, value in pairs:
        if key in out:
            raise ValueError(f"{FILE}: duplicate key {key!r}")
        out[key] = value
    return out


def read(folder: str):
    """A folder's evidence document as written, or None without one."""
    try:
        with open(os.path.join(folder, FILE)) as f:
            return json.load(f, object_pairs_hook=_unique)
    except FileNotFoundError:
        return None


def own(d: dict, kind: str, folder: str):
    """The user's proofs of a bundled entry, kept in ``folder``, or None.
    A version the bundle no longer declares is left out, never refused."""
    value = read(folder)
    if value is None:
        return None
    if isinstance(value, dict) and isinstance(value.get("versions"), dict):
        declared = blocks(d)
        value = dict(value, versions={v: b for v, b in value["versions"].items() if v in declared})
    validate(value, d, kind)
    return value


def unfit(value, d: dict, kind: str) -> list:
    """The versions of ``value`` that ``validate`` refuses for ``d``, each on
    its own; all of them for another entry's document. A version ``d`` does
    not declare is none of them."""
    vs = value.get("versions") if isinstance(value, dict) else None
    if not isinstance(vs, dict):
        return [""]
    try:
        validate(dict(value, versions={}), d, kind)
    except ValueError:
        return list(vs) or [""]
    bad = []
    for v in set(vs) & set(blocks(d)):
        try:
            validate(dict(value, versions={v: vs[v]}), d, kind)
        except ValueError:
            bad.append(v)
    return sorted(bad)


def write_own(folder: str, value: dict, d: dict, kind: str) -> None:
    """Replace the user's proofs of a bundled entry, kept in ``folder``. The
    blocks there of versions ``d`` does not declare stay, unread, for a bundle
    that declares them again."""
    declared = blocks(d)
    validate(dict(value, versions={v: b for v, b in value["versions"].items() if v in declared}), d, kind)
    was = read(folder)
    old = was.get("versions") if isinstance(was, dict) else None
    extra = {v: b for v, b in old.items() if v not in declared} if isinstance(old, dict) else {}
    os.makedirs(folder, exist_ok=True)
    write(folder, dict(value, versions={**extra, **value["versions"]}))


def combined(d: dict, kind: str, folder: str, user: str | None = None):
    """The evidence read with ``d``: its folder's document, with the version
    blocks of a bundled entry's ``user`` proofs over it. None without either."""
    value = read(folder)
    if value is not None:
        validate(value, d, kind)
    mine = own(d, kind, user) if user else None
    if mine is None:
        return value
    value = value or document(d, kind)
    return dict(value, versions={**value["versions"], **mine["versions"]})


def attach(d: dict, kind: str, folder: str, user: str | None = None) -> dict:
    """Read sibling evidence, or keep embedded legacy evidence when absent."""
    if not isinstance(d, dict):
        return d
    value = combined(d, kind, folder, user)
    if value is None:
        return d
    out = strip(d)
    for v, b in blocks(out).items():
        evidence = names.definition(copy.deepcopy(value["versions"].get(v, {})))
        evidence.pop("offers", None)            # an older file's: what it offers is offers_of's, never stored
        b.update(evidence)
    return out


def write(folder: str, value: dict) -> None:
    """Atomically replace evidence; the caller holds the definition's lock."""
    path = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", prefix=".proofs-", suffix=".part", dir=folder, delete=False) as f:
            path = f.name
            json.dump(value, f, indent=2)
            f.write("\n")
        os.replace(path, os.path.join(folder, FILE))
    finally:
        if path is not None and os.path.exists(path):
            os.unlink(path)
