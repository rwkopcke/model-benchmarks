"""Storage safety tests use only pytest tmp_path, never repository results/."""

import os
import stat
import traceback
import uuid
from collections.abc import Iterator
from dataclasses import replace
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import cast

import pytest

from model_benchmarks.errors import (
    ArtifactExistsError,
    IntegrityError,
    RecordError,
    StorageError,
    TransitionError,
    UnsafePathError,
)
from model_benchmarks.schema import (
    AcceptanceOutcome,
    AcceptanceReference,
    ArtifactKind,
    ArtifactRef,
    CostRecord,
    EvidenceStatus,
    Finding,
    Measurement,
    MeasurementStatus,
    ModelConfiguration,
    ObservedText,
    Unit,
    VerificationResult,
)
from model_benchmarks.storage import (
    Severity,
    StorageLimits,
    TrialStore,
    iter_evidence_refs,
)
from model_benchmarks.trial import (
    AttemptStatus,
    BenchmarkIdentity,
    EnvironmentInfo,
    Trial,
    TrialOutcome,
    TrialStatus,
    create_trial,
    derive_outcome,
    dump_trial,
    eventual_success,
    record_candidate,
    record_measurements,
    record_no_code,
    record_response,
    record_verification,
    recover_interrupted,
    start_attempt,
)

AT = datetime(2026, 12, 15, tzinfo=UTC)
ID = "019b22e8-2200-7000-8000-000000000001"
REASON = Finding(code="interrupted", description="Interrupted test operation.")


@pytest.fixture(scope="module", autouse=True)
def no_repository_results() -> Iterator[None]:
    results = Path(__file__).resolve().parents[1] / "results"
    before = tree(results) if results.exists() else None
    yield
    assert (tree(results) if results.exists() else None) == before


def creation() -> Trial:
    return create_trial(
        trial_id=ID,
        benchmark=BenchmarkIdentity(
            benchmark_id="b1.numeric",
            revision=1,
            benchmark_fingerprint="a" * 64,
            acceptance=AcceptanceReference(
                suite_id="suite",
                suite_revision=1,
                scoring_revision=1,
                hidden_assets_sha256="b" * 64,
            ),
        ),
        model=ModelConfiguration(
            provider="simulated",
            adapter="direct",
            requested_model="model",
            parameters={},
            runtime_model=ObservedText(
                status=EvidenceStatus.UNAVAILABLE, reason="not observed"
            ),
        ),
        environment=EnvironmentInfo(
            harness_version="0.1", python_version="3.14.7", platform="darwin", tools={}
        ),
        at=AT,
    )


def trial_dir(root: Path) -> Path:
    return root / "trials" / ID


def snapshot(root: Path, sequence: int) -> Path:
    return trial_dir(root) / "snapshots" / f"{sequence:06d}.json"


def put(
    store: TrialStore, data: bytes = b"prompt", kind: ArtifactKind = ArtifactKind.PROMPT
) -> ArtifactRef:
    return store.put_artifact(ID, data, kind=kind, media_type="text/plain")


def setup_store(root: Path, limits: StorageLimits | None = None) -> TrialStore:
    store = TrialStore(root, limits=StorageLimits() if limits is None else limits)
    store.create_trial(creation())
    return store


def start(store: TrialStore, previous: Trial | None = None) -> Trial:
    return start_attempt(
        creation() if previous is None else previous, at=AT, prompt=put(store)
    )


def tree(root: Path) -> dict[str, tuple[int, int, int, bytes | str | None]]:
    """No atime assertions: reads may legitimately update access timestamps."""
    result: dict[str, tuple[int, int, int, bytes | str | None]] = {}
    for path in [root, *sorted(root.rglob("*"))]:
        info = path.lstat()
        data: bytes | str | None = None
        if stat.S_ISREG(info.st_mode):
            data = path.read_bytes()
        elif stat.S_ISLNK(info.st_mode):
            data = os.readlink(path)
        result[str(path.relative_to(root))] = (
            info.st_mode,
            info.st_mtime_ns,
            info.st_ino,
            data,
        )
    return result


def test_artifact_roundtrip_and_idempotent_inode(tmp_path: Path) -> None:
    store = setup_store(tmp_path)
    ref = put(store, b"\x00\xff inert bytes")
    path = trial_dir(tmp_path) / "artifacts" / ref.sha256
    before = tree(tmp_path)
    assert (
        store.read_artifact(ID, ref.sha256, expected_size=ref.size_bytes)
        == b"\x00\xff inert bytes"
    )
    assert put(store, b"\x00\xff inert bytes") == ref
    assert tree(tmp_path) == before
    assert path.stat().st_mode & 0o777 == 0o600
    with pytest.raises(IntegrityError, match="size"):
        store.read_artifact(ID, ref.sha256, expected_size=1)


def test_creation_retries_conflicts_and_snapshot_conflicts(tmp_path: Path) -> None:
    store = setup_store(tmp_path)
    before = tree(tmp_path)
    store.create_trial(creation())
    store.append_snapshot(creation())
    assert tree(tmp_path) == before
    conflicting = replace(creation(), run_group_id="changed")
    with pytest.raises(ArtifactExistsError):
        store.create_trial(conflicting)
    with pytest.raises(ArtifactExistsError):
        store.append_snapshot(conflicting)
    assert tree(tmp_path) == before
    next_trial = start(store)
    store.append_snapshot(next_trial)
    before = tree(tmp_path)
    store.append_snapshot(next_trial)
    assert tree(tmp_path) == before
    conflict = replace(
        next_trial, attempts=(replace(next_trial.attempts[0], failure=REASON),)
    )
    with pytest.raises(ArtifactExistsError):
        store.append_snapshot(conflict)
    assert tree(tmp_path) == before


