"""Typed errors for the Commitment Ledger.

Keeping these narrow lets the door (MCP surface, M3) translate a refusal into a
stable reason string without leaking a traceback.
"""


class LedgerError(Exception):
    """Base class for every expected ledger refusal."""


class UnknownEntity(LedgerError):
    pass


class UnknownItem(LedgerError):
    pass


class DuplicateItem(LedgerError):
    pass


class UnknownEventType(LedgerError):
    pass


class GatedTypeNotAuthorised(LedgerError):
    """A gated event type arrived before the approval-token layer (M4) exists."""


class InvalidEvent(LedgerError):
    pass


class NonCanonicalValue(InvalidEvent, ValueError):
    """A value with no canonical JSON v1 form (F11).

    Raised for a float (including ``NaN`` and ``Infinity``), ``bytes``, a
    non-string object key, or any other value that cannot be sealed and signed
    deterministically. It is an ``InvalidEvent`` so the door refuses it as a
    typed error instead of an "internal error" traceback, and still a
    ``ValueError`` so M1 callers that caught ``ValueError`` keep working.
    """


class StaleWrite(LedgerError):
    """The caller's version token (item rev) no longer matches the projection."""


class StaleHead(LedgerError):
    """The caller's expected chain head no longer matches the entity head."""


class MigrationError(LedgerError):
    pass


class AuthError(LedgerError):
    """A key is missing, unknown, malformed, revoked, expired or past grace."""


class AccessDenied(LedgerError):
    """The key's role is not allowed to do this (e.g. reader writes)."""


class OwnerNotMember(InvalidEvent):
    """An item owner must be a known principal that is a member of the entity.

    Owner policy: only known members own work. ``owner`` must resolve to a
    live principal (by id, or by a unique display name) that holds a live
    writer or reader role in the item's entity; an unknown, ambiguous, disabled
    or foreign owner is refused. Any writer of the entity may reassign to
    another member. It is an ``InvalidEvent`` so the door refuses it as a typed
    error with a stable reason, never an internal error.
    """


class AmbiguousAdminRef(AccessDenied):
    """An admin config entry does not resolve to exactly one live principal.

    v1 keys the admin capability to the principal **id**. A legacy entry that
    is a name is tolerated only when it matches exactly one live principal;
    zero or several matches fail the gate closed with this error, which names
    the entry, rather than picking one. It is an ``AccessDenied`` so the door
    refuses it like any other denial, never as an internal error.
    """


class ApprovalRequired(LedgerError):
    """A gated event arrived without an approval token."""


class ReadReceiptRequired(LedgerError):
    """A writer tried to write without a recent successful read of its entity.

    M7 read receipt: the same principal must have logged a successful content
    read (``list_open``, ``list_items`` or ``get``) in the same entity within
    the configured window. A refusal, never a silent empty result, and logged
    like any other.
    """


class ApprovalDenied(LedgerError):
    """An approval token is invalid, mismatched, expired or already used."""


class WriterLocked(LedgerError):
    """Another process already holds the single-writer lock on this database."""


class UnsafePath(LedgerError):
    """A database path is unsafe: a symlink, hardlink, special file, or its
    parent directory cannot be created. (F15, F21, F22.)"""


class OpsError(LedgerError):
    """A backup, restore drill or anchor operation could not complete."""
