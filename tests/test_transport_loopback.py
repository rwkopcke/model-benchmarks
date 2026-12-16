"""Real, synthetic-only HTTPS matrix. No production code or trust is replaced.

All requests use one numeric resolver answer and the real socket/TLS/clock/thread
implementations. Timing bounds are observations with slack, not return guarantees.
"""

import math
import socket
import ssl
import struct
import threading
import time
import warnings
from collections.abc import Callable, Iterator
from contextlib import suppress
from dataclasses import replace
from typing import Any, cast

import conftest as guard
import pytest
from loopback import (
    Chunk,
    Script,
    TLSServer,
    assert_resources_restored,
    client_context,
    fd_count,
    thread_ids,
)
from test_loopback_infra import SyntheticAuthorization
from test_transport import req

from model_benchmarks.adapter import (
    ChargeStatus,
    TransportLimits,
    TransportOutcome,
)
from model_benchmarks.adapter import RequestSendState as State
from model_benchmarks.adapter import TransportFailureCategory as Category
from model_benchmarks.transport import (
    RestrictedHTTPSTransport,
    _Dependencies,
    _dns_workers_for_testing,
    _socket,
    _timer,
)

LIMITS = TransportLimits(
    connect_timeout_s=1,
    inactivity_timeout_s=1,
    write_timeout_s=1,
    deadline_target_s=3,
    watchdog_grace_s=1,
)
JSON = b"Content-Type: application/json\r\n"
SECRET = SyntheticAuthorization().authorization_header()[1][7:]


@pytest.fixture
def servers(
    loopback_server: Callable[..., TLSServer],
) -> Iterator[Callable[..., TLSServer]]:
    """Every matrix case, including failing assertions, checks all resource owners."""
    fds, threads = fd_count(), thread_ids()
    started: list[TLSServer] = []
    assert _dns_workers_for_testing() == 0

    def start(**kwargs: Any) -> TLSServer:
        server = loopback_server(**kwargs)
        started.append(server)
        return server

    try:
        yield start
    finally:
        for server in started:
            server.close()
            assert server.listener.fileno() == -1
            assert all(sock.fileno() == -1 for sock in server.connections)
            assert not server.thread.is_alive()
        assert _dns_workers_for_testing() == 0
        assert_resources_restored(fds, threads)
        # The recording guard also verifies at teardown; explicitly require no
        # rejected DNS (or other operation) in this entire matrix.
        assert guard._CURRENT_RECORD.get()._rejections == []


def exchange(
    server: TLSServer,
    *,
    body: bytes = b"{}",
    limits: TransportLimits = LIMITS,
    socket_factory: Callable[..., Any] = _socket,
    schedule: Callable[..., Any] = _timer,
) -> TransportOutcome:
    resolutions: list[tuple[Any, ...]] = []
    sockets: list[socket.socket] = []

    def resolve(*args: Any) -> Any:
        resolutions.append(args)
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", server.port))]

    def connect_socket(*args: Any) -> Any:
        sock = socket_factory(*args)
        sockets.append(sock)
        return sock

    transport = RestrictedHTTPSTransport._for_testing(
        _Dependencies(
            resolver=resolve,
            socket_factory=connect_socket,
            context_factory=client_context,
            schedule=schedule,
            environment={},
        )
    )
    started = time.monotonic()
    outcome = transport.send(
        replace(req(), body=body, limits=limits), authorization=SyntheticAuthorization()
    )
    elapsed = time.monotonic() - started
    assert resolutions == [("openrouter.ai", 443, socket.AF_UNSPEC, socket.SOCK_STREAM)]
    assert len(sockets) == 1 and sockets[0].fileno() == -1
    assert elapsed < limits.deadline_target_s + limits.watchdog_grace_s + 1
    if outcome.failure is not None:
        assert outcome.failure.charge_status is (
            ChargeStatus.NOT_SENT
            if outcome.send_state is State.NOT_SENT
            else ChargeStatus.UNKNOWN
        )
    print(
        f"observed {outcome.failure.category if outcome.failure else 'success'} "
        f"{outcome.send_state} {elapsed:.3f}s received={outcome.received_len}"
    )
    return outcome


