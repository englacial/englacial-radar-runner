"""The offload service with the real rclone (the version setup.sh installs) against a `local` remote:
a directory in the test's temporary directory. No network, no bucket.

What this cannot show is the bucket's own behaviour (permissions, an upload that appears only when
complete): radar_runner/offload/README.md lists the bench tests for that."""
import os
import subprocess
import tomllib

import pytest

from offload_rig import UNIT, Rig, md5, tree

RCLONE = "/usr/bin/rclone"
REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
C1 = "b00001_s001_20261120T000000Z"
DATA0 = os.urandom(300_000)

pytestmark = pytest.mark.skipif(not os.access(RCLONE, os.X_OK), reason="rclone is not installed (setup/setup.sh)")


@pytest.fixture
def rig(tmp_path, monkeypatch):
    monkeypatch.setenv("RCLONE_CONFIG", str(tmp_path / "a-config-that-must-not-be-used.conf"))
    return Rig(tmp_path, monkeypatch, **{"rclone.command": RCLONE})


def test_the_installed_rclone_is_the_version_the_command_lines_were_written_for():
    with open(os.path.join(REPO, "setup", "pins.toml"), "rb") as f:
        pinned = tomllib.load(f)["rclone_version"]
    out = subprocess.run([RCLONE, "version"], capture_output=True, text=True, timeout=30).stdout
    assert out.startswith("rclone v1.60.1"), out[:80]
    assert pinned.startswith("1.60.1")
    flags = subprocess.run([RCLONE, "help", "flags"], capture_output=True, text=True, timeout=30).stdout
    for flag in ("--no-check-dest", "--bwlimit", "--contimeout", "--low-level-retries", "--gcs-no-check-bucket",
                 "--gcs-bucket-policy-only", "--gcs-service-account-file"):
        assert flag in flags, flag


def test_upload_listing_and_checksums_with_the_real_rclone(rig):
    rig.collection(C1, {"rx_samps.bin.0": DATA0, "rx_samps.bin.1": b"", "turn_on_check/result.json": b"{}",
                        "name with space.log": b"spaced"})
    rig.telemetry(1, {"ola_b00001_00001_20261120.csv": b"time_utc,uptime_s\n1,2\n"})
    before = {k: tree(rig.data / k) for k in ("collections", "telemetry")}
    rig.start()
    snap = rig.run()
    assert snap["pending"]["files"] == 0 and snap["last_error"] is None and snap["state"] == "idle"
    assert snap["offloaded"]["files"] == 7 and snap["session"]["uploaded_files"] == 7
    there = rig.bucket / UNIT / "collections" / C1
    assert (there / "rx_samps.bin.0").read_bytes() == DATA0
    assert (there / "rx_samps.bin.1").read_bytes() == b"" and (there / "name with space.log").read_bytes() == b"spaced"
    assert (there / "turn_on_check" / "result.json").read_bytes() == b"{}"
    assert (rig.bucket / UNIT / "telemetry" / "b00001" / ".boot_id").exists()
    assert f"ok 300000 collections/{C1}/rx_samps.bin.0 md5:{md5(DATA0)}" in "\n".join(rig.record_lines())
    assert snap["last_success"]["bytes_per_s"] > 0
    assert {k: tree(rig.data / k) for k in ("collections", "telemetry")} == before
    assert not (rig.tmp / "a-config-that-must-not-be-used.conf").exists()      # no config file was made or used


def test_found_already_and_conflict_with_the_real_rclone(rig):
    rig.collection(C1, {"rx_samps.bin.0": DATA0, "rx_samps.bin.1": b"here"})
    there = rig.bucket / UNIT / "collections" / C1
    there.mkdir(parents=True)
    (there / "rx_samps.bin.0").write_bytes(DATA0)
    (there / "rx_samps.bin.1").write_bytes(b"there, different")
    rig.start()
    snap = rig.run()
    assert snap["session"] == {"uploaded_files": 1, "uploaded_bytes": snap["session"]["uploaded_bytes"],
                               "already_in_bucket_files": 1, "failed_runs": 0}
    assert snap["conflicts"]["names"] == [f"collections/{C1}/rx_samps.bin.1"]
    assert (there / "rx_samps.bin.1").read_bytes() == b"there, different"
    conflict = [line for line in rig.record_lines() if " conflict " in line]
    assert len(conflict) == 1 and conflict[0].endswith(f"md5:{md5(b'here')} remote:16,md5:{md5(b'there, different')}")


def test_a_remote_that_cannot_be_reached_is_a_failure_with_backoff_with_the_real_rclone(rig):
    rig.collection(C1, {"rx_samps.bin.0": DATA0})
    blocked = rig.tmp / "blocked"
    blocked.mkdir()
    rig.start(remote=str(blocked / "bucket"))
    blocked.chmod(0o500)                    # the "bucket" cannot be created or written
    try:
        snap = rig.run(100)
    finally:
        blocked.chmod(0o700)
    if os.geteuid() != 0:
        assert snap["state"] == "retrying" and snap["pending"]["files"] == 2 and rig.record_lines() == []
        assert snap["last_error"]["op"] == "upload" and snap["link"]["failures_in_a_row"] >= 1
