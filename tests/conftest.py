"""Function-lifetime Python network tripwire, not a security sandbox.

Networking is denied unless the explicit loopback fixture is requested.
Import/collection, wider-scoped
fixtures, subprocesses, native code and deliberately retained C aliases are not
protected. See docs/architecture.md for the precise scope and future work.
"""

import _socket
import inspect
import ipaddress
import socket
import ssl
import threading
from collections import Counter
from collections.abc import Callable, Generator, Iterator
from contextlib import ExitStack, contextmanager
from contextvars import ContextVar
from typing import Any, NoReturn, cast
from weakref import WeakSet

import pytest
from loopback import TLSServer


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
    "recv",
    "recv_into",
    "recvfrom",
    "recvfrom_into",
    "recvmsg",
    "recvmsg_into",
    "dup",
)
# Capture the Python classes. In-place guards also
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
            _OPERATIONS + ("_create", "do_handshake", "write", "read", "unwrap"),
        ),
        (ssl.SSLObject, "SSLObject", ("do_handshake",)),
    )
    for name in names
    if hasattr(owner, name)  # Only platform API availability, never permission.
)

# Saved descriptors are reachable only after per-operation permission checks.
_ORIGINAL_NETWORK: dict[tuple[object, str], Any] = {
    (owner, name): inspect.getattr_static(owner, name) for owner, name, _ in _TARGETS
}
_C_SOCKET_INIT = _socket.socket.__init__
_SOCKET_NEW = socket.socket.__new__


class LoopbackNetwork:
    """Function-lifetime capability; no DNS, arbitrary fd adoption or duplication."""

    def __init__(self) -> None:
        self.sockets: WeakSet[socket.socket] = WeakSet()
        self.allocated: WeakSet[socket.socket] = WeakSet()
        self.ports: set[int] = set()
        self.active = True
        self._adoption = threading.local()

    def register(self, listener: socket.socket) -> None:
        assert self.active and listener in self.sockets
        host, port = listener.getsockname()[:2]
        assert host in {"127.0.0.1", "::1"} and port != 0
        self.ports.add(port)

    def _address(self, address: Any, *, bind: bool, family: int) -> bool:
        if not isinstance(address, tuple) or len(address) not in (2, 4):
            return False
        host, port = address[:2]
        if not isinstance(host, str) or not isinstance(port, int):
            return False
        try:
            parsed = ipaddress.ip_address(host)
        except ValueError:
            return False
        # Exact numeric spellings only; reject mapped IPv6 and scoped addresses.
        return (
            host in {"127.0.0.1", "::1"}
            and parsed.is_loopback
            and family == (socket.AF_INET if parsed.version == 4 else socket.AF_INET6)
            and (port in self.ports or bind and port == 0)
            and (len(address) == 2 or parsed.version == 6 and address[2:] == (0, 0))
        )

    def wrapper(
        self, owner: object, name: str, operation: str, record: _RejectionRecord
    ) -> Any:
        original: Any = _ORIGINAL_NETWORK[owner, name]
        if isinstance(original, classmethod):
            original = original.__func__
        denied = _blocker(operation, record)

        def checked(*args: Any, **kwargs: Any) -> Any:
            __tracebackhide__ = True
            allowed = False
            receiver: Any = args[0] if args else None
            wrapped_socket = kwargs.get("sock", args[1] if len(args) > 1 else None)
            if self.active:
                if owner is socket.socket and name == "__init__":
                    family = kwargs.get(
                        "family", args[1] if len(args) > 1 else socket.AF_INET
                    )
                    kind = kwargs.get(
                        "type", args[2] if len(args) > 2 else socket.SOCK_STREAM
                    )
                    proto = kwargs.get("proto", args[3] if len(args) > 3 else 0)
                    fd = kwargs.get("fileno", args[4] if len(args) > 4 else None)
                    adoption = getattr(self._adoption, "fd", None)
                    allowed = (
                        family in (socket.AF_INET, socket.AF_INET6)
                        and kind == socket.SOCK_STREAM
                        and proto in (0, 6)
                        and receiver in self.allocated
                        and (fd is None or adoption == fd or adoption == "accept")
                    )
                elif (owner is ssl.SSLContext and name == "wrap_socket") or (
                    owner is ssl.SSLSocket and name == "_create"
                ):
                    allowed = wrapped_socket in self.sockets
                elif isinstance(receiver, socket.socket) and receiver in self.sockets:
                    if name in {"connect", "connect_ex", "bind"}:
                        allowed = len(args) == 2 and self._address(
                            args[1], bind=name == "bind", family=receiver.family
                        )
                    elif name in {"listen", "accept"}:
                        allowed = self._address(
                            receiver.getsockname(), bind=False, family=receiver.family
                        )
                    else:
                        allowed = name in {
                            "send",
                            "sendall",
                            "recv",
                            "recv_into",
                            "do_handshake",
                            "write",
                            "read",
                            "unwrap",
                        }
            if not allowed:
                del args, kwargs, receiver, wrapped_socket
                return denied()
            previous = getattr(self._adoption, "fd", None)
            if name == "accept":
                self._adoption.fd = "accept"
            elif name == "_create":
                self._adoption.fd = cast(socket.socket, wrapped_socket).fileno()
            try:
                if owner is socket.socket and name == "__init__":
                    # socket.py's initializer dynamically uses _socket.socket,
                    # whose export must stay denied. Delegate to its original C
                    # initializer, then mirror the two Python bookkeeping fields.
                    _C_SOCKET_INIT(receiver, family, kind, proto, fd)
                    receiver._io_refs = 0
                    receiver._closed = False
                    self.sockets.add(cast(socket.socket, receiver))
                    return None
                result = original(*args, **kwargs)
                return result
            finally:
                self._adoption.fd = previous

        return classmethod(checked) if name == "_create" else checked

    def close(self) -> None:
        # Resource owners must stop/join their threads before this final backstop.
        for sock in list(self.sockets):
            sock.close()
        self.active = False
        self.sockets.clear()
        self.allocated.clear()
        self.ports.clear()


@contextmanager
def _loopback_scope(record: _RejectionRecord) -> Generator[LoopbackNetwork]:
    capability = LoopbackNetwork()
    with pytest.MonkeyPatch.context() as patches:

        def allocate(
            cls: type[socket.socket], *args: Any, **kwargs: Any
        ) -> socket.socket:
            sock = _SOCKET_NEW(cls, *args, **kwargs)
            capability.allocated.add(sock)
            return sock

        patches.setattr(socket.socket, "__new__", staticmethod(allocate))
        for owner, name, operation in _TARGETS:
            if owner in (socket.socket, ssl.SSLSocket, ssl.SSLContext):
                patches.setattr(
                    owner, name, capability.wrapper(owner, name, operation, record)
                )
        try:
            yield capability
        finally:
            capability.close()


@pytest.fixture
def loopback_network(_network_guard: None) -> Iterator[LoopbackNetwork]:
    """Explicit opt-in only; dependent server fixtures close/join before withdrawal."""
    with _loopback_scope(_CURRENT_RECORD.get()) as capability:
        yield capability


@pytest.fixture
def loopback_server(
    loopback_network: LoopbackNetwork,
) -> Iterator[Callable[..., TLSServer]]:
    try:
        with ExitStack() as cleanup:

            def start(**kwargs: Any) -> TLSServer:
                server = TLSServer(loopback_network.register, **kwargs)
                cleanup.callback(server.close)
                return server

            yield start
    finally:
        # All owners close before the capability fixture's own finalizer.
        for sock in list(loopback_network.sockets):
            sock.close()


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
