"""Guard regressions use wrappers, dummy receivers and sentinels, never sockets."""

import _socket as c_socket
import ast
import inspect
import socket
import ssl
import threading
from collections.abc import Callable, Generator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import conftest as guard
import pytest
import test_transport
from test_transport import TOKEN, Harness, Source, req

from model_benchmarks.adapter import RequestSendState, TransportFailureCategory
from model_benchmarks.transport import (
    RestrictedHTTPSTransport,
    _resolve,
    _socket,
    _standard_context,
)

# Collection-time identity snapshots only: never invoke these saved originals.
_ORIGINALS = tuple(
    inspect.getattr_static(owner, name) for owner, name, _ in guard._TARGETS
)
_SOCKET_CLASS = socket.socket
_SOCKET_INIT = socket.socket.__init__
_MARKERS = (
    "sk-or-v1-SYNTHETICMARKER",
    "SYNTHETIC-DESTINATION-MARKER",
    "SYNTHETIC-HEADER-BODY-MARKER",
)


def test_default_seams_swallowed_reproduction() -> None:
    record = guard._RejectionRecord()
    with pytest.MonkeyPatch.context() as patches:
        guard._apply_network_guard(patches, record)
        fixture_body: Callable[[], Generator[None]] = inspect.unwrap(
            test_transport.no_network
        )
        with contextmanager(fixture_body)():
            result = RestrictedHTTPSTransport().send(
                req(body=_MARKERS[2].encode()), authorization=Source()
            )
        assert result.failure is not None
        assert result.failure.category is TransportFailureCategory.DNS_FAILURE
        assert result.send_state is RequestSendState.NOT_SENT
        with pytest.raises(pytest.fail.Exception) as caught:
            record.verify()
    assert str(caught.value) == (
        "unacknowledged network rejections: 1; socket.getaddrinfo: 1"
    )
    assert all(
        marker not in str(caught.value) for marker in (*_MARKERS, TOKEN.decode())
    )


def test_default_transport_failure_can_be_explicitly_acknowledged() -> None:
    with guard.expect_network_blocked("socket.getaddrinfo"):
        result = RestrictedHTTPSTransport().send(req(), authorization=Source())
    assert result.failure is not None
    assert result.failure.category is TransportFailureCategory.DNS_FAILURE


def test_automatic_activation() -> None:
    # No fixture requested by this ordinary test.
    assert socket.socket is _SOCKET_CLASS
    assert socket.socket.__init__ is not _SOCKET_INIT
    assert issubclass(ssl.SSLSocket, socket.socket)
    assert not isinstance(object(), socket.socket)
    with (
        guard.expect_network_blocked("socket.getaddrinfo"),
        pytest.raises(guard.NetworkAccessBlocked, match=r"^socket.getaddrinfo$"),
    ):
        socket.getaddrinfo("api.example.invalid", 443)


@pytest.mark.parametrize("index", range(len(guard._TARGETS)))
def test_every_entry_blocks_before_underlying_call(index: int) -> None:
    owner, name, operation = guard._TARGETS[index]
    active = inspect.getattr_static(owner, name)
    assert active is not _ORIGINALS[index]
    calls: list[object] = []

    def sentinel(*args: object, **kwargs: object) -> None:
        calls.append((args, kwargs))

    # Even a regression that forwards to the replaced original can only reach a
    # recording sentinel, not a real networking function. No original is called.
    with pytest.MonkeyPatch.context() as underlying:
        underlying.setattr(owner, name, sentinel)
        with pytest.MonkeyPatch.context() as nested:
            record = guard._RejectionRecord()
            guard._apply_network_guard(nested, record)
            wrapper: Any = getattr(owner, name)
            assert wrapper is not sentinel
            with (
                record.expect(operation),
                pytest.raises(guard.NetworkAccessBlocked) as caught,
            ):
                wrapper(object(), "synthetic argument", port=443)
            assert caught.value.args == (operation,)
            assert caught.value.__cause__ is caught.value.__context__ is None
            assert calls == []
            record.verify()
        assert inspect.getattr_static(owner, name) is sentinel
    assert inspect.getattr_static(owner, name) is active


