"""What the private door serves the operator at the host beside the measured `system`: the
`management` reads and changes of the whole instance, who is suspended, and the lessons
(docs/design/api/callers.md).

They are the same routes the public door gives people, over the same stores. Here the credential is
the authority, so no statement is asked for and no fresh proof."""

from __future__ import annotations

from collections.abc import Callable, Collection
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any
from zoneinfo import ZoneInfo

from nora import memory, music, people
from nora.app.connection_operations import connection_operations_route
from nora.app.connections_api import Connections, connections_route, door_connections
from nora.app.feature_api import feature_operations_route
from nora.app.operator_caller import OPERATOR_ALONE, operator_holds
from nora.app.prices_api import DoorPrices, price_operations_route, prices_route
from nora.app.settings_api import DoorSettings, settings_routes
from nora.app.settings_operations_api import setting_operations_route
from nora.app.setup_api import Setup, setups_route
from nora.app.status_api import RecordedHealth, recorded_parts
from nora.app.usage_api import UsageReads, usage_routes
from nora.infra.sql.features import SqlFeatures
from nora.infra.sql.health_history import SqlHealthHistory
from nora.infra.sql.prices import SqlPrices
from nora.infra.sql.setting_reads import (
    CHANGES_OF_CONNECTIONS,
    CHANGES_OF_SETTINGS,
    SqlSettingReads,
)
from nora.infra.sql.setting_requests import SqlSettingRequests
from nora.infra.sql.setup_reads import SqlSetupReads
from nora.infra.sql.usage import SqlUsage
from nora.memory import LessonCorrections, Lessons
from nora.people import SuspendOperations
from nora.web.v1 import CollectionRoute, OperationRoute

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncEngine

    from nora.access import IdentityAccess
    from nora.config import Config
    from nora.people import ManagedServices
    from nora.policy import Policy

_HOLDS = operator_holds(held=True)
_CONNECTS = operator_holds(held="everything")
_CHANGES = operator_holds(held=frozenset({*CHANGES_OF_SETTINGS, *CHANGES_OF_CONNECTIONS}))


@dataclass(frozen=True)
class OperatorParts:
    """What the operator reads and changes. A part that is not here has no route."""

    settings: DoorSettings | None = None
    connections: Connections | None = None
    prices: DoorPrices | None = None
    usage: UsageReads | None = None
    features: SqlFeatures | None = None
    setup: Setup | None = None
    lessons: Lessons | None = None
    #: The units that are on.
    units: Callable[[], Collection[str]] = frozenset
    corrections: LessonCorrections | None = None
    suspensions: SuspendOperations | None = None


def operator_parts(
    cfg: Config, engine: AsyncEngine, *, policy: Policy, access: IdentityAccess,
    services: ManagedServices | None = None,
) -> OperatorParts:
    """Every part, over the running Nora's own database and record."""
    names = music.wire.person_names(access.person)
    health = RecordedHealth(recorded_parts(cfg), SqlHealthHistory(engine))
    features, lessons = SqlFeatures(engine), memory.wire.SqlLessons(engine)
    return OperatorParts(
        settings=DoorSettings(cfg, SqlSettingReads(engine), SqlSettingRequests(engine), names),
        connections=door_connections(cfg, engine, policy, health, names),
        prices=DoorPrices(SqlPrices(engine), names),
        usage=UsageReads(SqlUsage(engine), cfg.cognition.timezone, policy.unit_name,
                         policy.named_units),
        features=features,
        setup=Setup.from_config(
            cfg, policy, health, SqlSetupReads(engine), features=features, names=names),
        lessons=lessons, units=policy.named_units,
        corrections=memory.wire.lesson_corrections(
            engine, policy, access, zone=ZoneInfo(cfg.cognition.timezone)),
        suspensions=None if services is None else SuspendOperations(services=services))


def operator_routes(parts: OperatorParts) -> tuple[CollectionRoute[Any], ...]:
    """The reads of the parts that are here."""
    routes: list[CollectionRoute[Any]] = []
    if parts.settings is not None:
        routes += settings_routes(
            parts.settings, by_management=_HOLDS, by_changes=_CHANGES, callers=OPERATOR_ALONE)
    if parts.connections is not None:
        routes.append(connections_route(
            parts.connections, who=_CONNECTS, callers=OPERATOR_ALONE))
    if parts.usage is not None:
        routes += usage_routes(parts.usage, by_management=_HOLDS, callers=OPERATOR_ALONE)
    if parts.prices is not None:
        routes.append(prices_route(parts.prices, by_management=_HOLDS, callers=OPERATOR_ALONE))
    if parts.setup is not None:
        routes.append(setups_route(parts.setup, by_management=_HOLDS, callers=OPERATOR_ALONE))
    if parts.lessons is not None:
        routes.append(memory.lessons_route(parts.lessons, units=parts.units))
    return tuple(routes)


def operator_operations(parts: OperatorParts) -> tuple[OperationRoute, ...]:
    """The changes of the parts that are here."""
    routes: list[OperationRoute] = []
    if parts.features is not None:
        routes.append(feature_operations_route(
            parts.features, by_management=_HOLDS, fresh_proof=None))
    if parts.connections is not None:
        routes.append(connection_operations_route(
            parts.connections, who=_CONNECTS, fresh_proof=None))
    if parts.settings is not None:
        routes.append(setting_operations_route(
            parts.settings.requests, at_host=parts.settings.at_host, by_management=_HOLDS,
            fresh_proof=None))
    if parts.prices is not None:
        routes.append(price_operations_route(
            parts.prices, by_management=_HOLDS, fresh_proof=None))
    if parts.corrections is not None:
        routes.append(memory.correction_operations_route(parts.corrections))
    if parts.suspensions is not None:
        routes.append(people.suspend_operations_route(parts.suspensions))
    return tuple(routes)
