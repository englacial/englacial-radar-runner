# Updating a unit in the field, and going back

A release of this repository is a tagged commit. `bin/radar-update` brings a unit to a
release and back: it checks out the tag, restarts the services that run as user
`englacial`, verifies them, and returns to the commit it left if they do not verify.
The program is `setup/update.py` (standard library only); tests: `tests/common/test_update.py`.

**Status: tested against stand-ins only (temporary repositories, a stand-in `systemctl`).
It has not yet run on a unit. The rehearsal at the end of this document comes first.**

```
bin/radar-update status                 # where the unit is; no root, changes nothing
sudo bin/radar-update to v20261201.1    # update (or go back) to that release
sudo bin/radar-update rollback          # return to the release the last update left
```

It never touches the power service, gpsd, the receiver check, `/etc/radar-runner/`, the
data, or anything that `setup.sh` installed. It never runs `setup.sh`, never reboots and
never commits anything, here or in ORCA.

## Cutting a release

Tags are `vYYYYMMDD.N`: the UTC date and a count that starts at 1 each day
(`v20261201.1`). On the development machine, with everything merged to `main` and the
tests passing:

1. Set `repo_tag = "v20261201.1"` in `setup/pins.toml` (and `orca_commit` if the release
   needs another ORCA commit; that commit must be pushed to ORCA's remote). Commit.
   `setup/check.py` on the unit then fails if the checkout is not at that tag.
2. `git tag -a v20261201.1 -m "what changed, in one line"` on that commit.
3. `git push origin main v20261201.1`.

A tag is never moved or reused. A mistake gets the next number. `radar-update` refuses a
tag whose `pins.toml` names another tag.

If `uv.lock` changed, the unit needs the new wheels in its `wheelhouse/` before the
update (it is not in git): copy them (`scp`), or on the unit, online, from a scratch
clone of the release: `setup/fetch_wheels.py`, then copy its `wheelhouse/*` across.
The update checks this before it changes anything.

## Updating a unit

Over SSH on Tailscale, as `englacial`:

1. `radarctl status`: no collection running. Stop one with `radarctl stop --wait`. If
   the motion trigger is on and the truck is driving, wait until it is parked.
2. `bin/radar-update status`: no modified tracked file, nothing in progress.
3. `sudo bin/radar-update to v20261201.1`
4. Read the last line. `DONE`: the unit runs the release. `ROLLED BACK`: it runs what it
   ran before; the line says why. `NEEDS ATTENTION`: see "When it needs attention".
5. `setup/check.py`: no new FAIL line. `radarctl status`: ready.

The update takes about one to four minutes: the checkout is seconds, a rebuild of `.venv` up to
a minute, then up to 150 s of waiting for the services, 30 s of watching them, and
`setup/check.py` twice. (Times are estimates until the rehearsal.) The manager and the
alerts service are stopped for all of it except the first check; telemetry and the safety
watcher are away only for their own restart.

The tool fetches tags itself as the checkout's owner (`git fetch --tags origin`, 15 s to
connect). If the unit cannot reach the remote the fetch fails with a note, and a tag that is
already in the checkout is used. To bring a tag to a unit that cannot reach GitHub, push
it over Tailscale from a machine that has it:
`git push ssh://englacial@<unit>/home/englacial/englacial-radar-runner v20261201.1`.

### A dropped connection

After the checks, the program starts itself again as a transient systemd unit
(`systemd-run --unit=radar-update`), which belongs to no login session, and only follows
its log. A lost SSH session, a closed terminal or Ctrl-C ends the following, not the
update: it runs to its end, including the way back if the release does not verify.
Afterwards, or while it runs:

```
bin/radar-update status
journalctl -u radar-update          # -f to follow
cat /var/lib/radar-runner/user/update/update.log
```

Only one can run: a second one is refused while the unit `radar-update` exists.
`--foreground` runs in the terminal instead and is only for tmux.

### What "verified" means

For each of those services that was running before the update:

- `systemctl is-active` says active (they are `Type=notify`: the service said it is ready);
- its status file is fresh by `radar_runner.common.status.read_status`, with the age its
  readers use (telemetry 3 s, watcher 5 s, manager 5 s, alerts 10 s), and written by a new
  process;
- if it was healthy before, it is healthy again: telemetry `state: ok`, watcher
  `ok: true`, manager not `not_ready` and not `fault`, alerts `running`. A unit that was
  not healthy before (amplifier unpowered on the bench) is not held to it;
