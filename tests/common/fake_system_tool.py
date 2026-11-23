#!/usr/bin/python3
"""Stand-in for the system commands that setup/setup.sh calls, for test_setup_script.py.

Linked under the names systemctl, snap, tailscale, apt-get, ... in a directory that the
test puts first in PATH. Its picture of the system is a JSON file ($FAKE_STATE):
queries are answered from it, and commands that would change the real system
change it instead and are recorded in its "log".
"""
import json
import os
import sys

tool = os.path.basename(sys.argv[0])
args = sys.argv[1:]
state_path = os.environ["FAKE_STATE"]
with open(state_path) as f:
    state = json.load(f)
destdir = os.environ.get("DESTDIR", "")


def done(code=0, text=None, record=False):
    if text is not None:
        print(text)
    if record:
        state["log"].append(" ".join([tool] + args))
    with open(state_path, "w") as f:
        json.dump(state, f, indent=1)
    sys.exit(code)


if state.get("fail") and state["fail"] in " ".join([tool] + args):
    print(f"{tool}: simulated failure", file=sys.stderr)
    done(1, record=True)

if tool == "id":
    done(0, "1000")

if tool == "systemctl":
    verb = next(a for a in args if not a.startswith("-"))
    unit = args[-1]
    if verb == "list-unit-files":
        done(0, f"{unit} enabled enabled" if unit in state["units"] else None)
    if verb == "is-enabled":
        if unit in state["masked"]:
            done(1, "masked")
        if unit in state["enabled"]:
            done(0, "enabled")
        done(1, "disabled" if unit in state["units"] else "not-found")
    if verb == "is-active":
        done(0 if unit in state["active"] else 3, "active" if unit in state["active"] else "inactive")
    if verb == "show":
        done(0, state["watchdog"])
    if verb == "mask":
        state["masked"].append(unit)
        state["active"] = [u for u in state["active"] if u != unit]
        done(0, record=True)
    if verb == "daemon-reload":
        if os.path.exists(destdir + "/etc/systemd/system.conf.d/radar-runner-watchdog.conf"):
            state["watchdog"] = "30s"
        # systemd starts gpsd with the command line it read at the last reload, not the file's;
        # "gpsd_override": another drop-in that sets it.
        drop_in = destdir + "/etc/systemd/system/gpsd.service.d/radar-runner.conf"
        if os.path.exists(drop_in):
            with open(drop_in) as f:
                state["gpsd_loaded"] = state.get("gpsd_override") or [line.split("=", 1)[1].strip() for line in f if line.startswith("ExecStart=/")][-1]
        done(0, record=True)
    if verb == "add-wants":
        link = destdir + "/etc/systemd/system/" + args[1] + ".wants/" + args[2]
        os.makedirs(os.path.dirname(link), exist_ok=True)
        if not os.path.islink(link):
            os.symlink("/etc/systemd/system/" + args[2], link)
        done(0, record=True)
    if verb == "enable":
        if unit == "radar-alerts.service" and state.get("alerts_wont_enable"):
            done(1, record=True)
        state["units"].append(unit)
        state["enabled"].append(unit)
        if "--now" in args:
            state["active"].append(unit)
        done(0, record=True)
    # Only gpsd, chrony and the clock-save timer may be restarted or started; never a service of this project.
    if verb == "restart" and unit in ("gpsd.service", "chrony.service", "fake-hwclock-save.timer"):
        if unit == "gpsd.service":
            state["active"].append(unit)
            state["gpsd_args"] = state.get("gpsd_loaded", "/usr/sbin/gpsd")
        done(0, record=True)
    if verb == "start" and unit in ("chrony.service", "systemd-timesyncd.service", "fake-hwclock-save.timer"):
        if unit == "chrony.service" and state.get("chrony_wont_start"):
            done(1, record=True)
        if unit == "systemd-timesyncd.service" and "systemd-timesyncd" not in state["installed"]:
            done(5, record=True)
        state["active"].append(unit)
        done(0, record=True)
    # The alerts service, an observer, is started (never restarted) when it is first enabled.
    if verb == "start" and unit in ("radar-alerts.service", "radar-offload.service", "radar-web.service",
                                    "radar-preview.service") and "--no-block" in args:
        if unit == "radar-alerts.service" and state.get("alerts_wont_start"):
            done(1, record=True)
        state["active"].append(unit)
        done(0, record=True)
    done(1, record=True)        # anything else (stop, restart of another unit, ...) is not expected

