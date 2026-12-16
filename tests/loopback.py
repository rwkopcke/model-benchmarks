"""Synthetic in-process raw TLS server. Never imported by production code."""

import os
import socket
import ssl
import struct
import threading
import time
from collections.abc import Callable
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

TLS = Path(__file__).parent / "fixtures" / "tls"


def client_context() -> ssl.SSLContext:
    """Only synthetic trust; never load default certs or environment key logging."""
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.verify_flags |= ssl.VERIFY_X509_PARTIAL_CHAIN | ssl.VERIFY_X509_STRICT
    context.load_verify_locations(cafile=str(TLS / "trusted-ca.cert.pem"))
    assert context.keylog_filename is None
    return context


def fd_count() -> int:
    """Includes the transient directory fd equally in both macOS snapshots."""
    return len(os.listdir("/dev/fd"))


def thread_ids() -> set[int | None]:
    return {thread.ident for thread in threading.enumerate()}


def assert_resources_restored(fds: int, threads: set[int | None]) -> None:
    deadline = time.monotonic() + 2
    while time.monotonic() < deadline:
        if fd_count() == fds and thread_ids() <= threads:
            return
        threading.Event().wait(0.01)
    assert fd_count() == fds, "loopback fd leak"
    assert thread_ids() <= threads, "loopback thread leak"


@dataclass(frozen=True)
class Chunk:
    data: bytes
    release: threading.Event | None = None


@dataclass(frozen=True)
class Script:
    chunks: tuple[Chunk, ...] = (
        Chunk(
            b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\n"
            b"Content-Length: 2\r\n\r\n{}"
        ),
    )
    ending: Literal["clean", "abrupt", "reset", "stall"] = "clean"

    def __call__(self, server: TLSServer, stream: ssl.SSLSocket) -> None:
        server.read_request(stream)
        for chunk in self.chunks:
            if chunk.release is not None and not server.wait(chunk.release):
                return
            stream.sendall(chunk.data)
        if self.ending == "stall":
            server.stop.wait(2)
        elif self.ending in {"abrupt", "reset"}:
            # No TLS close_notify: raw shutdown or SO_LINGER followed by close.
            if self.ending == "reset":
                stream.setsockopt(
                    socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0)
                )
            else:
                stream.shutdown(socket.SHUT_RDWR)
        else:
            # unwrap sends close_notify before waiting for the peer; bounded by
            # the stream timeout. The transport need not echo close_notify.
            with suppress(OSError):
                stream.unwrap()


class TLSServer:
    """One scripted connection; bounded accept/read/handshake and explicit join."""

    def __init__(
        self,
        register: Callable[[socket.socket], None],
        *,
        leaf: str = "good",
        script: Callable[[TLSServer, ssl.SSLSocket], None] = Script(),
        before_handshake: Callable[[TLSServer, socket.socket], None] | None = None,
        allow_tls_error: bool = False,
        configure_context: Callable[[ssl.SSLContext], None] | None = None,
    ) -> None:
        self.stop = threading.Event()
        self.done = threading.Event()
        self.requests: list[bytes] = []
        self.server_names: list[str | None] = []
        self.local_addresses: list[tuple[str, int]] = []
        self.tls_versions: list[str | None] = []
        self.errors: list[Exception] = []
        self.connections: list[socket.socket] = []
        self.allow_tls_error = allow_tls_error
        self.script = script
        self.before_handshake = before_handshake
        self.context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        self.context.minimum_version = ssl.TLSVersion.TLSv1_2
        self.context.load_cert_chain(TLS / f"{leaf}.cert.pem", TLS / f"{leaf}.key.pem")
        self.context.sni_callback = lambda stream, name, context: (
            self.server_names.append(name)
        )
        if configure_context is not None:
            configure_context(self.context)
        self.listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            self.listener.bind(("127.0.0.1", 0))
            register(self.listener)
            self.port = self.listener.getsockname()[1]
            self.listener.listen(1)
            self.listener.settimeout(0.1)
            self.thread = threading.Thread(
                target=self._run, daemon=True, name="synthetic-tls"
            )
            self.thread.start()
        except BaseException:
            self.listener.close()
            raise

    def wait(self, event: threading.Event) -> bool:
        deadline = time.monotonic() + 2
        while not self.stop.is_set() and time.monotonic() < deadline:
            if event.wait(0.01):
                return True
        return False

    def read_request(self, stream: ssl.SSLSocket) -> None:
        raw = bytearray()
        while len(raw) <= 1024 * 1024 and not self.stop.is_set():
            data = stream.recv(65536)
            if not data:
                raise AssertionError("incomplete synthetic request")
            raw.extend(data)
            if b"\r\n\r\n" in raw:
                headers, body = raw.split(b"\r\n\r\n", 1)
                lengths = [
                    int(line.split(b":", 1)[1])
                    for line in headers.split(b"\r\n")[1:]
                    if line.lower().startswith(b"content-length:")
                ]
                if len(body) >= (lengths[0] if lengths else 0):
                    self.requests.append(bytes(raw))
                    return
        raise AssertionError("synthetic request size/stop limit")

    def _run(self) -> None:
        try:
            while not self.stop.is_set():
                try:
                    raw, _ = self.listener.accept()
                    break
                except TimeoutError:
                    continue
            else:
                return
            self.connections.append(raw)
            self.local_addresses.append(raw.getsockname())
            raw.settimeout(2)
            if self.before_handshake is not None:
                self.before_handshake(self, raw)
            if self.stop.is_set():
                return
            stream = self.context.wrap_socket(
                raw, server_side=True, do_handshake_on_connect=False
            )
            self.connections.append(stream)
            stream.settimeout(2)
            stream.do_handshake()
            self.tls_versions.append(stream.version())
            self.script(self, stream)
        except Exception as error:
            if not (self.stop.is_set() and isinstance(error, OSError)):
                self.errors.append(error)
        finally:
            for connection in self.connections:
                connection.close()
            self.done.set()

    def close(self) -> None:
        self.stop.set()
        # Shutdown wakes SSL reads before join. Listener accept polls at 100 ms.
        for connection in list(self.connections):
            with suppress(OSError):
                connection.shutdown(socket.SHUT_RDWR)
        self.thread.join(3)
        self.listener.close()
        for connection in self.connections:
            connection.close()
        assert not self.thread.is_alive(), "synthetic TLS worker did not stop"
        unexpected = [
            error
            for error in self.errors
            if not (self.allow_tls_error and isinstance(error, ssl.SSLError))
        ]
        assert not unexpected, "synthetic TLS worker failed (details withheld)"
