"""An install from before the instance has an entry in Keto that names a namespace nothing writes
any more. The first publish replaces it, though Keto deletes only what names a declared one."""

from __future__ import annotations

import aiohttp

from nora.domain.managed import OutcomeStatus
from nora.domain.resource_registry import Conversation
from nora.infra.ory import KetoClient, RelationTuple
from nora.people import KetoGrantStore
from nora.policy import Policy
from tests.integration.managed_ory import keto_module as keto_module

_ROOM = Conversation("signal", frozenset({"generated"}), None, unit="friends")
_LEFT = RelationTuple("Unit", "friends", "workspace", subject_set=("Workspace", "home"))


async def test_the_first_publish_replaces_what_the_release_before_left(
    keto_module: tuple[str, str],
) -> None:
    async with aiohttp.ClientSession() as session:
        client = KetoClient(session, *keto_module)
        assert (await client.patch_tuples(inserts=[_LEFT], deletes=[])).status is (
            OutcomeStatus.COMPLETE)
        out = await KetoGrantStore(client).rebuild(Policy((_ROOM,)).registry, ())
        assert out.status is OutcomeStatus.COMPLETE, out
        held = await client.all_tuples()
        assert isinstance(held, frozenset)
        assert {row for row in held if row.namespace == "Unit"} == {RelationTuple(
            "Unit", "friends", "instance", subject_set=("Instance", "instance"))}
