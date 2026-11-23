"""setup/setup.sh, run for real against a scratch directory (DESTDIR) and stand-ins
for systemctl, snap, tailscale and the other system commands (fake_system_tool.py).

Nothing here can touch the real system: files go under DESTDIR, and PATH holds
only the stand-ins and a few harmless tools (cat, sed, stat, ...). The real
systemctl, tailscale, snap and apt cannot be reached, even by mistake.
"""
import filecmp
import json
import os
import shutil
import subprocess

import pytest

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
SETUP = os.path.join(REPO, "setup", "setup.sh")
FILES = os.path.join(REPO, "setup", "files")
FAKE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fake_system_tool.py")
BASH = shutil.which("bash")
FAKE_TOOLS = ("systemctl", "systemd-tmpfiles", "busctl", "dpkg-query", "apt-mark", "apt-get", "snap", "tailscale",
              "id", "findmnt", "lsblk", "ps", "python3", "udevadm")   # udevadm: recorded, never answered
REAL_TOOLS = ("cat", "cmp", "diff", "stat", "install", "ln", "mktemp", "sed", "awk", "grep", "cut", "tr", "head", "tail",
              "wc", "sync", "mv", "cp", "chmod", "rm", "dirname", "uname", "find", "readlink", "printf")
UPDATE_UNITS = ["apt-daily.timer", "apt-daily-upgrade.timer", "unattended-upgrades.service",
                "fwupd-refresh.timer", "rpi-eeprom-update.service"]
POWER = "radar-power.service"
TELEMETRY = "radar-telemetry.service"
WATCHER = "radar-watcher.service"
GPSD_DROP_IN = "etc/systemd/system/gpsd.service.d/radar-runner.conf"
TIME_FILES = ["etc/chrony/conf.d/radar-runner.conf", "etc/systemd/system/chrony.service.d/radar-runner.conf",
              "etc/systemd/system/fake-hwclock-save.timer.d/radar-runner.conf"]
APT_INSTALL = "apt-get -y install --no-install-recommends chrony fake-hwclock"
UUID = "4803c5eb-0612-4afa-a67b-1ad14c085f79"
FSTAB = ("LABEL=writable\t/\text4\tdefaults\t0\t1\n"
         "LABEL=system-boot\t/boot/firmware\tvfat\tdefaults\t0\t1\n"
         f"UUID={UUID} /mnt/nvme ext4 defaults,noatime,nofail,x-systemd.device-timeout=10s 0 2\n")


def drop_in_files():
    return sorted(os.path.relpath(os.path.join(root, n), FILES)
                  for root, _, names in os.walk(FILES) for n in names)


class System:
    """A fresh Ubuntu image as setup.sh sees it, under tmp_path."""

    def __init__(self, tmp_path):
        self.root = tmp_path / "root"
        self.bin = tmp_path / "bin"
        self.bin.mkdir()
        for tool in FAKE_TOOLS:
            os.symlink(FAKE, self.bin / tool)
        for tool in REAL_TOOLS:
            os.symlink(shutil.which(tool), self.bin / tool)
        self.path("/etc/needrestart").mkdir(parents=True)             # the needrestart package is installed
        self.path("/etc/needrestart/needrestart.conf").write_text("# stock\n")
        self.path("/etc/default").mkdir(parents=True)                 # the gpsd package's own settings
        self.path("/etc/default/gpsd").write_text('DEVICES=""\nGPSD_OPTIONS=""\nUSBAUTO="true"\n')
        self.state_path = tmp_path / "state.json"
        # As on the bench Pi before stage 2: gpsd started by the hotplug path (not enabled, no -n),
        # systemd-timesyncd as the time daemon, the data drive mounted.
        self.set(units=list(UPDATE_UNITS) + ["gpsd.service"], enabled=list(UPDATE_UNITS),
                 active=list(UPDATE_UNITS) + ["gpsd.service", "systemd-timesyncd.service"],
                 masked=[], installed=["gpsd", "systemd-timesyncd"], held=[], gpsd_args="/usr/sbin/gpsd",
                 snap_hold="", tailscale_auto_update=True,
                 watchdog="0", inhibit_usec=30000000, fail="", log=[],
                 nvme_device="/dev/nvme0n1p1", nvme_uuid=UUID, nvme_label="radar-data",
                 other_labels=["writable", "system-boot"], fstab_valid=True)

    @property
    def state(self):
        return json.loads(self.state_path.read_text())

    @property
    def log(self):
        return self.state["log"]

    def set(self, **changes):
        state = self.state if self.state_path.exists() else {}
        state.update(changes)
        self.state_path.write_text(json.dumps(state))

    def run(self, *args, **extra_env):
        # The OLA's port: a path that does not exist, unless a test puts a file there and opens it.
        env = {"PATH": str(self.bin), "DESTDIR": str(self.root), "FAKE_STATE": str(self.state_path),
               "HOME": str(self.root), "OLA_PORT": str(self.root / "dev-ola-port"), **extra_env}
        return subprocess.run([BASH, SETUP, *args], env=env, capture_output=True, text=True, timeout=120)

    def path(self, name):
        return self.root / name.lstrip("/")

    def tree(self):
        return sorted(os.path.relpath(os.path.join(r, n), self.root)
                      for r, dirs, names in os.walk(self.root) for n in names + dirs)

    def mode(self, name):
        return self.path(name).stat().st_mode & 0o7777

    def install_power_service(self, armed=True, unit_text=None, enabled=True, active=True):
        """As on the bench Pi: the power service is installed, enabled, armed and running."""
        self.path("/etc/radar-runner").mkdir(parents=True, exist_ok=True)
        config = open(os.path.join(REPO, "config", "power.toml")).read()
        self.path("/etc/radar-runner/power.toml").write_text(
            config.replace("armed = false", "armed = true") if armed else config)
        self.path("/etc/systemd/system").mkdir(parents=True, exist_ok=True)
        if unit_text is None:
            shutil.copy(os.path.join(REPO, "systemd", "radar-power.service"),
                        self.path("/etc/systemd/system/radar-power.service"))
        else:
            self.path("/etc/systemd/system/radar-power.service").write_text(unit_text)
        self.path("/etc/systemd/system/radar-power.service").chmod(0o644)
        self.path("/etc/radar-runner/power.toml").chmod(0o644)
        s = self.state
        self.set(units=s["units"] + [POWER], enabled=s["enabled"] + ([POWER] if enabled else []),
                 active=s["active"] + ([POWER] if active else []))


@pytest.fixture
def system(tmp_path):
    return System(tmp_path)


def same_unit_as_repository(system):
    return filecmp.cmp(os.path.join(REPO, "systemd", "radar-power.service"),
                       system.path("/etc/systemd/system/radar-power.service"), shallow=False)


def test_only_stand_ins_and_harmless_tools_are_reachable(system):
    for name in ("tailscale", "systemctl", "snap", "apt-mark", "apt-get"):
        assert os.path.realpath(system.bin / name) == FAKE
    for name in ("apt", "dpkg", "sudo", "reboot", "poweroff", "ssh", "ip", "netplan", "chown"):
        assert not (system.bin / name).exists()


def test_dry_run_changes_nothing(system):
    before = system.tree()
    r = system.run("--dry-run")
    assert r.returncode == 0, r.stdout + r.stderr
    assert system.tree() == before and system.log == []
    assert "Nothing was changed" in r.stdout and "CHANGE" not in r.stdout
    for rel in drop_in_files():
        assert f"WOULD    install /{rel}" in r.stdout
    for unit in UPDATE_UNITS:
        assert f"WOULD    run: systemctl mask --now {unit}" in r.stdout
    assert "WOULD    run: snap refresh --hold" in r.stdout
    assert "WOULD    run: tailscale set --auto-update=false" in r.stdout
    assert "WOULD    run: systemctl enable --now radar-power.service" in r.stdout
    assert "WOULD    run: systemctl enable gpsd.service" in r.stdout
    assert "WOULD    run: systemctl restart gpsd.service" in r.stdout
    assert "WOULD    run: install -d -m 0755 " in r.stdout and "/mnt/nvme/radar-runner" in r.stdout
    assert "WOULD    run: systemctl enable --now radar-telemetry.service" in r.stdout
    assert "apt would remove systemd-timesyncd (replaced by chrony)" in r.stdout
    assert "WOULD    run: apt-get install --no-install-recommends chrony fake-hwclock" in r.stdout
    assert system.state["installed"] == ["gpsd", "systemd-timesyncd"]   # the plan was only simulated


