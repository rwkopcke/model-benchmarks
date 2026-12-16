"""Explicit, read-only credential access (harness policy A1/N6).

No discovery, environment access or file access occurs at import/construction
of ordinary model records. Paths must be absolute, with no symlink anywhere;
on macOS use /private/var, /private/tmp or /private/etc rather than their
symlink aliases. Ancestors are trusted: fd-relative traversal and inode checks
mitigate replacement races, not hostile concurrent writes to the same inode.
No permissions, contents or timestamps are deliberately changed (atime may
update). This controls accidental disclosure, not deliberate introspection via
slot descriptors, gc, ctypes or debuggers. Python does not guarantee memory
erasure: immutable bytes may be copied or interned by the runtime.
"""

import errno
import os
import re
import stat
from typing import Never, SupportsIndex, final

from model_benchmarks.errors import CredentialError


class CredentialUnavailableError(CredentialError):
    """Safe-open or filesystem policy refused the explicit credential file."""


class CredentialFormatError(CredentialError):
    """The supplied credential violates the harness token policy."""


def _validate_token(token: bytes) -> None:
    if type(token) is not bytes:
        raise CredentialFormatError("credential must be bytes", "credential") from None
    if not 20 <= len(token) <= 4096:
        raise CredentialFormatError(
            "credential has invalid length", "credential"
        ) from None
    if re.fullmatch(rb"[A-Za-z0-9\-._~+/]+=*", token) is None:
        raise CredentialFormatError(
            "credential contains a forbidden character", "credential"
        ) from None


@final
class BearerCredential:
    """Immutable, identity-equal, redacted ephemeral authorization source.

    Use the explicit loader, or the validating synthetic/test factory. Only
    authorization_header yields material; put it only on the wire, never in
    records or logs. The matcher decodes ASCII on demand rather than retaining
    a second secret string. Neither secrecy against introspection nor memory
    erasure is promised.
    """

    __slots__ = ("__token",)
    __token: bytes

    def __new__(cls) -> BearerCredential:
        raise TypeError("use the explicit credential loader or validating factory")

    @classmethod
    def from_token_bytes(cls, token: bytes) -> BearerCredential:
        """Validate a token (not file bytes) for synthetic tests/future fixtures."""
        _validate_token(token)
        instance = object.__new__(cls)
        object.__setattr__(instance, "_BearerCredential__token", token)
        return instance

    def __setattr__(self, name: str, value: object) -> Never:
        raise AttributeError("credential is immutable")

    def __delattr__(self, name: str) -> Never:
        raise AttributeError("credential is immutable")

    def authorization_header(self) -> tuple[str, bytes]:
        """Yield wire-only material; callers must never retain or log the value."""
        return ("Authorization", b"Bearer " + self.__token)

    def contains_secret(self, data: bytes | bytearray | memoryview | str) -> bool:
        """Exact case-sensitive substring match; do not mutate the input.

        Does not detect JSON Unicode escapes, Base64, URL encoding, or tokens
        split across chunks. Transport/normalization boundary scans and N16
        withholding belong to M2b-2b/M2c, not this primitive.
        """
        if isinstance(data, str):
            return self.__token.decode("ascii") in data
        if isinstance(data, (bytes, bytearray)):
            return self.__token in data
        if isinstance(data, memoryview):
            return self.__token in data.tobytes()
        raise TypeError("secret matcher requires bytes, bytearray, memoryview or str")

    def __repr__(self) -> str:
        return "<BearerCredential redacted>"

    def __str__(self) -> str:
        return "<BearerCredential redacted>"

    def __format__(self, spec: str) -> str:
        return "<BearerCredential redacted>"

    def __reduce__(self) -> Never:
        raise TypeError("credential serialization is forbidden")

    def __reduce_ex__(self, protocol: SupportsIndex) -> Never:
        raise TypeError("credential serialization is forbidden")

    def __getstate__(self) -> Never:
        raise TypeError("credential serialization is forbidden")


def _require_safe_open() -> None:
    if not (
        all(
            hasattr(os, name)
            for name in ("O_NOFOLLOW", "O_CLOEXEC", "O_DIRECTORY", "O_NONBLOCK")
        )
        and os.open in os.supports_dir_fd
        and os.stat in os.supports_dir_fd
        and os.stat in os.supports_follow_symlinks
    ):
        raise CredentialUnavailableError(
            "platform lacks required safe-open support", "credential_file"
        ) from None


