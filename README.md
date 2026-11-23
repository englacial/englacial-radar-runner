# englacial-radar-runner

The radar manager for the truck-towed radio echo sounder: everything on the Pi
except the radar acquisition code itself (`~/orca`). Plan and stages:
`20261118-radar-runner-implementation-plan.md`. Current hardware: `HARDWARE_CONFIG.md`.

## Layout

| Path | What |
|---|---|
| `power/`, `config/power.toml`, `systemd/radar-power.service` | Power service (stage 1). Standard library only, run as root by `/usr/bin/python3`; independent of everything below. See `power/README.md` |
| `radar_runner/common/` | Shared code for all other services: status files, config, logging, systemd notification, the service loop |
| `radar_runner/common/bootcount.py` | The boot counter used in names that must stay unique and ordered without a clock |
| `radar_runner/telemetry/`, `systemd/radar-telemetry.service` | Telemetry service (stage 2): OLA, Pi, UPS and GPS readings logged and published. See `radar_runner/telemetry/README.md` |
| `radar_runner/watcher/`, `systemd/radar-watcher.service` | Safety watcher (stage 3): amplifier limits, stops the radar, resets the SDR GPIO; independent of the radar manager. See `radar_runner/watcher/README.md` |
| `tools/sdr_gpio_safe/` | The SDR GPIO reset tool and its wrapper `amp_safe`. See its `README.md` |
| `radar_runner/manager/`, `systemd/radar-manager.service`, `bin/radarctl`, `bin/radar-manager-stop-hook` | Radar manager (stage 4): triggers, gates, config limits, ORCA runner, button and LEDs, `radarctl`. Installed but not enabled by `setup.sh`. See `radar_runner/manager/README.md` |
| `radar_runner/alerts/`, `systemd/radar-alerts.service`, `bin/alertctl` | Alerts (stage 5): reads the other services' status files and event logs, queues alerts on disk, sends them to ntfy; a summary at every boot. Read only. See `radar_runner/alerts/README.md` |
| `radar_runner/offload/`, `systemd/radar-offload.service`, `bin/offloadctl` | Offload (stage 9): finished data files go to the cloud bucket with rclone, checked against the bucket's listing and recorded on the data drive; nothing is deleted. Installed, and off until `offload.enabled` is set. See `radar_runner/offload/README.md` |
| `radar_runner/web/`, `systemd/radar-web.service` | Web (stage 10): the read-only status page on port 8080: state, collections, telemetry plots, warnings. GET and HEAD only, no password: the network is its protection. See `radar_runner/web/README.md` |
| `radar_runner/preview/`, `systemd/radar-preview.service` | Preview (stage 10): small images of the newest radar records for the status page, at the lowest priority. Installed, and off until `preview.enabled` is set after its bench test. See `radar_runner/preview/README.md` |
| `radar_runner/example.py` | A minimal service to copy. Not installed |
| `config/radar-runner.yaml` | Settings of those services, with every default |
| `setup/` | System setup: `setup.sh`, `check.py`, `SYSTEM_CHANGES.md`, the files it installs (`files/`), version pins (`pins.toml`), and the Python environment tools |
| `bin/radar-update`, `setup/update.py`, `setup/UPDATING.md` | Field updates: bring a unit to a tagged release, verify it, and go back. Tests in `tests/common/test_update.py` |
| `tests/power/` | Power service tests (unittest) |
| `tests/common/` | Tests of the shared code and of `setup.sh` (pytest) |
| `tests/telemetry/` | Telemetry service tests (pytest), with a recorded OLA session in `data/` |
| `tests/watcher/` | Safety watcher tests (pytest): injected readings, a stand-in reset tool, stand-in radar processes |
| `tests/manager/` | Radar manager tests (pytest), with stand-ins for ORCA and the reset tool in `fake_orca/` |
| `tests/alerts/` | Alerts tests (pytest), with a stand-in ntfy server on 127.0.0.1 (`fake_ntfy.py`) |
| `tests/offload/` | Offload tests (pytest), with a stand-in rclone that only creates and lists (`fake_rclone.py`), and the real rclone against a directory |
| `tests/web/`, `tests/preview/` | Web and preview tests (pytest): synthetic status files, data trees and radar records, a server on 127.0.0.1 |
| `docs/orca-proposals/` | What works with ORCA unchanged, and the patches proposed for ORCA |
| `.venv/`, `wheelhouse/` | Python environment and the wheels it is built from. Not in git |

## Python environment

All services except the power service run on `.venv`, built by
[uv](https://docs.astral.sh/uv/) from `uv.lock` on the system's Python 3.12.
The code runs from the checkout; nothing is installed for the repository itself.

```
setup/build_venv.sh        # build or repair .venv from wheelhouse/; no internet, no root
```

Do not use `uv sync` or `uv run`: they fetch from the internet. To change a
dependency (needs internet): edit `pyproject.toml`, then

```
uv lock --python /usr/bin/python3
setup/fetch_wheels.py      # download the locked wheels, verified against uv.lock
setup/build_venv.sh
```

and commit `pyproject.toml` and `uv.lock`. `wheelhouse/` is not in git: copy it
between units, or run `setup/fetch_wheels.py` while online.

## Tests

```
/usr/bin/python3 -B -m unittest       # power service only, as it runs in the field
.venv/bin/python -B -m pytest         # everything
```

No test touches the hardware, the installed services or the system
configuration; none can power the Pi off.

## System setup

```
setup/setup.sh --dry-run    # what would change; no root needed
tmux                        # so that a dropped SSH session does not interrupt the next command
sudo setup/setup.sh         # apply; safe to run again, also after an interruption
sudo reboot
setup/check.py              # PASS/FAIL per item; also after every update, and to compare two systems
```

What each change is, why, and how to revert it: `setup/SYSTEM_CHANGES.md`,
which also lists the three bench tests that must follow enabling the hardware
watchdog. The script's last two steps install chrony and fake-hwclock in place of
systemd-timesyncd, and rclone for the offload (they need the internet; every
other step works without).

## Writing a service

See the top of `radar_runner/common/service.py` and `radar_runner/example.py`.
Add its settings as a new section in `radar_runner/common/config.py` and
`config/radar-runner.yaml`. Each service publishes
`/run/radar-runner/user/<name>.json` and reads the others with
`radar_runner.common.status.read_status`, which reports a file that is old,
missing or damaged without raising. Services run as user `englacial` and write
only inside `/run/radar-runner/user` and `/var/lib/radar-runner/user`; the
parent directories belong to root and hold only the power service's files
(`/run/radar-runner/power.json`, readable by everyone).
