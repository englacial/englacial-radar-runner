# Preview: small images of the radar data (stage 10)

A low-priority service that makes two small images of the newest radar records
for the status page (`radar_runner/web/README.md`), to answer one question from
a distance: does the data look right?

    <data_root>/previews/<collection>/echogram.png   fast time (down) against record (right)
    <data_root>/previews/<collection>/trace.svg      the newest record: power against fast time
    <data_root>/previews/<collection>/preview.json   what the two show

**It is off by default** (`preview.enabled: false`: the service runs, says
`disabled` and does nothing). The plan requires that previews do not raise the
radar's late-command rate above the baseline. That has not been measured:
"Enabling" below is the bench procedure.

It owns nothing. It reads the collections and never writes into one: its
images go to `previews/`, beside `collections/`, which the offload does not
upload. No unit depends on `radar-preview.service`.

| File | What |
|---|---|
| `records.py` | Which records may be read (whole ones, in closed files), and reading them |
| `dsp.py` | Pulse compression of one record, standard library only |
| `image.py` | The PNG and SVG writers, and the atomic write |
| `service.py` | The service: a worker thread, one round every `interval_s` |

## What the images show

Each record is pulse-compressed: correlated with the transmitted chirp
(`chirp.bin` of the collection), as power in dB relative to the chirp. This is
the same quantity as ORCA's `postprocessing/processing.py` `pulse_compress`
and the turn-on check compute (`tools/turn_on_check/measure.py`): a record that
is the chirp at amplitude a gives 20 log10(a) at its delay.

* **Echogram.** One column per record, oldest left; delay (fast time)
  downwards from the start of the receive window; brighter is stronger. Black
  is the median level of the image (the noise), white its strongest value;
  both are in `preview.json` (`black_db`, `white_db`). The direct signal from
  the antenna is the bright horizontal line near the top; reflections are
  below it. A line that fades, moves or vanishes, columns of noise, or bands
  across all delays are what to look for.
* **Trace.** The newest record, power against delay, with a dashed line at the
  strongest arrival, which is the direct antenna signal in normal operation
  (`strongest_sample`, `strongest_db` in `preview.json`). Where the turn-on
  check of the collection found the direct signal is given beside it
  (`turn_on_check_direct_sample`): the two should agree to within a sample.

No averaging is done beyond the radar's own presumming, and nothing is judged:
the service draws, people look. It is not the in-run check of the direct
signal that the plan mentions; the numbers in `preview.json` could feed one.

## Which records are read

The record format is the radar's (`radar_runner/manager/collection.py`):
`rx_samps.bin.0`, `.1`, ... hold records of a fixed size one after the other,
complex float32. The size is computed from the collection's derived
`config.yaml` with the manager's own arithmetic (`manager/limits.py`
`record_bytes`) and must agree with `collection.json` (`data.record_bytes`);
if not, there is no preview and `preview.json` says why.

* **A collection in progress** (the newest, of this boot, `collection.json`
  without an `end`): only closed files are read. The radar writes the file with
  the highest number; it is read only while it is the only one, and then only
  whole records before the size it has at that moment. So during the first
  data file the preview follows the radar by one round; after that it shows
  the data up to the last closed file, which is up to one data file behind
  (`manager.data.chunk_max_s`, one hour, or `chunk_mb`, whichever comes first).
* **A collection that is over** (an `end`, or made in another boot): every
  file, whole records only, once. `preview.json` then says `"final": true` and
  the collection is not looked at again. One such collection per round, newest
  first, among the newest `preview.keep`.

For a collection in progress the echogram covers the last `window_s` (10 min),
for a finished one all of it, with at most `columns` (300) records, evenly
spaced: every n-th record, n fixed for the collection, so the records chosen
in one round are chosen again in the next and each is computed once.

## Cost, and why it is written this way

The service's Python environment has no numpy, and none is added. The choice
was between the standard library and running this service on the `orca`
environment's Python (which has numpy, and which the manager already runs for
the chirp and the turn-on check analysis). Measured on the lab unit (Pi 5,
2026-11-23), records of 2352 samples, chirp of 728:

| | Processor time |
|---|---|
| One record, standard library (a fast Fourier transform written in Python) | 20 ms |
| One record, direct correlation in Python (estimate: 1.2 million multiplications) | about 1 s |
| 200 records, numpy in the `orca` environment | 55 ms, after 350 ms to load numpy once |
| **One preview in a running collection** (15 new records in 30 s at 5 records/s, images written) | **0.4 s** |
| A round with nothing new | 6 ms |
| The first preview after a start in mid-collection, or of a finished collection (up to 300 records) | 1 to 6 s, once |

The standard library was chosen. 0.4 s in 30 s is 1.3 % of one of the four
cores, at the lowest priority; numpy would bring that to about 0.1 s, but puts
a second, long-running service on an environment that has no lock file and
another Python version (3.14 against 3.12), for a gain that the unit's
`CPUQuota=10%` already bounds. If the bench test below shows an effect on the
radar, the first step is a longer `interval_s`, not numpy.

