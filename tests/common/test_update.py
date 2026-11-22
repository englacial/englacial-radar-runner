"""setup/update.py (bin/radar-update), run for real against temporary git repositories and
stand-ins for systemctl, systemd-run, setup/check.py and setup/build_venv.sh
(fake_update_tool.py).

Nothing here can touch the real services, the real checkout or ~/orca: every path the
program uses (checkout, ORCA, state directory, status files, systemctl) is given to it and
lies under tmp_path, and no test runs it with its defaults.
"""
import hashlib
import json
import os
import subprocess
import sys
import time

import pytest

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(REPO, "setup"))
import update  # noqa: E402

FAKE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fake_update_tool.py")
T, W, M, A = update.TELEMETRY, update.WATCHER, update.MANAGER, update.ALERTS
RESTART_ALL = [f"systemctl stop {A}", f"systemctl stop {M}", f"systemctl restart {T}", f"systemctl restart {W}",
               f"systemctl restart {M}", f"systemctl restart {A}"]
HEALTHY = {"telemetry": {"state": "ok"}, "watcher": {"ok": True, "reason": "", "radar": {"running": False}},
           "manager": {"state": "ready", "idle": True, "run_wanted": False}, "alerts": {"running": True}}
WHEELS = {"one": b"wheel one", "two": b"wheel two", "three": b"wheel three"}


def git(repo, *args):
    p = subprocess.run(["git", "-c", "user.name=test", "-c", "user.email=test@example.invalid", "-C", str(repo), *args],
                       capture_output=True, text=True)
    assert p.returncode == 0, p.stderr
    return p.stdout.strip()


def lock_text(*names):
    text = 'version = 1\n\n[[package]]\nname = "this-project"\nversion = "0.1"\nsource = { virtual = "." }\n'
    for name in names:
        digest = hashlib.sha256(WHEELS[name]).hexdigest()
        text += (f'\n[[package]]\nname = "{name}"\nversion = "1"\nsource = {{ registry = "https://pypi.org/simple" }}\n'
                 f'wheels = [\n    {{ url = "https://example.invalid/x/{name}-1-py3-none-any.whl", '
                 f'hash = "sha256:{digest}", size = 1 }},\n]\n')
    return text


class PowerCut(BaseException):
    """The program stops dead at a step, as at a power cut or a kill."""


