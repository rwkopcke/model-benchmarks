"""Deterministic transport tests: no DNS, sockets, TLS, HTTP or real timers."""

import io
import socket
import ssl
import threading
from collections.abc import Callable, Iterator
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

import model_benchmarks.credentials as credentials
from model_benchmarks.adapter import (
    AdapterFailure,
    ChargeStatus,
    CostBasis,
    ExchangeFinding,
    FailureCategory,
    Fidelity,
    ModelTransport,
    RequestSendState,
    TransportLimits,
    TransportOutcome,
    TransportRequest,
    compare_identity,
)
from model_benchmarks.adapter import TransportFailureCategory as Category
from model_benchmarks.errors import RecordError
from model_benchmarks.exchange import build_exchange, dump_exchange, load_exchange
from model_benchmarks.schema import CostRecord, Measurement, TokenUsage, Unit
from model_benchmarks.transport import (
    RestrictedHTTPSTransport,
    _Dependencies,
    _dns_workers_for_testing,
    _standard_context,
)

TOKEN = b"syntheticUniqueToken0123456789"
AT = datetime(2026, 12, 15, tzinfo=UTC)
ADDRESS = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("192.0.2.1", 443))]


def forbidden(*args: Any, **kwargs: Any) -> Any:
    raise AssertionError("unexpected real networking operation")


