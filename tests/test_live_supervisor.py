"""Small local subprocesses only; no runner/live command is ever spawned."""

import os
import signal
import subprocess
import sys
import time
from contextlib import suppress
from pathlib import Path
from typing import Any, cast

import pytest

from model_benchmarks import live_supervisor as supervisor
from model_benchmarks import live_validation as live
from model_benchmarks.adapter import (
    AuthorizationSource,
    TransportLimits,
    TransportOutcome,
    TransportRequest,
)
from model_benchmarks.jsonio import loads_strict


def reservation(tmp_path: Path) -> Path:
    root = tmp_path.resolve() / "evidence"
    with live.locked_root(root):
        (root / "attempt-1").mkdir(mode=0o700)
        live.write_exclusive(root / "attempt-1/pre-submission.json", b"{}")
    return root


def test_bound_and_command() -> None:
    limits = TransportLimits()
    assert (
        supervisor.outer_bound_s()
        == limits.deadline_target_s + limits.watchdog_grace_s + 28
        == 630
    )
    arguments = [
        "--execute-live",
        "--attempt",
        "2",
        "--assessment-file",
        "synthetic-assessment.txt",
    ]
    assert supervisor.child_command(arguments) == [
        sys.executable,
        "-m",
        "model_benchmarks.live_validation",
        *arguments,
    ]


@pytest.mark.parametrize("code", [0, 2, 3, 4, 17])
def test_fast_exit_propagated(tmp_path: Path, code: int) -> None:
    root = tmp_path / "absent"
    assert (
        supervisor.supervise(
            [sys.executable, "-c", f"raise SystemExit({code})"],
            root=root,
            attempt=1,
            bound_s=2,
        )
        == code
    )
    assert not root.exists()


