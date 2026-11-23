"""The preview service: what it writes and where, the collection in progress, only new records
computed, pruning, and that the collections are never changed."""
import json
import os
import signal
import subprocess
import sys
import time

import pytest
import yaml

from preview_rig import BOOT_NOW, BOOT_OLD, CONFIG, RECORD, SAMPLES, Rig, record, tree
from test_preview_records import read_png
from radar_runner.common import status as S
from radar_runner.preview import image, records

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
C1 = "b00007_s001_20261120T000000Z"
C2 = "b00007_s002_20261120T010000Z"
C3 = "b00008_s001_20261121T000000Z"


def data(n, delay=30, first=0, **kw):
    return b"".join(record(delay, seed=first + i, **kw) for i in range(n))


@pytest.fixture
def rig(tmp_path):
    return Rig(tmp_path)


# ---------------------------------------------------------------- a collection that is over

def test_a_finished_collection_gets_an_echogram_a_trace_and_what_they_show(rig):
    rig.collection(C1, {"rx_samps.bin.0": data(6), "rx_samps.bin.1": data(4, first=6) + b"cut off in a record"},
                   meta={"turn_on_check": {"measured": {"direct_sample": 30.2}}})
    before = tree(rig.data / "collections")
    snap = rig.step()
    assert sorted(os.listdir(rig.out(C1))) == ["echogram.png", "preview.json", "trace.svg"]
    info = rig.info(C1)
    assert info["final"] is True and info["records_available"] == 10 and info["records_shown"] == 10
    assert (info["first_record"], info["last_record"], info["record_stride"]) == (0, 9, 1)
    assert info["strongest_sample"] == 30 and info["strongest_db"] == pytest.approx(-40.0, abs=0.5)
    assert info["turn_on_check_direct_sample"] == 30.2 and info["seconds_per_record"] == 0.1
    width, height, rows = read_png((rig.out(C1) / "echogram.png").read_bytes())
    assert (width, height) == (300, SAMPLES - 64 + 1)
    assert set(rows[30]) == {255} and max(rows[100]) < 128          # the direct arrival is the bright line
    svg = (rig.out(C1) / "trace.svg").read_text()
    assert "strongest: sample 30" in svg and f"Record 9 of {C1}" in svg
    assert snap["state"] == "catching_up" and snap["last"]["records_computed"] == 10 and snap["last"]["cpu_s"] > 0
    assert tree(rig.data / "collections") == before                # nothing in the collections changed
    assert sorted(os.listdir(rig.data)) == ["collections", "previews"]
    # Done once: the next rounds find nothing to do and write nothing.
    written = tree(rig.data / "previews")
    assert rig.step()["state"] == "idle" and rig.step()["totals"]["previews"] == 1
    assert tree(rig.data / "previews") == written


def test_finished_collections_are_done_one_per_round_newest_first(rig):
    for name in (C1, C2, C3):
        rig.collection(name, {"rx_samps.bin.0": data(2)})
    order = []
    for _ in range(4):
        snap = rig.step()
        order.append(snap["detail"])
    assert order == [C3, C2, C1, "every collection has its preview"]
    # After a restart the final previews on the drive are found: nothing is computed again.
    rig.start()
    assert rig.step()["state"] == "idle" and rig.service.totals["previews"] == 0


@pytest.mark.parametrize("files, config, with_chirp, problem", [
    ({}, CONFIG, True, "no data"),
    ({"rx_samps.bin.0": b"x" * (RECORD - 1)}, CONFIG, True, "no data"),
    ({"rx_samps.bin.0": data(2)}, None, True, "no readable config.yaml"),
    ({"rx_samps.bin.0": data(2)}, "CHIRP: [", True, "config.yaml"),
    ({"rx_samps.bin.0": data(2)}, CONFIG, False, "no readable chirp.bin"),
])
def test_a_collection_without_usable_data_gets_a_final_note_and_no_image(rig, files, config, with_chirp, problem):
    rig.collection(C1, files, config=config, with_chirp=with_chirp)
    rig.step()
    assert os.listdir(rig.out(C1)) == ["preview.json"]
    info = rig.info(C1)
    assert info["final"] is True and problem in info["problem"]
    assert rig.step()["state"] == "idle"