def test_full_correction_lifecycle_decimal_canonical_roundtrip(tmp_path: Path) -> None:
    store = setup_store(tmp_path)
    history = [creation()]
    for outcome in (AcceptanceOutcome.FAIL, AcceptanceOutcome.PASS):
        previous = history[-1]
        history.append(
            start_attempt(
                previous,
                at=AT,
                prompt=put(store),
                correction_feedback=(
                    put(store, b"feedback", ArtifactKind.CORRECTION_FEEDBACK)
                    if previous.attempts
                    else None
                ),
            )
        )
        history.append(
            record_response(
                history[-1],
                at=AT,
                raw_response=put(store, b"response", ArtifactKind.RAW_RESPONSE),
            )
        )
        history.append(
            record_candidate(
                history[-1],
                at=AT,
                candidate_code=put(
                    store, b"inert code text", ArtifactKind.CANDIDATE_CODE
                ),
            )
        )
        history.append(
            record_measurements(
                history[-1],
                cost=CostRecord(
                    actual=Measurement(
                        unit=Unit.USD,
                        status=MeasurementStatus.REPORTED,
                        value=Decimal("1.50"),
                        source="synthetic",
                    ),
                    estimated=Measurement.unavailable(Unit.USD, "not estimated"),
                ),
            )
        )
        history.append(
            record_verification(
                history[-1],
                at=AT,
                verification=VerificationResult(
                    suite_id="suite",
                    suite_revision=1,
                    scoring_revision=1,
                    total=1,
                    passed=int(outcome is AcceptanceOutcome.PASS),
                    failed=int(outcome is AcceptanceOutcome.FAIL),
                    unexecuted=0,
                    outcome=outcome,
                    evidence=put(
                        store, b"synthetic evidence", ArtifactKind.TEST_EVIDENCE
                    ),
                ),
            )
        )
    for trial in history[1:]:
        store.append_snapshot(trial)
    loaded = store.load_history(ID)
    assert loaded == tuple(history)
    for original, restored in zip(history, loaded, strict=True):
        assert (
            dump_trial(original)
            == dump_trial(restored)
            == snapshot(tmp_path, original.sequence).read_bytes()
        )
        assert store.load_snapshot(ID, original.sequence) == original
    assert b'"1.50"' in dump_trial(loaded[-1])
    assert derive_outcome(loaded[-1]) is TrialOutcome.PASSED_AFTER_CORRECTION
    assert store.verify_trial(ID).ok
    with pytest.raises(TransitionError):
        store.append_snapshot(replace(loaded[-1], sequence=loaded[-1].sequence + 1))


@pytest.mark.parametrize("corruption", ["missing", "tampered", "directory", "fifo"])
def test_missing_tampered_or_nonregular_artifact(
    tmp_path: Path, corruption: str
) -> None:
    store = setup_store(tmp_path)
    trial = start(store)
    ref = trial.attempts[0].prompt
    assert ref is not None
    path = trial_dir(tmp_path) / "artifacts" / ref.sha256
    if corruption == "missing":
        path.unlink()
    elif corruption == "tampered":
        path.write_bytes(b"broken")
    elif corruption == "directory":
        path.unlink()
        path.mkdir()
    else:
        path.unlink()
        os.mkfifo(path)
    with pytest.raises(StorageError):
        store.read_artifact(ID, ref.sha256)
    with pytest.raises(StorageError):
        store.append_snapshot(trial)
    snapshot(tmp_path, 1).write_bytes(dump_trial(trial))
    assert not store.verify_trial(ID).ok


def test_wrong_recorded_size(tmp_path: Path) -> None:
    store = setup_store(tmp_path)
    trial = start(store)
    ref = trial.attempts[0].prompt
    assert ref is not None
    wrong = replace(
        trial,
        attempts=(replace(trial.attempts[0], prompt=replace(ref, size_bytes=999)),),
    )
    with pytest.raises(IntegrityError, match="size"):
        store.append_snapshot(wrong)
    snapshot(tmp_path, 1).write_bytes(dump_trial(wrong))
    assert any(f.code == "evidence" for f in store.verify_trial(ID).findings)


REFERENCE_LOCATIONS = (
    "prompt",
    "raw_response",
    "candidate_code",
    "correction_feedback",
    "verification.evidence",
    "verification.blocking_defects",
    "verification.policy_violations",
    "runtime_model",
    "failure",
    "model.runtime_model",
    "abort_reason",
)


def evidence_history(
    store: TrialStore, location: str, target: ArtifactRef
) -> list[Trial]:
    """All listed locations occur in a legal correction/interruption history."""
    history = [creation()]
    observed = ObservedText(
        status=EvidenceStatus.VERIFIED,
        value="synthetic model",
        evidence_sha256=target.sha256,
    )
    finding = replace(REASON, evidence_sha256=target.sha256)
    if location == "model.runtime_model":
        history[0] = replace(
            history[0], model=replace(history[0].model, runtime_model=observed)
        )

    def ref(name: str, kind: ArtifactKind) -> ArtifactRef:
        return (
            replace(target, kind=kind)
            if name == location
            else put(store, name.encode(), kind)
        )

    for index in range(2):
        history.append(
            start_attempt(
                history[-1],
                at=AT,
                prompt=ref("prompt", ArtifactKind.PROMPT),
                correction_feedback=ref(
                    "correction_feedback", ArtifactKind.CORRECTION_FEEDBACK
                )
                if index
                else None,
            )
        )
        history.append(
            record_response(
                history[-1],
                at=AT,
                raw_response=ref("raw_response", ArtifactKind.RAW_RESPONSE),
            )
        )
        if index == 0:
            history.append(record_no_code(history[-1], at=AT, reason=REASON))
            continue
        history.append(
            record_candidate(
                history[-1],
                at=AT,
                candidate_code=ref("candidate_code", ArtifactKind.CANDIDATE_CODE),
            )
        )
        if location == "runtime_model":
            history.append(record_measurements(history[-1], runtime_model=observed))
        result = VerificationResult(
            suite_id="suite",
            suite_revision=1,
            scoring_revision=1,
            total=1,
            passed=0,
            failed=0,
            unexecuted=1,
            outcome=AcceptanceOutcome.NOT_EVALUATED,
            evidence=ref("verification.evidence", ArtifactKind.TEST_EVIDENCE),
            blocking_defects=(finding,)
            if location == "verification.blocking_defects"
            else (),
            policy_violations=(finding,)
            if location == "verification.policy_violations"
            else (),
        )
        final = record_verification(history[-1], at=AT, verification=result)
        if location == "failure":
            final = replace(
                final,
                attempts=(
                    *final.attempts[:-1],
                    replace(final.attempts[-1], failure=finding),
                ),
            )
        if location == "abort_reason":
            final = replace(final, abort_reason=finding)
        history.append(final)
    return history


