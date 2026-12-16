"""Restricted one-shot OpenRouter HTTPS transport; no provider JSON processing.

Only stdlib networking is used. Private dependency seams are for deterministic
tests, not endpoint configuration. Production always uses standard CA trust.
The deadline is a target: Python cannot terminate a blocked DNS lookup, and
real SSL shutdown behavior must be established separately by M2b-2c.
"""

import io
import os
import re
import socket
import ssl
import threading
import time
from collections.abc import Callable, Mapping
from contextlib import suppress
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from model_benchmarks.adapter import (
    AuthorizationSource,
    ChargeStatus,
    ExchangeFinding,
    RequestSendState,
    TimingSource,
    TransportFailure,
    TransportOutcome,
    TransportRequest,
    TransportTiming,
)
from model_benchmarks.adapter import TransportFailureCategory as Category
from model_benchmarks.adapter import TransportPhase as Phase
from model_benchmarks.errors import RecordError

_HOST = "openrouter.ai"
_PORT = 443
_PATH = "/api/v1/chat/completions"
_MAX_LINE = 65536
_MAX_HEADER_LINES = 100
_WRITE_CHUNK = 65536
_NAME = re.compile(rb"[!#$%&'*+.^_`|~0-9A-Za-z-]+")
_RETAIN = frozenset(
    {
        "content-type",
        "content-length",
        "content-encoding",
        "transfer-encoding",
        "date",
        "retry-after",
        "x-ratelimit-limit",
        "x-ratelimit-remaining",
        "x-ratelimit-reset",
    }
)
_DNS_LOCK = threading.Lock()
_DNS_COUNT = 0


def _dns_workers_for_testing() -> int:
    """Inspect only; never reset outstanding workers, including abandoned ones."""
    with _DNS_LOCK:
        return _DNS_COUNT


def _standard_context() -> ssl.SSLContext:
    # Match Python 3.14 create_default_context(SERVER_AUTH), except its
    # SSLKEYLOGFILE handling: assigning keylog_filename already opens the file.
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.verify_flags |= ssl.VERIFY_X509_PARTIAL_CHAIN | ssl.VERIFY_X509_STRICT
    context.load_default_certs(ssl.Purpose.SERVER_AUTH)
    assert context.keylog_filename is None
    return context


def _utc_now() -> datetime:
    return datetime.now(UTC)


def _resolve(*args: Any) -> Any:
    return socket.getaddrinfo(*args)


def _socket(*args: Any) -> Any:
    return socket.socket(*args)


def _timer(delay: float, callback: Callable[[], None]) -> Any:
    timer = threading.Timer(delay, callback)
    timer.daemon = True
    timer.start()
    return timer


@dataclass(frozen=True, repr=False)
class _Dependencies:
    """Trusted private test seams. No host, URL, port or CA-bundle override."""

    resolver: Callable[..., Any] = _resolve
    socket_factory: Callable[..., Any] = _socket
    context_factory: Callable[[], Any] = _standard_context
    monotonic_ns: Callable[[], int] = time.monotonic_ns
    utc_now: Callable[[], datetime] = _utc_now
    schedule: Callable[[float, Callable[[], None]], Any] = _timer
    worker_factory: Callable[..., Any] = threading.Thread
    event_factory: Callable[[], Any] = threading.Event
    environment: Mapping[str, str] = field(default_factory=lambda: os.environ)


class _Stop(Exception):
    """Internal fixed category only; never carries underlying exception text."""

    def __init__(self, category: Category) -> None:
        self.category = category
        super().__init__(category.value)


