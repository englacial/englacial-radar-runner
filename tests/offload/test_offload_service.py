"""The offload service against the stand-in rclone (tests/offload/fake_rclone.py): a bucket that
only creates and lists. Simulated time; every rclone run is a real, short process."""
import os
import threading
import time

import pytest

from offload_rig import BOOT_NOW, BOOT_OLD, FAKE_RCLONE, UNIT, Rig, md5, tree
from radar_runner.common import status as S
from radar_runner.offload.rclone import Rclone

C1 = "b00001_s001_20261120T000000Z"
C2 = "b00002_s001_20261121T000000Z"
DATA0, DATA1 = b"chunk zero " * 300, b"chunk one " * 200


@pytest.fixture
def rig(tmp_path, monkeypatch):
    return Rig(tmp_path, monkeypatch)


def local_data(rig):
    """The state of everything the service must never change: the data of the other services."""
    telemetry = {}
    for k, v in tree(rig.data / "telemetry").items():
        if not os.path.basename(k).startswith("offload_"):      # its own link log is the one file it adds there,
            telemetry[k] = v if v[3] else v[:2]                 # which changes the directory's time
    return {"collections": tree(rig.data / "collections"), "telemetry": telemetry}


def bucket_files(rig):
    return sorted(k for k, v in tree(rig.bucket).items() if v[3])


def uploads(rig):
    """What was handed to rclone for upload, in order, as paths below the unit's place in the bucket."""
    return [os.path.relpath(c["argv"][5], rig.remote) for c in rig.calls("copyto")]


# ---------------------------------------------------------------- what is uploaded

def test_complete_files_are_uploaded_verified_and_recorded_and_nothing_local_changes(rig):
    rig.collection(C1, {"rx_samps.bin.0": DATA0, "rx_samps.bin.1": DATA1, "turn_on_check/result.json": b"{}",
                        "gps_log.txt": b""})
    rig.telemetry(1, {"ola_b00001_00001_20261120.csv": b"time_utc,uptime_s\n1,2\n"})
    before = local_data(rig)
    rig.start()
    snap = rig.run()
    # The bucket mirrors the drive below the unit's name.
    assert bucket_files(rig) == sorted(f"{UNIT}/{rel}" for rel in (
        f"collections/{C1}/collection.json", f"collections/{C1}/gps_log.txt", f"collections/{C1}/rx_samps.bin.0",
        f"collections/{C1}/rx_samps.bin.1", f"collections/{C1}/turn_on_check/result.json",
        "telemetry/b00001/.boot_id", "telemetry/b00001/ola_b00001_00001_20261120.csv"))
    assert (rig.remote / "collections" / C1 / "rx_samps.bin.0").read_bytes() == DATA0
    lines = rig.record_lines()
    assert len(lines) == 7
    assert f"ok {len(DATA0)} collections/{C1}/rx_samps.bin.0 md5:{md5(DATA0)}" in "\n".join(lines)
    assert snap["state"] == "idle" and snap["pending"] == {"files": 0, "bytes": 0}
    assert snap["offloaded"]["files"] == 7 and snap["session"]["uploaded_files"] == 7
    assert snap["last_success"]["uploaded"] is True and snap["last_error"] is None
    assert snap["link"]["up"] is True and snap["stalled_for_s"] is None
    assert local_data(rig) == before
    # Nothing is uploaded twice: a long time later there has been no further rclone run.
    calls = len(rig.calls())
    rig.run(600)
    assert len(rig.calls()) == calls
    assert local_data(rig) == before


