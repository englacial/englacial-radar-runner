"""Which files are complete, and the order of upload (radar_runner/offload/files.py)."""
import os

from offload_rig import BOOT_NOW, BOOT_OLD, Rig
from radar_runner.offload import files


def scan(rig, boot_id=BOOT_NOW):
    found, problems = files.scan(str(rig.data), boot_id)
    assert problems == []
    return {f.rel: f for f in found}


def complete(found, prefix=""):
    return sorted(rel[len(prefix):] for rel, f in found.items() if f.complete and rel.startswith(prefix))


C1 = "b00007_s001_20261120T000000Z"
C2 = "b00007_s002_20261120T010000Z"


def test_a_finished_collection_is_complete_with_everything_in_it(tmp_path, monkeypatch):
    rig = Rig(tmp_path, monkeypatch)
    rig.collection(C1, {"rx_samps.bin.0": b"a", "rx_samps.bin.1": b"b", "uhd_stdout.log": b"c", "gps_log.txt": b"",
                        "turn_on_check/low_power.bin.0": b"d", "turn_on_check/result.json": b"{}"},
                   end=True, boot_id=BOOT_NOW)
    found = scan(rig)
    assert complete(found, f"collections/{C1}/") == [
        "collection.json", "gps_log.txt", "rx_samps.bin.0", "rx_samps.bin.1", "turn_on_check/low_power.bin.0",
        "turn_on_check/result.json", "uhd_stdout.log"]
    assert all(f.kind == files.COLLECTIONS and (f.boot, f.seq) == (7, 1) for f in found.values())


def test_in_a_collection_in_progress_only_files_the_writer_has_left_are_complete(tmp_path, monkeypatch):
    rig = Rig(tmp_path, monkeypatch)
    rig.collection(C1, {"rx_samps.bin.0": b"a", "rx_samps.bin.1": b"b", "rx_samps.bin.2": b"being written",
                        "uhd_stdout.log": b"part 0", "uhd_stdout.log.1": b"part 1, being written",
                        "uhd_stderr.log": b"e", "gps_raw.ubx": b"g", "chirp.bin": b"c", "config.yaml": b"y",
                        "turn_on_check/low_power.bin.0": b"d", "turn_on_check/low_power.bin.1": b""},
                   end=False, boot_id=BOOT_NOW)
    found = scan(rig)
    # The data file and the log part that are being written, collection.json (rewritten at the end)
    # and everything without a successor wait for the end of the collection.
    assert complete(found, f"collections/{C1}/") == ["rx_samps.bin.0", "rx_samps.bin.1",
                                                     "turn_on_check/low_power.bin.0", "uhd_stdout.log"]
    assert len(found) == 12


def test_a_collection_cut_off_by_a_power_cut_is_complete_as_it_is(tmp_path, monkeypatch):
    rig = Rig(tmp_path, monkeypatch)
    rig.collection(C1, {"rx_samps.bin.0": b"a", "rx_samps.bin.1": b"partial record"}, end=False, boot_id=BOOT_OLD)
    found = scan(rig)
    assert complete(found, f"collections/{C1}/") == ["collection.json", "rx_samps.bin.0", "rx_samps.bin.1"]


def test_without_a_boot_id_of_this_boot_nothing_is_taken_for_cut_off(tmp_path, monkeypatch):
    rig = Rig(tmp_path, monkeypatch)
    rig.collection(C1, {"rx_samps.bin.0": b"a"}, end=False, boot_id=BOOT_OLD)
    assert complete(scan(rig, boot_id="")) == []


def test_a_collection_without_readable_metadata_waits_for_a_later_collection(tmp_path, monkeypatch):
    rig = Rig(tmp_path, monkeypatch)
    d = rig.collection(C1, {"rx_samps.bin.0": b"a"}, meta=False)
    assert complete(scan(rig)) == []
    (d / "collection.json").write_text("{ not json")
    assert complete(scan(rig)) == []
    rig.collection(C2, {"rx_samps.bin.0": b"a"}, end=False, boot_id=BOOT_NOW)
    assert complete(scan(rig)) == [f"collections/{C1}/collection.json", f"collections/{C1}/rx_samps.bin.0"]


def test_temporary_files_links_and_other_directories_are_never_candidates(tmp_path, monkeypatch):
    rig = Rig(tmp_path, monkeypatch)
    d = rig.collection(C1, {"rx_samps.bin.0": b"a", "collection.json.tmp": b"half"})
    os.symlink("/etc/hostname", d / "link.txt")
    os.symlink("/etc", d / "linked_dir")
    rig.collection("not_a_collection", {"x": b"x"})
    (rig.data / "collections" / "stray.bin").write_bytes(b"x")
    (rig.data / "offload").mkdir()
    (rig.data / "offload" / "offloaded.txt").write_text("")
    t = rig.telemetry(3, {"ola_b00003_00001_20261120.csv": b"x", ".probe": b"probe\n", ".boot_id.tmp": b"x",
                          "notes.txt": b"x"})
    os.symlink("/etc/hostname", t / "gps_b00003_00001_20261120.csv")
    assert sorted(scan(rig)) == [f"collections/{C1}/collection.json", f"collections/{C1}/rx_samps.bin.0",
                                 "telemetry/b00003/.boot_id", "telemetry/b00003/ola_b00003_00001_20261120.csv"]