def test_a_damaged_collection_json_does_not_stop_the_preview(rig):
    d = rig.collection(C1, {"rx_samps.bin.0": data(3)})
    (d / "collection.json").write_bytes(b'{"name": "b0')
    rig.step()
    assert rig.info(C1)["records_shown"] == 3 and rig.info(C1)["final"] is True


# ---------------------------------------------------------------- a collection in progress

def test_in_progress_the_only_file_is_read_up_to_its_last_whole_record(rig):
    d = rig.collection(C3, {"rx_samps.bin.0": data(5) + b"half a record"}, in_progress=True)
    before = tree(d)
    snap = rig.step()
    assert snap["state"] == "following" and snap["detail"] == C3
    info = rig.info(C3)
    assert info["final"] is False and info["records_available"] == 5 and info["last_record"] == 4
    assert tree(d) == before


def test_in_progress_the_file_being_written_is_never_opened_once_there_are_two(rig, monkeypatch):
    rig.collection(C3, {"rx_samps.bin.0": data(4), "rx_samps.bin.1": data(3, delay=120)}, in_progress=True)
    opened = []
    real = records.files.open_in
    monkeypatch.setattr(records.files, "open_in", lambda fd, name: opened.append(name) or real(fd, name))
    rig.step()
    info = rig.info(C3)
    assert info["records_available"] == 4 and info["strongest_sample"] == 30
    assert "rx_samps.bin.0" in opened and "rx_samps.bin.1" not in opened


def test_only_the_new_records_are_computed_and_nothing_is_written_when_nothing_is_new(rig):
    d = rig.collection(C3, {"rx_samps.bin.0": data(6)}, in_progress=True)
    assert rig.step()["last"]["records_computed"] == 6
    written = tree(rig.out(C3))
    snap = rig.step()
    assert snap["totals"]["records_computed"] == 6 and tree(rig.out(C3)) == written     # nothing new: nothing done
    with open(d / "rx_samps.bin.0", "ab") as f:
        f.write(data(2, first=6))
    snap = rig.step()
    assert snap["last"]["records_computed"] == 2 and snap["totals"]["records_computed"] == 8
    assert rig.info(C3)["records_shown"] == 8 and rig.info(C3)["last_record"] == 7


def test_the_window_and_the_number_of_columns_bound_what_is_read(tmp_path):
    rig = Rig(tmp_path, columns=4, window_s=1.0)        # 0.1 s per record: the last 10 records, 4 of them
    rig.collection(C3, {"rx_samps.bin.0": data(40)}, in_progress=True)
    snap = rig.step()
    info = rig.info(C3)
    assert snap["last"]["records_computed"] == 4 == info["records_shown"]
    assert info["first_record"] >= 30 and info["last_record"] == 39 and info["record_stride"] == 3


def test_the_data_read_for_one_preview_is_bounded(tmp_path):
    rig = Rig(tmp_path, columns=1000, max_read_mb=1)        # 1 MB of records of 2048 bytes: 512 at most
    rig.collection(C1, {"rx_samps.bin.0": record(30) * 700})
    snap = rig.step()
    info = rig.info(C1)
    assert info["records_available"] == 700 and info["records_shown"] <= 512 and info["record_stride"] == 2
    assert snap["last"]["records_computed"] == info["records_shown"] and info["last_record"] == 699


def test_when_the_collection_ends_it_gets_its_final_preview_with_every_file(rig):
    d = rig.collection(C3, {"rx_samps.bin.0": data(4), "rx_samps.bin.1": data(2, first=4)}, in_progress=True)
    rig.step()
    assert rig.info(C3)["records_available"] == 4 and rig.info(C3)["final"] is False
    meta = json.loads((d / "collection.json").read_text())
    meta["end"] = {"how": "stopped"}
    (d / "collection.json").write_text(json.dumps(meta))
    snap = rig.step()
    assert rig.info(C3)["records_available"] == 6 and rig.info(C3)["final"] is True
    assert snap["last"]["records_computed"] <= 3            # the four of before are not computed again


