"""Infrastructure acceptance only; comprehensive HTTPS matrix belongs to 2c-3."""

import inspect
import socket
import ssl
from collections.abc import Callable
from contextlib import contextmanager, nullcontext
from pathlib import Path
from typing import Any

import conftest as guard
import pytest
from loopback import (
    TLS,
    TLSServer,
    assert_resources_restored,
    client_context,
    fd_count,
    thread_ids,
)
from test_transport import req

from model_benchmarks.adapter import RequestSendState, TransportFailureCategory
from model_benchmarks.transport import (
    RestrictedHTTPSTransport,
    _Dependencies,
    _standard_context,
)


class SyntheticAuthorization:
    def authorization_header(self) -> tuple[str, bytes]:
        return "Authorization", b"Bearer sk-or-v1-SYNTHETIC-LOOPBACK-ONLY"


def test_loopback_off_by_default() -> None:
    dummy: Any = object()
    for attempt in (
        lambda: socket.socket(),
        lambda: socket.socket.connect(dummy, ("127.0.0.1", 12345)),
    ):
        with guard.expect_network_blocked(), pytest.raises(guard.NetworkAccessBlocked):
            attempt()


@pytest.mark.parametrize("host", ["localhost", "127.0.0.1"])
@pytest.mark.parametrize("name", guard._DNS + ("getfqdn",))
def test_dns_still_denied(
    loopback_network: guard.LoopbackNetwork, host: str, name: str
) -> None:
    function: Any = getattr(socket, name)
    argument: Any = (host, 12345) if name == "getnameinfo" else host
    with guard.expect_network_blocked(), pytest.raises(guard.NetworkAccessBlocked):
        function(argument, 0) if name == "getnameinfo" else function(argument)


@pytest.mark.parametrize("method", ["connect", "connect_ex", "bind"])
@pytest.mark.parametrize(
    "host",
    [
        "localhost",
        "openrouter.ai",
        "192.0.2.1",
        "0.0.0.0",
        "::",
        "::ffff:127.0.0.1",
        "127.0.0.1",
        "::1",
        "SYNTHETIC-MARKER",
    ],
)
def test_denied_addresses_never_delegate(
    loopback_network: guard.LoopbackNetwork,
    monkeypatch: pytest.MonkeyPatch,
    host: str,
    method: str,
) -> None:
    # Exclude the intentionally parameterized caller, not guard frames. Caller
    # arguments/source are outside the diagnostic redaction guarantee (C1).
    __tracebackhide__ = True
    if host not in {"127.0.0.1", "::1"}:
        # Prove address rejection independently of port rejection.
        loopback_network.ports.add(23456)
    calls: list[object] = []
    monkeypatch.setitem(
        guard._ORIGINAL_NETWORK,
        (socket.socket, method),
        lambda *a, **k: calls.append(a),
    )
    # Rebuild this wrapper after replacing the original with a safe sentinel.
    record = guard._CURRENT_RECORD.get()
    monkeypatch.setattr(
        socket.socket,
        method,
        loopback_network.wrapper(
            socket.socket, method, f"socket.socket.{method}", record
        ),
    )
    with socket.socket() as sock:
        with (
            guard.expect_network_blocked(),
            pytest.raises(guard.NetworkAccessBlocked) as caught,
        ):
            getattr(sock, method)((host, 23456))
        assert calls == []
        rendered = str(caught.getrepr())
        assert all(
            value not in rendered for value in (host, "23456", "SYNTHETIC-MARKER")
        )


@pytest.mark.parametrize(
    "family,kind",
    [(socket.AF_INET, socket.SOCK_DGRAM), (socket.AF_UNIX, socket.SOCK_STREAM)],
)
def test_non_tcp_construction_denied(
    loopback_network: guard.LoopbackNetwork, family: int, kind: int
) -> None:
    with guard.expect_network_blocked(), pytest.raises(guard.NetworkAccessBlocked):
        socket.socket(family, kind)


