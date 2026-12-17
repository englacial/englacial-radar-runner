# SORA Radar Operations Manual

Operations manual revision: DRAFT 0  
Last updated: 2026-11-23

This manual is for whoever operates the radar once it is built on the sled (see the setup manual): mostly remotely over SSH, with a technician on site who can use the power switch, the button and the lights. It describes the software as it stands on 2026-11-23. Parts that are planned but not built are marked **Not yet implemented**.

Details behind every section are in the repository (`~/englacial-radar-runner` on the unit): the `README.md` of each service, `setup/UPDATING.md`, and the unit's own notes in `docs/units/<hostname>/`.

## 1. What the system does by itself

Everything starts at boot and needs no internet.

| Service | Job |
|---|---|
| `radar-power` | Shuts the Pi down cleanly on the supercapacitor when main power is lost. The only thing that may power the Pi off |
| `radar-telemetry` | Logs the amplifier sensors, GPS, UPS and Pi readings |
| `radar-watcher` | Safety watcher: keeps the radar off (or stops it) when amplifier readings are bad or missing; resets the SDR if the amplifier is left enabled |
| `radar-manager` | Starts and stops collections on the button, a command or (optionally) GPS motion; drives the two lights |
| `radar-alerts` | Sends alerts and a summary at every boot to ntfy |

Losing power is the normal way the system is turned off. A power cycle is always safe.

## 2. A normal day

1. **Power on** (switch, or truck power). The red POWER light is on at once; the yellow READY light is solid within about two minutes.
2. About three minutes after boot a **boot summary** arrives by ntfy: how the last boot ended, free disk space, the last collection, any problems. A day without one is a sign of trouble.
3. **Start a collection**: button, or `radarctl start` (section 5). Yellow fades in and out for about 20 s (about 35 s on the first start after power-up), then green is on.
4. **Stop**: button, `radarctl stop`, or simply cut the power. A power cut while recording stops the radar within a second and keeps the data.
5. **Power off**: switch or truck power. Avoid powering off within 15 minutes of a power-on after a long time off (5 minutes if it ran recently): the capacitor needs to charge for the clean shutdown to work.

## 3. Front panel

| READY (yellow) | RUNNING (green) | State | A button press |
|---|---|---|---|
| Solid | Off | `ready` | Starts a collection |
| Fading in and out | Off | `starting` or `stopping` | While starting: cancels. While stopping: nothing |
| Off | On | `running` | Stops the collection |
| Fast blink | Off | `not_ready` (a check is not passing) or `fault` | Not ready: nothing. Fault, with the checks passing: clears it and starts |
| Off | Off | Booting, or shutting down after a power loss | Nothing |

A press counts at release, if held for 0.1 to 5 s and at least 1 s after the previous one. The button never powers the unit off.

## 4. Remote access and status

Over Tailscale, as user `englacial`:

```
ssh englacial@englacial-radar-1
radarctl status                 # state, fault, last run, turn-on check, each gate, the lights
alertctl status                 # link to ntfy, queue, active conditions, recent alerts
~/englacial-radar-runner/setup/check.py      # PASS/FAIL for the whole installation
```

`radarctl status` when all is well:

```
state:      ready
last run:   stopped (manual: stop by command)
turn-on:    check blocking; last: passed: ...
gates:
  telemetry ok
  watcher   ok
  power     ok
  data      ok  [955.2 GB free]
  sdr       ok  [USB 5-1, 5000 Mbit/s]
  config    ok
  orca      ok
  amp_safe  ok
```

When the state is `not_ready`, the gate that is not `ok` says why. More detail:

```
journalctl -u radar-manager -b          # or radar-watcher, -telemetry, -power, -alerts
python3 -m json.tool /run/radar-runner/user/telemetry.json    # latest sensor readings
python3 -m json.tool /run/radar-runner/user/watcher.json      # the safety watcher's judgement
cat /run/radar-runner/power.json                              # power service
```

