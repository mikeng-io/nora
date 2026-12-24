"""Whether somebody is on a room's member list, as its platform showed it when it was last read."""

from __future__ import annotations

from collections.abc import Collection, Mapping
from dataclasses import dataclass
from typing import Literal, Protocol

from nora.domain.managed import ManagedAccount

ListState = Literal["there", "not_there", "unknown"]

#: A platform and the platform's own id of the room, or of the Discord server, that has the list.
ListKey = tuple[str, str]

_DISCORD = "discord"
_ONE_KIND = {"discord": "user_id", "telegram": "user_id", "instagram": "fbid"}
_UUID_LENGTH = 36


@dataclass(frozen=True)
class MemberList:
    """The people Nora knows on one list, and each other member by the forms of their account."""

    people: frozenset[str]
    strangers: tuple[frozenset[str], ...] = ()


class MemberListReads(Protocol):
    """What is recorded of member lists. A failure raises."""

    async def newest(self, asked: Collection[ListKey]) -> Mapping[ListKey, MemberList]:
        """Each asked list as last read; one never read, or not readable last, is left out."""
        ...


def list_key(platform: str, chat_id: str) -> ListKey:
    """The list a room goes by: a Discord channel has none but its server's."""
    return platform, chat_id.partition("/")[0] if platform == _DISCORD else chat_id


def _kinds(platform: str, forms: frozenset[str]) -> frozenset[str]:
    """Which kinds of identifier a member was listed by."""
    if platform in _ONE_KIND:
        return frozenset({_ONE_KIND[platform]})
    if platform == "whatsapp":
        return frozenset("phone" if form.startswith("+") else "lid" for form in forms)
    return frozenset(
        "phone" if form.startswith("+") else "uuid" for form in forms
        if form.startswith("+") or (len(form) == _UUID_LENGTH and form.count("-") == 4))


def state_on(
    found: MemberList | None, person_id: str, platform: str,
    accounts: Collection[ManagedAccount],
) -> ListState:
    """`not_there` only where every other member is somebody else for certain: another person, or
    an account that differs from each of theirs in a kind of identifier that both have."""
    if found is None:
        return "unknown"
    if person_id in found.people:
        return "there"
    own = [frozenset(i.kind for i in a.identifiers) for a in accounts if a.platform == platform]
    if not found.strangers:
        return "not_there"
    told_apart = all(
        kinds & _kinds(platform, forms) for kinds in own for forms in found.strangers)
    return "not_there" if own and told_apart else "unknown"
