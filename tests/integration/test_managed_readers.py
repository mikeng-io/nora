"""A Nora whose people are held by the managed identity service serves them from there.

Built by the real `build_dependencies` over Postgres; one local HTTP server stands in for the Ory
listeners, which hold no grant: those are statements. The files name one person whom the service
does not hold, and the service holds one whom no file names."""

# ruff: noqa: F811 - pytest resolves imported fixtures by name.

from __future__ import annotations

from collections.abc import AsyncIterator, Collection
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from types import SimpleNamespace
from uuid import uuid4

import pytest
import sqlalchemy as sa
from aiohttp import web
from aiohttp.test_utils import TestServer

import nora.__main__ as main
from nora.agent.room import Room
from nora.app.composition import Dependencies, build_dependencies
from nora.app.compute_poller import ComputeJobPoller
from nora.config import Config
from nora.config.identity import IdentityBackendConfig, ManagedOryConfig
from nora.domain.access_contract import Action, Effect, Identity, Statement
from nora.domain.compute import ComputeJob, ComputeJobState
from nora.domain.documents import DocumentAuthority
from nora.domain.identity import Identifier, room_handle
from nora.domain.lineage import PORTAL, room_key
from nora.domain.managed import (
    AccountState,
    ManagedAccount,
    ManagedPerson,
    OutcomeStatus,
    PersonLifecycle,
    PersonStanding,
)
from nora.domain.models import NormalizedMessage
from nora.domain.resource_registry import room_address, unit_address
from nora.memory import PassScope, ReadingRoom
from nora.testing import FakeRosterSource
from tests.builders import override_config
from tests.test_composition import cfg, owned_dependencies  # noqa: F401
from tests.unit.test_document_tools import _doc

HELD, FILED = "generated-held", "generated-filed"  # who the service holds, and who the files name
STRANGER = "generated-stranger"  # an active identity with no grant here
UNIT, ROOM = "generated-unit", "generated-room"
HELD_VIEW = Statement(Identity(HELD), Action.VIEW, room_address("signal", ROOM), Effect.ALLOW)
ACCOUNT = "a0000000-0000-4000-8000-000000000001"
POLICY = (
    f'default = "deny"\n[dm]\npersons = ["{FILED}"]\n'
    f'[units.{UNIT}]\nprimary = true\n'
    f'[[conversations]]\nplatform = "signal"\nid = "{ROOM}"\nlabel = "Generated Room"\n'
    f'unit = "{UNIT}"\npersons = ["{FILED}"]\n'
)
IDENTITY = (
    f'[persons.{FILED}]\nname = "Generated Filed"\n'
    f'[[persons.{FILED}.signal]]\nphone = "+85290000199"\n'
)


def _ory() -> web.Application:
    """The listeners: everybody can sign in, and no grant is held."""

    async def identity(request: web.Request) -> web.Response:
        person = request.match_info["id"]
        return web.json_response({
            "id": f"kratos-{person}", "external_id": person, "state": "active",
            "traits": {"display_name": person, "social": True}})

    async def no_entries(request: web.Request) -> web.Response:
        return web.json_response({"relation_tuples": []})

    app = web.Application()
    app.router.add_get("/admin/identities/by/external/{id}", identity)
    app.router.add_get("/relation-tuples", no_entries)
    return app


@dataclass
class Managed:
    deps: Dependencies
    cfg: Config

    async def access_unread(self, unread: bool = True) -> None:
        """The statements cannot be read, or can be again; everything else of the database can."""
        names = ("access_statement", "access_statement_away")
        old, new = names if unread else reversed(names)
        async with self.deps.managed_services.bindings._engine.begin() as conn:
            await conn.execute(sa.text(f"ALTER TABLE {old} RENAME TO {new}"))

    async def no_more_view(self) -> None:
        """The held person may still speak in the room, and no longer look."""
        done = await self.deps.managed_services.statements.change(
            release=[HELD_VIEW], operation_id="generated-taken")
        assert done.status is OutcomeStatus.COMPLETE

    async def register(self, person: str) -> None:
        await self.deps.managed_services.bindings.register(
            person=ManagedPerson(person, PersonLifecycle.ACTIVE, display_name=person),
            account=ManagedAccount(
                str(uuid4()), person, "signal",
                frozenset({Identifier("signal", "uuid", str(uuid4()))}), AccountState.BOUND))

    async def filed_document(self) -> str:
        """A document the held person published in the shared room."""
        made = await self.deps.document_service.publish(
            platform="signal", conversation_id=ROOM, person_id=HELD, raw=_doc(),
            written_by="tag:1")
        assert made.status == "ok", made
        return str(made.document_id)


