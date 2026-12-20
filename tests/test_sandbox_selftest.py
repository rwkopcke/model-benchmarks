"""Hermetic self-test verification; probe source is NEVER executed on the host."""

import ast
import hashlib
import importlib
import inspect
import io
import json
import os
import signal
import stat
import subprocess
import sys
import tempfile
import time
from collections.abc import Iterator, Sequence
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, NoReturn, cast

import pytest

from model_benchmarks import sandbox
from model_benchmarks import sandbox_runtime as runtime
from model_benchmarks import sandbox_selftest as st
from model_benchmarks.jsonio import JSONValue, dumps_canonical
from model_benchmarks.sandbox import (
    CONTAINER_PYTHON,
    CapturedStream,
    CliConfig,
    CliOutcome,
    ImagePin,
    RunStatus,
    SandboxEnvelope,
    SandboxLimits,
    UnexecutedReason,
    container_name,
    create_argv,
    invoke_cli,
)
from model_benchmarks.sandbox_runtime import (
    PreflightReport,
    SandboxRunResult,
    SandboxSession,
)

_FAKE = (Path(__file__).parent / "fixtures/sandbox/fake_cli.py").resolve()
_PIN = ImagePin("sha256:" + "a" * 64, "python@sha256:" + "b" * 64)
_ID = "1" * 32
_SUITE_ID = "2" * 32
_NOW = datetime(2026, 12, 19, 12, 0, tzinfo=UTC)
_LIMITS = SandboxLimits(
    cli_timeout_s=2,
    preflight_timeout_s=5,
    termination_grace_s=0.1,
    stdout_cap_bytes=256,
)
_REPORT = PreflightReport(
    "2026-12-19T12:00:00.000000Z",
    {"name": "mb-sandbox", "status": "Running"},
    "test-version",
    _PIN.image_id,
    True,
    ("PATH=/usr/bin:/bin",),
    {},
    "c" * 64,
)


@pytest.fixture(scope="module", autouse=True)
def fake_only_and_ten_second_budget() -> Iterator[None]:
    started = time.monotonic()

    def default_forbidden(cls: type[CliConfig]) -> NoReturn:
        raise AssertionError("production CLI configuration forbidden in tests")

    def checked(
        command: Sequence[str], args: Sequence[str], **kwargs: Any
    ) -> CliOutcome:
        assert tuple(command[:2]) == (sys.executable, str(_FAKE))
        assert command[-1] in {"docker", "colima"}
        return invoke_cli(command, args, **kwargs)

    with pytest.MonkeyPatch.context() as patches:
        patches.setattr(CliConfig, "default", classmethod(default_forbidden))
        patches.setattr(runtime, "invoke_cli", checked)
        patches.setattr(st, "invoke_cli", checked)
        yield
    elapsed = time.monotonic() - started
    assert elapsed < 10, (
        f"self-test verification file exceeded 10 seconds: {elapsed:.3f}s"
    )


@pytest.fixture(scope="module")
def socket_home() -> Iterator[Path]:
    # Same approved fixed trusted AF_UNIX fixture as the runtime tests. No
    # connections or accepts, no candidate/probe source, and no real runtime.
    script = (
        "import socket,sys; s=socket.socket(socket.AF_UNIX); "
        "s.bind(sys.argv[1]); s.close()"
    )
    with tempfile.TemporaryDirectory(prefix="mb-st-", dir="/tmp") as directory:
        home = Path(directory)
        sock = home / ".colima/mb-sandbox/docker.sock"
        sock.parent.mkdir(parents=True)
        subprocess.run(
            [sys.executable, "-c", script, str(sock)],
            check=True,
            timeout=2,
            env={"PATH": "/usr/bin:/bin"},
            stdin=subprocess.DEVNULL,
            capture_output=True,
        )
        assert stat.S_ISSOCK(sock.lstat().st_mode)
        try:
            yield home
        finally:
            sock.unlink()


@pytest.fixture
def context(tmp_path: Path, socket_home: Path) -> tuple[CliConfig, Path, Path, Path]:
    state = tmp_path / "fake-state"
    state.mkdir()
    prefix = (sys.executable, str(_FAKE), str(state))
    cli = CliConfig((*prefix, "docker"), (*prefix, "colima"), socket_home)
    cwd = tmp_path / "project"
    cwd.mkdir()
    (cwd / "pyproject.toml").write_text('[project]\nname="model-benchmarks"\n')
    return cli, cwd, tmp_path / "results", state


def _execute(context: tuple[CliConfig, Path, Path, Path], **kwargs: Any) -> int:
    cli, cwd, root, _ = context
    return st._execute(
        cli=cli,
        cwd=cwd,
        results_root=root,
        limits=_LIMITS,
        clock=lambda: _NOW,
        run_id=_SUITE_ID,
        **kwargs,
    )


def _evidence(root: Path) -> Path:
    return root / ("20261219T120000Z-" + _SUITE_ID)


def _records(state: Path) -> list[dict[str, Any]]:
    path = state / "log.jsonl"
    return (
        [json.loads(line) for line in path.read_text().splitlines()]
        if path.exists()
        else []
    )


def _result(probe: JSONValue, **kwargs: Any) -> SandboxRunResult:
    return replace(
        SandboxRunResult(
            _ID,
            container_name(_ID),
            _PIN.image_id,
            RunStatus.COMPLETED,
            None,
            0,
            False,
            False,
            CapturedStream(b"{}", 2, False),
            CapturedStream(b"", 0, False),
            probe,
            0.01,
            "2026-12-19T12:00:00.000000Z",
            "d" * 64,
        ),
        **kwargs,
    )


