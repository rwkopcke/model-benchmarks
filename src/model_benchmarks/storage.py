"""Write-once, per-trial storage of inert bytes and canonical Trial snapshots.

TrialStore requires an existing absolute, real directory. The root and its
ancestors are TRUSTED. Every subsequent access walks directory fds using
O_NOFOLLOW; files are nonblocking-opened and fstat-checked before bounded reads.
Supported: one trusted writer, local APFS. No locking, network filesystem,
privileged/concurrent hostile modification protection, or automatic cleanup.

Layout: trials/<canonical UUIDv7>/{snapshots/<six digits>.json,artifacts/<sha256>}.
Directories are lazily created 0700; new files are forced 0600. Existing objects
are never chmodded. Artifact publication/reuse requires a validated full history;
terminal trials permit verified reuse only, never distinct new artifacts.
Exact bytes only (otherwise RecordError); limits raise StorageError. Aggregate
usage includes ALL regular files in both directories, including orphan .tmp-*
files and unreferenced blobs. Counts include committed filenames, not temps.
Equality is allowed; identical retries add nothing, preserve inode/mtime, and
succeed at the limit. StorageLimits byte limits permit zero, count limits require
at least one. Enumeration is capped per directory at sum(count limits)+64;
excess is an error, not a claim of complete inspection.

Publication writes/fsyncs an exclusive random .tmp-<32 hex> file, closes it,
then hard-links create-new: visibility is atomic, never replace/rename. Only our
own temp is removed on errors. Interruption can leave orphan temps, never a
partial final file. File fsync and best-effort directory fsync provide only the
durability macOS fsync offers (no F_FULLFSYNC). Snapshot conflicts raise
ArtifactExistsError; content-addressed artifact mismatches raise IntegrityError.

Public operations: create_trial, put_artifact, read_artifact, append_snapshot,
load_snapshot, load_history, verify_trial, recover_trial. Appends validate the
FULL history (linear in stored history) and all proposed evidence. Loading
requires exact dump_trial bytes, identity and contiguous validated history.
ArtifactRef kind/media_type are metadata not stored with blobs and cannot be
verified on disk. Hidden acceptance hashes and benchmark fingerprints identify
external benchmark assets, NOT per-trial artifacts.
Existing incomplete trial directories are refused, never reinitialized.

verify_trial is strictly read-only. Missing/empty/incomplete directories and
unsafe objects are ERROR; orphan temps and unreferenced blobs WARNING; open
trials INFO. Every reference in every readable snapshot is checked. Oversized
files are not read; total content reads are bounded by max_trial_bytes (unique
files only). Findings contain relative paths and fixed messages, never contents
or settings. Unexpected names use sorted, per-directory ordinal placeholders,
not name hashes. Corruption prevents recovery; warnings do not. Explicit recovery
appends recover_interrupted without deleting anything; terminal/repeated recovery
raises TransitionError. Retrying the identical appended snapshot is idempotent.
"""

import errno
import os
import re
import secrets
import stat
from collections.abc import Generator, Iterator
from contextlib import ExitStack, contextmanager, suppress
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum

from model_benchmarks.errors import (
    ArtifactExistsError,
    IntegrityError,
    RecordError,
    StorageError,
    TransitionError,
    UnsafePathError,
)
from model_benchmarks.jsonio import MAX_INPUT_BYTES, sha256_hex
from model_benchmarks.schema import ArtifactKind, ArtifactRef, Finding
from model_benchmarks.trial import (
    Trial,
    TrialOutcome,
    TrialStatus,
    _validate_trial_id,
    derive_outcome,
    dump_trial,
    load_trial,
    recover_interrupted,
    validate_history,
    validate_successor,
)

_DIR_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
_READ_FLAGS = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC
_HASH = re.compile(r"[0-9a-f]{64}")
_SNAPSHOT = re.compile(r"[0-9]{6}\.json")
_TEMP = re.compile(r"\.tmp-[0-9a-f]{32}")


def _diagnostic_names(
    entries: list[tuple[str, os.stat_result]],
) -> Iterator[tuple[str, str, os.stat_result]]:
    """Keep only exact harness-shaped names; redact before building any path.

    Entries must be sorted. Ordinals count only untrusted names in this directory
    and reveal neither their text nor a reversible/brute-forceable name hash.
    """
    unexpected = 0
    for name, info in entries:
        if any(pattern.fullmatch(name) for pattern in (_SNAPSHOT, _HASH, _TEMP)):
            display = name
        else:
            unexpected += 1
            display = f"<unexpected entry {unexpected}>"
        yield name, display, info


