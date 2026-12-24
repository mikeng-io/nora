"""One suite, every implementation of `SocialSubjectIndex`: over the files, over the managed
identity service, and the fake the router tests rest on.

Each arm holds the same generated world: `jordan` is listed in a room; `sam` is in no room;
`kim` is listed and turned social reading off; nobody holds `19999999`."""

from __future__ import annotations

import inspect

import pytest

from nora.domain.identity import Identifier
from nora.domain.managed import (
    AccountState,
    ManagedAccount,
    ManagedMembership,
    ManagedPerson,
    MembershipState,
    PersonLifecycle,
    room_scope_id,
)
from nora.domain.management import Scope, ScopeKind
from nora.domain.ports import SocialSubjectIndex
from nora.infra.social import ManagedSubjectIndex, PersonsSubjectIndex
from nora.people.app.managed import ManagedServices
from nora.persons import load_persons
from nora.policy import Conversation, Policy
from nora.testing import FakeSocialSubjectIndex
from nora.testing.grant_store import FakeGrantStore
from nora.testing.managed import (
    FakeBindingStore,
    FakeIdentityRegistry,
    FakeLinkRequests,
    FakeTopologySource,
)
from nora.testing.statement_record import FakeStatementRecord

_JORDAN, _SAM, _KIM, _NOBODY = "10000001", "10000004", "10000005", "19999999"


def _persons_arm(tmp_path) -> PersonsSubjectIndex:
    p = tmp_path / "identity.toml"
    p.write_text(
        '[persons.jordan]\nname = "Jordan"\n'
        f'[[persons.jordan.instagram]]\nfbid = "100000000000001"\nigid = "{_JORDAN}"\n'
        '[persons.sam]\nname = "Sam"\n'
        f'[[persons.sam.instagram]]\nfbid = "100000000000004"\nigid = "{_SAM}"\n'
        '[persons.kim]\nname = "Kim"\nsocial = false\n'
        f'[[persons.kim.instagram]]\nfbid = "100000000000005"\nigid = "{_KIM}"\n'
    )
    policy = Policy(conversations=(
        Conversation(
            platform="signal", ids=frozenset({"g"}), persons=frozenset({"jordan"}), unit="u1",
        ),
        Conversation(
            platform="signal", ids=frozenset({"h"}), persons=frozenset({"kim"}), unit="u2",
        ),
        Conversation(platform="signal", ids=frozenset({"open"}), persons=None, unit="u3"),
    ))
    return PersonsSubjectIndex(load_persons(p), policy)


async def _managed_arm() -> tuple[ManagedSubjectIndex, FakeBindingStore]:
    bindings, registry = FakeBindingStore(), FakeIdentityRegistry()
    room = {unit: Scope(ScopeKind.ROOM, room_scope_id("signal", chat))
            for unit, chat in (("u1", "g"), ("u2", "h"))}
    for person, igid, unit in (("jordan", _JORDAN, "u1"), ("sam", _SAM, None),
                               ("kim", _KIM, "u2")):
        await bindings.register(
            person=ManagedPerson(person, PersonLifecycle.ACTIVE, display_name=person.title()),
            account=ManagedAccount(
                f"account-{person}", person, "instagram",
                frozenset({Identifier("instagram", "igid", igid)}), AccountState.BOUND),
            membership=None if unit is None else ManagedMembership(
                person, room[unit], MembershipState.MEMBER, "generated"))
        await registry.ensure_identity(
            external_id=person, traits={"display_name": person, "social": person != "kim"})
    topology = FakeTopologySource(
        rooms={scope.id: (unit, False) for unit, scope in room.items()},
        units=dict.fromkeys(("u1", "u2", "u3"), "w"), workspaces={"w"})
    services = ManagedServices(bindings, FakeStatementRecord(), FakeGrantStore(), topology,
                               registry, FakeLinkRequests())
    return ManagedSubjectIndex(services.access), bindings


class _BrokenPersons:
    """A person index that cannot be read at all — every lookup raises."""

    def instagram_igids(self, person_id):
        raise RuntimeError("index unreadable")

    def resolve(self, platform, sender_id):
        raise RuntimeError("index unreadable")


class _BrokenPolicy:
    @property
    def conversations(self):
        raise RuntimeError("policy unreadable")


@pytest.fixture(params=["fake", "persons", "managed"])
async def index(request, tmp_path):
    if request.param == "managed":
        return (await _managed_arm())[0]
    if request.param == "fake":
        return FakeSocialSubjectIndex(
            {"jordan": _JORDAN, "sam": _SAM, "kim": _KIM}, out_of_reach=frozenset({"sam"}),
            social_off=frozenset({"kim"}),
            units={"u1": frozenset({"jordan"}), "u2": frozenset({"kim"})},
        )
    return _persons_arm(tmp_path)


