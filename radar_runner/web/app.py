"""What the web service answers: a path in, (status, content type, bytes) out.

    /                               the status page
    /collections                    the newest collections
    /collections/<name>             one collection: collection.json, its files, its previews
    /collections/<name>/echogram.png, /trace.svg     the preview images
    /telemetry                      latest readings and plots
    /api/status.json                what the status page shows, as JSON
    /favicon.svg                    the logo, for the browser tab

Nothing else exists: any other path is "not found", and the query part of a
path is ignored. The only part of a path that reaches the file system is a
collection's name, and only after files.collection_name has accepted it.

The work is bounded twice: each kind of page is built at most once per
`CACHE_S` however many requests arrive (requests in between get the copy),
and building one reads a bounded number of files and bytes (gather.py,
colls.py, sensors.py).

Secrets. The pages show chosen fields of the status files, none of which
carries a value from /etc/radar-runner/secrets.yaml. As a second line, every
text answer is passed through `scrub`: any value of the secrets file that
this service's own config holds (ntfy server, topic and token, the bucket,
the key file's path) is replaced by "[hidden]" wherever it appears. A bucket
named like the unit is not hidden: the unit's name is the title of every page.
"""
import html
import json
import logging
import os
import re
import socket
import threading
import time

from . import colls, gather, pages, plot, sensors
from ..common import status as status_files

CACHE_S = {"status": 1.0, "collections": 10.0, "telemetry": 30.0, "collection": 5.0}
HTML, TEXT, JSON = "text/html; charset=utf-8", "text/plain; charset=utf-8", "application/json; charset=utf-8"
MAX_PATH = 300
_COLLECTION = re.compile(r"/collections/([A-Za-z0-9_]{1,80})(?:/(echogram\.png|trace\.svg))?\Z")
SECRET_SETTINGS = (("alerts", "ntfy", "server"), ("alerts", "ntfy", "topic"), ("alerts", "ntfy", "token"),
                   ("offload", "gcs", "bucket"), ("offload", "gcs", "credentials_file"))
MIN_SECRET = 4                  # a shorter value would be "hidden" inside ordinary words all over the page

# (title, source, [(column, label)]): one plot each, one y axis each.
PLOTS = (
    ("Amplifier temperature (°C)", "ola", (("amp_temp_c", "amplifier"), ("degC", "case"))),
    ("Amplifier current (A)", "ola", (("amp_current_a", "current"),)),
    ("Amplifier voltage (V)", "ola", (("amp_voltage_v", "voltage"),)),
    ("Pi temperature (°C)", "pi", (("soc_temp_c", "processor"), ("nvme0_temp_c", "data drive"))),
    ("Pi load (1 min average)", "pi", (("load1", "load"),)),
    ("Data drive free (GB)", "pi", (("nvme_free_gb", "free"),)),
    ("UPS capacitor (V)", "ups", (("capacitor_v", "capacitor"),)),
    ("GPS speed (m/s)", "gps", (("speed_mps", "speed"),)),
    ("GPS fix (1 none, 2 2D, 3 3D)", "gps", (("mode", "mode"),)),
)
# Latest readings: never the position.
NOT_SHOWN = re.compile(r"lat|lon|alt|gps_Date|gps_Time|rtc", re.I)


def secret_values(config, shown=()):
    """The values to hide. One that equals a name in `shown` (the unit's own name, the title of every page) is not hidden."""
    out = set()
    for section, group, key in SECRET_SETTINGS:
        value = config.get(section, {}).get(group, {}).get(key)
        if isinstance(value, str) and value != "-" and len(value) >= MIN_SECRET and value not in shown:
            out.update((value, html.escape(value, quote=True), json.dumps(value)[1:-1],
                        json.dumps(value, ensure_ascii=False)[1:-1]))
    return sorted(out, key=len, reverse=True)


