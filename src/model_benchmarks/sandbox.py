"""Pure policy values for the restricted Docker sandbox.

This module has no process, container, network, or filesystem side effects.
It builds Docker and Colima argument vectors and encodes candidate input for a
later controller; it never invokes those commands or executes candidate code.
"""

import math
import re
import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import NoReturn

from model_benchmarks.errors import HarnessError, RecordError
from model_benchmarks.jsonio import (
    JSONValue,
    dumps_canonical,
    has_credential_value_pattern,
)


class RefusalReason(StrEnum):
    IMAGE_PIN_UNSET = "image_pin_unset"
    CLI_INVALID = "cli_invalid"
    PROFILE_MISSING = "profile_missing"
    PROFILE_NOT_RUNNING = "profile_not_running"
    WRONG_ARCH = "wrong_arch"
    SOCKET_INVALID = "socket_invalid"
    VM_MOUNTS_PRESENT = "vm_mounts_present"
    VM_MOUNTS_UNVERIFIED = "vm_mounts_unverified"
    DOCKER_UNAVAILABLE = "docker_unavailable"
    IMAGE_MISSING = "image_missing"
    IMAGE_MISMATCH = "image_mismatch"
    LEFTOVER_CONTAINER = "leftover_container"
    NETWORK_NOT_NONE = "network_not_none"
    CONFIG_MISMATCH = "config_mismatch"
    ENVELOPE_INVALID = "envelope_invalid"
    PREFLIGHT_TIMEOUT = "preflight_timeout"
    SESSION_POISONED = "session_poisoned"
    DOCKER_ERROR = "docker_error"


class RunStatus(StrEnum):
    COMPLETED = "completed"
    UNEXECUTED = "unexecuted"


class UnexecutedReason(StrEnum):
    TIMEOUT = "timeout"
    OOM_KILLED = "oom_killed"
    START_FAILED = "start_failed"
    CLIENT_DETACHED = "client_detached"
    NONZERO_EXIT = "nonzero_exit"
    STDOUT_TRUNCATED = "stdout_truncated"
    NO_RESULT = "no_result"
    RESULT_UNPARSEABLE = "result_unparseable"


# Placeholder until the user supplies a value from `docker image inspect`
# after pulling python:3.14.7-slim for linux/arm64.  While either value is
# None, preflight must refuse with IMAGE_PIN_UNSET.
IMAGE_ID: str | None = None
# Placeholder until the user supplies a value from `docker image inspect`
# after pulling python:3.14.7-slim for linux/arm64.  While either value is
# None, preflight must refuse with IMAGE_PIN_UNSET.
IMAGE_REPO_DIGEST: str | None = None

HARNESS_LABEL: tuple[str, str] = ("mb.harness", "model-benchmarks")
PROFILE = "mb-sandbox"

# UNVERIFIED: the exact interpreter path is checked by real self-test R01.
CONTAINER_PYTHON = "/usr/local/bin/python3"

# This source is passed only as an argv element to the container.  It is never
# executed by the host harness or by this module's tests.
BOOTSTRAP_SOURCE = (
    "import sys,json\n"
    "b=sys.stdin.buffer\n"
    "n=int(b.readline(16))\n"
    "d=b.read(n)\n"
    "if len(d)!=n: sys.exit(3)\n"
    "e=json.loads(d)\n"
    "exe"
    "c(compile(e['program'],'<mb-program>','exec'),"
    "{'__name__':'__mb_program__','MB_PAYLOAD':e['payload'],"
    "'MB_RUN_ID':e['run_id']})"
)

# Container confinement policy is deliberately not configurable through any
# public API.  Flag values follow the policy list element-for-element.
CONTAINER_POLICY_ARGS: tuple[str, ...] = (
    "--interactive",
    "--platform=linux/arm64",
    "--pull=never",
    "--network",
    "none",
    "--read-only",
    "--tmpfs",
    "/tmp:rw,nosuid,nodev,noexec,size=64m",
    "--user",
    "65534:65534",
    "--cap-drop",
    "ALL",
    "--security-opt",
    "no-new-privileges",
    "--cgroupns=private",
    "--ipc",
    "none",
    "--pids-limit",
    "64",
    "--cpus",
    "1",
    "--memory",
    "256m",
    "--memory-swap",
    "256m",
    "--ulimit",
    "nofile=64:64",
    "--ulimit",
    "fsize=1048576:1048576",
    "--ulimit",
    "core=0:0",
    "--init",
    "--no-healthcheck",
    "--restart=no",
    "--log-driver=none",
    "--workdir",
    "/tmp",
)

FORBIDDEN_PAYLOAD_KEYS = frozenset(
    {
        "expected",
        "expected_result",
        "expected_results",
        "rounded_hex",
        "reference_decimal",
        "tolerance",
        "tolerance_ulps",
        "reference",
    }
)

