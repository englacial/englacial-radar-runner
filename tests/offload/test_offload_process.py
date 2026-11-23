"""The offload service as a process, as systemd runs it, and the offloadctl command."""
import json
import os
import signal
import subprocess
import sys
import time

import yaml

from offload_rig import FAKE_RCLONE, UNIT, Rig, tree
from radar_runner.common import status as S
from radar_runner.offload import ctl

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
C1 = "b00001_s001_20261120T000000Z"
C2 = "b00002_s001_20261121T000000Z"


def local_config(rig, **offload):
    o = {"enabled": True, "data_root": str(rig.data), "data_mount": "-", "remote": str(rig.bucket),
         "unit_name": UNIT, "settle_s": 5.0, "scan_interval_s": 5.0, "link_check_interval_s": 0.0,
         "rclone": {"command": FAKE_RCLONE}}
    o.update(offload)
    path = rig.tmp / "local.yaml"
    path.write_text(yaml.safe_dump({"paths": {"run_dir": str(rig.run_dir), "state_dir": str(rig.tmp / "state")},
                                    "offload": o}))
    return str(path)


def wait_for(read, wanted, timeout=40.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        r = read()
        if r.ok and wanted(r.data):
            return r.data
        time.sleep(0.2)
    raise AssertionError(f"not reached within {timeout} s: {read().data}")


def test_the_process_offloads_publishes_its_status_and_stops_at_once_on_sigterm(tmp_path, monkeypatch):
    rig = Rig(tmp_path, monkeypatch)
    rig.collection(C1, {"rx_samps.bin.0": b"data" * 1000})
    before = tree(rig.data / "collections")
    proc = subprocess.Popen([sys.executable, "-B", "-u", "-m", "radar_runner.offload", "--local-config",
                             local_config(rig), "--secrets", str(tmp_path / "no-secrets.yaml")],
                            cwd=REPO, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    path = S.status_path("offload", str(rig.run_dir))
    try:
        data = wait_for(lambda: S.read_status(path, 5.0), lambda d: d.get("offloaded", {}).get("files") == 2)
        assert data["state"] in ("idle", "checking") and data["pid"] == proc.pid
        assert (rig.remote / "collections" / C1 / "rx_samps.bin.0").read_bytes() == b"data" * 1000
        rig.collection(C2, {"rx_samps.bin.0": b"more"})
        rig.mode("hang")
        wait_for(lambda: S.read_status(path, 5.0), lambda d: d["state"] == "uploading")
        started = time.monotonic()
        proc.send_signal(signal.SIGTERM)
        assert proc.wait(timeout=10) == 0
        assert time.monotonic() - started < 5.0         # the unit's TimeoutStopSec
    finally:
        if proc.poll() is None:
            proc.kill()
    out = proc.stdout.read()
    assert "offload service started" in out and "Traceback" not in out
    final = S.read_status(path, 60.0).data
    assert final["state"] == "stopped" and final["current"] is None
    hanging = int((rig.control / "hanging").read_text())
    deadline = time.monotonic() + 5
    while os.path.exists(f"/proc/{hanging}") and time.monotonic() < deadline:
        time.sleep(0.1)
    assert not os.path.exists(f"/proc/{hanging}")       # rclone did not outlive the service
    assert len(rig.record_lines()) == 2 and not (rig.remote / "collections" / C2).exists()
    assert tree(rig.data / "collections")[C1] == before[C1]


def test_the_process_idles_when_it_is_disabled_which_is_the_default(tmp_path, monkeypatch):
    rig = Rig(tmp_path, monkeypatch)
    rig.collection(C1, {"rx_samps.bin.0": b"data"})
    cfg = local_config(rig)
    text = yaml.safe_load(open(cfg))
    del text["offload"]["enabled"]                      # the repository's default applies
    open(cfg, "w").write(yaml.safe_dump(text))
    proc = subprocess.Popen([sys.executable, "-B", "-u", "-m", "radar_runner.offload", "--local-config", cfg,
                             "--secrets", str(tmp_path / "no-secrets.yaml")],
                            cwd=REPO, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    path = S.status_path("offload", str(rig.run_dir))
    try:
        data = wait_for(lambda: S.read_status(path, 5.0), lambda d: d["state"] == "disabled")
        assert data["enabled"] is False and data["detail"] == "offload.enabled is false"
        time.sleep(1.0)
    finally:
        proc.send_signal(signal.SIGTERM)
        assert proc.wait(timeout=10) == 0
    assert rig.calls() == [] and not (rig.data / "offload").exists() and list(rig.bucket.iterdir()) == []


# ---------------------------------------------------------------- offloadctl

def run_ctl(rig, capsys, *args, **offload):
    status = ctl.main(["--local-config", local_config(rig, **offload), *args])
    return status, capsys.readouterr().out


def test_offloadctl_shows_offloaded_pending_waiting_and_conflicts_with_sizes_and_writes_nothing(
        tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(S, "current_boot_id", lambda: "22222222-bbbb-4bbb-8bbb-000000000002")
    rig = Rig(tmp_path, monkeypatch)
    rig.collection(C1, {"rx_samps.bin.0": b"a" * 2_500_000, "rx_samps.bin.1": b"b" * 1000})
    there = rig.remote / "collections" / C1
    there.mkdir(parents=True)
    (there / "rx_samps.bin.1").write_bytes(b"other")
    rig.start()
    rig.run()
    rig.service.publish(rig.service.tick())
    rig.collection(C2, {"rx_samps.bin.0": b"c" * 3000, "rx_samps.bin.1": b"growing"}, end=False,
                   boot_id="22222222-bbbb-4bbb-8bbb-000000000002")
    everything = tree(rig.tmp)
    status, out = run_ctl(rig, capsys, "status")
    assert status == 0
    assert "service:    idle" in out and "link:       up" in out
    assert f"goes to:    <bucket>/{UNIT}/, newest first, at most 2MB/s" in out
    assert "  pending:    1 files, 3.0 kB" in out
    assert "  waiting:    2 files" in out
    assert "  offloaded:  2 files, 2.5 MB" in out
    assert "  CONFLICT:   1 files, 1.0 kB (offloadctl list conflict)" in out
    assert "record:     2 files, 2.5 MB offloaded in all" in out
    assert "since start: 2 files uploaded (2.5 MB), 0 found in the bucket, 0 failed tries" in out
    assert str(rig.bucket) not in out

    status, out = run_ctl(rig, capsys, "list")
    lines = out.splitlines()
    assert f"pending            3000 collections/{C2}/rx_samps.bin.0" in lines
    assert f"waiting               7 collections/{C2}/rx_samps.bin.1" in lines
    assert f"offloaded       2500000 collections/{C1}/rx_samps.bin.0" in lines
    assert any(line.startswith(f"conflict           1000 collections/{C1}/rx_samps.bin.1   (in the bucket: 5 bytes, md5 ")
               for line in lines)
    assert "# pending: 1 files, 3.0 kB" in lines and "# offloaded: 2 files, 2.5 MB" in lines
    status, out = run_ctl(rig, capsys, "list", "conflict", "pending")
    assert [line.split()[0] for line in out.splitlines()] == ["conflict", "pending", "#", "#"]

    status, out = run_ctl(rig, capsys, "status", "--json")
    data = json.loads(out)
    assert data["drive"]["offloaded"] == {"files": 2, "bytes": 2500000 + len((rig.data / "collections" / C1 /
                                                                              "collection.json").read_bytes())}
    assert data["record"]["files"] == 2 and data["service"]["state"] == "idle"
    # Nothing was written: not the data, not the record, not the bucket, not the status file.
    for t in (everything, now := tree(rig.tmp)):
        t.pop("local.yaml", None)           # this test's own config file, written before each call
    assert now == everything


def test_offloadctl_works_without_the_service_and_without_a_record(tmp_path, monkeypatch, capsys):
    rig = Rig(tmp_path, monkeypatch)
    rig.collection(C1, {"rx_samps.bin.0": b"a" * 1500})
    status, out = run_ctl(rig, capsys, "status")
    assert status == ctl.NOT_RUNNING
    assert "service:    not running (missing: no such file)" in out
    assert "  pending:    2 files" in out and "record:     0 files, 0 B offloaded in all" in out
    assert not (rig.data / "offload").exists()
    status, out = run_ctl(rig, capsys, "list", "pending")
    assert status == 0 and out.count("\n") == 3
    try:
        ctl.main(["--local-config", local_config(rig), "list", "deleted"])
    except SystemExit as e:
        assert e.code == 2
    else:
        raise AssertionError("an unknown state must be a usage error")