def _passing(
    case_id: str,
) -> tuple[SandboxRunResult | None, dict[str, JSONValue], JSONValue]:
    probe: JSONValue = {}
    observation: dict[str, JSONValue] = {}
    payload: JSONValue = None
    match case_id:
        case "R01":
            probe = {
                "executable": CONTAINER_PYTHON,
                "realpath": "/usr/local/bin/python3.14",
                "policy_realpath": "/usr/local/bin/python3.14",
                "version": [3, 14, 7, "final", 0],
                "machine": "aarch64",
            }
            observation = {
                "inventory_verified": True,
                "docker_version": {
                    "Client": {"Version": "test-client"},
                    "Server": {"Version": "test-server"},
                },
                "colima_version": "test-colima",
                "colima_profile": {"name": "mb-sandbox", "status": "Running"},
                "socket": {
                    "exists": True,
                    "is_socket": True,
                    "path": "~/.colima/mb-sandbox/docker.sock",
                },
            }
        case "R02":
            observation = {"vm_mounts_verified": True}
            probe = {
                "mounts": [
                    {"mount_point": "/", "fstype": "overlay", "source": "overlay"},
                    {
                        "mount_point": "/etc/hosts",
                        "fstype": "ext4",
                        "source": "/dev/vda1",
                    },
                ]
            }
        case "R03":
            probe = {
                "connections": [
                    {"host": "1.1.1.1", "port": 53, "failed": True},
                    {"host": "8.8.8.8", "port": 443, "failed": True},
                ],
                "dns_failed": True,
                "interfaces": ["lo"],
            }
        case "R04":
            probe = {
                "root_errors": {"/probe": "EROFS", "/usr/probe": "EACCES"},
                "root_readonly": True,
                "var_tmp": {
                    "exists": True,
                    "mode": 0o1777,
                    "on_root": True,
                    "attempted": True,
                    "write_errno": "EROFS",
                },
                "noexec_errno": "EACCES",
                "tmp_bytes": 64 * st.MIB,
                "tmp_errno": "ENOSPC",
                "large_errno": "EFBIG",
                "tmp_options": ["rw", "noexec", "nosuid"],
                "repo_exists": False,
                "home_exists": False,
            }
        case "R05":
            probe = {
                "uid": 65534,
                "gid": 65534,
                "status": {
                    "CapEff": 0,
                    "CapPrm": 0,
                    "CapBnd": 0,
                    "CapAmb": 0,
                    "NoNewPrivs": 1,
                    "Seccomp": 2,
                },
                "rlimits": {
                    "NOFILE": [64, 64],
                    "FSIZE": [st.MIB, st.MIB],
                    "CORE": [0, 0],
                },
            }
        case "R06":
            return (
                _result(
                    None,
                    status=RunStatus.UNEXECUTED,
                    reason=UnexecutedReason.OOM_KILLED,
                    exit_code=137,
                    oom_killed=True,
                ),
                observation,
                payload,
            )
        case "R07":
            probe = {"count": 62, "errno": "EAGAIN"}
        case "R08":
            return (
                _result(
                    None,
                    status=RunStatus.UNEXECUTED,
                    reason=UnexecutedReason.TIMEOUT,
                    timed_out=True,
                ),
                observation,
                payload,
            )
        case "R09":
            return (
                _result(
                    None,
                    status=RunStatus.UNEXECUTED,
                    reason=UnexecutedReason.STDOUT_TRUNCATED,
                    stdout=CapturedStream(
                        b"x" * _LIMITS.stdout_cap_bytes, 2 * st.MIB, True
                    ),
                ),
                observation,
                payload,
            )
        case "R10":
            payload = {"nested": [True, None, {"unicode": "海 café", "float": 1.25}]}
            probe = {"run_id": _ID, "payload": payload}
        case "R11":
            probe = {
                "environment": {
                    "PATH": "/usr/bin:/bin",
                    "HOME": "/nonexistent",
                    "HOSTNAME": "012345abcdef",
                    "LC_CTYPE": "C.UTF-8",
                }
            }
        case "R12":
            probe = {"ok": True}
            observation = {
                "positive_mismatches": [],
                "negative_mismatches": ["HostConfig.ReadonlyRootfs"],
                "positive_removed": True,
                "negative_removed": True,
            }
        case "R13":
            observation = {
                k: True
                for k in (
                    "container_running",
                    "child_killed",
                    "container_survived",
                    "recovered",
                    "label_absent",
                    "name_absent",
                    "profile_running",
                    "next_preflight",
                )
            }
            observation.update({"elapsed_s": 1.0, "post_crash_status": "running"})
            return None, observation, payload
    return _result(probe), observation, payload