@pytest.mark.parametrize("location", REFERENCE_LOCATIONS)
def test_every_evidence_location_missing_refused_and_reported(
    tmp_path: Path, location: str
) -> None:
    store = setup_store(tmp_path)
    target = put(store, b"unique target evidence", ArtifactKind.OTHER)
    history = evidence_history(store, location, target)
    # Model identity is immutable, so seed its creation record as fixture data.
    snapshot(tmp_path, 0).write_bytes(dump_trial(history[0]))
    for trial in history[1:-1]:
        store.append_snapshot(trial)
    assert any(ref.sha256 == target.sha256 for ref in iter_evidence_refs(history[-1]))
    target_path = trial_dir(tmp_path) / "artifacts" / target.sha256
    target_path.unlink()
    with pytest.raises(IntegrityError):
        store.append_snapshot(history[-1])
    assert not snapshot(tmp_path, history[-1].sequence).exists()
    # Verify must also inspect references retained ONLY in historical snapshots.
    snapshot(tmp_path, history[-1].sequence).write_bytes(dump_trial(history[-1]))
    assert any(
        f.code == "evidence" and f.severity is Severity.ERROR
        for f in store.verify_trial(ID).findings
    )
    target_path.write_bytes(b"unique target evidence")
    snapshot(tmp_path, history[-1].sequence).unlink()
    store.append_snapshot(history[-1])
    assert store.verify_trial(ID).ok


@pytest.mark.parametrize(
    "value", ["../x", "/abs", str(uuid.uuid4()), ID.upper(), "a/b", "\x00"]
)
def test_unsafe_ids_refused_before_filesystem(tmp_path: Path, value: str) -> None:
    store = TrialStore(tmp_path)
    before = tree(tmp_path)
    with pytest.raises(UnsafePathError):
        store.put_artifact(
            value, b"x", kind=ArtifactKind.OTHER, media_type="text/plain"
        )
    with pytest.raises(UnsafePathError):
        store.read_artifact(value, "a" * 64)
    with pytest.raises(UnsafePathError):
        store.verify_trial(value)
    with pytest.raises(UnsafePathError):
        store.load_history(value)
    assert tree(tmp_path) == before


@pytest.mark.parametrize(
    "digest", ["../x", "/abs", "a/b", "\x00", "A" * 64, "a" * 63, "g" * 64]
)
def test_unsafe_digests(tmp_path: Path, digest: str) -> None:
    store = TrialStore(tmp_path)
    with pytest.raises(UnsafePathError):
        store.read_artifact(ID, digest)
    assert list(tmp_path.iterdir()) == []


def test_root_and_initial_creation_requirements(tmp_path: Path) -> None:
    with pytest.raises(UnsafePathError):
        TrialStore("relative")
    with pytest.raises(UnsafePathError):
        TrialStore(tmp_path / "missing")
    link = tmp_path / "link"
    link.symlink_to(tmp_path, target_is_directory=True)
    with pytest.raises(UnsafePathError):
        TrialStore(link)
    with pytest.raises(UnsafePathError):
        TrialStore(str(link) + "/")
    store = TrialStore(tmp_path)
    assert not (tmp_path / "trials").exists()
    with pytest.raises(StorageError):
        put(store)
    with pytest.raises(TransitionError):
        store.create_trial(replace(creation(), sequence=1))
    assert not (tmp_path / "trials").exists()


@pytest.mark.parametrize(
    "component", ["trials", "trial", "snapshots", "artifacts", "snapshot", "artifact"]
)
def test_symlinks_refused_outside_unchanged(tmp_path: Path, component: str) -> None:
    root = tmp_path / "root"
    root.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    sentinel = outside / "sentinel"
    sentinel.write_bytes(b"outside must remain untouched")
    store = setup_store(root)
    trial = start(store)
    ref = trial.attempts[0].prompt
    assert ref is not None
    components = {
        "trials": root / "trials",
        "trial": trial_dir(root),
        "snapshots": trial_dir(root) / "snapshots",
        "artifacts": trial_dir(root) / "artifacts",
        "snapshot": snapshot(root, 0),
        "artifact": trial_dir(root) / "artifacts" / ref.sha256,
    }
    path = components[component]
    is_dir = path.is_dir()
    saved = path.with_name(path.name + ".saved")
    path.rename(saved)
    path.symlink_to(outside if is_dir else sentinel, target_is_directory=is_dir)
    outside_before = tree(outside)
    parent_before = set(tmp_path.iterdir())
    with pytest.raises(StorageError):
        store.append_snapshot(trial)
    with pytest.raises(StorageError):
        if component in ("artifacts", "artifact"):
            store.read_artifact(ID, ref.sha256)
        else:
            store.load_history(ID)
    with pytest.raises(StorageError):
        if component in ("artifacts", "artifact"):
            put(store)
        else:
            store.create_trial(creation())
    assert not store.verify_trial(ID).ok
    assert tree(outside) == outside_before
    assert set(tmp_path.iterdir()) == parent_before