if tool == "ps":
    line = state["gpsd_args"] if "gpsd.service" in state["active"] else None
    if line and "-ww" not in args and os.environ.get("COLUMNS"):     # as procps does
        line = line[:int(os.environ["COLUMNS"])]
    done(0 if line else 1, line)

if tool == "apt-get":
    # The plan and the result of installing chrony and fake-hwclock in place of systemd-timesyncd.
    env_ok = os.environ.get("DEBIAN_FRONTEND") == "noninteractive" and os.environ.get("NEEDRESTART_SUSPEND") == "1"
    packages = [a for a in args if not a.startswith("-") and a != "install"]
    new = [p for p in packages if p not in state["installed"]]
    if "-s" in args:
        if state.get("dpkg_interrupted"):
            print("E: dpkg was interrupted, you must manually run 'dpkg --configure -a' to correct the problem.",
                  file=sys.stderr)
            done(100)
        if state.get("apt_broken"):
            print("E: Unable to locate package chrony", file=sys.stderr)
            done(100)
        lines = ["NOTE: This is only a simulation!", "Reading package lists...", "The following NEW packages will be installed:"]
        if "chrony" in new and "systemd-timesyncd" in state["installed"]:
            lines.append("Remv systemd-timesyncd [255.4-1ubuntu8.18]")
        if "chrony" in new:
            lines.append("Inst tzdata-legacy (2026e-0ubuntu0.24.04.1 Ubuntu:24.04/noble-security [all])")
        lines += [f"Inst {p} (1.0 Ubuntu:24.04/noble [arm64])" for p in new]
        lines += state.get("apt_extra_plan", []) if "rclone" not in packages else state.get("rclone_extra_plan", [])
        lines += [f"Conf {p} (1.0 Ubuntu:24.04/noble [arm64])" for p in new]
        done(0, "\n".join(lines))
    if not env_ok:
        print("apt-get: would have been interactive or let needrestart act", file=sys.stderr)
        done(98, record=True)
    if packages == ["rclone"] and "--download-only" not in args and state.get("rclone_install_fails"):
        print("dpkg: error processing package rclone (--configure)", file=sys.stderr)
        done(100, record=True)
    if "--download-only" in args:
        done(100 if state.get("offline") else 0, None if state.get("offline") else "Download complete and in download only mode",
             record=True)
    if packages == ["systemd-timesyncd"]:                       # the way back
        if state.get("timesyncd_gone_for_good"):
            done(100, record=True)
        state["installed"] = [p for p in state["installed"] if p != "chrony"] + ["systemd-timesyncd"]
        state["active"] = [u for u in state["active"] if u != "chrony.service"] + ["systemd-timesyncd.service"]
        done(0, record=True)
    if "chrony" in new:                                         # dpkg removes the old time daemon first
        state["installed"] = [p for p in state["installed"] if p != "systemd-timesyncd"]
        state["active"] = [u for u in state["active"] if u != "systemd-timesyncd.service"]
    if state.get("apt_install_fails"):
        print("dpkg: error processing package chrony (--configure)", file=sys.stderr)
        done(100, record=True)
    state["installed"] += new
    if "chrony" in new:
        state["units"].append("chrony.service")
        state["enabled"].append("chrony.service")
        if not state.get("chrony_wont_start"):
            state["active"].append("chrony.service")
    if "fake-hwclock" in new:
        for unit in ("fake-hwclock-load.service", "fake-hwclock-save.service", "fake-hwclock-save.timer"):
            state["units"].append(unit)
            state["enabled"].append(unit)
        state["active"].append("fake-hwclock-save.timer")
    done(0, "Setting up chrony ...", record=True)

if tool == "busctl":
    done(0, 's "ignore"' if args[-1] == "HandlePowerKey" else f"t {state['inhibit_usec']}")

