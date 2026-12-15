# Persistent trial evidence

`model_benchmarks.storage.TrialStore` preserves benchmark records and their inert
evidence for later inspection, reproducibility and explicit interruption recovery.
Structural integrity is **not proof that model execution or verification occurred**.
This documents the current implementation in `storage.py` and `trial.py`.

## Organization and identity

The caller supplies an existing, absolute, real directory. Constructing a store
does not create it or its children; the first creation write creates `trials/`.

```text
<root>/
└── trials/
    └── <uuid7>/
        ├── snapshots/
        │   ├── 000000.json
        │   ├── 000001.json
        │   └── .tmp-<32 random hex>    # possible orphan, not a snapshot
        └── artifacts/
            ├── <64 lowercase hex sha256>
            └── .tmp-<32 random hex>    # possible orphan, not an artifact
```

Trial identifiers must be canonical lowercase RFC-variant UUIDv7 strings.
Snapshot names contain exactly six decimal digits, starting at `000000.json`;
sequences must be contiguous and fit 0–999999. Artifact names are SHA-256 digests
of the exact stored bytes, with no extension. Bytes are never imported or
executed. Names identify records/digests only; neither filenames nor media types
establish semantic content, trust or execution.

Keep this documentation version-controlled under `docs/storage/`. Experimental
data may use an explicitly configured, Git-ignored `results/` root; that directory
is not created implicitly by the API or used by the examples/tests below. Do not
put a README inside `results/`.

## Records, evidence and retries

`create_trial` requires an empty, IN_PROGRESS sequence-zero trial. New snapshots
must advance by exactly one, satisfy `validate_successor`, and preserve immutable
identity and prior evidence. Terminal trials have no successor snapshots.
`append_snapshot` loads and validates the **full history**, not just its tail;
the work therefore grows with historical size.

`put_artifact` also loads the **full validated history** on every call, including
reuse: contiguous sequences, identity, canonical bytes and `validate_history`
must all pass. Corrupt history raises `IntegrityError`, never authorizes a write.
This adds linear historical work per call, bounded by the configured limits.

Once the validated latest snapshot is terminal (`PASSED`, `FAILED` or `ABORTED`),
`put_artifact` refuses distinct new content with `TransitionError` **before any
write**, leaving files and directory mtimes unchanged. Verified reuse of an
existing blob remains available, including at capacity, without rewriting it or
changing its inode/mtime. Reuse still checks its content hash and size; tampering
raises `IntegrityError` without repair. `read_artifact`, read-only `verify_trial`
and identical snapshot/creation retries remain available. New successors and
recovery remain prohibited. Store **all evidence before publishing the terminal
snapshot**: append checks every reference in the proposed trial, including
evidence retained from prior attempts.

Snapshot files must contain the exact canonical pretty `dump_trial(trial)` bytes,
including its trailing newline. Loading checks strict JSON, record validity,
directory/filename identity and exact reserialization. Decimal strings such as
`"1.50"` are preserved, not normalized to `"1.5"`. `load_history` additionally
checks contiguous sequences and historical transitions; it does not itself
hash-check every referenced artifact—use `verify_trial` for that inspection.

- An identical artifact or existing-sequence snapshot retry is a no-op: no
  rewrite, and the stored file's inode and mtime remain unchanged. Artifact reuse
  reads and hash/size-checks the existing blob. Snapshot retry validates the
  stored history and compares exact bytes; it does not freshly check all blob
  references. These operations may still refuse corrupted layouts or exceeded
  current limits.
- Different bytes for an existing snapshot sequence raise `ArtifactExistsError`;
  an artifact content/hash/size mismatch raises `IntegrityError`. Nothing is
  overwritten. Malformed stored records can instead cause an integrity refusal
  before conflict comparison.
- Retrying sequence `n` is different from inventing sequence `n+1` with only its
  sequence changed. The latter is a prohibited sequence-only successor and
  raises `TransitionError`, even though retrying the original `n` is legal.
- Existing incomplete trial directories are refused permanently by the current
  API, not initialized again. After interrupted creation, retain the directory
  and use a new trial ID; there is no valid history to recover.

### Checked references

Before a **new** creation/append publication, all proposed trial-local references
must resolve. `verify_trial` checks these references in **every readable stored
snapshot**, including older snapshots:

