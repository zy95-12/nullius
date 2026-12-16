"""Workspaces: a named set of roots, and what the app made from them.

A workspace gives the app's roots, and what it made from them, a name and a
directory, so they survive a restart, so two sets of runs can be kept apart,
and so the expensive part, parsing a 375-trial job, happens once per change
rather than once per page.

    <home>/<name>/workspace.json   version, uid, name, label, roots, created, job_roots
    <home>/<name>/state.json       opened, closed: an open rewrites this alone
    <home>/<name>/imported/        job directories converted before: ``job_roots``
                                   names those read still (``walked``)
    <home>/<name>/jobs/<id>.json   a parsed Job, keyed by the job dir's signature
    <home>/<name>/jobs/counts.json its runs and checks, while its jobs had all ended

``home`` is ``WORKSPACES_DIR`` or ``workspaces/`` in the persistent user data directory.
A name is a slug the user typed, or two words picked at random.

The cache is keyed by a *signature* of the job directory (every result.json,
and each trial's trajectory.json, trace.json, gateway.log, verifier/score.json
and verifier/parts.json, with size and mtime), never by time: a run
still going changes its files, the signature moves, the job is parsed again.
A cached job that was parsed by an older version of ``parse`` is refreshed
too — the signature carries ``parse.SCHEMA`` and the Job and Trial field names, so a
change of either invalidates.

A job that has ended (``_ended``) is checked by its *head* alone: its own result.json and
config.json, and its folder, whose mtime moves when a trial folder comes or
goes. A Harbor resume rewrites result.json, so it is caught; a file changed
inside a trial of an ended job and nothing else is not. The workspace's
Refresh (``clear_cache``) reads every job again. A job a run of this
application writes is checked trial by trial while that run goes on (a host
run's copy can bring a trial's files after the job's own), and its head
carries the run's end, so the last copy is checked trial by trial once more.
An ended job's head is noted in ``jobs/index.json`` beside the signature it was
seen with: a head that moves while the signature holds rewrites that index, not
the job's cache. A job folder gone from disk, or no longer found under the roots
read, leaves the index with its cache, and the stored counts go.

Every change - a record, a rename, a delete, a cache, the index or the counts - is made
under the profile lock (``identity.held``). A cache, the index or the counts is written by a
reader that began before: it is published only while the workspace in its folder is still
the one it read (``_publishing``), else dropped.
"""
from __future__ import annotations

import contextlib
import hashlib
import json
import os
import shutil
import random
import re
import threading
import uuid
from dataclasses import dataclass, field, fields
from datetime import datetime, timezone
from typing import Callable

from nullius.runs import parse, verifier
from nullius import identity, ondisk, paths

ADJECTIVES = """brisk quiet tidy sturdy curious gentle nimble patient plucky sunny wry keen
mellow bold calm clever crisp eager fuzzy glossy humble jolly lucky merry neat proud quirky
rapid sharp snug spry steady swift warm witty zesty cosmic dapper mossy""".split()
NOUNS = """otter quasar kernel lantern marmot nebula pixel socket walrus badger comet dynamo
ferret gadget heron ion jackal kestrel lemur mantis newt orbit pelican quokka radar sprocket
tapir urchin vector wombat yak zephyr beacon cactus dolphin falcon gecko magnet pulsar""".split()

SCHEMA = "1"   # bump when the cached shape of Job/Trial changes


def home() -> str:
    return paths.workspaces_dir()


NAME_MAX = 48
# a name as slug() and _free() make it; one ending in a hyphen, or past 48 characters with a suffix, is how
# an earlier slug() could cut it, and is read still
_NAME = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*-?")


