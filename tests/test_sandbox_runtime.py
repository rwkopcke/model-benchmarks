"""Hermetic runtime tests: only trusted fixture programs run on the host."""

import hashlib
import json
import os
import stat
import subprocess
import sys
import tempfile
from collections.abc import Callable, Iterator, Sequence
from dataclasses import replace
from pathlib import Path
from typing import Any, cast

import pytest

from model_benchmarks import sandbox_runtime as runtime
from model_benchmarks.sandbox import (
    BOOTSTRAP_SOURCE,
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
from model_benchmarks.sandbox_runtime import (
    MountEntry,
    PreflightReport,
    SandboxSession,
    compare_container_config,
    host_share_mounts,
    parse_mountinfo,
)

_FIXTURES = Path(__file__).parent / "fixtures" / "sandbox"
_FAKE = (_FIXTURES / "fake_cli.py").resolve()
_PIN = ImagePin("sha256:" + "a" * 64, "python@sha256:" + "b" * 64)
_RUN_ID = "1" * 32
_NAME = container_name(_RUN_ID)
_EXPECTED_NAME_PS = (
    "ps",
    "-a",
    "-q",
    "--no-trunc",
    "--filter",
    "name=^mb-11111111111111111111111111111111$",
)
_HARNESS = "mb.harness=model-benchmarks"
_LIMITS = SandboxLimits(
    run_timeout_s=0.5,
    termination_grace_s=0.2,
    cli_timeout_s=2,
    preflight_timeout_s=5,
    stdout_cap_bytes=256,
    stderr_cap_bytes=256,
)


@pytest.fixture(scope="module", autouse=True)
def only_explicit_fake_commands() -> Iterator[Callable[..., CliOutcome]]:
    original = invoke_cli

    def forbidden_default(cls: type[CliConfig]) -> CliConfig:
        raise AssertionError("host defaults must never be consulted")

    def checked(
        command: Sequence[str], args: Sequence[str], **kwargs: Any
    ) -> CliOutcome:
        assert tuple(command[:2]) == (sys.executable, str(_FAKE))
        assert command[-1] in {"docker", "colima"}
        return original(command, args, **kwargs)

    with pytest.MonkeyPatch.context() as patches:
        patches.setattr(CliConfig, "default", classmethod(forbidden_default))
        patches.setattr(runtime, "invoke_cli", checked)
        yield checked


@pytest.fixture(scope="module")
def socket_home() -> Iterator[Path]:
    # Explicitly approved trusted subprocess: the in-process guard blocks AF_UNIX.
    # This script only binds and closes a local socket; it never accepts/connects.
    script = (
        "import socket,sys; s=socket.socket(socket.AF_UNIX); "
        "s.bind(sys.argv[1]); s.close()"
    )
    with tempfile.TemporaryDirectory(prefix="mb-", dir="/tmp") as directory:
        home = Path(directory)
        socket_path = home / ".colima/mb-sandbox/docker.sock"
        socket_path.parent.mkdir(parents=True)
        assert len(os.fsencode(socket_path)) < 104
        subprocess.run(
            [sys.executable, "-c", script, str(socket_path)],
            check=True,
            timeout=2,
            env={"PATH": "/usr/bin:/bin"},
            stdin=subprocess.DEVNULL,
            capture_output=True,
        )
        assert stat.S_ISSOCK(socket_path.lstat().st_mode)
        try:
            yield home
        finally:
            socket_path.unlink()


def cli_for(state: Path, home: Path) -> CliConfig:
    prefix = (sys.executable, str(_FAKE), str(state))
    return CliConfig((*prefix, "docker"), (*prefix, "colima"), home)


def scenario(state: Path, **values: object) -> None:
    (state / "scenario.json").write_text(json.dumps(values))


def records(state: Path) -> list[dict[str, object]]:
    path = state / "log.jsonl"
    return (
        []
        if not path.exists()
        else [
            cast(dict[str, object], json.loads(line))
            for line in path.read_text().splitlines()
        ]
    )


def events(state: Path) -> list[tuple[str, tuple[str, ...]]]:
    return [
        (cast(str, item["tool"]), tuple(cast(list[str], item["argv"])))
        for item in records(state)
    ]


def envelope() -> SandboxEnvelope:
    return SandboxEnvelope(_RUN_ID, "pass", {"input": 1})


@pytest.fixture
def session(tmp_path: Path, socket_home: Path) -> Iterator[SandboxSession]:
    with SandboxSession(
        cli_for(tmp_path, socket_home), pin=_PIN, limits=_LIMITS
    ) as value:
        yield value


@pytest.fixture(scope="module")
def ready(
    tmp_path_factory: pytest.TempPathFactory,
    socket_home: Path,
) -> Iterator[tuple[SandboxSession, Path, PreflightReport]]:
    state = tmp_path_factory.mktemp("sandbox-ready")
    with SandboxSession(cli_for(state, socket_home), pin=_PIN, limits=_LIMITS) as value:
        report = value.preflight()
        yield value, state, report


@pytest.fixture
def prepared(
    ready: tuple[SandboxSession, Path, PreflightReport],
) -> tuple[SandboxSession, Path, PreflightReport]:
    value, state, report = ready
    scenario(state)
    (state / "log.jsonl").unlink(missing_ok=True)
    return value, state, report


def preflight_events(home: Path) -> list[tuple[str, tuple[str, ...]]]:
    return [
        ("colima", colima_list_argv()),
        ("colima", colima_mounts_argv("mb-sandbox")),
        ("docker", info_argv()),
        ("docker", image_inspect_argv(_PIN.image_id)),
        ("docker", ps_label_argv(_HARNESS)),
    ]


@pytest.mark.parametrize("timeout", [False, True])
def test_s01b_exact_success_and_timeout_sequence(
    session: SandboxSession,
    tmp_path: Path,
    timeout: bool,
) -> None:
    scenario(tmp_path, start={"hang": timeout})
    result = session.run(envelope())
    expected = [
        *preflight_events(session.cli.home),
        ("docker", ps_label_argv(_HARNESS)),
        ("docker", create_argv(_RUN_ID, _PIN)),
        ("docker", inspect_argv(_NAME)),
        ("docker", start_argv(_NAME)),
    ]
    if timeout:
        expected.append(("docker", kill_argv(_NAME)))
    expected.extend(
        [
            ("docker", inspect_argv(_NAME)),
            ("docker", rm_argv(_NAME)),
            ("docker", ps_label_argv("mb.run=" + _RUN_ID)),
            ("docker", _EXPECTED_NAME_PS),
        ]
    )
    assert events(tmp_path) == expected
    assert result.reason is (UnexecutedReason.TIMEOUT if timeout else None)
    assert result.status is (RunStatus.UNEXECUTED if timeout else RunStatus.COMPLETED)
    # Callback may consume cli_timeout_s; 3 grace periods cover supervision.
    # Slack also covers trusted create/inspect/remove/list subprocess overhead.
    assert (
        result.envelope_sha256
        == hashlib.sha256(
            encode_envelope(envelope(), cap=_LIMITS.envelope_cap_bytes)
        ).hexdigest()
    )
    assert result.run_id == _RUN_ID and result.container_name == _NAME
    assert result.image_id == _PIN.image_id
    assert result.started_at.endswith("Z")
    assert (
        result.elapsed_s
        <= _LIMITS.run_timeout_s
        + _LIMITS.cli_timeout_s
        + 3 * _LIMITS.termination_grace_s
        + 1.5
    )
    for record in records(tmp_path):
        observed = cast(dict[str, str], record["env"])
        if record["tool"] == "docker":
            assert observed["DOCKER_HOST"] == session.cli.docker_host
            assert observed["DOCKER_CONFIG"] == str(session.config_dir)
        else:
            assert observed["HOME"] == str(session.cli.home)
    start = next(
        item
        for item in records(tmp_path)
        if cast(list[str], item["argv"])[0] == "start"
    )
    assert start["stdin_sha256"] == result.envelope_sha256
    if not timeout:
        assert isinstance(result.result, dict) and result.result["ok"] is True


def test_every_run_rechecks_vm_mounts(session: SandboxSession, tmp_path: Path) -> None:
    assert session.run(envelope()).status is RunStatus.COMPLETED
    (tmp_path / "log.jsonl").unlink()
    scenario(tmp_path, mountinfo="mountinfo_virtiofs.txt")
    with pytest.raises(SandboxRefusedError) as caught:
        session.run(envelope())
    assert caught.value.reason is RefusalReason.VM_MOUNTS_PRESENT
    assert events(tmp_path) == preflight_events(session.cli.home)[:2]


@pytest.mark.parametrize(
    "security",
    [
        ["name=seccomp-disabled"],
        ["name=seccomp,profile=unconfined"],
        ["profile=unconfined,name=seccomp"],
        ["name=seccomp,profile=builtin,profile=unconfined"],
        ["name=seccomp,malformed"],
        [True],
    ],
)
def test_preflight_rejects_disabled_or_malformed_seccomp(
    session: SandboxSession,
    tmp_path: Path,
    security: list[object],
) -> None:
    scenario(tmp_path, info_patch={"SecurityOptions": security})
    with pytest.raises(SandboxRefusedError) as caught:
        session.preflight()
    assert caught.value.reason is RefusalReason.DOCKER_UNAVAILABLE
    assert events(tmp_path) == preflight_events(session.cli.home)[:3]


@pytest.mark.parametrize(
    "security",
    [
        ["name=seccomp"],
        ["name=apparmor", "profile=builtin,name=seccomp"],
    ],
)
def test_preflight_accepts_exact_seccomp_name(
    session: SandboxSession,
    tmp_path: Path,
    security: list[str],
) -> None:
    scenario(tmp_path, info_patch={"SecurityOptions": security})
    assert session.preflight().image_id == _PIN.image_id


@pytest.mark.parametrize(
    ("changes", "reason"),
    [
        ({"colima_list_fails": True}, RefusalReason.PROFILE_MISSING),
        ({"colima_text": "[]"}, RefusalReason.PROFILE_MISSING),
        ({"colima_text": "{"}, RefusalReason.PROFILE_MISSING),
        ({"colima_patch": {"name": "other"}}, RefusalReason.PROFILE_MISSING),
        ({"colima_patch": {"status": "Stopped"}}, RefusalReason.PROFILE_NOT_RUNNING),
        ({"colima_patch": {"arch": "x86_64"}}, RefusalReason.WRONG_ARCH),
        ({"colima_patch": {"runtime": "containerd"}}, RefusalReason.PROFILE_MISSING),
        ({"ssh_fails": True}, RefusalReason.VM_MOUNTS_UNVERIFIED),
        ({"mountinfo": ""}, RefusalReason.VM_MOUNTS_UNVERIFIED),
        ({"mountinfo": "mountinfo_malformed.txt"}, RefusalReason.VM_MOUNTS_UNVERIFIED),
        ({"mountinfo": "mountinfo_no_root.txt"}, RefusalReason.VM_MOUNTS_UNVERIFIED),
        ({"mountinfo": "mountinfo_virtiofs.txt"}, RefusalReason.VM_MOUNTS_PRESENT),
        ({"mountinfo": "mountinfo_users.txt"}, RefusalReason.VM_MOUNTS_PRESENT),
        ({"info_fails": True}, RefusalReason.DOCKER_UNAVAILABLE),
        ({"info_text": "{"}, RefusalReason.DOCKER_UNAVAILABLE),
        ({"info_patch": {"OSType": "windows"}}, RefusalReason.WRONG_ARCH),
        ({"info_patch": {"Architecture": "arm64"}}, RefusalReason.WRONG_ARCH),
        ({"info_patch": {"SecurityOptions": []}}, RefusalReason.DOCKER_UNAVAILABLE),
        (
            {"info_patch": {"ServerVersion": "__DELETE__"}},
            RefusalReason.DOCKER_UNAVAILABLE,
        ),
        ({"image_missing": True}, RefusalReason.IMAGE_MISSING),
        ({"image_text": "[]"}, RefusalReason.IMAGE_MISMATCH),
        ({"image_text": "[{},{}]"}, RefusalReason.IMAGE_MISMATCH),
        ({"image_patch": {"Id": "wrong"}}, RefusalReason.IMAGE_MISMATCH),
        ({"image_patch": {"Os": "darwin"}}, RefusalReason.IMAGE_MISMATCH),
        ({"image_patch": {"Architecture": "amd64"}}, RefusalReason.IMAGE_MISMATCH),
        ({"image_patch": {"Config.Entrypoint": ["sh"]}}, RefusalReason.IMAGE_MISMATCH),
        ({"image_patch": {"RepoDigests": ["other"]}}, RefusalReason.IMAGE_MISMATCH),
        ({"image_patch": {"Config.Env": [True]}}, RefusalReason.IMAGE_MISMATCH),
        (
            {"image_patch": {"Config.Labels": {"label": 1}}},
            RefusalReason.IMAGE_MISMATCH,
        ),
        ({"leftover": ["c" * 64]}, RefusalReason.LEFTOVER_CONTAINER),
        ({"leftover": ["not-a-container-id"]}, RefusalReason.LEFTOVER_CONTAINER),
        ({"ps_fails": True}, RefusalReason.DOCKER_ERROR),
    ],
)
def test_s03_preflight_refusals(
    session: SandboxSession,
    tmp_path: Path,
    changes: dict[str, object],
    reason: RefusalReason,
) -> None:
    scenario(tmp_path, **changes)
    with pytest.raises(SandboxRefusedError) as caught:
        session.preflight()
    assert caught.value.reason is reason
    assert not any(argv[0] in {"create", "start"} for _, argv in events(tmp_path))


@pytest.mark.parametrize("case", ["pin", "docker", "colima", "dirty", "missing_dir"])
def test_s03_p0_refuses_without_cli(
    tmp_path: Path,
    socket_home: Path,
    case: str,
) -> None:
    cli = cli_for(tmp_path, socket_home)
    if case == "docker":
        cli = replace(cli, docker_command=(str(tmp_path / "missing-cli"),))
    if case == "colima":
        cli = replace(cli, colima_command=(str(tmp_path / "missing-cli"),))
    with SandboxSession(
        cli, pin=None if case == "pin" else _PIN, limits=_LIMITS
    ) as value:
        if case == "dirty":
            (value.config_dir / "unexpected").write_text("not empty")
        if case == "missing_dir":
            value.config_dir.rmdir()
        try:
            with pytest.raises(SandboxRefusedError) as caught:
                value.preflight()
            assert caught.value.reason is (
                RefusalReason.IMAGE_PIN_UNSET
                if case == "pin"
                else RefusalReason.CLI_INVALID
            )
            assert events(tmp_path) == []
        finally:
            if not value.config_dir.exists():
                value.config_dir.mkdir(mode=0o700)


@pytest.mark.parametrize("case", ["missing", "file", "uid", "symlink"])
def test_s03_socket_refusals(
    tmp_path: Path,
    socket_home: Path,
    monkeypatch: pytest.MonkeyPatch,
    case: str,
) -> None:
    home = socket_home if case == "uid" else tmp_path / "other-home"
    cli = cli_for(tmp_path, home)
    if case != "uid":
        cli.socket_path.parent.mkdir(parents=True)
        if case == "file":
            cli.socket_path.write_text("not a socket")
        if case == "symlink":
            cli.socket_path.symlink_to(socket_home / ".colima/mb-sandbox/docker.sock")
    else:
        uid = os.getuid()
        monkeypatch.setattr(os, "getuid", lambda: uid + 1)
    with (
        SandboxSession(cli, pin=_PIN, limits=_LIMITS) as value,
        pytest.raises(SandboxRefusedError) as caught,
    ):
        value.preflight()
    assert caught.value.reason is RefusalReason.SOCKET_INVALID
    assert events(tmp_path) == [("colima", colima_list_argv())]


@pytest.mark.parametrize("mode", ["timed_out", "shared_budget"])
def test_s03_shared_preflight_deadline(
    tmp_path: Path,
    socket_home: Path,
    monkeypatch: pytest.MonkeyPatch,
    mode: str,
    only_explicit_fake_commands: Callable[..., CliOutcome],
) -> None:
    original = only_explicit_fake_commands
    timeouts: list[float] = []
    clock = 0.0
    monkeypatch.setattr(runtime, "monotonic", lambda: clock)

    def delayed(
        command: Sequence[str], args: Sequence[str], **kwargs: Any
    ) -> CliOutcome:
        nonlocal clock
        timeouts.append(cast(float, kwargs["timeout_s"]))
        # Real process supervision keeps a generous timeout; only the runtime's
        # independent budget clock is advanced, so scheduling cannot exhaust it.
        kwargs["timeout_s"] = _LIMITS.cli_timeout_s
        outcome = original(command, args, **kwargs)
        if mode == "timed_out":
            return replace(outcome, timed_out=True)
        clock += 0.05
        return outcome

    monkeypatch.setattr(runtime, "invoke_cli", delayed)
    limits = replace(_LIMITS, preflight_timeout_s=0.12)
    with (
        SandboxSession(
            cli_for(tmp_path, socket_home), pin=_PIN, limits=limits
        ) as value,
        pytest.raises(SandboxRefusedError) as caught,
    ):
        value.preflight()
    assert caught.value.reason is RefusalReason.PREFLIGHT_TIMEOUT
    assert all(0 < limit <= 0.12 for limit in timeouts)
    assert timeouts == sorted(timeouts, reverse=True)
    assert timeouts == pytest.approx(
        [0.12] if mode == "timed_out" else [0.12, 0.07, 0.02]
    )
    assert not any(argv[0] in {"create", "start"} for _, argv in events(tmp_path))


_BAD_FIELDS: dict[str, object] = {
    "Image": "wrong",
    "Config.User": "0",
    "Config.Tty": True,
    "Config.OpenStdin": False,
    "Config.Cmd": ["sh"],
    "Config.Entrypoint": ["sh"],
    "Config.WorkingDir": "/",
    "Config.Env": ["HOST_SECRET=x"],
    "Config.Labels": {},
    "Config.Healthcheck.Test": ["CMD", "true"],
    "HostConfig.NetworkMode": "bridge",
    "HostConfig.ReadonlyRootfs": False,
    "HostConfig.Tmpfs": {},
    "HostConfig.CapDrop": [],
    "HostConfig.SecurityOpt": [],
    "HostConfig.CgroupnsMode": "host",
    "HostConfig.IpcMode": "host",
    "HostConfig.PidsLimit": 0,
    "HostConfig.NanoCpus": 0,
    "HostConfig.Memory": 0,
    "HostConfig.MemorySwap": 0,
    "HostConfig.Ulimits": [],
    "HostConfig.Init": False,
    "HostConfig.RestartPolicy.Name": "always",
    "HostConfig.LogConfig.Type": "json-file",
    "HostConfig.Privileged": True,
    "HostConfig.PublishAllPorts": True,
    "Mounts": [{"Type": "bind"}],
    "Config.Volumes": {"/host": {}},
    "Config.ExposedPorts": {"80/tcp": {}},
    "HostConfig.Binds": ["/host:/host"],
    "HostConfig.Mounts": [{"Type": "bind"}],
    "HostConfig.PortBindings": {"80/tcp": []},
    "HostConfig.Devices": ["/dev/x"],
    "HostConfig.DeviceCgroupRules": ["a *:* rwm"],
    "HostConfig.CapAdd": ["SYS_ADMIN"],
    "HostConfig.VolumesFrom": ["other"],
    "HostConfig.Links": ["other"],
    "HostConfig.ExtraHosts": ["host:1.2.3.4"],
    "HostConfig.Sysctls": {"unsafe": "1"},
    "HostConfig.PidMode": "host",
    "HostConfig.UTSMode": "host",
    "HostConfig.UsernsMode": "host",
    "HostConfig.OomKillDisable": True,
    "NetworkSettings.Networks": {"bridge": {}},
}


@pytest.mark.parametrize(("path", "wrong"), list(_BAD_FIELDS.items()))
def test_s04_each_policy_mismatch_refuses_and_removes(
    prepared: tuple[SandboxSession, Path, PreflightReport],
    path: str,
    wrong: object,
) -> None:
    value, state, _ = prepared
    scenario(state, inspect_patch={path: wrong})
    with pytest.raises(SandboxRefusedError) as caught:
        value.run(envelope())
    assert caught.value.reason is (
        RefusalReason.NETWORK_NOT_NONE
        if path in {"HostConfig.NetworkMode", "NetworkSettings.Networks"}
        else RefusalReason.CONFIG_MISMATCH
    )
    assert caught.value.detail == path
    assert events(state)[-3:] == [
        ("docker", rm_argv(_NAME)),
        ("docker", ps_label_argv("mb.run=" + _RUN_ID)),
        ("docker", _EXPECTED_NAME_PS),
    ]
    assert not any(argv[0] == "start" for _, argv in events(state))


@pytest.mark.parametrize("patch", [{"Config.User": "__DELETE__"}])
def test_s04_missing_required_fields(
    prepared: tuple[SandboxSession, Path, PreflightReport],
    patch: dict[str, object],
) -> None:
    value, state, _ = prepared
    scenario(state, inspect_patch=patch)
    with pytest.raises(SandboxRefusedError) as caught:
        value.run(envelope())
    assert caught.value.reason is RefusalReason.CONFIG_MISMATCH
    assert events(state)[-3:][0] == ("docker", rm_argv(_NAME))
    assert not any(argv[0] == "start" for _, argv in events(state))


def conforming() -> dict[str, object]:
    value = cast(
        dict[str, object],
        json.loads((_FIXTURES / "inspect_container.json").read_text()),
    )
    value["Image"] = _PIN.image_id
    config = cast(dict[str, object], value["Config"])
    cast(list[str], config["Cmd"])[-1] = BOOTSTRAP_SOURCE
    cast(dict[str, str], config["Labels"])["mb.run"] = _RUN_ID
    return value


def test_preflight_accepts_real_docker29_image_shape(
    tmp_path: Path,
    socket_home: Path,
) -> None:
    text = (_FIXTURES / "image_inspect_docker29.json").read_text()
    image = json.loads(text)[0]
    assert set(image["Config"]) == {"Env", "Cmd"}
    pin = ImagePin(image["Id"], image["RepoDigests"][0])
    scenario(tmp_path, image_text=text)
    with SandboxSession(
        cli_for(tmp_path, socket_home), pin=pin, limits=_LIMITS
    ) as value:
        report = value.preflight()
    assert report.image_id == pin.image_id
    assert report.repo_digest_present is True
    assert report.image_env == tuple(image["Config"]["Env"])
    assert dict(report.image_labels) == {}
    assert not any(argv[0] in {"create", "start"} for _, argv in events(tmp_path))


@pytest.mark.parametrize("entrypoint", [None, "__DELETE__"])
def test_preflight_accepts_absent_or_null_entrypoint(
    session: SandboxSession,
    tmp_path: Path,
    entrypoint: object,
) -> None:
    scenario(tmp_path, image_patch={"Config.Entrypoint": entrypoint})
    assert session.preflight().image_id == _PIN.image_id


@pytest.mark.parametrize("entrypoint", [["sh"], "sh", [], {}, "", False, 0])
def test_preflight_refuses_every_non_null_entrypoint(
    session: SandboxSession,
    tmp_path: Path,
    entrypoint: object,
) -> None:
    scenario(tmp_path, image_patch={"Config.Entrypoint": entrypoint})
    with pytest.raises(SandboxRefusedError) as caught:
        session.preflight()
    assert caught.value.reason is RefusalReason.IMAGE_MISMATCH
    assert caught.value.detail == "image entrypoint set"
    assert not any(argv[0] in {"create", "start"} for _, argv in events(tmp_path))


@pytest.mark.parametrize(
    "patch,detail",
    [
        ({"Id": "untrusted-image-id"}, "image id mismatch"),
        ({"Os": "untrusted-platform"}, "image platform mismatch"),
        ({"Architecture": "untrusted-arch"}, "image platform mismatch"),
        ({"Config": "__DELETE__"}, "image config missing"),
        ({"Config": None}, "image config missing"),
        ({"RepoDigests": ["untrusted-digest"]}, "image repo digest mismatch"),
    ],
)
def test_preflight_image_refusal_details_are_fixed_categories(
    session: SandboxSession,
    tmp_path: Path,
    patch: dict[str, object],
    detail: str,
) -> None:
    scenario(tmp_path, image_patch=patch)
    with pytest.raises(SandboxRefusedError) as caught:
        session.preflight()
    assert caught.value.reason is RefusalReason.IMAGE_MISMATCH
    assert caught.value.detail == detail
    assert "untrusted" not in caught.value.detail


@pytest.mark.parametrize(
    "entrypoint", ["__DELETE__", None, ["x"], "x", [], {}, "", False, 0]
)
def test_container_entrypoint_accepts_only_absent_or_null(
    prepared: tuple[SandboxSession, Path, PreflightReport],
    entrypoint: object,
) -> None:
    _, _, report = prepared
    value = conforming()
    config = cast(dict[str, object], value["Config"])
    if entrypoint == "__DELETE__":
        del config["Entrypoint"]
    else:
        config["Entrypoint"] = entrypoint
    mismatches = compare_container_config(
        value, run_id=_RUN_ID, pin=_PIN, report=report
    )
    assert mismatches == (
        ()
        if entrypoint is None or entrypoint == "__DELETE__"
        else ("Config.Entrypoint",)
    )


def test_s04_conforming_inspection_and_strict_comparisons(
    prepared: tuple[SandboxSession, Path, PreflightReport],
) -> None:
    _, _, report = prepared
    value = conforming()

    def compare(obj: dict[str, object]) -> tuple[str, ...]:
        return compare_container_config(obj, run_id=_RUN_ID, pin=_PIN, report=report)

    assert compare(value) == ()
    host = cast(dict[str, object], value["HostConfig"])
    cast(list[object], host["Ulimits"]).reverse()
    value["UnknownField"] = {"safe-to-ignore": True}
    assert compare(value) == ()
    host["Init"] = 1
    cast(dict[str, object], value["Config"])["Tty"] = 0
    host["PidsLimit"] = True
    assert compare(value) == ("Config.Tty", "HostConfig.Init", "HostConfig.PidsLimit")
    host["Binds"] = 0
    assert "HostConfig.Binds" in compare(value)


@pytest.mark.parametrize("empty", [None, [], {}, "", False])
def test_s04_empty_forms_allowed(
    prepared: tuple[SandboxSession, Path, PreflightReport],
    empty: object,
) -> None:
    _, _, report = prepared
    value = conforming()
    value["Mounts"] = empty
    assert (
        compare_container_config(value, run_id=_RUN_ID, pin=_PIN, report=report) == ()
    )
    del value["Mounts"]
    assert (
        compare_container_config(value, run_id=_RUN_ID, pin=_PIN, report=report) == ()
    )


@pytest.mark.parametrize(
    ("changes", "reason"),
    [
        ({"start": {"stdout_text": ""}}, UnexecutedReason.NO_RESULT),
        ({"start": {"stdout_text": '{"a":'}}, UnexecutedReason.RESULT_UNPARSEABLE),
        ({"start": {"stdout_text": "[1]"}}, UnexecutedReason.RESULT_UNPARSEABLE),
        ({"start": {"stdout_text": "{} {}"}}, UnexecutedReason.RESULT_UNPARSEABLE),
        (
            {"start": {"stdout_text": '{"a":1,"a":2}'}},
            UnexecutedReason.RESULT_UNPARSEABLE,
        ),
        ({"start": {"exit_code": 1}}, UnexecutedReason.NONZERO_EXIT),
        (
            {"start": {"exit_code": 1}, "inspect_patch": {"State.ExitCode": 0}},
            UnexecutedReason.CLIENT_FAILED,
        ),
        ({"oom": True}, UnexecutedReason.OOM_KILLED),
        ({"start": {"stdout_repeat_bytes": 257}}, UnexecutedReason.STDOUT_TRUNCATED),
        ({"detach_early": True}, UnexecutedReason.CLIENT_DETACHED),
        ({"post_inspect_status": "created"}, UnexecutedReason.START_FAILED),
        ({"post_inspect_fails": True}, UnexecutedReason.START_FAILED),
        ({"inspect_patch": {"State.ExitCode": "bad"}}, UnexecutedReason.START_FAILED),
        (
            {"oom": True, "start": {"stdout_repeat_bytes": 257}},
            UnexecutedReason.OOM_KILLED,
        ),
        (
            {"start": {"exit_code": 1, "stdout_repeat_bytes": 257}},
            UnexecutedReason.NONZERO_EXIT,
        ),
    ],
)
def test_s09_result_categories_and_precedence(
    prepared: tuple[SandboxSession, Path, PreflightReport],
    changes: dict[str, object],
    reason: UnexecutedReason,
) -> None:
    value, state, _ = prepared
    scenario(state, **changes)
    result = value.run(envelope())
    assert result.status is RunStatus.UNEXECUTED and result.reason is reason
    assert result.result is None
    assert events(state)[-3:] == [
        ("docker", rm_argv(_NAME)),
        ("docker", ps_label_argv("mb.run=" + _RUN_ID)),
        ("docker", _EXPECTED_NAME_PS),
    ]
    if reason is UnexecutedReason.CLIENT_DETACHED:
        assert events(state)[-4] == ("docker", kill_argv(_NAME))


def test_create_failure_and_bad_inspection_cleanup(
    prepared: tuple[SandboxSession, Path, PreflightReport],
) -> None:
    value, state, _ = prepared
    cases: list[tuple[dict[str, object], RefusalReason]] = [
        ({"create_fails": True}, RefusalReason.DOCKER_ERROR),
        ({"inspect_text": "[]"}, RefusalReason.CONFIG_MISMATCH),
        ({"inspect_text": "[{},{}]"}, RefusalReason.CONFIG_MISMATCH),
    ]
    for changes, reason in cases:
        scenario(state, **changes)
        with pytest.raises(SandboxRefusedError) as caught:
            value.run(envelope())
        assert caught.value.reason is reason
        assert events(state)[-3:] == [
            ("docker", rm_argv(_NAME)),
            ("docker", ps_label_argv("mb.run=" + _RUN_ID)),
            ("docker", _EXPECTED_NAME_PS),
        ]
    assert not any(argv[0] == "start" for _, argv in events(state))


def test_invalid_envelope_refuses_without_lifecycle_calls(
    session: SandboxSession,
    tmp_path: Path,
) -> None:
    with pytest.raises(SandboxRefusedError) as caught:
        session.run(SandboxEnvelope(_RUN_ID, "pass", {"expected": 1}))
    assert caught.value.reason is RefusalReason.ENVELOPE_INVALID
    assert events(tmp_path) == []


@pytest.mark.parametrize("create_fails", [False, True])
def test_unlabelled_container_failed_removal_is_cleanup_error(
    session: SandboxSession,
    tmp_path: Path,
    create_fails: bool,
) -> None:
    scenario(
        tmp_path, create_without_labels=True, rm_fails=True, create_fails=create_fails
    )
    with pytest.raises(SandboxCleanupError) as caught:
        session.run(envelope())
    assert caught.value.vm_stopped
    cause = caught.value.__cause__
    assert isinstance(cause, SandboxRefusedError)
    assert cause.reason is (
        RefusalReason.DOCKER_ERROR if create_fails else RefusalReason.CONFIG_MISMATCH
    )
    assert events(tmp_path)[-7:] == [
        ("docker", rm_argv(_NAME)),
        ("docker", ps_label_argv("mb.run=" + _RUN_ID)),
        ("docker", _EXPECTED_NAME_PS),
        ("docker", rm_argv(_NAME)),
        ("docker", ps_label_argv("mb.run=" + _RUN_ID)),
        ("docker", _EXPECTED_NAME_PS),
        ("colima", colima_stop_argv("mb-sandbox")),
    ]
    assert not any(argv[0] == "start" for _, argv in events(tmp_path))
    before = events(tmp_path)
    with pytest.raises(SandboxRefusedError) as poisoned:
        session.run(envelope())
    assert poisoned.value.reason is RefusalReason.SESSION_POISONED
    assert events(tmp_path) == before


def test_name_verification_error_retries_then_poisons(
    session: SandboxSession,
    tmp_path: Path,
) -> None:
    scenario(tmp_path, ps_name_fails=True)
    with pytest.raises(SandboxCleanupError):
        session.run(envelope())
    assert sum(argv == rm_argv(_NAME) for _, argv in events(tmp_path)) == 2
    assert events(tmp_path)[-1] == ("colima", colima_stop_argv("mb-sandbox"))


def test_name_filter_argv_is_anchored_and_includes_stopped_containers() -> None:
    assert ps_name_argv(_NAME) == _EXPECTED_NAME_PS


@pytest.mark.parametrize("status", ["created", "running", "exited"])
@pytest.mark.parametrize("all_containers", [False, True])
def test_fake_ps_all_semantics(
    session: SandboxSession,
    tmp_path: Path,
    status: str,
    all_containers: bool,
) -> None:
    identifier = "c" * 64
    (tmp_path / "containers.json").write_text(
        json.dumps(
            {
                _NAME: {
                    "id": identifier,
                    "labels": {"mb.run": _RUN_ID},
                    "started": status != "created",
                    "killed": False,
                },
            }
        )
    )
    scenario(tmp_path, post_inspect_status=status)
    for filter_value in (
        "name=^mb-11111111111111111111111111111111$",
        "label=mb.run=" + _RUN_ID,
    ):
        args = (
            "ps",
            *(("-a",) if all_containers else ()),
            "-q",
            "--no-trunc",
            "--filter",
            filter_value,
        )
        outcome = session._call(args)
        assert outcome.returncode == 0
        assert outcome.stdout.data.decode() == (
            identifier if all_containers or status == "running" else ""
        )


def test_exited_unlabelled_survivor_detected_by_name(
    session: SandboxSession,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    only_explicit_fake_commands: Callable[..., CliOutcome],
) -> None:
    scenario(tmp_path, rm_fails=True)

    def remove_labels_after_exit(
        command: Sequence[str],
        args: Sequence[str],
        **kwargs: Any,
    ) -> CliOutcome:
        outcome = only_explicit_fake_commands(command, args, **kwargs)
        if args[0] == "start":
            path = tmp_path / "containers.json"
            inventory = json.loads(path.read_text())
            inventory[_NAME]["labels"] = {}
            path.write_text(json.dumps(inventory))
        return outcome

    monkeypatch.setattr(runtime, "invoke_cli", remove_labels_after_exit)
    with pytest.raises(SandboxCleanupError) as caught:
        session.run(envelope())
    assert caught.value.vm_stopped
    assert events(tmp_path)[-7:] == [
        ("docker", rm_argv(_NAME)),
        ("docker", ps_label_argv("mb.run=" + _RUN_ID)),
        ("docker", _EXPECTED_NAME_PS),
        ("docker", rm_argv(_NAME)),
        ("docker", ps_label_argv("mb.run=" + _RUN_ID)),
        ("docker", _EXPECTED_NAME_PS),
        ("colima", colima_stop_argv("mb-sandbox")),
    ]
    inventory = json.loads((tmp_path / "containers.json").read_text())
    assert inventory[_NAME]["labels"] == {}
    # Independent observations distinguish an exited survivor from a running one.
    assert (
        session._call(
            ("ps", "-q", "--no-trunc", "--filter", _EXPECTED_NAME_PS[-1])
        ).stdout.data
        == b""
    )
    assert session._post_state(_NAME) == ("exited", 0, False)


def test_cleanup_failure_explicitly_chains_unexpected_exception(
    session: SandboxSession,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    only_explicit_fake_commands: Callable[..., CliOutcome],
) -> None:
    scenario(tmp_path, rm_fails=True)
    unexpected = RuntimeError("test-authored mid-run failure")

    def fail_after_start(
        command: Sequence[str],
        args: Sequence[str],
        **kwargs: Any,
    ) -> CliOutcome:
        outcome = only_explicit_fake_commands(command, args, **kwargs)
        if args[0] == "start":
            raise unexpected
        return outcome

    monkeypatch.setattr(runtime, "invoke_cli", fail_after_start)
    with pytest.raises(SandboxCleanupError) as caught:
        session.run(envelope())
    assert caught.value.__cause__ is unexpected
    assert caught.value.vm_stopped


def test_missing_client_returncode_is_client_failed(
    session: SandboxSession,
    monkeypatch: pytest.MonkeyPatch,
    only_explicit_fake_commands: Callable[..., CliOutcome],
) -> None:
    def missing_returncode(
        command: Sequence[str],
        args: Sequence[str],
        **kwargs: Any,
    ) -> CliOutcome:
        outcome = only_explicit_fake_commands(command, args, **kwargs)
        return replace(outcome, returncode=None) if args[0] == "start" else outcome

    monkeypatch.setattr(runtime, "invoke_cli", missing_returncode)
    result = session.run(envelope())
    assert result.status is RunStatus.UNEXECUTED
    assert result.reason is UnexecutedReason.CLIENT_FAILED
    assert result.result is None


def test_s08_recover_removes_leftovers(session: SandboxSession, tmp_path: Path) -> None:
    ids = ("c" * 64, "d" * 64)
    scenario(tmp_path, leftover=list(ids))
    assert session.recover() == ids
    assert events(tmp_path) == [
        ("docker", ps_label_argv(_HARNESS)),
        ("docker", rm_argv(*ids)),
        ("docker", ps_label_argv(_HARNESS)),
    ]
    assert session.preflight().image_id == _PIN.image_id


def test_recover_rejects_non_id_output_before_removal(
    session: SandboxSession,
    tmp_path: Path,
) -> None:
    scenario(tmp_path, leftover=["--unsafe-argument"])
    with pytest.raises(SandboxRefusedError) as caught:
        session.recover()
    assert caught.value.reason is RefusalReason.DOCKER_ERROR
    assert events(tmp_path) == [("docker", ps_label_argv(_HARNESS))]


@pytest.mark.parametrize("recovery", [False, True])
@pytest.mark.parametrize("stop_fails", [False, True])
def test_s08_failed_cleanup_stops_vm_and_poisons(
    session: SandboxSession,
    tmp_path: Path,
    recovery: bool,
    stop_fails: bool,
) -> None:
    scenario(
        tmp_path,
        rm_fails=True,
        stop_fails=stop_fails,
        leftover=["c" * 64] if recovery else [],
    )
    with pytest.raises(SandboxCleanupError) as caught:
        if recovery:
            session.recover()
        else:
            session.run(envelope())
    assert caught.value.vm_stopped is not stop_fails
    assert events(tmp_path)[-1] == ("colima", colima_stop_argv("mb-sandbox"))
    if not recovery:
        assert [argv[0] for _, argv in events(tmp_path)[-7:]] == [
            "rm",
            "ps",
            "ps",
            "rm",
            "ps",
            "ps",
            "stop",
        ]
    before = events(tmp_path)
    with pytest.raises(SandboxRefusedError) as poisoned:
        session.run(envelope())
    assert poisoned.value.reason is RefusalReason.SESSION_POISONED
    assert events(tmp_path) == before


@pytest.mark.parametrize("cleanup_fails", [False, True])
@pytest.mark.parametrize("stage", ["start", "post_inspect", "rm"])
def test_base_exception_preserved_and_cleanup_attempted(
    session: SandboxSession,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    cleanup_fails: bool,
    stage: str,
    only_explicit_fake_commands: Callable[..., CliOutcome],
) -> None:
    scenario(tmp_path, rm_fails=cleanup_fails)
    original = only_explicit_fake_commands
    interrupted = KeyboardInterrupt("interrupted")
    inspect_count = 0
    fired = False

    def interrupt(
        command: Sequence[str], args: Sequence[str], **kwargs: Any
    ) -> CliOutcome:
        nonlocal inspect_count, fired
        outcome = original(command, args, **kwargs)
        if args[0] == "inspect":
            inspect_count += 1
        if not fired and (
            args[0] == stage or stage == "post_inspect" and inspect_count == 2
        ):
            fired = True
            raise interrupted
        return outcome

    monkeypatch.setattr(runtime, "invoke_cli", interrupt)
    with pytest.raises(KeyboardInterrupt) as caught:
        session.run(envelope())
    assert caught.value is interrupted
    operations = [argv[0] for _, argv in events(tmp_path)]
    assert operations[
        operations.index("start") + 1 : operations.index("start") + 4
    ] == ["inspect", "rm", "ps"]
    if cleanup_fails:
        assert caught.value.__notes__ == ["container cleanup could not be verified"]
        assert operations[-1] == "stop"


def test_s08_session_config_directory_and_report(
    tmp_path: Path,
    socket_home: Path,
) -> None:
    with SandboxSession(
        cli_for(tmp_path, socket_home), pin=_PIN, limits=_LIMITS
    ) as value:
        config_dir = value.config_dir
        assert stat.S_IMODE(config_dir.stat().st_mode) == 0o700
        assert list(config_dir.iterdir()) == []
        report = value.preflight()
        assert report.checked_at.endswith("Z")
        assert report.docker_server_version == "test-only-1"
        assert report.repo_digest_present
        assert report.image_env == ("PATH=/usr/local/bin:/usr/bin:/bin",)
        assert report.image_labels == {"test.image": "fixture"}
        assert (
            report.mountinfo_sha256
            == hashlib.sha256(
                (_FIXTURES / "mountinfo_clean.txt").read_bytes()
            ).hexdigest()
        )
        assert list(config_dir.iterdir()) == []
    assert not config_dir.exists()
    value.close()
    with pytest.raises(SandboxRefusedError):
        value.run(envelope())


def test_optional_image_metadata(
    session: SandboxSession,
    tmp_path: Path,
) -> None:
    scenario(
        tmp_path,
        image_patch={
            "RepoDigests": [],
            "Config.Labels": None,
            "Config.Env": None,
        },
    )
    report = session.preflight()
    assert not report.repo_digest_present
    assert report.image_labels == {} and report.image_env == ()


def test_mountinfo_decoding_and_host_share_boundaries() -> None:
    entries = parse_mountinfo(
        "22 1 253:1 / / rw,relatime shared:1 - ext4 /dev/vda1 rw\n"
        r"23 22 0:42 / /Users/A\040B rw - 9p host\134share rw" + "\n"
    )
    assert entries[1] == MountEntry("/Users/A B", "9p", "host\\share")
    assert host_share_mounts(entries, home=Path("/home/user")) == (entries[1],)
    candidates = tuple(
        MountEntry(path, "ext4", "disk")
        for path in (
            "/Users",
            "/Users/a",
            "/UsersNotShared",
            "/Volumes/disk",
            "/tmp/lima/share",
            "/tmp/limax",
            "/home/user/data",
            "/home/username",
            "/mnt/lima-cidata",
        )
    )
    assert tuple(
        item.mount_point
        for item in host_share_mounts(candidates, home=Path("/home/user"))
    ) == (
        "/Users",
        "/Users/a",
        "/Volumes/disk",
        "/tmp/lima/share",
        "/home/user/data",
    )


@pytest.mark.parametrize(
    "fstype",
    [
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
    ],
)
def test_host_share_filesystems(fstype: str) -> None:
    entry = MountEntry("/arbitrary", fstype, "source")
    assert host_share_mounts((entry,), home=Path("/home/user")) == (entry,)


@pytest.mark.parametrize(
    "text",
    [
        "invalid",
        "1 0 0:1 / / rw ext4 disk rw",
        "1 0 0:1 / / rw - ext4 disk",
        "x 0 0:1 / / rw - ext4 disk rw",
        "1 0 bad / / rw - ext4 disk rw",
        "1 0 0:1 relative / rw - ext4 disk rw",
        "1 0 0:1 / relative rw - ext4 disk rw",
        r"1 0 0:1 / /bad\escape rw - ext4 disk rw",
        r"1 0 0:1 / /bad\000 rw - ext4 disk rw",
        r"1 0 0:1 / /bad\777 rw - ext4 disk rw",
    ],
)
def test_mountinfo_malformed(text: str) -> None:
    with pytest.raises(ValueError):
        parse_mountinfo(text)
