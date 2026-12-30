"""Route declarations for `management` `people` and `changes`: who is within a resource a person
manages, and what was given or taken back on one. People only; closed to MCP by saying nothing."""

from __future__ import annotations

import hashlib
import json
import logging
from collections.abc import Callable, Mapping
from datetime import datetime, timedelta
from typing import Annotated, Literal

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, model_validator

from nora.domain.access_contract import ANYONE, Identity, Subject
from nora.domain.api import (
    DEFAULT_PAGE_LIMIT,
    CallerKind,
    ContractName,
    InvalidCursorError,
    Page,
    Read,
    ReadOutcome,
    ReadRequest,
    decode_cursor,
    encode_cursor,
)
from nora.domain.managed import OutcomeStatus
from nora.domain.managed_ports import StatementReads, TopologySource
from nora.domain.values import now_utc
from nora.people.adapters.management_reach_api import (
    _DISCOVERY_SOURCE,
    _SELF_SCOPE,
    SourceItem,
    _ActionName,
    _EffectName,
    _Id,
    _nothing_found,
    _ok,
    _storable,
    _subject,
    _unavailable,
)
from nora.people.app.managed_authority import AuthorityService
from nora.people.app.management_changes import ShownChange, list_changes
from nora.people.app.management_people import ShownPerson, list_people
from nora.people.domain.member_lists import MemberListReads
from nora.people.domain.sessions import SessionAuthority
from nora.web.v1 import CollectionRoute, PersonRef

log = logging.getLogger("nora.people.management_people")

_PEOPLE_SOURCE = "people.people"
_PROOFS_SOURCE = "people.proofs"
_LISTS_SOURCE = "people.member_lists"
_CHANGES_SOURCE = "people.changes"


class PersonAccountItem(BaseModel):
    """An account on a platform the person is seen on there: its label, or without one the last
    four digits of its phone. Neither is given when it cannot be told which account it is."""

    platform: str
    label: str | None
    phone_ends: str | None


class MemberListItem(BaseModel):
    """Whether somebody is on the member list of `resource`, as it was last read: `unknown` where
    it could not be read, or an account on it may be theirs. A Discord room goes by its server's
    list, which stands under the server where that is within reach."""

    resource: str
    state: Literal["there", "not_there", "unknown"]


class PersonItem(BaseModel):
    """Somebody within the asked resource. `ready`: whether they have the passkey or second factor
    a management action needs; told of oneself, and of all to who holds `delegate` within; else
    null, as when it could not be read and `from.failed` has `people.proofs`."""

    id: str
    name: str | None
    suspended: bool
    ready: bool | None
    accounts: list[PersonAccountItem]
    member_lists: list[MemberListItem]


class ChangeItem(BaseModel):
    """One statement given or taken back on `resource`, through one source: another
    source may still hold it. `changed_by` is null where who did it is not recorded. Changes of
    one act have the same `act`; null where what took a statement back is not recorded."""

    kind: Literal["given", "taken_back"]
    resource: str
    subject: PersonRef | Literal["anyone"]
    action: _ActionName
    effect: _EffectName
    source: SourceItem
    changed_at: datetime
    changed_by: PersonRef | None
    act: str | None


class PeopleQuery(BaseModel):
    """`within` a resource id: that resource and what the caller manages below it."""

    model_config = ConfigDict(extra="forbid")

    within: _Id


class PeopleSearch(PeopleQuery):
    """The same and `words`, a part of a name: case ignored, each character meant as itself."""

    words: Annotated[str, Field(min_length=1, max_length=64), AfterValidator(_storable)]


class ChangesQuery(BaseModel):
    """Exactly one of `resource`, that one alone, and `within`, with what the caller manages
    below it; `person` an identity id or `anyone`."""

    model_config = ConfigDict(extra="forbid")

    resource: _Id | None = None
    within: _Id | None = None
    person: _Id | None = None

    @model_validator(mode="after")
    def _one_place(self) -> ChangesQuery:
        if (self.resource is None) == (self.within is None):
            raise ValueError("name one of resource and within")
        return self


