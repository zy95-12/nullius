"""Where a dataset's data comes from, one row for each way the benchmark runs.

A benchmark that runs with Harbor and the Nullius standard reads its data two
ways: Harbor from its registry or hub, the standard from the upstream it pins
(a repository at a commit, a file at a revision, or a file at an address of
its own) or from the Hugging Face dataset or GitHub repository its driver
fetches (``data-source.json``: ``repository`` and ``revision``). Each row names the source, the pin and who fetches it and the files a definition
checks by their sha256. Nothing here reads the network: it reads the
catalogue entry and the definitions beside it.
"""
from __future__ import annotations

import json
import os
import re
from typing import List, Optional

from nullius.runs import parse

_GITHUB = re.compile(r"^https://github\.com/([^/]+/[^/]+?)(?:\.git)?/?$")
_HF = re.compile(r"^https://huggingface\.co/datasets/([^/]+/[^/]+)/resolve/([^/]+)/")
_HF_REPO = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
_URL = re.compile(r"^https?://([^/\s]+)/\S*$")
_REVISION = re.compile(r"^[^/\s]+$")


def _size(n) -> str:
    return parse.size(n) if isinstance(n, int) and n > 0 else ""


def _repo(upstream: dict) -> dict:
    """The upstream repository as a row's source: GitHub's owner/repo, linked at
    the pinned commit; its release tag, when it has one, beside the commit."""
    url, commit = upstream.get("repository", ""), upstream.get("tested", "")
    m = _GITHUB.match(url)
    pin = " · ".join(x for x in (upstream.get("tag"), commit[:7]) if x)
    return {"from": "GitHub" if m else "Repository", "name": m.group(1) if m else url,
            "href": f"{url.rstrip('/')}/tree/{commit}" if m and commit else url, "pin": pin}


def _files(defined: List[dict]) -> List[dict]:
    """The files a definition's datasets name, each with its size when known."""
    out = []
    for d in defined:
        where = d.get("path") or d.get("url") or ""
        if where:
            out.append({"name": d.get("path") or os.path.basename(where), "size": _size(d.get("bytes")),
                        "checked": bool(d.get("sha256"))})
    return out


def _data_source(here, key: str = "") -> Optional[tuple]:
    """The Hugging Face dataset a driver downloads itself, or the GitHub
    repository it fetches its data from (a URL), ``data-source.json``
    beside its definition: (repository, revision), or None. A dataset's own
    entry there (``datasets.<key>``) may name its repository and revision,
    for a driver that reads several."""
    if not here:
        return None
    try:
        with open(os.path.join(here, "data-source.json")) as f:
            src = json.load(f)
        norm = key.replace("-", "_")
        own = next((v for k, v in (src.get("datasets") or {}).items() if k.replace("-", "_") == norm), None) or {}
        repo, rev = own.get("repository", src.get("repository")), own.get("revision", src.get("revision"))
    except (OSError, ValueError, TypeError, AttributeError):
        return None
    ok = isinstance(repo, str) and (_HF_REPO.match(repo) or _GITHUB.match(repo)) and isinstance(rev, str) and _REVISION.match(rev)
    return (repo, rev) if ok else None


def _own(upstream: dict, defined: List[dict], who: str, source: Optional[tuple] = None) -> dict:
    """A row for a harness that reads the upstream itself: from the GitHub
    repository its driver fetches the data from (``source``); from Hugging Face
    when its driver names a dataset there or every file it names is there; from
    the one host of the files it names by a URL elsewhere; else from the
    repository it clones."""
    hf = [_HF.match(d.get("url") or "") for d in defined]
    urls = [_URL.match(d.get("url") or "") for d in defined]
    if source and _GITHUB.match(source[0]):
        row = dict(_repo({"repository": source[0], "tested": source[1]}),
                   by=f"{who} fetches the repository at this commit on the first run and keeps it")
    elif source or (defined and all(hf)):
        name, rev = source or (hf[0].group(1), hf[0].group(2))
        row = {"from": "Hugging Face", "name": name, "href": f"https://huggingface.co/datasets/{name}/tree/{rev}",
               "pin": rev[:7], "by": f"{who} downloads it on the first run and keeps it"}
    elif defined and all(urls) and len({u.group(1) for u in urls}) == 1:
        row = {"from": "Download", "name": urls[0].group(1), "href": urls[0].group(0), "pin": "",
               "by": f"{who} downloads it on the first run and keeps it"}
    else:
        row = dict(_repo(upstream), by=f"{who} fetches the repository at this commit on the first run and keeps it")
    row["files"] = _files(defined)
    return row


def _matching(defined: List[dict], key: str, only: bool) -> List[dict]:
    """The datasets of a definition that are this catalogue dataset: by id
    (``-`` and ``_`` alike), or all of them when the entry has a single dataset."""
    norm = key.replace("-", "_")
    hit = [d for d in defined if str(d.get("id", "")).replace("-", "_") == norm]
    return hit or (list(defined) if only else [])


def of(dataset, harness: List[str], standard: Optional[dict] = None, only: bool = True) -> List[dict]:
    """One row per way ``dataset`` runs, in the order the page names them
    (Nullius, Harbor): ``way``, ``label``, ``from``, ``name``, ``href``,
    ``pin``, ``by`` and ``files``. ``standard`` is the raw definition beside
    the entry; ``only`` says the entry has one dataset."""
    rows = []
    if standard:
        rows.append(dict(_own(standard.get("upstream") or {}, _matching(standard.get("datasets") or [], dataset.key, only), "Nullius",
                              _data_source(standard.get("_here"), dataset.key)),
                         way="standard", label="Nullius"))
    if "harbor" in harness and (dataset.hub or dataset.registry):
        rows.append({"way": "harbor", "label": "Harbor", "from": "Harbor hub" if dataset.hub else "Harbor registry",
                     "name": dataset.hub or dataset.registry, "href": "", "pin": "",
                     "by": "Harbor downloads it when a run needs it", "files": []})
    return rows