**Keep the Pi quiet while the radar records.** Pulse loss is about 2 % on an idle Pi and rises steeply with processor load (8 to 30 % seen). Do not run tests, analysis or large copies during a collection.

> **Not yet implemented:** a web status page with telemetry plots and data previews (plan stage 10). Status is by SSH and alerts only.

## 5. Starting and stopping collections

```
radarctl start
radarctl stop [--wait]
radarctl toggle                 # exactly a button press
radarctl clear-fault
```

- The button and the commands behave the same. `stop` always works.
- A start while a gate is bad does nothing; fix the gate first.
- A run started by hand ends with a manual stop, a power cut, or after 14 hours.
- If a gate goes bad during a run (telemetry lost, safety trip, power loss, disk full), the radar stops and **resumes by itself** when the gate is good again, up to 5 times; then it faults.
- A failed start is retried after 10, 30 and 90 s; then it faults.

**GPS motion trigger.** Built but **off** (`manager.triggers.gps: false`) and not yet tried outdoors. When on, a collection starts after 20 s above 2 m/s and stops after 120 s below 0.5 m/s; loss of GPS fix changes nothing; after a manual stop it waits until the truck has next stopped. To turn it on, set `manager.triggers.gps: true` in `/etc/radar-runner/local.yaml` and restart the manager (section 7). Do this only after a supervised test drive.

### The turn-on check

Every start first transmits for 3 s at low power (`tx_gain` 40, about 9 mW) and looks for the direct signal between the antennas, to catch a disconnected antenna or a damaged cable. The result is in `radarctl status` (`turn-on:`) and in each collection.

- **Record only** (the field unit as shipped): a failure sets a flag on the collection and sends a low alert; the radar starts anyway.
- **Blocking**: a failure keeps the radar off (fault `turn_on_check`, fast blink, high alert). The next button press or `radarctl start` checks again.

The field unit ships with loose expected values that have never seen antennas. **After the first start in the field:**

1. Let the radar record for a minute, stop it, and verify by hand that the direct signal is where the antenna spacing and cables put it.
2. `~/miniforge3/envs/orca/bin/python tools/turn_on_check/measure.py <collection>`
3. Copy the block it prints into `/etc/radar-runner/local.yaml`, add `blocking: true` if wanted, and `sudo systemctl restart radar-manager`.

Repeat after any change to antennas, cables or the radar config. Use a level margin of 12 to 15 dB: the amplifier's gain in the cold is not known.

## 6. Safety

The amplifier has no hardware over-temperature cutoff. The safety watcher is the only protection, and it cannot remove the amplifier's power.

| Condition | What happens |
|---|---|
| Amplifier or case at 50 C | Warning alert |
| Amplifier or case at 55 C | Radar stopped, **urgent** alert. Clears below 50 C for 30 s; the run resumes |
| 28 V rail outside 26 to 30.5 V | Radar stopped, alert. Clears inside 26.5 to 30.0 V for 30 s |
| No amplifier readings for 3 s | Radar stopped until they return (readings are also absent for about 12 s after telemetry starts) |
| Amplifier enabled (above 0.5 A) for 5 s with no radar running | The watcher resets the SDR. If that does not help after 3 tries: **"AMPLIFIER STUCK ENABLED"**, urgent |

**Amplifier stuck enabled** (or "RESET TOOL CANNOT RUN"): about 70 W of heat in a closed case. If it does not clear, by hand: `tools/sdr_gpio_safe/amp_safe --timeout 30`. If that fails, **have a technician switch the unit off.**

**Running without amplifier telemetry** needs an explicit override, which survives reboots and marks every collection made with it:

```
radarctl override no-amp-telemetry on|off
```

Use it only when the sensors have failed and the risk is accepted; over-temperature protection is gone while it is on.

**Transmit power.** The software cap `manager.limits.max_tx_gain` is 70 (about 9 W peak on the field unit). It is per unit and tied to that unit's amplifier gain setting; do not raise it.

## 7. Changing settings

