"""The status page and status.json: what is shown from fresh, stale, missing and damaged status
files, where the warnings come from, escaping, and that no secret and no position gets out."""
import json

import pytest

from web_rig import BOOT_OLD, FRESH, HOSTILE, SECRETS, Rig, manager_status, telemetry_status
from radar_runner.web import gather

C1 = "b00007_s001_20261120T000000Z"
PAGES = ("/", "/api/status.json", "/collections", "/telemetry", f"/collections/{C1}")


@pytest.fixture
def rig(tmp_path):
    return Rig(tmp_path)


def status(rig):
    return json.loads(rig.page("/api/status.json"))


# ---------------------------------------------------------------- fresh files

def test_fresh_status_files_give_the_state_the_trigger_and_the_collection(rig):
    rig.fresh(manager=manager_status(state="running", trigger="button", run_wanted=True, run_wanted_for_s=42.0,
                                     radar={"active": True, "collection": C1, "recording": True, "chunks_closed": 2,
                                            "flags": [], "time_base": "pps"}))
    page = rig.page("/")
    assert f"Radar: running, triggered by button, collection {C1}" in page
    assert "No warnings" in page and "WARNINGS" not in page
    s = status(rig)
    assert {k: v["status"] for k, v in s["services"].items()} == dict({k: "ok" for k in FRESH}, preview="missing")
    radar = s["sections"]["Radar"]["rows"]
    assert radar["state"] == "running" and radar["triggered by"] == "button" and radar["time base"] == "pps"
    assert s["sections"]["Offload"]["rows"]["files waiting"] == "3 files, 3.0 MB"
    assert s["sections"]["Alerts"]["rows"]["queue"] == "2 waiting (at most 200)"
    assert s["sections"]["Time and GPS"]["rows"]["clock synchronised"] == "yes"
    assert s["sections"]["Time and GPS"]["rows"]["GPS fix"] == "3D"
    assert s["sections"]["System and disk"]["rows"]["data drive free"].startswith("912.3 GB / ")
    assert s["sections"]["Power and UPS"]["rows"]["capacitor"] == "5.16 V"
    assert s["sections"]["Previews"]["rows"] == {"state": "off (not running)"}
    assert s["warnings"] == [] and s["unit"] == "test-unit"


def test_the_page_and_status_json_carry_the_same_data(rig):
    rig.fresh()
    s = status(rig)
    page = rig.get("/")[1]              # the same cached copy
    for section in s["sections"].values():
        for label, value in section["rows"].items():
            for text in value if isinstance(value, list) else [value]:
                assert gather_text(text) in page, (label, text)


def gather_text(text):
    from html import escape
    return escape(str(text), quote=True)


# ---------------------------------------------------------------- stale, missing, damaged

def test_a_stale_file_shows_unknown_and_never_its_old_values(rig):
    rig.fresh()
    rig.write("manager", manager_status(state="oldstate", trigger="button",
                                        radar={"active": True, "collection": C1}), age=30.0)
    rig.write("telemetry", telemetry_status(), age=30.0)
    page = rig.page("/")
    assert "Radar: UNKNOWN" in page and "oldstate" not in page and C1 not in page
    s = status(rig)
    assert s["services"]["manager"]["status"] == "stale" and "30.0 s old" in s["services"]["manager"]["error"]
    for title in ("Radar", "Gates", "Amplifier", "Time and GPS", "System and disk"):
        assert s["sections"][title]["known"] is False
        assert list(s["sections"][title]["rows"]) == ["state"] and "unknown" in s["sections"][title]["rows"]["state"]
    assert "912.3" not in page and "31.5 °C" not in page            # telemetry's readings are gone with it
    assert {"source": "manager", "text": "status file stale: 30.0 s old, limit 5 s: its values are unknown"} in s["warnings"]


def test_a_file_from_another_boot_is_stale_whatever_its_age(rig):
    rig.fresh()
    rig.write("watcher", FRESH["watcher"](), age=0.1, boot_id=BOOT_OLD)
    s = status(rig)
    assert s["services"]["watcher"]["status"] == "stale" and "another boot" in s["services"]["watcher"]["error"]
    assert s["sections"]["Safety watcher"]["known"] is False


def test_a_wall_clock_step_does_not_make_fresh_files_stale(rig):
    rig.fresh()
    rig.clock.wall_s += 5 * 365 * 86400.0           # the GPS sets the clock: years forward, uptime unchanged
    s = json.loads(rig.get("/api/status.json")[1])
    assert all(v["status"] == "ok" for k, v in s["services"].items() if k != "preview")