def test_apply_on_a_fresh_system(system):
    r = system.run()
    assert r.returncode == 0, r.stdout + r.stderr
    for rel in drop_in_files():
        assert filecmp.cmp(os.path.join(FILES, rel), system.path(rel), shallow=False)
        assert system.mode(rel) == 0o644
    for directory in ("/run/radar-runner", "/run/radar-runner/user", "/var/lib/radar-runner",
                      "/var/lib/radar-runner/user", "/etc/radar-runner"):
        assert system.mode(directory) == 0o755                     # nothing is group- or world-writable
    assert same_unit_as_repository(system)
    assert "armed = false" in system.path("/etc/radar-runner/power.toml").read_text()     # monitor-only
    log = system.log
    assert [c for c in log if c.startswith("systemctl mask")] == [f"systemctl mask --now {u}" for u in UPDATE_UNITS]
    assert "snap refresh --hold" in log and system.state["snap_hold"] == "forever"
    assert [c for c in log if c.startswith("tailscale")] == ["tailscale set --auto-update=false"]
    assert log.index("systemctl daemon-reload") < log.index("systemctl enable --now radar-power.service")
    assert not any(word in c for c in log for word in ("reboot", "poweroff", "stop"))
    assert [c for c in log if "restart" in c] == ["systemctl restart gpsd.service"]       # nothing of this project
    # The last steps: the time packages, then rclone for the offload, then the final daemon-reload.
    assert [c for c in log if c.startswith("apt-get")][-3:] == [
        APT_INSTALL, "apt-get -y --download-only install --no-install-recommends rclone",
        "apt-get -y install --no-install-recommends rclone"]
    assert log[-4] == APT_INSTALL
    assert system.path("/mnt/nvme/radar-runner").is_dir()
    assert filecmp.cmp(os.path.join(REPO, "systemd", "radar-telemetry.service"),
                       system.path("/etc/systemd/system/radar-telemetry.service"), shallow=False)
    state = system.state
    assert {"gpsd.service", TELEMETRY, "chrony.service", "fake-hwclock-save.timer"} <= set(state["enabled"])
    assert {"gpsd.service", TELEMETRY, "chrony.service", "fake-hwclock-save.timer"} <= set(state["active"])
    assert "systemd-timesyncd" not in state["installed"] and {"chrony", "fake-hwclock"} <= set(state["installed"])
    assert " -n -p /dev/serial/by-id/usb-u-blox" in state["gpsd_args"]
    assert not [p for p in system.tree() if ".radar-setup." in p]                         # no temporary files
    assert "a reboot is needed for:" in r.stdout
    for reason in ("logind: InhibitDelayMaxSec=5", "journald limits"):
        assert reason in r.stdout
    assert "systemd is using RuntimeWatchdogSec=30s" in r.stdout


def test_second_run_changes_nothing(system):
    assert system.run().returncode == 0
    system.set(inhibit_usec=5000000)              # as after the reboot
    before, log_before = system.tree(), system.log
    r = system.run()
    assert r.returncode == 0, r.stdout + r.stderr
    assert "setup: nothing to change." in r.stdout
    assert "CHANGE" not in r.stdout and "WOULD" not in r.stdout and "reboot is needed" not in r.stdout
    assert system.tree() == before
    assert system.log == log_before + ["systemctl daemon-reload"]      # the one command every run ends with
    r = system.run("--dry-run")
    assert "setup: nothing to change." in r.stdout and system.log == log_before + ["systemctl daemon-reload"]


# ---- the power service

def test_bench_pi_power_service_is_left_alone(system):
    system.install_power_service(armed=True)
    r = system.run()
    assert r.returncode == 0, r.stdout + r.stderr
    assert "armed = true" in system.path("/etc/radar-runner/power.toml").read_text()
    assert "radar-power.service is enabled and running (not restarted)" in r.stdout
    assert "/etc/systemd/system/radar-power.service is in place" in r.stdout
    assert "radar-power unit file changed" not in r.stdout
    assert not [c for c in system.log if "radar-power" in c]


def test_changed_unit_file_is_installed_but_the_service_is_not_restarted(system):
    system.install_power_service(unit_text="[Unit]\nDescription=old version\n")
    r = system.run()
    assert r.returncode == 0, r.stdout + r.stderr
    assert same_unit_as_repository(system)
    assert "replace /etc/systemd/system/radar-power.service" in r.stdout
    assert "radar-power unit file changed" in r.stdout
    assert "systemctl daemon-reload" in system.log and not [c for c in system.log if "radar-power" in c]


def test_enabled_but_stopped_power_service_is_not_started(system):
    system.install_power_service(active=False)
    r = system.run()
    assert r.returncode == 0
    assert "radar-power.service is enabled but inactive: left as it is" in r.stdout
    assert not [c for c in system.log if "radar-power" in c]


def test_interrupted_between_installing_the_unit_and_enabling_it(system):
    # An earlier run copied the unit file and the config, then died.
    system.install_power_service(armed=False, enabled=False, active=False)
    system.set(units=[u for u in system.state["units"] if u != POWER])     # systemd has not seen it yet
    r = system.run()
    assert r.returncode == 0, r.stdout + r.stderr
    assert "/etc/systemd/system/radar-power.service is in place" in r.stdout
    assert "systemctl enable --now radar-power.service" in system.log
    assert POWER in system.state["enabled"] and POWER in system.state["active"]
    r = system.run()
    assert "radar-power.service is enabled and running (not restarted)" in r.stdout


def test_running_but_not_enabled_power_service_is_enabled_without_a_restart(system):
    system.install_power_service(armed=True, enabled=False, active=True)
    r = system.run()
    assert r.returncode == 0
    assert [c for c in system.log if "radar-power" in c] == ["systemctl enable --now radar-power.service"]
    assert "armed = true" in system.path("/etc/radar-runner/power.toml").read_text()


def test_masked_power_service_is_left_alone(system):
    system.install_power_service(enabled=False, active=False)
    system.set(masked=[POWER])
    r = system.run()
    assert r.returncode == 0 and "radar-power.service is masked: left as it is" in r.stdout
    assert not [c for c in system.log if "radar-power" in c]


# ---- re-running after an interruption

def test_interrupted_after_the_watchdog_file_and_before_the_reload(system):
    assert system.run().returncode == 0
    system.set(watchdog="0", inhibit_usec=5000000, log=[])      # the file is there; systemd never read it
    r = system.run()
    assert r.returncode == 0, r.stdout + r.stderr
    assert "/etc/systemd/system.conf.d/radar-runner-watchdog.conf is in place" in r.stdout
    assert system.log == ["systemctl daemon-reload"]
    assert system.state["watchdog"] == "30s" and "systemd is using RuntimeWatchdogSec=30s" in r.stdout
    assert "setup: nothing to change." in r.stdout


def test_stops_at_the_first_failure_and_can_be_run_again(system):
    system.set(fail="mask --now apt-daily-upgrade.timer")
    r = system.run()
    assert r.returncode == 1
    assert 'setup: FAILED in step "Automatic updates off"' in r.stderr
    assert "systemctl mask --now apt-daily-upgrade.timer" in r.stderr
    assert "systemctl mask --now apt-daily.timer" in system.log                 # the step before it ran
    assert "systemctl mask --now unattended-upgrades.service" not in system.log  # nothing after it
    assert not system.path("/etc/systemd/journald.conf.d").exists()
    assert not [c for c in system.log if c.startswith(("tailscale", "snap"))]
    assert not [p for p in system.tree() if ".radar-setup." in p]
    system.set(fail="")                                                          # fixed: run again
    r = system.run()
    assert r.returncode == 0 and system.path("/etc/systemd/journald.conf.d/radar-runner.conf").exists()
    assert sorted(system.state["masked"]) == sorted(UPDATE_UNITS)
    assert system.state["watchdog"] == "30s"


def test_running_apt_job_stops_the_update_step_before_any_change(system):
    system.set(active=system.state["active"] + ["apt-daily-upgrade.service"])
    r = system.run()
    assert r.returncode == 1 and "apt-daily-upgrade.service is running an automatic apt job" in r.stderr
    assert not [c for c in system.log if "mask" in c]
    assert not system.path("/etc/apt").exists()


# ---- files and directories

def test_a_changed_drop_in_is_replaced_and_shown(system):
    assert system.run().returncode == 0
    target = system.path("/etc/systemd/journald.conf.d/radar-runner.conf")
    target.write_text("[Journal]\nSystemMaxUse=1G\n")
    r = system.run("--dry-run")
    assert "WOULD    replace /etc/systemd/journald.conf.d/radar-runner.conf" in r.stdout
    assert "-SystemMaxUse=1G" in r.stdout and "+SystemMaxUse=8G" in r.stdout
    assert target.read_text() == "[Journal]\nSystemMaxUse=1G\n"
    assert system.run().returncode == 0
    assert filecmp.cmp(os.path.join(FILES, "etc/systemd/journald.conf.d/radar-runner.conf"), target, shallow=False)


def test_wrong_modes_are_corrected(system):
    assert system.run().returncode == 0
    system.path("/etc/tmpfiles.d/radar-runner.conf").chmod(0o600)
    system.path("/run/radar-runner/user").chmod(0o777)
    r = system.run()
    assert r.returncode == 0 and "owner and mode 600 -> 644" in r.stdout
    assert system.mode("/etc/tmpfiles.d/radar-runner.conf") == 0o644
    assert system.mode("/run/radar-runner/user") == 0o755


def test_directory_made_first_by_the_power_service(system):
    system.path("/run/radar-runner").mkdir(parents=True, mode=0o755)
    system.path("/run/radar-runner/power.json").write_text("{}")
    r = system.run()
    assert r.returncode == 0 and "ok       /run/radar-runner is 755" in r.stdout
    assert system.mode("/run/radar-runner") == 0o755 and system.mode("/run/radar-runner/user") == 0o755
    assert system.path("/run/radar-runner/power.json").read_text() == "{}"


# ---- snap, Tailscale, needrestart

