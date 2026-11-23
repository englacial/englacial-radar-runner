"""A test rig for the web service: status files, a data tree and a simulated clock, all in a
temporary directory, and a server on a free port of 127.0.0.1. Nothing here touches the
installed services, the real status files, the data drive or the network."""
import copy
import http.client
import json
import os
import socket
import threading

from radar_runner.common import config as C
from radar_runner.common import status as S
from radar_runner.web.app import App
from radar_runner.web.server import Server

BOOT_OLD, BOOT_NOW = "11111111-aaaa-4aaa-8aaa-000000000001", "22222222-bbbb-4bbb-8bbb-000000000002"
UNIT = "test-unit"
HOSTILE = '<script>alert("x")</script><img src=x onerror=alert(1)>&\'"'
SECRETS = {"server": "https://ntfy.example.test", "topic": "topic-SECRET-9f2c", "token": "tk_SECRET_token_77",
           "bucket": "bucket-SECRET-name", "credentials_file": "/etc/radar-runner/key-SECRET.json"}


class Clock:
    def __init__(self, uptime=5000.0, wall=1795120000.0):
        self.up, self.wall_s = uptime, wall

    def uptime(self):
        return self.up

    def wall(self):
        return self.wall_s

    def advance(self, seconds):
        self.up += seconds
        self.wall_s += seconds


def manager_status(**changes):
    data = {"state": "ready", "detail": "", "trigger": None, "run_wanted": False, "not_ready": [], "fault": None,
            "last_fault": None, "last_end": "stopped (manual: stop by command)",
            "gates": {"telemetry": {"ok": True, "reason": ""}, "data": {"ok": True, "reason": "", "note": "900 GB free"}},
            "radar": {"active": False}, "auto": {"enabled": False}, "sdr_state": "safe", "overrides": {},
            "turn_on_check": {"last": {"passed": True, "text": "passed", "collection": "b00001_s001_x"}}}
    data.update(changes)
    return data


def telemetry_status(**changes):
    data = {"state": "ok", "problems": [],
            "amp": {"fresh": True, "reason": "", "age_s": 0.2, "temp_c": 31.5, "current_a": 0.17, "voltage_v": 27.9,
                    "case_temp_c": 20.1},
            "sources": {
                "pi": {"health": "ok", "reason": "", "age_s": 0.5,
                       "values": {"soc_temp_c": 50.5, "load1": 0.5, "mem_avail_mb": 14000, "sd_free_gb": 96.1,
                                  "nvme_free_gb": 912.3, "clock_synced": 1}},
                "gps": {"health": "ok", "reason": "", "age_s": 0.3,
                        "values": {"mode": 3, "lat": 37.84184, "lon": -122.290965, "speed_mps": 0.03,
                                   "sats_used": 11, "eph_m": 2.2, "gps_time": "2026-11-20T00:00:00.000Z"}},
                "ola": {"health": "ok", "reason": "", "age_s": 0.0,
                        "values": {"amp_temp_c": 31.5, "gps_Lat": 378418248, "gps_Long": -1222909643}}},
            "clock": {"steps": 0, "synced": 1}, "logging": {"location": "primary", "reason": "", "rows_dropped": 0}}
    data.update(changes)
    return data


FRESH = {
    "manager": manager_status,
    "telemetry": telemetry_status,
    "watcher": lambda: {"ok": True, "tripped": False, "reason": "", "problems": [], "warnings": [],
                        "conditions": {"amp_temp": {"state": "ok", "value": 31.5}}, "radar": {"running": False}},
    "power": lambda: {"state": "normal", "mode": "armed", "mode_reasons": [], "power_present": True,
                      "capacitor_v": 5.16, "current_a": 0.05, "low_voltage": False, "warnings": {}},
    "alerts": lambda: {"running": True, "ntfy": {"configured": True, "problem": ""},
                       "link": {"state": "idle", "last_result": "accepted (200)", "last_attempt_uptime_s": 4000.0},
                       "queue": {"length": 2, "max": 200, "dropped": 0, "error": ""}, "conditions": {}, "recent": []},
    "offload": lambda: {"state": "idle", "detail": "", "enabled": True, "pending": {"files": 3, "bytes": 3000000},
                        "waiting": {"files": 1, "bytes": 10}, "offloaded": {"files": 40, "bytes": 5000000000},
                        "conflicts": {"files": 0, "bytes": 0, "names": []},
                        "changed_after_offload": {"files": 0, "bytes": 0, "names": []},
                        "last_success": {"file": "collections/x/rx_samps.bin.0", "bytes": 5000, "uptime_s": 4900.0,
                                         "time_utc": "2026-11-20T00:00:00Z"}, "last_error": None,
                        "link": {"up": True}, "stalled_for_s": None, "record": {"error": ""}},
}


