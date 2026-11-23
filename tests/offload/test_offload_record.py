"""The record of what has been offloaded (radar_runner/offload/record.py)."""
import os

from radar_runner.offload import record as R

MD5_A, MD5_B = "0123456789abcdef0123456789abcdef", "fedcba9876543210fedcba9876543210"
REL = "collections/b00001_s001_20261120T000000Z/rx_samps.bin.12"


def make(tmp_path):
    return R.Record(str(tmp_path / "offload" / "offloaded.txt"), wall=lambda: 1795120000.0)


def test_lines_are_appended_synced_text_and_read_back(tmp_path):
    rec = make(tmp_path)
    assert (rec.ok, rec.conflicts, rec.ignored, rec.error) == ({}, {}, 0, "")
    rec.add_ok(REL, 5000, MD5_A)
    rec.add_ok("telemetry/b00001/ola with space.csv", 0, MD5_B)
    text = open(rec.path).read()
    assert text == (f"2026-11-19T20:26:40Z ok 5000 {REL} md5:{MD5_A}\n"
                    f"2026-11-19T20:26:40Z ok 0 telemetry/b00001/ola with space.csv md5:{MD5_B}\n")
    again = make(tmp_path)
    assert again.ok == {REL: (5000, MD5_A), "telemetry/b00001/ola with space.csv": (0, MD5_B)}
    assert again.totals() == (2, 5000)
    assert again.ignored == 0


def test_a_line_cut_off_anywhere_is_never_read_as_a_line(tmp_path):
    rec = make(tmp_path)
    rec.add_ok("a/first", 1, MD5_B)
    rec.add_ok(REL, 5000, MD5_A)
    rec.add_conflict("a/c", 7, MD5_A, 9, MD5_B)
    whole = open(rec.path, "rb").read()
    first = whole.index(b"\n") + 1
    for cut in range(first, len(whole)):
        with open(rec.path, "wb") as f:
            f.write(whole[:cut])
        ok, conflicts, ignored, error = R.read(rec.path)
        lines_whole = whole[:cut].count(b"\n")
        assert error == ""
        assert set(ok) == ({"a/first"} if lines_whole < 2 else {"a/first", REL}), cut
        assert ok["a/first"] == (1, MD5_B)
        assert conflicts == ({"a/c": (7, MD5_A, 9, MD5_B)} if lines_whole == 3 else {}), cut
        assert ignored == (0 if whole[:cut].endswith(b"\n") else 1), cut
        # ... and neither once the next append has ended it with a newline.
        with open(rec.path, "ab") as f:
            f.write(b"\n")
        ok2, conflicts2, _, _ = R.read(rec.path)
        if whole[cut:cut + 1] == b"\n":         # only the newline was missing: the line is whole, and true
            with open(rec.path, "wb") as f:
                f.write(whole[:cut + 1])
            ok, conflicts, _, _ = R.read(rec.path)
        assert (ok2, conflicts2) == (ok, conflicts), cut


def test_the_next_append_ends_a_torn_line_and_removes_nothing(tmp_path):
    rec = make(tmp_path)
    rec.add_ok("a/first", 1, MD5_B)
    with open(rec.path, "ab") as f:
        f.write(f"2026-11-19T20:26:40Z ok 5000 {REL[:-1]} md5:{MD5_A}"[:-9].encode())       # power cut here
    torn = open(rec.path, "rb").read()
    rec = make(tmp_path)
    assert rec.ignored == 1 and set(rec.ok) == {"a/first"}
    rec.add_ok(REL, 5000, MD5_A)
    after = open(rec.path, "rb").read()
    assert after.startswith(torn + b"\n")           # the torn text is still there, ended with a newline
    again = make(tmp_path)
    assert again.ok == {"a/first": (1, MD5_B), REL: (5000, MD5_A)}
    assert again.ignored == 1                       # the torn line: complete now, and still not understood


def test_garbage_and_comments_do_not_stop_the_reading(tmp_path):
    path = tmp_path / "offloaded.txt"
    path.write_bytes(b"# a note by hand\n\n\x00\x00\x00\x00\n\xff\xfe broken\nnonsense line\n"
                     + f"2026-11-19T20:26:40Z ok 12 {REL} md5:{MD5_A}\n".encode()
                     + f"2026-11-19T20:26:40Z ok 12 a/b md5:{MD5_A[:-1]}\n".encode()
                     + f"2026-11-19T20:26:40Z ok twelve a/c md5:{MD5_A}\n".encode())
    ok, conflicts, ignored, error = R.read(str(path))
    assert ok == {REL: (12, MD5_A)} and conflicts == {} and error == ""
    assert ignored == 5


def test_a_conflict_is_written_once_and_settled_by_a_later_ok(tmp_path):
    rec = make(tmp_path)
    rec.add_conflict(REL, 5000, MD5_A, 4000, MD5_B)
    rec.add_conflict(REL, 5000, MD5_A, 4000, MD5_B)         # found again at the next start: no second line
    assert open(rec.path).read() == f"2026-11-19T20:26:40Z conflict 5000 {REL} md5:{MD5_A} remote:4000,md5:{MD5_B}\n"
    again = make(tmp_path)
    assert again.conflicts == {REL: (5000, MD5_A, 4000, MD5_B)} and again.ok == {}
    again.add_conflict(REL, 5000, MD5_A, 4000, MD5_B)
    assert len(open(rec.path).read().splitlines()) == 1
    again.add_conflict(REL, 5000, MD5_A, 4001, "")          # another object now: a new line, no checksum known
    assert open(rec.path).read().splitlines()[-1].endswith("remote:4001,md5:-")
    again.add_ok(REL, 5000, MD5_A)
    assert again.conflicts == {}
    final = make(tmp_path)
    assert final.conflicts == {} and final.ok == {REL: (5000, MD5_A)}
    assert len(open(rec.path).read().splitlines()) == 3      # nothing was removed


def test_a_record_that_cannot_be_read_or_written_is_reported_not_raised(tmp_path):
    d = tmp_path / "offload"
    d.mkdir()
    (d / "offloaded.txt").mkdir()                   # a directory where the file should be
    rec = make(tmp_path)
    assert "cannot read" in rec.error and rec.ok == {}
    try:
        rec.add_ok(REL, 1, MD5_A)
    except OSError:
        pass
    else:
        raise AssertionError("a failed append must raise, so that the file is not counted as offloaded")
    assert rec.ok == {}
    assert os.path.isdir(d / "offloaded.txt")