The unit file keeps the service last in line: `Nice=19`, `CPUWeight=10`,
`CPUQuota=10%` (a 6 s job is spread over a minute), idle I/O class,
`MemoryMax=200M`. The data it reads was written seconds to minutes ago and is
normally still in memory; at most `max_read_mb` (16 MB) is read per preview.

## What is written, and power cuts

Three files per collection, each written under a temporary name and renamed
over the old one: a reader sees the old image or the new one, never a part.
An echogram is at most `columns` by `rows` pixels (300 by 400, tens of kB), a
trace about 12 kB. Previews are kept for the newest `keep` (50) collections;
older ones are deleted (only this service's own three files and its leftover
temporary files; a directory with anything else in it stays).

The files are not synced to the drive: a sync can force a journal commit that
carries the radar's data with it (the same concern as in
`telemetry/csvlog.py`), and a preview is not worth that. After a power cut an
image can therefore be empty or cut short. Nothing depends on it: the web
service serves an image only if it is whole, and a collection whose
`preview.json` does not say `final` is done again after the boot.

## Settings

`preview` in `config/radar-runner.yaml`; changes for one unit go in
`/etc/radar-runner/local.yaml`, then `sudo systemctl restart radar-preview`.

| Setting | Default | |
|---|---|---|
| `enabled` | false | See "Enabling" |
| `interval_s` | 30 | One round this often (at least 5) |
| `data_root`, `data_mount` | `/mnt/nvme/radar-runner`, `/mnt/nvme` | Without the mount it idles and creates nothing |
| `window_s` | 600 | The echogram of a collection in progress covers this |
| `columns`, `rows` | 300, 400 | Records per echogram, and its height |
| `max_read_mb` | 16 | Fewer records are read when they are large |
| `keep` | 50 | Collections that keep their previews |

## Looking at it

    systemctl status radar-preview
    cat /run/radar-runner/user/preview.json
    ls /mnt/nvme/radar-runner/previews/

`preview.json` (the status file): `state` is `disabled`, `following` (a
collection in progress), `catching_up` (finished collections), `idle`,
`no_data_drive`, `error` or `stopped`; `last` has the collection, the records
computed and `cpu_s`, the processor time of that preview; `totals` the sums
since the start.

## Faults

| What | Then |
|---|---|
| The service crashes or is killed | systemd restarts it after 30 s. Leftover temporary files are removed in the next round |
| An error in a round (a full drive, an unreadable file) | `state: error` in the status and on the status page; the next try after 60 s |
| `config.yaml` or `chirp.bin` unusable, no data | No image; `preview.json` of the collection says why |
| The radar's file changes while it is read | Only whole records below the size seen are read; a record that cannot be read whole is left out |
| The data drive is missing | It idles (`no_data_drive`) and creates nothing on the SD card |
| It cannot keep up (records too large, interval too short) | It is capped at a tenth of a core; previews come later, nothing else changes |

## Enabling: the bench test that decides

Not done yet. Previews stay off until this has been run with the radar at the
deployment's settings (config, presumming, chunk length), with the offload and
the alerts as they will be in the field.

1. **Baseline.** `preview.enabled: false`. Run a collection of at least
   30 minutes. At its end take ORCA's `[RX] Error count` and `[RX] Total
   pulses attempted` from the last lines of `uhd_stdout.log` (the numbers the
   alerts service compares with `alerts.error_rate_warn`, and the HIL harness
   reports; the bench runs of 2026-11-19 gave 2.0 to 2.3 %). Repeat once: the
   spread between two baselines is the noise to compare against.
2. **With previews.** Set `preview: {enabled: true}` in
   `/etc/radar-runner/local.yaml`, `sudo systemctl restart radar-preview`,
   check `preview.json` says `following` during the run. Same collection
   length, same settings, twice. Have the status page open on one device, as
   it will be in use.
3. **Compare** the error count over the pulses attempted. Previews pass if the rate
   with them is within the spread of the baselines. Note also `cpu_s` per
   preview and `systemctl status radar-preview` for the processor time over
   the run.
4. **The worst case.** Restart the preview service in mid-collection (the 6 s
   job) and close a data file (the burst of new records): look for late
   commands in the radar's log at those times.
5. If it does not pass: `interval_s: 120` and `columns: 150`, and repeat; if
   it still does not, leave it off. The status page then says "previews are
   off" and loses nothing else.
6. **Power cut during a write.** With previews on and a collection running,
   pull the power a few times. After each boot: the unit comes up, the
   collection that was cut off gets its final preview, the page shows either
   whole images or none, and `ls -la previews/*/` shows no growing set of
   `.tmp` files.
7. **Look at the images** of a real collection with a person who knows the
   radar: is the direct signal where the turn-on check found it, are the
   reflections visible, is the grey scale (median to strongest) the useful
   one. The images have been checked on synthetic data and on the lab unit's
   stored collections (direct peak at sample 90, as the turn-on check found),
   not on ice.

## Tests

`tests/preview/` (pytest), with synthetic records in a temporary directory:

    .venv/bin/python -B -m pytest tests/preview

The record size from `config.yaml`; whole records only; the file being
written left alone; a file that grows while it is read; the pulse compression
against a direct correlation; valid PNG files; atomic writes; only new records
computed; pruning; the collections never changed; with the web service; the
service as a process.
