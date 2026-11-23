"""PPS time for the radar's records (stage 8): the config key, the radar's "[PPS]" lines, the
collection's metadata and flags, and the event behind the alert.

The radar is the stand-in (fake_orca/sdr/build/radar.py), which prints the lines of
docs/orca-proposals/0004 as its control file says. No test here touches the SDR.
"""
import os
import time

import pytest
import yaml

from radar_runner.alerts import logic as alerts
from radar_runner.manager import limits, timing, turnon
from radar_runner.manager.runner import Runner

from test_manager_limits import LIMITS, good
from test_manager_runner import REQUEST, Telemetry, run_and_stop, stdout_text
from test_manager_service import Running


@pytest.fixture
def pps(env):
    env.config["manager"]["pps"]["enabled"] = True
    return env


@pytest.fixture
def runner(env, events):
    r = Runner(env.config, events, amp_telemetry=Telemetry())
    yield r
    r.shutdown(10.0)


def radar_config(env):
    with open(os.path.join(env.collection_dir(), "config.yaml")) as f:
        return yaml.safe_load(f)


# ------------------------------------------------------------------ the radar's lines

def lines(*text, requested=True, synced=True):
    t = timing.new(requested, synced)
    for line in text:
        timing.parse(t, line)
    return t, timing.settle(t)


def test_a_time_set_at_a_pps_edge():
    t, flags = lines("[PPS] time_base=pps epoch_utc=1795353601 host_minus_device=+0.012345",
                     "[PPS] first_chirp_device_time=3.250000123")
    assert flags == []
    assert t["time_base"] == "pps" and t["epoch_utc"] == 1795353601 and type(t["epoch_utc"]) is int
    assert t["host_minus_device_s"] == pytest.approx(0.012345) and t["reason"] == ""
    assert t["first_chirp_device_time_s"] == pytest.approx(3.250000123)


@pytest.mark.parametrize("reason", ["no PPS edge within 2.5 s", "device time does not agree with the host clock",
                                    "host clock is not within 0.25 s of the PPS"])
def test_a_radar_that_could_not_use_the_pps_runs_on_host_time_and_says_why(reason):
    t, flags = lines(f"[PPS] not used: {reason}", "[PPS] time_base=host epoch_utc=1795353600.123456",
                     "[PPS] first_chirp_device_time=2.000000000")
    assert flags == ["no_pps_time"]
    assert t["time_base"] == "host" and t["reason"] == reason
    assert t["epoch_utc"] == pytest.approx(1795353600.123456) and t["host_minus_device_s"] is None


def test_an_orca_without_the_patch_prints_nothing_and_the_time_base_is_host():
    t, flags = lines()
    assert flags == ["no_pps_time"] and t["time_base"] == "host" and t["epoch_utc"] is None
    assert "0004" in t["reason"]
    t, flags = lines(requested=False)
    assert flags == ["no_pps_time"] and "manager.pps.enabled is false" in t["reason"]


@pytest.mark.parametrize("synced, flags", [(True, []), (False, ["clock_unsynchronised"]), (None, [])])
def test_an_unsynchronised_clock_is_flagged_whatever_the_time_base(synced, flags):
    locked = "[PPS] time_base=pps epoch_utc=1795353601 host_minus_device=-0.004000"
    t, found = lines(locked, synced=synced)
    assert found == flags and t["clock_synced"] is synced
    assert lines(synced=synced)[1] == ["no_pps_time"] + flags


def test_the_drift_of_the_sdr_clock_against_the_pps_is_taken_from_the_last_report():
    t, _ = lines("[PPS] time_base=pps epoch_utc=1795353601 host_minus_device=+0.01",
                 "[PPS] last_pps_device_time=300.000300000", "[PPS] last_pps_device_time=599.999400000")
    assert t["pps_reports"] == 2
    assert t["last_pps"] == {"device_time_s": 599.9994, "drift_s": pytest.approx(-0.0006), "drift_ppm": -1.0}


@pytest.mark.parametrize("line", [
    "[PPS] time_base=pps epoch_utc=1795353601.5 host_minus_device=+0.01",   # not a whole second
    "[PPS] time_base=pps epoch_utc=nan host_minus_device=+0.01",
    "[PPS] time_base=pps epoch_utc=1795353601",
    "[PPS] time_base=gps epoch_utc=1795353601 host_minus_device=+0.01",
    "[PPS] something a later ORCA may print",
    "[PPS] last_pps_device_time=soon",
])
def test_lines_that_are_not_understood_change_nothing(line):
    t, flags = lines(line)
    assert flags == ["no_pps_time"] and t["time_base"] == "host" and t["last_pps"] is None


# ------------------------------------------------------------------ the config

