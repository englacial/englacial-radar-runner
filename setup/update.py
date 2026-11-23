#!/usr/bin/python3 -B
"""radar-update: bring this unit to a tagged release of this repository, and back.

    bin/radar-update status                    where the unit is; needs no root, changes nothing
    sudo bin/radar-update to TAG               update (or go back) to the release TAG
    sudo bin/radar-update rollback             return to the release that the last update left,
                                               or undo an update that was interrupted

Options, after the command:

    --allow-protected   accept a release that changes the power service, files that setup.sh
                        installs, or what the power service's hooks run (see setup/UPDATING.md)
    --no-fetch          do not ask the remote for new tags
    --foreground        run in this terminal instead of as the systemd unit radar-update
                        (only inside tmux: a dropped SSH session then ends the update half way)

What it does, in this order (details, refusals and power cuts: setup/UPDATING.md):

 1. Checks, changing nothing: no collection running or wanted, no modified tracked file, the
    tag is there, the release does not touch a protected path, the wheels for a changed
    uv.lock are in wheelhouse/, ORCA can be moved if the release pins another ORCA commit.
 2. Starts itself again as the transient systemd unit radar-update, which no SSH session
    owns, and follows its log. From here a lost connection changes nothing.
 3. Notes which services run and what setup/check.py fails on now.
 4. Records the commit being left (state.json, written with fsync before anything changes).
 5. Stops the alerts service and the radar manager, checks out ORCA and this repository,
    syncs, and rebuilds .venv if uv.lock changed.
 6. Restarts telemetry, then the safety watcher, then the manager, then alerts, then the
    offload service, the web service and the preview service. The power service, gpsd and
    the receiver check are never touched.
 7. Waits for each restarted service to be active with a fresh status file from a new
    process, as healthy as before, and still so after a settle time; then runs
    setup/check.py and compares its FAIL lines with those of step 3.
 8. If anything from step 5 on failed: checks out the commit of step 4 again, restarts and
    verifies again, and says which of the two releases the unit ended in.

Exit status: 0 done (or already there), 1 refused with nothing changed, 2 usage,
3 the update failed and the unit is back at the release it had, verified,
4 the unit needs attention (see `radar-update status`).

Standard library only; runs on /usr/bin/python3. Git, the build of .venv and check.py run
as the user that owns the checkout; only systemctl runs as root.
"""
import argparse
import fcntl
import json
import os
import pwd
import re
import subprocess
import sys
import tempfile
import time
import tomllib
from dataclasses import dataclass, field

sys.dont_write_bytecode = True
HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
sys.path[:0] = [HERE, REPO]
# Everything this program needs is imported now: the checkout changes underneath it later.
import uvlock  # noqa: E402
from radar_runner.common import cli, status as status_files  # noqa: E402  (standard library only)

TELEMETRY, WATCHER = "radar-telemetry.service", "radar-watcher.service"
MANAGER, ALERTS = "radar-manager.service", "radar-alerts.service"
OFFLOAD, WEB, PREVIEW = "radar-offload.service", "radar-web.service", "radar-preview.service"
# Restart order. Unit: (status file name, the age at which its readers stop trusting the file).
SERVICES = {TELEMETRY: ("telemetry", 3.0), WATCHER: ("watcher", 5.0),
            MANAGER: ("manager", 5.0), ALERTS: ("alerts", 10.0), OFFLOAD: ("offload", 10.0),
            WEB: ("web", 10.0), PREVIEW: ("preview", 10.0)}
STOP_FIRST = (ALERTS, MANAGER)      # stopped before the checkout, started again last
UPDATE_UNIT = "radar-update"
DEFAULT_STATE_DIR = "/var/lib/radar-runner/user/update"
TAG_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._+-]*\Z")
SSH = "ssh -o BatchMode=yes -o ConnectTimeout=15"
OK, REFUSED, USAGE, ROLLED_BACK, ATTENTION = 0, 1, 2, 3, 4

# A release that changes one of these is refused without --allow-protected: a checkout
# changes the file on disk, and the plan keeps the power service and the system setup out
# of field updates. (prefix or file, group). What to do per group: PROTECTED_ADVICE.
PROTECTED = (
    ("power/", "power"), ("config/power.toml", "power"),
    ("systemd/", "installed"), ("setup/files/", "installed"),
    ("tools/sdr_gpio_safe/", "hooks"), ("bin/radar-manager-stop-hook", "hooks"),
)
NOT_PROTECTED = ("tools/sdr_gpio_safe/README.md", "power/README.md")
PROTECTED_ADVICE = {
    "power": "the power service (root) runs this code from the checkout. It is not restarted: the new code "
             "runs from the next power-up. Be on stable power, and test as in power/README.md",
    "installed": "setup.sh copies these outside the checkout; the installed copies stay as they are until "
                 "`sudo setup/setup.sh` is run (in tmux; `setup/setup.sh --dry-run` shows what it would do). "
                 "setup/check.py FAILs on each difference until then",
    "hooks": "run by the power service's hooks and the manager's stop hook when power is lost. The built "
             "tools/sdr_gpio_safe/build/sdr_gpio_safe is NOT rebuilt (build and first-run steps: "
             "tools/sdr_gpio_safe/README.md); the old binary stays in place until then",
}
# Changes that are allowed but worth a line.
NOTES = (
    ("setup/setup.sh", "setup/setup.sh changed: nothing it installs changes until it is run (setup/setup.sh --dry-run)"),
    ("tools/pps_check/", "tools/pps_check changed: its binary is not rebuilt (command at the top of pps_check.cpp)"),
    ("setup/gps_receiver.py", "setup/gps_receiver.py changed: it runs again at the next start of gpsd (the next boot)"),
    ("config/radar-runner.yaml", "config/radar-runner.yaml changed: the defaults differ. /etc/radar-runner/ is "
                                 "not touched; a new setting that needs a value of this unit is set there by hand"),
)


