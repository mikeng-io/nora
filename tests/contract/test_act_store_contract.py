"""One suite for both `ActStore`s: PostgreSQL's and the in-memory one the unit tests use."""

from __future__ import annotations

from collections.abc import AsyncIterator
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from nora.infra.sql import create_sql_engine
from nora.infra.sql.item_registration import RegistrationScope, SqlItemRegistration
from nora.memory.adapters.act_store import SqlActStore
from nora.memory.app.acts import ActStore
from nora.memory.domain.acts import NEVER_LEFT, Act, ActAuthority, ActIdentity, Outcome
from nora.memory.domain.admission_proposals import PassContext
from nora.persons import Persons
from nora.policy import Policy
from nora.testing import InMemoryActStore

_PASS = PassContext(
    "unit-1", "signal:room-1", False, "proactive", "engagement", "pass-1", "trace-1", "model-1",
    "code-1", "instruction-1", "skill-1", "config-1", "identity-1", "policy-1",
)


class _Revisions:
    def current(self) -> dict[str, str]:
        return {}


@pytest.fixture(params=["memory", "sql"])
def database(request: pytest.FixtureRequest) -> str | None:
    return None if request.param == "memory" else request.getfixturevalue("clean_pg_url")


@pytest.fixture
async def store(database: str | None) -> AsyncIterator[ActStore]:
    if database is None:
        yield InMemoryActStore()
        return
    engine = create_sql_engine(database)
    registration = SqlItemRegistration(
        RegistrationScope(Policy(()), Persons({}, {})), _Revisions())
    engine.update_execution_options(item_registration=registration)
    try:
        yield SqlActStore(engine, registration)
    finally:
        await engine.dispose()


def _act(
    ordinal: int = 0, *, executor: str = "social.action", context: PassContext | None = _PASS,
    **fields: Any,
) -> Act:
    act = Act(
        ActIdentity(executor, context.pass_id if context else "event-1", ordinal), "effect",
        f"generated-destination-{ordinal}",
        ActAuthority("unit-1", "person-1", None, "signal:room-1", context), "unknown", None,
    )
    return replace(act, **fields)


async def test_an_identity_is_reserved_once(store: ActStore) -> None:
    assert await store.reserve(_act()) is True
    assert await store.reserve(_act()) is False
    assert await store.reserve(_act(1)) is True
    # An ordinal taken from the act's own key uses the column's whole range.
    assert await store.reserve(_act(2**31 - 1)) is True
    assert await store.reserve(_act(2**31 - 1)) is False


async def test_an_act_without_an_outcome_is_uncertain_and_an_unknown_one_is_none(
    store: ActStore,
) -> None:
    assert await store.latest(_act()) is None
    await store.reserve(_act())
    latest = await store.latest(_act())
    assert latest is not None and latest.verdict == "uncertain"


async def test_an_uncertain_outcome_settles_once_and_a_settled_one_is_final(
    store: ActStore,
) -> None:
    act = _act()
    await store.reserve(act)
    for outcome, added, stands in (
        (Outcome("uncertain", {"detail": "timeout"}), True, "uncertain"),
        (Outcome("uncertain", {"detail": "later"}), False, "uncertain"),
        (Outcome("done", {"reconciled": True}), True, "done"),
        (Outcome("failed", {"late": True}), False, "done"),
    ):
        assert await store.observe(act, outcome) is added
        latest = await store.latest(act)
        assert latest is not None and latest.verdict == stands
    assert latest.result == {"reconciled": True}


@pytest.mark.parametrize("outcome", [
    Outcome("done"), Outcome("failed"), Outcome("failed", {"reason": "cancelled"}), None,
    Outcome("done", NEVER_LEFT), Outcome("uncertain", NEVER_LEFT)])
async def test_only_an_act_that_never_left_is_begun_again(store: ActStore, outcome: Any) -> None:
    await store.reserve(_act())
    if outcome is not None:
        await store.observe(_act(), outcome)
    assert await store.reserve(_act()) is False


async def test_an_act_is_begun_again_each_time_it_never_left_and_is_in_doubt_meanwhile(
    store: ActStore,
) -> None:
    await store.reserve(_act())
    for _ in range(2):
        assert await store.observe(_act(), Outcome("failed", NEVER_LEFT)) is True
        assert await store.reserve(_act()) is True
        assert await store.latest(_act()) == Outcome("uncertain")
        assert await store.reserve(_act()) is False


async def test_an_act_is_found_by_its_executors_key_or_destination(store: ActStore) -> None:
    act = _act(guarantee="idempotent_effect", key="generated-key")
    await store.reserve(act)
    stored = replace(act, authority=replace(act.authority, pass_context=None))
    assert await store.by_key("social.action", "generated-key") == stored
    assert await store.by_destination("social.action", act.destination) == stored
    assert await store.by_key("platform.reply", "generated-key") is None
    assert await store.by_destination("social.action", "elsewhere") is None


async def test_a_destination_acted_on_twice_gives_its_newest_act(store: ActStore) -> None:
    for ordinal in range(2):
        await store.reserve(_act(ordinal, destination="generated-post"))
    newest = await store.by_destination("social.action", "generated-post")
    assert newest is not None and newest.identity == _act(1).identity


async def test_the_count_takes_one_executors_acts_of_one_occasion_since_a_time(
    store: ActStore,
) -> None:
    """Reserved acts count whatever came of them: a failed like still used the allowance."""
    before = datetime.now(UTC) - timedelta(minutes=5)
    assert await store.count_since("social.action", "proactive", before) == 0
    await store.reserve(_act(0))
    await store.reserve(_act(1))
    await store.observe(_act(1), Outcome("failed"))
    await store.reserve(_act(0))
    await store.reserve(_act(2, executor="platform.reaction"))
    called = replace(_PASS, occasion="called", pass_id="pass-2")  # noqa: S106 - a pass name
    await store.reserve(_act(0, context=called))
    await store.reserve(_act(0, context=None))
    assert await store.count_since("social.action", "proactive", before) == 2
    assert await store.count_since("social.action", "called", before) == 1
    later = datetime.now(UTC) + timedelta(minutes=5)
    assert await store.count_since("social.action", "proactive", later) == 0
    assert await store.count_since("social.action", "proactive", before, before) == 0
    assert await store.count_since("social.action", "proactive", before, later) == 2


async def test_pass_output_keeps_the_first_row_of_a_kind(store: ActStore) -> None:
    authority = _act().authority
    await store.append_pass(authority, "expression", ["generated words"])
    await store.append_pass(authority, "expression", ["other words"])
    await store.append_pass(authority, "tool_call", ["{}"], ordinal=0)
    assert await store.read_pass("unit-1", "pass-1") == {"expression": ["generated words"]}
    assert await store.read_pass("unit-2", "pass-1") == {}
    with pytest.raises(ValueError, match="provenance"):
        await store.append_pass(replace(authority, pass_context=None), "expression", ["x"])
