# Offload (stage 9)

Copies finished data files from the data drive to a Google Cloud Storage bucket
with rclone, one file at a time, checks each against the bucket's own listing,
and keeps a record of what is there. It never deletes or changes a file, on the
drive or in the bucket. Deleting data from the drive after a verified offload is
not part of this stage.

It owns nothing. It reads the data that the radar manager and the telemetry
service write, and may be stopped, killed or crash at any moment without effect
on them: no unit depends on `radar-offload.service`.

| File | What |
|---|---|
| `files.py` | Which files are complete, and the order of upload. Read only |
| `record.py` | The record of what has been offloaded: one text line per file, only appended to |
| `rclone.py` | The rclone command lines and environment, and what rclone's answers mean |
| `linklog.py` | The link log: one CSV row per rclone run, with the sensor logs |
| `service.py` | The service: a worker thread that takes one file at a time |
| `ctl.py`, `bin/offloadctl` | `offloadctl status` and `offloadctl list`. Read only |

## What is uploaded, and when

`<data_root>/collections/` and `<data_root>/telemetry/` (`/mnt/nvme/radar-runner`),
to `<bucket>/<path_prefix>/<host name>/collections/...` and `.../telemetry/...`:
the same paths as on the drive, below the unit's name, so that two units never
write the same object.

A file is uploaded only when nothing will write to it again. That is read from
the structure the writers keep, never from the clock (rules and reasons at the
top of `files.py`):

| File | Complete when |
|---|---|
| Any file of a collection whose `collection.json` has `"end"` set | at once |
| Any file of a collection made in another boot (cut off by a power cut or crash) | at once, as it is |
| `rx_samps.bin.N`, a log part, in a collection in progress | the next numbered file exists (`rx_samps.bin.N+1`) |
| Everything else in a collection in progress (`collection.json`, the open data file, `gps_raw.ubx`, ...) | the collection has ended |
| A sensor log of another boot | at once, as it is |
| A sensor log of this boot | the same source has a file with a higher sequence number (after midnight UTC, or a restart of the telemetry service) |

In addition a file must not have changed for `settle_s` (60 s) as this service
sees it, on a clock that is never stepped.

**A file cut off by a power cut** is uploaded as it is at the next boot: the last
data file of the collection (valid up to its last complete record), its
`collection.json` still saying `"end": null`, and sensor logs whose last line may
be torn. That is the true state of the data, and what a reader of the drive
would find too.

So during a recording the closed data files go up while the radar runs; the
rest of the collection follows when it ends. The sensor logs of a day follow
after midnight UTC or at the next boot. The sensor logs on the SD card (the
fallback while the data drive is missing) are not offloaded.

**Order** (`order`): `newest` (default) takes the last boot first, its
collections before its sensor logs, the last collection first; inside a
directory the small files first (the metadata says what the data is), then the
data files in the order of writing. With a link slower than the radar this
keeps recent data arriving, so that what the radar does now can be looked at
from home, and the backlog is worked through whenever nothing new is there.
`oldest` uploads in the order of recording: nothing is skipped, but with a slow
link the bucket falls further and further behind the present.

## One file

1. MD5 of the file, computed here; its size and time are compared before and after.
2. `rclone lsjson` of the file's directory in the bucket: names, sizes and MD5 as
   the bucket stores them.
3. The name is there with this size and MD5: recorded, nothing uploaded.
   The name is there with another size or MD5: a **conflict**. Nothing is
   uploaded or overwritten; a `conflict` line goes in the record, the status and
   an alert say so, and the service goes on with the next file.
   The name is not there: `rclone copyto`, then the listing again; only a listed
   object with this size and MD5 is recorded.
4. Any failure: the file stays pending. The next try waits `retry_s` (30 s),
   doubling up to `retry_max_s` (15 min), and starts again from step 1.

