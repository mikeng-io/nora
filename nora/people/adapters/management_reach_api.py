"""Route declarations for `management` `resources`, `statements` and `subjects`: what a person
manages, who is allowed or denied what there, and what each holder holds within a resource.
People only; closed to MCP by saying nothing.

A part of a name is free text, so `subjects` takes it through `POST /v1/management/queries`,
never in a query string, which is logged; every other filter is an id or a word of the contract."""

from __future__ import annotations

import hashlib
import json
import logging
from collections.abc import Callable, Mapping, Sequence
from dataclasses import replace
from datetime import UTC, datetime
from typing import Annotated, Any, Literal, TypeVar

from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    SerializerFunctionWrapHandler,
    model_serializer,
)

from nora.domain.access_contract import ANYONE, Action, Identity, Subject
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
from nora.domain.resource_registry import readable_key
from nora.people.adapters.registry_api import (
    ServerSettingsItem,
    ToolServerItem,
    WaitingItem,
    managed_fields,
)
from nora.people.app.managed_authority import AuthorityService
from nora.people.app.management_reach import (
    Reach,
    ReachedResource,
    ShownStatement,
    address_parts,
    list_statements,
    read_reach,
    statement_key,
    still_held,
)
from nora.people.app.management_reads import RoomLabel, UnitLabel
from nora.people.app.management_subjects import (
    STATEMENT_BOUND,
    ShownSubject,
    SubjectsFilter,
    list_subjects,
)
from nora.people.app.registry_reads import Managed, RegistryReads
from nora.people.domain.statement_record import StatementRecord
from nora.web.v1 import CollectionRoute, PersonRef

log = logging.getLogger("nora.people.management_reach")

T = TypeVar("T")

_SELF_SCOPE = Scope(kind=ScopeKind.SELF)
_RESOURCES_SOURCE = "people.resources"
_STATEMENTS_SOURCE = "people.statements"
_DISCOVERY_SOURCE = "people.discovery"
_SUBJECTS_SOURCE = "people.subjects"
_ActionName = Literal[
    "speak", "view", "direct", "manage_members", "manage_grants", "manage_rooms",
    "manage_settings", "manage_credentials", "delegate",
]
_EffectName = Literal["allow", "deny"]
def _storable(value: str) -> str:
    if "\x00" in value:
        raise ValueError("holds a character no stored id or name can hold")
    return value


_Id = Annotated[str, Field(min_length=1, max_length=128), AfterValidator(_storable)]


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
    kind: Literal["instance", "unit", "space", "room"]
    name: str | None = None
    parent: str | None
    #: `manage_settings` and `manage_credentials` stand on the instance alone.
    actions: list[Literal[
        "delegate", "manage_credentials", "manage_grants", "manage_members", "manage_rooms",
        "manage_settings"]]
    platform: str | None = None
    origin: Literal["declared", "discovered"]
    retired: bool
    #: A space only: whether its channels could be listed.
    listing: Literal["complete", "unavailable"] | None = None
    #: A unit only: whether it is the primary unit, the one place `direct` is decided.
    primary: bool | None = None
    settings: RoomSettingsItem | None = None
    #: What follows is told only to whoever may manage rooms on it, and where Nora can change it.
    revision: str | None = Field(default=None, description=(
        "Another one for each change of it, which every operation names back. Missing: it can't be "
        "changed here, for the host's file holds the rooms or `manage_rooms` is not theirs there."))
    label: str | None = Field(default=None, description=(
        "What Nora calls it where somebody chose that, and of a unit its name."))
    server: ServerSettingsItem | None = None
    own: list[Literal["ambient", "location_disclosure", "tools"]] | None = Field(
        default=None, description=(
            "Of a room of a server: which of its `settings` are its own. The rest follow it."))
    waiting: WaitingItem | None = None
    removed: bool | None = Field(default=None, description=(
        "Somebody took it away. It is `retired`, and `restore_resource` brings it back."))
    words_inside: bool | None = Field(default=None, description=(
        "Of a group: words said in a room put it there (`docs/design/identity/administration.md`). "
        "Missing: she takes none."))
    tool_servers: list[ToolServerItem] | None = Field(default=None, description=(
        "The tool servers there are to choose from; of the instance alone."))

    @model_serializer(mode="wrap")
    def _omit_missing(self, handler: SerializerFunctionWrapHandler) -> dict[str, Any]:
        return _without_none(handler(self), "parent")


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

    subject: PersonRef | Literal["anyone"]
    action: _ActionName
    effect: _EffectName
    sources: list[SourceItem]
    since: datetime
    in_force: bool
    #: What the caller may read for this subject on this resource, all of it: a change names it.
    revision: str