def check(
    outcome: TransportOutcome,
    category: Category | None = None,
    state: State = State.SENT,
) -> None:
    assert outcome.send_state is state
    if category is None:
        assert outcome.failure is None and outcome.body_complete
    else:
        assert outcome.failure is not None and outcome.failure.category is category
        assert not outcome.body_complete


def response(body: bytes = b"{}", *, headers: bytes = b"", status: int = 200) -> bytes:
    return f"HTTP/1.1 {status} Synthetic\r\n".encode() + JSON + headers + b"\r\n" + body


@pytest.mark.parametrize("leaf", ["good", "wrong-host", "untrusted", "expired"])
def test_certificates_sni_and_numeric_resolution(
    servers: Callable[..., TLSServer], leaf: str
) -> None:
    server = servers(leaf=leaf, allow_tls_error=leaf != "good")
    outcome = exchange(server)
    assert server.done.wait(3)
    assert server.server_names == ["openrouter.ai"]
    if leaf == "good":
        check(outcome)
        assert len(server.requests) == 1
        assert server.local_addresses == [("127.0.0.1", server.port)]
        assert server.tls_versions[0] in {"TLSv1.2", "TLSv1.3"}
    else:
        check(outcome, Category.TLS_FAILURE, State.NOT_SENT)
        assert server.requests == [] and outcome.received_len == 0
        assert len(server.errors) == 1 and isinstance(server.errors[0], ssl.SSLError)


def test_sub_tls12_server(servers: Callable[..., TLSServer]) -> None:
    def configure(context: ssl.SSLContext) -> None:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", DeprecationWarning)
            context.minimum_version = ssl.TLSVersion.TLSv1_1
            context.maximum_version = ssl.TLSVersion.TLSv1_1
        # Permit old ciphers on the synthetic server only, so rejection is not
        # merely the server's default security level. Client remains unchanged.
        context.set_ciphers("DEFAULT:@SECLEVEL=0")

    server = servers(configure_context=configure, allow_tls_error=True)
    check(exchange(server), Category.TLS_FAILURE, State.NOT_SENT)
    assert server.done.wait(3)
    assert server.requests == []
    assert len(server.errors) == 1 and isinstance(server.errors[0], ssl.SSLError)
    print(f"TLS 1.1 handshake refusal: {server.errors[0].reason}")


def test_registered_closed_listener_connect_failure(
    servers: Callable[..., TLSServer],
) -> None:
    server = servers()
    server.close()  # Registration persists, but the kernel listener is gone.
    check(exchange(server), Category.CONNECT_FAILURE, State.NOT_SENT)
    assert server.requests == []


@pytest.mark.parametrize(
    "headers,body,category,expected_body,received",
    [
        (b"Content-Length: 2\r\n", b"{}", None, b"{}", 2),
        (b"Content-Length: 3\r\n", b"{}", Category.INCOMPLETE_BODY, b"{}", 2),
        (b"Transfer-Encoding: chunked\r\n", b"2\r\n{}\r\n0\r\n\r\n", None, b"{}", 2),
        (b"Transfer-Encoding: chunked\r\n", b"z\r\n", Category.PROTOCOL_ERROR, b"", 0),
        (b"", b"{}", None, b"{}", 2),
        (b"Content-Encoding: gzip\r\n", b"", Category.UNSUPPORTED_ENCODING, b"", 0),
    ],
    ids=["length", "incomplete", "chunked", "malformed", "close-notify", "encoding"],
)
def test_http_framing(
    servers: Callable[..., TLSServer],
    headers: bytes,
    body: bytes,
    category: Category | None,
    expected_body: bytes,
    received: int,
) -> None:
    server = servers(script=Script((Chunk(response(body, headers=headers)),)))
    outcome = exchange(server)
    check(outcome, category)
    assert outcome.body == expected_body
    assert outcome.received_len == received
    assert outcome.body_complete is (category is None)


