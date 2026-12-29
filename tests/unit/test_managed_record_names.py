"""Transcript read tools attribute rows through the selected identity service."""



import pytest

from nora.agent.lineage import LineagePolicy
from nora.agent.room import Room
from nora.agent.tool_deps import (
    ConversationDeps,
    MemoryDeps,
    RuntimeDeps,
    ToolCollaborators,
    ToolDeps,
    TurnDeps,
)
from nora.agent.tools import build_tools
from nora.domain.identity import Identifier
from nora.domain.managed import (
    AccountState,
    ManagedAccount,
    ManagedMembership,
    ManagedPerson,
    MembershipState,
    OutcomeStatus,
    PersonLifecycle,
)
from nora.domain.management import Scope, ScopeKind
from nora.domain.models import DeliveryStatus, NormalizedMessage
from nora.engagement.self_presence import PresenceReader
from nora.obs.metrics import Metrics
from nora.people.app.managed import ManagedServices
from nora.testing import FakeRecordStore, FakeRosterSource
from nora.testing.grant_store import FakeGrantStore
from nora.testing.managed import (
    FakeBindingStore,
    FakeIdentityRegistry,
    FakeLinkRequests,
    FakeTopologySource,
)
from nora.testing.statement_record import FakeStatementRecord
from tests.fakes import SinkSender, nobody_is_linked
from tests.unit.record_query_support import NOW, ROOM, _stream
from tests.unit.record_query_support import policy as policy

PERSON = 'p1'
SCOPE = Scope(ScopeKind.ROOM, 'signal/' + ROOM)
NICK = 'Generated Scoped Author'


async def _services(bindings=None):
    bindings = bindings or FakeBindingStore()
    services = ManagedServices(
        bindings, FakeStatementRecord(), FakeGrantStore(), FakeTopologySource(
            rooms={SCOPE.id: ('u1', False), 'signal/room-b': ('u1', False),
                   'signal/room-c': ('u1', False)},
            units={'u1'}),
        FakeIdentityRegistry(), FakeLinkRequests())
    account = Identifier('signal', 'phone', '+85200000001')
    assert (await bindings.register(
        person=ManagedPerson(PERSON, PersonLifecycle.ACTIVE, display_name='Generated Global'),
        account=ManagedAccount('generated-binding', PERSON, 'signal', frozenset({account}),
                               AccountState.BOUND),
        membership=ManagedMembership(PERSON, SCOPE, MembershipState.MEMBER, 'generated'),
    )).status is OutcomeStatus.COMPLETE
    await bindings.set_scoped_name(person_id=PERSON, scope=SCOPE, nickname=NICK,
                                   operation_id='generated-name')
    return services


async def _tools(policy, *, on_rows=None, services=None):
    services = services or await _services()
    services.access.acquaintance_links = nobody_is_linked
    room = Room(
        platform="signal",
        conversation_id=ROOM,
        roster_source=FakeRosterSource(groups={ROOM: (frozenset({"+85200000001"}),)}),
        access=services.access,
    )
    store = FakeRecordStore()
    await store.append(
        message=NormalizedMessage(
            "signal",
            ROOM,
            "group",
            "+85200000001",
            "Archived Platform Name",
            int(NOW.timestamp() * 1000) - 3600000,
            "we are going",
            {},
        ),
        person_id=PERSON,
        delivery_status=DeliveryStatus.SENT,
    )
    tools = build_tools(
        deps=ToolDeps(
            turn=TurnDeps(
                store=store,
                conversation_id=ROOM,
                conversation_type="group",
                persons=services.access.persons_view(),
                deliverer=SinkSender(),
                metrics=Metrics(),
                room=room,
                on_rows=on_rows,
            ),
            collaborators=ToolCollaborators(
                memory=MemoryDeps(lineage=LineagePolicy.from_policy(policy)),
                conversation=ConversationDeps(rooms=PresenceReader(policy=policy, adapters={})),
                runtime=RuntimeDeps(clock=lambda: NOW),
            ),
        ),
    )
    return services, {t.tool_name: t for t in tools}, room




@pytest.mark.parametrize("tool_name,arguments", [
    ("transcript_read", {}), ("transcript_read", {"room": "A room"}),
])
async def test_transcript_tools_use_selected_ids_and_refuse_outages(
    policy, tool_name, arguments,
):
    services, tools, _ = await _tools(policy)
    answer = await _stream(tools[tool_name], **arguments)
    assert answer.get('status', 'ok') == 'ok', answer
    assert answer['messages'][0]['sender'] == PERSON
    assert NICK not in str(answer)
    services.bindings.down = True
    refused = await _stream(tools[tool_name], **arguments)
    assert refused['status'] == 'unavailable'
    assert 'messages' not in refused or not refused['messages']