def test_the_key_is_the_managers_whatever_the_requested_config_says():
    config = good()
    assert limits.PPS_KEY not in limits.derive(config, "out", 1000)["DEVICE"]
    assert limits.derive(config, "out", 1000, pps_time=True)["DEVICE"][limits.PPS_KEY] is True
    config["DEVICE"][limits.PPS_KEY] = True
    assert limits.PPS_KEY not in limits.derive(config, "out", 1000)["DEVICE"]
    assert limits.PPS_KEY in config["DEVICE"]                      # the requested config is not touched


def test_limits_accept_the_key_as_true_or_false_only_and_still_refuse_gpsdo():
    config = good()
    assert limits.check(config, LIMITS) == []
    for value in (True, False, "true"):
        config["DEVICE"][limits.PPS_KEY] = value
        assert limits.check(config, LIMITS) == []
    config["DEVICE"][limits.PPS_KEY] = "maybe"                      # yaml-cpp would throw: the radar would not start
    assert limits.check(config, LIMITS) == ["DEVICE.pps_time is not true or false"]
    config["DEVICE"][limits.PPS_KEY] = True
    config["DEVICE"]["clk_ref"] = "gpsdo"
    assert limits.check(config, LIMITS) == [
        "DEVICE.clk_ref is gpsdo, must be one of internal, external (gpsdo makes ORCA open and reconfigure the "
        "GPS receiver)"]


def test_the_low_power_run_of_the_turn_on_check_does_not_wait_for_a_pps():
    derived = limits.derive(good(), "out", 1000, pps_time=True)
    low, _ = turnon.low_power_config(derived, 30.0, 1000, "out/turn_on_check")
    assert limits.PPS_KEY not in low["DEVICE"] and derived["DEVICE"][limits.PPS_KEY] is True
    assert turnon.LEFT_OUT <= turnon.differences(derived, low) <= turnon.CHANGED | turnon.LEFT_OUT


# ------------------------------------------------------------------ a collection

def test_by_default_the_key_is_not_written_and_the_collection_is_flagged(env, events, runner):
    info = run_and_stop(env, events, runner, record_s=0.1)
    assert info["failure"] == ""
    assert limits.PPS_KEY not in radar_config(env)["DEVICE"]
    meta = env.metadata()
    assert meta["flags"] == ["no_pps_time"]
    assert meta["timing"]["time_base"] == "host" and meta["timing"]["requested"] is False
    assert meta["timing"]["epoch_utc"] is None and meta["timing"]["clock_synced"] is True
    assert "[PPS]" not in stdout_text(env.collection_dir())


def test_pps_seen_the_collection_records_the_time_base_and_the_offset(pps, events, runner):
    info = run_and_stop(pps, events, runner, record_s=0.6, pps_offset_s=-0.0321)
    assert info["failure"] == ""
    assert radar_config(pps)["DEVICE"][limits.PPS_KEY] is True
    started = events.wait("started")
    assert started["collection"] == pps.collections()[-1] and started["timing"]["time_base"] == "pps"
    meta = pps.metadata()
    t = meta["timing"]
    assert meta["flags"] == []
    assert t["time_base"] == "pps" and t["requested"] is True and t["clock_synced"] is True
    assert t["host_minus_device_s"] == pytest.approx(-0.0321)
    assert abs(t["epoch_utc"] - time.time()) < 60 and t["first_chirp_device_time_s"] is not None
    # Reported at every change of data file and at the exit: the last one is in the metadata.
    assert t["pps_reports"] >= 2 and t["last_pps"]["device_time_s"] >= 0
    assert "[PPS] time_base=pps" in stdout_text(pps.collection_dir())      # the reader's source is the log


@pytest.mark.parametrize("behaviour, reason", [
    ("absent", "no PPS edge within 2.5 s"),
    ("verify_failed", "device time does not agree with the host clock"),
    ("clock_off", "host clock is not within 0.25 s of the PPS"),
])
def test_without_a_usable_pps_the_radar_still_runs_and_the_collection_is_flagged(pps, events, runner, behaviour,
                                                                                  reason):
    info = run_and_stop(pps, events, runner, record_s=0.1, pps=behaviour)
    assert info["failure"] == "" and info["started"]
    meta = pps.metadata()
    assert meta["flags"] == ["no_pps_time"] and meta["end"]["how"] == "stopped"
    t = meta["timing"]
    assert t["time_base"] == "host" and t["reason"] == reason and t["host_minus_device_s"] is None
    assert abs(t["epoch_utc"] - time.time()) < 60 and t["last_pps"] is None


def test_an_orca_without_the_patch_is_unaffected_by_the_key(pps, events, runner):
    info = run_and_stop(pps, events, runner, record_s=0.1, pps="old")
    assert info["failure"] == ""
    assert radar_config(pps)["DEVICE"][limits.PPS_KEY] is True
    meta = pps.metadata()
    assert meta["flags"] == ["no_pps_time"]
    assert meta["timing"]["time_base"] == "host" and "0004" in meta["timing"]["reason"]
    assert meta["timing"]["epoch_utc"] is None