@pytest.mark.parametrize("hold, expect_command", [("", True), ("in 30 days, at 12:00 UTC", True), ("forever", False)])
def test_snap_hold_must_be_forever(system, hold, expect_command):
    system.set(snap_hold=hold)
    r = system.run()
    assert r.returncode == 0
    assert ("snap refresh --hold" in system.log) == expect_command
    assert system.state["snap_hold"] == "forever"


def test_tailscale_auto_update_already_off(system):
    system.set(tailscale_auto_update=False)
    r = system.run()
    assert r.returncode == 0 and "Tailscale automatic update is off" in r.stdout
    assert not [c for c in system.log if c.startswith("tailscale")]


def test_tailscale_not_installed(system):
    os.remove(system.bin / "tailscale")
    r = system.run()
    assert r.returncode == 0 and "Tailscale is not installed" in r.stdout
    assert not [c for c in system.log if c.startswith("tailscale")]


def test_tailscale_not_running_is_reported_and_setup_continues(system):
    system.set(tailscale_auto_update=None)
    r = system.run()
    assert r.returncode == 0 and "cannot read Tailscale's preferences" in r.stdout
    assert not [c for c in system.log if c.startswith("tailscale")]
    assert system.path("/etc/systemd/journald.conf.d/radar-runner.conf").exists()


def test_tailscale_setting_that_does_not_take_is_a_failure(system):
    system.set(tailscale_set_ignored=True)
    r = system.run()
    assert r.returncode == 1 and "Tailscale still has" in r.stderr


def test_needrestart_not_installed(system):
    shutil.rmtree(system.path("/etc/needrestart"))
    r = system.run()
    assert r.returncode == 0 and "needrestart is not installed" in r.stdout
    assert not system.path("/etc/needrestart").exists()


# ---- command line

def test_unknown_option_and_help(system):
    before = system.tree()
    r = system.run("--force")
    assert r.returncode == 2 and "unknown option: --force" in r.stderr and system.tree() == before
    r = system.run("--help")
    assert r.returncode == 0 and "--dry-run" in r.stdout and "tmux" in r.stdout and system.tree() == before


@pytest.mark.skipif(os.geteuid() == 0, reason="would really run as root")
def test_refuses_to_apply_without_root():
    env = {"PATH": os.environ["PATH"], "HOME": os.environ.get("HOME", "/")}       # no DESTDIR: the real system
    r = subprocess.run([BASH, SETUP], env=env, capture_output=True, text=True, timeout=60)
    assert r.returncode == 1 and "must be run as root" in r.stderr
    assert "== Directories" not in r.stdout                                       # stopped before the first step


def test_optional_steps_do_not_run_by_default(system):
    system.path("/etc/fstab").write_text(FSTAB)
    r = system.run()
    assert r.returncode == 0 and "OPTIONAL" not in r.stdout
    assert system.path("/etc/fstab").read_text() == FSTAB and system.state["held"] == []


# ---- optional: /mnt/nvme by label

@pytest.fixture
def with_fstab(system):
    system.path("/etc/fstab").write_text(FSTAB)
    return system


def test_nvme_by_label(with_fstab):
    system = with_fstab
    r = system.run("--nvme-by-label", "--dry-run")
    assert r.returncode == 0 and f"/etc/fstab: UUID={UUID} -> LABEL=radar-data" in r.stdout
    assert system.path("/etc/fstab").read_text() == FSTAB
    r = system.run("--nvme-by-label")
    assert r.returncode == 0, r.stdout + r.stderr
    assert system.path("/etc/fstab").read_text() == FSTAB.replace(f"UUID={UUID}", "LABEL=radar-data")
    assert system.path("/etc/fstab.before-radar-runner").read_text() == FSTAB
    assert system.mode("/etc/fstab") == 0o644
    assert "fstab: /mnt/nvme by label" in r.stdout
    r = system.run("--nvme-by-label")                         # again: nothing to do
    assert r.returncode == 0 and "/mnt/nvme is already mounted by label (LABEL=radar-data)" in r.stdout
    assert system.path("/etc/fstab.before-radar-runner").read_text() == FSTAB


@pytest.mark.parametrize("change, message", [
    (dict(nvme_label=""), "has no filesystem label"),
    (dict(other_labels=["radar-data"]), "2 filesystems have the label"),
    (dict(nvme_label="my data"), "unsafe in /etc/fstab"),
    (dict(nvme_device=""), "/mnt/nvme is not mounted"),
    (dict(nvme_uuid="0000"), "is not the one in /etc/fstab"),
    (dict(fstab_valid=False), "does not pass 'findmnt --verify'"),
])
def test_nvme_by_label_refuses(with_fstab, change, message):
    with_fstab.set(**change)
    r = with_fstab.run("--nvme-by-label")
    assert r.returncode == 1 and message in r.stderr
    assert with_fstab.path("/etc/fstab").read_text() == FSTAB
    assert not [p for p in with_fstab.tree() if ".radar-setup." in p]


@pytest.mark.parametrize("fstab, message", [
    (FSTAB.replace(",nofail", ""), "has no 'nofail' option"),
    (FSTAB.replace(f"UUID={UUID}", "/dev/nvme0n1p1"), "expected UUID="),
    (FSTAB + f"UUID={UUID} /mnt/nvme ext4 defaults,nofail 0 2\n", "found 2"),
    (FSTAB.replace(f"UUID={UUID} /mnt/nvme", f"UUID={UUID} /mnt/other"), "found 0"),
])
def test_nvme_by_label_refuses_unexpected_fstab(with_fstab, fstab, message):
    with_fstab.path("/etc/fstab").write_text(fstab)
    r = with_fstab.run("--nvme-by-label")
    assert r.returncode == 1 and message in r.stderr
    assert with_fstab.path("/etc/fstab").read_text() == fstab


@pytest.mark.parametrize("source", ['LABEL="radar-data"', "LABEL='radar-data'", "LABEL=radar\\055data",
                                    "LABEL=my\\040data", f'UUID="{UUID}"'])
def test_nvme_by_label_refuses_a_quoted_or_escaped_line(with_fstab, source):
    # mount reads these; the script compares the line as text and leaves such a line to the user.
    fstab = FSTAB.replace(f"UUID={UUID}", source)
    with_fstab.path("/etc/fstab").write_text(fstab)
    for args in (["--nvme-by-label", "--dry-run"], ["--nvme-by-label"]):
        r = with_fstab.run(*args)
        assert r.returncode == 1 and "with quotes or escapes" in r.stderr and source in r.stderr
        assert "Write it plainly by hand" in r.stderr
    assert with_fstab.path("/etc/fstab").read_text() == fstab
    assert not with_fstab.path("/etc/fstab.before-radar-runner").exists()


def relabelled_while_mounted(system):
    """e2label on the mounted drive: the filesystem has the new label, udev's cache the old one."""
    system.set(nvme_label="orca-hil", nvme_fs_label="radar-data")


def udev(system):
    """Calls of udevadm: there must be none. A change event for the mounted data drive can unmount it
    (setup/SYSTEM_CHANGES.md, --nvme-by-label). udevadm has no stand-in: a call is only recorded."""
    return [call for call in system.log if call.startswith("udevadm")]


def test_nvme_by_label_after_relabel_uses_the_real_label(with_fstab):
    system = with_fstab
    relabelled_while_mounted(system)
    r = system.run("--nvme-by-label", "--dry-run")
    assert r.returncode == 0, r.stdout + r.stderr
    assert f"/etc/fstab: UUID={UUID} -> LABEL=radar-data" in r.stdout
    assert "udev's cache has the label 'orca-hil' for /dev/nvme0n1p1, the filesystem has 'radar-data'" in r.stdout
    assert "the next boot refreshes udev's cache" in r.stdout and "udevadm" not in r.stdout
    assert system.log == [] and system.path("/etc/fstab").read_text() == FSTAB
    r = system.run("--nvme-by-label")
    assert r.returncode == 0, r.stdout + r.stderr
    assert udev(system) == [] and "udevadm" not in r.stdout
    assert system.path("/etc/fstab").read_text() == FSTAB.replace(f"UUID={UUID}", "LABEL=radar-data")


def test_nvme_by_label_accepts_only_the_unreachable_new_label_from_findmnt_verify(with_fstab):
    # As non-root, findmnt --verify finds a label only through udev's by-label links, which have the old one.
    system = with_fstab
    relabelled_while_mounted(system)
    system.set(verify_as_user=True)
    r = system.run("--nvme-by-label")
    assert r.returncode == 0, r.stdout + r.stderr
    assert "findmnt --verify cannot find LABEL=radar-data yet" in r.stdout
    assert system.path("/etc/fstab").read_text() == FSTAB.replace(f"UUID={UUID}", "LABEL=radar-data")
    assert udev(system) == []


@pytest.mark.parametrize("change", [
    dict(verify_errors=["[E] unreachable on boot required source: LABEL=writable"]),    # another line
    dict(verify_errors=["[E] target does not exist"]),
    dict(fstab_valid=False),
])
def test_nvme_by_label_refuses_any_other_findmnt_verify_error(with_fstab, change):
    system = with_fstab
    relabelled_while_mounted(system)
    system.set(verify_as_user=True, **change)
    r = system.run("--nvme-by-label")
    assert r.returncode == 1 and "does not pass 'findmnt --verify'" in r.stderr
    assert system.path("/etc/fstab").read_text() == FSTAB
    assert not [p for p in system.tree() if ".radar-setup." in p]