- all that within 150 s, and still true 30 s later with the same process.

Then `setup/check.py` runs and its FAIL lines are compared with those from before the
update. A FAIL that was not there before fails the update. A service that was not running
before is not started and not checked.

### Order of the restart, and why

1. Stop alerts, then the manager, before anything changes on disk. With the manager
   stopped nothing can start a radar (button, command, motion trigger) from a checkout or
   an ORCA tree that is half way between two releases. Its stop makes the amplifier safe
   in the usual way (the tool runs only if the pin record does not say `safe`). Alerts is
   stopped so that it does not report the other three as missing while they restart.
2. Check out ORCA, then this repository; sync; rebuild `.venv` if needed.
3. Restart telemetry, then the safety watcher. The watcher judges telemetry readings, so
   telemetry goes first; the watcher keeps its trips across a restart
   (`watcher-state.json`). A restart of telemetry opens the OLA's port, which resets the OLA.
4. Start the manager. It refuses to run the radar until the watcher's status is fresh, so
   it comes after the watcher. It starts no radar by itself, except through the motion
   trigger.
5. Start alerts last.

All four are tried even if one fails, so a failed telemetry does not leave the manager stopped.

## Going back

```
sudo bin/radar-update rollback
```

returns to the commit that the last successful update left (also when that was an
untagged commit), with the same checks, restart and verification, and puts ORCA back if
the update moved it. The release just left becomes the new "previous": a second
`rollback` goes forward again. `to <older tag>` works as well.

After an automatic rollback the "previous" record is unchanged.

## What each refusal means

A refusal comes before anything is changed. Exit status 1.