class PlacedStatementItem(BaseModel):
    """A statement as `statements` shows it, with the id of the resource it stands on."""

    resource: str
    action: _ActionName
    effect: _EffectName
    sources: list[SourceItem]
    since: datetime
    in_force: bool
    revision: str


class HoldingsItem(BaseModel):
    """One holder and every statement they hold within the scope that the caller may read.
    Pages count holders. A cursor whose last holder no longer holds anything this same
    question finds is refused (400), as any invalid cursor is: start again from the first page."""

    subject: PersonRef | Literal["anyone"]
    statements: list[PlacedStatementItem]


class StatementsQuery(BaseModel):
    """Statements are read one resource at a time; the filter is required."""

    resource: str = Field(min_length=1, max_length=128)


class SubjectsQuery(BaseModel):
    """`within` a resource id, `action` repeatable, `person` an identity id or `anyone`."""

    model_config = ConfigDict(extra="forbid")

    within: _Id
    action: list[_ActionName] = Field(default_factory=list, max_length=len(Action))
    person: _Id | None = None


class SubjectsSearch(SubjectsQuery):
    """The same filters and `words`, a part of a name: case ignored, each character meant as
    itself."""

    words: Annotated[str, Field(min_length=1, max_length=64), AfterValidator(_storable)]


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


def _shown_name(
    item: ReachedResource, room_label: RoomLabel | None, server_label: RoomLabel | None,
    unit_label: UnitLabel,
) -> str | None:
    """What the web app calls it: a room or server by its platform's own name, as last seen."""
    if item.kind == "unit":
        return item.name and unit_label(item.name)
    said = room_label if item.kind == "room" else server_label if item.kind == "space" else None
    return (said(*address_parts(item.address)) if said is not None else "") or item.name


def _project_resource(
    item: ReachedResource, room_label: RoomLabel | None = None,
    server_label: RoomLabel | None = None,
    unit_label: UnitLabel = readable_key, told: Managed | None = None,
) -> ResourceItem:
    settings = item.settings
    return ResourceItem.model_validate({
        "id": item.id, "kind": item.kind, "parent": item.parent,
        "name": (told.label if told is not None and told.removed and item.kind == "unit"
                 else _shown_name(item, room_label, server_label, unit_label)),
        "actions": sorted(action.value for action in item.actions),
        "platform": item.platform, "retired": item.retired,
        "origin": "discovered" if item.discovered else "declared",
        "listing": (
            None if item.kind != "space" else "complete" if item.listed else "unavailable"
        ),
        "primary": item.primary,
        "settings": None if settings is None else RoomSettingsItem(
            # One that follows its server in anything counts as discovered, and has its own still.
            purpose=settings.purpose or (told.purpose if told is not None else None),
            ambient=settings.ambient, tools=list(settings.tools),
            location_disclosure=settings.location, home_room=settings.home_room,
            proactive=settings.proactive, voice=settings.voice,
        ),
        **managed_fields(told),
    })


def _subject(holder: Subject, name: str) -> dict[str, Any] | str:
    return {"id": holder.id, "name": name or None} if isinstance(holder, Identity) else "anyone"