def test_nvme_by_label_corrects_a_label_line_that_the_drive_does_not_have(with_fstab):
    # The state that the cached label left behind: the line names the old label.
    system = with_fstab
    system.path("/etc/fstab.before-radar-runner").write_text(FSTAB)
    wrong = FSTAB.replace(f"UUID={UUID}", "LABEL=orca-hil")
    system.path("/etc/fstab").write_text(wrong)
    relabelled_while_mounted(system)
    r = system.run("--nvme-by-label", "--dry-run")
    assert r.returncode == 0, r.stdout + r.stderr
    assert "already mounted by label" not in r.stdout
    assert ("the /mnt/nvme line says LABEL=orca-hil, but the drive mounted there (/dev/nvme0n1p1) has the "
            "label radar-data") in r.stdout
    assert "/etc/fstab: LABEL=orca-hil -> LABEL=radar-data" in r.stdout
    assert system.path("/etc/fstab").read_text() == wrong
    r = system.run("--nvme-by-label")
    assert r.returncode == 0, r.stdout + r.stderr
    assert system.path("/etc/fstab").read_text() == FSTAB.replace(f"UUID={UUID}", "LABEL=radar-data")
    assert system.path("/etc/fstab.before-radar-runner").read_text() == FSTAB       # the first backup is kept
    assert udev(system) == []
    r = system.run("--nvme-by-label")
    assert r.returncode == 0 and "/mnt/nvme is already mounted by label (LABEL=radar-data)" in r.stdout


def test_nvme_by_label_corrects_a_wrong_label_line_also_with_a_fresh_cache(with_fstab):
    with_fstab.path("/etc/fstab").write_text(FSTAB.replace(f"UUID={UUID}", "LABEL=orca-hil"))
    r = with_fstab.run("--nvme-by-label")
    assert r.returncode == 0, r.stdout + r.stderr
    assert with_fstab.path("/etc/fstab").read_text() == FSTAB.replace(f"UUID={UUID}", "LABEL=radar-data")
    assert with_fstab.path("/etc/fstab.before-radar-runner").read_text() == FSTAB.replace(f"UUID={UUID}",
                                                                                           "LABEL=orca-hil")
    assert udev(with_fstab) == []


def test_nvme_by_label_matching_label_line_is_done_and_udev_is_left_alone(with_fstab):
    system = with_fstab
    line = FSTAB.replace(f"UUID={UUID}", "LABEL=radar-data")
    system.path("/etc/fstab").write_text(line)
    relabelled_while_mounted(system)
    r = system.run("--nvme-by-label")
    assert r.returncode == 0 and "/mnt/nvme is already mounted by label (LABEL=radar-data)" in r.stdout
    assert system.path("/etc/fstab").read_text() == line and not system.path("/etc/fstab.before-radar-runner").exists()
    assert udev(system) == [] and "the next boot refreshes udev's cache" in r.stdout


@pytest.mark.parametrize("change, message", [
    (dict(fail="fs_label.py"), "cannot read the label of the filesystem at /mnt/nvme"),
    (dict(nvme_device=""), "/mnt/nvme is not mounted"),
    (dict(fstab_valid=False), "does not pass 'findmnt --verify'"),
])
def test_nvme_by_label_refuses_to_correct_a_label_line(with_fstab, change, message):
    wrong = FSTAB.replace(f"UUID={UUID}", "LABEL=orca-hil")
    with_fstab.path("/etc/fstab").write_text(wrong)
    with_fstab.set(**change)
    r = with_fstab.run("--nvme-by-label")
    assert r.returncode == 1 and message in r.stderr
    assert with_fstab.path("/etc/fstab").read_text() == wrong


def test_nvme_by_label_keeps_a_label_line_that_means_another_drive_that_is_present(with_fstab):
    # The data drive is present but not mounted; another drive ("spare") is mounted at /mnt/nvme.
    line = FSTAB.replace(f"UUID={UUID}", "LABEL=radar-data")
    with_fstab.path("/etc/fstab").write_text(line)
    with_fstab.set(nvme_label="spare", other_labels=["writable", "system-boot", "radar-data"])
    r = with_fstab.run("--nvme-by-label", "--dry-run")
    assert r.returncode == 1 and "LABEL=radar-data means another drive that is present (/dev/other2)" in r.stderr
    assert "WOULD    /etc/fstab" not in r.stdout
    r = with_fstab.run("--nvme-by-label")
    assert r.returncode == 1 and with_fstab.path("/etc/fstab").read_text() == line


@pytest.mark.parametrize("change, message", [
    (dict(nvme_device="/dev/mmcblk0p2"), "/dev/mmcblk0p2 is the device of the root filesystem"),
    (dict(nvme_type="loop"), "/dev/nvme0n1p1 is a loop device, not a disk or partition"),
])
@pytest.mark.parametrize("spec", [f"UUID={UUID}", "LABEL=orca-hil"])
def test_nvme_by_label_refuses_a_mount_that_is_not_a_data_drive(with_fstab, change, message, spec):
    line = FSTAB.replace(f"UUID={UUID}", spec)
    with_fstab.path("/etc/fstab").write_text(line)
    with_fstab.set(**change)
    r = with_fstab.run("--nvme-by-label", "--dry-run")
    assert r.returncode == 1 and message in r.stderr and "WOULD    /etc/fstab" not in r.stdout


def test_nvme_by_label_finds_a_duplicate_label_also_when_the_line_is_already_right(with_fstab):
    system = with_fstab
    line = FSTAB.replace(f"UUID={UUID}", "LABEL=radar-data")
    system.path("/etc/fstab").write_text(line)
    system.set(other_labels=["writable", "radar-data"])
    r = system.run("--nvme-by-label", "--dry-run")
    assert r.returncode == 1 and "2 filesystems have the label 'radar-data' (/dev/nvme0n1p1 /dev/other1)" in r.stderr
    assert "already mounted by label" not in r.stdout
    relabelled_while_mounted(system)                # the mounted drive counts by its real label
    system.set(other_labels=["writable", "orca-hil"])
    r = system.run("--nvme-by-label", "--dry-run")
    assert r.returncode == 0 and "/mnt/nvme is already mounted by label (LABEL=radar-data)" in r.stdout


def test_nvme_by_label_an_empty_label_line_with_an_unlabelled_drive_is_not_done(with_fstab):
    with_fstab.path("/etc/fstab").write_text(FSTAB.replace(f"UUID={UUID}", "LABEL="))
    with_fstab.set(nvme_label="")
    r = with_fstab.run("--nvme-by-label", "--dry-run")
    assert r.returncode == 1 and "has no filesystem label" in r.stderr and "already mounted by label" not in r.stdout


def test_nvme_by_label_uniqueness_is_not_fooled_by_a_stale_cache(with_fstab):
    system = with_fstab
    relabelled_while_mounted(system)
    system.set(other_labels=["radar-data"])          # another drive really has the new label
    r = system.run("--nvme-by-label", "--dry-run")
    assert r.returncode == 1 and "2 filesystems have the label 'radar-data'" in r.stderr
    system.set(other_labels=["orca-hil"])            # another drive has the old label: no conflict
    r = system.run("--nvme-by-label", "--dry-run")
    assert r.returncode == 0 and f"/etc/fstab: UUID={UUID} -> LABEL=radar-data" in r.stdout


# ---- optional: package holds

def test_hold_packages(system):
    kernel = os.uname().release
    wanted = ["gpsd", "linux-image-raspi", f"linux-image-{kernel}", "rpi-eeprom", "flash-kernel",
              "linux-firmware-raspi", "tailscale"]
    system.set(installed=wanted + ["vim"])
    r = system.run("--hold-packages", "--dry-run")
    assert r.returncode == 0 and "WOULD    run: apt-mark hold gpsd" in r.stdout and system.state["held"] == []
    r = system.run("--hold-packages")
    assert r.returncode == 0, r.stdout + r.stderr
    assert sorted(system.state["held"]) == sorted(wanted)
    assert "chrony is not installed" in r.stdout            # the holds come before the step that installs it
    r = system.run("--hold-packages")
    assert {"chrony", "fake-hwclock"} <= set(system.state["held"])
    r = system.run("--hold-packages")
    assert "gpsd is held" in r.stdout and "apt-mark hold" not in r.stdout


# ---- gpsd

def test_gpsd_is_enabled_given_its_receiver_and_restarted_once(system):
    r = system.run()
    assert r.returncode == 0, r.stdout + r.stderr
    log = system.log
    assert log.index("systemctl enable gpsd.service") < log.index("systemctl restart gpsd.service")
    assert filecmp.cmp(os.path.join(FILES, GPSD_DROP_IN), system.path(GPSD_DROP_IN), shallow=False)
    assert system.path("/etc/default/gpsd").read_text() == 'DEVICES=""\nGPSD_OPTIONS=""\nUSBAUTO="true"\n'   # untouched
    r = system.run()
    assert "gpsd.service is enabled (runs from boot)" in r.stdout and "gpsd is running with -n -p and the receiver" in r.stdout
    assert system.log.count("systemctl restart gpsd.service") == 1