class World:
    """A unit at release v1: an upstream repository, the unit's clone of it, an ORCA tree, four services."""

    def __init__(self, tmp_path, monkeypatch):
        self.tmp = tmp_path
        for var in ("GIT_CONFIG_GLOBAL", "GIT_CONFIG_SYSTEM"):
            monkeypatch.setenv(var, os.devnull)
        monkeypatch.setenv("FAKE_UPDATE_WORLD", str(tmp_path))
        self.bin = tmp_path / "bin"
        self.bin.mkdir()
        for tool in ("systemctl", "systemd-run", "check", "build_venv"):
            os.symlink(FAKE, self.bin / tool)
        self.run_dir = tmp_path / "run"
        self.run_dir.mkdir()
        self.state_dir = tmp_path / "state"

        self.orca = tmp_path / "orca"
        self.orca.mkdir()
        git(self.orca, "init", "-q", "-b", "main")
        (self.orca / "radar.cpp").write_text("one\n")
        git(self.orca, "add", "-A")
        git(self.orca, "commit", "-q", "-m", "one")
        self.orca1 = git(self.orca, "rev-parse", "HEAD")
        (self.orca / "radar.cpp").write_text("two\n")
        git(self.orca, "commit", "-q", "-am", "two")
        self.orca2 = git(self.orca, "rev-parse", "HEAD")
        git(self.orca, "checkout", "-q", "-b", "work", self.orca1)

        self.upstream = tmp_path / "upstream"
        self.upstream.mkdir()
        git(self.upstream, "init", "-q", "-b", "main")
        self.release("v1", {
            ".gitignore": ".venv/\nwheelhouse/\n", "behaviour.json": "{}", "check_fails.txt": "", "code.py": "1\n",
            "uv.lock": lock_text("one"), "power/service.py": "1\n", "power/README.md": "1\n", "config/power.toml": "1\n",
            "systemd/radar-power.service": "1\n", "setup/files/etc/x.conf": "1\n", "setup/setup.sh": "1\n",
            "tools/sdr_gpio_safe/tool.cpp": "1\n", "tools/sdr_gpio_safe/README.md": "1\n",
            "bin/radar-manager-stop-hook": "1\n", "radar_runner/manager/radarctl.py": "1\n"}, pull=False)
        self.checkout = tmp_path / "checkout"
        git(tmp_path, "clone", "-q", str(self.upstream), str(self.checkout))
        (self.checkout / "wheelhouse").mkdir()
        for name in ("one", "two"):
            (self.checkout / "wheelhouse" / f"{name}-1-py3-none-any.whl").write_bytes(WHEELS[name])
        (self.checkout / ".venv").mkdir()
        (self.checkout / ".venv" / "built-from").write_text(lock_text("one"))
        self.v1 = self.head()
        self.boot()

    def release(self, tag, files, orca=None, repo_tag=None, pull=True):
        """Commit `files` upstream on top of the last release and tag it; the unit fetches it unless pull=False."""
        for rel, content in files.items():
            path = self.upstream / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content)
        pins = self.upstream / "setup" / "pins.toml"
        pins.parent.mkdir(exist_ok=True)
        old = pins.read_text().split('"')[1] if pins.exists() else self.orca1
        pins.write_text(f'orca_commit = "{orca or old}"\nrepo_tag = "{tag if repo_tag is None else repo_tag}"\n')
        git(self.upstream, "add", "-A")
        git(self.upstream, "commit", "-q", "-m", tag)
        git(self.upstream, "tag", "-a", "-m", tag, tag)
        if pull:
            git(self.checkout, "fetch", "-q", "--tags", "origin")
        return git(self.upstream, "rev-parse", "HEAD")

    def boot(self, active=(T, W, M, A), **fields):
        """All services running with fresh, healthy status files, as after a boot."""
        self.save({"checkout": str(self.checkout), "run_dir": str(self.run_dir), "active": [], "pid": 100, "log": []})
        for unit in active:
            name = unit[len("radar-"):-len(".service")]
            self.write_status(name, **fields.get(name, {}))
        world = self.load()
        world["active"] = list(active)
        self.save(world)

    def write_status(self, name, age_s=0.0, **fields):
        world = self.load()
        world["pid"] += 1
        self.save(world)
        with open("/proc/sys/kernel/random/boot_id") as f:
            boot_id = f.read().strip()
        body = dict(HEALTHY[name], **fields, time=time.time(), boot_id=boot_id, pid=world["pid"],
                    uptime_s=time.clock_gettime(time.CLOCK_BOOTTIME) - age_s)
        (self.run_dir / f"{name}.json").write_text(json.dumps(body))

    def load(self):
        return json.loads((self.tmp / "world.json").read_text())

    def save(self, world):
        (self.tmp / "world.json").write_text(json.dumps(world))

    def log(self):
        return self.load()["log"]

    def head(self, repo=None):
        return git(repo or self.checkout, "rev-parse", "HEAD")

    def state(self):
        return json.loads((self.state_dir / "state.json").read_text())

    def config(self, **kw):
        return update.Config(checkout=str(self.checkout), orca=str(self.orca), state_dir=str(self.state_dir),
                             run_dir=str(self.run_dir), systemctl=str(self.bin / "systemctl"),
                             systemd_run=str(self.bin / "systemd-run"), check_cmd=[str(self.bin / "check")],
                             build_venv_cmd=[str(self.bin / "build_venv")], wait_s=kw.pop("wait_s", 0.3), settle_s=0.0,
                             poll_s=0.05, max_age_s=kw.pop("max_age_s", {n: 3600.0 for n, _ in update.SERVICES.values()}),
                             sync=lambda: None, **kw)

    def updater(self, **kw):
        self.lines = []
        return update.Updater(self.config(**kw), out=self.lines.append)

    def to(self, tag, allow_protected=False, **kw):
        return self.updater(**kw).execute("to", tag, allow_protected)

    def rollback(self, allow_protected=False, **kw):
        return self.updater(**kw).execute("rollback", "", allow_protected)

    def text(self):
        return "\n".join(self.lines)

    def cli_args(self):
        return ["--checkout", str(self.checkout), "--orca", str(self.orca), "--state-dir", str(self.state_dir),
                "--run-dir", str(self.run_dir), "--systemctl", str(self.bin / "systemctl"),
                "--systemd-run", str(self.bin / "systemd-run"), "--check-cmd", str(self.bin / "check"),
                "--build-venv-cmd", str(self.bin / "build_venv"), "--wait", "0.3", "--settle", "0", "--max-age", "3600"]

    def unchanged(self):
        """Nothing was done: the checkout and ORCA are where they were and no service was touched."""
        return (self.head() == self.v1 and self.head(self.orca) == self.orca1 and self.log() == []
                and git(self.checkout, "status", "--porcelain", "--untracked-files=no") == "")