class Refusal(Exception):
    """A reason not to start. Nothing has been changed."""


class Problem(Exception):
    """A step failed after the start."""


@dataclass
class Config:
    checkout: str = REPO
    orca: str = ""                    # "" = ~/orca of the checkout's owner
    state_dir: str = DEFAULT_STATE_DIR
    run_dir: str = status_files.DEFAULT_RUN_DIR
    systemctl: str = "/usr/bin/systemctl"
    systemd_run: str = "/usr/bin/systemd-run"
    check_cmd: list = field(default_factory=list)        # [] = /usr/bin/python3 -B <checkout>/setup/check.py
    build_venv_cmd: list = field(default_factory=list)   # [] = <checkout>/setup/build_venv.sh
    wait_s: float = 150.0             # for the restarted services to be active, fresh and as healthy as before
    settle_s: float = 30.0            # then they must stay so for this long (a service that dies again shows here)
    poll_s: float = 1.0
    max_age_s: dict = field(default_factory=lambda: {name: age for name, age in SERVICES.values()})
    step_hook: object = None          # tests: called with the name of each finished step
    sync: object = os.sync

    def __post_init__(self):
        self.checkout = os.path.abspath(self.checkout)
        if not self.orca:
            self.orca = os.path.join(pwd.getpwuid(os.stat(self.checkout).st_uid).pw_dir, "orca")
        self.check_cmd = list(self.check_cmd) or ["/usr/bin/python3", "-B", os.path.join(self.checkout, "setup", "check.py")]
        self.build_venv_cmd = list(self.build_venv_cmd) or [os.path.join(self.checkout, "setup", "build_venv.sh")]

    @property
    def state_file(self):
        return os.path.join(self.state_dir, "state.json")

    @property
    def log_file(self):
        return os.path.join(self.state_dir, "update.log")


def run(argv, cwd=None, timeout=60):
    """Return (exit status, stdout, stderr); the status is None if the command could not be run or did not end."""
    try:
        p = subprocess.run(argv, capture_output=True, text=True, errors="replace", timeout=timeout, cwd=cwd,
                           stdin=subprocess.DEVNULL, env=dict(os.environ, LC_ALL="C", GIT_TERMINAL_PROMPT="0"))
        return p.returncode, p.stdout.strip(), p.stderr.strip()
    except subprocess.TimeoutExpired:
        return None, "", f"no end within {timeout:g} s"
    except OSError as e:
        return None, "", f"cannot run {argv[0]}: {e.strerror or e}"


def as_owner(path):
    """The command prefix that runs a program as the owner of `path` (nothing when that is us)."""
    st = os.stat(path)
    if st.st_uid == os.geteuid():
        return []
    if os.geteuid() != 0:
        raise Refusal(f"{path} belongs to another user: run this as that user, or with sudo")
    return ["/usr/bin/setpriv", f"--reuid={st.st_uid}", f"--regid={pwd.getpwuid(st.st_uid).pw_gid}",
            "--init-groups", "--reset-env"]


def utc():
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def short(commit):
    return (commit or "")[:7] or "?"


def show(point):
    """A recorded place, for people: the tag if there was one, and the commit."""
    if not point:
        return "none"
    name = point.get("name") or ""
    return f"{name} ({short(point.get('commit'))})" if name and name != short(point.get("commit")) else short(point.get("commit"))


def classify(paths):
    """{group: [paths]} of the protected paths among `paths`."""
    found = {}
    for path in paths:
        if path in NOT_PROTECTED:
            continue
        for prefix, group in PROTECTED:
            if path == prefix or (prefix.endswith("/") and path.startswith(prefix)):
                found.setdefault(group, []).append(path)
                break
    return found


def healthy(name, data):
    """"" or what is wrong in a status file's content, as far as this program judges it."""
    data = data or {}
    if name == "telemetry":
        return "" if data.get("state") == "ok" else f"state {data.get('state')!r}"
    if name == "watcher":
        return "" if data.get("ok") is True else f"not ok: {data.get('reason') or 'no reason given'}"
    if name == "manager":
        return f"state {data.get('state')!r}" if data.get("state") in ("not_ready", "fault", None) else ""
    if name == "alerts":
        return "" if data.get("running") is True else "not running"
    return ""


def check_fails(text):
    """The names of the FAIL lines in the output of setup/check.py."""
    return {m.group(1) for m in re.finditer(r"^FAIL  (.*?)(?:: .*)?$", text, re.M)}


