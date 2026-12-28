"""Hand the registry of `policy.toml` over to the rows, once and whole. Rows that followed the file
until then are taken over with their ids."""

from __future__ import annotations

import uuid
from collections.abc import Collection
from types import MappingProxyType

from nora.domain.managed import OperationJournalState, OperationRecord
from nora.domain.ports import ChannelDirectory
from nora.domain.registry_rows import (
    FOLLOWED,
    IMPORTED,
    RegistryRecord,
    RegistryRefusedError,
    RegistryRows,
    row_differences,
)
from nora.domain.resource_registry import ChannelObservation
from nora.people.app.registry_change import refusals
from nora.people.app.registry_compare import SOURCES, registry_differences
from nora.people.app.registry_follow import settle
from nora.people.app.registry_from_file import rows_from_policy
from nora.policy import Policy


async def import_registry(
    record: RegistryRecord, policy: Policy, observed: Collection[ChannelObservation],
    channels: ChannelDirectory, *, apply: bool,
) -> bool:
    """Write the rows of `policy` in one operation; without `apply` only find out whether that can
    be done. False when they were handed over already. It refuses rows that somebody else changed,
    and rows that would answer otherwise than the file."""
    wanted = rows_from_policy(policy, observed)
    async with record.changing(keep=apply) as held:
        followed = held.changed_by == FOLLOWED
        standing = held.standing.without_removed()
        if not followed and standing not in (RegistryRows(), wanted):
            raise RegistryRefusedError(
                "there are rows already and they differ from the file",
                *row_differences(wanted, standing, names=SOURCES))
        if found := registry_differences(policy, wanted, observed, channels):
            raise RegistryRefusedError("the rows would not answer as the file does", *found)
        if standing == wanted and not followed:
            return False
        # Nobody asked whether the rows that followed may be answered from, so all of it is asked
        # now, as if none stood.
        if reasons := refusals(wanted, held.named):
            raise RegistryRefusedError(*reasons)
        await held.write_registry(await settle(held, wanted), OperationRecord(
            operation_id=f"registry-import:{uuid.uuid4()}", kind=IMPORTED,
            state=OperationJournalState.COMPLETE, steps=MappingProxyType({}), outcome="complete",
            snapshot=MappingProxyType({
                "units": len(wanted.units), "spaces": len(wanted.spaces),
                "rooms": len(wanted.rooms)})))
        return True
