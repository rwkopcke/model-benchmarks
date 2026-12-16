"""Function-lifetime Python network tripwire, not a security sandbox.

No networking is permitted, including loopback. Import/collection, wider-scoped
fixtures, subprocesses, native code and deliberately retained C aliases are not
protected. See docs/architecture.md for the precise scope and future work.
"""

import _socket
import socket
import ssl
import threading
from collections import Counter
from collections.abc import Callable, Generator, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from typing import NoReturn

import pytest


class NetworkAccessBlocked(AssertionError):
    """A test attempted networking; intentionally not an OSError/retry signal."""


class _RejectionRecord:
    """Per-test evidence, captured by wrappers rather than looked up in threads."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._rejections: list[tuple[str, bool]] = []
        self._expectations: dict[object, list[str]] = {}

    def reject(self, operation: str) -> None:
        with self._lock:
            self._rejections.append((operation, bool(self._expectations)))
            for observed in self._expectations.values():
                observed.append(operation)

    @contextmanager
    def expect(self, *operations: str) -> Generator[None]:
        token = object()
        with self._lock:
            self._expectations[token] = []
        try:
            yield
        finally:
            with self._lock:
                observed = self._expectations.pop(token)
            if not observed:
                pytest.fail(
                    "network acknowledgment contained zero rejections", pytrace=False
                )
            if operations and set(observed) != set(operations):
                pytest.fail("network acknowledgment operation mismatch", pytrace=False)

    def verify(self) -> None:
        with self._lock:
            counts = Counter(op for op, expected in self._rejections if not expected)
        if counts:
            detail = ", ".join(f"{op}: {counts[op]}" for op in sorted(counts))
            pytest.fail(
                f"unacknowledged network rejections: {sum(counts.values())}; {detail}",
                pytrace=False,
            )


_CURRENT_RECORD: ContextVar[_RejectionRecord] = ContextVar("network_rejection_record")


@contextmanager
def expect_network_blocked(*operations: str) -> Generator[None]:
    """Acknowledge rejections during this block; never change network patches.

    At least one rejection is required. Optional operation names must match the
    observed set. Application-swallowed exceptions still count as expected.
    Worker-thread rejections count only while this block is actually active.
    """
    with _CURRENT_RECORD.get().expect(*operations):
        yield


def _blocker(operation: str, record: _RejectionRecord) -> Callable[..., NoReturn]:
    def blocked(*args: object, **kwargs: object) -> NoReturn:
        # Do not retain argument values in this frame's pytest diagnostics.
        del args, kwargs
        __tracebackhide__ = True
        record.reject(operation)
        error = NetworkAccessBlocked(operation)
        try:
            raise error from None
        finally:
            # `from None` suppresses display but retains an active caller's
            # exception as __context__. Clear it before propagation as well.
            error.__context__ = None

    return blocked


_DNS = (
    "getaddrinfo",
    "gethostbyname",
    "gethostbyname_ex",
    "gethostbyaddr",
    "getnameinfo",
)
_OPERATIONS = (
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
    "dup",
)
# Capture the Python classes, not saved callable originals. In-place guards also
# cover imported class references and ssl's already-bound socket superclass.
_TARGETS: tuple[tuple[object, str, str], ...] = tuple(
    (owner, name, f"{label}.{name}")
    for owner, label, names in (
        (
            socket,
            "socket",
            _DNS
            + (
                "create_connection",
                "create_server",
                "socketpair",
                "fromfd",
                "dup",
                "fromshare",
                "SocketType",
            ),
        ),
        (
            _socket,
            "_socket",
            _DNS + ("socket", "SocketType", "socketpair", "dup", "fromshare"),
        ),
        (socket.socket, "socket.socket", _OPERATIONS),
        (ssl.SSLContext, "SSLContext", ("wrap_socket", "wrap_bio")),
        (
            ssl.SSLSocket,
            "SSLSocket",
            _OPERATIONS + ("_create", "do_handshake", "write"),
        ),
        (ssl.SSLObject, "SSLObject", ("do_handshake",)),
    )
    for name in names
    if hasattr(owner, name)  # Only platform API availability, never permission.
)


def _apply_network_guard(
    monkeypatch: pytest.MonkeyPatch, record: _RejectionRecord
) -> None:
    """Apply only denials; private helper also permits synthetic lifecycle tests."""
    for owner, name, operation in _TARGETS:
        monkeypatch.setattr(owner, name, _blocker(operation, record))


@pytest.fixture(autouse=True)
def _network_guard(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    record = _RejectionRecord()
    token = _CURRENT_RECORD.set(record)
    try:
        _apply_network_guard(monkeypatch, record)
        yield
    finally:
        _CURRENT_RECORD.reset(token)
        record.verify()