def test_python_constructor_never_reaches_c_initialization() -> None:
    # socket.__new__ allocates an uninitialized Python wrapper; its guarded
    # __init__ never reaches _socket.socket.__init__, which would create an fd.
    assert socket.socket.__init__.__module__ == guard.__name__
    with (
        guard.expect_network_blocked("socket.socket.__init__"),
        pytest.raises(guard.NetworkAccessBlocked, match=r"^socket.socket.__init__$"),
    ):
        socket.socket()
    with (
        guard.expect_network_blocked("SSLSocket.__init__"),
        pytest.raises(guard.NetworkAccessBlocked, match=r"^SSLSocket.__init__$"),
    ):
        ssl.SSLSocket()


@pytest.mark.parametrize(
    "destination",
    ["api.example.invalid", "203.0.113.5", "localhost", "127.0.0.1", "::1"],
)
@pytest.mark.parametrize("route", ["dns", "connection", "connect", "bind"])
def test_no_destination_exceptions(destination: str, route: str) -> None:
    dummy: Any = object()
    functions: dict[str, Callable[[], object]] = {
        "dns": lambda: socket.getaddrinfo(destination, 443),
        "connection": lambda: socket.create_connection((destination, 443)),
        # Unbound guarded methods accept a dummy: no socket instance/fd needed.
        "connect": lambda: socket.socket.connect(dummy, (destination, 443)),
        "bind": lambda: socket.socket.bind(dummy, (destination, 443)),
    }
    with guard.expect_network_blocked(), pytest.raises(guard.NetworkAccessBlocked):
        functions[route]()


def test_diagnostics_do_not_contain_arguments() -> None:
    operation: Any = socket.create_connection
    with (
        guard.expect_network_blocked(),
        pytest.raises(guard.NetworkAccessBlocked) as caught,
    ):
        operation(_MARKERS, headers=_MARKERS, body=_MARKERS)
    error = caught.value
    assert error.__cause__ is error.__context__ is None
    assert error.__suppress_context__ is True
    assert not isinstance(error, OSError)
    rendered = (
        str(error),
        repr(error),
        repr(error.args),
        repr(error.__cause__),
        repr(error.__context__),
        str(caught.getrepr()),
    )
    assert all(marker not in text for marker in _MARKERS for text in rendered)


def test_required_entry_point_inventory() -> None:
    dns = {
        "getaddrinfo",
        "gethostbyname",
        "gethostbyname_ex",
        "gethostbyaddr",
        "getnameinfo",
    }
    operations = {
        "__init__",
        "connect",
        "connect_ex",
        "bind",
        "listen",
        "accept",
        "send",
        "sendall",
        "sendto",
        "sendmsg",
        "recv",
        "recv_into",
        "recvfrom",
        "recvfrom_into",
        "recvmsg",
        "recvmsg_into",
        "dup",
    }
    expected = (
        (
            socket,
            dns
            | {
                "create_connection",
                "create_server",
                "socketpair",
                "fromfd",
                "dup",
                "fromshare",
                "SocketType",
            },
        ),
        (c_socket, dns | {"socket", "SocketType", "socketpair", "dup", "fromshare"}),
        (socket.socket, operations),
        (ssl.SSLContext, {"wrap_socket", "wrap_bio"}),
        (
            ssl.SSLSocket,
            operations | {"_create", "do_handshake", "write", "read", "unwrap"},
        ),
        (ssl.SSLObject, {"do_handshake"}),
    )
    for owner, names in expected:
        actual = {name for target, name, _ in guard._TARGETS if target is owner}
        assert actual == {name for name in names if hasattr(owner, name)}


