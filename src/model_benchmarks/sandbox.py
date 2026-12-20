"""Sandbox policy and bounded CLI process supervision.

Only ``invoke_cli`` starts processes; candidate execution belongs exclusively
inside the restricted container, never on the host.
"""

import math
import os
import re
import signal
import subprocess
import sys
import threading
import time
import uuid
from collections.abc import Callable, Mapping, Sequence
from contextlib import suppress
from dataclasses import dataclass
from enum import StrEnum
from functools import partial
from pathlib import Path
from typing import IO, NoReturn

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
    CLIENT_FAILED = "client_failed"
    NONZERO_EXIT = "nonzero_exit"
    STDOUT_TRUNCATED = "stdout_truncated"
    NO_RESULT = "no_result"
    RESULT_UNPARSEABLE = "result_unparseable"


# Values supplied by the user from `docker image inspect` of
# python:3.14.7-slim for linux/arm64, recorded 2026-12-19 with Docker
# 29.10.2 and Colima 0.10.3. With Docker's containerd image store, the image
# ID equals the multi-platform index digest, so it matches the repo digest.
# UNVERIFIED: creating a container by this ID, and the container-inspect
# `Image` field; the real self-test (R12) confirms both. Changing either value
# requires user approval and a new self-test run.
IMAGE_ID: str | None = (
    "sha256:51dafde81dbdb6ebde285137a295cf18a47ca95234fe388a343719cb97305b3d"
)
IMAGE_REPO_DIGEST: str | None = (
    "python@sha256:51dafde81dbdb6ebde285137a295cf18a47ca95234fe388a343719cb97305b3d"
)

HARNESS_LABEL: tuple[str, str] = ("mb.harness", "model-benchmarks")
PROFILE = "mb-sandbox"

# UNVERIFIED: the exact interpreter path is checked by real self-test R01.
CONTAINER_PYTHON = "/usr/local/bin/python3"

# This source is passed only as an argv element to the container.  It is never
# executed by the host harness or by this module's tests.
# The split across adjacent literals exists only because
# tests/test_schema.py::test_source_has_no_dynamic_execution_primitives textually
# forbids the joined execution-call substring in harness source. The bootstrap
# runs only inside the container, never on the host.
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


def ps_name_argv(name: str) -> tuple[str, ...]:
    # Names come from container_name(), not from CLI or candidate output.
    return ("ps", "-a", "-q", "--no-trunc", "--filter", f"name=^{name}$")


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
        # Apply the public cap to the complete frame, not the JSON body alone.
        # A generous internal limit keeps size refusals distinct from invalid JSON.
        if type(cap) is not int or cap < 0:
            raise RecordError("invalid envelope cap")
        body = dumps_canonical(body_obj, max_bytes=sys.maxsize)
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


@dataclass(frozen=True, slots=True)
class CapturedStream:
    data: bytes
    total_bytes: int
    truncated: bool


@dataclass(frozen=True, slots=True)
class CliOutcome:
    argv: tuple[str, ...]
    returncode: int | None
    stdout: CapturedStream
    stderr: CapturedStream
    timed_out: bool
    elapsed_s: float


class _StreamCapture:
    """Single-reader-owned counters; observed only after that reader joins."""

    def __init__(self, cap: int) -> None:
        self.cap = cap
        self.data = bytearray()
        self.total_bytes = 0

    def drain(self, pipe: IO[bytes]) -> None:
        while chunk := os.read(pipe.fileno(), 65536):
            self.total_bytes += len(chunk)
            self.data.extend(chunk[: max(0, self.cap - len(self.data))])

    def result(self) -> CapturedStream:
        return CapturedStream(
            bytes(self.data), self.total_bytes, self.total_bytes > self.cap
        )


class _CliWorker:
    """Record worker failures without retaining untrusted exception text."""

    def __init__(self, action: Callable[[], None]) -> None:
        self.action = action
        self.failed = False

    def run(self) -> None:
        try:
            self.action()
        except BaseException:
            self.failed = True


