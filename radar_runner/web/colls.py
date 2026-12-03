"""The collections as the status page shows them: the newest ones, and one in detail.

Read only, and bounded: the names of at most MAX_NAMES directories are looked
at, collection.json (at most 256 kB) is read for the newest `shown` only, and
a collection's size is the sum of at most MAX_FILES directory entries,
its subdirectories included. The
offload state comes from the end of the offload's record (at most
RECORD_TAIL bytes): cheap, and enough for the newest collections; it counts
the files the record names, so it says "at least".
"""
import os

from . import files
from .gather import _get, _list, _size, _text, duration
from ..manager.collection import META_FILE, NAME_RE

MAX_NAMES = 100000
MAX_FILES = 2000
FILES_SHOWN = 300
RECORD_TAIL = 512 << 10
PREVIEW_FILES = {"echogram.png": "image/png", "trace.svg": "image/svg+xml"}
PREVIEW_META = "preview.json"
MAX_IMAGE = 2 << 20


def names(root):
    """(collection names, newest first; cut short?)."""
    found = []
    entries, more = files.listing(root, MAX_NAMES)
    for name, is_dir, _ in entries:
        if is_dir and files.collection_name(name):
            m = NAME_RE.match(name)
            found.append((int(m.group(1)), int(m.group(2)), name))
    found.sort(reverse=True)
    return [name for _, _, name in found], more


def offloaded(data_root, wanted):
    """{collection name: files in the offload's record}, from the end of the record; None if there is no record."""
    directory = os.path.join(data_root, "offload")
    try:
        dir_fd = files.open_dir(directory)
    except OSError:
        return None
    try:
        fd = files.open_in(dir_fd, "offloaded.txt")
        try:
            size = os.fstat(fd).st_size
            raw = files.read_fd(fd, RECORD_TAIL, max(size - RECORD_TAIL, 0))
        finally:
            os.close(fd)
    except OSError:
        return None
    finally:
        os.close(dir_fd)
    counts = {name: set() for name in wanted}
    for line in raw.split(b"\n")[1 if size > RECORD_TAIL else 0:-1]:
        parts = line.split(b" ")
        if len(parts) >= 5 and parts[1] == b"ok" and parts[3].startswith(b"collections/"):
            pieces = parts[3].decode("utf-8", "replace").split("/")
            if len(pieces) >= 3 and pieces[1] in counts:
                counts[pieces[1]].add("/".join(pieces[2:]))
    return {name: len(done) for name, done in counts.items()}


def tree(directory, limit=MAX_FILES, depth=3):
    """(files, bytes, cut short?) of a collection with its subdirectories (turn_on_check/): what the offload counts."""
    entries, more = files.listing(directory, limit)
    count = sum(1 for e in entries if not e[1])
    size = sum(e[2] for e in entries)
    left = limit - len(entries)
    for name, is_dir, _ in entries:
        if is_dir:
            if depth <= 1 or left <= 0:
                more = True
                continue
            n, b, m = tree(os.path.join(directory, name), left, depth - 1)
            count, size, more, left = count + n, size + b, more or m, left - n
    return count, size, more


def summary(root, name, current, boot_id):
    """One row of the list. `current`: the collection the manager says is in progress, or None."""
    directory = os.path.join(root, name)
    meta, problem = files.read_json(directory, META_FILE)
    count, size, more = tree(directory)
    row = {"name": name, "size": _size(size) + ("+" if more else ""), "files": count}
    if meta is None:
        row.update(start=None, duration=None, ended=f"collection.json {problem}", flags=[], trigger=None, time_base=None)
        return row
    end = meta.get("end")
    start = _get(meta, "recording_started") or _get(meta, "created")
    if isinstance(end, dict):
        ended = (_text(end.get("how")) or "ended") + (f": {_text(end['reason'])}" if end.get("reason") else "")
        length = _span(start, end)
    elif name == current:
        ended, length = "in progress", None
    elif meta.get("boot_id") == boot_id and current is None:
        ended, length = "no end recorded (in progress, or cut off)", None
    else:
        ended, length = "cut off: no end recorded (power cut or crash)", None
    row.update(start=_text(_get(meta, "created", "time_utc")), duration=length, ended=ended,
               flags=_list(meta.get("flags")), trigger=_text(meta.get("trigger")),
               time_base=_text(_get(meta, "timing", "time_base")),
               recorded=_get(meta, "recording_started") is not None)
    return row


def _span(start, end):
    a, b = _get(start, "uptime_s"), _get(end, "uptime_s")
    if type(a) in (int, float) and type(b) in (int, float) and b >= a:
        return duration(b - a)
    return None


def recent(data_root, shown, current, boot_id):
    """{"collections": [row], "total", "problem"} for the newest `shown`."""
    root = os.path.join(data_root, "collections")
    if not os.path.isdir(root):
        return {"collections": [], "total": 0, "problem": "no collections directory (is the data drive mounted?)"}
    found, more = names(root)
    rows = [summary(root, name, current, boot_id) for name in found[:shown]]
    done = offloaded(data_root, [r["name"] for r in rows])
    for row in rows:
        row["offloaded"] = "no offload record" if done is None else f"at least {done[row['name']]} of {row['files']} files"
    return {"collections": rows, "total": len(found), "problem": "more directories than are looked at" if more else ""}


def detail(data_root, name):
    """What the page of one collection shows, or None if there is no such collection."""
    if files.collection_name(name) is None:
        return None
    directory = os.path.join(data_root, "collections", name)
    try:
        os.close(files.open_dir(directory))     # a directory, not a link to one
    except OSError:
        return None
    meta, problem = files.read_json(directory, META_FILE)
    entries, more = files.listing(directory, MAX_FILES)
    entries.sort()
    previews = os.path.join(data_root, "previews", name)
    info, _ = files.read_json(previews, PREVIEW_META, 16 << 10)
    return {"name": name, "meta": meta, "meta_problem": problem,
            "files": [(n + ("/" if d else ""), _size(s) if not d else "") for n, d, s in entries[:FILES_SHOWN]],
            "more_files": more or len(entries) > FILES_SHOWN,
            "images": [f for f in PREVIEW_FILES if image(data_root, name, f) is not None],
            "preview": info}


def image(data_root, name, file_name):
    """(content type, bytes) of a preview image that is complete, else None."""
    if files.collection_name(name) is None or file_name not in PREVIEW_FILES:
        return None
    raw, size = files.read_in(os.path.join(data_root, "previews", name), file_name, MAX_IMAGE)
    if raw is None or size > MAX_IMAGE:
        return None
    if file_name.endswith(".png"):
        whole = raw.startswith(b"\x89PNG\r\n\x1a\n") and raw.endswith(b"IEND\xaeB`\x82")
    else:
        whole = raw.startswith(b"<svg ") and raw.rstrip().endswith(b"</svg>") and b"<script" not in raw.lower()
    return (PREVIEW_FILES[file_name], raw) if whole else None