def test_files_being_written_are_left_until_their_writer_has_moved_on(rig):
    d = rig.collection(C1, {"rx_samps.bin.0": DATA0, "rx_samps.bin.1": b"growing", "uhd_stdout.log": b"log"},
                       end=False, boot_id=BOOT_NOW)
    t = rig.telemetry(1, {"ola_b00001_00001_20261120.csv": b"closed\n", "ola_b00001_00002_20261121.csv": b"open\n"},
                      boot_id=BOOT_NOW)
    rig.start()
    snap = rig.run()
    assert uploads(rig) == [f"collections/{C1}/rx_samps.bin.0", "telemetry/b00001/ola_b00001_00001_20261120.csv"]
    # Waiting: the open data file and log, collection.json, the open sensor log, the marker of this
    # boot's directory, and this service's own open link log.
    assert snap["waiting"]["files"] == 6 and snap["pending"]["files"] == 0
    # The radar closes .1 and opens .2; the manager ends the collection later.
    (d / "rx_samps.bin.1").write_bytes(DATA1)
    (d / "rx_samps.bin.2").write_bytes(b"growing")
    rig.run()
    assert uploads(rig)[2:] == [f"collections/{C1}/rx_samps.bin.1"]
    (d / "collection.json").write_text('{"boot_id": "%s", "end": {"how": "stopped"}}' % BOOT_NOW)
    snap = rig.run()
    assert sorted(uploads(rig)[3:]) == [f"collections/{C1}/collection.json", f"collections/{C1}/rx_samps.bin.2",
                                        f"collections/{C1}/uhd_stdout.log"]
    assert (rig.remote / "collections" / C1 / "rx_samps.bin.2").read_bytes() == b"growing"
    assert snap["waiting"]["files"] == 3        # this boot's open sensor log, its marker, the link log
    assert (t / "ola_b00001_00002_20261121.csv").read_bytes() == b"open\n"


def test_a_file_that_changes_is_not_uploaded_until_it_has_been_unchanged_for_settle_s(rig):
    d = rig.collection(C1, {"rx_samps.bin.0": DATA0})
    rig.start()
    for _ in range(8):                      # touched every 30 s: never unchanged for 60 s
        rig.run(30)
        with open(d / "rx_samps.bin.0", "ab") as f:
            f.write(b"x")
    assert f"collections/{C1}/rx_samps.bin.0" not in uploads(rig)
    rig.run(200)
    assert f"collections/{C1}/rx_samps.bin.0" in uploads(rig)
    assert (rig.remote / "collections" / C1 / "rx_samps.bin.0").read_bytes() == DATA0 + b"x" * 8


def test_newest_first_by_default_and_oldest_first_when_set(rig, tmp_path, monkeypatch):
    rig.collection(C1, {"rx_samps.bin.0": DATA0})
    rig.collection(C2, {"rx_samps.bin.0": DATA1})
    rig.start()
    rig.run()
    assert [u.split("/")[1] for u in uploads(rig)] == [C2, C2, C1, C1]
    other = Rig(tmp_path / "second", monkeypatch, order="oldest")
    other.collection(C1, {"rx_samps.bin.0": DATA0})
    other.collection(C2, {"rx_samps.bin.0": DATA1})
    other.start()
    other.run()
    assert [u.split("/")[1] for u in uploads(other)] == [C1, C1, C2, C2]


# ---------------------------------------------------------------- interruptions

def test_an_upload_cut_off_by_the_link_leaves_nothing_and_is_sent_again_from_its_start(rig):
    rig.collection(C1, {"rx_samps.bin.0": DATA0}, meta=False)
    rig.collection(C2, {"x": b"x"}, meta=False)         # makes C1 complete; itself it waits
    before = local_data(rig)
    rig.mode("cut")
    rig.start()
    snap = rig.run(85)                              # the first try is at 60 s, the second 30 s later
    assert uploads(rig) == [f"collections/{C1}/rx_samps.bin.0"]
    assert bucket_files(rig) == [] and rig.record_lines() == []
    assert snap["state"] == "retrying" and snap["pending"]["files"] == 1
    assert snap["last_error"]["op"] == "upload" and snap["last_error"]["outcome"] == "offline"
    assert snap["link"]["up"] is False and snap["link"]["failures_in_a_row"] == 1
    rig.mode("ok")
    snap = rig.run(100)
    assert uploads(rig) == [f"collections/{C1}/rx_samps.bin.0"] * 2
    assert (rig.remote / "collections" / C1 / "rx_samps.bin.0").read_bytes() == DATA0
    assert len(rig.record_lines()) == 1
    assert snap["link"]["up"] is True and snap["link"]["failures_in_a_row"] == 0 and snap["state"] == "idle"
    assert local_data(rig) == before


