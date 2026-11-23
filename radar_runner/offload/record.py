"""The record of what has been offloaded: a text file, one line per file, only ever appended to.

    <data_root>/offload/offloaded.txt       on the data drive: it travels with the data

    2026-11-23T12:00:05Z ok 5851776 collections/b00005_s002_20261122T021100Z/rx_samps.bin.0 md5:0f343b0931126a20f133d67c2b018a3b
    2026-11-23T12:00:09Z conflict 3411 collections/b00005_s002_20261122T021100Z/collection.json md5:9e10...c1 remote:3407,md5:77ab...02

`ok`: the bucket reported an object of this size and MD5 under the unit's
place in the bucket plus this path, and the local file had the same. The time
is the Pi's clock when the line was written (it may be wrong: no battery).
`conflict`: the bucket holds a different object under that name; nothing was
uploaded. A later `ok` line for the same path settles a conflict.

A power cut at any instant. A line is written with one write() and then synced,
before the file counts as offloaded anywhere else. A cut before the sync loses
the line or leaves a part of it: a line that does not parse, or the last line
without its newline, is ignored when the record is read, and the file is
looked at again (the bucket has it: it is recorded without a second upload).
Every line ends with a checksum of fixed length, so a line cut short anywhere
never reads as a complete line about another file. The next append first ends
a torn last line with a newline. Nothing is ever rewritten or removed, by this
code or by a reader.

A missing record (a new drive, a record deleted by hand) means only that every
file is compared with the bucket again.
"""
import os
import re
import time

_MD5 = r"[0-9a-f]{32}"
_OK = re.compile(rf"^(\S+) ok (\d+) (.+) md5:({_MD5})$")
_CONFLICT = re.compile(rf"^(\S+) conflict (\d+) (.+) md5:({_MD5}) remote:(-?\d+),md5:({_MD5}|-)$")
MAX_BYTES = 256 << 20       # a record larger than this is not one (a million files are about 150 MB)


def default_path(data_root):
    return os.path.join(data_root, "offload", "offloaded.txt")


def read(path):
    """The record as it is on the drive: (ok, conflicts, ignored lines, error text). Never raises.

    ok: {path: (size, md5)}; conflicts: {path: (size, md5, remote size, remote md5)} for paths
    whose last line is a conflict.
    """
    ok, conflicts, ignored = {}, {}, 0
    try:
        with open(path, "rb") as f:
            raw = f.read(MAX_BYTES + 1)
    except FileNotFoundError:
        return ok, conflicts, ignored, ""
    except OSError as e:
        return ok, conflicts, ignored, f"cannot read {path}: {e.strerror}"
    if len(raw) > MAX_BYTES:
        return ok, conflicts, ignored, f"{path} is larger than {MAX_BYTES >> 20} MB: not read"
    lines = raw.split(b"\n")
    if lines and lines[-1]:
        ignored += 1            # no newline at the end: the write was cut off
    for line in lines[:-1]:
        if not line.strip():
            continue
        try:
            text = line.decode("utf-8")
        except UnicodeDecodeError:
            ignored += 1
            continue
        m = _OK.match(text)
        if m:
            ok[m.group(3)] = (int(m.group(2)), m.group(4))
            conflicts.pop(m.group(3), None)
            continue
        m = _CONFLICT.match(text)
        if m:
            if m.group(3) not in ok:
                conflicts[m.group(3)] = (int(m.group(2)), m.group(4), int(m.group(5)), m.group(6))
            continue
        if not text.startswith("#"):
            ignored += 1
    return ok, conflicts, ignored, ""


class Record:
    """The record in memory, and the only code that writes the file."""

    def __init__(self, path, wall=time.time):
        self.path = path
        self._wall = wall
        self.ok, self.conflicts, self.ignored, self.error = read(path)

    def _stamp(self):
        return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(self._wall()))

    def _append(self, line):
        """Append one line and sync it. Raises OSError; the caller then does not count the file."""
        directory = os.path.dirname(self.path)
        created = not os.path.exists(self.path)
        os.makedirs(directory, exist_ok=True)
        fd = os.open(self.path, os.O_RDWR | os.O_APPEND | os.O_CREAT, 0o644)
        try:
            size = os.fstat(fd).st_size
            data = (line + "\n").encode("utf-8")
            if size and os.pread(fd, 1, size - 1) != b"\n":
                data = b"\n" + data         # a torn last line stays as it is, ended here
            if os.write(fd, data) != len(data):
                raise OSError(5, "short write", self.path)
            os.fsync(fd)
        finally:
            os.close(fd)
        if created:
            dfd = os.open(directory, os.O_RDONLY)
            try:
                os.fsync(dfd)
            finally:
                os.close(dfd)

    def add_ok(self, rel, size, md5):
        self._append(f"{self._stamp()} ok {size} {rel} md5:{md5}")
        self.ok[rel] = (size, md5)
        self.conflicts.pop(rel, None)

    def add_conflict(self, rel, size, md5, remote_size, remote_md5):
        """Written once per distinct conflict: the same finding at every boot adds no line."""
        entry = (size, md5, remote_size, remote_md5 or "-")
        if self.conflicts.get(rel) == entry:
            return
        self._append(f"{self._stamp()} conflict {size} {rel} md5:{md5} remote:{remote_size},md5:{entry[3]}")
        self.conflicts[rel] = entry

    def totals(self):
        return len(self.ok), sum(size for size, _ in self.ok.values())
