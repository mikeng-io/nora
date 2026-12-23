"""The `BindingStore`'s count of a person's client sign-in endings, on both implementations."""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any
from uuid import uuid4

import pytest

from nora.domain.identity import Identifier
from nora.domain.managed import (
    AccountState,
    ManagedAccount,
    ManagedPerson,
    OutcomeStatus,
    PersonLifecycle,
)
from nora.domain.managed_ports import BindingStore
from nora.infra.sql.engine import create_sql_engine
from nora.infra.sql.managed_identity import SqlBindingStore
from nora.testing.managed import FakeBindingStore

PERSON, OTHER = "person_alice", "person_other"
ACCT = Identifier(platform="signal", kind="uuid", value="85290000101")
ACCT_2 = Identifier(platform="signal", kind="uuid", value="85290000102")


@pytest.fixture(params=["memory", "sql"])
async def store(request: Any, clean_pg_url: str) -> AsyncIterator[BindingStore]:
    if request.param == "memory":
        yield FakeBindingStore()
        return
    engine = create_sql_engine(clean_pg_url)
    try:
        yield SqlBindingStore(engine)
    finally:
        await engine.dispose()


async def _register(store: BindingStore, person_id: str, account: Identifier) -> None:
    outcome = await store.register(
        person=ManagedPerson(person_id=person_id, lifecycle=PersonLifecycle.ACTIVE),
        account=ManagedAccount(
            account_id=str(uuid4()), person_id=person_id, platform="signal",
            identifiers=frozenset({account}), state=AccountState.BOUND))
    assert outcome.status is OutcomeStatus.COMPLETE


async def test_each_ending_of_a_persons_client_sign_ins_is_counted_in_the_write_that_causes_it(
    store: BindingStore,
) -> None:
    async def counts() -> tuple[int | None, int | None]:
        return await store.client_sign_ins_ended(PERSON), await store.client_sign_ins_ended(OTHER)

    await _register(store, PERSON, ACCT)
    await _register(store, OTHER, ACCT_2)
    assert await counts() == (0, 0)
    await store.set_lifecycle(person_id=PERSON, lifecycle=PersonLifecycle.SUSPENDED)
    assert await counts() == (1, 0)
    await store.set_lifecycle(person_id=PERSON, lifecycle=PersonLifecycle.ACTIVE)
    await store.set_display_name(person_id=PERSON, display_name="Another")
    assert await counts() == (1, 0)
    await store.end_client_sign_ins(PERSON)
    assert await counts() == (2, 0)
    assert (await store.revoke_binding(account=ACCT)).status is OutcomeStatus.COMPLETE
    assert (await store.revoke_binding(account=ACCT)).status is OutcomeStatus.DENIED
    assert await counts() == (3, 0)
    await store.consolidate(survivor=PERSON, former=OTHER)
    assert await counts() == (3, None)  # a former id is nobody's, so no approval of it stands
    assert await store.client_sign_ins_ended("person_unknown") is None