@pytest.fixture
def world(tmp_path, monkeypatch):
    return World(tmp_path, monkeypatch)


def refused(world, *args, **kw):
    with pytest.raises(update.Refusal) as e:
        world.to(*args, **kw) if args else world.rollback(**kw)
    assert not (world.state_dir / "state.json").exists() or not world.state()["in_progress"]
    return str(e.value)


# ---------------------------------------------------------------- update and rollback

def test_update_then_rollback_then_forward_again(world):
    v2 = world.release("v2", {"code.py": "2\n"})
    assert world.to("v2") == update.OK
    assert world.head() == v2 and (world.checkout / "code.py").read_text() == "2\n"
    assert world.log() == ["check"] + RESTART_ALL + ["check"]            # check.py before and after
    state = world.state()
    assert state["in_progress"] is None and state["last"]["result"] == "ok"
    assert state["previous"]["commit"] == world.v1 and state["previous"]["name"] == "v1"
    assert "DONE: the unit is at v2" in world.text()
    assert "v2" in (world.state_dir / "update.log").read_text()

    assert world.rollback() == update.OK
    assert world.head() == world.v1 and world.state()["previous"]["commit"] == v2
    assert world.rollback() == update.OK                                 # rollback of a rollback: forward again
    assert world.head() == v2
    assert git(world.checkout, "status", "--porcelain") == ""


def test_the_power_service_gpsd_and_the_receiver_check_are_never_touched(world):
    world.release("v2", {"code.py": "2\n", "behaviour.json": json.dumps({"status": {"watcher": {"ok": False}}})})
    assert world.to("v2") == update.ROLLED_BACK
    assert world.log() and not [l for l in world.log() if "power" in l or "gps" in l]
    assert {l.split()[-1] for l in world.log() if l.startswith("systemctl")} == {T, W, M, A}


def test_already_at_the_tag_does_nothing(world):
    assert world.to("v1") == update.OK
    assert world.unchanged() and "nothing to do" in world.text()


def test_only_services_that_were_running_are_restarted(world):
    world.release("v2", {"code.py": "2\n"})
    world.boot(active=(T, W))
    assert world.to("v2") == update.OK
    assert [l for l in world.log() if l.startswith("systemctl")] == [f"systemctl restart {T}", f"systemctl restart {W}"]
    assert sorted(world.load()["active"]) == sorted([T, W])


# ---------------------------------------------------------------- refusals

@pytest.mark.parametrize("fields, expect", [
    ({"manager": {"state": "recording", "idle": False}}, "busy (state recording"),
    ({"manager": {"state": "starting", "idle": False}}, "state starting"),
    ({"manager": {"state": "not_ready", "run_wanted": True}}, "a run is wanted"),
    ({"manager": {"making_amp_safe": True}}, "made safe"),
    ({"manager": {"age_s": 7200}}, "status file is not usable"),
    ({"watcher": {"radar": {"running": True}}}, "watcher sees a radar process"),
])
def test_refuses_while_a_collection_runs_or_may_start(world, fields, expect):
    world.release("v2", {"code.py": "2\n"})
    world.boot(**fields)
    assert expect in refused(world, "v2")
    assert world.unchanged()


def test_a_stopped_manager_with_an_old_status_file_does_not_block(world):
    world.release("v2", {"code.py": "2\n"})
    world.boot(active=(T, W, A))
    world.write_status("manager", age_s=7200, state="recording", idle=False)
    assert world.to("v2") == update.OK


def test_refuses_modified_tracked_files_and_ignores_untracked_ones(world):
    world.release("v2", {"code.py": "2\n"})
    (world.checkout / "notes-untracked.txt").write_text("mine\n")
    (world.checkout / "code.py").write_text("edited\n")
    assert "code.py" in refused(world, "v2")
    assert world.head() == world.v1 and world.log() == [] and (world.checkout / "code.py").read_text() == "edited\n"
    git(world.checkout, "checkout", "code.py")
    assert world.to("v2") == update.OK
    assert (world.checkout / "notes-untracked.txt").read_text() == "mine\n"


def test_refuses_when_an_untracked_file_is_in_the_way(world):
    world.release("v2", {"new.py": "from the release\n"})
    (world.checkout / "new.py").write_text("mine\n")
    assert "new.py" in refused(world, "v2")
    assert world.unchanged() and (world.checkout / "new.py").read_text() == "mine\n"


