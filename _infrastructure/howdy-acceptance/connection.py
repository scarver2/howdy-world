# _infrastructure/howdy-acceptance/connection.py
"""The one connection the broker client may use: a pinned SSH route plus a one-time owner approval.

Both come from operator-owned files that the user running the client cannot change:

    /etc/howdy-acceptance/route.json      where to connect, and the server's pinned host key
    /etc/howdy-acceptance/approval.json   the owner's approval, the same bytes the broker holds

There is no option or environment variable for either path, and nothing in this
repository says where the broker is. Without both files there is no connection.

- The approval names the route by its SHA-256, so an approval for one route is
  useless with another. It also binds each slot to one commit, app and marker,
  and has a start and an end.
- Both files are read again before every request is journaled, and once more right
  before SSH starts. If either changed, is gone, or the approval has ended,
  nothing more is sent: removing the approval stops a run. A refusal at the
  second check is recorded as an unknown outcome, because the request was already
  journaled as sent. A request already on its way is the broker's to admit or refuse.
- SSH ignores every SSH config file, agent, proxy, forwarding and shared
  connection, and accepts only the pinned host key. That key is in a private file
  under a fixed folder, never under TMPDIR, at a path SSH can only read literally.
- Every request carries `grant` (approval digest, route digest, run ID), so the
  broker can hold the approval to one run. The broker cannot see which host key
  was accepted here; that check is this module's.
"""
import base64
import binascii
import calendar
import hashlib
import json
import os
import re
import stat
import subprocess
import tempfile
import time
from pathlib import Path

OPERATOR_DIR = Path("/etc/howdy-acceptance")
OPERATOR_UID = 0
SSH = "/usr/bin/ssh"
SSH_TIMEOUT = 420
PIN_BASE = "/tmp"  # fixed: the inherited TMPDIR, TEMP and TMP are never used
MAX_FILE_BYTES = 16 * 1024
MAX_RESPONSE_BYTES = 1024 * 1024
APPROVAL_MAX_SECONDS = 24 * 3600
SLOTS = ("w1", "w2")
APPROVAL_FIELDS = {"v", "approval_id", "decision", "bundle_sha256", "route_sha256", "not_before", "expires_at",
                   "workload"}
WORKLOAD_FIELDS = {"revision", "app_sha256", "marker_sha256"}
ROUTE_FIELDS = {"v", "host", "port", "user", "host_key", "identity_file"}
UUID4_RE = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}")
HEX40_RE = re.compile(r"[0-9a-f]{40}")
HEX64_RE = re.compile(r"[0-9a-f]{64}")
ISO_RE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z")
# Printable, and free of what ssh expands in a file name (~, % and $) or splits on (spaces and quotes).
PLAIN_PATH_RE = re.compile(r"/[A-Za-z0-9._/@+-]{1,1000}")
HOST_ALIAS = "howdy-broker"


class Stop(Exception):
    """The run stopped. Nothing more is sent."""

    def __init__(self, code, detail):
        super().__init__(f"{code}: {detail}")
        self.code, self.detail = code, detail


def _matches(pattern, value):
    return isinstance(value, str) and pattern.fullmatch(value) is not None


def _unique(pairs):
    out = {}
    for key, value in pairs:
        if key in out:
            raise ValueError("duplicate key")
        out[key] = value
    return out


def parse_object(raw):
    """One JSON object with no duplicate keys, else ValueError."""
    try:
        value = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique)
    except RecursionError:
        raise ValueError("nested too deeply") from None
    if not isinstance(value, dict):
        raise ValueError("not an object")
    return value


# ---------------------------------------------------------------------------
# Operator-owned files


