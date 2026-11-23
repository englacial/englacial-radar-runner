# Web: the status page (stage 10)

A read-only page for looking at the unit from a browser: what the radar is
doing and why, the recent collections, the sensor readings, and what the
services report as wrong. The data previews on it are made by a separate
service (`radar_runner/preview/README.md`), which is off by default.

It owns nothing and cannot do anything. It reads the status files, the
collection directories and the sensor logs, and answers GET and HEAD requests.
There is no command, no form, no write endpoint and no connection to the radar
manager. It writes one file, its own status (`/run/radar-runner/user/web.json`).
No unit depends on `radar-web.service`: it may hang, crash or be stopped
without effect on anything else.

| File | What |
|---|---|
| `server.py` | The HTTP server: GET and HEAD only, a bounded number of requests, each with a deadline |
| `app.py` | The paths that exist, the copies kept between requests, the secrets filter |
| `gather.py` | The status page's content from the services' status files; where the warnings come from |
| `colls.py` | The newest collections, one collection, the preview images |
| `sensors.py` | Rows sampled from the sensor logs without reading the files |
| `plot.py`, `pages.py` | The plots as inline SVG, the pages as HTML. No script, nothing loaded from elsewhere |
| `files.py` | Every file is opened here: bounded, never through a symbolic link |
| `service.py` | The service loop: listens, publishes `web.json`, ends overdue requests |

## Who can reach it

**There is no password and no encryption.** The service listens on port 8080 of
every interface (`web.listen: ["0.0.0.0", "::"]`, `web.port`). Whoever can
reach that port sees the pages: every device on the truck's local network, and
every device of the tailnet that the Tailscale access rules let through. The
network is the only protection.

    http://<unit's address on the local network>:8080/
    http://<unit's Tailscale name or 100.x address>:8080/

