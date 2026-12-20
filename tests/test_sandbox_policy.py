"""Pure tests for the M4 sandbox policy and argument-vector builders."""

import hashlib
from pathlib import Path
from typing import Any, cast

import pytest

import model_benchmarks.sandbox as sandbox
from model_benchmarks.errors import HarnessError
from model_benchmarks.jsonio import (
    JSONValue,
    has_credential_value_pattern,
    loads_strict,
)
from model_benchmarks.sandbox import (
    BOOTSTRAP_SOURCE,
    CONTAINER_POLICY_ARGS,
    FORBIDDEN_PAYLOAD_KEYS,
    HARNESS_LABEL,
    IMAGE_ID,
    IMAGE_REPO_DIGEST,
    PROFILE,
    CliConfig,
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
    image_inspect_argv,
    info_argv,
    inspect_argv,
    kill_argv,
    new_run_id,
    ps_label_argv,
    rm_argv,
    start_argv,
)

_RUN_ID = "0123456789abcdef0123456789abcdef"
_IMAGE_ID = "sha256:" + "a" * 64
_REPO_DIGEST = "python@sha256:" + "b" * 64

_POLICY_ARGS_LITERAL = (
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

_BOOTSTRAP_LITERAL = (
    "import sys,json\n"
    "b=sys.stdin.buffer\n"
    "n=int(b.readline(16))\n"
    "d=b.read(n)\n"
    "if len(d)!=n: sys.exit(3)\n"
    "e=json.loads(d)\n"
    "exec(compile(e['program'],'<mb-program>','exec'),"
    "{'__name__':'__mb_program__','MB_PAYLOAD':e['payload'],"
    "'MB_RUN_ID':e['run_id']})"
)


def _config(home: Path, /, **overrides: Any) -> CliConfig:
    values: dict[str, Any] = {
        "docker_command": ("/opt/homebrew/bin/docker",),
        "colima_command": ("/opt/homebrew/bin/colima",),
        "home": home,
    }
    values.update(overrides)
    return CliConfig(**values)


def test_s01a_policy_args_literal_and_container_policy_has_no_openings() -> None:
    assert type(CONTAINER_POLICY_ARGS) is tuple
    assert CONTAINER_POLICY_ARGS == _POLICY_ARGS_LITERAL

    forbidden = {
        "-v",
        "--volume",
        "--mount",
        "--privileged",
        "--cap-add",
        "-p",
        "--publish",
        "--env",
        "-e",
        "--env-file",
    }
    assert not forbidden.intersection(CONTAINER_POLICY_ARGS)
    for element in CONTAINER_POLICY_ARGS:
        assert not element.startswith(("--volume=", "--mount=", "--env=", "--publish="))


def test_s01a_create_argv_literal_concatenation() -> None:
    pin = ImagePin(_IMAGE_ID, _REPO_DIGEST)
    argv = create_argv(_RUN_ID, pin)
    expected = (
        "create",
        "--name",
        "mb-0123456789abcdef0123456789abcdef",
        "--label",
        "mb.harness=model-benchmarks",
        "--label",
        "mb.run=0123456789abcdef0123456789abcdef",
        *_POLICY_ARGS_LITERAL,
        _IMAGE_ID,
        "/usr/local/bin/python3",
        "-I",
        "-B",
        "-c",
        _BOOTSTRAP_LITERAL,
    )
    assert type(argv) is tuple
    assert argv == expected
    assert BOOTSTRAP_SOURCE == _BOOTSTRAP_LITERAL
    python_index = argv.index("/usr/local/bin/python3")
    assert argv[python_index - 1] == _IMAGE_ID
    assert argv[python_index - 1].startswith("sha256:")
    assert not argv[python_index - 1].startswith("python:")


def test_s01a_remaining_argv_builders_match_literals() -> None:
    assert type(inspect_argv("mb-one")) is tuple
    assert inspect_argv("mb-one") == ("inspect", "--type", "container", "mb-one")

    assert type(start_argv("mb-one")) is tuple
    assert start_argv("mb-one") == (
        "start",
        "--attach",
        "--interactive",
        "mb-one",
    )

    assert type(kill_argv("mb-one")) is tuple
    assert kill_argv("mb-one") == ("kill", "mb-one")

    assert type(rm_argv("mb-one", "mb-two")) is tuple
    assert rm_argv("mb-one", "mb-two") == ("rm", "-f", "mb-one", "mb-two")
    with pytest.raises(ValueError):
        rm_argv()

    assert type(ps_label_argv("mb.harness=model-benchmarks")) is tuple
    assert ps_label_argv("mb.harness=model-benchmarks") == (
        "ps",
        "-a",
        "-q",
        "--no-trunc",
        "--filter",
        "label=mb.harness=model-benchmarks",
    )

    assert type(info_argv()) is tuple
    assert info_argv() == ("info", "--format", "{{json .}}")

    assert type(image_inspect_argv(_IMAGE_ID)) is tuple
    assert image_inspect_argv(_IMAGE_ID) == ("image", "inspect", _IMAGE_ID)

    assert type(colima_list_argv()) is tuple
    assert colima_list_argv() == ("list", "--json")

    assert type(colima_mounts_argv("mb-sandbox")) is tuple
    assert colima_mounts_argv("mb-sandbox") == (
        "ssh",
        "--profile",
        "mb-sandbox",
        "--",
        "cat",
        "/proc/self/mountinfo",
    )

    assert type(colima_stop_argv("mb-sandbox")) is tuple
    assert colima_stop_argv("mb-sandbox") == (
        "stop",
        "--force",
        "--profile",
        "mb-sandbox",
    )


def test_bootstrap_sha256_is_pinned_and_exact_shape() -> None:
    assert (
        hashlib.sha256(BOOTSTRAP_SOURCE.encode()).hexdigest()
        == "4e58471d052bdd4cacc659a10b975e15280d75ec932855a0fbc19a561d55fe03"
    )
    assert len(BOOTSTRAP_SOURCE.splitlines()) == 7
    assert not BOOTSTRAP_SOURCE.endswith("\n")


def test_s10_envelope_round_trip_and_cap_boundary() -> None:
    payload: JSONValue = {"items": [1, {"ok": True}], "text": "hello"}
    envelope = SandboxEnvelope(_RUN_ID, "print('hello')", payload)

    framed = sandbox.encode_envelope(envelope, cap=4096)
    prefix, separator, body = framed.partition(b"\n")
    assert separator == b"\n"
    assert int(prefix) == len(body)
    assert loads_strict(body) == {
        "envelope_type": "mb_sandbox_input",
        "schema_version": 1,
        "run_id": _RUN_ID,
        "program": "print('hello')",
        "payload": payload,
    }

    exact_cap = len(framed)
    assert sandbox.encode_envelope(envelope, cap=exact_cap) == framed
    with pytest.raises(SandboxRefusedError) as caught:
        sandbox.encode_envelope(envelope, cap=exact_cap - 1)
    assert caught.value.reason is RefusalReason.ENVELOPE_INVALID


@pytest.mark.parametrize("forbidden_key", sorted(FORBIDDEN_PAYLOAD_KEYS))
def test_s10_forbidden_payload_keys_are_rejected_at_depth_case_insensitively(
    forbidden_key: str,
) -> None:
    mixed_case = "".join(
        character.upper() if index % 2 else character.lower()
        for index, character in enumerate(forbidden_key)
    )
    payload: JSONValue = {"outer": [{mixed_case: "harmless-value"}]}
    envelope = SandboxEnvelope(_RUN_ID, "pass", payload)

    with pytest.raises(SandboxRefusedError) as caught:
        sandbox.encode_envelope(envelope, cap=4096)
    assert caught.value.reason is RefusalReason.ENVELOPE_INVALID
    assert "harmless-value" not in caught.value.detail


def test_s10_credential_pattern_tripwire_hides_values() -> None:
    secret = "sk-or-v1-" + "0" * 32
    assert has_credential_value_pattern(secret)

    envelopes = (
        SandboxEnvelope(_RUN_ID, secret + "\nprint('x')", {"safe": True}),
        SandboxEnvelope(_RUN_ID, "pass", {"outer": [secret]}),
        SandboxEnvelope(_RUN_ID, "pass", {secret: "safe"}),
    )
    for envelope in envelopes:
        with pytest.raises(SandboxRefusedError) as caught:
            sandbox.encode_envelope(envelope, cap=4096)
        assert caught.value.reason is RefusalReason.ENVELOPE_INVALID
        assert secret not in caught.value.detail
        assert secret not in str(caught.value)


def test_s10_invalid_canonical_json_values_become_refusal() -> None:
    invalid_payload = cast(JSONValue, {"not-json": {1, 2, 3}})
    envelope = SandboxEnvelope(_RUN_ID, "pass", invalid_payload)
    with pytest.raises(SandboxRefusedError) as caught:
        sandbox.encode_envelope(envelope, cap=4096)
    assert caught.value.reason is RefusalReason.ENVELOPE_INVALID


def test_sandbox_exceptions_have_attributes_and_harness_base() -> None:
    refused = SandboxRefusedError(RefusalReason.CLI_INVALID, "safe detail")
    cleanup = SandboxCleanupError("cleanup detail", vm_stopped=False)
    assert isinstance(refused, HarnessError)
    assert refused.reason is RefusalReason.CLI_INVALID
    assert refused.detail == "safe detail"
    assert isinstance(cleanup, HarnessError)
    assert cleanup.detail == "cleanup detail"
    assert cleanup.vm_stopped is False


def test_sandbox_limits_defaults_and_integer_float_acceptance() -> None:
    limits = SandboxLimits()
    assert (
        limits.run_timeout_s,
        limits.termination_grace_s,
        limits.preflight_timeout_s,
        limits.cli_timeout_s,
        limits.stdout_cap_bytes,
        limits.stderr_cap_bytes,
        limits.envelope_cap_bytes,
    ) == (20.0, 5.0, 30.0, 10.0, 1_048_576, 262_144, 1_048_576)

    integer_limits = SandboxLimits(
        run_timeout_s=1,
        termination_grace_s=2,
        preflight_timeout_s=3,
        cli_timeout_s=4,
    )
    assert (
        integer_limits.run_timeout_s,
        integer_limits.termination_grace_s,
        integer_limits.preflight_timeout_s,
        integer_limits.cli_timeout_s,
    ) == (1, 2, 3, 4)


@pytest.mark.parametrize(
    "field_name",
    [
        "run_timeout_s",
        "termination_grace_s",
        "preflight_timeout_s",
        "cli_timeout_s",
        "stdout_cap_bytes",
        "stderr_cap_bytes",
        "envelope_cap_bytes",
    ],
)
@pytest.mark.parametrize(
    "invalid_value",
    [0, -1, True, False, float("nan"), float("inf"), float("-inf")],
)
def test_sandbox_limits_reject_nonpositive_bool_and_nonfinite(
    field_name: str, invalid_value: Any
) -> None:
    with pytest.raises(ValueError):
        SandboxLimits(**{field_name: invalid_value})


@pytest.mark.parametrize(
    "field_name", ["stdout_cap_bytes", "stderr_cap_bytes", "envelope_cap_bytes"]
)
@pytest.mark.parametrize("invalid_value", [1.0, 1.5])
def test_sandbox_limits_byte_caps_require_integers(
    field_name: str, invalid_value: Any
) -> None:
    with pytest.raises(ValueError):
        SandboxLimits(**{field_name: invalid_value})


def test_cli_config_default_and_validation(tmp_path: Path) -> None:
    default = CliConfig.default()
    assert default.docker_command == ("/opt/homebrew/bin/docker",)
    assert default.colima_command == ("/opt/homebrew/bin/colima",)
    assert default.home == Path.home()
    assert default.path_env == "/opt/homebrew/bin:/usr/bin:/bin:/usr/sbin:/sbin"
    assert default.profile == "mb-sandbox"

    valid = _config(tmp_path, profile="a0" + "-b" * 30)
    assert valid.profile == "a0" + "-b" * 30


@pytest.mark.parametrize(
    "overrides",
    [
        {"docker_command": ()},
        {"docker_command": ("relative/docker",)},
        {"docker_command": ("/opt/homebrew/bin/docker", "")},
        {"colima_command": ()},
        {"colima_command": ("relative/colima",)},
        {"home": Path("relative/home")},
        {"path_env": ""},
        {"profile": ""},
        {"profile": "-leading-hyphen"},
        {"profile": "Uppercase"},
        {"profile": "has_underscore"},
        {"profile": "a" * 64},
    ],
)
def test_cli_config_rejects_invalid_values(
    tmp_path: Path, overrides: dict[str, object]
) -> None:
    with pytest.raises(ValueError):
        _config(tmp_path, **overrides)


def test_cli_config_socket_env_and_host_are_exact(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("DOCKER_CONTEXT", "sentinel-docker-context")
    monkeypatch.setenv("HTTP_PROXY", "http://sentinel.invalid")
    monkeypatch.setenv("OPENROUTER_API_KEY", "sentinel-not-a-credential")
    config = _config(tmp_path)
    docker_config_dir = tmp_path / "docker-config"

    assert config.socket_path == tmp_path / ".colima" / "mb-sandbox" / "docker.sock"
    assert config.docker_host == (
        "unix://" + str(tmp_path / ".colima" / "mb-sandbox" / "docker.sock")
    )
    assert config.docker_env(docker_config_dir) == {
        "PATH": "/opt/homebrew/bin:/usr/bin:/bin:/usr/sbin:/sbin",
        "DOCKER_HOST": config.docker_host,
        "DOCKER_CONFIG": str(docker_config_dir),
    }
    assert set(config.docker_env(docker_config_dir)) == {
        "PATH",
        "DOCKER_HOST",
        "DOCKER_CONFIG",
    }
    assert config.colima_env() == {
        "PATH": "/opt/homebrew/bin:/usr/bin:/bin:/usr/sbin:/sbin",
        "HOME": str(tmp_path),
    }
    with pytest.raises(ValueError):
        config.docker_env(Path("relative/docker-config"))


def test_image_pin_validation_and_constants(monkeypatch: Any) -> None:
    pin = ImagePin(_IMAGE_ID, _REPO_DIGEST)
    assert pin.image_id == _IMAGE_ID
    assert pin.repo_digest == _REPO_DIGEST

    assert IMAGE_ID == (
        "sha256:51dafde81dbdb6ebde285137a295cf18a47ca95234fe388a343719cb97305b3d"
    )
    assert IMAGE_REPO_DIGEST == (
        "python@sha256:51dafde81dbdb6ebde285137a295cf18a47ca95234fe388a343719cb97305b3d"
    )
    assert ImagePin.from_constants() == ImagePin(
        "sha256:51dafde81dbdb6ebde285137a295cf18a47ca95234fe388a343719cb97305b3d",
        "python@sha256:51dafde81dbdb6ebde285137a295cf18a47ca95234fe388a343719cb97305b3d",
    )

    monkeypatch.setattr(sandbox, "IMAGE_ID", None)
    assert ImagePin.from_constants() is None
    monkeypatch.setattr(sandbox, "IMAGE_ID", IMAGE_ID)
    monkeypatch.setattr(sandbox, "IMAGE_REPO_DIGEST", None)
    assert ImagePin.from_constants() is None

    monkeypatch.setattr(sandbox, "IMAGE_ID", _IMAGE_ID)
    monkeypatch.setattr(sandbox, "IMAGE_REPO_DIGEST", _REPO_DIGEST)
    assert ImagePin.from_constants() == pin


@pytest.mark.parametrize(
    ("image_id", "repo_digest"),
    [
        ("sha256:" + "A" * 64, _REPO_DIGEST),
        ("sha256:" + "a" * 63, _REPO_DIGEST),
        ("sha256:" + "g" * 64, _REPO_DIGEST),
        ("python@sha256:" + "a" * 64, _REPO_DIGEST),
        (_IMAGE_ID, "python@sha256:" + "B" * 64),
        (_IMAGE_ID, "python:3.14.7-slim"),
        (_IMAGE_ID, "python@sha256:" + "b" * 63),
        (_IMAGE_ID, "python@sha256:" + "b" * 65),
    ],
)
def test_image_pin_rejects_invalid_forms(image_id: str, repo_digest: str) -> None:
    with pytest.raises(ValueError):
        ImagePin(image_id, repo_digest)


def test_envelope_run_id_container_name_and_new_run_id_validation() -> None:
    envelope = SandboxEnvelope(_RUN_ID, "pass", None)
    assert envelope.run_id == _RUN_ID
    assert container_name(_RUN_ID) == "mb-" + _RUN_ID

    generated = new_run_id()
    assert len(generated) == 32
    assert SandboxEnvelope(generated, "pass", None).run_id == generated
    assert container_name(generated) == "mb-" + generated


@pytest.mark.parametrize(
    "bad_run_id",
    ["", "A" * 32, "g" * 32, "a" * 31, "a" * 33, "0" * 31 + "/"],
)
def test_run_id_rejects_invalid_forms(bad_run_id: str) -> None:
    with pytest.raises(ValueError):
        SandboxEnvelope(bad_run_id, "pass", None)
    with pytest.raises(ValueError):
        container_name(bad_run_id)


def test_enum_values_are_lowercase_member_names() -> None:
    refusal_names = (
        "IMAGE_PIN_UNSET",
        "CLI_INVALID",
        "PROFILE_MISSING",
        "PROFILE_NOT_RUNNING",
        "WRONG_ARCH",
        "SOCKET_INVALID",
        "VM_MOUNTS_PRESENT",
        "VM_MOUNTS_UNVERIFIED",
        "DOCKER_UNAVAILABLE",
        "IMAGE_MISSING",
        "IMAGE_MISMATCH",
        "LEFTOVER_CONTAINER",
        "NETWORK_NOT_NONE",
        "CONFIG_MISMATCH",
        "ENVELOPE_INVALID",
        "PREFLIGHT_TIMEOUT",
        "SESSION_POISONED",
        "DOCKER_ERROR",
    )
    run_names = ("COMPLETED", "UNEXECUTED")
    unexecuted_names = (
        "TIMEOUT",
        "OOM_KILLED",
        "START_FAILED",
        "CLIENT_DETACHED",
        "CLIENT_FAILED",
        "NONZERO_EXIT",
        "STDOUT_TRUNCATED",
        "NO_RESULT",
        "RESULT_UNPARSEABLE",
    )
    assert tuple(member.name for member in RefusalReason) == refusal_names
    assert tuple(member.name for member in RunStatus) == run_names
    assert tuple(member.name for member in UnexecutedReason) == unexecuted_names
    for enum_type in (RefusalReason, RunStatus, UnexecutedReason):
        for member in enum_type:
            assert member.value == member.name.lower()


def test_harness_label_and_profile_constants() -> None:
    assert HARNESS_LABEL == ("mb.harness", "model-benchmarks")
    assert PROFILE == "mb-sandbox"