_RUN_ID_RE = re.compile(r"^[0-9a-f]{32}$")
_IMAGE_ID_RE = re.compile(r"^sha256:[0-9a-f]{64}$")
_REPO_DIGEST_RE = re.compile(r"^python@sha256:[0-9a-f]{64}$")
_PROFILE_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,62}$")


class SandboxRefusedError(HarnessError):
    """Refusal before anything was started.

    ``detail`` is a short category description.  It must never contain
    environment values, envelope content, or stdout bytes.
    """

    def __init__(self, reason: RefusalReason, detail: str) -> None:
        self.reason = reason
        self.detail = detail
        super().__init__(detail)


class SandboxCleanupError(HarnessError):
    """Cleanup failed after sandbox activity was attempted.

    ``detail`` is a short category description.  It must never contain
    environment values, envelope content, or stdout bytes.
    """

    def __init__(self, detail: str, vm_stopped: bool) -> None:
        self.detail = detail
        self.vm_stopped = vm_stopped
        super().__init__(detail)


def _is_valid_run_id(run_id: object) -> bool:
    return type(run_id) is str and _RUN_ID_RE.fullmatch(run_id) is not None


@dataclass(frozen=True, slots=True)
class SandboxLimits:
    run_timeout_s: float = 20.0
    termination_grace_s: float = 5.0
    preflight_timeout_s: float = 30.0
    cli_timeout_s: float = 10.0
    stdout_cap_bytes: int = 1_048_576
    stderr_cap_bytes: int = 262_144
    envelope_cap_bytes: int = 1_048_576

    def __post_init__(self) -> None:
        for name in (
            "run_timeout_s",
            "termination_grace_s",
            "preflight_timeout_s",
            "cli_timeout_s",
        ):
            value = getattr(self, name)
            if type(value) is int:
                valid = value > 0
            elif type(value) is float:
                valid = math.isfinite(value) and value > 0
            else:
                valid = False
            if not valid:
                raise ValueError(f"{name} must be a finite positive number")

        for name in (
            "stdout_cap_bytes",
            "stderr_cap_bytes",
            "envelope_cap_bytes",
        ):
            value = getattr(self, name)
            if type(value) is not int or value <= 0:
                raise ValueError(f"{name} must be a positive integer")


@dataclass(frozen=True, slots=True)
class CliConfig:
    docker_command: tuple[str, ...]
    colima_command: tuple[str, ...]
    home: Path
    path_env: str = "/opt/homebrew/bin:/usr/bin:/bin:/usr/sbin:/sbin"
    profile: str = PROFILE

    def __post_init__(self) -> None:
        self._validate_command(self.docker_command, "docker_command")
        self._validate_command(self.colima_command, "colima_command")
        if not isinstance(self.home, Path) or not self.home.is_absolute():
            raise ValueError("home must be an absolute Path")
        if type(self.path_env) is not str or not self.path_env:
            raise ValueError("path_env must be a non-empty string")
        if type(self.profile) is not str or _PROFILE_RE.fullmatch(self.profile) is None:
            raise ValueError("profile is not a valid Colima profile name")

    @staticmethod
    def _validate_command(command: object, name: str) -> None:
        if type(command) is not tuple or not command:
            raise ValueError(f"{name} must be a non-empty tuple")
        executable = command[0]
        if type(executable) is not str or not executable:
            raise ValueError(f"{name} executable must be a non-empty string")
        if any(type(part) is not str or not part for part in command[1:]):
            raise ValueError(f"{name} elements must be non-empty strings")
        if not Path(executable).is_absolute():
            raise ValueError(f"{name} executable must be an absolute path")

    @classmethod
    def default(cls) -> CliConfig:
        return cls(
            docker_command=("/opt/homebrew/bin/docker",),
            colima_command=("/opt/homebrew/bin/colima",),
            home=Path.home(),
        )

    @property
    def socket_path(self) -> Path:
        # UNVERIFIED: the socket layout is checked by real self-test R01.
        return self.home / ".colima" / self.profile / "docker.sock"

    @property
    def docker_host(self) -> str:
        return "unix://" + str(self.socket_path)

    def docker_env(self, docker_config_dir: Path) -> dict[str, str]:
        if (
            not isinstance(docker_config_dir, Path)
            or not docker_config_dir.is_absolute()
        ):
            raise ValueError("docker_config_dir must be an absolute Path")
        return {
            "PATH": self.path_env,
            "DOCKER_HOST": self.docker_host,
            "DOCKER_CONFIG": str(docker_config_dir),
        }

    def colima_env(self) -> dict[str, str]:
        return {"PATH": self.path_env, "HOME": str(self.home)}


@dataclass(frozen=True, slots=True)
class ImagePin:
    image_id: str
    repo_digest: str

    def __post_init__(self) -> None:
        if (
            type(self.image_id) is not str
            or _IMAGE_ID_RE.fullmatch(self.image_id) is None
        ):
            raise ValueError("image_id must be a sha256 image ID")
        if (
            type(self.repo_digest) is not str
            or _REPO_DIGEST_RE.fullmatch(self.repo_digest) is None
        ):
            raise ValueError("repo_digest must be a pinned python repo digest")

    @classmethod
    def from_constants(cls) -> ImagePin | None:
        image_id = IMAGE_ID
        repo_digest = IMAGE_REPO_DIGEST
        if image_id is None or repo_digest is None:
            return None
        return cls(image_id=image_id, repo_digest=repo_digest)


