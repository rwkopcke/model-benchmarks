"""Synthetic-only tests of explicit credential handling, mapped to A–G."""

import builtins
import copy
import dataclasses
import errno
import importlib
import json
import os
import pickle
import stat
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any, cast

import pytest

import model_benchmarks.credentials as credentials
from model_benchmarks.adapter import (
    AuthorizationSource,
    ModelRequest,
    ResponseClassification,
)
from model_benchmarks.errors import CredentialError
from model_benchmarks.jsonio import dumps_canonical, sha256_hex
from model_benchmarks.schema import EvidenceStatus, ModelConfiguration, ObservedText
from model_benchmarks.simulation import SimulatedAdapter, SimulatedOutcome

TOKEN = b"synthMARKER7f3c9eAbCdEf0123456789"
MARKER = "MARKER7f3c9e"


def patch_os(
    monkeypatch: pytest.MonkeyPatch, name: str, replacement: Callable[..., Any]
) -> None:
    """Preserve the real platform capability when instrumenting its callable."""
    original = getattr(os, name)
    for capability in ("supports_dir_fd", "supports_follow_symlinks"):
        supported = getattr(os, capability)
        if original in supported:
            monkeypatch.setattr(
                os, capability, (supported - {original}) | {replacement}
            )
    monkeypatch.setattr(os, name, replacement)


@pytest.fixture(autouse=True)
def fd_log(
    monkeypatch: pytest.MonkeyPatch,
) -> Iterator[list[tuple[object, int, int | None]]]:
    """Assert fd cleanup after success and every tested failure path."""
    real_open, real_close = os.open, os.close
    live: set[int] = set()
    log: list[tuple[object, int, int | None]] = []

    def tracked_open(
        path: Any, flags: int, mode: int = 0o777, *, dir_fd: int | None = None
    ) -> int:
        fd = real_open(path, flags, mode, dir_fd=dir_fd)
        assert fd not in live
        live.add(fd)
        log.append((path, flags, dir_fd))
        return fd

    def tracked_close(fd: int) -> None:
        real_close(fd)
        live.remove(fd)

    patch_os(monkeypatch, "open", tracked_open)
    monkeypatch.setattr(os, "close", tracked_close)
    yield log
    assert not live


def write_secret(tmp_path: Path, raw: bytes = TOKEN, mode: int = 0o600) -> Path:
    directory = tmp_path / MARKER
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / "synthetic-token"
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        assert os.write(fd, raw) == len(raw)
    finally:
        os.close(fd)
    os.chmod(path, mode)
    return path


def assert_safe(error: CredentialError, path: object) -> None:
    for diagnostic in (
        str(error),
        repr(error),
        repr(error.args),
        error.message,
        error.path,
    ):
        assert MARKER not in diagnostic
        assert str(path) not in diagnostic
        assert TOKEN.decode("ascii") not in diagnostic
    assert error.__cause__ is None
    assert error.__context__ is None


def refused(path: str | Path, message: str | None = None) -> CredentialError:
    with pytest.raises(CredentialError) as caught:
        credentials.load_bearer_credential(path)
    assert_safe(caught.value, path)
    if message is not None:
        assert caught.value.message == message
    return caught.value


def wire_value(source: AuthorizationSource) -> tuple[str, bytes]:
    """Static structural Protocol compatibility checked by both type tools."""
    return source.authorization_header()


@pytest.mark.parametrize("token", [b"a" * 20, b"a" * 4096, TOKEN])
@pytest.mark.parametrize("ending", [b"", b"\n", b"\r\n"])
@pytest.mark.parametrize("mode", [0o400, 0o600])
def test_a_valid_boundaries(
    tmp_path: Path, token: bytes, ending: bytes, mode: int
) -> None:
    path = write_secret(tmp_path, token + ending, mode)
    before = path.stat()
    credential = credentials.load_bearer_credential(path)
    assert wire_value(credential) == ("Authorization", b"Bearer " + token)
    after = path.stat()
    assert (before.st_mode, before.st_ino, before.st_mtime_ns) == (
        after.st_mode,
        after.st_ino,
        after.st_mtime_ns,
    )
    assert path.read_bytes() == token + ending


