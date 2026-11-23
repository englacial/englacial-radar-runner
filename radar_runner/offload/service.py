"""The offload service: copies finished data files to the bucket, one at a time, and records each.

It owns nothing and changes nothing that another service reads: the data is
only read, the bucket is only added to, and the two files it writes are its
own (the record, radar_runner/offload/record.py, and the link log, linklog.py).
It may be stopped, killed or crash at any moment; what was recorded stays
recorded and the rest is done again.

One file at a time, in a worker thread (the service loop only publishes the
status and pings the watchdog):

    1. the file is complete (files.py) and has not changed for `settle_s`
    2. its MD5 is computed here, and its size and time compared before and after
    3. the bucket's listing of the file's directory is read (rclone lsjson)
    4. the name is there with this size and MD5: recorded, nothing uploaded
       the name is there with another size or MD5: a conflict; recorded as one,
           nothing uploaded, nothing overwritten, on to the next file
       the name is not there: uploaded (rclone copyto), then the listing is read
           again, and only a listed object of this size and MD5 is recorded
    5. any failure: the file stays pending; the next try waits `retry_s`,
       doubling up to `retry_max_s`, and starts again from step 1

A conflict in the record is looked at once more at every start of the service
(the object may have been removed by hand in the meantime).
"""
import hashlib
import os
import socket
import threading
import time

from ..common import status as status_files
from ..common.service import Service
from . import files, record as record_module
from .linklog import LinkLog
from .rclone import FAILED, STOPPED, Rclone, Result

ORDERS = (files.NEWEST, files.OLDEST)
RECORDING_STATES = ("starting", "running")      # of the radar manager
HASH_BLOCK = 1 << 20
NAMES_SHOWN = 5


def unit_path(cfg, hostname=None):
    """This unit's place below the remote: <path_prefix>/<unit name>."""
    unit = cfg["unit_name"] if cfg["unit_name"] != "-" else (hostname or socket.gethostname())
    return "/".join(p for p in (cfg["path_prefix"].strip("/"), unit.strip("/")) if p)


def record_path(cfg):
    return cfg["record_file"] if cfg["record_file"] != "-" else record_module.default_path(cfg["data_root"])


def classify(found, record, settle, now, conflicts_checked=None):
    """Sort what a scan found: {"pending", "waiting", "offloaded", "conflict", "changed"} -> [Found].

    pending: complete, unchanged for long enough, not in the record (and conflicts still to be
    looked at again in this run). waiting: still being written, or not unchanged for long enough.
    changed: in the record as offloaded, but the local file now has another size.
    """
    out = {"pending": [], "waiting": [], "offloaded": [], "conflict": [], "changed": []}
    for f in found:
        done = record.ok.get(f.rel)
        if done is not None:
            out["changed" if done[0] != f.size else "offloaded"].append(f)
        elif f.rel in record.conflicts and (conflicts_checked is None or f.rel in conflicts_checked):
            out["conflict"].append(f)
        elif not f.complete or (settle is not None and not settle.settled(f, now)):
            out["waiting"].append(f)
        else:
            out["pending"].append(f)
    return out


def _count(items):
    return {"files": len(items), "bytes": sum(f.size for f in items)}


