"""Infra tests: what a read of the graph asks the database for is what its answer needs, and not
the history behind it. Generated rows, real Postgres."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, contextmanager
from datetime import timedelta
from types import SimpleNamespace as Row
from typing import Any
from unittest.mock import AsyncMock

import pytest
import sqlalchemy as sa

from nora.infra.sql.cognitive_graph_schema import CLAIM
from nora.infra.sql.graph_revocations import GRAPH_RESTORE_REVOCATION
from nora.memory.adapters.query_engine_find import find
from nora.memory.adapters.query_engine_holdings import examined
from nora.memory.adapters.query_engine_ranges import room_items
from nora.memory.domain.retrieval import RetrievalAnchors
from tests.infra.managed_member_access import claims_page
from tests.infra.test_retrieval_scope import (
    AT,
    BOUNDS,
    PERSON,
    READ,
    UNIT,
    claim_values,
    write_edge,
)
from tests.infra.test_retrieval_scope import scenario as scenario

ROOM = f"signal:{READ.conversation_id}"


@pytest.fixture
async def sent(scenario: Any) -> AsyncIterator[list[tuple[str, Any]]]:
    seen: list[tuple[str, Any]] = []

    def _statement(_conn: Any, _cursor: Any, statement: str, params: Any, *_: Any) -> None:
        seen.append((statement, params))

    sa.event.listen(scenario.engine.sync_engine, "before_cursor_execute", _statement)
    yield seen
    sa.event.remove(scenario.engine.sync_engine, "before_cursor_execute", _statement)


async def _many_lines(scenario: Any, like: str) -> None:
    """Five thousand older lines like the one named, in its room."""
    async with scenario.engine.begin() as conn:
        await conn.execute(sa.text("SET LOCAL session_replication_role = replica"))
        await conn.execute(sa.text("""
            INSERT INTO messages SELECT (jsonb_populate_record(NULL::messages,
                to_jsonb(m) || jsonb_build_object('id', 100000 + n, 'graph_id', 'many-' || n,
                    'msg_id', 'many-' || n, 'occurred_at', m.occurred_at - n * interval '1 minute'))
            ).* FROM messages m, generate_series(1, 5000) n WHERE m.graph_id = :like"""),
            {"like": like})
        await conn.execute(sa.text("ANALYZE messages"))


async def _pages(scenario: Any, statement: str, params: Any) -> int:
    """How many pages of the database a sent statement touches."""
    async with scenario.engine.connect() as conn:
        plan = (await conn.exec_driver_sql(
            "EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON) " + statement, params)).scalar_one()
    top = (plan if isinstance(plan, list) else json.loads(plan))[0]["Plan"]
    return int(top["Shared Hit Blocks"] + top["Shared Read Blocks"])


async def test_only_the_newest_claims_evidence_is_asked_for(
    scenario: Any, sent: list[tuple[str, Any]],
) -> None:
    for n in range(5):
        await scenario.item(f"said-{n}")
        await scenario.graph.create(CLAIM, claim_values(
            f"claim-{n}", identities=[PERSON], exposure="external", origin_room=ROOM,
            asserted_at=AT - timedelta(days=n)))
        await write_edge(scenario, f"claim-{n}", f"said-{n}", "cites")
    claims = claims_page(scenario, UNIT)
    whole = {"unit": UNIT, "viewer": PERSON, "viewer_rooms": {("signal", READ.conversation_id)}}
    every = {claim["id"]: claim for claim in await claims.read(**whole)}
    assert len(every) == 5 and all(claim["evidence"] for claim in every.values())

    sent.clear()
    newest = await claims.read(**whole, newest=2)
    assert [claim["id"] for claim in newest] == ["claim-0", "claim-1"]
    assert all(claim == every[claim["id"]] for claim in newest)
    asked = repr([params for _, params in sent])
    assert [n for n in range(5) if f"edge:cites:claim-{n}:said-{n}" in asked] == [0, 1]


async def test_the_newest_items_of_a_room_are_found_by_its_time_and_not_among_all(
    scenario: Any, sent: list[tuple[str, Any]],
) -> None:
    await scenario.item("template")
    await _many_lines(scenario, "template")
    async with scenario.engine.connect() as conn:
        sent.clear()
        found = await conn.scalars(room_items(
            UNIT, (READ.conversation_id, "another-name"), AT - timedelta(days=365), AT,
        ), {"taken": 3})
        assert list(found)[:3] == ["template", "many-1", "many-2"]
    assert await _pages(scenario, *sent[0]) < 150


async def test_what_is_known_of_somebody_is_found_without_every_talk_about_them(
    scenario: Any, sent: list[tuple[str, Any]],
) -> None:
    await scenario.item("somebody")
    for name in ("known", "edge-taken-back", "edge-gone", "taken-back"):
        await scenario.graph.create(CLAIM, claim_values(
            name, identities=[PERSON], exposure="external", origin_room=ROOM, part="fact"))
        await write_edge(scenario, name, "somebody", "about")
    async with scenario.engine.begin() as conn:
        for kind, key in (("graph", "taken-back"), ("edge", "edge:about:edge-taken-back:somebody"),
                          ("graph", "edge:about:edge-gone:somebody")):
            await conn.execute(sa.insert(GRAPH_RESTORE_REVOCATION).values(
                unit=UNIT, key_kind=kind, key_value=key))
        await conn.execute(sa.text("SET LOCAL session_replication_role = replica"))
        await conn.execute(sa.text("""
            INSERT INTO edge SELECT (jsonb_populate_record(NULL::edge, to_jsonb(e)
                || jsonb_build_object('id', 'talk-' || n, 'src_id', 'talk-' || n))).*
              FROM edge e, generate_series(1, 5000) n WHERE e.src_id = 'known'"""))
        await conn.execute(sa.text("ANALYZE edge"))
    sent.clear()
    result = await scenario.service().retrieve(
        READ, RetrievalAnchors(), BOUNDS, claim_subjects=("somebody",))
    assert result.claims is not None
    assert [row.graph_id for row in result.claims.rows] == ["known"]
    (asked,) = [one for one in sent if "row_number" in one[0] and "claim" in one[0]]
    assert await _pages(scenario, *asked) < 5000


async def test_who_may_know_a_claim_is_asked_once_and_never_of_each(
    scenario: Any, sent: list[tuple[str, Any]],
) -> None:
    """However many claims are about somebody, the page puts the same few questions."""
    await scenario.item("line", exposure="external")
    claims, asked = claims_page(scenario, UNIT), []
    for start, stop in ((0, 2), (2, 40)):
        for n in range(start, stop):
            await scenario.graph.create(CLAIM, claim_values(
                f"claim-{n}", identities=[PERSON], exposure="external",
                origin_room=(ROOM, "signal:somewhere-else")[n % 2]))
            await write_edge(scenario, f"claim-{n}", "line", "cites")
        sent.clear()
        shown = await claims.read(
            unit=UNIT, viewer=PERSON, viewer_rooms={("signal", READ.conversation_id)})
        assert len(shown) == stop // 2 and all(claim["evidence"] for claim in shown)
        asked.append(list(sent))
    few, many = asked
    assert len(few) == len(many)


@asynccontextmanager
async def nullcontext_async() -> Any:
    yield


async def test_a_page_of_holdings_opens_little_more_than_it_shows() -> None:
    opened: list[int] = []

    class _Session:
        _budget, ends_at = Row(seconds=5, rows=200), None
        _conn = Row(begin_nested=nullcontext_async, execute=AsyncMock())

        def may_begin(self) -> None: ...

        @contextmanager
        def unsure(self) -> Any:
            yield set()

        def know_tables(self, tables: Any) -> None:
            assert not tables

        async def _open_by(
            self, links: tuple[str, ...], ids: tuple[str, ...], projection: str,
        ) -> Any:
            assert projection == "shape" and not links
            opened.append(len(ids))
            return set(), [(Row(graph_id=key, unavailable=None, deleted_source=False,
                                shown=int(key) >= hidden), None) for key in ids]

    async def _next(skip: int, size: int) -> list[tuple[str]]:
        return [(str(n),) for n in range(skip, min(skip + size, 5000))]

    async def _page() -> Any:
        opened.clear()
        return (await find(
            _Session(), _next, 125, keep=lambda row: row.shown,  # type: ignore[arg-type]
            within=examined(125), projection="shape")).answer()

    hidden = 0
    assert (len((await _page()).values), opened) == (126, [151])
    hidden = 900  # as many as before are still looked past before the page is said to be cut
    page = await _page()
    assert (page.status, len(page.values)) == ("ok", 126)
    hidden = 4000
    assert (await _page()).reasons == ("range_candidates",)
    assert sum(opened) <= examined(125) + 251