@pytest.mark.parametrize(
    "token",
    [
        b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-._~+/===",
        b"sk-or-v1-" + b"a" * 40,
        b"YWJjZGVmZ2hpamtsbW5vcA==",
        b"eyJhbGciOiJub25lIn0.eyJzdWIiOiIxIn0.signature-_",
    ],
)
def test_a_formats(tmp_path: Path, token: bytes) -> None:
    assert credentials.load_bearer_credential(
        write_secret(tmp_path, token)
    ).authorization_header() == ("Authorization", b"Bearer " + token)


def test_a_literal_header() -> None:
    credential = credentials.BearerCredential.from_token_bytes(TOKEN)
    assert wire_value(credential) == (
        "Authorization",
        b"Bearer synthMARKER7f3c9eAbCdEf0123456789",
    )


@pytest.mark.parametrize(
    "raw",
    [
        b"",
        b"a" * 19,
        b"a" * 4097,
        b" " + TOKEN,
        TOKEN + b" ",
        TOKEN + b" middle",
        TOKEN + b"\ttab",
        TOKEN + b"\n\n",
        TOKEN + b"\r\n\r\n",
        TOKEN + b"\r",
        TOKEN + b"\rmiddle",
        TOKEN + b"\nmiddle",
        TOKEN + b"\x00",
        TOKEN + b"\x01",
        TOKEN + b"\x7f",
        TOKEN + "é".encode(),
        TOKEN + b"=middle",
        TOKEN + b"@",
        TOKEN + b",",
        TOKEN + b'"',
        b"=" * 20,
    ],
)
def test_b_invalid_file_and_factory(tmp_path: Path, raw: bytes) -> None:
    error = refused(write_secret(tmp_path, raw))
    assert isinstance(error, credentials.CredentialFormatError)
    with pytest.raises(credentials.CredentialFormatError) as caught:
        credentials.BearerCredential.from_token_bytes(raw)
    assert_safe(caught.value, "synthetic-path-not-present")


@pytest.mark.parametrize(
    "mode",
    [0o640, 0o604, 0o644, 0o700, 0o500, 0o610, 0o4600, 0o2600, 0o1600, 0o3600],
)
def test_c_permissions(tmp_path: Path, mode: int) -> None:
    path = write_secret(tmp_path, mode=mode)
    resulting = stat.S_IMODE(path.stat().st_mode)
    if resulting != mode:
        pytest.skip("filesystem did not preserve requested special mode bits")
    refused(path, "credential file has unsafe permissions")


@pytest.mark.parametrize("kind", ["missing", "directory", "fifo", "symlink"])
def test_c_final_object(
    tmp_path: Path, kind: str, fd_log: list[tuple[object, int, int | None]]
) -> None:
    path = tmp_path / MARKER
    if kind == "directory":
        path.mkdir()
    elif kind == "fifo":
        os.mkfifo(path, 0o600)
    elif kind == "symlink":
        path.symlink_to(write_secret(tmp_path / "target"))
    fd_log.clear()
    refused(path)
    assert all(name != path.name for name, _, _ in fd_log)


def test_c_ancestor_symlink(tmp_path: Path) -> None:
    target = write_secret(tmp_path)
    link = tmp_path / "linked"
    link.symlink_to(target.parent, target_is_directory=True)
    refused(link / target.name, "symbolic link or non-directory in credential path")


@pytest.mark.parametrize(
    "path",
    [
        "relative/MARKER7f3c9e",
        "~/MARKER7f3c9e",
        "/private//MARKER7f3c9e",
        "/private/./MARKER7f3c9e",
        "/private/../MARKER7f3c9e",
        "/private/MARKER7f3c9e/",
        "/private/MARKER7f3c9e\x00",
        "/",
    ],
)
def test_c_path_policy(path: str, fd_log: list[tuple[object, int, int | None]]) -> None:
    refused(path)
    assert fd_log == []


