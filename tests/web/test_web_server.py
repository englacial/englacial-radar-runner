"""The HTTP server and the service around it: GET and HEAD only, the headers, a bounded number
of requests with a deadline, and the service as a process."""
import json
import os
import signal
import socket
import subprocess
import sys
import threading
import time

import pytest
import yaml

from web_rig import Rig, raw, request
from radar_runner.common import status as S
from radar_runner.common.sdnotify import Notifier
from radar_runner.web.service import Web

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
C1 = "b00007_s001_20261120T000000Z"


@pytest.fixture
def rig(tmp_path):
    r = Rig(tmp_path)
    r.fresh()
    yield r
    r.close()


def wait(condition, timeout=5.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if condition():
            return True
        time.sleep(0.02)
    return False


# ---------------------------------------------------------------- what is answered

def test_get_gives_the_pages_with_no_store_and_a_policy_that_loads_nothing(rig):
    rig.collection(C1)
    server = rig.serve()
    for path, kind in (("/", "text/html; charset=utf-8"), ("/collections", "text/html; charset=utf-8"),
                       ("/telemetry", "text/html; charset=utf-8"), (f"/collections/{C1}", "text/html; charset=utf-8"),
                       ("/api/status.json", "application/json; charset=utf-8")):
        code, headers, body = request(server, "GET", path)
        assert code == 200 and headers["content-type"] == kind and int(headers["content-length"]) == len(body)
        assert headers["cache-control"] == "no-store" and headers["x-content-type-options"] == "nosniff"
        assert "default-src 'none'" in headers["content-security-policy"]
        assert "script-src" not in headers["content-security-policy"] and headers["connection"] == "close"
    assert json.loads(request(server, "GET", "/api/status.json")[2])["unit"] == "test-unit"
    page = request(server, "GET", "/")[2].decode()
    assert "<script" not in page and "src=\"http" not in page and "href=\"http" not in page and "@import" not in page
    assert '<meta http-equiv="refresh" content="10">' in page


def test_head_gives_the_headers_without_the_body(rig):
    server = rig.serve()
    code, headers, body = request(server, "HEAD", "/")
    assert code == 200 and body == b"" and int(headers["content-length"]) > 1000


def test_not_found_and_errors_say_no_store_too(rig):
    server = rig.serve()
    code, headers, body = request(server, "GET", "/nothing")
    assert (code, body) == (404, b"not found\n") and headers["cache-control"] == "no-store"


@pytest.mark.parametrize("method", ["POST", "PUT", "DELETE", "PATCH", "OPTIONS", "TRACE", "CONNECT"])
def test_every_other_method_is_refused(rig, method):
    server = rig.serve()
    code, headers, body = request(server, method, "/", body=b"state=running" if method in ("POST", "PUT") else None)
    assert code == 405 and headers["allow"] == "GET, HEAD" and b"read only" in body
    assert headers["cache-control"] == "no-store"
    assert server.counters["refused_methods"] == 1 and server.counters["requests"] == 0


@pytest.mark.parametrize("data, code", [
    (b"BREW / HTTP/1.1\r\n\r\n", b"501"), (b"get / HTTP/1.1\r\n\r\n", b"501"), (b"GET\r\n\r\n", b"400"),
    (b"GET / HTTP/9.9\r\n\r\n", b"505"), (b"\x16\x03\x01\x02\x00\x01\x00\x01\xfc\x03\x03\r\n\r\n", b"400"),
    (b"GET /" + b"a" * 70000 + b" HTTP/1.1\r\n\r\n", b"414"), (b"GET /" + b"a" * 400 + b" HTTP/1.1\r\n\r\n", b"414"),
    (b"GET / HTTP/1.1\r\n" + b"X: y\r\n" * 200 + b"\r\n", b"431"),
])
def test_requests_that_are_not_http_get_a_short_refusal(rig, data, code):
    server = rig.serve()
    answer = raw(server, data)
    # (To a request line without a usable HTTP version, the answer is the bare text, as http.server sends it.)
    assert code + b" " in answer[:13] and b"Traceback" not in answer and len(answer) < 1000
    assert request(server, "GET", "/")[0] == 200            # and the server goes on


def test_a_request_body_is_never_read_and_one_connection_carries_one_request(rig):
    server = rig.serve()
    answer = raw(server, b"GET /api/status.json HTTP/1.1\r\nHost: x\r\nContent-Length: 1000000\r\n\r\n"
                         b"GET /collections HTTP/1.1\r\nHost: x\r\n\r\n")
    assert answer.startswith(b"HTTP/1.0 200") and answer.count(b"HTTP/1.0") == 1


def test_an_error_inside_the_application_is_a_plain_500_without_details(rig, monkeypatch):
    from radar_runner.web import gather
    monkeypatch.setattr(gather, "gather", lambda *a, **k: 1 / 0)
    server = rig.serve()
    code, headers, body = request(server, "GET", "/")
    assert code == 500 and body == b"internal error (see the journal)\n" and headers["cache-control"] == "no-store"


# ---------------------------------------------------------------- bounds

def test_only_so_many_requests_at_a_time_and_the_rest_are_closed_at_once(rig):
    server = rig.serve(max_connections=3, timeout_s=30.0)
    threads = threading.active_count()          # other tests' threads included
    idle = [socket.create_connection(("127.0.0.1", server.server_address[1])) for _ in range(3)]
    try:
        assert wait(lambda: server.end_overdue()[0] == 3)
        started = time.monotonic()
        assert raw(server, b"GET / HTTP/1.0\r\n\r\n") == b""        # closed, unanswered
        assert time.monotonic() - started < 1.0 and server.counters["refused_busy"] == 1
        assert threading.active_count() <= threads + 3       # one per request being served, none for the refused
        idle[0].close()
        assert wait(lambda: server.end_overdue()[0] == 2)
        assert request(server, "GET", "/")[0] == 200
    finally:
        for s in idle:
            s.close()


def test_a_client_that_sends_nothing_is_cut_off_at_the_deadline(rig):
    server = rig.serve(max_connections=2, timeout_s=0.5)
    quiet = socket.create_connection(("127.0.0.1", server.server_address[1]))
    slow = socket.create_connection(("127.0.0.1", server.server_address[1]))
    try:
        started = time.monotonic()
        while time.monotonic() - started < 3.0 and server.end_overdue()[0]:
            try:
                slow.sendall(b"G")              # a byte now and then: each read is in time, the request never is
            except OSError:
                pass
            time.sleep(0.1)
        assert server.end_overdue() == (0, 0.0) and time.monotonic() - started < 2.5
        assert server.counters["overdue"] >= 1
        assert request(server, "GET", "/")[0] == 200
    finally:
        quiet.close()
        slow.close()


def test_a_client_that_does_not_read_its_answer_is_cut_off_too(rig):
    rig.collection(C1, {"note": "x" * 200000})
    server = rig.serve(max_connections=1, timeout_s=0.5)
    stuck = socket.socket()
    stuck.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 2048)
    stuck.connect(("127.0.0.1", server.server_address[1]))
    try:
        stuck.sendall(f"GET /collections/{C1} HTTP/1.0\r\n\r\n".encode())
        time.sleep(1.0)
        started = time.monotonic()
        while time.monotonic() - started < 3.0 and server.end_overdue()[0]:
            time.sleep(0.05)
        assert server.end_overdue()[0] == 0
        assert request(server, "GET", "/")[0] == 200
    finally:
        stuck.close()