class Offload(Service):
    """Offload: uploads finished data files to the bucket with rclone and records each one."""
    name = "offload"

    def __init__(self, config, *, wall=time.time, uptime=status_files.boottime_s, boot_id=None, hostname=None,
                 **kw):
        super().__init__(config, **kw)
        self.cfg = cfg = config["offload"]
        self.interval_s = cfg["loop_interval_s"]
        self._wall, self._uptime = wall, uptime
        self.boot_id = status_files.current_boot_id() if boot_id is None else boot_id
        self.order = cfg["order"]
        if self.order not in ORDERS:
            self.config_warnings.append(f"offload.order must be one of {', '.join(ORDERS)}: {files.NEWEST} used")
            self.order = files.NEWEST
        self.rclone = Rclone(cfg)
        self.unit_path = unit_path(cfg, hostname)
        self.data_root = cfg["data_root"]
        self.record_path = record_path(cfg)
        self.manager_status = status_files.status_path("manager", config["paths"]["run_dir"])
        self.link_log = LinkLog(os.path.join(self.data_root, files.TELEMETRY), self.boot_id)
        self.settle = files.Settle(cfg["settle_s"])
        self.record = None
        self._worker = None
        self._queue = []                # pending files, in upload order
        self._next_scan = 0.0
        self._retry_at = 0.0
        self._next_probe = 0.0
        self._listing = None            # (remote directory, {name: (size, md5)}) as last read
        self._conflicts_checked = set()
        self._pending_since = None
        self._resumed_at = None         # the last moment at which the radar's recording held the offload back
        # Published. The worker replaces these; the service loop only reads them.
        self.state, self.detail = "starting", ""
        self.counts = {k: {"files": 0, "bytes": 0} for k in ("pending", "waiting", "conflict", "changed")}
        self.names = {"conflict": [], "changed": []}
        self.scan = {"uptime_s": None, "files": 0, "problems": []}
        self.current = None
        self.last_success = None
        self.last_error = None
        self.failures = 0
        self.link = {"up": None, "since_uptime_s": None, "checked_uptime_s": None}
        self.session = {"uploaded_files": 0, "uploaded_bytes": 0, "already_in_bucket_files": 0, "failed_runs": 0}

    # ------------------------------------------------------------------ the service loop

    def setup(self):
        self._worker = threading.Thread(target=self._work, name="offload-worker", daemon=True)
        self._worker.start()

    def tick(self):
        if self._worker is not None and not self._worker.is_alive() and not self._stop.is_set():
            raise RuntimeError("the worker thread has ended")
        return self.snapshot()

    def cleanup(self):
        if self._worker is not None:
            self._worker.join(4.0)      # a transfer in progress is ended by the stop request
        self.link_log.close()
        self.state, self.detail, self.current = "stopped", "", None
        self.publish(self.snapshot())

    def _work(self):
        while not self._stop.is_set():
            try:
                wait = self.step()
            except Exception:
                self.log.exception("error in the worker; trying again in 60 s")
                self.state, self.detail, self.current = "error", "internal error (see the journal)", None
                wait = 60.0
            self._stop.wait(wait)

    def snapshot(self):
        now = self._uptime()
        record = self.record
        files_done, bytes_done = record.totals() if record is not None else (0, 0)
        pending = self.counts["pending"]
        stalled = None
        if pending["files"] and self.link["up"] and self.state not in ("paused", "disabled", "stopped"):
            since = max(x for x in (self._pending_since, self.link["since_uptime_s"], self._resumed_at,
                                    (self.last_success or {}).get("uptime_s"), 0.0) if x is not None)
            stalled = round(max(now - since, 0.0), 1)
        current = dict(self.current, for_s=round(max(now - self.current["since_uptime_s"], 0.0), 1)) \
            if self.current else None
        return {
            "state": self.state, "detail": self.detail,
            "enabled": self.cfg["enabled"],
            "unit_path": self.unit_path,
            "order": self.order, "bwlimit": self.cfg["bwlimit"], "while_recording": self.cfg["while_recording"],
            "pending": pending,
            "waiting": self.counts["waiting"],
            "offloaded": {"files": files_done, "bytes": bytes_done},
            "conflicts": dict(self.counts["conflict"], names=self.names["conflict"]),
            "changed_after_offload": dict(self.counts["changed"], names=self.names["changed"]),
            "session": dict(self.session),
            "current": current,
            "last_success": self.last_success,
            "last_error": self.last_error,
            "link": dict(self.link, failures_in_a_row=self.failures,
                         next_attempt_in_s=round(max(self._retry_at - now, 0.0), 1) if self.failures else None),
            "stalled_for_s": stalled,
            "scan": dict(self.scan),
            "record": {"path": self.record_path, "error": record.error if record is not None else "",
                       "ignored_lines": record.ignored if record is not None else 0},
            "link_log": {"path": self.link_log.path, "rows": self.link_log.rows, "error": self.link_log.error},
        }

    # ------------------------------------------------------------------ the worker

    def _idle(self, state, detail="", wait=30.0):
        if (state, detail) != (self.state, self.detail):
            self.log.info("%s%s", state, f": {detail}" if detail else "")
        self.state, self.detail, self.current = state, detail, None
        return wait

    def step(self):
        """One piece of work. Returns how long to wait before the next."""
        cfg, now = self.cfg, self._uptime()
        if not cfg["enabled"]:
            return self._idle("disabled", "offload.enabled is false", 60.0)
        problem = self.rclone.problem()
        if problem:
            return self._idle("not_configured", problem)
        if cfg["data_mount"] != "-" and not os.path.ismount(cfg["data_mount"]):
            return self._idle("no_data_drive", f"{cfg['data_mount']} is not mounted")
        if not os.path.isdir(self.data_root):
            return self._idle("no_data_drive", f"{self.data_root} does not exist")
        if self.record is None:
            self.record = record_module.Record(self.record_path, wall=self._wall)
            if self.record.error:
                detail, self.record = self.record.error, None
                return self._idle("error", detail, 60.0)
            if self.record.ignored:
                self.log.warning("%d line(s) of %s are incomplete or not understood and are ignored (a power cut "
                                 "during a write); those files are compared with the bucket again",
                                 self.record.ignored, self.record_path)
        if now >= self._next_scan:
            self._scan(now)
        if self._recording():
            self._resumed_at = now
            return self._idle("paused", "the radar is recording (offload.while_recording is false)", 5.0)
        if now < self._retry_at:
            self.state, self.current = "retrying", None
            return min(self._retry_at - now, 5.0)
        if not self._queue:
            if cfg["link_check_interval_s"] > 0 and now >= self._next_probe:
                self._probe()
            self.state, self.current = "idle", None
            if not self.failures:
                self.detail = ""
            return min(max(self._next_scan - self._uptime(), 0.5), 5.0)
        self._offload(self._queue[0])
        return 0.0

    def _scan(self, now):
        found, problems = files.scan(self.data_root, self.boot_id)
        self.settle.update(found, now)
        groups = classify(files.ordered(found, self.order), self.record, self.settle, now, self._conflicts_checked)
        self._queue = groups["pending"]
        self._next_scan = now + self.cfg["scan_interval_s"]
        self.counts = {k: _count(groups[k]) for k in ("pending", "waiting", "conflict", "changed")}
        self.names = {k: [f.rel for f in groups[k][:NAMES_SHOWN]] for k in ("conflict", "changed")}
        self.scan = {"uptime_s": round(now, 1), "files": len(found), "problems": problems}
        if not self._queue:
            self._pending_since = None
        elif self._pending_since is None:
            self._pending_since = now

    def _recording(self):
        if self.cfg["while_recording"]:
            return False
        read = status_files.read_status(self.manager_status, self.config["status"]["stale_after_s"],
                                        wall=self._wall, uptime=self._uptime, boot_id=self.boot_id)
        return read.ok and read.data.get("state") in RECORDING_STATES

    def _abort(self):
        return self._stop.is_set() or self._recording()

    def _done(self, f, group=None):
        """Take `f` off the queue, and count it in `group` if it is given."""
        self._queue = [q for q in self._queue if q.rel != f.rel]
        counts = dict(self.counts)
        counts["pending"] = _count(self._queue)
        if group:
            counts[group] = {"files": counts[group]["files"] + 1, "bytes": counts[group]["bytes"] + f.size}
            self.names = dict(self.names, **{group: (self.names[group] + [f.rel])[:NAMES_SHOWN]})
        self.counts = counts
        if not self._queue:
            self._pending_since = None

    def _md5(self, path):
        """MD5 of a file as hex text; None if the service is stopping. Raises OSError."""
        digest = hashlib.md5()
        with open(path, "rb") as f:
            while True:
                if self._stop.is_set():
                    return None
                block = f.read(HASH_BLOCK)
                if not block:
                    return digest.hexdigest()
                digest.update(block)

    def _row(self, op, result, size="", rel=""):
        """One line in the link log, and what the result says about the link."""
        now = self._uptime()
        rate = round(size / result.seconds) if result.ok and op == "upload" and result.seconds > 0 else ""
        self.link_log.write(self._wall(), now, (op, result.outcome, size, round(result.seconds, 3), rate,
                                                self.cfg["bwlimit"] if op == "upload" else "",
                                                self.counts["pending"]["files"], self.counts["pending"]["bytes"], rel))
        self._next_probe = now + self.cfg["link_check_interval_s"]
        answered = result.answered
        if answered is not None:
            if answered != self.link["up"]:
                self.log.info("the link to the bucket is %s", "up" if answered else "down")
            self.link = {"up": answered, "checked_uptime_s": round(now, 1),
                         "since_uptime_s": self.link["since_uptime_s"] if answered == self.link["up"] else round(now, 1)}

    def _failed(self, op, result, rel=""):
        """Remember a failure and wait before the next try: retry_s, doubling up to retry_max_s."""
        self._listing = None
        if result.outcome == STOPPED:
            return                  # ended on purpose (a stop, or the radar started recording)
        now = self._uptime()
        self.failures += 1
        self.session = dict(self.session, failed_runs=self.session["failed_runs"] + 1)
        delay = min(self.cfg["retry_s"] * 2 ** min(self.failures - 1, 20), self.cfg["retry_max_s"])
        self._retry_at = now + delay
        self.last_error = {"op": op, "outcome": result.outcome, "text": result.error, "file": rel,
                           "uptime_s": round(now, 1), "time_utc": self._utc()}
        self.detail = f"{op} {result.outcome}: {result.error}"
        self.log.warning("%s %s%s: %s; next try in %.0f s", op, result.outcome, f" ({rel})" if rel else "",
                         result.error, delay)

    def _utc(self):
        return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(self._wall()))

    def _probe(self):
        result = self.rclone.probe(self.rclone.target(self.unit_path), self._abort)
        if result.outcome == STOPPED:
            return
        self._row("probe", result)
        if result.ok:
            self.failures, self.detail = 0, ""
        else:
            self.failures += 1
            self.last_error = {"op": "probe", "outcome": result.outcome, "text": result.error, "file": "",
                               "uptime_s": round(self._uptime(), 1), "time_utc": self._utc()}
            self.detail = f"probe {result.outcome}: {result.error}"

    def _list(self, remote_dir, rel):
        """The bucket's listing of one directory, or None after a failure."""
        result = self.rclone.list(remote_dir, self._abort)
        if result.outcome != STOPPED:
            self._row("list", result, "", rel)
        if not result.ok:
            self._failed("list", result, rel)
            return None
        self._listing = (remote_dir, result.entries)
        return result.entries

    def _offload(self, f):
        start = self._uptime()
        self.state = "checking"
        self.current = {"file": f.rel, "bytes": f.size, "step": "checksum", "since_uptime_s": round(start, 1)}
        try:
            before = os.stat(f.path, follow_symlinks=False)
            md5 = self._md5(f.path)
            after = os.stat(f.path, follow_symlinks=False)
        except OSError as e:
            self._done(f)               # found again by the next scan
            self._failed("read", Result(FAILED, error=f"cannot read the file: {e.strerror}"), f.rel)
            return
        if md5 is None:
            return
        seen = (f.size, f.mtime_ns)
        if (before.st_size, before.st_mtime_ns) != seen or (after.st_size, after.st_mtime_ns) != seen:
            self.log.warning("%s changed while it was looked at: waiting until it is unchanged again", f.rel)
            self.settle.restart(f.rel)
            self._done(f, "waiting")
            return
        remote_dir = self.rclone.target(self.unit_path, os.path.dirname(f.rel))
        name = os.path.basename(f.rel)
        self.current = dict(self.current, step="list")
        entries = self._listing[1] if self._listing and self._listing[0] == remote_dir else self._list(remote_dir, f.rel)
        if entries is None:
            return
        uploaded = None
        if name not in entries:
            self.state, self.current = "uploading", dict(self.current, step="upload")
            uploaded = self.rclone.upload(f.path, f"{remote_dir}/{name}", self.cfg["rclone"]["upload_timeout_s"],
                                          self._abort)
            if uploaded.outcome != STOPPED:
                self._row("upload", uploaded, f.size, f.rel)
            if not uploaded.ok:
                self._failed("upload", uploaded, f.rel)
                return
            self.state, self.current = "checking", dict(self.current, step="verify")
            entries = self._list(remote_dir, f.rel)
            if entries is None:
                return
            if name not in entries:
                self._failed("verify", Result(FAILED, error="uploaded, but the bucket does not list the object"), f.rel)
                return
        size, remote_md5 = entries[name]
        try:
            if (size, remote_md5) == (f.size, md5):
                self.record.add_ok(f.rel, f.size, md5)
            else:
                self.record.add_conflict(f.rel, f.size, md5, size, remote_md5)
        except OSError as e:
            self.record = None          # read again from the drive before anything else is done
            self._failed("record", Result(FAILED, error=f"cannot write {self.record_path}: {e.strerror}"), f.rel)
            return
        now = self._uptime()
        if (size, remote_md5) != (f.size, md5):
            self._conflicts_checked.add(f.rel)
            self._done(f, "conflict")
            self.log.warning("CONFLICT: the bucket holds a different object as %s (%d bytes, md5 %s; the file here: "
                             "%d bytes, md5 %s)%s. Nothing was overwritten; the file stays here",
                             f.rel, size, remote_md5 or "unknown", f.size, md5,
                             " AFTER THIS SERVICE'S OWN UPLOAD" if uploaded else "")
            return
        self._done(f)
        self.failures, self._retry_at, self.detail = 0, 0.0, ""
        session = dict(self.session)
        if uploaded:
            session["uploaded_files"] += 1
            session["uploaded_bytes"] += f.size
            rate = f.size / uploaded.seconds if uploaded.seconds > 0 else 0.0
            self.log.info("offloaded %s: %d bytes in %.1f s (%.0f kB/s)", f.rel, f.size, uploaded.seconds, rate / 1e3)
        else:
            session["already_in_bucket_files"] += 1
            self.log.info("already in the bucket with the same size and checksum: %s", f.rel)
        self.session = session
        self.last_success = {"file": f.rel, "bytes": f.size, "uploaded": bool(uploaded),
                             "seconds": round(uploaded.seconds, 2) if uploaded else None,
                             "bytes_per_s": round(f.size / uploaded.seconds) if uploaded and uploaded.seconds > 0 else None,
                             "uptime_s": round(now, 1), "time_utc": self._utc()}
