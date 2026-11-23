"""Run the web service: .venv/bin/python -B -m radar_runner.web [--local-config FILE]"""
import os
import sys

from ..common.service import run_service
from .service import Web

if __name__ == "__main__":
    status = run_service(Web)
    # A request thread may still sit in a read of a drive that hangs: exit without waiting for it.
    sys.stdout.flush()
    sys.stderr.flush()
    os._exit(status)
