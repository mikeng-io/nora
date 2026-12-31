"""The real readers of documents over managed identity, for the doors that ask them."""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from nora.access import IdentityAccess
from nora.agent.lineage import LineagePolicy
from nora.agent.own_pages import OwnPages
from nora.documents.wire import ClearedReaders
from nora.domain.documents import DocumentReaders, RoomKey
from nora.policy import Conversation, Policy
from nora.testing.managed import FakeIdentityRegistry


def _managed(
    rooms: Iterable[RoomKey], *, bindings: Any, topology: Any, authority: Any, unit: str,
    policy: Policy | None,
) -> tuple[IdentityAccess, LineagePolicy]:
    held = tuple(Conversation(platform, frozenset({address}), frozenset(), unit=unit,
                              primary_id=address) for platform, address in rooms)
    policy = policy or Policy(held, _by_id={(r.platform, r.primary_id): r for r in held})
    access = IdentityAccess(bindings=bindings, topology=topology, authority=authority,
                            registry=FakeIdentityRegistry())
    return access, LineagePolicy.from_policy(policy, access=access)


def managed_readers(
    rooms: Iterable[RoomKey] = (), *, bindings: Any, topology: Any, authority: Any,
    unit: str = "", policy: Policy | None = None,
) -> DocumentReaders:
    """Over `policy`, or over a unit of just these rooms."""
    return ClearedReaders(*_managed(rooms, bindings=bindings, topology=topology,
                                    authority=authority, unit=unit, policy=policy))


def managed_pages(
    rooms: Iterable[RoomKey] = (), *, bindings: Any, topology: Any, authority: Any,
    unit: str = "", policy: Policy | None = None,
) -> OwnPages:
    """What the same people's own pages may show them."""
    return OwnPages(*_managed(rooms, bindings=bindings, topology=topology,
                              authority=authority, unit=unit, policy=policy))
