"""Fail-closed sandbox preflight, container inspection, and lifecycle ownership.

Only trusted Docker/Colima CLIs run on the host. Candidate input is sent solely
to the container's attached stdin; no expected answers enter the container.

Cleanup failure supersedes a pending Exception and explicitly chains it as the
cause. A pending non-Exception BaseException propagates unchanged with a
sanitized cleanup note instead.
"""

import hashlib
import os
import posixpath
import re
import shutil
import stat
import tempfile
from collections.abc import Callable, Mapping, Sequence
from contextlib import suppress
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from time import monotonic
from types import MappingProxyType, TracebackType
from typing import NoReturn, cast

from model_benchmarks.errors import RecordError
from model_benchmarks.jsonio import JSONValue, encode_timestamp, loads_strict
from model_benchmarks.sandbox import (
    BOOTSTRAP_SOURCE,
    CONTAINER_PYTHON,
    HARNESS_LABEL,
    CapturedStream,
    CliConfig,
    CliOutcome,
    ImagePin,
    RefusalReason,
    RunStatus,
    SandboxCleanupError,
    SandboxEnvelope,
    SandboxLimits,
    SandboxRefusedError,
    UnexecutedReason,
    colima_list_argv,
    colima_mounts_argv,
    colima_stop_argv,
    container_name,
    create_argv,
    encode_envelope,
    image_inspect_argv,
    info_argv,
    inspect_argv,
    invoke_cli,
    kill_argv,
    ps_label_argv,
    ps_name_argv,
    rm_argv,
    start_argv,
)

_METADATA_CAP = 1_048_576
_DEFAULT_LIMITS = SandboxLimits()
_HARNESS_FILTER = f"{HARNESS_LABEL[0]}={HARNESS_LABEL[1]}"
_MISSING = object()
_SHARE_FS = frozenset(
    {
        "virtiofs",
        "9p",
        "fuse",
        "fuse.sshfs",
        "sshfs",
        "nfs",
        "nfs4",
        "cifs",
        "smb3",
        "vboxsf",
    }
)


@dataclass(frozen=True, slots=True)
class MountEntry:
    mount_point: str
    fstype: str
    source: str


@dataclass(frozen=True, slots=True)
class PreflightReport:
    checked_at: str
    colima_profile: Mapping[str, JSONValue]
    docker_server_version: str
    image_id: str
    repo_digest_present: bool
    image_env: tuple[str, ...]
    image_labels: Mapping[str, str]
    mountinfo_sha256: str


@dataclass(frozen=True, slots=True)
class SandboxRunResult:
    run_id: str
    container_name: str
    image_id: str
    status: RunStatus
    reason: UnexecutedReason | None
    exit_code: int | None
    oom_killed: bool | None
    timed_out: bool
    stdout: CapturedStream
    stderr: CapturedStream
    result: JSONValue | None
    elapsed_s: float
    started_at: str
    envelope_sha256: str


def _timestamp() -> str:
    return encode_timestamp(datetime.now(UTC))


def _unescape_mount(value: str) -> str:
    if re.search(r"\\(?!(?:040|011|012|134))", value):
        raise ValueError("malformed mountinfo escape")
    decoded = re.sub(r"\\([0-7]{3})", lambda match: chr(int(match[1], 8)), value)
    if "\0" in decoded:
        raise ValueError("malformed mountinfo field")
    return decoded


def parse_mountinfo(text: str) -> tuple[MountEntry, ...]:
    entries: list[MountEntry] = []
    for line in text.splitlines():
        if not line.strip():
            continue
        parts = line.split(" - ")
        if len(parts) != 2:
            raise ValueError("malformed mountinfo separator")
        left, right = parts[0].split(), parts[1].split()
        if (
            len(left) < 6
            or len(right) != 3
            or re.fullmatch(r"[0-9]+", left[0]) is None
            or re.fullmatch(r"[0-9]+", left[1]) is None
            or re.fullmatch(r"[0-9]+:[0-9]+", left[2]) is None
        ):
            raise ValueError("malformed mountinfo fields")
        root, mount = _unescape_mount(left[3]), _unescape_mount(left[4])
        if not root.startswith("/") or not mount.startswith("/"):
            raise ValueError("malformed mountinfo path")
        entries.append(MountEntry(mount, right[0], _unescape_mount(right[1])))
    return tuple(entries)