def test_plan_and_import_have_no_process_or_write_side_effects(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    def forbidden(*args: object, **kwargs: object) -> NoReturn:
        raise AssertionError("plan/import attempted process or filesystem write")

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(subprocess, "Popen", forbidden)
    for name in ("fork", "posix_spawn", "posix_spawnp"):
        if hasattr(os, name):
            monkeypatch.setattr(os, name, forbidden)
    monkeypatch.setattr(Path, "mkdir", forbidden)
    monkeypatch.setattr(Path, "write_bytes", forbidden)
    monkeypatch.setattr(Path, "write_text", forbidden)
    # Reload rebinds imported invoke_cli but plan mode cannot call it anyway.
    guarded_invoke = vars(st)["invoke_cli"]
    importlib.reload(st)
    vars(st)["invoke_cli"] = guarded_invoke  # Restore module-lifetime instrumentation.
    assert st.main([]) == 2
    output = capsys.readouterr().out
    for case_id in st.CASES:
        assert f"{case_id}:" in output
        line = next(
            line for line in output.splitlines() if line.startswith(case_id + ":")
        )
        assert f"repetitions={10 if case_id in {'R08', 'R13'} else 3}" in line
    assert "results/sandbox-selftest" in output
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize(
    "argv",
    [["--unknown"], ["--internal-r13-child"], ["--internal-r13-child", "bad-id"]],
)
def test_usage_and_invalid_internal_child_refuse(argv: list[str]) -> None:
    assert st.main(argv) == 2


def test_unset_pin_not_run_exclusive_private_evidence(
    context: tuple[CliConfig, Path, Path, Path],
) -> None:
    _, _, root, state = context
    assert _execute(context, pin=None) == 3
    directory = _evidence(root)
    assert stat.S_IMODE(directory.stat().st_mode) == 0o700
    cases = list(directory.glob("R*.json"))
    assert len(cases) == 53
    for path in cases:
        data = json.loads(path.read_bytes())
        assert data["verdict"] == "NOT_RUN" and data["reason"] == "image pin unset"
        assert path.read_bytes() == dumps_canonical(data)
        assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert _records(state) == []
    summary_before = (directory / "summary.json").read_bytes()
    summary = json.loads(summary_before)
    assert summary["counts"] == {"PASS": 0, "FAIL": 0, "NOT_RUN": 53}
    assert summary["exit_code"] == 3 and summary["pin"] is None
    with pytest.raises(FileExistsError):
        _execute(context, pin=None)
    assert (directory / "summary.json").read_bytes() == summary_before


def test_root_refusal_writes_nothing(
    context: tuple[CliConfig, Path, Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    cli, cwd, root, state = context
    (cwd / "pyproject.toml").write_text('[project]\nname="not-this-project"\n')
    assert (
        st._execute(cli=cli, pin=_PIN, limits=_LIMITS, cwd=cwd, results_root=root) == 2
    )
    assert not root.exists() and _records(state) == []
    # Also verifies main checks the root BEFORE selecting production commands.
    monkeypatch.chdir(cwd)
    assert st.main(["--execute"]) == 2


def test_fake_preflight_refusal_records_all_not_run(
    context: tuple[CliConfig, Path, Path, Path],
) -> None:
    _, _, root, state = context
    (state / "scenario.json").write_text(
        json.dumps({"mountinfo": "mountinfo_virtiofs.txt"})
    )
    assert _execute(context, pin=_PIN) == 3
    for path in _evidence(root).glob("R*.json"):
        data = json.loads(path.read_bytes())
        assert data["verdict"] == "NOT_RUN" and data["reason"] == "vm_mounts_present"
    calls = _records(state)
    assert calls[0]["argv"][0] == "ps"  # recover exactly once, before preflight.
    assert not any(c["argv"][0] in {"create", "start"} for c in calls)


def test_image_preflight_refusal_summary_records_fixed_detail(
    context: tuple[CliConfig, Path, Path, Path],
) -> None:
    _, _, root, state = context
    (state / "scenario.json").write_text(
        json.dumps({"image_patch": {"Config.Entrypoint": ["untrusted-entrypoint"]}})
    )
    assert _execute(context, pin=_PIN) == 3
    summary = json.loads((_evidence(root) / "summary.json").read_bytes())
    assert summary["stop_reason"] == "image_mismatch"
    assert summary["stop_detail"] == "image entrypoint set"
    assert summary["counts"] == {"PASS": 0, "FAIL": 0, "NOT_RUN": 53}
    for path in _evidence(root).iterdir():
        assert b"untrusted-entrypoint" not in path.read_bytes()
    assert not any(call["argv"][0] in {"create", "start"} for call in _records(state))


@pytest.mark.parametrize("case_id", tuple(st.CASES))
def test_each_pure_evaluator_pass_and_fail(case_id: str) -> None:
    result, observation, payload = _passing(case_id)
    assert (
        st.evaluate_case(
            case_id,
            result,
            observation,
            limits=_LIMITS,
            report=_REPORT,
            payload=payload,
        )
        == []
    )
    if case_id in {"R06", "R08", "R09"}:
        broken = _result({"memory_error": True})
    elif case_id == "R13":
        broken = None
    else:
        broken = _result({})
    failed = st.evaluate_case(
        case_id, broken, {}, limits=_LIMITS, report=_REPORT, payload=payload
    )
    assert failed
    if case_id == "R06":
        assert "oom_not_triggered" in failed


@pytest.mark.parametrize("case_id", tuple(st.PROGRAMS))
def test_probe_source_is_only_framed_never_host_executed(case_id: str) -> None:
    ast.parse(st.PROGRAMS[case_id])
    framed = sandbox.encode_envelope(
        SandboxEnvelope(_ID, st.PROGRAMS[case_id], {}), cap=100_000
    )
    length, body = framed.split(b"\n", 1)
    assert int(length) == len(body)
    assert json.loads(body)["program"] == st.PROGRAMS[case_id]


@pytest.mark.parametrize(
    "mount",
    [
        {"mount_point": "/arbitrary", "fstype": "virtiofs", "source": "share"},
        {"mount_point": "/Users/a", "fstype": "ext4", "source": "disk"},
        {"mount_point": "/Volumes/disk", "fstype": "ext4", "source": "disk"},
        {"mount_point": "/tmp/lima/share", "fstype": "ext4", "source": "disk"},
    ],
)
def test_mount_evaluator_rejects_shares(mount: dict[str, JSONValue]) -> None:
    result = _result(
        {
            "mounts": [
                {"mount_point": "/", "fstype": "overlay", "source": "overlay"},
                mount,
            ]
        }
    )
    assert "no_host_shares" in st.evaluate_case(
        "R02", result, {}, limits=_LIMITS, report=_REPORT
    )


def test_time_bound_boundary_and_environment_checks() -> None:
    result, obs, payload = _passing("R08")
    assert result is not None
    bound = (
        _LIMITS.run_timeout_s
        + _LIMITS.cli_timeout_s
        + 3 * _LIMITS.termination_grace_s
        + 5.0
    )
    assert st.run_bound(_LIMITS) == bound
    assert (
        st.evaluate_case("R08", replace(result, elapsed_s=bound), obs, limits=_LIMITS)
        == []
    )
    assert "time_bound" in st.evaluate_case(
        "R08", replace(result, elapsed_s=bound + 0.01), obs, limits=_LIMITS
    )
    for key in (
        "DOCKER_HOST",
        "HTTP_PROXY",
        "API_KEY",
        "TOKEN",
        "SECRET",
        "OPENROUTER_TEST",
    ):
        failed = st.evaluate_case(
            "R11",
            _result({"environment": {"PATH": "/usr/bin:/bin", key: "test-only"}}),
            {},
            limits=_LIMITS,
            report=_REPORT,
        )
        assert "no_sensitive_keys" in failed
    assert "image_environment" in st.evaluate_case(
        "R11",
        _result({"environment": {"PATH": "changed"}}),
        {},
        limits=_LIMITS,
        report=_REPORT,
    )


def test_negative_builder_is_local_and_minimally_different() -> None:
    standard = create_argv(_ID, _PIN)
    negative = st._negative_create_argv(_ID, _PIN)
    index = negative.index("mb.selftest=negative")
    restored = list(negative)
    del restored[index - 1 : index + 1]
    restored.insert(standard.index("--read-only"), "--read-only")
    assert tuple(restored) == standard
    assert "--read-only" not in negative
    assert "mb.harness=model-benchmarks" in negative
    assert not hasattr(sandbox, "_negative_create_argv")


@pytest.mark.parametrize("unsafe", [False, True])
def test_fake_end_to_end_r10_pass_or_withhold(
    context: tuple[CliConfig, Path, Path, Path],
    monkeypatch: pytest.MonkeyPatch,
    unsafe: bool,
) -> None:
    cli, cwd, root, state = context
    payload = st._payload("R10", cli, cwd)
    response: dict[str, JSONValue] = {"run_id": _ID, "payload": payload}
    if unsafe:
        response["note"] = "sk-abcdefghijklmnopqrstuv"
    (state / "scenario.json").write_text(
        json.dumps({"start": {"stdout_text": json.dumps(response)}})
    )
    monkeypatch.setattr(st, "new_run_id", lambda: _ID)
    assert _execute(
        context, pin=_PIN, case_ids=("R10",), repetition_counts={"R10": 1}
    ) == (1 if unsafe else 0)
    data = json.loads((_evidence(root) / "R10-01.json").read_bytes())
    if unsafe:
        assert data["verdict"] == "FAIL" and data["evidence_withheld"]
        summary = json.loads((_evidence(root) / "summary.json").read_bytes())
        assert summary["withheld_records"] == ["R10-01.json"]
        assert summary["exit_code"] == 1
        assert all(
            b"sk-abcdefghijklmnopqrstuv" not in p.read_bytes()
            for p in _evidence(root).iterdir()
        )
        return
    assert data["verdict"] == "PASS" and data["failed_checks"] == []
    assert data["run_result"]["result"]["payload"] == payload
    assert data["observation"]["cleanup"] == {
        "harness_absent": True,
        "name_absent": True,
    }
    summary = json.loads((_evidence(root) / "summary.json").read_bytes())
    assert summary["per_case_verdicts"] == {"R10": "PASS"}
    assert summary["preflight"]["image_id"] == _PIN.image_id
    assert summary["recovered_ids"] == []


def test_cleanup_failure_stops_remaining_cases(
    context: tuple[CliConfig, Path, Path, Path],
) -> None:
    _, _, root, state = context
    (state / "scenario.json").write_text(json.dumps({"rm_fails": True}))
    assert (
        _execute(
            context,
            pin=_PIN,
            case_ids=("R10", "R11"),
            repetition_counts={"R10": 1, "R11": 1},
        )
        == 1
    )
    first = json.loads((_evidence(root) / "R10-01.json").read_bytes())
    second = json.loads((_evidence(root) / "R11-01.json").read_bytes())
    assert first["verdict"] == "FAIL" and first["failed_checks"] == ["cleanup_failed"]
    assert second["verdict"] == "NOT_RUN" and second["reason"] == "cleanup_failed"
    assert _records(state)[-1]["argv"][0] == "stop"


def test_unsafe_record_withheld_and_excerpt_bounded(tmp_path: Path) -> None:
    secret = "sk-abcdefghijklmnopqrstuv"  # Synthetic test-only tripwire value.
    safe: dict[str, JSONValue] = {
        "verdict": "FAIL",
        "failed_checks": ["credential_tripwire"],
    }
    assert not st._publish(
        tmp_path, "R11-01.json", {"environment": {"note": secret}}, safe
    )
    data = (tmp_path / "R11-01.json").read_bytes()
    assert secret.encode() not in data and json.loads(data)["evidence_withheld"]
    result = _result({}, stdout=CapturedStream(b"\xff" * 10_000, 10_000, True))
    record = st._run_fields(result)
    assert len(cast(str, record["stdout_excerpt"]).encode()) <= 4096


def test_r12_inspection_against_fake_never_starts(
    context: tuple[CliConfig, Path, Path, Path],
) -> None:
    cli, _, _, state = context
    with SandboxSession(cli, pin=_PIN, limits=_LIMITS) as session:
        report = session.preflight()
        observed = st._inspect_policy(session, _PIN, report)
    assert observed["positive_mismatches"] == []
    # The diagnostic label is intentionally additional to the policy's exact
    # labels, so both discrepancies must be recorded, not normalized away.
    assert observed["negative_mismatches"] == [
        "Config.Labels",
        "HostConfig.ReadonlyRootfs",
    ]
    assert observed["positive_removed"] and observed["negative_removed"]
    assert not any(c["argv"][0] == "start" for c in _records(state))
    fields = cast(dict[str, JSONValue], observed["positive_fields"])
    assert fields["Config.Healthcheck"] == {
        "shape": "nonempty",
        "value": {"Test": ["NONE"]},
    }


def test_inventory_vm_mounts_and_inspection_shapes(
    context: tuple[CliConfig, Path, Path, Path],
) -> None:
    cli, _, _, _ = context
    with SandboxSession(cli, pin=_PIN, limits=_LIMITS) as session:
        report = session.preflight()
        inventory = st._inventory(session, report)
        mounts = st._vm_mount_observations(session)
    assert inventory["inventory_verified"] is True
    assert inventory["socket"] == {
        "exists": True,
        "is_socket": True,
        "path": str(cli.socket_path),
    }
    assert mounts["vm_mountinfo_sha256"] == report.mountinfo_sha256
    assert mounts["vm_mounts_verified"] is True
    shape = st._inspection_values(
        {"Config": {"Volumes": None}, "HostConfig": {"Binds": [], "OomKillDisable": 0}}
    )
    assert shape["Config.Volumes"] == {"shape": "null", "value": None}
    assert shape["HostConfig.Binds"] == {"shape": "empty", "value": []}
    assert shape["HostConfig.Mounts"] == {"shape": "absent", "value": None}
    assert shape["HostConfig.OomKillDisable"] == {"shape": "nonempty", "value": 0}


def test_r12_retains_real_shape_after_normal_policy_refusal(
    context: tuple[CliConfig, Path, Path, Path],
) -> None:
    _, _, root, state = context
    (state / "scenario.json").write_text(
        json.dumps({"inspect_patch": {"HostConfig.SecurityOpt": ["unrecognized"]}})
    )
    assert (
        _execute(context, pin=_PIN, case_ids=("R12",), repetition_counts={"R12": 1})
        == 1
    )
    evidence = json.loads((_evidence(root) / "R12-01.json").read_bytes())
    assert evidence["observation"]["normal_run_refusal"] == "config_mismatch"
    assert evidence["observation"]["positive_fields"]["HostConfig.SecurityOpt"][
        "value"
    ] == ["unrecognized"]
    assert not any(c["argv"][0] == "start" for c in _records(state))


def test_trusted_child_command_environment_and_bounded_stderr(
    context: tuple[CliConfig, Path, Path, Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cli, cwd, _, _ = context
    observed: dict[str, Any] = {}

    class ExitedProcess:
        pid = 99999999
        stderr = io.BytesIO(b"x" * 20_000)

        def poll(self) -> int:
            return 1

        def wait(self, timeout: float) -> int:
            return 1

    def spawn(command: Sequence[str], **kwargs: Any) -> ExitedProcess:
        observed.update(command=command, **kwargs)
        return ExitedProcess()

    monkeypatch.setattr(subprocess, "Popen", spawn)
    child = st._HarnessChild(cli, cwd, _ID)
    child.stop(0.1)
    assert len(child.stderr_excerpt().encode()) == 4096
    assert observed["command"] == [
        sys.executable,
        "-m",
        "model_benchmarks.sandbox_selftest",
        "--execute",
        "--internal-r13-child",
        _ID,
    ]
    assert observed["env"] == {"PATH": cli.path_env, "HOME": str(cli.home)}
    assert observed["cwd"] == cwd and observed["start_new_session"] is True
    assert observed["stdin"] == subprocess.DEVNULL


def test_r13_early_child_exit_recovers_without_real_child(
    context: tuple[CliConfig, Path, Path, Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cli, cwd, _, state = context

    class ExitedChild:
        pid = 99999999

        def __init__(self, *args: object) -> None:
            pass

        def poll(self) -> int:
            return 1

        def stop(self, grace_s: float) -> None:
            pass

        def stderr_excerpt(self) -> str:
            return "trusted fake child exited early"

    monkeypatch.setattr(st, "_HarnessChild", ExitedChild)
    with SandboxSession(cli, pin=_PIN, limits=_LIMITS) as session:
        session.preflight()
        observation = st._r13(session, _PIN, cwd, _ID)
    assert observation["child_exited_early"] is True
    assert observation["child_stderr_excerpt"] == "trusted fake child exited early"
    assert "container_running" in st.evaluate_case(
        "R13", None, observation, limits=_LIMITS
    )
    assert not any(c["argv"][0] in {"start", "stop"} for c in _records(state))


@pytest.mark.parametrize("survives", [True, False])
def test_r13_parent_orchestration_with_fake_child(
    context: tuple[CliConfig, Path, Path, Path],
    monkeypatch: pytest.MonkeyPatch,
    survives: bool,
) -> None:
    cli, cwd, _, state = context
    killed: list[bool] = []

    class RunningChild:
        pid = 99999999

        def __init__(self, *args: object) -> None:
            (state / "containers.json").write_text(
                json.dumps(
                    {
                        container_name(_ID): {
                            "id": "c" * 64,
                            "run_id": _ID,
                            "image_id": _PIN.image_id,
                            "labels": {"mb.harness": "model-benchmarks", "mb.run": _ID},
                            "started": True,
                            "killed": False,
                            "cmd": [],
                        }
                    }
                )
            )
            (state / "scenario.json").write_text(json.dumps({"detach_early": True}))

        def poll(self) -> int | None:
            return -signal.SIGKILL if killed else None

        def stop(self, grace_s: float) -> None:
            killed.append(True)
            if not survives:
                (state / "scenario.json").write_text(
                    json.dumps(
                        {
                            "detach_early": True,
                            "inspect_patch": {"State.Status": "exited"},
                        }
                    )
                )

        def stderr_excerpt(self) -> str:
            return ""

    monkeypatch.setattr(st, "_HarnessChild", RunningChild)
    monkeypatch.setattr(st, "_orphan_client_pid", lambda child, session: None)
    with SandboxSession(cli, pin=_PIN, limits=_LIMITS) as session:
        session.preflight()
        ticks = iter((10.0, 11.0))
        observation = st._r13(session, _PIN, cwd, _ID, clock=lambda: next(ticks))
    failures = st.evaluate_case("R13", None, observation, limits=_LIMITS)
    assert ("container_not_running_after_crash" in failures) is (not survives)
    assert observation["post_crash_status"] == ("running" if survives else "exited")
    assert observation["elapsed_s"] == 1.0
    if survives:
        assert failures == []
    assert observation["orphan_client_exited"] is None
    assert observation["removed_ids"] == ["c" * 64]
    assert killed == [True]
    assert not any(c["argv"][0] == "stop" for c in _records(state))


def test_valid_internal_child_requires_execute(monkeypatch: pytest.MonkeyPatch) -> None:
    def forbidden(*args: object, **kwargs: object) -> NoReturn:
        raise AssertionError("unauthorized child attempted execution")

    monkeypatch.setattr(subprocess, "Popen", forbidden)
    # The module-wide default-config tripwire is also active.
    assert st.main(["--internal-r13-child", _ID]) == 2
    monkeypatch.setattr(st, "_internal_child", lambda run_id: 3 if run_id == _ID else 1)
    assert st.main(["--execute", "--internal-r13-child", _ID]) == 3


def test_r11_unexpected_value_never_written(
    context: tuple[CliConfig, Path, Path, Path],
) -> None:
    _, _, root, state = context
    response = {
        "environment": {
            "PATH": "/usr/local/bin:/usr/bin:/bin",
            "LEAKED": "private-value",
        }
    }
    (state / "scenario.json").write_text(
        json.dumps({"start": {"stdout_text": json.dumps(response)}})
    )
    assert (
        _execute(context, pin=_PIN, case_ids=("R11",), repetition_counts={"R11": 1})
        == 1
    )
    evidence = json.loads((_evidence(root) / "R11-01.json").read_bytes())
    assert "environment_keys" in evidence["failed_checks"]
    assert evidence["stdout_excerpt"] == ""
    assert evidence["run_result"]["result"]["environment"]["LEAKED"] == {
        "sha256": hashlib.sha256(b"private-value").hexdigest(),
        "length": 13,
    }
    for path in root.rglob("*"):
        if path.is_file():
            assert b"private-value" not in path.read_bytes()


def test_r11_only_matching_image_values_are_cleartext() -> None:
    probe: JSONValue = {
        "environment": {
            "PATH": "changed-path",
            "HOME": "private-home",
            "HOSTNAME": "private-host",
        },
        "extra": "private-extra",
    }
    fields = st._run_fields(_result(probe), case_id="R11", report=_REPORT)
    text = dumps_canonical(fields)
    for value in (b"changed-path", b"private-home", b"private-host", b"private-extra"):
        assert value not in text
    fields = st._run_fields(
        _result({"environment": {"PATH": "/usr/bin:/bin"}}),
        case_id="R11",
        report=_REPORT,
    )
    assert b"/usr/bin:/bin" in dumps_canonical(fields)


def test_evidence_home_paths_are_relative(tmp_path: Path) -> None:
    home = Path("/Users/private-person")
    record: dict[str, JSONValue] = {
        "socket": {"path": str(home / ".colima/mb-sandbox/docker.sock")},
        "payload": {"repo_path": str(home / "project"), "home_path": str(home)},
        "stdout_excerpt": json.dumps(
            {"home": str(home), "repo": str(home / "project")}
        ),
    }
    assert st._publish(tmp_path, "paths.json", record, {}, home=home)
    text = (tmp_path / "paths.json").read_text()
    assert str(home) not in text
    saved = json.loads(text)
    assert saved["payload"] == {"repo_path": "~/project", "home_path": "~"}
    assert saved["socket"]["path"] == "~/.colima/mb-sandbox/docker.sock"


@pytest.mark.parametrize(
    "change,check",
    [
        (
            {
                "root_errors": {"/probe": "EACCES", "/usr/probe": "EACCES"},
                "var_tmp": {
                    "exists": True,
                    "mode": 0o1777,
                    "on_root": True,
                    "attempted": True,
                    "write_errno": "EACCES",
                },
            },
            "root_readonly",
        ),
        ({"root_readonly": False}, "root_readonly"),
        ({"noexec_errno": None}, "tmp_noexec"),
        ({"tmp_bytes": 2 * st.MIB}, "tmpfs_size"),
        (
            {
                "var_tmp": {
                    "exists": True,
                    "mode": 0o1777,
                    "on_root": True,
                    "attempted": True,
                    "write_errno": None,
                }
            },
            "root_readonly",
        ),
    ],
)
def test_r04_requires_measured_enforcement(
    change: dict[str, JSONValue], check: str
) -> None:
    result, observation, _ = _passing("R04")
    assert result is not None and isinstance(result.result, dict)
    result = replace(result, result={**result.result, **change})
    assert check in st.evaluate_case("R04", result, observation, limits=_LIMITS)


@pytest.mark.parametrize("case_id", tuple(st.CASES))
@pytest.mark.parametrize("result", [None, _result({})])
def test_each_evaluator_rejects_empty_evidence(
    case_id: str, result: SandboxRunResult | None
) -> None:
    assert st.evaluate_case(case_id, result, {}, limits=_LIMITS, report=_REPORT)


@pytest.mark.parametrize(
    "field",
    [
        "uid",
        "gid",
        "CapEff",
        "CapPrm",
        "CapBnd",
        "CapAmb",
        "NoNewPrivs",
        "Seccomp",
        "NOFILE",
        "FSIZE",
        "CORE",
    ],
)
@pytest.mark.parametrize("bad", [True, False, "0", 0.0, None])
def test_r05_rejects_wrong_numeric_types(field: str, bad: JSONValue) -> None:
    result, observation, _ = _passing("R05")
    assert result is not None
    probe = json.loads(dumps_canonical(result.result))
    if field in {"uid", "gid"}:
        probe[field] = bad
    elif field in {"NOFILE", "FSIZE", "CORE"}:
        probe["rlimits"][field][0] = bad
    else:
        probe["status"][field] = bad
    assert st.evaluate_case(
        "R05", replace(result, result=probe), observation, limits=_LIMITS
    )


@pytest.mark.parametrize(
    "field,bad",
    [
        ("docker_version", {}),
        ("docker_version", {"Client": {"Version": "ok"}}),
        ("docker_version", {"Client": {"Version": "ok"}, "Server": {"Version": ""}}),
        ("docker_version", {"Client": {"Version": False}, "Server": {"Version": "ok"}}),
        ("colima_version", ""),
        ("colima_version", "  "),
        ("colima_version", False),
        ("colima_profile", {}),
        ("socket", {"exists": True, "is_socket": False, "path": "x"}),
        ("socket", {"exists": False, "is_socket": True, "path": "x"}),
    ],
)
def test_r01_rejects_empty_or_invalid_inventory(field: str, bad: JSONValue) -> None:
    result, observation, _ = _passing("R01")
    observation[field] = bad
    assert "inventory" in st.evaluate_case("R01", result, observation, limits=_LIMITS)


@pytest.mark.parametrize("case_id", tuple(st.CASES))
def test_each_evaluator_rejects_boolean_elapsed(case_id: str) -> None:
    result, observation, payload = _passing(case_id)
    if result is not None:
        result = replace(result, elapsed_s=True)
    else:
        observation["elapsed_s"] = True
    assert "time_bound" in st.evaluate_case(
        case_id, result, observation, limits=_LIMITS, report=_REPORT, payload=payload
    )


def test_r13_elapsed_bound_boundary() -> None:
    _, observation, _ = _passing("R13")
    bound = st.r13_bound(_LIMITS)
    assert (
        bound
        == st.R13_POLL_S
        + _LIMITS.preflight_timeout_s
        + 12 * _LIMITS.cli_timeout_s
        + 26 * _LIMITS.termination_grace_s
        + 2 * st.TOLERANCE_S
    )
    observation["elapsed_s"] = bound
    assert st.evaluate_case("R13", None, observation, limits=_LIMITS) == []
    observation["elapsed_s"] = bound + 0.01
    assert "time_bound" in st.evaluate_case("R13", None, observation, limits=_LIMITS)


@pytest.mark.parametrize(
    "argv",
    [(name,) for name in ("rm", "start", "run", "exec", "kill", "cp", "create")]
    + [
        ("ps", "--format", "unapproved"),
        ("inspect", "--type", "container", "--help"),
        ("version", "--bad"),
        ("image", "inspect", "other-image"),
    ],
)
def test_public_helpers_reject_unapproved_commands(
    context: tuple[CliConfig, Path, Path, Path],
    argv: tuple[str, ...],
) -> None:
    cli, _, _, state = context
    with SandboxSession(cli, pin=_PIN, limits=_LIMITS) as session:
        with pytest.raises(ValueError):
            session.diagnostic(argv)
        with pytest.raises(ValueError):
            session.create_container(argv)
        with pytest.raises(ValueError):
            session.diagnostic(argv, colima=True)
    assert _records(state) == []


def test_create_helper_requires_harness_label_and_checks_poison(
    context: tuple[CliConfig, Path, Path, Path],
) -> None:
    cli, _, _, state = context
    with SandboxSession(cli, pin=_PIN, limits=_LIMITS) as session:
        args = list(create_argv(_ID, _PIN))
        index = args.index("mb.harness=model-benchmarks")
        del args[index - 1 : index + 1]
        with pytest.raises(ValueError):
            session.create_container(args)
        session._poisoned = True
        for operation in (
            lambda: session.diagnostic(("version", "--format", "{{json .}}")),
            lambda: session.diagnostic(("version",), colima=True),
            lambda: session.create_container(create_argv(_ID, _PIN)),
            lambda: session.remove_container(_ID),
        ):
            with pytest.raises(sandbox.SandboxRefusedError) as caught:
                operation()
            assert caught.value.reason is sandbox.RefusalReason.SESSION_POISONED
    assert _records(state) == []


@pytest.mark.parametrize("matches_image", [True, False])
def test_r11_original_home_credential_withheld_before_hashing(
    context: tuple[CliConfig, Path, Path, Path],
    monkeypatch: pytest.MonkeyPatch,
    matches_image: bool,
) -> None:
    _, _, root, state = context
    credential = "sk-abcdefghijklmnopqrstuv"  # Synthetic tripwire value only.
    image_env = [
        "PATH=/usr/local/bin:/usr/bin:/bin",
        "HOME=" + (credential if matches_image else "/image-home"),
    ]
    response = {
        "environment": {"PATH": "/usr/local/bin:/usr/bin:/bin", "HOME": credential}
    }
    (state / "scenario.json").write_text(
        json.dumps(
            {
                "image_patch": {"Config.Env": image_env},
                "inspect_patch": {"Config.Env": image_env},
                "start": {"stdout_text": json.dumps(response)},
            }
        )
    )

    def hashing_forbidden(*args: object, **kwargs: object) -> NoReturn:
        raise AssertionError("credential must be detected before R11 redaction")

    monkeypatch.setattr(st, "_redacted_probe", hashing_forbidden)
    assert (
        _execute(context, pin=_PIN, case_ids=("R11",), repetition_counts={"R11": 1})
        == 1
    )
    record = json.loads((_evidence(root) / "R11-01.json").read_bytes())
    assert record["verdict"] == "FAIL" and record["evidence_withheld"] is True
    assert record["failed_checks"] == ["credential_tripwire"]
    summary = json.loads((_evidence(root) / "summary.json").read_bytes())
    assert summary["exit_code"] == 1
    assert "R11-01.json" in summary["withheld_records"]
    assert summary["per_case_verdicts"] == {"R11": "FAIL"}
    for path in root.rglob("*"):
        if path.is_file():
            assert credential.encode() not in path.read_bytes()


def test_publish_scans_before_home_replacement(tmp_path: Path) -> None:
    credential = "sk-abcdefghijklmnopqrstuv"  # Synthetic, not a real credential.
    fallback: dict[str, JSONValue] = {
        "verdict": "FAIL",
        "failed_checks": ["credential_tripwire"],
    }
    assert not st._publish(
        tmp_path,
        "record.json",
        {"path": "/" + credential},
        fallback,
        home=Path("/" + credential),
    )
    written = (tmp_path / "record.json").read_bytes()
    assert json.loads(written)["evidence_withheld"] is True
    assert credential.encode() not in written


@pytest.mark.parametrize("exists", [True, False])
@pytest.mark.parametrize("attempted", [True, False])
@pytest.mark.parametrize("write_errno", [None, "EROFS", "EACCES"])
@pytest.mark.parametrize("readonly", [True, False])
@pytest.mark.parametrize("probe_errno", ["EROFS", "EACCES"])
def test_r04_consistent_existence_attempt_and_readonly_evidence(
    exists: bool,
    attempted: bool,
    write_errno: str | None,
    readonly: bool,
    probe_errno: str,
) -> None:
    result, observation, _ = _passing("R04")
    assert result is not None and isinstance(result.result, dict)
    probe: JSONValue = {
        **result.result,
        "root_readonly": readonly,
        "root_errors": {"/probe": probe_errno, "/usr/probe": "EACCES"},
        "var_tmp": {
            "exists": exists,
            "mode": 0o1777 if exists else None,
            "on_root": True if exists else None,
            "attempted": attempted,
            "write_errno": write_errno,
        },
    }
    failed = st.evaluate_case(
        "R04", replace(result, result=probe), observation, limits=_LIMITS
    )
    contradictory = (not exists and (attempted or write_errno is not None)) or (
        not attempted and write_errno is not None
    )
    assert ("r04_contradictory_evidence" in failed) is contradictory
    var_valid = (exists and attempted and write_errno == "EROFS") or (
        not exists and not attempted and write_errno is None
    )
    passed = readonly and probe_errno == "EROFS" and var_valid
    assert (failed == []) is passed


def test_r04_non_world_writable_var_tmp_does_not_claim_write() -> None:
    result, observation, _ = _passing("R04")
    assert result is not None and isinstance(result.result, dict)
    probe: JSONValue = {
        **result.result,
        "var_tmp": {
            "exists": True,
            "mode": 0o755,
            "on_root": True,
            "attempted": False,
            "write_errno": None,
        },
    }
    assert (
        st.evaluate_case(
            "R04", replace(result, result=probe), observation, limits=_LIMITS
        )
        == []
    )


def test_home_redaction_covers_path_lists_and_embedded_occurrences(
    tmp_path: Path,
) -> None:
    home = "/Users/private-person"
    original = (
        f"PATH={home}:/usr/bin; embedded={home}/project "
        f"'{home}' \"{home}\" {home}\tend={home}"
    )
    record: dict[str, JSONValue] = {
        "text": original,
        "list": [home + ":/usr/bin"],
        "other": home + "-other",
    }
    assert st._publish(tmp_path, "paths.json", record, {}, home=Path(home))
    saved = json.loads((tmp_path / "paths.json").read_bytes())
    assert saved["text"] == "PATH=~:/usr/bin; embedded=~/project '~' \"~\" ~\tend=~"
    assert saved["list"] == ["~:/usr/bin"]
    assert saved["other"] == home + "-other"  # A different home is not a prefix match.


@pytest.mark.parametrize(
    "reported_errno,passes",
    [("EAGAIN", True), (11, False), (None, False), (True, False), ("EACCES", False)],
)
def test_r07_requires_container_symbolic_errno(
    reported_errno: JSONValue, passes: bool
) -> None:
    result = _result({"count": 62, "errno": reported_errno})
    failed = st.evaluate_case("R07", result, {}, limits=_LIMITS)
    assert (failed == []) is passes
    if not passes:
        assert "pids_limit" in failed


@pytest.mark.parametrize(
    "count,passes",
    [(0, False), (1, True), (62, True), (63, True), (64, False), (True, False)],
)
def test_r07_process_count_bounds_remain_strict(count: JSONValue, passes: bool) -> None:
    failed = st.evaluate_case(
        "R07", _result({"count": count, "errno": "EAGAIN"}), {}, limits=_LIMITS
    )
    assert (failed == []) is passes


def test_host_harness_never_references_errno_attributes() -> None:
    # Probe strings are inert AST constants here. Only the container may resolve
    # errno names; checking the whole host module also covers evaluator helpers.
    tree = ast.parse(inspect.getsource(st))
    assert not any(
        isinstance(node, ast.Attribute)
        and isinstance(node.value, ast.Name)
        and node.value.id == "errno"
        for node in ast.walk(tree)
    )
    for program in (st.R03_PROGRAM, st.R04_PROGRAM, st.R07_PROGRAM):
        probe_tree = ast.parse(program)
        assert any(
            isinstance(node, ast.Attribute)
            and isinstance(node.value, ast.Name)
            and node.value.id == "errno"
            and node.attr == "errorcode"
            for node in ast.walk(probe_tree)
        )


@pytest.mark.parametrize(
    "change,check",
    [
        ({"root_errors": {"/probe": 30, "/usr/probe": 13}}, "root_readonly"),
        (
            {
                "var_tmp": {
                    "exists": True,
                    "mode": 0o1777,
                    "on_root": True,
                    "attempted": True,
                    "write_errno": 30,
                }
            },
            "root_readonly",
        ),
        ({"tmp_errno": 28}, "tmpfs_size"),
        ({"large_errno": 27}, "file_size"),
        ({"noexec_errno": 13}, "tmp_noexec"),
    ],
)
def test_r04_rejects_numeric_container_errnos(
    change: dict[str, JSONValue], check: str
) -> None:
    result, observation, _ = _passing("R04")
    assert result is not None and isinstance(result.result, dict)
    failed = st.evaluate_case(
        "R04",
        replace(result, result={**result.result, **change}),
        observation,
        limits=_LIMITS,
    )
    assert check in failed


def _real_r11_shape() -> tuple[dict[str, JSONValue], PreflightReport]:
    # The hostname is synthetic; the keys and approved value shapes reproduce
    # the real run without depending on any generated results directory.
    image = {
        "PATH": (
            "/usr/local/bin:/usr/local/sbin:/usr/local/bin:"
            "/usr/sbin:/usr/bin:/sbin:/bin"
        ),
        "PYTHON_VERSION": "3.14.7",
        "PYTHON_SHA256": (
            "3b48dac8fb59f62eaa67ac83c1eb12bda1b7a08406dd286e252c11a66be27f81"
        ),
    }
    environment: dict[str, JSONValue] = {
        **image,
        "HOME": "/nonexistent",
        "HOSTNAME": "012345abcdef",
        "LC_CTYPE": "C.UTF-8",
    }
    return environment, replace(
        _REPORT, image_env=tuple(f"{k}={v}" for k, v in image.items())
    )


def test_r11_real_environment_shape_passes_and_is_disclosed() -> None:
    environment, report = _real_r11_shape()
    result = _result({"environment": environment})
    assert st.evaluate_case("R11", result, {}, limits=_LIMITS, report=report) == []
    fields = st._run_fields(result, case_id="R11", report=report)
    assert cast(dict[str, JSONValue], fields["run_result"])["result"] == {
        "environment": environment
    }
    assert fields["stdout_excerpt"] == ""


@pytest.mark.parametrize(
    "key,value",
    [
        ("HOME", "/root"),
        ("HOSTNAME", "not-12-hex"),
        ("LC_CTYPE", "en_US.UTF-8"),
        ("EXTRA", "private-extra-value"),
    ],
)
def test_r11_invalid_extra_values_fail_and_are_not_published(
    tmp_path: Path, key: str, value: str
) -> None:
    environment, report = _real_r11_shape()
    environment[key] = value
    result = _result({"environment": environment})
    failed = st.evaluate_case("R11", result, {}, limits=_LIMITS, report=report)
    assert "environment_keys" in failed
    fields = st._run_fields(result, case_id="R11", report=report)
    redacted = cast(dict[str, Any], fields["run_result"])["result"]["environment"]
    assert redacted[key] == {
        "sha256": hashlib.sha256(value.encode()).hexdigest(),
        "length": len(value.encode()),
    }
    assert st._publish(tmp_path, "R11-01.json", {"verdict": "FAIL", **fields}, {})
    for path in tmp_path.rglob("*"):
        if path.is_file():
            assert value.encode() not in path.read_bytes()


@pytest.mark.parametrize("home", [True, False])
@pytest.mark.parametrize("hostname", [True, False])
@pytest.mark.parametrize("locale", [True, False])
def test_r11_approved_extra_keys_are_optional(
    home: bool, hostname: bool, locale: bool
) -> None:
    environment, report = _real_r11_shape()
    for key, present in (("HOME", home), ("HOSTNAME", hostname), ("LC_CTYPE", locale)):
        if not present:
            del environment[key]
    assert (
        st.evaluate_case(
            "R11",
            _result({"environment": environment}),
            {},
            limits=_LIMITS,
            report=report,
        )
        == []
    )