To limit it to one interface, list that interface's address in `web.listen`
(for example the unit's Tailscale address) in `/etc/radar-runner/local.yaml`.
An address that is not there yet when the service starts is tried again every
30 s. `web.enabled: false` makes the service idle without listening.

What the pages can give away: the unit's name, its state, file names, sensor
readings, the content of `collection.json`. What they never show:

* Positions. Latitude and longitude are not taken from the status files or the
  sensor logs (the GPS fix quality, speed and satellite count are). The raw GPS
  log of a collection is listed by name and size only; no data file is served.
* Anything from `/etc/radar-runner/secrets.yaml`. The pages show chosen fields
  of the status files, and none of them carries the ntfy topic or token, the
  bucket's name or the key file's path (the offload service already replaces
  the bucket's name in its error texts). As a second line, every text answer
  is searched for the values this service's own config holds from the secrets
  file, and each is replaced by `[hidden]`. A value shorter than 4 characters
  is not searched for.

## The pages

| Path | What |
|---|---|
| `/` | Status: the manager's state, what triggered the run, the collection, faults, gates, the watcher, the amplifier, power and UPS, time base, clock, GPS fix, disk space, the alerts queue, the offload, the previews. Reloads itself every `web.refresh_s` (10 s) |
| `/collections` | The newest `web.collections_shown` (50) collections, newest first: start, length, how it ended, flags, trigger, time base, size, offload state |
| `/collections/<name>` | One collection: `collection.json`, its files with sizes, its preview images if there are any |
| `/collections/<name>/echogram.png`, `/trace.svg` | The preview images |
| `/telemetry` | Plots of the last `web.telemetry_hours` (6 h) of this boot, and the latest readings |
| `/api/status.json` | What the status page shows, as JSON |

Anything else is "not found". The query part of a path is ignored.

**Stale is never shown as current.** Each status file is judged as everywhere
else (`radar_runner/common/status.py`: by uptime and boot ID, not the wall
clock; older than `status.stale_after_s` for the manager, the watcher,
telemetry and power, 15 s for the others). The values of a file that is
stale, missing or damaged are not used at all: its sections say `unknown` with
the reason, the headline says `Radar: UNKNOWN`, and a warning says which file.
The telemetry plots are drawn against the current uptime, so a log that
stopped ends before the right edge, and each plot says how old its newest row
is. When the service is gone, the reload of an open page fails and the browser
shows its own error, not an old status; every page carries in its header the
time at which it was built.

**Warnings** are what the services themselves publish as wrong: the manager's
fault, reasons for not being ready, gates and collection flags; the watcher's
reason, problems and warnings; telemetry's problems and unhealthy sources; the
power service's warnings; the conditions the alerts service has raised; the
offload's conflicts and stalls; config warnings; and every status file that is
not usable. No reading is compared with a threshold here.

The offload state of a collection ("at least 3 of 12 files") is counted from
the last 512 kB of the offload's record, which covers the newest collections;
it is a lower bound, not the record's full answer (`offloadctl list` is).

## Limits

Everything a request can cause is bounded.

| What | Limit |
|---|---|
| Requests served at one time | `web.max_connections` (8). One more is closed at once, unanswered |
| One request, from connection to last byte | `web.request_timeout_s` (15 s), enforced by the service loop for clients that send or read slowly. One request per connection |
| Methods | GET and HEAD. POST, PUT and the rest: 405. A request body is never read |
| Request line and headers | 64 kB a line, 100 headers (http.server); a path over 300 characters: 414 |
| How often a page's content is built | Status once a second, a collection once in 5 s, the list once in 10 s, the plots once in 30 s, however many requests arrive; the others get the copy |
| Status files | 1 MB each (`common/status.py`) |
| Collections | Names of at most 100000 directories looked at; `collection.json` (256 kB) read for the newest 50 only; 2000 directory entries summed for a size; 300 files listed |
| Sensor logs | Per log file at most about 280 reads of 2 kB (bisection, then `web.plot_points` rows), whatever its size; two files per source |
| Preview images | 2 MB each, and only if whole (a PNG to its end marker, an SVG to its closing tag and without script) |
| Texts shown | 400 characters each, 20 entries of any list |
| Processor, memory, threads | `CPUQuota=50%` of one core, `Nice=19`, idle I/O class, `MemoryMax=200M`, `TasksMax=64` (the unit file) |

Paths. A request never names a file. The only part of a path that reaches the
file system is a collection's name, and only if it is one as the manager makes
them (`NAME_RE`, letters, digits and `_` only). Files are opened relative to
their directory without following symbolic links, and only regular files are
read. Every value that comes from a status file, a `collection.json` or a file
name is escaped on its way into a page. The pages carry no script; the
`Content-Security-Policy` header forbids any, and every answer says
`Cache-Control: no-store`.

A request that cannot be ended (a read from a drive that hangs) holds one of
the 8 places. If one is held for four deadlines, the service fails its rounds
and exits; systemd restarts it after 10 s.

## Settings

`web` in `config/radar-runner.yaml`; changes for one unit go in
`/etc/radar-runner/local.yaml`, then `sudo systemctl restart radar-web`.

| Setting | Default | |
|---|---|---|
| `enabled` | true | false: the service runs, says `disabled`, and does not listen |
| `listen` | `["0.0.0.0", "::"]` | Addresses; these two are every interface, IPv4 and IPv6 |
| `port` | 8080 | Unprivileged: the service runs as `englacial` |
| `data_root`, `data_mount` | `/mnt/nvme/radar-runner`, `/mnt/nvme` | Where `collections/`, `telemetry/` and `previews/` are; without the mount the pages say so |
| `max_connections`, `request_timeout_s` | 8, 15 s | See "Limits" |
| `refresh_s` | 10 | The status page's reload |
| `collections_shown` | 50 | |
| `telemetry_hours`, `plot_points` | 6 h, 240 | The plots' time span and rows per log |

## Looking at it

    systemctl status radar-web
    journalctl -u radar-web                 # starts, stops, addresses; requests are not logged
    cat /run/radar-runner/user/web.json     # state, addresses, requests served and refused
    curl -s http://127.0.0.1:8080/api/status.json
    .venv/bin/python setup/check.py         # section "setup.sh: web and previews"

`web.json`: `state` is `listening`, `partly` (some address failed; `detail`
says which and why), `not_listening`, `disabled` or `stopped`; `counters` has
`requests`, `refused_busy`, `refused_methods`, `overdue` and `errors`.

## Faults

| What | Then |
|---|---|
| The service crashes or is killed | systemd restarts it after 10 s. Nothing else notices |
| It hangs | No watchdog ping for 120 s: killed and restarted |
| The port is taken, or an address is not there | `web.json` says so; tried again every 30 s; the other addresses serve |
| The data drive is missing | The status page works (it needs only `/run`); the collections page says the drive is not mounted; the plots use the sensor logs on the SD card if the drive has none of this boot |
| A status file or `collection.json` is half written or damaged | That part says `corrupt` or `unreadable`; the page is still served |
| Many clients, or one that asks without pause | At most 8 at a time, each page built at most once per its interval, at most half a core at the lowest priority |
| Power cut | Nothing to lose: it keeps no state |

## Tests

`tests/web/` (pytest), with synthetic status files and data trees in a
temporary directory and a server on a free port of 127.0.0.1:

    .venv/bin/python -B -m pytest tests/web

Stale, missing and damaged status files; fields of unexpected types; hostile
text in status files, `collection.json` and file names; secrets and positions
in no answer; paths that try to leave the collections, links, a FIFO in place
of a file; 3000 collections; a 165 MB sensor log; torn last lines; every
method but GET and HEAD; the connection limit and the deadline with clients
that send nothing, send slowly or do not read; the service as a process.

Measured on the lab unit (Pi 5, 2026-11-23, against its live files, radar
idle): building the status page 0.9 ms of processor time, the collections list
2 ms, one collection 1.4 ms, the telemetry page with its nine plots 20 ms
(from four logs of up to 126 MB); 800 requests in a row cost the server
1.2 s in all (1.5 ms each).

## Bench tests still to run on real hardware

None of these has been done: the service has only been run by hand on
127.0.0.1, never as its unit.

1. **As its unit.** After `sudo setup/setup.sh`: `systemctl status radar-web`
   active, `web.json` says `listening` on both addresses, `setup/check.py`
   passes its section. This is the first run under the unit's restrictions
   (`ProtectSystem=strict`, `CPUQuota`, `TasksMax`); look at `journalctl -u
   radar-web` for anything refused.
2. **Reachable.** The status page from a laptop on the truck's local network
   and from a device on the tailnet, by name and by address, IPv4 and IPv6.
   Check with the phone browsers the technicians use. Confirm that a device
   outside both cannot reach port 8080.
3. **Plots rendered.** The SVG plots and the page layout have been checked as
   text only, never seen in a browser: look at `/telemetry` and a collection's
   page in light and dark mode, on a phone and on a laptop.
4. **During a collection.** With the radar running at the deployment's
   settings, leave the status page open on two devices for 30 minutes (it
   reloads every 10 s) and load `/telemetry` and `/collections` a few times a
   minute. Compare the radar's late-command count with a run of the same
   length without any browser (the HIL baseline, as for the offload). Also
   watch `systemctl status radar-web` for its processor time.
5. **Stale shown as stale.** Stop the telemetry service for a minute
   (`sudo systemctl stop radar-telemetry`; the watcher will stop the radar):
   the page must say `unknown` for the amplifier, time, GPS and disk within
   5 s, and recover after the restart. Reboot the unit with the page open: the
   old page stops reloading, and the first new page shows the new boot.
6. **A hung client.** `nc <unit> 8080` from a laptop, left open: after 15 s
   the connection is closed; `web.json` counts it under `overdue`.