@pytest.mark.parametrize("tag", ["v9", "main", "-f", "v1;x", ""])
def test_refuses_a_tag_that_is_not_there(world, tag):
    assert "tag" in refused(world, tag)
    assert world.unchanged()


def test_refuses_a_release_whose_pins_name_another_tag(world):
    world.release("v2", {"code.py": "2\n"}, repo_tag="v1")
    assert "repo_tag" in refused(world, "v2")
    assert world.unchanged()


def test_rollback_with_nothing_recorded_is_refused(world):
    assert "no previous release" in refused(world)
    assert world.unchanged()


def test_refuses_when_check_py_cannot_run_before_the_update(world):
    world.release("v2", {"code.py": "2\n"})
    git(world.checkout, "rm", "-q", "--cached", "check_fails.txt")       # the stand-in check then cannot run ...
    os.remove(world.checkout / "check_fails.txt")
    git(world.checkout, "commit", "-q", "-m", "local")                   # ... at a clean local commit
    world.v1 = world.head()
    assert "check.py could not be run" in refused(world, "v2")
    assert world.head() == world.v1 and world.log() == ["check"]


def test_a_second_run_is_refused_while_one_holds_the_lock(world):
    import fcntl
    world.release("v2", {"code.py": "2\n"})
    world.updater()._prepare_state_dir()
    with open(world.state_dir / "lock") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        assert "another radar-update" in refused(world, "v2")
    assert world.unchanged()


def test_an_unreadable_record_is_refused_and_not_overwritten(world):
    world.release("v2", {"code.py": "2\n"})
    world.state_dir.mkdir()
    (world.state_dir / "state.json").write_text("{half")
    with pytest.raises(update.Refusal, match="cannot be read"):
        world.to("v2")
    assert world.unchanged() and (world.state_dir / "state.json").read_text() == "{half"
    assert world.updater().status() == update.ATTENTION


# ---------------------------------------------------------------- protected paths

@pytest.mark.parametrize("path", ["power/service.py", "config/power.toml", "systemd/radar-power.service",
                                  "systemd/radar-new.service", "setup/files/etc/x.conf",
                                  "tools/sdr_gpio_safe/tool.cpp", "bin/radar-manager-stop-hook"])
def test_a_release_that_touches_a_protected_path_is_refused_without_the_flag(world, path):
    v2 = world.release("v2", {"code.py": "2\n", path: "2\n"})
    why = refused(world, "v2")
    assert f"  {path}\n" in why and "--allow-protected" in why and "code.py" not in why
    assert world.unchanged()
    assert world.to("v2", allow_protected=True) == update.OK
    assert world.head() == v2 and path in world.text()
    assert "protected" in refused(world)                                 # and so is the way back
    assert world.rollback(allow_protected=True) == update.OK
    assert world.head() == world.v1


def test_documents_beside_protected_code_are_not_protected(world):
    world.release("v2", {"power/README.md": "2\n", "tools/sdr_gpio_safe/README.md": "2\n", "powerful.py": "2\n",
                         "setup/setup.sh": "2\n", "radar_runner/manager/radarctl.py": "2\n"})
    assert world.to("v2") == update.OK and "setup/setup.sh changed" in world.text()


def test_the_diff_is_against_the_release_left_not_the_one_before(world):
    world.release("v2", {"power/service.py": "2\n"})
    v3 = world.release("v3", {"code.py": "3\n"})
    assert "power/service.py" in refused(world, "v3")                    # v1 -> v3 carries v2's change
    assert world.to("v2", allow_protected=True) == update.OK
    assert world.to("v3") == update.OK and world.head() == v3            # v2 -> v3 does not


def test_with_protected_paths_new_check_failures_are_listed_not_judged(world):
    v2 = world.release("v2", {"setup/files/etc/x.conf": "2\n", "check_fails.txt": "/etc/x.conf\n"})
    assert world.to("v2", allow_protected=True) == update.OK
    assert world.head() == v2 and "FAIL (not judged in this run): /etc/x.conf" in world.text()


def test_classify():
    assert update.classify(["power/logic.py", "power/README.md", "powerx/a", "systemd/a.service", "setup/check.py",
                            "radar_runner/manager/radarctl.py", "bin/radar-manager-stop-hook", "setup/setup.sh"]) == {
        "power": ["power/logic.py"], "installed": ["systemd/a.service"], "hooks": ["bin/radar-manager-stop-hook"]}


# ---------------------------------------------------------------- verification and the automatic rollback