def _path_components(path: str | os.PathLike[str]) -> list[str]:
    # Do not normalize: that would hide empty, dot and dot-dot components.
    text: str | bytes | None = None
    try:
        text = os.fspath(path)
    except TypeError:
        text = None
    if not isinstance(text, str):
        raise CredentialUnavailableError(
            "credential path must be text", "credential_file"
        ) from None
    if not text.startswith("/"):
        raise CredentialUnavailableError(
            "credential path must be absolute", "credential_file"
        ) from None
    parts = text[1:].split("/")
    if "\x00" in text or any(part in ("", ".", "..") for part in parts):
        raise CredentialUnavailableError(
            "credential path has an invalid component", "credential_file"
        ) from None
    return parts


def _read_file(parts: list[str]) -> bytes:
    directory_flags = os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC
    parent = os.open("/", directory_flags)
    try:
        for part in parts[:-1]:
            child = os.open(part, directory_flags | os.O_NOFOLLOW, dir_fd=parent)
            previous, parent = parent, child
            os.close(previous)
        before = os.stat(parts[-1], dir_fd=parent, follow_symlinks=False)
        if not stat.S_ISREG(before.st_mode):
            raise CredentialUnavailableError(
                "credential file must be regular", "credential_file"
            ) from None
        fd = os.open(
            parts[-1],
            os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK,
            dir_fd=parent,
        )
        try:
            opened = os.fstat(fd)
            if not stat.S_ISREG(opened.st_mode):
                raise CredentialUnavailableError(
                    "credential file must be regular", "credential_file"
                ) from None
            if (opened.st_dev, opened.st_ino) != (before.st_dev, before.st_ino):
                raise CredentialUnavailableError(
                    "credential file changed during open", "credential_file"
                ) from None
            if opened.st_uid != os.geteuid():
                raise CredentialUnavailableError(
                    "credential file has wrong owner", "credential_file"
                ) from None
            if stat.S_IMODE(opened.st_mode) not in (0o400, 0o600):
                raise CredentialUnavailableError(
                    "credential file has unsafe permissions", "credential_file"
                ) from None
            if opened.st_size > 4098:
                raise CredentialFormatError(
                    "credential file is too large", "credential_file"
                ) from None
            raw = bytearray()
            while len(raw) < 4099:
                chunk = os.read(fd, 4099 - len(raw))
                if not chunk:
                    break
                raw.extend(chunk)
            if len(raw) > 4098:
                raise CredentialFormatError(
                    "credential file is too large", "credential_file"
                ) from None
            end = len(raw)
            if raw.endswith(b"\r\n"):
                end -= 2
            elif raw.endswith(b"\n"):
                end -= 1
            # A view avoids an intermediate bytearray slice of the token.
            return bytes(memoryview(raw)[:end])
        finally:
            os.close(fd)
    finally:
        os.close(parent)


def load_bearer_credential(path: str | os.PathLike[str]) -> BearerCredential:
    """Read only the explicit absolute, non-symlink path; never expand/search.

    Relative paths are refused because they depend on cwd. Require an owned
    regular file of mode exactly 0400/0600, at most 4098 raw bytes. Remove one
    CRLF or LF, then require 20–4096 ASCII token68 bytes (no provider prefix
    assumption). Every filesystem failure has fixed diagnostics without the
    actual path, underlying error, cause or context. No weaker platform fallback.
    """
    _require_safe_open()
    error_message = None
    token = b""
    try:
        parts = _path_components(path)
        token = _read_file(parts)
    except UnicodeError:
        error_message = "credential path has an invalid component"
    except OSError as error:
        if error.errno == errno.ENOENT:
            error_message = "credential file not found"
        elif error.errno in (errno.ELOOP, errno.ENOTDIR):
            error_message = "symbolic link or non-directory in credential path"
        elif error.errno == errno.EACCES:
            error_message = "credential file not accessible"
        else:
            error_message = "credential file could not be opened"
    # Raise outside except: `from None` alone would retain a secret-bearing
    # OSError in __context__, even though ordinary traceback display hides it.
    if error_message is not None:
        raise CredentialUnavailableError(error_message, "credential_file") from None
    return BearerCredential.from_token_bytes(token)