def test_gpsd_is_tied_to_the_receiver_and_the_hotplug_path_is_off(system):
    assert system.run().returncode == 0
    device = r"dev-serial-by\x2did-usb\x2du\x2dblox_AG_\x2d_www.u\x2dblox.com_u\x2dblox_GNSS_receiver\x2dif00.device"
    assert os.path.islink(system.path(f"/etc/systemd/system/{device}.wants/gpsd.service"))
    assert "ExecStart=/bin/true" in system.path("/etc/systemd/system/gpsdctl@.service.d/radar-runner.conf").read_text()
    assert "systemctl enable radar-gps-receiver.service" in system.log
    assert "radar-gps-receiver.service" in system.state["enabled"]
    before = len(system.log)
    r = system.run()                                   # a second run changes nothing
    assert r.returncode == 0 and "nothing to change" in r.stdout and len(system.log) == before + 1   # the daemon-reload


def test_gpsd_running_without_n_is_restarted_even_if_the_file_is_in_place(system):
    assert system.run().returncode == 0
    system.set(gpsd_args="/usr/sbin/gpsd", log=[])          # e.g. an earlier run was interrupted before the restart
    r = system.run()
    # Reloaded before every restart; the last reload is the one at the end of every run.
    assert r.returncode == 0 and system.log == ["systemctl daemon-reload", "systemctl restart gpsd.service",
                                                "systemctl daemon-reload"]


DEVICE_PATH = "/dev/serial/by-id/usb-u-blox_AG_-_www.u-blox.com_u-blox_GNSS_receiver-if00"


def test_gpsd_without_p_is_restarted_with_the_new_drop_in(system):
    """A unit set up before passive mode: gpsd -n with the receiver, the drop-in without -p."""
    assert system.run().returncode == 0
    old = system.path(GPSD_DROP_IN).read_text().replace(f"gpsd -n -p {DEVICE_PATH}", f"gpsd -n {DEVICE_PATH}")
    system.path(GPSD_DROP_IN).write_text(old)
    system.set(gpsd_args=f"/usr/sbin/gpsd -n {DEVICE_PATH}", log=[])
    r = system.run()
    # The new file read before the restart; the last reload is the one at the end of every run.
    assert r.returncode == 0 and system.log == ["systemctl daemon-reload", "systemctl restart gpsd.service",
                                                "systemctl daemon-reload"]
    assert filecmp.cmp(os.path.join(FILES, GPSD_DROP_IN), system.path(GPSD_DROP_IN), shallow=False)
    assert system.state["gpsd_args"] == f"/usr/sbin/gpsd -n -p {DEVICE_PATH}"


def test_gpsd_restart_reloads_the_new_file_first(system):
    """An earlier run installed the new drop-in and stopped before any reload: systemd still holds
    the old command line, and a restart without a reload would start it again."""
    assert system.run().returncode == 0
    system.set(gpsd_args=f"/usr/sbin/gpsd -n {DEVICE_PATH}", gpsd_loaded=f"/usr/sbin/gpsd -n {DEVICE_PATH}", log=[])
    r = system.run()
    assert r.returncode == 0, r.stdout + r.stderr
    assert system.log[:2] == ["systemctl daemon-reload", "systemctl restart gpsd.service"]
    assert system.state["gpsd_args"] == f"/usr/sbin/gpsd -n -p {DEVICE_PATH}"
    assert f"gpsd is running with -n -p and the receiver (/usr/sbin/gpsd -n -p {DEVICE_PATH})" in r.stdout


def test_gpsd_still_running_another_command_line_after_the_restart_fails_the_step(system):
    assert system.run().returncode == 0
    system.set(gpsd_args="/usr/sbin/gpsd", gpsd_override=f"/usr/sbin/gpsd -n {DEVICE_PATH}", log=[])
    r = system.run()
    assert r.returncode == 1
    assert (f'setup: FAILED in step "gpsd: owns the GPS receiver, runs without clients, passive": gpsd was restarted '
            f'but runs "/usr/sbin/gpsd -n {DEVICE_PATH}", not "/usr/sbin/gpsd -n -p {DEVICE_PATH}"') in r.stderr


def test_gpsd_command_line_is_read_whole_with_columns_set(system):
    """ps cuts its lines to $COLUMNS; the 95 characters of gpsd's must not look like a difference."""
    assert system.run().returncode == 0
    system.set(log=[])
    r = system.run(COLUMNS="80")
    assert r.returncode == 0, r.stdout + r.stderr
    assert "systemctl restart gpsd.service" not in system.log
    assert f"gpsd is running with -n -p and the receiver (/usr/sbin/gpsd -n -p {DEVICE_PATH})" in r.stdout


def test_gpsd_running_as_wanted_is_not_restarted_for_a_comment(system):
    """As on the bench after the passive-mode trial: the same command line, other comments."""
    assert system.run().returncode == 0
    system.path(GPSD_DROP_IN).write_text("# BENCH TRIAL\n" + system.path(GPSD_DROP_IN).read_text())
    system.set(log=[])
    r = system.run()
    assert r.returncode == 0, r.stdout + r.stderr
    assert filecmp.cmp(os.path.join(FILES, GPSD_DROP_IN), system.path(GPSD_DROP_IN), shallow=False)
    assert system.log == ["systemctl daemon-reload"]
    assert f"gpsd is running with -n -p and the receiver (/usr/sbin/gpsd -n -p {DEVICE_PATH})" in r.stdout


def test_gpsd_not_installed_and_hotplug_switched_off_are_reported(system):
    system.set(installed=["systemd-timesyncd"])
    r = system.run()
    assert r.returncode == 0 and "gpsd is not installed: nothing done" in r.stdout
    assert not system.path(GPSD_DROP_IN).exists() and not [c for c in system.log if "gpsd.service" in c]
    system.set(installed=system.state["installed"] + ["gpsd"])
    system.path("/etc/default/gpsd").write_text('USBAUTO="false"\n')
    r = system.run()
    assert r.returncode == 0 and "USBAUTO=false: a receiver plugged in after gpsd started will not be" in r.stdout
    assert system.path("/etc/default/gpsd").read_text() == 'USBAUTO="false"\n'


# ---- the telemetry service

def test_telemetry_service_is_installed_enabled_and_started(system):
    r = system.run()
    assert r.returncode == 0, r.stdout + r.stderr
    assert "systemctl enable --now radar-telemetry.service" in system.log
    assert "the bench tools pa_guard.py and pa_run.py cannot run" in r.stdout
    assert system.mode("/etc/systemd/system/radar-telemetry.service") == 0o644
    r = system.run()
    assert "radar-telemetry.service is enabled and running (not restarted)" in r.stdout
    assert "/mnt/nvme/radar-runner belongs to englacial" in r.stdout


def test_running_telemetry_service_is_never_restarted_or_stopped(system):
    assert system.run().returncode == 0
    system.path("/etc/systemd/system/radar-telemetry.service").write_text("[Unit]\nDescription=old\n")
    system.set(log=[])
    r = system.run()
    assert r.returncode == 0 and "replace /etc/systemd/system/radar-telemetry.service" in r.stdout
    assert "keeps the old unit until it is restarted: systemctl restart radar-telemetry" in r.stdout
    assert system.log == ["systemctl daemon-reload"]
    # Stopped by hand for bench work: left stopped.
    system.set(active=[u for u in system.state["active"] if u != TELEMETRY], log=[])
    r = system.run()
    assert "radar-telemetry.service is enabled but inactive: left as it is" in r.stdout
    assert not [c for c in system.log if "telemetry" in c]


def test_refuses_to_start_the_telemetry_service_while_another_program_has_the_ola_port(system):
    port = system.root / "dev-ola-port"
    port.parent.mkdir(parents=True, exist_ok=True)
    port.write_text("")
    with open(port):                        # as a bench pa_guard.py run holds the serial port
        r = system.run()
        assert r.returncode == 1
        assert 'setup: FAILED in step "Telemetry service unit and data directory"' in r.stderr
        assert f"the OLA's serial port ({port}) is in use by process {os.getpid()} " in r.stderr
        assert "was not enabled or started" in r.stderr and "run setup again" in r.stderr
        assert not [c for c in system.log if "radar-telemetry" in c]
        assert TELEMETRY not in system.state["enabled"] and TELEMETRY not in system.state["active"]
        assert not [c for c in system.log if c.startswith("apt-get")]       # stopped there
        r = system.run("--dry-run")                                         # the dry run says so too
        assert r.returncode == 1 and "is in use by process" in r.stderr
    r = system.run()                        # the bench run has ended: run again
    assert r.returncode == 0, r.stdout + r.stderr
    assert "systemctl enable --now radar-telemetry.service" in system.log


def test_a_port_held_by_the_running_telemetry_service_itself_is_no_obstacle(system):
    assert system.run().returncode == 0
    port = system.root / "dev-ola-port"
    port.write_text("")
    with open(port):                        # the service is enabled and running: it is the holder
        r = system.run()
    assert r.returncode == 0 and "radar-telemetry.service is enabled and running (not restarted)" in r.stdout


def test_data_drive_not_mounted_is_reported_and_the_service_still_installed(system):
    system.set(nvme_device="")
    r = system.run()
    assert r.returncode == 0, r.stdout + r.stderr
    assert "/mnt/nvme is not mounted: /mnt/nvme/radar-runner cannot be made now" in r.stdout
    assert not system.path("/mnt/nvme/radar-runner").exists()
    assert TELEMETRY in system.state["active"]


# ---- time: chrony and fake-hwclock in place of systemd-timesyncd

