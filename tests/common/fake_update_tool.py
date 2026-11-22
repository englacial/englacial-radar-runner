#!/usr/bin/python3
"""Stand-ins for what setup/update.py calls, for test_update.py.

Linked under the names systemctl, systemd-run, check and build_venv. Their picture of the
system is $FAKE_UPDATE_WORLD/world.json: which units are active, the next process ID, and
a log of every call that would change the real system.

The four services "run from the checkout": at a start or restart the stand-in systemctl
reads behaviour.json from the checkout as it is at that moment and writes the status file
that the service of that release would write. So a release can be made to fail in a test
by committing a behaviour.json:

    {"fail_restart": ["radar-watcher.service"],     systemctl restart fails
     "no_status": ["telemetry"],                    the service writes no status file
     "status": {"watcher": {"ok": false}},          fields of its status file
     "venv_fail": true}                             setup/build_venv.sh fails

"fail_restart" in world.json does the same whatever the checkout holds.
"""
import json
import os
import subprocess
import sys
import time

tool = os.path.basename(sys.argv[0])
args = sys.argv[1:]
world_dir = os.environ["FAKE_UPDATE_WORLD"]
world_path = os.path.join(world_dir, "world.json")
with open(world_path) as f:
    world = json.load(f)
HEALTHY = {"telemetry": {"state": "ok"}, "watcher": {"ok": True, "reason": "", "radar": {"running": False}},
           "manager": {"state": "ready", "idle": True, "run_wanted": False}, "alerts": {"running": True}}


def done(code=0, text=None, record=True):
    if text is not None:
        print(text)
    if record:
        world["log"].append(" ".join([tool] + args))
    with open(world_path, "w") as f:
        json.dump(world, f, indent=1)
    sys.exit(code)


def behaviour():
    try:
        with open(os.path.join(world["checkout"], "behaviour.json")) as f:
            return json.load(f)
    except (OSError, ValueError):
        return {"torn": True}         # a checkout cut off half way: nothing in it runs


def write_status(name, fields):
    with open("/proc/sys/kernel/random/boot_id") as f:
        boot_id = f.read().strip()
    world["pid"] += 1
    body = dict(HEALTHY[name], **fields, time=time.time(), uptime_s=time.clock_gettime(time.CLOCK_BOOTTIME),
                boot_id=boot_id, pid=world["pid"])
    path = os.path.join(world["run_dir"], name + ".json")
    with open(path + ".tmp", "w") as f:
        json.dump(body, f)
    os.replace(path + ".tmp", path)


if tool == "systemctl":
    verb, unit = args[0], args[-1]
    if verb == "is-active":
        active = unit in world["active"]
        done(0 if active else 3, "active" if active else "inactive", record=False)
    if verb == "stop":
        if unit in world["active"]:
            world["active"].remove(unit)
        done()
    if verb in ("start", "restart"):
        b = behaviour()
        if b.get("torn") or unit in b.get("fail_restart", []) + world.get("fail_restart", []):
            if unit in world["active"]:
                world["active"].remove(unit)
            print(f"Job for {unit} failed (stand-in).", file=sys.stderr)
            done(1)
        if unit not in world["active"]:
            world["active"].append(unit)
        name = unit[len("radar-"):-len(".service")]
        if name not in b.get("no_status", []):
            write_status(name, b.get("status", {}).get(name, {}))
        done()
    print(f"stand-in systemctl: unexpected {args}", file=sys.stderr)
    done(64)

if tool == "systemd-run":
    # Runs the command at once and waits for it; the real one returns while it still runs.
    command = args[next(i for i, a in enumerate(args) if not a.startswith("--")):]
    world["log"].append(" ".join([tool] + args))
    with open(world_path, "w") as f:
        json.dump(world, f, indent=1)
    subprocess.run(command, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    sys.exit(0)

if tool == "check":
    # setup/check.py of the release that is checked out: FAIL lines from check_fails.txt there.
    try:
        with open("check_fails.txt") as f:
            fails = [line.strip() for line in f if line.strip()]
    except OSError:
        done(2, "Traceback (stand-in): the check cannot run")
    print("PASS  something: fine")
    for name in fails:
        print(f"FAIL  {name}: observed (expected: something else)")
    done(1 if fails else 0, f"\ncheck: 1 pass, {len(fails)} FAIL")

if tool == "build_venv":
    if behaviour().get("venv_fail"):
        print("build_venv: ERROR: stand-in failure", file=sys.stderr)
        done(1)
    os.makedirs(".venv", exist_ok=True)
    with open("uv.lock") as src, open(".venv/built-from", "w") as dst:
        dst.write(src.read())
    done()

sys.exit(f"stand-in: unknown tool {tool}")