@pytest.mark.parametrize("files, expect", [
    ({"behaviour.json": json.dumps({"status": {"watcher": {"ok": False, "reason": "broken"}}})}, "watcher: not ok: broken"),
    ({"behaviour.json": json.dumps({"status": {"telemetry": {"state": "degraded"}}})}, "telemetry: state 'degraded'"),
    ({"behaviour.json": json.dumps({"status": {"manager": {"state": "fault"}}})}, "manager: state 'fault'"),
    ({"behaviour.json": json.dumps({"status": {"alerts": {"running": False}}})}, "alerts: not running"),
    ({"behaviour.json": json.dumps({"fail_restart": [T]})}, f"systemctl restart {T} failed"),
    ({"behaviour.json": json.dumps({"fail_restart": [M]})}, f"systemctl restart {M} failed"),
    ({"behaviour.json": json.dumps({"no_status": ["watcher"]})}, "watcher: the status file is still written by the old"),
    ({"check_fails.txt": "watchdog\n"}, "setup/check.py: new FAIL: watchdog"),
    ({"uv.lock": lock_text("two"), "behaviour.json": json.dumps({"venv_fail": True})}, "build_venv.sh failed"),
])
def test_a_release_that_does_not_verify_is_rolled_back(world, files, expect):
    world.release("v2", dict({"code.py": "2\n"}, **files))
    assert world.to("v2") == update.ROLLED_BACK
    assert expect in world.text() and "ROLLED BACK" in world.text()
    assert world.head() == world.v1 and (world.checkout / "code.py").read_text() == "1\n"
    assert git(world.checkout, "status", "--porcelain") == ""
    assert sorted(world.load()["active"]) == sorted([T, W, M, A])
    assert (world.checkout / ".venv" / "built-from").read_text() == lock_text("one")
    systemctl = [l for l in world.log() if l.startswith("systemctl")]
    assert systemctl[-6:] == RESTART_ALL                                 # the old release was restarted in full
    state = world.state()
    assert state["in_progress"] is None and state["previous"] is None and state["last"]["result"] == "rolled_back"
    assert expect in state["last"]["detail"]
    assert world.updater().status() == update.OK


def test_a_status_file_that_stops_being_written_fails(world):
    world.release("v2", {"code.py": "2\n"})
    ages = {n: 3600.0 for n, _ in update.SERVICES.values()}
    world.boot()
    # The stand-in writes each status file once; with an age limit of 0 the one of alerts is always too old.
    # That holds for the old release as well, so the way back does not verify either.
    assert world.to("v2", max_age_s=dict(ages, alerts=0.0), wait_s=0.2) == update.ATTENTION
    assert "alerts: status file stale" in world.text() and world.head() == world.v1


def test_failures_and_ill_health_from_before_the_update_are_not_held_against_it(world):
    v2 = world.release("v2", {"code.py": "2\n", "check_fails.txt": "old problem\n",
                              "behaviour.json": json.dumps({"status": {"watcher": {"ok": False}}})})
    for rel, content in (("check_fails.txt", "old problem\n"), ("behaviour.json", '{"status": {"watcher": {"ok": false}}}')):
        (world.checkout / rel).write_text(content)
    git(world.checkout, "commit", "-q", "-am", "the unit as it is")
    world.boot(watcher={"ok": False})
    assert world.to("v2") == update.OK
    assert world.head() == v2


def test_when_going_back_does_not_verify_either_the_record_stays_open(world):
    world.release("v2", {"code.py": "2\n", "behaviour.json": json.dumps({"fail_restart": [W]})})

    def hook(step):
        if step == "checked_out":                                        # from now on the watcher never starts
            w = world.load()
            w["fail_restart"] = [W]
            world.save(w)

    assert world.to("v2", step_hook=hook) == update.ATTENTION
    assert world.head() == world.v1 and "NEEDS ATTENTION" in world.text()
    assert M in world.load()["active"] and A in world.load()["active"]   # not left stopped
    state = world.state()
    assert state["in_progress"]["from"]["commit"] == world.v1 and state["last"]["result"] == "failed"
    assert world.updater().status() == update.ATTENTION
    assert "interrupted" in refused_open(world, "v2")

    w = world.load()
    w["fail_restart"] = []
    world.save(w)
    assert world.rollback() == update.OK                                 # the cause fixed: rollback closes the record
    assert world.state()["in_progress"] is None and world.head() == world.v1


def refused_open(world, tag):
    with pytest.raises(update.Refusal) as e:
        world.to(tag)
    return str(e.value)