@pytest.mark.parametrize("status,cap", [(200, 4 * 1024 * 1024), (400, 64 * 1024)])
@pytest.mark.parametrize("framing", ["length", "chunked", "close"])
@pytest.mark.parametrize("extra", [0, 1])
def test_body_caps(
    servers: Callable[..., TLSServer], status: int, cap: int, framing: str, extra: int
) -> None:
    size = cap + extra
    payload = b"x" * size
    headers = b""
    if framing == "length":
        headers = f"Content-Length: {size}\r\n".encode()
    elif framing == "chunked":
        headers = b"Transfer-Encoding: chunked\r\n"
        payload = f"{size:x}\r\n".encode() + payload + b"\r\n0\r\n\r\n"

    def script(server: TLSServer, stream: ssl.SSLSocket) -> None:
        server.read_request(stream)
        # Declared oversize: withhold all payload until the client has returned.
        stream.sendall(response(b"", headers=headers, status=status))
        if framing == "length" and extra:
            server.stop.wait(2)
            return
        with suppress(OSError):  # Client may close immediately upon cap+1.
            stream.sendall(payload)
            stream.unwrap()

    outcome = exchange(servers(script=script))
    check(outcome, Category.RESPONSE_TOO_LARGE if extra else None)
    expected = 0 if framing == "length" and extra else size
    assert outcome.received_len == expected
    assert outcome.body == b"x" * min(expected, cap)


@pytest.mark.parametrize("wire_bytes", [65536, 65537])
def test_header_line_wire_boundary(
    servers: Callable[..., TLSServer], wire_bytes: int
) -> None:
    # Count the actual name, colon, value AND CRLF; no reconstructed whitespace.
    line = b"X:" + b"a" * (wire_bytes - 4) + b"\r\n"
    assert len(line) == wire_bytes
    server = servers(script=Script((Chunk(response(headers=line)),)))
    check(exchange(server), Category.PROTOCOL_ERROR if wire_bytes > 65536 else None)


@pytest.mark.parametrize("fields", [99, 100])
def test_header_count(servers: Callable[..., TLSServer], fields: int) -> None:
    # Content-Type is one field; the blank terminator consumes the 100th slot.
    headers = b"X: a\r\n" * (fields - 1)
    server = servers(script=Script((Chunk(response(headers=headers)),)))
    check(exchange(server), Category.PROTOCOL_ERROR if fields == 100 else None)


def test_redirect_not_followed_or_retained(servers: Callable[..., TLSServer]) -> None:
    server = servers(
        script=Script(
            (Chunk(response(headers=b"Location: https://invalid/\r\n", status=302)),)
        )
    )
    outcome = exchange(server)
    check(outcome)
    assert outcome.status == 302
    assert all(name.lower() != "location" for name, _ in outcome.headers)
    assert len(server.requests) == 1  # exchange also asserts exactly one socket.


def small_socket(*args: Any) -> socket.socket:
    sock = cast(socket.socket, _socket(*args))
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 4096)
    return sock


def small_receive(server: TLSServer, raw: socket.socket) -> None:
    raw.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4096)


