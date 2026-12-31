"""The operations at the public door that change Nora herself: her settings, prices, features,
connections, platforms signed in again and the steps of setting up."""

from __future__ import annotations

import functools

from nora.app.connection_operations import connection_operations_route
from nora.app.connections_api import Connections, manages_credentials
from nora.app.feature_api import feature_operations_route
from nora.app.management_routes import who_connects
from nora.app.prices_api import DoorPrices, price_operations_route
from nora.app.relink_api import relink_operations_route
from nora.app.set_up_steps_api import SetUpSteps, may_do, step_operations_route
from nora.app.settings_api import DoorSettings, manages_settings
from nora.app.settings_operations_api import setting_operations_route
from nora.domain.managed_ports import TopologySource
from nora.infra.sql.features import SqlFeatures
from nora.infra.sql.relinks import SqlRelinks
from nora.people import AuthorityService, looks_after_primary, read_by_management
from nora.web.v1 import OperationRoute
from nora.web.v1.operations import FreshProofCheck


def instance_operations(
    relinks: SqlRelinks | None, features: SqlFeatures | None, settings: DoorSettings | None,
    prices: DoorPrices | None, connections: Connections | None, steps: SetUpSteps | None,
    topology: TopologySource, authority: AuthorityService, fresh_proof: FreshProofCheck,
) -> list[OperationRoute]:
    """What only whoever looks after the primary unit, or manages settings or credentials, may."""
    theirs = functools.partial(read_by_management, topology=topology, authority=authority,
                               manages=looks_after_primary)
    of_settings = functools.partial(read_by_management, topology=topology, authority=authority,
                                    manages=manages_settings)
    of_credentials = functools.partial(read_by_management, topology=topology, authority=authority,
                                       manages=manages_credentials)
    routes = []
    if relinks is not None:
        routes.append(relink_operations_route(
            relinks, fresh_proof=fresh_proof, by_management=of_credentials))
    if features is not None:
        routes.append(feature_operations_route(
            features, fresh_proof=fresh_proof, by_management=theirs))
    if connections is not None:
        routes.append(connection_operations_route(
            connections, who=who_connects(topology, authority), fresh_proof=fresh_proof))
    if settings is not None:
        routes.append(setting_operations_route(
            settings.requests, at_host=settings.at_host, fresh_proof=fresh_proof,
            by_management=of_settings))
    if prices is not None:
        routes.append(price_operations_route(
            prices, fresh_proof=fresh_proof, by_management=of_settings))
    if steps is not None:
        routes.append(step_operations_route(
            steps.record, fresh_proof=fresh_proof, by_management=lambda step: functools.partial(
                read_by_management, topology=topology, authority=authority,
                manages=may_do(step))))
    return routes
