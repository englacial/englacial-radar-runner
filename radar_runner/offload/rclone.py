"""Running rclone: the command lines, the environment, and what its answers mean.

rclone does every transfer and every listing; nothing here talks to the network
itself. Written for rclone 1.60.1 (Ubuntu 24.04's package) and a service account
that may create and list objects and nothing else:

  * No rclone config file (RCLONE_CONFIG=/dev/null: "rclone will keep the config
    file in memory only"). The remote is `:gcs:<bucket>/<path>`, with its options in
    the environment: the service account file, bucket_policy_only (no object ACLs
    are sent, as a bucket with uniform bucket-level access requires) and
    no_check_bucket ("don't attempt to check the bucket exists or create it", which
    would need storage.buckets.get).
  * Uploads: `rclone copyto --no-check-dest` ("causes rclone not to check the
    destination at all when copying files"). Without it rclone first reads the
    destination object's metadata, which needs storage.objects.get and fails
    with 403 for this account. `--retries 1` as the manual recommends with it.
    rclone compares the checksum the bucket returns for the new object with the
    file's and reports "corrupted on transfer" if they differ.
  * Listings: `rclone lsjson --files-only --hash --hash-type md5` of one
    directory: needs storage.objects.list only, and returns each object's size
    and MD5 as the bucket stores them.

An upload is one request sequence that the bucket completes or discards: an
object appears under its name only when all of it has arrived. An interrupted
upload leaves nothing, and the file is sent again from its start.
"""
import json
import os
import re
import subprocess
import time
from dataclasses import dataclass, field

OK, OFFLINE, REFUSED, FAILED, TIMEOUT, STOPPED = "ok", "offline", "refused", "failed", "timeout", "stopped"
NOT_FOUND_EXIT = 3              # rclone: "Directory not found": nothing has been uploaded there yet
POLL_S = 0.5
TERM_WAIT_S = 2.0
MAX_ERROR_CHARS = 400

# The remote answered and said no (permissions, a bad key, a missing bucket): not a matter of the link.
_REFUSED = re.compile(r"googleapi: Error 4\d\d|invalid_grant|invalid_client|unauthorized_client|"
                      r"private key should be a PEM|failed to configure|AccessDenied")
_OFFLINE = re.compile(r"dial tcp|no such host|i/o timeout|network is unreachable|connection refused|"
                      r"connection reset|TLS handshake|deadline exceeded|no route to host|"
                      r"temporary failure in name resolution|server misbehaving|unexpected EOF|broken pipe",
                      re.IGNORECASE)
_ACCOUNT = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
_LOG_PREFIX = re.compile(r"^\d{4}/\d\d/\d\d \d\d:\d\d:\d\d ")


@dataclass
class Result:
    outcome: str                # OK, OFFLINE, REFUSED, FAILED, TIMEOUT or STOPPED
    seconds: float = 0.0
    error: str = ""             # for people; no bucket name, no account name
    exit_status: object = None
    entries: dict = field(default_factory=dict)     # listings: {name: (size, md5 or "")}

    @property
    def ok(self):
        return self.outcome == OK

    @property
    def answered(self):
        """Did the remote answer (True), not answer (False), or can it not be told (None)?"""
        return {OK: True, REFUSED: True, OFFLINE: False, TIMEOUT: False}.get(self.outcome)