def host_share_mounts(
    entries: Sequence[MountEntry], *, home: Path
) -> tuple[MountEntry, ...]:
    prefixes = ("/Users", "/Volumes", "/tmp/lima", str(home))

    def shared(entry: MountEntry) -> bool:
        mount = posixpath.normpath(entry.mount_point)
        return entry.fstype.casefold() in _SHARE_FS or any(
            mount == posixpath.normpath(prefix)
            or mount.startswith(posixpath.normpath(prefix).rstrip("/") + "/")
            for prefix in prefixes
        )

    # UNVERIFIED: /mnt/lima-cidata iso9660 holds configuration only; self-test R02.
    return tuple(entry for entry in entries if shared(entry))


def _at(value: Mapping[str, object], path: str) -> object:
    current: object = value
    for part in path.split("."):
        if not isinstance(current, Mapping) or part not in current:
            return _MISSING
        current = current[part]
    return current


def _equal(actual: object, expected: object) -> bool:
    if isinstance(expected, Mapping):
        return (
            isinstance(actual, Mapping)
            and actual.keys() == expected.keys()
            and all(_equal(actual[key], value) for key, value in expected.items())
        )
    if isinstance(expected, list):
        return (
            isinstance(actual, list)
            and len(actual) == len(expected)
            and all(_equal(a, b) for a, b in zip(actual, expected, strict=True))
        )
    return type(actual) is type(expected) and actual == expected


def _empty(value: object) -> bool:
    # Absent is deliberately empty across Docker versions; R12 records the shape.
    return (
        value is _MISSING
        or value is None
        or value is False
        or (type(value) is str and value == "")
        or (isinstance(value, (list, Mapping)) and not value)
    )


def _ulimits_match(value: object) -> bool:
    expected = {"nofile": (64, 64), "fsize": (1_048_576, 1_048_576), "core": (0, 0)}
    if not isinstance(value, list) or len(value) != len(expected):
        return False
    seen: set[str] = set()
    for item in value:
        if not isinstance(item, Mapping):
            return False
        name = item.get("Name")
        if not isinstance(name, str) or name not in expected or name in seen:
            return False
        soft, hard = expected[name]
        if not _equal(item.get("Soft"), soft) or not _equal(item.get("Hard"), hard):
            return False
        seen.add(name)
    return True