All of a unit's settings are in `/etc/radar-runner/` and are untouched by software updates. Copies as installed are in `docs/units/<hostname>/`; update them when you change something.

| File | Holds | Takes effect |
|---|---|---|
| `radar.yaml` | The radar config ORCA runs (frequency, chirp, `tx_gain`, presums) | At the next start. It is checked against the limits; a config that fails shows on the `config` gate |
| `local.yaml` | This unit's overrides of `config/radar-runner.yaml` (gain cap, turn-on check, triggers, thresholds) | After `sudo systemctl restart radar-<service>` |
| `power.toml` | Power service | After `sudo systemctl restart radar-power` |
| `secrets.yaml` | ntfy server, topic, token | After `sudo systemctl restart radar-alerts` |

The field unit ships at `tx_gain` 40 (about 9 mW). Full power is `tx_gain` 70: edit `RF0.tx_gain` in `radar.yaml` once the first field start has been verified. Stop any collection before restarting the manager (restarting it stops the radar).

## 8. Alerts

Alerts go to the ntfy topic in `secrets.yaml`, queued on disk while offline and sent when the link returns. They never contain positions.

| Priority | Examples |
|---|---|
| Urgent (breaks through do-not-disturb) | Over temperature; amplifier stuck enabled |
| High | Radar fault; data drive below 25 GB; safety watcher or power service not running |
| Default | Boot summary; 28 V trip; GPS without a fix for 10 min; radar not ready for 5 to 10 min; data drive below 200, 100, 50 GB; error rate above 5 % after a run |
| Low | Something is over; a failed run that will be retried; turn-on check failed (record only) |

At most 3 alerts of one kind per hour; the rest are counted and reported in one note.

```
alertctl status
alertctl queue
alertctl test --wait 60         # a test alert through the whole path
```

> **Not yet implemented:** alerts for missing PPS and for output drift; the late-command rate is only reported after a run, not during it.

## 9. Data

On the data drive (`/mnt/nvme`, a 1 TB drive labelled `radar-data`). Radar data is never written to the SD card.

```
/mnt/nvme/radar-runner/collections/b00042_s003_20261119T015500Z/
                                boot number, sequence within the boot, UTC start
    collection.json             what, when, why, how it ended, flags, turn-on check, GPS summary
    config.yaml, chirp.bin      what the radar was given
    rx_samps.bin.0, .1 ...      the data, in chunks
    uhd_stdout.log ...          the radar's output (needed for processing)
    gps_raw.ubx                 raw GPS observations for PPK
    turn_on_check/              the low-power run and its result
/mnt/nvme/radar-runner/telemetry/b00042/
                                sensor logs (CSV), one directory per boot
```

- Names stay unique and ordered even when the clock was wrong at boot (the Pi has no clock battery; the clock is set from GPS or the network).
- A collection whose `collection.json` says `"end": null` was cut off (power cut); its data is valid up to the last complete record.
- Flags in `collection.json` to look for: `turn_on_check_failed`, `turn_on_check_warning`, `no_amp_telemetry`, `no_raw_gps`, `killed`. With `radar.yaml` at `tx_gain` 40 every collection carries `turn_on_check_warning`; that is expected.
- Disk: alerts at 200, 100, 50 and 25 GB free. No start below 20 GB; a running collection stops below 5 GB. Nothing is ever deleted automatically.
- Rough data rate at presum 1000: 0.1 MB/s, about 3.5 GB per 10 hour day. Telemetry adds about 0.1 GB per day.
- Raw GPS to RINEX (on a laptop with RTKLIB): `convbin -r ubx -v 3.04 -od -os -oi -ot -ol -o gps_raw.obs -n gps_raw.nav gps_raw.ubx`. To check a log on the unit, **not during a collection**: `.venv/bin/python -B -m radar_runner.gpsraw check <collection>/gps_raw.ubx`. Raw GPS has only been tested indoors.

> **Not yet implemented:** automatic offload to a cloud bucket (plan stage 9). Until then data leaves the unit only by a manual copy over Tailscale (for example `rsync`), done while the radar is not recording. The effect of a copy during a collection has not been measured.