class _Owner:
    """One invocation's socket, never shared with subsequent invocations."""

    def __init__(self) -> None:
        self.lock = threading.RLock()
        self.sock: Any = None
        self.cancelled = False
        self.expired = False

    def install(self, sock: Any) -> None:
        with self.lock:
            if self.cancelled or self.expired:
                sock.close()
                raise _Stop(Category.DEADLINE_EXCEEDED)
            self.sock = sock

    def shutdown(self) -> None:
        with self.lock:
            if self.cancelled:
                return
            self.expired = True
            if self.sock is not None:
                with suppress(Exception):
                    self.sock.shutdown(socket.SHUT_RDWR)

    def force_close(self) -> None:
        with self.lock:
            if not self.cancelled and self.sock is not None:
                with suppress(Exception):
                    self.sock.close()

    def finish(self) -> None:
        with self.lock:
            self.cancelled = True
            if self.sock is not None:
                with suppress(Exception):
                    self.sock.close()
                self.sock = None


class _Attempt:
    def __init__(self, request: TransportRequest, deps: _Dependencies) -> None:
        self.request = request
        self.deps = deps
        self.start = deps.monotonic_ns()
        self.started_at = deps.utc_now()
        self.deadline = self.start + request.limits.deadline_target_s * 1_000_000_000
        self.owner = _Owner()
        self.phases: list[tuple[Phase, int]] = []
        self.phase: Phase | None = None
        self.state = RequestSendState.NOT_SENT
        self.status: int | None = None
        self.headers: list[tuple[str, str]] = []
        self.body = bytearray()
        self.received = 0
        self.complete = False
        self.secret = b""
        self.overlap = b""
        self.fp: io.BufferedReader | None = None

    def remaining(self, ceiling: float) -> float:
        remaining = (self.deadline - self.deps.monotonic_ns()) / 1_000_000_000
        if remaining <= 0 or self.owner.expired:
            raise _Stop(Category.DEADLINE_EXCEEDED)
        return min(ceiling, remaining)

    def mark(self, phase: Phase) -> None:
        self.phases.append((phase, self.deps.monotonic_ns() - self.start))

    def scan(self, data: bytes) -> None:
        # Raw framing too is scanned; overlap catches secrets spanning reads.
        combined = self.overlap + data
        if self.contains_secret(combined):
            raise _Stop(Category.SECRET_EXPOSURE)
        self.overlap = combined[-(len(self.secret) - 1) :] if self.secret else b""

    def contains_secret(self, data: bytes | bytearray) -> bool:
        """Exact ephemeral matcher derived from AuthorizationSource's wire value."""
        return bool(self.secret) and self.secret in data

    def dns(self) -> Any:
        global _DNS_COUNT
        self.phase = Phase.DNS
        self.remaining(10)
        event = self.deps.event_factory()
        with _DNS_LOCK:
            if _DNS_COUNT >= 2:
                raise _Stop(Category.DNS_WORKERS_EXHAUSTED)
            _DNS_COUNT += 1
        holder: list[Any] = []

        def resolve() -> None:
            global _DNS_COUNT
            try:
                try:
                    result = self.deps.resolver(
                        _HOST, _PORT, socket.AF_UNSPEC, socket.SOCK_STREAM
                    )
                except Exception:
                    result = None
                holder.append(result)
            finally:
                # Only the worker releases capacity, never the waiting caller.
                with _DNS_LOCK:
                    _DNS_COUNT -= 1
                event.set()

        try:
            worker = self.deps.worker_factory(target=resolve, daemon=True)
            worker.start()
        except Exception:
            # No lookup exists if thread creation/start failed.
            with _DNS_LOCK:
                _DNS_COUNT -= 1
            raise _Stop(Category.DNS_FAILURE) from None
        if not event.wait(self.remaining(10)):
            self.remaining(10)
            raise _Stop(Category.DNS_FAILURE)
        result = holder[0]
        self.remaining(10)
        if not result:
            raise _Stop(Category.DNS_FAILURE)
        self.mark(Phase.DNS)
        return result

    def connect(self, addresses: Any) -> None:
        self.phase = Phase.CONNECT
        # One connection attempt only, not address fallback or hidden re-resolution.
        family, kind, proto, _, address = addresses[0]
        sock = self.deps.socket_factory(family, kind, proto)
        self.owner.install(sock)
        sock.settimeout(self.remaining(self.request.limits.connect_timeout_s))
        sock.connect(address)
        self.mark(Phase.CONNECT)
        self.phase = Phase.TLS
        context = self.deps.context_factory()
        if (
            context.check_hostname is not True
            or context.verify_mode != ssl.CERT_REQUIRED
            or context.minimum_version < ssl.TLSVersion.TLSv1_2
            or context.keylog_filename is not None
        ):
            raise _Stop(Category.TLS_FAILURE)
        # Install SSL socket before its explicit handshake so watchdog owns it.
        wrapped = context.wrap_socket(
            sock,
            server_hostname=_HOST,
            do_handshake_on_connect=False,
            suppress_ragged_eofs=False,
        )
        self.owner.install(wrapped)
        if wrapped is not sock:
            sock.close()  # wrap_socket detached its fd; close the emptied wrapper.
        wrapped.settimeout(self.remaining(self.request.limits.deadline_target_s))
        wrapped.do_handshake()
        self.remaining(self.request.limits.deadline_target_s)
        self.mark(Phase.TLS)

    def write(self, wire: bytes) -> None:
        self.phase = Phase.REQUEST_SENT
        write_end = min(
            self.deps.monotonic_ns()
            + self.request.limits.write_timeout_s * 1_000_000_000,
            self.deadline,
        )

        def budget() -> float:
            overall = self.remaining(self.request.limits.write_timeout_s)
            left = (write_end - self.deps.monotonic_ns()) / 1_000_000_000
            if left <= 0:
                raise _Stop(Category.INACTIVITY_TIMEOUT)
            return min(left, overall)

        offset = 0
        # 64 KiB bounds each SSL write and forces regular budget/progress checks
        # without copying the authorization-bearing wire on every short write.
        with memoryview(wire) as view:
            while offset < len(view):
                self.owner.sock.settimeout(budget())
                with view[offset : offset + _WRITE_CHUNK] as chunk:
                    self.state = RequestSendState.UNCERTAIN
                    accepted = self.owner.sock.send(chunk)
                    # Zero cannot make progress; even a raising first send may
                    # have written bytes. Never retry SSLWantRead/WriteError:
                    # timeout-mode SSLSocket handles readiness internally.
                    if not 0 < accepted <= len(chunk):
                        raise _Stop(Category.PROTOCOL_ERROR)
                offset += accepted
                if offset < len(view):
                    budget()  # Only unfinished transmission can remain uncertain.
        self.state = RequestSendState.SENT
        self.mark(Phase.REQUEST_SENT)

    def line(self, *, body_framing: bool = False) -> bytes:
        assert self.fp is not None
        self.owner.sock.settimeout(
            self.remaining(self.request.limits.inactivity_timeout_s)
        )
        raw = self.fp.readline(_MAX_LINE + 1)
        self.scan(raw)
        if len(raw) > _MAX_LINE:
            raise _Stop(Category.PROTOCOL_ERROR)
        if not raw.endswith(b"\n"):
            raise _Stop(
                Category.INCOMPLETE_BODY if body_framing else Category.PROTOCOL_ERROR
            )
        self.remaining(300)
        return raw

    def fields(self, *, trailers: bool = False) -> list[tuple[str, str]]:
        fields: list[tuple[str, str]] = []
        # Like http.client._read_headers, the terminating blank line counts.
        for _ in range(_MAX_HEADER_LINES):
            raw = self.line(body_framing=trailers)
            if raw in (b"\r\n", b"\n"):
                return fields
            if raw[:1] in (b" ", b"\t") or b":" not in raw:
                raise _Stop(Category.PROTOCOL_ERROR)
            content = raw[:-2] if raw.endswith(b"\r\n") else raw[:-1]
            name, value = content.split(b":", 1)
            if _NAME.fullmatch(name) is None or any(
                c < 32 and c != 9 or c == 127 for c in value
            ):
                raise _Stop(Category.PROTOCOL_ERROR)
            pair = (name.decode("ascii"), value.strip(b" \t").decode("latin-1"))
            if trailers and pair[0].lower() in (
                "content-length",
                "transfer-encoding",
                "content-encoding",
            ):
                raise _Stop(Category.PROTOCOL_ERROR)
            fields.append(pair)
        raise _Stop(Category.PROTOCOL_ERROR)

    def read(self, count: int) -> bytes:
        assert self.fp is not None
        self.owner.sock.settimeout(
            self.remaining(self.request.limits.inactivity_timeout_s)
        )
        try:
            data = self.fp.read1(min(count, 65536))
        except ssl.SSLZeroReturnError:
            # close_notify is a clean EOF; framed bodies still require all bytes.
            data = b""
        return data

    def payload(self, count: int, cap: int, *, to_close: bool = False) -> None:
        while count:
            data = self.read(min(count, cap + 1 - self.received))
            if not data:
                if to_close:
                    return
                raise _Stop(Category.INCOMPLETE_BODY)
            self.received += len(data)
            if self.contains_secret(self.body[-(len(self.secret) - 1) :] + data):
                raise _Stop(Category.SECRET_EXPOSURE)
            self.scan(data)
            self.body.extend(data[: max(0, cap - len(self.body))])
            if self.received > cap:
                raise _Stop(Category.RESPONSE_TOO_LARGE)
            count -= len(data)

    def exact_framing(self, expected: bytes) -> None:
        raw = bytearray()
        while len(raw) < len(expected):
            data = self.read(len(expected) - len(raw))
            if not data:
                raise _Stop(Category.INCOMPLETE_BODY)
            self.scan(data)
            raw.extend(data)
        if raw != expected:
            raise _Stop(Category.PROTOCOL_ERROR)

    def response(self) -> None:
        self.phase = Phase.HEADERS_RECEIVED
        self.fp = self.owner.sock.makefile("rb")
        status_line = self.line()
        match = re.fullmatch(
            rb"HTTP/1\.[01] ([0-9]{3})(?: [\t\x20-\x7e\x80-\xff]*)?\r?\n", status_line
        )
        if match is None or not 100 <= int(match[1]) <= 599:
            raise _Stop(Category.PROTOCOL_ERROR)
        self.status = int(match[1])
        raw_headers = self.fields()
        self.mark(Phase.HEADERS_RECEIVED)
        self.headers = [
            (name, value)
            for name, value in raw_headers
            if name.lower() in _RETAIN
            and len(value.encode("utf-8")) <= 256
            and not any(ord(char) < 32 or ord(char) == 127 for char in value)
        ][:32]
        values: dict[str, list[str]] = {}
        for name, value in raw_headers:
            values.setdefault(name.lower(), []).append(value)
        if self.status < 200:
            raise _Stop(Category.PROTOCOL_ERROR)
        if [
            value.lower() for value in values.get("content-encoding", ["identity"])
        ] != ["identity"]:
            raise _Stop(Category.UNSUPPORTED_ENCODING)
        types = values.get("content-type", [])
        if (
            len(types) != 1
            or types[0].split(";", 1)[0].strip().lower() != "application/json"
        ):
            raise _Stop(Category.PROTOCOL_ERROR)
        lengths = values.get("content-length", [])
        transfers = [value.lower() for value in values.get("transfer-encoding", [])]
        if (lengths and transfers) or (transfers and transfers != ["chunked"]):
            raise _Stop(Category.PROTOCOL_ERROR)
        cap = (
            self.request.limits.max_success_body_bytes
            if 200 <= self.status < 300
            else self.request.limits.max_error_body_bytes
        )
        self.phase = Phase.BODY_COMPLETE
        if lengths:
            if len(lengths) != 1 or re.fullmatch(r"[0-9]+", lengths[0]) is None:
                raise _Stop(Category.PROTOCOL_ERROR)
            # Avoid unbounded integer parsing while allowing leading zeros.
            digits = lengths[0].lstrip("0") or "0"
            if len(digits) > len(str(cap)) or int(digits) > cap:
                raise _Stop(Category.RESPONSE_TOO_LARGE)
            self.payload(int(digits), cap)
        elif transfers:
            while True:
                raw_line = self.line(body_framing=True)
                line = raw_line[:-2] if raw_line.endswith(b"\r\n") else raw_line[:-1]
                # Bounded RFC token/quoted-string extensions; reject controls.
                chunk = re.fullmatch(
                    rb"([0-9A-Fa-f]+)(?:[ \t]*;[ \t]*[!#$%&\'*+.^_`|~0-9A-Za-z-]+"
                    rb'(?:[ \t]*=[ \t]*(?:[!#$%&\'*+.^_`|~0-9A-Za-z-]+|"(?:'
                    rb"[\t\x20-\x21\x23-\x5b\x5d-\x7e\x80-\xff]|"
                    rb'\\[\t\x20-\x7e\x80-\xff])*"))?)*',
                    line,
                )
                if chunk is None:
                    raise _Stop(Category.PROTOCOL_ERROR)
                digits_b = chunk[1].lstrip(b"0") or b"0"
                size = cap + 1 if len(digits_b) > 8 else int(digits_b, 16)
                if size == 0:
                    self.fields(trailers=True)
                    break
                self.payload(size, cap)
                self.exact_framing(b"\r\n")
        else:
            self.payload(cap + 1, cap, to_close=True)
        self.remaining(300)
        self.complete = True
        self.mark(Phase.BODY_COMPLETE)