def test_sensor_logs_of_another_boot_are_complete_and_of_this_boot_only_the_closed_ones(tmp_path, monkeypatch):
    rig = Rig(tmp_path, monkeypatch)
    rig.telemetry(3, {"ola_b00003_00001_20261120.csv": b"x", "gps_b00003_00001_20261120.csv": b"torn,li"},
                  boot_id=BOOT_OLD)
    rig.telemetry(4, {"ola_b00004_00001_20261120.csv": b"closed at midnight", "ola_b00004_00002_20261121.csv": b"open",
                      "gps_b00004_00001_20261120.csv": b"open", "offload_b00004_00001_20261121.csv": b"closed",
                      "offload_b00004_00002_20261121.csv": b"open"}, boot_id=BOOT_NOW)
    rig.telemetry(5, {"ola_b00005_00001_20261120.csv": b"closed", "ola_b00005_00002_20261120.csv": b"?"}, boot_id="")
    found = scan(rig)
    assert complete(found, "telemetry/") == [
        "b00003/.boot_id", "b00003/gps_b00003_00001_20261120.csv", "b00003/ola_b00003_00001_20261120.csv",
        "b00004/offload_b00004_00001_20261121.csv", "b00004/ola_b00004_00001_20261120.csv",
        "b00005/ola_b00005_00001_20261120.csv"]
    assert found["telemetry/b00004/.boot_id"].complete is False


def test_upload_order_newest_and_oldest(tmp_path, monkeypatch):
    rig = Rig(tmp_path, monkeypatch)
    big = b"x" * files.SMALL_BYTES
    rig.collection("b00007_s001_20261120T000000Z", {"rx_samps.bin.0": big, "rx_samps.bin.2": big, "rx_samps.bin.10": big,
                                                     "uhd_stdout.log": b"small"})
    rig.collection("b00007_s002_20261120T010000Z", {"rx_samps.bin.0": big})
    rig.collection("b00008_s001_20261121T000000Z", {"rx_samps.bin.0": big})
    rig.telemetry(7, {"ola_b00007_00001_20261120.csv": b"x"})
    rig.telemetry(8, {"ola_b00008_00001_20261121.csv": b"x"}, boot_id="")
    found = list(scan(rig).values())

    def names(order):
        return [f.rel.replace("collections/", "").replace("telemetry/", "t/").replace("_20261120T000000Z", "")
                .replace("_20261120T010000Z", "").replace("_20261121T000000Z", "") for f in files.ordered(found, order)]

    c71 = ["b00007_s001/collection.json", "b00007_s001/uhd_stdout.log", "b00007_s001/rx_samps.bin.0",
           "b00007_s001/rx_samps.bin.2", "b00007_s001/rx_samps.bin.10"]
    c72 = ["b00007_s002/collection.json", "b00007_s002/rx_samps.bin.0"]
    c81 = ["b00008_s001/collection.json", "b00008_s001/rx_samps.bin.0"]
    t7 = ["t/b00007/.boot_id", "t/b00007/ola_b00007_00001_20261120.csv"]
    t8 = ["t/b00008/ola_b00008_00001_20261121.csv"]
    assert names(files.NEWEST) == c81 + t8 + c72 + c71 + t7
    assert names(files.OLDEST) == c71 + c72 + t7 + c81 + t8


def test_a_file_counts_as_settled_only_after_it_was_seen_unchanged_for_long_enough(tmp_path, monkeypatch):
    rig = Rig(tmp_path, monkeypatch)
    d = rig.collection(C1, {"rx_samps.bin.0": b"a"})
    settle = files.Settle(60.0)
    rel = f"collections/{C1}/rx_samps.bin.0"

    def look(now):
        found = scan(rig)
        settle.update(found.values(), now)
        return settle.settled(found[rel], now)

    assert look(100.0) is False             # first seen: however old the file's own time says it is
    assert look(159.0) is False
    assert look(160.0) is True
    with open(d / "rx_samps.bin.0", "ab") as f:
        f.write(b"more")
    assert look(170.0) is False             # changed: the wait starts again
    assert look(229.0) is False
    assert look(230.0) is True
    os.utime(d / "rx_samps.bin.0", ns=(1, 1))
    assert look(240.0) is False             # the same size with another time is a change too
    settle.restart(rel)
    assert look(400.0) is False