def test_a_stop_ends_the_transfer_at_once_and_the_next_start_sends_the_file_again(rig):
    rig.collection(C1, {"rx_samps.bin.0": DATA0})
    before = local_data(rig)
    rig.mode("hang")
    service = rig.start()
    worker = threading.Thread(target=rig.run)
    worker.start()
    deadline = time.monotonic() + 20
    while not (rig.control / "hanging").exists() and time.monotonic() < deadline:
        time.sleep(0.05)
    pid = int((rig.control / "hanging").read_text())
    assert service.snapshot()["state"] == "uploading" and service.snapshot()["current"]["step"] == "upload"
    service.request_stop()                          # SIGTERM, or the power service's shutdown
    worker.join(10)
    assert not worker.is_alive()
    assert not os.path.exists(f"/proc/{pid}")       # the rclone process is gone
    assert bucket_files(rig) == [] and rig.record_lines() == []
    assert service.snapshot()["last_error"] is None     # a stop is not a failure
    # The next boot (the hard power cut is the same case: nothing in the bucket, nothing in the record).
    rig.mode("ok")
    rig.start()
    rig.run()
    assert len(rig.record_lines()) == 2 and len(bucket_files(rig)) == 2
    assert local_data(rig) == before


def test_a_power_cut_between_upload_and_record_is_made_good_without_a_second_upload(rig):
    rig.collection(C1, {"rx_samps.bin.0": DATA0, "rx_samps.bin.1": DATA1})
    rig.start()
    rig.run()
    whole = (rig.data / "offload" / "offloaded.txt").read_bytes()
    assert whole.count(b"\n") == 3 and len(uploads(rig)) == 3
    # The cut came while the last line was written: half of it is on the drive.
    lines = whole.split(b"\n")
    torn = b"\n".join(lines[:2]) + b"\n" + lines[2][:len(lines[2]) // 2]
    (rig.data / "offload" / "offloaded.txt").write_bytes(torn)
    service = rig.start()
    snap = rig.run()
    assert len(uploads(rig)) == 3                                   # no upload: the object was there
    assert snap["session"] == {"uploaded_files": 0, "uploaded_bytes": 0, "already_in_bucket_files": 1,
                               "failed_runs": 0}
    assert snap["record"]["ignored_lines"] == 1
    assert service.record.totals()[0] == 3
    after = (rig.data / "offload" / "offloaded.txt").read_bytes()
    assert after.startswith(torn + b"\n") and after.count(b"\n") == 4       # appended to, nothing rewritten
    # The cut came before any of the line reached the drive, or the record is lost altogether.
    os.unlink(rig.data / "offload" / "offloaded.txt")
    rig.start()
    snap = rig.run()
    assert len(uploads(rig)) == 3 and snap["session"]["already_in_bucket_files"] == 3
    assert len(rig.record_lines()) == 3 and snap["pending"]["files"] == 0


def test_an_upload_the_bucket_does_not_list_afterwards_is_not_recorded(rig):
    rig.collection(C1, {"rx_samps.bin.0": DATA0}, meta=False)
    rig.collection(C2, {"x": b"x"}, meta=False)
    rig.mode("vanish")
    rig.start()
    snap = rig.run(100)
    assert rig.record_lines() == [] and snap["pending"]["files"] == 1
    assert snap["last_error"]["op"] == "verify" and "does not list" in snap["last_error"]["text"]


# ---------------------------------------------------------------- the bucket already has it

def test_an_object_that_is_already_there_with_the_same_checksum_is_recorded_without_uploading(rig):
    rig.collection(C1, {"rx_samps.bin.0": DATA0})
    there = rig.remote / "collections" / C1
    there.mkdir(parents=True)
    (there / "rx_samps.bin.0").write_bytes(DATA0)
    rig.start()
    snap = rig.run()
    assert uploads(rig) == [f"collections/{C1}/collection.json"]
    assert len(rig.record_lines()) == 2 and snap["session"]["already_in_bucket_files"] == 1


def test_a_different_object_under_the_name_is_a_conflict_never_overwritten_and_the_rest_goes_on(rig):
    rig.collection(C1, {"rx_samps.bin.0": DATA0, "rx_samps.bin.1": DATA1})
    there = rig.remote / "collections" / C1
    there.mkdir(parents=True)
    (there / "rx_samps.bin.0").write_bytes(b"something else")
    before = local_data(rig)
    rig.start()
    snap = rig.run()
    assert (there / "rx_samps.bin.0").read_bytes() == b"something else"
    assert sorted(uploads(rig)) == [f"collections/{C1}/collection.json", f"collections/{C1}/rx_samps.bin.1"]
    conflict = [line for line in rig.record_lines() if " conflict " in line]
    assert conflict == [f"{conflict[0].split()[0]} conflict {len(DATA0)} collections/{C1}/rx_samps.bin.0 "
                        f"md5:{md5(DATA0)} remote:14,md5:{md5(b'something else')}"]
    assert snap["conflicts"] == {"files": 1, "bytes": len(DATA0), "names": [f"collections/{C1}/rx_samps.bin.0"]}
    assert snap["pending"]["files"] == 0 and snap["state"] == "idle" and snap["offloaded"]["files"] == 2
    # It stays a conflict, without another look, for as long as the service runs ...
    calls = len(rig.calls())
    snap = rig.run(1200)
    assert len(rig.calls()) == calls and snap["conflicts"]["files"] == 1
    # ... is looked at once more after a restart, and adds no second line while it is the same ...
    rig.start()
    snap = rig.run()
    assert len(rig.calls()) == calls + 1 and rig.calls()[-1]["argv"][0] == "lsjson"
    assert snap["conflicts"]["files"] == 1 and len(rig.record_lines()) == 3
    assert (there / "rx_samps.bin.0").read_bytes() == b"something else"
    # ... and is over once somebody has moved the other object out of the way.
    os.rename(there / "rx_samps.bin.0", there / "rx_samps.bin.0.other-unit")
    rig.start()
    snap = rig.run()
    assert (there / "rx_samps.bin.0").read_bytes() == DATA0
    assert snap["conflicts"]["files"] == 0 and snap["offloaded"]["files"] == 3
    assert local_data(rig) == before


def test_an_upload_that_arrives_damaged_is_reported_and_never_recorded_as_offloaded(rig):
    rig.collection(C1, {"rx_samps.bin.0": DATA0}, meta=False)
    rig.collection(C2, {"x": b"x"}, meta=False)
    rig.mode("corrupt")
    rig.start()
    snap = rig.run()
    assert [line.split()[1] for line in rig.record_lines()] == ["conflict"]
    assert snap["offloaded"]["files"] == 0 and snap["conflicts"]["files"] == 1


def test_a_file_that_changed_after_it_was_offloaded_is_reported_and_not_uploaded_again(rig):
    d = rig.collection(C1, {"rx_samps.bin.0": DATA0})
    rig.start()
    rig.run()
    calls = len(rig.calls())
    with open(d / "rx_samps.bin.0", "ab") as f:
        f.write(b"appended later")
    snap = rig.run(300)
    assert snap["changed_after_offload"] == {"files": 1, "bytes": len(DATA0) + 14,
                                             "names": [f"collections/{C1}/rx_samps.bin.0"]}
    assert len(rig.calls()) == calls
    assert (rig.remote / "collections" / C1 / "rx_samps.bin.0").read_bytes() == DATA0


# ---------------------------------------------------------------- no link

def test_offline_it_backs_off_and_does_not_spin_and_goes_on_when_the_link_returns(rig):
    rig.collection(C1, {"rx_samps.bin.0": DATA0})
    before = local_data(rig)
    rig.mode("offline")
    rig.start()
    snap = rig.run(3600)
    # Tries at 60 s, then 30, 60, 120, 240, 240 ... s apart: 18 in the hour, each one rclone run.
    assert 15 <= len(rig.calls()) <= 19
    assert all(c["argv"][0] == "lsjson" for c in rig.calls())
    assert snap["state"] == "retrying" and snap["link"]["up"] is False
    assert snap["link"]["failures_in_a_row"] == len(rig.calls())
    assert 0 < snap["link"]["next_attempt_in_s"] <= 240
    assert snap["last_error"]["outcome"] == "offline" and "no such host" in snap["last_error"]["text"]
    assert snap["pending"]["files"] == 2 and snap["stalled_for_s"] is None
    assert rig.record_lines() == [] and bucket_files(rig) == []
    rig.mode("ok")
    snap = rig.run(300)
    assert snap["pending"]["files"] == 0 and snap["link"]["up"] is True and snap["link"]["failures_in_a_row"] == 0
    assert len(rig.record_lines()) == 2
    assert local_data(rig) == before


def test_a_refusal_by_the_bucket_is_told_apart_from_no_link_and_names_no_bucket_or_account(rig):
    rig.collection(C1, {"rx_samps.bin.0": DATA0})
    rig.mode("refused")
    rig.start(**{"gcs.bucket": "secret-bucket-name"})
    snap = rig.run(400)
    err = snap["last_error"]
    assert err["outcome"] == "refused" and "storage.objects.list" in err["text"]
    assert "secret-bucket-name" not in str(snap) and "gserviceaccount" not in str(snap)
    assert "<bucket>" in err["text"] and "<account>" in err["text"]
    assert snap["link"]["up"] is True               # the bucket answered
    # Files pending, the bucket answering, nothing offloaded: this is what the alert is for.
    assert snap["stalled_for_s"] >= 300
    assert 3 <= len(rig.calls()) <= 5               # 60, 90, 150, 270 s: backing off all the same


def test_the_link_is_probed_while_idle_and_every_run_is_in_the_link_log(rig):
    rig.collection(C1, {"rx_samps.bin.0": DATA0}, meta=False)
    rig.collection(C2, {"x": b"x"}, meta=False)
    t = rig.telemetry(2, {"ola_b00002_00001_20261121.csv": b"open\n"}, boot_id=BOOT_NOW)
    before = local_data(rig)
    rig.start(link_check_interval_s=300.0)
    rig.run(100)
    rig.mode("offline")
    snap = rig.run(1000)
    logs = sorted(p.name for p in t.iterdir() if p.name.startswith("offload_"))
    assert logs == ["offload_b00002_00001_20261119.csv"]
    rows = [line.split(",") for line in (t / logs[0]).read_text().splitlines()]
    assert rows[0] == ["time_utc", "uptime_s", "op", "result", "bytes", "seconds", "bytes_per_s", "bwlimit",
                       "pending_files", "pending_bytes", "file"]
    ops = [(r[2], r[3]) for r in rows[1:]]
    assert ops[:4] == [("probe", "ok"), ("list", "ok"), ("upload", "ok"), ("list", "ok")]
    assert ops[4:] and set(ops[4:]) == {("probe", "offline")} and 3 <= len(ops[4:]) <= 4      # every 300 s
    upload = rows[3]
    assert upload[4] == str(len(DATA0)) and float(upload[5]) > 0 and int(upload[6]) > 0 and upload[7] == "2M"
    assert upload[10] == f"collections/{C1}/rx_samps.bin.0"
    assert rows[1][0].endswith("Z") and float(rows[1][1]) >= 1000.0
    assert snap["link"]["up"] is False and snap["state"] == "idle" and "probe offline" in snap["detail"]
    assert snap["link_log"]["rows"] == len(rows) - 1 and snap["link_log"]["error"] == ""
    # The open link log is not uploaded; a restart starts a new file and the old one becomes complete.
    assert not any("offload_" in u for u in uploads(rig))
    rig.mode("ok")
    rig.start(link_check_interval_s=300.0)
    rig.run(400)
    assert sorted(p.name for p in t.iterdir() if p.name.startswith("offload_")) == [
        "offload_b00002_00001_20261119.csv", "offload_b00002_00002_20261119.csv"]
    assert [u for u in uploads(rig) if "offload_" in u] == ["telemetry/b00002/offload_b00002_00001_20261119.csv"]
    assert local_data(rig) == before


def test_without_this_boots_sensor_log_directory_there_is_no_link_log_and_the_offload_works(rig):
    rig.collection(C1, {"rx_samps.bin.0": DATA0})
    rig.telemetry(1, {"ola_b00001_00001_20261120.csv": b"x\n"}, boot_id=BOOT_OLD)
    before = tree(rig.data / "telemetry")
    rig.start()
    snap = rig.run()
    assert snap["pending"]["files"] == 0 and snap["offloaded"]["files"] == 4
    assert snap["link_log"]["rows"] == 0 and "no sensor log directory of this boot" in snap["link_log"]["error"]
    assert tree(rig.data / "telemetry") == before           # it makes no directory of its own there


# ---------------------------------------------------------------- idle states

def test_disabled_not_configured_or_without_the_drive_it_idles_and_says_why(rig, tmp_path):
    rig.collection(C1, {"rx_samps.bin.0": DATA0})
    key = tmp_path / "key.json"

    def state(**changes):
        base = {"enabled": True, "remote": "-", "gcs.bucket": "some-bucket", "gcs.credentials_file": str(key),
                "data_mount": "-", "data_root": str(rig.data), "rclone.command": FAKE_RCLONE}
        base.update(changes)
        rig.start(**base)
        snap = rig.run(300)
        return snap["state"], snap["detail"]

    assert state(enabled=False) == ("disabled", "offload.enabled is false")
    assert state(**{"gcs.bucket": "-"}) == ("not_configured",
                                            "offload.gcs.bucket is not set (/etc/radar-runner/secrets.yaml)")
    assert state(**{"gcs.credentials_file": "-"})[1].startswith("offload.gcs.credentials_file is not set")
    assert state() == ("not_configured", "the service account key file (offload.gcs.credentials_file) does not exist")
    key.write_text("{}")
    key.chmod(0)
    if os.geteuid() != 0:
        s, detail = state()
        assert s == "not_configured" and "cannot be read: Permission denied" in detail and "0640" in detail
    key.chmod(0o640)
    s, detail = state(**{"rclone.command": str(tmp_path / "no-rclone")})
    assert s == "not_configured" and "rclone is not installed" in detail
    assert state(data_mount=str(tmp_path)) == ("no_data_drive", f"{tmp_path} is not mounted")
    assert state(data_root=str(tmp_path / "nothing")) == ("no_data_drive", f"{tmp_path / 'nothing'} does not exist")
    # In none of these states was rclone run, a record made, or anything written to the data drive.
    assert rig.calls() == [] and not (rig.data / "offload").exists()
    assert "some-bucket" not in str(rig.service.snapshot())


def test_with_while_recording_off_nothing_is_transferred_while_the_radar_runs(rig):
    rig.collection(C1, {"rx_samps.bin.0": DATA0})
    rig.manager_status("running")
    service = rig.start(while_recording=False)
    for _ in range(40):
        rig.manager_status("running")               # the manager keeps its status fresh
        snap = rig.run(5)
    assert snap["state"] == "paused" and rig.calls() == [] and snap["pending"]["files"] == 2
    assert snap["stalled_for_s"] is None
    # The radar stops: the offload goes on. A stale status (manager not running) does not hold it back either.
    rig.manager_status("ready")
    snap = rig.run(100)
    assert snap["pending"]["files"] == 0
    # A recording that starts during an upload ends the upload.
    rig.collection(C2, {"rx_samps.bin.0": DATA1})
    rig.mode("hang")
    worker = threading.Thread(target=lambda: rig.run(until=lambda: service.state == "paused"))
    worker.start()
    deadline = time.monotonic() + 20
    while not (rig.control / "hanging").exists() and time.monotonic() < deadline:
        time.sleep(0.05)
    assert (rig.control / "hanging").exists()
    rig.manager_status("starting")
    worker.join(10)
    assert not worker.is_alive()
    assert not os.path.exists(f"/proc/{int((rig.control / 'hanging').read_text())}")
    assert service.snapshot()["state"] == "paused" and service.snapshot()["last_error"] is None
    assert len(rig.record_lines()) == 2


# ---------------------------------------------------------------- how rclone is run

def test_every_rclone_run_is_rate_limited_single_and_without_a_config_file(rig):
    rig.collection(C1, {"rx_samps.bin.0": DATA0})
    rig.start(bwlimit="750k")
    rig.run()
    assert rig.calls("copyto") and rig.calls("lsjson")
    for call in rig.calls():
        argv = call["argv"]
        assert argv[argv.index("--transfers") + 1] == "1" and argv[argv.index("--checkers") + 1] == "1"
        assert argv[argv.index("--retries") + 1] == "1"
        assert argv[argv.index("--contimeout") + 1] == "30s" and argv[argv.index("--timeout") + 1] == "120s"
        assert call["env"]["RCLONE_CONFIG"] == "/dev/null"
        assert not {"delete", "deletefile", "purge", "sync", "move", "moveto", "rmdir", "rmdirs", "cleanup"} & set(argv)
    for call in rig.calls("copyto"):
        argv = call["argv"]
        assert argv[argv.index("--bwlimit") + 1] == "750k" and "--no-check-dest" in argv
    for call in rig.calls("lsjson"):
        assert "--hash" in call["argv"] and "--files-only" in call["argv"]


def test_the_bucket_is_addressed_by_flags_and_environment_only(tmp_path):
    from radar_runner.common import config as C
    import copy
    cfg = copy.deepcopy(C.DEFAULTS["offload"])
    cfg["gcs"].update(bucket="some-bucket", credentials_file="/etc/radar-runner/key.json")
    cfg["path_prefix"] = "/radar/2026/"
    from radar_runner.offload.service import unit_path
    r = Rclone(cfg)
    where = r.target(unit_path(cfg, "unit-7"), "collections/b1")
    assert where == ":gcs:some-bucket/radar/2026/unit-7/collections/b1"
    env = r.environment({"PATH": "/usr/bin", "RCLONE_CONFIG": "/home/x/rclone.conf", "RCLONE_DRIVE_TOKEN": "t"})
    assert env == {"PATH": "/usr/bin", "RCLONE_CONFIG": "/dev/null",
                   "RCLONE_GCS_SERVICE_ACCOUNT_FILE": "/etc/radar-runner/key.json",
                   "RCLONE_GCS_BUCKET_POLICY_ONLY": "true", "RCLONE_GCS_NO_CHECK_BUCKET": "true"}
    up = r.upload_command("/data/x", where + "/x")
    assert up[:7] == ["/usr/bin/rclone", "copyto", "--no-check-dest", "--bwlimit", "2M", "/data/x", where + "/x"]
    assert "/etc/radar-runner/key.json" not in " ".join(up)
    ls = r.list_command(where)
    assert ls[:8] == ["/usr/bin/rclone", "lsjson", "--files-only", "--hash", "--hash-type", "md5", "--no-modtime",
                      "--no-mimetype"]
    assert r.redact("bucket some-bucket, sa-name@proj.iam.gserviceaccount.com") == "bucket <bucket>, <account>"
    # An account with the bucket's name is hidden whole, its project included.
    assert r.redact("some-bucket@proj.iam.gserviceaccount.com has no access to some-bucket") == \
        "<account> has no access to <bucket>"
    cfg["unit_name"] = "lab"
    cfg["path_prefix"] = ""
    assert unit_path(cfg, "unit-7") == "lab"


def test_the_unit_file_runs_it_at_low_priority_and_keeps_the_collections_read_only():
    repo = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    lines = [line.strip() for line in open(os.path.join(repo, "systemd", "radar-offload.service"))]
    for wanted in ("User=englacial", "Nice=19", "IOSchedulingClass=idle", "CPUWeight=10", "OOMScoreAdjust=500",
                   "ProtectSystem=strict", "Type=notify", "Restart=always",
                   "ReadOnlyPaths=-/mnt/nvme/radar-runner/collections",
                   "ExecStart=/home/englacial/englacial-radar-runner/.venv/bin/python -B -u -m radar_runner.offload"):
        assert wanted in lines, wanted
    assert not any(line.startswith(("Requires=", "Wants=", "BindsTo=", "PartOf=")) for line in lines)


# ---------------------------------------------------------------- the status file

def test_the_status_file_says_what_is_pending_offloaded_and_going_on(rig):
    rig.collection(C1, {"rx_samps.bin.0": DATA0, "rx_samps.bin.1": DATA1})
    service = rig.start()
    rig.run(50)
    service.publish(service.tick())
    path = S.status_path("offload", str(rig.run_dir))
    read = S.read_status(path, 5.0)
    assert read.ok
    d = read.data
    assert d["state"] == "idle" and d["enabled"] is True and d["unit_path"] == UNIT
    assert d["pending"] == {"files": 0, "bytes": 0}
    assert d["waiting"]["files"] == 3 and d["waiting"]["bytes"] > len(DATA0)       # not unchanged for 60 s yet
    assert d["offloaded"] == {"files": 0, "bytes": 0} and d["current"] is None and d["last_success"] is None
    rig.run()
    service.publish(service.tick())
    d = S.read_status(path, 5.0).data
    assert d["offloaded"]["files"] == 3 and d["offloaded"]["bytes"] > len(DATA0) + len(DATA1)
    assert d["waiting"]["files"] == 0 and d["conflicts"]["files"] == 0
    last = d["last_success"]
    assert last["file"] == f"collections/{C1}/rx_samps.bin.1" and last["bytes"] == len(DATA1)
    assert last["bytes_per_s"] > 0 and last["seconds"] > 0 and last["time_utc"].endswith("Z")
    assert d["record"]["path"] == str(rig.data / "offload" / "offloaded.txt") and d["record"]["error"] == ""
    assert d["scan"]["files"] == 3 and d["scan"]["problems"] == []
    assert str(rig.bucket) not in str(d)            # where the bucket is stays out of the status
    # The worker thread having ended is an error of the loop, so that systemd restarts the service.
    service._worker = threading.Thread(target=lambda: None)
    service._worker.start()
    service._worker.join()
    with pytest.raises(RuntimeError):
        service.tick()