def test_time_packages_are_downloaded_first_then_installed(system):
    r = system.run()
    assert r.returncode == 0, r.stdout + r.stderr
    apt = [c for c in system.log if c.startswith("apt-get") and "rclone" not in c]
    assert apt == ["apt-get -y --download-only install --no-install-recommends chrony fake-hwclock",
                   "apt-get -y --download-only --reinstall install systemd-timesyncd",     # the way back, in the cache
                   APT_INSTALL]
    for rel in TIME_FILES:                      # in place before the packages start their services
        assert filecmp.cmp(os.path.join(FILES, rel), system.path(rel), shallow=False)
    assert "chrony.service is running" in r.stdout
    assert "fake-hwclock saves the clock every minute and at shutdown" in r.stdout
    r = system.run()
    assert "chrony and fake-hwclock are installed" in r.stdout and "setup: nothing to change." in r.stdout
    assert [c for c in system.log if c.startswith("apt-get") and "rclone" not in c] == apt


@pytest.mark.parametrize("extra, message", [
    (["Remv tailscale [1.80.0]"], "remove:tailscale"),
    (["Remv openssh-server [1:9.6p1]"], "remove:openssh-server"),
    (["Inst libc6 [2.39-0ubuntu8.4] (2.39-0ubuntu8.6 Ubuntu:24.04/noble-updates [arm64])"], "upgrade:libc6"),
    (["Inst tzdata [2025b-0ubuntu0.24.04.1] (2026e-0ubuntu0.24.04.1 Ubuntu:24.04/noble-security [all])"], "upgrade:tzdata"),
])
def test_time_step_refuses_when_apt_would_remove_or_upgrade_anything_else(system, extra, message):
    system.set(apt_extra_plan=extra)
    r = system.run()
    assert r.returncode == 1 and message in r.stderr and "Nothing was changed" in r.stderr
    assert not [c for c in system.log if c.startswith("apt-get")]           # only the simulation ran
    assert "systemd-timesyncd" in system.state["installed"] and "systemd-timesyncd.service" in system.state["active"]
    assert TELEMETRY in system.state["active"]                              # every step before it was done


def test_time_step_without_internet_changes_nothing(system):
    system.set(offline=True)
    r = system.run()
    assert r.returncode == 1 and "cannot download chrony fake-hwclock" in r.stderr
    assert "systemd-timesyncd stays" in r.stderr
    assert system.state["installed"] == ["gpsd", "systemd-timesyncd"]
    assert "systemd-timesyncd.service" in system.state["active"]
    system.set(offline=False)                   # later, with internet: run again
    r = system.run()
    assert r.returncode == 0 and "chrony" in system.state["installed"]


def test_time_step_when_apt_cannot_plan(system):
    system.set(apt_broken=True)
    r = system.run()
    assert r.returncode == 1 and "apt cannot work out how to install chrony fake-hwclock" in r.stderr
    assert "Unable to locate package chrony" in r.stderr
    assert not [c for c in system.log if c.startswith("apt-get")]


def test_interrupted_dpkg_is_named_with_the_command_that_finishes_it(system):
    system.set(dpkg_interrupted=True)
    r = system.run()
    assert r.returncode == 1
    assert "an earlier package installation was interrupted" in r.stderr
    assert "sudo dpkg --configure -a" in r.stderr and "then run setup again" in r.stderr
    assert "apt-get update" not in r.stderr                                 # that would not help here
    assert not [c for c in system.log if c.startswith("apt-get")]
    system.set(dpkg_interrupted=False)
    assert system.run().returncode == 0


def test_failed_install_puts_systemd_timesyncd_back(system):
    system.set(apt_install_fails=True)
    r = system.run()
    assert r.returncode == 1 and "RECOVER  apt-get install chrony fake-hwclock failed" in r.stdout
    assert "systemd-timesyncd is installed and running again" in r.stderr
    assert system.log[-2:] == ["apt-get -y install systemd-timesyncd", "systemctl start systemd-timesyncd.service"]
    assert "systemd-timesyncd" in system.state["installed"] and "systemd-timesyncd.service" in system.state["active"]
    assert "chrony" not in system.state["installed"]


def test_chrony_that_does_not_start_puts_systemd_timesyncd_back(system):
    system.set(chrony_wont_start=True)
    r = system.run()
    assert r.returncode == 1 and "RECOVER  chrony does not start" in r.stdout
    assert "systemctl start chrony.service" in system.log                   # tried once
    assert "systemd-timesyncd.service" in system.state["active"] and "chrony" not in system.state["installed"]


def test_no_way_back_is_said_loudly(system):
    system.set(apt_install_fails=True, timesyncd_gone_for_good=True)
    r = system.run()
    assert r.returncode == 1 and "NO TIME DAEMON IS RUNNING" in r.stderr
    assert r.stderr.index("sudo dpkg --configure -a") < r.stderr.index("sudo apt-get install systemd-timesyncd")


def test_changed_time_settings_restart_chrony_and_the_timer(system):
    assert system.run().returncode == 0
    system.path(TIME_FILES[0]).write_text("refclock SHM 0\n")
    system.set(log=[])
    r = system.run()
    assert r.returncode == 0, r.stdout + r.stderr
    assert system.log == ["systemctl daemon-reload", "systemctl restart chrony.service",
                          "systemctl restart fake-hwclock-save.timer", "systemctl daemon-reload"]
    assert filecmp.cmp(os.path.join(FILES, TIME_FILES[0]), system.path(TIME_FILES[0]), shallow=False)


def test_apt_runs_without_prompts_and_without_needrestart(system):
    # The stand-in refuses (status 98) unless DEBIAN_FRONTEND=noninteractive and NEEDRESTART_SUSPEND=1 are set.
    r = system.run()
    assert r.returncode == 0 and "would have been interactive" not in r.stdout + r.stderr
    text = open(SETUP).read()
    assert "DEBIAN_FRONTEND=noninteractive NEEDRESTART_SUSPEND=1" in text
    assert "autoremove" not in text and "dist-upgrade" not in text and "apt-get upgrade" not in text


# ---- the safety watcher

def test_watcher_service_is_installed_and_enabled_but_not_started(system):
    r = system.run("--dry-run")
    assert r.returncode == 0 and "WOULD    run: systemctl enable radar-watcher.service" in r.stdout
    assert WATCHER not in system.state["enabled"]
    r = system.run()
    assert r.returncode == 0, r.stdout + r.stderr
    assert "systemctl enable radar-watcher.service" in system.log
    assert not [c for c in system.log if "radar-watcher" in c and ("--now" in c or "start" in c)]
    assert WATCHER in system.state["enabled"] and WATCHER not in system.state["active"]     # the first start is the user's
    assert filecmp.cmp(os.path.join(REPO, "systemd", "radar-watcher.service"),
                       system.path("/etc/systemd/system/radar-watcher.service"), shallow=False)
    assert system.mode("/etc/systemd/system/radar-watcher.service") == 0o644
    assert "radar-watcher.service is NOT RUNNING, and this script does not start it" in r.stdout
    assert "sudo systemctl start radar-watcher" in r.stdout
    assert "sudo systemctl stop radar-watcher radar-telemetry" in r.stdout      # the two units to stop for bench sessions
    # Whether the reset tool is built is said either way; it does not stop the step.
    assert ("the SDR GPIO reset tool is built" in r.stdout) != ("the SDR GPIO reset tool is NOT built" in r.stdout)
    # After the telemetry service, before the step that needs the internet.
    log = system.log
    assert (log.index("systemctl enable --now radar-telemetry.service")
            < log.index("systemctl enable radar-watcher.service") < log.index(APT_INSTALL))
    system.set(log=[])
    r = system.run()                                # again: still not started, and said again
    assert "radar-watcher.service is enabled (runs from boot)" in r.stdout
    assert "radar-watcher.service is NOT RUNNING" in r.stdout and not [c for c in system.log if "watcher" in c]


def test_running_watcher_is_never_restarted_or_stopped(system):
    assert system.run().returncode == 0
    system.set(active=system.state["active"] + [WATCHER])      # the user has started it
    system.path("/etc/systemd/system/radar-watcher.service").write_text("[Unit]\nDescription=old\n")
    system.set(log=[])
    r = system.run()
    assert r.returncode == 0 and "replace /etc/systemd/system/radar-watcher.service" in r.stdout
    assert "keeps the old unit until it is restarted: systemctl restart radar-watcher" in r.stdout
    assert "radar-watcher.service is running (not restarted)" in r.stdout and "NOT RUNNING" not in r.stdout
    assert system.log == ["systemctl daemon-reload"]
    system.set(active=[u for u in system.state["active"] if u != WATCHER], masked=system.state["masked"] + [WATCHER],
               log=[])
    r = system.run()
    assert "radar-watcher.service is masked: left as it is" in r.stdout and "NOT RUNNING" not in r.stdout
    assert not [c for c in system.log if "watcher" in c]


# ---- the radar manager (stage 4): installed, never enabled or started

MANAGER = "radar-manager.service"
RADARCTL_LINK = "/usr/local/bin/radarctl"
RADARCTL_TARGET = "/home/englacial/englacial-radar-runner/bin/radarctl"