| Message | Meaning, and what to do |
|---|---|
| `the radar manager is busy` | A collection is running, starting or stopping, a run is wanted and waiting for a gate, or the amplifier is being made safe. `radarctl stop --wait`, then try again. There is no flag to override it |
| `radar-manager is running but its status file is not usable` | The manager does not say whether a collection runs. Look at `radarctl status` and the journal. If it hangs: `sudo systemctl stop radar-manager` (stops a radar cleanly), then try again; the update starts the manager only if it was running, so start it afterwards |
| `the safety watcher sees a radar process` | A radar runs outside the manager (bench work). Stop it |
| `tracked files in the checkout are modified` | A checkout would mix them with the release. Commit them on the development machine, or `git stash` / `git restore` them. Untracked files do not matter |
| `git could not check out ...` | Usually an untracked file where the release has a tracked one. Move it away |
| `there is no tag ...` | Not in the checkout, and the fetch did not bring it (the note above the refusal says why the fetch failed) |
| `setup/pins.toml of ... says repo_tag = ...` | The release was not cut as above. Cut a new one |
| `differs ... in protected paths` | See "Protected paths" |
| `wheelhouse/ does not hold the wheels` | `uv.lock` changed and the wheels are not on the unit. See "Cutting a release" |
| `the release needs ORCA at ..., but tracked files in ... are modified` | ORCA has local changes. They are never discarded by the tool. Deal with them by hand |
| `the release needs ORCA at ..., and that commit is not in ...` | Fetch it in `~/orca` (the commit must be on ORCA's remote) |
| `setup/check.py could not be run to its end before the update` | Without it there is nothing to compare with. Run `setup/check.py` and see why |
| `an earlier run was interrupted` | `sudo bin/radar-update rollback` first. See "Power cut" |
| `no previous release is recorded` | Nothing to go back to. Use `to <tag>` |
| `another radar-update is running` | Wait for it: `journalctl -u radar-update -f` |
| `the record ... cannot be read` | `state.json` is damaged. Look at it; moving it away loses only the "previous" record |

## Protected paths

A plain checkout changes files that the power service runs. The power service is not
restarted by an update, but it starts from the checkout at the next power-up, which is
every day. So a release that differs from the running one in any of these is refused:

| Paths | Why | After an update with `--allow-protected` |
|---|---|---|
| `power/` (not its README), `config/power.toml` | The power service's code, run by root from the checkout (`python3 -m power`, `WorkingDirectory` = the checkout) | The running service keeps the old code until the next power-up or `sudo systemctl restart radar-power`. Test as in `power/README.md` before the unit is left alone |
| `systemd/`, `setup/files/` | Unit files and drop-in files that `setup.sh` copied to `/etc`. The installed copies do not change with a checkout | `setup/setup.sh --dry-run`, then in tmux `sudo setup/setup.sh`, then restart what its notes say, then `setup/check.py`. Until then `check.py` FAILs on each file that differs |
| `tools/sdr_gpio_safe/` (not its README), `bin/radar-manager-stop-hook` | What the power service's two hooks and the manager's stop hook run when power is lost | The scripts are in use at once. The built `tools/sdr_gpio_safe/build/sdr_gpio_safe` is **not** rebuilt and stays as it was; if its sources changed, build it and repeat the first-run steps of `tools/sdr_gpio_safe/README.md` with someone at the amplifier |

`--allow-protected` lets the update through and lists the paths again. With it, new FAIL
lines of `setup/check.py` are listed but do not cause a rollback (the installed files
differ until `setup.sh` has run); the services are verified as always. `rollback` from
such a release needs the flag too, and the same work in reverse. The automatic rollback
needs no flag.

Do this only with a reason, on stable power, and with the time to finish. The reason: a
power cut during the checkout can leave `power/` half written (see below), and the unit
then has no clean shutdown until it is repaired.

The reset tool is not rebuilt by the tool on purpose. A new build of the program that
shuts the amplifier down is tested with the amplifier before anything depends on it, and
a failed build must not remove the working binary.

The offload service (`radar-offload.service`) is restarted last and verified like the
others when it was running (any state it reports counts as healthy: it idles when it is
disabled or has no link). An upload in progress is ended and starts again. The release that
first brings it changes `systemd/` and so needs `--allow-protected`, then
`sudo setup/setup.sh` (which also installs rclone; needs the internet), then the key and
the settings of `radar_runner/offload/README.md`, "Installing on a unit".

The web service (`radar-web.service`) and the preview service (`radar-preview.service`)
are restarted after it, in that order, and verified in the same way when they were running
(any state they report counts as healthy: the preview service idles while it is disabled).
The release that first brings them changes `systemd/` and so needs `--allow-protected`,
then `sudo setup/setup.sh`, which installs and starts both.

Not protected, but worth knowing (the tool prints a note): a changed `setup/setup.sh` installs nothing until it is run; `tools/pps_check/` is not
rebuilt; `setup/gps_receiver.py` takes effect at the next start of gpsd; ORCA is built by
the manager at each start, so a moved ORCA needs nothing else.

## Settings of this unit

`/etc/radar-runner/` (`radar.yaml`, `local.yaml`, `power.toml`, `secrets.yaml`) is never
read or written by an update. When a release adds a setting, its default in
`radar_runner/common/config.py` applies. If the setting needs a value measured on this
unit, the release notes (the tag message) must say so, and the operator sets it in
`/etc/radar-runner/local.yaml` by hand and restarts the service. The tool prints a note
when `config/radar-runner.yaml` differs between the two releases.

## ORCA

`setup/pins.toml` pins an ORCA commit. If the release's pin differs from the pin of the
running release (and ORCA is not already there), the tool checks that commit out in
`~/orca` (`git checkout --detach`), after making sure that no tracked file there is
modified, the commit is present (it tries `git fetch origin` once) and git would accept
the checkout. It records the commit ORCA was at; `rollback` and the automatic rollback
put it back, detached. A branch that was checked out stays where it was:
`git -C ~/orca switch <branch>` returns to it.

If the pin does not change, ORCA is not touched, whatever state it is in. `status` says
whether it matches the pin.

## Power cut

The commit being left is written to `/var/lib/radar-runner/user/update/state.json`
(temporary file, fsync, rename, fsync of the directory) before anything else changes, and
removed from "in progress" only after the verification. The power service is not part of
any step, so the next boot and the clean shutdown do not depend on the update, unless
`--allow-protected` was used.

After a cut, `bin/radar-update status` says `IN PROGRESS ... it is NOT running`, and
`to` is refused. In every case the repair is the same command:

```
sudo bin/radar-update rollback
```

It forces ORCA and the checkout back to the recorded commits (`git checkout --force`,
which discards half-written tracked files and nothing else), rebuilds `.venv`, restarts
and verifies. Then run the update again.

If the cut damaged `setup/update.py` itself and the command does not run, do the same by
hand with the commits that `state.json` names under `in_progress.from`:
`git checkout --force --detach <commit>` (and in `~/orca` with `orca_commit`, if
`orca_to` is set), `setup/build_venv.sh`, restart the four services, then
`sudo bin/radar-update rollback` to verify and close the record.

| Cut during | The unit boots into | Until the rollback |
|---|---|---|
| The checks; the first `check.py` | The old release. Nothing was recorded or changed | Nothing to do |
| After the record, services being stopped | The old release, all services started by the boot | Complete, only the record is open |
| The ORCA checkout (under a second) | The old release with ORCA between two commits or at the new one | **Do not start a collection.** The manager builds ORCA at a start: the build may fail (a fault) or build a mix |
| The checkout of this repository (under a second, then a sync) | Files of both releases, some possibly empty. Services other than power may fail to start; systemd keeps restarting them. Boot, SSH, Tailscale and the power service are not affected | No collection. The button may start one if the manager happens to run |
| The rebuild of `.venv` | The new release with an incomplete `.venv`: telemetry, watcher, manager and alerts may not start | The same |
| The restart or the verification | The new release, complete, not verified | It may be fine. `rollback` returns to the verified release |
| The automatic rollback | Any of the rows above, in reverse | The same command |

The checkouts are followed at once by a `sync`, so the window in which files can be half
written is the checkout itself plus that sync. Git's own files (objects, references,
index) are written with `core.fsync=all`.