def compare_container_config(
    inspect: Mapping[str, object],
    *,
    run_id: str,
    pin: ImagePin,
    report: PreflightReport,
) -> tuple[str, ...]:
    labels = {
        **report.image_labels,
        HARNESS_LABEL[0]: HARNESS_LABEL[1],
        "mb.run": run_id,
    }
    required: dict[str, object] = {
        "Image": pin.image_id,
        "Config.User": "65534:65534",
        "Config.Tty": False,
        "Config.OpenStdin": True,
        "Config.Cmd": [CONTAINER_PYTHON, "-I", "-B", "-c", BOOTSTRAP_SOURCE],
        # Docker 29.10.2 omits this empty image field (results/image-inspect.json).
        # Container omission is still UNVERIFIED; real self-test R12 confirms it.
        "Config.Entrypoint": None,
        "Config.WorkingDir": "/tmp",
        "Config.Env": list(report.image_env),
        "Config.Labels": labels,
        # UNVERIFIED: Docker --no-healthcheck inspection spelling; real self-test.
        "Config.Healthcheck.Test": ["NONE"],
        "HostConfig.NetworkMode": "none",
        "HostConfig.ReadonlyRootfs": True,
        "HostConfig.Tmpfs": {"/tmp": "rw,nosuid,nodev,noexec,size=64m"},
        "HostConfig.CapDrop": ["ALL"],
        # UNVERIFIED: Docker's normalized security-option spelling; real self-test.
        "HostConfig.SecurityOpt": ["no-new-privileges"],
        "HostConfig.CgroupnsMode": "private",
        "HostConfig.IpcMode": "none",
        "HostConfig.PidsLimit": 64,
        "HostConfig.NanoCpus": 1_000_000_000,
        "HostConfig.Memory": 268_435_456,
        "HostConfig.MemorySwap": 268_435_456,
        "HostConfig.Init": True,
        # UNVERIFIED: Docker's --restart=no inspection spelling; real self-test.
        "HostConfig.RestartPolicy.Name": "no",
        "HostConfig.LogConfig.Type": "none",
        "HostConfig.Privileged": False,
        "HostConfig.PublishAllPorts": False,
    }
    mismatches = [
        path
        for path, value in required.items()
        if not (
            _equal(_at(inspect, path), value)
            or (path == "Config.Entrypoint" and _at(inspect, path) is _MISSING)
        )
    ]
    for path in (
        "Mounts",
        "Config.Volumes",
        "Config.ExposedPorts",
        "HostConfig.Binds",
        "HostConfig.Mounts",
        "HostConfig.PortBindings",
        "HostConfig.Devices",
        "HostConfig.DeviceCgroupRules",
        "HostConfig.CapAdd",
        "HostConfig.VolumesFrom",
        "HostConfig.Links",
        "HostConfig.ExtraHosts",
        "HostConfig.Sysctls",
        "HostConfig.PidMode",
        "HostConfig.UTSMode",
        "HostConfig.UsernsMode",
        "HostConfig.OomKillDisable",
    ):
        if not _empty(_at(inspect, path)):
            mismatches.append(path)
    if not _ulimits_match(_at(inspect, "HostConfig.Ulimits")):
        mismatches.append("HostConfig.Ulimits")
    networks = _at(inspect, "NetworkSettings.Networks")
    if not isinstance(networks, Mapping) or not set(networks) <= {"none"}:
        mismatches.append("NetworkSettings.Networks")
    return tuple(sorted(mismatches))


def _object(data: bytes | str) -> dict[str, JSONValue]:
    parsed = loads_strict(data)
    assert isinstance(parsed, dict)  # loads_strict enforces an object at the root.
    return parsed


def _single_inspection(data: bytes) -> dict[str, JSONValue]:
    # The shared strict loader deliberately accepts objects only. Wrapping the
    # complete bytes preserves its duplicate-key/trailing-data/Unicode checks.
    parsed = _object(b'{"items":' + data + b"}").get("items")
    if (
        not isinstance(parsed, list)
        or len(parsed) != 1
        or not isinstance(parsed[0], dict)
    ):
        raise ValueError("inspection must contain exactly one object")
    return parsed[0]


def _ok(outcome: CliOutcome) -> bool:
    return (
        outcome.returncode == 0
        and not outcome.timed_out
        and not outcome.stdout.truncated
    )


def _seccomp_enabled(value: object) -> bool:
    if not isinstance(value, list):
        return False
    enabled = False
    for option in value:
        if not isinstance(option, str):
            return False
        fields: dict[str, str] = {}
        for part in option.split(","):
            key, separator, setting = part.partition("=")
            if not separator or not key or not setting or key in fields:
                return False
            fields[key] = setting
        if fields.get("name") == "seccomp":
            if fields.get("profile") == "unconfined":
                return False
            enabled = True
    return enabled


def _refuse(reason: RefusalReason, detail: str) -> NoReturn:
    raise SandboxRefusedError(reason, detail) from None