def test_directory_substitution_between_operations(tmp_path: Path) -> None:
    root = tmp_path / "root"
    root.mkdir()
    store = setup_store(root)
    outside = tmp_path / "outside"
    outside.mkdir()
    put(store)
    artifacts = trial_dir(root) / "artifacts"
    artifacts.rename(trial_dir(root) / "old-artifacts")
    artifacts.symlink_to(outside, target_is_directory=True)
    before = tree(outside)
    with pytest.raises(StorageError):
        put(store, b"new data")
    assert tree(outside) == before


@pytest.mark.parametrize("object_kind", ["fifo", "directory"])
def test_snapshot_nonregular_never_blocks(tmp_path: Path, object_kind: str) -> None:
    store = setup_store(tmp_path)
    path = snapshot(tmp_path, 0)
    path.unlink()
    if object_kind == "fifo":
        os.mkfifo(path)
    else:
        path.mkdir()
    with pytest.raises(StorageError):
        store.load_snapshot(ID, 0)
    with pytest.raises(StorageError):
        store.create_trial(creation())
    assert not store.verify_trial(ID).ok


@pytest.mark.parametrize(
    "field",
    [
        "max_artifact_bytes",
        "max_snapshot_bytes",
        "max_trial_bytes",
        "max_artifacts_per_trial",
        "max_snapshots_per_trial",
    ],
)
@pytest.mark.parametrize("value", [True, -1, 1.5])
def test_limits_invalid(field: str, value: object) -> None:
    with pytest.raises(RecordError):
        replace(StorageLimits(), **{field: cast(int, value)})


@pytest.mark.parametrize(
    "field", ["max_artifacts_per_trial", "max_snapshots_per_trial"]
)
def test_zero_count_limit_invalid(field: str) -> None:
    with pytest.raises(RecordError):
        replace(StorageLimits(), **{field: 0})


@pytest.mark.parametrize("data", [bytearray(b"x"), memoryview(b"x"), "x"])
def test_artifact_exact_bytes_only(tmp_path: Path, data: object) -> None:
    store = TrialStore(tmp_path)
    with pytest.raises(RecordError):
        put(store, cast(bytes, data))
    assert list(tmp_path.iterdir()) == []


def test_artifact_and_snapshot_byte_boundaries(tmp_path: Path) -> None:
    size = len(dump_trial(creation()))
    store = setup_store(
        tmp_path, StorageLimits(max_artifact_bytes=3, max_snapshot_bytes=size)
    )
    ref = put(store, b"abc")
    assert store.read_artifact(ID, ref.sha256) == b"abc"
    with pytest.raises(StorageError, match="artifact byte"):
        put(store, b"abcd")
    empty = put(store, b"")
    assert empty.size_bytes == 0
    trial = start_attempt(creation(), at=AT, prompt=ref)
    with pytest.raises(StorageError, match="snapshot byte"):
        store.append_snapshot(trial)
    # Exactly one byte below the creation size is refused before any mkdir.
    other = tmp_path / "other"
    other.mkdir()
    with pytest.raises(StorageError):
        TrialStore(
            other, limits=StorageLimits(max_snapshot_bytes=size - 1)
        ).create_trial(creation())
    assert list(other.iterdir()) == []


@pytest.mark.parametrize("orphan", [False, True])
def test_aggregate_counts_unreferenced_and_orphan_exact_boundary(
    tmp_path: Path, orphan: bool
) -> None:
    initial_size = len(dump_trial(creation()))
    store = setup_store(tmp_path, StorageLimits(max_trial_bytes=initial_size + 4))
    if orphan:
        path = trial_dir(tmp_path) / "artifacts" / ".tmp-planted"
        path.write_bytes(b"xyz")
    else:
        put(store, b"xyz", ArtifactKind.OTHER)
    ref = put(store, b"a", ArtifactKind.OTHER)
    before = tree(tmp_path)
    assert put(store, b"a", ArtifactKind.OTHER) == ref
    store.create_trial(creation())
    store.append_snapshot(creation())
    assert tree(tmp_path) == before
    with pytest.raises(StorageError, match="aggregate"):
        put(store, b"b", ArtifactKind.OTHER)
    assert tree(tmp_path) == before
    assert store.verify_trial(ID).ok
    if orphan:
        assert any(f.code == "orphan_temp" for f in store.verify_trial(ID).findings)


def test_aggregate_snapshot_exact_boundary(tmp_path: Path) -> None:
    store = setup_store(tmp_path)
    trial = start(store)
    used = sum(p.stat().st_size for p in trial_dir(tmp_path).rglob("*") if p.is_file())
    exact = TrialStore(
        tmp_path, limits=StorageLimits(max_trial_bytes=used + len(dump_trial(trial)))
    )
    exact.append_snapshot(trial)
    before = tree(tmp_path)
    exact.append_snapshot(trial)
    assert tree(tmp_path) == before
    with pytest.raises(StorageError):
        put(exact, b"x")


def test_count_limits_and_idempotency(tmp_path: Path) -> None:
    store = setup_store(
        tmp_path, StorageLimits(max_artifacts_per_trial=1, max_snapshots_per_trial=2)
    )
    trial = start(store)
    store.append_snapshot(trial)
    before = tree(tmp_path)
    put(store)
    store.append_snapshot(trial)
    assert tree(tmp_path) == before
    with pytest.raises(StorageError, match="count"):
        put(store, b"new")
    recovered = recover_interrupted(trial, at=AT, reason=REASON)
    with pytest.raises(StorageError, match="count"):
        store.append_snapshot(recovered)
    assert tree(tmp_path) == before