def test_no_status_files_at_all_still_gives_every_page(rig):
    for path in PAGES[:4]:
        assert rig.get(path)[0] == 200
    s = status(rig)
    assert all(v["status"] == "missing" for v in s["services"].values())
    assert all(sec["known"] is False for sec in s["sections"].values())
    assert "Radar: UNKNOWN" in rig.get("/")[1]
    # Every missing file is a warning, except the preview's: that service is off by default.
    assert sorted(w["source"] for w in s["warnings"]) == sorted(FRESH)


@pytest.mark.parametrize("content", [b"", b"{", b'{"state": "oldstate", "uptime_s": 49', b"\xff\xfe\x00garbage", b"[1, 2]",
                                     b'"text"', b"null", b'{"state": "oldstate"}', b"{" * 5000])
def test_a_damaged_or_half_written_file_is_corrupt_not_a_traceback(rig, content):
    rig.fresh()
    (rig.run_dir / "manager.json").write_bytes(content)
    for path in ("/", "/api/status.json", "/collections", "/telemetry"):
        code, body = rig.get(path)
        assert code == 200 and "Traceback" not in body
    s = status(rig)
    assert s["services"]["manager"]["status"] == "corrupt"
    assert "Radar: UNKNOWN" in rig.get("/")[1] and "oldstate" not in rig.get("/")[1]


@pytest.mark.parametrize("name, data", [
    ("manager", {"state": ["a"], "gates": "x", "radar": [1], "fault": "text", "not_ready": "abc", "auto": 3,
                 "turn_on_check": {"last": "x"}, "retries": None, "overrides": []}),
    ("manager", {"gates": {"a": None, "b": 5, "c": {"ok": "yes"}}, "radar": {"active": True, "flags": {"x": 1}}}),
    ("telemetry", {"amp": 3, "sources": [1, 2], "clock": "x", "logging": None, "problems": {"a": 1}}),
    ("telemetry", {"amp": {"fresh": True, "temp_c": "hot"}, "sources": {"gps": 5, "pi": {"values": [1]}}}),
    ("watcher", {"ok": "maybe", "conditions": [1], "problems": "p", "radar": 7}),
    ("power", {"warnings": [1, 2], "mode_reasons": "x", "guard": 4, "capacitor_v": "5"}),
    ("alerts", {"queue": 5, "link": "up", "conditions": {"a": 1, "b": {"raised": True}}, "recent": {"x": 1},
                "errors": [1]}),
    ("offload", {"pending": 4, "conflicts": "many", "last_success": "x", "link": None, "current": [1]}),
])
def test_fields_of_an_unexpected_type_never_break_the_page(rig, name, data):
    rig.fresh(**{name: data})
    for path in ("/", "/api/status.json", "/telemetry"):
        code, body = rig.get(path)
        assert code == 200 and "Traceback" not in body and "internal error" not in body


# ---------------------------------------------------------------- warnings: what the services publish

def test_warnings_are_what_the_services_publish(rig):
    rig.fresh(
        manager=manager_status(state="fault", fault={"kind": "amp_unsafe", "reason": "pin not confirmed"},
                               not_ready=["watcher: tripped"], amp_enabled_while_idle="0.9 A",
                               gates={"sdr": {"ok": False, "reason": "not on USB 3"}},
                               radar={"active": True, "collection": C1, "flags": ["no_pps_time"]},
                               config_warnings=["local.yaml: unknown setting x: ignored"]),
        watcher={"ok": False, "tripped": True, "reason": "amplifier temperature 56.0 C", "problems": ["too hot"],
                 "warnings": ["temperature above the warning level"], "conditions": {}},
        telemetry=telemetry_status(problems=["ola: no data"], sources={
            "gps": {"health": "ok", "reason": "no position fix for 900 s", "values": {"mode": 1}},
            "ola": {"health": "stale", "reason": "no line for 12 s"}, "pi": {"health": "ok", "values": {}}}),
        power={"state": "normal", "mode": "passive", "mode_reasons": ["set by hand"], "power_present": True,
               "low_voltage": True, "warnings": {"ina219": "read errors"}},
        alerts={"running": True, "ntfy": {"configured": False, "problem": "no ntfy topic set"}, "queue": {"length": 0},
                "conditions": {"gps": {"raised": True, "title": "GPS: no fix (antenna or sky?)"},
                               "old": {"raised": False, "title": "not raised"}}},
        offload=dict(FRESH["offload"](), conflicts={"files": 2}, stalled_for_s=11000.0))
    texts = [f"{w['source']}: {w['text']}" for w in status(rig)["warnings"]]
    for wanted in ("manager: FAULT amp_unsafe: pin not confirmed", "manager: not ready: watcher: tripped",
                   "manager: gate sdr: not on USB 3", "manager: collection flag: no_pps_time",
                   "manager: AMPLIFIER ENABLED WITH NO RADAR RUNNING (0.9 A)",
                   "manager: config: local.yaml: unknown setting x: ignored",
                   "watcher: the radar may not run: amplifier temperature 56.0 C", "watcher: too hot",
                   "watcher: temperature above the warning level", "telemetry: telemetry: ola: no data",
                   "telemetry: ola stale: no line for 12 s", "telemetry: GPS ok: no position fix for 900 s",
                   "power: ina219: read errors", "power: mode: set by hand", "power: capacitor voltage low",
                   "alerts: condition: GPS: no fix (antenna or sky?)", "alerts: no ntfy topic set",
                   "offload: 2 files in conflict with the bucket (offloadctl list conflict)",
                   "offload: no progress for 3.1 h with files waiting and the bucket answering"):
        assert wanted in texts, wanted
    assert not any("not raised" in t for t in texts)
    page = rig.get("/")[1]
    assert f"WARNINGS ({len(texts)})" in page and "FAULT amp_unsafe: pin not confirmed" in page