@pytest.mark.parametrize("index", range(len(guard._TARGETS)))
def test_active_exception_denials_never_reach_originals(
    loopback_network: guard.LoopbackNetwork,
    monkeypatch: pytest.MonkeyPatch,
    index: int,
) -> None:
    owner, name, operation = guard._TARGETS[index]
    calls: list[object] = []
    if owner is socket.socket and name == "__init__":
        monkeypatch.setattr(guard, "_C_SOCKET_INIT", lambda *args: calls.append(args))
    monkeypatch.setitem(
        guard._ORIGINAL_NETWORK,
        (owner, name),
        lambda *args, **kwargs: calls.append(args),
    )
    if owner in (socket.socket, ssl.SSLSocket, ssl.SSLContext):
        monkeypatch.setattr(
            owner,
            name,
            loopback_network.wrapper(
                owner, name, operation, guard._CURRENT_RECORD.get()
            ),
        )
    wrapper: Any = getattr(owner, name)
    with (
        guard.expect_network_blocked(operation),
        pytest.raises(guard.NetworkAccessBlocked),
    ):
        wrapper(object(), "synthetic argument", port=443)
    assert calls == []


def test_ipv6_loopback_bind_is_permitted(
    loopback_network: guard.LoopbackNetwork,
) -> None:
    with socket.socket(socket.AF_INET6, socket.SOCK_STREAM) as listener:
        listener.bind(("::1", 0))
        loopback_network.register(listener)
        listener.listen(1)
        assert listener.getsockname()[0] == "::1"


def test_unbound_listen_is_denied(loopback_network: guard.LoopbackNetwork) -> None:
    with socket.socket() as sock:
        with guard.expect_network_blocked(), pytest.raises(guard.NetworkAccessBlocked):
            sock.listen(1)
        assert sock.getsockname() == ("0.0.0.0", 0)


@pytest.mark.parametrize("method", ["connect", "connect_ex", "bind"])
def test_mismatched_address_family_is_denied(
    loopback_network: guard.LoopbackNetwork, method: str
) -> None:
    # Even registered ports cannot send an IPv6 literal to an IPv4 socket's C
    # address conversion (which could otherwise invoke libc name resolution).
    loopback_network.ports.add(23456)
    with (
        socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock,
        guard.expect_network_blocked(),
        pytest.raises(guard.NetworkAccessBlocked),
    ):
        getattr(sock, method)(("::1", 23456))


def test_aliases_adoption_and_dup_denied(
    loopback_network: guard.LoopbackNetwork,
) -> None:
    with socket.socket() as sock:
        for attempt in (
            lambda: socket.socket(fileno=sock.fileno()),
            lambda: socket.fromfd(sock.fileno(), socket.AF_INET, socket.SOCK_STREAM),
            lambda: sock.dup(),
            lambda: socket.socketpair(),
            lambda: socket.SocketType(),
        ):
            with (
                guard.expect_network_blocked(),
                pytest.raises(guard.NetworkAccessBlocked),
            ):
                attempt()
    dummy: Any = object()
    outside_attempts: tuple[Callable[[], object], ...] = (
        lambda: socket.socket.send(dummy, b"synthetic"),
        lambda: client_context().wrap_socket(dummy, server_hostname="openrouter.ai"),
    )
    for outside_attempt in outside_attempts:
        with guard.expect_network_blocked(), pytest.raises(guard.NetworkAccessBlocked):
            outside_attempt()


def _exchange(server: TLSServer) -> Any:
    def resolver(*args: Any) -> Any:
        assert args == ("openrouter.ai", 443, socket.AF_UNSPEC, socket.SOCK_STREAM)
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", server.port))]

    transport = RestrictedHTTPSTransport._for_testing(
        _Dependencies(resolver=resolver, context_factory=client_context, environment={})
    )
    return transport.send(req(), authorization=SyntheticAuthorization())


def test_real_https_smoke_and_cleanup(
    loopback_server: Callable[..., TLSServer],
) -> None:
    fds, threads = fd_count(), thread_ids()
    server = loopback_server()
    result = _exchange(server)
    assert result.failure is None
    assert result.body == b"{}" and result.body_complete
    assert result.send_state is RequestSendState.SENT
    assert server.done.wait(3)
    assert len(server.requests) == 1
    assert b"\r\nhost: openrouter.ai\r\n" in server.requests[0].lower()
    assert (
        b"Authorization: Bearer sk-or-v1-SYNTHETIC-LOOPBACK-ONLY\r\n"
        in server.requests[0]
    )
    assert server.requests[0].endswith(b"\r\n\r\n{}")
    server.close()
    assert all(sock.fileno() == -1 for sock in server.connections)
    assert_resources_restored(fds, threads)


