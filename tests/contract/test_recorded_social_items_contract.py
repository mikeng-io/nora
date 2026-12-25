"""One suite for both `RecordedSocialItems`: the social stream's own rows, with who is off held
in a set or asked of the person's live choice, and the fake.

Each arm is built over the same generated world: `alex` is listed in both units and `blake`
only in the second. The rows the first unit must never resolve are in the SQL arm as rows and
in the fake as absences, so the SQL filters are what the suite measures.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Collection
from datetime import UTC, datetime, timedelta

import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncEngine

from nora.domain.models import PersonRef
from nora.domain.social_actions import RecordedSocialItems, ResolvedSocialItem
from nora.domain.social_stream import ItemCounts, SocialItem
from nora.infra.sql.engine import create_sql_engine
from nora.infra.sql.item_registration import RegistrationScope, SqlItemRegistration
from nora.infra.sql.schema import SOCIAL_ITEM
from nora.infra.sql.social_stream import SqlSocialStreamStore
from nora.memory.adapters.recorded_social_items import SqlRecordedSocialItems
from nora.persons import Persons
from nora.policy import Conversation, Policy
from nora.testing import FakeRecordedSocialItems

_AT = datetime(2026, 6, 1, 12, 0, 0, tzinfo=UTC)
#: name: (media id, network, kind, person). 64 and 65 are written as the shortcodes BA and BB.
_ROWS = {
    "post": ("64", "instagram", "post", "alex"),
    "reel": ("65", "instagram", "reel", "alex"),
    "hidden": ("66", "instagram", "post", "alex"),
    "opted_out": ("67", "instagram", "post", "casey"),
    "other_network": ("68", "threads", "thread_post", "alex"),
    "not_a_media_id": ("generated", "instagram", "post", "alex"),
    "other_unit": ("69", "instagram", "post", "blake"),
    "story": ("70", "instagram", "story_frame", "alex"),
    "opted_out_story": ("71", "instagram", "story_frame", "casey"),
    "nobodys_story": ("72", "instagram", "story_frame", "blake"),
}
_ACCOUNTS = {"alex": "1001", "casey": "1003", "blake": "not-an-account-id"}
_ENDS = _AT + timedelta(days=1)
_STORY = ResolvedSocialItem("instagram", "story:70_1001", "alex", expires_at=_ENDS)
_FOUND = {
    ("unit-1", "post"): ResolvedSocialItem("instagram", "post:BA", "alex"),
    ("unit-2", "post"): ResolvedSocialItem("instagram", "post:BA", "alex"),
    ("unit-1", "reel"): ResolvedSocialItem("instagram", "post:BB", "alex"),
    ("unit-2", "reel"): ResolvedSocialItem("instagram", "post:BB", "alex"),
    ("unit-2", "other_unit"): ResolvedSocialItem("instagram", "post:BF", "blake"),
    ("unit-1", "story"): _STORY,
    ("unit-2", "story"): _STORY,
}


async def _casey_is_off(among: Collection[str]) -> frozenset[str]:
    return frozenset(among) & {"casey"}


class _Revisions:
    def current(self) -> dict[str, str]:
        return {f"rev_{key}": f"test-{key}" for key in ("code", "config", "policy", "identity")}


async def _write(engine: AsyncEngine) -> dict[tuple[str, str], str]:
    """Record every row through the real writer and return each unit's graph id for it."""
    listed = {"unit-1": ("alex", "casey"), "unit-2": ("alex", "blake")}
    rooms = tuple(
        Conversation("signal", frozenset({f"room-{unit}"}), frozenset(people), unit=unit)
        for unit, people in listed.items()
    )
    policy = Policy(rooms, _by_id={(c.platform, key): c for c in rooms for key in c.ids})
    people = Persons({p: PersonRef(p, p.title()) for p in ("alex", "blake", "casey")}, {})
    store = SqlSocialStreamStore(engine, registration=SqlItemRegistration(
        RegistrationScope(policy, people), _Revisions()))
    for item_id, network, kind, person in _ROWS.values():
        await store.insert_item(SocialItem(
            network=network, item_id=item_id, account=_ACCOUNTS[person], kind=kind,
            taken_at=_AT, expires_at=_ENDS if kind == "story_frame" else None,
            caption="generated", alt_text=None, media=(),
            counts=ItemCounts(),
        ), person=person, origin="poll", seen_at=_AT)
    await store.record_state(
        network="instagram", item_id=_ROWS["hidden"][0], state="hidden")
    names = {row[0]: name for name, row in _ROWS.items()}
    async with engine.connect() as conn:
        rows = (await conn.execute(sa.select(
            SOCIAL_ITEM.c.unit, SOCIAL_ITEM.c.item_id, SOCIAL_ITEM.c.graph_id))).all()
    return {(row.unit, names[row.item_id]): row.graph_id for row in rows}


@pytest.fixture(params=["fake", "sql", "sql, live choice"])
def database(request: pytest.FixtureRequest) -> str | None:
    return None if request.param == "fake" else request.getfixturevalue("clean_pg_url")


_World = tuple[RecordedSocialItems, dict[tuple[str, str], str]]


@pytest.fixture
async def world(
    database: str | None, request: pytest.FixtureRequest,
) -> AsyncIterator[_World]:
    if database is None:
        ids = {
            (unit, name): f"graph-{unit}-{name}"
            for name, row in _ROWS.items() for unit in ("unit-1", "unit-2")
            if (row[3], unit) not in {("blake", "unit-1"), ("casey", "unit-2")}
        }
        yield FakeRecordedSocialItems({
            (unit, ids[unit, name]): item for (unit, name), item in _FOUND.items()
        }), ids
        return
    engine = create_sql_engine(database)
    try:
        ids = await _write(engine)
        live = "live choice" in request.node.name
        yield SqlRecordedSocialItems(
            engine, lambda: _AT, opted_out=frozenset() if live else frozenset({"casey"}),
            social_off=_casey_is_off if live else None), ids
    finally:
        await engine.dispose()


async def test_only_a_readable_post_reel_or_story_resolves_and_only_in_its_own_unit(
    world: _World,
) -> None:
    items, ids = world
    assert isinstance(items, RecordedSocialItems)
    assert {name for _, name in ids} == set(_ROWS)
    for (owner, name), graph_id in ids.items():
        for unit in ("unit-1", "unit-2"):
            expected = _FOUND.get((unit, name)) if unit == owner else None
            found = await items.recorded_item(graph_id=graph_id, unit=unit)
            assert found == expected, (owner, name, unit)
    assert await items.recorded_item(graph_id="graph-unknown", unit="unit-1") is None
