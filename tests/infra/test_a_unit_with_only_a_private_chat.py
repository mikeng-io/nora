"""A unit no room or server names, where one person has only their private chat with Nora."""

from collections.abc import Callable
from dataclasses import dataclass, replace

import pytest
import sqlalchemy as sa

from nora.access import IdentityAccess
from nora.app import lessons_cli
from nora.config.reload import LivePolicy
from nora.domain.access_contract import Action
from nora.domain.graph_stimuli import GraphStimulus
from nora.domain.lineage import PORTAL, room_key
from nora.domain.managed import ManagedPerson, PersonLifecycle
from nora.domain.models import PersonRef
from nora.domain.resource_registry import unit_address
from nora.infra.sql.cognitive_graph_schema import CLAIM, INTENTION
from nora.infra.sql.engine import bind_sql_clock
from nora.infra.sql.schema import MESSAGES
from nora.memory import WakeClaim, WakeClosed, WakeGroup
from nora.people.adapters.file_backend import FileTopologySource
from nora.people.app.managed import ManagedServices
from nora.people.app.portal_access import ViewerScopes, viewer_scopes
from nora.people.app.registry_from_file import rows_from_policy
from nora.people.app.registry_policy import policy_from_rows
from nora.people.wire import file_services as file_services
from nora.persons import Persons
from nora.policy import Policy, load_policy
from nora.testing.grant_store import FakeGrantStore
from nora.testing.managed import FakeBindingStore
from nora.testing.managed_registry import FakeIdentityRegistry, FakeLinkRequests
from nora.testing.scripted_agent import ScriptedTurn
from nora.testing.statement_record import FakeStatementRecord
from tests.infra.test_cognitive_graph_admission import _rows
from tests.infra.test_pass_anchors import NOW
from tests.infra.test_pass_leftovers import opening
from tests.infra.test_retrieval_scope import AT, PERSON, Scenario
from tests.infra.test_retrieval_scope import scenario as scenario
from tests.infra.test_room_busy import service, slots
from tests.infra.test_wake_runner import WakeModel, runner
from tests.unit.test_portal_room import allow, grant

ALONE, ELSEWHERE = "generated-alone", "generated-elsewhere"
CHAT = room_key(PORTAL, PERSON)
SAID = "a" + "0" * 63
NOTE = "The instalment of the generated invoice is due in January."
PLAN = "Ask whether the generated invoice was paid."


@dataclass
class World:
    scenario: Scenario
    policy: LivePolicy
    services: ManagedServices
    switch_off: Callable[[], None]

    @property
    def access(self) -> IdentityAccess:
        return self.services.access

    def admission(self):
        return service(self.scenario, slots(self.scenario), access=self.access)

    async def reflect(self, *turns: ScriptedTurn) -> WakeModel:
        model = WakeModel(list(turns))
        claimed = WakeClaim(WakeGroup(ALONE, CHAT), (GraphStimulus(
            ALONE, "new_item", SAID, AT, "messages", CHAT, PERSON),), NOW, "settled")
        reflection = runner(
            self.scenario, model, access=self.access, admission=self.admission())
        assert await reflection.run(claimed) == WakeClosed()
        return model


