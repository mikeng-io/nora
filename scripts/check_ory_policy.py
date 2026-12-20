"""Check the committed permission contract against a disposable local Keto via `KetoGrantStore`.

Pass its read/write URLs explicitly. This writes generated statements and containment and
removes them afterwards; it never provisions a service or uses live identities.
"""

from __future__ import annotations

import argparse
import asyncio
from collections.abc import Sequence
from urllib.parse import urlsplit
from uuid import uuid4

import aiohttp

from nora.domain.access_contract import (
    ANYONE,
    Action,
    Effect,
    Identity,
    Question,
    RegisteredResource,
    ResourceAddress,
    ResourceKind,
    Statement,
    authored,
    evaluate,
)
from nora.domain.access_contract import Verdict as ContractVerdict
from nora.domain.managed import OutcomeStatus, Verdict
from nora.infra.ory import KetoClient
from nora.people import KetoGrantStore


class _ContractRegistry:
    def __init__(
        self,
        resources: Sequence[RegisteredResource],
        *,
        primary: ResourceAddress | None = None,
        direct_owners: dict[ResourceAddress, Identity] | None = None,
    ) -> None:
        self._by_addr = {r.address: r for r in resources}
        self._ordered = tuple(resources)
        self._primary = primary
        self._direct_owners = direct_owners or {}

    def lookup(self, address: ResourceAddress) -> RegisteredResource | None:
        return self._by_addr.get(address)

    def registered(self) -> tuple[RegisteredResource, ...]:
        return self._ordered

    def primary_unit(self) -> ResourceAddress | None:
        return self._primary

    def workspaces(self) -> frozenset[ResourceAddress]:
        return frozenset(
            r.address for r in self._ordered if r.address.kind is ResourceKind.WORKSPACE
        )

    def direct_room_identity(self, address: ResourceAddress) -> Identity | None:
        return self._direct_owners.get(address)


async def _check_policy_async(read_url: str, write_url: str) -> int:
    for url in (read_url, write_url):
        if urlsplit(url).scheme != "http" or urlsplit(url).hostname not in {
            "127.0.0.1",
            "localhost",
            "::1",
        }:
            raise ValueError("the contract check requires a disposable local Keto")

    prefix = f"contract-{uuid4().hex}"
    alice = Identity(f"{prefix}-alice")
    bob = Identity(f"{prefix}-bob")
    ws = ResourceAddress(ResourceKind.WORKSPACE, f"{prefix}-w")
    unit = ResourceAddress(ResourceKind.UNIT, f"{prefix}-u")
    space = ResourceAddress(ResourceKind.SPACE, f"{prefix}-s")
    room_u = ResourceAddress(ResourceKind.GROUP_ROOM, f"{prefix}-ru")
    room_s = ResourceAddress(ResourceKind.GROUP_ROOM, f"{prefix}-rs")
    direct_alice = ResourceAddress(ResourceKind.DIRECT_ROOM, alice.id)

    registry = _ContractRegistry(
        (
            RegisteredResource(ws, None),
            RegisteredResource(unit, ws),
            RegisteredResource(space, unit),
            RegisteredResource(room_u, unit),
            RegisteredResource(room_s, space),
            RegisteredResource(direct_alice, unit),
        ),
        primary=unit,
        direct_owners={direct_alice: alice},
    )
    empty_registry = _ContractRegistry(())

    senders: tuple[Identity | None, ...] = (alice, bob, None)
    resources = tuple(r.address for r in registry.registered())
    matrix = tuple(
        Question(sender=sender, suspended=False, action=action, resource=resource)
        for sender in senders
        for resource in resources
        for action in Action
    )

    scenarios: tuple[tuple[Statement, ...], ...] = (
        (),
        # Downward inheritance + direct + open space
        (
            Statement(alice, Action.SPEAK, ws, Effect.ALLOW, authored()),
            Statement(alice, Action.VIEW, ws, Effect.ALLOW, authored()),
            Statement(alice, Action.MANAGE_MEMBERS, ws, Effect.ALLOW, authored()),
            Statement(alice, Action.MANAGE_GRANTS, unit, Effect.ALLOW, authored()),
            Statement(alice, Action.DELEGATE, space, Effect.ALLOW, authored()),
            Statement(alice, Action.DIRECT, unit, Effect.ALLOW, authored()),
            Statement(ANYONE, Action.SPEAK, space, Effect.ALLOW, authored()),
            Statement(ANYONE, Action.VIEW, room_u, Effect.ALLOW, authored()),
        ),
        # Per-action deny wins without disturbing sibling permits or other subjects
        (
            Statement(alice, Action.SPEAK, ws, Effect.ALLOW, authored()),
            Statement(alice, Action.VIEW, ws, Effect.ALLOW, authored()),
            Statement(alice, Action.SPEAK, unit, Effect.DENY, authored()),
            Statement(alice, Action.DIRECT, unit, Effect.ALLOW, authored()),
            Statement(alice, Action.DIRECT, ws, Effect.DENY, authored()),
            Statement(ANYONE, Action.SPEAK, space, Effect.ALLOW, authored()),
            Statement(bob, Action.SPEAK, room_s, Effect.DENY, authored()),
        ),
    )

    checks = 0
    async with aiohttp.ClientSession() as session:
        store = KetoGrantStore(KetoClient(session, read_url, write_url))
        try:
            for statements in scenarios:
                outcome = await store.rebuild(registry, statements)
                if outcome.status is not OutcomeStatus.COMPLETE:
                    raise AssertionError(("rebuild", outcome))
                answers = await store.ask(matrix, registry)
                for question, actual in zip(matrix, answers, strict=True):
                    expected = evaluate(question, statements, registry)
                    if actual.verdict is Verdict.UNAVAILABLE:
                        raise AssertionError(("unavailable", question, actual))
                    if (actual.verdict is Verdict.ALLOWED) != (
                        expected is ContractVerdict.ALLOWED
                    ):
                        raise AssertionError((question, expected, actual))
                    checks += 1
            return checks
        finally:
            cleaned = await store.rebuild(empty_registry, ())
            if cleaned.status is not OutcomeStatus.COMPLETE:
                raise AssertionError(("cleanup", cleaned))


def check_policy(read_url: str, write_url: str) -> int:
    return asyncio.run(_check_policy_async(read_url, write_url))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--read-url", required=True)
    parser.add_argument("--write-url", required=True)
    args = parser.parse_args()
    print(f"Keto permission checks passed: {check_policy(args.read_url, args.write_url)}")