@pytest.fixture
async def managed(cfg, tmp_path) -> AsyncIterator[Managed]:
    (tmp_path / "policy.toml").write_text(POLICY)
    (tmp_path / "identity.toml").write_text(IDENTITY)
    async with TestServer(_ory()) as server:
        url = str(server.make_url("")).rstrip("/")
        built = override_config(cfg, {
            "identity": IdentityBackendConfig(backend="managed", managed=ManagedOryConfig(
                kratos_admin_url=url, kratos_public_url=url,
                keto_read_url=url, keto_write_url=url)),
            "compute.enabled": True, "subagent.enabled": True, "documents.enabled": True,
        })
        deps = await build_dependencies(built)
        await deps.managed_services.bindings.register(
            person=ManagedPerson(HELD, PersonLifecycle.ACTIVE, display_name="Generated Held"),
            account=ManagedAccount(
                str(uuid4()), HELD, "signal",
                frozenset({Identifier("signal", "uuid", ACCOUNT)}), AccountState.BOUND))
        given = await deps.managed_services.statements.change(add=[
            HELD_VIEW, replace(HELD_VIEW, action=Action.SPEAK),
            Statement(Identity(HELD), Action.DIRECT, unit_address(UNIT), Effect.ALLOW),
        ], operation_id="generated-given")
        assert given.status is OutcomeStatus.COMPLETE
        await deps.access.refresh_aliases(ttl_seconds=0)
        try:
            yield Managed(deps, built)
        finally:
            await deps.managed_session.close()


async def test_a_person_only_the_service_holds_publishes_and_one_only_filed_does_not(
    managed: Managed,
) -> None:
    await managed.filed_document()
    refused = await managed.deps.document_service.publish(
        platform="signal", conversation_id=ROOM, person_id=FILED, raw=_doc(), written_by="tag:1")
    assert [f.rule for f in refused.findings] == ["unknown_person"]


async def test_a_pass_of_her_own_reads_the_documents_of_a_room_its_people_share(
    managed: Managed,
) -> None:
    made = await managed.filed_document()
    documents = managed.deps.wake_poller._runner._rooms._documents  # type: ignore[union-attr]
    documents._timeout = 60.0
    session = DocumentAuthority(UNIT, frozenset({("signal", ROOM)}), session_id=1)

    async def listed() -> tuple[list[str], bool]:
        view = await documents.read(
            platform="signal", conversation_id=ROOM, person_id=session)
        return [line.document_id for line in view.lines], view.unavailable

    assert await listed() == ([made], False)
    await managed.access_unread()
    assert await listed() == ([], True)


async def test_a_finished_job_names_its_document_only_where_the_room_names_its_people(
    managed: Managed,
) -> None:
    made = await managed.filed_document()
    poller = managed.deps.job_results.poller
    assert isinstance(poller, ComputeJobPoller)
    job = ComputeJob(
        id=uuid4(), backend_job_id="generated-job", task="t", artifact_id=None, platform="signal",
        conversation_id=ROOM, conversation_type="group", requester_person_id=HELD,
        created_at=datetime(2026, 12, 1, tzinfo=UTC), state=ComputeJobState.PENDING,
        completed_at=None, result_url=None, result_summary=None, error=None,
        task_sha256="a", context_sha256="b", kind="subagent")

    async def named() -> list[str]:
        found = await poller._read_back(job, (made,))
        assert found is not None
        return [document.document_id for document in found.found]

    assert await named() == [made]
    await managed.access_unread()
    assert await named() == []