def test_a_collection_cut_off_in_an_earlier_boot_counts_as_over(rig):
    rig.collection(C1, {"rx_samps.bin.0": data(3), "rx_samps.bin.1": data(2, first=3) + b"torn"},
                   meta={"boot_id": BOOT_OLD, "end": None})
    rig.step()
    assert rig.info(C1)["final"] is True and rig.info(C1)["records_available"] == 5


# ---------------------------------------------------------------- off, no drive, errors

def test_disabled_it_reads_and_writes_nothing(tmp_path):
    rig = Rig(tmp_path, enabled=False)
    rig.collection(C1, {"rx_samps.bin.0": data(3)})
    snap = rig.step()
    assert snap["state"] == "disabled" and snap["enabled"] is False
    assert sorted(os.listdir(rig.data)) == ["collections"]


def test_without_the_data_drive_it_idles_and_creates_nothing(tmp_path):
    rig = Rig(tmp_path, data_mount=str(tmp_path / "data"))         # a directory, not a mount point
    rig.collection(C1, {"rx_samps.bin.0": data(3)})
    assert rig.step()["state"] == "no_data_drive" and sorted(os.listdir(rig.data)) == ["collections"]


def test_an_error_in_a_round_is_reported_and_the_service_goes_on(rig, monkeypatch):
    rig.collection(C1, {"rx_samps.bin.0": data(2)})
    service = rig.start()
    monkeypatch.setattr(image, "write_atomic", lambda *a: (_ for _ in ()).throw(OSError(28, "No space left on device")))
    waits = []
    monkeypatch.setattr(service._stop, "wait", lambda t: waits.append(t) or service._stop.set())
    service._work()
    assert service.state == "error" and service.totals["errors"] == 1 and waits == [60.0]
    assert not os.path.exists(rig.out(C1) / "preview.json")        # not final: it is tried again


def test_links_in_the_collections_are_not_followed(rig, tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "rx_samps.bin.0").write_bytes(data(3, delay=150))
    d = rig.collection(C1, {"rx_samps.bin.0": data(2)})
    os.symlink(outside / "rx_samps.bin.0", d / "rx_samps.bin.1")
    os.symlink(outside, rig.data / "collections" / C3)
    rig.step()
    assert rig.info(C1)["records_available"] == 2 and not os.path.exists(rig.out(C3))


# ---------------------------------------------------------------- pruning

def test_previews_beyond_the_newest_are_deleted_and_nothing_else_is(tmp_path):
    rig = Rig(tmp_path, keep=2)
    names = [f"b00007_s{i:03d}_20261120T000000Z" for i in range(1, 6)]
    for name in names:
        rig.collection(name, {"rx_samps.bin.0": data(1)})
        rig.out(name).mkdir(parents=True)
        for file_name in image.OWN_FILES:
            (rig.out(name) / file_name).write_bytes(b"old")
    (rig.out(names[0]) / "notes.txt").write_text("someone's file")              # not ours: stays, and so its directory
    (rig.out(names[4]) / f".echogram.png.{os.getpid()}.tmp").write_bytes(b"left by a kill")
    (rig.data / "previews" / "README").write_text("not a preview")
    os.mkdir(rig.data / "previews" / "not_a_collection")
    before = tree(rig.data / "collections")
    snap = rig.step()
    assert sorted(os.listdir(rig.data / "previews")) == sorted([names[0], names[3], names[4], "README", "not_a_collection"])
    assert os.listdir(rig.out(names[0])) == ["notes.txt"]
    assert not any(n.endswith(".tmp") for n in os.listdir(rig.out(names[4])))
    assert snap["totals"]["pruned"] == 2 and tree(rig.data / "collections") == before
    for _ in range(3):
        rig.step()
    assert sum(1 for n in names if os.path.exists(rig.out(n) / "echogram.png")) == 2    # never more than `keep`