class Updater:
    def __init__(self, config=None, out=None):
        self.cfg = config or Config()
        self._out = out or (lambda line: print(line, flush=True))
        self._log_to_file = False

    # ------------------------------------------------------------ output, state

    def log(self, text):
        for line in str(text).split("\n"):
            self._out(line)
            if self._log_to_file:
                try:
                    with open(self.cfg.log_file, "a") as f:
                        f.write(f"{utc()} {line}\n")
                except OSError:
                    pass

    def _step(self, name):
        if self.cfg.step_hook:
            self.cfg.step_hook(name)

    def _own(self, path):
        """Files written by root in the owner's state directory go to the owner."""
        if os.geteuid() == 0:
            st = os.stat(self.cfg.checkout)
            os.chown(path, st.st_uid, st.st_gid)

    def _prepare_state_dir(self):
        os.makedirs(self.cfg.state_dir, mode=0o755, exist_ok=True)
        self._own(self.cfg.state_dir)
        for path in (self.cfg.log_file, os.path.join(self.cfg.state_dir, "lock")):
            with open(path, "a"):
                pass
            self._own(path)

    def load_state(self):
        """The record. Raises Refusal if the file is there and cannot be used."""
        state = {"previous": None, "in_progress": None, "last": None}
        try:
            with open(self.cfg.state_file) as f:
                loaded = json.load(f)
            if not isinstance(loaded, dict):
                raise ValueError("not a JSON object")
            state.update({k: loaded.get(k) for k in state})
        except FileNotFoundError:
            pass
        except (OSError, ValueError) as e:
            raise Refusal(f"the record {self.cfg.state_file} cannot be read ({e}). Look at it; if it is of no use, "
                          "move it away: the previous release is then no longer recorded") from None
        return state

    def save_state(self, state):
        """Replace the record: temporary file, fsync, rename, fsync of the directory."""
        directory = self.cfg.state_dir
        fd, tmp = tempfile.mkstemp(dir=directory, prefix=".state.", suffix=".tmp")
        try:
            with os.fdopen(fd, "w") as f:
                json.dump(dict(state, written_utc=utc()), f, indent=1)
                f.write("\n")
                f.flush()
                os.fchmod(f.fileno(), 0o644)
                os.fsync(f.fileno())
            self._own(tmp)
            os.replace(tmp, self.cfg.state_file)
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise
        dfd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(dfd)
        finally:
            os.close(dfd)

    # ------------------------------------------------------------ git

    def git(self, repo, *args, timeout=60):
        # core.fsync: objects, references and the index are on the disk when git returns.
        return run(as_owner(repo) + ["git", "-c", "core.fsync=all", "-c", "core.fsyncMethod=fsync",
                                     "-c", f"core.sshCommand={SSH}", "-C", repo, *args], timeout=timeout)

    def head(self, repo):
        rc, out, err = self.git(repo, "rev-parse", "--verify", "HEAD^{commit}")
        if rc != 0 or not out:
            raise Refusal(f"{repo}: cannot read the current commit: {err or 'no answer from git'}")
        return out

    def tags_at(self, repo, commit):
        rc, out, _ = self.git(repo, "tag", "--points-at", commit)
        return sorted(out.split()) if rc == 0 else []

    def modified(self, repo):
        # --no-optional-locks: looking must not rewrite the index (ORCA is never written to by a look).
        rc, out, err = self.git(repo, "--no-optional-locks", "status", "--porcelain", "--untracked-files=no")
        if rc != 0:
            raise Refusal(f"{repo}: git status failed: {err}")
        return [line for line in out.split("\n") if line.strip()]

    def has_commit(self, repo, commit):
        return self.git(repo, "cat-file", "-e", f"{commit}^{{commit}}")[0] == 0

    def pins(self, commit):
        rc, out, _ = self.git(self.cfg.checkout, "show", f"{commit}:setup/pins.toml")
        try:
            return tomllib.loads(out) if rc == 0 else {}
        except tomllib.TOMLDecodeError:
            return {}

    def changed_paths(self, a, b):
        rc, out, err = self.git(self.cfg.checkout, "diff", "--name-only", "--no-renames", a, b)
        if rc != 0:
            raise Refusal(f"cannot compare {short(a)} with {short(b)}: {err}")
        return [p for p in out.split("\n") if p]

    def would_checkout(self, repo, commit):
        """"" or why git would refuse to move the tree at `repo` to `commit` (a dry run)."""
        rc, _, err = self.git(repo, "read-tree", "--dry-run", "-u", "-m", "HEAD", commit)
        return "" if rc == 0 else (err or "git read-tree --dry-run failed")

    def here(self):
        commit = self.head(self.cfg.checkout)
        tags = self.tags_at(self.cfg.checkout, commit)
        try:
            orca = self.head(self.cfg.orca)
        except (Refusal, OSError):
            orca = ""
        return {"name": tags[-1] if tags else short(commit), "commit": commit, "orca_commit": orca}

    # ------------------------------------------------------------ services

    def systemctl(self, *args, timeout=60):
        return run([self.cfg.systemctl, *args], timeout=timeout)

    def is_active(self, unit):
        return self.systemctl("is-active", unit)[1] == "active"

    def read(self, unit):
        name = SERVICES[unit][0]
        return status_files.read_status(status_files.status_path(name, self.cfg.run_dir), self.cfg.max_age_s[name])

    def collection_problem(self):
        """"" or why the radar cannot be said to be idle."""
        r = self.read(MANAGER)
        if r.ok:
            d = r.data
            busy = [text for text, yes in (
                (f"state {d.get('state')}", d.get("state") in ("starting", "recording", "stopping")),
                ("a run is wanted", bool(d.get("run_wanted"))),
                ("not idle", d.get("idle") is not True),
                ("the amplifier is being made safe", bool(d.get("making_amp_safe")))) if yes]
            if busy:
                return f"the radar manager is busy ({', '.join(busy)}). Stop the collection first: radarctl stop --wait"
        elif self.is_active(MANAGER):
            return (f"radar-manager is running but its status file is not usable ({r.state}: {r.error}), so it cannot "
                    "be said whether a collection runs. Look at `radarctl status`; if the manager hangs, stop it: "
                    "sudo systemctl stop radar-manager")
        w = self.read(WATCHER)
        if w.ok and (w.data.get("radar") or {}).get("running"):
            return "the safety watcher sees a radar process. Stop it first"
        return ""

    def run_check(self):
        """The set of FAIL names from setup/check.py, or None if it could not be run to its end."""
        rc, out, _ = run(as_owner(self.cfg.checkout) + self.cfg.check_cmd, cwd=self.cfg.checkout, timeout=600)
        if rc not in (0, 1):
            return None
        fails = check_fails(out)
        return fails if (rc == 1) == bool(fails) else None

    def _service_problems(self, active, before, first_pids=None):
        problems, pids = [], {}
        for unit in active:
            name = SERVICES[unit][0]
            if not self.is_active(unit):
                problems.append(f"{unit} is not active")
                continue
            r = self.read(unit)
            if not r.ok:
                problems.append(f"{name}: status file {r.state} ({r.error})")
                continue
            pids[unit] = r.data.get("pid")
            old = before[unit].data or {}
            if old.get("pid") is not None and old.get("boot_id") == r.data.get("boot_id") and old["pid"] == pids[unit]:
                problems.append(f"{name}: the status file is still written by the old process")
            elif first_pids is not None and first_pids.get(unit) != pids[unit]:
                problems.append(f"{name}: the service started again by itself during the settle time")
            elif before[unit].ok and not healthy(name, old) and healthy(name, r.data):
                problems.append(f"{name}: {healthy(name, r.data)} (it was healthy before)")
        return problems, pids

    def _verify(self, active, before, base_fails, judge_check):
        """[] or what is wrong with the restarted services and the system check."""
        deadline = time.monotonic() + self.cfg.wait_s
        while True:
            problems, pids = self._service_problems(active, before)
            if not problems:
                break
            if time.monotonic() >= deadline:
                return [f"after {self.cfg.wait_s:g} s: {p}" for p in problems]
            time.sleep(self.cfg.poll_s)
        self.log(f"  services are up: {', '.join(SERVICES[u][0] for u in active) or 'none was running'}; "
                 f"watching them for {self.cfg.settle_s:g} s")
        time.sleep(self.cfg.settle_s)
        problems, _ = self._service_problems(active, before, first_pids=pids)
        if problems:
            return problems
        fails = self.run_check()
        if fails is None:
            return ["setup/check.py could not be run to its end"]
        new = sorted(fails - (base_fails or set()))
        if new and judge_check:
            return [f"setup/check.py: new FAIL: {name}" for name in new]
        for name in new:
            self.log(f"  setup/check.py FAIL (not judged in this run): {name}")
        self.log(f"  setup/check.py: {len(fails)} FAIL, {len(new)} new")
        return []

    def _switch(self, active, commit, orca_commit, force, rebuild):
        """Stop what must not run meanwhile; put ORCA and the checkout at the given commits; rebuild .venv."""
        for unit in STOP_FIRST:
            if unit in active:
                rc, _, err = self.systemctl("stop", unit, timeout=200)     # the manager's TimeoutStopSec is 160
                if rc != 0:
                    raise Problem(f"systemctl stop {unit} failed: {err}")
        self._step("services_stopped")
        checkout = ["checkout", "--quiet", "--detach"] + (["--force"] if force else [])
        if orca_commit:
            rc, _, err = self.git(self.cfg.orca, *checkout, orca_commit, timeout=300)
            self.cfg.sync()
            if rc != 0:
                raise Problem(f"ORCA: git checkout {short(orca_commit)} failed: {err}")
            self.log(f"  ORCA is at {short(orca_commit)}")
            self._step("orca_checked_out")
        rc, _, err = self.git(self.cfg.checkout, *checkout, commit, timeout=300)
        self.cfg.sync()
        if rc != 0:
            raise Problem(f"git checkout {short(commit)} failed: {err}")
        self.log(f"  the checkout is at {short(commit)}")
        self._step("checked_out")
        if rebuild:
            rc, out, err = run(as_owner(self.cfg.checkout) + self.cfg.build_venv_cmd, cwd=self.cfg.checkout, timeout=900)
            self.cfg.sync()
            if rc != 0:
                raise Problem(f"setup/build_venv.sh failed: {(err or out)[-400:]}")
            self.log("  .venv rebuilt from wheelhouse/")
            self._step("venv_built")

    def _restart(self, active):
        failed = []
        for unit in SERVICES:       # every one is tried: a failed telemetry must not leave the manager stopped
            if unit in active:
                rc, _, err = self.systemctl("restart", unit, timeout=120)
                if rc != 0:
                    failed.append(f"systemctl restart {unit} failed: {err}")
        if failed:
            raise Problem("; ".join(failed))
        self._step("restarted")

    def _start_stopped(self, active):
        """Last resort after an error of this program: do not leave the manager and alerts stopped."""
        for unit in reversed(STOP_FIRST):
            if unit in active and not self.is_active(unit):
                self.systemctl("start", unit, timeout=120)

    # ------------------------------------------------------------ the three commands

    def preflight(self, action, tag="", allow_protected=False, fetch=True):
        """Every check that needs no change. Returns the plan or raises Refusal."""
        cfg = self.cfg
        state = self.load_state()
        notes = []
        recovery = False
        if action == "to":
            if state["in_progress"]:
                raise Refusal("an earlier run was interrupted (see `radar-update status`). Undo it first: "
                              "sudo bin/radar-update rollback")
            if not TAG_RE.match(tag or ""):
                raise Refusal(f"not a tag name: {tag!r}")
            if fetch:
                rc, _, err = self.git(cfg.checkout, "fetch", "--quiet", "--tags", "origin", timeout=120)
                if rc != 0:
                    notes.append(f"git fetch failed (offline?): {' '.join(err.split())[-200:]}. Using the tags that are here")
            rc, commit, _ = self.git(cfg.checkout, "rev-parse", "--verify", "--quiet", f"refs/tags/{tag}^{{commit}}")
            if rc != 0 or not commit:
                raise Refusal(f"there is no tag {tag} in this checkout" + ("" if fetch else " (nothing was fetched)"))
            target = {"name": tag, "commit": commit}
        else:
            recovery = bool(state["in_progress"])
            target = state["in_progress"]["from"] if recovery else state["previous"]
            if not target:
                raise Refusal("no previous release is recorded: nothing to go back to. Use: radar-update to TAG")
            if not self.has_commit(cfg.checkout, target["commit"]):
                raise Refusal(f"the recorded commit {target['commit']} is not in this checkout any more")

        here = self.here()
        orca_to = ""
        if recovery:
            # The interrupted run meant to move ORCA: put it back where it was, also when its HEAD
            # still says the old commit (a checkout that was cut off moves HEAD last).
            if state["in_progress"].get("orca_to"):
                orca_to = target.get("orca_commit") or ""
        elif action == "to":
            want, now = self.pins(target["commit"]).get("orca_commit", ""), self.pins(here["commit"]).get("orca_commit", "")
            if want and want != now and want != here["orca_commit"]:
                orca_to = want
            repo_tag = self.pins(target["commit"]).get("repo_tag", "")
            if repo_tag and repo_tag != tag:
                raise Refusal(f"setup/pins.toml of {tag} says repo_tag = \"{repo_tag}\": setup/check.py would fail "
                              "on it. The release was not cut as setup/UPDATING.md says")
            if not repo_tag:
                notes.append(f"setup/pins.toml of {tag} has no repo_tag: setup/check.py will not check the release tag")
        elif target.get("orca_moved") and target.get("orca_commit") and here["orca_commit"] != target["orca_commit"]:
            orca_to = target["orca_commit"]

        if not recovery:
            if here["commit"] == target["commit"] and not orca_to:
                return {"nothing_to_do": True, "target": target, "here": here, "notes": notes}
            changed = self.modified(cfg.checkout)
            if changed:
                raise Refusal("tracked files in the checkout are modified:\n  " + "\n  ".join(changed) +
                              "\nCommit them, or put them back (git stash, git restore), then try again")
            why = self.would_checkout(cfg.checkout, target["commit"])
            if why:
                raise Refusal(f"git could not check out {show(target)}:\n  " + why.replace("\n", "\n  "))

        busy = self.collection_problem()
        if busy:
            raise Refusal(busy)

        paths = self.changed_paths(here["commit"], target["commit"])
        protected = classify(paths)
        if protected and not recovery:
            lines = []
            for group, found in protected.items():
                lines += [f"  {p}" for p in found] + [f"    -> {PROTECTED_ADVICE[group]}"]
            if not allow_protected:
                raise Refusal(f"{show(target)} differs from {show(here)} in protected paths:\n" + "\n".join(lines) +
                              "\nRead setup/UPDATING.md, \"Protected paths\". To go on anyway: --allow-protected")
            notes.append("protected paths change (--allow-protected); afterwards:\n" + "\n".join(lines))
        notes += [text for prefix, text in NOTES if any(p == prefix or p.startswith(prefix) for p in paths)]

        rebuild = recovery or "uv.lock" in paths
        if rebuild:
            problems = self._wheel_problems(target["commit"])
            if problems:
                raise Refusal(f"wheelhouse/ does not hold the wheels that uv.lock of {show(target)} names:\n  " +
                              "\n  ".join(problems) + "\nCopy them into wheelhouse/ or, online, run "
                              "setup/fetch_wheels.py from a checkout of that release (README.md)")

        if orca_to and not recovery:
            if not os.path.isdir(cfg.orca):
                raise Refusal(f"the release pins ORCA at {short(orca_to)}, but there is no ORCA checkout at {cfg.orca}")
            changed = self.modified(cfg.orca)
            if changed:
                raise Refusal(f"the release needs ORCA at {short(orca_to)}, but tracked files in {cfg.orca} are "
                              "modified:\n  " + "\n  ".join(changed) + "\nNothing is ever committed or discarded "
                              "there by this program. Put them back or commit them by hand, then try again")
            if not self.has_commit(cfg.orca, orca_to) and fetch:
                self.git(cfg.orca, "fetch", "--quiet", "origin", timeout=120)
            if not self.has_commit(cfg.orca, orca_to):
                raise Refusal(f"the release needs ORCA at {orca_to}, and that commit is not in {cfg.orca} "
                              "(a fetch did not bring it)")
            why = self.would_checkout(cfg.orca, orca_to)
            if why:
                raise Refusal(f"git could not check out {short(orca_to)} in {cfg.orca}:\n  " + why.replace("\n", "\n  "))

        return {"action": action, "recovery": recovery, "target": target, "here": here, "orca_to": orca_to,
                "rebuild": rebuild, "protected": bool(protected), "notes": notes, "previous": state["previous"]}

    def _wheel_problems(self, commit):
        rc, text, err = self.git(self.cfg.checkout, "show", f"{commit}:uv.lock")
        if rc != 0:
            return [f"cannot read uv.lock of {short(commit)}: {err}"]
        with tempfile.NamedTemporaryFile("w", suffix=".lock") as f:
            f.write(text + "\n")
            f.flush()
            try:
                return uvlock.wheelhouse_problems(f.name, os.path.join(self.cfg.checkout, "wheelhouse"))
            except (OSError, ValueError, KeyError) as e:
                return [f"uv.lock of {short(commit)} cannot be read: {e}"]

    def describe_plan(self, plan):
        here, target = plan["here"], plan["target"]
        if plan.get("nothing_to_do"):
            self.log(f"the checkout is already at {show(target)}: nothing to do")
        else:
            self.log(f"{'UNDO of an interrupted run' if plan['recovery'] else plan['action']}: {show(here)} -> {show(target)}"
                     + (f"; ORCA {short(here['orca_commit'])} -> {short(plan['orca_to'])}" if plan["orca_to"] else "; ORCA stays")
                     + ("; .venv is rebuilt" if plan["rebuild"] else ""))
        for note in plan["notes"]:
            self.log(f"note: {note}")

    def execute(self, action, tag="", allow_protected=False):
        """Check again, then do it. Returns the exit status."""
        self._prepare_state_dir()
        with open(os.path.join(self.cfg.state_dir, "lock")) as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise Refusal("another radar-update is running (journalctl -u radar-update -f)") from None
            self._log_to_file = True
            try:
                return self._execute(action, tag, allow_protected)
            finally:
                self._log_to_file = False

    def _execute(self, action, tag, allow_protected):
        plan = self.preflight(action, tag, allow_protected, fetch=False)
        self.describe_plan(plan)
        if plan.get("nothing_to_do"):
            return OK
        here, target, recovery = plan["here"], plan["target"], plan["recovery"]

        active = [unit for unit in SERVICES if self.is_active(unit)]
        before = {unit: self.read(unit) for unit in active}
        self.log(f"running now, and restarted later: {', '.join(active) or 'none of the services'}")
        base_fails = self.run_check()
        if base_fails is None and not recovery:
            raise Refusal("setup/check.py could not be run to its end before the update, so there is nothing to "
                          "compare with afterwards. Run it by hand and see why")
        self.log(f"setup/check.py before: {'could not be run' if base_fails is None else f'{len(base_fails)} FAIL'}")
        # An undo cannot be compared with the broken state it starts from, and a release that
        # changes installed files fails check.py until setup.sh has run: list, do not judge.
        judge = not recovery and not plan["protected"] and base_fails is not None

        state = self.load_state()
        if not recovery:
            state["in_progress"] = {"action": action, "from": here, "to": target, "orca_to": plan["orca_to"],
                                    "started_utc": utc()}
            self.save_state(state)
        self._step("recorded")

        try:
            problems = self._apply(active, before, base_fails, judge, target["commit"], plan["orca_to"],
                                   force=recovery, rebuild=plan["rebuild"])
            if not problems:
                if not recovery:
                    state["previous"] = dict(here, orca_moved=bool(plan["orca_to"]))
                return self._finish(state, action, here, target, "ok", "", OK,
                                    f"DONE: the unit is at {show(target)}, services restarted and verified")
            for p in problems:
                self.log(f"FAILED: {p}")
            if recovery:
                return self._finish(state, action, here, target, "failed", "; ".join(problems), ATTENTION,
                                    f"NOT VERIFIED: the checkout was put at {show(target)}, but: {'; '.join(problems)}. "
                                    "The record stays open. Fix the cause and run rollback again", keep=True)
            self.log(f"going back to {show(here)}")
            back = self._apply(active, before, base_fails, judge, here["commit"],
                               here["orca_commit"] if plan["orca_to"] else "", force=True, rebuild=plan["rebuild"])
            if not back:
                return self._finish(state, action, here, target, "rolled_back", "; ".join(problems), ROLLED_BACK,
                                    f"ROLLED BACK: the update to {show(target)} failed ({'; '.join(problems)}). "
                                    f"The unit is at {show(here)} again, services restarted and verified")
            for p in back:
                self.log(f"FAILED after going back: {p}")
            return self._finish(state, action, here, target, "failed", "; ".join(problems + back), ATTENTION,
                                f"NEEDS ATTENTION: the update to {show(target)} failed, and going back to {show(here)} "
                                f"did not verify either ({'; '.join(back)}). `radar-update status` says where the "
                                "checkout is. The record stays open: fix the cause and run rollback again", keep=True)
        except Exception:
            self._start_stopped(active)
            raise

    def _apply(self, active, before, base_fails, judge, commit, orca_commit, force, rebuild):
        try:
            self._switch(active, commit, orca_commit, force, rebuild)
            self._restart(active)
            problems = self._verify(active, before, base_fails, judge)
        except Problem as e:
            problems = [str(e)]
        if not problems:
            self._step("verified")
        return problems

    def _finish(self, state, action, here, target, result, detail, code, text, keep=False):
        if not keep:
            state["in_progress"] = None
        state["last"] = {"action": action, "from": here, "to": target, "result": result, "detail": detail,
                         "time_utc": utc()}
        self.save_state(state)
        self.log(text)
        return code

    def status(self):
        """Print where the unit is. Changes nothing."""
        cfg = self.cfg
        out = self._out
        pins = {}
        for title, repo, pin_key in (("this repository", cfg.checkout, "repo_tag"), ("ORCA", cfg.orca, "orca_commit")):
            out(f"{title}: {repo}")
            try:
                commit = self.head(repo)
                tags = self.tags_at(repo, commit)
                _, branch, _ = self.git(repo, "branch", "--show-current")
                out(f"  at        {' '.join(tags) or 'no tag'} ({commit}), {'branch ' + branch if branch else 'detached'}")
                if repo == cfg.checkout:
                    pins = self.pins(commit)
                want = pins.get(pin_key, "")
                have = tags if pin_key == "repo_tag" else [commit]
                out(f"  pin       {pin_key} = \"{want}\": " + ("not pinned" if not want else
                                                              "matches" if want in have else "DOES NOT MATCH"))
                changed = self.modified(repo)
                out("  tree      " + ("no modified tracked file" if not changed else
                                      f"{len(changed)} MODIFIED tracked file(s): " + ", ".join(c.split(maxsplit=1)[-1] for c in changed[:8])))
            except (Refusal, OSError) as e:
                out(f"  cannot be read: {e}")
        try:
            state = self.load_state()
        except Refusal as e:
            out(f"record: {e}")
            return ATTENTION
        prev = state["previous"]
        out(f"previous release (where `rollback` goes): {show(prev)}"
            + (f", ORCA {short(prev.get('orca_commit'))}" if prev and prev.get("orca_moved") else ""))
        last = state["last"]
        if last:
            out(f"last run: {last['action']} {show(last['from'])} -> {show(last['to'])}: {last['result']}"
                f" at {last['time_utc']}" + (f" ({last['detail']})" if last.get("detail") else ""))
        run_ = state["in_progress"]
        if run_:
            alive = self.systemctl("is-active", UPDATE_UNIT + ".service")[1] in ("active", "activating")
            out(f"IN PROGRESS since {run_['started_utc']}: {run_['action']} {show(run_['from'])} -> {show(run_['to'])}")
            out("  it is running now: journalctl -u radar-update -f" if alive else
                "  it is NOT running: it was interrupted or needs attention. The checkout may be between the two "
                "releases.\n  Undo it: sudo bin/radar-update rollback")
            return OK if alive else ATTENTION
        return OK