@pytest.mark.parametrize(
    "corruption",
    [
        "gap",
        "truncated",
        "noncanonical",
        "identity",
        "sequence",
        "history",
        "rewritten_evidence",
        "filename",
        "missing_artifacts",
        "empty",
    ],
)
def test_verify_corruption_readonly_and_recovery_refused(
    tmp_path: Path, corruption: str
) -> None:
    store = setup_store(tmp_path)
    trial = start(store)
    store.append_snapshot(trial)
    if corruption == "gap":
        snapshot(tmp_path, 1).rename(snapshot(tmp_path, 2))
    elif corruption == "truncated":
        snapshot(tmp_path, 1).write_bytes(b'{"trial_id":')
    elif corruption == "noncanonical":
        snapshot(tmp_path, 1).write_bytes(dump_trial(trial).rstrip())
    elif corruption == "identity":
        snapshot(tmp_path, 1).write_bytes(
            dump_trial(replace(trial, trial_id=str(uuid.uuid7())))
        )
    elif corruption == "sequence":
        snapshot(tmp_path, 1).write_bytes(dump_trial(replace(trial, sequence=2)))
    elif corruption == "history":
        snapshot(tmp_path, 1).write_bytes(
            dump_trial(replace(trial, run_group_id="rewritten"))
        )
    elif corruption == "filename":
        snapshot(tmp_path, 1).rename(snapshot(tmp_path, 1).with_name("wrong.json"))
    elif corruption == "rewritten_evidence":
        response = record_response(
            trial,
            at=AT,
            raw_response=put(store, b"response", ArtifactKind.RAW_RESPONSE),
        )
        rewritten = replace(
            response,
            attempts=(
                replace(response.attempts[0], prompt=put(store, b"changed prompt")),
            ),
        )
        snapshot(tmp_path, 2).write_bytes(dump_trial(rewritten))
    elif corruption == "missing_artifacts":
        (trial_dir(tmp_path) / "artifacts").rename(trial_dir(tmp_path) / "saved")
    else:
        snapshot(tmp_path, 0).unlink()
        snapshot(tmp_path, 1).unlink()
    before = tree(tmp_path)
    assert not store.verify_trial(ID).ok
    assert tree(tmp_path) == before
    with pytest.raises(IntegrityError):
        store.recover_trial(ID, at=AT, reason=REASON)
    assert tree(tmp_path) == before
    with pytest.raises(StorageError):
        store.load_history(ID)


def test_verify_healthy_readonly_and_missing_trial(tmp_path: Path) -> None:
    store = TrialStore(tmp_path)
    before = tree(tmp_path)
    assert not store.verify_trial(ID).ok
    assert tree(tmp_path) == before
    store.create_trial(creation())
    before = tree(tmp_path)
    report = store.verify_trial(ID)
    assert report.ok
    assert report.latest_status is TrialStatus.IN_PROGRESS
    assert report.latest_outcome is TrialOutcome.IN_PROGRESS
    assert any(f.severity is Severity.INFO for f in report.findings)
    assert all(not Path(f.path).is_absolute() for f in report.findings)
    assert tree(tmp_path) == before