class SandboxSession:
    """Own an isolated Docker configuration and all attempted container cleanup.

    Sessions are sequential, not thread-safe. No host default CLI/configuration
    is inferred. Explicitly closing a session performs no additional CLI calls.
    """

    def __init__(
        self,
        cli: CliConfig,
        *,
        pin: ImagePin | None,
        limits: SandboxLimits = _DEFAULT_LIMITS,
    ) -> None:
        self.cli = cli
        self.pin = pin
        self.limits = limits
        self.config_dir = Path(tempfile.mkdtemp(prefix="mb-sandbox-"))
        self.config_dir.chmod(0o700)
        self._report: PreflightReport | None = None
        self._poisoned = False
        self._closed = False

    def __enter__(self) -> SandboxSession:
        self._available()
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        try:
            self.close()
        except BaseException:
            if exc is None:
                raise
            exc.add_note("sandbox session directory cleanup failed")

    def close(self) -> None:
        if not self._closed:
            self._closed = True
            self._report = None
            try:
                shutil.rmtree(self.config_dir)
            except OSError:
                raise SandboxCleanupError(
                    "sandbox session directory cleanup failed", False
                ) from None

    def _available(self) -> None:
        if self._poisoned:
            _refuse(RefusalReason.SESSION_POISONED, "sandbox session is poisoned")
        if self._closed:
            _refuse(RefusalReason.CLI_INVALID, "sandbox session is closed")

    def diagnostic(self, args: Sequence[str], *, colima: bool = False) -> CliOutcome:
        """Run only fixed read-only diagnostic shapes, never arbitrary commands."""
        self._available()
        argv = tuple(args)
        if colima:
            allowed = argv in {
                ("version",),
                colima_list_argv(),
                colima_mounts_argv(self.cli.profile),
            }
        else:
            allowed = argv in {("version", "--format", "{{json .}}"), info_argv()}
            if len(argv) == 4 and argv[:3] == ("inspect", "--type", "container"):
                allowed = re.fullmatch(r"mb-[0-9a-f]{32}", argv[3]) is not None
            if len(argv) == 6 and argv[:5] == (
                "ps",
                "-a",
                "-q",
                "--no-trunc",
                "--filter",
            ):
                allowed = (
                    argv[5] == "label=" + _HARNESS_FILTER
                    or re.fullmatch(
                        r"label=mb.run=[0-9a-f]{32}|name=\^mb-[0-9a-f]{32}\$", argv[5]
                    )
                    is not None
                )
            if self.pin is not None and argv == image_inspect_argv(self.pin.image_id):
                allowed = True
        if not allowed:
            raise ValueError("diagnostic command is not allowlisted")
        return self._call(argv, colima=colima)

    def create_container(self, args: Sequence[str]) -> CliOutcome:
        """Create only a recoverable policy container; never start one.

        The sole deviations accepted are omission of read-only and an additional
        diagnostic label. The negative argv builder remains in the self-test.
        """
        self._available()
        argv = tuple(args)
        if self.pin is None or len(argv) < 7 or argv[:2] != ("create", "--name"):
            raise ValueError("only labelled policy creation is allowed")
        name = argv[2]
        if re.fullmatch(r"mb-[0-9a-f]{32}", name) is None:
            raise ValueError("invalid policy container name")
        normalized = list(argv)
        if "mb.selftest=negative" in normalized:
            index = normalized.index("mb.selftest=negative")
            if index == 0 or normalized[index - 1] != "--label":
                raise ValueError("invalid diagnostic label")
            del normalized[index - 1 : index + 1]
        expected = create_argv(name[3:], self.pin)
        if "--read-only" not in normalized:
            normalized.insert(expected.index("--read-only"), "--read-only")
        if tuple(normalized) != expected:
            raise ValueError("only labelled policy creation is allowed")
        return self._call(argv)

    def remove_container(self, run_id: str) -> None:
        """Remove an owned policy container, verifying absence or poisoning."""
        self._available()
        self._remove_verify(container_name(run_id), run_id)

    def _call(
        self,
        args: Sequence[str],
        *,
        colima: bool = False,
        deadline: float | None = None,
        stdin: bytes = b"",
        attached: bool = False,
        on_deadline: Callable[[], None] | None = None,
    ) -> CliOutcome:
        timeout = self.limits.run_timeout_s if attached else self.limits.cli_timeout_s
        if deadline is not None:
            remaining = deadline - monotonic()
            if remaining <= 0:
                _refuse(RefusalReason.PREFLIGHT_TIMEOUT, "preflight deadline exhausted")
            timeout = min(timeout, remaining)
        outcome = invoke_cli(
            self.cli.colima_command if colima else self.cli.docker_command,
            args,
            env=self.cli.colima_env()
            if colima
            else self.cli.docker_env(self.config_dir),
            stdin=stdin,
            timeout_s=timeout,
            grace_s=self.limits.termination_grace_s,
            stdout_cap=self.limits.stdout_cap_bytes if attached else _METADATA_CAP,
            stderr_cap=self.limits.stderr_cap_bytes,
            cwd=self.config_dir,
            on_deadline=on_deadline,
        )
        if deadline is not None and (outcome.timed_out or monotonic() >= deadline):
            _refuse(RefusalReason.PREFLIGHT_TIMEOUT, "preflight deadline exhausted")
        return outcome

    def _ps(self, label: str, *, deadline: float | None = None) -> tuple[str, ...]:
        outcome = self._call(ps_label_argv(label), deadline=deadline)
        if not _ok(outcome):
            _refuse(RefusalReason.DOCKER_ERROR, "container listing failed")
        try:
            ids = tuple(outcome.stdout.data.decode("ascii").split())
        except UnicodeError:
            _refuse(RefusalReason.DOCKER_ERROR, "container listing invalid")
        return ids

    def preflight(self) -> PreflightReport:
        if self.pin is None:
            _refuse(RefusalReason.IMAGE_PIN_UNSET, "sandbox image pin is unset")
        self._available()
        self._report = None
        deadline = monotonic() + self.limits.preflight_timeout_s
        try:
            valid_cli = (
                Path(self.cli.docker_command[0]).is_file()
                and Path(self.cli.colima_command[0]).is_file()
                and self.config_dir.is_dir()
                and not any(self.config_dir.iterdir())
            )
        except OSError:
            valid_cli = False
        if not valid_cli:
            _refuse(RefusalReason.CLI_INVALID, "sandbox CLI configuration is invalid")

        listed = self._call(colima_list_argv(), colima=True, deadline=deadline)
        if not _ok(listed):
            _refuse(RefusalReason.PROFILE_MISSING, "Colima profile listing failed")
        try:
            # UNVERIFIED: Colima NDJSON and name/status/arch/runtime field names.
            profiles = [
                _object(line)
                for line in listed.stdout.data.splitlines()
                if line.strip()
            ]
        except RecordError, ValueError:
            _refuse(RefusalReason.PROFILE_MISSING, "Colima profile listing invalid")
        matching = [
            profile for profile in profiles if profile.get("name") == self.cli.profile
        ]
        if len(matching) != 1:
            _refuse(
                RefusalReason.PROFILE_MISSING, "Colima profile missing or ambiguous"
            )
        profile = matching[0]
        if profile.get("status") != "Running":
            _refuse(RefusalReason.PROFILE_NOT_RUNNING, "Colima profile is not running")
        if profile.get("arch") != "aarch64":
            _refuse(RefusalReason.WRONG_ARCH, "Colima architecture mismatch")
        if profile.get("runtime") != "docker":
            _refuse(RefusalReason.PROFILE_MISSING, "Colima runtime mismatch")

        try:
            socket_stat = os.lstat(self.cli.socket_path)
            socket_valid = (
                stat.S_ISSOCK(socket_stat.st_mode) and socket_stat.st_uid == os.getuid()
            )
        except OSError:
            socket_valid = False
        if not socket_valid:
            _refuse(RefusalReason.SOCKET_INVALID, "Colima socket is invalid")

        mounts = self._call(
            colima_mounts_argv(self.cli.profile), colima=True, deadline=deadline
        )
        if not _ok(mounts):
            _refuse(
                RefusalReason.VM_MOUNTS_UNVERIFIED, "VM mounts could not be verified"
            )
        try:
            entries = parse_mountinfo(mounts.stdout.data.decode("utf-8", "strict"))
        except ValueError, UnicodeError:
            _refuse(RefusalReason.VM_MOUNTS_UNVERIFIED, "VM mountinfo is invalid")
        if not any(entry.mount_point == "/" for entry in entries):
            _refuse(RefusalReason.VM_MOUNTS_UNVERIFIED, "VM root mount is unverified")
        if host_share_mounts(entries, home=self.cli.home):
            _refuse(RefusalReason.VM_MOUNTS_PRESENT, "VM host shares are present")

        info_outcome = self._call(info_argv(), deadline=deadline)
        if not _ok(info_outcome):
            _refuse(RefusalReason.DOCKER_UNAVAILABLE, "Docker server unavailable")
        try:
            info = _object(info_outcome.stdout.data)
        except RecordError:
            _refuse(
                RefusalReason.DOCKER_UNAVAILABLE, "Docker server information invalid"
            )
        if info.get("OSType") != "linux" or info.get("Architecture") != "aarch64":
            _refuse(RefusalReason.WRONG_ARCH, "Docker server platform mismatch")
        if not _seccomp_enabled(info.get("SecurityOptions")):
            _refuse(RefusalReason.DOCKER_UNAVAILABLE, "Docker seccomp unavailable")
        version = info.get("ServerVersion")
        if not isinstance(version, str) or not version:
            _refuse(
                RefusalReason.DOCKER_UNAVAILABLE, "Docker server version unavailable"
            )

        image_outcome = self._call(
            image_inspect_argv(self.pin.image_id), deadline=deadline
        )
        if not _ok(image_outcome):
            _refuse(RefusalReason.IMAGE_MISSING, "sandbox image unavailable locally")
        try:
            image = _single_inspection(image_outcome.stdout.data)
        except RecordError, ValueError:
            _refuse(RefusalReason.IMAGE_MISMATCH, "sandbox image inspection invalid")
        config = image.get("Config")
        digests = image.get("RepoDigests")
        if image.get("Id") != self.pin.image_id:
            _refuse(RefusalReason.IMAGE_MISMATCH, "image id mismatch")
        if image.get("Os") != "linux" or image.get("Architecture") != "arm64":
            _refuse(RefusalReason.IMAGE_MISMATCH, "image platform mismatch")
        if not isinstance(config, dict):
            _refuse(RefusalReason.IMAGE_MISMATCH, "image config missing")
        # Docker 29.10.2's real image inspection omits empty Entrypoint and
        # Labels fields; see results/image-inspect.json. Only absent/null
        # Entrypoint is safe here, not [] or any other non-null value.
        if config.get("Entrypoint") is not None:
            _refuse(RefusalReason.IMAGE_MISMATCH, "image entrypoint set")
        if not isinstance(digests, (list, type(None))) or (
            isinstance(digests, list)
            and bool(digests)
            and self.pin.repo_digest not in digests
        ):
            _refuse(RefusalReason.IMAGE_MISMATCH, "image repo digest mismatch")
        image_env = config.get("Env")
        image_labels = config.get("Labels")
        if image_env is None:
            image_env = []
        if image_labels is None:
            image_labels = {}
        if (
            not isinstance(image_env, list)
            or any(not isinstance(v, str) for v in image_env)
            or not isinstance(image_labels, dict)
            or any(not isinstance(v, str) for v in image_labels.values())
        ):
            _refuse(RefusalReason.IMAGE_MISMATCH, "sandbox image metadata invalid")
        if self._ps(_HARNESS_FILTER, deadline=deadline):
            _refuse(
                RefusalReason.LEFTOVER_CONTAINER, "leftover harness containers present"
            )
        report = PreflightReport(
            _timestamp(),
            MappingProxyType(profile.copy()),
            version,
            self.pin.image_id,
            bool(digests),
            tuple(cast(list[str], image_env)),
            MappingProxyType(cast(dict[str, str], image_labels).copy()),
            hashlib.sha256(mounts.stdout.data).hexdigest(),
        )
        self._report = report
        return report

    def _poison(self) -> NoReturn:
        self._poisoned = True
        self._report = None
        stopped = False
        with suppress(Exception):
            stopped = _ok(self._call(colima_stop_argv(self.cli.profile), colima=True))
        raise SandboxCleanupError(
            "container cleanup could not be verified", stopped
        ) from None

    def recover(self) -> tuple[str, ...]:
        self._available()
        ids = self._ps(_HARNESS_FILTER)
        # Only recovery uses listing output as CLI arguments. Docker's
        # --no-trunc IDs are 64 hex digits, never flags or names supplied by code.
        if any(re.fullmatch(r"[0-9a-f]{64}", item) is None for item in ids):
            _refuse(RefusalReason.DOCKER_ERROR, "container listing invalid")
        if ids:
            try:
                self._call(rm_argv(*ids))
                remaining = self._ps(_HARNESS_FILTER)
            except Exception:
                self._poison()
            if remaining:
                self._poison()
        return ids

    def _remove_verify(self, name: str, run_id: str) -> None:
        pending_error: BaseException | None = None
        for _attempt in range(2):
            try:
                self._call(rm_argv(name))
            except BaseException as error:
                # Still verify/retry after an interrupted rm. Ordinary rm errors
                # are resolved by a successful absence check, not its exit code.
                if not isinstance(error, Exception) and pending_error is None:
                    pending_error = error
            try:
                remaining = self._ps(f"mb.run={run_id}")
                # UNVERIFIED: anchored Docker name-filter absence detection; R13.
                named = self._call(ps_name_argv(name))
                absent_by_name = _ok(named) and not named.stdout.data.strip()
            except BaseException as error:
                if not isinstance(error, Exception) and pending_error is None:
                    pending_error = error
                continue
            if not remaining and absent_by_name:
                if pending_error is not None:
                    raise pending_error
                return
        try:
            self._poison()
        except BaseException:
            if pending_error is None:
                raise
            pending_error.add_note("container cleanup could not be verified")
            raise pending_error from None

    def _post_state(self, name: str) -> tuple[str, int, bool] | None:
        outcome = self._call(inspect_argv(name))
        if not _ok(outcome):
            return None
        try:
            inspected = _single_inspection(outcome.stdout.data)
        except RecordError, ValueError:
            return None
        state = inspected.get("State")
        if not isinstance(state, dict):
            return None
        status, exit_code, oom = (
            state.get("Status"),
            state.get("ExitCode"),
            state.get("OOMKilled"),
        )
        if (
            not isinstance(status, str)
            or status not in ("created", "running", "exited")
            or type(exit_code) is not int
            or type(oom) is not bool
        ):
            return None
        return status, exit_code, oom

    def run(self, envelope: SandboxEnvelope) -> SandboxRunResult:
        self._available()
        framed = encode_envelope(envelope, cap=self.limits.envelope_cap_bytes)
        digest = hashlib.sha256(framed).hexdigest()
        report = self.preflight()
        assert self.pin is not None
        if self._ps(_HARNESS_FILTER):
            _refuse(
                RefusalReason.LEFTOVER_CONTAINER, "leftover harness containers present"
            )
        name = container_name(envelope.run_id)
        pending_error: BaseException | None = None
        start_attempted = False
        post: tuple[str, int, bool] | None = None
        outcome: CliOutcome | None = None
        started, started_at = monotonic(), _timestamp()
        try:
            created = self._call(create_argv(envelope.run_id, self.pin))
            if not _ok(created):
                _refuse(RefusalReason.DOCKER_ERROR, "container creation failed")
            inspected = self._call(inspect_argv(name))
            try:
                if not _ok(inspected):
                    raise ValueError("container inspection failed")
                config = _single_inspection(inspected.stdout.data)
            except RecordError, ValueError:
                _refuse(RefusalReason.CONFIG_MISMATCH, "container inspection invalid")
            mismatches = compare_container_config(
                config, run_id=envelope.run_id, pin=self.pin, report=report
            )
            if mismatches:
                reason = (
                    RefusalReason.NETWORK_NOT_NONE
                    if {
                        "HostConfig.NetworkMode",
                        "NetworkSettings.Networks",
                    }.intersection(mismatches)
                    else RefusalReason.CONFIG_MISMATCH
                )
                _refuse(reason, ", ".join(mismatches))

            def kill() -> None:
                self._call(kill_argv(name))

            start_attempted = True
            outcome = self._call(
                start_argv(name), stdin=framed, attached=True, on_deadline=kill
            )
        except BaseException as error:
            pending_error = error
            raise
        finally:
            primary_error = pending_error
            try:
                if start_attempted:
                    post = self._post_state(name)
                    if post is not None and post[0] == "running":
                        self._call(kill_argv(name))
            except BaseException as cleanup_error:
                if primary_error is None:
                    primary_error = cleanup_error
                else:
                    primary_error.add_note("sandbox post-run inspection failed")
            try:
                self._remove_verify(name, envelope.run_id)
            except BaseException as cleanup_error:
                if isinstance(primary_error, Exception) and isinstance(
                    cleanup_error, SandboxCleanupError
                ):
                    raise cleanup_error from primary_error
                if primary_error is None:
                    primary_error = cleanup_error
                else:
                    primary_error.add_note(
                        cleanup_error.detail
                        if isinstance(cleanup_error, SandboxCleanupError)
                        else "sandbox container cleanup failed"
                    )
            if primary_error is not None and primary_error is not pending_error:
                raise primary_error
        assert outcome is not None
        parsed: JSONValue | None = None
        if outcome.timed_out:
            reason_unexecuted = UnexecutedReason.TIMEOUT
        elif post is None or post[0] == "created":
            reason_unexecuted = UnexecutedReason.START_FAILED
        elif post[0] == "running":
            reason_unexecuted = UnexecutedReason.CLIENT_DETACHED
        elif post[2]:
            reason_unexecuted = UnexecutedReason.OOM_KILLED
        elif outcome.returncode is None or outcome.returncode != post[1]:
            reason_unexecuted = UnexecutedReason.CLIENT_FAILED
        elif post[1] != 0:
            reason_unexecuted = UnexecutedReason.NONZERO_EXIT
        elif outcome.stdout.truncated:
            reason_unexecuted = UnexecutedReason.STDOUT_TRUNCATED
        elif not outcome.stdout.data:
            reason_unexecuted = UnexecutedReason.NO_RESULT
        else:
            try:
                parsed = _object(outcome.stdout.data)
            except RecordError:
                reason_unexecuted = UnexecutedReason.RESULT_UNPARSEABLE
            else:
                reason_unexecuted = None
        return SandboxRunResult(
            envelope.run_id,
            name,
            self.pin.image_id,
            RunStatus.COMPLETED if reason_unexecuted is None else RunStatus.UNEXECUTED,
            reason_unexecuted,
            None if post is None else post[1],
            None if post is None else post[2],
            outcome.timed_out,
            outcome.stdout,
            outcome.stderr,
            parsed if reason_unexecuted is None else None,
            monotonic() - started,
            started_at,
            digest,
        )