@dataclass(frozen=True, slots=True)
class StorageLimits:
    max_artifact_bytes: int = 16 * 1024 * 1024
    max_snapshot_bytes: int = MAX_INPUT_BYTES
    max_trial_bytes: int = 256 * 1024 * 1024
    max_artifacts_per_trial: int = 128
    max_snapshots_per_trial: int = 256

    def __post_init__(self) -> None:
        for name in self.__dataclass_fields__:
            value = getattr(self, name)
            minimum = 1 if name.endswith("per_trial") else 0
            if type(value) is not int or value < minimum:
                raise RecordError("invalid storage limit", name)


class Severity(StrEnum):
    ERROR = "error"
    WARNING = "warning"
    INFO = "info"


@dataclass(frozen=True, slots=True)
class IntegrityFinding:
    code: str
    severity: Severity
    path: str
    message: str


@dataclass(frozen=True, slots=True)
class IntegrityReport:
    trial_id: str
    findings: tuple[IntegrityFinding, ...]
    latest_status: TrialStatus | None = None
    latest_outcome: TrialOutcome | None = None

    @property
    def ok(self) -> bool:
        return not any(f.severity is Severity.ERROR for f in self.findings)


@dataclass(frozen=True, slots=True)
class EvidenceRef:
    path: str
    sha256: str
    size: int | None = None


def iter_evidence_refs(trial: Trial) -> Iterator[EvidenceRef]:
    """Enumerate only per-trial evidence, not external benchmark fingerprints."""
    runtime = trial.model.runtime_model
    if runtime.evidence_sha256 is not None:
        yield EvidenceRef("model.runtime_model", runtime.evidence_sha256)
    if trial.abort_reason is not None and trial.abort_reason.evidence_sha256:
        yield EvidenceRef("abort_reason", trial.abort_reason.evidence_sha256)
    for index, attempt in enumerate(trial.attempts):
        prefix = f"attempts[{index}]"
        for name in ("prompt", "raw_response", "candidate_code", "correction_feedback"):
            ref = getattr(attempt, name)
            if ref is not None:
                yield EvidenceRef(f"{prefix}.{name}", ref.sha256, ref.size_bytes)
        for name, finding in (
            ("runtime_model", attempt.runtime_model),
            ("failure", attempt.failure),
        ):
            if finding is not None and finding.evidence_sha256 is not None:
                yield EvidenceRef(f"{prefix}.{name}", finding.evidence_sha256)
        verification = attempt.verification
        if verification is not None:
            if verification.evidence is not None:
                ref = verification.evidence
                yield EvidenceRef(
                    f"{prefix}.verification.evidence", ref.sha256, ref.size_bytes
                )
            for name, findings in (
                ("blocking_defects", verification.blocking_defects),
                ("policy_violations", verification.policy_violations),
            ):
                for i, item in enumerate(findings):
                    if item.evidence_sha256 is not None:
                        yield EvidenceRef(
                            f"{prefix}.verification.{name}[{i}]", item.evidence_sha256
                        )


def _trial_id(value: str) -> None:
    try:
        _validate_trial_id(value)
    except RecordError as exc:
        raise UnsafePathError("expected canonical UUIDv7") from exc


def _digest(value: str) -> None:
    if type(value) is not str or _HASH.fullmatch(value) is None:
        raise UnsafePathError("expected 64 lowercase hex characters")


def _filename(sequence: int) -> str:
    if type(sequence) is not int or not 0 <= sequence <= 999999:
        raise UnsafePathError("snapshot sequence must fit six digits")
    return f"{sequence:06d}.json"


@contextmanager
def _directory(parent: int, name: str, *, create: bool = False) -> Generator[int]:
    created = False
    if create:
        try:
            os.mkdir(name, 0o700, dir_fd=parent)
            created = True
        except FileExistsError:
            created = False
    if created:
        # Restore owner access even under a umask that strips directory search.
        # Only our just-created entry is touched; never follow a substituted link.
        os.chmod(name, 0o700, dir_fd=parent, follow_symlinks=False)
    try:
        fd = os.open(name, _DIR_FLAGS, dir_fd=parent)
    except OSError as exc:
        if exc.errno in (errno.ELOOP, errno.ENOTDIR):
            raise UnsafePathError("managed directory is not a real directory") from exc
        raise
    try:
        if not stat.S_ISDIR(os.fstat(fd).st_mode):
            raise UnsafePathError("managed directory is not a directory")
        yield fd
    finally:
        os.close(fd)


