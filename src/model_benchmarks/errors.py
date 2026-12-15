"""Typed exceptions for the model-benchmarks harness.

``RecordError`` and its subclasses carry a dotted field path so callers can
report exactly which part of a record is invalid.  Credential-related errors
intentionally report only the path and the category of match; they never
include the offending key or value text.
"""


class HarnessError(Exception):
    """Base class for all harness-defined errors."""


class RecordError(HarnessError, ValueError):
    """An invalid or incomplete record value.

    ``path`` is a dotted field path such as
    ``"model.parameters.reasoning.effort"``.  The string form is
    ``"<path>: <message>"`` when a path is present.
    """

    def __init__(self, message: str, path: str = "") -> None:
        self.message = message
        self.path = path
        super().__init__(f"{path}: {message}" if path else message)


class MalformedJSONError(RecordError):
    """Input is not strict, supported JSON."""


class UnsupportedSchemaError(RecordError):
    """A record type or schema version is not supported."""


class CredentialError(RecordError):
    """Credential-like content was found where it is forbidden."""


class TransitionError(HarnessError):
    """A trial state transition is not permitted."""


class CorrectionLimitError(TransitionError):
    """The correction-round allowance has been exhausted."""


class StorageError(HarnessError):
    """An artifact or snapshot storage operation failed."""


class UnsafePathError(StorageError):
    """A storage path escapes its root or uses an unsafe component."""


class ArtifactExistsError(StorageError):
    """A write-once artifact or snapshot already exists."""


class IntegrityError(StorageError):
    """Stored evidence failed an integrity check."""
