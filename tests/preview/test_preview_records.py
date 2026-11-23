"""Which records a preview reads: whole records only, never the file being written unless it is
the only one, a file that grows while it is read; and the pulse compression itself."""
import math
import os
import struct
import threading
import zlib

import pytest

from preview_rig import BOOT_NOW, CHIRP, CONFIG, RECORD, SAMPLES, Rig, chirp, record, to_bytes
from radar_runner.preview import dsp, image, records

C1 = "b00007_s001_20261120T000000Z"


# ---------------------------------------------------------------- the layout

def test_the_record_size_comes_from_config_yaml_as_the_manager_computes_it(tmp_path):
    rig = Rig(tmp_path)
    d = rig.collection(C1)
    layout = records.layout(str(d), {"data": {"record_bytes": RECORD}})
    assert (layout.record_bytes, layout.problem) == (RECORD, "")
    assert layout.record_s == pytest.approx(0.1) and layout.sample_rate == 1e6
    assert records.layout(str(d), None).record_bytes == RECORD           # collection.json unreadable: config.yaml alone
    # ORCA's own notation for numbers (56e6, without a dot) is read as the manager reads it.
    (d / "config.yaml").write_text(CONFIG.replace("1000000.0", "1e6").replace("2.56e-04", "256e-6"))
    assert records.layout(str(d), None).record_bytes == RECORD


@pytest.mark.parametrize("config, meta, said", [
    (None, None, "no readable config.yaml"),
    ("CHIRP: [", None, "config.yaml: "),
    ("{}", None, "config.yaml: "),
    (CONFIG.replace("2.56e-04", "abc"), None, "config.yaml: "),
    (CONFIG.replace("2.56e-04", "1.0e-09"), None, "record size of zero"),
    (CONFIG, {"data": {"record_bytes": RECORD + 8}}, "collection.json 2056"),
    ("x" * 300000, None, "no readable config.yaml"),
])
def test_an_unusable_config_gives_a_reason_and_no_preview(tmp_path, config, meta, said):
    d = Rig(tmp_path).collection(C1, config=config)
    layout = records.layout(str(d), meta)
    assert layout.record_bytes == 0 and said in layout.problem


# ---------------------------------------------------------------- which records

def found(*sizes):
    return [(i, f"rx_samps.bin.{i}", size) for i, size in enumerate(sizes)]


def test_a_finished_collection_every_file_whole_records_only():
    parts, total = records.available(found(3 * RECORD, 2 * RECORD + 100, RECORD - 1, 0), RECORD, in_progress=False)
    assert parts == [("rx_samps.bin.0", 0, 3), ("rx_samps.bin.1", 3, 2)] and total == 5


def test_in_progress_the_file_being_written_is_left_alone():
    parts, total = records.available(found(3 * RECORD, 3 * RECORD, 2 * RECORD + 500), RECORD, in_progress=True)
    assert parts == [("rx_samps.bin.0", 0, 3), ("rx_samps.bin.1", 3, 3)] and total == 6


def test_in_progress_the_only_file_is_read_up_to_its_last_whole_record():
    assert records.available(found(2 * RECORD + 500), RECORD, True) == ([("rx_samps.bin.0", 0, 2)], 2)
    assert records.available(found(RECORD - 1), RECORD, True) == ([], 0)
    assert records.available([], RECORD, True) == ([], 0)


def test_data_files_are_found_in_number_order_and_nothing_else_is_taken(tmp_path):
    d = Rig(tmp_path).collection(C1, {f"rx_samps.bin.{i}": b"x" * i for i in (10, 2, 0, 1)})
    for name in ("rx_samps.bin", "rx_samps.bin.x", "rx_samps.bin.1.tmp", "low_power.bin.0", "rx_samps.bin.-1"):
        (d / name).write_bytes(b"no")
    os.mkdir(d / "rx_samps.bin.5")
    os.symlink(d / "rx_samps.bin.10", d / "rx_samps.bin.6")
    assert records.data_files(str(d)) == [(0, "rx_samps.bin.0", 0), (1, "rx_samps.bin.1", 1), (2, "rx_samps.bin.2", 2),
                                          (10, "rx_samps.bin.10", 10)]


@pytest.mark.parametrize("total, last, columns", [(1, 1, 5), (5, 5, 5), (6, 6, 5), (1000, 1000, 7), (1000, 90, 7),
                                                  (12345, 600, 200), (3, 100, 2), (100000, 100000, 300)])
def test_the_chosen_records_are_few_in_order_inside_the_window_and_end_with_the_newest(total, last, columns):
    numbers, stride = records.choose(total, last, columns)
    assert 1 <= len(numbers) <= columns and numbers == sorted(set(numbers)) and numbers[-1] == total - 1
    assert numbers[0] >= max(total - last, 0) - stride
    assert all(n % stride == 0 for n in numbers[:-1])