def test_fifty_clients_at_once_are_all_answered_or_closed_and_none_is_left(rig):
    server = rig.serve(max_connections=4, timeout_s=5.0)
    results = []

    def client():
        try:
            results.append(request(server, "GET", "/")[0])
        except (OSError, Exception):
            results.append(None)
    threads = [threading.Thread(target=client) for _ in range(50)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(10.0)
    assert len(results) == 50 and results.count(200) >= 4 and set(results) <= {200, None}
    assert results.count(None) == server.counters["refused_busy"]
    assert wait(lambda: server.end_overdue()[0] == 0)
    assert rig.app.built["status"] <= 3             # one copy served to all of them


# ---------------------------------------------------------------- the service

def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def service(rig, **web):
    cfg = rig.config()
    cfg["web"].update(web)
    return Web(cfg, app=rig.app, notifier=Notifier({}), status=S.StatusWriter(str(rig.run_dir / "web.json")))


def test_the_service_listens_and_publishes_its_status(rig):
    web = service(rig)
    try:
        data = web.tick()
        assert data["state"] == "listening" and data["enabled"] is True and list(data["listening"]) == ["127.0.0.1"]
        assert request(web.servers["127.0.0.1"], "GET", "/")[0] == 200
        assert wait(lambda: web.tick()["serving"] == 0)     # the answer is out a moment before its thread is done
        data = web.tick()
        assert data["counters"]["requests"] == 1 and data["pages_built"] == {"status": 1}
    finally:
        web.cleanup()
    assert json.loads((rig.run_dir / "web.json").read_text())["state"] == "stopped"


def test_disabled_it_listens_nowhere(rig):
    web = service(rig, enabled=False)
    assert web.tick() == {"state": "disabled", "detail": "web.enabled is false", "enabled": False}
    assert web.servers == {}


def test_an_address_that_cannot_be_used_is_reported_and_tried_again_and_the_others_serve(rig):
    taken = socket.socket()
    taken.bind(("127.0.0.1", 0))
    taken.listen(1)
    port = taken.getsockname()[1]
    web = service(rig, listen=["127.0.0.1", "203.0.113.7", "not an address"], port=port)
    try:
        data = web.tick()
        assert data["state"] == "not_listening" and data["listening"] == {}
        assert "127.0.0.1: " in data["detail"] and "203.0.113.7: " in data["detail"]
        taken.close()
        web._retry_at = 0.0
        data = web.tick()
        assert data["state"] == "partly" and list(data["listening"]) == ["127.0.0.1"]
        assert "127.0.0.1: " not in data["detail"] and "203.0.113.7: " in data["detail"]
        assert request(web.servers["127.0.0.1"], "GET", "/")[0] == 200
    finally:
        taken.close()
        web.cleanup()


def test_ipv4_and_ipv6_addresses_each_get_their_own_socket_on_the_same_port(rig):
    try:
        with socket.socket(socket.AF_INET6) as probe:
            probe.bind(("::1", 0))
    except OSError:
        pytest.skip("no IPv6 on this host")
    port = free_port()
    web = service(rig, listen=["127.0.0.1", "::1"], port=port)
    try:
        data = web.tick()
        assert data["state"] == "listening" and data["listening"] == {"127.0.0.1": port, "::1": port}
        for family, host in ((socket.AF_INET, "127.0.0.1"), (socket.AF_INET6, "::1")):
            with socket.socket(family) as s:
                s.settimeout(5.0)
                s.connect((host, port))
                s.sendall(b"GET /api/status.json HTTP/1.0\r\n\r\n")
                assert s.recv(100).startswith(b"HTTP/1.0 200")
    finally:
        web.cleanup()


def test_a_request_that_cannot_be_ended_makes_the_service_fail_its_round(rig):
    web = service(rig, request_timeout_s=1.0)
    try:
        web.tick()
        server = web.servers["127.0.0.1"]
        with server._lock:
            server._active[socket.socket()] = time.monotonic() - 10.0      # held far beyond the deadline
        with pytest.raises(RuntimeError, match="cannot be ended"):
            web.tick()
    finally:
        web.cleanup()


def test_the_service_never_writes_outside_its_status_file(rig):
    rig.collection(C1, files={"rx_samps.bin.0": b"x"})
    rig.sensor_log("pi", ["soc_temp_c"], [(4990.0, [50.0])])

    def tree():
        out = {}
        for root in (rig.data, rig.run_dir):
            for directory, dirs, names in os.walk(root):
                for name in dirs + names:
                    st = os.lstat(os.path.join(directory, name))
                    out[os.path.join(directory, name)] = (st.st_mode, st.st_size, st.st_mtime_ns)
        return out
    before = tree()
    for path in ("/", "/collections", f"/collections/{C1}", "/telemetry", "/api/status.json", "/x"):
        rig.get(path)
    assert tree() == before


# ---------------------------------------------------------------- as a process

def test_the_process_serves_the_page_publishes_its_status_and_stops_at_once_on_sigterm(tmp_path):
    rig = Rig(tmp_path)
    rig.collection(C1)
    port = free_port()
    local = tmp_path / "local.yaml"
    local.write_text(yaml.safe_dump({
        "paths": {"run_dir": str(rig.run_dir), "state_dir": str(tmp_path / "state"),
                  "power_status_file": str(rig.run_dir / "power.json")},
        "web": {"listen": ["127.0.0.1"], "port": port, "data_root": str(rig.data), "data_mount": "-"}}))
    secrets = tmp_path / "secrets.yaml"
    secrets.write_text(yaml.safe_dump({"alerts": {"ntfy": {"topic": "topic-SECRET-9f2c"}}}))
    secrets.chmod(0o600)
    (rig.run_dir / "manager.json").write_text(json.dumps({
        "state": "ready", "detail": "topic-SECRET-9f2c", "uptime_s": S.boottime_s(), "boot_id": S.current_boot_id()}))
    proc = subprocess.Popen([sys.executable, "-B", "-u", "-m", "radar_runner.web", "--local-config", str(local),
                             "--secrets", str(secrets)], cwd=REPO, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                            text=True)
    path = S.status_path("web", str(rig.run_dir))
    try:
        assert wait(lambda: S.read_status(path, 5.0).ok and S.read_status(path, 5.0).data["state"] == "listening", 30.0)
        server = type("Address", (), {"server_address": ("127.0.0.1", port)})
        code, headers, body = request(server, "GET", "/")
        assert code == 200 and b"Radar: ready" in body and b"SECRET" not in body and b"[hidden]" in body
        assert request(server, "GET", f"/collections/{C1}")[0] == 200
        assert request(server, "POST", "/")[0] == 405
        hung = socket.create_connection(("127.0.0.1", port))        # a request under way does not hold up the stop
        hung.sendall(b"GET / HT")
        started = time.monotonic()
        proc.send_signal(signal.SIGTERM)
        assert proc.wait(timeout=10) == 0
        assert time.monotonic() - started < 5.0         # the unit's TimeoutStopSec
        hung.close()
    finally:
        proc.kill()
        output = proc.communicate()[0]
    assert S.read_status(path, 1e9).data["state"] == "stopped"
    assert "Traceback" not in output and "SECRET" not in output
    with pytest.raises(OSError):
        socket.create_connection(("127.0.0.1", port), timeout=1.0)


def test_the_unit_file_runs_it_unprivileged_read_only_and_last_in_line():
    text = open(os.path.join(REPO, "systemd", "radar-web.service")).read()
    lines = [line for line in text.splitlines() if line and not line.startswith("#")]
    for wanted in ("User=englacial", "Restart=always", "Nice=19", "IOSchedulingClass=idle", "ProtectSystem=strict",
                   "ProtectHome=read-only", "ReadWritePaths=-/run/radar-runner/user", "NoNewPrivileges=yes",
                   "ExecStart=/home/englacial/englacial-radar-runner/.venv/bin/python -B -u -m radar_runner.web",
                   "WantedBy=multi-user.target", "TimeoutStopSec=5", "CPUQuota=50%"):
        assert wanted in lines, wanted
    # Nothing is pulled in by it, nothing is tied to it, and it can write nowhere on the data drive.
    assert not any(line.split("=")[0] in ("Requires", "Wants", "BindsTo", "PartOf", "Before", "RequiredBy", "OnFailure")
                   for line in lines)
    assert [line for line in lines if line.startswith("ReadWritePaths=")] == ["ReadWritePaths=-/run/radar-runner/user"]
