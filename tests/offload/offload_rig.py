"""A test rig for the offload service: a data tree, a "bucket" directory and the stand-in rclone, all
in a temporary directory, with a simulated clock. Nothing here touches the installed services, the
data drive, the real bucket or the network."""
import copy
import hashlib
import json
import os

from radar_runner.common import config as C
from radar_runner.common import status as S
from radar_runner.common.sdnotify import Notifier
from radar_runner.offload.service import Offload

HERE = os.path.dirname(os.path.abspath(__file__))
FAKE_RCLONE = os.path.join(HERE, "fake_rclone.py")
BOOT_OLD, BOOT_NOW = "11111111-aaaa-4aaa-8aaa-000000000001", "22222222-bbbb-4bbb-8bbb-000000000002"
UNIT = "test-unit"


class Clock:
    def __init__(self, uptime=1000.0, wall=1795120000.0):
        self.up, self.wall_s = uptime, wall

    def uptime(self):
        return self.up

    def wall(self):
        return self.wall_s

    def advance(self, seconds):
        self.up += seconds
        self.wall_s += seconds


def md5(data):
    return hashlib.md5(data).hexdigest()


def tree(root):
    """Every file and directory under `root` with what identifies its content and state."""
    out = {}
    for directory, dirs, names in os.walk(root):
        for name in dirs + names:
            path = os.path.join(directory, name)
            st = os.lstat(path)
            content = ""
            if os.path.isfile(path) and not os.path.islink(path):
                with open(path, "rb") as f:
                    content = md5(f.read())
            out[os.path.relpath(path, root)] = (st.st_mode, st.st_size if content else 0, st.st_mtime_ns, content)
    return out


class Rig:
    def __init__(self, tmp_path, monkeypatch, **changes):
        self.tmp = tmp_path
        self.data = tmp_path / "data"
        self.bucket = tmp_path / "bucket"
        self.run_dir, self.control = tmp_path / "run", tmp_path / "control"
        for d in (self.data / "collections", self.data / "telemetry", self.bucket, self.run_dir, self.control):
            d.mkdir(parents=True, exist_ok=True)
        self.clock = Clock()
        self.changes = changes
        self.service = None
        monkeypatch.setenv("FAKE_RCLONE_DIR", str(self.control))

    # ---- the service

    def config(self):
        cfg = copy.deepcopy(C.DEFAULTS)
        cfg["paths"].update(run_dir=str(self.run_dir), state_dir=str(self.tmp / "state"))
        o = cfg["offload"]
        o.update(enabled=True, data_root=str(self.data), data_mount="-", remote=str(self.bucket), unit_name=UNIT,
                 settle_s=60.0, scan_interval_s=30.0, retry_s=30.0, retry_max_s=240.0, link_check_interval_s=0.0)
        o["rclone"]["command"] = FAKE_RCLONE
        for key, value in self.changes.items():
            section, _, name = key.rpartition(".")
            (o[section] if section else o)[name] = value
        return cfg

    def start(self, boot_id=BOOT_NOW, **changes):
        self.changes.update(changes)
        self.service = Offload(self.config(), wall=self.clock.wall, uptime=self.clock.uptime, boot_id=boot_id,
                               hostname="host-name", notifier=Notifier(environ={}))
        return self.service

    def run(self, seconds=200.0, step_s=5.0, until=None):
        """Let the worker work for `seconds` of simulated time (each rclone run is a real, short process),
        or until the service is asked to stop or `until()` is true."""
        end = self.clock.up + seconds
        while self.clock.up < end and not self.service._stop.is_set() and not (until and until()):
            wait = self.service.step()
            self.clock.advance(min(max(wait, 0.1), step_s) if wait else 0.01)
        return self.service.snapshot()

    def mode(self, word):
        (self.control / "mode").write_text(word)

    def calls(self, command=None):
        path = self.control / "calls.jsonl"
        if not path.exists():
            return []
        calls = [json.loads(line) for line in path.read_text().splitlines()]
        return [c for c in calls if command is None or c["argv"][0] == command]

    @property
    def remote(self):
        return self.bucket / UNIT

    def record_lines(self):
        path = self.data / "offload" / "offloaded.txt"
        return path.read_text().splitlines() if path.exists() else []

    # ---- data

    def collection(self, name, files, end=True, boot_id=BOOT_OLD, meta=True):
        d = self.data / "collections" / name
        d.mkdir(parents=True, exist_ok=True)
        if meta:
            (d / "collection.json").write_text(json.dumps({"name": name, "boot_id": boot_id,
                                                           "end": {"how": "stopped"} if end else None}))
        for rel, data in files.items():
            (d / rel).parent.mkdir(parents=True, exist_ok=True)
            (d / rel).write_bytes(data)
        return d

    def telemetry(self, boot, files, boot_id=BOOT_OLD):
        d = self.data / "telemetry" / f"b{boot:05d}"
        d.mkdir(parents=True, exist_ok=True)
        if boot_id:
            (d / ".boot_id").write_text(boot_id + "\n")
        for name, data in files.items():
            (d / name).write_bytes(data)
        return d

    def manager_status(self, state):
        S.StatusWriter(str(self.run_dir / "manager.json"), wall=self.clock.wall, uptime=self.clock.uptime,
                       boot_id=BOOT_NOW).write({"state": state})
