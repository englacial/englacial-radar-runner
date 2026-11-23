"""Which records of a collection a preview may read, and reading them.

The data of a collection is rx_samps.bin.0, .1, ...: records of a fixed size,
one after the other, written by the radar itself (manager/collection.py). The
radar writes the file with the highest number; the others are closed.

    * A collection in progress: only the closed files are read. The file being
      written is read only while it is the only one, and then only the whole
      records before the size it had when it was opened here.
    * A collection that is over: every file, whole records only (the last file
      of a collection that was cut off can end inside a record).

The record size comes from the collection's derived config.yaml, with the
arithmetic the manager uses (manager/limits.py record_bytes), and must agree
with collection.json where that names it.

Records are counted through the files in order: record 0 is the first of file
0. `choose` picks those whose number is a multiple of a stride, so that the
choice stays the same from one preview to the next while the collection grows
and what was computed once is used again.
"""
import os
import re
from dataclasses import dataclass

from ..manager import limits
from ..manager.collection import META_FILE
from ..web import files

DATA_NAME = re.compile(re.escape(limits.DATA_FILE) + r"\.(\d{1,9})\Z")
MAX_FILES = 5000
MAX_CONFIG = 256 << 10
MAX_CHIRP = 8 << 20


@dataclass
class Layout:
    record_bytes: int
    record_s: float         # seconds between records (pulse interval x presums), 0 if unknown
    sample_rate: float      # samples per second on the air, 0 if unknown
    problem: str = ""


def layout(directory, meta):
    """The record layout of a collection from its config.yaml; `problem` says why it is unusable."""
    raw, size = files.read_in(directory, "config.yaml", MAX_CONFIG)
    if raw is None or size > MAX_CONFIG:
        return Layout(0, 0.0, 0.0, "no readable config.yaml")
    try:
        config = limits.load(raw.decode("utf-8", "replace"))
        record_bytes = limits.record_bytes(config)
    except Exception as e:      # limits raises its own error type for a value it cannot read
        return Layout(0, 0.0, 0.0, f"config.yaml: {str(e)[:200] or type(e).__name__}")
    if record_bytes <= 0:
        return Layout(0, 0.0, 0.0, "config.yaml gives a record size of zero")
    said = (meta or {}).get("data", {}).get("record_bytes") if isinstance((meta or {}).get("data"), dict) else None
    if said is not None and said != record_bytes:
        return Layout(0, 0.0, 0.0, f"config.yaml gives {record_bytes} bytes per record, collection.json {said}")
    record_s = sample_rate = 0.0
    try:
        chirp = config["CHIRP"]
        record_s = float(chirp["pulse_rep_int"]) * float(chirp["num_presums"])
        sample_rate = float(config["RF0"]["rx_rate"])
    except (KeyError, TypeError, ValueError):
        pass
    return Layout(record_bytes, max(record_s, 0.0), max(sample_rate, 0.0))


def data_files(directory):
    """[(number, name, size)] of the data files, in order; links and anything else left out."""
    entries, _ = files.listing(directory, MAX_FILES)
    found = []
    for name, is_dir, size in entries:
        m = DATA_NAME.match(name)
        if m and not is_dir:
            found.append((int(m.group(1)), name, size))
    return sorted(found)


def available(found, record_bytes, in_progress):
    """[(name, first record number, records)] of what may be read, and the total number of records."""
    if in_progress and len(found) > 1:
        found = found[:-1]              # the last file is the one being written
    out, total = [], 0
    for _, name, size in found:
        count = size // record_bytes    # whole records only
        if count:
            out.append((name, total, count))
            total += count
    return out, total


def choose(total, last, columns):
    """The record numbers to show: multiples of a stride among the last `last` of `total`, at most `columns`.

    Returns (numbers in order, stride). The newest record is always among them.
    The stride follows from `last` and `columns` alone, not from how many
    records there are yet, so it is the same from the first preview of a
    collection on.
    """
    if total <= 0 or columns <= 0:
        return [], 1
    last = max(last, 1)
    first = max(total - last, 0)
    stride = max(-(-last // columns), 1)
    numbers = list(range(-(-first // stride) * stride, total, stride))[-columns:]
    if not numbers or numbers[-1] != total - 1:
        numbers = (numbers + [total - 1])[-columns:]
    return numbers, stride


class Reader:
    """Reads chosen records of one collection directory. `close` when done."""

    def __init__(self, directory, parts, record_bytes):
        self.parts, self.record_bytes = parts, record_bytes
        self._dir = files.open_dir(directory)
        self._fds = {}

    def read(self, number):
        """The bytes of record `number`, or None if it cannot be read whole."""
        for name, first, count in self.parts:
            if first <= number < first + count:
                try:
                    if name not in self._fds:
                        self._fds[name] = files.open_in(self._dir, name)
                    raw = os.pread(self._fds[name], self.record_bytes, (number - first) * self.record_bytes)
                except OSError:
                    return None
                return raw if len(raw) == self.record_bytes else None
        return None

    def close(self):
        for fd in list(self._fds.values()) + [self._dir]:
            try:
                os.close(fd)
            except OSError:
                pass
        self._fds = {}


def read_meta(directory):
    return files.read_json(directory, META_FILE)[0]


def read_chirp(directory):
    raw, size = files.read_in(directory, limits.CHIRP_FILE, MAX_CHIRP)
    return raw if raw is not None and size <= MAX_CHIRP else None
