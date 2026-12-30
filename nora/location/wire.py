import logging
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, replace
from datetime import timedelta
from typing import Any

from nora.agent.whereis import Circle, circles_from_persons
from nora.app.composition_readers import reverse_geocoder
from nora.app.known_services import GOOGLE_MAPS
from nora.domain.changes import ChangeAudience
from nora.domain.live import LiveSequence
from nora.domain.managed_ports import BindingStore
from nora.infra.sql.mobility import SqlMobilityStore
from nora.infra.sql.presence import PresenceStore
from nora.location.adapters.place_store import SqlPlaceStore
from nora.location.adapters.selected_presence import SelectedPresenceStore
from nora.location.adapters.tools import build as _build
from nora.location.adapters.tools import scoped as _scoped
from nora.location.app.asked_about import AskedAboutPlaces
from nora.location.app.days import DaySources, PastDayReads
from nora.location.app.map_reads import MapReads
from nora.location.app.place_ids import PlaceNames, place_names
from nora.location.app.places import (
    MemberUnits,
    PlaceChangeAudience,
    PlaceOperations,
    PlaceReads,
)
from nora.location.app.positions import (
    CurrentCircles,
    Grounds,
    LocationUnit,
    NamedRooms,
    PositionReads,
)
from nora.location.domain.rides import RailLine, RideGuesser
from nora.location.domain.saved_places import UnitPlace

"""Compose this area's tool adapters from shared dependencies."""


def tool_specs(deps):
    if isinstance(deps.mobility, SqlMobilityStore):
        unit = deps._unit()
        deps = replace(
            deps,
            collaborators=replace(
                deps.collaborators,
                location=replace(
                    deps.collaborators.location,
                    mobility=deps.mobility.for_audience(unit) if unit else None,
                ),
            ),
        )
    return _build(deps)


def scoped_tool_specs(deps, factories):
    """Specs for tools built over the room's scoped circle reader, each guarded like this
    area's own: what a plugin's location-bound tools are built through."""
    return _scoped(deps, factories)


def been_iso_impl(deps):
    from nora.location.adapters.tools.presence import _make__been_iso

    return _make__been_iso(deps)


log = logging.getLogger("nora.app.composition")


@dataclass(frozen=True)
class StoresWiring:
    mobility: Any


def stores(engine) -> StoresWiring:
    # The dashboard consumer reads the derived analytics tables through the
    # same pool as every other Nora store. A second engine would fork the pool
    # and violate the one-pool, one-lifecycle composition rule.
    mobility = SqlMobilityStore(engine)
    return StoresWiring(mobility=mobility)


@dataclass(frozen=True)
class RouteWiring:
    route_client: Any


def route(cfg) -> RouteWiring:
    # Require enablement and a key for Google routes.
    route_client = None
    if cfg.route.enabled:
        route_key = cfg.key_for(GOOGLE_MAPS, cfg.credentials.get(cfg.route.api_key_env, ""))
        if route_key:
            from nora.infra.routes.client import RouteClient

            route_client = RouteClient(
                api_key=route_key, routes_url=cfg.route.routes_url,
                places_url=cfg.route.places_url,
                region_code=cfg.route.region_code, language_code=cfg.route.language_code,
            )
        else:
            log.warning(
                "route enabled but the variable [route] api_key_env names is unset — "
                "routing stays unavailable",
            )
    return RouteWiring(route_client=route_client)


@dataclass(frozen=True)
class PresenceWiring:
    presence_circles: Any
    presence_store: Any


def presence(cfg, engine, metrics, persons, access=None) -> PresenceWiring:
    # Presence needs at least one configured circle as well as enablement.
    presence_store: PresenceStore | None = None
    # Life360 membership is file-only data: under managed the circles read is
    # absent — never a stale file answer — and `whereis` answers `unavailable`.
    presence_circles: Sequence[Circle] = (
        ()
        if access is not None and not access.is_file_backend
        else LiveSequence(lambda: circles_from_persons(persons))
    )
    if cfg.presence.enabled:
        store_type = (SelectedPresenceStore
                      if access is not None and not access.is_file_backend else PresenceStore)
        selected = {"access": access} if store_type is SelectedPresenceStore else {}
        presence_store = store_type(
            engine, **selected,
            retention_days=cfg.presence.retention_days,
            metrics=metrics,
            registration=engine.get_execution_options().get("item_registration"),
        )
    return PresenceWiring(presence_circles=presence_circles, presence_store=presence_store)


def positions_store(cfg, engine, metrics, access) -> SelectedPresenceStore:
    """The positions read's store under managed access, built whether or not this process collects:
    without the collector's circles the read is unavailable, never empty."""
    return SelectedPresenceStore(engine, access=access,
                                 retention_days=cfg.presence.retention_days, metrics=metrics)


