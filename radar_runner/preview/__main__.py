"""Run the preview service: .venv/bin/python -B -m radar_runner.preview [--local-config FILE]"""
import os
import sys

from ..common.service import run_service
from .service import Preview

if __name__ == "__main__":
    status = run_service(Preview)
    # The worker may still sit in a read of a drive that hangs: exit without waiting for it.
    sys.stdout.flush()
    sys.stderr.flush()
    os._exit(status)