def test_untrusted_fixture_sanity(loopback_server: Callable[..., TLSServer]) -> None:
    server = loopback_server(leaf="untrusted", allow_tls_error=True)
    result = _exchange(server)
    assert result.failure is not None
    assert result.failure.category is TransportFailureCategory.TLS_FAILURE
    assert result.send_state is RequestSendState.NOT_SENT
    assert server.done.wait(3)
    assert server.requests == []
    assert len(server.errors) == 1 and isinstance(server.errors[0], ssl.SSLError)


@pytest.mark.parametrize("fail", [False, True])
def test_scope_restores_on_success_and_failure(fail: bool) -> None:
    before = tuple(inspect.getattr_static(o, n) for o, n, _ in guard._TARGETS)
    before_new = inspect.getattr_static(socket.socket, "__new__")
    outside = socket.socket.__new__(socket.socket)
    record = guard._RejectionRecord()
    with (
        pytest.raises(RuntimeError) if fail else nullcontext(),
        guard._loopback_scope(record) as capability,
    ):
        sock = socket.socket()
        with record.expect(), pytest.raises(guard.NetworkAccessBlocked):
            socket.socket.__init__(outside)
        sock.bind(("127.0.0.1", 0))
        capability.register(sock)
        assert capability.sockets and capability.ports
        if fail:
            raise RuntimeError("synthetic lifecycle failure")
    assert not capability.active and not capability.sockets and not capability.ports
    assert not capability.allocated
    assert inspect.getattr_static(socket.socket, "__new__") is before_new
    assert sock.fileno() == -1
    assert all(
        inspect.getattr_static(o, n) is prior
        for (o, n, _), prior in zip(guard._TARGETS, before, strict=True)
    )
    with guard.expect_network_blocked(), pytest.raises(guard.NetworkAccessBlocked):
        sock.connect(("127.0.0.1", 23456))
    record.verify()


@pytest.mark.parametrize("fail", [False, True])
def test_actual_fixture_finalizers_close_before_withdrawal(fail: bool) -> None:
    before = tuple(inspect.getattr_static(o, n) for o, n, _ in guard._TARGETS)
    fds, threads = fd_count(), thread_ids()
    network_body = contextmanager(inspect.unwrap(guard.loopback_network))
    server_body = contextmanager(inspect.unwrap(guard.loopback_server))
    with (
        pytest.raises(RuntimeError) if fail else nullcontext(),
        network_body(None) as capability,
    ):
        with server_body(capability) as start:
            server = start()
            if fail:
                raise RuntimeError("synthetic fixture failure")
        assert capability.active
        assert not server.thread.is_alive() and server.listener.fileno() == -1
    assert not capability.active and not capability.sockets and not capability.ports
    assert not server.thread.is_alive() and server.listener.fileno() == -1
    assert all(
        inspect.getattr_static(o, n) is prior
        for (o, n, _), prior in zip(guard._TARGETS, before, strict=True)
    )
    assert_resources_restored(fds, threads)


def test_trust_is_test_only(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    keylog = tmp_path / "keylog"
    monkeypatch.setenv("SSLKEYLOGFILE", str(keylog))
    synthetic = ssl.PEM_cert_to_DER_cert((TLS / "trusted-ca.cert.pem").read_text())
    production = _standard_context()
    assert synthetic not in production.get_ca_certs(binary_form=True)
    context = client_context()
    assert context.get_ca_certs(binary_form=True) == [synthetic]
    assert context.cert_store_stats() == {"x509": 1, "crl": 0, "x509_ca": 1}
    assert context.check_hostname and context.verify_mode == ssl.CERT_REQUIRED
    assert context.minimum_version == ssl.TLSVersion.TLSv1_2
    assert context.verify_flags == production.verify_flags
    assert context.keylog_filename is production.keylog_filename is None
    assert not keylog.exists()
