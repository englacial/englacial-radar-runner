"""Reading files for the status page: bounded, never through a symbolic link, never raising.

Every file the web service opens goes through `read_in`: the directory is
opened without following a link, the name is one plain name (no separator),
the file must be a regular file, and at most `max_bytes` are read. A name that
comes from a request is first checked by `collection_name`.
"""
import json
import os
import re
import stat

from ..manager.collection import NAME_RE

# The manager's NAME_RE fixes how a collection's name starts; the manager writes only these
# characters after it. Anything else in a request is not a collection.
_PLAIN = re.compile(r"[A-Za-z0-9_]{1,80}\Z")
MAX_JSON = 256 << 10


def collection_name(text):
    """`text` if it is a collection's name as the manager makes them, else None."""
    if isinstance(text, str) and _PLAIN.match(text) and NAME_RE.match(text):
        return text
    return None


def open_dir(path):
    """A descriptor of the directory `path` itself (not of what a link there points to). Raises OSError."""
    return os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)


def open_in(dir_fd, name):
    """A descriptor of the regular file `name` in an open directory. Raises OSError."""
    if not name or "/" in name or "\0" in name or name in (".", ".."):
        raise OSError("not a plain file name")
    fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC, dir_fd=dir_fd)
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise OSError("not a regular file")
    except OSError:
        os.close(fd)
        raise
    return fd


def read_fd(fd, max_bytes, offset=0):
    """Up to `max_bytes` from `offset`. Raises OSError."""
    parts, left = [], max_bytes
    while left > 0:
        block = os.pread(fd, min(left, 1 << 16), offset)
        if not block:
            break
        parts.append(block)
        offset += len(block)
        left -= len(block)
    return b"".join(parts)


def read_in(directory, name, max_bytes):
    """(the file's first `max_bytes` bytes, its size), or (None, 0) if it cannot be read."""
    try:
        dir_fd = open_dir(directory)
    except OSError:
        return None, 0
    try:
        fd = open_in(dir_fd, name)
        try:
            return read_fd(fd, max_bytes), os.fstat(fd).st_size
        finally:
            os.close(fd)
    except OSError:
        return None, 0
    finally:
        os.close(dir_fd)


def read_json(directory, name, max_bytes=MAX_JSON):
    """(the JSON object in a file, "") or (None, why not). A file cut short or not JSON is "unreadable"."""
    raw, size = read_in(directory, name, max_bytes + 1)
    if raw is None:
        return None, "missing"
    if len(raw) > max_bytes:
        return None, "unreadable (too large)"
    try:
        data = json.loads(raw)
    except (ValueError, RecursionError):
        return None, "unreadable"
    if not isinstance(data, dict):
        return None, "unreadable"
    return data, ""


def listing(directory, limit):
    """([(name, is a directory, size)], cut short?) of a directory, links left out; at most `limit` entries."""
    out, more = [], False
    try:
        with os.scandir(directory) as entries:
            for entry in entries:
                if len(out) >= limit:
                    more = True
                    break
                try:
                    if entry.is_symlink():
                        continue
                    is_dir = entry.is_dir(follow_symlinks=False)
                    size = 0 if is_dir else entry.stat(follow_symlinks=False).st_size
                except OSError:
                    continue
                out.append((entry.name, is_dir, size))
    except OSError:
        pass
    return out, more