| Location | Check |
| --- | --- |
| `attempts[*].prompt` | ArtifactRef hash and size |
| `attempts[*].raw_response` | ArtifactRef hash and size |
| `attempts[*].candidate_code` | ArtifactRef hash and size |
| `attempts[*].correction_feedback` | ArtifactRef hash and size |
| `attempts[*].verification.evidence` | ArtifactRef hash and size |
| `attempts[*].verification.blocking_defects[*].evidence_sha256` | Existence and hash |
| `attempts[*].verification.policy_violations[*].evidence_sha256` | Existence and hash |
| `attempts[*].runtime_model.evidence_sha256` | Existence and hash |
| `attempts[*].failure.evidence_sha256` | Existence and hash |
| `model.runtime_model.evidence_sha256` | Existence and hash |
| `abort_reason.evidence_sha256` | Existence and hash |

Absent optional references require nothing. `benchmark.acceptance.hidden_assets_sha256`
and `benchmark.benchmark_fingerprint` identify external benchmark material, not
trial-local artifacts, so storage does not resolve them. ArtifactRef `kind` and
`media_type` are record metadata, not stored alongside blobs and not independently
verifiable on disk; record constructors still enforce their schema rules.

Prompt preparation at CREATED is legal. `raw_response` requires RESPONSE_RECORDED
in the attempt history; `candidate_code` requires AWAITING_VERIFICATION. Preserve
partial response bytes before RESPONSE_RECORDED in a separate artifact referenced
by an INCOMPLETE/HARNESS_ERROR attempt's `failure.evidence_sha256`, not `raw_response`.

## Filesystem safety and publication

The root and its ancestors are **trusted**. The final root component is checked
with lstat and opened without following symlinks. Managed paths walk directory
file descriptors using `O_DIRECTORY | O_NOFOLLOW`; file opens use `O_NOFOLLOW |
O_NONBLOCK`, followed by regular-file and size checks. Symlinks, directories in
place of files, FIFOs and other special files are refused, not followed or waited
on. New directories are 0700 and new files 0600 independent of umask. Existing
objects are never chmodded.

Three distinct guarantees apply:

1. **Atomic visibility:** exclusively create a random temp in the destination
   directory, write all bytes, fsync and close it, then `os.link` create-new to
   the final name. Never rename, replace or overwrite a final entry.
2. **Interruption resistance:** interruption of file publication cannot expose a
   partially written final file; it can leave an orphan `.tmp-*` file, including
   alongside an already complete final file. Normal exception handling removes
   only that operation's own temp. Across multiple operations, complete
   unreferenced artifacts or incomplete creation directories can also remain;
   "only orphan temps" is not a guarantee about the whole trial lifecycle.
3. **Durability:** file fsync and best-effort directory fsync provide only the
   guarantees of macOS fsync. `F_FULLFSYNC` is not used. There is no power-loss
   persistence guarantee beyond those primitives.

Supported operation is one trusted writer on local APFS. There is no locking or
support for concurrent writers, network filesystems, or hostile privileged/
concurrent modification. These controls are not a candidate-execution sandbox.

## Limits and accounting

`StorageLimits` is a frozen dataclass; fields require exact integers, not bools.

| Field | Default | Allowed minimum |
| --- | ---: | ---: |
| `max_artifact_bytes` | 16 MiB | 0 |
| `max_snapshot_bytes` | `jsonio.MAX_INPUT_BYTES` (16 MiB) | 0 |
| `max_trial_bytes` | 256 MiB | 0 |
| `max_artifacts_per_trial` | 128 | 1 |
| `max_snapshots_per_trial` | 256 | 1 |

Aggregate usage sums every regular file in `snapshots/` and `artifacts/`, including
unreferenced artifacts, orphan temps and unexpected regular filenames. Temp files
are excluded from committed counts; unexpected filenames are integrity errors.
Equality is allowed. Identical retries consume no additional capacity and succeed
at a limit, provided the existing layout passes that operation's checks. New
capacity overruns raise `StorageError`; existing violations produce integrity
errors. Limits are checked before writing a new temp/publication. JSON's own
serialization/loading bounds still apply even if the snapshot limit is increased.

Enumeration is capped at `max_artifacts_per_trial + max_snapshots_per_trial + 64`
entries **per scanned directory**. Excess produces an error, not a complete
inspection claim. Files are fstat-checked before reads; at most the applicable
limit + 1 bytes are read, with actual length required to equal the original
fstat size. Oversized files are not read. Inspection additionally budgets unique
snapshot/artifact content reads against `max_trial_bytes`; temps are counted by
size but not read. Orphans cannot evade aggregate accounting.

## Read-only inspection and investigation