@dataclass(frozen=True, slots=True)
class SandboxEnvelope:
    run_id: str
    program: str
    payload: JSONValue

    def __post_init__(self) -> None:
        if not _is_valid_run_id(self.run_id):
            raise ValueError("run_id must be 32 lowercase hexadecimal characters")


def new_run_id() -> str:
    return uuid.uuid4().hex


def container_name(run_id: str) -> str:
    if not _is_valid_run_id(run_id):
        raise ValueError("run_id must be 32 lowercase hexadecimal characters")
    return "mb-" + run_id


def create_argv(run_id: str, pin: ImagePin) -> tuple[str, ...]:
    name = container_name(run_id)
    return (
        "create",
        "--name",
        name,
        "--label",
        f"{HARNESS_LABEL[0]}={HARNESS_LABEL[1]}",
        "--label",
        f"mb.run={run_id}",
        *CONTAINER_POLICY_ARGS,
        pin.image_id,
        CONTAINER_PYTHON,
        "-I",
        "-B",
        "-c",
        BOOTSTRAP_SOURCE,
    )


def inspect_argv(name: str) -> tuple[str, ...]:
    return ("inspect", "--type", "container", name)


def start_argv(name: str) -> tuple[str, ...]:
    return ("start", "--attach", "--interactive", name)


def kill_argv(name: str) -> tuple[str, ...]:
    return ("kill", name)


def rm_argv(*names: str) -> tuple[str, ...]:
    if not names:
        raise ValueError("at least one container name is required")
    return ("rm", "-f", *names)


def ps_label_argv(label: str) -> tuple[str, ...]:
    return ("ps", "-a", "-q", "--no-trunc", "--filter", f"label={label}")


def info_argv() -> tuple[str, ...]:
    return ("info", "--format", "{{json .}}")


def image_inspect_argv(image_id: str) -> tuple[str, ...]:
    return ("image", "inspect", image_id)


def colima_list_argv() -> tuple[str, ...]:
    return ("list", "--json")


def colima_mounts_argv(profile: str) -> tuple[str, ...]:
    return ("ssh", "--profile", profile, "--", "cat", "/proc/self/mountinfo")


def colima_stop_argv(profile: str) -> tuple[str, ...]:
    # UNVERIFIED: stop flags are checked by real self-test R13.
    return ("stop", "--force", "--profile", profile)


def _refuse_envelope(detail: str) -> NoReturn:
    raise SandboxRefusedError(RefusalReason.ENVELOPE_INVALID, detail)


def _scan_envelope_text(program: str, payload: JSONValue) -> None:
    if has_credential_value_pattern(program):
        _refuse_envelope("program or payload contains a credential-like string")

    # Canonical serialization above has already rejected cycles and invalid
    # JSON values, so this iterative walk cannot loop on candidate input.
    pending: list[object] = [payload]
    while pending:
        current = pending.pop()
        if isinstance(current, str):
            if has_credential_value_pattern(current):
                _refuse_envelope("program or payload contains a credential-like string")
        elif isinstance(current, Mapping):
            for key, value in current.items():
                if isinstance(key, str):
                    if key.casefold() in FORBIDDEN_PAYLOAD_KEYS:
                        _refuse_envelope("payload contains a forbidden key category")
                    if has_credential_value_pattern(key):
                        _refuse_envelope(
                            "program or payload contains a credential-like string"
                        )
                pending.append(value)
        elif isinstance(current, (list, tuple)):
            pending.extend(current)


def encode_envelope(envelope: SandboxEnvelope, *, cap: int) -> bytes:
    """Serialize and frame one sandbox input envelope.

    The framing is ``len(body)`` in ASCII, a newline, then canonical JSON.
    Forbidden payload keys and the credential-value pattern check are only a
    tripwire: they cannot establish that arbitrary input is free of secrets.
    """
    body_obj: dict[str, JSONValue] = {
        "envelope_type": "mb_sandbox_input",
        "schema_version": 1,
        "run_id": envelope.run_id,
        "program": envelope.program,
        "payload": envelope.payload,
    }
    try:
        body = dumps_canonical(body_obj, max_bytes=cap)
    except RecordError:
        # Conversion failures may carry offending key/value paths.  Do not
        # propagate their text into SandboxRefusedError.detail.
        raise SandboxRefusedError(
            RefusalReason.ENVELOPE_INVALID,
            "envelope contains invalid canonical JSON values",
        ) from None

    framed = str(len(body)).encode("ascii") + b"\n" + body
    if len(framed) > cap:
        _refuse_envelope("envelope exceeds the configured byte cap")
    _scan_envelope_text(envelope.program, envelope.payload)
    return framed