def test_active_caller_exception_is_not_retained_as_context() -> None:
    operation: Any = socket.create_connection
    with (
        guard.expect_network_blocked(),
        pytest.raises(guard.NetworkAccessBlocked) as caught,
    ):
        try:
            raise OSError(*_MARKERS)
        except OSError:
            operation(*_MARKERS)
    assert caught.value.__cause__ is caught.value.__context__ is None
    assert all(marker not in str(caught.getrepr()) for marker in _MARKERS)


def test_transport_success_with_injected_doubles() -> None:
    harness = Harness()
    result = harness.run()
    assert result.failure is None
    assert result.body_complete and result.body == b"{}"
    assert harness.dns_calls == harness.socket_calls == harness.sock.writes == 1
    assert harness.sock.closed and harness.file.closed
    # Default seams still deny; injected resolver/socket/context need no permits.
    for function in (_resolve, _socket):
        with guard.expect_network_blocked(), pytest.raises(guard.NetworkAccessBlocked):
            function("synthetic")


def test_local_ca_context_still_works() -> None:
    context = _standard_context()
    assert context.check_hostname
    assert context.verify_mode == ssl.CERT_REQUIRED
    assert context.minimum_version >= ssl.TLSVersion.TLSv1_2
    reference = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    reference.load_default_certs(ssl.Purpose.SERVER_AUTH)
    assert isinstance(reference, ssl.SSLContext)
    assert reference.keylog_filename is None


@pytest.mark.parametrize("preexisting", [False, True])
def test_local_ca_context_ignores_keylog_environment(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, preexisting: bool
) -> None:
    path = tmp_path / "synthetic-keylog.txt"
    content = b"known synthetic content\n"
    before_mtime = None
    if preexisting:
        path.write_bytes(content)
        before_mtime = path.stat().st_mtime_ns
    monkeypatch.setenv("SSLKEYLOGFILE", str(path))
    test_local_ca_context_still_works()
    if preexisting:
        assert path.read_bytes() == content
        assert path.stat().st_mtime_ns == before_mtime
    else:
        assert not path.exists()


@pytest.mark.parametrize("fail", [False, True])
def test_nested_lifecycle_restores_every_identity(fail: bool) -> None:
    before = tuple(inspect.getattr_static(o, n) for o, n, _ in guard._TARGETS)
    try:
        with pytest.MonkeyPatch.context() as patches:
            guard._apply_network_guard(patches, guard._RejectionRecord())
            for (owner, name, _), previous in zip(guard._TARGETS, before, strict=True):
                assert inspect.getattr_static(owner, name) is not previous
            if fail:
                raise RuntimeError("synthetic lifecycle failure")
    except RuntimeError:
        assert fail
    after = tuple(inspect.getattr_static(o, n) for o, n, _ in guard._TARGETS)
    assert all(a is b for a, b in zip(before, after, strict=True))


@pytest.mark.parametrize("index", range(4))
def test_transport_module_keeps_recording_guard(index: int) -> None:
    names = (
        (socket, "socket"),
        (socket, "create_connection"),
        (socket, "getaddrinfo"),
        (ssl.SSLContext, "wrap_socket"),
    )
    before = tuple(inspect.getattr_static(o, n) for o, n in names)
    fixture_body: Callable[[], Generator[None]] = inspect.unwrap(
        test_transport.no_network
    )
    with contextmanager(fixture_body)():
        assert all(
            inspect.getattr_static(o, n) is previous
            for (o, n), previous in zip(names, before, strict=True)
        )
        owner, name = names[index]
        operation: Any = getattr(owner, name)
        # The constructor remains a class: its initializer is the wrapper.
        wrapper = operation.__init__ if name == "socket" else operation
        assert wrapper.__module__ == guard.__name__
        assert wrapper.__qualname__ == "_blocker.<locals>.blocked"
        with guard.expect_network_blocked(), pytest.raises(guard.NetworkAccessBlocked):
            operation()
    assert all(
        inspect.getattr_static(o, n) is previous
        for (o, n), previous in zip(names, before, strict=True)
    )


