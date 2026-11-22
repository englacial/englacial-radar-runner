# Unit `englacial-radar-2`: installed settings and setup state

Bench-top unit, set up on 2026-11-21 and 2026-11-22 from the card image of `englacial-radar-1`
(`setup/NEW_UNIT.md`, `LAB_UNIT_CARD.md`), with this repository at 46d6362 and ORCA at 9daf78f.
The hardware is described in `HARDWARE_CONFIG.md` in this directory.

The files here are copies of this unit's settings as installed on 2026-11-22 (checked with `diff`
against `/etc/radar-runner/`):

| File | Installed as | What it holds |
|---|---|---|
| `radar.yaml` | `/etc/radar-runner/radar.yaml` | The radar config, the same as the first unit's: `tx_gain` 40 (about +9 dBm at the amplifier output) |
| `local.yaml` | `/etc/radar-runner/local.yaml` | The `tx_gain` cap of 70; the turn-on check on, blocking, with bounds from this unit's loopback |
| `power.toml` | `/etc/radar-runner/power.toml` | The power service, armed; identical to the first unit's |

`/etc/radar-runner/secrets.yaml` came with the card: alerts go to the same ntfy topic as the
first unit.

## Measured on this unit

Amplifier gain is set by a potentiometer on the VVA line, 3.488 V (2026-11-21). Peak chirp power
at the amplifier output, from the ZX47-40 detector on the scope, taking the nominal 43.3 dB
between amplifier and detector (±1 dB; ±2 dB at 43):

| `tx_gain` | Output | Loopback peak in the data | Collection |
|---|---|---|---|
| 40 | about +9 dBm (not measured, extrapolated) | -45.9 to -46.2 dB | turn-on checks |
| 43 | +11.7 dBm | -42.5 dB | `b00004_s002_20261121T040830Z` |
| 55 | +23.6 dBm | -30.6 dB | `b00005_s001_20261122T015900Z` |
| 60 | +28.7 dBm | -25.9 dB | `b00005_s002_20261122T021100Z` |
| 66 | +35.0 dBm | -19.8 dB | `b00005_s003_20261122T021700Z` |
| 70 | +39.1 dBm (about 8.1 W) | -15.9 dB | `b00005_s004_20261122T022930Z` |

- Linear, no compression up to 70. 0.5 to 0.7 dB below the first unit at the same `tx_gain`.
- Loopback peak at sample 90.14 to 90.18, 15.09 samples after the leakage at about 75.07. Raw
  maximum 0.193 of full scale at 70.
- 12 V input: +0.38 to +0.42 A while pulsing at every gain; maximum instantaneous 2.36 A; bus
  minimum 13.58 V. No enable or RF outside the pulsing in any run.
- Amplifier telemetry: 27.9 V, 0.168 A idle, 0.26 to 0.31 A pulsing.
- Pulses lost to late commands: 1.7 to 3.9 % per run (first unit about 2.4 %). The 3.9 % was the
  run at 60 and is not explained.
- The RF channel on the scope is 76.6 dB below the amplifier nominally; the levels suggest the
  "30 dB" attenuator is nearer 33.5 dB. Not checked.

## State of the `setup/NEW_UNIT.md` list

Done:

- Tailscale, data drive (by label), GPS receiver, bootloader check.
- Amplifier gain measured (above); cap and resting `tx_gain` as on the first unit.
- Turn-on check enabled and blocking; passed on every start since.
- Power service armed, after two monitor-only pulls and one armed pull (COMMIT at 8.2 s, power
  off, rebooted by itself, no filesystem errors).
- `setup/check.py`: 147 pass, no FAIL (after arming).

Not done:

- Amplifier current calibration (needs a clamp meter at the bench).
- Test alert (`alertctl test --wait 60`), and the decision whether this unit keeps the first
  unit's ntfy topic.
- The three watchdog tests.
- The rest of the power tests: 24 h soak, 20 shutdowns, fault and boot-loop tests.
- The HIL fixture named in `HARDWARE_CONFIG.md` is not updated for this chain.
- A fixed VVA divider in place of the potentiometer, if the gain is to be locked like the first
  unit's.
- This unit's SSH key is refused by GitHub, so `git fetch` fails: it is not confirmed that
  46d6362 and ORCA 9daf78f are the latest pushed. Nothing from this setup is committed
  (`HARDWARE_CONFIG.md` edits, `docs/units/englacial-radar-2/`, `hardware_reference/`).

## Problems met during setup

- The SDR first enumerated on USB 2 (480 Mbit/s): the radar stalled at the FPGA load and the
  manager faulted `amp_unsafe`. A new USB cable fixed it. The link speed is only known after the
  firmware load: `uhd_find_devices` (with `LD_LIBRARY_PATH=~/uhd-patched-gpio/lib`) loads it.
- The TMP117 case sensor was unplugged at first; the watcher needs it.