def past_days(cfg, episodes, audiences, rail_lines: Sequence[RailLine] = ()) -> DaySources:
    """What the map's past days are read from: `episodes`, the graph's stays and trips,
    `audiences`, the audience as it was recorded, and the region's railway where one is known."""
    analytics = cfg.analytics
    return DaySources(
        episodes=episodes, audiences=audiences, timezone=cfg.cognition.timezone,
        kept=timedelta(days=cfg.presence.retention_days),
        poll_gap_ms=int(analytics.health_max_poll_gap_seconds * 1000),
        together_radius_m=analytics.colocation_radius_m,
        together_min_ms=int(analytics.colocation_min_overlap_seconds * 1000),
        rides=RideGuesser(rail_lines) if rail_lines else None,
    )


def map_reads(
    sources: DaySources, *, store: Any, bindings: BindingStore, named_rooms: NamedRooms,
    current_circles: CurrentCircles, location_unit: LocationUnit, grounds: Grounds | None = None,
    **clock: Any,
) -> MapReads:
    """The map's reads as its routes make them, for what Nora tells a person in their own chat."""
    shared = {"store": store, "bindings": bindings, "named_rooms": named_rooms,
              "current_circles": current_circles, "location_unit": location_unit, **clock}
    days = PastDayReads(sources=sources, store=store, bindings=bindings,
                        location_unit=location_unit, positions=PositionReads(**shared), **clock)
    return MapReads(PositionReads(**shared, staying=days.staying, grounds=grounds), days,
                    sources.timezone)


@dataclass(frozen=True)
class DoorPlaces:
    """What the public door's saved places are built over: their reads, their operations and who
    is told of a change."""

    reads: PlaceReads
    operations: PlaceOperations
    audience: ChangeAudience


def door_places(
    engine: Any, *, positions: Any, bindings: BindingStore, member_units: MemberUnits,
    named_rooms: NamedRooms, current_circles: CurrentCircles, location_unit: LocationUnit,
) -> DoorPlaces:
    """The saved places the door serves: a unit's to its members, a circle's to who shares there."""
    store = SqlPlaceStore(engine)
    people = PositionReads(store=positions, bindings=bindings, named_rooms=named_rooms,
                           current_circles=current_circles, location_unit=location_unit)
    reads = PlaceReads(store=store, positions=people, bindings=bindings,
                       member_units=member_units, location_unit=location_unit)
    return DoorPlaces(reads=reads, audience=PlaceChangeAudience(reads),
                      operations=PlaceOperations(store=store, reads=reads))


def asked_about(
    reads: PlaceReads, *, primary_unit: Callable[[], str | None],
    screen: Callable[[str], str | None],
) -> AskedAboutPlaces:
    return AskedAboutPlaces(reads=reads, primary_unit=primary_unit, screen=screen)


def unit_places(engine: Any) -> Callable[[str], Awaitable[tuple[UnitPlace, ...]]]:
    """The places people saved for a unit, as Nora's own tools look them up."""
    store = SqlPlaceStore(engine)
    return lambda unit: store.of_units(frozenset({unit}))


def saved_place_names(engine: Any) -> PlaceNames:
    """Which saved place a name is, for an intention that says where."""
    return place_names(SqlPlaceStore(engine))


@dataclass(frozen=True)
class RefreshWiring:
    refresher: Any


def refresh(cfg, presence_store) -> RefreshWiring:
    # With presence and a refresh URL, request a fresh fix before reading storage. Without a URL,
    # location_read stays read-only.
    refresher = None
    if cfg.presence.refresh_url and presence_store is not None:
        from nora.infra.presence_refresh import HttpLocationRefresher

        refresher = HttpLocationRefresher(
            base_url=cfg.presence.refresh_url,
            key=(cfg.credentials.get(cfg.presence.directory_key_env, "")
                 if cfg.identity.backend == "managed" else ""),
            # The margin covers the poll deadline only. Two Life360 calls plus polling can still
            # exceed it.
            timeout_seconds=cfg.presence.refresh_timeout_seconds + 2.0,
        )
    return RefreshWiring(refresher=refresher)


@dataclass(frozen=True)
class GeocoderWiring:
    geocoder: Any


def geocoder(cfg, engine) -> GeocoderWiring:
    # Geocode missing addresses only on demand so the collector sends no fixes to Google.
    from nora.infra.sql.geocode_cache import SqlGeocodeCacheStore

    geocode_cache_store = SqlGeocodeCacheStore(engine)
    geocoder = reverse_geocoder(cfg, cfg.credentials, cache_store=geocode_cache_store)
    return GeocoderWiring(geocoder=geocoder)
