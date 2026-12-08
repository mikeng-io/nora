"""Typed identifiers and normalised membership.

"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from types import MappingProxyType

# Never matchable, on any platform.
DISPLAY_NAME_KIND = "display_name"

# A per-account human label ("personal", "business").
ACCOUNT_LABEL_KEY = "label"

# The fixed per-platform id-kind vocabulary.
_ID_KINDS: MappingProxyType[str, frozenset[str]] = MappingProxyType(
    {
        # NO `username` ON ANY PLATFORM.
        "signal": frozenset({"phone", "uuid"}),
        "telegram": frozenset({"user_id"}),
        "discord": frozenset({"user_id"}),
        "whatsapp": frozenset({"phone", "lid"}),
        # Instagram: TWO matchable kinds, and they answer different questions, so neither can
        # stand in for the other.
        "instagram": frozenset({"fbid", "igid"}),
        # Life360 is a location provider, not a chat platform, but a person's Life360 account is
        # still "another account this person holds" — so it binds the same way (DEC-14): the
        # circle-member UUID Life360 returns is the ONE matchable id, and it resolves to the
        # same `person_id` as their Signal number.
        "life360": frozenset({"member_id"}),
        # SteamID64 identifies one account across Steam games.
        "steam": frozenset({"steam_id"}),
    }
)


def id_kinds(platform: str) -> frozenset[str]:
    """The fixed, matchable id-kind vocabulary for `platform`.

    """
    return _ID_KINDS.get(platform, frozenset())


# Non-matchable metadata an account block may carry beyond `label`.
_METADATA_KEYS: MappingProxyType[str, frozenset[str]] = MappingProxyType(
    {
        "life360": frozenset({"circle_id"}),
        # Readable, never matchable — see the `_ID_KINDS` note above.
        "signal": frozenset({"username"}),
        "telegram": frozenset({"username"}),
        "discord": frozenset({"username"}),
        "instagram": frozenset({"username"}),
    }
)


def metadata_keys(platform: str) -> frozenset[str]:
    """Non-matchable keys a `platform` account block may carry (beyond `label`).

    """
    return _METADATA_KEYS.get(platform, frozenset())


class UnmatchableIdentifierError(ValueError):
    """Raised by `Identifier` when asked to carry a kind that can never be
    matched on: `display_name` on any platform, or a kind outside the
    platform's fixed vocabulary (typically a typo)."""


@dataclass(frozen=True)
class Identifier:
    """One id form a person may present on one platform: `(platform, kind, value)`.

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
    """Nora's own identity on a platform — the same one-account-many-id-forms shape
        `nora.persons` builds for everybody else.
    """

    platform: str
    primary: str
    aliases: frozenset[str] = field(default_factory=frozenset)
    identifiers: frozenset[Identifier] = field(default_factory=frozenset)

    def __post_init__(self) -> None:
        typed = frozenset(self.identifiers)
        object.__setattr__(self, "identifiers", typed)
        # primary is always an alias of itself, and every typed identifier's bare value is
        # matchable — see the class docstring.
        object.__setattr__(
            self,
            "aliases",
            frozenset(self.aliases) | {i.value for i in typed} | {self.primary},
        )


@dataclass(frozen=True)
class BoundAccount:
    """One account a person holds on one platform — the unit an account-control proof names.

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
    """A person's normalised standing in a group conversation.

    """

    ADMIN = "admin"
    MEMBER = "member"
