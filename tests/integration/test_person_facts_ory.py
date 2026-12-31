"""What a real Kratos holds of people from an earlier release is taken into Nora's record."""

from __future__ import annotations

from uuid import uuid4

import aiohttp
import sqlalchemy as sa

from nora.config.identity import ManagedOryConfig
from nora.domain.identity import Identifier
from nora.domain.managed import (
    AccountState,
    ManagedAccount,
    ManagedPerson,
    OutcomeStatus,
    PersonLifecycle,
)
from nora.domain.management import (
    Actor,
    ActorKind,
    LifecycleAction,
    Operation,
    Target,
    TargetKind,
)
from nora.infra.ory import KratosClient
from nora.infra.sql.engine import create_sql_engine
from nora.infra.sql.schema_recognition import PERSON_CONSENT
from nora.people.wire import managed_services, take_facts_from_sign_in
from nora.policy import Policy
from tests.integration.managed_ory import made_inactive
from tests.integration.managed_ory import ory as ory

HELD = {
    "ada": ({"display_name": "Ada", "social": True}, True),
    "bea": ({"display_name": "Bea", "social": False}, True),
    "cy": ({"display_name": "Cy", "social": True}, False),
    "dee": ({"display_name": "Dee"}, True),
    "eve": ({"display_name": "Eve"}, False),
}


async def test_the_facts_come_over_once_and_kratos_keeps_every_identity_as_it_was(
    clean_pg_url, ory,
) -> None:
    engine = create_sql_engine(clean_pg_url)
    async with aiohttp.ClientSession() as http:
        kratos = KratosClient(http, ory.kratos_admin)
        managed = ManagedOryConfig(
            kratos_admin_url=ory.kratos_admin, keto_read_url=ory.keto_read,
            keto_write_url=ory.keto_write)

        def reaching(at: ManagedOryConfig) -> dict:
            return {"managed": at, "session": http, "engine": engine, "credentials": {}}

        services = managed_services(policy=Policy(conversations=()), **reaching(managed))
        try:
            for person, (traits, active) in HELD.items():
                made, _ = await kratos.create_identity(
                    external_id=person, traits=traits)
                assert made.status is OutcomeStatus.COMPLETE
                if not active:
                    await made_inactive(http, ory.kratos_admin, person)
                await services.bindings.register(
                    person=ManagedPerson(person, PersonLifecycle.ACTIVE),
                    account=ManagedAccount(
                        str(uuid4()), person, "signal",
                        frozenset({Identifier("signal", "uuid", str(uuid4()))}),
                        AccountState.BOUND))
            async with engine.begin() as conn:  # an earlier release records no choice here
                await conn.execute(sa.delete(PERSON_CONSENT))

            async def held() -> list:
                return [(await kratos.get_by_external_id(person))[1] for person in HELD]

            before = await held()
            away = managed.model_copy(update={"kratos_admin_url": "http://127.0.0.1:9"})
            taken = await take_facts_from_sign_in(services, **reaching(away))
            assert taken.status is OutcomeStatus.UNAVAILABLE
            assert await services.bindings.social_choices(HELD) == {}

            for _ in range(2):
                taken = await take_facts_from_sign_in(services, **reaching(managed))
                assert taken.status is OutcomeStatus.COMPLETE
                assert await services.bindings.social_choices(HELD) == {
                    "ada": True, "bea": False, "cy": True}
                people = [await services.bindings.person(person) for person in HELD]
                assert [(p.display_name, p.lifecycle.value) for p in people if p] == [
                    ("Ada", "active"), ("Bea", "active"), ("Cy", "suspended"), ("Dee", "active"),
                    ("Eve", "suspended")]
            assert await held() == before

            # Nobody knows Eve's choice, so each start reads her identity again.
            eve = await services.bindings.person("eve")
            assert eve is not None
            let_in = await services.registration.apply(Operation(
                "eve-again", "reinstate_identity", Actor(ActorKind.INSTALLATION, person_id="host"),
                Target(TargetKind.PERSON, person_id="eve"), LifecycleAction(reason="again"),
                {"identity": str(eve.revision), "authority": "0"}))
            assert let_in.status is OutcomeStatus.COMPLETE
            taken = await take_facts_from_sign_in(services, **reaching(managed))
            assert taken.status is OutcomeStatus.COMPLETE
            assert "eve" not in await services.bindings.social_choices(HELD)
            assert await services.bindings.person_lifecycle("eve") is PersonLifecycle.ACTIVE
        finally:
            await services.aclose()
