"""Route declaration for `management` `instances`: the other agents of this installation, for
whoever holds a management action on this one (docs/design/web/control-panel.md «The area»). It is
told from the file that `nora instance` keeps at the host, and nothing is asked of another agent."""

from __future__ import annotations

import json
import logging
from datetime import UTC, datetime
from pathlib import Path

from pydantic import BaseModel, Field

from nora.app.status_api import ByManagement
from nora.domain.api import (
    CallerKind,
    ContractName,
    Page,
    Read,
    ReadOutcome,
    ReadRequest,
    Scope,
    ScopeKind,
)
from nora.domain.managed import OutcomeStatus
from nora.web.v1 import CollectionRoute

log = logging.getLogger("nora.app.instances_api")

_SOURCE = "management.instances"
_SELF = Scope(kind=ScopeKind.SELF)
#: Mounted into the door where the host has several agents (scripts/instance/neighbours.py).
_HERE = Path("/app/instances/agents.json")


class InstanceItem(BaseModel):
    """Another agent of this installation. Each has a sign-in of its own."""

    id: str = Field(description="What it is called at the host.")
    name: str = Field(description="What people call it.")
    url: str = Field(description="Where its own web app is.")


def _others(here: Path, own: str) -> tuple[InstanceItem, ...]:
    """Every agent of the host but the one at `own`. A file that cannot be read raises."""
    if not here.exists():
        return ()
    told = json.loads(here.read_text(encoding="utf-8"))
    found = (InstanceItem(id=name, **told[name]) for name in sorted(told))
    return tuple(one for one in found if one.url != own)


def instances_route(
    *, by_management: ByManagement, own: str, here: Path = _HERE,
) -> CollectionRoute[InstanceItem]:
    """Declare `management` `instances`. `by_management` says who manages this instance, whose own
    address is `own`; anybody else is answered as if there were no other."""

    async def _list(request: ReadRequest) -> Read[Page[InstanceItem]]:
        async def _read(theirs: bool) -> tuple[InstanceItem, ...] | None:
            return _others(here, own) if theirs else None

        observed_at = datetime.now(UTC)
        try:
            outcome, found = await by_management(request.caller, _read)
        except Exception as exc:  # noqa: BLE001 — fail closed: it is not known
            log.error("instances read unavailable: %s", type(exc).__name__)
            outcome, found = None, None
        if outcome is None or outcome.status is not OutcomeStatus.COMPLETE:
            return Read(outcome=ReadOutcome.UNAVAILABLE, payload=None, observed_at=observed_at,
                        source=_SOURCE, scope=_SELF, failed_sources=(_SOURCE,), complete=False)
        return Read(
            outcome=ReadOutcome.OK if found else ReadOutcome.NOTHING_FOUND,
            payload=Page(items=found, order="id") if found else None,
            observed_at=observed_at, source=_SOURCE, scope=_SELF)

    return CollectionRoute(
        contract=ContractName.MANAGEMENT, collection="instances", stable_name="instances",
        item_name="instance", summary="List the other agents of this installation.",
        item_type=InstanceItem, callers=frozenset({CallerKind.PERSON}), list_handler=_list,
        description="The other agents that run where this one does, with their addresses, for "
        "whoever holds a management action on this instance; nothing found where there is none, "
        "and for anybody else.",
    )