def test_the_choice_stays_the_same_while_the_collection_grows():
    """What was computed for one preview is used for the next: most of the chosen records are the same."""
    before, stride = records.choose(5000, 600, 200)
    after, stride2 = records.choose(5030, 600, 200)
    assert stride == stride2 == 3 and len(set(before) & set(after)) >= 185
    assert records.choose(0, 10, 10) == ([], 1) and records.choose(10, 10, 0) == ([], 1)


# ---------------------------------------------------------------- reading

def numbered(n):
    """Record `n` as bytes that say which record they are."""
    return struct.pack("<I", n) * (RECORD // 4)


def test_records_are_read_across_files_by_their_number(tmp_path):
    d = Rig(tmp_path).collection(C1, {"rx_samps.bin.0": b"".join(numbered(i) for i in range(3)),
                                      "rx_samps.bin.1": b"".join(numbered(i) for i in range(3, 5)) + b"partial"})
    parts, total = records.available(records.data_files(str(d)), RECORD, False)
    reader = records.Reader(str(d), parts, RECORD)
    try:
        assert [reader.read(i) for i in range(5)] == [numbered(i) for i in range(5)]
        assert reader.read(5) is None and reader.read(-1) is None
    finally:
        reader.close()


def test_a_file_that_grows_while_it_is_read_gives_whole_records_only(tmp_path):
    d = Rig(tmp_path).collection(C1, {"rx_samps.bin.0": numbered(0)}, in_progress=True)
    stop = threading.Event()

    def radar():                # appends records in small pieces, as a buffered writer does
        n = 1
        with open(d / "rx_samps.bin.0", "ab", buffering=0) as f:
            while not stop.is_set() and n < 400:
                data = numbered(n)
                for i in range(0, RECORD, 300):
                    f.write(data[i:i + 300])
                n += 1
    writer = threading.Thread(target=radar)
    writer.start()
    try:
        seen = 0
        for _ in range(200):
            parts, total = records.available(records.data_files(str(d)), RECORD, True)
            reader = records.Reader(str(d), parts, RECORD)
            try:
                for n in range(max(total - 5, 0), total):
                    assert reader.read(n) == numbered(n)            # never a part of a record, never the wrong one
                    seen += 1
                assert reader.read(total + 1000) is None
            finally:
                reader.close()
    finally:
        stop.set()
        writer.join()
    assert seen > 200


def test_a_file_that_shrank_or_vanished_gives_none_not_an_error(tmp_path):
    d = Rig(tmp_path).collection(C1, {"rx_samps.bin.0": numbered(0) + numbered(1), "rx_samps.bin.1": numbered(2)})
    parts, _ = records.available(records.data_files(str(d)), RECORD, False)
    reader = records.Reader(str(d), parts, RECORD)
    try:
        os.truncate(d / "rx_samps.bin.0", RECORD + 10)
        os.unlink(d / "rx_samps.bin.1")
        assert reader.read(0) == numbered(0) and reader.read(1) is None and reader.read(2) is None
    finally:
        reader.close()


# ---------------------------------------------------------------- pulse compression

def direct_correlation(x, c):
    energy = sum(abs(v) ** 2 for v in c)
    return [20 * math.log10(abs(sum(x[k + i] * c[i].conjugate() for i in range(len(c)))) / energy + 1e-12)
            for k in range(len(x) - len(c) + 1)]


def test_the_profile_is_the_correlation_with_the_chirp_in_db_relative_to_the_chirp():
    compressor = dsp.Compressor(to_bytes(chirp()), SAMPLES)
    raw = record(37, amplitude=0.02, noise=1e-3, seed=3)
    profile = compressor.profile_db(raw)
    assert len(profile) == compressor.lags == SAMPLES - CHIRP + 1
    wanted = direct_correlation(dsp.to_complex(raw), chirp())
    assert max(abs(a - b) for a, b in zip(profile, wanted)) < 0.01
    peak = max(range(len(profile)), key=profile.__getitem__)
    assert peak == 37 and profile[peak] == pytest.approx(20 * math.log10(0.02), abs=0.3)


def test_records_of_zeros_and_of_not_a_number_give_a_floor_not_an_error():
    compressor = dsp.Compressor(to_bytes(chirp()), SAMPLES)
    assert set(compressor.profile_db(bytes(RECORD))) == {dsp.FLOOR_DB}
    bad = compressor.profile_db(struct.pack("<f", float("nan")) * (SAMPLES * 2))
    assert all(math.isfinite(v) for v in bad)
    huge = compressor.profile_db(struct.pack("<f", float("inf")) * (SAMPLES * 2))
    assert all(math.isfinite(v) for v in huge)


@pytest.mark.parametrize("chirp_raw, samples", [(b"", SAMPLES), (bytes(CHIRP * 8), SAMPLES), (bytes(8) * 300, SAMPLES),
                                                (to_bytes(chirp()), 0), (to_bytes(chirp()), dsp.MAX_SAMPLES + 1)])
def test_a_chirp_or_record_size_that_cannot_be_used_is_refused(chirp_raw, samples):
    with pytest.raises(ValueError):
        dsp.Compressor(chirp_raw, samples)


def test_a_short_record_is_refused_and_reducing_keeps_the_peaks():
    compressor = dsp.Compressor(to_bytes(chirp()), SAMPLES)
    with pytest.raises(ValueError):
        compressor.profile_db(bytes(RECORD - 8))
    profile = [float(i % 10) for i in range(193)]
    profile[77] = 99.0
    reduced = dsp.reduce_max(profile, 20)
    assert len(reduced) == 20 and max(reduced) == 99.0 and reduced.index(99.0) == 8             # 77 is in the ninth block of 193 / 20
    assert list(dsp.reduce_max(profile, 500)) == profile


# ---------------------------------------------------------------- the image files

def read_png(data):
    """(width, height, rows of pixels) of an 8-bit greyscale PNG, with every checksum verified."""
    assert data[:8] == b"\x89PNG\r\n\x1a\n"
    position, chunks = 8, []
    while position < len(data):
        length, kind = struct.unpack(">I4s", data[position:position + 8])
        body = data[position + 8:position + 8 + length]
        assert struct.unpack(">I", data[position + 8 + length:position + 12 + length])[0] == zlib.crc32(kind + body)
        chunks.append((kind, body))
        position += 12 + length
    assert [k for k, _ in chunks] == [b"IHDR", b"IDAT", b"IEND"]
    width, height, depth, colour = struct.unpack(">IIBB", chunks[0][1][:10])
    assert (depth, colour) == (8, 0)
    raw = zlib.decompress(chunks[1][1])
    assert len(raw) == height * (width + 1)
    return width, height, [raw[y * (width + 1) + 1:(y + 1) * (width + 1)] for y in range(height)]


def test_the_echogram_is_a_valid_png_scaled_from_the_median_to_the_strongest():
    columns = [[-100.0] * 10 for _ in range(400)]
    columns[5][3] = -40.0
    columns[6][3] = -70.0
    png, low, high = image.echogram(columns, 10)
    width, height, rows = read_png(png)
    assert (width, height, low, high) == (400, 10, -100.0, -40.0)
    assert rows[3][5] == 255 and rows[3][6] == 128 and rows[3][7] == 0 and set(rows[0]) == {0}
    assert png.endswith(b"IEND\xaeB`\x82")
    # Few records: each is drawn several pixels wide.
    width, height, rows = read_png(image.echogram([[-100.0, -100.0, -50.0]] * 3, 3)[0])
    assert (width, height) == (300, 3) and set(rows[2]) == {255} and set(rows[0]) == {0}


def test_the_trace_marks_the_strongest_arrival_and_holds_no_script():
    profile = [-100.0 + (i % 7) for i in range(1000)]
    profile[90] = -43.0
    svg = image.trace_svg(profile, 'Record 5 of <x>', 90, 1e6)
    assert svg.startswith("<svg ") and svg.rstrip().endswith("</svg>") and "<script" not in svg and "<x>" not in svg
    assert "strongest: sample 90, -43.0 dB" in svg and 'class="mark"' in svg and "µs" in svg
    assert len(svg) < 40000


def test_a_write_replaces_the_file_whole_or_not_at_all(tmp_path, monkeypatch):
    image.write_atomic(str(tmp_path), "echogram.png", b"old image")
    seen = {}
    real = os.replace

    def replace(src, dst):      # at the moment of the rename: the old file is whole, the new one is complete beside it
        seen["old"] = open(dst, "rb").read()
        seen["new"] = open(src, "rb").read()
        seen["tmp"] = os.path.basename(src)
        real(src, dst)
    monkeypatch.setattr(image.os, "replace", replace)
    image.write_atomic(str(tmp_path), "echogram.png", b"new image, longer")
    assert seen == {"old": b"old image", "new": b"new image, longer", "tmp": f".echogram.png.{os.getpid()}.tmp"}
    assert os.listdir(tmp_path) == ["echogram.png"] and (tmp_path / "echogram.png").read_bytes() == b"new image, longer"
    # A failure at the rename (a full drive, a power cut is the same but for the leftover): the old file stays.
    monkeypatch.setattr(image.os, "replace", lambda src, dst: (_ for _ in ()).throw(OSError(28, "No space left")))
    with pytest.raises(OSError):
        image.write_atomic(str(tmp_path), "echogram.png", b"never seen")
    assert os.listdir(tmp_path) == ["echogram.png"] and (tmp_path / "echogram.png").read_bytes() == b"new image, longer"
