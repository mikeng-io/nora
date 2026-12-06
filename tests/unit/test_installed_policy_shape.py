"""Pin file-mode answers for a synthetic policy shaped like the installation."""

from nora.access import IdentityAccess
from nora.domain.managed import Verdict, room_scope_id
from nora.domain.management import MANAGEMENT_PERMITS, Scope, ScopeKind
from nora.people.adapters.file_backend import FileAuthorityBackend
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
    backend = FileAuthorityBackend(policy)

    rooms = (*DECLARED_ROOMS, *LIVE_ROOMS)
    assert policy.rooms() == rooms
    for room in rooms:
        for room_id in sorted(room.ids):
            scope = Scope(ScopeKind.ROOM, room_scope_id(room.platform, room_id))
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
                    for permit in ("speak", "view"):
                        assert (await backend.check(
                            scope=scope, person_id=sender, permit=permit,
                        )).verdict is verdict, (*key, permit)
                        assert (await access.check(
                            scope=scope, person_id=sender, permit=permit,
                        )).verdict is verdict, (*key, permit)

    management_scopes = (
        *(Scope(ScopeKind.UNIT, unit) for unit in UNIT_WORKSPACES),
        *(Scope(ScopeKind.WORKSPACE, workspace)
          for workspace in sorted({"default", *UNIT_WORKSPACES.values()})),
    )
    for scope in management_scopes:
        for sender in PEOPLE:
            for permit in sorted(MANAGEMENT_PERMITS):
                for reader in (backend, access):
                    result = await reader.check(scope=scope, person_id=sender, permit=permit)
                    assert result.verdict is Verdict.DENIED, (scope, sender, permit)
