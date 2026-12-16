"""A standard runner snapshot made from this runtime and its effective catalogue.

Only backend Python modules, definition documents, suites and their local
resources travel. The installation's neighbours, user configuration, licences
and SSH keys are never inputs. Source checkouts and installed wheels use the same
content address, including executable bits; neither Git nor the viewer is
needed on the target.
"""
from __future__ import annotations

import ast
import hashlib
import json
import os
import re
import shutil
import stat
import tempfile
from pathlib import Path

from nullius import paths
from nullius.catalogue import storage
from nullius.standard.contract import definitions
from nullius.standard.runner import sets as task_sets

PACKAGE = Path(__file__).resolve().parents[2]
FORMAT = 1
_KINDS = {"benchmarks": ("benchmark.json", "standard.json"),
          "agents": ("agent.json",), "modules": ("capability.json",)}
_DOCUMENTS = {"feature.json", "benchmark.json", "standard.json", "agent.json", "agents.json", "capability.json",
              "proofs.json", "upstream-settings.json", "images.json", "data-source.json"}
_PRIVATE = {"credentials", "credentials.json", "secret", "secret.json", "secrets", "secrets.json", "settings.json",
            "id_rsa", "id_ed25519", "id_ecdsa", "id_dsa", "node_modules", "__pycache__"}
_KEY = re.compile(r"^[a-z][a-z0-9-]{0,39}$")
_HERE = re.compile(r"\{here\}/([A-Za-z0-9_./-]+)")
_NAMED = re.compile(r"[A-Za-z0-9_./-]{1,255}")


def _safe(relative: str) -> bool:
    p = Path(relative)
    return (bool(relative) and not p.is_absolute() and "\\" not in relative
            and all(not s.startswith(".") and s.lower() not in _PRIVATE for s in p.parts)
            and p.suffix.lower() not in {".pem", ".key", ".p12", ".pfx", ".pyc"})


def _read(root: Path, relative: str, *, task_set: bool = False) -> tuple[bytes, int]:
    """Read a regular file below root, refusing symlinks at every segment."""
    if not (_safe(relative) or task_set and _safe(str(Path(relative).parent))):
        raise ValueError(f"not a runner resource: {relative}")
    p = root
    for segment in Path(relative).parts:
        p = p / segment
        if p.is_symlink():
            raise ValueError(f"runner resources cannot be symlinks: {relative}")
    mode = p.stat().st_mode
    if not stat.S_ISREG(mode):
        raise ValueError(f"runner resource is not a file: {relative}")
    return p.read_bytes(), 0o755 if mode & 0o111 else 0o644


def _taken(root: Path, relative: str) -> bool:
    """Whether ``_read`` takes this file: a regular one under a name that travels, with no link on its way."""
    p = root
    for segment in Path(relative).parts:
        p = p / segment
        if p.is_symlink():
            return False
    return _safe(relative) and p.is_file()


def _python(root: Path):
    """Backend/glue code only: never follow a directory link or copy caches."""
    for directory, folders, files in os.walk(root, followlinks=False):
        folders[:] = sorted(n for n in folders if _safe(n) and n != "_resources"
                            and not (Path(directory) / n).is_symlink())
        for name in sorted(files):
            if name.endswith(".py") and _safe(name):
                yield (Path(directory) / name).relative_to(root).as_posix()


def _resources(d: dict, root: Path) -> set[str]:
    """Local files named by commands, model templates, installs' wheels and image contexts.

    Walk version blocks too. Licence declarations name runtime destinations,
    not resources; they are deliberately not interpreted as local paths. A wheel
    is one only as a file the snapshot takes (``_read``): one not built yet, a
    link or a folder of that name refuses its own entry where it is read, and
    stops no other's run.
    """
    out: set[str] = set()
    def visit(value):
        if isinstance(value, str):
            out.update(_HERE.findall(value))
        elif isinstance(value, list):
            for v in value:
                visit(v)
        elif isinstance(value, dict):
            for k, v in value.items():
                if k != "needs_secrets":
                    visit(v)
            model = value.get("model")
            if isinstance(model, dict) and isinstance(model.get("files"), dict):
                out.update(v for v in model["files"].values() if isinstance(v, str))
            install = value.get("install")       # a wheel of the definition's folder
            if isinstance(install, dict) and isinstance(install.get("wheels"), list):
                out.update(w["path"] for w in install["wheels"] if isinstance(w, dict) and isinstance(w.get("path"), str)
                           and _taken(root, w["path"]))
            environments = value.get("environments")
            if isinstance(environments, dict):
                for environment in environments.values():
                    if isinstance(environment, dict):
                        if isinstance(environment.get("dockerfile"), str):
                            out.add(environment["dockerfile"])
                        out.update(v for v in environment.get("files", []) if isinstance(v, str))
    visit(d)
    return out