An interrupted upload (dropped link, stop, power cut) leaves nothing in the
bucket and is sent again from its start. A conflict is looked at once more at
every start of the service; to settle one, move the other object out of the way
in the bucket with an account that may do so, or decide that the file here is
the wrong one (`offloadctl list conflict` shows both sizes and checksums).

## The record

`<data_root>/offload/offloaded.txt`, on the data drive, so that it travels with
the data:

```
2026-11-23T12:00:05Z ok 5851776 collections/b00005_s002_20261122T021100Z/rx_samps.bin.0 md5:0f343b0931126a20f133d67c2b018a3b
```

One line per file, appended with one write and synced before the file counts as
offloaded. Nothing is ever rewritten or removed. After a power cut a line that
is missing or cut short is ignored, the file is compared with the bucket again
and recorded without a second upload. A lost record means only that every file
is compared again (its MD5 is computed, the bucket listed, nothing uploaded
twice). Details at the top of `record.py`.

## rclone and the bucket

rclone 1.60.1 (Ubuntu 24.04's package, pinned in `setup/pins.toml`). No rclone
config file: the remote is `:gcs:<bucket>/<path>` with its options in the
environment (`rclone.py`):

| Setting | Why (rclone's manual in quotes) |
|---|---|
| `RCLONE_CONFIG=/dev/null` | "rclone will keep the config file in memory only" |
| `RCLONE_GCS_SERVICE_ACCOUNT_FILE` | the key, from `offload.gcs.credentials_file` |
| `RCLONE_GCS_NO_CHECK_BUCKET=true` | "don't attempt to check the bucket exists or create it": that check needs `storage.buckets.get` |
| `RCLONE_GCS_BUCKET_POLICY_ONLY=true` | "If you want to upload objects to a bucket with Bucket Policy Only set then you will need to set this": no object ACLs are sent |
| `copyto --no-check-dest` | "causes rclone not to check the destination at all when copying files". Without it rclone reads the destination object's metadata first, which needs `storage.objects.get`: measured 2026-11-23 with this account, `Error 403 ... does not have storage.objects.get access`; with the flag the same command went ahead |
| `--retries 1` | "`--retries 1` is recommended otherwise you'll transfer everything again on a retry"; the service does its own retries |
| `--bwlimit`, `--transfers 1`, `--checkers 1` | the rate limit (`offload.bwlimit`), one transfer |
| `--contimeout 30s --timeout 120s` | a dead link ends the run ("If a transfer has started but then becomes idle for this long it is considered broken and disconnected") |

Not used: `--immutable` (it compares with the destination, which
`--no-check-dest` skips; the service's own listing does that job) and
`--no-traverse` (for `copy` of many files; `copyto` of one file lists nothing).
rclone itself compares the checksum the bucket returns for a new object with
the file's ("corrupted on transfer" if they differ); the service's check
against the listing comes on top.

**The service account** needs exactly two permissions on the bucket, and should
have no others:

| Permission | For |
|---|---|
| `storage.objects.create` | uploads |
| `storage.objects.list` | the listing with sizes and MD5, before and after every upload |

`roles/storage.objectCreator` gives the first. The second needs a custom role
with only `storage.objects.list` (or `roles/storage.objectViewer`, which also
allows reading the objects). Without `storage.objects.delete` the bucket itself
refuses to replace an existing object, whatever this software does. Not needed:
`storage.objects.get`, `storage.objects.delete`, `storage.buckets.get`.
Uniform bucket-level access on the bucket is fine and expected.

## Settings

Section `offload` of `config/radar-runner.yaml`, with comments. The bucket and
key belong in `/etc/radar-runner/secrets.yaml` (mode 0640, `root:englacial`):

```yaml
offload:
  gcs:
    bucket: <bucket name>
    credentials_file: /etc/radar-runner/gcs-service-account.json
```

`enabled` is **false** by default: the service runs, publishes `disabled` and
does nothing, until `/etc/radar-runner/local.yaml` has `offload: {enabled: true}`.
The reason: the first upload from a unit and its effect on the radar's
late-command rate are bench tests (below), and a unit that receives this
release must not start sending its drive to the bucket by itself.

`bwlimit` (default `2M` = 2 MiB/s, about 17 Mbit/s) is rclone's rate limit; the
link log cannot show a rate above it. `while_recording: false` holds every
transfer back while the radar manager is starting or running the radar (an
upload under way is ended and sent again later); the default is to upload
during recording, because the Pi is powered only when the truck is.

The unit (`systemd/radar-offload.service`) runs the service and rclone at
`Nice=19`, `CPUWeight=10`, `IOSchedulingClass=idle`, `MemoryMax=500M`, and
allows writes only to the status directory and `/mnt/nvme/radar-runner`, with
`collections/` read-only.

## Installing on a unit

1. `sudo setup/setup.sh` (in tmux; needs the internet once, for rclone):
   installs rclone, the unit and `/usr/local/bin/offloadctl`, enables and starts
   the service. It idles as `disabled`.
2. The key: copy the service account's JSON key to the unit and
   ```
   sudo install -o root -g englacial -m 0640 <key>.json /etc/radar-runner/gcs-service-account.json
   ```
   The services run as `englacial`: the file must be readable by that group and
   by nobody else. Add the two `offload: gcs:` lines above to
   `/etc/radar-runner/secrets.yaml`. Neither file is ever in git.
3. `setup/check.py`, section "setup.sh: offload".

## Enabling

```
offloadctl status                 # pending and waiting files, counted from the drive
echo 'offload: {enabled: true}' | sudo tee -a /etc/radar-runner/local.yaml    # or edit the file
sudo systemctl restart radar-offload
offloadctl status                 # state, link, last file, last error
journalctl -u radar-offload -f    # one line per file
```

`sudo systemctl stop radar-offload` stops it at once (the file under way is sent
again later); `enabled: false` and a restart turns it off for good.

## Looking at it

```
offloadctl status [--json]
offloadctl list [pending|waiting|offloaded|conflict|changed ...]
python3 -m json.tool /run/radar-runner/user/offload.json
```

`offloadctl` reads the drive, the record and the status file, and writes
nothing; it works while the service is stopped. The status file has `state`
(`disabled`, `not_configured`, `no_data_drive`, `idle`, `checking`, `uploading`,
`retrying`, `paused`, `error`, `stopped`) with `detail`, `pending` and `waiting`
(files and bytes), `offloaded` (all the record holds), `conflicts`,
`changed_after_offload`, `current`, `last_success`, `last_error`, `link`, and
`stalled_for_s` (how long files have been pending with the bucket answering and
nothing offloaded).

**Link log:** `<data_root>/telemetry/b<boot>/offload_b<boot>_<seq>_<date>.csv`,
with the sensor logs and in their format: one row per rclone run with `op`
(`upload`, `list`, `probe`), `result` (`ok`, `offline`, `timeout`, `refused`,
`failed`), `bytes`, `seconds`, `bytes_per_s`. With nothing to upload, one
listing request every `link_check_interval_s` (5 min) keeps the link's
availability on record. The file is offloaded like any sensor log.

**Alerts** (`radar_runner/alerts`): one line in the boot summary; "offload makes
no progress" when files are pending, the bucket answers and nothing has been
offloaded for `alerts.conditions.offload_stalled_s` (3 h); "files in conflict
with the bucket". A full drive has its own alerts already (free-space levels).

## Faults

| Fault | What happens |
|---|---|
| No internet, or the link drops during an upload | The upload ends (at the latest after 120 s without a byte); nothing is in the bucket; retries after 30 s, 60 s, ... up to every 15 min; `link.up` false; the file goes again from its start. No alert: being offline is normal |
| Hard power cut at any moment | Next boot: the record is read, a torn last line ignored, the file under way sent again; a file that was uploaded but not yet recorded is found in the bucket and recorded |
| Bucket, key or rclone missing, key unreadable | `not_configured` with the reason; nothing is run; looked at again every 30 s |
| The bucket refuses (wrong permissions, wrong bucket name, revoked key) | `retrying`, `last_error` with rclone's text (bucket and account names removed), `link.up` true; after 3 h the alert "offload makes no progress" |
| A different object under the same name | Conflict: not overwritten, recorded, alert; the other files go on |
| The upload arrives damaged | rclone reports it, or the listing shows another checksum: recorded as a conflict (the damaged object cannot be removed by this account), alert |
| A file changes after it was offloaded | `changed_after_offload` in the status and the conflict alert; not uploaded again |
| Data drive missing | `no_data_drive`; nothing is run |
| Data drive full | Nothing changes here: the record needs 150 bytes per file; if it cannot be written the file is not counted as offloaded and is compared again later |
| The record is deleted or damaged | Unreadable lines are ignored; those files are compared with the bucket again |
| The service crashes or is killed | systemd restarts it after 30 s; as after a power cut |
| The boot counter restarts low (new SD card, new data drive, same host name) | Names can repeat: the bucket then holds another object under the name, which is a conflict, never an overwrite. Give the rebuilt unit a new `unit_name` or `path_prefix` |

## Tests

`tests/offload/` (pytest): a stand-in rclone (`fake_rclone.py`) that behaves as
the bucket does for this account (creates, lists, refuses to replace, shows an
object only when all of it has arrived), and the real rclone against a
directory. `tests/alerts/test_alerts_offload.py` for the alerts.

## Bench tests still to run on real hardware

Nothing has been uploaded to the real bucket by these tests. What was checked
against it on 2026-11-23, with read-only and `--dry-run` commands: the key
authenticates; the upload command with `--no-check-dest` goes ahead where the
same command without it is refused for lack of `storage.objects.get`; **listing
is refused: the account does not have `storage.objects.list` yet** (or the
bucket name in `secrets.yaml` is not the bucket's). Until that is granted the
service reports `list refused` and uploads nothing.

1. Grant `storage.objects.list`; `offloadctl status` shows `link: up` and no
   `last error` within a minute of enabling.
2. First upload: a small finished collection goes up; in the bucket's console
   the objects are under `<host name>/collections/...` with the sizes of the
   drive; `offloadctl list offloaded`; the record has one line per file.
3. Second start (`systemctl restart radar-offload`): nothing is uploaded again.
4. Delete the record (keep a copy): every file is recorded again as "already in
   the bucket", none is uploaded.
5. Conflict: put a different file under an offloaded name in a fresh test
   collection (or upload once, then change the local file and remove its record
   line): `conflict` in `offloadctl list`, the alert arrives, the object in the
   bucket is unchanged.
6. Overwrite refused by the bucket itself: with the service's account,
   `rclone copyto --no-check-dest` onto an existing object must fail with 403.
7. Interrupted upload: during a large file pull the network (and separately:
   `kill -9` rclone, `systemctl stop`, a hard power cut). No object of that name
   appears in the bucket; the file goes up later and its checksum matches.
8. Offline for an hour with data pending: `journalctl -u radar-offload` shows
   tries 30 s, 60 s, ... 15 min apart, not more; the link log has the rows.
9. Load: record with and without the offload running at the configured
   `bwlimit` and compare ORCA's error counts (late commands); "Done when" in the
   plan is no rise above the baseline. If there is one, lower `bwlimit` or set
   `while_recording: false`.
10. The unit's sandbox: the record and the link log are written, and inside
    the unit's mount namespace `collections/` is read-only:
    `sudo nsenter -m -t $(systemctl show -p MainPID --value radar-offload) touch /mnt/nvme/radar-runner/collections/x`
    must fail with "Read-only file system".
11. The Starlink rate: with `bwlimit` raised well above the link, the
    `bytes_per_s` column of the link log over a day.