def test_an_error_of_the_program_itself_does_not_leave_the_manager_stopped(world):
    world.release("v2", {"code.py": "2\n"})

    def hook(step):
        if step == "checked_out":
            raise RuntimeError("a bug")

    with pytest.raises(RuntimeError):
        world.to("v2", step_hook=hook)
    assert M in world.load()["active"] and A in world.load()["active"]
    assert world.state()["in_progress"]


# ---------------------------------------------------------------- interruptions

STEPS = ["recorded", "services_stopped", "orca_checked_out", "checked_out", "venv_built", "restarted", "verified"]


@pytest.mark.parametrize("step", STEPS)
@pytest.mark.parametrize("torn", [False, True])
def test_rollback_after_a_cut_at_each_step(world, step, torn):
    world.release("v2", {"code.py": "2\n", "extra.py": "2\n", "uv.lock": lock_text("two")}, orca=world.orca2)

    def hook(name):
        if name == step:
            raise PowerCut()

    with pytest.raises(PowerCut):
        world.to("v2", step_hook=hook)
    record = world.state()
    assert record["in_progress"]["from"]["commit"] == world.v1           # written before anything changed
    assert record["in_progress"]["from"]["orca_commit"] == world.orca1 and record["previous"] is None
    if step in ("recorded", "services_stopped"):
        assert world.head() == world.v1 and world.head(world.orca) == world.orca1
    if torn:                                                             # the cut left files half written
        (world.checkout / "code.py").write_text("")
        (world.checkout / "behaviour.json").write_text("{to")
        (world.orca / "radar.cpp").write_text("")
        (world.checkout / ".venv" / "built-from").write_text("half")

    world.boot()                                                         # power returns: everything starts
    assert world.updater().status() == update.ATTENTION
    assert "NOT running" in world.text() and "rollback" in world.text()
    assert "interrupted" in refused_open(world, "v2")
    assert world.log() == []

    assert world.rollback() == update.OK
    assert world.head() == world.v1 and world.head(world.orca) == world.orca1
    assert git(world.checkout, "status", "--porcelain") == "" and git(world.orca, "status", "--porcelain") == ""
    assert (world.checkout / "code.py").read_text() == "1\n" and (world.orca / "radar.cpp").read_text() == "one\n"
    assert (world.checkout / ".venv" / "built-from").read_text() == lock_text("one")
    assert [l for l in world.log() if l.startswith("systemctl")] == RESTART_ALL
    record = world.state()
    assert record["in_progress"] is None and record["previous"] is None and record["last"]["result"] == "ok"
    assert world.updater().status() == update.OK
    assert world.to("v2") == update.OK                                   # and the update can be done again


@pytest.mark.parametrize("step", ["services_stopped", "orca_checked_out", "checked_out", "venv_built", "restarted"])
def test_rollback_after_a_cut_during_the_automatic_rollback(world, step):
    world.release("v2", {"code.py": "2\n", "uv.lock": lock_text("two"), "check_fails.txt": "new\n"}, orca=world.orca2)
    seen = []

    def hook(name):
        seen.append(name)
        if name == step and seen.count(name) == 2:                       # the second time: on the way back
            raise PowerCut()

    with pytest.raises(PowerCut):
        world.to("v2", step_hook=hook)
    world.boot()
    assert world.updater().status() == update.ATTENTION
    assert world.rollback() == update.OK
    assert world.head() == world.v1 and world.head(world.orca) == world.orca1
    assert (world.checkout / ".venv" / "built-from").read_text() == lock_text("one")
    assert world.state()["in_progress"] is None


def test_undoing_an_interrupted_run_still_refuses_while_a_collection_runs(world):
    world.release("v2", {"code.py": "2\n"})

    def hook(name):
        if name == "checked_out":
            raise PowerCut()

    with pytest.raises(PowerCut):
        world.to("v2", step_hook=hook)
    world.boot(manager={"state": "recording", "idle": False})
    with pytest.raises(update.Refusal, match="busy"):
        world.rollback()
    assert world.log() == [] and world.state()["in_progress"]


def test_the_record_is_replaced_whole_and_synced(world, monkeypatch):
    world.release("v2", {"code.py": "2\n"})
    synced, real = [], os.fsync
    monkeypatch.setattr(os, "fsync", lambda fd: (synced.append(os.fstat(fd).st_mode), real(fd))[1])
    order = []
    assert world.to("v2", step_hook=lambda s: order.append((s, len(synced), world.head()))) == update.OK
    step, fsyncs, head = order[0]
    assert step == "recorded" and fsyncs >= 2 and head == world.v1        # file and directory, before the checkout
    assert [n for n in os.listdir(world.state_dir) if n.endswith(".tmp")] == []