Technicians on site need to know nothing: a power cycle is always safe, and the worst
case is a unit that does not collect until someone runs the rollback over SSH.

## When it needs attention

`NEEDS ATTENTION` (exit status 4) means the release did not verify and the old one did
not verify either after the way back, or an undo did not verify. The checkout has been
put at the old commit unless the message says a git command failed. The record stays
open. Read the reasons in the output, then:

```
bin/radar-update status
systemctl status radar-telemetry radar-watcher radar-manager radar-alerts
setup/check.py
```

Fix the cause (often not the release: a sensor, the OLA, the drive), then
`sudo bin/radar-update rollback` to verify and close the record. If the manager or alerts
is left stopped: `sudo systemctl start radar-manager radar-alerts`. By hand, without the
tool: `git checkout --detach <commit from status>`, `setup/build_venv.sh`,
`sudo systemctl restart radar-telemetry radar-watcher radar-manager radar-alerts`.

While the manager is stopped during an update the alerts service is stopped too, so no
alert is sent in those minutes; the safety watcher runs except for its own restart.

## Rehearsal on the bench

Once per unit before shipping, with someone at the unit, amplifier output into the
attenuators or the loopback as in `HARDWARE_CONFIG.md`. Write the measured times into
this document.

Preparation:

- [ ] `git status` in the checkout: no modified tracked file (commit or restore what is there).
- [ ] `sudo -n true` as `englacial` over SSH: does sudo ask for a password? Either works; note which.
- [ ] Cut two releases, `A` (the shipping state) and `B` (one harmless change, e.g. a line in a README).
      A third, `C`, that cannot verify: a syntax error in `radar_runner/alerts/__main__.py`.
- [ ] `setup/check.py`: note the FAIL lines.

Steps, each over Tailscale:

1. [ ] `bin/radar-update status` on the untagged checkout. `sudo bin/radar-update to A`.
       Expect DONE; `setup/check.py` passes "repository release tag". Note the time.
2. [ ] `radarctl start`, then `sudo bin/radar-update to B`: refused, radar undisturbed. `radarctl stop --wait`.
3. [ ] `sudo bin/radar-update to B`. During the wait, close the SSH session. Log in again:
       `journalctl -u radar-update` shows it ran to DONE; `status` shows B, previous A.
4. [ ] `radarctl status` ready; watcher `ok`; one short collection at the shipping gain runs and stops.
       The amplifier current stayed at its idle value during the update (telemetry log): no enable.
5. [ ] `sudo bin/radar-update rollback`: back at A. `systemctl status radar-power`: same PID and
       start time as before step 1.
6. [ ] `sudo bin/radar-update to C`: expect ROLLED BACK, exit status 3, the unit at A, all four
       services active, one ntfy alert at most.
7. [ ] With a scratch file modified (`echo >> README.md`): refused. `git restore README.md`.
8. [ ] Power cut: start `sudo bin/radar-update to B` and pull the 12 V while it waits for the
       services. After power-up: `status` says IN PROGRESS, not running; `to B` is refused;
       `sudo bin/radar-update rollback`; DONE at A; then `to B` again.
9. [ ] Offline: with the unit's uplink unplugged (local SSH), `sudo bin/radar-update to A`
       works from the local tag with the fetch note.
10. [ ] Not rehearsed on purpose: `--allow-protected`, a changed `uv.lock`, a moved ORCA pin.
        Rehearse each on the bench before the first field use of it.
