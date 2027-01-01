"""File-mode refusal, outage handling and the `member_update` tool adapter."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

from nora.domain.managed import OutcomeStatus
from nora.obs.metrics import Metrics
from nora.people import RoomManagement, RoomRequest
from nora.people.adapters.tools import _make_member_update
from nora.people.wire import file_services
from nora.persons import load_persons
from nora.policy import load_policy
from tests.fakes import noras_ids
from tests.unit.test_room_management import (
    ALICE_ID,
    ALICE_PERSON,
    OP_ID,
    OP_PERSON,
    TARGET_ID,
    TARGET_PERSON,
    _member_phone,
    _message,
    _operator,
    _person,
    _services,
)


def _tool_deps(management, message) -> SimpleNamespace:
    return SimpleNamespace(
        metrics=Metrics(), room_management=management, message=message
    )


async def _tool(deps, **kwargs):
    spec_fn = _make_member_update(deps)
    return await spec_fn(**kwargs)


async def test_file_mode_is_an_authoritative_denial_not_a_pretend_apply():
    persons = load_persons(Path("identity.example.toml"))
    policy = load_policy(Path("policy.example.toml"))
    management = RoomManagement(file_services(persons, policy))
    outcome = await management.invoke(
        _message("!!!member register", mentions=frozenset({TARGET_ID})),
        RoomRequest(kind="register"),
    )
    assert outcome.status is OutcomeStatus.DENIED
    assert outcome.detail == "file-mode"


def _toml_pair(tmp_path: Path) -> tuple[Path, Path]:
    return tmp_path / "identity.toml", tmp_path / "policy.toml"


def _toml_bytes(tmp_path: Path) -> tuple[bytes, bytes]:
    identity, policy_path = _toml_pair(tmp_path)
    return identity.read_bytes(), policy_path.read_bytes()


def _seed_toml(tmp_path: Path) -> tuple[bytes, bytes]:
    identity, policy_path = _toml_pair(tmp_path)
    identity.write_bytes(Path("identity.example.toml").read_bytes())
    policy_path.write_bytes(Path("policy.example.toml").read_bytes())
    return _toml_bytes(tmp_path)


async def test_file_mode_never_writes_the_toml_files(tmp_path):
    """The file deployment's real management entry answers every shape of
    ask with the operator-maintained denial — and the TOML the file
    backend was built from is byte-identical afterwards: management does
    not exist as a file write, only as an operator edit."""
    identity, policy_path = _toml_pair(tmp_path)
    before = _seed_toml(tmp_path)
    services = file_services(load_persons(identity), load_policy(policy_path))
    management = RoomManagement(services, own_ids=noras_ids)

    for kind in ("register", "add", "remove"):
        outcome = await management.invoke(
            _message(
                f"!!!member {kind}",
                mentions=frozenset({TARGET_ID}),
                message_id=f"m-file-{kind}",
            ),
            RoomRequest(kind=kind),
        )
        assert outcome.status is OutcomeStatus.DENIED
        assert outcome.detail == "file-mode"
        assert management.render(outcome) == (
            "I can't do that here — this room isn't on managed identity"
        )
    tool = await _tool(
        _tool_deps(
            management,
            _message("@nora remove them", mentions=frozenset({TARGET_ID})),
        ),
        action="remove",
    )
    assert tool["status"] == "refused"

    assert _toml_bytes(tmp_path) == before
    for kind in ("register", "add", "remove"):
        assert await services.bindings.operation(
            f"room:signal:conv-1:m-file-{kind}"
        ) is None


async def test_a_down_backend_is_unavailable_never_denied():
    bindings, statements, topology, registry, services = _services()
    await _operator(bindings, statements, registry, services)
    management = RoomManagement(services, own_ids=noras_ids)
    message = _message(
        "!!!member register", mentions=frozenset({TARGET_ID})
    )
    request = RoomRequest(kind="register")

    topology.down = True
    outcome = await management.invoke(message, request)
    assert outcome.status is OutcomeStatus.UNAVAILABLE
    topology.down = False

    bindings.down = True
    outcome = await management.invoke(message, request)
    assert outcome.status is OutcomeStatus.UNAVAILABLE
    bindings.down = False

    # The sign-in service is asked for the new person alone: begun, said so, and ended later.
    registry.down = True
    outcome = await management.invoke(message, request)
    assert outcome.status is OutcomeStatus.INCOMPLETE
    assert not await _member_phone(bindings, OP_PERSON)
    registry.down = False
    assert (await management.invoke(message, request)).status is OutcomeStatus.COMPLETE


async def test_the_tool_lands_the_same_effect_as_the_command():
    bindings, statements, _, registry, services = _services()
    await _operator(bindings, statements, registry, services)
    management = RoomManagement(services, own_ids=noras_ids)
    message = _message(
        "@nora please register the new person",
        mentions=frozenset({TARGET_ID}),
    )
    result = await _tool(_tool_deps(management, message), action="register")
    assert result["status"] == "ok"
    bound = await bindings.resolve("signal", TARGET_ID)
    assert bound is not None
    assert await _member_phone(bindings, bound.person_id)


async def test_the_tool_maps_refusal_clarify_and_unavailable():
    bindings, statements, _, registry, services = _services()
    await _person(bindings, registry, OP_PERSON, OP_ID)  # no permit
    await _person(bindings, registry, TARGET_PERSON, TARGET_ID)
    await _person(bindings, registry, ALICE_PERSON, ALICE_ID)
    management = RoomManagement(services, own_ids=noras_ids)
    message = _message(
        "@nora add them", mentions=frozenset({TARGET_ID})
    )
    refused = await _tool(_tool_deps(management, message), action="add")
    assert refused["status"] == "refused"
    await _operator(bindings, statements, registry, services)
    ambiguous = await _tool(
        _tool_deps(
            management,
            _message(
                "@nora remove them",
                mentions=frozenset({TARGET_ID, ALICE_ID}),
            ),
        ),
        action="remove",
    )
    assert ambiguous["status"] == "ambiguous"


async def test_an_unwired_tool_answers_unavailable_with_no_invocation():
    message = _message("@nora add them", mentions=frozenset({TARGET_ID}))
    for deps in (
        SimpleNamespace(metrics=Metrics(), room_management=None, message=message),
        _tool_deps(None, None),
    ):
        result = await _tool(deps, action="add")
        assert result["status"] == "unavailable"
