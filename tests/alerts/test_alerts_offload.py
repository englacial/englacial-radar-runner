"""The offload service in the alerts: a line in the boot summary, an alert when it makes no progress
with the bucket answering, an alert on a conflict. Nothing else: the free space has its own alerts."""
import pytest

from alerts_rig import Rig
from fake_ntfy import FakeNtfy
from radar_runner.alerts import logic as L
from radar_runner.common import status as S


@pytest.fixture
def server():
    with FakeNtfy() as s:
        yield s


def offload_status(**changes):
    d = {"state": "idle", "detail": "", "enabled": True, "pending": {"files": 0, "bytes": 0},
         "waiting": {"files": 4, "bytes": 1000}, "offloaded": {"files": 120, "bytes": 2_500_000_000},
         "conflicts": {"files": 0, "bytes": 0, "names": []},
         "changed_after_offload": {"files": 0, "bytes": 0, "names": []},
         "link": {"up": True, "failures_in_a_row": 0}, "stalled_for_s": None, "last_error": None}
    d.update(changes)
    return d


def titles(server):
    return [b["title"] for b in server.bodies() if "summary" not in b["title"]]


def summary(server):
    return next(b["message"] for b in server.bodies() if "summary" in b["title"])


def test_the_boot_summary_has_one_line_about_the_offload(tmp_path, server):
    rig = Rig(tmp_path, server.url)
    rig.offload = offload_status(pending={"files": 31, "bytes": 4_200_000_000})
    rig.start()
    rig.tick(3)
    assert "Offload: idle; 31 files (4.20 GB) pending, 120 files (2.50 GB) offloaded in all; link up." in summary(server)


@pytest.mark.parametrize("status, line", [
    (None, "Offload: not running (missing)."),
    (offload_status(state="disabled", detail="offload.enabled is false"), "Offload: disabled (offload.enabled is false)."),
    (offload_status(state="not_configured", detail="offload.gcs.bucket is not set (/etc/radar-runner/secrets.yaml)"),
     "Offload: not_configured (offload.gcs.bucket is not set (/etc/radar-runner/secrets.yaml))."),
    (offload_status(state="retrying", link={"up": False}, conflicts={"files": 2, "names": []}),
     "Offload: retrying; 0 files (0.00 GB) pending, 120 files (2.50 GB) offloaded in all; link DOWN; 2 IN CONFLICT."),
    (offload_status(pending="many", offloaded=None, link=7, conflicts=[1]),
     "Offload: idle; None files (an unknown amount) pending, None files (an unknown amount) offloaded in all; "
     "link not tried yet."),
])
def test_the_summary_line_in_every_state_of_the_offload_and_it_never_holds_the_summary_back(tmp_path, server, status,
                                                                                            line):
    rig = Rig(tmp_path, server.url)
    rig.offload = status
    rig.start()
    data = rig.tick(3)
    assert line in summary(server)
    assert data["errors"] == {} and data["summary_sent"] is True


def test_no_progress_with_data_pending_and_the_bucket_answering_is_an_alert(tmp_path, server):
    rig = Rig(tmp_path, server.url, **{"conditions.offload_stalled_s": 3600.0})
    rig.offload = offload_status(state="retrying", pending={"files": 31, "bytes": 4_200_000_000}, stalled_for_s=3500.0,
                                 last_error={"op": "upload", "outcome": "refused",
                                             "text": "googleapi: Error 403: <account> does not have storage.objects.create"})
    rig.start()
    rig.tick(5)
    assert titles(server) == []
    rig.offload["stalled_for_s"] = 3601.0
    rig.tick(3)
    assert titles(server) == ["test-unit: offload makes no progress"]
    body = server.bodies()[-1]
    assert body["priority"] == L.DEFAULT
    assert ("31 files (4.20 GB) are waiting to be offloaded, the bucket answers, and nothing has been offloaded for "
            "60 min. Last error: upload refused: googleapi: Error 403") in body["message"]
    rig.tick(30)
    assert len(titles(server)) == 1                         # once, not every round
    # A file goes through: the offload service's count starts again, and the alert is over.
    rig.offload.update(stalled_for_s=12.0, state="uploading")
    rig.tick(70)
    assert titles(server)[-1] == "test-unit: over: offload makes no progress"


@pytest.mark.parametrize("status", [
    offload_status(pending={"files": 31, "bytes": 1}, link={"up": False}, stalled_for_s=None, state="retrying"),
    offload_status(state="paused", pending={"files": 31, "bytes": 1}),
    offload_status(state="disabled"),
    None,
])
def test_no_link_a_pause_a_disabled_or_absent_offload_are_not_alerts(tmp_path, server, status):
    rig = Rig(tmp_path, server.url, **{"conditions.offload_stalled_s": 600.0})
    rig.offload = status
    rig.start()
    data = rig.tick(700)
    assert titles(server) == [] and data["errors"] == {}
    assert not any(name.startswith("offload") for name in data["conditions"])


def test_a_conflict_is_an_alert_once_and_over_when_it_is_settled(tmp_path, server):
    rig = Rig(tmp_path, server.url)
    rig.offload = offload_status()
    rig.start()
    rig.tick(5)
    rig.offload["conflicts"] = {"files": 2, "bytes": 5000,
                                "names": ["collections/b00005_s002_20261122T021100Z/rx_samps.bin.0",
                                          "telemetry/b00005/ola_b00005_00002_20261122.csv"]}
    rig.offload["changed_after_offload"] = {"files": 1, "bytes": 10, "names": ["collections/x/y"]}
    rig.tick(3)
    assert titles(server) == ["test-unit: offload: files in conflict with the bucket"]
    text = server.bodies()[-1]["message"]
    assert "2 files have a different object under their name in the bucket. 1 files changed here after" in text
    assert "Nothing was overwritten and nothing deleted" in text
    # The names of the files reach ntfy whole: the position filter leaves them alone.
    assert "collections/b00005_s002_20261122T021100Z/rx_samps.bin.0, telemetry/b00005/ola_b00005_00002_20261122.csv" in text
    rig.tick(200)
    assert len(titles(server)) == 1
    rig.offload = offload_status()
    rig.tick(70)
    assert titles(server)[-1] == "test-unit: over: offload: files in conflict with the bucket"


def test_an_offload_status_that_stops_being_written_changes_nothing(tmp_path, server):
    rig = Rig(tmp_path, server.url)
    rig.offload = offload_status(conflicts={"files": 1, "bytes": 1, "names": ["collections/a/b"]})
    rig.start()
    rig.tick(5)
    assert len(titles(server)) == 1
    rig.offload = None                      # the service stops: its file goes stale, and is not rewritten
    rig.tick(200)
    assert len(titles(server)) == 1         # neither "over" nor a second alert


def test_odd_values_in_the_offload_status_stop_nothing(tmp_path, server):
    rig = Rig(tmp_path, server.url)
    rig.offload = {"state": 5, "pending": [1], "conflicts": "x", "changed_after_offload": {"files": "many", "names": 3},
                   "stalled_for_s": "long", "last_error": "bad", "link": None}
    rig.start()
    data = rig.tick(5)
    assert data["errors"] == {} and titles(server) == [] and "Offload: 5" in summary(server)
    states = L.offload_states(S.StatusRead(S.OK, {"stalled_for_s": 1e9, "pending": None, "conflicts": {"files": 3}}),
                              {"offload_stalled_s": 10800.0})
    assert states["offload_stalled"].active is True and states["offload_conflict"].active is True
    assert L.offload_states(None, {"offload_stalled_s": 1.0}) == {}
