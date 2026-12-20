"""Pin file-mode answers for a synthetic policy shaped like the installation."""

from nora.access import IdentityAccess
from nora.domain.access_contract import (
    MANAGEMENT_ACTIONS,
    Action,
    Identity,
    Question,
)
from nora.domain.managed import Verdict, room_scope_id
from nora.domain.management import Scope, ScopeKind
from nora.people.adapters.file_backend import FileGrantStore, FileTopologySource
from nora.persons import Persons
from nora.platform.discord.channels import StaticChannelDirectory
from nora.policy import load_policy
from tests.unit.test_registry_keeps_policy_answers import (
    DECLARED_ROOMS,
    LIVE_ROOMS,
    PEOPLE,
    UNIT_WORKSPACES,
    live_channels,
    write_policy_shape,
)


async def test_the_installed_policy_shape_keeps_its_access_answers(tmp_path):
    path = tmp_path / "policy.toml"
    write_policy_shape(path, primary=("first",))
    policy = load_policy(path, channels=StaticChannelDirectory(live_channels(), threads={}))
    access = IdentityAccess.for_files(Persons(by_person={}, index={}), policy)
    grants = FileGrantStore(policy)
    topology = FileTopologySource(policy)
    registry = await topology.registry()

    rooms = (*DECLARED_ROOMS, *LIVE_ROOMS)
    assert policy.rooms() == rooms
    for room in rooms:
        for room_id in sorted(room.ids):
            scope = Scope(ScopeKind.ROOM, room_scope_id(room.platform, room_id))
            addr = await topology.address_of(scope)
            assert addr is not None
            for sender in (*PEOPLE, None):
                admitted = sender in (room.persons or ())
                verdict = Verdict.ALLOWED if admitted else Verdict.DENIED
                key = (scope, sender)
                assert policy.is_allowed(
                    platform=room.platform, conversation_id=room_id, person_id=sender,
                ) is admitted, key
                assert (await access.permitted(
                    platform=room.platform, conversation_id=room_id, person_id=sender,
                )).verdict is verdict, key
                if sender is not None:
                    for action in (Action.SPEAK, Action.VIEW):
                        (grant_result,) = await grants.ask(
                            (Question(Identity(sender), False, action, addr),), registry
                        )
                        assert grant_result.verdict is verdict, (*key, action)
                        assert (await access.check(
                            scope=scope, person_id=sender, permit=action,
                        )).verdict is verdict, (*key, action)

    management_scopes = (
        *(Scope(ScopeKind.UNIT, unit) for unit in UNIT_WORKSPACES),
        *(Scope(ScopeKind.WORKSPACE, workspace)
          for workspace in sorted(set(UNIT_WORKSPACES.values()))),
    )
    for scope in management_scopes:
        addr = await topology.address_of(scope)
        assert addr is not None
        for sender in PEOPLE:
            for action in sorted(MANAGEMENT_ACTIONS, key=lambda a: a.value):
                (grant_result,) = await grants.ask(
                    (Question(Identity(sender), False, action, addr),), registry
                )
                assert grant_result.verdict is Verdict.DENIED, (scope, sender, action)
                result = await access.check(scope=scope, person_id=sender, permit=action)
                assert result.verdict is Verdict.DENIED, (scope, sender, action)