def _statement_fields(item: ShownStatement) -> dict[str, Any]:
    return {
        "action": item.action.value, "effect": item.effect.value,
        "sources": [{"kind": s.kind, "resource": s.resource} for s in item.sources],
        "since": item.since, "in_force": item.in_force, "revision": item.revision,
    }


def _project_statement(item: ShownStatement) -> StatementItem:
    return StatementItem.model_validate(
        {"subject": _subject(item.holder, item.name), **_statement_fields(item)})


def _project_holdings(item: ShownSubject) -> HoldingsItem:
    return HoldingsItem.model_validate({
        "subject": _subject(item.holder, item.name),
        "statements": [
            {"resource": resource, **_statement_fields(shown)}
            for resource, shown in item.statements
        ],
    })


def _subjects_filter(params: SubjectsQuery) -> tuple[SubjectsFilter, str]:
    """The filter, and the digest a cursor is bound to: no name or text travels in it."""
    person: Subject | None = None
    if params.person == "anyone":
        person = ANYONE
    elif params.person is not None:
        person = Identity(params.person)
    text = params.words if isinstance(params, SubjectsSearch) else None
    actions = frozenset(Action(name) for name in params.action)
    canonical = json.dumps(
        [params.within, sorted(a.value for a in actions), params.person, text],
        separators=(",", ":"), ensure_ascii=True)
    digest = hashlib.sha256(canonical.encode("ascii")).hexdigest()[:32]
    return SubjectsFilter(params.within, actions, person, text), digest


def _subjects_after(cursor: str | None, digest: str) -> Subject | None:
    """The holder a cursor names; one minted for another question is refused."""
    if cursor is None:
        return None
    data = decode_cursor(cursor)
    if set(data) != {"v", "f", "after"} or data["v"] != 1 or data["f"] != digest:
        raise InvalidCursorError("invalid subjects cursor")
    after = data["after"]
    if not isinstance(after, str) or after != after.strip() or "\x00" in after:
        raise InvalidCursorError("invalid subjects cursor")
    return Identity(after) if after else ANYONE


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
    bound: dict[str, Any], *, partial: bool = False,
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
    return Page(items=taken, order=order, next_cursor=cursor, complete=not partial)


def resources_route(
    *, topology: TopologySource, authority: AuthorityService,
    room_label: RoomLabel | None = None, server_label: RoomLabel | None = None,
    unit_label: UnitLabel = readable_key, registry: RegistryReads | None = None,
    clock: Callable[[], datetime] = _now_utc,
) -> CollectionRoute[ResourceItem]:
    """Declare the `management` `resources` collection and its one-item read. `registry` tells
    whoever may manage rooms how each is set, what waits and what was taken away."""
    async def _reach(
        request: ReadRequest,
    ) -> tuple[datetime, Reach | None, Mapping[str, Managed]]:
        observed_at = clock()
        told: Mapping[str, Managed] = {}
        try:
            outcome, reach = await read_reach(
                request.caller, topology=topology, authority=authority)
            if reach is not None and registry is not None:
                beside, told = await registry.told(request.caller, reach)
                reach = replace(reach, resources=tuple(sorted(
                    (*reach.resources, *beside), key=lambda item: item.id)))
            if reach is not None and not await still_held(reach, authority=authority):
                return observed_at, None, {}
        except Exception as exc:  # noqa: BLE001 — fail closed without logging resource keys
            log.error("resources read unavailable: %s", type(exc).__name__)
            return observed_at, None, {}
        return observed_at, reach if outcome.status is OutcomeStatus.COMPLETE else None, told

    async def _list(request: ReadRequest) -> Read[Page[ResourceItem]]:
        observed_at, reach, told = await _reach(request)
        if reach is None:
            return _unavailable(_RESOURCES_SOURCE, observed_at)
        if not reach.resources:
            return _nothing_found(_RESOURCES_SOURCE, observed_at)
        items = [_project_resource(item, room_label, server_label, unit_label, told.get(item.id))
                 for item in reach.resources]
        page = _page(items, [item.id for item in items], request, "id", {},
                     partial=reach.partial)
        return _ok(_RESOURCES_SOURCE, observed_at, page, partial=reach.partial)

    async def _get(request: ReadRequest) -> Read[ResourceItem]:
        observed_at, reach, told = await _reach(request)
        if reach is None:
            return _unavailable(_RESOURCES_SOURCE, observed_at)
        found = reach.find(request.item_id or "")
        if found is None:
            return _nothing_found(_RESOURCES_SOURCE, observed_at)
        return _ok(
            _RESOURCES_SOURCE, observed_at,
            _project_resource(found, room_label, server_label, unit_label, told.get(found.id)),
            partial=not found.listed)

    return CollectionRoute(
        contract=ContractName.MANAGEMENT, collection="resources", stable_name="resources",
        summary="List the resources within the caller's management reach.",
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
        summary="List the access statements that stand on one resource.",
        item_type=StatementItem, callers=frozenset({CallerKind.PERSON}),
        list_handler=_list, query_type=StatementsQuery, paged=True,
    )