@pytest.fixture(params=["fake", "persons", "managed"])
async def broken(request):
    if request.param == "managed":
        index, bindings = await _managed_arm()
        bindings.down = True
        return index
    if request.param == "fake":
        return FakeSocialSubjectIndex({"jordan": _JORDAN}, unavailable=True)
    return PersonsSubjectIndex(_BrokenPersons(), _BrokenPolicy())  # type: ignore[arg-type]


def test_every_index_satisfies_the_port():
    assert isinstance(FakeSocialSubjectIndex(), SocialSubjectIndex)
    assert issubclass(PersonsSubjectIndex, SocialSubjectIndex)
    assert issubclass(ManagedSubjectIndex, SocialSubjectIndex)


def test_every_method_is_keyword_only():
    """`person_id` and `igid` are both strings, and the reverse lookup's whole
    purpose is keeping the two apart; a positional call that swapped them
    would typecheck."""
    for impl in (SocialSubjectIndex, PersonsSubjectIndex, ManagedSubjectIndex,
                 FakeSocialSubjectIndex):
        for name, arg in (
            ("igids_for", "person_id"), ("is_tier_zero", "person_id"),
            ("person_for_igid", "igid"), ("listed_in_unit", "person_id"),
        ):
            params = inspect.signature(getattr(impl, name)).parameters
            assert params[arg].kind is inspect.Parameter.KEYWORD_ONLY, (impl, name)


async def test_a_listed_person_resolves_and_is_in_reach(index):
    assert await index.igids_for(person_id="jordan") == frozenset({_JORDAN})
    assert await index.is_tier_zero(person_id="jordan") is True


async def test_a_person_in_no_room_resolves_and_is_out_of_reach(index):
    """`refused`, not `ambiguous`: Nora knows exactly who this is."""
    assert await index.igids_for(person_id="sam") == frozenset({_SAM})
    assert await index.is_tier_zero(person_id="sam") is False


async def test_an_unknown_person_resolves_to_nothing_and_is_out_of_reach(index):
    # EMPTY, not `None`: the index was read and holds nothing for them.
    assert await index.igids_for(person_id="nobody") == frozenset()
    assert await index.is_tier_zero(person_id="nobody") is False


async def test_the_members_are_exactly_the_people_in_reach(index):
    """The social stream's membership is Tier 0's roster: listed in a room,
    and nobody else (`sam` holds an igid and is in no room), less anyone who
    set `social = false` (`kim`, who stays Tier 0 for a story asked about)."""
    assert await index.members() == frozenset({"jordan"})
    assert await index.is_tier_zero(person_id="kim") is True


async def test_a_listing_counts_only_in_its_own_unit(index):
    assert await index.listed_in_unit(person_id="jordan", unit="u1") is True
    assert await index.is_tier_zero(person_id="kim") is True
    assert await index.listed_in_unit(person_id="kim", unit="u1") is False
    # `persons = "*"` admits everybody and lists nobody.
    assert await index.listed_in_unit(person_id="jordan", unit="u3") is False
    assert await index.listed_in_unit(person_id="jordan", unit="") is False


async def test_the_reverse_lookup_names_the_owner_or_nobody(index):
    assert await index.person_for_igid(igid=_JORDAN) == "jordan"
    assert await index.person_for_igid(igid=_SAM) == "sam"
    assert await index.person_for_igid(igid=_NOBODY) is None


async def test_an_unreadable_index_fails_closed_and_never_raises(broken):
    """A broken index costs a read that should have happened; it never grants
    one that should not have."""
    # `None` — «could not read» — never the empty set, which would claim the
    # index was read and holds no account.
    assert await broken.igids_for(person_id="jordan") is None
    assert await broken.is_tier_zero(person_id="jordan") is False
    assert await broken.person_for_igid(igid=_JORDAN) is None
    assert await broken.members() is None
    assert await broken.listed_in_unit(person_id="jordan", unit="u1") is False


async def test_a_suspended_person_is_out_of_every_managed_answer():
    index, bindings = await _managed_arm()
    await bindings.set_lifecycle(person_id="jordan", lifecycle=PersonLifecycle.SUSPENDED)
    assert await index.members() == frozenset()
    assert await index.is_tier_zero(person_id="jordan") is False
    assert await index.person_for_igid(igid=_JORDAN) is None