class RestrictedHTTPSTransport:
    """Implement ModelTransport with fixed production destination, no proxies/retry.

    Construct normally in production. ``_for_testing`` accepts trusted dependency
    doubles only; it is not a security boundary against hostile Python callers.
    """

    def __init__(self) -> None:
        self._deps = _Dependencies()

    @classmethod
    def _for_testing(cls, dependencies: _Dependencies) -> RestrictedHTTPSTransport:
        instance = cls()
        instance._deps = dependencies
        return instance

    @staticmethod
    def _validate(request: TransportRequest) -> list[tuple[str, str]]:
        if type(request) is not TransportRequest:
            raise RecordError("expected TransportRequest", "request")
        # Reconstruct to revalidate even an illicitly mutated frozen record.
        TransportRequest(
            method=request.method,
            host=request.host,
            port=request.port,
            path=request.path,
            headers=request.headers,
            body=request.body,
            limits=request.limits,
        )
        if (request.host, request.port, request.path) != (_HOST, _PORT, _PATH):
            raise RecordError("destination is not approved", "request")
        fixed = {
            "host": _HOST,
            "content-type": "application/json",
            "accept": "application/json",
            "accept-encoding": "identity",
            "content-length": str(len(request.body)),
            "connection": "close",
            "user-agent": "model-benchmarks/0.1.0",
            "x-openrouter-metadata": "enabled",
        }
        for name, value in request.headers:
            if name.lower() not in fixed or fixed[name.lower()] != value:
                raise RecordError("unapproved request header", "headers")
        return list(fixed.items())

    def send(
        self, request: TransportRequest, *, authorization: AuthorizationSource | None
    ) -> TransportOutcome:
        headers = None
        with suppress(Exception):
            headers = self._validate(request)
        # Outside the handler: even nested contract validators must not leak
        # an underlying exception via __context__ or __cause__.
        if headers is None:
            raise RecordError("request validation failed", "request")
        attempt = _Attempt(request, self._deps)
        findings = (
            (ExchangeFinding.CA_ENVIRONMENT_OVERRIDE,)
            if any(
                key in self._deps.environment
                for key in ("SSL_CERT_FILE", "SSL_CERT_DIR")
            )
            else ()
        )
        failure: Category | None = None
        timers: list[Any] = []
        wire = b""
        value = b""

        def expire() -> None:
            attempt.owner.shutdown()

        try:
            # Both timers are scheduled up front; cancellation makes late calls inert.
            timers.append(self._deps.schedule(attempt.remaining(600), expire))
            timers.append(
                self._deps.schedule(
                    attempt.remaining(600) + request.limits.watchdog_grace_s,
                    attempt.owner.force_close,
                )
            )
            if authorization is None:
                raise _Stop(Category.PROTOCOL_ERROR)
            name, value = authorization.authorization_header()
            if (
                name.lower() != "authorization"
                or not value.startswith(b"Bearer ")
                or not 20 <= len(value[7:]) <= 4096
                or re.fullmatch(rb"[A-Za-z0-9\-._~+/]+=*", value[7:]) is None
            ):
                raise _Stop(Category.PROTOCOL_ERROR)
            # Derive the exact matcher from the wire accessor: AuthorizationSource
            # remains structural; no dependency on a concrete credential class.
            attempt.secret = value[7:]
            if attempt.contains_secret(request.body) or any(
                attempt.contains_secret((n + ": " + v).encode("ascii"))
                for n, v in headers
            ):
                raise _Stop(Category.SECRET_EXPOSURE)
            wire = (
                f"POST {_PATH} HTTP/1.1\r\n".encode("ascii")
                + b"".join((n + ": " + v + "\r\n").encode("ascii") for n, v in headers)
                + b"Authorization: "
                + value
                + b"\r\n\r\n"
                + request.body
            )
            value = b""
            addresses = attempt.dns()
            attempt.connect(addresses)
            try:
                attempt.write(wire)
            finally:
                wire = b""
            attempt.remaining(60)
            attempt.response()
        except _Stop as error:
            failure = error.category
            if failure is not Category.SECRET_EXPOSURE and (
                attempt.owner.expired or self._deps.monotonic_ns() >= attempt.deadline
            ):
                failure = Category.DEADLINE_EXCEEDED
        except Exception as error:
            # Never return or propagate untrusted diagnostics or exception chains.
            if attempt.owner.expired or self._deps.monotonic_ns() >= attempt.deadline:
                failure = Category.DEADLINE_EXCEEDED
            elif attempt.phase is Phase.CONNECT:
                failure = Category.CONNECT_FAILURE
            elif attempt.phase is Phase.TLS:
                failure = Category.TLS_FAILURE
            elif isinstance(error, TimeoutError):
                failure = Category.INACTIVITY_TIMEOUT
            elif (
                isinstance(error, (ConnectionError, ssl.SSLEOFError))
                and attempt.phase is Phase.BODY_COMPLETE
            ):
                failure = Category.INCOMPLETE_BODY
            # Ragged EOF before complete headers remains PROTOCOL_ERROR: no
            # validated body framing exists yet to classify a body interruption.
            else:
                # A generic OSError is not positive evidence of peer connection
                # interruption (it may be a local I/O error); retain PROTOCOL_ERROR.
                failure = Category.PROTOCOL_ERROR
        finally:
            attempt.owner.finish()
            for timer in timers:
                timer.cancel()
            if attempt.fp is not None:
                with suppress(Exception):
                    attempt.fp.close()
            attempt.secret = b""
            attempt.overlap = b""
            wire = b""
            del value
        if failure is Category.SECRET_EXPOSURE:
            attempt.body.clear()
            attempt.headers.clear()
            attempt.complete = False
        elapsed = self._deps.monotonic_ns() - attempt.start
        return TransportOutcome(
            status=attempt.status,
            headers=tuple(attempt.headers),
            body=bytes(attempt.body),
            body_complete=attempt.complete,
            received_len=attempt.received,
            failure=None
            if failure is None
            else TransportFailure(
                category=failure,
                phase=attempt.phase,
                charge_status=ChargeStatus.NOT_SENT
                if attempt.state is RequestSendState.NOT_SENT
                else ChargeStatus.UNKNOWN,
            ),
            timing=TransportTiming(
                source=TimingSource.MEASURED,
                started_at=attempt.started_at,
                finished_at=self._deps.utc_now(),
                elapsed_ns=elapsed,
                phases=attempt.phases,
            ),
            send_state=attempt.state,
            findings=findings,
        )
