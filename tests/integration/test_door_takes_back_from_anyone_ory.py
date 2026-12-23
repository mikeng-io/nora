"""Integration test: taking back what *anyone* may do, at a public door that knows a Discord
server's rooms from what a running Nora stored, leaves no moment in which nobody is answered: it is
in force with the answer, and without a fresh listing nothing is begun. Over real Postgres and
Keto."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from nora.domain.access_contract import (
    ANYONE,
    Action,
    Effect,
    ResourceAddress,
    ResourceKind,
    Statement,
    authored,
)
from nora.domain.api import Caller, CallerKind, OperationOutcome
from nora.domain.authentication import PersonSession
from nora.domain.managed import AccessQuestion, OutcomeStatus, Verdict
from nora.infra.sql.resource_registry import LISTING_FRESH_SECONDS
from nora.people import GrantOperations, ManagedServices
from nora.people.app.grant_operations import StatementAsked
from nora.people.app.management_reach import resource_id, revision_of, scope_of
from nora.testing.session_authority import FakeSessionAuthority
from tests.integration.public_door_world import ROOM, ory
from tests.integration.test_public_door_rooms_ory import HALL, _address, server_world

pytestmark = pytest.mark.integration

__all__ = ["ory"]

CHAT = ResourceAddress(ResourceKind.GROUP_ROOM, f"{ROOM[0]}/{ROOM[1]}")


@pytest.mark.parametrize("place", [_address(HALL), CHAT], ids=["channel", "chat"])
@pytest.mark.parametrize("fresh", [True, False], ids=["fresh listing", "old listing"])
async def test_taking_back_what_anyone_may_do_never_leaves_nobody_answered(
    example_config: Any, tmp_path: Path, ory: Any, clean_pg_url: str, fresh: bool,
    place: ResourceAddress,
) -> None:
    async with server_world(example_config, tmp_path, ory, clean_pg_url) as (world, nora):
        opened = Statement(ANYONE, Action.SPEAK, place, Effect.ALLOW, authored())
        changed = await nora.managed.statements.change(add=(opened,), operation_id="seed-anyone")
        assert changed.status is OutcomeStatus.COMPLETE
        assert (await nora.managed.authority.publish()).status is OutcomeStatus.COMPLETE
        await nora.look()
        if not fresh:
            await nora.age(LISTING_FRESH_SECONDS)
        await world.process.refresh_rooms()

        door, now = world.process.parts.shared.managed, datetime.now(UTC)
        sessions = FakeSessionAuthority()
        sessions.mint("generated-token", PersonSession(
            "generated-session", world.person, now, now + timedelta(days=1), ("passkey",)))
        sessions.strong[world.person] = frozenset({"passkey"})
        caller = Caller(CallerKind.PERSON, person_id=world.person, session_id="generated-session")

        async def may(side: ManagedServices, person: str | None, action: Action) -> Verdict:
            scope = scope_of(place)
            assert scope is not None
            answer, = await side.authority.check_many((AccessQuestion(scope, person, action),))
            return answer.verdict

        answer = await GrantOperations(services=door, sessions=sessions).submit(
            caller, StatementAsked(
                uuid.uuid4(), "retract", Effect.ALLOW, ANYONE, frozenset({Action.SPEAK}),
                resource_id(place), revision_of((opened,))))

        # Whoever holds something of their own is answered as before, by either process.
        assert await may(nora.managed, world.person, Action.VIEW) is Verdict.ALLOWED
        assert not await door.statements.blocked_subjects()
        if fresh:
            assert answer.outcome is OperationOutcome.COMPLETE
            assert await may(door, world.person, Action.VIEW) is Verdict.ALLOWED
            assert await may(door, None, Action.SPEAK) is Verdict.DENIED
            assert await may(nora.managed, None, Action.SPEAK) is Verdict.DENIED
        else:
            assert answer.outcome is OperationOutcome.UNAVAILABLE
            assert opened in await door.statements.all_statements()
            assert await may(nora.managed, None, Action.SPEAK) is Verdict.ALLOWED
