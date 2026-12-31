"""What a portal message was asked about, put together from the areas that own each kind: its name
for the public door, and what it is for the turn that answers it. Beside it, the map as that turn
reads it."""

from __future__ import annotations

import functools
from collections.abc import Callable
from typing import Any
from urllib.parse import unquote

import nora.documents as documents_area
import nora.location as location_area
import nora.memory as memory_area
import nora.people as people_area
from nora.app.audience import AudienceHistory
from nora.conversation import about_names, about_reader
from nora.domain.asked_about import AboutNames, AboutReads
from nora.domain.documents import DocumentReaders, DocumentStore
from nora.domain.managed_ports import BindingStore, TopologySource
from nora.people import AuthorityService, named_viewable_rooms, viewer_scopes


def door_names(
    *, graph: Any, documents: DocumentStore | None, document_readers: DocumentReaders | None,
    bindings: BindingStore,
    topology: TopologySource | None, authority: AuthorityService | None,
    primary_unit: Callable[[], str | None], screen: Callable[[str], str | None],
    people: Any = None, places: Any = None,
) -> AboutNames:
    """The names the messages read shows, `people` and `places` being the door's own reads. A kind
    whose store is not there raises when asked."""
    owners: dict[Any, AboutNames] = {}
    if people is not None:
        owners["person"] = people_area.wire.asked_about(
            people, primary_unit=primary_unit, screen=screen).names
    if places is not None:
        owners["place"] = location_area.wire.asked_about(
            places, primary_unit=primary_unit, screen=screen).names
    if topology is not None and authority is not None:
        rows, papers = _owners(graph, documents, document_readers, bindings, topology, authority,
                               primary_unit, screen)
        owners |= {"thread": rows.names, "row": rows.names} if rows else {}
        owners |= {"document": papers.names} if papers else {}
    return about_names(owners)


def turn_reads(
    *, cfg: Any, metrics: Any, engine: Any, access: Any, lineage: Any, managed: Any, policy: Any,
    documents: DocumentStore, screen: Callable[[str], str | None],
) -> AboutReads | None:
    """What a turn's assembler asks; None without managed identity, which alone can say what a
    person may see."""
    if managed is None:
        return None
    viewer_access = functools.partial(
        viewer_scopes, topology=managed.topology, authority=managed.authority)
    graph = memory_area.wire.graph_query_engine(
        engine, access, lineage, viewer_access=viewer_access)

    def primary_unit() -> str | None:
        address = policy.registry.primary_unit()
        return None if address is None else unquote(address.key)

    rows, papers = _owners(
        graph, documents, documents_area.wire.ClearedReaders(
            access, lineage, refresh=policy.refresh), managed.bindings,
        managed.topology, managed.authority, primary_unit, screen)
    people = people_area.wire.asked_about(
        people_area.wire.door_people(engine, managed, room_label=lambda _platform, _key: "").reach,
        primary_unit=primary_unit, screen=screen)
    places = location_area.wire.asked_about(
        _places(cfg, metrics, engine, access, managed, policy),
        primary_unit=primary_unit, screen=screen)
    owners: dict[Any, Any] = {
        "thread": rows, "row": rows, "document": papers, "person": people, "place": places}
    return AboutReads(about_reader({kind: owner.read for kind, owner in owners.items()}),
                      about_names({kind: owner.names for kind, owner in owners.items()}))


def _places(cfg: Any, metrics: Any, engine: Any, access: Any, managed: Any, policy: Any) -> Any:
    """The saved places a person's map shows them."""
    location = location_area.wire
    return location.door_places(
        engine, positions=location.positions_store(cfg, engine, metrics, access),
        member_units=access.member_units, bindings=managed.bindings,
        current_circles=access.current_circles, named_rooms=functools.partial(
            named_viewable_rooms, topology=managed.topology, authority=managed.authority),
        location_unit=policy.location_unit,
    ).reads


def map_reads(
    *, cfg: Any, metrics: Any, engine: Any, access: Any, managed: Any, policy: Any,
) -> Any:
    """What her position tools read in a person's own web chat; None without managed identity."""
    if managed is None:
        return None
    location, memory = location_area.wire, memory_area.wire
    return location.map_reads(
        location.past_days(cfg, memory.SqlPastDays(engine), AudienceHistory(engine)),
        store=location.positions_store(cfg, engine, metrics, access),
        bindings=managed.bindings, current_circles=access.current_circles,
        named_rooms=functools.partial(
            named_viewable_rooms, topology=managed.topology, authority=managed.authority),
        location_unit=policy.location_unit,
        grounds=_places(cfg, metrics, engine, access, managed, policy).grounds)


def _owners(
    graph: Any, documents: DocumentStore | None, readers: DocumentReaders | None,
    bindings: BindingStore, topology: TopologySource, authority: AuthorityService,
    primary_unit: Callable[[], str | None], screen: Callable[[str], str | None],
) -> tuple[Any, Any]:
    """Memory's and documents' readers, each None without its store."""
    rows = None if graph is None else memory_area.wire.asked_about(
        graph, bindings=bindings, screen=screen, primary_unit=primary_unit,
        viewer_access=functools.partial(viewer_scopes, topology=topology, authority=authority))
    papers = None if documents is None or readers is None else documents_area.wire.asked_about(
        documents, screen=screen, readers=readers)
    return rows, papers