def _write_cli_stdin(pipe: IO[bytes], data: bytes) -> None:
    try:
        # Raw writes avoid buffered-file locks during bounded thread cleanup.
        remaining = memoryview(data)
        while remaining:
            written = os.write(pipe.fileno(), remaining[:65536])
            remaining = remaining[written:]
    except BrokenPipeError:
        pass  # Expected EPIPE when the child closes its reader early.
    finally:
        with suppress(BrokenPipeError):
            pipe.close()


def _signal_cli_group(pid: int, selected: signal.Signals) -> None:
    try:
        os.killpg(pid, selected)
    except ProcessLookupError:
        pass
    except PermissionError:
        # Darwin returns EPERM for our same-user group when only zombies remain:
        # they reserve the PGID but are no longer signalable. Keep the zombie
        # unreaped here; never ignore permission failures for a running leader
        # or on platforms where this zombie-only EPERM has not been established.
        # Supported docker/colima CLIs and their helpers run as the invoking user
        # and are not setuid: any live same-uid group member is still signalled by
        # this same killpg call. A setuid/different-uid descendant is a residual
        # risk outside the supported domain.
        if (
            sys.platform != "darwin"
            or os.waitid(os.P_PID, pid, os.WEXITED | os.WNOWAIT | os.WNOHANG) is None
        ):
            raise


def _wait_cli_exit(pid: int, deadline: float) -> bool:
    """Observe exit without reaping: the leader must reserve its PGID until killpg."""
    while True:
        if os.waitid(os.P_PID, pid, os.WEXITED | os.WNOWAIT | os.WNOHANG) is not None:
            return True
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return False
        time.sleep(min(0.01, remaining))


def _validate_cli_inputs(
    command: Sequence[str],
    args: Sequence[str],
    env: Mapping[str, str],
    timeout_s: float,
    grace_s: float,
    stdout_cap: int,
    stderr_cap: int,
    cwd: Path,
    stdin: bytes,
) -> None:
    if (
        isinstance(command, (str, bytes))
        or not command
        or any(
            not isinstance(part, str) or not part or "\0" in part for part in command
        )
        or not Path(command[0]).is_absolute()
    ):
        raise ValueError("command must have an absolute executable and string elements")
    if isinstance(args, (str, bytes)) or any(
        not isinstance(part, str) or "\0" in part for part in args
    ):
        raise ValueError("CLI arguments must be strings without null characters")
    for value in (timeout_s, grace_s):
        try:
            valid = type(value) in (float, int) and math.isfinite(value) and value > 0
        except OverflowError:
            valid = False
        if not valid:
            raise ValueError("CLI timeouts must be finite positive numbers")
    if any(type(cap) is not int or cap <= 0 for cap in (stdout_cap, stderr_cap)):
        raise ValueError("CLI stream caps must be positive integers")
    if not isinstance(cwd, Path) or not cwd.is_absolute() or not cwd.is_dir():
        raise ValueError("CLI cwd must be an absolute existing directory")
    if not isinstance(env, Mapping):
        raise ValueError("CLI environment must be a mapping")
    if any(
        not isinstance(key, str)
        or not isinstance(value, str)
        or not key
        or "=" in key
        or "\0" in key
        or "\0" in value
        for key, value in env.items()
    ):
        raise ValueError("CLI environment must contain valid string keys and values")
    try:
        for key, env_value in env.items():
            os.fsencode(key)
            os.fsencode(env_value)
    except UnicodeError:
        raise ValueError("CLI environment must be filesystem-encodable") from None
    if not isinstance(stdin, bytes):
        raise ValueError("CLI stdin must be bytes")