@pytest.fixture(autouse=True)
def no_network(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setattr(socket, "socket", forbidden)
    monkeypatch.setattr(socket, "create_connection", forbidden)
    monkeypatch.setattr(socket, "getaddrinfo", forbidden)
    monkeypatch.setattr(ssl.SSLContext, "wrap_socket", forbidden)
    assert _dns_workers_for_testing() == 0
    yield
    assert _dns_workers_for_testing() == 0


class Source:
    def __init__(self) -> None:
        self.calls = 0

    def authorization_header(self) -> tuple[str, bytes]:
        self.calls += 1
        return "Authorization", b"Bearer " + TOKEN

    def __repr__(self) -> str:
        return "<Source redacted>"


class InlineWorker:
    def __init__(self, *, target: Callable[[], None], daemon: bool) -> None:
        assert daemon is True
        self.target = target

    def start(self) -> None:
        self.target()


class Timer:
    def __init__(self, delay: float, callback: Callable[[], None]) -> None:
        self.delay = delay
        self.callback = callback
        self.cancelled = False

    def cancel(self) -> None:
        self.cancelled = True


class File(io.BytesIO):
    def __init__(self, data: bytes, harness: Harness) -> None:
        super().__init__(data)
        self.harness = harness
        self.body_reads = 0

    def readline(self, size: int | None = -1) -> bytes:
        self.harness.action("line")
        return super().readline(size)

    def read1(self, size: int | None = -1) -> bytes:
        self.body_reads += 1
        self.harness.action("read")
        return super().read1(
            min(size if size is not None else -1, self.harness.read_chunk)
        )


class Sock:
    def __init__(self, harness: Harness) -> None:
        self.harness = harness
        self.closed = False
        self.shutdowns: list[int] = []
        self.timeouts: list[float] = []
        self.connects: list[object] = []
        self.writes = 0
        self.wire = b""

    def settimeout(self, timeout: float) -> None:
        assert timeout > 0
        self.timeouts.append(timeout)

    def connect(self, address: object) -> None:
        self.connects.append(address)
        self.harness.action("connect")

    def do_handshake(self) -> None:
        self.harness.action("handshake")

    def send(self, data: bytes | memoryview) -> int:
        self.writes += 1
        self.wire += bytes(data)
        self.harness.action("write")
        return len(data)

    def makefile(self, mode: str) -> File:
        assert mode == "rb"
        self.harness.action("makefile")
        self.harness.opened = True
        return self.harness.file

    def shutdown(self, how: int) -> None:
        self.shutdowns.append(how)
        self.harness.action("shutdown")

    def close(self) -> None:
        self.closed = True


class Context:
    check_hostname = True
    verify_mode = ssl.CERT_REQUIRED
    minimum_version = ssl.TLSVersion.TLSv1_2
    keylog_filename = None

    def __init__(self, harness: Harness) -> None:
        self.harness = harness
        self.names: list[str] = []

    def wrap_socket(
        self,
        sock: Sock,
        *,
        server_hostname: str,
        do_handshake_on_connect: bool,
        suppress_ragged_eofs: bool,
    ) -> Sock:
        assert sock is self.harness.sock
        assert do_handshake_on_connect is False
        assert suppress_ragged_eofs is False
        self.names.append(server_hostname)
        self.harness.action("wrap")
        return sock


def response(
    body: bytes = b"{}", *, status: int = 200, headers: bytes | None = None
) -> bytes:
    if headers is None:
        headers = b"Content-Length: " + str(len(body)).encode() + b"\r\n"
    return (
        f"HTTP/1.1 {status} Result\r\n".encode()
        + b"Content-Type: application/json\r\n"
        + headers
        + b"\r\n"
        + body
    )


class Harness:
    def __init__(self, raw: bytes | None = None) -> None:
        self.now = 0
        self.walls = iter((AT, AT + timedelta(seconds=1)))
        self.hooks: dict[str, Callable[[], None]] = {}
        self.read_chunk = 65536
        self.file = File(response() if raw is None else raw, self)
        self.sock = Sock(self)
        self.context = Context(self)
        self.timers: list[Timer] = []
        self.dns_calls = 0
        self.socket_calls = 0
        self.source = Source()
        self.opened = False

    def action(self, name: str) -> None:
        if name in self.hooks:
            self.hooks[name]()

    def resolve(self, *args: Any) -> Any:
        assert args == ("openrouter.ai", 443, socket.AF_UNSPEC, socket.SOCK_STREAM)
        self.dns_calls += 1
        self.action("dns")
        return ADDRESS

    def socket_factory(self, *args: Any) -> Sock:
        assert args == (socket.AF_INET, socket.SOCK_STREAM, 6)
        self.socket_calls += 1
        return self.sock

    def schedule(self, delay: float, callback: Callable[[], None]) -> Timer:
        timer = Timer(delay, callback)
        self.timers.append(timer)
        return timer

    def deps(self, **changes: Any) -> _Dependencies:
        return replace(
            _Dependencies(
                resolver=self.resolve,
                socket_factory=self.socket_factory,
                context_factory=lambda: self.context,
                monotonic_ns=lambda: self.now,
                utc_now=lambda: next(self.walls),
                schedule=self.schedule,
                worker_factory=InlineWorker,
                environment={},
            ),
            **changes,
        )

    def run(
        self, request: TransportRequest | None = None, **deps: Any
    ) -> TransportOutcome:
        transport: ModelTransport = RestrictedHTTPSTransport._for_testing(
            self.deps(**deps)
        )
        result = transport.send(request or req(), authorization=self.source)
        assert all(timer.cancelled for timer in self.timers)
        if self.socket_calls:
            assert self.sock.closed
        if self.opened:
            assert self.file.closed
        return result


def req(**changes: Any) -> TransportRequest:
    return replace(
        TransportRequest(
            method="POST",
            host="openrouter.ai",
            port=443,
            path="/api/v1/chat/completions",
            body=b"{}",
        ),
        **changes,
    )


def assert_failure(
    result: TransportOutcome, category: Category, state: RequestSendState
) -> None:
    assert result.failure is not None
    assert result.failure.category is category
    assert result.send_state is state
    assert result.failure.charge_status is (
        ChargeStatus.NOT_SENT
        if state is RequestSendState.NOT_SENT
        else ChargeStatus.UNKNOWN
    )
    assert result.body_complete is False


def raises(error: Exception) -> Callable[[], None]:
    def fail() -> None:
        raise error

    return fail


def test_success_wire_destination_and_cleanup() -> None:
    h = Harness()
    result = h.run()
    assert result.failure is None
    assert result.body == b"{}"
    assert result.body_complete
    assert result.send_state is RequestSendState.SENT
    assert h.sock.connects == [("192.0.2.1", 443)]
    assert h.context.names == ["openrouter.ai"]
    assert h.dns_calls == h.socket_calls == h.sock.writes == 1
    assert h.file.closed
    assert h.source.calls == 1
    assert h.sock.wire.startswith(b"POST /api/v1/chat/completions HTTP/1.1\r\n")
    for value in (
        b"host: openrouter.ai\r\n",
        b"accept-encoding: identity\r\n",
        b"connection: close\r\n",
        b"content-length: 2\r\n",
        b"x-openrouter-metadata: enabled\r\n",
        b"Authorization: Bearer " + TOKEN,
    ):
        assert value in h.sock.wire


@pytest.mark.parametrize(
    "changes",
    [
        {"host": "example.test"},
        {"port": 444},
        {"path": "/else"},
        {"headers": (("Transfer-Encoding", "chunked"),)},
        {"headers": (("Host", "example.test"),)},
        {"headers": (("Content-Length", "3"),)},
        {"headers": (("Connection", "keep-alive"),)},
        {"headers": (("Accept-Encoding", "gzip"),)},
        {"headers": (("X-Unknown", "x"),)},
        {"headers": (("HTTP-Referer", "x"),)},
        {"headers": (("User-Agent", "x"),)},
    ],
)
def test_restrictions_before_credentials_or_network(changes: dict[str, Any]) -> None:
    h = Harness()
    with pytest.raises(RecordError) as caught:
        h.run(req(**changes))
    assert h.source.calls == h.dns_calls == h.socket_calls == 0
    assert not h.timers
    assert caught.value.__context__ is None


@pytest.mark.parametrize(
    "headers",
    [
        (("X", "x\r\nInjected: yes"),),
        (("X", "x\x00"),),
        (("Bad Name", "x"),),
        (("Accept", "application/json"), ("accept", "application/json")),
        (("Authorization", "synthetic"),),
    ],
)
def test_structural_header_failures(headers: Any) -> None:
    h = Harness()
    with pytest.raises(RecordError):
        h.run(req(headers=headers))
    assert h.source.calls == h.dns_calls == 0


def test_revalidate_mutated_record_and_request_size() -> None:
    h = Harness()
    request = req()
    object.__setattr__(request, "body", b"x" * (1024 * 1024 + 1))
    with pytest.raises(RecordError):
        h.run(request)
    assert h.source.calls == h.dns_calls == 0
    assert Harness().run(req(body=b"x" * (1024 * 1024))).failure is None


def test_standard_trust_context_local_only() -> None:
    context = _standard_context()
    assert context.check_hostname is True
    assert context.verify_mode == ssl.CERT_REQUIRED
    assert context.minimum_version == ssl.TLSVersion.TLSv1_2


@pytest.mark.parametrize(
    "attribute,value",
    [
        ("check_hostname", False),
        ("verify_mode", ssl.CERT_NONE),
        ("minimum_version", ssl.TLSVersion.TLSv1_1),
        ("keylog_filename", "synthetic-keylog-path"),
    ],
)
def test_insecure_test_context_refused(attribute: str, value: Any) -> None:
    h = Harness()
    setattr(h.context, attribute, value)
    assert_failure(h.run(), Category.TLS_FAILURE, RequestSendState.NOT_SENT)
    assert h.sock.writes == 0
    assert h.context.names == []


def test_proxy_independence_and_ca_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    environment = {
        "HTTPS_PROXY": "http://proxy.invalid:1",
        "https_proxy": "http://proxy.invalid:2",
        "ALL_PROXY": "socks://proxy.invalid:3",
        "all_proxy": "http://proxy.invalid:4",
        "HTTP_PROXY": "http://proxy.invalid:5",
        "NO_PROXY": "*",
    }
    for key, value in environment.items():
        monkeypatch.setenv(key, value)
    h = Harness()
    env: dict[str, str] = dict(environment)
    deps = h.deps(environment=env)
    env["SSL_CERT_FILE"] = "synthetic-path-not-read"
    result = RestrictedHTTPSTransport._for_testing(deps).send(
        req(), authorization=h.source
    )
    assert result.findings == (ExchangeFinding.CA_ENVIRONMENT_OVERRIDE,)
    assert "CA_ENVIRONMENT_OVERRIDE" in repr(result)
    assert h.sock.connects == [("192.0.2.1", 443)]
    assert h.context.verify_mode == ssl.CERT_REQUIRED
    assert (
        Harness().run(environment={"SSL_CERT_DIR": "synthetic"}).findings
        == result.findings
    )
    assert Harness().run(environment=environment).findings == ()


@pytest.mark.parametrize(
    "point,category,state",
    [
        ("dns", Category.DNS_FAILURE, RequestSendState.NOT_SENT),
        ("connect", Category.CONNECT_FAILURE, RequestSendState.NOT_SENT),
        ("wrap", Category.TLS_FAILURE, RequestSendState.NOT_SENT),
        ("handshake", Category.TLS_FAILURE, RequestSendState.NOT_SENT),
        ("write", Category.PROTOCOL_ERROR, RequestSendState.UNCERTAIN),
        ("line", Category.PROTOCOL_ERROR, RequestSendState.SENT),
        ("read", Category.PROTOCOL_ERROR, RequestSendState.SENT),
        ("makefile", Category.PROTOCOL_ERROR, RequestSendState.SENT),
    ],
)
def test_failures_provenance_and_safe_diagnostics(
    point: str, category: Category, state: RequestSendState
) -> None:
    h = Harness()
    error = OSError(TOKEN.decode())
    h.hooks[point] = raises(error)
    result = h.run()
    assert_failure(result, category, state)
    assert TOKEN.decode() not in repr(result)
    assert h.sock.writes <= 1
    assert h.socket_calls <= 1


def test_partial_write_unknown_progress_never_not_sent() -> None:
    h = Harness()

    def partial() -> None:
        h.sock.wire = h.sock.wire[:17]
        raise TimeoutError(TOKEN.decode())

    h.hooks["write"] = partial
    assert_failure(h.run(), Category.INACTIVITY_TIMEOUT, RequestSendState.UNCERTAIN)
    assert h.sock.writes == 1


@pytest.mark.parametrize("point", ["connect", "handshake", "write", "line", "read"])
def test_overall_watchdog_shutdown_grace_and_inert_cleanup(point: str) -> None:
    h = Harness()

    def expire() -> None:
        h.now = 600_000_000_000
        h.timers[0].callback()
        assert h.sock.shutdowns == [socket.SHUT_RDWR]
        h.timers[1].callback()
        assert h.sock.closed
        raise TimeoutError("synthetic")

    h.hooks[point] = expire
    result = h.run()
    state = (
        RequestSendState.NOT_SENT
        if point in ("connect", "handshake")
        else RequestSendState.UNCERTAIN
        if point == "write"
        else RequestSendState.SENT
    )
    assert_failure(result, Category.DEADLINE_EXCEEDED, state)
    assert [timer.delay for timer in h.timers] == [600, 602]
    assert result.timing.elapsed_ns == 600_000_000_000
    before = list(h.sock.shutdowns)
    h.timers[0].callback()
    h.timers[1].callback()
    assert h.sock.shutdowns == before


def test_late_watchdog_cannot_touch_next_invocation() -> None:
    first, second = Harness(), Harness()
    first.run()

    def late() -> None:
        first.timers[0].callback()
        first.timers[1].callback()
        assert second.sock.shutdowns == []
        assert not second.sock.closed

    second.hooks["write"] = late
    assert second.run().failure is None


def test_remaining_caps_and_tls_deadline_budget() -> None:
    h = Harness()
    h.hooks["dns"] = lambda: setattr(h, "now", 595_000_000_000)
    h.hooks["connect"] = lambda: setattr(h, "now", 597_000_000_000)
    result = h.run()
    assert result.failure is None
    assert h.sock.timeouts[:3] == [5, 3, 3]
    assert max(h.sock.timeouts) <= 5
    h = Harness()
    h.hooks["connect"] = raises(TimeoutError("synthetic connect timeout"))
    assert_failure(h.run(), Category.CONNECT_FAILURE, RequestSendState.NOT_SENT)
    assert h.sock.timeouts == [10]
    h = Harness()
    h.hooks["connect"] = lambda: setattr(h, "now", 2_000_000_000)
    assert h.run().failure is None
    assert h.sock.timeouts[:3] == [10, 598, 60]


@pytest.mark.parametrize("delta", [-86400, 86400])
def test_utc_observations_not_deadlines(delta: int) -> None:
    h = Harness()
    h.walls = iter((AT, AT + timedelta(seconds=delta)))
    h.hooks["read"] = lambda: setattr(h, "now", 123)
    result = h.run()
    assert result.timing.started_at == AT
    assert result.timing.finished_at == AT + timedelta(seconds=delta)
    assert result.timing.elapsed_ns == 123


@pytest.mark.parametrize("status,cap", [(200, 4 * 1024 * 1024), (400, 64 * 1024)])
@pytest.mark.parametrize("mode", ["length", "chunked", "close"])
@pytest.mark.parametrize("extra", [0, 1])
def test_actual_body_boundaries(status: int, cap: int, mode: str, extra: int) -> None:
    body = b"x" * (cap + extra)
    if mode == "length":
        raw = response(body, status=status)
    elif mode == "chunked":
        raw = response(
            f"{len(body):x}\r\n".encode() + body + b"\r\n0\r\n\r\n",
            status=status,
            headers=b"Transfer-Encoding: chunked\r\n",
        )
    else:
        raw = response(body, status=status, headers=b"")
    h = Harness(raw)
    result = h.run()
    if extra:
        assert_failure(result, Category.RESPONSE_TOO_LARGE, RequestSendState.SENT)
        if mode == "length":
            assert h.file.body_reads == 0
            assert result.received_len == 0
        else:
            assert result.received_len == cap + 1
            assert len(result.body) == cap
    else:
        assert result.failure is None
        assert result.body_complete
        assert len(result.body) == result.received_len == cap


@pytest.mark.parametrize("ending", [b"\r\n", b"\n"])
@pytest.mark.parametrize("space", [b"", b" ", b"   ", b"\t\t"])
@pytest.mark.parametrize("extra", [0, 1])
def test_actual_wire_header_line_boundaries(
    ending: bytes, space: bytes, extra: int
) -> None:
    value = b"v" * (65536 - len(b"X:") - len(space) - len(ending) + extra)
    h = Harness(
        response(headers=b"X:" + space + value + ending + b"Content-Length: 2\r\n")
    )
    result = h.run()
    if extra:
        assert_failure(result, Category.PROTOCOL_ERROR, RequestSendState.SENT)
    else:
        assert result.failure is None
        assert result.body == b"{}"


@pytest.mark.parametrize(
    "headers",
    [
        b" invalid: folded\r\n",
        b"\tcontinued\r\n",
        b"missing-colon\r\n",
        b"Bad Name: x\r\n",
        b"X: nul\x00\r\n",
        b"X: control\x7f\r\n",
        b"Content-Length: -1\r\n",
        b"Content-Length: +1\r\n",
        b"Content-Length: 1, 1\r\n",
        b"Content-Length: 1\r\nContent-Length: 1\r\n",
        b"Content-Length: 1\r\nContent-Length: 2\r\n",
        b"Content-Length: 2\r\nTransfer-Encoding: chunked\r\n",
        b"Transfer-Encoding: gzip\r\n",
        b"Content-Type: text/plain\r\n",
    ],
)
def test_malformed_headers_and_framing(headers: bytes) -> None:
    assert_failure(
        Harness(response(headers=headers)).run(),
        Category.PROTOCOL_ERROR,
        RequestSendState.SENT,
    )


@pytest.mark.parametrize("count,ok", [(98, True), (99, False)])
def test_http_client_header_count_includes_blank(count: int, ok: bool) -> None:
    # One Content-Type is added by response(): 99 fields + blank is accepted.
    result = Harness(response(b"", headers=b"X:v\r\n" * count)).run()
    assert (result.failure is None) == ok


@pytest.mark.parametrize(
    "raw,category",
    [
        (b"HTTP/1.1 200 OK\r\nX: unfinished", Category.PROTOCOL_ERROR),
        (b"not http\r\n\r\n", Category.PROTOCOL_ERROR),
        (response(b"x", headers=b"Content-Length: 2\r\n"), Category.INCOMPLETE_BODY),
        (
            response(b"2\r\nx", headers=b"Transfer-Encoding: chunked\r\n"),
            Category.INCOMPLETE_BODY,
        ),
        (
            response(b"1\r\nxZZ", headers=b"Transfer-Encoding: chunked\r\n"),
            Category.PROTOCOL_ERROR,
        ),
        (
            response(b"Q\r\n", headers=b"Transfer-Encoding: chunked\r\n"),
            Category.PROTOCOL_ERROR,
        ),
        (
            response(
                b"0\r\nContent-Length: 2\r\n\r\n",
                headers=b"Transfer-Encoding: chunked\r\n",
            ),
            Category.PROTOCOL_ERROR,
        ),
        (
            response(
                b'0;bad="unterminated\r\n', headers=b"Transfer-Encoding: chunked\r\n"
            ),
            Category.PROTOCOL_ERROR,
        ),
        (
            response(b"1" * 65537 + b"\r\n", headers=b"Transfer-Encoding: chunked\r\n"),
            Category.PROTOCOL_ERROR,
        ),
        (
            response(headers=b"Content-Encoding: gzip\r\n"),
            Category.UNSUPPORTED_ENCODING,
        ),
    ],
)
def test_protocol_incomplete_and_encoding(raw: bytes, category: Category) -> None:
    result = Harness(raw).run()
    assert_failure(result, category, RequestSendState.SENT)


def test_valid_chunks_extensions_trailers_fragmented_reads() -> None:
    h = Harness(
        response(
            b'1;foo=bar;quoted="a b"\r\nx\r\n1\r\ny\r\n0\r\nX: trailer\r\n\r\n',
            headers=b"Transfer-Encoding: chunked\r\n",
        )
    )
    h.read_chunk = 1
    result = h.run()
    assert result.failure is None
    assert result.body == b"xy"
    assert result.received_len == 2


@pytest.mark.parametrize("status", [301, 307, 429, 500])
def test_no_redirect_retry_or_location(status: int) -> None:
    h = Harness(
        response(
            status=status,
            headers=b"Location: https://else.invalid\r\nContent-Length: 2\r\n",
        )
    )
    result = h.run()
    assert result.status == status
    assert h.dns_calls == h.socket_calls == h.sock.writes == 1
    assert all(name.lower() != "location" for name, _ in result.headers)


@pytest.mark.parametrize(
    "where",
    ["body", "header", "retained-header", "status", "chunked", "trailer", "split"],
)
def test_received_exact_secret_withholds_everything(where: str) -> None:
    if where == "header":
        raw = response(headers=b"X-Unretained: " + TOKEN + b"\r\n")
    elif where == "retained-header":
        raw = response(headers=b"Date: " + TOKEN + b"\r\n")
    elif where == "status":
        raw = b"HTTP/1.1 200 " + TOKEN + b"\r\n\r\n"
    elif where == "chunked":
        raw = response(
            b"a\r\n"
            + TOKEN[:10]
            + b"\r\n"
            + f"{len(TOKEN) - 10:x}\r\n".encode()
            + TOKEN[10:]
            + b"\r\n0\r\n\r\n",
            headers=b"Transfer-Encoding: chunked\r\n",
        )
    elif where == "trailer":
        raw = response(
            b"0\r\nX: " + TOKEN + b"\r\n\r\n", headers=b"Transfer-Encoding: chunked\r\n"
        )
    else:
        raw = response(b"safe prefix" + TOKEN + b"suffix")
    h = Harness(raw)
    if where == "split":
        h.read_chunk = 1
    result = h.run()
    assert_failure(result, Category.SECRET_EXPOSURE, RequestSendState.SENT)
    assert result.headers == ()
    assert result.body == b""
    expected = {
        "body": len(b"safe prefix" + TOKEN + b"suffix"),
        "split": len(b"safe prefix" + TOKEN),
        "chunked": len(TOKEN),
    }.get(where, 0)
    assert result.received_len == expected
    assert TOKEN.decode() not in repr(result)


def test_outgoing_secret_and_missing_or_bad_authorization() -> None:
    h = Harness()
    result = h.run(req(body=b"x" + TOKEN))
    assert_failure(result, Category.SECRET_EXPOSURE, RequestSendState.NOT_SENT)
    assert h.dns_calls == h.socket_calls == 0
    h = Harness()
    result = RestrictedHTTPSTransport._for_testing(h.deps()).send(
        req(), authorization=None
    )
    assert_failure(result, Category.PROTOCOL_ERROR, RequestSendState.NOT_SENT)

    class BadSource(Source):
        def authorization_header(self) -> tuple[str, bytes]:
            raise RuntimeError(TOKEN.decode())

    result = RestrictedHTTPSTransport._for_testing(Harness().deps()).send(
        req(), authorization=BadSource()
    )
    assert_failure(result, Category.PROTOCOL_ERROR, RequestSendState.NOT_SENT)
    assert TOKEN.decode() not in repr(result)


def test_ordinary_key_like_output_not_rejected_and_synthetic_credential() -> None:
    h = Harness(response(b"sk-" + b"Z" * 24))
    result = RestrictedHTTPSTransport._for_testing(h.deps()).send(
        req(), authorization=credentials.BearerCredential.from_token_bytes(TOKEN)
    )
    assert result.failure is None
    assert result.body == b"sk-" + b"Z" * 24


class AbandonEvent:
    """Caller timeout is simulated; worker completion still signals a real Event."""

    def __init__(self, entered: threading.Event) -> None:
        self.entered = entered
        self.done = threading.Event()
        self.waits: list[float] = []

    def wait(self, timeout: float) -> bool:
        self.waits.append(timeout)
        assert self.entered.wait(2), "worker did not enter resolver"
        return False

    def set(self) -> None:
        self.done.set()


def test_dns_process_wide_abandoned_workers_and_late_release() -> None:
    releases = [threading.Event(), threading.Event()]
    entered = [threading.Event(), threading.Event()]
    workers: list[threading.Thread] = []
    events = [AbandonEvent(entered[i]) for i in range(2)]
    harnesses = [Harness(), Harness()]
    results: list[TransportOutcome] = []

    def worker_factory(**kwargs: Any) -> threading.Thread:
        worker = threading.Thread(**kwargs)
        workers.append(worker)
        return worker

    def resolver(index: int) -> Callable[..., Any]:
        def lookup(*args: Any) -> Any:
            entered[index].set()
            assert releases[index].wait(2), "resolver not released"
            return ADDRESS

        return lookup

    try:
        for i, h in enumerate(harnesses):
            result = h.run(
                resolver=resolver(i),
                worker_factory=worker_factory,
                event_factory=lambda i=i: events[i],
            )
            results.append(result)
            assert_failure(result, Category.DNS_FAILURE, RequestSendState.NOT_SENT)
            assert _dns_workers_for_testing() == i + 1
            assert events[i].waits == [10]
            assert h.socket_calls == 0
        exhausted = Harness()
        assert_failure(
            exhausted.run(), Category.DNS_WORKERS_EXHAUSTED, RequestSendState.NOT_SENT
        )
        assert exhausted.dns_calls == exhausted.socket_calls == 0
    finally:
        for event in releases:
            event.set()
        for worker in workers:
            worker.join(2)
            assert not worker.is_alive()
    assert _dns_workers_for_testing() == 0
    assert all(h.socket_calls == 0 for h in harnesses)
    assert all(result.status is None for result in results)
    assert Harness().run().failure is None


def test_dns_wait_capped_by_overall_and_thread_start_failure() -> None:
    h = Harness()

    class FailWorker(InlineWorker):
        def start(self) -> None:
            raise RuntimeError(TOKEN.decode())

    assert_failure(
        h.run(worker_factory=FailWorker),
        Category.DNS_FAILURE,
        RequestSendState.NOT_SENT,
    )
    assert _dns_workers_for_testing() == 0
    waits: list[float] = []

    class TimedEvent:
        def set(self) -> None:
            pass

        def wait(self, timeout: float) -> bool:
            waits.append(timeout)
            h.now = 3_000_000_000
            return False

    h = Harness()
    result = h.run(
        req(limits=TransportLimits(deadline_target_s=3)), event_factory=TimedEvent
    )
    assert_failure(result, Category.DEADLINE_EXCEEDED, RequestSendState.NOT_SENT)
    assert waits == [3]


def test_transport_to_existing_withheld_exchange_path() -> None:
    outcome = Harness(response(TOKEN)).run()
    assert outcome.failure is not None
    token = Measurement.unavailable(Unit.TOKENS, "test")
    usd = Measurement.unavailable(Unit.USD, "test")
    record = build_exchange(
        exchange_id="transport-1",
        adapter="test",
        requested_model="model-a",
        requested_provider="test",
        configuration_fingerprint="a" * 64,
        prompt_sha256="b" * 64,
        assignment_fingerprint="c" * 64,
        benchmark_fingerprint="d" * 64,
        request_body=b"{}",
        request_host="openrouter.ai",
        request_port=443,
        request_path="/api/v1/chat/completions",
        response_status=outcome.status,
        response_headers=outcome.headers,
        response_fidelity=Fidelity.WITHHELD,
        response_body=None,
        response_received_len=outcome.received_len,
        normalized=None,
        identity=compare_identity("model-a", None),
        usage=TokenUsage(input=token, output=token, cached=token, reasoning=token),
        cost=CostRecord(actual=usd, estimated=usd),
        cost_basis=CostBasis.UNAVAILABLE,
        timing=outcome.timing,
        failure=AdapterFailure(
            category=FailureCategory(outcome.failure.category.value),
            http_status=outcome.status,
            charge_status=outcome.failure.charge_status,
        ),
        findings=(ExchangeFinding.RESPONSE_BODY_WITHHELD,),
    )
    loaded = load_exchange(dump_exchange(record))
    assert loaded.response.fidelity is Fidelity.WITHHELD
    assert loaded.response.body is None
    assert loaded.failure is not None
    assert loaded.failure.category is FailureCategory.SECRET_EXPOSURE


def test_overlapping_invocations_share_dns_capacity() -> None:
    entered = [threading.Event(), threading.Event()]
    release = threading.Event()
    callers: list[threading.Thread] = []
    workers: list[threading.Thread] = []
    results: list[TransportOutcome | None] = [None, None]
    errors: list[BaseException] = []
    harnesses = [Harness(), Harness()]
    start = threading.Barrier(3)

    def worker_factory(**kwargs: Any) -> threading.Thread:
        worker = threading.Thread(**kwargs)
        workers.append(worker)
        return worker

    def invoke(index: int) -> None:
        def resolver(*args: Any) -> Any:
            entered[index].set()
            assert release.wait(2), "resolver not released"
            return ADDRESS

        try:
            start.wait(timeout=2)
            results[index] = harnesses[index].run(
                resolver=resolver,
                worker_factory=worker_factory,
            )
        except BaseException as error:
            errors.append(error)

    try:
        for i in range(2):
            caller = threading.Thread(target=invoke, args=(i,), daemon=True)
            callers.append(caller)
            caller.start()
        start.wait(timeout=2)
        for event in entered:
            assert event.wait(2)
        assert _dns_workers_for_testing() == 2
        assert_failure(
            Harness().run(), Category.DNS_WORKERS_EXHAUSTED, RequestSendState.NOT_SENT
        )
    finally:
        release.set()
        for thread in callers + workers:
            thread.join(2)
            assert not thread.is_alive()
    assert errors == []
    assert all(result is not None and result.failure is None for result in results)
    assert _dns_workers_for_testing() == 0


def test_default_phase_timeouts_and_timeout_failures() -> None:
    h = Harness()
    h.run()
    assert h.sock.timeouts[:3] == [10, 600, 60]
    assert set(h.sock.timeouts[3:]) == {300}
    for point in ("line", "read"):
        h = Harness()
        h.hooks[point] = raises(TimeoutError(TOKEN.decode()))
        assert_failure(h.run(), Category.INACTIVITY_TIMEOUT, RequestSendState.SENT)


def test_outgoing_header_exact_secret_before_network() -> None:
    # The fixed UA is itself syntactically a valid synthetic bearer token.
    h = Harness()
    source = credentials.BearerCredential.from_token_bytes(b"model-benchmarks/0.1.0")
    result = RestrictedHTTPSTransport._for_testing(h.deps()).send(
        req(), authorization=source
    )
    assert_failure(result, Category.SECRET_EXPOSURE, RequestSendState.NOT_SENT)
    assert h.dns_calls == h.socket_calls == 0
    assert result.received_len == 0


def test_safe_header_retention_limits() -> None:
    raw_headers = (
        b"Date: "
        + b"a" * 256
        + b"\r\n"
        + b"Retry-After: "
        + b"b" * 257
        + b"\r\n"
        + b"X-RateLimit-Reset: internal\ttab\r\n"
        + b"X-Unapproved: excluded\r\n"
        + b"Location: https://else.invalid/\r\n"
        + b"X-RateLimit-Limit: 4\r\n" * 40
        + b"Content-Length: 2\r\n"
    )
    result = Harness(response(headers=raw_headers)).run()
    assert result.failure is None
    assert len(result.headers) == 32
    assert ("Date", "a" * 256) in result.headers
    assert all(
        name.lower()
        not in ("retry-after", "x-ratelimit-reset", "x-unapproved", "location")
        for name, _ in result.headers
    )
    assert all(len(value.encode("utf-8")) <= 256 for _, value in result.headers)


@pytest.mark.parametrize("extra", [0, 1])
def test_status_wire_line_boundary(extra: int) -> None:
    start = b"HTTP/1.1 200 "
    raw = start + b"a" * (65536 - len(start) - 2 + extra) + b"\r\n"
    raw += b"Content-Type: application/json\r\nContent-Length: 0\r\n\r\n"
    result = Harness(raw).run()
    assert (result.failure is None) == (extra == 0)


def test_malformed_extra_cr_and_chunk_size_suffix() -> None:
    assert_failure(
        Harness(response(headers=b"X:v\r\r\n")).run(),
        Category.PROTOCOL_ERROR,
        RequestSendState.SENT,
    )
    assert_failure(
        Harness(
            response(b"0\r\r\n\r\n", headers=b"Transfer-Encoding: chunked\r\n")
        ).run(),
        Category.PROTOCOL_ERROR,
        RequestSendState.SENT,
    )


def test_incomplete_body_retains_only_actual_received_bytes() -> None:
    result = Harness(response(b"abc", headers=b"Content-Length: 5\r\n")).run()
    assert_failure(result, Category.INCOMPLETE_BODY, RequestSendState.SENT)
    assert result.body == b"abc"
    assert result.received_len == 3


def test_last_payload_deadline_not_complete() -> None:
    h = Harness()
    h.hooks["read"] = lambda: setattr(h, "now", 600_000_000_000)
    result = h.run()
    assert_failure(result, Category.DEADLINE_EXCEEDED, RequestSendState.SENT)
    assert result.received_len == 2
    assert result.body == b"{}"


def test_tls_handshake_beyond_ten_seconds_within_deadline() -> None:
    h = Harness()
    h.hooks["handshake"] = lambda: setattr(h, "now", 11_000_000_000)
    assert h.run().failure is None
    assert h.sock.timeouts[:3] == [10, 600, 60]
    assert h.sock.writes == 1


@pytest.mark.parametrize(
    "elapsed,category",
    [
        (11_000_000_000, Category.TLS_FAILURE),
        (600_000_000_000, Category.DEADLINE_EXCEEDED),
    ],
)
def test_tls_handshake_timeout_classification(elapsed: int, category: Category) -> None:
    h = Harness()

    def timeout() -> None:
        h.now = elapsed
        raise TimeoutError("synthetic TLS timeout")

    h.hooks["handshake"] = timeout
    assert_failure(h.run(), category, RequestSendState.NOT_SENT)
    assert h.sock.timeouts == [10, 600]
    assert h.sock.writes == 0


@pytest.mark.parametrize(
    "raw,point,offset,received,category",
    [
        (response(b"abc", headers=b""), "read", -1, 3, Category.INCOMPLETE_BODY),
        (
            response(b"abc", headers=b"Content-Length: 5\r\n"),
            "read",
            -1,
            3,
            Category.INCOMPLETE_BODY,
        ),
        (
            response(b"5\r\nabc", headers=b"Transfer-Encoding: chunked\r\n"),
            "read",
            -1,
            3,
            Category.INCOMPLETE_BODY,
        ),
        (
            response(b"3\r\nabc", headers=b"Transfer-Encoding: chunked\r\n"),
            "read",
            -1,
            3,
            Category.INCOMPLETE_BODY,
        ),
        (
            response(b"3\r\nabc\r\n", headers=b"Transfer-Encoding: chunked\r\n"),
            "line",
            -1,
            3,
            Category.INCOMPLETE_BODY,
        ),
        (
            response(b"0\r\nX: v\r\n", headers=b"Transfer-Encoding: chunked\r\n"),
            "line",
            -1,
            0,
            Category.INCOMPLETE_BODY,
        ),
        (response(), "line", 0, 0, Category.PROTOCOL_ERROR),
        (
            response(),
            "line",
            len(b"HTTP/1.1 200 Result\r\n"),
            0,
            Category.PROTOCOL_ERROR,
        ),
    ],
)
def test_ragged_tls_eof_classification_and_actual_counts(
    raw: bytes,
    point: str,
    offset: int,
    received: int,
    category: Category,
) -> None:
    h = Harness(raw)
    h.read_chunk = 1
    stop_at = len(raw) if offset == -1 else offset

    def ragged_eof() -> None:
        if h.file.tell() >= stop_at:
            raise ssl.SSLEOFError("synthetic missing close_notify")

    h.hooks[point] = ragged_eof
    result = h.run()
    assert_failure(result, category, RequestSendState.SENT)
    assert result.received_len == received
    assert result.body == b"abc"[:received]


@pytest.mark.parametrize("zero_return", [False, True])
def test_clean_tls_eof_completes_read_to_close(zero_return: bool) -> None:
    raw = response(b"abc", headers=b"")
    h = Harness(raw)

    def clean_eof() -> None:
        if zero_return and h.file.tell() == len(raw):
            raise ssl.SSLZeroReturnError("synthetic close_notify")

    h.hooks["read"] = clean_eof
    result = h.run()
    assert result.failure is None
    assert result.body_complete
    assert result.body == b"abc"
    assert result.received_len == 3
    assert result.send_state is RequestSendState.SENT


def test_ragged_tls_eof_after_watchdog_is_deadline() -> None:
    h = Harness(response(b"abc", headers=b""))

    def ragged_eof() -> None:
        if h.file.tell() == len(h.file.getvalue()):
            h.now = 600_000_000_000
            h.timers[0].callback()
            raise ssl.SSLEOFError("synthetic shutdown")

    h.hooks["read"] = ragged_eof
    result = h.run()
    assert_failure(result, Category.DEADLINE_EXCEEDED, RequestSendState.SENT)
    assert result.received_len == 3


def test_authorization_accessor_invalid_values_are_not_retained() -> None:
    class Invalid(Source):
        def authorization_header(self) -> tuple[str, bytes]:
            return "Authorization", b"Bearer " + TOKEN + b"\r\nInjected: yes"

    h = Harness()
    result = RestrictedHTTPSTransport._for_testing(h.deps()).send(
        req(), authorization=Invalid()
    )
    assert_failure(result, Category.PROTOCOL_ERROR, RequestSendState.NOT_SENT)
    assert TOKEN.decode() not in repr(result)
    assert h.dns_calls == h.socket_calls == 0


def test_lowered_limits_and_leading_zero_length() -> None:
    h = Harness(response(b"abcd", headers=b"Content-Length: 0000004\r\n"))
    result = h.run(req(limits=TransportLimits(max_success_body_bytes=4)))
    assert result.failure is None
    assert result.body == b"abcd"
    h = Harness(response(b"abcd", headers=b"Content-Length: " + b"0" * 1000 + b"4\r\n"))
    assert_failure(
        h.run(req(limits=TransportLimits(max_success_body_bytes=3))),
        Category.RESPONSE_TOO_LARGE,
        RequestSendState.SENT,
    )
    assert h.file.body_reads == 0


@pytest.mark.parametrize("body", [b"", b"0\r\n", b"1\r\nx\r\n", b"0\r\nX: incomplete"])
def test_chunked_premature_eof_including_trailers(body: bytes) -> None:
    result = Harness(response(body, headers=b"Transfer-Encoding: chunked\r\n")).run()
    assert_failure(result, Category.INCOMPLETE_BODY, RequestSendState.SENT)


def test_separate_raw_and_ssl_socket_ownership() -> None:
    h = Harness()
    wrapped = Sock(h)

    class Separate(Context):
        def wrap_socket(
            self,
            sock: Sock,
            *,
            server_hostname: str,
            do_handshake_on_connect: bool,
            suppress_ragged_eofs: bool,
        ) -> Sock:
            assert sock is h.sock
            assert server_hostname == "openrouter.ai"
            assert do_handshake_on_connect is False
            assert suppress_ragged_eofs is False
            return wrapped

    result = h.run(context_factory=lambda: Separate(h))
    assert result.failure is None
    assert h.sock.closed
    assert wrapped.closed
    assert wrapped.writes == 1
    assert h.sock.writes == 0
    assert h.file.closed


def test_socket_factory_failure_not_sent() -> None:
    h = Harness()

    def fail(*args: Any) -> Any:
        raise OSError(TOKEN.decode())

    assert_failure(
        h.run(socket_factory=fail), Category.CONNECT_FAILURE, RequestSendState.NOT_SENT
    )
    assert h.sock.writes == 0


def test_no_fallback_to_second_resolved_address() -> None:
    h = Harness()
    h.hooks["connect"] = raises(OSError("synthetic"))
    result = h.run(resolver=lambda *args: ADDRESS + ADDRESS)
    assert_failure(result, Category.CONNECT_FAILURE, RequestSendState.NOT_SENT)
    assert len(h.sock.connects) == h.socket_calls == 1


def test_watchdog_eof_is_deadline_not_incomplete() -> None:
    h = Harness(response(b"", headers=b"Content-Length: 5\r\n"))

    def expire_to_eof() -> None:
        h.now = 600_000_000_000
        h.timers[0].callback()

    h.hooks["read"] = expire_to_eof
    assert_failure(h.run(), Category.DEADLINE_EXCEEDED, RequestSendState.SENT)


def test_secret_classification_survives_simultaneous_deadline() -> None:
    h = Harness(response(TOKEN))
    h.hooks["read"] = lambda: setattr(h, "now", 600_000_000_000)
    result = h.run()
    assert_failure(result, Category.SECRET_EXPOSURE, RequestSendState.SENT)
    assert result.body == b""
    assert result.received_len == len(TOKEN)


def test_production_construction_has_no_endpoint_or_ca_option() -> None:
    assert "openrouter" not in repr(RestrictedHTTPSTransport())
    for kwargs in (
        {"host": "127.0.0.1"},
        {"url": "https://else.invalid"},
        {"ca_bundle": "synthetic.pem"},
    ):
        with pytest.raises(TypeError) as caught:
            constructor: Any = RestrictedHTTPSTransport
            constructor(**kwargs)
        assert caught.value.__cause__ is caught.value.__context__ is None


def test_nested_validation_exception_chain_is_sanitized() -> None:
    h = Harness()
    request = req()
    object.__setattr__(request, "host", "invalid@" + TOKEN.decode().lower())
    with pytest.raises(RecordError) as caught:
        h.run(request)
    assert caught.value.__context__ is caught.value.__cause__ is None
    assert "invalid@" not in str(caught.value)
    assert h.source.calls == h.dns_calls == 0


@pytest.mark.parametrize("extra", [0, 1])
def test_chunk_extension_actual_wire_boundary(extra: int) -> None:
    line = b"0;" + b"x" * (65536 - 4 + extra) + b"\r\n"
    result = Harness(
        response(line + b"\r\n", headers=b"Transfer-Encoding: chunked\r\n")
    ).run()
    assert (result.failure is None) == (extra == 0)


def test_trailer_limits_and_extension_whitespace() -> None:
    for trailer in (b"X:" + b"x" * 65533 + b"\r\n", b"X:v\r\n" * 100):
        result = Harness(
            response(
                b"0\r\n" + trailer + b"\r\n", headers=b"Transfer-Encoding: chunked\r\n"
            )
        ).run()
        assert_failure(result, Category.PROTOCOL_ERROR, RequestSendState.SENT)
    result = Harness(
        response(
            b'1 \t; foo \t= "bar"\r\nx\r\n0\r\n\r\n',
            headers=b"Transfer-Encoding: Chunked\r\nContent-Encoding: Identity\r\n",
        )
    ).run()
    assert result.failure is None
    assert result.body == b"x"


class PartialSock(Sock):
    """Script successful SSL writes, including elapsed time within each call."""

    def __init__(self, harness: Harness, script: list[tuple[int, int]]) -> None:
        super().__init__(harness)
        self.script = iter(script)
        self.write_timeouts: list[float] = []
        self.chunk_sizes: list[int] = []

    def send(self, data: bytes | memoryview) -> int:
        self.writes += 1
        self.write_timeouts.append(self.timeouts[-1])
        self.chunk_sizes.append(len(data))
        count, elapsed_ns = next(self.script)
        self.harness.now += elapsed_ns
        self.harness.action("write")
        count = min(count, len(data))
        self.wire += bytes(data[:count])
        return count


def test_r2_cumulative_write_budget_reproduction() -> None:
    h = Harness()
    h.sock = PartialSock(h, [(10, 31_000_000_000), (10, 31_000_000_000), (9999, 0)])
    result = h.run()
    assert_failure(result, Category.INACTIVITY_TIMEOUT, RequestSendState.UNCERTAIN)
    assert h.sock.writes == 2
    assert h.sock.write_timeouts == [60, 29]


def test_r2_keylog_environment_never_creates_file(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    path = tmp_path / "keys.log"
    monkeypatch.setenv("SSLKEYLOGFILE", str(path))
    context = _standard_context()
    assert not path.exists()
    assert context.keylog_filename is None


def test_r2_reset_body_reproduction() -> None:
    raw = response(b"abc", headers=b"Content-Length: 5\r\n")
    h = Harness(raw)

    def reset() -> None:
        if h.file.tell() == len(raw):
            raise ConnectionResetError("synthetic interruption")

    h.hooks["read"] = reset
    result = h.run()
    assert_failure(result, Category.INCOMPLETE_BODY, RequestSendState.SENT)
    assert result.body == b"abc"
    assert result.received_len == 3


@pytest.mark.parametrize("write_s", [60, 3])
def test_r2_partial_writes_exact_wire_and_decreasing_timeouts(write_s: int) -> None:
    h = Harness()
    sock = PartialSock(h, [(10, 1_000_000_000), (7, 1_000_000_000), (9999, 0)])
    h.sock = sock
    result = h.run(req(limits=TransportLimits(write_timeout_s=write_s)))
    assert result.failure is None
    assert result.send_state is RequestSendState.SENT
    assert sock.write_timeouts == [write_s, write_s - 1, write_s - 2]
    assert sock.wire == (
        b"POST /api/v1/chat/completions HTTP/1.1\r\n"
        b"host: openrouter.ai\r\ncontent-type: application/json\r\n"
        b"accept: application/json\r\naccept-encoding: identity\r\n"
        b"content-length: 2\r\nconnection: close\r\n"
        b"user-agent: model-benchmarks/0.1.0\r\n"
        b"x-openrouter-metadata: enabled\r\nAuthorization: Bearer "
        + TOKEN
        + b"\r\n\r\n{}"
    )
    assert h.dns_calls == h.socket_calls == 1


@pytest.mark.parametrize(
    "write_s,deadline_s,category",
    [(3, 600, Category.INACTIVITY_TIMEOUT), (60, 3, Category.DEADLINE_EXCEEDED)],
)
def test_r2_lowered_write_or_overall_budget(
    write_s: int, deadline_s: int, category: Category
) -> None:
    h = Harness()
    sock = PartialSock(h, [(10, 1_000_000_000), (10, 2_000_000_000), (9999, 0)])
    h.sock = sock
    result = h.run(
        req(
            limits=TransportLimits(
                write_timeout_s=write_s, deadline_target_s=deadline_s
            )
        )
    )
    assert_failure(result, category, RequestSendState.UNCERTAIN)
    assert sock.writes == 2
    assert sock.write_timeouts == [3, 2]
    assert len(sock.wire) == 20
    assert not h.opened


@pytest.mark.parametrize(
    "error,category",
    [
        (TimeoutError("synthetic"), Category.INACTIVITY_TIMEOUT),
        (ConnectionResetError("synthetic"), Category.PROTOCOL_ERROR),
        (ssl.SSLWantWriteError("synthetic"), Category.PROTOCOL_ERROR),
        (ssl.SSLWantReadError("synthetic"), Category.PROTOCOL_ERROR),
    ],
)
def test_r2_exception_after_partial_write(error: Exception, category: Category) -> None:
    h = Harness()
    sock = PartialSock(h, [(10, 1_000_000_000), (9999, 0)])
    h.sock = sock

    def interrupt() -> None:
        if sock.writes == 2:
            raise error

    h.hooks["write"] = interrupt
    result = h.run()
    assert_failure(result, category, RequestSendState.UNCERTAIN)
    assert len(sock.wire) == 10
    assert sock.writes == 2
    assert not h.opened


@pytest.mark.parametrize("first_count", [0, 10])
def test_r2_zero_write_is_unknown_delivery(first_count: int) -> None:
    h = Harness()
    sock = PartialSock(h, [(first_count, 0), (0, 0)])
    h.sock = sock
    assert_failure(h.run(), Category.PROTOCOL_ERROR, RequestSendState.UNCERTAIN)
    assert len(sock.wire) == first_count
    assert sock.writes == (1 if first_count == 0 else 2)


@pytest.mark.parametrize("elapsed_s", [61, 601])
def test_r2_late_final_write_preserves_sent_and_response(elapsed_s: int) -> None:
    h = Harness()
    sock = PartialSock(h, [(10, 0), (9999, elapsed_s * 1_000_000_000)])
    h.sock = sock
    result = h.run()
    assert result.send_state is RequestSendState.SENT
    assert sock.writes == 2
    assert sock.write_timeouts == [60, 60]
    assert sock.wire.endswith(b"\r\n\r\n{}")
    assert any(
        phase.value == "request_sent" and offset == elapsed_s * 1_000_000_000
        for phase, offset in result.timing.phases
    )
    if elapsed_s > 600:
        assert_failure(result, Category.DEADLINE_EXCEEDED, RequestSendState.SENT)
        assert not h.opened
        assert result.received_len == 0
    else:
        assert result.failure is None
        assert result.status == 200
        assert result.body_complete
        assert result.body == b"{}"
        assert result.received_len == 2
        assert h.opened
        assert h.file.body_reads == 1


def test_r2_pre_send_timeout_failure_stays_not_sent() -> None:
    h = Harness()

    class FailingTimeout(Sock):
        def settimeout(self, timeout: float) -> None:
            if len(self.timeouts) == 2:  # TCP and TLS configured; no send yet.
                raise TimeoutError("synthetic write setup failure")
            super().settimeout(timeout)

    h.sock = FailingTimeout(h)
    assert_failure(h.run(), Category.INACTIVITY_TIMEOUT, RequestSendState.NOT_SENT)
    assert h.sock.writes == 0


def test_r2_raising_first_send_releases_wire_view() -> None:
    h = Harness()
    views: list[memoryview] = []

    class FailingSend(Sock):
        def send(self, data: bytes | memoryview) -> int:
            assert isinstance(data, memoryview)
            views.append(data)
            raise TimeoutError("synthetic first send failure")

    h.sock = FailingSend(h)
    assert_failure(h.run(), Category.INACTIVITY_TIMEOUT, RequestSendState.UNCERTAIN)
    assert len(views) == 1
    with pytest.raises(ValueError, match="released memoryview"):
        len(views[0])


def test_r2_write_chunks_bounded_and_views_released() -> None:
    h = Harness()
    views: list[memoryview] = []

    class Capturing(PartialSock):
        def send(self, data: bytes | memoryview) -> int:
            assert isinstance(data, memoryview)
            views.append(data)
            return super().send(data)

    sock = Capturing(h, [(65536, 0)] * 20)
    h.sock = sock
    assert h.run(req(body=b"x" * (1024 * 1024))).failure is None
    assert max(sock.chunk_sizes) == 65536
    assert sock.writes == 17
    assert sock.wire.endswith(b"x" * (1024 * 1024))
    for view in views:
        with pytest.raises(ValueError, match="released memoryview"):
            len(view)


def test_r2_keylog_existing_file_unchanged(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    path = tmp_path / "keys.log"
    path.write_bytes(b"known synthetic content\n")
    before = path.stat().st_mtime_ns
    monkeypatch.setenv("SSLKEYLOGFILE", str(path))
    context = _standard_context()
    assert context.keylog_filename is None
    assert path.read_bytes() == b"known synthetic content\n"
    assert path.stat().st_mtime_ns == before


def test_r2_stdlib_keylog_guard(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    path = tmp_path / "stdlib-keys.log"
    monkeypatch.setenv("SSLKEYLOGFILE", str(path))
    context = ssl.create_default_context(ssl.Purpose.SERVER_AUTH)
    assert path.is_file()
    assert context.keylog_filename == str(path)


@pytest.mark.parametrize(
    "attribute",
    [
        "verify_flags",
        "options",
        "check_hostname",
        "verify_mode",
        "minimum_version",
        "maximum_version",
    ],
)
def test_r2_standard_context_matches_stdlib_without_keylogging(
    monkeypatch: pytest.MonkeyPatch, attribute: str
) -> None:
    monkeypatch.delenv("SSLKEYLOGFILE", raising=False)
    expected = ssl.create_default_context(ssl.Purpose.SERVER_AUTH)
    actual = _standard_context()
    assert getattr(actual, attribute) == getattr(expected, attribute)
    assert actual.keylog_filename is expected.keylog_filename is None


@pytest.mark.parametrize(
    "mode,point",
    [
        ("length", "read"),
        ("chunk-payload", "read"),
        ("chunk-size", "line"),
        ("chunk-crlf", "read"),
        ("trailer", "line"),
        ("close", "read"),
    ],
)
@pytest.mark.parametrize(
    "error_type", [ConnectionResetError, ConnectionAbortedError, BrokenPipeError]
)
def test_r2_connection_interruption_retains_payload(
    mode: str, point: str, error_type: type[ConnectionError]
) -> None:
    if mode == "length":
        raw = response(b"abc", headers=b"Content-Length: 5\r\n")
    elif mode == "close":
        raw = response(b"abc", headers=b"")
    else:
        payload = {
            "chunk-payload": b"5\r\nabc",
            "chunk-size": b"3\r\nabc\r\n1",
            "chunk-crlf": b"3\r\nabc\r",
            "trailer": b"3\r\nabc\r\n0\r\nX: partial",
        }[mode]
        raw = response(payload, headers=b"Transfer-Encoding: chunked\r\n")
    h = Harness(raw)
    h.read_chunk = 1
    # readline can consume an incomplete size/trailer internally before raising;
    # those framing bytes are not payload and must not change received_len.
    boundary = len(raw) - (
        1 if mode == "chunk-size" else 10 if mode == "trailer" else 0
    )

    def reset() -> None:
        if h.file.tell() >= boundary:
            if point == "line":
                h.file.read()  # Model buffered readline interrupted mid-line.
            raise error_type(TOKEN.decode())

    h.hooks[point] = reset
    result = h.run()
    assert_failure(result, Category.INCOMPLETE_BODY, RequestSendState.SENT)
    assert result.received_len == 3
    assert result.body == b"abc"
    assert TOKEN.decode() not in repr(result)


def test_r2_reset_after_deadline_is_deadline() -> None:
    raw = response(b"abc", headers=b"")
    h = Harness(raw)

    def reset() -> None:
        if h.file.tell() == len(raw):
            h.now = 600_000_000_000
            raise ConnectionResetError("synthetic")

    h.hooks["read"] = reset
    result = h.run()
    assert_failure(result, Category.DEADLINE_EXCEEDED, RequestSendState.SENT)
    assert result.body == b"abc"
    assert result.received_len == 3


def test_r2_secret_stops_before_later_reset() -> None:
    raw = response(TOKEN, headers=b"")
    h = Harness(raw)
    reset_calls = 0

    def reset() -> None:
        nonlocal reset_calls
        if h.file.tell() == len(raw):
            reset_calls += 1
            raise ConnectionResetError("synthetic")

    h.hooks["read"] = reset
    result = h.run()
    assert_failure(result, Category.SECRET_EXPOSURE, RequestSendState.SENT)
    assert result.body == b""
    assert result.headers == ()
    assert result.received_len == len(TOKEN)
    assert reset_calls == 0  # A reset after a detected secret is unreachable.