def test_manager_unit_is_installed_but_not_enabled_or_started(system):
    r = system.run()
    assert r.returncode == 0, r.stdout + r.stderr
    assert filecmp.cmp(os.path.join(REPO, "systemd", MANAGER), system.path(f"/etc/systemd/system/{MANAGER}"),
                       shallow=False)
    assert system.mode(f"/etc/systemd/system/{MANAGER}") == 0o644
    assert not [c for c in system.log if "radar-manager" in c]          # no enable, no start, nothing
    assert MANAGER not in system.state["enabled"] and MANAGER not in system.state["active"]
    assert "It is NOT enabled and NOT started by this script" in r.stdout
    assert "First start with the real radar" in r.stdout
    assert log_index(system, "systemctl daemon-reload") >= 0            # systemd is told about the new unit


def log_index(system, command):
    return system.log.index(command) if command in system.log else -1


def test_radarctl_is_linked_into_usr_local_bin(system):
    r = system.run()
    assert r.returncode == 0, r.stdout + r.stderr
    assert os.readlink(system.path(RADARCTL_LINK)) == RADARCTL_TARGET
    assert f"CHANGE   link {RADARCTL_LINK} -> {RADARCTL_TARGET}" in r.stdout
    r = system.run()
    assert f"ok       {RADARCTL_LINK} points to {RADARCTL_TARGET}" in r.stdout
    assert "radar-manager.service is in place" in r.stdout


def test_radarctl_link_to_another_place_is_corrected_and_a_plain_file_is_refused(system):
    link = system.path(RADARCTL_LINK)
    link.parent.mkdir(parents=True)
    os.symlink("/somewhere/else/radarctl", link)
    r = system.run()
    assert r.returncode == 0 and "points to /somewhere/else/radarctl" in r.stdout
    assert os.readlink(link) == RADARCTL_TARGET
    link.unlink()
    link.write_text("#!/bin/sh\n")
    r = system.run()
    assert r.returncode == 1 and f"{RADARCTL_LINK} exists and is not a link" in r.stderr
    assert link.read_text() == "#!/bin/sh\n"


def test_manager_step_in_a_dry_run(system):
    r = system.run("--dry-run")
    assert r.returncode == 0, r.stdout + r.stderr
    assert f"WOULD    install /etc/systemd/system/{MANAGER}" in r.stdout
    assert f"WOULD    link {RADARCTL_LINK} -> {RADARCTL_TARGET}" in r.stdout
    assert not system.path(RADARCTL_LINK).is_symlink() and not system.path(f"/etc/systemd/system/{MANAGER}").exists()


def test_running_manager_is_never_restarted_stopped_or_disabled(system):
    assert system.run().returncode == 0
    system.set(enabled=system.state["enabled"] + [MANAGER], active=system.state["active"] + [MANAGER])   # by hand
    system.path(f"/etc/systemd/system/{MANAGER}").write_text("[Unit]\nDescription=old\n")
    system.set(log=[])
    r = system.run()
    assert r.returncode == 0 and f"replace /etc/systemd/system/{MANAGER}" in r.stdout
    assert "the running manager keeps the old unit until it is restarted" in r.stdout
    assert "radar-manager.service is enabled and running (not restarted)" in r.stdout
    assert system.log == ["systemctl daemon-reload"]
    assert MANAGER in system.state["enabled"] and MANAGER in system.state["active"]


def test_power_service_hooks_are_printed_not_applied(system):
    r = system.run()
    assert r.returncode == 0, r.stdout + r.stderr
    out = " ".join(r.stdout.split())
    # Printed for the user to put into /etc/radar-runner/power.toml ...
    assert "The power service's hooks are not changed by this script" in out
    assert ('stop_radar = ["/usr/bin/setpriv", "--reuid=englacial", "--regid=englacial", "--init-groups", '
            '"--reset-env", "/usr/bin/python3", "-B", "-E", "-s", '
            '"/home/englacial/englacial-radar-runner/radar_runner/manager/radarctl.py", '
            '"stop", "--interrupt", "--wait", "--timeout", "4"]') in out
    assert "stop_radar_timeout_s = 5.0" in out
    assert ('amp_safe = ["/usr/bin/setpriv", "--reuid=englacial", "--regid=englacial", "--init-groups", '
            '"--reset-env", "/home/englacial/englacial-radar-runner/bin/radar-manager-stop-hook", '
            '"--timeout", "10", "/var/lib/radar-runner/user/sdr-state"]') in out
    assert "amp_safe_timeout_s = 12.0" in out
    # ... and the installed config is the repository's, with no hook set.
    config = system.path("/etc/radar-runner/power.toml").read_text()
    assert "stop_radar = []" in config and "amp_safe = []" in config and "setpriv" not in config


def test_printed_hook_limits_are_longer_than_the_commands_own_timeouts(system):
    import re
    import tomllib
    out = system.run().stdout
    block = out[out.index("stop_radar = ["):out.index("(each hook's limit")]
    block = block[:block.rindex("\n")]
    hooks = tomllib.loads(block)
    for name in ("stop_radar", "amp_safe"):
        argv = hooks[name]
        own = float(argv[argv.index("--timeout") + 1])
        assert hooks[f"{name}_timeout_s"] > own, name
        assert argv[0] == "/usr/bin/setpriv" and "--reset-env" in argv      # root never runs a user's file directly
    # The amp_safe hook runs the tool only when it is needed: through the manager's stop hook script.
    assert hooks["amp_safe"][5].endswith("/bin/radar-manager-stop-hook")
    assert hooks["amp_safe"][6:] == ["--timeout", "10", "/var/lib/radar-runner/user/sdr-state"]
    assert os.path.exists(os.path.join(REPO, "bin", "radar-manager-stop-hook"))
    # Worst case of the power-off sequence (power/README.md): signals agree 1.8 s, ride-through 8 s,
    # each hook its limit + 1 s, sync 5 s, guard record 3 s, 0.4 s. Well inside 58 s of capacitor,
    # with the last resort 10 s after the command.
    command_at = 1.8 + 8.0 + sum(hooks[f"{n}_timeout_s"] + 1.0 for n in ("stop_radar", "amp_safe")) + 5.0 + 3.0 + 0.4
    assert command_at <= 38.0 and command_at + 10.0 <= 48.0
    assert os.path.exists(os.path.join(REPO, "tools", "sdr_gpio_safe", "amp_safe"))
    assert os.path.exists(os.path.join(REPO, "radar_runner", "manager", "radarctl.py"))


def test_after_setup_the_watcher_is_enabled_the_manager_is_not_and_neither_is_started(system):
    r = system.run()
    assert r.returncode == 0, r.stdout + r.stderr
    state = system.state
    for unit in (WATCHER, MANAGER):
        assert system.path(f"/etc/systemd/system/{unit}").is_file() and unit not in state["active"]
    assert WATCHER in state["enabled"] and MANAGER not in state["enabled"]
    assert not [c for c in system.log if ("radar-watcher" in c or "radar-manager" in c) and ("start" in c or "--now" in c)]


# ---- the alerts service (stage 5): enabled and started, like the telemetry service

ALERTS = "radar-alerts.service"
ALERTCTL_LINK = "/usr/local/bin/alertctl"
ALERTCTL_TARGET = "/home/englacial/englacial-radar-runner/bin/alertctl"


def test_alerts_service_is_installed_enabled_and_started_with_alertctl(system):
    r = system.run("--dry-run")
    assert r.returncode == 0 and f"WOULD    run: systemctl enable {ALERTS}" in r.stdout
    assert f"WOULD    run: systemctl start --no-block {ALERTS}" in r.stdout
    assert f"WOULD    link {ALERTCTL_LINK} -> {ALERTCTL_TARGET}" in r.stdout
    assert not system.path(ALERTCTL_LINK).is_symlink() and ALERTS not in system.state["enabled"]
    r = system.run()
    assert r.returncode == 0, r.stdout + r.stderr
    assert filecmp.cmp(os.path.join(REPO, "systemd", ALERTS), system.path(f"/etc/systemd/system/{ALERTS}"),
                       shallow=False)
    assert system.mode(f"/etc/systemd/system/{ALERTS}") == 0o644
    assert os.readlink(system.path(ALERTCTL_LINK)) == ALERTCTL_TARGET
    assert ALERTS in system.state["enabled"] and ALERTS in system.state["active"]
    assert "secrets.yaml is missing: alerts are queued but not sent" in r.stdout
    log = system.log
    assert (log.index("systemctl enable radar-watcher.service") < log.index(f"systemctl enable {ALERTS}")
            < log.index(f"systemctl start --no-block {ALERTS}") < log.index(APT_INSTALL))   # before the internet step
    system.path("/etc/radar-runner/secrets.yaml").write_text("alerts: {}\n")
    system.set(log=[])
    r = system.run()
    assert "radar-alerts.service is enabled and running (not restarted)" in r.stdout
    assert "/etc/radar-runner/secrets.yaml is there" in r.stdout
    assert not [c for c in system.log if "alerts" in c]


def test_running_alerts_service_is_never_restarted_or_stopped(system):
    assert system.run().returncode == 0
    system.path(f"/etc/systemd/system/{ALERTS}").write_text("[Unit]\nDescription=old\n")
    system.set(log=[])
    r = system.run()
    assert r.returncode == 0 and f"replace /etc/systemd/system/{ALERTS}" in r.stdout
    assert "keeps the old unit until it is restarted: systemctl restart radar-alerts" in r.stdout
    assert system.log == ["systemctl daemon-reload"]
    system.set(active=[u for u in system.state["active"] if u != ALERTS], log=[])      # stopped by hand
    r = system.run()
    assert "radar-alerts.service is enabled but inactive: left as it is" in r.stdout
    assert not [c for c in system.log if "alerts" in c]