class Rclone:
    def __init__(self, cfg, *, monotonic=time.monotonic):
        """`cfg` is the `offload` section of the config."""
        self.cfg = cfg
        r = cfg["rclone"]
        self.command = r["command"]
        self._monotonic = monotonic
        gcs = cfg["gcs"]
        self.bucket = gcs["bucket"] if gcs["bucket"] != "-" else ""
        self.key_file = gcs["credentials_file"] if gcs["credentials_file"] != "-" else ""
        self.remote = cfg["remote"] if cfg["remote"] != "-" else (f":gcs:{self.bucket}" if self.bucket else "")
        self.uses_gcs = cfg["remote"] == "-"

    # ---- what is run

    def problem(self):
        """Why nothing can be offloaded with these settings, or "". Names settings, never values."""
        if not os.path.isfile(self.command) or not os.access(self.command, os.X_OK):
            return f"rclone is not installed ({self.command}: setup/setup.sh installs it)"
        if not self.uses_gcs:
            return ""
        if not self.bucket:
            return "offload.gcs.bucket is not set (/etc/radar-runner/secrets.yaml)"
        if not self.key_file:
            return "offload.gcs.credentials_file is not set (/etc/radar-runner/secrets.yaml)"
        try:
            with open(self.key_file, "rb") as f:
                f.read(1)
        except FileNotFoundError:
            return "the service account key file (offload.gcs.credentials_file) does not exist"
        except OSError as e:
            return (f"the service account key file (offload.gcs.credentials_file) cannot be read: {e.strerror} "
                    "(it must be readable by the service's user: root:englacial, mode 0640)")
        return ""

    def environment(self, base=None):
        env = dict(os.environ if base is None else base)
        for name in [n for n in env if n.startswith("RCLONE_")]:
            del env[name]
        env["RCLONE_CONFIG"] = "/dev/null"
        if self.uses_gcs:
            env["RCLONE_GCS_SERVICE_ACCOUNT_FILE"] = self.key_file
            env["RCLONE_GCS_BUCKET_POLICY_ONLY"] = "true"
            env["RCLONE_GCS_NO_CHECK_BUCKET"] = "true"
        return env

    def _common(self):
        r = self.cfg["rclone"]
        return ["--contimeout", f"{r['connect_timeout_s']:g}s", "--timeout", f"{r['io_timeout_s']:g}s",
                "--retries", "1", "--low-level-retries", str(r["low_level_retries"]),
                "--transfers", "1", "--checkers", "1", "--stats", "0"] + list(r["extra_args"])

    def target(self, *parts):
        """A path on the remote: `parts` below the configured remote."""
        return "/".join([self.remote.rstrip("/")] + [p.strip("/") for p in parts if p.strip("/")])

    def list_command(self, remote_dir):
        return [self.command, "lsjson", "--files-only", "--hash", "--hash-type", "md5", "--no-modtime",
                "--no-mimetype", remote_dir] + self._common()

    def probe_command(self, remote_dir):
        return [self.command, "lsjson", "--dirs-only", "--no-modtime", "--no-mimetype", remote_dir] + self._common()

    def upload_command(self, path, remote_file):
        return [self.command, "copyto", "--no-check-dest", "--bwlimit", self.cfg["bwlimit"],
                path, remote_file] + self._common()

    # ---- running it

    def redact(self, text):
        text = _ACCOUNT.sub("<account>", text)     # first: an account named like the bucket must still match
        return text.replace(self.bucket, "<bucket>") if self.bucket else text

    def _error_text(self, stderr):
        lines = [_LOG_PREFIX.sub("", line).strip() for line in stderr.splitlines() if line.strip()]
        errors = [line for line in lines if "ERROR" in line or "Failed" in line or "CRITICAL" in line] or lines
        text = self.redact(errors[-1]) if errors else ""
        return text if len(text) <= MAX_ERROR_CHARS else text[:MAX_ERROR_CHARS - 3] + "..."

    def run(self, command, timeout_s, stop=None):
        """Run one rclone command to its end. `stop()` true: it is ended at once (STOPPED). Never raises."""
        started = self._monotonic()
        try:
            proc = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                    env=self.environment())
        except OSError as e:
            return Result(FAILED, 0.0, f"cannot run rclone: {e.strerror}"), b""
        outcome = None
        while True:
            try:
                out, err = proc.communicate(timeout=POLL_S)
                break
            except subprocess.TimeoutExpired:
                if stop is not None and stop():
                    outcome = STOPPED
                elif self._monotonic() - started > timeout_s:
                    outcome = TIMEOUT
                else:
                    continue
                proc.terminate()
                try:
                    out, err = proc.communicate(timeout=TERM_WAIT_S)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    out, err = proc.communicate()
                break
        seconds = self._monotonic() - started
        stderr = err.decode("utf-8", "replace")
        if outcome == STOPPED:
            return Result(STOPPED, seconds, "stopped", proc.returncode), out
        if outcome == TIMEOUT:
            return Result(TIMEOUT, seconds, f"no end after {timeout_s:g} s: stopped", proc.returncode), out
        if proc.returncode == 0:
            return Result(OK, seconds, "", 0), out
        text = self._error_text(stderr) or f"rclone exit status {proc.returncode}"
        outcome = REFUSED if _REFUSED.search(stderr) else OFFLINE if _OFFLINE.search(stderr) else FAILED
        return Result(outcome, seconds, text, proc.returncode), out

    def list(self, remote_dir, stop=None):
        """The files in one directory of the remote: Result with entries {name: (size, md5)}."""
        result, out = self.run(self.list_command(remote_dir), self.cfg["rclone"]["list_timeout_s"], stop)
        if result.exit_status == NOT_FOUND_EXIT and result.outcome == FAILED:
            return Result(OK, result.seconds, "", NOT_FOUND_EXIT)
        if not result.ok:
            return result
        try:
            for item in json.loads(out.decode("utf-8")):
                if not item.get("IsDir"):
                    md5 = (item.get("Hashes") or {}).get("md5") or (item.get("Hashes") or {}).get("MD5") or ""
                    result.entries[item["Name"]] = (int(item["Size"]), md5.lower())
        except (ValueError, KeyError, TypeError, AttributeError) as e:
            return Result(FAILED, result.seconds, f"cannot read rclone's listing: {type(e).__name__}", 0)
        return result

    def probe(self, remote_dir, stop=None):
        """Does the remote answer? One listing request."""
        result, _ = self.run(self.probe_command(remote_dir), self.cfg["rclone"]["list_timeout_s"], stop)
        if result.exit_status == NOT_FOUND_EXIT and result.outcome == FAILED:
            return Result(OK, result.seconds, "", NOT_FOUND_EXIT)
        return result

    def upload(self, path, remote_file, timeout_s, stop=None):
        result, _ = self.run(self.upload_command(path, remote_file), timeout_s, stop)
        return result