def test_aggregate_write_deadline(
    servers: Callable[..., TLSServer], monkeypatch: pytest.MonkeyPatch
) -> None:
    accepted: list[tuple[float, int]] = []
    budgets: list[float] = []
    timeout_sets: list[float | None] = []
    write_start: list[float] = []
    main_thread = threading.get_ident()
    original_send = ssl.SSLSocket.send
    original_settimeout = ssl.SSLSocket.settimeout

    def settimeout(stream: ssl.SSLSocket, value: float | None) -> None:
        original_settimeout(stream, value)
        if threading.get_ident() == main_thread:
            timeout_sets.append(value)

    def send(stream: ssl.SSLSocket, data: Any, flags: int = 0) -> int:
        if not write_start:
            write_start.append(time.monotonic())
        timeout = stream.gettimeout()
        assert timeout is not None
        assert math.isclose(
            cast(float, timeout_sets[-1]), timeout, rel_tol=0, abs_tol=1e-6
        )
        budgets.append(timeout)
        # Delay the first two REAL sends, spreading successful progress across
        # 60% of the budget. A reset-per-write mutant would still grant the
        # blocking third send a fresh second and finish around 1.6s, not 1s.
        if len(accepted) < 2:
            threading.Event().wait(0.3)
        count = original_send(stream, data, flags)
        accepted.append((time.monotonic() - write_start[0], count))
        return count

    monkeypatch.setattr(ssl.SSLSocket, "send", send)
    monkeypatch.setattr(ssl.SSLSocket, "settimeout", settimeout)

    def never_read(server: TLSServer, stream: ssl.SSLSocket) -> None:
        server.stop.wait(2)

    server = servers(script=never_read, before_handshake=small_receive)
    outcome = exchange(server, body=b"x" * (1024 * 1024), socket_factory=small_socket)
    check(outcome, Category.INACTIVITY_TIMEOUT, State.UNCERTAIN)
    write_elapsed = time.monotonic() - write_start[0]
    assert 0.8 <= write_elapsed < 1.5  # 1s aggregate budget + 0.5s timing slack
    assert server.requests == []
    assert len(accepted) >= 2
    assert 0.25 <= accepted[0][0] < accepted[1][0] < 1
    assert accepted[1][0] - accepted[0][0] >= 0.25
    assert 0 < sum(count for _, count in accepted) < 1024 * 1024
    assert len(budgets) == len(accepted) + 1
    assert all(
        0 < later < earlier <= 1
        for earlier, later in zip(budgets[:-1], budgets[1:], strict=True)
    )
    assert budgets[0] - budgets[-1] >= 0.5
    assert outcome.failure is not None
    assert outcome.failure.charge_status is ChargeStatus.UNKNOWN
    print(
        f"write progress (seconds, bytes): {accepted}; "
        f"write elapsed={write_elapsed:.3f}s"
    )
    print(f"aggregate write socket budgets: {budgets}")


@pytest.mark.parametrize("phase", ["handshake", "status", "headers", "body"])
def test_stalls(servers: Callable[..., TLSServer], phase: str) -> None:
    def handshake_stall(server: TLSServer, raw: socket.socket) -> None:
        server.stop.wait(4)

    prefix = {
        "handshake": b"",
        "status": b"HTTP/1.1 20",
        "headers": b"HTTP/1.1 200 OK\r\nContent-Ty",
        "body": response(b"x", headers=b"Content-Length: 3\r\n"),
    }[phase]

    def stall(server: TLSServer, stream: ssl.SSLSocket) -> None:
        server.read_request(stream)
        stream.sendall(prefix)
        server.stop.wait(4)

    server = servers(
        before_handshake=handshake_stall if phase == "handshake" else None,
        script=stall,
        allow_tls_error=phase == "handshake",
    )
    limits = replace(LIMITS, deadline_target_s=2)
    outcome = exchange(server, limits=limits)
    check(
        outcome,
        Category.DEADLINE_EXCEEDED
        if phase == "handshake"
        else Category.INACTIVITY_TIMEOUT,
        State.NOT_SENT if phase == "handshake" else State.SENT,
    )
    assert (1.8 if phase == "handshake" else 0.8) <= outcome.timing.elapsed_ns / 1e9 < 3
    assert len(server.requests) == (0 if phase == "handshake" else 1)
    expected_body = b"x" if phase == "body" else b""
    assert outcome.body == expected_body
    assert outcome.received_len == len(expected_body)
    assert outcome.body_complete is False


