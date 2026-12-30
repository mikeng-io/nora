"""Typed platform identifiers and normalized membership. Changing the permitted kinds or roles
requires a schema change.
"""

from __future__ import annotations

from collections.abc import Callable, Collection, Iterable
from dataclasses import dataclass, field
from enum import Enum
from types import MappingProxyType
from typing import Protocol

from nora.domain.observation_render import object_handle

# Never match display names because senders control them.
DISPLAY_NAME_KIND = "display_name"

# Reserve account labels for display because indexing a human label would make it proof of
# identity.
ACCOUNT_LABEL_KEY = "label"

# Reject unknown kinds at startup because ignoring typos silently loses identity bindings.
_ID_KINDS: MappingProxyType[str, frozenset[str]] = MappingProxyType(
    {
        # Never index usernames because a new holder could inherit the former owner's identity.
        "signal": frozenset({"phone", "uuid"}),
        "telegram": frozenset({"user_id"}),
        "discord": frozenset({"user_id"}),
        "whatsapp": frozenset({"phone", "lid"}),
        # Match mentions with interop messaging fbid because viewer.GetFBID() silently misses
        # tags. Public igid serves social reads. Length and prefix cannot distinguish valid ids.
        "instagram": frozenset({"fbid", "igid"}),
        # Life360's circle-member UUID binds a location account to the same person as their chat
        # accounts.
        "life360": frozenset({"member_id"}),
        # SteamID64 identifies one account across Steam games.
        "steam": frozenset({"steam_id"}),
    }
)


def room_handle(key: str) -> str:
    """Derive a stable reference from the canonical platform room key."""
    return object_handle("room", key)


def sender_handle(sender_id: str | None) -> str:
    """Distinguish unmapped speakers without exposing their transport accounts."""
    return object_handle("sender", sender_id) if sender_id else "unknown"


def id_kinds(platform: str) -> frozenset[str]:
    """Return an empty set for an undeclared platform. Callers requiring a known platform must
    reject it.
    """
    return _ID_KINDS.get(platform, frozenset())


# Exclude circle_id from sender lookup because it identifies a collection rather than its
# member.
_METADATA_KEYS: MappingProxyType[str, frozenset[str]] = MappingProxyType(
    {
        "life360": frozenset({"circle_id"}),
        # Allow handles for operator readability only because ownership can change.
        "signal": frozenset({"username"}),
        "telegram": frozenset({"username"}),
        "discord": frozenset({"username"}),
        "instagram": frozenset({"username"}),
    }
)


def metadata_keys(platform: str) -> frozenset[str]:
    """Non-matchable keys a `platform` account block may carry (beyond `label`).

    Accepted at parse and excluded from the reverse index, like `label`; read by
    the feature that needs them (presence reads life360's `circle_id`)."""
    return _METADATA_KEYS.get(platform, frozenset())


class UnmatchableIdentifierError(ValueError):
    """Raised by `Identifier` when asked to carry a kind that can never be
    matched on: `display_name` on any platform, or a kind outside the
    platform's fixed vocabulary (typically a typo)."""


@dataclass(frozen=True)
class Identifier:
    """Reject display names and undeclared identifier kinds at construction instead of silently
    dropping them later.
    """

    platform: str
    kind: str
    value: str

    def __post_init__(self) -> None:
        if not isinstance(self.value, str) or not self.value.strip():
            raise UnmatchableIdentifierError("identifier value must be a non-blank string")
        if self.kind == DISPLAY_NAME_KIND:
            raise UnmatchableIdentifierError(
                "display_name is never matchable "
"(docs/design/people/identity.md): Signal "
                "profile names, WhatsApp push names and Telegram display "
                "names are user-controlled and spoofable. They may be shown "
                "to the operator and rendered in a transcript, but never "
                "used to resolve a sender to a person."
            )
        allowed = _ID_KINDS.get(self.platform)
        if allowed is None:
            raise UnmatchableIdentifierError(
                f"unknown platform {self.platform!r} — no id-kind vocabulary "
                "is declared for it (docs/design/people/identity.md)"
            )
        if self.kind not in allowed:
            raise UnmatchableIdentifierError(
                f"{self.kind!r} is not a valid id kind for platform "
                f"{self.platform!r}; expected one of {sorted(allowed)}"
            )


@dataclass(frozen=True)
class PlatformIdentity:
    """Include primary and all typed values in aliases because senders arrive without an
    identifier kind. Preserve supplied aliases for platforms without typed identifiers.
    """

    platform: str
    primary: str
    aliases: frozenset[str] = field(default_factory=frozenset)
    identifiers: frozenset[Identifier] = field(default_factory=frozenset)

    def __post_init__(self) -> None:
        typed = frozenset(self.identifiers)
        object.__setattr__(self, "identifiers", typed)
        # primary is always an alias of itself, and every typed identifier's
        # bare value is matchable — see the class docstring.
        object.__setattr__(
            self,
            "aliases",
            frozenset(self.aliases) | {i.value for i in typed} | {self.primary},
        )


@dataclass(frozen=True)
class BoundAccount:
    """Account-control proofs name the whole account. Keep equal literals under distinct kinds
    separate and use labels only for display.
    """

    person_id: str
    platform: str
    identifiers: frozenset[Identifier]
    label: str | None = None

    def __post_init__(self) -> None:
        typed = frozenset(self.identifiers)
        if not typed:
            raise ValueError(
                f"a {self.platform} account bound to {self.person_id!r} has no "
                "matchable identifier — it would resolve no one"
            )
        if any(i.platform != self.platform for i in typed):
            raise ValueError(
                f"an identifier's platform disagrees with the account's "
                f"{self.platform!r} — a binding cannot mix platforms"
            )
        object.__setattr__(self, "identifiers", typed)


class Membership(Enum):
    """Normalize to two roles because Signal cannot reliably distinguish an owner from an
    administrator. Descriptive only: policy never grants access on membership.
    """

    ADMIN = "admin"
    MEMBER = "member"


class ListsPersons(Protocol):
    @property
    def unit(self) -> str | None: ...

    @property
    def persons(self) -> Collection[str] | None: ...


def listed_units(
    conversations: Iterable[ListsPersons], person: str, subject_of: Callable[[str], str],
) -> tuple[str, ...]:
    """The units whose file conversations list this person, through any id that folds into it."""
    subject = subject_of(person)
    return tuple(sorted({
        c.unit for c in conversations
        if c.unit and any(subject_of(member) == subject for member in c.persons or ())
    }))