# ---------------------------------------------------------------- command line

def detach(cfg, updater, worker_args):
    """Run this program again as a transient systemd unit and follow its log. Returns the exit status."""
    updater._prepare_state_dir()
    run_id = f"{int(time.time())}-{os.getpid()}"
    offset = os.path.getsize(cfg.log_file)
    argv = [cfg.systemd_run, f"--unit={UPDATE_UNIT}", "--collect", "--quiet", "--service-type=exec",
            "--description=Radar release update (setup/update.py)",
            "/usr/bin/python3", "-B", "-E", "-s", os.path.abspath(__file__),
            *worker_args, "--foreground", "--no-fetch", "--run-id", run_id]
    rc, out, err = run(argv, timeout=60)
    if rc != 0:
        print(f"radar-update: could not start the unit {UPDATE_UNIT}: {err or out}\n"
              f"(if one is still there: systemctl status {UPDATE_UNIT}). Nothing was changed.", flush=True)
        return REFUSED
    print(f"radar-update: running as the systemd unit {UPDATE_UNIT}. It goes on if this connection is lost;\n"
          f"then: journalctl -u {UPDATE_UNIT}, {cfg.log_file}, and `radar-update status`.", flush=True)
    quiet_since = None
    try:
        with open(cfg.log_file) as f:
            f.seek(offset)
            while True:
                line = f.readline()
                if line.endswith("\n"):
                    quiet_since = None
                    m = re.search(rf"RESULT {re.escape(run_id)} (\d+)", line)
                    if m:
                        return int(m.group(1))
                    print(line.rstrip("\n"), flush=True)
                    continue
                if updater.systemctl("is-active", UPDATE_UNIT + ".service")[1] not in ("active", "activating"):
                    quiet_since = quiet_since or time.monotonic()
                    if time.monotonic() - quiet_since > 5:
                        print("radar-update: the unit ended without a result. See `radar-update status` and "
                              f"journalctl -u {UPDATE_UNIT}", flush=True)
                        return ATTENTION
                time.sleep(0.5)
    except KeyboardInterrupt:
        print(f"\nradar-update: no longer following. The update goes on: journalctl -u {UPDATE_UNIT} -f", flush=True)
        return ATTENTION