# ---------------------------------------------------------------- .venv

def test_venv_is_rebuilt_only_when_the_lock_changes(world):
    world.release("v2", {"code.py": "2\n"})
    world.release("v3", {"uv.lock": lock_text("one", "two")})
    assert world.to("v2") == update.OK and "build_venv" not in world.log()
    assert world.to("v3") == update.OK and world.log().count("build_venv") == 1
    assert (world.checkout / ".venv" / "built-from").read_text() == lock_text("one", "two")
    log = world.log()
    assert log.index("build_venv") < log.index(f"systemctl restart {T}", log.index("build_venv"))
    assert world.rollback() == update.OK
    assert (world.checkout / ".venv" / "built-from").read_text() == lock_text("one")


def test_missing_wheels_are_found_before_anything_changes(world):
    world.release("v2", {"uv.lock": lock_text("one", "three")})
    assert "three-1-py3-none-any.whl: missing" in refused(world, "v2")
    assert world.unchanged()
    (world.checkout / "wheelhouse" / "three-1-py3-none-any.whl").write_bytes(b"not that wheel")
    assert "SHA-256 differs" in refused(world, "v2")
    assert world.unchanged()


# ---------------------------------------------------------------- ORCA

def orca_refs(world):
    return git(world.orca, "for-each-ref"), git(world.orca, "rev-list", "--all", "--count")


def test_orca_follows_a_changed_pin_and_comes_back(world):
    refs = orca_refs(world)
    (world.orca / "notes-untracked.md").write_text("mine\n")             # untracked files do not block
    world.release("v2", {"code.py": "2\n"}, orca=world.orca2)
    assert world.to("v2") == update.OK
    assert world.head(world.orca) == world.orca2 and (world.orca / "radar.cpp").read_text() == "two\n"
    assert world.state()["previous"]["orca_commit"] == world.orca1 and world.state()["previous"]["orca_moved"]
    assert world.rollback() == update.OK
    assert world.head(world.orca) == world.orca1 and (world.orca / "radar.cpp").read_text() == "one\n"
    assert orca_refs(world) == refs                                      # no commit, no branch moved
    assert (world.orca / "notes-untracked.md").read_text() == "mine\n"


def test_orca_is_left_alone_when_the_pin_does_not_change(world):
    git(world.orca, "checkout", "-q", "main")                            # not at the pin, on purpose
    (world.orca / "radar.cpp").write_text("being worked on\n")           # and modified
    world.release("v2", {"code.py": "2\n"})
    assert world.to("v2") == update.OK
    assert world.head(world.orca) == world.orca2 and (world.orca / "radar.cpp").read_text() == "being worked on\n"
    assert world.rollback() == update.OK
    assert world.head(world.orca) == world.orca2 and git(world.orca, "branch", "--show-current") == "main"


def test_orca_with_modified_tracked_files_refuses_before_anything_changes(world):
    world.release("v2", {"code.py": "2\n"}, orca=world.orca2)
    (world.orca / "radar.cpp").write_text("edited\n")
    assert "radar.cpp" in refused(world, "v2")
    assert world.head() == world.v1 and world.log() == [] and (world.orca / "radar.cpp").read_text() == "edited\n"


def test_an_orca_commit_that_is_not_there_refuses_before_anything_changes(world):
    world.release("v2", {"code.py": "2\n"}, orca="1" * 40)
    assert "1" * 40 in refused(world, "v2")
    assert world.unchanged()


def test_a_missing_orca_checkout_refuses(world):
    world.release("v2", {"code.py": "2\n"}, orca=world.orca2)
    os.rename(world.orca, world.tmp / "orca-away")
    assert "no ORCA checkout" in refused(world, "v2")
    assert world.head() == world.v1 and world.log() == []


def test_a_failed_update_puts_orca_back(world):
    world.release("v2", {"code.py": "2\n", "check_fails.txt": "new\n"}, orca=world.orca2)
    assert world.to("v2") == update.ROLLED_BACK
    assert world.head(world.orca) == world.orca1 and git(world.orca, "status", "--porcelain") == ""


# ---------------------------------------------------------------- tags, offline and online

