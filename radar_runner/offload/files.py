"""Which files on the data drive are complete, and in which order they are offloaded.

Read only: nothing here opens a file for writing, renames or deletes.

    <data_root>/collections/b00042_s003_20261119T015500Z/...    the radar manager's collections
    <data_root>/telemetry/b00042/ola_b00042_00001_20261119.csv  the sensor logs

A file is offloaded only when nothing will write to it again. That is decided
from the structure the writers keep, never from the clock (it has no battery):

Collections (radar_runner/manager/collection.py)
  * `collection.json` says how the collection ended (`"end"` is set): every
    file in the directory is complete.
  * `collection.json` carries the boot ID of another boot: the collection was
    cut off by a power cut or a crash and nothing writes there again. Every
    file is complete as it is: the last data file may end in a partial record
    (the data is valid up to the last complete record) and `collection.json`
    still says `"end": null`, which is the true state.
  * `collection.json` is missing or unreadable: complete once a later
    collection exists (the manager writes one collection at a time).
  * Otherwise the collection is in progress. A file `name.N` is complete when
    `name.N+1` exists, and `name` when `name.1` exists: the radar closes
    `rx_samps.bin.3` before it opens `.4`, and the manager's log parts work
    the same way. Everything else waits for the end of the collection.

Sensor logs (radar_runner/telemetry/csvlog.py)
  * The boot directory's `.boot_id` names another boot: every file is
    complete (the last line of a file cut off by a power cut may be torn;
    readers drop a last line without a newline).
  * This boot, or no marker: a file is complete when the same source has a
    file with a higher sequence number (a file is never opened twice).

On top of that a file must not have changed, as this service sees it, for
`settle_s` (Settle, below): that covers the moment between the radar closing a
file and the manager syncing it.
"""
import json
import os
import re
from dataclasses import dataclass

from radar_runner.manager.collection import META_FILE, NAME_RE
from radar_runner.telemetry.csvlog import MARKER, _BOOT_DIR, _NAME

COLLECTIONS, TELEMETRY = "collections", "telemetry"
OLDEST, NEWEST = "oldest", "newest"
SMALL_BYTES = 1 << 20           # within a directory, files below this go first (metadata, short logs)
MAX_META_BYTES = 1 << 20
_NUMBERED = re.compile(r"^(?P<stem>.+)\.(?P<n>\d+)$")
_DIGITS = re.compile(r"(\d+)")


@dataclass
class Found:
    rel: str            # path below the data root, with "/"; also the path below the unit's place in the bucket
    path: str
    size: int
    mtime_ns: int
    complete: bool      # nothing writes to it again
    kind: str           # COLLECTIONS or TELEMETRY
    boot: int           # from the directory name
    seq: int            # collections: the sequence number within the boot


def _regular_files(directory, recursive):
    """[(path below `directory`, DirEntry)] of the regular files; links are never followed."""
    out, stack = [], [""]
    while stack:
        sub = stack.pop()
        try:
            entries = list(os.scandir(os.path.join(directory, sub)))
        except OSError:
            continue
        for e in entries:
            rel = f"{sub}/{e.name}" if sub else e.name
            try:
                if e.is_symlink():
                    continue
                if e.is_dir(follow_symlinks=False):
                    if recursive:
                        stack.append(rel)
                elif e.is_file(follow_symlinks=False):
                    out.append((rel, e))
            except OSError:
                continue
    return out


def _skipped(name):
    """Temporary files of the writers, and names that the one-line-per-file record cannot hold."""
    return name.endswith(".tmp") or name == ".probe" or "\n" in name or "\r" in name


def _successor(rel, names):
    """Has the writer moved on to the next numbered file after `rel`?"""
    m = _NUMBERED.match(rel)
    if m:
        return f"{m.group('stem')}.{int(m.group('n')) + 1}" in names
    return f"{rel}.1" in names


def collection_meta(directory):
    """(ended, boot ID) from collection.json; (None, None) if it cannot be read."""
    try:
        with open(os.path.join(directory, META_FILE), "rb") as f:
            data = json.loads(f.read(MAX_META_BYTES))
        if not isinstance(data, dict):
            raise ValueError
    except (OSError, ValueError, RecursionError):
        return None, None
    boot_id = data.get("boot_id")
    return data.get("end") is not None, boot_id if isinstance(boot_id, str) and boot_id else None


