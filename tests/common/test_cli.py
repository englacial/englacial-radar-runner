"""The command-line tools end quietly when the reader of their output has gone (radar_runner/common/cli.py)."""
import inspect
import os
import subprocess
import sys

import pytest

from radar_runner.common import cli

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
SYSTEM_PYTHON = ["/usr/bin/python3", "-B", "-E", "-s"]          # as bin/radar-update and bin/radarctl start them
TOOLS = {
    "radar-update": SYSTEM_PYTHON + [os.path.join(REPO, "setup", "update.py")],
    "radarctl": SYSTEM_PYTHON + [os.path.join(REPO, "radar_runner", "manager", "radarctl.py")],
    "alertctl": [sys.executable, "-B", "-m", "radar_runner.alerts.ctl"],
    "offloadctl": [sys.executable, "-B", "-m", "radar_runner.offload.ctl"],
}


def run_tool(name, *args, **kwargs):
    return subprocess.run(TOOLS[name] + list(args), stderr=subprocess.PIPE, text=True, timeout=60,
                          env=dict(os.environ, PYTHONPATH=REPO), **kwargs)


@pytest.mark.parametrize("name", sorted(TOOLS))
def test_a_closed_output_pipe_ends_the_tool_without_a_traceback(name):
    read_end, write_end = os.pipe()
    os.close(read_end)                      # `tool --help | head` after head has gone
    try:
        p = run_tool(name, "--help", stdout=write_end)
    finally:
        os.close(write_end)
    assert (p.returncode, p.stderr) == (cli.PIPE_CLOSED, "")


@pytest.mark.parametrize("name", sorted(TOOLS))
def test_with_a_reader_the_tool_ends_as_before(name):
    p = run_tool(name, "--help", stdout=subprocess.PIPE)
    assert p.returncode == 0 and p.stderr == "" and p.stdout.startswith("usage: " + name)
    p = run_tool(name, "no-such-command", stdout=subprocess.PIPE)
    assert p.returncode == 2 and "usage: " + name in p.stderr


def test_a_broken_pipe_that_is_not_the_output_stays_an_error():
    def main():
        raise BrokenPipeError(32, "Broken pipe")        # as from a socket whose other end has closed
    with pytest.raises(BrokenPipeError):
        cli.run(main)


def test_other_errors_and_exit_codes_pass_through():
    with pytest.raises(SystemExit) as e:
        cli.run(lambda: 3)
    assert e.value.code == 3
    with pytest.raises(ZeroDivisionError):
        cli.run(lambda: 1 // 0)


def test_radarctl_has_the_same_code_as_a_copy():
    # radarctl imports nothing from this repository, so it carries its own copy.
    with open(os.path.join(REPO, "radar_runner", "manager", "radarctl.py")) as f:
        radarctl = f.read()
    assert inspect.getsource(cli.stdout_reader_gone) in radarctl
    body = inspect.getsource(cli.run).split('"""', 2)[2].replace("PIPE_CLOSED", str(cli.PIPE_CLOSED))
    assert body in radarctl
