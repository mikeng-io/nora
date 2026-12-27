"""Bring the registry of `policy.toml` into the rows, once and whole."""

from __future__ import annotations

import uuid
from collections.abc import Collection
from types import MappingProxyType

from nora.domain.managed import OperationJournalState, OperationRecord
from nora.domain.ports import ChannelDirectory
from nora.domain.registry_rows import (
    RegistryRecord,
    RegistryRefusedError,
    RegistryRows,
    row_differences,
)
from nora.domain.resource_registry import ChannelObservation
from nora.people.app.registry_change import change_registry
from nora.people.app.registry_compare import SOURCES, registry_differences
from nora.people.app.registry_from_file import rows_from_policy
from nora.policy import Policy

IMPORT_KIND = "registry_import"


async def import_registry(
    record: RegistryRecord, policy: Policy, observed: Collection[ChannelObservation],
    channels: ChannelDirectory, *, apply: bool,
) -> bool:
    """Write the rows of `policy` in one transaction with one operation; without `apply` only find
    out whether that can be done. False when they stand already. Rows that say anything else are
    left as they are, and nothing is written where they would answer otherwise than the file."""
    wanted = rows_from_policy(policy, observed)

    def edit(standing: RegistryRows) -> RegistryRows:
        if standing not in (RegistryRows(), wanted):
            raise RegistryRefusedError(
                "there are rows already and they differ from the file",
                *row_differences(wanted, standing, names=SOURCES))
        if found := registry_differences(policy, wanted, observed, channels):
            raise RegistryRefusedError("the rows would not answer as the file does", *found)
        return wanted

    counts = {"units": len(wanted.units), "spaces": len(wanted.spaces), "rooms": len(wanted.rooms)}
    return await change_registry(record, OperationRecord(
        operation_id=f"registry-import:{uuid.uuid4()}", kind=IMPORT_KIND,
        state=OperationJournalState.COMPLETE, steps=MappingProxyType({}), outcome="complete",
        snapshot=MappingProxyType(counts)), edit, apply=apply)