def _read(fd: int, name: str, limit: int) -> bytes:
    try:
        file_fd = os.open(name, _READ_FLAGS, dir_fd=fd)
    except OSError as exc:
        if exc.errno in (errno.ELOOP, errno.ENOTDIR, errno.ENXIO):
            raise UnsafePathError("unsafe stored file") from exc
        raise
    try:
        info = os.fstat(file_fd)
        if not stat.S_ISREG(info.st_mode):
            raise UnsafePathError("stored file is not regular")
        if info.st_size > limit:
            raise IntegrityError("stored file exceeds byte limit")
        chunks: list[bytes] = []
        remaining = limit + 1
        while remaining:
            chunk = os.read(file_fd, min(remaining, 1024 * 1024))
            if not chunk:
                break
            chunks.append(chunk)
            remaining -= len(chunk)
        data = b"".join(chunks)
        if len(data) > limit or len(data) != info.st_size:
            raise IntegrityError("stored file length changed or exceeds limit")
        return data
    finally:
        os.close(file_fd)


def _publish(fd: int, name: str, data: bytes, *, artifact: bool, limit: int) -> None:
    temporary = f".tmp-{secrets.token_hex(16)}"
    owned = False
    try:
        file_fd = os.open(
            temporary,
            os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC,
            0o600,
            dir_fd=fd,
        )
        owned = True
        try:
            os.fchmod(file_fd, 0o600)
            view = memoryview(data)
            while view:
                count = os.write(file_fd, view)
                if count <= 0:
                    raise StorageError("short write")
                view = view[count:]
            os.fsync(file_fd)
        finally:
            os.close(file_fd)
        try:
            os.link(
                temporary, name, src_dir_fd=fd, dst_dir_fd=fd, follow_symlinks=False
            )
        except FileExistsError:
            os.unlink(temporary, dir_fd=fd)
            owned = False
            if _read(fd, name, limit) != data:
                if artifact:
                    raise IntegrityError("artifact content conflicts") from None
                raise ArtifactExistsError(
                    "snapshot already exists with different bytes"
                ) from None
    finally:
        if owned:
            os.unlink(temporary, dir_fd=fd)
        # Best effort on the supported local OS, including collision cleanup.
        with suppress(OSError):
            os.fsync(fd)