def main(argv=None):
    top = parser = argparse.ArgumentParser(prog="radar-update", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter, allow_abbrev=False)
    common = argparse.ArgumentParser(add_help=False, allow_abbrev=False)
    parser = common         # the options follow the command: radar-update to TAG --allow-protected
    parser.add_argument("--allow-protected", action="store_true")
    parser.add_argument("--no-fetch", action="store_true")
    parser.add_argument("--foreground", action="store_true")
    # For tests, and for a checkout or an ORCA tree that is somewhere else:
    parser.add_argument("--checkout", default=REPO, help=argparse.SUPPRESS)
    parser.add_argument("--orca", default="", help=argparse.SUPPRESS)
    parser.add_argument("--state-dir", default=DEFAULT_STATE_DIR, help=argparse.SUPPRESS)
    parser.add_argument("--run-dir", default=status_files.DEFAULT_RUN_DIR, help=argparse.SUPPRESS)
    parser.add_argument("--systemctl", default=Config.systemctl, help=argparse.SUPPRESS)
    parser.add_argument("--systemd-run", default=Config.systemd_run, help=argparse.SUPPRESS)
    parser.add_argument("--check-cmd", default="", help=argparse.SUPPRESS)
    parser.add_argument("--build-venv-cmd", default="", help=argparse.SUPPRESS)
    parser.add_argument("--wait", type=float, default=Config.wait_s, help=argparse.SUPPRESS)
    parser.add_argument("--settle", type=float, default=Config.settle_s, help=argparse.SUPPRESS)
    parser.add_argument("--max-age", type=float, default=0.0, help=argparse.SUPPRESS)
    parser.add_argument("--run-id", default="", help=argparse.SUPPRESS)
    sub = top.add_subparsers(dest="command", required=True)
    sub.add_parser("status", parents=[common], allow_abbrev=False)
    sub.add_parser("to", parents=[common], allow_abbrev=False).add_argument("tag")
    sub.add_parser("rollback", parents=[common], allow_abbrev=False)
    args = top.parse_args(argv)

    cfg = Config(checkout=args.checkout, orca=args.orca, state_dir=args.state_dir, run_dir=args.run_dir,
                 systemctl=args.systemctl, systemd_run=args.systemd_run,
                 check_cmd=[args.check_cmd] if args.check_cmd else [],
                 build_venv_cmd=[args.build_venv_cmd] if args.build_venv_cmd else [],
                 wait_s=args.wait, settle_s=args.settle)
    if args.max_age:
        cfg.max_age_s = {name: args.max_age for name in cfg.max_age_s}
    updater = Updater(cfg)
    if args.command == "status":
        return updater.status()
    if args.systemctl == Config.systemctl and os.geteuid() != 0:
        print(f"radar-update: restarting the services needs root: sudo {os.path.join(cfg.checkout, 'bin', 'radar-update')} "
              f"{' '.join(argv if argv is not None else sys.argv[1:])}", flush=True)
        return USAGE
    tag = getattr(args, "tag", "")
    code = None
    try:
        if not args.foreground:
            plan = updater.preflight(args.command, tag, args.allow_protected, fetch=not args.no_fetch)
            updater.describe_plan(plan)
            if plan.get("nothing_to_do"):
                return OK
            passed = [args.command] + ([tag] if tag else []) + (["--allow-protected"] if args.allow_protected else [])
            passed += ["--checkout", cfg.checkout, "--orca", cfg.orca, "--state-dir", cfg.state_dir,
                       "--run-dir", cfg.run_dir, "--systemctl", cfg.systemctl, "--wait", str(cfg.wait_s),
                       "--settle", str(cfg.settle_s), "--max-age", str(args.max_age)]
            passed += (["--check-cmd", args.check_cmd] if args.check_cmd else [])
            passed += (["--build-venv-cmd", args.build_venv_cmd] if args.build_venv_cmd else [])
            return detach(cfg, updater, passed)
        if not args.no_fetch and args.command == "to":
            updater.preflight(args.command, tag, args.allow_protected, fetch=True)     # for the fetch
        code = updater.execute(args.command, tag, args.allow_protected)
    except Refusal as e:
        updater._log_to_file = bool(args.run_id)
        updater.log(f"REFUSED, nothing was changed: {e}")
        code = REFUSED
    except Exception as e:      # an error of this program: say so in the log that is being followed
        updater._log_to_file = bool(args.run_id)
        updater.log(f"ERROR in radar-update itself: {type(e).__name__}: {e}. See `radar-update status`")
        code = ATTENTION
    finally:
        if args.run_id and code is not None:
            updater._log_to_file = True
            updater.log(f"RESULT {args.run_id} {code}")
    return code


if __name__ == "__main__":
    cli.run(main)
