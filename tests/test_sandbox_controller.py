"""Hermetic process-controller checks; only the trusted fake CLI is spawned."""

import errno
import hashlib
import json
import os
import signal
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import FrozenInstanceError
from pathlib import Path
from typing import cast

import pytest

from model_benchmarks.sandbox import (
    CapturedStream,
    CliConfig,
    CliOutcome,
    RefusalReason,
    SandboxCleanupError,
    SandboxEnvelope,
    SandboxRefusedError,
    encode_envelope,
    invoke_cli,
)

_FAKE = Path(__file__).parent / "fixtures" / "sandbox" / "fake_cli.py"
_ARGS = ("start", "--attach", "--interactive", "mb-test")


def test_waitid_nonreaping_support_is_available() -> None:
    assert all(
        hasattr(os, name)
        for name in ("waitid", "P_PID", "WEXITED", "WNOWAIT", "WNOHANG")
    )


def command(state: Path, tool: str = "docker") -> tuple[str, ...]:
    return (sys.executable, str(_FAKE.resolve()), str(state), tool)


def scenario(state: Path, **start: object) -> None:
    (state / "scenario.json").write_text(json.dumps({"start": start}))


def logs(state: Path) -> list[dict[str, object]]:
    return [
        cast(dict[str, object], json.loads(line))
        for line in (state / "log.jsonl").read_text().splitlines()
    ]


def run(
    state: Path,
    args: Sequence[str] = _ARGS,
    *,
    stdin: bytes = b"",
    env: Mapping[str, str] | None = None,
    timeout: float = 2.0,
    grace: float = 0.2,
    stdout_cap: int = 1024,
    stderr_cap: int = 1024,
    on_deadline: Callable[[], None] | None = None,
) -> CliOutcome:
    result = invoke_cli(
        command(state),
        args,
        env={} if env is None else env,
        stdin=stdin,
        timeout_s=timeout,
        grace_s=grace,
        stdout_cap=stdout_cap,
        stderr_cap=stderr_cap,
        cwd=state,
        on_deadline=on_deadline,
    )
    for stream, cap in ((result.stdout, stdout_cap), (result.stderr, stderr_cap)):
        assert len(stream.data) == min(stream.total_bytes, cap)
        assert stream.truncated == (stream.total_bytes > cap)
    assert result.returncode is not None
    assert 0 <= result.elapsed_s <= timeout + 3 * grace + 1.5
    record = next(
        record for record in reversed(logs(state)) if record["argv"] == list(args)
    )
    pid = cast(int, record["pid"])
    assert_reaped(pid)
    assert_gone(pid)
    return result


def assert_reaped(pid: int) -> None:
    with pytest.raises(ChildProcessError):
        os.waitpid(pid, os.WNOHANG)


def assert_gone(pid: int) -> None:
    deadline = time.monotonic() + 2.0
    while True:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return
        # Linux CI may have an init that does not reap orphan zombies promptly.
        # A zombie is dead, cannot execute, and no longer holds pipe descriptors.
        status = Path(f"/proc/{pid}/status")
        try:
            if status.exists() and "State:\tZ" in status.read_text():
                return
        except FileNotFoundError:
            return
        if time.monotonic() >= deadline:
            pytest.fail("CLI descendant survived bounded process-group cleanup")
        time.sleep(0.01)


def assert_grandchild_gone(state: Path) -> None:
    assert_gone(int((state / "grandchild.pid").read_text()))


