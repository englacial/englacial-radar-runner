"""A test rig for the preview service: collections with synthetic radar records in a temporary
directory. Nothing here touches the data drive, the radar or the installed services."""
import array
import copy
import hashlib
import json
import os
import random

from radar_runner.common import config as C
from radar_runner.common import status as S
from radar_runner.common.sdnotify import Notifier
from radar_runner.preview.service import Preview

BOOT_OLD, BOOT_NOW = "11111111-aaaa-4aaa-8aaa-000000000001", "22222222-bbbb-4bbb-8bbb-000000000002"
SAMPLES, CHIRP = 256, 64            # samples per record and in the chirp
RECORD = SAMPLES * 8
CONFIG = """\
GENERATE: {sample_rate: 1000000.0}
RF0: {rx_rate: 1000000.0, tx_rate: 1000000.0}
RF1: {rx_rate: 1000000.0, tx_rate: 1000000.0}
CHIRP: {tx_duration: 6.4e-05, rx_duration: 2.56e-04, pulse_rep_int: 0.001, num_presums: 100}
"""


def chirp():
    rng = random.Random(7)
    return [complex(rng.uniform(-1, 1), rng.uniform(-1, 1)) for _ in range(CHIRP)]


def to_bytes(values):
    flat = array.array("f")
    for v in values:
        flat.append(v.real)
        flat.append(v.imag)
    return flat.tobytes()


def record(delay, amplitude=0.01, noise=1e-5, seed=0):
    """One record: noise, and the chirp at `delay` with `amplitude`."""
    rng = random.Random(seed)
    x = [complex(rng.gauss(0, noise), rng.gauss(0, noise)) for _ in range(SAMPLES)]
    for i, c in enumerate(chirp()):
        x[delay + i] += amplitude * c
    return to_bytes(x)


def tree(root):
    out = {}
    for directory, dirs, names in os.walk(root):
        for name in dirs + names:
            path = os.path.join(directory, name)
            st = os.lstat(path)
            digest = ""
            if os.path.isfile(path) and not os.path.islink(path):
                with open(path, "rb") as f:
                    digest = hashlib.md5(f.read()).hexdigest()
            out[os.path.relpath(path, root)] = (st.st_mode, st.st_size if digest else 0, st.st_mtime_ns, digest)
    return out


class Rig:
    def __init__(self, tmp_path, **changes):
        self.tmp = tmp_path
        self.data, self.run_dir = tmp_path / "data", tmp_path / "run"
        for d in (self.data / "collections", self.run_dir):
            d.mkdir(parents=True, exist_ok=True)
        self.changes = changes
        self.service = None

    def config(self):
        cfg = copy.deepcopy(C.DEFAULTS)
        cfg["paths"].update(run_dir=str(self.run_dir), state_dir=str(self.tmp / "state"))
        cfg["preview"].update(enabled=True, data_root=str(self.data), data_mount="-", window_s=30.0)   # every record
        cfg["preview"].update(self.changes)
        return cfg

    def start(self):
        self.service = Preview(self.config(), boot_id=BOOT_NOW, notifier=Notifier({}),
                               status=S.StatusWriter(str(self.run_dir / "preview.json")))
        return self.service

    def step(self):
        if self.service is None:
            self.start()
        self.service.step()
        return self.service.snapshot()

    def collection(self, name, files=None, in_progress=False, meta=None, config=CONFIG, with_chirp=True):
        d = self.data / "collections" / name
        d.mkdir(parents=True, exist_ok=True)
        body = {"name": name, "boot_id": BOOT_NOW if in_progress else BOOT_OLD,
                "data": {"file": "rx_samps.bin", "record_bytes": RECORD},
                "end": None if in_progress else {"how": "stopped"}}
        body.update(meta or {})
        (d / "collection.json").write_text(json.dumps(body))
        if config is not None:
            (d / "config.yaml").write_text(config)
        if with_chirp:
            (d / "chirp.bin").write_bytes(to_bytes(chirp()))
        for file_name, content in (files or {}).items():
            (d / file_name).write_bytes(content)
        return d

    def out(self, name):
        return self.data / "previews" / name

    def info(self, name):
        return json.loads((self.out(name) / "preview.json").read_text())