def test_no_reading_is_judged_here(rig):
    """Values far outside any sensible range give no warning unless a service says so."""
    rig.fresh(telemetry=telemetry_status(amp={"fresh": True, "temp_c": 300.0, "current_a": 99.0, "voltage_v": 1.0}),
              power={"state": "normal", "mode": "armed", "power_present": True, "capacitor_v": 0.1, "warnings": {}})
    assert status(rig)["warnings"] == []


# ---------------------------------------------------------------- escaping

def test_hostile_text_in_status_files_is_escaped_everywhere(rig):
    h = HOSTILE
    rig.fresh(
        manager=manager_status(state=h, detail=h, trigger=h, last_end=h, not_ready=[h], sdr_state=h,
                               fault={"kind": h, "reason": h}, gates={h: {"ok": False, "reason": h, "note": h}},
                               radar={"active": True, "collection": h, "flags": [h], "time_base": h},
                               config_warnings=[h]),
        watcher={"ok": False, "reason": h, "problems": [h], "warnings": [h], "conditions": {h: {"state": h, "reason": h}}},
        telemetry=telemetry_status(problems=[h], sources={"gps": {"health": h, "reason": h, "values": {h: h}},
                                                          h: {"health": "ok", "reason": h, "values": {h: h}},
                                                          "pi": {"health": "ok", "values": {}}},
                                   logging={"location": h, "reason": h}),
        power={"state": h, "mode": h, "mode_reasons": [h], "warnings": {h: h}, "power_action": h},
        alerts={"ntfy": {"problem": h}, "queue": {"error": h}, "link": {"state": h, "last_result": h},
                "conditions": {h: {"raised": True, "title": h}}, "recent": [{"title": h, "result": h}], "errors": {h: h}},
        offload={"state": "error", "detail": h, "last_error": {"op": h, "outcome": h, "text": h},
                 "last_success": {"file": h, "time_utc": h}, "current": {"step": h, "file": h}, "record": {"error": h}})
    rig.write("preview", {"state": "error", "detail": h, "last": {"collection": h}})
    for path in ("/", "/telemetry", "/collections"):
        page = rig.page(path)
        assert "<script>alert" not in page and "<img src=x" not in page and "onerror=alert(1)>" not in page
    assert "&lt;script&gt;alert(&quot;x&quot;)&lt;/script&gt;" in rig.page("/")
    json.loads(rig.page("/api/status.json"))        # JSON stays JSON


# ---------------------------------------------------------------- secrets and positions

def test_no_value_of_the_secrets_file_is_in_any_answer(rig):
    rig.secrets = True
    leak = " ".join(SECRETS.values())
    rig.fresh(manager=manager_status(detail=leak, last_end=leak, not_ready=[leak]),
              alerts={"ntfy": {"problem": leak}, "link": {"last_result": f"POST {SECRETS['server']}/{SECRETS['topic']}"},
                      "recent": [{"title": leak}], "conditions": {"x": {"raised": True, "title": leak}}},
              offload={"state": "error", "detail": f"gs://{SECRETS['bucket']}/x: denied", "unit_path": leak,
                       "last_error": {"text": leak}, "last_success": {"file": leak}})
    rig.collection(C1, {"requested_config": leak, "flags": [leak]}, {f"note {SECRETS['bucket']}.txt": b"x"})
    for path in PAGES:
        body = rig.page(path)
        for name, value in SECRETS.items():
            assert value not in body, (path, name)
    assert "[hidden]" in rig.page("/") and "[hidden]" in rig.page(f"/collections/{C1}")


