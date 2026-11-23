"""Rows of the sensor logs for the telemetry plots, without reading the files.

The logs (radar_runner/telemetry/csvlog.py) are large: the OLA's grows by
about 200 MB a day. For a plot of the last hours, a few hundred rows spread
over that time are enough, so each file is sampled:

  1. the header line is read;
  2. the place where the wanted time starts is found by bisection on
     `uptime_s` (rows are in the order of that column), at most 40 steps;
  3. `points` rows are read at even distances from there to the end of the
     file, and the last complete row.

Each step reads BLOCK bytes at one place and takes the first whole line in
it. That is at most (40 + points + 1) * BLOCK bytes per file, whatever its
size. A last line without its newline (being written, or cut by a power cut)
is never taken, and a row with the wrong number of fields is skipped.

Only the logs of the current boot are used (the boot directory's .boot_id):
`uptime_s` then is this boot's uptime, which no clock step disturbs, and the
plots can say how old their newest row is.
"""
import os
import re

from . import files
from ..telemetry.csvlog import MARKER, _BOOT_DIR, _NAME

BLOCK = 2048                    # more than two rows of any source
HEADER_MAX = 4096
FILES_PER_SOURCE = 2            # the current file and the one before (the logs start a new file at midnight UTC)
MAX_ENTRIES = 5000
BISECT_STEPS = 40


def boot_directory(roots, boot_id):
    """The sensor log directory of this boot in the first of `roots` that has one, or None."""
    for root in roots:
        entries, _ = files.listing(root, MAX_ENTRIES)
        for name in sorted((n for n, is_dir, _ in entries if is_dir and _BOOT_DIR.match(n)), reverse=True)[:20]:
            directory = os.path.join(root, name)
            marker, _ = files.read_in(directory, MARKER, 200)
            if marker is not None and boot_id and marker.decode("ascii", "replace").strip() == boot_id:
                return directory
    return None


def source_files(directory, source):
    """The newest log files of one source in a boot directory, oldest first."""
    entries, _ = files.listing(directory, MAX_ENTRIES)
    found = []
    for name, is_dir, _ in entries:
        m = _NAME.match(name)
        if m and not is_dir and m.group("source") == source:
            found.append((int(m.group("seq")), name))
    return [name for _, name in sorted(found)[-FILES_PER_SOURCE:]]


def _line_at(fd, offset, floor):
    """(start, fields) of the first whole line that starts at or after `offset`, or None."""
    start = max(offset - 1, floor - 1)
    block = os.pread(fd, BLOCK, start)
    first = block.find(b"\n")
    if first < 0:
        return None
    end = block.find(b"\n", first + 1)
    if end < 0:
        return None             # no whole line here: the end of the file, or a line being written
    return start + first + 1, block[first + 1:end].decode("utf-8", "replace").split(",")


def _uptime(fields, columns):
    if len(fields) != len(columns):
        return None
    try:
        value = float(fields[1])
    except ValueError:
        return None
    return value if value == value else None


def sample(directory, name, since_uptime, points):
    """(columns, [(uptime_s, fields)]) of rows from `since_uptime` on, in order; ([], []) if unusable."""
    try:
        dir_fd = files.open_dir(directory)
    except OSError:
        return [], []
    fd = None
    try:
        fd = files.open_in(dir_fd, name)
        size = os.fstat(fd).st_size
        head = os.pread(fd, HEADER_MAX, 0)
        floor = head.find(b"\n") + 1
        if floor <= 0:
            return [], []
        columns = head[:floor - 1].decode("utf-8", "replace").split(",")
        if columns[:2] != ["time_utc", "uptime_s"]:
            return [], []
        lo, hi = floor, size
        for _ in range(BISECT_STEPS):
            if hi - lo <= BLOCK // 2:
                break
            mid = (lo + hi) // 2
            found = _line_at(fd, mid, floor)
            t = _uptime(found[1], columns) if found else None
            if found is None or (t is not None and t >= since_uptime):
                hi = mid
            else:
                lo = mid
        rows, seen = [], set()
        span = max(size - lo, 0)
        offsets = [lo + span * i // points for i in range(points)] + [max(size - BLOCK + 1, floor)]
        for offset in offsets:
            found = _line_at(fd, offset, floor)
            if offset == offsets[-1] and found:       # the last whole line in the last block
                while True:
                    later = _line_at(fd, found[0] + 1, floor)
                    if later is None:
                        break
                    found = later
            if found is None or found[0] in seen:
                continue
            seen.add(found[0])
            t = _uptime(found[1], columns)
            if t is not None and t >= since_uptime:
                rows.append((t, found[1]))
        rows.sort(key=lambda r: r[0])
        return columns, rows
    except OSError:
        return [], []
    finally:
        if fd is not None:
            os.close(fd)
        os.close(dir_fd)


def series(directory, source, wanted, since_uptime, points):
    """{column: [(uptime_s, value)]} for the `wanted` columns of one source, at most about `points` rows."""
    out = {column: [] for column in wanted}
    if directory is None:
        return out
    for name in source_files(directory, source):
        columns, rows = sample(directory, name, since_uptime, points)
        index = {c: columns.index(c) for c in wanted if c in columns}
        for t, fields in rows:
            for column, i in index.items():
                try:
                    value = float(fields[i])
                except ValueError:
                    continue            # an empty field: no reading
                if value == value and abs(value) != float("inf"):
                    out[column].append((t, value))
    for column, values in out.items():
        values.sort()
        if len(values) > points:
            step = len(values) / points
            out[column] = [values[int(i * step)] for i in range(points - 1)] + [values[-1]]
    return out