class Rig:
    def __init__(self, tmp_path, **web):
        self.tmp = tmp_path
        self.run_dir, self.data = tmp_path / "run", tmp_path / "data"
        for d in (self.run_dir, self.data / "collections", self.data / "telemetry"):
            d.mkdir(parents=True, exist_ok=True)
        self.clock = Clock()
        self.web = web
        self.secrets = False
        self._app = None
        self.servers = []

    def config(self):
        cfg = copy.deepcopy(C.DEFAULTS)
        cfg["paths"].update(run_dir=str(self.run_dir), state_dir=str(self.tmp / "state"),
                            power_status_file=str(self.run_dir / "power.json"))
        cfg["telemetry"]["fallback_dir"] = str(self.tmp / "fallback")
        cfg["web"].update(data_root=str(self.data), data_mount="-", listen=["127.0.0.1"], port=0)
        cfg["web"].update(self.web)
        if self.secrets:
            cfg["alerts"]["ntfy"].update(server=SECRETS["server"], topic=SECRETS["topic"], token=SECRETS["token"])
            cfg["offload"]["gcs"].update(bucket=SECRETS["bucket"], credentials_file=SECRETS["credentials_file"])
        return cfg

    # ---- status files

    def write(self, name, data, age=0.1, boot_id=BOOT_NOW):
        """A status file as its service writes it, `age` seconds ago."""
        path = self.run_dir / f"{name}.json"
        writer = S.StatusWriter(str(path), wall=lambda: self.clock.wall() - age,
                                uptime=lambda: self.clock.uptime() - age, boot_id=boot_id)
        assert writer.write(data) == ""
        return path

    def fresh(self, **changes):
        """Every service's status file, fresh; `name={...}` replaces the content of one."""
        for name, make in FRESH.items():
            self.write(name, changes.get(name, make()))

    # ---- data

    def collection(self, name, meta=None, files=None, raw_meta=None):
        d = self.data / "collections" / name
        d.mkdir(parents=True, exist_ok=True)
        if raw_meta is not None:
            (d / "collection.json").write_bytes(raw_meta)
        elif meta is not False:
            body = {"name": name, "boot_id": BOOT_OLD, "trigger": "button", "flags": [],
                    "created": {"time_utc": "2026-11-20T00:00:00Z", "uptime_s": 100.0},
                    "recording_started": {"time_utc": "2026-11-20T00:00:20Z", "uptime_s": 120.0},
                    "end": {"how": "stopped", "reason": "stop by command", "uptime_s": 720.0},
                    "timing": {"time_base": "host"}}
            body.update(meta or {})
            (d / "collection.json").write_text(json.dumps(body))
        for rel, content in (files or {}).items():
            (d / rel).parent.mkdir(parents=True, exist_ok=True)
            (d / rel).write_bytes(content)
        return d

    def sensor_log(self, source, header, rows, boot=7, boot_id=BOOT_NOW, seq=1, end=b""):
        """A sensor log of `rows` [(uptime_s, [field, ...])]; `end` is appended as it is (a torn line)."""
        d = self.data / "telemetry" / f"b{boot:05d}"
        d.mkdir(parents=True, exist_ok=True)
        (d / ".boot_id").write_text(boot_id + "\n")
        path = d / f"{source}_b{boot:05d}_{seq:05d}_20261120.csv"
        lines = [",".join(["time_utc", "uptime_s"] + header)]
        lines += [",".join(["2026-11-20T00:00:00.000Z", "%.3f" % t] + [str(v) for v in values]) for t, values in rows]
        path.write_bytes(("\n".join(lines) + "\n").encode() + end)
        return path

    # ---- the application and the server

    @property
    def app(self):
        if self._app is None:
            self._app = App(self.config(), wall=self.clock.wall, uptime=self.clock.uptime, boot_id=BOOT_NOW,
                            hostname=UNIT, monotonic=self.clock.uptime)
        return self._app

    def get(self, path):
        """(status, text) straight from the application."""
        status, kind, body = self.app.respond(path)
        return status, body.decode() if not kind.startswith("image/png") else body

    def page(self, path):
        self.app._cache.clear()         # not a copy from before the test changed the files
        status, body = self.get(path)
        assert status == 200, (path, status, body[:300])
        return body

    def serve(self, max_connections=4, timeout_s=5.0, app=None):
        server = Server("127.0.0.1", 0, app or self.app, max_connections, timeout_s)
        threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()
        self.servers.append(server)
        return server

    def close(self):
        for server in self.servers:
            server.shutdown()
            server.server_close()


def request(server, method, path, body=None, timeout=5.0):
    """(status, headers as a dict, body bytes) of one real HTTP request."""
    conn = http.client.HTTPConnection("127.0.0.1", server.server_address[1], timeout=timeout)
    try:
        conn.request(method, path, body=body)
        answer = conn.getresponse()
        return answer.status, {k.lower(): v for k, v in answer.getheaders()}, answer.read()
    finally:
        conn.close()


def raw(server, data, timeout=5.0):
    """Send bytes, return everything the server answers until it closes the connection."""
    with socket.create_connection(("127.0.0.1", server.server_address[1]), timeout=timeout) as s:
        s.sendall(data)
        out = b""
        while True:
            try:
                block = s.recv(65536)
            except (socket.timeout, ConnectionError):
                break
            if not block:
                break
            out += block
        return out