def test_s02_environment_is_exact_allowlist(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sentinels = ("OPENROUTER_API_KEY", "HOME", "DOCKER_CONTEXT", "HTTP_PROXY")
    for key in sentinels:
        monkeypatch.setenv(key, "must-not-inherit")
    real_popen = subprocess.Popen
    passed_environments: list[object] = []

    def spy_popen(
        argv: Sequence[str],
        *,
        env: Mapping[str, str],
        stdin: int,
        stdout: int,
        stderr: int,
        start_new_session: bool,
        close_fds: bool,
        cwd: Path,
    ) -> subprocess.Popen[bytes]:
        passed_environments.append(env)
        return real_popen(
            argv,
            env=env,
            stdin=stdin,
            stdout=stdout,
            stderr=stderr,
            start_new_session=start_new_session,
            close_fds=close_fds,
            cwd=cwd,
        )

    monkeypatch.setattr("model_benchmarks.sandbox.subprocess.Popen", spy_popen)
    config = CliConfig(command(tmp_path), command(tmp_path, "colima"), tmp_path)
    env = config.docker_env(tmp_path / "docker-config")
    result = run(tmp_path, env=env)
    expected_env = {
        "PATH": "/opt/homebrew/bin:/usr/bin:/bin:/usr/sbin:/sbin",
        "DOCKER_HOST": "unix://" + str(tmp_path / ".colima/mb-sandbox/docker.sock"),
        "DOCKER_CONFIG": str(tmp_path / "docker-config"),
    }
    assert passed_environments == [expected_env]
    assert passed_environments[0] is not os.environ
    record = logs(tmp_path)[0]
    observed = cast(dict[str, str], record["env"])
    # macOS / CPython locale coercion (PEP 538) add these inside the Python
    # fake, not in the controller. The real Docker CLI is not Python.
    assert set(observed) <= {*expected_env, "__CF_USER_TEXT_ENCODING", "LC_CTYPE"}
    assert set(observed).isdisjoint(sentinels)
    for key, value in expected_env.items():
        assert observed[key] == value
    assert record["tool"] == "docker"
    assert record["argv"] == list(_ARGS)
    assert record["pid"] == record["pgid"]
    assert result.returncode == 0


@pytest.mark.parametrize("size", [128, 129, 4 * 1024 * 1024])
def test_s05_stdout_caps_and_continued_draining(tmp_path: Path, size: int) -> None:
    stdout_prefix, stderr_prefix = b"OUT-FIRST:", b"ERR-FIRST:"
    expected_stdout = stdout_prefix + b"x" * (size - len(stdout_prefix) - 1) + b"!"
    expected_stderr = stderr_prefix + b"x" * (131 - len(stderr_prefix) - 1) + b"?"
    scenario(
        tmp_path,
        stdout_repeat_bytes=size,
        stdout_pattern={"prefix": stdout_prefix.decode(), "suffix": "!"},
        stderr_repeat_bytes=131,
        stderr_pattern={"prefix": stderr_prefix.decode(), "suffix": "?"},
    )
    result = run(tmp_path, stdout_cap=128, stderr_cap=130)
    assert result.stdout == CapturedStream(expected_stdout[:128], size, size > 128)
    assert result.stderr == CapturedStream(expected_stderr[:130], 131, True)
    if size > 128:
        assert b"!" not in result.stdout.data
    assert b"?" not in result.stderr.data
    assert result.returncode == 0
    assert not result.timed_out
    assert result.elapsed_s < 1.5


@pytest.mark.parametrize("ignore_kill", [False, True])
def test_s07_timeout_kills_group_and_reaps(tmp_path: Path, ignore_kill: bool) -> None:
    scenario(tmp_path, hang=True, spawn_grandchild=True, ignore_kill=ignore_kill)
    result = run(tmp_path, timeout=0.5)
    assert result.timed_out
    assert result.returncode == (-signal.SIGKILL if ignore_kill else -signal.SIGTERM)
    assert_grandchild_gone(tmp_path)


def test_s07_normal_exit_also_kills_pipe_holding_grandchild(tmp_path: Path) -> None:
    scenario(tmp_path, spawn_grandchild=True)
    result = run(tmp_path)
    assert not result.timed_out
    assert result.returncode == 0
    assert result.elapsed_s < 1.0
    assert_grandchild_gone(tmp_path)


def test_s07_deadline_callback_kills_fake_container_once(tmp_path: Path) -> None:
    scenario(tmp_path, hang=True, spawn_grandchild=True)
    calls = 0

    def kill() -> None:
        nonlocal calls
        calls += 1
        outcome = run(tmp_path, ("kill", "mb-test"))
        assert outcome.returncode == 0

    result = run(tmp_path, timeout=0.3, on_deadline=kill)
    assert result.timed_out
    assert calls == 1
    assert result.returncode == 137
    state = json.loads((tmp_path / "containers.json").read_text())
    assert state["mb-test"]["killed"] is True
    assert len(logs(tmp_path)) == 2
    assert_grandchild_gone(tmp_path)


def test_s07_deadline_exception_suppressed_but_not_normal_callback(
    tmp_path: Path,
) -> None:
    calls = 0

    def fail() -> None:
        nonlocal calls
        calls += 1
        raise RuntimeError("callback failure")

    result = run(tmp_path, on_deadline=fail)
    assert not result.timed_out
    assert calls == 0
    scenario(tmp_path, hang=True)
    result = run(tmp_path, timeout=0.2, on_deadline=fail)
    assert result.timed_out
    assert calls == 1


def test_s07_keyboard_interrupt_cleans_group_and_propagates(tmp_path: Path) -> None:
    scenario(tmp_path, hang=True, spawn_grandchild=True)

    def interrupt() -> None:
        raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        run(tmp_path, timeout=0.3, on_deadline=interrupt)
    record = logs(tmp_path)[0]
    assert_reaped(cast(int, record["pid"]))
    assert_gone(cast(int, record["pid"]))
    assert_grandchild_gone(tmp_path)


@pytest.mark.parametrize("mode", ["normal", "term", "kill"])
def test_group_is_signalled_before_leader_is_reaped(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    scenario(
        tmp_path,
        hang=mode != "normal",
        ignore_kill=mode == "kill",
        spawn_grandchild=True,
    )
    real_killpg = os.killpg
    observations: list[tuple[int, bool]] = []

    def spy_killpg(pid: int, selected: int) -> None:
        # WNOWAIT proves this is still our child, not merely a live/reused PID.
        # Reversing reap and signal raises ChildProcessError here, deterministically.
        exited = os.waitid(os.P_PID, pid, os.WEXITED | os.WNOWAIT | os.WNOHANG)
        observations.append((selected, exited is not None))
        real_killpg(pid, selected)

    monkeypatch.setattr("model_benchmarks.sandbox.os.killpg", spy_killpg)
    result = run(tmp_path, timeout=0.2, grace=0.05)
    assert result.timed_out == (mode != "normal")
    assert observations[-1][0] == signal.SIGKILL
    if mode != "kill":
        assert observations[-1][1]  # Normal exit / TERM exit remains waitable.
    if mode != "normal":
        assert observations[0][0] == signal.SIGTERM
    assert_grandchild_gone(tmp_path)


def test_callback_duration_is_included_in_elapsed_time(tmp_path: Path) -> None:
    scenario(tmp_path, hang=True)
    durations: list[float] = []

    def slow_callback() -> None:
        started = time.monotonic()
        time.sleep(0.3)  # Intentional bounded callback workload, not readiness polling.
        durations.append(time.monotonic() - started)

    timeout, grace = 0.05, 0.05
    result = run(tmp_path, timeout=timeout, grace=grace, on_deadline=slow_callback)
    assert result.timed_out
    assert len(durations) == 1
    assert durations[0] >= 0.3
    assert timeout + durations[0] <= result.elapsed_s
    assert result.elapsed_s <= timeout + durations[0] + 3 * grace + 1.5


def test_permission_failure_for_running_leader_is_not_suppressed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    scenario(tmp_path, hang=True, ignore_kill=True, spawn_grandchild=True)
    real_killpg = os.killpg

    def fail_term(pid: int, selected: int) -> None:
        if selected == signal.SIGTERM:
            assert (
                os.waitid(os.P_PID, pid, os.WEXITED | os.WNOWAIT | os.WNOHANG) is None
            )
            raise PermissionError("synthetic permission failure")
        real_killpg(pid, selected)

    monkeypatch.setattr("model_benchmarks.sandbox.os.killpg", fail_term)
    with pytest.raises(PermissionError, match="synthetic permission failure"):
        run(tmp_path, timeout=0.1, grace=0.05)
    pid = cast(int, logs(tmp_path)[0]["pid"])
    assert_reaped(pid)
    assert_gone(pid)
    assert_grandchild_gone(tmp_path)


def test_final_reap_wait_is_bounded(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    scenario(tmp_path, spawn_grandchild=True)
    real_wait = subprocess.Popen.wait
    children: list[subprocess.Popen[bytes]] = []
    budgets: list[float] = []

    def unavailable_wait(
        child: subprocess.Popen[bytes], timeout: float | None = None
    ) -> int:
        assert timeout is not None
        children.append(child)
        budgets.append(timeout)
        raise subprocess.TimeoutExpired(child.args, timeout)

    monkeypatch.setattr(subprocess.Popen, "wait", unavailable_wait)
    started = time.monotonic()
    try:
        with pytest.raises(SandboxCleanupError) as caught:
            run(tmp_path, grace=0.1)
        assert caught.value.detail == "CLI process could not be reaped"
        assert caught.value.vm_stopped is False
        assert len(children) == 1
        assert 0 <= budgets[0] <= 0.1
        assert time.monotonic() - started < 1.5
        for pipe in (children[0].stdin, children[0].stdout, children[0].stderr):
            assert pipe is not None and pipe.closed
    finally:
        # The injected wait failure must not leave our synthetic zombie behind.
        for child in children:
            real_wait(child, timeout=1.0)
    assert_reaped(children[0].pid)
    assert_grandchild_gone(tmp_path)


def test_keyboard_interrupt_is_preserved_when_final_reap_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    scenario(tmp_path, hang=True, spawn_grandchild=True)
    real_wait = subprocess.Popen.wait
    children: list[subprocess.Popen[bytes]] = []
    original = KeyboardInterrupt("interrupted")

    def unavailable_wait(
        child: subprocess.Popen[bytes], timeout: float | None = None
    ) -> int:
        assert timeout is not None
        children.append(child)
        raise subprocess.TimeoutExpired(child.args, timeout)

    def interrupt() -> None:
        raise original

    monkeypatch.setattr(subprocess.Popen, "wait", unavailable_wait)
    try:
        with pytest.raises(KeyboardInterrupt) as caught:
            run(tmp_path, timeout=0.15, grace=0.1, on_deadline=interrupt)
        assert caught.value is original
        assert caught.value.__notes__ == ["CLI process could not be reaped"]
        assert len(children) == 1
        for pipe in (children[0].stdin, children[0].stdout, children[0].stderr):
            assert pipe is not None and pipe.closed
    finally:
        # Reap the synthetic zombie after verifying the controller's failure path.
        for child in children:
            real_wait(child, timeout=1.0)
    assert_reaped(children[0].pid)
    assert_gone(children[0].pid)
    assert_grandchild_gone(tmp_path)


@pytest.mark.parametrize("stream", ["stdout", "stderr"])
def test_reader_failure_is_sanitized_and_group_cleaned(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, stream: str
) -> None:
    scenario(
        tmp_path,
        spawn_grandchild=True,
        stdout_repeat_bytes=1024,
        stderr_repeat_bytes=1024,
    )
    real_read = os.read
    reads = 0

    def failing_read(fd: int, size: int) -> bytes:
        nonlocal reads
        if threading.current_thread().name == f"mb-cli-{stream}":
            reads += 1
            if reads > 1:
                raise OSError("private stream content must not appear")
        return real_read(fd, size)

    monkeypatch.setattr("model_benchmarks.sandbox.os.read", failing_read)
    with pytest.raises(SandboxCleanupError) as caught:
        run(tmp_path)
    assert caught.value.detail == "CLI output capture failed"
    assert caught.value.vm_stopped is False
    assert reads > 1
    pid = cast(int, logs(tmp_path)[0]["pid"])
    assert_reaped(pid)
    assert_gone(pid)
    assert_grandchild_gone(tmp_path)


def test_unexpected_writer_error_is_sanitized_and_group_cleaned(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    scenario(tmp_path, spawn_grandchild=True)
    real_write = os.write

    def failing_write(fd: int, data: bytes | memoryview[int]) -> int:
        if threading.current_thread().name == "mb-cli-stdin":
            raise ValueError("private input must not appear")
        return real_write(fd, data)

    monkeypatch.setattr("model_benchmarks.sandbox.os.write", failing_write)
    with pytest.raises(SandboxCleanupError) as caught:
        run(tmp_path, stdin=b"payload")
    assert caught.value.detail == "CLI input delivery failed"
    pid = cast(int, logs(tmp_path)[0]["pid"])
    assert_reaped(pid)
    assert_gone(pid)
    assert_grandchild_gone(tmp_path)


def test_writer_io_error_after_partial_write_is_reported_and_group_cleaned(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    scenario(tmp_path, spawn_grandchild=True)
    real_write = os.write
    writes = 0

    def failing_write(fd: int, data: bytes | memoryview[int]) -> int:
        nonlocal writes
        if threading.current_thread().name == "mb-cli-stdin":
            writes += 1
            if writes == 1:
                return real_write(fd, data[:3])
            raise OSError(errno.EIO, "private input must not appear")
        return real_write(fd, data)

    monkeypatch.setattr("model_benchmarks.sandbox.os.write", failing_write)
    with pytest.raises(SandboxCleanupError) as caught:
        run(tmp_path, stdin=b"payload")
    assert writes == 2
    assert caught.value.detail == "CLI input delivery failed"
    assert caught.value.vm_stopped is False
    record = logs(tmp_path)[0]
    assert record["stdin_len"] == 3
    assert record["stdin_sha256"] == hashlib.sha256(b"pay").hexdigest()
    pid = cast(int, record["pid"])
    assert_reaped(pid)
    assert_gone(pid)
    assert_grandchild_gone(tmp_path)


@pytest.mark.parametrize("size", [0, 19, 2 * 1024 * 1024])
def test_stdin_delivered_intact(tmp_path: Path, size: int) -> None:
    data = (b"\x00abcdef\xff" * ((size + 7) // 8))[:size]
    result = run(tmp_path, stdin=data)
    record = logs(tmp_path)[0]
    digest = hashlib.sha256(data).hexdigest()
    assert record["stdin_len"] == size
    assert record["stdin_sha256"] == digest
    assert json.loads(result.stdout.data)["stdin_sha256"] == digest


def test_closed_stdin_reader_does_not_block_or_raise(tmp_path: Path) -> None:
    scenario(tmp_path, read_stdin=False)
    result = run(tmp_path, stdin=b"x" * (2 * 1024 * 1024))
    assert result.returncode == 0
    assert logs(tmp_path)[0]["stdin_len"] == 0


def test_nonzero_exit_and_cli_args_only(tmp_path: Path) -> None:
    scenario(tmp_path, exit_code=17, stdout_text="custom output")
    result = run(tmp_path)
    assert result.returncode == 17
    assert result.argv == _ARGS
    assert result.stdout.data == b"custom output"
    assert result.stderr == CapturedStream(b"", 0, False)


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("command", ("relative",)),
        ("command", ()),
        ("timeout_s", True),
        ("timeout_s", 0.0),
        ("timeout_s", float("nan")),
        ("timeout_s", float("inf")),
        ("grace_s", True),
        ("grace_s", -1.0),
        ("stdout_cap", 0),
        ("stderr_cap", True),
        ("cwd", Path("relative")),
        ("env", {"KEY": 42}),
        ("env", {3: "value"}),
        ("env", {"BAD=KEY": "must-not-appear"}),
        ("env", None),
        ("env", [("KEY", "value")]),
    ],
)
def test_validation(tmp_path: Path, field: str, value: object) -> None:
    # A deliberately untyped input boundary exercises runtime validation.
    kwargs = {
        "command": command(tmp_path),
        "args": _ARGS,
        "env": {},
        "timeout_s": 1.0,
        "grace_s": 0.2,
        "stdout_cap": 128,
        "stderr_cap": 128,
        "cwd": tmp_path,
    }
    kwargs[field] = value
    call = cast(Callable[..., CliOutcome], invoke_cli)
    with pytest.raises(ValueError) as caught:
        call(**kwargs)
    assert "must-not-appear" not in str(caught.value)
    assert not (tmp_path / "log.jsonl").exists()


@pytest.mark.parametrize("in_key", [False, True])
def test_surrogate_environment_rejection_is_sanitized(
    tmp_path: Path, in_key: bool
) -> None:
    private = "private-\ud800-value"
    env = {private: "value"} if in_key else {"KEY": private}
    with pytest.raises(ValueError) as caught:
        run(tmp_path, env=env)
    assert type(caught.value) is ValueError
    assert str(caught.value) == "CLI environment must be filesystem-encodable"
    assert private not in str(caught.value)
    assert "\ud800" not in str(caught.value)
    assert caught.value.__suppress_context__
    assert not (tmp_path / "log.jsonl").exists()


def test_nonexistent_executable_is_sanitized(tmp_path: Path) -> None:
    with pytest.raises(SandboxRefusedError) as caught:
        invoke_cli(
            (str(tmp_path / "private-missing-executable"),),
            (),
            env={},
            timeout_s=1,
            grace_s=0.1,
            stdout_cap=1,
            stderr_cap=1,
            cwd=tmp_path,
        )
    assert caught.value.reason is RefusalReason.CLI_INVALID
    assert caught.value.detail == "CLI could not be started"
    assert caught.value.__suppress_context__


@pytest.mark.parametrize("error_type", [OSError, ValueError, UnicodeError])
def test_spawn_errors_do_not_disclose_values(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, error_type: type[Exception]
) -> None:
    def fail_spawn(*args: object, **kwargs: object) -> subprocess.Popen[bytes]:
        raise error_type("private environment value must not appear")

    monkeypatch.setattr("model_benchmarks.sandbox.subprocess.Popen", fail_spawn)
    with pytest.raises(SandboxRefusedError) as caught:
        run(tmp_path)
    assert caught.value.reason is RefusalReason.CLI_INVALID
    assert caught.value.detail == "CLI could not be started"
    assert caught.value.__suppress_context__


def test_missing_cwd_rejected(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="cwd"):
        invoke_cli(
            command(tmp_path),
            (),
            env={},
            timeout_s=1,
            grace_s=1,
            stdout_cap=1,
            stderr_cap=1,
            cwd=tmp_path / "missing",
        )


def test_capture_and_outcome_are_frozen(tmp_path: Path) -> None:
    result = run(tmp_path)
    for target, field, value in (
        (result, "timed_out", True),
        (result.stdout, "data", b"changed"),
    ):
        with pytest.raises(FrozenInstanceError):
            setattr(target, field, value)


def test_oversized_envelope_has_specific_nonrevealing_detail() -> None:
    envelope = SandboxEnvelope("a" * 32, "private program " * 100, {"input": "private"})
    with pytest.raises(SandboxRefusedError) as caught:
        encode_envelope(envelope, cap=100)
    assert caught.value.reason is RefusalReason.ENVELOPE_INVALID
    assert caught.value.detail == "envelope exceeds the configured byte cap"
