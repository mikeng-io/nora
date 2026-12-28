"""The public door's routes for whom a person sees, what they manage and how Nora is."""

from __future__ import annotations

import functools
from collections.abc import Callable, Mapping
from typing import Any

from nora.app.connections_api import (
    Connections,
    WhoConnects,
    connections_route,
    held_of,
)
from nora.app.installation_api import InstallationItem, installations_route
from nora.app.instances_api import instances_route
from nora.app.prices_api import DoorPrices, prices_route
from nora.app.set_up_steps_api import SetUpSteps, manages_instance, set_up_steps_route
from nora.app.settings_api import (
    DoorSettings,
    manages_settings,
    settings_routes,
    told_changes,
)
from nora.app.setup_api import Setup, setups_route
from nora.app.status_api import RecordedHealth, recorded_health_route
from nora.app.usage_api import UsageReads, usage_routes
from nora.domain.managed_ports import BindingStore, StatementReads, TopologySource
from nora.infra.sql.features import SqlFeatures
from nora.people import (
    AuthorityService,
    DoorPeople,
    RecognitionOperations,
    RegistryReads,
    SessionAuthority,
    SocialChoiceOperations,
    StatementRecord,
    identities_route,
    looks_after_instance,
    manage_people_routes,
    read_by_management,
    resources_route,
    rooms_route,
    statements_route,
    subjects_route,
)
from nora.web.v1 import CollectionRoute


def who_connects(topology: TopologySource, authority: AuthorityService) -> WhoConnects:
    """What somebody may do with connections here."""
    return functools.partial(
        read_by_management, topology=topology, authority=authority,
        manages=functools.partial(held_of, given=topology.management_actions))


def management_routes(
    *,
    bindings: BindingStore,
    topology: TopologySource | None,
    authority: AuthorityService | None,
    room_label: Callable[[str, str], str] | None,
    server_label: Callable[[str, str], str] | None,
    unit_label: Callable[[str], str],
    statement_reads: StatementReads | None,
    statements: StatementRecord | None,
    roster_services: Mapping[str, frozenset[str]] | None,
    recorded_health: RecordedHealth | None,
    sessions: SessionAuthority,
    installation: InstallationItem | None,
    people: DoorPeople | None,
    recognition: RecognitionOperations | None,
    social: SocialChoiceOperations | None,
    setup: Setup | None,
    features: SqlFeatures | None,
    connections: Connections | None,
    settings: DoorSettings | None,
    usage: UsageReads | None,
    prices: DoorPrices | None,
    steps: SetUpSteps | None,
    registry: RegistryReads | None = None,
) -> list[CollectionRoute[Any]]:
    """Whom a person sees, the rooms they may view, what they manage, and Nora's state and offer."""
    reach = None if people is None else people.reach
    routes: list[CollectionRoute[Any]] = [
        identities_route(
            bindings=bindings, recognition=recognition, social=social, people=reach)]
    if topology is not None and authority is not None and room_label is not None:
        routes.append(rooms_route(
            bindings=bindings, topology=topology, authority=authority, room_label=room_label,
            server_label=server_label, unit_label=unit_label, people=reach,
        ))
    if topology is not None and authority is not None:
        routes.append(resources_route(
            topology=topology, authority=authority, room_label=room_label,
            server_label=server_label, unit_label=unit_label, registry=registry))
    if recorded_health is not None:
        if topology is None or authority is None:
            raise ValueError("recorded_health, topology and authority go together")
        routes.append(recorded_health_route(
            health=recorded_health, by_management=functools.partial(
                read_by_management, topology=topology, authority=authority)))
    if setup is not None:
        if topology is None or authority is None:
            raise ValueError("setup, topology and authority go together")
        routes.append(setups_route(setup, by_management=functools.partial(
            read_by_management, topology=topology, authority=authority,
            manages=looks_after_instance)))
    if steps is not None:
        if topology is None or authority is None:
            raise ValueError("steps, topology and authority go together")
        theirs = functools.partial(
            read_by_management, topology=topology, authority=authority, manages=manages_instance)
        routes.append(set_up_steps_route(steps, by_management=theirs))
        routes.append(instances_route(
            by_management=theirs, own=steps.cfg.api.public.portal_origin))
    if connections is not None:
        if topology is None or authority is None:
            raise ValueError("connections, topology and authority go together")
        routes.append(connections_route(connections, who=who_connects(topology, authority)))
    if settings is not None:
        if topology is None or authority is None:
            raise ValueError("settings, topology and authority go together")
        asked = functools.partial(read_by_management, topology=topology, authority=authority)
        routes += settings_routes(
            settings, by_management=functools.partial(asked, manages=manages_settings),
            by_changes=functools.partial(asked, manages=told_changes))
    if usage is not None:
        if topology is None or authority is None:
            raise ValueError("usage, topology and authority go together")
        routes += usage_routes(usage, by_management=functools.partial(
            read_by_management, topology=topology, authority=authority,
            manages=manages_settings))
    if prices is not None:
        if topology is None or authority is None:
            raise ValueError("prices, topology and authority go together")
        routes.append(prices_route(prices, by_management=functools.partial(
            read_by_management, topology=topology, authority=authority,
            manages=manages_settings)))
    if installation is not None:
        routes.append(installations_route(installation, features=features))
    if statement_reads is not None or statements is not None:
        if statement_reads is None or statements is None or topology is None or authority is None:
            raise ValueError("statement_reads, statements, topology and authority go together")
        routes.append(statements_route(
            topology=topology, authority=authority, reads=statement_reads, record=statements,
            bindings=bindings, services=roster_services,
        ))
        routes.append(subjects_route(
            topology=topology, authority=authority, reads=statement_reads, record=statements,
            bindings=bindings, services=roster_services,
        ))
        routes += manage_people_routes(
            topology=topology, authority=authority, reads=statement_reads, sessions=sessions,
            services=roster_services,
            member_lists=None if people is None else people.member_lists,
        )
    return routes
