"""One suite, every implementation of `SocialSubjectIndex`.

The port has two implementations, `PersonsSubjectIndex` and
`FakeSocialSubjectIndex`, so both are held to the same answers here
(docs/engineering/code-standards.md:
a port never gains a second implementation without a shared contract suite).
Every router test that drives the tier ladder through the fake is only
evidence about production if the fake answers the way production does, and
this file is what says it does.

Each arm is built over the SAME world, from its own inputs: `jordan` holds one
igid and is listed in a room; `sam` holds one igid and is in no room; `kim`
holds one igid, is listed in a room and set `social = false`; nobody
holds `19999999`. Every id is synthetic.
"""

from __future__ import annotations

import inspect

import pytest

from nora.domain.ports import SocialSubjectIndex
from nora.infra.social import PersonsSubjectIndex
from nora.persons import load_persons
from nora.policy import Conversation, Policy
from nora.testing import FakeSocialSubjectIndex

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


@pytest.fixture(params=["fake", "persons"])
def index(request, tmp_path):
    if request.param == "fake":
        return FakeSocialSubjectIndex(
            {"jordan": _JORDAN, "sam": _SAM, "kim": _KIM}, out_of_reach=frozenset({"sam"}),
            social_off=frozenset({"kim"}),
            units={"u1": frozenset({"jordan"}), "u2": frozenset({"kim"})},
        )
    return _persons_arm(tmp_path)


@pytest.fixture(params=["fake", "persons"])
def broken(request):
    if request.param == "fake":
        return FakeSocialSubjectIndex({"jordan": _JORDAN}, unavailable=True)
    return PersonsSubjectIndex(_BrokenPersons(), _BrokenPolicy())  # type: ignore[arg-type]


def test_both_satisfy_the_port():
    assert isinstance(FakeSocialSubjectIndex(), SocialSubjectIndex)
    assert issubclass(PersonsSubjectIndex, SocialSubjectIndex)


def test_every_method_is_keyword_only():
    """`person_id` and `igid` are both strings, and the reverse lookup's whole
    purpose is keeping the two apart; a positional call that swapped them
    would typecheck."""
    for impl in (SocialSubjectIndex, PersonsSubjectIndex, FakeSocialSubjectIndex):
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