def test_timeout_term_publication(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = reservation(tmp_path)
    before = (root / "attempt-1/pre-submission.json").read_bytes()
    calls: list[signal.Signals] = []
    original = supervisor._signal_group

    def observe(pid: int, selected: signal.Signals) -> None:
        calls.append(selected)
        original(pid, selected)

    monkeypatch.setattr(supervisor, "_signal_group", observe)
    assert (
        supervisor.supervise(
            [sys.executable, "-c", "import time; time.sleep(60)"],
            root=root,
            attempt=1,
            bound_s=0.5,
            termination_grace_s=0.2,
        )
        == 5
    )
    assert calls == [signal.SIGTERM, signal.SIGKILL]
    path = root / "attempt-1/supervisor-termination.json"
    obj = loads_strict(path.read_bytes())
    assert isinstance(obj, dict)
    assert obj["charge"] == "potentially charged / unknown"
    assert obj["stop_required"] is True
    assert path.stat().st_mode & 0o777 == 0o600
    assert (root / "attempt-1/pre-submission.json").read_bytes() == before
    assert (
        live.run(
            execute_live=True,
            attempt=2,
            root=root,
            credential_path=root / "nonexistent-synthetic",
            transport=NeverTransport(),
            environment={},
        )
        == 2
    )


class NeverTransport:
    def send(
        self, request: TransportRequest, *, authorization: AuthorizationSource | None
    ) -> TransportOutcome:
        pytest.fail("transport must never be called")


def test_ignoring_term_requires_kill(tmp_path: Path) -> None:
    root = reservation(tmp_path)
    pidfile = tmp_path / "pid"
    code = (
        "import signal,time,os; signal.signal(signal.SIGTERM, signal.SIG_IGN); "
        f"open({str(pidfile)!r},'w').write(str(os.getpid())); time.sleep(60)"
    )
    started = time.monotonic()
    assert (
        supervisor.supervise(
            [sys.executable, "-c", code],
            root=root,
            attempt=1,
            bound_s=0.5,
            termination_grace_s=0.2,
        )
        == 5
    )
    assert 0.7 <= time.monotonic() - started < 4
    pid = int(pidfile.read_text())
    with pytest.raises(ProcessLookupError):
        os.kill(pid, 0)  # Leader was killed and reaped.


def test_group_kill_includes_grandchild(tmp_path: Path) -> None:
    root = reservation(tmp_path)
    heartbeat = tmp_path / "grandchild-heartbeat"
    grandchild = (
        "import signal,time,pathlib; signal.signal(signal.SIGTERM,signal.SIG_IGN); "
        f"p=pathlib.Path({str(heartbeat)!r}); "
        "exec('while True:\\n p.write_text(str(time.monotonic_ns()))"
        "\\n time.sleep(0.01)')"
    )
    leader = (
        "import subprocess,sys,time; "
        f"subprocess.Popen([sys.executable,'-c',{grandchild!r}]); time.sleep(60)"
    )
    assert (
        supervisor.supervise(
            [sys.executable, "-c", leader],
            root=root,
            attempt=1,
            bound_s=0.7,
            termination_grace_s=0.2,
        )
        == 5
    )
    # Leader exits on TERM; grandchild ignores TERM. SIGKILL must still reach
    # the group even after leader wait() returns, preventing orphan activity.
    before = heartbeat.read_bytes()
    time.sleep(0.1)
    assert heartbeat.read_bytes() == before


def test_no_reservation_no_root_record(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = tmp_path / "not-created"
    assert (
        supervisor.supervise(
            [sys.executable, "-c", "import time; time.sleep(60)"],
            root=root,
            attempt=1,
            bound_s=0.2,
            termination_grace_s=0.1,
        )
        == 5
    )
    assert not root.exists()
    assert "charge unknown" in capsys.readouterr().out


def test_termination_record_never_overwritten(tmp_path: Path) -> None:
    root = reservation(tmp_path)
    path = root / "attempt-1/supervisor-termination.json"
    live.write_exclusive(path, b"{}")
    assert (
        supervisor.supervise(
            [sys.executable, "-c", "import time; time.sleep(60)"],
            root=root,
            attempt=1,
            bound_s=0.2,
            termination_grace_s=0.1,
        )
        == 5
    )
    assert path.read_bytes() == b"{}"


def test_child_environment_inherited_unchanged(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    output = tmp_path / "environment"
    monkeypatch.setenv("M2E_SYNTHETIC_MARKER", "unchanged")
    code = (
        f"import os,pathlib; pathlib.Path({str(output)!r}).write_text("
        "os.environ['M2E_SYNTHETIC_MARKER'])"
    )
    assert (
        supervisor.supervise(
            [sys.executable, "-c", code], root=tmp_path / "absent", attempt=1, bound_s=2
        )
        == 0
    )
    assert output.read_text() == "unchanged"


def test_invalid_bound_does_not_spawn(tmp_path: Path) -> None:
    with pytest.raises(ValueError):
        supervisor.supervise(["never-executed"], root=tmp_path, attempt=1, bound_s=0)


def test_injected_signal_sequence(tmp_path: Path) -> None:
    assert (
        supervisor.supervise(
            [sys.executable, "-c", "import time; time.sleep(60)"],
            root=tmp_path / "absent",
            attempt=1,
            bound_s=0.2,
            termination_grace_s=0.1,
            signals=(signal.SIGKILL, signal.SIGKILL),
        )
        == 5
    )


@pytest.mark.parametrize("selected", [signal.SIGTERM, signal.SIGINT, signal.SIGHUP])
def test_supervisor_signals_cleanup_escalate_and_restore(
    tmp_path: Path, selected: signal.Signals
) -> None:
    root = reservation(tmp_path)
    pidfile = tmp_path / "child-pid"
    cleaning = tmp_path / "child-received-term"
    restored = tmp_path / "handlers-restored"
    child_code = (
        "import os,pathlib,signal,time; "
        "signal.signal(signal.SIGTERM,lambda *args: "
        f"pathlib.Path({str(cleaning)!r}).touch()); "
        f"pathlib.Path({str(pidfile)!r}).write_text(str(os.getpid())); time.sleep(60)"
    )
    driver = (
        "import sys,signal,pathlib; from pathlib import Path; "
        "from model_benchmarks.live_supervisor import supervise; "
        "handled=(signal.SIGTERM,signal.SIGINT,signal.SIGHUP); "
        "before={s:signal.getsignal(s) for s in handled}; "
        f"code=supervise([sys.executable,'-c',{child_code!r}], "
        f"root=Path({str(root)!r}),attempt=1,bound_s=30,termination_grace_s=0.3); "
        "assert before=={s:signal.getsignal(s) for s in handled}; "
        f"pathlib.Path({str(restored)!r}).touch(); raise SystemExit(code)"
    )
    outer = subprocess.Popen([sys.executable, "-c", driver])
    child_pid: int | None = None
    try:
        deadline = time.monotonic() + 5
        while not pidfile.exists() and time.monotonic() < deadline:
            time.sleep(0.01)
        child_pid = int(pidfile.read_text())
        outer.send_signal(selected)
        deadline = time.monotonic() + 2
        while not cleaning.exists() and time.monotonic() < deadline:
            time.sleep(0.005)
        assert cleaning.exists()
        # More signals during TERM grace must not abort KILL, reap or evidence.
        for repeated in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
            outer.send_signal(repeated)
        assert outer.wait(timeout=3) == 5
        assert restored.exists()
        with pytest.raises(ProcessLookupError):
            os.kill(child_pid, 0)
        assert (root / "attempt-1/supervisor-termination.json").exists()
    finally:
        if outer.poll() is None:
            outer.kill()
            outer.wait()
        if child_pid is not None:
            with suppress(ProcessLookupError):
                os.killpg(child_pid, signal.SIGKILL)


def test_signal_during_popen_handoff_is_deferred(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    original = subprocess.Popen
    children: list[subprocess.Popen[bytes]] = []
    before = {
        s: signal.getsignal(s) for s in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP)
    }

    def interrupted_spawn(*args: Any, **kwargs: Any) -> subprocess.Popen[bytes]:
        child = cast("subprocess.Popen[bytes]", original(*args, **kwargs))
        children.append(child)
        # Invoke the installed handler while the constructor has a child but
        # supervise() does not yet have the returned Popen handle. Do not send
        # a signal to pytest itself if an implementation regresses installation.
        handler = signal.getsignal(signal.SIGTERM)
        assert callable(handler)
        handler(signal.SIGTERM, None)
        return child

    monkeypatch.setattr(subprocess, "Popen", interrupted_spawn)
    try:
        assert (
            supervisor.supervise(
                [sys.executable, "-c", "import time; time.sleep(60)"],
                root=tmp_path / "absent",
                attempt=1,
                bound_s=30,
                termination_grace_s=0.1,
            )
            == 5
        )
        assert children[0].poll() is not None
        assert before == {s: signal.getsignal(s) for s in before}
    finally:
        for child in children:
            if child.poll() is None:
                os.killpg(child.pid, signal.SIGKILL)
                child.wait()


def test_handlers_restored_on_spawn_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    before = {
        s: signal.getsignal(s) for s in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP)
    }

    def failed_spawn(*args: Any, **kwargs: Any) -> Any:
        raise OSError("synthetic spawn failure")

    monkeypatch.setattr(subprocess, "Popen", failed_spawn)
    with pytest.raises(OSError, match="synthetic spawn failure"):
        supervisor.supervise(["synthetic-child"], root=tmp_path, attempt=1)
    assert before == {s: signal.getsignal(s) for s in before}