class TrialStore:
    def __init__(
        self, root: str | os.PathLike[str], *, limits: StorageLimits = StorageLimits()
    ) -> None:
        self.root = os.fspath(root)
        self.limits = limits
        if not isinstance(limits, StorageLimits):
            raise RecordError("expected StorageLimits")
        if (
            type(self.root) is not str
            or "\x00" in self.root
            or not os.path.isabs(self.root)
        ):
            raise UnsafePathError("storage root must be absolute")
        # A trailing slash must not turn lstat/open's final symlink into a walk.
        self.root = self.root.rstrip(os.sep) or os.sep
        try:
            if not stat.S_ISDIR(os.lstat(self.root).st_mode):
                raise UnsafePathError("storage root must be a real directory")
            with self._root():
                pass
        except OSError as exc:
            raise UnsafePathError("storage root is unavailable") from exc

    @contextmanager
    def _root(self) -> Generator[int]:
        fd = os.open(self.root, _DIR_FLAGS)
        try:
            yield fd
        finally:
            os.close(fd)

    @contextmanager
    def _trial(self, trial_id: str, *, create: bool = False) -> Generator[int]:
        _trial_id(trial_id)
        try:
            with (
                self._root() as root,
                _directory(root, "trials", create=create) as trials,
                _directory(trials, trial_id, create=create) as trial,
            ):
                yield trial
        except OSError as exc:
            raise StorageError("trial filesystem operation failed") from exc

    @property
    def _entry_limit(self) -> int:
        return (
            self.limits.max_artifacts_per_trial
            + self.limits.max_snapshots_per_trial
            + 64
        )

    def _entries(self, fd: int) -> list[tuple[str, os.stat_result]]:
        result: list[tuple[str, os.stat_result]] = []
        try:
            with os.scandir(fd) as entries:
                for entry in entries:
                    if len(result) >= self._entry_limit:
                        raise IntegrityError("directory enumeration limit exceeded")
                    result.append((entry.name, entry.stat(follow_symlinks=False)))
        except OSError:
            # DirEntry.stat errors can carry the unvalidated entry name. Do not
            # expose the original exception in the displayed exception chain.
            raise StorageError("directory enumeration failed") from None
        return sorted(result)

    def _inventory(
        self, trial_fd: int, findings: list[IntegrityFinding]
    ) -> tuple[dict[str, dict[str, os.stat_result]], int]:
        files: dict[str, dict[str, os.stat_result]] = {}
        total = 0

        def error(code: str, path: str, message: str) -> None:
            findings.append(IntegrityFinding(code, Severity.ERROR, path, message))

        unexpected_entries = [
            entry
            for entry in self._entries(trial_fd)
            if entry[0] not in ("snapshots", "artifacts")
        ]
        for _name, display, _info in _diagnostic_names(unexpected_entries):
            error("unexpected_entry", display, "unexpected trial entry")
        for directory, pattern, count_limit, byte_limit in (
            (
                "snapshots",
                _SNAPSHOT,
                self.limits.max_snapshots_per_trial,
                self.limits.max_snapshot_bytes,
            ),
            (
                "artifacts",
                _HASH,
                self.limits.max_artifacts_per_trial,
                self.limits.max_artifact_bytes,
            ),
        ):
            files[directory] = {}
            try:
                with _directory(trial_fd, directory) as fd:
                    entries = self._entries(fd)
            except OSError, StorageError:
                error("directory", directory, "missing or unsafe managed directory")
                continue
            count = 0
            for name, display, info in _diagnostic_names(entries):
                path = f"{directory}/{display}"
                if not stat.S_ISREG(info.st_mode):
                    error("unsafe_object", path, "expected a regular file, no symlinks")
                    continue
                total += info.st_size
                if name.startswith(".tmp-"):
                    findings.append(
                        IntegrityFinding(
                            "orphan_temp",
                            Severity.WARNING,
                            path,
                            "orphan temporary file",
                        )
                    )
                    continue
                if pattern.fullmatch(name) is None:
                    error("filename", path, "unexpected filename")
                    continue
                count += 1
                files[directory][name] = info
                if info.st_size > byte_limit:
                    error("file_limit", path, "file exceeds configured byte limit")
            if count > count_limit:
                error("count_limit", directory, "file count exceeds configured limit")
        if total > self.limits.max_trial_bytes:
            error("trial_limit", "", "aggregate trial byte limit exceeded")
        return files, total

    def _usage(self, fd: int) -> tuple[dict[str, dict[str, os.stat_result]], int]:
        findings: list[IntegrityFinding] = []
        files, total = self._inventory(fd, findings)
        if any(f.severity is Severity.ERROR for f in findings):
            raise IntegrityError("unsafe layout or storage limits exceeded")
        return files, total

    def _check_new(self, total: int, size: int, count: int, count_limit: int) -> None:
        if total + size > self.limits.max_trial_bytes:
            raise StorageError("aggregate trial byte limit would be exceeded")
        if count >= count_limit:
            raise StorageError("committed file count limit would be exceeded")

    def _artifact(self, fd: int, digest: str, expected_size: int | None) -> bytes:
        try:
            with _directory(fd, "artifacts") as artifacts:
                data = _read(artifacts, digest, self.limits.max_artifact_bytes)
        except OSError as exc:
            raise IntegrityError("artifact missing or unreadable") from exc
        if sha256_hex(data) != digest:
            raise IntegrityError("artifact hash mismatch")
        if expected_size is not None and len(data) != expected_size:
            raise IntegrityError("artifact size mismatch")
        return data

    def read_artifact(
        self, trial_id: str, sha256: str, *, expected_size: int | None = None
    ) -> bytes:
        _trial_id(trial_id)
        _digest(sha256)
        if expected_size is not None and (
            type(expected_size) is not int or expected_size < 0
        ):
            raise RecordError("expected nonnegative integer size")
        with self._trial(trial_id) as fd:
            return self._artifact(fd, sha256, expected_size)

    def put_artifact(
        self, trial_id: str, data: bytes, *, kind: ArtifactKind, media_type: str
    ) -> ArtifactRef:
        _trial_id(trial_id)
        if type(data) is not bytes:
            raise RecordError("artifact data must be exact bytes")
        if len(data) > self.limits.max_artifact_bytes:
            raise StorageError("artifact byte limit exceeded")
        digest = sha256_hex(data)
        ref = ArtifactRef(
            sha256=digest, size_bytes=len(data), kind=kind, media_type=media_type
        )
        with self._trial(trial_id) as fd:
            try:
                history = self._history(fd, trial_id)
            except StorageError as exc:
                raise IntegrityError(
                    "artifact publication requires valid history"
                ) from exc
            files, total = self._usage(fd)
            if digest in files["artifacts"]:
                self._artifact(fd, digest, len(data))
                return ref
            if history[-1].status is not TrialStatus.IN_PROGRESS:
                raise TransitionError("terminal trial cannot publish new artifacts")
            self._check_new(
                total,
                len(data),
                len(files["artifacts"]),
                self.limits.max_artifacts_per_trial,
            )
            with _directory(fd, "artifacts") as artifacts:
                _publish(
                    artifacts,
                    digest,
                    data,
                    artifact=True,
                    limit=self.limits.max_artifact_bytes,
                )
        return ref

    def _snapshot(self, fd: int, trial_id: str, sequence: int) -> Trial:
        try:
            with _directory(fd, "snapshots") as snapshots:
                data = _read(
                    snapshots, _filename(sequence), self.limits.max_snapshot_bytes
                )
            result = load_trial(data)
            if result.trial_id != trial_id or result.sequence != sequence:
                raise IntegrityError("snapshot identity mismatch")
            if dump_trial(result) != data:
                raise IntegrityError("non-canonical snapshot bytes")
            return result
        except (OSError, RecordError, TransitionError) as exc:
            raise IntegrityError("missing or invalid snapshot") from exc

    def load_snapshot(self, trial_id: str, sequence: int) -> Trial:
        _trial_id(trial_id)
        _filename(sequence)
        try:
            with self._trial(trial_id) as fd:
                return self._snapshot(fd, trial_id, sequence)
        except StorageError as exc:
            raise IntegrityError("snapshot could not be loaded safely") from exc

    def _history(self, fd: int, trial_id: str) -> tuple[Trial, ...]:
        files, _total = self._usage(fd)
        names = sorted(files["snapshots"])
        if not names or names != [_filename(i) for i in range(len(names))]:
            raise IntegrityError("missing or noncontiguous snapshots")
        history = tuple(self._snapshot(fd, trial_id, i) for i in range(len(names)))
        try:
            validate_history(history)
        except (RecordError, TransitionError) as exc:
            raise IntegrityError("invalid snapshot history") from exc
        return history

    def load_history(self, trial_id: str) -> tuple[Trial, ...]:
        _trial_id(trial_id)
        try:
            with self._trial(trial_id) as fd:
                return self._history(fd, trial_id)
        except StorageError as exc:
            raise IntegrityError("history could not be loaded safely") from exc

    def _evidence(self, fd: int, trial: Trial) -> None:
        for ref in iter_evidence_refs(trial):
            self._artifact(fd, ref.sha256, ref.size)

    def create_trial(self, trial: Trial) -> None:
        validate_history([trial])
        data = dump_trial(trial)
        if len(data) > self.limits.max_snapshot_bytes:
            raise StorageError("snapshot byte limit exceeded")
        try:
            with (
                self._root() as root,
                _directory(root, "trials", create=True) as trials,
            ):
                existed = True
                try:
                    os.stat(trial.trial_id, dir_fd=trials, follow_symlinks=False)
                except FileNotFoundError:
                    existed = False
                with _directory(trials, trial.trial_id, create=True) as fd:
                    if existed:
                        try:
                            existing = self._snapshot(fd, trial.trial_id, 0)
                        except StorageError as exc:
                            raise ArtifactExistsError(
                                "existing trial has no valid creation snapshot"
                            ) from exc
                        if dump_trial(existing) != data:
                            raise ArtifactExistsError("conflicting trial creation")
                        self._usage(fd)
                        return
                    with ExitStack() as stack:
                        for name in ("snapshots", "artifacts"):
                            stack.enter_context(_directory(fd, name, create=True))
                        _files, total = self._usage(fd)
                        self._evidence(fd, trial)
                        self._check_new(
                            total, len(data), 0, self.limits.max_snapshots_per_trial
                        )
                        with _directory(fd, "snapshots") as snapshots:
                            _publish(
                                snapshots,
                                "000000.json",
                                data,
                                artifact=False,
                                limit=self.limits.max_snapshot_bytes,
                            )
        except OSError as exc:
            raise StorageError("trial creation filesystem operation failed") from exc

    def append_snapshot(self, trial: Trial) -> None:
        name = _filename(trial.sequence)
        data = dump_trial(trial)
        if len(data) > self.limits.max_snapshot_bytes:
            raise StorageError("snapshot byte limit exceeded")
        with self._trial(trial.trial_id) as fd:
            history = self._history(fd, trial.trial_id)
            if trial.sequence < len(history):
                if dump_trial(history[trial.sequence]) != data:
                    raise ArtifactExistsError("conflicting snapshot")
                return
            validate_successor(history[-1], trial)
            self._evidence(fd, trial)
            files, total = self._usage(fd)
            self._check_new(
                total,
                len(data),
                len(files["snapshots"]),
                self.limits.max_snapshots_per_trial,
            )
            with _directory(fd, "snapshots") as snapshots:
                _publish(
                    snapshots,
                    name,
                    data,
                    artifact=False,
                    limit=self.limits.max_snapshot_bytes,
                )

    def verify_trial(self, trial_id: str) -> IntegrityReport:
        _trial_id(trial_id)
        findings: list[IntegrityFinding] = []
        history: list[Trial] = []
        latest: Trial | None = None

        def error(code: str, path: str, message: str) -> None:
            findings.append(IntegrityFinding(code, Severity.ERROR, path, message))

        try:
            with self._trial(trial_id) as fd:
                files, total = self._inventory(fd, findings)
                names = sorted(files["snapshots"])
                if not names or names != [_filename(i) for i in range(len(names))]:
                    error("sequence", "snapshots", "missing or noncontiguous snapshots")
                budget = self.limits.max_trial_bytes
                for name in names:
                    size = files["snapshots"][name].st_size
                    if size > budget:
                        error(
                            "read_budget",
                            "snapshots",
                            "inspection byte budget exceeded",
                        )
                        break
                    budget -= size
                    try:
                        history.append(self._snapshot(fd, trial_id, int(name[:6])))
                    except StorageError:
                        error("snapshot", f"snapshots/{name}", "invalid snapshot")
                try:
                    validate_history(history)
                except RecordError, TransitionError:
                    error("history", "snapshots", "invalid snapshot history")
                else:
                    if len(history) == len(names) and names == [
                        _filename(i) for i in range(len(names))
                    ]:
                        latest = history[-1]
                references = [
                    ref for trial in history for ref in iter_evidence_refs(trial)
                ]
                referenced = {ref.sha256 for ref in references}
                verified: dict[str, int] = {}
                for name, info in files["artifacts"].items():
                    path = f"artifacts/{name}"
                    if name not in referenced:
                        findings.append(
                            IntegrityFinding(
                                "unreferenced",
                                Severity.WARNING,
                                path,
                                "unreferenced artifact retained",
                            )
                        )
                    if info.st_size > budget:
                        error("read_budget", path, "inspection byte budget exceeded")
                        continue
                    budget -= info.st_size
                    try:
                        verified[name] = len(self._artifact(fd, name, None))
                    except StorageError:
                        error("artifact", path, "invalid artifact hash, size or type")
                for ref in references:
                    if ref.sha256 not in verified or (
                        ref.size is not None and verified[ref.sha256] != ref.size
                    ):
                        error(
                            "evidence",
                            f"artifacts/{ref.sha256}",
                            "invalid evidence reference",
                        )
                if total > self.limits.max_trial_bytes:
                    # Cannot trust the latest status as a full inspection.
                    latest = None
        except OSError, StorageError:
            error(
                "layout",
                "",
                "trial missing, unsafe, unreadable or enumeration excessive",
            )
        if latest is not None and latest.status is TrialStatus.IN_PROGRESS:
            findings.append(
                IntegrityFinding(
                    "in_progress",
                    Severity.INFO,
                    "snapshots",
                    "trial remains in progress",
                )
            )
        return IntegrityReport(
            trial_id,
            tuple(findings),
            None if latest is None else latest.status,
            None if latest is None else derive_outcome(latest),
        )

    def recover_trial(self, trial_id: str, *, at: datetime, reason: Finding) -> Trial:
        if not self.verify_trial(trial_id).ok:
            raise IntegrityError("recovery requires an error-free integrity report")
        latest = self.load_history(trial_id)[-1]
        recovered = recover_interrupted(latest, at=at, reason=reason)
        self.append_snapshot(recovered)
        return recovered
