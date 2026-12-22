"""Route declarations for `management` `resources` and `statements`: what a person manages, and
who is allowed or denied what there. People only; closed to MCP by saying nothing."""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, datetime
from typing import Any, Literal, TypeVar

from pydantic import BaseModel, Field, SerializerFunctionWrapHandler, model_serializer

from nora.domain.access_contract import Identity
from nora.domain.api import (
    DEFAULT_PAGE_LIMIT,
    CallerKind,
    ContractName,
    InvalidCursorError,
    Page,
    Read,
    ReadOutcome,
    ReadRequest,
    Scope,
    ScopeKind,
    decode_cursor,
    encode_cursor,
)
from nora.domain.managed import OutcomeStatus
from nora.domain.managed_ports import BindingStore, StatementReads, TopologySource
from nora.people.app.managed_authority import AuthorityService
from nora.people.app.management_reach import (
    ReachedResource,
    ShownStatement,
    list_statements,
    read_reach,
    statement_key,
    still_held,
)
from nora.people.domain.statement_record import StatementRecord
from nora.web.v1 import CollectionRoute

log = logging.getLogger("nora.people.management_reach")

T = TypeVar("T")

_SELF_SCOPE = Scope(kind=ScopeKind.SELF)
_RESOURCES_SOURCE = "people.resources"
_STATEMENTS_SOURCE = "people.statements"
_DISCOVERY_SOURCE = "people.discovery"


def _without_none(data: dict[str, Any], *keep: str) -> dict[str, Any]:
    return {key: value for key, value in data.items() if value is not None or key in keep}


class RoomSettingsItem(BaseModel):
    """A room's settings; none holds a secret or a platform id."""

    purpose: str | None = None
    ambient: bool
    tools: list[str]
    location_disclosure: bool
    home_room: bool
    proactive: bool
    voice: bool

    @model_serializer(mode="wrap")
    def _omit_missing(self, handler: SerializerFunctionWrapHandler) -> dict[str, Any]:
        return _without_none(handler(self))


class ResourceItem(BaseModel):
    """One resource within the caller's management reach; `parent` is null when the parent is
    outside it, and nothing outside it is named."""

    id: str
    kind: Literal["workspace", "unit", "space", "room"]
    name: str | None = None
    parent: str | None
    actions: list[Literal["delegate", "manage_grants", "manage_members"]]
    platform: str | None = None
    origin: Literal["declared", "discovered"]
    retired: bool
    #: A space only: whether its channels could be listed.
    listing: Literal["complete", "unavailable"] | None = None
    #: A unit only: whether it is the primary unit, the one place `direct` is decided.
    primary: bool | None = None
    settings: RoomSettingsItem | None = None

    @model_serializer(mode="wrap")
    def _omit_missing(self, handler: SerializerFunctionWrapHandler) -> dict[str, Any]:
        return _without_none(handler(self), "parent")


class SubjectItem(BaseModel):
    id: str
    name: str | None = None

    @model_serializer(mode="wrap")
    def _omit_missing(self, handler: SerializerFunctionWrapHandler) -> dict[str, Any]:
        return _without_none(handler(self))


class SourceItem(BaseModel):
    """`member_list` names its resource only when that is within the caller's reach."""

    kind: Literal["authored", "member_list"]
    resource: str | None = None

    @model_serializer(mode="wrap")
    def _omit_missing(self, handler: SerializerFunctionWrapHandler) -> dict[str, Any]:
        return _without_none(handler(self))


class StatementItem(BaseModel):
    """One statement standing on the asked resource, never a verdict; `in_force` is false
    while its publishing waits or its resource is retired."""

    subject: SubjectItem | Literal["anyone"]
    action: Literal["speak", "view", "direct", "manage_members", "manage_grants", "delegate"]
    effect: Literal["allow", "deny"]
    sources: list[SourceItem]
    since: datetime
    in_force: bool


class StatementsQuery(BaseModel):
    """Statements are read one resource at a time; the filter is required."""

    resource: str = Field(min_length=1, max_length=128)


def _now_utc() -> datetime:
    return datetime.now(UTC)


def _unavailable(source: str, observed_at: datetime) -> Read[T]:
    return Read(
        outcome=ReadOutcome.UNAVAILABLE, payload=None, observed_at=observed_at, source=source,
        scope=_SELF_SCOPE, failed_sources=(source,), complete=False,
    )


def _nothing_found(source: str, observed_at: datetime) -> Read[T]:
    return Read(
        outcome=ReadOutcome.NOTHING_FOUND, payload=None, observed_at=observed_at, source=source,
        scope=_SELF_SCOPE,
    )


def _ok(source: str, observed_at: datetime, payload: T, *, partial: bool) -> Read[T]:
    return Read(
        outcome=ReadOutcome.OK, payload=payload, observed_at=observed_at, source=source,
        scope=_SELF_SCOPE, failed_sources=(_DISCOVERY_SOURCE,) if partial else (),
        complete=not partial,
    )


def _project_resource(item: ReachedResource) -> ResourceItem:
    settings = item.settings
    return ResourceItem.model_validate({
        "id": item.id, "kind": item.kind, "name": item.name, "parent": item.parent,
        "actions": sorted(action.value for action in item.actions),
        "platform": item.platform, "retired": item.retired,
        "origin": "discovered" if item.discovered else "declared",
        "listing": (
            None if item.kind != "space" else "complete" if item.listed else "unavailable"
        ),
        "primary": item.primary,
        "settings": None if settings is None else RoomSettingsItem(
            purpose=settings.purpose, ambient=settings.ambient, tools=list(settings.tools),
            location_disclosure=settings.location, home_room=settings.home_room,
            proactive=settings.proactive, voice=settings.voice,
        ),
    })