def test_the_previews_stay_small(rig):
    rig.collection(C1, {"rx_samps.bin.0": data(60)})
    rig.step()
    sizes = {n: os.path.getsize(rig.out(C1) / n) for n in os.listdir(rig.out(C1))}
    assert sizes["echogram.png"] < 100000 and sizes["trace.svg"] < 40000 and sizes["preview.json"] < 2000


# ---------------------------------------------------------------- with the web service, and as a process

def test_the_web_service_shows_what_the_preview_service_wrote(rig):
    sys.path.insert(0, os.path.join(REPO, "tests", "web"))
    try:
        from web_rig import Rig as WebRig
    finally:
        sys.path.pop(0)
    rig.collection(C1, {"rx_samps.bin.0": data(5)})
    rig.step()
    web = WebRig(rig.tmp)                       # the same data directory
    page = web.page(f"/collections/{C1}")
    assert f'<img src="/collections/{C1}/echogram.png"' in page and f'<img src="/collections/{C1}/trace.svg"' in page
    assert "strongest_sample" in page and "Previews are off" not in page
    code, kind, body = web.app.respond(f"/collections/{C1}/echogram.png")
    assert (code, kind) == (200, "image/png") and read_png(body)[0] == 300
    code, kind, body = web.app.respond(f"/collections/{C1}/trace.svg")
    assert (code, kind) == (200, "image/svg+xml") and b"strongest: sample 30" in body


def test_the_process_previews_publishes_its_status_and_stops_at_once_on_sigterm(tmp_path):
    rig = Rig(tmp_path)
    rig.collection(C1, {"rx_samps.bin.0": data(4)})
    local = tmp_path / "local.yaml"
    local.write_text(yaml.safe_dump({"paths": {"run_dir": str(rig.run_dir), "state_dir": str(tmp_path / "state")},
                                     "preview": {"enabled": True, "data_root": str(rig.data), "data_mount": "-",
                                                 "interval_s": 5.0}}))
    proc = subprocess.Popen([sys.executable, "-B", "-u", "-m", "radar_runner.preview", "--local-config", str(local),
                             "--secrets", str(tmp_path / "no-secrets.yaml")], cwd=REPO, stdout=subprocess.PIPE,
                            stderr=subprocess.STDOUT, text=True)
    path = S.status_path("preview", str(rig.run_dir))
    try:
        deadline = time.monotonic() + 40.0
        while time.monotonic() < deadline:
            r = S.read_status(path, 5.0)
            if r.ok and (r.data.get("last") or {}).get("collection") == C1:
                break
            time.sleep(0.2)
        assert r.ok and r.data["last"]["records_computed"] == 4 and r.data["pid"] == proc.pid
        assert rig.info(C1)["final"] is True
        started = time.monotonic()
        proc.send_signal(signal.SIGTERM)
        assert proc.wait(timeout=10) == 0 and time.monotonic() - started < 5.0
    finally:
        proc.kill()
        output = proc.communicate()[0]
    assert S.read_status(path, 1e9).data["state"] == "stopped" and "Traceback" not in output


def test_the_unit_file_runs_it_last_in_line_and_lets_it_write_only_its_own_places():
    text = open(os.path.join(REPO, "systemd", "radar-preview.service")).read()
    lines = [line for line in text.splitlines() if line and not line.startswith("#")]
    for wanted in ("User=englacial", "Restart=always", "Nice=19", "IOSchedulingClass=idle", "CPUQuota=10%",
                   "ProtectSystem=strict", "ProtectHome=read-only", "NoNewPrivileges=yes", "TimeoutStopSec=5",
                   "ExecStart=/home/englacial/englacial-radar-runner/.venv/bin/python -B -u -m radar_runner.preview",
                   "ReadWritePaths=-/run/radar-runner/user -/mnt/nvme/radar-runner", "WantedBy=multi-user.target"):
        assert wanted in lines, wanted
    read_only = [line for line in lines if line.startswith("ReadOnlyPaths=")][0]
    assert "/mnt/nvme/radar-runner/collections" in read_only and "/mnt/nvme/radar-runner/telemetry" in read_only
    assert not any(line.split("=")[0] in ("Requires", "Wants", "BindsTo", "PartOf", "Before", "RequiredBy", "OnFailure")
                   for line in lines)
