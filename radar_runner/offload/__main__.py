"""Run the offload service: .venv/bin/python -B -m radar_runner.offload [--local-config FILE]"""
import os
import sys

from ..common.service import run_service
from .service import Offload

if __name__ == "__main__":
    status = run_service(Offload)
    # The record is on the drive by now. The worker may still sit in a read of a drive that
    # hangs: exit without waiting for it.
    sys.stdout.flush()
    sys.stderr.flush()
    os._exit(status)