@pytest.fixture(params=["file", "database"])
async def alone(request, scenario, tmp_path) -> World:
    """The same unit with people and rooms kept in the files, and in Nora's record."""
    path = tmp_path / "policy.toml"
    path.write_text(f'[units.{ALONE}]\nprimary = true\n[dm]\npersons = ["{PERSON}"]\n')
    file = load_policy(path)
    persons = Persons({PERSON: PersonRef(PERSON, "Generated person")}, {})
    if request.param == "file":
        policy = LivePolicy(file)
        services = file_services(persons, policy)
        off = Policy(())
    else:
        rows = rows_from_policy(file, ())
        policy = LivePolicy(policy_from_rows(rows, file.statements))
        off = policy_from_rows(replace(rows, units=frozenset()), ())
        bindings = FakeBindingStore()
        bindings.people[PERSON] = ManagedPerson(
            PERSON, PersonLifecycle.ACTIVE, display_name="Generated person")
        services = ManagedServices(
            bindings, FakeStatementRecord(), FakeGrantStore(),
            FileTopologySource(policy, keeps_rooms=True), FakeIdentityRegistry(),
            FakeLinkRequests())
        await grant(services, allow(PERSON, Action.DIRECT, unit_address(ALONE)))
    scenario.policy, scenario.persons = policy, persons
    bind_sql_clock(scenario.engine, lambda: AT)  # what is written is there when `NOW` reads
    await scenario.item(SAID, "The generated invoice came.", unit=ALONE, room=PERSON, dm=True,
                        origin_room=CHAT, direct_owner=PERSON)
    async with scenario.engine.begin() as conn:
        await conn.execute(sa.update(MESSAGES).values(platform=PORTAL))
    return World(scenario, policy, services, lambda: policy.swap(off))


def noting() -> ScriptedTurn:
    return ScriptedTurn(tool_calls=[
        ("graph_propose", {"operations": [
            {"op": "create_claim", "part": "fact", "content": NOTE, "citations": [SAID],
             "reasoning": "told", "confidence": "high"}]}),
        ("graph_commit", {"operations": [opening(content=PLAN, citations=[SAID])]}),
    ])


async def test_a_reflection_writes_its_note_and_plan_and_the_next_one_reads_them(alone):
    first = await alone.reflect(noting())
    assert NOTE not in first.prompt() and PLAN not in first.prompt()

    note, = (await _rows(alone.scenario.engine, CLAIM)).values()
    plan, = (await _rows(alone.scenario.engine, INTENTION)).values()
    assert (note["unit"], note["origin_room"], note["content"]) == (ALONE, CHAT, NOTE)
    assert (plan["unit"], plan["origin_room"], plan["content"]) == (ALONE, CHAT, PLAN)

    second = await alone.reflect()
    assert NOTE in second.prompt() and PLAN in second.prompt()


async def test_a_unit_named_nowhere_or_switched_off_stays_refused(alone):
    """Asked of the same admission that took the unit a moment before."""
    identity = alone.admission()._identity
    assert identity.resolve_admission_unit(ALONE) == ALONE
    assert identity.resolve_admission_unit(ELSEWHERE) is None
    alone.switch_off()
    assert identity.resolve_admission_unit(ALONE) is None


async def test_the_person_sees_the_unit_of_their_private_chat_and_no_other_does(alone):
    async def seen(viewer):
        return await viewer_scopes(
            viewer, topology=alone.services.topology, authority=alone.services.authority)

    assert await seen(PERSON) == ViewerScopes(
        units=frozenset({ALONE}), rooms=frozenset(), direct_units=frozenset({ALONE}))
    assert await seen("generated-stranger") == ViewerScopes(units=frozenset(), rooms=frozenset())


async def test_an_operator_shows_and_retires_a_lesson_of_the_unit(alone, clean_pg_url, capsys):
    for unit in (ALONE, ELSEWHERE):
        await alone.scenario.claim(f"lesson-{unit}", unit=unit, part="lesson", origin_room=None)

    assert await lessons_cli.show_lesson(clean_pg_url, alone.policy, f"lesson-{ALONE}") == 0
    assert f"lesson-{ALONE} [live]" in capsys.readouterr().out
    assert await lessons_cli.retire_lesson(
        clean_pg_url, alone.policy, f"lesson-{ALONE}", apply=True, why="Generated") == 0
    with pytest.raises(lessons_cli.GraphLessonError):
        await lessons_cli.show_lesson(clean_pg_url, alone.policy, f"lesson-{ELSEWHERE}")
    states = {(row["unit"], row["state"]) for row in (
        await _rows(alone.scenario.engine, CLAIM)).values()}
    assert (ALONE, "retired") in states and (ELSEWHERE, "retired") not in states