> **Not yet implemented:** GPS-timed radar records (PPS, plan stage 8). The PPS is wired to the SDR but not used: records carry the Pi's clock, which follows GPS to tens of milliseconds.

## 10. Power service

- A power loss stops the radar within a second; after about 10 s without power the Pi commits to shutting down and is off at about 14 s. Shorter outages ride through.
- If power returns in the last seconds of a power-off, the Pi can stay off until the next power cycle. A technician power cycle recovers it.
- **Boot-loop guard:** after 3 shutdowns in a row within 5 minutes of boot, the service stops shutting down (alert `boot_loop_guard`) and re-arms after 30 minutes of good power, or by hand:
  `cd ~/englacial-radar-runner && sudo /usr/bin/python3 -B -m power clear-guard && sudo systemctl restart radar-power`
- Disarm at once (no clean shutdown while it exists): `sudo touch /etc/radar-runner/power-disarm`. Remove the file to re-arm.
- Status: `cat /run/radar-runner/power.json` (`mode` should be `armed`), `journalctl -u radar-power -b`; the previous boot's shutdown: `journalctl -u radar-power -b -1`.

## 11. Software updates

A release is a git tag (`vYYYYMMDD.N`). With no collection running:

```
bin/radar-update status                  # where the unit is; changes nothing
sudo bin/radar-update to v20261201.1     # update; survives a dropped SSH session
sudo bin/radar-update rollback           # back to the release before
```

The last line says `DONE`, `ROLLED BACK` (the release did not verify; the unit runs what it ran before) or `NEEDS ATTENTION`. Then run `setup/check.py` and `radarctl status`. After a power cut during an update: `sudo bin/radar-update rollback`, then update again. The update never touches the power service, `/etc/radar-runner/` or the data. Full procedure, refusals and the rehearsal that must come before the first field use: `setup/UPDATING.md`.

## 12. Troubleshooting

| Symptom | Look at | Likely cause and action |
|---|---|---|
| No boot summary, no SSH | | No power, no Starlink, or the Pi stayed off after a power blip. Ask for a power cycle (off for 30 s) |
| Yellow fast blink, `not_ready` | `radarctl status` gates | `telemetry`/`watcher`: amplifier sensors missing or a safety trip (section 6). `data`: drive missing or full. `sdr`: SDR missing or on a USB 2 link (cable). `power`: main power loss in progress |
| Yellow fast blink, `fault` | `radarctl status` fault line | `turn_on_check`: antenna or cable; check connections, then press the button. `start_failures`, `resume_limit`, `restart_limit`, `start_limit`: read the journal, fix the cause, then button, `radarctl start` or `clear-fault`. `amp_unsafe`: the amplifier pin could not be confirmed safe; clears by itself once it is, or `radarctl clear-fault` (a button press does not clear it) |
| Radar keeps stopping and resuming | `journalctl -u radar-watcher -b` | Telemetry dropouts or a reading near a limit |
| "radar error rate high" | `uptime`, what else is running | Processor load during the run |
| "GPS: no fix" | `telemetry.json`, `sources.gps` | Antenna or sky view. The radar still runs; data lacks position. `setup/check.py --receiver` checks the receiver's settings |
| "sensor logs not on the data drive" | `findmnt /mnt/nvme` | Data drive not mounted; logs go to the SD card meanwhile and no collection can start |
| A service is not running | `systemctl status radar-<service>` | systemd restarts it by itself; if it keeps failing, read its journal. A restart of the manager clears any fault |
| Unit will not boot | | Swap in the spare pre-flashed MicroSD card from the tools kit, then bring it up to date (`docs/units/englacial-radar-1/README.md`) |

Stop everything, in order of escalation: `radarctl stop`; `sudo systemctl stop radar-manager`; `tools/sdr_gpio_safe/amp_safe --timeout 30` if the amplifier stays enabled; the power switch.
