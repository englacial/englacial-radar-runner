"""The preview service: small images of the radar data for the status page (README.md).

It owns nothing and changes nothing that another service reads. It reads the
collection directories and writes only below <data_root>/previews/, one
directory per collection, never inside a collection:

    previews/<collection>/echogram.png   fast time (down) against record (right), pulse-compressed
    previews/<collection>/trace.svg      the newest record: power against fast time, strongest arrival marked
    previews/<collection>/preview.json   what the two show; "final": true once the collection is over

One round of work every `interval_s`, in a worker thread (the service loop
only publishes the status and pings the watchdog):

    1. the newest collection, if it is in progress (collection.json of this
       boot without an "end"): its newest whole records (records.py);
    2. else one collection that is over and has no final preview yet, newest
       first, among the newest `keep`;
    3. previews of collections beyond the newest `keep` are deleted.

Each chosen record is pulse-compressed once (dsp.py) and kept in memory for
the next round, so a round computes only the records that are new.
"""
import os
import threading
import time

from ..common import status as status_files
from ..common.service import Service
from ..manager.collection import NAME_RE
from ..web import files
from . import dsp, image, records

MAX_NAMES = 100000


def _order(name):
    m = NAME_RE.match(name)
    return int(m.group(1)), int(m.group(2)), name


