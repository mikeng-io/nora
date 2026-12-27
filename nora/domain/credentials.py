"""What an outside service knows Nora by, and what keeps it sealed
(docs/design/system/connections.md).

The door holds a `LockingKey` and can only seal. The main process holds a `MasterKey` and opens.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any, Literal, Protocol, get_args

CredentialState = Literal["candidate", "active"]
#: What is recorded of a credential. `refuse` is a candidate the service turned away.
CredentialAct = Literal["give", "replace", "remove", "refuse", "open", "relock"]
#: Why it was not done: another candidate waits, the operation gave it before, the master key is
#: not here, the seal is broken.
CredentialFailure = Literal["waiting", "already_given", "master_key", "seal"]
CREDENTIAL_STATES: tuple[CredentialState, ...] = get_args(CredentialState)
CREDENTIAL_ACTS: tuple[CredentialAct, ...] = get_args(CredentialAct)
CREDENTIAL_FAILURES: tuple[CredentialFailure, ...] = get_args(CredentialFailure)


class CredentialError(Exception):
    """A credential was not sealed, opened or changed. No message ever holds a part of a value."""


class NoCredentialError(CredentialError):
    """There is none in that place, or no longer the version that was meant."""


class CandidateWaitingError(CredentialError):
    """Another value for this place is still being tried."""


class AlreadyGivenError(CredentialError):
    """The operation gave this place its value before; that one stands as it is."""


class MasterKeyError(CredentialError):
    """The master key is missing, unreadable, open to others, or not the one that locked this."""


class SealBrokenError(CredentialError):
    """It does not open: it was changed, or belongs to another place or another key."""


class SecretValue:
    """A credential's value in memory. It shows itself only through `reveal`."""

    __slots__ = ("_raw",)

    def __init__(self, text: str) -> None:
        try:
            raw = text.encode()
        except UnicodeEncodeError:
            raw = b""  # the codec's own error carries the whole text
        if not raw:
            raise ValueError("a credential's value is empty or is not text")
        self._raw = raw

    def reveal(self) -> str:
        return self._raw.decode()

    def __repr__(self) -> str:
        return "SecretValue(withheld)"

    def __reduce__(self) -> Any:
        raise TypeError("a credential's value is never pickled or copied")


@dataclass(frozen=True)
class CredentialPlace:
    """Where a value belongs. `version` is the id of the operation that gave it, which is never
    used twice."""

    instance: str
    service: str
    name: str
    version: str

    def __post_init__(self) -> None:
        if not all((self.instance, self.service, self.name, self.version)):
            raise ValueError("a credential's place names an instance, a service, a name "
                             "and a version")

    def bound(self) -> bytes:
        """The bytes a seal is tied to. No two places share them: each part keeps its quotes."""
        return json.dumps(["nora.credential.1", self.instance, self.service, self.name,
                           self.version], separators=(",", ":")).encode()


@dataclass(frozen=True)
class LockedKey:
    """A value's own key, locked by the master key named here."""

    master_key_id: str
    sealed_data_key: bytes = field(repr=False)


@dataclass(frozen=True)
class SealedCredential:
    sealed_value: bytes = field(repr=False)
    key: LockedKey


@dataclass(frozen=True)
class CredentialActor:
    """Who or which process did it: one of the two."""

    person_id: str | None = None
    process: str | None = None

    def __post_init__(self) -> None:
        if bool(self.person_id) == bool(self.process):
            raise ValueError("a credential's record names a person or a process")


class LockingKey(Protocol):
    """The public half of a master key: it locks a value's key and opens none."""

    @property
    def id(self) -> str: ...

    def lock_data_key(self, data_key: bytes, bound_to: bytes) -> bytes: ...


class MasterKey(Protocol):
    """The key outside the database, in a file or at a key service. Raises `SealBrokenError` for
    what it did not lock for that place, `MasterKeyError` where it cannot be asked."""

    @property
    def public_half(self) -> LockingKey: ...

    async def unlock_data_key(self, sealed_data_key: bytes, bound_to: bytes) -> bytes: ...