async def test_a_private_reflection_reads_the_rooms_its_person_may_view_today(
    managed: Managed,
) -> None:
    rooms = managed.deps.wake_poller._runner._rooms  # type: ignore[union-attr]

    async def readable(person: str) -> list[str]:
        _, found = await rooms.direct_rooms(PassScope(ReadingRoom(PORTAL, person), UNIT))
        return sorted(room.primary_id for room in found.values())

    assert await readable(HELD) == [HELD, ROOM]
    assert await readable(FILED) == []
    # A stranger's check that cannot be answered leaves out the shared room, never the pass.
    bindings = managed.deps.managed_services.bindings
    await managed.register(STRANGER)
    await bindings.hold_identity(person_id=STRANGER, operation_id="generated-hold")
    scope = PassScope(ReadingRoom(PORTAL, HELD), UNIT)
    shared = room_handle(room_key("signal", ROOM))
    assert await readable(HELD) == [HELD]
    assert await rooms.may_read(scope, None)
    with pytest.raises(LookupError):  # a look says it could not be checked, not that it is refused
        await rooms.may_read(scope, shared)
    await bindings.release_identity_hold(person_id=STRANGER, operation_id="generated-hold")
    assert (await rooms.may_read(scope, shared), await readable(HELD)) == (True, [HELD, ROOM])
    await managed.no_more_view()
    assert (await rooms.may_read(scope, shared), await readable(HELD)) == (False, [HELD])


async def test_her_reflection_hears_what_the_people_a_room_names_are_doing(
    managed: Managed, monkeypatch: pytest.MonkeyPatch,
) -> None:
    rooms = managed.deps.wake_poller._runner._rooms  # type: ignore[union-attr]
    asked: list[dict[str, str]] = []

    async def live(_unit: str, people: dict[str, str], _now: datetime) -> list[dict[str, object]]:
        asked.append(people)
        return []

    monkeypatch.setattr(rooms._presence, "activity", SimpleNamespace(live=live))
    monkeypatch.setattr(rooms, "_room_for", lambda platform, id_: Room(
        platform=platform, conversation_id=id_, access=managed.deps.access,
        roster_source=FakeRosterSource(groups={ROOM: (frozenset({ACCOUNT}),)})))

    now = datetime(2026, 12, 1, tzinfo=UTC)

    async def floor() -> dict[str, str]:
        """Each block of a reflection woken by a message in the room."""
        blocks, _ = await rooms.floor(
            SimpleNamespace(stimuli=(SimpleNamespace(
                room=room_key("signal", ROOM), graph_id="generated-item", source="messages",
                kind="new_item", eligible_at=now),)),
            PassScope(ReadingRoom("", "", expected_unit=UNIT, whole_unit=True), UNIT), now)
        return {block.name: str(block.body) for block in blocks}

    bindings = managed.deps.managed_services.bindings
    standings, checked = bindings.standings_of, []

    async def counted(people: Collection[str]) -> dict[str, PersonStanding]:
        checked.extend(people)
        return await standings(people)

    monkeypatch.setattr(bindings, "standings_of", counted)
    await floor()
    assert asked == [{HELD: "Generated Held"}]
    assert checked.count(HELD) == 2  # once for the room's activity, once for its documents

    # A check nobody can answer costs the pass this one part, whether of a stranger or of all.
    await managed.register(STRANGER)
    await bindings.hold_identity(person_id=STRANGER, operation_id="generated-hold")
    assert "Digital activity unavailable." in (await floor())["presence"]
    await bindings.release_identity_hold(person_id=STRANGER, operation_id="generated-hold")
    await managed.access_unread()
    assert "Digital activity unavailable." in (await floor())["presence"]
    await managed.access_unread(False)
    assert len(asked) == 1
    await floor()
    assert len(asked) == 2
    await managed.no_more_view()
    await floor()
    assert len(asked) == 2  # still in the chat, but the room is no longer for them


async def test_an_earlier_message_is_given_to_the_person_the_service_holds(
    managed: Managed, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(main, "ADOPTION_START_DELAY_SECONDS", 0.0)
    for sender in (ACCOUNT, "+85290000199"):
        await managed.deps.record_store.append(message=NormalizedMessage(
            "signal", ROOM, "group", sender, "Generated", 1, "hello", {}))
    await main.App(cfg=managed.cfg, deps=managed.deps)._adopt_pending()
    assert [row.sender_id for row in await managed.deps.record_store.unattributed(limit=10)] == [
        "+85290000199"]


async def test_no_answer_from_the_files_is_left_to_ask(managed: Managed) -> None:
    assert managed.deps.persons.by_person == {}


async def test_her_position_tools_ask_todays_access_in_a_persons_own_chat(
    managed: Managed,
) -> None:
    reads = managed.deps.engagement._tool_registry._deps.location.map_reads
    assert not (await reads.positions.reach(HELD)).circles  # No room of theirs tells locations.
    await managed.access_unread()
    with pytest.raises(Exception):  # noqa: B017 — unread is raised, never an empty map
        await reads.positions.reach(HELD)