def _dataset_resources(d: dict) -> set[str]:
    """Dataset files installed beside each effective benchmark version.

    Upstream checkout paths and downloaded datasets belong to the installer,
    not the catalogue snapshot. Resolve versions to retain inherited upstreams
    and datasets exactly as the runner sees them.
    """
    out = set()
    for version in definitions.versions(d):
        bench = definitions.resolve(d, version)
        if bench is None or (bench.get("upstream") or {}).get("repository"):
            continue
        for dataset in bench.get("datasets") or []:
            if isinstance(dataset, dict) and not dataset.get("url"):
                path = dataset.get("path")
                if isinstance(path, str) and path:
                    out.add(path)
    return out


def _imports(root: Path, relative: str, content: bytes) -> set[str]:
    """Follow local Python imports from a declared driver without sweeping its folder, and the entry's files its
    code names by path (``HERE / "serve.py"``), started or read."""
    if not relative.endswith(".py"):
        return set()
    try:
        tree = ast.parse(content)
    except (SyntaxError, ValueError):
        return set()                  # Python itself reports invalid source when run
    found, named = set(), set()
    for node in ast.walk(tree):
        names = []
        base = Path(relative).parent
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and _NAMED.fullmatch(node.value):
            named.update((origin / node.value).as_posix() for origin in (base, Path()))
        elif isinstance(node, ast.Import):
            names = [n.name for n in node.names]
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                for _ in range(node.level - 1):
                    base = base.parent
            prefix = (node.module + ".") if node.module else ""
            names = ([node.module] if node.module else []) + [prefix + n.name for n in node.names if n.name != "*"]
        for name in names:
            for origin in (base, Path()):
                module = origin / name.replace(".", "/")
                for candidate in (module.with_suffix(".py"), module / "__init__.py"):
                    r = candidate.as_posix()
                    if _safe(r) and (root / r).is_file():
                        found.add(r)
                for parent in module.parents:
                    r = (parent / "__init__.py").as_posix()
                    if _safe(r) and (root / r).is_file():
                        found.add(r)
    return found | {r for r in named if _safe(r) and _taken(root, r)}     # _safe first: no look outside the entry


def _entry(root: Path, *, kit: bool = False) -> dict[str, tuple[bytes, int]]:
    if root.is_symlink():
        raise ValueError("catalogue entries cannot be symlinks")
    files = {}
    resources = set(_python(root)) if kit else set()
    for name in sorted(_DOCUMENTS):
        if (root / name).exists():
            content = _read(root, name)
            d = json.loads(content[0])
            if name in {"standard.json", "agent.json", "capability.json", "feature.json", "benchmark.json", "proofs.json"} and not isinstance(d, dict):
                raise ValueError(f"{name}: expected a definition object")
            files[name] = content
            if name in {"standard.json", "agent.json", "capability.json", "feature.json"}:
                resources.update(_resources(d, root))
            if name == "standard.json":
                resources.update(_dataset_resources(d))
    while resources - files.keys():
        name = min(resources - files.keys())
        try:
            files[name] = _read(root, name)
        except (FileNotFoundError, NotADirectoryError):
            resources.discard(name)   # named and not there: the entry travels without it
            continue
        resources.update(_imports(root, name, files[name][0]))
    return files