if tool == "dpkg-query":
    package = args[-1]
    if package not in state["installed"]:
        done(1)
    sys.stdout.write("installed" if "Status" in args[1] else "1.0")
    done(0)

if tool == "apt-mark":
    if args[0] == "showhold":
        done(0, "\n".join(state["held"]) or None)
    state["held"].append(args[-1])
    done(0, record=True)

if tool == "snap":
    if args[0] == "get":
        print("error: access denied (try with sudo)", file=sys.stderr)
        done(1)
    if "--time" in args:
        done(0, "timer: 00:00~24:00/4\nlast: today at 19:27 UTC\n"
             + (f"hold: {state['snap_hold']}\n" if state["snap_hold"] else "") + "next: tomorrow at 04:22 UTC")
    state["snap_hold"] = "forever"
    done(0, record=True)

if tool == "tailscale":
    if args[:2] == ["debug", "prefs"]:
        if state["tailscale_auto_update"] is None:      # tailscaled not running
            print("failed to connect to local tailscaled", file=sys.stderr)
            done(1)
        done(0, json.dumps({"ControlURL": "https://example.invalid", "WantRunning": True,
                            "AutoUpdate": {"Check": True, "Apply": state["tailscale_auto_update"]},
                            "Hostname": ""}, indent="\t"))
    if args == ["set", "--auto-update=false"]:
        if not state.get("tailscale_set_ignored"):
            state["tailscale_auto_update"] = False
        done(0, record=True)
    done(1, record=True)        # nothing else about Tailscale may be touched

if tool == "systemd-tmpfiles":
    with open(args[-1]) as f:
        for line in f:
            fields = line.split()
            if len(fields) >= 3 and fields[0] == "d":
                os.makedirs(destdir + fields[1], exist_ok=True)
                os.chmod(destdir + fields[1], int(fields[2], 8))
    done(0, record=True)

if tool == "findmnt":
    if "--verify" in args:
        if not state["fstab_valid"]:
            print(f"findmnt: {args[-1]}: parse error at line 3 -- ignored", file=sys.stderr)
            done(1, "\n1 parse error, 0 errors, 0 warnings")
        # As root, libblkid also scans the devices for a LABEL= source; as a user ("verify_as_user")
        # it only has udev's by-label links, which have the cached labels.
        with open(args[-1]) as f:
            sources = [line.split()[0] for line in f if line.split()[1:2] == ["/mnt/nvme"]]
        cached = state["other_labels"] + [state["nvme_label"]]
        errors = [f"[E] unreachable on boot required source: {s}" for s in sources
                  if state.get("verify_as_user") and s.startswith("LABEL=") and s[6:] not in cached]
        errors += state.get("verify_errors", [])
        lines = [f"\n0 parse errors, {len(errors)} error{'' if len(errors) == 1 else 's'}, 0 warnings"]
        done(1 if errors else 0, "\n".join(lines + (["/mnt/nvme"] if errors else []) + ["   " + e for e in errors]))
    if args[-1] == "/":
        done(0, state.get("root_device", "/dev/mmcblk0p2"))
    done(0 if state["nvme_device"] else 1, state["nvme_device"] or None)

# udev's cached labels ("nvme_label" for the data drive) and the label its filesystem really has
# ("nvme_fs_label", the same unless e2label changed it while mounted).
if tool == "lsblk":
    if args[0] == "-rpno":
        rows = [f"/dev/other{i} {label}" for i, label in enumerate(state["other_labels"])]
        done(0, "\n".join(rows + [f"{state['nvme_device']} {state['nvme_label']}"]))
    if "TYPE" in args:
        done(0, state.get("nvme_type", "part"))
    done(0, state["nvme_uuid"] if "UUID" in args else state["nvme_label"])

if tool == "python3" and args[-2:-1] and args[-2].endswith("/setup/fs_label.py"):
    done(0, state.get("nvme_fs_label", state["nvme_label"]))

print(f"fake_system_tool: no stand-in for {tool}", file=sys.stderr)
done(127, record=True)