def read_operator_file(path, uid, top="/"):
    """Bytes of a file only the operator can change: the file and every folder above it, up to `top`."""
    try:
        folder = Path(os.path.realpath(path.parent))
        for part in [folder, *folder.parents]:
            info = os.lstat(part)
            if not stat.S_ISDIR(info.st_mode) or info.st_uid != uid or info.st_mode & 0o022:
                raise Stop("untrusted_operator_file", f"{part} must belong to the operator and be writable by no one else")
            if str(part) == str(top):
                break
        fd = os.open(folder / path.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as fh:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or info.st_uid != uid or info.st_mode & 0o022:
                raise Stop("untrusted_operator_file", f"{path.name} must be a regular file only the operator can change")
            raw = fh.read(MAX_FILE_BYTES + 1)
    except FileNotFoundError:
        raise Stop("no_transport", f"there is no {path}: a reviewed route, an owner approval "
                                   "and an owner-opened G3 window are required") from None
    except OSError as exc:
        raise Stop("untrusted_operator_file", f"{path.name} cannot be read safely ({exc.__class__.__name__})") from None
    if len(raw) > MAX_FILE_BYTES:
        raise Stop("untrusted_operator_file", f"{path.name} is too large")
    return raw


# ---------------------------------------------------------------------------
# Approval


class Approval:
    """The owner's approval record. Its identity is the SHA-256 of its exact bytes."""

    def __init__(self, raw):
        self.sha256 = hashlib.sha256(raw).hexdigest()
        try:
            rec = parse_object(raw)
            if set(rec) != APPROVAL_FIELDS or type(rec["v"]) is not int or rec["v"] != 1:
                raise ValueError("not exactly the v1 fields")
            if not _matches(UUID4_RE, rec["approval_id"]):
                raise ValueError("approval_id is not a UUID4")
            if not _matches(re.compile(r"https://[!-~]{1,300}"), rec["decision"]):
                raise ValueError("decision is not an https link")
            if not _matches(HEX64_RE, rec["bundle_sha256"]) or not _matches(HEX64_RE, rec["route_sha256"]):
                raise ValueError("a digest is not a SHA-256 value")
            self.start, self.end = (self._time(rec[k]) for k in ("not_before", "expires_at"))
            if not 0 < self.end - self.start <= APPROVAL_MAX_SECONDS:
                raise ValueError("it must last more than 0 and at most 24 hours")
            work = rec["workload"]
            if not isinstance(work, dict) or set(work) != set(SLOTS):
                raise ValueError("the workload is not exactly w1 and w2")
            for pin in work.values():
                if not isinstance(pin, dict) or set(pin) != WORKLOAD_FIELDS or not _matches(HEX40_RE, pin["revision"]) \
                        or not _matches(HEX64_RE, pin["app_sha256"]) or not _matches(HEX64_RE, pin["marker_sha256"]):
                    raise ValueError("a slot's workload is malformed")
            if work["w1"]["revision"] == work["w2"]["revision"]:
                raise ValueError("w1 and w2 need different commits")
        except ValueError as exc:
            raise Stop("bad_approval", f"the approval is malformed: {exc}") from None
        self.id, self.route_sha256, self.workload = rec["approval_id"], rec["route_sha256"], work

    @staticmethod
    def _time(value):
        if not _matches(ISO_RE, value):
            raise ValueError("a time is not UTC like 2026-01-01T00:00:00Z")
        return calendar.timegm(time.strptime(value, "%Y-%m-%dT%H:%M:%SZ"))

    def check(self, now):
        """Raise unless the approval holds at this moment."""
        if now < self.start:
            raise Stop("approval_expired", "the approval is not valid yet")
        if now >= self.end:
            raise Stop("approval_expired", "the approval has expired")

    def check_sources(self, sources):
        """Raise unless each slot's commit and bytes are the ones approved for that slot."""
        for slot in SLOTS:
            src = sources[slot]
            have = {"revision": src["commit"], "app_sha256": hashlib.sha256(src["files"]["app.py"]).hexdigest(),
                    "marker_sha256": hashlib.sha256(src["files"]["marker"]).hexdigest()}
            wrong = sorted(k for k in have if have[k] != self.workload[slot][k])
            if wrong:
                raise Stop("source_not_approved", f"{slot}: {', '.join(wrong)} differ from the approval")

    def grant(self, run_id):
        return {"approval_sha256": self.sha256, "route_sha256": self.route_sha256, "run_id": run_id}


# ---------------------------------------------------------------------------
# Route


def parse_route(raw):
    try:
        route = parse_object(raw)
        if set(route) != ROUTE_FIELDS or type(route["v"]) is not int or route["v"] != 1:
            raise ValueError("not exactly the v1 fields")
        if not _matches(re.compile(r"[A-Za-z0-9][A-Za-z0-9.-]{0,252}"), route["host"]):
            raise ValueError("host is not a plain name or IPv4 address")
        if type(route["port"]) is not int or not 0 < route["port"] < 65536:
            raise ValueError("port is not 1 to 65535")
        if not _matches(re.compile(r"[a-z_][a-z0-9_-]{0,31}"), route["user"]):
            raise ValueError("user is not a plain account name")
        kind, _, blob = route["host_key"].partition(" ") if isinstance(route["host_key"], str) else ("", "", "")
        key = base64.b64decode(blob, validate=True)
        if kind != "ssh-ed25519" or len(key) != 51 or not key.startswith(b"\0\0\0\x0bssh-ed25519\0\0\0\x20"):
            raise ValueError("host_key is not one ssh-ed25519 public key")
        if not _matches(PLAIN_PATH_RE, route["identity_file"]):
            raise ValueError("identity_file is not a plain absolute path")
    except (ValueError, binascii.Error) as exc:
        raise Stop("bad_route", f"the route is malformed: {exc}") from None
    return route


def ssh_argv(route, known_hosts):
    if not _matches(PLAIN_PATH_RE, known_hosts):  # ssh would read a list of files, or a different one
        raise Stop("bad_pin_path", "the host key file is not at one plain absolute path")
    options = {
        # Nothing but the pinned server.
        "StrictHostKeyChecking": "yes", "UserKnownHostsFile": known_hosts, "GlobalKnownHostsFile": "/dev/null",
        "HostKeyAlias": HOST_ALIAS, "HostKeyAlgorithms": "ssh-ed25519", "CheckHostIP": "no", "UpdateHostKeys": "no",
        "VerifyHostKeyDNS": "no", "CanonicalizeHostname": "no",
        # Nothing but the named key.
        "BatchMode": "yes", "IdentitiesOnly": "yes", "IdentityFile": route["identity_file"], "IdentityAgent": "none",
        "AddKeysToAgent": "no", "PreferredAuthentications": "publickey",
        # No detour, and nothing carried along.
        "ProxyCommand": "none", "ProxyJump": "none", "ControlMaster": "no", "ControlPath": "none",
        "ControlPersist": "no", "ClearAllForwardings": "yes", "ForwardAgent": "no", "ForwardX11": "no",
        "Tunnel": "no", "PermitLocalCommand": "no", "RequestTTY": "no",
        # One attempt, bounded.
        "ConnectionAttempts": "1", "ConnectTimeout": "10", "ServerAliveInterval": "15", "ServerAliveCountMax": "4",
        "LogLevel": "ERROR",
    }
    argv = [SSH, "-F", "/dev/null", "-T"]
    for name, value in options.items():
        argv += ["-o", f"{name}={value}"]
    return argv + ["-p", str(route["port"]), "-l", route["user"], "--", route["host"]]


def check_identity(path):
    try:
        info = os.lstat(path)
    except OSError as exc:
        raise Stop("bad_route", f"the identity file cannot be read ({exc.__class__.__name__})") from None
    if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise Stop("bad_route", "the identity file must be this user's own regular file, mode 0600")


def parse_response(code, stdout):
    """(exit code, object) from exactly one JSON line. Anything else is an unknown outcome."""
    if len(stdout) > MAX_RESPONSE_BYTES:
        raise ValueError("the response is too large")
    lines = stdout.splitlines()
    if len(lines) != 1:
        raise ValueError("the response is not one line")
    return code, parse_object(lines[0])


def run_ssh(argv, payload):
    # A fixed program and a minimal environment: no agent socket, askpass helper or inherited setting.
    proc = subprocess.run(argv, input=payload, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                          env={"PATH": "/usr/bin:/bin", "LC_ALL": "C"}, timeout=SSH_TIMEOUT, check=False)
    return proc.returncode, proc.stdout


class Connection:
    """The transport for one run: `connection(payload)` sends one request and returns (exit code, response).

    `directory`, `uid`, `top`, `runner` and `clock` exist for the tests. The CLI passes none of them."""

    def __init__(self, directory=None, uid=None, top="/", runner=run_ssh, clock=time.time):
        self.dir = Path(directory if directory is not None else OPERATOR_DIR)
        self.uid = OPERATOR_UID if uid is None else uid
        self.top, self.runner, self.clock = top, runner, clock
        self.raw = self._read()
        route_raw, approval_raw = self.raw
        self.route = parse_route(route_raw)
        self.approval = Approval(approval_raw)
        if self.approval.route_sha256 != hashlib.sha256(route_raw).hexdigest():
            raise Stop("route_mismatch", "the approval is for a different route")
        check_identity(self.route["identity_file"])

    def _read(self):
        return tuple(read_operator_file(self.dir / name, self.uid, self.top) for name in ("route.json", "approval.json"))

    def check(self, now):
        """Raise unless the operator's files are unchanged and the approval still holds."""
        try:
            unchanged = self._read() == self.raw
        except Stop as stop:
            raise Stop("approval_withdrawn", f"the operator's files changed during the run ({stop.code})") from None
        if not unchanged:
            raise Stop("approval_withdrawn", "the operator's files changed during the run")
        self.approval.check(now)

    def __call__(self, payload):
        # A new folder only this user can enter. realpath: /tmp is a link on macOS.
        with tempfile.TemporaryDirectory(prefix="howdy-route-", dir=os.path.realpath(PIN_BASE)) as folder:
            known_hosts = os.path.join(folder, "known_hosts")
            with os.fdopen(os.open(known_hosts, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as fh:
                fh.write(f"{HOST_ALIAS} {self.route['host_key']}\n")
            argv = ssh_argv(self.route, known_hosts)
            self.check(self.clock())  # last, so nothing slow comes between this check and the launch
            code, stdout = self.runner(argv, payload)
        return parse_response(code, stdout)