def scan(data_root, boot_id):
    """Every file that may be offloaded, now or later: ([Found], [problem texts])."""
    found, problems = [], []
    root = os.path.join(data_root, COLLECTIONS)
    try:
        names = sorted(n for n in os.listdir(root) if NAME_RE.match(n))
    except FileNotFoundError:
        names = []
    except OSError as e:
        names = []
        problems.append(f"cannot list {root}: {e.strerror}")
    keys = {n: tuple(int(x) for x in NAME_RE.match(n).groups()) for n in names}
    newest = max(keys.values(), default=None)
    for name in names:
        directory = os.path.join(root, name)
        if os.path.islink(directory) or not os.path.isdir(directory):
            continue
        ended, made_in = collection_meta(directory)
        if ended is None:
            finished = keys[name] != newest
        else:
            finished = ended or (made_in is not None and bool(boot_id) and made_in != boot_id)
        files = [(rel, e) for rel, e in _regular_files(directory, True) if not _skipped(e.name)]
        present = {rel for rel, _ in files}
        for rel, e in files:
            try:
                st = e.stat(follow_symlinks=False)
            except OSError:
                continue
            found.append(Found(f"{COLLECTIONS}/{name}/{rel}", e.path, st.st_size, st.st_mtime_ns,
                               finished or _successor(rel, present), COLLECTIONS, *keys[name]))
    root = os.path.join(data_root, TELEMETRY)
    try:
        names = sorted(n for n in os.listdir(root) if _BOOT_DIR.match(n))
    except FileNotFoundError:
        names = []
    except OSError as e:
        names = []
        problems.append(f"cannot list {root}: {e.strerror}")
    for name in names:
        directory = os.path.join(root, name)
        if os.path.islink(directory) or not os.path.isdir(directory):
            continue
        try:
            with open(os.path.join(directory, MARKER)) as f:
                marker = f.read(200).strip()
        except OSError:
            marker = ""
        other_boot = bool(marker) and bool(boot_id) and marker != boot_id
        files = [(rel, e) for rel, e in _regular_files(directory, False)
                 if rel == MARKER or _NAME.match(rel)]
        highest = {}
        for rel, _ in files:
            m = _NAME.match(rel)
            if m:
                highest[m.group("source")] = max(highest.get(m.group("source"), 0), int(m.group("seq")))
        for rel, e in files:
            m = _NAME.match(rel)
            complete = other_boot or (m is not None and int(m.group("seq")) < highest[m.group("source")])
            try:
                st = e.stat(follow_symlinks=False)
            except OSError:
                continue
            found.append(Found(f"{TELEMETRY}/{name}/{rel}", e.path, st.st_size, st.st_mtime_ns, complete,
                               TELEMETRY, int(_BOOT_DIR.match(name).group(1)), 0))
    return found, problems


def _natural(text):
    return [int(part) if part.isdigit() else part for part in _DIGITS.split(text)]


def ordered(found, order):
    """`found` in upload order.

    Directory by directory: by boot, the collections of a boot before its sensor logs, a
    boot's collections by sequence number; NEWEST starts with the last boot and its last
    collection, OLDEST with the first. Inside a directory always the same way: the small
    files first (the metadata and short logs say what the data is), then the rest in the
    order of writing (rx_samps.bin.0, .1, .2 ...).
    """
    sign = -1 if order == NEWEST else 1
    return sorted(found, key=lambda f: (sign * f.boot, 0 if f.kind == COLLECTIONS else 1, sign * f.seq,
                                        _natural(os.path.dirname(f.rel)), f.size >= SMALL_BYTES,
                                        _natural(os.path.basename(f.rel))))


class Settle:
    """Since when each file has been seen unchanged, on a clock that is never stepped."""

    def __init__(self, settle_s):
        self.settle_s = settle_s
        self._seen = {}         # rel -> (size, mtime_ns, since)

    def update(self, found, now):
        """Remember what `found` shows; forget files that are gone."""
        seen = {}
        for f in found:
            old = self._seen.get(f.rel)
            seen[f.rel] = old if old is not None and old[:2] == (f.size, f.mtime_ns) else (f.size, f.mtime_ns, now)
        self._seen = seen

    def settled(self, f, now):
        old = self._seen.get(f.rel)
        return old is not None and old[:2] == (f.size, f.mtime_ns) and now - old[2] >= self.settle_s

    def restart(self, rel):
        self._seen.pop(rel, None)