def subjects_route(
    *, topology: TopologySource, authority: AuthorityService, reads: StatementReads,
    record: StatementRecord, bindings: BindingStore,
    services: Mapping[str, frozenset[str]] | None = None,
    clock: Callable[[], datetime] = _now_utc, bound: int = STATEMENT_BOUND,
) -> CollectionRoute[HoldingsItem]:
    """Declare the `management` `subjects` collection; its paging counts subjects, and a page
    ends early before `bound` statements unless its one subject holds more. A cursor is
    refused (400) once its last holder holds nothing the same question finds: start again."""
    platforms: Mapping[str, frozenset[str]] = services or {}

    async def _list(request: ReadRequest) -> Read[Page[HoldingsItem]]:
        observed_at = clock()
        asked, digest = _subjects_filter(request.params)
        after = _subjects_after(request.cursor, digest)
        try:
            outcome, page = await list_subjects(
                request.caller, asked, after=after, limit=request.limit or DEFAULT_PAGE_LIMIT,
                topology=topology, authority=authority, reads=reads, record=record,
                bindings=bindings, services=platforms, bound=bound,
            )
        except InvalidCursorError:
            raise
        except Exception as exc:  # noqa: BLE001 — fail closed without logging subjects or keys
            log.error("subjects read unavailable: %s", type(exc).__name__)
            return _unavailable(_SUBJECTS_SOURCE, observed_at)
        if outcome.status is not OutcomeStatus.COMPLETE:
            return _unavailable(_SUBJECTS_SOURCE, observed_at)
        if page is None:
            return _nothing_found(_SUBJECTS_SOURCE, observed_at)
        cursor = None
        if page.after is not None:
            place = page.after.id if isinstance(page.after, Identity) else ""
            cursor = encode_cursor({"v": 1, "f": digest, "after": place})
        payload: Page[HoldingsItem] = Page(
            items=tuple(_project_holdings(item) for item in page.subjects),
            order="anyone,name,id", next_cursor=cursor, complete=not page.partial)
        return _ok(_SUBJECTS_SOURCE, observed_at, payload, partial=page.partial)

    return CollectionRoute(
        contract=ContractName.MANAGEMENT, collection="subjects", stable_name="subjects",
        summary="List who holds what within a resource the caller manages.",
        item_type=HoldingsItem, callers=frozenset({CallerKind.PERSON}),
        list_handler=_list, query_type=SubjectsQuery, paged=True,
        query_body_type=SubjectsSearch, query_handler=_list,
        description="Who holds what within a resource the caller manages, `anyone` first and "
        "then in the order of `people`: by name with case ignored, the nameless last, then by id.",
    )