def test_a_local_tag_works_offline_and_an_unknown_one_is_refused(world):
    v2 = world.release("v2", {"code.py": "2\n"})
    world.release("v3", {"code.py": "3\n"}, pull=False)
    git(world.checkout, "remote", "set-url", "origin", str(world.tmp / "unreachable"))
    u = world.updater()
    plan = u.preflight("to", "v2")
    assert plan["target"]["commit"] == v2 and any("git fetch failed" in n for n in plan["notes"])
    with pytest.raises(update.Refusal, match="no tag v3"):
        u.preflight("to", "v3")
    assert world.to("v2") == update.OK


def test_the_fetch_brings_a_new_tag(world):
    v2 = world.release("v2", {"code.py": "2\n"}, pull=False)
    u = world.updater()
    with pytest.raises(update.Refusal, match="nothing was fetched"):
        u.preflight("to", "v2", fetch=False)
    assert u.preflight("to", "v2")["target"]["commit"] == v2
    assert world.head() == world.v1


# ---------------------------------------------------------------- status and the command line

def test_status(world, capsys):
    world.release("v2", {"code.py": "2\n"}, orca=world.orca2)
    assert world.updater().status() == update.OK
    text = world.text()
    assert f"at        v1 ({world.v1}), branch main" in text and 'repo_tag = "v1": matches' in text
    assert f'orca_commit = "{world.orca1}": matches' in text and "branch work" in text
    assert text.count("no modified tracked file") == 2 and "previous release (where `rollback` goes): none" in text

    assert world.to("v2") == update.OK
    (world.checkout / "code.py").write_text("edited\n")
    git(world.orca, "checkout", "-q", "main~1")
    assert world.updater().status() == update.OK
    text = world.text()
    assert "at        v2 (" in text and "detached" in text and "1 MODIFIED tracked file(s): code.py" in text
    assert "DOES NOT MATCH" in text and f"previous release (where `rollback` goes): v1 ({world.v1[:7]}), ORCA" in text
    assert "last run: to v1" in text and "-> v2" in text and ": ok at " in text
    assert world.log().count("check") == 2                               # status itself ran nothing


def test_command_line_detached_run(world, capsys):
    v2 = world.release("v2", {"code.py": "2\n"})
    assert update.main(["to", "v2"] + world.cli_args()) == update.OK
    out = capsys.readouterr().out
    assert world.head() == v2
    assert "running as the systemd unit radar-update" in out and "DONE: the unit is at v2" in out and "RESULT" not in out
    run_line = next(l for l in world.log() if l.startswith("systemd-run"))
    assert "--unit=radar-update" in run_line and "--foreground" in run_line and "--no-fetch" in run_line
    assert os.path.join(REPO, "setup", "update.py") in run_line

    assert update.main(["rollback"] + world.cli_args()) == update.OK
    assert world.head() == world.v1
    assert update.main(["status"] + world.cli_args()) == update.OK
    assert "last run: rollback" in capsys.readouterr().out


def test_command_line_reports_the_automatic_rollback_and_refusals(world, capsys):
    world.release("v2", {"code.py": "2\n", "check_fails.txt": "new\n"})
    assert update.main(["to", "v2"] + world.cli_args()) == update.ROLLED_BACK
    assert "ROLLED BACK" in capsys.readouterr().out and world.head() == world.v1
    assert update.main(["to", "v9"] + world.cli_args()) == update.REFUSED
    assert "REFUSED, nothing was changed: there is no tag v9" in capsys.readouterr().out
    assert not [l for l in world.log()[-1:] if "v9" in l]                # refused before the unit was started
    assert update.main(["to", "v2", "--foreground"] + world.cli_args()) == update.ROLLED_BACK


@pytest.mark.skipif(os.geteuid() == 0, reason="root may use the real systemctl")
def test_command_line_without_root_never_reaches_the_real_systemctl(world, capsys):
    world.release("v2", {"code.py": "2\n"})
    args = [a for a in world.cli_args()]
    i = args.index("--systemctl")
    del args[i:i + 2]
    assert update.main(["to", "v2"] + args) == update.USAGE
    assert "needs root" in capsys.readouterr().out and world.unchanged()


def test_wrapper_script_and_help():
    p = subprocess.run([os.path.join(REPO, "bin", "radar-update"), "--help"], capture_output=True, text=True)
    assert p.returncode == 0 and "radar-update to TAG" in p.stdout


def test_check_fails_parser():
    text = "PASS  a: b\nFAIL  watchdog: off (expected: on)\nFAIL  /etc/x.conf\nINFO  FAIL  no\nFAIL  identity: x: y\n"
    assert update.check_fails(text) == {"watchdog", "/etc/x.conf", "identity"}