def _project_statement(item: ShownStatement) -> StatementItem:
    return StatementItem.model_validate({
        "subject": (
            {"id": item.holder.id, "name": item.name or None}
            if isinstance(item.holder, Identity) else "anyone"
        ),
        "action": item.action.value, "effect": item.effect.value,
        "sources": [{"kind": s.kind, "resource": s.resource} for s in item.sources],
        "since": item.since, "in_force": item.in_force,
    })


def _after(request: ReadRequest, bound: dict[str, Any]) -> Any:
    """The place a cursor names; one minted for another question is refused."""
    if request.cursor is None:
        return None
    data = decode_cursor(request.cursor)
    if set(data) != {*bound, "after"} or any(data[k] != v for k, v in bound.items()):
        raise InvalidCursorError("invalid management cursor")
    return data["after"]


def _page(
    items: Sequence[T], keys: Sequence[Any], request: ReadRequest, order: str,
    bound: dict[str, Any],
) -> Page[T]:
    after = _after(request, bound)
    try:
        start = 0 if after is None else next(
            (index for index, key in enumerate(keys) if key > after), len(keys))
    except TypeError as exc:
        raise InvalidCursorError("invalid management cursor") from exc
    limit = request.limit or DEFAULT_PAGE_LIMIT
    taken = tuple(items[start:start + limit])
    more = start + limit < len(items)
    cursor = encode_cursor({**bound, "after": keys[start + limit - 1]}) if more else None
    return Page(items=taken, order=order, next_cursor=cursor, complete=not more)


def resources_route(
    *, topology: TopologySource, authority: AuthorityService,
    clock: Callable[[], datetime] = _now_utc,
) -> CollectionRoute[ResourceItem]:
    """Declare the `management` `resources` collection and its one-item read."""

    async def _reach(request: ReadRequest) -> tuple[datetime, Any]:
        observed_at = clock()
        try:
            outcome, reach = await read_reach(
                request.caller, topology=topology, authority=authority)
            if reach is not None and not await still_held(reach, authority=authority):
                return observed_at, None
        except Exception as exc:  # noqa: BLE001 — fail closed without logging resource keys
            log.error("resources read unavailable: %s", type(exc).__name__)
            return observed_at, None
        return observed_at, reach if outcome.status is OutcomeStatus.COMPLETE else None

    async def _list(request: ReadRequest) -> Read[Page[ResourceItem]]:
        observed_at, reach = await _reach(request)
        if reach is None:
            return _unavailable(_RESOURCES_SOURCE, observed_at)
        if not reach.resources:
            return _nothing_found(_RESOURCES_SOURCE, observed_at)
        items = [_project_resource(item) for item in reach.resources]
        page = _page(items, [item.id for item in items], request, "id", {})
        return _ok(_RESOURCES_SOURCE, observed_at, page, partial=reach.partial)

    async def _get(request: ReadRequest) -> Read[ResourceItem]:
        observed_at, reach = await _reach(request)
        if reach is None:
            return _unavailable(_RESOURCES_SOURCE, observed_at)
        found = reach.find(request.item_id or "")
        if found is None:
            return _nothing_found(_RESOURCES_SOURCE, observed_at)
        failed = found.kind == "space" and not found.listed
        return _ok(_RESOURCES_SOURCE, observed_at, _project_resource(found), partial=failed)

    return CollectionRoute(
        contract=ContractName.MANAGEMENT, collection="resources", stable_name="resources",
        item_type=ResourceItem, callers=frozenset({CallerKind.PERSON}),
        list_handler=_list, item_handler=_get, paged=True,
    )


def statements_route(
    *, topology: TopologySource, authority: AuthorityService, reads: StatementReads,
    record: StatementRecord, bindings: BindingStore,
    services: Mapping[str, frozenset[str]] | None = None,
    clock: Callable[[], datetime] = _now_utc,
) -> CollectionRoute[StatementItem]:
    """Declare the `management` `statements` collection, read one resource at a time.
    `services` gives each sync service's platforms; without one a member list is not named."""
    platforms: Mapping[str, frozenset[str]] = services or {}

    async def _list(request: ReadRequest) -> Read[Page[StatementItem]]:
        observed_at = clock()
        resource = request.params.resource
        try:
            outcome, found = await list_statements(
                request.caller, resource, topology=topology, authority=authority,
                reads=reads, record=record, bindings=bindings, services=platforms,
            )
        except Exception as exc:  # noqa: BLE001 — fail closed without logging subjects or keys
            log.error("statements read unavailable: %s", type(exc).__name__)
            return _unavailable(_STATEMENTS_SOURCE, observed_at)
        if outcome.status is not OutcomeStatus.COMPLETE:
            return _unavailable(_STATEMENTS_SOURCE, observed_at)
        if found is None:
            return _nothing_found(_STATEMENTS_SOURCE, observed_at)
        items = [_project_statement(item) for item in found]
        keys = [list(statement_key(item)) for item in found]
        page = _page(items, keys, request, "subject,action,effect", {"resource": resource})
        return _ok(_STATEMENTS_SOURCE, observed_at, page, partial=False)

    return CollectionRoute(
        contract=ContractName.MANAGEMENT, collection="statements", stable_name="statements",
        item_type=StatementItem, callers=frozenset({CallerKind.PERSON}),
        list_handler=_list, query_type=StatementsQuery, paged=True,
    )