def test_an_alertctl_that_is_not_a_link_is_left_alone_and_setup_goes_on(system):
    link = system.path(ALERTCTL_LINK)
    link.parent.mkdir(parents=True)
    link.write_text("#!/bin/sh\n")
    r = system.run()
    assert r.returncode == 0 and f"NOT LINKED: {ALERTCTL_LINK} exists and is not a link" in r.stdout
    assert link.read_text() == "#!/bin/sh\n" and APT_INSTALL in system.log


@pytest.mark.parametrize("flag", ["alerts_wont_enable", "alerts_wont_start"])
def test_a_failed_enable_or_start_of_the_alerts_service_never_stops_the_setup(system, flag):
    system.set(**{flag: True})
    r = system.run()
    assert r.returncode == 0, r.stdout + r.stderr
    assert "FAILED: systemctl" in r.stdout and "setup goes on" in r.stdout
    assert APT_INSTALL in system.log                       # the remaining steps ran
    assert "setup: verify with: setup/check.py" in r.stdout


def test_a_unit_file_that_cannot_be_installed_never_stops_the_setup(system):
    assert system.run().returncode == 0
    system.path(f"/etc/systemd/system/{ALERTS}").write_text("[Unit]\nDescription=old\n")
    (system.bin / "mktemp").unlink()            # a full or broken card: no temporary file can be made
    (system.bin / "mktemp").write_text("#!/bin/sh\necho 'mktemp: No space left on device' >&2\nexit 1\n")
    (system.bin / "mktemp").chmod(0o755)
    system.set(log=[])
    r = system.run()
    assert r.returncode == 0, r.stdout + r.stderr
    assert f"FAILED: cannot install /etc/systemd/system/{ALERTS} (setup goes on)" in r.stdout
    assert "the alerts service is left as it is" in r.stdout
    assert "setup: verify with: setup/check.py" in r.stdout
    assert system.path(f"/etc/systemd/system/{ALERTS}").read_text() == "[Unit]\nDescription=old\n"


# ---- the offload service (stage 9): installed like the alerts service; rclone in the last step

OFFLOAD = "radar-offload.service"
OFFLOADCTL_LINK = "/usr/local/bin/offloadctl"
OFFLOADCTL_TARGET = "/home/englacial/englacial-radar-runner/bin/offloadctl"
RCLONE_INSTALL = "apt-get -y install --no-install-recommends rclone"


def test_offload_service_is_installed_enabled_and_started_with_offloadctl_and_rclone(system):
    r = system.run("--dry-run")
    assert r.returncode == 0 and f"WOULD    run: systemctl enable {OFFLOAD}" in r.stdout
    assert f"WOULD    run: systemctl start --no-block {OFFLOAD}" in r.stdout
    assert f"WOULD    link {OFFLOADCTL_LINK} -> {OFFLOADCTL_TARGET}" in r.stdout
    assert "WOULD    run: apt-get install --no-install-recommends rclone" in r.stdout
    assert "rclone" not in system.state["installed"] and OFFLOAD not in system.state["enabled"]
    r = system.run()
    assert r.returncode == 0, r.stdout + r.stderr
    assert filecmp.cmp(os.path.join(REPO, "systemd", OFFLOAD), system.path(f"/etc/systemd/system/{OFFLOAD}"),
                       shallow=False)
    assert system.mode(f"/etc/systemd/system/{OFFLOAD}") == 0o644
    assert os.readlink(system.path(OFFLOADCTL_LINK)) == OFFLOADCTL_TARGET
    assert OFFLOAD in system.state["enabled"] and OFFLOAD in system.state["active"]
    assert "rclone" in system.state["installed"]
    assert "no /etc/radar-runner/gcs-service-account.json: the offload service idles" in r.stdout
    assert 'once started it idles ("disabled") until offload.enabled is true' in r.stdout
    log = system.log
    assert (log.index(f"systemctl enable {ALERTS}") < log.index(f"systemctl enable {OFFLOAD}")
            < log.index(f"systemctl start --no-block {OFFLOAD}") < log.index(APT_INSTALL)
            < log.index(RCLONE_INSTALL))                # rclone last: after the time packages
    # A second run changes nothing, and neither restarts the service nor reads the key.
    key = system.path("/etc/radar-runner/gcs-service-account.json")
    key.write_text("{}")
    key.chmod(0)
    system.set(log=[])
    r = system.run()
    assert r.returncode == 0 and "radar-offload.service is enabled and running (not restarted)" in r.stdout
    assert "rclone is installed" in r.stdout and "gcs-service-account.json is there" in r.stdout
    assert system.log == ["systemctl daemon-reload"] and "setup: nothing to change." in r.stdout
    assert key.stat().st_mode & 0o7777 == 0


def test_a_running_offload_service_is_never_restarted_or_stopped(system):
    assert system.run().returncode == 0
    system.path(f"/etc/systemd/system/{OFFLOAD}").write_text("[Unit]\nDescription=old\n")
    system.set(log=[])
    r = system.run()
    assert r.returncode == 0 and f"replace /etc/systemd/system/{OFFLOAD}" in r.stdout
    assert "keeps the old unit until it is restarted: systemctl restart radar-offload" in r.stdout
    assert system.log == ["systemctl daemon-reload"]


# ---- the web and preview services (stage 10): units only, installed like the other observers

WEB, PREVIEW = "radar-web.service", "radar-preview.service"


def test_web_and_preview_services_are_installed_enabled_and_started_without_a_command(system):
    r = system.run("--dry-run")
    assert r.returncode == 0
    for unit in (WEB, PREVIEW):
        assert f"WOULD    run: systemctl enable {unit}" in r.stdout
        assert f"WOULD    run: systemctl start --no-block {unit}" in r.stdout
        assert unit not in system.state["enabled"]
    assert "WOULD    link /usr/local/bin/ ->" not in r.stdout
    r = system.run()
    assert r.returncode == 0, r.stdout + r.stderr
    for unit in (WEB, PREVIEW):
        assert filecmp.cmp(os.path.join(REPO, "systemd", unit), system.path(f"/etc/systemd/system/{unit}"),
                           shallow=False)
        assert system.mode(f"/etc/systemd/system/{unit}") == 0o644
        assert unit in system.state["enabled"] and unit in system.state["active"]
    assert "serves the status page on port 8080 of every interface (web.listen, web.port), without a password" in r.stdout
    assert 'once started it idles ("disabled") until preview.enabled is true' in r.stdout
    log = system.log
    assert (log.index(f"systemctl enable {OFFLOAD}") < log.index(f"systemctl enable {WEB}")
            < log.index(f"systemctl enable {PREVIEW}") < log.index(APT_INSTALL))
    # A second run changes nothing; a changed unit is replaced, and the running services are not restarted.
    system.set(log=[])
    r = system.run()
    assert r.returncode == 0 and system.log == ["systemctl daemon-reload"] and "setup: nothing to change." in r.stdout
    for unit in (WEB, PREVIEW):
        assert f"{unit} is enabled and running (not restarted)" in r.stdout
        system.path(f"/etc/systemd/system/{unit}").write_text("[Unit]\nDescription=old\n")
    system.set(log=[])
    r = system.run()
    assert r.returncode == 0 and system.log == ["systemctl daemon-reload"]
    assert "keeps the old unit until it is restarted: systemctl restart radar-web" in r.stdout
    assert "keeps the old unit until it is restarted: systemctl restart radar-preview" in r.stdout


@pytest.mark.parametrize("state, said", [
    ({"offline": True}, "NOT INSTALLED: cannot download rclone (no internet?)"),
    ({"rclone_install_fails": True}, "NOT INSTALLED: apt-get install rclone failed (setup goes on)"),
    ({"rclone_extra_plan": ["Remv fuse [2.9.9-6]"]}, "NOT INSTALLED: apt would do more than install rclone: remove:fuse"),
    ({"rclone_extra_plan": ["Inst libc6 [2.39-0ubuntu8.4] (2.39-0ubuntu8.6 Ubuntu:24.04/noble-updates [arm64])"]},
     "NOT INSTALLED: apt would do more than install rclone: upgrade:libc6"),
])
def test_rclone_that_cannot_be_installed_never_stops_the_setup_and_nothing_else_is_touched(system, state, said):
    system.set(installed=["gpsd", "chrony", "fake-hwclock"], units=system.state["units"] + ["chrony.service"],
               active=[u for u in system.state["active"] if u != "systemd-timesyncd.service"] + ["chrony.service"])
    system.set(**state)
    r = system.run()
    assert r.returncode == 0, r.stdout + r.stderr
    assert said in r.stdout and "rclone" not in system.state["installed"]
    assert "setup: verify with: setup/check.py" in r.stdout
    assert OFFLOAD in system.state["enabled"]           # the unit is there; the service says rclone is missing
    if "rclone_extra_plan" in state:
        assert not [c for c in system.log if c.startswith("apt-get")]       # only the simulation was run
    system.set(offline=False, rclone_install_fails=False, rclone_extra_plan=[], log=[])
    r = system.run()                                    # later, with internet
    assert r.returncode == 0 and "rclone" in system.state["installed"] and RCLONE_INSTALL in system.log