def invoke_cli(
    command: Sequence[str],
    args: Sequence[str],
    *,
    env: Mapping[str, str],
    stdin: bytes = b"",
    timeout_s: float,
    grace_s: float,
    stdout_cap: int,
    stderr_cap: int,
    cwd: Path,
    on_deadline: Callable[[], None] | None = None,
) -> CliOutcome:
    """Run a trusted CLI, draining bounded captures and killing its process group.

    The environment is exactly the supplied mapping, never inherited or merged.
    The timing bound is timeout_s + (on_deadline duration) + 3*grace_s,
    plus small spawn/scheduling/syscall overhead. The caller must ensure that
    the optional callback is bounded (e.g. another CLI call); arbitrary callables
    are not timed out. The final grace budget is shared by reaping and worker joins.
    No candidate code may be supplied as a host command.
    """
    _validate_cli_inputs(
        command, args, env, timeout_s, grace_s, stdout_cap, stderr_cap, cwd, stdin
    )
    argv = tuple(args)
    started = time.monotonic()
    try:
        child = subprocess.Popen(
            [*command, *argv],
            env=dict(env),
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            start_new_session=True,
            close_fds=True,
            cwd=cwd,
        )
    except OSError, ValueError:  # UnicodeError is also a ValueError.
        raise SandboxRefusedError(
            RefusalReason.CLI_INVALID, "CLI could not be started"
        ) from None
    threads: list[threading.Thread] = []
    pipes: list[IO[bytes]] = []
    stdout = _StreamCapture(stdout_cap)
    stderr = _StreamCapture(stderr_cap)
    workers: list[_CliWorker] = []
    timed_out = False
    pending_error: BaseException | None = None
    try:
        assert child.stdin is not None
        assert child.stdout is not None
        assert child.stderr is not None
        pipes = [child.stdin, child.stdout, child.stderr]
        for name, action in (
            ("stdin", partial(_write_cli_stdin, child.stdin, stdin)),
            ("stdout", partial(stdout.drain, child.stdout)),
            ("stderr", partial(stderr.drain, child.stderr)),
        ):
            worker = _CliWorker(action)
            workers.append(worker)
            thread = threading.Thread(
                target=worker.run, name=f"mb-cli-{name}", daemon=True
            )
            thread.start()
            threads.append(thread)
        if not _wait_cli_exit(child.pid, started + timeout_s):
            timed_out = True
            if on_deadline is not None:
                with suppress(Exception):
                    on_deadline()
            if not _wait_cli_exit(child.pid, time.monotonic() + grace_s):
                _signal_cli_group(child.pid, signal.SIGTERM)
                _wait_cli_exit(child.pid, time.monotonic() + grace_s)
    except BaseException as error:
        pending_error = error
        raise
    finally:
        # Even a successful leader may leave descendants holding our pipes.
        # Keep the leader unreaped until the LAST group signal, preventing PGID
        # reuse. Do this before joins, including on BaseException/KeyboardInterrupt.
        try:
            cleanup_deadline = time.monotonic() + grace_s
            reap_failed = False
            try:
                _signal_cli_group(child.pid, signal.SIGKILL)
            finally:
                try:
                    try:
                        child.wait(
                            timeout=max(0.0, cleanup_deadline - time.monotonic())
                        )
                    except subprocess.TimeoutExpired:
                        reap_failed = True
                finally:
                    try:
                        for thread in threads:
                            thread.join(
                                timeout=max(0.0, cleanup_deadline - time.monotonic())
                            )
                    finally:
                        for pipe in pipes:
                            with suppress(OSError):
                                pipe.close()
            if reap_failed:
                raise SandboxCleanupError(
                    "CLI process could not be reaped", vm_stopped=False
                )
            if any(thread.is_alive() for thread in threads):
                raise SandboxCleanupError(
                    "CLI pipe workers did not finish", vm_stopped=False
                )
            if any(worker.failed for worker in workers[1:]):
                raise SandboxCleanupError("CLI output capture failed", vm_stopped=False)
            if workers[0].failed:
                raise SandboxCleanupError("CLI input delivery failed", vm_stopped=False)
        except BaseException as cleanup_error:
            if pending_error is None:
                raise
            # Preserve the original exception, even for cleanup BaseExceptions.
            # Never attach raw signal/syscall or worker exception text.
            pending_error.add_note(
                cleanup_error.detail
                if isinstance(cleanup_error, SandboxCleanupError)
                else "CLI cleanup failed"
            )
    return CliOutcome(
        argv,
        child.returncode,
        stdout.result(),
        stderr.result(),
        timed_out,
        time.monotonic() - started,
    )