def digest(d: dict) -> str:
    """sha256 over what a loaded definition's folder (``_here``) sends with it (``_entry``), its proofs aside: the
    files that decide a result, alike here and in a host's snapshot. "" for no folder, or one that cannot be read."""
    if not d.get("_here"):
        return ""
    root = Path(d["_here"])
    try:
        files = _entry(root, kit=root.parent == Path(definitions.KITS))
    except (OSError, ValueError):
        return ""
    manifest = {name: [hashlib.sha256(content).hexdigest(), mode] for name, (content, mode) in files.items()
                if name != "proofs.json"}
    return hashlib.sha256(json.dumps(manifest, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def digests(bench: dict, other: dict) -> dict:
    """A run's ``standard.definitions``: the digest of its benchmark's folder, and of its participant's when that is
    another folder (a control's and a setup's are the benchmark's)."""
    out = {"benchmark": digest(bench)}
    if os.path.realpath(other.get("_here") or "") != os.path.realpath(bench.get("_here") or ""):
        out["participant"] = digest(other)
    return {side: sha for side, sha in out.items() if sha}


def _cached(destination: Path, marker: str, files: dict) -> bool:
    """Do not reuse or transfer a cache into which another file was written; Python's bytecode is removed."""
    if not destination.exists():
        return False
    manifest = destination / "manifest.json"
    expected = {"manifest.json", *("app/nullius/" + name for name in files)}
    found = set()
    if destination.is_symlink():
        raise ValueError("runner snapshot cache cannot be a symlink")
    for directory, folders, names in os.walk(destination, followlinks=False):
        for name in folders + names:
            p = Path(directory) / name
            if p.is_symlink():
                raise ValueError("runner snapshot cache contains a symlink; remove " + str(destination))
        if "__pycache__" in folders:      # a script run from the snapshot importing its sibling: dropped, never sent
            folders.remove("__pycache__")
            shutil.rmtree(Path(directory) / "__pycache__", ignore_errors=True)
        found.update((Path(directory) / name).relative_to(destination).as_posix() for name in names)
    valid = found == expected and manifest.read_text() == marker
    if valid:
        for name, value in files.items():
            if _read(destination / "app/nullius", name, task_set=name.startswith("catalogue/sets/")) != value:
                valid = False
                break
    if not valid:
        raise ValueError("runner snapshot cache has changed; remove " + str(destination))
    return True


def recipe_sets(recipe: dict) -> list[tuple[str, str]]:
    """The task sets a standard recipe runs (``task_sets``) and those it begins with (``start_with``, set:NAME),
    as (benchmark, name): what its snapshot carries."""
    asked = (recipe or {}).get("task_sets")
    begun = (recipe or {}).get("start_with")
    bench = str((recipe or {}).get("benchmark") or "").partition("@")[0]
    if not bench:
        return []
    refs = [ref for ref in (asked.values() if isinstance(asked, dict) else []) if isinstance(ref, str) and ref]
    refs += [ref[4:] for ref in (begun.values() if isinstance(begun, dict) else []) if isinstance(ref, str) and ref.startswith("set:")]
    return sorted({(bench, ref.partition("@")[0]) for ref in refs if ref})


def build(cache: str, *, package: Path | None = None, catalogue: str | None = None,
          sets: list[tuple[str, str]] | None = None) -> tuple[str, str]:
    """Return (content ID, snapshot root), with ``app/nullius`` below it.

    A user entry replaces the whole bundled entry. Nothing is created in either input tree. The staged tree is
    replaced atomically, and the address covers the exact bytes being sent.
    ``sets``: the task sets of the user catalogue the run reads, each
    (benchmark, name), carried at ``catalogue/sets/<benchmark>/<name>.json``.
    """
    package = Path(package) if package is not None else PACKAGE
    if package.is_symlink():
        raise ValueError("the runtime package cannot be a symlink")
    files = {}
    for relative in _python(package):
        pieces = Path(relative).parts
        if ((len(pieces) > 2 and pieces[0] == "catalogue" and pieces[1] in (*_KINDS, *storage.LEGACY))
                or pieces[:2] == ("standard", "kits")):
            continue
        files[relative] = _read(package, relative)
    if "standard/cli.py" not in files or "__init__.py" not in files:
        raise ValueError("the standard runtime package is incomplete")
    bundled = package / "catalogue"
    user = Path(catalogue if catalogue is not None else paths.catalogue_dir())
    if user.is_symlink() or bundled.is_symlink():
        raise ValueError("catalogue roots cannot be symlinks")
    for kind in _KINDS:
        entries = {}
        for catalogue_root in (bundled, user):
            for directory in (storage.LEGACY if kind == "modules" else (kind,)):
                base = catalogue_root / directory
                if base.is_symlink():
                    raise ValueError("catalogue folders cannot be symlinks")
                if not base.is_dir():
                    continue
                for entry in sorted(base.iterdir()):
                    if (_KEY.fullmatch(entry.name) and entry.is_dir()
                            and sorted(p.name for p in entry.iterdir()) != ["__pycache__"]):
                        entries[entry.name] = entry
        for name, entry in sorted(entries.items()):
            try:
                contents = _entry(entry)
            except json.JSONDecodeError:
                continue  # Unfinished JSON drafts are not runnable catalogue entries.
            try:                      # the user's proofs of a bundled entry travel in its one document
                own = definitions.with_own(str(entry), kind[:-1])
            except (OSError, ValueError, TypeError, AttributeError):
                continue              # refused here when read, so not sent as if it ran
            if own:
                contents["proofs.json"] = ((json.dumps(own, indent=2) + "\n").encode(), 0o644)
            files.update({f"catalogue/{kind}/{name}/{r}": value for r, value in contents.items()})
    suites = {}
    for catalogue_root in (bundled, user):
        base = catalogue_root / "suites"
        if base.is_symlink():
            raise ValueError("catalogue folders cannot be symlinks")
        if base.is_dir():
            suites.update({e.name: e for e in sorted(base.iterdir()) if _KEY.fullmatch(e.name) and e.is_dir()
                           and sorted(p.name for p in e.iterdir()) != ["__pycache__"]})
    for name, entry in sorted(suites.items()):     # a suite: its suite.json and the task files its versions name
        if entry.is_symlink():
            raise ValueError("catalogue entries cannot be symlinks")
        try:
            versions = json.loads(_read(entry, "suite.json")[0])["versions"].values()
            named = {"suite.json", *(str(v.get("tasks")) for v in versions)}
        except (OSError, json.JSONDecodeError, TypeError, AttributeError, KeyError):
            continue                                   # refused when read, so not sent as if it ran
        files.update({f"catalogue/suites/{name}/{r}": _read(entry, r) for r in sorted(named)
                      if _safe(r) and ((entry / r).is_symlink() or (entry / r).exists())})
    for bench, name in sets or ():
        try:
            task_sets.check_name(name)
        except task_sets.Refused as e:
            raise ValueError(str(e)) from None
        relative = f"sets/{bench}/{name}.json"
        if not _KEY.fullmatch(bench) or "/" in name or not (user / relative).is_file():
            raise ValueError(f"the task set {name} of {bench} is not in the catalogue")
        files[f"catalogue/{relative}"] = _read(user, relative, task_set=True)
    kits = package / "standard" / "kits"
    if kits.is_dir():
        if kits.is_symlink():
            raise ValueError("the kit folder cannot be a symlink")
        for entry in sorted(kits.iterdir()):
            if _KEY.fullmatch(entry.name) and (entry / "standard.json").is_file():
                files.update({f"standard/kits/{entry.name}/{r}": value for r, value in _entry(entry, kit=True).items()})
    digest = hashlib.sha256(f"nullius-standard-payload-v{FORMAT}\0".encode())
    manifest = {}
    for name, (content, mode) in sorted(files.items()):
        manifest[name] = {"sha256": hashlib.sha256(content).hexdigest(), "mode": mode}
    identity = json.dumps(manifest, sort_keys=True, separators=(",", ":")).encode()
    digest.update(identity)
    key = "v%d-%s" % (FORMAT, digest.hexdigest())
    destination = Path(cache) / key
    marker = json.dumps({"format": FORMAT, "files": manifest}, sort_keys=True, indent=2) + "\n"
    if _cached(destination, marker, files):
        return key, str(destination)
    Path(cache).mkdir(parents=True, exist_ok=True)
    staging = Path(tempfile.mkdtemp(prefix=".payload-", dir=cache))
    try:
        for name, (content, mode) in sorted(files.items()):
            target = staging / "app" / "nullius" / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(content)
            target.chmod(mode)
        (staging / "manifest.json").write_text(marker)
        try:
            staging.rename(destination)
        except OSError:
            if not _cached(destination, marker, files):
                raise
    finally:
        shutil.rmtree(staging, ignore_errors=True)
    return key, str(destination)