def test_the_page_shows_no_secrets_without_the_scrub_either(rig):
    """The fields the pages take from the real services' files carry no secret: the settings are never shown."""
    rig.secrets = True
    rig.fresh()
    cfg = rig.config()
    assert rig.app.secrets and all(len(s) >= 4 for s in rig.app.secrets)
    rig.app.secrets = []                    # the second line of defence switched off
    for path in PAGES[:4]:
        body = rig.page(path)
        for value in SECRETS.values():
            assert value not in body
    assert cfg["alerts"]["ntfy"]["topic"] == SECRETS["topic"]


def test_short_or_unset_secrets_are_not_scrubbed(rig):
    cfg = rig.config()
    cfg["alerts"]["ntfy"].update(topic="ab", token="-")
    from radar_runner.web.app import secret_values
    assert secret_values(cfg) == []


def test_positions_are_never_shown(rig):
    rig.fresh()
    for path in ("/", "/api/status.json", "/telemetry"):
        body = rig.page(path)
        for position in ("37.84184", "-122.290965", "378418248", "-1222909643"):
            assert position not in body, path


def test_long_texts_and_long_lists_are_cut(rig):
    rig.fresh(manager=manager_status(detail="d" * 100000, not_ready=["r%d" % i for i in range(5000)]))
    s = status(rig)
    assert len(s["sections"]["Radar"]["rows"]["detail"]) <= gather.MAX_TEXT + 3
    assert len(s["sections"]["Radar"]["rows"]["not ready"]) == gather.MAX_ITEMS
    assert len(rig.get("/")[1]) < 60000


def test_the_amplifier_pin_is_shutdown_active_or_unknown(rig):
    def pin(**manager):
        rig.fresh(manager=manager_status(**manager))
        rig.app._cache.clear()
        status = rig.app.status()
        return status["sections"]["Radar"]["rows"]["amplifier pin"], [w["text"] for w in status["warnings"]]
    assert pin(sdr_state="safe")[0] == "shutdown"
    value, warnings = pin(sdr_state="unknown", state="running", radar={"active": True, "collection": "x"})
    assert value == "active" and not any("amplifier pin" in w for w in warnings)
    value, warnings = pin(sdr_state="unknown")
    assert value == "unknown (may be active)" and any("not known to be shut down" in w for w in warnings)


def test_the_watchers_pin_row_is_shutdown_state_and_the_status_files_card_is_last(rig):
    def row(**pin):
        watcher = dict(FRESH["watcher"](), conditions={"pin": pin})
        rig.fresh(watcher=watcher)
        rig.app._cache.clear()
        return rig.app.status()["sections"]["Safety watcher"]["rows"]
    rows = row(state="ok", record_safe=True)
    assert rows["shutdown_state"] == "shutdown" and "pin" not in rows
    assert row(state="ok", record_safe=False)["shutdown_state"] == "not_shutdown"
    assert row(state="unknown", record_safe=False)["shutdown_state"] == "not_shutdown (watcher: unknown)"
    page = rig.page("/")
    assert page.rindex("<h2>") == page.index("<h2>Status files</h2>")


def test_every_page_carries_the_logo_inline_and_loads_nothing_for_it(rig):
    for path in ("/", "/collections", "/telemetry"):
        page = rig.page(path)
        assert page.count('<svg class="logo"') == 1 and "<image" not in page and "href=\"http" not in page


def test_the_logo_is_also_the_browser_tabs_icon(rig):
    assert '<link rel="icon" type="image/svg+xml" href="/favicon.svg">' in rig.page("/")
    status, kind, body = rig.app.respond("/favicon.svg")
    assert status == 200 and kind == "image/svg+xml" and body.startswith(b"<svg") and b"<script" not in body


def test_a_bucket_named_like_the_unit_does_not_hide_the_units_name(rig):
    """Seen 2026-12-02: bucket englacial-radar-2 on unit englacial-radar-2, title "[hidden]: status"."""
    from radar_runner.web import app as web_app
    cfg = rig.config()
    cfg["offload"]["gcs"]["bucket"] = "unit-name-7"
    cfg["alerts"]["ntfy"]["topic"] = "topic-SECRET-9f2c"
    assert web_app.secret_values(cfg, shown=("unit-name-7",)) == ["topic-SECRET-9f2c"]
    assert "unit-name-7" in web_app.secret_values(cfg)


def test_an_upload_under_way_is_not_a_warning(rig):
    """Seen 2026-12-02: "no progress for 86 s" during every upload of a large file."""
    rig.fresh(offload=dict(FRESH["offload"](), state="uploading", stalled_for_s=86.0))
    assert "no progress" not in rig.page("/")
