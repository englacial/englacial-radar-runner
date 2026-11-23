"""The link log: one CSV row per rclone run, next to the sensor logs and in their format.

    <data_root>/telemetry/b00042/offload_b00042_00001_20261123.csv

    time_utc,uptime_s,op,result,bytes,seconds,bytes_per_s,bwlimit,pending_files,pending_bytes,file

`op` is `upload`, `list` (a directory listing before or after an upload) or
`probe` (one listing request while there is nothing to upload, so that the
link's availability is on record all the time). `result`: `ok`; `offline` or
`timeout` (no answer); `refused` (the bucket answered and said no); `failed`;
`stopped`. For uploads `bytes`, `seconds` and `bytes_per_s` give the achieved
rate, rclone's start and the bucket's answer included; it cannot be above
`bwlimit`.

The telemetry service owns the boot directories: this file goes into the one
that carries this boot's ID, and nowhere while that does not exist. A new file
at every start of the service and at every change of the UTC date; a file is
never opened twice (radar_runner/telemetry/csvlog.py). Rows are rare, so each
is written at once and none is synced: a power cut loses the last seconds, and
the last line may be torn like in any sensor log.
"""
import os

from radar_runner.telemetry.csvlog import MARKER, TIME_COLUMNS, _BOOT_DIR, _NAME, format_row

SOURCE = "offload"
COLUMNS = ("op", "result", "bytes", "seconds", "bytes_per_s", "bwlimit", "pending_files", "pending_bytes", "file")


class LinkLog:
    def __init__(self, telemetry_root, boot_id):
        self.root, self.boot_id = telemetry_root, boot_id
        self.path = ""
        self.error = ""
        self.rows = 0
        self._fd = None
        self._date = None

    def _boot_dir(self):
        """This boot's directory, made by the telemetry service; None while there is none."""
        if not self.boot_id:
            return None
        for name in sorted(os.listdir(self.root), reverse=True):
            if _BOOT_DIR.match(name):
                try:
                    with open(os.path.join(self.root, name, MARKER)) as f:
                        if f.read(200).strip() == self.boot_id:
                            return os.path.join(self.root, name)
                except OSError:
                    continue
        return None

    def _open(self, date):
        directory = self._boot_dir()
        if directory is None:
            raise FileNotFoundError(2, "no sensor log directory of this boot yet", self.root)
        boot = os.path.basename(directory)
        seqs = [int(m.group("seq")) for m in map(_NAME.match, os.listdir(directory))
                if m and m.group("source") == SOURCE]
        seq = max(seqs, default=0) + 1
        while True:
            path = os.path.join(directory, f"{SOURCE}_{boot}_{seq:05d}_{date}.csv")
            try:
                fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_APPEND, 0o644)
                break
            except FileExistsError:
                seq += 1
        os.write(fd, (",".join(TIME_COLUMNS + COLUMNS) + "\n").encode())
        self._fd, self._date, self.path = fd, date, path

    def close(self):
        if self._fd is not None:
            try:
                os.close(self._fd)
            except OSError:
                pass
        self._fd = None

    def write(self, wall, uptime, values):
        """One row; `values` in the order of COLUMNS. Never raises: a row that cannot be written is dropped."""
        try:
            date, line = format_row(values, wall, uptime)
            if self._fd is None or date != self._date:
                self.close()
                self._open(date)
            os.write(self._fd, line)
            self.rows += 1
            self.error = ""
        except OSError as e:
            self.close()
            self.error = f"{e.strerror}" + (f": {e.filename}" if e.filename else "")