def test_transport_module_fixture_only_checks_dns_workers() -> None:
    fixture_body = inspect.unwrap(test_transport.no_network)
    tree = ast.parse(inspect.getsource(fixture_body))
    function = next(node for node in tree.body if isinstance(node, ast.FunctionDef))
    assert [type(node) for node in function.body] == [ast.Assert, ast.Expr, ast.Assert]
    assert isinstance(function.body[1], ast.Expr)
    assert isinstance(function.body[1].value, ast.Yield)
    assert ast.unparse(function.body[0]) == "assert _dns_workers_for_testing() == 0"
    assert ast.unparse(function.body[2]) == "assert _dns_workers_for_testing() == 0"


def _swallow_dns_rejection() -> bool:
    try:
        socket.getaddrinfo(_MARKERS[1], 443)
    except Exception:
        return True
    return False


@pytest.mark.parametrize("worker", [False, True])
def test_swallowed_rejection_is_detected(worker: bool) -> None:
    record = guard._RejectionRecord()
    with pytest.MonkeyPatch.context() as patches:
        guard._apply_network_guard(patches, record)
        if worker:
            thread = threading.Thread(target=_swallow_dns_rejection)
            thread.start()
            thread.join(2)
            assert not thread.is_alive()
        else:
            _swallow_dns_rejection()
        with pytest.raises(pytest.fail.Exception) as caught:
            record.verify()
    assert str(caught.value) == (
        "unacknowledged network rejections: 1; socket.getaddrinfo: 1"
    )
    assert all(marker not in str(caught.value) for marker in _MARKERS)


def test_acknowledgment_requires_at_least_one_rejection() -> None:
    with (
        pytest.raises(pytest.fail.Exception, match="zero rejections"),
        guard.expect_network_blocked(),
    ):
        pass


def test_acknowledgment_checks_operation_names() -> None:
    with (
        pytest.raises(pytest.fail.Exception, match="operation mismatch"),
        guard.expect_network_blocked("socket.create_connection"),
    ):
        _swallow_dns_rejection()


@pytest.mark.parametrize("worker", [False, True])
def test_acknowledgment_keeps_patches_and_accepts_swallowed_rejection(
    worker: bool,
) -> None:
    before = tuple(inspect.getattr_static(o, n) for o, n, _ in guard._TARGETS)
    with guard.expect_network_blocked("socket.getaddrinfo"):
        if worker:
            thread = threading.Thread(target=_swallow_dns_rejection)
            thread.start()
            thread.join(2)
            assert not thread.is_alive()
        else:
            _swallow_dns_rejection()
    assert all(
        inspect.getattr_static(o, n) is previous
        for (o, n, _), previous in zip(guard._TARGETS, before, strict=True)
    )


def test_late_worker_rejection_is_not_acknowledged() -> None:
    record = guard._RejectionRecord()
    entered = threading.Event()
    release = threading.Event()

    def late() -> None:
        entered.set()
        release.wait()
        _swallow_dns_rejection()

    with pytest.MonkeyPatch.context() as patches:
        guard._apply_network_guard(patches, record)
        thread = threading.Thread(target=late)
        try:
            with record.expect("socket.getaddrinfo"):
                thread.start()
                assert entered.wait(2)
                _swallow_dns_rejection()
            release.set()
            thread.join(2)
            assert not thread.is_alive()
            with pytest.raises(pytest.fail.Exception) as caught:
                record.verify()
            assert str(caught.value) == (
                "unacknowledged network rejections: 1; socket.getaddrinfo: 1"
            )
        finally:
            release.set()
            thread.join(2)


