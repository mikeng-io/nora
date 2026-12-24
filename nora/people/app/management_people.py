"""The people within one resource of a person's management reach, a page at a time
(`docs/design/identity/access.md#reading-access`): who is a member there or holds a statement
the caller may read, and the accounts they are seen by there."""

from __future__ import annotations

import asyncio
import logging
import re
from collections.abc import Mapping
from dataclasses import dataclass

from nora.domain.access_contract import Action
from nora.domain.api import Caller, InvalidCursorError
from nora.domain.managed import (
    ManagedAccount,
    Outcome,
    OutcomeStatus,
    complete,
    split_room_scope_id,
    unavailable,
)
from nora.domain.managed_ports import KnownPerson, PeopleAsked, StatementReads, TopologySource
from nora.domain.management import ScopeKind
from nora.people.app.managed_authority import AuthorityService
from nora.people.app.management_reach import (
    ReachedResource,
    address_parts,
    below,
    member_list_of,
    read_reach,
    readable_actions,
    still_held,
)
from nora.people.domain.member_lists import (
    ListKey,
    ListState,
    MemberList,
    MemberListReads,
    list_key,
    state_on,
)
from nora.people.domain.sessions import SessionAuthority

log = logging.getLogger("nora.people.management_people")

#: How many people's proofs are asked for at once: the identity service answers for one at a time.
_PROOFS_AT_ONCE = 8


@dataclass(frozen=True)
class ShownAccount:
    """An account by its label, or without one by the last four digits of its phone."""

    platform: str
    label: str | None = None
    phone_ends: str | None = None


@dataclass(frozen=True)
class ShownPerson:
    """`ready` is None when it is not the caller's to know, or when it could not be read."""

    id: str
    name: str
    suspended: bool
    ready: bool | None
    accounts: tuple[ShownAccount, ...]
    #: For each room or server within the scope that has a member list of its own, whether they
    #: are on it.
    member_lists: tuple[tuple[str, ListState], ...] = ()


@dataclass(frozen=True)
class PeoplePage:
    people: tuple[ShownPerson, ...]
    #: The last person this page read when another page follows, else None.
    after: str | None
    #: Whether a space within the scope could not be listed, so its rooms' members may be missing.
    partial: bool = False
    #: Whether somebody's proof could not be read.
    proofs_failed: bool = False
    #: Whether what is recorded of member lists could not be read.
    lists_failed: bool = False


def _label(account: ManagedAccount) -> str | None:
    """The label, unless it is a number, a handle or an id written out."""
    label = (account.label or "").strip()
    digits = re.sub(r"\D", "", label)
    if not label or label.startswith("@") or len(digits) >= 7 or any(
        ident.value.casefold() in label.casefold() for ident in account.identifiers
    ):
        return None
    return label


def _account(platform: str, held: list[ManagedAccount]) -> ShownAccount:
    if len(held) != 1:
        # Nothing stored says which of several was seen here, so neither is told of.
        return ShownAccount(platform)
    label = _label(held[0])
    if label is not None:
        return ShownAccount(platform, label=label)
    phones = [re.sub(r"\D", "", i.value) for i in held[0].identifiers if i.kind == "phone"]
    ends = phones[0][-4:] if len(phones) == 1 and len(phones[0]) > 4 else None
    return ShownAccount(platform, phone_ends=ends)


def _accounts(
    person: KnownPerson, services: Mapping[str, frozenset[str]],
) -> tuple[ShownAccount, ...]:
    """One account for each platform the person is seen on within the scope, where they hold one."""
    platforms: set[str] = set()
    for scope, sources in person.seen:
        if scope.kind in (ScopeKind.SPACE, ScopeKind.ROOM):
            platforms.add(scope.id.partition("/")[0])
        lists = (member_list_of(source, services) for source in sources)
        platforms.update(named[0] for named in lists if named is not None)
    held: dict[str, list[ManagedAccount]] = {}
    for account in person.accounts:
        if account.platform in platforms:
            held.setdefault(account.platform, []).append(account)
    return tuple(_account(platform, held[platform]) for platform in sorted(held))