@pytest.mark.parametrize("phase", ["headers", "body"])
def test_slow_drip_deadline_and_watchdog(
    servers: Callable[..., TLSServer], phase: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    fired: list[str] = []
    shutdowns: list[int] = []
    timers: list[threading.Timer] = []
    original_shutdown = ssl.SSLSocket.shutdown

    def shutdown(stream: ssl.SSLSocket, how: int) -> None:
        shutdowns.append(stream.fileno())
        original_shutdown(stream, how)

    monkeypatch.setattr(ssl.SSLSocket, "shutdown", shutdown)

    def schedule(delay: float, callback: Callable[[], None]) -> Any:
        label = "shutdown" if not timers else "force-close"

        def invoke() -> None:
            fired.append(label)
            callback()

        timer = _timer(delay, invoke)
        timers.append(timer)
        return timer

    def drip(server: TLSServer, stream: ssl.SSLSocket) -> None:
        server.read_request(stream)
        prefix = b"HTTP/1.1 200 OK\r\nX: " if phase == "headers" else response(b"")
        with suppress(OSError):
            stream.sendall(prefix)
            # Each TLS record arrives before the 1-second inactivity timeout.
            for _ in range(30):
                if server.stop.wait(0.15):
                    break
                stream.sendall(b"x")

    outcome = exchange(
        servers(script=drip),
        limits=replace(LIMITS, deadline_target_s=2),
        schedule=schedule,
    )
    check(outcome, Category.DEADLINE_EXCEEDED)
    assert 1.8 <= outcome.timing.elapsed_ns / 1e9 < 4  # target + grace + 1s slack
    for timer in timers:
        timer.join(1)
        assert not timer.is_alive()
    if phase == "headers":
        # readline was still blocked (no LF), so only shutdown, not a between-read
        # remaining() check, can end this continuous-byte read at the deadline.
        assert fired == ["shutdown"] and shutdowns and shutdowns[0] >= 0
    assert "force-close" not in fired
    print(f"deadline mechanism {phase}: callbacks={fired}, shutdowns={len(shutdowns)}")


def test_watchdog_force_close_after_ineffective_shutdown(
    servers: Callable[..., TLSServer], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Observe real close with a buffered read; deliberately ineffective shutdown."""
    main_thread = threading.get_ident()
    owned: list[ssl.SSLSocket] = []
    fired: list[tuple[str, float]] = []
    shutdowns: list[tuple[ssl.SSLSocket, float]] = []
    closes: list[tuple[ssl.SSLSocket, int, float, int]] = []
    reads: list[tuple[str, float]] = []
    resolutions: list[tuple[Any, ...]] = []
    timers: list[threading.Timer] = []
    drip_finished = threading.Event()
    drip_end: list[float] = []
    original_close = ssl.SSLSocket.close
    original_recv_into = ssl.SSLSocket.recv_into

    def shutdown(stream: ssl.SSLSocket, how: int) -> None:
        shutdowns.append((stream, time.monotonic()))
        # Intentionally do not delegate: simulate the documented best-effort
        # shutdown failing, without changing real close, socket timeouts or reads.

    def close(stream: ssl.SSLSocket) -> None:
        original_close(stream)
        closes.append(
            (stream, threading.get_ident(), time.monotonic(), stream.fileno())
        )

    def recv_into(stream: ssl.SSLSocket, *args: Any, **kwargs: Any) -> int:
        client = threading.get_ident() == main_thread
        if client and not owned:
            owned.append(stream)
        try:
            count = original_recv_into(stream, *args, **kwargs)
        except Exception as error:
            if client:
                reads.append((type(error).__name__, time.monotonic()))
            raise
        if client:
            reads.append(("data" if count else "eof", time.monotonic()))
        return count

    monkeypatch.setattr(ssl.SSLSocket, "shutdown", shutdown)
    monkeypatch.setattr(ssl.SSLSocket, "close", close)
    monkeypatch.setattr(ssl.SSLSocket, "recv_into", recv_into)

    def schedule(delay: float, callback: Callable[[], None]) -> Any:
        label = "shutdown" if not timers else "force-close"

        def invoke() -> None:
            fired.append((label, time.monotonic()))
            callback()

        timer = _timer(delay, invoke)
        timers.append(timer)
        return timer

    def drip(server: TLSServer, stream: ssl.SSLSocket) -> None:
        server.read_request(stream)
        try:
            with suppress(OSError):
                stream.sendall(b"HTTP/1.1 200 OK\r\nX: ")
                # Bounded at ~4s: continue beyond both watchdog callbacks. The
                # final raw close is a fallback end to the experiment, not a
                # claim that cross-thread close wakes a blocked SSL read.
                for _ in range(27):
                    if server.stop.wait(0.15):
                        break
                    stream.sendall(b"x")
        finally:
            drip_end.append(time.monotonic())
            drip_finished.set()

    server = servers(script=drip)

    def resolve(*args: Any) -> Any:
        resolutions.append(args)
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", server.port))]

    transport = RestrictedHTTPSTransport._for_testing(
        _Dependencies(
            resolver=resolve,
            context_factory=client_context,
            schedule=schedule,
            environment={},
        )
    )
    start = time.monotonic()
    outcome = transport.send(
        replace(req(), limits=replace(LIMITS, deadline_target_s=2)),
        authorization=SyntheticAuthorization(),
    )
    returned_at = time.monotonic()
    elapsed = returned_at - start
    # Unlike exchange's ordinary 1s slack, this fallback experiment permits
    # deadline(2) + grace(1) + explicitly stated slack(2) = 5 seconds.
    assert elapsed < 5
    check(outcome, Category.DEADLINE_EXCEEDED)
    assert outcome.failure is not None
    assert outcome.failure.charge_status is ChargeStatus.UNKNOWN
    assert resolutions == [("openrouter.ai", 443, socket.AF_UNSPEC, socket.SOCK_STREAM)]
    for timer in timers:
        timer.join(1)
        assert not timer.is_alive()
    assert [label for label, _ in fired] == ["shutdown", "force-close"]
    assert fired[1][1] - fired[0][1] >= 0.95  # 1s grace, 50ms scheduler slack
    assert len(owned) == 1
    client = owned[0]
    assert any(stream is client for stream, _ in shutdowns)
    assert timers[1].ident is not None
    watchdog_closes = [
        (when, fd)
        for stream, ident, when, fd in closes
        if stream is client and ident == timers[1].ident
    ]
    assert len(watchdog_closes) == 1
    assert watchdog_closes[0][0] >= fired[1][1]
    assert client.fileno() == -1  # Finally releases the buffered-file reference.
    assert reads
    after_close = [kind for kind, when in reads if when > watchdog_closes[0][0]]
    final_kind, final_when = reads[-1]
    assert "data" in after_close
    assert final_kind == "SSLEOFError"
    assert drip_end and drip_end[0] <= final_when <= returned_at
    if final_kind == "SSLEOFError" and drip_end and drip_end[0] <= final_when:
        mechanism = "server drip ended and raw TLS EOF ended readline"
    elif final_kind == "TimeoutError":
        mechanism = "real socket timeout ended readline"
    else:
        mechanism = f"read ended with {final_kind}; see recorded event ordering"
    print(
        f"ineffective-shutdown observed: {mechanism}; elapsed={elapsed:.3f}s, "
        f"callbacks={[(label, round(when - start, 3)) for label, when in fired]}, "
        f"watchdog-close fd afterward={watchdog_closes[0][1]}, "
        f"read results after close={after_close}, "
        f"final read={reads[-1][0]} at {reads[-1][1] - start:.3f}s, "
        f"drip ended before return={drip_finished.is_set()}, "
        f"drip end offsets={[round(when - start, 3) for when in drip_end]}"
    )


@pytest.mark.parametrize("framing", ["length", "chunked", "close", "headers"])
@pytest.mark.parametrize("ending", ["abrupt", "reset"])
def test_abrupt_termination(
    servers: Callable[..., TLSServer], framing: str, ending: str
) -> None:
    headers = {
        "length": b"Content-Length: 9\r\n",
        "chunked": b"Transfer-Encoding: chunked\r\n",
        "close": b"",
        "headers": b"",
    }[framing]
    payload = b"3\r\nabc" if framing == "chunked" else b"abc"
    wire = (
        b"HTTP/1.1 200 OK\r\nX: partial"
        if framing == "headers"
        else response(payload, headers=headers)
    )

    def script(server: TLSServer, stream: ssl.SSLSocket) -> None:
        server.read_request(stream)
        stream.sendall(wire)
        # Let the peer consume payload before reset discards queued data. A
        # bounded 50ms pause is not a substitute for asserting actual counts.
        server.stop.wait(0.05)
        if ending == "reset":
            stream.setsockopt(
                socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0)
            )
        else:
            stream.shutdown(socket.SHUT_RDWR)

    outcome = exchange(servers(script=script))
    check(
        outcome,
        Category.PROTOCOL_ERROR if framing == "headers" else Category.INCOMPLETE_BODY,
    )
    assert outcome.received_len == (0 if framing == "headers" else 3)
    assert outcome.body == (b"" if framing == "headers" else b"abc")


def test_reset_during_write(servers: Callable[..., TLSServer]) -> None:
    def reset(server: TLSServer, stream: ssl.SSLSocket) -> None:
        # Wait for the first application record, not the entire request, before
        # resetting. A 1MiB request cannot fit the deliberately small buffers.
        assert stream.recv(1)
        stream.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0))

    server = servers(script=reset, before_handshake=small_receive)
    outcome = exchange(server, body=b"x" * (1024 * 1024), socket_factory=small_socket)
    check(outcome, Category.PROTOCOL_ERROR, State.UNCERTAIN)


@pytest.mark.parametrize("location", ["header", "body", "split-record", "chunked"])
def test_secret_exposure_containment(
    servers: Callable[..., TLSServer],
    location: str,
    caplog: pytest.LogCaptureFixture,
    capsys: pytest.CaptureFixture[str],
) -> None:
    expected = 0 if location == "header" else len(SECRET)
    chunks: tuple[Chunk, ...]
    if location == "header":
        chunks = (Chunk(response(b"", headers=b"X-Echo: " + SECRET + b"\r\n")),)
    elif location == "chunked":
        # Split the secret across payload chunks, not just TLS records; HTTP
        # framing must not defeat the payload-tail matcher.
        a, b = SECRET[:13], SECRET[13:]
        payload = (
            f"{len(a):x}\r\n".encode()
            + a
            + b"\r\n"
            + f"{len(b):x}\r\n".encode()
            + b
            + b"\r\n0\r\n\r\n"
        )
        chunks = (Chunk(response(payload, headers=b"Transfer-Encoding: chunked\r\n")),)
    else:
        wire = response(SECRET, headers=f"Content-Length: {len(SECRET)}\r\n".encode())
        chunks = (
            (Chunk(wire[: -len(SECRET)] + SECRET[:13]), Chunk(SECRET[13:]))
            if location == "split-record"
            else (Chunk(wire),)
        )
    server = servers(script=Script(chunks))
    outcome = exchange(server)
    check(outcome, Category.SECRET_EXPOSURE)
    assert outcome.body == b"" and outcome.headers == ()
    assert outcome.received_len == expected
    assert len(server.requests) == 1
    raw = server.requests[0]
    authorization = b"Authorization: Bearer " + SECRET + b"\r\n"
    assert authorization in raw
    assert SECRET not in raw.replace(authorization, b"")
    assert SECRET.decode() not in repr(outcome) + caplog.text
    captured = capsys.readouterr()
    assert SECRET.decode() not in captured.out + captured.err
    assert outcome.failure is not None
    assert SECRET.decode() not in repr(outcome.failure) + str(outcome.failure)
    # No exception leaves send(); no raw network exception is attached to the
    # outcome. The server's scripted path must also complete without one.
    assert server.done.wait(3)
    assert server.errors == []
