"""Unit tests: what one read answers of a managed person's addresses is what each platform's own
question answers, for whichever of their ids is asked."""

from __future__ import annotations

from dataclasses import replace

from nora.access import IdentityAccess
from nora.domain.identity import Identifier
from nora.domain.lineage import PORTAL
from nora.domain.managed import AccountState, ManagedAccount, PersonLifecycle
from nora.domain.models import PersonRef
from nora.persons import Persons
from nora.testing.managed import FakeBindingStore
from tests.infra.managed_member_access import managed_member_access

ADA, BEN = "fixture-ada", "fixture-ben"


def _known() -> tuple[FakeBindingStore, IdentityAccess]:
    bindings, access = managed_member_access(Persons(
        {ADA: PersonRef(ADA, "Ada"), BEN: PersonRef(BEN, "Ben")},
        {("signal", "ada-signal"): ADA, ("signal", "ben"): BEN}))
    bindings.accounts["discord"] = ManagedAccount(
        "discord", ADA, "discord", frozenset({Identifier("discord", "user_id", "ada-discord")}),
        AccountState.BOUND)
    return bindings, access


async def _one_by_one(access: IdentityAccess, person: str) -> set[tuple[str, str]]:
    return {(platform, value) for platform in ("signal", "discord", PORTAL)
            for value in await access.platform_ids(platform, person)}


async def test_a_persons_addresses_are_those_of_every_platform_and_no_one_elses() -> None:
    _, access = _known()
    presented = await access.presented_by(ADA)
    assert presented is not None
    assert presented[0] == await access.identity_ids(ADA)
    assert presented[1] == await _one_by_one(access, ADA) == {
        ("signal", "ada-signal"), ("discord", "ada-discord"), (PORTAL, ADA)}


async def test_someone_suspended_has_no_address_on_the_portal() -> None:
    bindings, access = _known()
    bindings.people[ADA] = replace(bindings.people[ADA], lifecycle=PersonLifecycle.SUSPENDED)
    presented = await access.presented_by(ADA)
    assert presented is not None
    assert presented[1] == await _one_by_one(access, ADA)
    assert (PORTAL, ADA) not in presented[1]


async def test_someone_nora_does_not_hold_presents_nothing() -> None:
    _, access = _known()
    assert await access.presented_by("fixture-nobody") is None


async def test_the_direct_addresses_of_several_platforms_are_each_platforms_own() -> None:
    _, access = _known()
    platforms = {"signal", "discord", "telegram", PORTAL}
    assert await access.direct_addresses_on(platforms) == {
        platform: await access.direct_addresses(platform) for platform in platforms}