`verify_trial(id)` returns frozen `IntegrityReport(trial_id, findings,
latest_status, latest_outcome)`. `findings` is a tuple of frozen
`IntegrityFinding(code, severity, path, message)` values. Paths are relative to
the trial directory; messages contain no artifact contents or model settings.
`ok` means no ERROR findings, not authenticity or execution proof. Latest fields
may be `None` when a complete valid history cannot be determined or the aggregate
limit is exceeded. Invalid trial identifiers raise `UnsafePathError` before
inspection rather than returning a report.

Unexpected filesystem names are untrusted and may themselves contain secrets.
Diagnostics show only exact six-ASCII-digit snapshot names (`000001.json`),
lowercase 64-hex artifact names, and exact harness temporary names (`.tmp-` plus
32 lowercase hex characters). All other names, including malformed `.tmp-*`,
become `<unexpected entry N>`, with the trusted `snapshots/` or `artifacts/`
prefix where applicable (no prefix for trial-root extras). `N` is the 1-based
ordinal among untrusted entries in that directory, in sorted-name order, not a
hash or encoding of the name. Managed trial-root directories are excluded from
those ordinals. Placeholders distinguish entries and repeat for an unchanged
directory state; ordinals may shift when entries change. Redaction changes no
classification, severity, accounting or filesystem operation: a regular malformed
`.tmp-*` remains an `orphan_temp` WARNING, while unsafe objects remain ERRORs.

Investigate placeholders only locally, with the writer stopped. For example,
`ls -la <root>/trials/<id>/snapshots` lists the underlying names for local
comparison with sorted ordinals. Do not paste untrusted names into shared reports
or logs; retain the placeholder in shared diagnostics. Do not follow suspicious
links or open special files to investigate them.

Inspection uses read-only opens, stats, enumeration and reads; it never creates,
writes, chmods, renames, deletes or recovers anything. Reads can affect filesystem
access timestamps. Multiple findings can describe one underlying problem.

**Procedure:** stop the writer, retain the tree unchanged, record the report and
the configured root/limits, and investigate from preserved evidence. Check
configuration and access permissions without changing evidence. Do not "repair"
history by editing/deleting/renaming evidence files or filling missing sequences.
Escalate integrity errors; rerun under a fresh trial ID when evidence is suspect.
Only after a clean inspection should an open trial be explicitly recovered.

| Finding code | Severity | Meaning and next action |
| --- | --- | --- |
| `unexpected_entry` | ERROR | Extra trial-root entry. Preserve it and investigate its origin. |
| `directory` | ERROR | Managed directory missing/unsafe/unreadable, or its enumeration exceeded the cap. Check root/configuration and retain the tree. |
| `unsafe_object` | ERROR | Nonregular entry, including symlink/FIFO/directory. Do not follow it; investigate out of band. |
| `filename` | ERROR | Regular file has an unexpected name. Preserve it; investigate the producing operation. |
| `file_limit` | ERROR | Committed file exceeds its configured byte limit. Check the intended limit; do not truncate evidence. |
| `count_limit` | ERROR | Committed artifact/snapshot count exceeded. Check configuration; never delete evidence to make room. |
| `trial_limit` | ERROR | Aggregate bytes exceeded. Account for all artifacts and temps; review limits without discarding files. |
| `sequence` | ERROR | Empty/missing/noncontiguous snapshot sequence. Preserve the gap; do not invent snapshots. |
| `read_budget` | ERROR | Inspection could not read a file within its aggregate budget. Inspection is incomplete; review the size accounting/limits. |
| `snapshot` | ERROR | Snapshot unreadable, malformed, noncanonical or identity-invalid. Preserve original bytes and investigate the writer. |
| `history` | ERROR | No valid creation/history or illegal transitions/rewritten evidence. Compare preserved records; rerun with a fresh ID. |
| `artifact` | ERROR | Artifact cannot be safely read or its hash is wrong. Preserve it; do not overwrite it with guessed contents. |
| `evidence` | ERROR | Referenced artifact absent, unverified or wrong recorded size. Check the reference/publication history; retain all files. |
| `layout` | ERROR | Trial/root unavailable/unsafe, or trial-root enumeration excessive. Check configured root, access and layout. |
| `orphan_temp` | WARNING | Regular `.tmp-*` file retained after interruption. Leave it untouched; it counts toward bytes. |
| `unreferenced` | WARNING | Blob not referenced by readable snapshots. Retain it; unreadable snapshots may hide references. |
| `in_progress` | INFO | Determinable latest trial is still open. Decide explicitly whether to recover; inspection does not close it. |

## Explicit recovery

`recover_trial(id, at=utc_time, reason=finding)` requires no ERROR findings;
WARNINGs do not block. It deletes nothing and appends through the normal checks.
Any `reason.evidence_sha256` must already resolve within the trial.