def test_interrupted_publication_only_own_temp_cleaned(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = setup_store(tmp_path)
    trial = start(store)
    planted = trial_dir(tmp_path) / "snapshots" / ".tmp-planted"
    planted.write_bytes(b"orphan evidence")
    before = tree(tmp_path)

    def fail_link(*args: object, **kwargs: object) -> None:
        assert any(
            p.name.startswith(".tmp-") and p != planted
            for p in planted.parent.iterdir()
        )
        raise OSError("simulated interruption")

    monkeypatch.setattr(os, "link", fail_link)
    with pytest.raises(StorageError):
        store.append_snapshot(trial)
    assert not snapshot(tmp_path, 1).exists()
    after = tree(tmp_path)
    directory_key = f"trials/{ID}/snapshots"
    # Creating/removing our temp legitimately changes its directory's mtime.
    assert after[directory_key][::2] == before[directory_key][::2]
    del after[directory_key]
    del before[directory_key]
    assert after == before
    report = store.verify_trial(ID)
    assert report.ok
    assert any(f.code == "orphan_temp" for f in report.findings)


@pytest.mark.parametrize("stage", ["before", "active", "correction"])
def test_recovery_explicit_preserves_history_and_warnings(
    tmp_path: Path, stage: str
) -> None:
    store = setup_store(tmp_path)
    trial = creation()
    if stage != "before":
        trial = start(store)
        store.append_snapshot(trial)
    if stage == "correction":
        trial = record_response(
            trial, at=AT, raw_response=put(store, b"no code", ArtifactKind.RAW_RESPONSE)
        )
        store.append_snapshot(trial)
        trial = record_no_code(trial, at=AT, reason=REASON)
        store.append_snapshot(trial)
    evidence = put(store, b"partial interruption evidence", ArtifactKind.OTHER)
    orphan = trial_dir(tmp_path) / "artifacts" / ".tmp-orphan"
    orphan.write_bytes(b"retained")
    old_bytes = {
        p: p.read_bytes() for p in (trial_dir(tmp_path) / "snapshots").iterdir()
    }
    recovered = store.recover_trial(
        ID, at=AT, reason=replace(REASON, evidence_sha256=evidence.sha256)
    )
    assert recovered.status is TrialStatus.ABORTED
    assert derive_outcome(recovered) is (
        TrialOutcome.ABORTED_BEFORE_ATTEMPT
        if stage == "before"
        else TrialOutcome.INCOMPLETE_EVALUATION
    )
    assert eventual_success(recovered) is None
    if stage == "active":
        assert recovered.attempts[-1].status is AttemptStatus.INCOMPLETE
    if stage == "correction":
        assert recovered.attempts == trial.attempts
    assert orphan.read_bytes() == b"retained"
    assert all(p.read_bytes() == data for p, data in old_bytes.items())
    before = tree(tmp_path)
    with pytest.raises(TransitionError):
        store.recover_trial(ID, at=AT, reason=REASON)
    store.append_snapshot(recovered)
    assert tree(tmp_path) == before


def test_recovery_missing_reason_evidence_refused(tmp_path: Path) -> None:
    store = setup_store(tmp_path)
    before = tree(tmp_path)
    with pytest.raises(IntegrityError):
        store.recover_trial(ID, at=AT, reason=replace(REASON, evidence_sha256="c" * 64))
    assert tree(tmp_path) == before


@pytest.mark.parametrize("umask", [0, 0o777])
def test_file_directory_modes_regardless_of_umask(tmp_path: Path, umask: int) -> None:
    previous = os.umask(umask)
    try:
        store = setup_store(tmp_path)
        put(store)
    finally:
        os.umask(previous)
    for path in (tmp_path / "trials").rglob("*"):
        assert stat.S_IMODE(path.stat().st_mode) == (0o700 if path.is_dir() else 0o600)
    assert stat.S_IMODE((tmp_path / "trials").stat().st_mode) == 0o700


def test_verify_limit_violations_and_enumeration_bound(tmp_path: Path) -> None:
    store = setup_store(tmp_path)
    put(store, b"abc")
    put(store, b"def")
    limited = TrialStore(
        tmp_path,
        limits=StorageLimits(
            max_artifact_bytes=2, max_trial_bytes=1, max_artifacts_per_trial=1
        ),
    )
    codes = {f.code for f in limited.verify_trial(ID).findings}
    assert {"file_limit", "count_limit", "trial_limit", "read_budget"} <= codes
    artifacts = trial_dir(tmp_path) / "artifacts"
    for i in range(70):
        (artifacts / f".tmp-{i}").write_bytes(b"")
    bounded = TrialStore(
        tmp_path,
        limits=StorageLimits(max_artifacts_per_trial=1, max_snapshots_per_trial=1),
    )
    before = tree(tmp_path)
    assert not bounded.verify_trial(ID).ok
    assert tree(tmp_path) == before


def test_append_gap_and_snapshot_sequence_validation(tmp_path: Path) -> None:
    store = setup_store(tmp_path)
    trial = start(store)
    with pytest.raises(TransitionError):
        store.append_snapshot(replace(trial, sequence=2))
    for sequence in (-1, True, 1000000):
        with pytest.raises(UnsafePathError):
            store.load_snapshot(ID, sequence)


def test_symlink_substitution_at_directory_open(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "root"
    root.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "sentinel").write_bytes(b"untouched")
    store = setup_store(root)
    real_open = os.open
    substituted = False

    def substitute(
        path: str, flags: int, mode: int = 0o777, *, dir_fd: int | None = None
    ) -> int:
        nonlocal substituted
        if path == "artifacts" and not substituted:
            substituted = True
            directory = trial_dir(root) / "artifacts"
            directory.rename(trial_dir(root) / "old-artifacts")
            directory.symlink_to(outside, target_is_directory=True)
        return real_open(path, flags, mode, dir_fd=dir_fd)

    before = tree(outside)
    monkeypatch.setattr(os, "open", substitute)
    with pytest.raises(StorageError):
        put(store)
    assert substituted
    assert tree(outside) == before


@pytest.mark.parametrize("artifact", [False, True])
@pytest.mark.parametrize("identical", [False, True])
def test_publication_collision_never_overwrites(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, artifact: bool, identical: bool
) -> None:
    store = setup_store(tmp_path)
    proposed = start(store)
    data = b"new artifact" if artifact else dump_trial(proposed)
    injected = data if identical else data + b"conflict"
    real_link = os.link

    def collide(
        src: str,
        dst: str,
        *,
        src_dir_fd: int,
        dst_dir_fd: int,
        follow_symlinks: bool,
    ) -> None:
        fd = os.open(
            dst, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600, dir_fd=dst_dir_fd
        )
        try:
            assert os.write(fd, injected) == len(injected)
        finally:
            os.close(fd)
        real_link(
            src,
            dst,
            src_dir_fd=src_dir_fd,
            dst_dir_fd=dst_dir_fd,
            follow_symlinks=follow_symlinks,
        )

    monkeypatch.setattr(os, "link", collide)
    if identical:
        if artifact:
            put(store, data)
        else:
            store.append_snapshot(proposed)
    else:
        with pytest.raises(IntegrityError if artifact else ArtifactExistsError):
            if artifact:
                put(store, data)
            else:
                store.append_snapshot(proposed)
    if artifact:
        files = [
            p
            for p in (trial_dir(tmp_path) / "artifacts").iterdir()
            if p.read_bytes() == injected
        ]
        assert len(files) == 1
    else:
        assert snapshot(tmp_path, 1).read_bytes() == injected
    assert not list(trial_dir(tmp_path).rglob(".tmp-*"))


def test_temp_name_collision_does_not_remove_other_temp(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = setup_store(tmp_path)
    trial = start(store)
    planted = trial_dir(tmp_path) / "snapshots" / (".tmp-" + "a" * 32)
    planted.write_bytes(b"existing orphan")
    before = tree(tmp_path)
    monkeypatch.setattr(
        "model_benchmarks.storage.secrets.token_hex", lambda size: "a" * 32
    )
    with pytest.raises(StorageError):
        store.append_snapshot(trial)
    assert tree(tmp_path) == before


def test_no_writes_outside_root_and_no_preexisting_chmod(tmp_path: Path) -> None:
    root = tmp_path / "root"
    root.mkdir()
    sentinel = tmp_path / "sentinel"
    sentinel.write_bytes(b"untouched sibling")
    before = sentinel.stat()
    listing = set(tmp_path.iterdir())
    store = setup_store(root)
    directory = trial_dir(root) / "artifacts"
    directory.chmod(0o750)
    put(store)
    store.create_trial(creation())
    assert stat.S_IMODE(directory.stat().st_mode) == 0o750
    assert set(tmp_path.iterdir()) == listing
    assert sentinel.read_bytes() == b"untouched sibling"
    assert sentinel.stat().st_mtime_ns == before.st_mtime_ns
    assert sentinel.stat().st_ino == before.st_ino


def test_verify_snapshot_count_and_size_limits(tmp_path: Path) -> None:
    store = setup_store(tmp_path)
    trial = start(store)
    store.append_snapshot(trial)
    limited = TrialStore(
        tmp_path,
        limits=StorageLimits(
            max_snapshots_per_trial=1,
            max_snapshot_bytes=len(dump_trial(creation())),
        ),
    )
    before = tree(tmp_path)
    report = limited.verify_trial(ID)
    assert {"count_limit", "file_limit", "snapshot"} <= {
        f.code for f in report.findings
    }
    assert report.latest_status is None
    assert tree(tmp_path) == before


def test_existing_incomplete_trial_not_reinitialized(tmp_path: Path) -> None:
    directory = trial_dir(tmp_path)
    directory.mkdir(parents=True)
    before = tree(tmp_path)
    store = TrialStore(tmp_path)
    with pytest.raises(ArtifactExistsError):
        store.create_trial(creation())
    assert tree(tmp_path) == before
    assert not store.verify_trial(ID).ok


@pytest.mark.parametrize("directory", ["", "snapshots", "artifacts"])
@pytest.mark.parametrize("kind", ["regular", "symlink", "directory", "fifo", "temp"])
def test_untrusted_names_redacted_without_changing_inspection(
    tmp_path: Path, directory: str, kind: str
) -> None:
    setup_store(tmp_path)
    name = ".tmp-private-name" if kind == "temp" else "private-name"
    path = trial_dir(tmp_path) / directory / name
    if kind == "symlink":
        path.symlink_to(tmp_path / "absent")
    elif kind == "directory":
        path.mkdir()
    elif kind == "fifo":
        os.mkfifo(path)
    else:
        path.write_bytes(b"count these bytes")
    # Existing accounting includes regular files in managed dirs, not trial-root
    # extras, symlinks, directories or special files. Redaction changes none of it.
    limited = TrialStore(
        tmp_path, limits=StorageLimits(max_trial_bytes=len(dump_trial(creation())))
    )
    before = tree(tmp_path)
    report = limited.verify_trial(ID)
    assert tree(tmp_path) == before
    assert name not in repr(report)
    expected_path = (directory + "/" if directory else "") + "<unexpected entry 1>"
    finding = next(f for f in report.findings if f.path == expected_path)
    if not directory:
        assert finding.code == "unexpected_entry"
        assert finding.severity is Severity.ERROR
    elif kind in ("symlink", "directory", "fifo"):
        assert finding.code == "unsafe_object"
        assert finding.severity is Severity.ERROR
    elif kind == "temp":
        assert finding.code == "orphan_temp"
        assert finding.severity is Severity.WARNING
    else:
        assert finding.code == "filename"
        assert finding.severity is Severity.ERROR
    assert any(f.code == "trial_limit" for f in report.findings) is (
        bool(directory) and kind in ("regular", "temp")
    )


@pytest.mark.parametrize("directory", ["", "snapshots", "artifacts"])
def test_redacted_ordinals_are_sorted_distinct_and_repeatable(
    tmp_path: Path, directory: str
) -> None:
    store = setup_store(tmp_path)
    base = trial_dir(tmp_path) / directory
    # Create in reverse order, and use different types to prove sorted mapping.
    (base / "z-private").mkdir()
    (base / "a-private").write_bytes(b"private contents")
    before = tree(tmp_path)
    first = store.verify_trial(ID)
    assert first == store.verify_trial(ID)
    assert tree(tmp_path) == before
    prefix = directory + "/" if directory else ""
    found = [f for f in first.findings if f.path.startswith(prefix + "<unexpected")]
    assert [f.path for f in found] == [
        prefix + "<unexpected entry 1>",
        prefix + "<unexpected entry 2>",
    ]
    assert [f.code for f in found] == (
        ["filename", "unsafe_object"]
        if directory
        else ["unexpected_entry", "unexpected_entry"]
    )
    assert "private" not in repr(first)


def test_exact_harness_names_remain_visible(tmp_path: Path) -> None:
    store = setup_store(tmp_path)
    ref = put(store)
    temporary = ".tmp-" + "a" * 32
    for directory in ("snapshots", "artifacts"):
        (trial_dir(tmp_path) / directory / temporary).write_bytes(b"orphan")
    snapshot(tmp_path, 999999).write_bytes(b"{")
    before = tree(tmp_path)
    report = store.verify_trial(ID)
    assert tree(tmp_path) == before
    paths = {f.path for f in report.findings}
    assert {
        "snapshots/999999.json",
        "artifacts/" + ref.sha256,
        "snapshots/" + temporary,
        "artifacts/" + temporary,
    } <= paths


@pytest.mark.parametrize("directory", ["", "snapshots", "artifacts"])
def test_storage_exceptions_do_not_echo_untrusted_entries(
    tmp_path: Path, directory: str
) -> None:
    store = setup_store(tmp_path)
    name = "private-unvalidated-entry"
    (trial_dir(tmp_path) / directory / name).write_bytes(b"private contents")
    before = tree(tmp_path)
    operations = (
        lambda: store.load_history(ID),
        lambda: store.recover_trial(ID, at=AT, reason=REASON),
        lambda: store.append_snapshot(creation()),
        lambda: put(store),
        lambda: store.create_trial(creation()),
        lambda: store.load_snapshot(ID, 1),
        lambda: store.read_artifact(ID, "a" * 64),
    )
    for operation in operations:
        with pytest.raises(StorageError) as caught:
            operation()
        assert name not in str(caught.value)
        assert name not in "".join(traceback.format_exception(caught.value))
    assert tree(tmp_path) == before


@pytest.mark.parametrize("stage", ["scandir", "stat"])
def test_enumeration_oserror_does_not_echo_entry_name(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, stage: str
) -> None:
    store = setup_store(tmp_path)
    (trial_dir(tmp_path) / "private-unvalidated-entry").write_bytes(b"inert")
    before = tree(tmp_path)
    real_scandir = os.scandir

    class BrokenEntry:
        name = "private-unvalidated-entry"

        def stat(self, *, follow_symlinks: bool) -> os.stat_result:
            raise FileNotFoundError(2, "missing entry", self.name)

    class BrokenScan:
        def __enter__(self) -> Iterator[BrokenEntry]:
            if stage == "scandir":
                raise FileNotFoundError(2, "missing entry", BrokenEntry.name)
            return iter([BrokenEntry()])

        def __exit__(self, *args: object) -> None:
            pass

    monkeypatch.setattr(os, "scandir", lambda fd: BrokenScan())
    for operation in (
        lambda: store.load_history(ID),
        lambda: store.recover_trial(ID, at=AT, reason=REASON),
    ):
        with pytest.raises(StorageError) as caught:
            operation()
        assert "private-unvalidated-entry" not in "".join(
            traceback.format_exception(caught.value)
        )
    monkeypatch.setattr(os, "scandir", real_scandir)
    assert tree(tmp_path) == before


def terminal_trial(store: TrialStore, status: TrialStatus) -> Trial:
    """Publish only synthetic evidence, always before its terminal snapshot."""
    if status is TrialStatus.ABORTED:
        return store.recover_trial(ID, at=AT, reason=REASON)
    current = creation()
    for _ in range(3 if status is TrialStatus.FAILED else 1):
        current = start_attempt(
            current,
            at=AT,
            prompt=put(store),
            correction_feedback=put(
                store, b"feedback", ArtifactKind.CORRECTION_FEEDBACK
            )
            if current.attempts
            else None,
        )
        store.append_snapshot(current)
        current = record_response(
            current,
            at=AT,
            raw_response=put(store, b"response", ArtifactKind.RAW_RESPONSE),
        )
        store.append_snapshot(current)
        if status is TrialStatus.FAILED:
            current = record_no_code(current, at=AT, reason=REASON)
        else:
            current = record_candidate(
                current,
                at=AT,
                candidate_code=put(store, b"inert text", ArtifactKind.CANDIDATE_CODE),
            )
            store.append_snapshot(current)
            current = record_verification(
                current,
                at=AT,
                verification=VerificationResult(
                    suite_id="suite",
                    suite_revision=1,
                    scoring_revision=1,
                    total=1,
                    passed=1,
                    failed=0,
                    unexecuted=0,
                    outcome=AcceptanceOutcome.PASS,
                    evidence=put(store, b"evidence", ArtifactKind.TEST_EVIDENCE),
                ),
            )
        store.append_snapshot(current)
    assert current.status is status
    return current


@pytest.mark.parametrize(
    "status", [TrialStatus.PASSED, TrialStatus.FAILED, TrialStatus.ABORTED]
)
@pytest.mark.parametrize("at_capacity", [False, True])
def test_terminal_artifact_policy(
    tmp_path: Path, status: TrialStatus, at_capacity: bool
) -> None:
    store = setup_store(tmp_path)
    ref = put(store, b"existing")  # Open trials still accept distinct artifacts.
    terminal = terminal_trial(store, status)
    if at_capacity:
        base = trial_dir(tmp_path)
        store = TrialStore(
            tmp_path,
            limits=StorageLimits(
                max_trial_bytes=sum(
                    p.stat().st_size for p in base.rglob("*") if p.is_file()
                ),
                max_artifacts_per_trial=len(list((base / "artifacts").iterdir())),
                max_snapshots_per_trial=terminal.sequence + 1,
            ),
        )
    before = tree(tmp_path)
    with pytest.raises(TransitionError):
        put(store, b"new distinct content")
    assert tree(tmp_path) == before
    assert put(store, b"existing") == ref
    assert (
        store.read_artifact(ID, ref.sha256, expected_size=ref.size_bytes) == b"existing"
    )
    assert store.verify_trial(ID).ok
    store.append_snapshot(terminal)
    store.create_trial(creation())  # Creation retry remains legal on closed trials.
    with pytest.raises(TransitionError):
        store.append_snapshot(replace(terminal, sequence=terminal.sequence + 1))
    with pytest.raises(TransitionError):
        store.recover_trial(ID, at=AT, reason=REASON)
    assert tree(tmp_path) == before
    path = trial_dir(tmp_path) / "artifacts" / ref.sha256
    path.write_bytes(b"tampered")  # Same length: exercise the reuse hash check.
    before = tree(tmp_path)
    with pytest.raises(IntegrityError, match="hash"):
        put(store, b"existing")
    assert tree(tmp_path) == before


@pytest.mark.parametrize("corruption", ["truncated", "gap"])
@pytest.mark.parametrize("reuse", [False, True])
def test_artifact_publication_requires_valid_full_history(
    tmp_path: Path, corruption: str, reuse: bool
) -> None:
    store = setup_store(tmp_path)
    put(store, b"existing")
    store.append_snapshot(start(store))
    if corruption == "gap":
        snapshot(tmp_path, 1).rename(snapshot(tmp_path, 2))
    else:
        snapshot(tmp_path, 1).write_bytes(b"{")
    before = tree(tmp_path)
    with pytest.raises(IntegrityError):
        put(store, b"existing" if reuse else b"new distinct content")
    assert tree(tmp_path) == before
