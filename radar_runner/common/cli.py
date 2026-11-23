"""For the command-line tools: an output pipe that closes ends the tool quietly.

`offloadctl list | head` closes the tool's standard output while it still
prints. Python then raises BrokenPipeError, at a print or at its own flush
when it exits, and shows a traceback. `run` ends the tool with status 141
instead, the status of a program ended by SIGPIPE. Every other error is left
as it is, also a broken pipe that is not the standard output (a socket).

Standard library only. radar_runner/manager/radarctl.py has a copy, because
it imports nothing from this repository.
"""
import os
import select
import sys

PIPE_CLOSED = 141           # 128 + SIGPIPE, as the shell reports a program that the signal ended


def stdout_reader_gone():
    try:
        poll = select.poll()
        poll.register(sys.stdout.fileno(), 0)
        return bool(poll.poll(0))       # an error or a hang-up is reported without being asked for
    except (OSError, ValueError):
        return False


def run(main):
    """sys.exit(main()), quiet when the reader of the standard output has gone."""
    try:
        try:
            code = main()
        except SystemExit as e:     # argparse after --help: its text may not be written yet
            code = e.code
        sys.stdout.flush()
    except BrokenPipeError:
        if not stdout_reader_gone():
            raise
        try:        # nothing more can go to stdout; keep Python's own flush at exit from failing too
            os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())
        except (OSError, ValueError):
            pass
        code = PIPE_CLOSED
    sys.exit(code)