class App:
    def __init__(self, config, *, wall=time.time, uptime=status_files.boottime_s, boot_id=None, hostname=None,
                 monotonic=time.monotonic):
        self.config, self.cfg = config, config["web"]
        self._wall, self._uptime, self._monotonic, self._hostname = wall, uptime, monotonic, hostname
        self.boot_id = status_files.current_boot_id() if boot_id is None else boot_id
        self.data_root = self.cfg["data_root"]
        self.secrets = secret_values(config, shown=(hostname or socket.gethostname(),))
        self._cache = {}                # key -> (built at, value)
        self._locks = {}
        self._guard = threading.Lock()
        self.built = {}                 # kind -> times built, for the status file and the tests

    # ------------------------------------------------------------------ bounded work

    def _cached(self, kind, key, build):
        """`build()` at most once per CACHE_S[kind] for one key; other requests wait for it and take the copy."""
        with self._guard:
            lock = self._locks.setdefault(key, threading.Lock())
            if len(self._locks) > 200:          # many different collection names asked for: start again
                self._locks = {key: lock}
                self._cache.clear()
        with lock:
            hit = self._cache.get(key)
            now = self._monotonic()
            if hit is not None and now - hit[0] < CACHE_S[kind]:
                return hit[1]
            value = build()
            self._cache[key] = (now, value)
            self.built[kind] = self.built.get(kind, 0) + 1
            return value

    def scrub(self, text):
        for secret in self.secrets:
            text = text.replace(secret, "[hidden]")
        return text

    def data_problem(self):
        mount = self.cfg["data_mount"]
        if mount != "-" and not os.path.ismount(mount):
            return f"the data drive is not mounted ({mount})"
        return ""

    # ------------------------------------------------------------------ the pages' data

    def status(self):
        def build():
            status = gather.gather(self.config, wall=self._wall, uptime=self._uptime, boot_id=self.boot_id,
                                   hostname=self._hostname)
            for add in (self._radar_rows, self._disk_rows):
                try:
                    add(status)
                except Exception:
                    logging.getLogger("web").exception("error in a row that the status files do not carry")
            return status
        return self._cached("status", "status", build)

    def _disk_rows(self, status):
        """The size of each drive after its free space ("953.3 GB / 953.9 GB"): telemetry publishes only the free space."""
        rows = status["sections"].get("System and disk", {}).get("rows", {})
        mount = self.cfg["data_mount"]
        for key, path in (("data drive free", mount if mount != "-" else self.data_root), ("SD card free", "/")):
            if key not in rows or (key == "data drive free" and self.data_problem()):
                continue
            try:
                st = os.statvfs(path)
            except OSError:
                continue
            rows[key] = f"{rows[key]} / {st.f_blocks * st.f_frsize / 1e9:.1f} GB"

    def _radar_rows(self, status):
        """Two rows of the Radar card that the manager's status file does not carry.

        "triggers enabled": manager.triggers of this service's own config (the same files the manager
        read at its start), with what the motion trigger says when it is one of them. "last run": when
        the newest collection that is not in progress started, how long it recorded and how it ended,
        from its collection.json.
        """
        radar = status["sections"].get("Radar", {})
        if not radar.get("known"):
            return
        rows, out = radar["rows"], {}
        triggers = self.config["manager"]["triggers"]
        enabled = ", ".join(name for name in ("button", "command", "gps") if triggers.get(name) is True) or "none"
        current, last = gather.current_collection(status), None
        root = os.path.join(self.data_root, "collections")
        if not self.data_problem():
            name = next((n for n in colls.names(root)[0][:2] if n != current), None)
            if name:
                row = colls.summary(root, name, current, self.boot_id)
                if row.get("start"):
                    last = (f"{row['start']}" + (f" for {row['duration']}" if row.get("duration") else "")
                            + f", {row['ended']} ({name})")
        for key, value in rows.items():
            if key == "automatic start":
                out["triggers enabled"] = enabled if value == "off" else f"{enabled} ({value})"
            elif key == "last run" and last:
                out[key] = last
            else:
                out[key] = value
        if last and "last run" not in out:
            out["last run"] = last
        radar["rows"] = out

    def _collections(self, status):
        def build():
            if self.data_problem():
                return {"collections": [], "total": 0, "problem": self.data_problem()}
            return colls.recent(self.data_root, self.cfg["collections_shown"], gather.current_collection(status),
                                self.boot_id)
        return self._cached("collections", "collections", build)

    def _collection(self, name):
        return self._cached("collection", "c:" + name,
                            lambda: None if self.data_problem() else colls.detail(self.data_root, name))

    def _telemetry(self, status):
        def build():
            now, hours, points = self._uptime(), self.cfg["telemetry_hours"], self.cfg["plot_points"]
            since = max(now - hours * 3600.0, 0.0)
            roots = [os.path.join(self.data_root, "telemetry"), self.config["telemetry"]["fallback_dir"]]
            directory = sensors.boot_directory(roots, self.boot_id)
            wanted = {}
            for _, source, columns in PLOTS:
                wanted.setdefault(source, []).extend(c for c, _ in columns)
            rows = {source: sensors.series(directory, source, columns, since, points)
                    for source, columns in wanted.items()}
            ticks = [(now - h * 3600.0, "now" if h == 0 else f"-{plot.number(h)} h")
                     for h in (0, hours / 3, 2 * hours / 3, hours)]
            out = []
            for title, source, columns in PLOTS:
                series = [(label, rows[source][column]) for column, label in columns]
                newest = max((points_[-1][0] for _, points_ in series if points_), default=None)
                note = "" if newest is None else f"newest row {gather.duration(max(now - newest, 0))} ago"
                out.append((title, plot.line_plot(title, series, since, now, x_ticks=ticks,
                                                  gap=max(hours * 3600.0 / points * 5, 30.0), note=note)))
            if directory is None:
                note = "No sensor logs of this boot were found: the plots are empty."
            else:
                note = (f"The last {plot.number(hours)} h of this boot, from the sensor logs "
                        f"(about {points} rows per log). The right edge is now.")
            return out, note
        return self._cached("telemetry", "telemetry", build)

    def _latest(self):
        """Latest readings per source from the telemetry status file, or why they are unknown."""
        read = gather.read_all(self.config, wall=self._wall, uptime=self._uptime, boot_id=self.boot_id)["telemetry"]
        if not read.ok:
            return {"telemetry": {"readings": f"unknown: status file {read.state} ({read.error})"}}
        out = {}
        for name, source in list(gather._dict(read.data.get("sources")).items())[:10]:
            source = gather._dict(source)
            rows = {"health": gather._text(source.get("health")), "reading age": gather._num(source.get("age_s"), "s", 1)}
            if source.get("reason"):
                rows["reason"] = gather._text(source["reason"])
            if source.get("health") == "ok":
                for key, value in list(gather._dict(source.get("values")).items())[:60]:
                    if not NOT_SHOWN.search(str(key)):
                        rows[gather._text(key)] = gather._text(value)
            out[gather._text(name)] = rows
        return out

    # ------------------------------------------------------------------ the answer

    def respond(self, raw_path):
        """(HTTP status, content type, body bytes) for the path of a GET or HEAD request. Never raises."""
        try:
            status, kind, body = self._route(raw_path)
        except Exception:
            logging.getLogger("web").exception("error while answering a request")
            status, kind, body = 500, TEXT, "internal error (see the journal)\n"
        if isinstance(body, str):
            body = self.scrub(body).encode("utf-8", "replace")
        return status, kind, body

    def _route(self, raw_path):
        if not isinstance(raw_path, str) or len(raw_path) > MAX_PATH:
            return 414, TEXT, "path too long\n"
        path = raw_path.split("?", 1)[0].split("#", 1)[0]
        if path == "/":
            status = self.status()
            current, preview = gather.current_collection(status), None
            if current and colls.files.collection_name(current):
                d = self._collection(current)
                if d is not None:
                    preview = (current, d["images"], d["preview"])
            return 200, HTML, pages.status_page(status, self.cfg["refresh_s"], preview)
        if path == "/favicon.svg" and pages.LOGO:
            return 200, "image/svg+xml", pages.LOGO.encode("utf-8")
        if path == "/api/status.json":
            return 200, JSON, json.dumps(self.status(), indent=1) + "\n"
        if path == "/collections":
            status = self.status()
            return 200, HTML, pages.collections_page(status, self._collections(status))
        if path == "/telemetry":
            status = self.status()
            plots, note = self._telemetry(status)
            return 200, HTML, pages.telemetry_page(status, self._latest(), plots, note, 60)
        m = _COLLECTION.match(path)
        if m and colls.files.collection_name(m.group(1)):
            name, image = m.group(1), m.group(2)
            if image:
                found = None if self.data_problem() else colls.image(self.data_root, name, image)
                if found is None:
                    return 404, TEXT, "no such image\n"
                return 200, found[0], self.scrub(found[1].decode("utf-8", "replace")) if image.endswith(".svg") else found[1]
            d = self._collection(name)
            if d is not None:
                status = self.status()
                return 200, HTML, pages.collection_page(status, d, gather.current_collection(status) == name)
        return 404, TEXT, "not found\n"
