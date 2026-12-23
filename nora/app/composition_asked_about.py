"""What a portal message was asked about, put together from the areas that own each kind: its name
for the public door, and what it is for the turn that answers it."""

from __future__ import annotations

import functools
import importlib
from collections.abc import Callable
from typing import Any
from urllib.parse import unquote

from nora.conversation import about_names, about_reader
from nora.domain.asked_about import AboutNames, AboutReads
from nora.domain.documents import DocumentStore
from nora.domain.managed_ports import BindingStore, TopologySource
from nora.people import AuthorityService, named_viewable_rooms, viewer_scopes


def door_names(
    *, graph: Any, documents: DocumentStore | None, bindings: BindingStore,
    topology: TopologySource | None, authority: AuthorityService | None,
    primary_unit: Callable[[], str | None], screen: Callable[[str], str | None],
) -> AboutNames:
    """The names the messages read shows. A kind whose store is not there raises when asked."""
    owners: dict[Any, AboutNames] = {}
    if topology is not None and authority is not None:
        rows, papers = _owners(graph, documents, bindings, topology, authority, primary_unit,
                               screen)
        owners |= {"thread": rows.names, "row": rows.names} if rows else {}
        owners |= {"document": papers.names} if papers else {}
    return about_names(owners)


def turn_reads(
    *, engine: Any, access: Any, lineage: Any, managed: Any, policy: Any,
    documents: DocumentStore, screen: Callable[[str], str | None],
) -> AboutReads | None:
    """What a turn's assembler asks; None without managed identity, which alone can say what a
    person may see."""
    if managed is None:
        return None
    viewer_access = functools.partial(
        viewer_scopes, topology=managed.topology, authority=managed.authority)
    graph = importlib.import_module("nora.memory").wire.graph_query_engine(
        engine, access, lineage, viewer_access=viewer_access)

    def primary_unit() -> str | None:
        address = policy.registry.primary_unit()
        return None if address is None else unquote(address.key)

    rows, papers = _owners(graph, documents, managed.bindings, managed.topology,
                           managed.authority, primary_unit, screen)
    return AboutReads(
        about_reader({"thread": rows.read, "row": rows.read, "document": papers.read}),
        about_names({"thread": rows.names, "row": rows.names, "document": papers.names}))


def _owners(
    graph: Any, documents: DocumentStore | None, bindings: BindingStore,
    topology: TopologySource, authority: AuthorityService,
    primary_unit: Callable[[], str | None], screen: Callable[[str], str | None],
) -> tuple[Any, Any]:
    """Memory's and documents' readers, each None without its store."""
    rows = None if graph is None else importlib.import_module("nora.memory").wire.asked_about(
        graph, bindings=bindings, screen=screen, primary_unit=primary_unit,
        viewer_access=functools.partial(viewer_scopes, topology=topology, authority=authority))
    papers = None if documents is None else importlib.import_module(
        "nora.documents").wire.asked_about(documents, screen=screen, named_rooms=functools.partial(
            named_viewable_rooms, topology=topology, authority=authority))
    return rows, papers