def _digest(*asked: str | None) -> str:
    """What a cursor is bound to: no name or text travels in it."""
    canonical = json.dumps(asked, separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256(canonical.encode("ascii")).hexdigest()[:32]


def _people_after(cursor: str | None, digest: str) -> str | None:
    if cursor is None:
        return None
    data = decode_cursor(cursor)
    after = data.get("after")
    if (set(data) != {"v", "f", "after"} or data["v"] != 1 or data["f"] != digest
            or not isinstance(after, str) or not after or "\x00" in after):
        raise InvalidCursorError("invalid people cursor")
    return after


def _changes_after(cursor: str | None, digest: str) -> tuple[datetime | None, int]:
    """The time a page ended at, and how many changes of that very time were already given."""
    if cursor is None:
        return None, 0
    data = decode_cursor(cursor)
    at, skip = data.get("at"), data.get("skip")
    if (set(data) != {"v", "f", "at", "skip"} or data["v"] != 1 or data["f"] != digest
            or not isinstance(at, str) or type(skip) is not int or not 1 <= skip <= 2**31):
        raise InvalidCursorError("invalid changes cursor")
    try:
        before = datetime.fromisoformat(at)
    except ValueError as exc:
        raise InvalidCursorError("invalid changes cursor") from exc
    if before.utcoffset() != timedelta(0):
        raise InvalidCursorError("invalid changes cursor")
    return before, skip


def _project_person(item: ShownPerson) -> PersonItem:
    return PersonItem(
        id=item.id, name=item.name or None, suspended=item.suspended, ready=item.ready,
        accounts=[
            PersonAccountItem(platform=a.platform, label=a.label, phone_ends=a.phone_ends)
            for a in item.accounts
        ],
        member_lists=[
            MemberListItem(resource=resource, state=state)
            for resource, state in item.member_lists
        ],
    )


def _project_change(item: ShownChange) -> ChangeItem:
    change, source = item.change, item.source
    return ChangeItem.model_validate({
        "resource": item.resource,
        "subject": _subject(change.holder, change.name),
        "action": change.statement.action.value, "effect": change.statement.effect.value,
        "kind": "given" if change.given else "taken_back", "changed_at": change.at,
        "source": {"kind": source.kind, "resource": source.resource},
        "changed_by": None if change.by is None else PersonRef(
            id=change.by.id, name=change.by_name or None),
        # An operation's own id may name a member list or the hour it was read.
        "act": None if change.operation_id is None else _digest(change.operation_id),
    })


def people_route(
    *, topology: TopologySource, authority: AuthorityService, reads: StatementReads,
    sessions: SessionAuthority, services: Mapping[str, frozenset[str]] | None = None,
    member_lists: MemberListReads | None = None,
    clock: Callable[[], datetime] = now_utc,
) -> CollectionRoute[PersonItem]:
    """Declare the `management` `people` collection. `services` gives each sync service's
    platforms. A cursor is refused (400) once the question no longer finds its last person."""

    async def _list(request: ReadRequest) -> Read[Page[PersonItem]]:
        observed_at = clock()
        within = request.params.within
        text = request.params.words if isinstance(request.params, PeopleSearch) else None
        digest = _digest(within, text)
        after = _people_after(request.cursor, digest)
        try:
            outcome, page = await list_people(
                request.caller, within, text=text, after=after,
                limit=request.limit or DEFAULT_PAGE_LIMIT, topology=topology,
                authority=authority, reads=reads, sessions=sessions, services=services or {},
                member_lists=member_lists,
            )
        except InvalidCursorError:
            raise
        except Exception as exc:  # noqa: BLE001 — fail closed without logging people or keys
            log.error("people read unavailable: %s", type(exc).__name__)
            return _unavailable(_PEOPLE_SOURCE, observed_at)
        if outcome.status is not OutcomeStatus.COMPLETE:
            return _unavailable(_PEOPLE_SOURCE, observed_at)
        if page is None:
            return _nothing_found(_PEOPLE_SOURCE, observed_at)
        failed = (
            *((_DISCOVERY_SOURCE,) if page.partial else ()),
            *((_PROOFS_SOURCE,) if page.proofs_failed else ()),
            *((_LISTS_SOURCE,) if page.lists_failed else ()),
        )
        payload = Page(
            items=tuple(_project_person(item) for item in page.people), order="name,id",
            next_cursor=None if page.after is None else encode_cursor(
                {"v": 1, "f": digest, "after": page.after}),
            complete=not page.partial,
        )
        return Read(
            outcome=ReadOutcome.OK, payload=payload, observed_at=observed_at,
            source=_PEOPLE_SOURCE, scope=_SELF_SCOPE, failed_sources=failed, complete=not failed,
        )

    return CollectionRoute(
        contract=ContractName.MANAGEMENT, collection="people", stable_name="people",
        summary="List the people Nora knows within a resource the caller manages.",
        item_type=PersonItem, callers=frozenset({CallerKind.PERSON}),
        list_handler=_list, query_type=PeopleQuery, paged=True,
        query_body_type=PeopleSearch, query_handler=_list,
        description="The people Nora knows within a resource the caller manages, suspended "
        "ones too. They come in the order of `subjects`, and everybody on record who is in "
        "`subjects` of a resource is in its `people`, so the two join page by page. A name is "
        "searched for through queries.",
    )


def access_changes_route(
    *, topology: TopologySource, authority: AuthorityService, reads: StatementReads,
    services: Mapping[str, frozenset[str]] | None = None,
    clock: Callable[[], datetime] = now_utc,
) -> CollectionRoute[ChangeItem]:
    """Declare the `management` `changes` collection, read on one resource or within it."""

    async def _list(request: ReadRequest) -> Read[Page[ChangeItem]]:
        observed_at = clock()
        params: ChangesQuery = request.params
        digest = _digest(params.resource, params.within, params.person)
        person: Subject | None = None
        if params.person is not None:
            person = ANYONE if params.person == "anyone" else Identity(params.person)
        before, skip = _changes_after(request.cursor, digest)
        try:
            outcome, page = await list_changes(
                request.caller, params.resource or params.within or "",
                deep=params.within is not None, person=person, before=before, skip=skip,
                limit=request.limit or DEFAULT_PAGE_LIMIT, topology=topology,
                authority=authority, reads=reads, services=services or {},
            )
        except Exception as exc:  # noqa: BLE001 — fail closed without logging subjects or keys
            log.error("changes read unavailable: %s", type(exc).__name__)
            return _unavailable(_CHANGES_SOURCE, observed_at)
        if outcome.status is not OutcomeStatus.COMPLETE:
            return _unavailable(_CHANGES_SOURCE, observed_at)
        if page is None:
            return _nothing_found(_CHANGES_SOURCE, observed_at)
        cursor = None
        if page.more:
            last = page.changes[-1].change.at
            given = sum(item.change.at == last for item in page.changes)
            cursor = encode_cursor({
                "v": 1, "f": digest, "at": last.isoformat(),
                "skip": given + (skip if last == before else 0),
            })
        items = tuple(_project_change(item) for item in page.changes)
        return _ok(
            _CHANGES_SOURCE, observed_at,
            Page(items=items, order="changed_at desc", next_cursor=cursor,
                 complete=not page.partial), partial=page.partial)

    return CollectionRoute(
        contract=ContractName.MANAGEMENT, collection="changes", stable_name="access_changes",
        summary="List what access was given and taken back on a resource.",
        item_type=ChangeItem, callers=frozenset({CallerKind.PERSON}),
        list_handler=_list, query_type=ChangesQuery, paged=True,
        description="What was given and taken back on one resource, or within it, newest first, "
        "for whoever may read the statements that stand there.",
    )