def test_acknowledgment_does_not_erase_earlier_rejection() -> None:
    record = guard._RejectionRecord()
    with pytest.MonkeyPatch.context() as patches:
        guard._apply_network_guard(patches, record)
        _swallow_dns_rejection()
        with record.expect():
            _swallow_dns_rejection()
        with pytest.raises(pytest.fail.Exception, match="rejections: 1;"):
            record.verify()


def test_rejection_counts_are_thread_safe_and_sanitized() -> None:
    record = guard._RejectionRecord()
    with pytest.MonkeyPatch.context() as patches:
        guard._apply_network_guard(patches, record)
        threads = [threading.Thread(target=_swallow_dns_rejection) for _ in range(16)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(2)
            assert not thread.is_alive()
        with pytest.raises(pytest.fail.Exception) as caught:
            record.verify()
        assert str(caught.value) == (
            "unacknowledged network rejections: 16; socket.getaddrinfo: 16"
        )
        assert all(marker not in str(caught.value) for marker in _MARKERS)


def test_only_explicit_fixture_permits_loopback(pytestconfig: pytest.Config) -> None:
    tree = ast.parse(Path(guard.__file__).read_text())
    assert {node.name for node in tree.body if isinstance(node, ast.FunctionDef)} == {
        "_blocker",
        "_apply_network_guard",
        "_network_guard",
        "expect_network_blocked",
        "_loopback_scope",
        "loopback_network",
        "loopback_server",
    }
    for name in ("loopback_network", "loopback_server"):
        explicit = next(
            node
            for node in tree.body
            if isinstance(node, ast.FunctionDef) and node.name == name
        )
        assert [ast.unparse(node) for node in explicit.decorator_list] == [
            "pytest.fixture"
        ]
    capability = next(
        node
        for node in tree.body
        if isinstance(node, ast.FunctionDef) and node.name == "loopback_network"
    )
    assert [arg.arg for arg in capability.args.args] == ["_network_guard"]
    fixture = next(
        node
        for node in tree.body
        if isinstance(node, ast.FunctionDef) and node.name == "_network_guard"
    )
    assert len(fixture.decorator_list) == 1
    assert ast.unparse(fixture.decorator_list[0]) == "pytest.fixture(autouse=True)"
    fixture_calls = {
        ast.unparse(node.func)
        for node in ast.walk(fixture)
        if isinstance(node, ast.Call)
    }
    assert "_apply_network_guard" in fixture_calls
    assert "record.verify" in fixture_calls
    assert not any(isinstance(node, (ast.If, ast.IfExp)) for node in ast.walk(fixture))
    assert any(isinstance(node, ast.Yield) for node in ast.walk(fixture))
    apply = next(
        node
        for node in tree.body
        if isinstance(node, ast.FunctionDef) and node.name == "_apply_network_guard"
    )
    assert not any(isinstance(node, (ast.If, ast.IfExp)) for node in ast.walk(apply))
    for function in (
        next(
            node
            for node in tree.body
            if isinstance(node, ast.FunctionDef)
            and node.name == "expect_network_blocked"
        ),
        next(
            node
            for node in tree.body
            if isinstance(node, ast.ClassDef) and node.name == "_RejectionRecord"
        ),
    ):
        assert not any(
            isinstance(node, ast.Attribute)
            and node.attr in {"setattr", "delattr", "undo", "setenv", "delenv"}
            for node in ast.walk(function)
        )
    assert not any(
        isinstance(node, ast.Attribute) and node.attr in {"environ", "getenv", "skip"}
        for node in ast.walk(tree)
    )
    assert not any(
        isinstance(node, (ast.Import, ast.ImportFrom))
        and "os" in ast.unparse(node).split()
        for node in ast.walk(tree)
    )
    assert not any(
        isinstance(node, ast.Name)
        and node.id in {"pytest_addoption", "pytest_configure"}
        for node in ast.walk(tree)
    )
    assert not any(
        "network" in marker.lower() for marker in pytestconfig.getini("markers")
    )
    assert not any("network" in name.lower() for name in vars(pytestconfig.option))