def test_c_owner(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = write_secret(tmp_path)
    monkeypatch.setattr(os, "geteuid", lambda: path.stat().st_uid + 1)
    refused(path, "credential file has wrong owner")


def test_cd_invalid_path_encoding(tmp_path: Path) -> None:
    refused(
        str(tmp_path / "MARKER7f3c9e\ud800"), "credential path has an invalid component"
    )


def test_cd_invalid_path_type() -> None:
    with pytest.raises(credentials.CredentialUnavailableError) as caught:
        credentials.load_bearer_credential(cast(str, 7))
    assert_safe(caught.value, "synthetic-path-not-present")


def stat_with(result: os.stat_result, **changes: int) -> os.stat_result:
    fields = list(result)
    for name, value in changes.items():
        fields[getattr(stat, name)] = value
    return os.stat_result(fields)


@pytest.mark.parametrize("field", ["ST_INO", "ST_DEV"])
def test_c_inode_swap(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, field: str
) -> None:
    path = write_secret(tmp_path)
    original = os.fstat

    def replaced(fd: int) -> os.stat_result:
        result = original(fd)
        return stat_with(result, **{field: int(result[getattr(stat, field)]) + 1})

    monkeypatch.setattr(os, "fstat", replaced)
    refused(path, "credential file changed during open")


def test_c_final_symlink_swap(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    target = write_secret(tmp_path)
    link = tmp_path / "link-MARKER7f3c9e"
    link.symlink_to(target)
    original = os.stat
    before = target.stat()

    def replaced(path: Any, *args: Any, **kwargs: Any) -> os.stat_result:
        if path == link.name:
            return before
        return original(path, *args, **kwargs)

    patch_os(monkeypatch, "stat", replaced)
    refused(link, "symbolic link or non-directory in credential path")


def test_c_fifo_swap_nonblocking(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    fd_log: list[tuple[object, int, int | None]],
) -> None:
    # A real FIFO with no writer: opening is safe only with O_NONBLOCK. Fake
    # the pre-open stat, not the open, to exercise the actual kernel flag.
    regular = write_secret(tmp_path)
    before = regular.stat()
    fifo = tmp_path / "fifo-MARKER7f3c9e"
    os.mkfifo(fifo, 0o600)
    original_stat, original_open = os.stat, os.open

    def swapped_stat(path: Any, *args: Any, **kwargs: Any) -> os.stat_result:
        if path == fifo.name:
            return before
        return original_stat(path, *args, **kwargs)

    def checked_open(path: Any, flags: int, *args: Any, **kwargs: Any) -> int:
        if path == fifo.name:
            assert flags & os.O_NONBLOCK
        return original_open(path, flags, *args, **kwargs)

    patch_os(monkeypatch, "stat", swapped_stat)
    patch_os(monkeypatch, "open", checked_open)
    refused(fifo, "credential file must be regular")
    assert fd_log[-1][0] == fifo.name


@pytest.mark.parametrize("lie", [False, True])
def test_c_oversize(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, lie: bool) -> None:
    path = write_secret(tmp_path, b"a" * (5000 if lie else 4099))
    original_fstat, original_read = os.fstat, os.read
    requests: list[int] = []
    if lie:
        monkeypatch.setattr(
            os, "fstat", lambda fd: stat_with(original_fstat(fd), ST_SIZE=20)
        )

    def counted_read(fd: int, size: int) -> bytes:
        requests.append(size)
        return original_read(fd, size)

    monkeypatch.setattr(os, "read", counted_read)
    refused(path, "credential file is too large")
    assert sum(requests) == (4099 if lie else 0)


def test_c_short_reads_actual_length(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = write_secret(tmp_path, TOKEN + b"\r\n")
    original_read, original_fstat = os.read, os.fstat
    monkeypatch.setattr(os, "read", lambda fd, size: original_read(fd, min(size, 3)))
    monkeypatch.setattr(
        os, "fstat", lambda fd: stat_with(original_fstat(fd), ST_SIZE=0)
    )
    assert credentials.load_bearer_credential(path).authorization_header()[1] == (
        b"Bearer " + TOKEN
    )


@pytest.mark.parametrize(
    ("number", "message"),
    [
        (errno.ENOENT, "credential file not found"),
        (errno.ELOOP, "symbolic link or non-directory in credential path"),
        (errno.ENOTDIR, "symbolic link or non-directory in credential path"),
        (errno.EACCES, "credential file not accessible"),
        (errno.EIO, "credential file could not be opened"),
        (errno.EAGAIN, "credential file could not be opened"),
    ],
)
@pytest.mark.parametrize("stage", ["root", "ancestor", "stat", "file", "fstat", "read"])
def test_cd_oserrors(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    number: int,
    message: str,
    stage: str,
) -> None:
    path = write_secret(tmp_path)

    def fail(*args: Any, **kwargs: Any) -> Any:
        raise OSError(number, TOKEN.decode(), str(path))

    if stage in ("root", "ancestor", "file"):
        original = os.open

        def maybe_fail(name: Any, flags: int, *args: Any, **kwargs: Any) -> int:
            if (
                (stage == "root" and name == "/")
                or (stage == "ancestor" and name == MARKER)
                or (stage == "file" and name == path.name)
            ):
                return cast(int, fail())
            return original(name, flags, *args, **kwargs)

        patch_os(monkeypatch, "open", maybe_fail)
    elif stage == "fstat":
        original_fstat = os.fstat
        inode = path.stat().st_ino

        def maybe_fstat(fd: int) -> os.stat_result:
            result = original_fstat(fd)
            if result.st_ino == inode:
                return cast(os.stat_result, fail())
            return result

        patch_os(monkeypatch, "fstat", maybe_fstat)
    else:
        patch_os(monkeypatch, stage, fail)
    refused(path, message)


@pytest.mark.parametrize(
    "missing",
    [
        "O_NOFOLLOW",
        "O_CLOEXEC",
        "O_DIRECTORY",
        "O_NONBLOCK",
        "open_fd",
        "stat_fd",
        "stat_link",
    ],
)
def test_c_platform(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, missing: str
) -> None:
    path = write_secret(tmp_path)
    if missing.startswith("O_"):
        monkeypatch.delattr(os, missing)
    else:
        capability = (
            "supports_follow_symlinks" if missing == "stat_link" else "supports_dir_fd"
        )
        function = os.open if missing == "open_fd" else os.stat
        monkeypatch.setattr(os, capability, getattr(os, capability) - {function})
    refused(path, "platform lacks required safe-open support")


def test_cd_flags(tmp_path: Path, fd_log: list[tuple[object, int, int | None]]) -> None:
    path = write_secret(tmp_path)
    fd_log.clear()
    credentials.load_bearer_credential(path)
    for index, (name, flags, parent) in enumerate(fd_log):
        assert not flags & (os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC)
        assert flags & os.O_CLOEXEC
        assert (parent is None) == (index == 0)
        if index:
            assert flags & os.O_NOFOLLOW
        if name == path.name:
            assert flags & os.O_NONBLOCK
        else:
            assert flags & os.O_DIRECTORY


def test_d_representations_and_assertion_rewriting() -> None:
    credential = credentials.BearerCredential.from_token_bytes(TOKEN)
    other = credentials.BearerCredential.from_token_bytes(TOKEN)
    for text in (
        repr(credential),
        str(credential),
        format(credential, "s"),
        format(credential, ">100"),
        f"{credential}",
        f"{credential!r}",
        f"{credential!s}",
    ):
        assert text == "<BearerCredential redacted>"
    assert credential == credential
    assert credential != other
    assert len({credential, other}) == 2
    with pytest.raises(AssertionError) as caught:
        assert credential == other
    assert TOKEN.decode() not in str(caught.value)
    assert MARKER not in str(caught.value)
    assert "redacted" in str(caught.value)


@pytest.mark.parametrize("protocol", range(pickle.HIGHEST_PROTOCOL + 1))
def test_e_pickle(protocol: int) -> None:
    credential = credentials.BearerCredential.from_token_bytes(TOKEN)
    with pytest.raises(TypeError, match="^credential serialization is forbidden$"):
        pickle.dumps(credential, protocol=protocol)


def test_e_serialization_and_mutation() -> None:
    credential = credentials.BearerCredential.from_token_bytes(TOKEN)
    for operation in (
        copy.copy,
        copy.deepcopy,
        json.dumps,
        dumps_canonical,
        dataclasses.asdict,
        vars,
    ):
        with pytest.raises((TypeError, ValueError)) as caught:
            operation(cast(Any, credential))
        assert TOKEN.decode() not in str(caught.value)
    for refuse_serialization in (credential.__reduce__, credential.__getstate__):
        with pytest.raises(TypeError, match="^credential serialization is forbidden$"):
            refuse_serialization()
    assert not hasattr(credential, "__dict__")
    assert not hasattr(credential, "to_json_obj")
    assert not hasattr(credential, "__iter__")
    for name in ("token", "_BearerCredential__token", "new_attribute"):
        with pytest.raises(AttributeError, match="^credential is immutable$"):
            setattr(credential, name, b"replacement")
        with pytest.raises(AttributeError, match="^credential is immutable$"):
            delattr(credential, name)
    with pytest.raises(TypeError):
        credentials.BearerCredential()
    with pytest.raises(credentials.CredentialFormatError) as caught_format:
        credentials.BearerCredential.from_token_bytes(cast(bytes, TOKEN.decode()))
    assert_safe(caught_format.value, "synthetic-path-not-present")


def model_request() -> ModelRequest:
    configuration = ModelConfiguration(
        provider="simulated",
        adapter="simulated",
        requested_model="model-a",
        parameters={},
        runtime_model=ObservedText(
            status=EvidenceStatus.UNAVAILABLE, reason="not observed"
        ),
    )
    return ModelRequest(
        assignment_text="Return ok.",
        prompt_bytes=b"Return ok.",
        prompt_sha256=sha256_hex(b"Return ok."),
        assignment_fingerprint="a" * 64,
        benchmark_fingerprint="b" * 64,
        configuration=configuration,
        configuration_fingerprint=configuration.configuration_fingerprint(),
    )


def test_e_model_and_exchange_exclude_credentials() -> None:
    request = model_request()
    adapter = SimulatedAdapter(
        "simulated",
        [
            SimulatedOutcome(
                classification=ResponseClassification.COMPLETED,
                answer="ok",
                answer_complete=True,
                response_body=b'{"answer":"ok"}',
            )
        ],
    )
    result = adapter.invoke(request)
    for data in (
        dumps_canonical(request.configuration.to_json_obj()),
        result.exchange_record,
    ):
        assert TOKEN not in data
        assert b"Bearer" not in data
        assert b"Authorization" not in data
    assert all(
        "credential" not in field.name
        for field in dataclasses.fields(ModelConfiguration)
    )


@pytest.mark.parametrize("position", ["beginning", "middle", "end"])
@pytest.mark.parametrize("kind", [bytes, bytearray, memoryview, str])
def test_f_matcher(position: str, kind: type[Any]) -> None:
    credential = credentials.BearerCredential.from_token_bytes(TOKEN)
    raw = {
        "beginning": TOKEN + b"suffix",
        "middle": b"prefix" + TOKEN + b"suffix",
        "end": b"prefix" + TOKEN,
    }[position]
    data = raw.decode() if kind is str else kind(raw)
    before = data[:] if isinstance(data, bytearray) else data
    result = credential.contains_secret(data)
    assert result is True
    assert data == before
    for absent in (TOKEN[:-1], TOKEN.lower(), b"", b"unrelated"):
        input_data = absent.decode() if kind is str else kind(absent)
        assert credential.contains_secret(input_data) is False


def test_f_matcher_limits_and_wrong_type() -> None:
    credential = credentials.BearerCredential.from_token_bytes(TOKEN)
    with pytest.raises(
        TypeError, match="^secret matcher requires bytes, bytearray, memoryview or str$"
    ):
        credential.contains_secret(cast(bytes, 7))
    assert not credential.contains_secret("".join(f"\\u{byte:04x}" for byte in TOKEN))
    interleaved = bytearray(len(TOKEN) * 2)
    interleaved[::2] = TOKEN
    assert credential.contains_secret(memoryview(interleaved)[::2]) is True


def test_g_no_automatic_access(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    fd_log: list[tuple[object, int, int | None]],
) -> None:
    path = write_secret(tmp_path)
    fd_log.clear()
    calls: list[object] = []
    original = builtins.open

    def tracked_builtin(*args: Any, **kwargs: Any) -> Any:
        calls.append(args[0])
        return original(*args, **kwargs)

    monkeypatch.setattr(builtins, "open", tracked_builtin)
    importlib.reload(credentials)
    model_request()
    assert fd_log == []
    assert calls == []
    credentials.load_bearer_credential(path)
    assert calls == []
    assert [entry[0] for entry in fd_log] == ["/", *path.parts[1:]]
