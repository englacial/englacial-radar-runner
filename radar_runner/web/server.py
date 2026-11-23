"""The HTTP server: GET and HEAD only, a bounded number of requests at one time, each with a deadline.

Python's http.server with these changes:

  * a request is taken only while fewer than `max_connections` are being
    served; one more is closed at once, unanswered (and counted);
  * every connection carries one request and is then closed (HTTP/1.0);
  * each read and write on a connection times out after `timeout_s`, and
    `end_overdue`, called by the service loop, shuts down any connection older
    than `timeout_s`, so a client that sends or reads a byte now and then
    cannot hold a place for longer;
  * no body is ever read; any method but GET and HEAD is refused (405, or 501
    for one that http.server does not know);
  * no name lookup at start (http.server asks the resolver for the host's
    full name, which can hang without a network).

It holds nothing but sockets and calls `app.respond(path)`.
"""
import http.server
import logging
import socket
import socketserver
import threading
import time

log = logging.getLogger("web.http")

HEADERS = (
    ("Cache-Control", "no-store"),
    ("X-Content-Type-Options", "nosniff"),
    ("X-Frame-Options", "DENY"),
    ("Referrer-Policy", "no-referrer"),
    # Nothing is loaded from anywhere but this server, and no script runs at all.
    ("Content-Security-Policy", "default-src 'none'; img-src 'self'; style-src 'unsafe-inline'; "
                                "form-action 'none'; base-uri 'none'; frame-ancestors 'none'"),
)


class Handler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.0"
    server_version = "radar-web"
    sys_version = ""

    def setup(self):
        self.timeout = self.server.timeout_s
        super().setup()

    def _send(self, status, content_type, body, with_body=True, extra=()):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        for name, value in HEADERS + tuple(extra):
            self.send_header(name, value)
        self.send_header("Connection", "close")
        self.end_headers()
        if with_body:
            self.wfile.write(body)

    def _answer(self, with_body):
        self.server.count("requests")
        status, content_type, body = self.server.app.respond(self.path)
        self._send(status, content_type, body, with_body)

    def do_GET(self):
        self._answer(True)

    def do_HEAD(self):
        self._answer(False)

    def _refuse(self):
        self.server.count("refused_methods")
        self._send(405, "text/plain; charset=utf-8", b"read only: GET and HEAD\n", extra=(("Allow", "GET, HEAD"),))

    do_POST = do_PUT = do_DELETE = do_PATCH = do_OPTIONS = do_TRACE = do_CONNECT = _refuse

    def send_error(self, code, message=None, explain=None):
        """A short plain answer for what http.server itself refuses (bad request line, unknown method)."""
        try:
            phrase = http.HTTPStatus(code).phrase
        except ValueError:
            phrase = "error"
        if code == 501:
            self.server.count("refused_methods")
        self._send(code, "text/plain; charset=utf-8", f"{code} {phrase}\n".encode(),
                   self.command != "HEAD" and code >= 200 and code not in (204, 304))

    def log_message(self, format, *args):       # not to stderr: one line per request would fill the journal
        log.debug("%s %s", self.client_address[0], format % args)


class Server(socketserver.ThreadingMixIn, socketserver.TCPServer):
    daemon_threads = True
    block_on_close = False
    allow_reuse_address = True
    request_queue_size = 16

    def __init__(self, address, port, app, max_connections, timeout_s, monotonic=time.monotonic):
        self.address_family = socket.AF_INET6 if ":" in address else socket.AF_INET
        self.app, self.timeout_s, self._monotonic = app, timeout_s, monotonic
        self._slots = threading.BoundedSemaphore(max_connections)
        self._lock = threading.Lock()
        self._active = {}               # connection -> when it was accepted
        self.counters = {"requests": 0, "refused_busy": 0, "refused_methods": 0, "overdue": 0, "errors": 0}
        super().__init__((address, port), Handler)

    def server_bind(self):
        if self.address_family == socket.AF_INET6:      # "::" then means IPv6 only: "0.0.0.0" has its own socket
            self.socket.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 1)
        super().server_bind()
        self.server_name, self.server_port = self.server_address[0], self.server_address[1]

    def count(self, name):
        with self._lock:
            self.counters[name] += 1

    def process_request(self, request, client_address):
        if not self._slots.acquire(blocking=False):
            self.count("refused_busy")
            self.shutdown_request(request)
            return
        try:
            request.settimeout(self.timeout_s)
            with self._lock:
                self._active[request] = self._monotonic()
            super().process_request(request, client_address)       # starts the thread
        except Exception:
            self._done(request)
            self.shutdown_request(request)

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self._done(request)

    def _done(self, request):
        with self._lock:
            known = self._active.pop(request, None) is not None
        if known:
            self._slots.release()

    def handle_error(self, request, client_address):   # a client that went away, or a deadline: not worth a traceback
        self.count("errors")
        log.debug("request from %s ended with an error", client_address[0], exc_info=True)

    def end_overdue(self):
        """Shut down the connections older than the deadline. Returns (being served, age of the oldest)."""
        now = self._monotonic()
        with self._lock:
            active = list(self._active.items())
        for request, since in active:
            if now - since > self.timeout_s:
                self.count("overdue")
                try:
                    request.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass
        return len(active), max((now - since for _, since in active), default=0.0)