class Preview(Service):
    """Preview: writes small images of the newest radar records for the status page."""
    name = "preview"

    def __init__(self, config, *, wall=time.time, uptime=status_files.boottime_s, boot_id=None, **kw):
        super().__init__(config, **kw)
        self.cfg = cfg = config["preview"]
        self.interval_s = cfg["loop_interval_s"]
        self._wall, self._uptime = wall, uptime
        self.boot_id = status_files.current_boot_id() if boot_id is None else boot_id
        self.collections = os.path.join(cfg["data_root"], "collections")
        self.previews = os.path.join(cfg["data_root"], "previews")
        self._worker = None
        self._final = set()             # collections whose final preview is written
        self._live = None               # the collection the kept columns belong to
        self._compressor = None
        self._columns = {}              # record number -> reduced profile
        self._profile = (None, None)    # (record number, its full profile): the newest record computed
        self._written = None            # (collection, the records shown) of the images written last
        # Published. The worker replaces these; the service loop only reads them.
        self.state, self.detail = "starting", ""
        self.last = None
        self.totals = {"previews": 0, "records_computed": 0, "cpu_s": 0.0, "pruned": 0, "errors": 0}

    # ------------------------------------------------------------------ the service loop

    def setup(self):
        self._worker = threading.Thread(target=self._work, name="preview-worker", daemon=True)
        self._worker.start()

    def tick(self):
        if self._worker is not None and not self._worker.is_alive() and not self._stop.is_set():
            raise RuntimeError("the worker thread has ended")
        return self.snapshot()

    def cleanup(self):
        if self._worker is not None:
            self._worker.join(2.0)
        self.state, self.detail = "stopped", ""
        self.publish(self.snapshot())

    def snapshot(self):
        return {"state": self.state, "detail": self.detail, "enabled": self.cfg["enabled"],
                "interval_s": self.cfg["interval_s"], "directory": self.previews,
                "last": self.last, "totals": dict(self.totals)}

    def _work(self):
        while not self._stop.is_set():
            try:
                wait = self.step()
            except Exception:
                self.log.exception("error in the worker; trying again in 60 s")
                self.state, self.detail = "error", "internal error (see the journal)"
                self.totals = dict(self.totals, errors=self.totals["errors"] + 1)
                wait = 60.0
            self._stop.wait(wait)

    def _idle(self, state, detail="", wait=None):
        if (state, detail) != (self.state, self.detail):
            self.log.info("%s%s", state, f": {detail}" if detail else "")
        self.state, self.detail = state, detail
        return self.cfg["interval_s"] if wait is None else wait

    # ------------------------------------------------------------------ one round

    def step(self):
        """One round of work. Returns how long to wait before the next."""
        cfg = self.cfg
        if not cfg["enabled"]:
            return self._idle("disabled", "preview.enabled is false", 60.0)
        if cfg["data_mount"] != "-" and not os.path.ismount(cfg["data_mount"]):
            return self._idle("no_data_drive", f"{cfg['data_mount']} is not mounted")
        entries, _ = files.listing(self.collections, MAX_NAMES)
        names = sorted((n for n, is_dir, _ in entries if is_dir and files.collection_name(n)), key=_order, reverse=True)
        if not names:
            return self._idle("idle", "no collections")
        try:
            os.makedirs(self.previews, 0o755, exist_ok=True)
        except OSError as e:
            return self._idle("error", f"cannot create {self.previews}: {e.strerror}")
        self._prune(names[:cfg["keep"]])
        newest = names[0]
        meta = records.read_meta(os.path.join(self.collections, newest))
        in_progress = meta is not None and meta.get("end") is None and meta.get("boot_id") == self.boot_id
        if in_progress:
            self._one(newest, meta, True)
            return self._idle("following", newest)
        for name in names[:cfg["keep"]]:
            if name in self._final:
                continue
            if self._is_final(name):
                self._final.add(name)
                continue
            self._one(name, records.read_meta(os.path.join(self.collections, name)), False)
            return self._idle("catching_up", name, min(cfg["interval_s"], 10.0))
        return self._idle("idle", "every collection has its preview")

    def _is_final(self, name):
        info, _ = files.read_json(os.path.join(self.previews, name), image.META, 16 << 10)
        return info is not None and info.get("final") is True

    def _one(self, name, meta, in_progress):
        """The preview of one collection: read, compute what is new, write."""
        cpu, started = time.thread_time(), self._uptime()
        cfg = self.cfg
        directory = os.path.join(self.collections, name)
        out_dir = os.path.join(self.previews, name)
        info = {"collection": name, "final": not in_progress,
                "written_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(self._wall()))}
        computed, problem = 0, ""
        layout = records.layout(directory, meta)
        parts, total = ([], 0) if layout.problem else records.available(
            records.data_files(directory), layout.record_bytes, in_progress)
        if layout.problem:
            problem = layout.problem
        elif total == 0:
            problem = "no whole record in a closed data file yet" if in_progress else "no data"
        else:
            columns = min(cfg["columns"], max((cfg["max_read_mb"] << 20) // layout.record_bytes, 1))
            window = int(cfg["window_s"] / layout.record_s) if in_progress and layout.record_s > 0 else total
            numbers, stride = records.choose(total, max(window, columns) if in_progress else total, columns)
            problem, computed, profile = self._compute(name, directory, layout, parts, numbers)
            shown = [n for n in numbers if n in self._columns]
            if problem == "stopped":
                return
            if shown and not problem and self._written == (name, tuple(shown)):
                self.last = dict(self.last or {}, unchanged_at_uptime_s=round(self._uptime(), 1))
                return                  # nothing new since the images were written
            if shown and not problem:
                rows = len(self._columns[shown[0]])
                png, low, high = image.echogram([self._columns[n] for n in shown], rows)
                peak = max(range(len(profile)), key=profile.__getitem__)
                info.update(records_available=total, records_shown=len(shown), first_record=shown[0],
                            last_record=shown[-1], record_stride=stride, delays=len(profile),
                            seconds_per_record=round(layout.record_s, 6), black_db=round(low, 1),
                            white_db=round(high, 1), strongest_sample=peak, strongest_db=round(profile[peak], 1))
                direct = ((meta or {}).get("turn_on_check") or {}).get("measured", {}).get("direct_sample") \
                    if isinstance((meta or {}).get("turn_on_check"), dict) else None
                if type(direct) in (int, float):
                    info["turn_on_check_direct_sample"] = direct
                svg = image.trace_svg(profile, f"Record {shown[-1]} of {name}", peak, layout.sample_rate)
                os.makedirs(out_dir, 0o755, exist_ok=True)
                image.write_atomic(out_dir, image.ECHOGRAM, png)
                image.write_atomic(out_dir, image.TRACE, svg.encode())
                self._written = (name, tuple(shown))
            elif not problem:
                problem = "no record could be read"
        if problem:
            info["problem"] = problem
        if not in_progress or not problem:      # a finished collection gets its "final" also when it has no data
            os.makedirs(out_dir, 0o755, exist_ok=True)
            image.write_meta(out_dir, info)
        if not in_progress:
            self._final.add(name)
        used = time.thread_time() - cpu
        self.last = {"collection": name, "final": not in_progress, "problem": problem, "records_computed": computed,
                     "cpu_s": round(used, 3), "took_s": round(self._uptime() - started, 3),
                     "uptime_s": round(self._uptime(), 1)}
        t = self.totals
        self.totals = dict(t, previews=t["previews"] + 1, records_computed=t["records_computed"] + computed,
                           cpu_s=round(t["cpu_s"] + used, 3))

    def _compute(self, name, directory, layout, parts, numbers):
        """Pulse-compress the chosen records that are not kept yet. Returns (problem, computed, newest profile)."""
        if self._live != name or self._compressor is None:
            self._live, self._columns, self._compressor, self._profile = name, {}, None, (None, None)
            chirp = records.read_chirp(directory)
            if chirp is None:
                return "no readable chirp.bin", 0, None
            try:
                self._compressor = dsp.Compressor(chirp, layout.record_bytes // 8)
            except ValueError as e:
                return str(e), 0, None
        wanted = set(numbers)
        self._columns = {n: c for n, c in self._columns.items() if n in wanted}
        reader = records.Reader(directory, parts, layout.record_bytes)
        computed, profile = 0, None
        try:
            for number in numbers:
                if self._stop.is_set():
                    return "stopped", computed, None
                newest = number == numbers[-1]
                if number in self._columns and (not newest or self._profile[0] == number):
                    profile = self._profile[1] if newest else profile
                    continue
                raw = reader.read(number)
                if raw is None:
                    continue
                full = self._compressor.profile_db(raw)
                self._columns[number] = dsp.reduce_max(full, self.cfg["rows"])
                computed += 1
                if newest:
                    profile = full
                    self._profile = (number, full)
        finally:
            reader.close()
        if profile is None:
            return "the newest record could not be read", computed, None
        return "", computed, profile

    # ------------------------------------------------------------------ pruning

    def _prune(self, keep):
        """Delete the previews of collections that are not among `keep`, and temporary files left by a kill."""
        entries, _ = files.listing(self.previews, MAX_NAMES)
        keep = set(keep)
        for name, is_dir, _ in entries:
            if not is_dir or not files.collection_name(name):
                continue
            directory = os.path.join(self.previews, name)
            inside, _ = files.listing(directory, 1000)
            for file_name, sub_dir, _ in inside:
                leftover = file_name.startswith(".") and file_name.endswith(".tmp")
                if not sub_dir and (leftover or (name not in keep and file_name in image.OWN_FILES)):
                    try:
                        os.unlink(os.path.join(directory, file_name))
                    except OSError:
                        pass
            if name not in keep:
                try:
                    os.rmdir(directory)
                    self._final.discard(name)
                    self.totals = dict(self.totals, pruned=self.totals["pruned"] + 1)
                except OSError:
                    pass