| Open-trial state | Recovery result |
| --- | --- |
| Before any attempt | ABORTED; outcome ABORTED_BEFORE_ATTEMPT |
| Active nonterminal attempt | Attempt gains INCOMPLETE; trial ABORTED; outcome INCOMPLETE_EVALUATION |
| Completed FAILED attempt awaiting correction | Completed attempt unchanged; trial ABORTED; outcome INCOMPLETE_EVALUATION |

These are not FAILED_AFTER_CORRECTIONS; `eventual_success` is `None`. Already
terminal trials are never reopened. Repeated recovery after successful recovery
raises `TransitionError`, while retrying publication of the identical recovered
snapshot via `append_snapshot` remains idempotent. Recovery can still fail on
capacity, invalid supplied records, set-once evidence conflicts or publication
errors; it is not automatic repair.

## Public API example

This runnable example uses only a temporary absolute root and synthetic metadata;
it makes no model/API call and executes no candidate code. The benchmark hashes
are illustrative external identities, not evidence of a real benchmark run.

```python
from datetime import UTC, datetime
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory

from model_benchmarks.schema import (
    AcceptanceReference,
    ArtifactKind,
    EvidenceStatus,
    Finding,
    ModelConfiguration,
    ObservedText,
)
from model_benchmarks.storage import TrialStore
from model_benchmarks.trial import (
    BenchmarkIdentity,
    EnvironmentInfo,
    create_trial,
    new_trial_id,
    start_attempt,
)

with TemporaryDirectory(prefix="benchmark-storage-demo-") as temporary:
    root = Path(temporary)  # Already exists and is absolute; never results/.
    store = TrialStore(root)
    trial = create_trial(
        trial_id=new_trial_id(),
        at=datetime.now(UTC),
        benchmark=BenchmarkIdentity(
            benchmark_id="b1.demo",
            revision=1,
            benchmark_fingerprint=sha256(b"demo benchmark").hexdigest(),
            acceptance=AcceptanceReference(
                suite_id="demo",
                suite_revision=1,
                scoring_revision=1,
                hidden_assets_sha256=sha256(b"external demo assets").hexdigest(),
            ),
        ),
        model=ModelConfiguration(
            provider="documentation",
            adapter="none",
            requested_model="not-called",
            parameters={},
            runtime_model=ObservedText(
                status=EvidenceStatus.UNAVAILABLE, reason="No model was called."
            ),
        ),
        environment=EnvironmentInfo(
            harness_version="0.1",
            python_version="3.14.7",
            platform="darwin",
            tools={},
        ),
    )
    store.create_trial(trial)  # Publishes 000000.json, no attempts.
    prompt = store.put_artifact(
        trial.trial_id,
        b"Synthetic prompt, not submitted.",
        kind=ArtifactKind.PROMPT,
        media_type="text/plain",
    )
    active = start_attempt(trial, at=datetime.now(UTC), prompt=prompt)
    store.append_snapshot(active)  # Publishes 000001.json.
    store.append_snapshot(active)  # Identical retry, no rewrite.
    assert store.load_snapshot(trial.trial_id, 1) == active
    assert store.load_history(trial.trial_id) == (trial, active)
    assert (
        store.read_artifact(
            trial.trial_id, prompt.sha256, expected_size=prompt.size_bytes
        )
        == b"Synthetic prompt, not submitted."
    )

    report = store.verify_trial(trial.trial_id)  # Read-only; includes INFO.
    assert report.ok
    recovered = store.recover_trial(
        trial.trial_id,
        at=datetime.now(UTC),
        reason=Finding(code="demo_stopped", description="Documentation demo stopped."),
    )
    assert store.load_history(trial.trial_id)[-1] == recovered
    # The TemporaryDirectory context owns/removes this disposable demo tree.
    # TrialStore itself performs no evidence cleanup or deletion.
```

For persistent use, substitute an explicitly configured **existing absolute**
root, retain the evidence and follow the investigation procedure above.

## Current limitations and deferred capabilities

- No garbage collection or orphan cleanup; nothing is automatically reclaimed.
- Creation-snapshot evidence, such as VERIFIED `model.runtime_model`, cannot be
  bootstrapped through this API: artifacts require snapshot `000000.json` first,
  but creation checks its evidence before publication. There is no bootstrap API;
  this is deferred to M2. Start with unavailable initial model provenance and
  attach per-attempt observations after their evidence is stored.
- No authenticity, signatures, hash chains, migrations, compression or database.
  A trusted writer could fabricate internally consistent records; external
  controller provenance and independent verification remain separate concerns.