def slug(label: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", (label or "").lower()).strip("-")
    return s[:NAME_MAX].rstrip("-")             # a cut on a separator leaves no hyphen at the end


def random_name(taken=(), rng: random.Random | None = None) -> str:
    rng = rng or random.Random()
    taken = set(taken)
    for _ in range(200):
        name = f"{rng.choice(ADJECTIVES)}-{rng.choice(NOUNS)}"
        if name not in taken:
            return name
    return f"{rng.choice(ADJECTIVES)}-{rng.choice(NOUNS)}-{rng.randrange(1000)}"


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


@dataclass
class Workspace:
    name: str
    label: str
    roots: list
    created: str
    opened: str
    dir: str
    job_roots: list = field(default_factory=list)   # those of its imported/ it reads too (walked)
    folder: tuple = ()                              # its folder's device and inode when read; never stored
    closed: bool = False                            # closed by the user: a restart leaves it closed
    uid: str = ""                                   # made with it, never changed; none in one saved before

    @property
    def imports_dir(self) -> str:
        return os.path.join(self.dir, "imported")

    @property
    def kept(self) -> list:
        """Its job roots in its own ``imported/``: conversions kept from before."""
        return [r for r in self.job_roots if _inside(r, self.imports_dir)]

    @property
    def walked(self) -> list:
        """The folders its jobs are read from (``walked``)."""
        return walked(self)

    @property
    def jobs_dir(self) -> str:
        return os.path.join(self.dir, "jobs")

    @property
    def n_cached(self) -> int:
        try:
            return sum(1 for n in os.listdir(self.jobs_dir)
                       if n.endswith(".json") and n not in _NOT_JOBS)
        except OSError:
            return 0


def _inside(path: str, folder: str) -> bool:
    """*path* is *folder* or in it, both made absolute."""
    folder = os.path.abspath(folder)
    return os.path.commonpath([os.path.abspath(path), folder]) == folder


def in_imports(ws: Workspace, path: str) -> bool:
    """*path* is in *ws*'s own ``imported/``: a conversion kept from before, never deleted from disk alone."""
    return _inside(path, ws.imports_dir)


def _path(home_dir: str, name: str) -> str:
    return os.path.join(home_dir, name, "workspace.json")


RECORD_VERSION = 1   # bump when what workspace.json holds changes
_RECORD = ("uid", "name", "label", "roots", "created", "job_roots")
_STATE = ("opened", "closed")


def save(ws: Workspace) -> None:
    """*ws* written whole as it is held here, its state before its record: a record is
    never there without the state that goes with it."""
    _write(ws, _STATE)
    _write(ws, _RECORD)


def _write(ws: Workspace, keys) -> None:
    os.makedirs(ws.dir, exist_ok=True)
    data = {k: getattr(ws, k) for k in keys}
    if keys is _RECORD:
        data = {"version": RECORD_VERSION, **data}
    path = os.path.join(ws.dir, "workspace.json" if keys is _RECORD else "state.json")
    ondisk.write_whole(path, lambda fh: json.dump(data, fh, ensure_ascii=False, indent=1))


def _folder(ws_dir: str) -> tuple:
    """A folder's device and inode: its own through a rename, no other folder's while it is there."""
    try:
        found = os.stat(ws_dir)
    except OSError:
        return ()
    return found.st_dev, found.st_ino


def _still(ws: Workspace, now: Workspace | None) -> Workspace | None:
    """*now*, read under *ws*'s name, when it is the workspace *ws* was read from: not one
    made under that name since *ws* was renamed or deleted. By its uid; when neither was
    saved with one, by its folder and created time."""
    if now is None:
        return None
    if ws.uid or now.uid:
        return now if ws.uid == now.uid else None
    return now if not ws.folder or (ws.folder, ws.created) == (now.folder, now.created) else None


@contextlib.contextmanager
def _current(ws: Workspace):
    """*ws* as it is on disk now, under the profile lock, to change and write: of two writers at
    once, each reads what the other wrote. None once the workspace is gone, renamed or
    deleted: nothing here makes its folder again, nor changes another made under its name."""
    if not os.path.isdir(ws.dir):
        yield None
        return
    with identity.held(ondisk.deadline()):
        yield _still(ws, load(os.path.dirname(ws.dir), ws.name))


def _change(ws: Workspace, change: Callable) -> None:
    """``change`` made to *ws*'s record and saved, with its state: a record from before
    ``state.json`` leaves its opened and closed there. *ws* takes the roots and label saved."""
    with _current(ws) as now:
        if now is None:
            return
        change(now)
        save(now)
    ws.roots, ws.label = now.roots, now.label


def _set_state(ws: Workspace, **state) -> None:
    """*state* written over *ws*'s own, the rest of it as it is on disk; *ws* takes both."""
    with _current(ws) as now:
        if now is None:
            return
        for key, value in state.items():
            setattr(now, key, value)
        _write(now, _STATE)
    ws.opened, ws.closed = now.opened, now.closed


def add_roots(ws: Workspace, roots) -> list:
    """*ws* with *roots* it does not hold yet: those it took, as its record was saved."""
    added = []

    def add(now):
        added[:] = [r for r in dict.fromkeys(roots) if r not in now.roots]
        now.roots = list(now.roots) + added
    _change(ws, add)
    return added


def take_back(home_dir: str, ws: Workspace, roots) -> tuple:
    """*ws* without *roots* in its record, the rest of it - parsed jobs, index, state - as it
    is: (the workspace as found, "taken"), (it, "kept") when its record could not be saved
    and it still lists some, or (*ws*, "unknown") when it cannot be found or read, so what
    it lists is not known.
    Found by its uid, or for one saved without, by its folder and created time; looked up
    again when it moves meanwhile."""
    for _ in range(3):
        where = _found(home_dir, ws)
        if where is None:
            break
        taken = []

        def drop(now):
            now.roots = [r for r in now.roots if r not in roots]
            taken.append(now)
        try:
            _change(where, drop)
        except OSError:
            again = _found(home_dir, ws)                # where it is now: moved meanwhile, looked up again
            if again is not None and again.dir == where.dir:
                return again, "kept" if any(r in again.roots for r in roots) else "taken"
            continue
        except (TypeError, ValueError):
            break
        if taken:
            return where, "taken"
    return ws, "unknown"


def _found(home_dir: str, ws: Workspace) -> Workspace | None:
    """*ws* where it is now (``_still``): under its name, else under any other."""
    try:
        names = sorted(os.listdir(home_dir)) if ws.uid or ws.folder else []
    except OSError:
        names = []
    for name in dict.fromkeys([ws.name] + names):
        try:
            there = _still(ws, load(home_dir, name))
        except (TypeError, ValueError):
            continue
        if there is not None:
            return there
    return None


def _state(ws_dir: str) -> dict | None:
    """``state.json``'s opened and closed; None when there is no file (a workspace saved
    before it), ValueError when the file is not a state."""
    try:
        with open(os.path.join(ws_dir, "state.json"), encoding="utf-8") as fh:
            data = json.load(fh)
    except FileNotFoundError:
        return None
    except OSError as error:
        raise ValueError(str(error)) from error
    if not isinstance(data, dict) or not isinstance(data.get("opened"), str) or not isinstance(data.get("closed"), bool):
        raise ValueError("invalid workspace state")
    return {k: data[k] for k in _STATE}


def load(home_dir: str, name: str, *, strict: bool = False) -> Workspace | None:
    """Read a workspace. Strict launch reads refuse a damaged existing destination.
    A record of another version is not read, so never written over: only a launch says so."""
    if not name or not _NAME.fullmatch(name):
        return None
    return _load(os.path.join(home_dir, name), name, strict)


def _load(ws_dir: str, name: str, strict: bool = False) -> Workspace | None:
    """``load`` of the workspace in the folder *ws_dir*, read under *name*."""
    try:
        with open(os.path.join(ws_dir, "workspace.json"), encoding="utf-8") as fh:
            data = json.load(fh)
    except FileNotFoundError:
        if strict and os.path.lexists(ws_dir):
            raise ValueError("The launch workspace has no manifest. Repair it or choose another workspace.")
        return None
    except (OSError, ValueError) as error:
        if strict:
            raise ValueError("The launch workspace cannot be read. Repair it or choose another workspace.") from error
        return None
    legacy = not isinstance(data, dict) or "version" not in data    # from before state.json: opened and closed are in the record
    if not legacy and data["version"] != RECORD_VERSION:
        if strict:
            raise ValueError(f"The launch workspace was saved as version {data['version']!r} and this Nullius reads version "
                             f"{RECORD_VERSION}. Upgrade Nullius or choose another workspace.")
        return None
    known = {f.name for f in fields(Workspace)} - {"dir", "folder"}
    if not legacy:
        known -= set(_STATE)
    try:
        state, lacks = _state(ws_dir), "" if legacy else "no"
    except ValueError:
        state, lacks = None, "an invalid"
    if state is None and lacks:
        if strict:
            raise ValueError(f"The launch workspace has {lacks} state.json. Repair it or choose another workspace.")
        state = {"opened": "", "closed": True}       # unknown: never taken for the one left open
    try:
        if not isinstance(data, dict) or not data.get("name"):
            raise ValueError("missing workspace name")
        record = {"opened": "", **{k: v for k, v in data.items() if k in known}, **(state or {})}
        ws = Workspace(dir=ws_dir, folder=_folder(ws_dir), **record)
        if strict and (ws.name != name
                       or any(not isinstance(getattr(ws, k), str) for k in ("uid", "name", "label", "created", "opened"))
                       or not isinstance(ws.closed, bool)
                       or not readable(ws)):
            raise ValueError("invalid workspace fields")
        return ws
    except (TypeError, ValueError) as error:
        if strict:
            raise ValueError("The launch workspace has an invalid manifest. Repair it or choose another workspace.") from error
        if not isinstance(data, dict) or not data.get("name"):
            return None
        raise


def list_all(home_dir: str) -> list:
    """Every workspace under *home_dir*, most recently opened first."""
    try:
        names = os.listdir(home_dir)
    except OSError:
        return []
    found = [ws for ws in (load(home_dir, n) for n in sorted(names)) if ws]
    return sorted(found, key=lambda w: w.opened, reverse=True)


UNREADABLE = "Unreadable: repair its workspace.json"


def _is_path(r) -> bool:
    return isinstance(r, str) and r != "" and "\0" not in r


def path_list(rs) -> bool:
    """Whether *rs*, a workspace's roots or job roots, is a list of paths."""
    return isinstance(rs, list) and all(map(_is_path, rs))


def readable(ws: Workspace) -> bool:
    """Whether *ws*'s roots and job roots are lists of paths: else what it holds is unknown."""
    return path_list(ws.roots) and path_list(ws.job_roots)


def every(home_dir: str) -> list:
    """Every workspace under *home_dir*, for a reader that must miss none: OSError while one
    there cannot be read (another version, damaged, denied, roots that are no list of paths),
    since what it holds is unknown."""
    try:
        names = sorted(os.listdir(home_dir))
    except FileNotFoundError:
        return []
    found = []
    for name in names:
        try:
            ws = load(home_dir, name)
            if ws is None and _NAME.fullmatch(name):
                os.lstat(_path(home_dir, name))          # there, or not to be told: unread
                raise ValueError("unread")
            if ws and not readable(ws):
                raise ValueError("invalid roots")
        except (FileNotFoundError, NotADirectoryError):
            continue
        except (OSError, TypeError, ValueError) as error:
            raise OSError(f"workspace {name} cannot be read") from error
        found += [ws] if ws else []
    return found


def walked(ws: Workspace) -> list:
    """The folders *ws*'s jobs are read from, open or closed: its roots, then the job roots
    it kept in its own ``imported/``, converted before."""
    return list(dict.fromkeys([*ws.roots, *ws.kept]))


def last_open(home_dir: str) -> Workspace | None:
    """The workspace opened last, unless the user closed it or it cannot be read."""
    last = next(iter(list_all(home_dir)), None)
    return None if last is None or last.closed or not readable(last) else last


def find_by_roots(home_dir: str, roots, besides: str = "") -> Workspace | None:
    """The workspace already pointing at exactly these roots, if any; the
    most recently opened. ``besides``: a folder whose roots a workspace may
    hold as well - the runs started from it, each added as it began - so a
    restart with the same paths reopens it, its runs and all."""
    want = sorted(os.path.realpath(r) for r in roots)
    extra = os.path.join(os.path.realpath(besides), "") if besides else None
    for ws in list_all(home_dir):
        held = sorted(os.path.realpath(r) for r in ws.roots)
        if held == want or (extra and [r for r in held if not r.startswith(extra)] == want):
            return ws
    return None


def _free(name: str, taken) -> str:
    """*name*, or the first ``<name>-<n>`` no other workspace has, cut so that it stays a name."""
    if name not in taken:
        return name
    return next(c for c in (f"{name[:NAME_MAX - len(str(i)) - 1].rstrip('-')}-{i}" for i in range(2, 1000)) if c not in taken)


def create(home_dir: str, roots, label: str = "", *, opened: bool = True, exact: bool = False) -> Workspace:
    """A new workspace over *roots*, named after *label* (``exact``: that very name), under the profile lock."""
    with identity.held(ondisk.deadline()):
        return _create(home_dir, roots, label, opened, exact)


def _create(home_dir, roots, label, opened, exact) -> Workspace:
    name, taken = label, set() if exact else {ws.name for ws in list_all(home_dir)}
    os.makedirs(home_dir, exist_ok=True)
    while True:
        if not exact:
            name = slug(label)
            name = _free(name, taken) if name else random_name(taken)
        try:
            os.mkdir(os.path.join(home_dir, name))       # the name is this workspace's from here: another create moves on
            break
        except FileExistsError:
            if exact:
                raise
            taken.add(name)
    now = _now()
    ws = Workspace(name=name, label=label.strip() or name, roots=list(roots), created=now, opened=now if opened else "",
                   closed=not opened, dir=os.path.join(home_dir, name), uid=uuid.uuid4().hex)
    save(ws)
    ws.folder = _folder(ws.dir)                                    # as load reads it
    return ws


def rename(home_dir: str, ws: Workspace, label: str) -> Workspace:
    """*ws* called *label*, and named after it as a new workspace would be:
    its directory moves to the label's slug (suffixed when another has it),
    with everything in it - parsed jobs, imports, judgements - so a
    workspace never carries one name on the page and another on disk. A
    label with nothing to slug keeps the name it has. The roots it reads
    stay where they are; those in its ``imported/`` are named where they
    moved, then their parses dropped: a failure there leaves the rename made,
    the next Refresh clears them."""
    label = (label or "").strip()
    if not label or not os.path.isdir(ws.dir):
        return ws
    name, moved = slug(label), {}
    with identity.held(ondisk.deadline()):
        now = _still(ws, load(home_dir, ws.name))
        if now is None:
            return ws
        if not readable(now):
            raise ValueError(UNREADABLE)
        if name and name != ws.name:
            # a directory there that holds no workspace - left behind, half made - is taken too
            taken = {w.name for w in list_all(home_dir)} | set(os.listdir(home_dir))
            name = _free(name, taken - {ws.name})
            new_dir = os.path.join(home_dir, name)
            old_dir, old_imports = now.dir, os.path.abspath(now.imports_dir)
            os.rename(ws.dir, new_dir)
            from nullius.judge import store
            store.unmark(ws.dir, to=new_dir)
            now.name, now.dir = name, new_dir

            def there(r):
                return os.path.join(os.path.abspath(now.imports_dir), os.path.relpath(os.path.abspath(r), old_imports)) if _inside(r, old_imports) else r
            moved = {there(r): r for r in [*now.roots, *now.job_roots] if _inside(r, old_imports)}
            now.roots, now.job_roots = [there(r) for r in now.roots], [there(r) for r in now.job_roots]
            with _DECODED_LOCK:                                  # parses held under the old folder are read nowhere now
                for path in [p for p in _DECODED if _inside(p, old_dir)]:
                    del _DECODED[path]
        now.label = label
        save(now)
        if moved:                                        # under the lock: a rename after this one moves none of them
            try:
                _drop_moved(now, moved)
            except OSError:
                pass
    ws.name, ws.dir, ws.label, ws.roots, ws.job_roots = now.name, now.dir, now.label, now.roots, now.job_roots
    return ws


def _drop_moved(ws: Workspace, moved: dict) -> None:
    """The parses of the job folders under *moved*'s folders (new path: old path), kept by
    their old path, dropped: in the index or not, as a load that began before wrote them."""
    old = [os.path.join(was, os.path.relpath(d, now)) for now, was in moved.items() for d in parse.find_job_dirs([now])]

    def drop(index):
        for d in {*old, *(d for d in index if _under(d, moved.values()))}:
            _drop(ws, index, d)
    _update_index(ws, drop)


def touch(ws: Workspace) -> None:
    """*ws* opened now: its state alone is written, its record is left as it is."""
    _set_state(ws, opened=_now(), closed=False)


def close(ws: Workspace) -> None:
    """*ws* closed by the user: a restart leaves it closed."""
    _set_state(ws, closed=True)


def delete(home_dir: str, name: str, kept: list | None = None) -> bool:
    """Remove a workspace: its record, its parse cache and its converted
    imports. The job roots it pointed at are not touched, nor the
    judgements of their jobs (`_keep_judgements`). True when it went;
    ValueError, nothing removed, while a run of it is going (``execution.live_in``), or it
    holds judgements kept before or failure analyses of its imports and one of its roots
    cannot be read. Under the profile lock, the workspace read is still the one there and goes
    by one rename into ``.deleting`` (``trash.move``; OSError, nothing removed, when it cannot);
    then ``finish``, then its files. *kept*: given the lines of what stays until the next start."""
    ws = load(home_dir, name)
    if ws is None:
        return False
    from nullius import execution, trash
    from nullius.judge import store
    _check_roots(ws, _analyses(ws))
    env = {**os.environ, "WORKSPACES_DIR": home_dir}
    with identity.held(ondisk.deadline(), env):
        now = _still(ws, load(home_dir, name))
        if now is None:
            return False
        why = execution.live_in(now)
        if why:
            raise ValueError(why)
        entry = trash.move("workspace", now.dir, env)
        fd = None
        with contextlib.suppress(OSError):
            fd = trash.hold(entry)                     # another start's sweep leaves it to this delete
        store.unmark(now.dir)
        with _DECODED_LOCK:                              # parses held under its folder are read nowhere now
            for path in [p for p in _DECODED if _inside(p, now.dir)]:
                del _DECODED[path]
    try:
        said = finish(entry, now.dir)
        if not said:
            try:
                trash.remove(entry)
            except OSError as e:
                said = [f"the files of {now.name} stay in {entry}: {e.strerror or e}; Nullius removes them at its next start"]
    finally:
        if fd is not None:
            os.close(fd)
    if kept is not None:
        kept += said
    return True


def finish(entry: str, was: str) -> list:
    """The judgements and analyses of the workspace moved from *was* to the ``.deleting`` entry
    *entry* kept (``_keep_judgements``), read from the entry, its paths in its old folder read in
    the entry. Safe to repeat: what went is not there to go again. What stays, one line: the entry
    left whole, for the next start. One whose workspace.json went with its files (``trash.remove``),
    no judgement or analysis left in it, has nothing more to keep."""
    try:
        ws = _load(entry, os.path.basename(was))
    except (TypeError, ValueError):
        ws = None
    if ws is None:
        from nullius.judge import store
        from nullius.runs import failure_analysis
        if not (os.path.lexists(os.path.join(entry, "workspace.json")) or any(os.path.lexists(os.path.join(entry, r)) for r in store.ROOTS.values())
                or any(n.startswith(failure_analysis.FILE) for _, _, names in os.walk(os.path.join(entry, "imported")) for n in names)):
            return []                                # its files were going already (``trash.remove``): nothing left to keep
        return [f"{entry} is left as it is: its workspace.json cannot be read"]
    there = lambda r: os.path.join(entry, os.path.relpath(r, was)) if _is_path(r) and _inside(r, was) else r
    if isinstance(ws.roots, list):
        ws.roots = [there(r) for r in ws.roots]
    if isinstance(ws.job_roots, list):
        ws.job_roots = [there(r) for r in ws.job_roots]
    try:
        _keep_judgements(ws)
    except (OSError, ValueError) as e:
        return [f"{entry} is kept for its judgements: {getattr(e, 'strerror', None) or e}"]
    return []


def check_deletable(home_dir: str, name: str) -> None:
    """Raise as `delete` would refuse the workspace *name*, removing nothing."""
    ws = load(home_dir, name)
    if ws is not None:
        _check_roots(ws, _analyses(ws))


def _check_roots(ws: Workspace, made) -> None:
    """ValueError while *ws* holds records its delete could lose - judgements kept before by job
    id, or the failure analyses *made* of its imports - and one of its roots, as registered or as
    converted, cannot be read: its jobs, and so their records, are unknown."""
    from nullius.judge import store
    if not made and not any(os.path.isdir(os.path.join(ws.dir, r)) for r in store.ROOTS.values()):
        return
    unread = [r for r in dict.fromkeys([*ws.roots, *ws.job_roots]) if not parse.listable(r)]
    if unread:
        raise ValueError(f"{ws.label} stays: {unread[0]} cannot be read, so its judgements cannot be kept. Reconnect it or remove the root first.")


def _analyses(ws: Workspace) -> list:
    """The User judge's failure analyses of the workspace's converted imports; ValueError when a
    folder of its imports cannot be listed."""
    from nullius.judge import store
    from nullius.runs import failure_analysis
    try:
        return [os.path.join(d, n) for d, _, names in os.walk(ws.imports_dir, onerror=store._raise)
                for n in names if n.startswith(failure_analysis.FILE)] if os.path.isdir(ws.imports_dir) else []
    except OSError as e:
        raise ValueError(f"{ws.label} stays: {e.filename or ws.imports_dir} cannot be read, so its failure analyses cannot be kept. Try again.")


def _keep_judgements(ws: Workspace) -> None:
    """The judgements a workspace kept before they were kept by job
    (``<workspace>/judgements{,-llm}/``): copied into the user's store under
    the one job its roots hold that owns each (`store.adopt_owned`), then its files moved there whole, so none is
    lost with it - a job its roots no longer reach included - and the User
    judge's failure analyses of its converted imports beside them, under
    ``imported/`` by their job folder's path. Refused while a root, or a folder
    of its imports, cannot be read, since its jobs' records could not be kept."""
    from nullius.judge import store
    old = [d for r in store.ROOTS.values() if os.path.isdir(d := os.path.join(ws.dir, r))]
    made = _analyses(ws)
    if not old and not made:
        return
    _check_roots(ws, made)
    if old and not store.moved(ws.dir):
        store.adopt_owned(ws)                # a record several jobs may own is not copied: it is kept below, whole
    keep = os.path.join(store.home(), "judgements-of-deleted-workspaces", f"{ws.name}~{datetime.now(timezone.utc):%Y%m%dT%H%M%S%fZ}")
    os.makedirs(keep)
    for d in old:
        shutil.move(d, keep)
    for f in made:
        to = os.path.join(keep, os.path.relpath(f, ws.dir))
        os.makedirs(os.path.dirname(to), exist_ok=True)
        shutil.move(f, to)


def holding(home_dir: str, folder: str) -> list:
    """Every workspace with a root in *folder*: [(workspace, those roots)]."""
    return holding_all(home_dir, [folder])[folder]


def holding_all(home_dir: str, folders) -> dict:
    """``holding`` of each of *folders*, each workspace and root read once."""
    inside = {f: os.path.join(os.path.realpath(f), "") for f in folders}
    found = {f: [] for f in folders}
    for ws in list_all(home_dir):
        # the paths of roots it cannot all read too: a holder known, whose Delete is refused (``execution``)
        listed = [r for r in ws.roots if _is_path(r)] if isinstance(ws.roots, list) else []
        real = [(r, os.path.join(os.path.realpath(r), "")) for r in listed]
        for f, prefix in inside.items():
            roots = [r for r, rr in real if rr.startswith(prefix)]
            if roots:
                found[f].append((ws, roots))
    return found


def forget(ws: Workspace, roots, job_dirs) -> None:
    """*ws* without *roots*, and without its parsed jobs of *job_dirs*."""
    def drop_roots(now):                              # a field that is no list of paths stays as it is, to be repaired
        if path_list(now.roots):
            now.roots = [r for r in now.roots if r not in roots]
        if path_list(now.job_roots):
            now.job_roots = [r for r in now.job_roots if r not in roots]
    _change(ws, drop_roots)
    if path_list(ws.job_roots):
        ws.job_roots = [r for r in ws.job_roots if r not in roots]

    def drop(index):
        # a root already gone from disk finds no job dirs: its entries go by where they were
        for d in set(job_dirs) | {d for d in index if _under(d, roots)}:
            _drop(ws, index, d)
    _update_index(ws, drop)


def _under(job_dir: str, roots) -> bool:
    """*job_dir* is one of *roots* or one level in it, as ``parse.find_job_dirs`` finds them."""
    roots = {os.path.normpath(r) for r in roots}
    return os.path.normpath(job_dir) in roots or os.path.dirname(os.path.normpath(job_dir)) in roots


def _drop(ws: Workspace, index: dict, job_dir: str, keep=()) -> None:
    """*job_dir*'s entry in *index* and its parsed job, unless its cache file is one of *keep*."""
    index.pop(job_dir, None)
    path = _cache_file(ws, job_dir)
    if path in keep:
        return
    with _DECODED_LOCK:
        _DECODED.pop(path, None)
    try:
        os.remove(path)
    except OSError:
        pass


def _schema() -> str:
    """The cached shape: both SCHEMAs and the Job and Trial field names, so a cache written
    with another field set is never current, even when two changes bumped SCHEMA alike."""
    shape = hashlib.sha256(" ".join(_JOB_FIELDS + ("/",) + _TRIAL_FIELDS).encode()).hexdigest()[:12]
    return f"schema={SCHEMA}/{parse.SCHEMA}/{shape}"


def signature(job_dir: str) -> str:
    """What the parse of *job_dir* depends on: the files it reads, by size
    and mtime."""
    return _signatures(job_dir)[0]


def _signatures(job_dir: str) -> tuple:
    """(the job's signature, {trial folder: its own part of it}): a trial whose
    part is unchanged parses the same, so a running job re-reads only the
    trials that moved (load_job), not all of them at each one that ends."""
    parts = [_schema()]
    trials = {}
    try:
        names = sorted(os.listdir(job_dir))
    except OSError:
        return "", {}

    def stat(path):
        try:
            st = os.stat(path)
        except OSError:
            return None
        return f"{os.path.relpath(path, job_dir)}:{st.st_size}:{st.st_mtime_ns}"

    for top in ("result.json", "config.json"):
        s = stat(os.path.join(job_dir, top))
        if s:
            parts.append(s)
    for n in names:
        sub = os.path.join(job_dir, n)
        if not os.path.isdir(sub):
            continue
        own = [s for s in (stat(os.path.join(sub, rel)) for rel in
                           ("result.json", os.path.join("agent", "trajectory.json"), os.path.join("agent", "trace.json"),
                            os.path.join("agent", "gateway.log"), os.path.join("verifier", "score.json"),
                            os.path.join("verifier", "parts.json"))) if s]
        parts += own
        trials[sub] = "\n".join(own)
    return hashlib.sha256("\n".join(parts).encode()).hexdigest(), trials


def _head(job_dir: str) -> str:
    """What an ended job's parse can change by without a trial changing in place:
    its own records, and its folder's mtime (a trial folder added or removed)."""
    parts = [_schema()]
    for path in (job_dir, os.path.join(job_dir, "result.json"), os.path.join(job_dir, "config.json")):
        try:
            st = os.stat(path)
        except OSError:
            parts.append("-")
            continue
        parts.append(f"{st.st_size}:{st.st_mtime_ns}")
    return "\n".join(parts)


def heads(roots) -> tuple:
    """``_head`` of each of *roots* and of each entry in it: what
    ``parse.find_job_dirs`` over them, and the parse of an ended job found
    there, can change by. A page's summary of ended jobs is kept while this is.
    shortcut: a change inside a trial folder alone (a trial's result.json, or
    the first one of a job without events.jsonl) or a link retargeted is not
    seen; key on ``signature`` of each job if those must show."""
    out = []
    for root in roots:
        try:
            names = sorted(os.listdir(root))
        except OSError:
            out.append((root, None))
            continue
        out.append((root, _head(root), tuple((n, _head(os.path.join(root, n))) for n in names)))
    return tuple(out)


def _ended(job: parse.Job) -> bool:
    """Its result records a finish and nothing running or pending: its trials are final."""
    return job.finished_at is not None and job.state == "finished"


def _encode(obj):
    if isinstance(obj, datetime):
        return {"$dt": obj.isoformat()}
    raise TypeError(f"not serialisable: {type(obj).__name__}")


def _decode(d):
    if "$dt" in d and len(d) == 1:
        return datetime.fromisoformat(d["$dt"])
    return d


_JOB_FIELDS = tuple(f.name for f in fields(parse.Job))
_TRIAL_FIELDS = tuple(f.name for f in fields(parse.Trial))


def job_to_dict(job: parse.Job) -> dict:
    """*job* as plain values, its containers shared, not copied: read it, never change it.
    No field holds a dataclass, so ``asdict``'s deep copy of every trial is not needed."""
    out = {n: getattr(job, n) for n in _JOB_FIELDS}
    out["trials"] = [_trial_to_dict(t) for t in job.trials]
    return out


def _trial_to_dict(trial: parse.Trial) -> dict:
    return {n: getattr(trial, n) for n in _TRIAL_FIELDS}


def job_from_dict(data: dict) -> parse.Job:
    trial_fields = {f.name for f in fields(parse.Trial)}
    trials = []
    for t in data.get("trials") or []:
        t = {k: v for k, v in t.items() if k in trial_fields}
        t["phases"] = {k: tuple(v) for k, v in (t.get("phases") or {}).items()}
        trials.append(parse.Trial(**t))
    job_fields = {f.name for f in fields(parse.Job)}
    body = {k: v for k, v in data.items() if k in job_fields and k != "trials"}
    job = parse.Job(**body)
    job.trials = trials
    return job


def _cache_file(ws: Workspace, job_dir: str) -> str:
    key = hashlib.sha256(os.path.realpath(job_dir).encode()).hexdigest()[:20]
    return os.path.join(ws.jobs_dir, f"{key}.json")


_NOT_JOBS = ("index.json", "counts.json")    # in jobs/ beside the job caches


def _index_path(ws: Workspace) -> str:
    return os.path.join(ws.jobs_dir, "index.json")


INDEX_VERSION = 1   # bump when what index.json holds changes
_ENTRY = {"job_id": str, "n_trials": int, "dataset": str, "agent": str, "signature": str, "head": str}


def job_index(ws: Workspace) -> dict:
    """job dir → {job_id, n_trials, dataset, agent}: what the rail lists without parsing;
    an ended job's also its signature and head (_note_in_index). The file is
    ``{"version", "jobs"}``; one written before it had a version is the bare map.
    A file that cannot be read is no index, and an entry that is not one is left out, as
    is a field of the wrong type: no reader has to check one."""
    try:
        with open(_index_path(ws), encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):                     # not JSON, not UTF-8
        return {}
    if isinstance(data, dict) and "version" in data:
        data = data.get("jobs") if data["version"] == INDEX_VERSION else None
    if not isinstance(data, dict):
        return {}
    return {d: {k: v for k, v in e.items() if v is None or isinstance(v, _ENTRY.get(k, object))}
            for d, e in data.items() if isinstance(e, dict)}


def holding_job(home_dir: str, job_id: str) -> list:
    """The workspaces that hold the job *job_id*, or the folder a view ``<folder>~<agent>``
    is of; most recently opened first. Its index tells, of a folder still there, no job read;
    the folder names under its roots for one never read, which has none."""
    ids = {job_id, job_id.rsplit("~", 1)[0]}

    def holds(ws):
        if os.path.isfile(_index_path(ws)):
            return any(e.get("job_id") in ids and os.path.isdir(d) for d, e in job_index(ws).items())
        return readable(ws) and any(os.path.basename(d) in ids for d in parse.find_job_dirs(walked(ws)))
    return [ws for ws in list_all(home_dir) if holds(ws)]


def _noted_head(job_dir: str, sig, index: dict) -> str | None:
    """The head *index* noted for *job_dir* while its signature was *sig*."""
    entry = index.get(job_dir)
    return entry.get("head") if sig and entry and entry.get("signature") == sig else None


def _note_in_index(job_dir: str, job: parse.Job, index: dict, sig: str = "", head: str = "") -> bool:
    """The job's entry in the rail's *index*, changed in place, and an ended job's head with
    the signature it was seen with. True when it changed."""
    entry = {"job_id": job.job_id, "n_trials": len(job.trials), "dataset": job.dataset,
             "agent": job.agent_label or job.agent_name}
    if sig and head and _ended(job):
        entry.update(signature=sig, head=head)
    if index.get(job_dir) == entry:
        return False
    index[job_dir] = entry
    return True


def _merge_index(ws: Workspace, now: dict, before: dict, after: dict) -> None:
    """What a reader changed from *before* to *after*, made to *now*, the index as the file
    holds it. An entry another writer changed or dropped meanwhile is left as theirs. A job
    new here enters only while the workspace still holds its root: a forget meanwhile took
    it out, and its parse goes too. Nor without its parse file as this reader left it: a
    Refresh meanwhile took it, and the job is read again."""
    held = _holds(ws) if after.keys() - before.keys() else None
    for d in before.keys() | after.keys():
        was, new = before.get(d), after.get(d)
        if was == new or now.get(d) != was:
            continue
        if new is None:
            del now[d]
        elif was is None and held is not None and not held(d):
            _drop(ws, now, d, {_cache_file(ws, k) for k in now})
        elif was is None and not _cached_as(_cache_file(ws, d), new.get("signature")):
            with _DECODED_LOCK:
                _DECODED.pop(_cache_file(ws, d), None)
        else:
            now[d] = new


def _holds(ws: Workspace) -> Callable | None:
    """Whether *ws*, as its record is now, holds a job folder: one under a folder it reads
    (``walked``). None when the record cannot be read."""
    try:
        now = load(os.path.dirname(ws.dir), ws.name)
    except (TypeError, ValueError):
        now = None
    if now is None:
        return None
    if readable(now):
        kept = walked(now)
    else:                                # one that cannot all be read holds only what its paths name
        listed = lambda rs: [r for r in rs if _is_path(r)] if isinstance(rs, list) else []
        kept = listed(now.roots) + [r for r in listed(now.job_roots) if _inside(r, now.imports_dir)]
    return lambda job_dir: _under(job_dir, kept)


@contextlib.contextmanager
def _publishing(ws: Workspace):
    """Under the profile lock, whether the workspace in *ws*'s folder is still *ws*
    (``identity.workspace``): a write made for it lands there, else it is dropped. False too
    when the lock is not had in time: what is published here is a cache, read again later."""
    try:
        hold = identity.held(ondisk.deadline())
        hold.__enter__()
    except ondisk.Busy:
        yield False
        return
    try:
        mine = ws.uid or ws.created or None
        yield mine is not None and identity.workspace(ws.dir) == mine
    finally:
        hold.__exit__(None, None, None)


def _update_index(ws: Workspace, change: Callable) -> None:
    """``change`` made in place to the index as the file holds it, under the profile lock: of two
    writers at once, each reads what the other wrote, so neither change is lost. Nothing
    once the workspace's folder is gone, renamed or deleted (``_publishing``): no writer that
    began before makes its old folder again, nor writes into a workspace made under its name."""
    if not _jobs_folder(ws):
        return
    try:
        with _publishing(ws) as same:
            if not same:
                return
            index = job_index(ws)
            before = dict(index)
            change(index)
            if index != before:
                _write_index(ws, index)
    except FileNotFoundError:                   # its folder moved away meanwhile
        pass


def _jobs_folder(ws: Workspace) -> bool:
    """*ws*'s ``jobs/`` there, made in its folder when need be. False once that folder is
    gone, renamed or deleted: no writer that began before makes it again."""
    try:
        os.mkdir(ws.jobs_dir)
    except FileExistsError:
        pass
    except FileNotFoundError:
        return False
    return True


def _write_index(ws: Workspace, index: dict) -> None:
    data = {"version": INDEX_VERSION, "jobs": index}
    ondisk.write_whole(_index_path(ws), lambda fh: json.dump(data, fh, ensure_ascii=False, indent=1))


COUNTS_VERSION = 3   # bump when what counts.json holds, or how its runs are counted, changes


def _key_digest(key) -> str:
    return hashlib.sha256(json.dumps(key, default=str).encode()).hexdigest()


def stored_counts(ws: Workspace, key) -> dict | None:
    """The counts ``store_counts`` kept for *ws* under *key*, else None: no
    trial is read. Plain JSON, job-level only: ``{"version", "key", "counts"}``."""
    try:
        with open(os.path.join(ws.jobs_dir, "counts.json"), encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return None
    counts = data.get("counts") if isinstance(data, dict) else None
    if (isinstance(counts, dict) and data.get("version") == COUNTS_VERSION and data.get("key") == _key_digest(key)
            and all(isinstance(counts.get(k), int) for k in ("runs", "checks"))):
        return counts
    return None


def store_counts(ws: Workspace, key, counts: dict | None) -> None:
    """*counts* of *ws* kept beside its job caches under *key*; None removes them. Nothing
    kept once *ws*'s folder is gone, renamed or deleted (``_write_cache``)."""
    path = os.path.join(ws.jobs_dir, "counts.json")
    if counts is not None and not _jobs_folder(ws):
        return
    with _publishing(ws) as same:
        if not same:
            return
        try:
            if counts is None:
                os.remove(path)
            else:
                ondisk.write_whole(path, json.dumps({"version": COUNTS_VERSION, "key": _key_digest(key), "counts": counts}))
        except OSError:                         # none to remove, or its folder moved away meanwhile
            pass


# Jobs already decoded in this process, by cache file: (signature, Job, trial
# signatures, head). A page that loads the workspace then skips the JSON decode
# and the rebuild of every unchanged job. A Job is never changed once loaded
# (parse.split_agents and the compare page make new ones with dataclasses.replace).
_DECODED: dict = {}
_DECODED_LOCK = threading.Lock()


def _read_cache(path: str, job_dir: str) -> tuple | None:
    """(signature, head, Job) of the cache file *path* when it is *job_dir*'s, else None."""
    try:
        with open(path, encoding="utf-8") as fh:
            cached = json.load(fh, object_hook=_decode)
        # "agents": a cache from before split_agents knows nothing of a job's several agents
        if cached.get("dir") == job_dir and "agents" in cached.get("job", {}):
            return cached.get("signature"), cached.get("head"), job_from_dict(cached["job"])
    except (OSError, json.JSONDecodeError, TypeError, KeyError, ValueError, AttributeError):
        pass
    return None


def _cached_as(path: str, sig: str | None) -> bool:
    """Whether the cache file *path* is there, and written with the signature *sig* when
    one is given: by its first bytes, as ``_write_cache`` lays them."""
    want = json.dumps({"signature": sig}, ensure_ascii=False)[:-1] if sig else "{"
    try:
        with open(path, encoding="utf-8") as fh:
            return fh.read(len(want)) == want
    except (OSError, ValueError):
        return False


def _write_cache(ws: Workspace, path: str, sig: str, head: str, job: parse.Job) -> bool:
    """*job*'s parse kept in *ws*'s ``jobs/``: written beside it, then put in place
    (``_publishing``). False, nothing kept, once *ws*'s folder is gone, renamed or deleted: no
    parse that began before makes its old folder again, nor lands in a workspace made under its name."""
    if not _jobs_folder(ws):
        return False
    body = {n: getattr(job, n) for n in _JOB_FIELDS if n != "trials"}
    dumps = lambda obj: json.dumps(obj, default=_encode, ensure_ascii=False)     # the C encoder; json.dump's is Python

    def write(fh):
        # one trial's text in memory at a time: each dict's closing brace cut and written last
        fh.write(dumps({"signature": sig, "head": head, "dir": job.dir, "cached": _now()})[:-1])
        fh.write(', "job": ' + dumps(body)[:-1] + ', "trials": [')
        for i, t in enumerate(job.trials):
            fh.write(("," if i else "") + dumps(_trial_to_dict(t)))
        fh.write("]}}")
    staged = os.path.join(ws.jobs_dir, f".{uuid.uuid4().hex}.part")
    try:
        ondisk.write_whole(staged, write)
    except FileNotFoundError:                   # its folder moved away meanwhile
        return False
    with _publishing(ws) as same:
        if same:
            try:
                os.replace(staged, path)
                return True
            except FileNotFoundError:
                pass
    with contextlib.suppress(OSError):
        os.unlink(staged)
    return False


def load_job(ws: Workspace, job_dir: str, index: dict | None = None, runs: Callable | None = None,
             keep: bool = True) -> tuple:
    """(Job, from_cache). Parses only when the signature changed; an ended job
    whose head is unchanged is not stated trial by trial. ``index``: the
    rail's index as load_jobs holds it, noted in place; without it, the file's,
    read before the parse, so that a load that ended meanwhile keeps its entry
    (``_merge_index``). ``runs``: job folder
    -> the end of the run of this application that writes that very folder
    (``execution.run_ends``), None while that run goes on, "" when none does.
    ``keep``: False writes nothing, a parse or the index."""
    if index is not None:
        return _load_job(ws, job_dir, index, runs, keep)
    index = job_index(ws)
    entry = lambda: {job_dir: index[job_dir]} if job_dir in index else {}
    before = entry()
    found = _load_job(ws, job_dir, index, runs, keep)
    if keep and entry() != before:
        _update_index(ws, lambda now: _merge_index(ws, now, before, entry()))
    return found


def _load_job(ws: Workspace, job_dir: str, index: dict, runs: Callable | None, keep: bool = True) -> tuple:
    run = runs(job_dir) if runs else ""
    short = run is not None     # the head alone may answer
    head = _head(job_dir) + (f"\nrun={run}" if run else "")       # before anything is read: a change after it is caught next time
    path = _cache_file(ws, job_dir)
    with _DECODED_LOCK:
        known = _DECODED.get(path)
    if short and known is not None and known[1].dir == job_dir and known[3] == head and _ended(known[1]):
        _note_in_index(job_dir, known[1], index, known[0], head)
        return known[1], True
    cached = _read_cache(path, job_dir) if known is None else None
    if (short and cached is not None and _ended(cached[2])
            and head in (cached[1], _noted_head(job_dir, cached[0], index))):
        with _DECODED_LOCK:
            _DECODED[path] = (cached[0], cached[2], {}, head)
        _note_in_index(job_dir, cached[2], index, cached[0], head)
        return cached[2], True
    sig, trial_sigs = _signatures(job_dir)
    if sig:
        if known is not None and known[0] == sig and known[1].dir == job_dir:
            with _DECODED_LOCK:
                _DECODED[path] = (sig, known[1], known[2], head)
            _note_in_index(job_dir, known[1], index, sig, head)
            return known[1], True
        if known is not None:
            cached = _read_cache(path, job_dir)
        if cached is not None and cached[0] == sig:
            with _DECODED_LOCK:
                _DECODED[path] = (sig, cached[2], trial_sigs, head)
            _note_in_index(job_dir, cached[2], index, sig, head)     # read by its head from the next process on
            return cached[2], True
    reuse = None
    if known is not None and known[1].dir == job_dir:
        before = {t.dir: t for t in known[1].trials}
        old_sigs = known[2]
        # a trial whose own files are as they were parses the same: kept, not read again
        reuse = lambda sub: before.get(sub) if old_sigs.get(sub) and old_sigs.get(sub) == trial_sigs.get(sub) else None
    job = parse.parse_job(job_dir, reuse=reuse)
    if sig and keep and _write_cache(ws, path, sig, head, job):
        with _DECODED_LOCK:
            _DECODED[path] = (sig, job, trial_sigs, head)
        _note_in_index(job_dir, job, index, sig, head)
    return job, False


def load_jobs(ws: Workspace, roots, runs: Callable | None = None, keep: bool = True) -> list:
    """Every job under *roots*, each from the cache when its files are
    unchanged. Same order and de-duplication as ``parse.load_all``.
    ``runs``: as ``load_job``'s. ``keep``: False writes nothing: a parse the
    cache does not hold is not kept, nor what changed in the index."""
    # the rail's index read once and written once, not once per job: what changed in it here,
    # applied to the file as it is then
    index = job_index(ws)
    before = dict(index)
    dirs = parse.find_job_dirs(roots)
    with verifier.held():
        jobs = [load_job(ws, d, index, runs, keep)[0] for d in dirs]
    if not keep:
        return parse.split_agents(jobs)
    # a job folder gone from disk, or no longer found under these roots, leaves the index
    found = set(dirs)
    # one under a root that cannot be read (unmounted) stays: whether it is gone is unknown
    gone = [d for d in index if d not in found and (_under(d, roots) or not os.path.isdir(d) and os.path.isdir(os.path.dirname(d)))]
    if gone:
        keep = {_cache_file(ws, d) for d in dirs}      # the same folder found by another path
        for d in gone:
            _drop(ws, index, d, keep)
        store_counts(ws, None, None)
    if index != before:
        _update_index(ws, lambda now: _merge_index(ws, now, before, index))
    return parse.split_agents(jobs)


def clear_cache(ws: Workspace) -> int:
    """Drop every cached parse (the index too), this process's decoded jobs
    included. Returns how many jobs."""
    with _DECODED_LOCK:
        for path in [p for p in _DECODED if os.path.dirname(p) == ws.jobs_dir]:
            del _DECODED[path]
    if not os.path.isdir(ws.jobs_dir):
        return 0
    with identity.held(ondisk.deadline()):              # no index writer puts back what goes here
        if identity.workspace(ws.dir) != (ws.uid or ws.created or None):
            return 0                                     # another workspace under its name: not this one's to clear
        names = [n for n in os.listdir(ws.jobs_dir) if n.endswith(".json")]
        for n in names:
            try:
                os.remove(os.path.join(ws.jobs_dir, n))
            except OSError:
                pass
    return len([n for n in names if n not in _NOT_JOBS])