def test_a_clock_that_is_not_synchronised_at_the_start_is_recorded_and_flagged(pps, events):
    answers = [False]
    r = Runner(pps.config, events, amp_telemetry=Telemetry(), clock=lambda: answers[0])
    try:
        run_and_stop(pps, events, r, record_s=0.1)
        meta = pps.metadata()
        assert meta["flags"] == ["clock_unsynchronised"]           # the PPS was used: the second may be wrong
        assert meta["timing"]["time_base"] == "pps" and meta["timing"]["clock_synced"] is False
    finally:
        r.shutdown(10.0)


def test_a_clock_state_that_cannot_be_read_is_unknown_and_stops_nothing(pps, events):
    def broken():
        raise OSError("no adjtimex")
    r = Runner(pps.config, events, amp_telemetry=Telemetry(), clock=broken)
    try:
        info = run_and_stop(pps, events, r, record_s=0.1)
        assert info["failure"] == "" and pps.metadata()["timing"]["clock_synced"] is None
        assert pps.metadata()["flags"] == []
    finally:
        r.shutdown(10.0)


def test_a_radar_that_fails_before_its_start_line_has_no_time_base(pps, events, runner):
    pps.behave(radar="fail_start")
    runner.start(REQUEST)
    info = events.wait("ended")
    assert info["failure"] and "started" not in events.names()
    meta = pps.metadata()
    assert meta["timing"]["time_base"] is None and "no_pps_time" not in meta["flags"]


def test_status_shows_the_time_base_while_recording(pps, events, runner):
    runner.start(REQUEST)
    events.wait("started")
    assert runner.snapshot()["time_base"] == "pps"
    runner.stop("test stop")
    events.wait("ended")


# ------------------------------------------------------------------ the event and the alert

def test_a_missing_pps_is_one_event_not_one_per_collection_and_its_return_is_another(pps):
    pps.behave(pps="absent")
    mgr = Running(pps).start()
    try:
        mgr.wait_state("ready")
        mgr.cycle()
        mgr.cycle()
        found = mgr.events("no_pps")
        assert len(found) == 1 and found[0]["reason"] == "no PPS edge within 2.5 s"
        assert found[0]["collection"] == pps.collections()[0] and found[0]["clock_synced"] is True
        assert mgr.events("pps_back") == []
        pps.behave(pps="locked")
        mgr.cycle()
        mgr.cycle()
        assert len(mgr.events("no_pps")) == 1
        back = mgr.events("pps_back")
        assert len(back) == 1 and back[0]["collection"] == pps.collections()[2]
        pps.behave(pps="absent")
        mgr.cycle()
        assert len(mgr.events("no_pps")) == 2
        assert [m["flags"] for m in map(pps.metadata, range(5))] == [["no_pps_time"]] * 2 + [[]] * 2 + [["no_pps_time"]]
    finally:
        mgr.stop()


def test_no_event_when_pps_time_is_not_asked_for_or_is_there(env):
    mgr = Running(env).start()
    try:
        mgr.wait_state("ready")
        mgr.cycle()
        env.config["manager"]["pps"]["enabled"] = True      # read by the runner at each start
        mgr.cycle()
        assert mgr.events("no_pps") == [] and mgr.events("pps_back") == []
        assert [m["flags"] for m in map(env.metadata, range(2))] == [["no_pps_time"], []]
    finally:
        mgr.stop()


def test_the_alert_for_no_pps_is_a_warning_and_the_return_clears_it():
    event = {"event": "no_pps", "collection": "b00005_s002_20261122T021100Z", "reason": "no PPS edge within 2.5 s",
             "clock_synced": True}
    alert = alerts.manager_alert(event)
    assert alert.key == "manager.no_pps" and alert.priority == alerts.DEFAULT == alerts.SEVERITY["warning"]
    assert "no PPS edge within 2.5 s" in alert.message and "REF port" in alert.message
    assert "not synchronised" not in alert.message
    assert "not synchronised" in alerts.manager_alert(dict(event, clock_synced=False)).message
    assert alerts.scrub(alert.message) == alert.message         # nothing in it looks like a position
    back = alerts.manager_alert({"event": "pps_back", "collection": "b00005_s004_20261122T022930Z"})
    assert back.priority == alerts.LOW and back.clears == alert.key
    # The storm limit holds for it as for every kind, should the manager be restarted over and over.
    limiter = alerts.Limiter(burst=3, window_s=3600.0, max_per_hour=30)
    assert [limiter.admit(10.0 * i, alerts.manager_alert(event)) for i in range(5)] == [True] * 3 + [False] * 2
