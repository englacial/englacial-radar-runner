"""The web service: the read-only status page (README.md).

It owns nothing. It reads the status files, the collection directories and
the sensor logs, and answers GET and HEAD requests; it writes one file, its
own status (web.json). It has no connection to the manager and sends nothing
to any other service, so a hang or a crash of it changes nothing else.

The service loop publishes the status, ends overdue requests and tries again
to listen on an address that could not be opened (an interface that is not
up yet). The requests are served by http.server threads (server.py).
"""
import threading

from ..common.service import Service
from .app import App
from .server import Server

RETRY_S = 30.0                  # an address that cannot be listened on is tried again this often
STUCK_FACTOR = 4.0              # a request this many deadlines old cannot be ended: restart the process


class Web(Service):
    """Web: the read-only status page of the radar (GET and HEAD only)."""
    name = "web"

    def __init__(self, config, *, app=None, **kw):
        super().__init__(config, **kw)
        self.cfg = cfg = config["web"]
        self.interval_s = cfg["loop_interval_s"]
        self.app = app if app is not None else App(config)
        self.servers = {}               # address -> Server
        self.problems = {}              # address -> why it is not listened on
        self._retry_at = 0.0

    def _listen(self):
        now = self._monotonic()
        if now < self._retry_at:
            return
        self._retry_at = now + RETRY_S
        for address in self.cfg["listen"][:8]:
            if address in self.servers:
                continue
            try:
                server = Server(address, self.cfg["port"], self.app, self.cfg["max_connections"],
                                self.cfg["request_timeout_s"])
            except (OSError, ValueError, OverflowError) as e:
                problem = f"{type(e).__name__}: {getattr(e, 'strerror', None) or e}"
                if self.problems.get(address) != problem:
                    self.log.warning("cannot listen on %s port %s: %s; trying again every %.0f s",
                                     address, self.cfg["port"], problem, RETRY_S)
                self.problems[address] = problem
                continue
            self.problems.pop(address, None)
            self.servers[address] = server
            threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.5},
                             name=f"web-{address}", daemon=True).start()
            self.log.info("listening on %s port %s", address, server.server_address[1])

    def tick(self):
        if not self.cfg["enabled"]:
            return {"state": "disabled", "detail": "web.enabled is false", "enabled": False}
        self._listen()
        serving, oldest, counters = 0, 0.0, {}
        for server in self.servers.values():
            n, age = server.end_overdue()
            serving, oldest = serving + n, max(oldest, age)
            for key, value in server.counters.items():
                counters[key] = counters.get(key, 0) + value
        if oldest > self.cfg["request_timeout_s"] * STUCK_FACTOR:
            raise RuntimeError(f"a request has been held for {oldest:.0f} s and cannot be ended")
        state = "listening" if self.servers and not self.problems else "partly" if self.servers else "not_listening"
        return {"state": state, "enabled": True,
                "detail": "; ".join(f"{a}: {p}" for a, p in sorted(self.problems.items())),
                "listening": {a: s.server_address[1] for a, s in sorted(self.servers.items())},
                "serving": serving, "max_connections": self.cfg["max_connections"],
                "counters": counters, "pages_built": dict(self.app.built)}

    def cleanup(self):
        for server in self.servers.values():
            server.shutdown()           # no new requests; the process exits without waiting for those under way
            server.server_close()
        self.publish({"state": "stopped", "enabled": self.cfg["enabled"]})