def _lists_in(scope: tuple[ReachedResource, ...]) -> dict[str, tuple[ListKey, ...]]:
    """Each room's and server's list keys, own id first; a server there itself has its rooms'."""
    spaces = {place.id for place in scope if place.kind == "space"}
    return {
        place.id: tuple(dict.fromkeys(list_key(*named) for named in (
            address_parts(place.address), *sorted(
                split_room_scope_id(held.id) for held in place.scopes)))) for place in scope
        if place.kind in ("space", "room") and place.parent not in spaces
    }


async def _newest(
    lists: Mapping[str, tuple[ListKey, ...]], reads: MemberListReads | None,
) -> Mapping[ListKey, MemberList] | None:
    if reads is None:
        return {}
    try:
        return await reads.newest(frozenset(key for keys in lists.values() for key in keys))
    except Exception as exc:  # noqa: BLE001 — who is there is then not known, and said to be so
        log.error("member lists unavailable: %s", type(exc).__name__)
        return None


async def _ready(people: tuple[KnownPerson, ...], sessions: SessionAuthority) -> list[bool | None]:
    """Whether each has a passkey or a second factor; None where nobody could say."""
    gate = asyncio.Semaphore(_PROOFS_AT_ONCE)
    # After one failure the rest are not asked, so an outage costs one wait and not a page of them.
    failed = False

    async def one(person: KnownPerson) -> bool | None:
        nonlocal failed
        async with gate:
            if failed:
                return None
            outcome, strong = await sessions.strong_proofs(external_id=person.person_id)
            if outcome.status is OutcomeStatus.DENIED:
                return False  # nobody signs in as them, so they have no proof
            if outcome.status is not OutcomeStatus.COMPLETE or strong is None:
                failed = True
                return None
            return bool(strong.kinds)

    return list(await asyncio.gather(*(one(person) for person in people)))


async def list_people(
    caller: Caller, within: str, *, text: str | None, after: str | None, limit: int,
    topology: TopologySource, authority: AuthorityService, reads: StatementReads,
    sessions: SessionAuthority, services: Mapping[str, frozenset[str]],
    member_lists: MemberListReads | None = None,
) -> tuple[Outcome, PeoplePage | None]:
    """One page of the people within `within`. None when complete: an id outside reach, or
    nobody in a scope wholly listed. A cursor whose person the question no longer finds raises
    `InvalidCursorError`."""
    outcome, reach = await read_reach(caller, topology=topology, authority=authority)
    if reach is None:
        return outcome, None
    top = reach.find(within)
    if top is None:
        return complete(), None
    scope = below(top, reach)
    readable = {place.address: readable_actions(place, reach) for place in scope}
    found = await reads.people_within(
        PeopleAsked(
            scopes=frozenset().union(*(place.scopes for place in scope)),
            places={address: actions for address, actions in readable.items() if actions},
            text=text,
        ),
        after=after, limit=limit + 1,
    )
    if found is None:
        raise InvalidCursorError("invalid people cursor")
    page = found[:limit]
    delegates = any(Action.DELEGATE in place.actions for place in scope)
    told = tuple(p for p in page if delegates or p.person_id == caller.person_id)
    lists = _lists_in(scope)
    newest = await _newest(lists, member_lists) if page else {}
    seen = {place: next((listed for key in keys if (listed := (newest or {}).get(key))), None)
            for place, keys in lists.items()}
    ready = dict(zip((p.person_id for p in told), await _ready(told, sessions), strict=True))
    if not await still_held(reach, authority=authority):
        return unavailable("reach-changed"), None
    partial = any(not place.listed for place in scope)
    if not page and not partial:
        return complete(), None
    return complete(), PeoplePage(
        people=tuple(
            ShownPerson(person.person_id, person.name, person.suspended,
                        ready.get(person.person_id), _accounts(person, services), tuple(
                            (place, state_on(seen[place], person.person_id, keys[0][0],
                                             person.accounts))
                            for place, keys in lists.items()))
            for person in page
        ),
        after=page[-1].person_id if len(found) > len(page) else None,
        partial=partial, proofs_failed=None in ready.values(), lists_failed=newest is None,
    )
